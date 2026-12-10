"""对外积分 API（``PointsAPI``，API_VERSION = 2）。

其他插件通过 AstrBot 插件注册表取得本插件实例，再访问 ``points_api``::

    meta = context.get_registered_star("astrbot_plugin_points")
    api = meta.star_cls.points_api if meta and meta.star_cls else None
    if api is not None:
        profile = await api.get_profile("123456")

本模块同时实现预留 / 结算状态机。所有写操作都通过 ``PointsStore`` 的
``asyncio.Lock`` 串行化，因此并发 ``reserve`` 不会超额冻结。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from astrbot.api import logger

try:  # 正常安装时，AstrBot 以 data.plugins.<插件名>.points_api 的方式导入
    from .ledger import (
        KIND_ADD,
        KIND_CHECKIN,
        KIND_COMMIT,
        KIND_EXPIRE,
        KIND_REDUCE,
        KIND_RELEASE,
        KIND_RESERVE,
        KIND_SET,
    )
    from .points_store import (
        DEFAULT_MAX_POINTS,
        PointsStore,
        coerce_int,
        user_record,
        validate_user_id,
    )
    from .reservations import (
        STATUS_COMMITTED,
        STATUS_EXPIRED,
        STATUS_HELD,
        STATUS_RELEASED,
        InsufficientPointsError,
        PointsAPIError,
        Reservation,
        ReservationConflictError,
        ReservationNotFoundError,
    )
except ImportError:  # pragma: no cover - 以顶层模块加载时（单元测试）
    import sys as _sys
    from pathlib import Path as _Path

    _sys.path.insert(0, str(_Path(__file__).resolve().parent))
    from ledger import (  # type: ignore[no-redef]
        KIND_ADD,
        KIND_CHECKIN,
        KIND_COMMIT,
        KIND_EXPIRE,
        KIND_REDUCE,
        KIND_RELEASE,
        KIND_RESERVE,
        KIND_SET,
    )
    from points_store import (  # type: ignore[no-redef]
        DEFAULT_MAX_POINTS,
        PointsStore,
        coerce_int,
        user_record,
        validate_user_id,
    )
    from reservations import (  # type: ignore[no-redef]
        STATUS_COMMITTED,
        STATUS_EXPIRED,
        STATUS_HELD,
        STATUS_RELEASED,
        InsufficientPointsError,
        PointsAPIError,
        Reservation,
        ReservationConflictError,
        ReservationNotFoundError,
    )

API_VERSION = 2
"""当前积分接口的版本号。"""

DEFAULT_PLATFORM = "aiocqhttp"
"""未配置 ``default_platform`` 时，裸 ``user_id`` 使用的兜底平台前缀。

实际部署的 QQ 适配器实例 ID 可能是 ``default`` 等，由插件在运行时通过
``PointsAPI(default_platform=...)`` / ``update_limits(default_platform=...)`` 注入。
"""

DEFAULT_RESERVATION_TTL = 600
"""预留默认过期时间（秒）。"""

MAX_REQUEST_ID_LENGTH = 128
MAX_RESERVATION_TTL = 86_400


@dataclass(frozen=True)
class PointsChange:
    """一次积分调整的结果。"""

    key: str
    """用户键，形如 ``aiocqhttp:123456``。"""

    action: str
    """``add`` / ``reduce`` / ``set`` / ``commit`` / ``release``。"""

    requested: int
    """调用方请求的数量。"""

    before: int
    """调整前总积分。"""

    after: int
    """调整后总积分。"""

    @property
    def delta(self) -> int:
        """实际变化量（可能因上下限或预留保护而与请求值不同）。"""
        return self.after - self.before


@dataclass(frozen=True)
class CheckinResult:
    """一次签到尝试的结果。"""

    key: str
    awarded: int
    points: int
    reserved: int
    streak: int
    total_checkin: int
    already_checked_in: bool

    @property
    def available(self) -> int:
        return max(0, self.points - self.reserved)


class PointsAPI:
    """积分接口与预留状态机。

    由积分插件在初始化时创建并挂到 ``self.points_api``。外部插件应通过
    插件注册表获取该对象，不要自行创建（否则会拿到另一把锁）。
    """

    API_VERSION = API_VERSION

    def __init__(
        self,
        store: PointsStore,
        *,
        max_points: int = DEFAULT_MAX_POINTS,
        default_ttl: int = DEFAULT_RESERVATION_TTL,
        checkin_points: int = 10,
        default_platform: str | None = None,
        ledger: Any = None,
        today: Any = None,
        now: Any = None,
    ) -> None:
        """
        Args:
            store: 数据仓库，需要提供 ``read()`` / ``transaction()`` /
                ``read_links()``。
            max_points: 单用户积分上限。
            default_ttl: 预留默认过期秒数。
            checkin_points: 每日签到奖励，供 ``checkin()`` 使用。
            default_platform: 调用方未显式指定 ``platform`` 时使用的默认
                平台前缀（应为 QQ 适配器实例的 ID）；缺省为 ``aiocqhttp``。
            ledger: 可选的积分流水仓库（``ledger.Ledger``），需要提供
                ``record(entries)``；缺省不记录流水。
            today: 返回「今天」日期字符串的函数（默认按 ``now`` 推导）。
            now: 返回当前时间的函数，应返回带时区的 ``datetime``；便于测试。
        """
        self._store = store
        self._max_points = max(0, coerce_int(max_points, DEFAULT_MAX_POINTS))
        self._default_ttl = self._clamp_ttl(default_ttl)
        self._checkin_points = max(0, coerce_int(checkin_points, 10))
        self._default_platform = (
            str(default_platform or "").strip() or DEFAULT_PLATFORM
        )
        self._ledger = ledger
        # 事务内暂记的流水；事务成功后才写入流水仓库
        self._pending: list[dict[str, Any]] = []
        self._today = today
        self._now = now

    @property
    def max_points(self) -> int:
        return self._max_points

    @property
    def default_platform(self) -> str:
        """未显式指定平台时使用的默认平台前缀。"""
        return self._default_platform

    @property
    def ledger(self) -> Any:
        """积分流水仓库；未接入时为 ``None``。"""
        return self._ledger

    def update_limits(
        self,
        *,
        max_points: int | None = None,
        checkin_points: int | None = None,
        default_ttl: int | None = None,
        default_platform: str | None = None,
    ) -> None:
        """在配置热更新后同步运行参数（由插件的指令入口调用）。"""
        if max_points is not None:
            self._max_points = max(0, coerce_int(max_points, DEFAULT_MAX_POINTS))
        if checkin_points is not None:
            self._checkin_points = max(0, coerce_int(checkin_points, 10))
        if default_ttl is not None:
            self._default_ttl = self._clamp_ttl(default_ttl)
        if default_platform:
            self._default_platform = str(default_platform).strip() or DEFAULT_PLATFORM

    # ------------------------------------------------------------------
    # 时间与参数校验
    # ------------------------------------------------------------------
    def _now_datetime(self) -> datetime:
        moment = self._now() if self._now is not None else datetime.now().astimezone()
        if not isinstance(moment, datetime):
            raise PointsAPIError("now 必须返回 datetime")
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=datetime.now().astimezone().tzinfo)
        return moment

    def _today_string(self) -> str:
        if self._today is not None:
            return str(self._today())
        return self._now_datetime().strftime("%Y-%m-%d")

    @staticmethod
    def _parse_datetime(value: Any) -> datetime | None:
        try:
            moment = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=datetime.now().astimezone().tzinfo)
        return moment

    @staticmethod
    def _iso(moment: datetime) -> str:
        return moment.isoformat(timespec="seconds")

    def _clamp_ttl(self, ttl: Any) -> int:
        value = coerce_int(ttl, DEFAULT_RESERVATION_TTL)
        return max(1, min(value, MAX_RESERVATION_TTL))

    def _validate_amount(self, amount: int) -> int:
        if isinstance(amount, bool):
            raise PointsAPIError("积分数量必须是整数")
        try:
            value = int(amount)
        except (TypeError, ValueError) as exc:
            raise PointsAPIError("积分数量必须是整数") from exc
        if value < 0:
            raise PointsAPIError("积分数量不能为负数")
        if value > self._max_points:
            raise PointsAPIError(f"积分数量不能超过 {self._max_points}")
        return value

    @staticmethod
    def _validate_request_id(request_id: Any) -> str:
        text = str(request_id if request_id is not None else "").strip()
        if not text:
            raise PointsAPIError("request_id 不能为空")
        if len(text) > MAX_REQUEST_ID_LENGTH:
            raise PointsAPIError(
                f"request_id 不能超过 {MAX_REQUEST_ID_LENGTH} 个字符"
            )
        if any(char.isspace() for char in text) or any(
            ord(char) < 32 for char in text
        ):
            raise PointsAPIError("request_id 不能包含空白或控制字符")
        return text

    def resolve_key(
        self, user_id: str | int, platform: str | None = None
    ) -> str:
        """把 ``用户ID`` + ``平台`` 解析为用户键。

        ``platform`` 缺省时使用 ``default_platform``（QQ 适配器实例的 ID）。
        也接受已经拼好的完整键（如 ``aiocqhttp:123456``），此时忽略 ``platform``。
        """
        raw = str(user_id if user_id is not None else "").strip()
        if ":" in raw:
            platform_name, _, inner_id = raw.partition(":")
            platform_name, inner_id = platform_name.strip(), inner_id.strip()
            if not platform_name or not inner_id or ":" in inner_id:
                raise PointsAPIError(
                    "user_id 的完整键格式应为「平台:用户ID」，例如 aiocqhttp:123456"
                )
            validate_user_id(inner_id)
            return f"{platform_name}:{inner_id}"

        validate_user_id(raw)
        platform_name = str(platform or "").strip() or self._default_platform
        if ":" in platform_name:
            raise PointsAPIError("platform 不能包含「:」")
        return f"{platform_name}:{raw}"

    # ------------------------------------------------------------------
    # 预留内部工具
    # ------------------------------------------------------------------
    @staticmethod
    def _reservations(data: dict[str, Any]) -> dict[str, Any]:
        reservations = data.get("reservations")
        if not isinstance(reservations, dict):
            reservations = {}
            data["reservations"] = reservations
        return reservations

    def _expire_locked(self, data: dict[str, Any], now: datetime) -> list[str]:
        """把超过 ``expires_at`` 的 held 预留标记为 expired，并归还冻结积分。"""
        expired: list[str] = []
        reservations = self._reservations(data)
        for reservation_id, record in list(reservations.items()):
            if not isinstance(record, dict):
                reservations.pop(reservation_id, None)
                continue
            if record.get("status") != STATUS_HELD:
                continue
            expires_at = self._parse_datetime(record.get("expires_at"))
            if expires_at is None or expires_at > now:
                continue
            amount = max(0, coerce_int(record.get("amount")))
            user_key = str(record.get("user_key") or "")
            users = data.get("users") or {}
            user = users.get(user_key) if isinstance(users, dict) else None
            if isinstance(user, dict):
                user["reserved"] = max(
                    0, coerce_int(user.get("reserved")) - amount
                )
            record["status"] = STATUS_EXPIRED
            record["expired_at"] = self._iso(now)
            expired.append(str(reservation_id))
            self._note(
                KIND_EXPIRE,
                user_key,
                user if isinstance(user, dict) else {},
                reserved_delta=-amount,
                reason=str(record.get("reason") or ""),
                ref=str(reservation_id),
            )
        return expired

    @staticmethod
    def _trim_locked(data: dict[str, Any]) -> None:
        try:
            from .points_store import _trim_reservations
        except ImportError:  # pragma: no cover
            from points_store import _trim_reservations

        _trim_reservations(data)

    # ------------------------------------------------------------------
    # 积分流水
    # ------------------------------------------------------------------
    def _note(
        self,
        kind: str,
        key: str,
        user: dict[str, Any],
        *,
        delta: int = 0,
        reserved_delta: int = 0,
        reason: str = "",
        actor: str = "",
        ref: str = "",
    ) -> None:
        """暂记一条流水；事务成功后由 :meth:`_flush_ledger` 写入流水仓库。"""
        points = max(0, coerce_int(user.get("points")))
        reserved = min(max(0, coerce_int(user.get("reserved"))), points)
        self._pending.append(
            {
                "user_key": str(key),
                "kind": kind,
                "delta": int(delta),
                "reserved_delta": int(reserved_delta),
                "points_after": points,
                "available_after": points - reserved,
                "reason": str(reason or ""),
                "actor": str(actor or ""),
                "ref": str(ref or ""),
            }
        )

    async def _flush_ledger(self, entries: list[dict[str, Any]]) -> None:
        """把暂记的流水写入仓库；失败只记日志，不影响已完成的积分操作。"""
        if not entries or self._ledger is None:
            return
        try:
            created_at = self._iso(self._now_datetime())
            for entry in entries:
                entry["created_at"] = created_at
            await self._ledger.record(entries)
        except Exception:
            logger.exception("积分：写入积分流水失败。")

    async def _note_now(self, *args: Any, **kwargs: Any) -> None:
        """记一条流水并立即写入（用于事务成功之后的记录）。"""
        self._note(*args, **kwargs)
        pending, self._pending = self._pending, []
        await self._flush_ledger(pending)

    @asynccontextmanager
    async def _tx(self) -> AsyncIterator[dict[str, Any]]:
        """带流水的读改写事务：事务放弃时丢弃暂记的流水，成功后才写入。"""
        outer, self._pending = self._pending, []
        try:
            async with self._store.transaction() as data:
                yield data
        except BaseException:
            self._pending = outer
            raise
        pending, self._pending = self._pending, outer
        await self._flush_ledger(pending)

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    async def get_points(
        self, user_id: str | int, platform: str | None = None
    ) -> int:
        """返回某个用户的总积分；没有记录时返回 0。"""
        key = self.resolve_key(user_id, platform)
        data = await self._store.read()
        users = data.get("users") or {}
        user = users.get(key)
        if not isinstance(user, dict):
            return 0
        return max(0, coerce_int(user.get("points")))

    async def get_available_points(
        self, user_id: str | int, platform: str | None = None
    ) -> int:
        """返回可用积分（总积分 - 冻结积分）。"""
        profile = await self.get_profile(user_id, platform)
        return int(profile["available"])

    async def get_profile(
        self, user_id: str | int, platform: str | None = None
    ) -> dict[str, Any]:
        """返回某个用户的积分档案。"""
        key = self.resolve_key(user_id, platform)
        data = await self._store.read()
        users = data.get("users") or {}
        raw_user = users.get(key)
        return self._profile(key, raw_user if isinstance(raw_user, dict) else {})

    def _profile(self, key: str, user: dict[str, Any]) -> dict[str, Any]:
        """把用户记录规范化为档案字典。"""
        platform_name, _, inner_id = key.partition(":")
        points = max(0, coerce_int(user.get("points")))
        reserved = min(max(0, coerce_int(user.get("reserved"))), points)
        last_checkin = (
            user.get("last_checkin")
            if isinstance(user.get("last_checkin"), str)
            else ""
        )
        return {
            "key": key,
            "platform": platform_name,
            "user_id": inner_id,
            "points": points,
            "reserved": reserved,
            "available": points - reserved,
            "last_checkin": last_checkin,
            "streak": max(0, coerce_int(user.get("streak"))),
            "total_checkin": max(0, coerce_int(user.get("total_checkin"))),
            "checked_in_today": last_checkin == self._today_string(),
        }

    async def list_users(
        self,
        *,
        query: str = "",
        platform: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        """列出用户积分档案（面板查询用），按用户键升序分页。

        ``query`` 对完整用户键做不区分大小写的包含匹配；自动容忍
        ``@`` 前缀与全角冒号。
        """
        keyword = str(query or "").strip().lstrip("@＠").strip()
        keyword = keyword.replace("：", ":").lower()
        page_number = _as_int(page, 1, minimum=1, maximum=10**9)
        size = _as_int(page_size, 20, minimum=1, maximum=100)

        data = await self._store.read()
        rows: list[dict[str, Any]] = []
        for key, user in (data.get("users") or {}).items():
            if not isinstance(user, dict):
                continue
            if platform is not None and str(key).partition(":")[0] != platform:
                continue
            if keyword and keyword not in str(key).lower():
                continue
            rows.append(self._profile(str(key), user))
        rows.sort(key=lambda row: row["key"])

        total = len(rows)
        total_pages = max(1, (total + size - 1) // size)
        page_number = min(page_number, total_pages)
        start = (page_number - 1) * size
        return {
            "items": rows[start : start + size],
            "total": total,
            "page": page_number,
            "page_size": size,
            "total_pages": total_pages,
            "query": str(query or ""),
            "max_points": self._max_points,
            "default_platform": self._default_platform,
        }

    async def get_leaderboard(
        self, limit: int = 10, platform: str | None = None
    ) -> list[dict[str, Any]]:
        """按积分从高到低返回排行榜（只含正积分用户）。"""
        try:
            count = int(limit)
        except (TypeError, ValueError) as exc:
            raise PointsAPIError("limit 必须是整数") from exc
        count = max(1, min(count, 100))

        data = await self._store.read()
        rows: list[dict[str, Any]] = []
        for key, user in (data.get("users") or {}).items():
            if not isinstance(user, dict):
                continue
            points = max(0, coerce_int(user.get("points")))
            if points <= 0:
                continue
            platform_name, _, inner_id = str(key).partition(":")
            if not inner_id:
                platform_name, inner_id = "", str(key)
            if platform is not None and platform_name != platform:
                continue
            rows.append(
                {
                    "key": str(key),
                    "platform": platform_name,
                    "user_id": inner_id,
                    "points": points,
                }
            )
        rows.sort(key=lambda row: (-row["points"], row["key"]))
        return rows[:count]

    async def get_reservation(self, reservation_id: str) -> Reservation | None:
        """读取一条预留；顺带惰性回收已过期的 held 预留。"""
        request_id = self._validate_request_id(reservation_id)
        async with self._tx() as data:
            self._expire_locked(data, self._now_datetime())
            record = self._reservations(data).get(request_id)
            if not isinstance(record, dict):
                return None
            return Reservation.from_record(request_id, record)

    async def is_linked(self, plugin_name: str) -> bool:
        """某个插件是否已在积分面板里被链接。"""
        name = str(plugin_name or "").strip()
        if not name:
            return False
        data = await self._store.read_links()
        return bool((data.get("links") or {}).get(name, False))

    # ------------------------------------------------------------------
    # 修改
    # ------------------------------------------------------------------
    async def add_points(
        self,
        user_id: str | int,
        amount: int,
        platform: str | None = None,
        *,
        reason: str = "",
        actor: str = "",
    ) -> PointsChange:
        """增加积分（超过上限时截断）。

        ``reason`` / ``actor`` 会写进积分流水（如 ``"panel_adjust"`` / 操作人）。
        """
        key = self.resolve_key(user_id, platform)
        value = self._validate_amount(amount)
        return await self._apply(key, value, "add", reason=reason, actor=actor)

    async def reduce_points(
        self,
        user_id: str | int,
        amount: int,
        platform: str | None = None,
        *,
        reason: str = "",
        actor: str = "",
    ) -> PointsChange:
        """减少积分（只能扣可用部分，不会破坏冻结金额）。"""
        key = self.resolve_key(user_id, platform)
        value = self._validate_amount(amount)
        return await self._apply(key, value, "reduce", reason=reason, actor=actor)

    async def set_points(
        self,
        user_id: str | int,
        amount: int,
        platform: str | None = None,
        *,
        reason: str = "",
        actor: str = "",
    ) -> PointsChange:
        """把总积分设置为指定值；不能低于冻结积分。"""
        key = self.resolve_key(user_id, platform)
        value = self._validate_amount(amount)
        return await self._apply(key, value, "set", reason=reason, actor=actor)

    async def _apply(
        self,
        key: str,
        amount: int,
        action: str,
        *,
        reason: str = "",
        actor: str = "",
    ) -> PointsChange:
        kind = {"add": KIND_ADD, "reduce": KIND_REDUCE, "set": KIND_SET}[action]
        async with self._tx() as data:
            self._expire_locked(data, self._now_datetime())
            user = user_record(data, key)
            before = int(user["points"])
            reserved = int(user["reserved"])
            error = None
            if action == "add":
                after = min(before + amount, self._max_points)
            elif action == "reduce":
                after = max(reserved, before - amount)
            elif amount < reserved:
                after = before
                error = PointsAPIError(
                    f"目标积分不能低于冻结积分 {reserved}，请先结束预留"
                )
            else:
                after = amount
            if error is None:
                user["points"] = after
                user["reserved"] = min(user["reserved"], after)
                self._trim_locked(data)

        if error is not None:
            raise error
        await self._note_now(
            kind, key, user, delta=after - before, reason=reason, actor=actor
        )
        return PointsChange(
            key=key,
            action=action,
            requested=amount,
            before=before,
            after=after,
        )

    # ------------------------------------------------------------------
    # 签到
    # ------------------------------------------------------------------
    async def checkin(
        self,
        user_id: str | int,
        platform: str | None = None,
        *,
        actor: str = "",
    ) -> CheckinResult:
        """执行一次签到；同一天重复调用不会重复加分。"""
        key = self.resolve_key(user_id, platform)
        today = self._today_string()
        yesterday = (
            datetime.fromisoformat(today).date() - timedelta(days=1)
        ).isoformat()

        async with self._tx() as data:
            self._expire_locked(data, self._now_datetime())
            user = user_record(data, key)
            before = int(user["points"])
            already = user["last_checkin"] == today
            if already:
                awarded = 0
                streak = int(user["streak"])
            else:
                streak = 1
                if user["last_checkin"] == yesterday:
                    streak = int(user["streak"]) + 1
                user["last_checkin"] = today
                user["streak"] = streak
                user["total_checkin"] = int(user["total_checkin"]) + 1
                user["points"] = min(before + self._checkin_points, self._max_points)
                awarded = user["points"] - before
            points = int(user["points"])
            reserved = int(user["reserved"])
            total_checkin = int(user["total_checkin"])
            self._trim_locked(data)

        if awarded:
            await self._note_now(
                KIND_CHECKIN, key, user, delta=awarded, actor=actor
            )
        return CheckinResult(
            key=key,
            awarded=awarded,
            points=points,
            reserved=reserved,
            streak=streak,
            total_checkin=total_checkin,
            already_checked_in=already,
        )

    # ------------------------------------------------------------------
    # 预留 / 结算
    # ------------------------------------------------------------------
    async def reserve_points(
        self,
        user_id: str | int,
        amount: int,
        request_id: str,
        platform: str | None = None,
        reason: str = "",
        ttl_seconds: int | None = None,
    ) -> Reservation:
        """冻结指定积分。

        同一个 ``request_id`` 重复调用是幂等的：只要用户与金额一致，就返回
        第一次创建的预留，不会重复冻结。用户或金额不一致时抛
        ``ReservationConflictError``。
        """
        value = self._validate_amount(amount)
        request = self._validate_request_id(request_id)
        key = self.resolve_key(user_id, platform)
        ttl = self._clamp_ttl(
            ttl_seconds if ttl_seconds is not None else self._default_ttl
        )
        now = self._now_datetime()

        async with self._tx() as data:
            self._expire_locked(data, now)
            reservations = self._reservations(data)
            existing = reservations.get(request)
            if isinstance(existing, dict):
                if (
                    str(existing.get("user_key") or "") != key
                    or coerce_int(existing.get("amount"), -1) != value
                ):
                    raise ReservationConflictError(request)
                return Reservation.from_record(request, existing)

            user = user_record(data, key)
            available = int(user["points"]) - int(user["reserved"])
            if available < value:
                # 先让本次事务把过期的预留落盘，再抛业务异常
                error = InsufficientPointsError(available=available, required=value)
            else:
                error = None
                user["reserved"] = int(user["reserved"]) + value
                record = {
                    "user_key": key,
                    "amount": value,
                    "status": STATUS_HELD,
                    "reason": str(reason or ""),
                    "created_at": self._iso(now),
                    "expires_at": self._iso(now + timedelta(seconds=ttl)),
                }
                reservations[request] = record
                self._trim_locked(data)
                reservation = Reservation.from_record(request, record)

        if error is not None:
            raise error
        await self._note_now(
            KIND_RESERVE,
            key,
            user,
            reserved_delta=value,
            reason=str(reason or ""),
            ref=request,
        )
        return reservation

    async def commit_reservation(self, reservation_id: str) -> PointsChange:
        """结算预留：总积分与冻结积分同时减少。

        对已结算的预留重复调用是幂等的（不会重复扣分）；对已释放/已过期的
        预留会抛 ``PointsAPIError``。
        """
        request = self._validate_request_id(reservation_id)
        now = self._now_datetime()
        async with self._tx() as data:
            self._expire_locked(data, now)
            record = self._reservations(data).get(request)
            if not isinstance(record, dict):
                raise ReservationNotFoundError(request)

            status = str(record.get("status") or "")
            amount = max(0, coerce_int(record.get("amount")))
            key = str(record.get("user_key") or "")
            if not key:
                raise PointsAPIError(f"预留 {request} 记录已损坏，缺少用户键")
            user = user_record(data, key)
            before = int(user["points"])

            if status == STATUS_COMMITTED:
                return PointsChange(
                    key=key,
                    action="commit",
                    requested=amount,
                    before=before,
                    after=before,
                )
            if status in (STATUS_RELEASED, STATUS_EXPIRED):
                error = PointsAPIError(
                    f"预留 {request} 已{self._status_text(status)}，无法结算"
                )
            else:
                error = None
                user["reserved"] = max(0, int(user["reserved"]) - amount)
                user["points"] = max(0, before - amount)
                user["reserved"] = min(user["reserved"], user["points"])
                record["status"] = STATUS_COMMITTED
                record["committed_at"] = self._iso(now)
                after = int(user["points"])
                self._trim_locked(data)

        if error is not None:
            raise error
        await self._note_now(
            KIND_COMMIT,
            key,
            user,
            delta=-amount,
            reserved_delta=-amount,
            reason=str(record.get("reason") or ""),
            ref=request,
        )
        return PointsChange(
            key=key,
            action="commit",
            requested=amount,
            before=before,
            after=after,
        )

    async def release_reservation(
        self, reservation_id: str, reason: str = ""
    ) -> PointsChange:
        """释放预留：归还冻结积分，总积分不变。

        对已释放/已过期的预留重复调用是幂等的；已结算的预留不能释放。
        """
        request = self._validate_request_id(reservation_id)
        now = self._now_datetime()
        async with self._tx() as data:
            self._expire_locked(data, now)
            record = self._reservations(data).get(request)
            if not isinstance(record, dict):
                raise ReservationNotFoundError(request)

            status = str(record.get("status") or "")
            amount = max(0, coerce_int(record.get("amount")))
            key = str(record.get("user_key") or "")
            if not key:
                raise PointsAPIError(f"预留 {request} 记录已损坏，缺少用户键")
            user = user_record(data, key)
            before = int(user["points"])

            if status in (STATUS_RELEASED, STATUS_EXPIRED):
                return PointsChange(
                    key=key,
                    action="release",
                    requested=amount,
                    before=before,
                    after=before,
                )
            if status == STATUS_COMMITTED:
                error = PointsAPIError(f"预留 {request} 已结算，无法释放")
            else:
                error = None
                user["reserved"] = max(0, int(user["reserved"]) - amount)
                record["status"] = STATUS_RELEASED
                record["released_at"] = self._iso(now)
                record["release_reason"] = str(reason or "")
                self._trim_locked(data)

        if error is not None:
            raise error
        await self._note_now(
            KIND_RELEASE,
            key,
            user,
            reserved_delta=-amount,
            reason=str(reason or ""),
            ref=request,
        )
        return PointsChange(
            key=key,
            action="release",
            requested=amount,
            before=before,
            after=before,
        )

    async def cleanup_expired(self) -> list[str]:
        """立即回收所有过期预留，返回被回收的预留 ID 列表。"""
        now = self._now_datetime()
        async with self._tx() as data:
            expired = self._expire_locked(data, now)
            if expired:
                self._trim_locked(data)
            return expired

    @staticmethod
    def _status_text(status: str) -> str:
        return {
            STATUS_RELEASED: "释放",
            STATUS_EXPIRED: "过期",
            STATUS_COMMITTED: "结算",
        }.get(status, status)

    # ------------------------------------------------------------------
    # 面板统计
    # ------------------------------------------------------------------
    async def get_stats(self) -> dict[str, Any]:
        """供面板概览使用的聚合统计。"""
        data = await self._store.read()
        users = data.get("users") or {}
        total_points = 0
        total_reserved = 0
        for user in users.values():
            if not isinstance(user, dict):
                continue
            total_points += max(0, coerce_int(user.get("points")))
            total_reserved += max(0, coerce_int(user.get("reserved")))
        reservations = data.get("reservations") or {}
        held = sum(
            1
            for record in reservations.values()
            if isinstance(record, dict) and record.get("status") == STATUS_HELD
        )
        links = await self._store.read_links()
        linked = sum(1 for value in (links.get("links") or {}).values() if value)
        return {
            "users": len(users),
            "total_points": total_points,
            "reserved": total_reserved,
            "held_reservations": held,
            "linked_plugins": linked,
        }


def _as_int(value: Any, default: int, *, minimum: int, maximum: int) -> int:
    """尽力把值转成夹在 [minimum, maximum] 内的整数，失败返回 ``default``。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(number, maximum))

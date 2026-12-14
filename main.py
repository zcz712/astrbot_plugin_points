"""积分插件（astrbot_plugin_points）。

作者：涨伥子

功能概览：

- ``/签到`` 每日领取积分（同一自然日仅一次）；
- ``/积分`` 查询总积分、可用积分、冻结积分与签到状态；
- ``/积分明细`` 查看自己的积分流水；
- ``/积分增加|减少|设置`` 管理员调整积分（受冻结预留保护）；
- 对外暴露 ``points_api``（``PointsAPI``，API_VERSION = 2），供其他插件调用；
- 提供「积分中心」独立插件页面：插件链接、配置编辑、预留维护。

积分数据放在 ``data/plugin_data/astrbot_plugin_points/points.json``，链接状态放在
同目录的 ``links.json``，积分流水放在同目录的 ``ledger.db``（SQLite）。首次启动时
会从旧版回声洞插件的 ``echo_cave.json`` 只读迁移 ``users``，旧文件保持不变
（归档由回声洞插件在两边都就绪后执行）。
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Image
from astrbot.api.star import Context, Star

try:  # 正常安装时，AstrBot 以 data.plugins.<插件名>.main 的方式导入
    from .checkin_card import (
        CardData,
        CardRenderError,
        CardSettings,
        find_fonts,
        format_date,
        format_weekday,
        render_card,
    )
    from .ledger import (
        DEFAULT_KEEP_DAYS,
        DEFAULT_KEEP_PER_USER,
        Ledger,
        reason_label,
    )
    from .panel import PanelAPI
    from .points_api import (
        DEFAULT_RESERVATION_TTL,
        PointsAPI,
        PointsAPIError,
        PointsChange,
    )
    from .points_store import (
        DEFAULT_MAX_POINTS,
        PointsStore,
        archive_legacy_file,
        migrate_legacy_users,
        resolve_data_dir,
    )
    from .points_store import (
        PLUGIN_NAME as STORE_PLUGIN_NAME,
    )
except ImportError:  # pragma: no cover - 以顶层模块加载时（例如单元测试）
    import sys as _sys

    _sys.path.insert(0, str(Path(__file__).resolve().parent))
    from checkin_card import (  # type: ignore[no-redef]
        CardData,
        CardRenderError,
        CardSettings,
        find_fonts,
        format_date,
        format_weekday,
        render_card,
    )
    from ledger import (  # type: ignore[no-redef]
        DEFAULT_KEEP_DAYS,
        DEFAULT_KEEP_PER_USER,
        Ledger,
        reason_label,
    )
    from panel import PanelAPI  # type: ignore[no-redef]
    from points_api import (  # type: ignore[no-redef]
        DEFAULT_RESERVATION_TTL,
        PointsAPI,
        PointsAPIError,
        PointsChange,
    )
    from points_store import (  # type: ignore[no-redef]
        DEFAULT_MAX_POINTS,
        PointsStore,
        archive_legacy_file,
        migrate_legacy_users,
        resolve_data_dir,
    )
    from points_store import (
        PLUGIN_NAME as STORE_PLUGIN_NAME,
    )

PLUGIN_NAME = STORE_PLUGIN_NAME

_AMOUNT_SEPARATOR_RE = re.compile(r"[，,_\s]")
# AstrBot 渲染的 @ 提及可能是「@昵称(QQ号)」或 CQ 码
_MENTION_ID_RE = re.compile(r"[\(（]\s*(\d{5,12})\s*[\)）]\s*$")
_CQ_AT_RE = re.compile(r"\[CQ:at,qq=(\d+)\]", re.IGNORECASE)

try:  # 兼容旧版数据目录解析函数的名字
    from astrbot.core.utils.astrbot_path import (  # noqa: F401
        get_astrbot_data_path,
    )
except ImportError:  # pragma: no cover
    get_astrbot_data_path = None


def _resolve_data_dir() -> Path:
    """返回插件数据目录；保留为模块级函数，便于测试替换。"""
    return resolve_data_dir()


class PointsPlugin(Star):
    """积分插件主类。"""

    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context, config)
        self.config: dict[str, Any] = config if config is not None else {}
        self._data_dir = _resolve_data_dir()
        self._data_dir.mkdir(parents=True, exist_ok=True)
        self._store = PointsStore(self._data_dir / "points.json")
        self._ledger = Ledger(self._data_dir / "ledger.db")
        self._ledger_pruned_day = ""
        self.points_api = PointsAPI(
            self._store,
            max_points=self._cfg_int("max_points", DEFAULT_MAX_POINTS),
            default_ttl=self._cfg_int(
                "reservation_ttl_seconds", DEFAULT_RESERVATION_TTL, minimum=1
            ),
            checkin_points=self._cfg_int("checkin_points", 10),
            default_platform=self._default_qq_platform(),
            ledger=self._ledger,
            today=self._today,
            now=self._now,
        )
        self._expiry_task: asyncio.Task[None] | None = None
        self.panel = PanelAPI(self)
        self._register_web_apis()

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    @property
    def store(self) -> PointsStore:
        """数据仓库（供面板与测试访问）。"""
        return self._store

    @property
    def ledger(self) -> Ledger:
        """积分流水仓库（供面板访问）。"""
        return self._ledger

    async def initialize(self) -> None:
        """迁移旧数据、同步配置并启动预留过期回收任务。"""
        self._data_dir.mkdir(parents=True, exist_ok=True)
        self._sync_api_config()
        try:
            migrated = await migrate_legacy_users(self._store, self._data_dir)
            if migrated:
                logger.info("积分：首次启动迁移了 %s 个旧用户。", migrated)
            archive_legacy_file(self._data_dir)
            if self._store.path.exists():
                # 触发一次读改写，把旧版 @昵称(QQ) 伪用户在启动时合并落盘
                async with self._store.transaction():
                    pass
        except OSError:
            # 数据文件暂时读不到时跳过启动阶段工作，不让插件加载失败；
            # 后续指令与过期回收会在读取恢复后正常工作。
            logger.exception("积分：启动阶段读取数据文件失败，跳过迁移/合并。")
        if self._expiry_task is None or self._expiry_task.done():
            self._expiry_task = asyncio.create_task(self._expiry_loop())
        card_settings = self._card_settings()
        if card_settings.enabled:
            try:
                fonts = find_fonts(card_settings.font_path)
                logger.info("积分：签到卡片使用字体：%s", fonts.label)
            except CardRenderError as exc:
                logger.warning("积分：签到卡片不可用：%s", exc)
        logger.info("积分插件已加载，数据目录：%s", self._data_dir)

    async def terminate(self) -> None:
        """取消后台任务。"""
        if self._expiry_task is not None:
            self._expiry_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._expiry_task
            self._expiry_task = None
        logger.info("积分插件已卸载。")

    async def _expiry_loop(self) -> None:
        """每 60 秒回收一次过期预留，每天清理一次过期流水。"""
        while True:
            try:
                await asyncio.sleep(60)
                expired = await self.points_api.cleanup_expired()
                if expired:
                    logger.info("积分：已回收 %s 条过期预留。", len(expired))
                await self._prune_ledger_daily()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("积分：回收过期预留失败，稍后重试。")

    async def _prune_ledger_daily(self, *, force: bool = False) -> int:
        """按配置清理流水，同一天只执行一次；返回删除条数。"""
        today = self._today()
        if not force and self._ledger_pruned_day == today:
            return 0
        self._ledger_pruned_day = today
        removed = await self._ledger.prune(
            keep_days=self._cfg_int("ledger_keep_days", DEFAULT_KEEP_DAYS, minimum=1),
            keep_per_user=self._cfg_int(
                "ledger_keep_per_user", DEFAULT_KEEP_PER_USER, minimum=10
            ),
        )
        if removed:
            logger.info("积分：已清理 %s 条过期流水。", removed)
        return removed

    # ------------------------------------------------------------------
    # 配置读取
    # ------------------------------------------------------------------
    def _cfg_int(self, key: str, default: int, minimum: int = 0) -> int:
        try:
            value = int(self.config.get(key, default))
        except (TypeError, ValueError):
            value = default
        return max(minimum, value)

    def _checkin_points(self) -> int:
        return self._cfg_int("checkin_points", 10)

    def _max_points(self) -> int:
        return self._cfg_int("max_points", DEFAULT_MAX_POINTS)

    def _default_ttl(self) -> int:
        return self._cfg_int(
            "reservation_ttl_seconds", DEFAULT_RESERVATION_TTL, minimum=1
        )

    def _default_qq_platform(self) -> str:
        """返回 QQ（aiocqhttp 类型）适配器实例的 ID，作为裸 QQ 号的默认平台。

        实例 ID 由用户配置决定（可能是 ``default`` 等），不能写死
        ``aiocqhttp``；找不到 QQ 适配器时回退到类型名。
        """
        try:
            instances = self.context.platform_manager.get_insts()
        except Exception:
            return "aiocqhttp"
        for instance in instances:
            try:
                meta = instance.meta()
            except Exception:
                continue
            if getattr(meta, "name", "") == "aiocqhttp":
                return str(getattr(meta, "id", "") or "aiocqhttp")
        return "aiocqhttp"

    def _sync_api_config(self) -> None:
        self.points_api.update_limits(
            max_points=self._max_points(),
            checkin_points=self._checkin_points(),
            default_ttl=self._default_ttl(),
            default_platform=self._default_qq_platform(),
        )

    def _tz(self) -> tzinfo:
        name = str(self.config.get("timezone") or "").strip()
        local_tz = datetime.now().astimezone().tzinfo or timezone.utc
        if not name:
            return local_tz
        try:
            return ZoneInfo(name)
        except Exception:
            if getattr(self, "_tz_warned", None) != name:
                self._tz_warned = name
                logger.warning(
                    "积分：时区 %s 无法解析，已回退到系统时区。"
                    "Windows 部署可安装 tzdata 后使用 IANA 时区名。",
                    name,
                )
            return local_tz

    def _now(self) -> datetime:
        return datetime.now(self._tz())

    def _today(self) -> str:
        return self._now().strftime("%Y-%m-%d")

    def _command_prefix(self) -> str:
        try:
            prefixes = self.context.get_config().get("wake_prefix") or []
        except Exception:
            return "/"
        for prefix in prefixes:
            if isinstance(prefix, str) and prefix:
                return prefix
        return "/"

    # ------------------------------------------------------------------
    # 通用工具
    # ------------------------------------------------------------------
    @staticmethod
    def _user_key(event: AstrMessageEvent) -> str:
        platform = event.get_platform_id() or event.get_platform_name()
        return f"{platform}:{event.get_sender_id()}"

    @staticmethod
    def _is_admin(event: AstrMessageEvent) -> bool:
        try:
            return bool(event.is_admin())
        except Exception:  # pragma: no cover
            return str(getattr(event, "role", "")).lower() == "admin"

    @staticmethod
    def _payload(event: AstrMessageEvent, names: tuple[str, ...]) -> str:
        text = (event.message_str or "").lstrip()
        for name in sorted(names, key=len, reverse=True):
            if text == name:
                return ""
            if text.startswith(name):
                rest = text[len(name) :]
                if rest[:1].isspace():
                    return rest.strip()
        return ""

    @staticmethod
    def _parse_amount(token: str, maximum: int) -> int | None:
        cleaned = _AMOUNT_SEPARATOR_RE.sub("", token.strip().lstrip("+"))
        if not cleaned.isdigit():
            return None
        value = int(cleaned)
        return value if 0 <= value <= maximum else None

    def _resolve_target_key(self, event: AstrMessageEvent, token: str) -> str | None:
        raw = token.strip()
        platform = event.get_platform_id() or event.get_platform_name()
        stripped = raw.lstrip("@＠").strip()
        if not stripped or stripped in {"我", "自己", "me", "self"}:
            return self._user_key(event)

        token = stripped.replace("：", ":")

        # CQ 码形式：[CQ:at,qq=123456]
        cq_match = _CQ_AT_RE.search(token)
        if cq_match:
            return f"{platform}:{cq_match.group(1)}"

        # 「平台:号码」形式，允许号码部分带 @昵称(QQ号)
        if ":" in token:
            platform_name, _, uid = token.partition(":")
            platform_name, uid = platform_name.strip(), uid.strip()
            if not platform_name or not uid:
                return None
            mention_match = _MENTION_ID_RE.search(uid)
            if mention_match:
                uid = mention_match.group(1)
            return f"{platform_name}:{uid}"

        # AstrBot 常见渲染形式：@昵称(123456) / 昵称(123456)
        mention_match = _MENTION_ID_RE.search(token)
        if mention_match:
            return f"{platform}:{mention_match.group(1)}"

        # 纯数字：@123456 或 123456
        if token.isdigit():
            return f"{platform}:{token}"

        # 仅写了 @昵称：从消息链的 At 组件里取真实 QQ 号
        if raw.startswith(("@", "＠")):
            mentioned = self._mention_target(event, token)
            return f"{platform}:{mentioned}" if mentioned else None

        # 非 QQ 平台允许非数字 ID；QQ 平台的 ID 必须是数字，避免造出伪用户
        if self._event_is_qq(event):
            return None
        return f"{platform}:{token}"

    @staticmethod
    def _event_is_qq(event: AstrMessageEvent) -> bool:
        """消息是否来自 QQ（aiocqhttp 类型）平台。

        用适配器类型名判断而不是实例 ID：实例 ID 随部署而异（如 ``default``）。
        """
        try:
            return event.get_platform_name() == "aiocqhttp"
        except Exception:  # pragma: no cover - 桩事件可能未实现
            return False

    @staticmethod
    def _mention_ids(event: AstrMessageEvent) -> list[tuple[str, str]]:
        """从消息链里提取 (QQ号, 昵称) 列表。"""
        try:
            components = event.get_messages()
        except Exception:
            return []
        mentions: list[tuple[str, str]] = []
        for component in components or []:
            kind = type(component).__name__
            if kind not in ("At", "AtAll") and not kind.endswith("At"):
                continue
            qq = getattr(component, "qq", None)
            if qq is None or str(qq).lower() == "all":
                continue
            name = str(getattr(component, "name", "") or "").strip()
            mentions.append((str(qq), name))
        return mentions

    def _mention_target(self, event: AstrMessageEvent, name: str) -> str | None:
        mentions = self._mention_ids(event)
        if not mentions:
            return None
        for qq, mention_name in mentions:
            if mention_name and (
                mention_name == name
                or mention_name in name
                or name in mention_name
            ):
                return qq
        if len(mentions) == 1 and not mentions[0][1]:
            return mentions[0][0]
        return None

    def _target_label(self, event: AstrMessageEvent, key: str) -> str:
        if key == self._user_key(event):
            return "你"
        platform, _, uid = key.partition(":")
        current = event.get_platform_id() or event.get_platform_name()
        if platform == self._default_qq_platform():
            return f"QQ {uid}"
        if platform == current:
            return f"用户 {uid}"
        return f"用户 {uid}（{platform}）"

    def resolve_target_key(
        self, event: AstrMessageEvent, token: str
    ) -> str | None:
        """把指令里的目标片段（QQ 号 / @昵称(QQ号) / CQ 码 / At 组件）解析为用户键。

        公开给同作者的其他插件（如收藏集抽卡的转赠）复用；无法识别时返回
        ``None``，不会凭空造出伪用户。
        """
        return self._resolve_target_key(event, token)

    # ------------------------------------------------------------------
    # 签到
    # ------------------------------------------------------------------
    def _card_settings(self) -> CardSettings:
        """解析签到卡片配置；配置里没有该分组时用默认值（启用）。"""
        return CardSettings.from_config(self.config, self._data_dir)

    def _build_card_data(
        self,
        event: AstrMessageEvent,
        *,
        points: int,
        streak: int,
        total_checkin: int,
        awarded: int,
        reserved: int,
        available: int,
    ) -> CardData:
        """把用户数据与当前时间组装成卡片渲染输入。"""
        try:
            name = event.get_sender_name() or ""
        except Exception:  # pragma: no cover - 桩事件未实现时兜底
            name = ""
        now = self._now()
        return CardData(
            name=name,
            date_text=format_date(now.date()),
            weekday_text=format_weekday(now.date()),
            streak=streak,
            total=total_checkin,
            points=points,
            awarded=awarded,
            reserved=reserved,
            available=available,
        )

    async def _render_card_image(
        self, data: CardData, settings: CardSettings
    ) -> bytes:
        """在线程里渲染卡片，避免阻塞事件循环。"""
        return await asyncio.to_thread(render_card, data, settings)

    @filter.command("签到", alias={"打卡"})
    async def cmd_checkin(self, event: AstrMessageEvent):
        """每日签到，领取积分。"""
        self._sync_api_config()
        try:
            result = await self.points_api.checkin(
                self._user_key(event), actor=self._user_key(event)
            )
        except OSError:
            logger.exception("积分：签到时读取数据文件失败。")
            yield event.plain_result("积分数据暂时无法读取，请稍后再试。")
            return
        if result.already_checked_in:
            yield event.plain_result(
                f"今天已经签到过啦～\n"
                f"当前积分：{result.points}\n"
                f"连续签到：{result.streak} 天\n"
                f"明天再来吧！"
            )
            return

        lines = [
            f"✅ 签到成功，获得 {result.awarded} 积分！",
            f"当前积分：{result.points}",
            f"连续签到：{result.streak} 天",
        ]
        if result.reserved:
            lines.append(f"其中冻结：{result.reserved}（可用 {result.available}）")
        lines.append("明天再来就能继续累计连续签到啦！")

        settings = self._card_settings()
        if settings.enabled:
            data = self._build_card_data(
                event,
                points=result.points,
                streak=result.streak,
                total_checkin=result.total_checkin,
                awarded=result.awarded,
                reserved=result.reserved,
                available=result.available,
            )
            try:
                image = await self._render_card_image(data, settings)
            except Exception:
                logger.exception("积分：签到卡片渲染失败，本次回退为文字回复。")
                image = None
            if image is not None:
                yield event.chain_result([Image.fromBytes(image)])
                return
        yield event.plain_result("\n".join(lines))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("签到卡片预览", alias={"卡片预览"})
    async def cmd_checkin_card_preview(self, event: AstrMessageEvent):
        """用当前真实数据预览签到卡片，不消耗今天的签到。"""
        if not self._is_admin(event):
            yield event.plain_result("只有管理员才能预览签到卡片。")
            return
        self._sync_api_config()
        try:
            profile = await self.points_api.get_profile(self._user_key(event))
        except OSError:
            logger.exception("积分：预览时读取数据文件失败。")
            yield event.plain_result("积分数据暂时无法读取，请稍后再试。")
            return
        settings = self._card_settings()
        data = self._build_card_data(
            event,
            points=profile["points"],
            streak=profile["streak"],
            total_checkin=profile["total_checkin"],
            awarded=self._checkin_points(),
            reserved=profile["reserved"],
            available=profile["available"],
        )
        try:
            image = await self._render_card_image(data, settings)
        except CardRenderError as exc:
            yield event.plain_result(f"签到卡片渲染失败：{exc}")
            return
        except Exception:
            logger.exception("积分：签到卡片预览渲染失败。")
            yield event.plain_result("签到卡片渲染失败，请查看 AstrBot 日志。")
            return
        yield event.chain_result([Image.fromBytes(image)])

    # ------------------------------------------------------------------
    # 积分查询
    # ------------------------------------------------------------------
    @filter.command("积分", alias={"我的积分", "查询积分"})
    async def cmd_points(self, event: AstrMessageEvent):
        """查询自己的积分与今日签到状态。"""
        self._sync_api_config()
        try:
            profile = await self.points_api.get_profile(self._user_key(event))
        except OSError:
            logger.exception("积分：查询时读取数据文件失败。")
            yield event.plain_result("积分数据暂时无法读取，请稍后再试。")
            return
        lines = [
            f"💰 我的积分：{profile['points']}",
            f"可用积分：{profile['available']}",
        ]
        if profile["reserved"]:
            lines.append(f"冻结积分：{profile['reserved']}（投稿结算中）")
        lines.extend(
            [
                f"今日签到：{'已签到 ✅' if profile['checked_in_today'] else '未签到'}",
                f"连续签到：{profile['streak']} 天",
                f"累计签到：{profile['total_checkin']} 次",
            ]
        )
        if not profile["checked_in_today"]:
            lines.append(
                f"发送「{self._command_prefix()}签到」领取 "
                f"{self._checkin_points()} 积分。"
            )
        yield event.plain_result("\n".join(lines))

    LEDGER_PAGE_SIZE = 10

    @filter.command("积分明细", alias={"积分流水", "我的明细"})
    async def cmd_ledger(self, event: AstrMessageEvent):
        """查看自己的积分流水（最近收支记录）。"""
        payload = self._payload(event, ("积分明细", "积分流水", "我的明细"))
        tokens = payload.split()
        page = 1
        for token in tokens:
            if token.isdigit() and int(token) > 0:
                page = int(token)
                break
        try:
            data = await self._ledger.list(
                key=self._user_key(event), page=page, page_size=self.LEDGER_PAGE_SIZE
            )
        except Exception:
            logger.exception("积分：读取积分流水失败。")
            yield event.plain_result("积分流水暂时无法读取，请稍后再试。")
            return
        if not data["items"]:
            yield event.plain_result(
                "还没有积分流水～\n签到、投稿、抽卡等变动都会记录在这里。"
            )
            return

        lines = [
            f"🧾 我的积分流水（共 {data['total']} 条，"
            f"第 {data['page']}/{data['total_pages']} 页）"
        ]
        for entry in data["items"]:
            moment = entry["created_at"] or ""
            # ISO 时间去掉年份与秒：12-09 14:20
            when = moment[5:16].replace("T", " ")
            change = entry["delta"]
            frozen = entry["reserved_delta"]
            if change:
                amount_text = f"{change:+d}"
            elif frozen:
                amount_text = f"冻结 {frozen:+d}"
            else:
                amount_text = "无变化"
            why = reason_label(entry.get("reason"))
            why_text = f"（{why}）" if why else ""
            lines.append(
                f"{when} {entry['kind_label']}{why_text} {amount_text} "
                f"→ 积分 {entry['points_after']}（可用 {entry['available_after']}）"
            )
        if data["total_pages"] > 1:
            lines.append(f"翻页：{self._command_prefix()}积分明细 页码")
        yield event.plain_result("\n".join(lines))

    # ------------------------------------------------------------------
    # 管理：调整积分
    # ------------------------------------------------------------------
    _POINTS_COMMANDS = {
        "add": ("积分增加", "增加积分", "加积分"),
        "reduce": ("积分减少", "减少积分", "减积分"),
        "set": ("积分设置", "设置积分", "设积分"),
    }

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("积分增加", alias={"增加积分", "加积分"})
    async def cmd_points_add(self, event: AstrMessageEvent):
        """给指定 QQ 号增加积分；不填 QQ 号时默认给自己。"""
        yield event.plain_result(await self._change_points(event, "add"))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("积分减少", alias={"减少积分", "减积分"})
    async def cmd_points_reduce(self, event: AstrMessageEvent):
        """给指定 QQ 号减少积分；不填 QQ 号时默认给自己。"""
        yield event.plain_result(await self._change_points(event, "reduce"))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("积分设置", alias={"设置积分", "设积分"})
    async def cmd_points_set(self, event: AstrMessageEvent):
        """把指定 QQ 号的积分设置为指定值；不填 QQ 号时默认给自己。"""
        yield event.plain_result(await self._change_points(event, "set"))

    async def _change_points(self, event: AstrMessageEvent, mode: str) -> str:
        if not self._is_admin(event):
            return "只有管理员才能调整积分。"
        self._sync_api_config()
        maximum = self.points_api.max_points

        payload = self._payload(event, self._POINTS_COMMANDS[mode])
        tokens = payload.split()
        if not tokens:
            return self._points_usage(mode)

        raw_amount = tokens[0].strip().lstrip("+")
        amount = self._parse_amount(raw_amount, maximum)
        if amount is None:
            if _AMOUNT_SEPARATOR_RE.sub("", raw_amount).lstrip("+").isdigit():
                return f"数量不能超过 {maximum}。"
            return self._points_usage(mode)

        target_key = self._resolve_target_key(
            event, tokens[1] if len(tokens) > 1 else ""
        )
        if target_key is None:
            return (
                "QQ 号格式不正确，可以是数字或「平台:号码」，"
                f"例如 {self._command_prefix()}积分增加 10 123456。"
            )

        try:
            if mode == "add":
                change = await self.points_api.add_points(
                    target_key,
                    amount,
                    reason="admin_command",
                    actor=self._user_key(event),
                )
            elif mode == "reduce":
                change = await self.points_api.reduce_points(
                    target_key,
                    amount,
                    reason="admin_command",
                    actor=self._user_key(event),
                )
            else:
                change = await self.points_api.set_points(
                    target_key,
                    amount,
                    reason="admin_command",
                    actor=self._user_key(event),
                )
        except PointsAPIError as exc:
            return f"调整积分失败：{exc}"
        except OSError:
            logger.exception("积分：调整积分时读写数据文件失败。")
            return "积分数据暂时无法读写，请稍后再试。"

        return self._format_change(event, mode, amount, change, maximum)

    def _format_change(
        self,
        event: AstrMessageEvent,
        mode: str,
        amount: int,
        change: PointsChange,
        maximum: int,
    ) -> str:
        before, after = change.before, change.after
        label = self._target_label(event, change.key)
        if mode == "add":
            note = f"（积分上限 {maximum}）" if before + amount > maximum else ""
            return f"✅ 已为「{label}」增加 {amount} 积分：{before} → {after}{note}"
        if mode == "reduce":
            note = "（只扣可用积分）" if before - amount < after else ""
            return f"✅ 已为「{label}」减少 {amount} 积分：{before} → {after}{note}"
        return f"✅ 已将「{label}」的积分设置为 {amount}：{before} → {after}"

    def _points_usage(self, mode: str) -> str:
        prefix = self._command_prefix()
        name = {"add": "积分增加", "reduce": "积分减少", "set": "积分设置"}[mode]
        return (
            f"用法：{prefix}{name} <数量> [QQ号]\n"
            "不填 QQ 号时，默认修改你自己的积分。\n"
            f"数量范围 0-{self.points_api.max_points}。"
        )

    # ------------------------------------------------------------------
    # Web API 注册
    # ------------------------------------------------------------------
    def _register_web_apis(self) -> None:
        register = getattr(self.context, "register_web_api", None)
        if register is None:
            return
        routes = (
            (
                f"/{PLUGIN_NAME}/overview",
                self.panel.handle_overview,
                ["GET"],
                "积分概览",
            ),
            (
                f"/{PLUGIN_NAME}/plugins",
                self.panel.handle_plugins,
                ["GET"],
                "检测到的插件与链接状态",
            ),
            (
                f"/{PLUGIN_NAME}/plugins/link",
                self.panel.handle_link,
                ["POST"],
                "开关插件链接",
            ),
            (
                f"/{PLUGIN_NAME}/plugins/<name>/config",
                self.panel.handle_config_get,
                ["GET"],
                "读取插件配置",
            ),
            (
                f"/{PLUGIN_NAME}/plugins/<name>/config",
                self.panel.handle_config_post,
                ["POST"],
                "保存插件配置",
            ),
            (
                f"/{PLUGIN_NAME}/reservations",
                self.panel.handle_reservations,
                ["GET"],
                "预留列表",
            ),
            (
                f"/{PLUGIN_NAME}/reservations/cleanup",
                self.panel.handle_cleanup,
                ["POST"],
                "清理过期预留",
            ),
            (
                f"/{PLUGIN_NAME}/reservations/<reservation_id>/release",
                self.panel.handle_release,
                ["POST"],
                "手动释放预留",
            ),
            (
                f"/{PLUGIN_NAME}/users",
                self.panel.handle_users,
                ["GET"],
                "用户积分列表",
            ),
            (
                f"/{PLUGIN_NAME}/users/adjust",
                self.panel.handle_user_adjust,
                ["POST"],
                "调整用户积分",
            ),
            (
                f"/{PLUGIN_NAME}/users/checkin-reset",
                self.panel.handle_user_checkin_reset,
                ["POST"],
                "重置用户签到状态（调试用）",
            ),
            (
                f"/{PLUGIN_NAME}/ledger",
                self.panel.handle_ledger,
                ["GET"],
                "积分流水",
            ),
            (
                f"/{PLUGIN_NAME}/settings",
                self.panel.handle_settings_get,
                ["GET"],
                "积分中心自身设置",
            ),
            (
                f"/{PLUGIN_NAME}/settings",
                self.panel.handle_settings_post,
                ["POST"],
                "保存积分中心自身设置",
            ),
            (
                f"/{PLUGIN_NAME}/settings/card-backgrounds",
                self.panel.handle_card_backgrounds_get,
                ["GET"],
                "签到卡片背景图列表",
            ),
            (
                f"/{PLUGIN_NAME}/settings/card-backgrounds/image",
                self.panel.handle_card_background_image,
                ["GET"],
                "签到卡片背景图内容",
            ),
            (
                f"/{PLUGIN_NAME}/settings/card-backgrounds/upload",
                self.panel.handle_card_background_upload,
                ["POST"],
                "上传签到卡片背景图",
            ),
            (
                f"/{PLUGIN_NAME}/settings/card-backgrounds/upload-boarding",
                self.panel.handle_card_boarding_background_upload,
                ["POST"],
                "上传登机牌背景图",
            ),
            (
                f"/{PLUGIN_NAME}/settings/card-backgrounds/delete",
                self.panel.handle_card_background_delete,
                ["POST"],
                "删除签到卡片背景图",
            ),
            (
                f"/{PLUGIN_NAME}/echo/status",
                self.panel.handle_echo_status,
                ["GET"],
                "回声洞管理状态",
            ),
            (
                f"/{PLUGIN_NAME}/echo/list",
                self.panel.handle_echo_list,
                ["GET"],
                "回声洞列表",
            ),
            (
                f"/{PLUGIN_NAME}/echo/create",
                self.panel.handle_echo_create,
                ["POST"],
                "直接添加回声",
            ),
            (
                f"/{PLUGIN_NAME}/echo/<echo_id>/review",
                self.panel.handle_echo_review,
                ["POST"],
                "审核回声",
            ),
            (
                f"/{PLUGIN_NAME}/echo/<echo_id>/update",
                self.panel.handle_echo_update,
                ["POST"],
                "编辑回声",
            ),
            (
                f"/{PLUGIN_NAME}/echo/<echo_id>/delete",
                self.panel.handle_echo_delete,
                ["POST"],
                "删除回声",
            ),
            # ---- 收藏集抽卡管理（代理 gacha_admin_api） ----
            (
                f"/{PLUGIN_NAME}/gacha/status",
                self.panel.handle_gacha_status,
                ["GET"],
                "收藏集抽卡管理状态",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/pools",
                self.panel.handle_gacha_pools_get,
                ["GET"],
                "卡池列表",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/pools",
                self.panel.handle_gacha_pools_post,
                ["POST"],
                "新建卡池",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/pools/<pool_id>",
                self.panel.handle_gacha_pool_post,
                ["POST"],
                "编辑卡池",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/pools/<pool_id>/delete",
                self.panel.handle_gacha_pool_delete,
                ["POST"],
                "删除卡池",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/pools/<pool_id>/rarities",
                self.panel.handle_gacha_rarities_get,
                ["GET"],
                "稀有度列表",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/pools/<pool_id>/rarities",
                self.panel.handle_gacha_rarities_post,
                ["POST"],
                "整体替换稀有度",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/pools/<pool_id>/items",
                self.panel.handle_gacha_items_get,
                ["GET"],
                "藏品列表",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/pools/<pool_id>/items",
                self.panel.handle_gacha_items_post,
                ["POST"],
                "新建藏品",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/pools/<pool_id>/upload",
                self.panel.handle_gacha_upload,
                ["POST"],
                "上传藏品图片",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/items/<item_id>",
                self.panel.handle_gacha_item_post,
                ["POST"],
                "编辑藏品",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/items/<item_id>/delete",
                self.panel.handle_gacha_item_delete,
                ["POST"],
                "删除藏品",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/items/<item_id>/image",
                self.panel.handle_gacha_item_image,
                ["GET"],
                "藏品图片",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/packs",
                self.panel.handle_gacha_packs_get,
                ["GET"],
                "待导入目录列表",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/import",
                self.panel.handle_gacha_import_post,
                ["POST"],
                "导入待导入目录",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/import-zip",
                self.panel.handle_gacha_import_zip,
                ["POST"],
                "上传 zip 解压到待导入目录",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/images/compress",
                self.panel.handle_gacha_compress_images,
                ["POST"],
                "压缩库内全部藏品图片",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/users",
                self.panel.handle_gacha_users_get,
                ["GET"],
                "抽卡用户搜索",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/user",
                self.panel.handle_gacha_user_get,
                ["GET"],
                "抽卡用户详情",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/user/grant",
                self.panel.handle_gacha_user_grant,
                ["POST"],
                "发放藏品",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/user/revoke",
                self.panel.handle_gacha_user_revoke,
                ["POST"],
                "回收藏品",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/user/block",
                self.panel.handle_gacha_user_block,
                ["POST"],
                "禁抽开关",
            ),
            (
                f"/{PLUGIN_NAME}/gacha/user/clear",
                self.panel.handle_gacha_user_clear,
                ["POST"],
                "清空藏品",
            ),
        )
        for route, handler, methods, desc in routes:
            try:
                register(route, handler, methods, desc)
            except Exception:
                logger.exception("积分：注册 Web API 失败：%s", route)


def get_points_api(context: Context) -> PointsAPI | None:
    """从 AstrBot 的 Context 取出积分接口。

    其他插件也可以自行取::

        meta = context.get_registered_star("astrbot_plugin_points")
        api = meta.star_cls.points_api if meta and meta.star_cls else None
    """
    try:
        metadata = context.get_registered_star(PLUGIN_NAME)
    except Exception:
        return None
    if metadata is None or getattr(metadata, "activated", True) is False:
        return None
    star = getattr(metadata, "star_cls", None)
    if star is None:
        return None
    return getattr(star, "points_api", None)

"""积分插件的数据存储（points.json / links.json）。

设计要点：

- 不使用内存缓存，每次操作都从磁盘读取最新内容；
- 写入使用「同目录临时文件 + ``os.replace``」原子替换，并 ``fsync`` 落盘；
- 同一进程内用 ``asyncio.Lock`` 串行化读改写，避免并发覆盖；
- 数据文件损坏时改名隔离为 ``*.broken-<时间戳>``，然后用空数据启动。

数据结构（``points.json``）::

    {
        "schema_version": 1,
        "users": {
            "aiocqhttp:123456": {
                "points": 120,
                "reserved": 30,
                "last_checkin": "2026-12-07",
                "streak": 3,
                "total_checkin": 12
            }
        },
        "reservations": {
            "echo-9f2c...": {
                "user_key": "aiocqhttp:123456",
                "amount": 30,
                "status": "held",
                "reason": "echo_submit",
                "created_at": "2026-12-07T10:00:00+08:00",
                "expires_at": "2026-12-07T10:10:00+08:00"
            }
        }
    }

``links.json`` 只保存「插件名 → 是否已链接」::

    {"schema_version": 1, "links": {"astrbot_plugin_echo_chamber": true}}

链接状态单独放一个文件，避免动态插件名污染插件配置 schema。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from astrbot.api import logger

PLUGIN_NAME = "astrbot_plugin_points"
DATA_FILE_NAME = "points.json"
LINKS_FILE_NAME = "links.json"
SCHEMA_VERSION = 1

DEFAULT_MAX_POINTS = 1_000_000
MAX_USER_ID_LENGTH = 64
# 只保留最近 N 条终态预留记录，避免 points.json 无限增长
MAX_TERMINAL_RESERVATIONS = 500

RESERVATION_STATUSES = ("held", "committed", "released", "expired")

# v1.0.2 及之前，管理员用 @昵称 指定目标时可能把「昵称(QQ)」整体当成用户 ID，
# 生成 `<平台>:昵称(123456)` 这类伪用户（平台前缀随适配器而定，如 aiocqhttp /
# default）。加载时把它们合并回 `<平台>:123456`；真实 QQ 号一定是纯数字，
# 不会与昵称括号形式冲突。
_MENTION_USER_KEY_RE = re.compile(
    r"^(?P<platform>[^:]+):(?P<name>.*?)[\(（](?P<uid>\d{5,12})[\)）]$"
)


def resolve_data_dir() -> Path:
    """返回插件数据目录 ``data/plugin_data/astrbot_plugin_points``。"""
    try:
        from astrbot.core.utils.astrbot_path import get_astrbot_data_path
    except ImportError:  # pragma: no cover - 仅用于脱离 AstrBot 的单元测试
        root = Path("data")
    else:
        root = Path(get_astrbot_data_path())
    return root / "plugin_data" / PLUGIN_NAME


def coerce_int(value: Any, default: int = 0) -> int:
    """尽力把任意值转换为整数，失败时返回 ``default``。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def validate_user_id(user_id: str) -> None:
    """校验用户 ID 片段，拒绝空值、过长值、空白与控制字符。"""
    try:
        from .reservations import PointsAPIError
    except ImportError:  # pragma: no cover - 以顶层模块加载时（单元测试）
        from reservations import PointsAPIError

    if not user_id:
        raise PointsAPIError("user_id 不能为空")
    if len(user_id) > MAX_USER_ID_LENGTH:
        raise PointsAPIError(f"user_id 不能超过 {MAX_USER_ID_LENGTH} 个字符")
    if any(char.isspace() for char in user_id) or any(
        ord(char) < 32 for char in user_id
    ):
        raise PointsAPIError("user_id 不能包含空白或控制字符")


def user_record(data: dict[str, Any], key: str) -> dict[str, Any]:
    """取出并规范化某个用户的积分记录（就地修改并返回）。

    保证记录至少包含 ``points`` / ``reserved`` / ``last_checkin`` /
    ``streak`` / ``total_checkin`` 字段，并维持 ``0 <= reserved <= points``。
    """
    users = data.setdefault("users", {})
    if not isinstance(users, dict):
        users = {}
        data["users"] = users

    user = users.get(key)
    if not isinstance(user, dict):
        user = {}
        users[key] = user

    user["points"] = max(0, coerce_int(user.get("points")))
    user["reserved"] = max(0, coerce_int(user.get("reserved")))
    user["streak"] = max(0, coerce_int(user.get("streak")))
    user["total_checkin"] = max(0, coerce_int(user.get("total_checkin")))
    if not isinstance(user.get("last_checkin"), str):
        user["last_checkin"] = ""
    # 不变式：冻结积分不能超过总积分
    user["reserved"] = min(user["reserved"], user["points"])
    return user


def _trim_reservations(data: dict[str, Any]) -> None:
    """只保留最近若干条终态预留，held 记录永不清理。"""
    reservations = data.get("reservations")
    if not isinstance(reservations, dict):
        data["reservations"] = {}
        return

    terminal = [
        (rid, rec)
        for rid, rec in reservations.items()
        if isinstance(rec, dict) and rec.get("status") != "held"
    ]
    if len(terminal) <= MAX_TERMINAL_RESERVATIONS:
        return

    terminal.sort(key=lambda item: str(item[1].get("created_at") or ""), reverse=True)
    for rid, _ in terminal[MAX_TERMINAL_RESERVATIONS:]:
        reservations.pop(rid, None)


def _normalize_reservations(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, Any] = {}
    for rid, record in raw.items():
        if not isinstance(record, dict):
            continue
        status = str(record.get("status") or "")
        if status not in RESERVATION_STATUSES:
            continue
        cleaned[str(rid)] = dict(record)
    return cleaned


def _repair_mention_user_keys(data: dict[str, Any]) -> int:
    """把旧版 @昵称(QQ) 误生成的伪用户合并回真实 QQ 号。

    兼容任意平台前缀（如 ``aiocqhttp:`` / ``default:``）；真实 QQ 号一定是
    纯数字，不会与昵称括号形式冲突。
    """
    users = data.get("users")
    if not isinstance(users, dict):
        return 0

    renames: dict[str, str] = {}
    for old_key in list(users):
        match = _MENTION_USER_KEY_RE.match(str(old_key))
        if not match:
            continue
        new_key = f"{match.group('platform')}:{match.group('uid')}"
        if new_key == old_key:
            continue
        fake = users.pop(old_key)
        if not isinstance(fake, dict):
            continue
        target = user_record(data, new_key)
        target["points"] = min(
            DEFAULT_MAX_POINTS,
            int(target["points"]) + max(0, coerce_int(fake.get("points"))),
        )
        target["reserved"] = min(
            target["points"],
            int(target["reserved"]) + max(0, coerce_int(fake.get("reserved"))),
        )
        target["streak"] = max(
            int(target["streak"]), max(0, coerce_int(fake.get("streak")))
        )
        target["total_checkin"] += max(0, coerce_int(fake.get("total_checkin")))
        last_checkin = fake.get("last_checkin")
        if isinstance(last_checkin, str) and last_checkin:
            target["last_checkin"] = max(target["last_checkin"], last_checkin)
        renames[str(old_key)] = new_key

    if not renames:
        return 0

    reservations = data.get("reservations")
    if isinstance(reservations, dict):
        for record in reservations.values():
            if not isinstance(record, dict):
                continue
            user_key = record.get("user_key")
            if user_key in renames:
                record["user_key"] = renames[user_key]

    logger.warning(
        "积分：已合并 %s 个由「@昵称(QQ)」误生成的用户记录。", len(renames)
    )
    return len(renames)


class PointsStore:
    """``points.json`` 与 ``links.json`` 的读写入口。"""

    def __init__(self, path: Path, links_path: Path | None = None) -> None:
        self._path = Path(path)
        self._links_path = (
            Path(links_path)
            if links_path is not None
            else self._path.with_name(LINKS_FILE_NAME)
        )
        self._lock = asyncio.Lock()
        self._links_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # 路径
    # ------------------------------------------------------------------
    @property
    def path(self) -> Path:
        return self._path

    @property
    def links_path(self) -> Path:
        return self._links_path

    # ------------------------------------------------------------------
    # 基础读写（同步，在线程中执行）
    # ------------------------------------------------------------------
    @staticmethod
    def _empty() -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "users": {},
            "reservations": {},
        }

    def _normalize(self, raw: Any) -> dict[str, Any]:
        data = dict(raw) if isinstance(raw, dict) else self._empty()

        users = data.get("users")
        if not isinstance(users, dict):
            users = {}
        # 逐个规范化，顺便丢弃非字典记录
        normalized_users: dict[str, Any] = {}
        for key, user in users.items():
            if not isinstance(user, dict):
                continue
            normalized_users[str(key)] = user
        data["users"] = normalized_users
        for key in list(normalized_users):
            user_record(data, key)

        _repair_mention_user_keys(data)

        data["reservations"] = _normalize_reservations(data.get("reservations"))
        _trim_reservations(data)
        data["schema_version"] = SCHEMA_VERSION
        return data

    def _quarantine_sync(self) -> None:
        target = self._path.with_name(
            f"{self._path.name}.broken-{datetime.now().strftime('%Y%m%d%H%M%S')}"
        )
        try:
            os.replace(self._path, target)
        except OSError:
            logger.exception("积分：备份损坏的数据文件失败：%s", self._path)
            return
        logger.error("积分：数据文件已损坏，已备份为 %s，将使用空数据启动。", target)

    def _load_sync(self) -> dict[str, Any]:
        """读取数据文件；文件不存在返回空数据，读取失败时上抛。

        把「读不到」当空数据会被后续事务原样写回，覆盖真实文件；因此只有
        「文件不存在」视为空数据，其余 ``OSError``（文件被占用、权限不足等）
        一律抛出让事务中止。
        """
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self._empty()
        except OSError:
            logger.exception("积分：读取数据文件失败：%s", self._path)
            raise
        if not text.strip():
            return self._empty()
        try:
            raw = json.loads(text)
        except json.JSONDecodeError:
            self._quarantine_sync()
            return self._empty()
        return self._normalize(raw)

    @staticmethod
    def _atomic_write_sync(path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        tmp_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            with tmp_path.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    logger.warning("积分：清理临时文件失败：%s", tmp_path)

    def _save_sync(self, data: dict[str, Any]) -> None:
        self._atomic_write_sync(self._path, data)

    # ------------------------------------------------------------------
    # points.json
    # ------------------------------------------------------------------
    async def read(self) -> dict[str, Any]:
        """读取一份数据快照。"""
        async with self._lock:
            return await asyncio.to_thread(self._load_sync)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[dict[str, Any]]:
        """读-改-写事务；正常退出时原子落盘，异常时放弃修改。"""
        async with self._lock:
            data = await asyncio.to_thread(self._load_sync)
            yield data
            await asyncio.to_thread(self._save_sync, data)

    # ------------------------------------------------------------------
    # links.json
    # ------------------------------------------------------------------
    @staticmethod
    def _empty_links() -> dict[str, Any]:
        return {"schema_version": SCHEMA_VERSION, "links": {}}

    def _load_links_sync(self) -> dict[str, Any]:
        """读取链接文件；文件不存在返回空数据，读不到/损坏时上抛。

        链接状态被静默清空会让已链接的插件悄悄回到免费模式，因此这里不吞
        异常，交由调用方处理（例如回声洞侧会把投稿降级为免费）。
        """
        try:
            text = self._links_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return self._empty_links()
        except OSError:
            logger.exception("积分：读取链接文件失败：%s", self._links_path)
            raise
        try:
            raw = json.loads(text)
        except json.JSONDecodeError:
            logger.exception("积分：链接文件损坏：%s", self._links_path)
            raise
        data = dict(raw) if isinstance(raw, dict) else self._empty_links()
        links = data.get("links")
        data["links"] = (
            {str(k): bool(v) for k, v in links.items()}
            if isinstance(links, dict)
            else {}
        )
        data["schema_version"] = SCHEMA_VERSION
        return data

    def _save_links_sync(self, data: dict[str, Any]) -> None:
        self._atomic_write_sync(self._links_path, data)

    async def read_links(self) -> dict[str, Any]:
        async with self._links_lock:
            return await asyncio.to_thread(self._load_links_sync)

    @asynccontextmanager
    async def links_transaction(self) -> AsyncIterator[dict[str, Any]]:
        async with self._links_lock:
            data = await asyncio.to_thread(self._load_links_sync)
            yield data
            await asyncio.to_thread(self._save_links_sync, data)


# ----------------------------------------------------------------------
# 旧数据迁移（从 astrbot_plugin_echo_cave 的 echo_cave.json 读取 users）
# ----------------------------------------------------------------------
def legacy_echo_cave_dir(data_dir: Path) -> Path:
    return Path(data_dir).parent / "astrbot_plugin_echo_cave"


def find_legacy_files(data_dir: Path) -> list[Path]:
    """返回旧 echo_cave.json 及其迁移归档文件。"""
    directory = legacy_echo_cave_dir(data_dir)
    candidates: list[Path] = []
    main_file = directory / "echo_cave.json"
    if main_file.exists():
        candidates.append(main_file)
    candidates.extend(sorted(directory.glob("echo_cave.json.migrated-*")))
    return candidates


def load_legacy_users(data_dir: Path) -> dict[str, Any] | None:
    """从旧数据文件中读取 ``users``；都不存在或损坏时返回 ``None``。"""
    for path in find_legacy_files(data_dir):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("积分：跳过无法读取的旧数据文件：%s", path)
            continue
        users = raw.get("users") if isinstance(raw, dict) else None
        if isinstance(users, dict):
            return users
    return None


async def migrate_legacy_users(store: PointsStore, data_dir: Path) -> int:
    """把旧插件里的 ``users`` 迁移进 ``points.json``。

    幂等标记是「points.json 是否已存在」：只要新文件已存在就完全不动。
    迁移只读旧文件，不删除、不改名（归档由两边共同判断）。
    """
    if store.path.exists():
        return 0
    users = load_legacy_users(data_dir)
    if not users:
        return 0

    migrated = 0
    async with store.transaction() as data:
        for key, raw in users.items():
            if not isinstance(raw, dict):
                continue
            try:
                validate_user_id(str(key))
            except Exception:
                logger.warning("积分：跳过非法用户键：%r", key)
                continue
            user = user_record(data, str(key))
            user["points"] = max(0, coerce_int(raw.get("points")))
            user["reserved"] = 0
            last_checkin = raw.get("last_checkin")
            user["last_checkin"] = last_checkin if isinstance(last_checkin, str) else ""
            user["streak"] = max(0, coerce_int(raw.get("streak")))
            user["total_checkin"] = max(0, coerce_int(raw.get("total_checkin")))
            migrated += 1
    if migrated:
        logger.info("积分：已从旧数据迁移 %s 个用户的积分。", migrated)
    return migrated


def archive_legacy_file(data_dir: Path) -> Path | None:
    """当 ``points.json`` 与 ``echoes.json`` 同时存在时归档旧 echo_cave.json。

    与回声洞插件里的实现等价，任意一方先启动都可以完成归档。
    """
    data_dir = Path(data_dir)
    legacy_dir = legacy_echo_cave_dir(data_dir)
    old_path = legacy_dir / "echo_cave.json"
    if not old_path.exists():
        return None
    if not (data_dir / DATA_FILE_NAME).exists():
        return None
    if not (legacy_dir / "echoes.json").exists():
        return None

    target = old_path.with_name(
        f"echo_cave.json.migrated-{datetime.now().strftime('%Y%m%d%H%M%S')}"
    )
    try:
        os.replace(old_path, target)
    except FileNotFoundError:  # pragma: no cover - 并发归档视为已完成
        return None
    except OSError:
        logger.exception("积分：归档旧数据文件失败：%s", old_path)
        return None
    logger.info("积分：旧数据文件已归档为 %s。", target.name)
    return target

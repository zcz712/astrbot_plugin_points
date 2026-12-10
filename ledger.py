"""积分流水（``ledger.db``）。

记录每次积分变动：谁、哪种类型、变了多少、变动后的总积分与可用积分、原因、
操作人。积分余额本身仍以 ``points.json`` 为准；流水是解释性记录，写入失败只记
日志、不影响积分操作，因此不能当作对账依据。

使用标准库 ``sqlite3``（WAL 模式），文件位于
``data/plugin_data/astrbot_plugin_points/ledger.db``。
"""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from astrbot.api import logger

DATA_FILE_NAME = "ledger.db"

KIND_CHECKIN = "checkin"
KIND_ADD = "add"
KIND_REDUCE = "reduce"
KIND_SET = "set"
KIND_RESERVE = "reserve"
KIND_COMMIT = "commit"
KIND_RELEASE = "release"
KIND_EXPIRE = "expire"

KIND_LABELS = {
    KIND_CHECKIN: "签到",
    KIND_ADD: "增加",
    KIND_REDUCE: "减少",
    KIND_SET: "设置",
    KIND_RESERVE: "冻结",
    KIND_COMMIT: "结算",
    KIND_RELEASE: "解冻",
    KIND_EXPIRE: "解冻（过期）",
}
KINDS = tuple(KIND_LABELS)

DEFAULT_KEEP_DAYS = 90
DEFAULT_KEEP_PER_USER = 500

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_key TEXT NOT NULL,
    kind TEXT NOT NULL,
    delta INTEGER NOT NULL DEFAULT 0,
    reserved_delta INTEGER NOT NULL DEFAULT 0,
    points_after INTEGER NOT NULL DEFAULT 0,
    available_after INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    ref TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ledger_user ON ledger (user_key, id);
CREATE INDEX IF NOT EXISTS idx_ledger_created ON ledger (created_at);
"""

_COLUMNS = (
    "user_key",
    "kind",
    "delta",
    "reserved_delta",
    "points_after",
    "available_after",
    "reason",
    "actor",
    "ref",
    "created_at",
)


_TEXT_COLUMNS = frozenset({"user_key", "kind", "reason", "actor", "ref", "created_at"})


def _as_row(entry: dict[str, Any]) -> tuple:
    row: list[Any] = []
    for column in _COLUMNS:
        value = entry.get(column)
        if column in _TEXT_COLUMNS:
            row.append(str(value or ""))
        else:
            row.append(int(value or 0))
    return tuple(row)


def _clamp_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(number, maximum))


def kind_label(kind: Any) -> str:
    return KIND_LABELS.get(str(kind or ""), str(kind or "未知"))


# 调用方传入的 reason → 面向用户的文案；未知原因原样显示（过长则省略）
REASON_LABELS = {
    "checkin": "",
    "admin_command": "管理员调整",
    "panel_adjust": "面板调整",
    "echo_submit": "回声洞投稿",
    "gacha_draw": "收藏集抽卡",
    "manual_release": "手动释放",
    "echo_write_failed": "写盘失败退回",
}


def reason_label(reason: Any) -> str:
    text = str(reason or "").strip()
    if not text:
        return ""
    if text in REASON_LABELS:
        return REASON_LABELS[text]
    return text if len(text) <= 30 else text[:29] + "…"


class Ledger:
    """只追加的积分流水仓库。"""

    def __init__(self, path: Path, *, clock: Any = None) -> None:
        """
        Args:
            path: SQLite 文件路径。
            clock: 返回带时区 ``datetime`` 的函数；缺省取当前时间，便于测试。
        """
        self._path = Path(path)
        self._clock = clock
        self._lock = asyncio.Lock()
        self._ready = False

    @property
    def path(self) -> Path:
        return self._path

    # ------------------------------------------------------------------
    # 连接
    # ------------------------------------------------------------------
    def _now(self) -> datetime:
        if self._clock is not None:
            moment = self._clock()
            if isinstance(moment, datetime):
                return moment
        return datetime.now().astimezone()

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self._path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        if not self._ready:
            conn.executescript(_SCHEMA)
            self._ready = True
        return conn

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------
    def _record_sync(self, entries: list[dict[str, Any]]) -> None:
        rows = [_as_row(entry) for entry in entries]
        with closing(self._connect()) as conn, conn:
            conn.executemany(
                "INSERT INTO ledger ({}) VALUES ({})".format(
                    ", ".join(_COLUMNS), ", ".join("?" for _ in _COLUMNS)
                ),
                rows,
            )

    async def record(self, entries: list[dict[str, Any]] | dict[str, Any]) -> bool:
        """写入一条或多条流水；失败只记日志并返回 ``False``。"""
        if isinstance(entries, dict):
            entries = [entries]
        if not entries:
            return True
        async with self._lock:
            try:
                await asyncio.to_thread(self._record_sync, list(entries))
            except Exception:
                logger.exception("积分：写入积分流水失败。")
                return False
        return True

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def _list_sync(
        self,
        *,
        key: str,
        keyword: str,
        kinds: list[str],
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        clauses: list[str] = []
        params: list[Any] = []
        if key:
            clauses.append("user_key = ?")
            params.append(key)
        if keyword:
            pattern = f"%{keyword}%"
            clauses.append("(user_key LIKE ? OR reason LIKE ? OR actor LIKE ?)")
            params.extend([pattern, pattern, pattern])
        if kinds:
            clauses.append("kind IN ({})".format(", ".join("?" for _ in kinds)))
            params.extend(kinds)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with closing(self._connect()) as conn:
            total = conn.execute(
                f"SELECT COUNT(*) FROM ledger{where}", params
            ).fetchone()[0]
            total_pages = max(1, (total + page_size - 1) // page_size)
            page = min(page, total_pages)
            rows = conn.execute(
                f"SELECT * FROM ledger{where} ORDER BY id DESC LIMIT ? OFFSET ?",
                [*params, page_size, (page - 1) * page_size],
            ).fetchall()
        return {
            "items": [self._present(row) for row in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }

    @staticmethod
    def _present(row: sqlite3.Row) -> dict[str, Any]:
        entry = {column: row[column] for column in _COLUMNS}
        entry["id"] = row["id"]
        entry["kind_label"] = kind_label(entry["kind"])
        entry["reason_label"] = reason_label(entry["reason"])
        return entry

    async def list(
        self,
        *,
        key: str = "",
        keyword: str = "",
        kind: str = "",
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        """按用户键 / 关键字 / 类型分页查询流水，按时间倒序。

        ``kind`` 可以是逗号分隔的多个类型。
        """
        keyword = str(keyword or "").strip().lower()
        kinds = [
            part
            for part in (piece.strip() for piece in str(kind or "").split(","))
            if part in KIND_LABELS
        ]
        page_number = _clamp_int(page, 1, 1, 10**9)
        size = _clamp_int(page_size, 20, 1, 200)
        async with self._lock:
            return await asyncio.to_thread(
                self._list_sync,
                key=str(key or ""),
                keyword=keyword,
                kinds=kinds,
                page=page_number,
                page_size=size,
            )

    # ------------------------------------------------------------------
    # 清理
    # ------------------------------------------------------------------
    def _prune_sync(self, *, keep_days: int, keep_per_user: int) -> int:
        cutoff = (self._now() - timedelta(days=keep_days)).isoformat(
            timespec="seconds"
        )
        with closing(self._connect()) as conn, conn:
            by_age = conn.execute(
                "DELETE FROM ledger WHERE created_at < ?", (cutoff,)
            ).rowcount
            by_count = conn.execute(
                """
                DELETE FROM ledger WHERE id IN (
                    SELECT id FROM (
                        SELECT id,
                               ROW_NUMBER() OVER (
                                   PARTITION BY user_key ORDER BY id DESC
                               ) AS rn
                        FROM ledger
                    ) WHERE rn > ?
                )
                """,
                (keep_per_user,),
            ).rowcount
        return max(0, by_age) + max(0, by_count)

    async def prune(
        self,
        *,
        keep_days: int = DEFAULT_KEEP_DAYS,
        keep_per_user: int = DEFAULT_KEEP_PER_USER,
    ) -> int:
        """删除超出保留期限或超出每人上限的流水，返回删除条数。"""
        days = _clamp_int(keep_days, DEFAULT_KEEP_DAYS, 1, 3650)
        per_user = _clamp_int(keep_per_user, DEFAULT_KEEP_PER_USER, 1, 100_000)
        async with self._lock:
            return await asyncio.to_thread(
                self._prune_sync, keep_days=days, keep_per_user=per_user
            )

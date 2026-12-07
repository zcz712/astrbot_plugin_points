"""预留（reservation）数据模型与异常定义。

积分插件与调用方（例如回声洞）之间的核心契约是「预留 / 结算」：

.. code-block:: text

    reserve_points
         │  检查 available = points - reserved
         ▼
      [held] ──commit_reservation──▶ [committed]   points -= amount, reserved -= amount
         │
         ├──release_reservation──▶ [released]      reserved -= amount
         │
         └──超过 expires_at（惰性/后台回收）──▶ [expired]   reserved -= amount

``committed`` / ``released`` / ``expired`` 都是终态，重复结算或释放不会重复扣款。
状态迁移逻辑本身放在 :mod:`points_api`，这里只定义数据结构、枚举与异常。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

STATUS_HELD = "held"
STATUS_COMMITTED = "committed"
STATUS_RELEASED = "released"
STATUS_EXPIRED = "expired"

TERMINAL_STATUSES = frozenset({STATUS_COMMITTED, STATUS_RELEASED, STATUS_EXPIRED})
ALL_STATUSES = frozenset({STATUS_HELD, *TERMINAL_STATUSES})

STATUS_LABELS = {
    STATUS_HELD: "冻结中",
    STATUS_COMMITTED: "已结算",
    STATUS_RELEASED: "已释放",
    STATUS_EXPIRED: "已过期",
}


class PointsAPIError(ValueError):
    """积分接口的参数或状态错误。"""


class InsufficientPointsError(PointsAPIError):
    """可用积分不足。"""

    def __init__(self, available: int, required: int) -> None:
        self.available = int(available)
        self.required = int(required)
        super().__init__(
            f"可用积分不足：需要 {self.required}，当前可用 {self.available}"
        )


class ReservationNotFoundError(PointsAPIError):
    """结算/释放时找不到预留记录。"""

    def __init__(self, reservation_id: str) -> None:
        self.reservation_id = str(reservation_id)
        super().__init__(f"预留不存在：{self.reservation_id}")


class ReservationConflictError(PointsAPIError):
    """同一个 request_id 被用于不同用户或不同金额。"""

    def __init__(self, reservation_id: str) -> None:
        self.reservation_id = str(reservation_id)
        super().__init__(f"预留请求冲突：{self.reservation_id} 已被其他请求占用")


@dataclass(frozen=True)
class Reservation:
    """一条预留记录的快照。"""

    id: str
    user_key: str
    amount: int
    status: str
    reason: str = ""
    created_at: str = ""
    expires_at: str = ""

    @property
    def is_active(self) -> bool:
        """是否仍处于冻结中。"""
        return self.status == STATUS_HELD

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    @classmethod
    def from_record(cls, reservation_id: str, record: dict[str, Any]) -> Reservation:
        return cls(
            id=str(reservation_id),
            user_key=str(record.get("user_key") or ""),
            amount=int(record.get("amount") or 0),
            status=str(record.get("status") or STATUS_HELD),
            reason=str(record.get("reason") or ""),
            created_at=str(record.get("created_at") or ""),
            expires_at=str(record.get("expires_at") or ""),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "user_key": self.user_key,
            "amount": self.amount,
            "status": self.status,
            "status_label": STATUS_LABELS.get(self.status, self.status),
            "reason": self.reason,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }

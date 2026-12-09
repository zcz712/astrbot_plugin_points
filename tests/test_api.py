"""积分插件：PointsAPI（含预留/结算 API v2）测试。

运行方式：

    python tests/test_api.py -v
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stub_astrbot  # noqa: E402

stub_astrbot.install()
logging.getLogger("astrbot-test").setLevel(logging.CRITICAL)

import support  # noqa: E402

main = support.load_main()
import points_store  # noqa: E402
from points_api import (  # noqa: E402
    InsufficientPointsError,
    PointsAPI,
    PointsAPIError,
    ReservationConflictError,
    ReservationNotFoundError,
)


class Clock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: int) -> None:
        self.moment += timedelta(seconds=seconds)


class PointsAPITestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmpdir = support.make_tmp_dir()
        self.store = points_store.PointsStore(self._tmpdir / "points.json")
        self.clock = Clock(datetime(2026, 12, 7, 10, 0, 0, tzinfo=timezone.utc))
        self.api = PointsAPI(
            self.store,
            max_points=1_000_000,
            default_ttl=600,
            checkin_points=10,
            today=lambda: "2026-12-07",
            now=self.clock,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        with contextlib.suppress(OSError):
            support.TMP_ROOT.rmdir()

    # ------------------------------------------------------------------
    # 基础查询
    # ------------------------------------------------------------------
    async def test_default_profile(self):
        self.assertEqual(await self.api.get_points("10001"), 0)
        self.assertEqual(await self.api.get_available_points("10001"), 0)
        profile = await self.api.get_profile("10001")
        self.assertEqual(profile["key"], "aiocqhttp:10001")
        self.assertEqual(profile["points"], 0)
        self.assertEqual(profile["reserved"], 0)
        self.assertEqual(profile["available"], 0)
        self.assertEqual(profile["streak"], 0)

    async def test_resolve_key_forms(self):
        api = self.api
        self.assertEqual(api.resolve_key("10001"), "aiocqhttp:10001")
        self.assertEqual(api.resolve_key(10001), "aiocqhttp:10001")
        self.assertEqual(api.resolve_key("aiocqhttp:10001"), "aiocqhttp:10001")
        self.assertEqual(
            api.resolve_key("10001", platform="telegram"), "telegram:10001"
        )
        for bad in ("", "bad id", "a:b:c", "x" * 100):
            with self.assertRaises(PointsAPIError):
                api.resolve_key(bad)
        with self.assertRaises(PointsAPIError):
            api.resolve_key("10001", platform="a:b")

    async def test_default_platform_is_configurable(self):
        """未显式指定平台时使用配置的默认平台；显式传参仍优先。"""
        store = points_store.PointsStore(self._tmpdir / "points-default.json")
        api = PointsAPI(
            store,
            default_platform="default",
            today=lambda: "2026-12-07",
            now=self.clock,
        )
        self.assertEqual(api.default_platform, "default")
        change = await api.add_points("10001", 10)
        self.assertEqual(change.key, "default:10001")
        self.assertEqual((await api.get_profile("10001"))["key"], "default:10001")
        self.assertEqual((await api.list_users())["default_platform"], "default")
        # 显式 platform 优先于默认值
        self.assertEqual(
            api.resolve_key("10001", platform="telegram"), "telegram:10001"
        )
        # 默认未配置时回落到 aiocqhttp 兜底
        self.assertEqual(self.api.default_platform, "aiocqhttp")
        self.assertEqual(self.api.resolve_key("10001"), "aiocqhttp:10001")

    async def test_update_limits_can_change_default_platform(self):
        self.assertEqual(self.api.default_platform, "aiocqhttp")
        self.api.update_limits(default_platform="default")
        self.assertEqual(self.api.default_platform, "default")
        self.assertEqual(self.api.resolve_key("10001"), "default:10001")

    async def test_add_reduce_set(self):
        change = await self.api.add_points("10001", 100)
        self.assertEqual((change.before, change.after, change.delta), (0, 100, 100))
        change = await self.api.reduce_points("10001", 30)
        self.assertEqual((change.before, change.after), (100, 70))
        change = await self.api.set_points("10001", 500)
        self.assertEqual((change.before, change.after), (70, 500))
        self.assertEqual(await self.api.get_points("10001"), 500)

    async def test_amount_validation(self):
        for bad in (-1, 1_000_001, "abc", True):
            with self.assertRaises(PointsAPIError):
                await self.api.add_points("10001", bad)

    async def test_add_capped_at_max(self):
        await self.api.set_points("10001", 999_999)
        change = await self.api.add_points("10001", 10)
        self.assertEqual(change.after, 1_000_000)
        self.assertEqual(change.delta, 1)

    async def test_reduce_floor_zero(self):
        await self.api.set_points("10001", 10)
        change = await self.api.reduce_points("10001", 50)
        self.assertEqual(change.after, 0)

    async def test_leaderboard(self):
        await self.api.set_points("10001", 30)
        await self.api.set_points("10002", 80)
        await self.api.set_points("10003", 0)
        rows = await self.api.get_leaderboard(limit=10)
        self.assertEqual([row["user_id"] for row in rows], ["10002", "10001"])
        filtered = await self.api.get_leaderboard(platform="aiocqhttp")
        self.assertEqual(len(filtered), 2)

    # ------------------------------------------------------------------
    # 预留
    # ------------------------------------------------------------------
    async def test_reserve_freezes_points(self):
        await self.api.set_points("10001", 100)
        reservation = await self.api.reserve_points(
            "10001", 30, "echo-1", reason="echo_submit"
        )
        self.assertEqual(reservation.status, "held")
        self.assertEqual(reservation.amount, 30)
        self.assertTrue(reservation.is_active)
        self.assertEqual(await self.api.get_points("10001"), 100)
        self.assertEqual(await self.api.get_available_points("10001"), 70)
        profile = await self.api.get_profile("10001")
        self.assertEqual(profile["reserved"], 30)

    async def test_reserve_insufficient(self):
        await self.api.set_points("10001", 10)
        with self.assertRaises(InsufficientPointsError) as ctx:
            await self.api.reserve_points("10001", 30, "echo-1")
        self.assertEqual(ctx.exception.available, 10)
        self.assertEqual(ctx.exception.required, 30)
        profile = await self.api.get_profile("10001")
        self.assertEqual(profile["reserved"], 0)
        self.assertIsNone(await self.api.get_reservation("echo-1"))

    async def test_reserve_idempotent(self):
        await self.api.set_points("10001", 100)
        first = await self.api.reserve_points("10001", 30, "echo-1")
        second = await self.api.reserve_points("10001", 30, "echo-1")
        self.assertEqual(first, second)
        self.assertEqual(await self.api.get_available_points("10001"), 70)

    async def test_reserve_conflict(self):
        await self.api.set_points("10001", 100)
        await self.api.reserve_points("10001", 30, "echo-1")
        with self.assertRaises(ReservationConflictError):
            await self.api.reserve_points("10001", 40, "echo-1")
        with self.assertRaises(ReservationConflictError):
            await self.api.reserve_points("10002", 30, "echo-1")

    async def test_reserve_invalid_request_id(self):
        await self.api.set_points("10001", 100)
        for bad in ("", "  ", "bad id", "x" * 200):
            with self.assertRaises(PointsAPIError):
                await self.api.reserve_points("10001", 10, bad)

    async def test_commit_deducts_points(self):
        await self.api.set_points("10001", 100)
        await self.api.reserve_points("10001", 30, "echo-1")
        change = await self.api.commit_reservation("echo-1")
        self.assertEqual((change.before, change.after), (100, 70))
        profile = await self.api.get_profile("10001")
        self.assertEqual(profile["points"], 70)
        self.assertEqual(profile["reserved"], 0)
        self.assertEqual((await self.api.get_reservation("echo-1")).status, "committed")

    async def test_commit_is_idempotent(self):
        await self.api.set_points("10001", 100)
        await self.api.reserve_points("10001", 30, "echo-1")
        await self.api.commit_reservation("echo-1")
        change = await self.api.commit_reservation("echo-1")
        self.assertEqual(change.delta, 0)
        self.assertEqual(await self.api.get_points("10001"), 70)

    async def test_release_restores_available(self):
        await self.api.set_points("10001", 100)
        await self.api.reserve_points("10001", 30, "echo-1")
        change = await self.api.release_reservation("echo-1", "cancelled")
        self.assertEqual(change.delta, 0)
        self.assertEqual(await self.api.get_points("10001"), 100)
        self.assertEqual(await self.api.get_available_points("10001"), 100)
        self.assertEqual((await self.api.get_reservation("echo-1")).status, "released")

    async def test_release_is_idempotent(self):
        await self.api.set_points("10001", 100)
        await self.api.reserve_points("10001", 30, "echo-1")
        await self.api.release_reservation("echo-1")
        await self.api.release_reservation("echo-1")
        self.assertEqual(await self.api.get_available_points("10001"), 100)

    async def test_commit_after_release_fails(self):
        await self.api.set_points("10001", 100)
        await self.api.reserve_points("10001", 30, "echo-1")
        await self.api.release_reservation("echo-1")
        with self.assertRaises(PointsAPIError):
            await self.api.commit_reservation("echo-1")

    async def test_release_after_commit_fails(self):
        await self.api.set_points("10001", 100)
        await self.api.reserve_points("10001", 30, "echo-1")
        await self.api.commit_reservation("echo-1")
        with self.assertRaises(PointsAPIError):
            await self.api.release_reservation("echo-1")

    async def test_unknown_reservation(self):
        with self.assertRaises(ReservationNotFoundError):
            await self.api.commit_reservation("missing")
        with self.assertRaises(ReservationNotFoundError):
            await self.api.release_reservation("missing")
        self.assertIsNone(await self.api.get_reservation("missing"))

    # ------------------------------------------------------------------
    # 过期回收
    # ------------------------------------------------------------------
    async def test_expiry_restores_reserved(self):
        await self.api.set_points("10001", 100)
        await self.api.reserve_points("10001", 30, "echo-1", ttl_seconds=10)
        self.clock.advance(11)
        reservation = await self.api.get_reservation("echo-1")
        self.assertEqual(reservation.status, "expired")
        self.assertEqual(await self.api.get_available_points("10001"), 100)
        with self.assertRaises(PointsAPIError):
            await self.api.commit_reservation("echo-1")

    async def test_lazy_expiry_on_reserve(self):
        await self.api.set_points("10001", 100)
        await self.api.reserve_points("10001", 30, "echo-1", ttl_seconds=10)
        self.clock.advance(11)
        await self.api.reserve_points("10001", 50, "echo-2")
        self.assertEqual(await self.api.get_available_points("10001"), 50)

    async def test_cleanup_expired(self):
        await self.api.set_points("10001", 100)
        await self.api.reserve_points("10001", 30, "echo-1", ttl_seconds=10)
        self.clock.advance(11)
        expired = await self.api.cleanup_expired()
        self.assertEqual(expired, ["echo-1"])
        self.assertEqual(await self.api.cleanup_expired(), [])

    async def test_terminal_history_trimmed(self):
        self.assertTrue(hasattr(points_store, "MAX_TERMINAL_RESERVATIONS"))
        old_limit = points_store.MAX_TERMINAL_RESERVATIONS
        points_store.MAX_TERMINAL_RESERVATIONS = 3
        try:
            await self.api.set_points("10001", 1_000)
            for index in range(5):
                await self.api.reserve_points(
                    "10001", 0, f"res-{index}", ttl_seconds=600
                )
                await self.api.commit_reservation(f"res-{index}")
                self.clock.advance(1)
            data = await self.store.read()
            self.assertEqual(len(data["reservations"]), 3)
        finally:
            points_store.MAX_TERMINAL_RESERVATIONS = old_limit

    # ------------------------------------------------------------------
    # 并发 / 链接 / 统计
    # ------------------------------------------------------------------
    async def test_concurrent_reserve_does_not_overdraw(self):
        await self.api.set_points("10001", 100)
        results = await asyncio.gather(
            self.api.reserve_points("10001", 80, "res-a"),
            self.api.reserve_points("10001", 80, "res-b"),
            return_exceptions=True,
        )
        successes = [item for item in results if not isinstance(item, Exception)]
        failures = [item for item in results if isinstance(item, Exception)]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], InsufficientPointsError)
        profile = await self.api.get_profile("10001")
        self.assertEqual(profile["reserved"], 80)
        self.assertEqual(profile["available"], 20)

    async def test_is_linked(self):
        self.assertFalse(await self.api.is_linked("astrbot_plugin_echo_cave"))
        async with self.store.links_transaction() as data:
            data.setdefault("links", {})["astrbot_plugin_echo_cave"] = True
        self.assertTrue(await self.api.is_linked("astrbot_plugin_echo_cave"))
        self.assertFalse(await self.api.is_linked(""))

    async def test_get_stats(self):
        await self.api.set_points("10001", 100)
        await self.api.set_points("10002", 50)
        await self.api.reserve_points("10001", 30, "res-1")
        stats = await self.api.get_stats()
        self.assertEqual(stats["users"], 2)
        self.assertEqual(stats["total_points"], 150)
        self.assertEqual(stats["reserved"], 30)
        self.assertEqual(stats["held_reservations"], 1)

    async def test_list_users_sorted_filtered_paged(self):
        await self.api.set_points("10002", 80)
        await self.api.set_points("10001", 30)
        result = await self.api.list_users()
        self.assertEqual(result["total"], 2)
        self.assertEqual(
            [item["key"] for item in result["items"]],
            ["aiocqhttp:10001", "aiocqhttp:10002"],
        )
        self.assertEqual(result["page"], 1)
        self.assertEqual(result["max_points"], 1_000_000)
        first = result["items"][0]
        self.assertEqual(first["points"], 30)
        self.assertIn("available", first)
        self.assertIn("checked_in_today", first)

        filtered = await self.api.list_users(query="@10002")
        self.assertEqual(filtered["total"], 1)
        self.assertEqual(filtered["items"][0]["user_id"], "10002")

        platform_rows = await self.api.list_users(platform="telegram")
        self.assertEqual(platform_rows["total"], 0)

        paged = await self.api.list_users(page=2, page_size=1)
        self.assertEqual(paged["total_pages"], 2)
        self.assertEqual(paged["items"][0]["user_id"], "10002")

        clamped = await self.api.list_users(page=99, page_size=500)
        self.assertEqual(clamped["page_size"], 100)
        self.assertEqual(clamped["page"], 1)

    async def test_checkin(self):
        result = await self.api.checkin("10001")
        self.assertFalse(result.already_checked_in)
        self.assertEqual(result.awarded, 10)
        self.assertEqual(result.points, 10)
        self.assertEqual(result.streak, 1)
        repeat = await self.api.checkin("10001")
        self.assertTrue(repeat.already_checked_in)
        self.assertEqual(repeat.awarded, 0)
        self.assertEqual(repeat.points, 10)


if __name__ == "__main__":
    unittest.main(verbosity=2)

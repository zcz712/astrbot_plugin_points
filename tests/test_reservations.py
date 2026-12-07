"""积分插件：预留数据模型与状态机边界测试。

运行方式：

    python tests/test_reservations.py -v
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

support.load_main()
import points_store  # noqa: E402
import reservations  # noqa: E402
from points_api import PointsAPI, PointsAPIError  # noqa: E402


class Clock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: int) -> None:
        self.moment += timedelta(seconds=seconds)


class ReservationModelTest(unittest.TestCase):
    def test_from_record_defaults(self):
        reservation = reservations.Reservation.from_record("r1", {})
        self.assertEqual(reservation.id, "r1")
        self.assertEqual(reservation.amount, 0)
        self.assertEqual(reservation.status, "held")
        self.assertEqual(reservation.reason, "")

    def test_status_helpers(self):
        held = reservations.Reservation("r1", "aiocqhttp:1", 10, "held")
        self.assertTrue(held.is_active)
        self.assertFalse(held.is_terminal)
        for status in ("committed", "released", "expired"):
            terminal = reservations.Reservation("r1", "aiocqhttp:1", 10, status)
            self.assertFalse(terminal.is_active)
            self.assertTrue(terminal.is_terminal)

    def test_as_dict_has_label(self):
        reservation = reservations.Reservation(
            "r1", "aiocqhttp:1", 10, "committed", "echo_submit", "a", "b"
        )
        payload = reservation.as_dict()
        self.assertEqual(payload["status_label"], "已结算")
        self.assertEqual(payload["amount"], 10)

    def test_exceptions_carry_context(self):
        insufficient = reservations.InsufficientPointsError(available=5, required=9)
        self.assertEqual(insufficient.available, 5)
        self.assertEqual(insufficient.required, 9)
        self.assertTrue(
            issubclass(reservations.InsufficientPointsError, PointsAPIError)
        )
        not_found = reservations.ReservationNotFoundError("r1")
        self.assertEqual(not_found.reservation_id, "r1")
        conflict = reservations.ReservationConflictError("r1")
        self.assertEqual(conflict.reservation_id, "r1")


class ReservationStateMachineTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmpdir = support.make_tmp_dir()
        self.path = self._tmpdir / "points.json"
        self.store = points_store.PointsStore(self.path)
        self.clock = Clock(datetime(2026, 12, 7, 10, 0, 0, tzinfo=timezone.utc))
        self.api = PointsAPI(
            self.store,
            max_points=10_000,
            default_ttl=600,
            now=self.clock,
            today=lambda: "2026-12-07",
        )

    def tearDown(self) -> None:
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        with contextlib.suppress(OSError):
            support.TMP_ROOT.rmdir()

    async def test_default_ttl_used(self):
        await self.api.set_points("10001", 100)
        reservation = await self.api.reserve_points("10001", 10, "r1")
        created = datetime.fromisoformat(reservation.created_at)
        expires = datetime.fromisoformat(reservation.expires_at)
        self.assertEqual((expires - created).total_seconds(), 600)

    async def test_ttl_clamped(self):
        await self.api.set_points("10001", 100)
        short = await self.api.reserve_points(
            "10001", 10, "r1", ttl_seconds=0
        )
        self.assertEqual(
            (
                datetime.fromisoformat(short.expires_at)
                - datetime.fromisoformat(short.created_at)
            ).total_seconds(),
            1,
        )
        long = await self.api.reserve_points(
            "10001", 10, "r2", ttl_seconds=10_000_000
        )
        self.assertEqual(
            (
                datetime.fromisoformat(long.expires_at)
                - datetime.fromisoformat(long.created_at)
            ).total_seconds(),
            86_400,
        )

    async def test_zero_amount_reservation(self):
        reservation = await self.api.reserve_points("10001", 0, "r0")
        self.assertEqual(reservation.amount, 0)
        await self.api.commit_reservation("r0")
        self.assertEqual(await self.api.get_points("10001"), 0)

    async def test_release_reason_persisted(self):
        await self.api.set_points("10001", 100)
        await self.api.reserve_points("10001", 10, "r1")
        await self.api.release_reservation("r1", reason="echo_write_failed")
        data = await self.store.read()
        self.assertEqual(
            data["reservations"]["r1"]["release_reason"], "echo_write_failed"
        )

    async def test_commit_after_restart_is_idempotent(self):
        await self.api.set_points("10001", 100)
        await self.api.reserve_points("10001", 30, "r1")
        await self.api.commit_reservation("r1")

        restarted_store = points_store.PointsStore(self.path)
        restarted = PointsAPI(
            restarted_store,
            max_points=10_000,
            now=self.clock,
            today=lambda: "2026-12-07",
        )
        change = await restarted.commit_reservation("r1")
        self.assertEqual(change.delta, 0)
        self.assertEqual(await restarted.get_points("10001"), 70)

    async def test_concurrent_commit_only_deducts_once(self):
        await self.api.set_points("10001", 100)
        await self.api.reserve_points("10001", 30, "r1")
        await asyncio.gather(
            self.api.commit_reservation("r1"),
            self.api.commit_reservation("r1"),
        )
        self.assertEqual(await self.api.get_points("10001"), 70)

    async def test_reserved_never_exceeds_points_after_normalize(self):
        self.path.write_text(
            '{"schema_version": 1, "users": {'
            '"aiocqhttp:10001": {"points": 10, "reserved": 99}}, "reservations": {}}',
            encoding="utf-8",
        )
        profile = await self.api.get_profile("10001")
        self.assertEqual(profile["reserved"], 10)
        self.assertEqual(profile["available"], 0)

    async def test_invalid_reservation_records_dropped(self):
        self.path.write_text(
            '{"schema_version": 1, "users": {}, "reservations": {'
            '"bad1": "not-a-dict", '
            '"bad2": {"status": "unknown"}, '
            '"ok": {"user_key": "aiocqhttp:1", "amount": 1, "status": "held"}}}',
            encoding="utf-8",
        )
        data = await self.store.read()
        self.assertEqual(list(data["reservations"]), ["ok"])

    async def test_expiry_is_lazy_on_commit(self):
        await self.api.set_points("10001", 100)
        await self.api.reserve_points("10001", 30, "r1", ttl_seconds=5)
        self.clock.advance(6)
        with self.assertRaises(PointsAPIError):
            await self.api.commit_reservation("r1")
        data = await self.store.read()
        self.assertEqual(data["reservations"]["r1"]["status"], "expired")
        self.assertEqual(data["users"]["aiocqhttp:10001"]["reserved"], 0)

    async def test_held_reservation_not_trimmed(self):
        old_limit = points_store.MAX_TERMINAL_RESERVATIONS
        points_store.MAX_TERMINAL_RESERVATIONS = 1
        try:
            await self.api.set_points("10001", 100)
            await self.api.reserve_points("10001", 10, "held-1")
            for index in range(3):
                amount = 0
                await self.api.reserve_points(
                    "10001", amount, f"done-{index}", ttl_seconds=600
                )
                await self.api.commit_reservation(f"done-{index}")
            data = await self.store.read()
            self.assertIn("held-1", data["reservations"])
            self.assertEqual(data["reservations"]["held-1"]["status"], "held")
            terminal = [
                rid
                for rid, rec in data["reservations"].items()
                if rec["status"] != "held"
            ]
            self.assertEqual(len(terminal), 1)
        finally:
            points_store.MAX_TERMINAL_RESERVATIONS = old_limit

    async def test_validation_errors_do_not_write(self):
        with self.assertRaises(PointsAPIError):
            await self.api.reserve_points("10001", 10, "bad id")
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)

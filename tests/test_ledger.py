"""积分插件：积分流水（ledger）测试。

覆盖：加减设置/签到/预留结算的流水记录、筛选与分页、清理、流水失败不影响积分
操作，以及 ``/积分明细`` 指令与面板流水接口。

运行方式：

    python tests/test_ledger.py -v
"""

from __future__ import annotations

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
import ledger as ledger_module  # noqa: E402
import points_store  # noqa: E402
from ledger import Ledger  # noqa: E402
from points_api import PointsAPI, PointsAPIError  # noqa: E402


class Clock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: int) -> None:
        self.moment += timedelta(seconds=seconds)


class LedgerTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmpdir = support.make_tmp_dir()
        self.clock = Clock(datetime(2026, 12, 7, 10, 0, 0, tzinfo=timezone.utc))
        self.ledger = Ledger(self._tmpdir / "ledger.db", clock=self.clock)
        self.store = points_store.PointsStore(self._tmpdir / "points.json")
        self.api = PointsAPI(
            self.store,
            max_points=1_000_000,
            default_ttl=600,
            checkin_points=10,
            ledger=self.ledger,
            today=lambda: "2026-12-07",
            now=self.clock,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        with contextlib.suppress(OSError):
            support.TMP_ROOT.rmdir()

    async def entries(self, **kwargs) -> list[dict]:
        return (await self.ledger.list(page_size=100, **kwargs))["items"]

    async def kinds(self) -> list[str]:
        return [entry["kind"] for entry in reversed(await self.entries())]

    # ------------------------------------------------------------------
    # 加减设置与签到
    # ------------------------------------------------------------------
    async def test_add_reduce_set_are_recorded(self):
        await self.api.add_points("10001", 100)
        await self.api.reduce_points("10001", 30)
        await self.api.set_points("10001", 500)
        self.assertEqual(await self.kinds(), ["add", "reduce", "set"])
        newest, _, oldest = await self.entries()
        self.assertEqual(oldest["delta"], 100)
        self.assertEqual(oldest["points_after"], 100)
        self.assertEqual(oldest["available_after"], 100)
        self.assertEqual(newest["delta"], 430)
        self.assertEqual(newest["points_after"], 500)
        self.assertEqual(oldest["created_at"], "2026-12-07T10:00:00+00:00")
        self.assertEqual(oldest["kind_label"], "增加")
        # 没有余额变化（设置成相同值）也记一条 delta 为 0 的流水
        await self.api.set_points("10001", 500)
        self.assertEqual((await self.entries())[0]["delta"], 0)

    async def test_reason_and_actor_are_stored(self):
        await self.api.add_points(
            "10001", 50, reason="panel_adjust", actor="webui:admin"
        )
        entry = (await self.entries())[0]
        self.assertEqual(entry["reason"], "panel_adjust")
        self.assertEqual(entry["reason_label"], "面板调整")
        self.assertEqual(entry["actor"], "webui:admin")
        # 未知原因原样返回，便于展示自定义来源
        await self.api.add_points("10001", 1, reason="mystery_source")
        entry = (await self.entries())[0]
        self.assertEqual(entry["reason_label"], "mystery_source")

    async def test_checkin_recorded_once_per_day(self):
        await self.api.checkin("10001", actor="aiocqhttp:10001")
        await self.api.checkin("10001")
        entries = await self.entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["kind"], "checkin")
        self.assertEqual(entries[0]["delta"], 10)
        self.assertEqual(entries[0]["points_after"], 10)

    async def test_other_user_entries_are_separate(self):
        await self.api.add_points("10001", 10)
        await self.api.add_points("10002", 20)
        self.assertEqual(
            [entry["user_key"] for entry in await self.entries(key="aiocqhttp:10001")],
            ["aiocqhttp:10001"],
        )

    # ------------------------------------------------------------------
    # 预留 / 结算 / 释放 / 过期
    # ------------------------------------------------------------------
    async def test_reserve_commit_release_expire_are_recorded(self):
        await self.api.set_points("10001", 200)
        await self.api.reserve_points(
            "10001", 30, "res-1", reason="echo_submit"
        )
        await self.api.commit_reservation("res-1")
        await self.api.reserve_points("10001", 20, "res-2", reason="gacha_draw")
        await self.api.release_reservation("res-2", reason="manual_release")
        await self.api.reserve_points(
            "10001", 10, "res-3", reason="echo_submit", ttl_seconds=60
        )
        self.clock.advance(120)
        await self.api.cleanup_expired()

        self.assertEqual(
            await self.kinds(),
            ["set", "reserve", "commit", "reserve", "release", "reserve", "expire"],
        )
        by_ref = {
            entry["ref"]: entry
            for entry in await self.entries()
            if entry["kind"] != "set"
        }
        reserve = by_ref["res-1"]
        self.assertEqual((reserve["delta"], reserve["reserved_delta"]), (0, 30))
        self.assertEqual(
            (reserve["points_after"], reserve["available_after"]), (200, 170)
        )
        self.assertEqual(reserve["reason"], "echo_submit")
        commit_entry = [
            entry for entry in await self.entries() if entry["kind"] == "commit"
        ][0]
        self.assertEqual(
            (commit_entry["delta"], commit_entry["reserved_delta"]), (-30, -30)
        )
        self.assertEqual(commit_entry["reason"], "echo_submit")
        self.assertEqual(commit_entry["ref"], "res-1")
        self.assertEqual(
            (commit_entry["points_after"], commit_entry["available_after"]),
            (170, 170),
        )
        release = [
            entry for entry in await self.entries() if entry["kind"] == "release"
        ][0]
        self.assertEqual((release["delta"], release["reserved_delta"]), (0, -20))
        self.assertEqual(release["reason"], "manual_release")
        expire = [
            entry for entry in await self.entries() if entry["kind"] == "expire"
        ][0]
        self.assertEqual((expire["delta"], expire["reserved_delta"]), (0, -10))
        self.assertEqual(expire["reason"], "echo_submit")
        self.assertEqual(expire["available_after"], 170)

    async def test_failed_operations_record_nothing(self):
        await self.api.set_points("10001", 100)
        await self.api.reserve_points("10001", 40, "res-1")
        before = len(await self.entries())
        with self.assertRaises(PointsAPIError):
            await self.api.set_points("10001", 10)  # 低于冻结值
        with self.assertRaises(PointsAPIError):
            await self.api.reserve_points("10001", 1000, "res-2")  # 余额不足
        await self.api.commit_reservation("res-1")
        await self.api.commit_reservation("res-1")  # 幂等重放
        after = await self.entries()
        self.assertEqual(
            [entry["kind"] for entry in after], ["commit", "reserve", "set"]
        )
        self.assertEqual(len(after), before + 1)

    # ------------------------------------------------------------------
    # 查询与清理
    # ------------------------------------------------------------------
    async def test_list_filters_and_pagination(self):
        await self.api.add_points("10001", 10)
        await self.api.checkin("10002")
        await self.api.add_points("10002", 5, reason="gift_from_x", actor="boss")
        all_items = await self.ledger.list()
        self.assertEqual(all_items["total"], 3)
        self.assertEqual(all_items["total_pages"], 1)

        by_kind = await self.ledger.list(kind="checkin")
        self.assertEqual(by_kind["total"], 1)
        self.assertEqual(by_kind["items"][0]["user_key"], "aiocqhttp:10002")

        by_kinds = await self.ledger.list(kind="add,checkin")
        self.assertEqual(by_kinds["total"], 3)
        ignored = await self.ledger.list(kind="unknown")
        self.assertEqual(ignored["total"], 3)

        by_keyword = await self.ledger.list(keyword="BOSS")
        self.assertEqual(by_keyword["total"], 1)
        by_reason = await self.ledger.list(keyword="gift")
        self.assertEqual(by_reason["total"], 1)
        by_user = await self.ledger.list(keyword="10002")
        self.assertEqual(by_user["total"], 2)

        paged = await self.ledger.list(page=2, page_size=2)
        self.assertEqual((paged["total_pages"], paged["page"]), (2, 2))
        self.assertEqual(len(paged["items"]), 1)
        clamped = await self.ledger.list(page=99, page_size=2)
        self.assertEqual(clamped["page"], 2)

    async def test_prune_by_age_and_per_user(self):
        for index in range(5):
            await self.api.add_points("10001", 1, reason=f"第{index}次")
            self.clock.advance(60)
        await self.api.add_points("10002", 1, reason="other")
        self.assertEqual(len(await self.entries()), 6)

        removed = await self.ledger.prune(keep_days=90, keep_per_user=3)
        self.assertEqual(removed, 2)
        remaining = await self.entries()
        self.assertEqual(len(remaining), 4)
        self.assertEqual(
            [entry["reason"] for entry in await self.entries(key="aiocqhttp:10001")],
            ["第4次", "第3次", "第2次"],
        )

        self.clock.advance(2 * 86400)
        removed = await self.ledger.prune(keep_days=1)
        self.assertEqual(removed, 4)
        self.assertEqual(await self.entries(), [])

    async def test_record_is_best_effort(self):
        broken = Ledger(self._tmpdir / "points.json" / "ledger.db")
        api = PointsAPI(
            self.store,
            ledger=broken,
            today=lambda: "2026-12-07",
            now=self.clock,
        )
        change = await api.add_points("10001", 10)
        self.assertEqual(change.after, 10)
        self.assertFalse(await broken.record({"user_key": "x:1"}))

    def test_kind_labels(self):
        self.assertEqual(ledger_module.kind_label("commit"), "结算")
        self.assertEqual(ledger_module.kind_label("nope"), "nope")
        self.assertEqual(
            ledger_module.kind_label(None),
            "未知",
        )


class LedgerPluginTestCase(unittest.IsolatedAsyncioTestCase):
    """插件级：指令与面板接口。"""

    def setUp(self) -> None:
        self._tmpdir = support.make_tmp_dir()
        self.data_dir = self._tmpdir / "data" / "plugin_data" / "astrbot_plugin_points"
        self._old_resolver = main._resolve_data_dir
        main._resolve_data_dir = lambda: self.data_dir
        self.context = support.FakeContext()
        config = stub_astrbot.AstrBotConfig(
            {"checkin_points": 10, "timezone": "Asia/Shanghai"}
        )
        self.plugin = main.PointsPlugin(self.context, config)
        self.panel = self.plugin.panel
        self.request = support.FakeRequest(username="admin")
        self.panel._request_getter = lambda: self.request

    async def asyncTearDown(self) -> None:
        await self.plugin.terminate()
        main._resolve_data_dir = self._old_resolver
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        with contextlib.suppress(OSError):
            support.TMP_ROOT.rmdir()

    async def run_command(self, handler, event) -> list[str]:
        return await support.run_handler(handler, event)

    def event(self, text: str, **kwargs) -> support.FakeEvent:
        kwargs.setdefault("message_str", text)
        return support.FakeEvent(**kwargs)

    async def test_ledger_command_shows_own_entries(self):
        await self.run_command(self.plugin.cmd_checkin, self.event("签到"))
        await self.run_command(self.plugin.cmd_checkin, self.event("签到"))
        texts = await self.run_command(
            self.plugin.cmd_ledger, self.event("积分明细")
        )
        self.assertIn("我的积分流水（共 1 条", texts[0])
        self.assertIn("签到 +10", texts[0])
        self.assertIn("积分 10（可用 10）", texts[0])
        # 别人看不到自己的流水
        other = await self.run_command(
            self.plugin.cmd_ledger, self.event("积分明细", sender_id="10002")
        )
        self.assertIn("还没有积分流水", other[0])

    async def test_ledger_command_paginates(self):
        for index in range(12):
            await self.plugin.points_api.add_points("10001", 1, reason=f"第{index}次")
        texts = await self.run_command(
            self.plugin.cmd_ledger, self.event("积分明细 2")
        )
        self.assertIn("第 2/2 页", texts[0])
        self.assertIn("（第1次）", texts[0])
        self.assertIn("（第0次）", texts[0])
        first = await self.run_command(self.plugin.cmd_ledger, self.event("积分明细"))
        self.assertIn("第 1/2 页", first[0])
        self.assertIn("（第11次）", first[0])
        self.assertIn("翻页", first[0])

    async def test_ledger_command_translates_known_reason(self):
        await self.plugin.points_api.add_points("10001", 20, reason="gacha_draw")
        texts = await self.run_command(
            self.plugin.cmd_ledger, self.event("积分明细")
        )
        self.assertIn("增加（收藏集抽卡） +20", texts[0])

    async def test_admin_command_records_actor(self):
        await self.run_command(
            self.plugin.cmd_points_add,
            self.event("积分增加 30 10002", sender_id="90000", admin=True),
        )
        data = await self.plugin.ledger.list(key="aiocqhttp:10002")
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["reason"], "admin_command")
        self.assertEqual(data["items"][0]["actor"], "aiocqhttp:90000")

    async def test_panel_ledger_requires_login_and_filters(self):
        self.request.username = None
        response = await self.panel.handle_ledger()
        self.assertEqual(response.status_code, 401)

        self.request.username = "admin"
        await self.run_command(self.plugin.cmd_checkin, self.event("签到"))
        self.request.query = {}
        data = (await self.panel.handle_ledger()).data
        self.assertEqual(data["total"], 1)
        self.assertEqual(
            [kind["value"] for kind in data["kinds"]],
            list(ledger_module.KIND_LABELS),
        )
        self.request.query = {"kind": "commit"}
        self.assertEqual((await self.panel.handle_ledger()).data["total"], 0)
        self.request.query = {"q": "10001"}
        self.assertEqual((await self.panel.handle_ledger()).data["total"], 1)

    async def test_panel_adjust_records_reason(self):
        self.request.body = {"user_id": "10001", "action": "add", "amount": 5}
        response = await self.panel.handle_user_adjust()
        self.assertEqual(response.status_code, 200)
        data = await self.plugin.ledger.list(key="aiocqhttp:10001")
        self.assertEqual(data["items"][0]["reason"], "panel_adjust")
        self.assertEqual(data["items"][0]["actor"], "webui:admin")

    async def test_daily_prune_runs_once_per_day(self):
        await self.plugin.points_api.add_points("10001", 1)
        self.assertEqual(await self.plugin._prune_ledger_daily(force=True), 0)
        self.assertEqual(await self.plugin._prune_ledger_daily(), 0)
        self.assertEqual(self.plugin._ledger_pruned_day, self.plugin._today())


if __name__ == "__main__":
    unittest.main(verbosity=2)

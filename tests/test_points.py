"""积分插件：签到、查询、管理指令与数据迁移测试。

运行方式：

    python tests/test_points.py -v
"""

from __future__ import annotations

import contextlib
import json
import logging
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stub_astrbot  # noqa: E402

stub_astrbot.install()
logging.getLogger("astrbot-test").setLevel(logging.CRITICAL)

import support  # noqa: E402

main = support.load_main()

DEFAULT_CONFIG = {
    "checkin_points": 100,
    "timezone": "Asia/Shanghai",
    "max_points": 1_000_000,
    "reservation_ttl_seconds": 600,
    "managed_authors": ["zcz712"],
    # 默认关掉签到卡片：既有用例沿用文字回复断言；图片行为在
    # 显式开启的用例与本目录的 test_checkin_card.py 里覆盖。
    "checkin_card": {"enabled": False},
}


class PointsPluginTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmpdir = support.make_tmp_dir()
        self.data_dir = (
            self._tmpdir / "data" / "plugin_data" / "astrbot_plugin_points"
        )
        self._old_resolver = main._resolve_data_dir
        main._resolve_data_dir = lambda: self.data_dir
        self.context = support.FakeContext()
        self.plugin = self.new_plugin()

    async def asyncTearDown(self) -> None:
        await self.plugin.terminate()
        main._resolve_data_dir = self._old_resolver
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        with contextlib.suppress(OSError):
            support.TMP_ROOT.rmdir()

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------
    def new_plugin(self, **overrides):
        config = stub_astrbot.AstrBotConfig(DEFAULT_CONFIG)
        config.update(overrides)
        return main.PointsPlugin(self.context, config)

    @property
    def data_file(self) -> Path:
        return self.data_dir / "points.json"

    @property
    def links_file(self) -> Path:
        return self.data_dir / "links.json"

    def read_data(self) -> dict:
        return support.read_json(self.data_file)

    def read_users(self) -> dict:
        """读取 users 键；数据文件尚不存在时视为空（预览不落盘的场景）。"""
        if not self.data_file.exists():
            return {}
        return self.read_data().get("users", {})

    def event(self, text: str, **kwargs) -> support.FakeEvent:
        kwargs.setdefault("message_str", text)
        return support.FakeEvent(**kwargs)

    def admin_event(self, text: str) -> support.FakeEvent:
        return self.event(
            text,
            sender_id="90000",
            sender_name="管理员",
            umo="aiocqhttp:FriendMessage:90000",
            admin=True,
        )

    async def checkin(self, event=None):
        return await support.run_handler(
            self.plugin.cmd_checkin, event or self.event("签到")
        )

    # ------------------------------------------------------------------
    # 签到
    # ------------------------------------------------------------------
    async def test_checkin_awards_points(self):
        texts = await self.checkin()
        self.assertIn("签到成功", texts[0])
        self.assertIn("获得 100 积分", texts[0])
        self.assertIn("当前积分：100", texts[0])
        self.assertIn("连续签到：1 天", texts[0])

    async def test_checkin_only_once_per_day(self):
        await self.checkin()
        texts = await self.checkin()
        self.assertIn("今天已经签到过啦", texts[0])
        self.assertIn("当前积分：100", texts[0])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10001"]["points"], 100)

    async def test_checkin_is_per_user(self):
        await self.checkin(self.event("签到", sender_id="10001"))
        await self.checkin(
            self.event("签到", sender_id="10002", umo="aiocqhttp:FriendMessage:10002")
        )
        data = self.read_data()
        self.assertEqual(data["users"]["aiocqhttp:10001"]["points"], 100)
        self.assertEqual(data["users"]["aiocqhttp:10002"]["points"], 100)

    async def test_points_shared_across_private_and_group(self):
        await self.checkin(self.event("签到", umo="aiocqhttp:FriendMessage:10001"))
        texts = await support.run_handler(
            self.plugin.cmd_points,
            self.event("积分", umo="aiocqhttp:GroupMessage:55555"),
        )
        self.assertIn("我的积分：100", texts[0])
        texts = await self.checkin(
            self.event("签到", umo="aiocqhttp:GroupMessage:55555")
        )
        self.assertIn("今天已经签到过啦", texts[0])

    async def test_checkin_uses_instance_platform_id(self):
        """签到键用消息来源实例的 ID（真实部署可能是 default）。"""
        event = self.event(
            "签到", platform_id="default", umo="default:FriendMessage:10001"
        )
        texts = await support.run_handler(self.plugin.cmd_checkin, event)
        self.assertIn("签到成功", texts[0])
        self.assertIn("default:10001", self.read_data()["users"])

    async def test_checkin_points_hot_config(self):
        self.plugin.config["checkin_points"] = 7
        texts = await self.checkin()
        self.assertIn("获得 7 积分", texts[0])

    async def test_checkin_capped_at_max_points(self):
        await self.plugin.points_api.set_points("10001", 999_999)
        texts = await self.checkin()
        self.assertIn("获得 1 积分", texts[0])
        self.assertEqual(
            self.read_data()["users"]["aiocqhttp:10001"]["points"], 1_000_000
        )

    # ------------------------------------------------------------------
    # 签到卡片（图片回复）
    # ------------------------------------------------------------------
    async def image_checkin(self, **card_config):
        """开启签到卡片后执行一次签到，返回原始结果对象。"""
        plugin = self.new_plugin(checkin_card={"enabled": True, **card_config})
        return await support.run_handler_results(
            plugin.cmd_checkin, self.event("签到")
        )

    @staticmethod
    def assert_image_result(testcase, result):
        testcase.assertEqual(result.text, "")
        testcase.assertEqual(len(result.chain), 1)
        image = result.chain[0]
        testcase.assertEqual(type(image).__name__, "Image")
        testcase.assertTrue(image.data.startswith(b"\xff\xd8"))
        return image

    async def test_checkin_replies_with_image(self):
        results = await self.image_checkin()
        self.assertEqual(len(results), 1)
        self.assert_image_result(self, results[0])
        # 积分照常入账
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10001"]["points"], 100)

    async def test_checkin_image_when_group_missing(self):
        """配置里没有 checkin_card 分组时默认启用卡片。"""
        plugin = self.new_plugin(checkin_card=None)
        results = await support.run_handler_results(
            plugin.cmd_checkin, self.event("签到")
        )
        self.assert_image_result(self, results[0])

    async def test_checkin_disabled_replies_text(self):
        results = await self.image_checkin(enabled=False)
        self.assertIn("签到成功", results[0].text)

    async def test_checkin_render_failure_falls_back_to_text(self):
        plugin = self.new_plugin(checkin_card={"enabled": True})
        with mock.patch.object(
            main, "render_card", side_effect=main.CardRenderError("boom")
        ):
            texts = await support.run_handler(
                plugin.cmd_checkin, self.event("签到")
            )
        self.assertIn("签到成功", texts[0])
        self.assertIn("连续签到：1 天", texts[0])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10001"]["points"], 100)

    async def test_preview_requires_admin(self):
        results = await support.run_handler_results(
            self.plugin.cmd_checkin_card_preview, self.event("签到卡片预览")
        )
        self.assertIn("管理员", results[0].text)
        self.assertNotIn("aiocqhttp:10001", self.read_users())

    async def test_preview_renders_image_without_consuming_checkin(self):
        results = await support.run_handler_results(
            self.plugin.cmd_checkin_card_preview,
            self.admin_event("签到卡片预览"),
        )
        self.assertEqual(len(results), 1)
        self.assert_image_result(self, results[0])
        # 预览不产生签到记录
        self.assertNotIn("aiocqhttp:10001", self.read_users())

    # ------------------------------------------------------------------
    # 积分查询
    # ------------------------------------------------------------------
    async def test_points_query_shows_available_and_frozen(self):
        await self.plugin.points_api.set_points("10001", 100)
        await self.plugin.points_api.reserve_points("10001", 30, "res-1")
        texts = await support.run_handler(self.plugin.cmd_points, self.event("积分"))
        self.assertIn("我的积分：100", texts[0])
        self.assertIn("可用积分：70", texts[0])
        self.assertIn("冻结积分：30", texts[0])
        self.assertIn("今日签到：未签到", texts[0])

    async def test_points_query_after_checkin(self):
        await self.checkin()
        texts = await support.run_handler(self.plugin.cmd_points, self.event("积分"))
        self.assertIn("今日签到：已签到", texts[0])
        self.assertIn("累计签到：1 次", texts[0])

    # ------------------------------------------------------------------
    # 管理指令
    # ------------------------------------------------------------------
    async def test_admin_add_points_to_self(self):
        await self.checkin(self.admin_event("签到"))
        texts = await support.run_handler(
            self.plugin.cmd_points_add, self.admin_event("积分增加 50")
        )
        self.assertIn("已为「你」增加 50 积分", texts[0])
        self.assertIn("100 → 150", texts[0])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:90000"]["points"], 150)

    async def test_admin_add_points_to_other_qq(self):
        texts = await support.run_handler(
            self.plugin.cmd_points_add, self.admin_event("积分增加 30 10002")
        )
        self.assertIn("已为「QQ 10002」增加 30 积分", texts[0])
        self.assertIn("0 → 30", texts[0])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10002"]["points"], 30)

    async def test_admin_reduce_points_not_below_zero(self):
        await support.run_handler(
            self.plugin.cmd_points_set, self.admin_event("积分设置 10 10002")
        )
        texts = await support.run_handler(
            self.plugin.cmd_points_reduce, self.admin_event("积分减少 50 10002")
        )
        self.assertIn("10 → 0", texts[0])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10002"]["points"], 0)

    async def test_admin_set_points_overwrites(self):
        await support.run_handler(
            self.plugin.cmd_points_set, self.admin_event("积分设置 88 10002")
        )
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10002"]["points"], 88)
        texts = await support.run_handler(
            self.plugin.cmd_points_set, self.admin_event("积分设置 0 10002")
        )
        self.assertIn("88 → 0", texts[0])

    async def test_admin_points_accept_full_key_and_at_prefix(self):
        texts = await support.run_handler(
            self.plugin.cmd_points_add,
            self.admin_event("积分增加 20 aiocqhttp:10003"),
        )
        self.assertIn("已为「QQ 10003」增加 20 积分", texts[0])
        await support.run_handler(
            self.plugin.cmd_points_add, self.admin_event("积分增加 5 @10004")
        )
        data = self.read_data()
        self.assertEqual(data["users"]["aiocqhttp:10003"]["points"], 20)
        self.assertEqual(data["users"]["aiocqhttp:10004"]["points"], 5)

    async def test_admin_points_capped_at_max(self):
        await support.run_handler(
            self.plugin.cmd_points_set,
            self.admin_event(f"积分设置 {main.DEFAULT_MAX_POINTS} 10005"),
        )
        texts = await support.run_handler(
            self.plugin.cmd_points_add, self.admin_event("积分增加 10 10005")
        )
        self.assertIn("积分上限", texts[0])
        self.assertEqual(
            self.read_data()["users"]["aiocqhttp:10005"]["points"],
            main.DEFAULT_MAX_POINTS,
        )

    async def test_admin_points_requires_admin(self):
        texts = await support.run_handler(
            self.plugin.cmd_points_add, self.event("积分增加 50 10002")
        )
        self.assertIn("只有管理员", texts[0])
        self.assertFalse(self.data_file.exists())

    async def test_admin_points_invalid_amount(self):
        texts = await support.run_handler(
            self.plugin.cmd_points_add, self.admin_event("积分增加 abc")
        )
        self.assertIn("用法", texts[0])
        texts = await support.run_handler(
            self.plugin.cmd_points_add, self.admin_event("积分增加 99999999")
        )
        self.assertIn("数量不能超过", texts[0])
        texts = await support.run_handler(
            self.plugin.cmd_points_add, self.admin_event("积分增加")
        )
        self.assertIn("用法", texts[0])

    async def test_admin_points_invalid_target(self):
        texts = await support.run_handler(
            self.plugin.cmd_points_add, self.admin_event("积分增加 10 aiocqhttp:")
        )
        self.assertIn("QQ 号格式不正确", texts[0])

    async def test_admin_points_mention_with_id(self):
        texts = await support.run_handler(
            self.plugin.cmd_points_add,
            self.admin_event("积分增加 30 @小明(10002)"),
        )
        self.assertIn("QQ 10002", texts[0])
        self.assertIn("0 → 30", texts[0])
        data = self.read_data()
        self.assertEqual(data["users"]["aiocqhttp:10002"]["points"], 30)
        self.assertFalse(any("(" in key for key in data["users"]))

    async def test_admin_points_mention_component(self):
        event = self.admin_event("积分增加 5 @小明")
        event._messages = [support.FakeAt("10003", "小明")]
        texts = await support.run_handler(self.plugin.cmd_points_add, event)
        self.assertIn("QQ 10003", texts[0])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10003"]["points"], 5)

    async def test_admin_points_cq_at(self):
        texts = await support.run_handler(
            self.plugin.cmd_points_add,
            self.admin_event("积分增加 7 [CQ:at,qq=10004]"),
        )
        self.assertIn("QQ 10004", texts[0])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10004"]["points"], 7)

    async def test_admin_points_unresolved_mention_rejected(self):
        texts = await support.run_handler(
            self.plugin.cmd_points_add,
            self.admin_event("积分增加 10 @不存在的人"),
        )
        self.assertIn("QQ 号格式不正确", texts[0])
        self.assertFalse(self.data_file.exists())

    # ------------------------------------------------------------------
    # 平台前缀（实例 ID 可能是 default 等，不能写死 aiocqhttp）
    # ------------------------------------------------------------------
    async def test_default_platform_follows_qq_instance(self):
        """目标标签按 QQ 适配器实例 ID 判断，而不是写死 aiocqhttp。"""
        self.context.platform_manager = support.FakePlatformManager(
            [support.FakePlatformInstance("default")]
        )
        event = support.FakeEvent(
            "积分增加 10 10002",
            sender_id="90000",
            umo="default:FriendMessage:90000",
            admin=True,
            platform_id="default",
        )
        texts = await support.run_handler(self.plugin.cmd_points_add, event)
        self.assertIn("QQ 10002", texts[0])
        self.assertEqual(self.read_data()["users"]["default:10002"]["points"], 10)

    async def test_non_numeric_target_rejected_on_qq_platform(self):
        """QQ 平台上无法解析的非数字目标要拒绝，不能建成伪用户。"""
        event = support.FakeEvent(
            "积分增加 10 某昵称",
            sender_id="90000",
            umo="default:FriendMessage:90000",
            admin=True,
            platform_id="default",
        )
        texts = await support.run_handler(self.plugin.cmd_points_add, event)
        self.assertIn("QQ 号格式不正确", texts[0])
        self.assertFalse(self.data_file.exists())

    async def test_non_numeric_target_allowed_off_qq_platform(self):
        """非 QQ 平台仍允许非数字 ID。"""
        event = support.FakeEvent(
            "积分增加 10 bob",
            sender_id="90000",
            umo="telegram:FriendMessage:90000",
            admin=True,
            platform_id="telegram",
            platform_name="telegram",
        )
        texts = await support.run_handler(self.plugin.cmd_points_add, event)
        self.assertIn("已为「用户 bob」增加 10 积分", texts[0])
        self.assertIn("telegram:bob", self.read_data()["users"])

    async def test_mention_keys_merged_on_startup(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.data_file.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "users": {
                        "aiocqhttp:10001": {
                            "points": 100,
                            "reserved": 0,
                            "last_checkin": "2026-12-07",
                        },
                        "aiocqhttp:小明(10001)": {
                            "points": 30,
                            "reserved": 10,
                            "streak": 1,
                            "total_checkin": 2,
                        },
                        "telegram:Bob(999)": {"points": 5},
                    },
                    "reservations": {
                        "r1": {
                            "user_key": "aiocqhttp:小明(10001)",
                            "amount": 10,
                            "status": "held",
                            "reason": "echo_submit",
                            "created_at": "2026-12-07T10:00:00+08:00",
                            "expires_at": "2099-12-07T10:10:00+08:00",
                        }
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        await self.plugin.initialize()
        data = self.read_data()
        self.assertNotIn("aiocqhttp:小明(10001)", data["users"])
        self.assertIn("telegram:Bob(999)", data["users"])
        user = data["users"]["aiocqhttp:10001"]
        self.assertEqual(user["points"], 130)
        self.assertEqual(user["reserved"], 10)
        self.assertEqual(user["total_checkin"], 2)
        self.assertEqual(
            data["reservations"]["r1"]["user_key"], "aiocqhttp:10001"
        )

    async def test_mention_keys_merged_for_any_platform(self):
        """伪用户合并不能只认 aiocqhttp 前缀（真实环境出现过 default:）。"""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.data_file.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "users": {
                        "default:1493123937": {
                            "points": 1000,
                            "reserved": 0,
                            "last_checkin": "2026-12-09",
                        },
                        "default:涨伥子(1493123937)": {
                            "points": 60,
                            "reserved": 0,
                            "streak": 0,
                            "total_checkin": 0,
                        },
                        "default:群饮水机，时不时提醒群友喝水(1625785694)": {
                            "points": 30,
                            "reserved": 0,
                        },
                        "default:1625785694": {
                            "points": 10,
                            "reserved": 0,
                        },
                    },
                    "reservations": {
                        "r1": {
                            "user_key": "default:涨伥子(1493123937)",
                            "amount": 10,
                            "status": "held",
                            "reason": "echo_submit",
                            "created_at": "2026-12-09T10:00:00+08:00",
                            "expires_at": "2099-12-09T10:10:00+08:00",
                        }
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        await self.plugin.initialize()
        data = self.read_data()
        self.assertEqual(
            sorted(data["users"]),
            ["default:1493123937", "default:1625785694"],
        )
        merged = data["users"]["default:1493123937"]
        self.assertEqual(merged["points"], 1060)
        self.assertEqual(
            data["users"]["default:1625785694"]["points"], 40
        )
        self.assertEqual(data["reservations"]["r1"]["user_key"], "default:1493123937")

    # ------------------------------------------------------------------
    # 预留保护
    # ------------------------------------------------------------------
    async def test_reduce_points_cannot_touch_reserved(self):
        await self.plugin.points_api.set_points("10001", 100)
        await self.plugin.points_api.reserve_points("10001", 40, "res-1")
        texts = await support.run_handler(
            self.plugin.cmd_points_reduce, self.admin_event("积分减少 80 10001")
        )
        self.assertIn("100 → 40", texts[0])
        self.assertIn("只扣可用积分", texts[0])

    async def test_set_points_below_reserved_fails(self):
        await self.plugin.points_api.set_points("10001", 100)
        await self.plugin.points_api.reserve_points("10001", 30, "res-1")
        texts = await support.run_handler(
            self.plugin.cmd_points_set, self.admin_event("积分设置 10 10001")
        )
        self.assertIn("调整积分失败", texts[0])
        self.assertIn("冻结积分", texts[0])
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10001"]["points"], 100)

    async def test_admin_command_uses_points_api(self):
        await support.run_handler(
            self.plugin.cmd_points_add, self.admin_event("积分增加 7 10002")
        )
        self.assertEqual(await self.plugin.points_api.get_points("10002"), 7)

    # ------------------------------------------------------------------
    # 持久化 / 迁移 / 链接
    # ------------------------------------------------------------------
    async def test_data_persists_across_plugin_instances(self):
        await self.checkin()
        other = self.new_plugin()
        texts = await support.run_handler(other.cmd_points, self.event("积分"))
        self.assertIn("我的积分：100", texts[0])

    async def test_corrupt_data_file_is_quarantined(self):
        self.data_file.parent.mkdir(parents=True, exist_ok=True)
        self.data_file.write_text("{ 这不是合法 JSON", encoding="utf-8")
        await self.checkin()
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10001"]["points"], 100)
        broken = list(self.data_file.parent.glob("points.json.broken-*"))
        self.assertEqual(len(broken), 1)

    async def test_no_temp_file_left_behind(self):
        await self.checkin()
        leftovers = list(self.data_dir.glob("*.tmp"))
        self.assertEqual(leftovers, [])

    # ------------------------------------------------------------------
    # 读失败保护
    # ------------------------------------------------------------------
    async def test_read_failure_does_not_overwrite_data(self):
        """读取失败不能当成空数据写回，覆盖真实文件。"""
        await self.checkin()
        original = self.data_file.read_text(encoding="utf-8")

        real_read_text = Path.read_text

        def locked_read_text(path, *args, **kwargs):
            if path == self.data_file:
                raise PermissionError(13, "模拟文件被占用")
            return real_read_text(path, *args, **kwargs)

        with (
            mock.patch.object(Path, "read_text", locked_read_text),
            self.assertRaises(OSError),
        ):
            async with self.plugin.store.transaction():
                pass
        self.assertEqual(self.data_file.read_text(encoding="utf-8"), original)

    async def test_checkin_reports_read_failure(self):
        """数据文件被占用时签到给出友好提示，而不是抛异常。"""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.data_file.write_text("{}", encoding="utf-8")
        real_read_text = Path.read_text

        def locked_read_text(path, *args, **kwargs):
            if path == self.data_file:
                raise PermissionError(13, "模拟文件被占用")
            return real_read_text(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", locked_read_text):
            texts = await self.checkin()
        self.assertIn("暂时无法读取", texts[0])

    async def test_missing_file_still_creates_data(self):
        """文件不存在仍按空数据启动并正常写入（回归）。"""
        self.assertFalse(self.data_file.exists())
        await self.checkin()
        self.assertEqual(self.read_data()["users"]["aiocqhttp:10001"]["points"], 100)

    async def test_corrupt_links_file_raises(self):
        """链接文件损坏时上抛，且不会被空数据覆盖。"""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.links_file.write_text("{ broken", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            await self.plugin.store.read_links()
        self.assertEqual(self.links_file.read_text(encoding="utf-8"), "{ broken")

    async def test_links_transaction(self):
        async with self.plugin.store.links_transaction() as data:
            data.setdefault("links", {})["astrbot_plugin_echo_cave"] = True
        links = await self.plugin.store.read_links()
        self.assertTrue(links["links"]["astrbot_plugin_echo_cave"])
        self.assertTrue(self.links_file.exists())

    async def test_migrate_legacy_users(self):
        legacy_dir = self.data_dir.parent / "astrbot_plugin_echo_cave"
        legacy_dir.mkdir(parents=True)
        legacy_file = legacy_dir / "echo_cave.json"
        legacy_file.write_text(
            '{"schema_version": 2, "users": {'
            '"aiocqhttp:10001": {"points": 120, "last_checkin": "2026-12-06", '
            '"streak": 3, "total_checkin": 12}}, "echoes": {}}',
            encoding="utf-8",
        )
        await self.plugin.initialize()
        data = self.read_data()
        user = data["users"]["aiocqhttp:10001"]
        self.assertEqual(user["points"], 120)
        self.assertEqual(user["reserved"], 0)
        self.assertEqual(user["last_checkin"], "2026-12-06")
        self.assertEqual(user["streak"], 3)
        self.assertEqual(user["total_checkin"], 12)
        # 只读迁移：旧文件保持原样
        self.assertTrue(legacy_file.exists())

    async def test_migrate_does_not_overwrite_existing_points(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.data_file.write_text(
            '{"schema_version": 1, "users": {"aiocqhttp:10001": {"points": 5}}, '
            '"reservations": {}}',
            encoding="utf-8",
        )
        legacy_dir = self.data_dir.parent / "astrbot_plugin_echo_cave"
        legacy_dir.mkdir(parents=True)
        (legacy_dir / "echo_cave.json").write_text(
            '{"users": {"aiocqhttp:10001": {"points": 999}}}', encoding="utf-8"
        )
        await self.plugin.initialize()
        self.assertEqual(
            self.read_data()["users"]["aiocqhttp:10001"]["points"], 5
        )

    async def test_migrate_from_archived_legacy_file(self):
        legacy_dir = self.data_dir.parent / "astrbot_plugin_echo_cave"
        legacy_dir.mkdir(parents=True)
        (legacy_dir / "echo_cave.json.migrated-20261207120000").write_text(
            '{"users": {"aiocqhttp:10002": {"points": 42}}}', encoding="utf-8"
        )
        await self.plugin.initialize()
        self.assertEqual(
            self.read_data()["users"]["aiocqhttp:10002"]["points"], 42
        )

    async def test_archive_when_echoes_file_also_exists(self):
        legacy_dir = self.data_dir.parent / "astrbot_plugin_echo_cave"
        legacy_dir.mkdir(parents=True)
        legacy_file = legacy_dir / "echo_cave.json"
        legacy_file.write_text(
            '{"users": {"aiocqhttp:10001": {"points": 10}}, "echoes": {}}',
            encoding="utf-8",
        )
        (legacy_dir / "echoes.json").write_text("{}", encoding="utf-8")
        await self.plugin.initialize()
        self.assertFalse(legacy_file.exists())
        archived = list(legacy_dir.glob("echo_cave.json.migrated-*"))
        self.assertEqual(len(archived), 1)

    # ------------------------------------------------------------------
    # 对外接口
    # ------------------------------------------------------------------
    async def test_get_points_api_helper(self):
        from types import SimpleNamespace

        self.context.registered["astrbot_plugin_points"] = SimpleNamespace(
            activated=True, star_cls=self.plugin
        )
        self.assertIs(main.get_points_api(self.context), self.plugin.points_api)

    async def test_get_points_api_helper_returns_none(self):
        from types import SimpleNamespace

        self.assertIsNone(main.get_points_api(self.context))
        self.context.registered["astrbot_plugin_points"] = SimpleNamespace(
            activated=False, star_cls=self.plugin
        )
        self.assertIsNone(main.get_points_api(self.context))
        self.context.registered["astrbot_plugin_points"] = SimpleNamespace(
            activated=True, star_cls=None
        )
        self.assertIsNone(main.get_points_api(self.context))

    async def test_web_routes_registered(self):
        routes = [item[0] for item in self.context.web_routes]
        self.assertIn("/astrbot_plugin_points/overview", routes)
        self.assertIn("/astrbot_plugin_points/plugins", routes)
        self.assertIn("/astrbot_plugin_points/plugins/<name>/config", routes)
        self.assertIn("/astrbot_plugin_points/users", routes)
        self.assertIn("/astrbot_plugin_points/users/adjust", routes)
        self.assertIn("/astrbot_plugin_points/echo/status", routes)
        self.assertIn("/astrbot_plugin_points/echo/list", routes)
        self.assertIn("/astrbot_plugin_points/echo/create", routes)
        self.assertIn(
            "/astrbot_plugin_points/echo/<echo_id>/review", routes
        )
        self.assertIn(
            "/astrbot_plugin_points/echo/<echo_id>/update", routes
        )
        self.assertIn(
            "/astrbot_plugin_points/echo/<echo_id>/delete", routes
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""积分插件：积分中心面板后端 API 测试。

运行方式：

    python tests/test_panel_api.py -v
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

DEFAULT_CONFIG = {
    "checkin_points": 10,
    "timezone": "",
    "max_points": 1_000_000,
    "reservation_ttl_seconds": 600,
    "managed_authors": ["zcz712"],
}


class FakeRequest:
    def __init__(self, username="admin", body=None) -> None:
        self.username = username
        self.body = body if body is not None else {}

    async def json(self, default=None):
        return self.body if self.body is not None else default


class PanelAPITestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmpdir = support.make_tmp_dir()
        self.data_dir = (
            self._tmpdir / "data" / "plugin_data" / "astrbot_plugin_points"
        )
        self._old_resolver = main._resolve_data_dir
        main._resolve_data_dir = lambda: self.data_dir
        self.context = support.FakeContext()
        config = stub_astrbot.AstrBotConfig(DEFAULT_CONFIG)
        self.plugin = main.PointsPlugin(self.context, config)
        self.request = FakeRequest()
        self.panel = self.plugin.panel
        self.panel._request_getter = lambda: self.request

        echo_config = stub_astrbot.AstrBotConfig(
            {"submit_cost": 30, "admin_qq": "", "token": "top-secret"}
        )
        echo_schema = {
            "submit_cost": {"type": "int", "default": 30, "description": "投稿消耗"},
            "admin_qq": {"type": "string", "default": ""},
            "token": {"type": "string", "default": "", "secret": True},
            "notify": {"type": "bool", "default": True},
            "tags": {"type": "list", "default": []},
        }
        self.echo = support.FakeStarMeta(
            "astrbot_plugin_echo_cave",
            author="zcz712",
            display_name="回声洞",
            version="2.0.0",
            config=echo_config,
            schema=echo_schema,
        )
        self.other = support.FakeStarMeta(
            "astrbot_plugin_other",
            author="someone",
            config=stub_astrbot.AstrBotConfig(),
        )
        self.inactive = support.FakeStarMeta(
            "astrbot_plugin_sleep",
            author="zcz712",
            activated=False,
            config=stub_astrbot.AstrBotConfig(),
        )
        self.context.stars = [self.echo, self.other, self.inactive]

    async def asyncTearDown(self) -> None:
        await self.plugin.terminate()
        main._resolve_data_dir = self._old_resolver
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        with contextlib.suppress(OSError):
            support.TMP_ROOT.rmdir()

    async def link_echo(self) -> None:
        self.request.body = {"name": "astrbot_plugin_echo_cave", "linked": True}
        response = await self.panel.handle_link()
        self.assertEqual(response.status_code, 200)

    # ------------------------------------------------------------------
    # 鉴权
    # ------------------------------------------------------------------
    async def test_handlers_require_login(self):
        self.request.username = None
        handlers = [
            self.panel.handle_overview(),
            self.panel.handle_plugins(),
            self.panel.handle_link(),
            self.panel.handle_config_get("astrbot_plugin_echo_cave"),
            self.panel.handle_config_post("astrbot_plugin_echo_cave"),
            self.panel.handle_reservations(),
            self.panel.handle_cleanup(),
            self.panel.handle_release("r1"),
        ]
        for coroutine in handlers:
            response = await coroutine
            self.assertEqual(response.status_code, 401)

    # ------------------------------------------------------------------
    # 概览 / 插件检测
    # ------------------------------------------------------------------
    async def test_overview(self):
        await self.plugin.points_api.set_points("10001", 100)
        await self.plugin.points_api.reserve_points("10001", 30, "r1")
        response = await self.panel.handle_overview()
        data = response.data
        self.assertEqual(response.status_code, 200)
        self.assertEqual(data["users"], 1)
        self.assertEqual(data["total_points"], 100)
        self.assertEqual(data["reserved"], 30)
        self.assertEqual(data["held_reservations"], 1)
        self.assertEqual(data["managed_plugins"], 2)  # 回声洞 + 未启用插件
        self.assertEqual(data["linked_plugins"], 0)
        self.assertEqual(data["managed_authors"], ["zcz712"])

    async def test_plugins_filter_by_author(self):
        response = await self.panel.handle_plugins()
        names = [item["name"] for item in response.data]
        self.assertEqual(names, ["astrbot_plugin_echo_cave", "astrbot_plugin_sleep"])
        self.assertNotIn("astrbot_plugin_other", names)
        self.assertNotIn("astrbot_plugin_points", names)
        echo = next(
            item
            for item in response.data
            if item["name"] == "astrbot_plugin_echo_cave"
        )
        sleep = next(
            item for item in response.data if item["name"] == "astrbot_plugin_sleep"
        )
        self.assertTrue(echo["linked"] is False)
        self.assertTrue(echo["has_config"])
        self.assertTrue(sleep["activated"] is False)
        self.assertFalse(sleep["linkable"])

    # ------------------------------------------------------------------
    # 链接
    # ------------------------------------------------------------------
    async def test_link_toggle_writes_links_file(self):
        self.request.body = {"name": "astrbot_plugin_echo_cave", "linked": True}
        response = await self.panel.handle_link()
        self.assertEqual(response.data["linked"], True)
        links = await self.plugin.store.read_links()
        self.assertTrue(links["links"]["astrbot_plugin_echo_cave"])
        self.assertTrue((self.data_dir / "links.json").exists())

        self.request.body = {"name": "astrbot_plugin_echo_cave", "linked": False}
        response = await self.panel.handle_link()
        self.assertEqual(response.data["linked"], False)
        links = await self.plugin.store.read_links()
        self.assertNotIn("astrbot_plugin_echo_cave", links["links"])

    async def test_link_rejects_unknown_and_foreign(self):
        self.request.body = {"name": "missing_plugin", "linked": True}
        response = await self.panel.handle_link()
        self.assertEqual(response.status_code, 404)

        self.request.body = {"name": "astrbot_plugin_other", "linked": True}
        response = await self.panel.handle_link()
        self.assertEqual(response.status_code, 403)

    async def test_link_rejects_inactive(self):
        self.request.body = {"name": "astrbot_plugin_sleep", "linked": True}
        response = await self.panel.handle_link()
        self.assertEqual(response.status_code, 400)

    async def test_link_rejects_empty_name(self):
        self.request.body = {"name": "", "linked": True}
        response = await self.panel.handle_link()
        self.assertEqual(response.status_code, 400)

    # ------------------------------------------------------------------
    # 配置读取
    # ------------------------------------------------------------------
    async def test_config_get_hides_secret(self):
        response = await self.panel.handle_config_get("astrbot_plugin_echo_cave")
        data = response.data
        self.assertEqual(response.status_code, 200)
        self.assertEqual(data["values"]["submit_cost"], 30)
        self.assertNotIn("token", data["values"])
        self.assertTrue(data["secrets"]["token"])
        self.assertFalse(data["readonly"])

    async def test_config_get_readonly_without_config(self):
        self.echo.config = None
        response = await self.panel.handle_config_get("astrbot_plugin_echo_cave")
        self.assertTrue(response.data["readonly"])
        self.assertEqual(response.data["values"], {})

    async def test_config_get_unknown_plugin(self):
        response = await self.panel.handle_config_get("missing")
        self.assertEqual(response.status_code, 404)

    # ------------------------------------------------------------------
    # 配置保存
    # ------------------------------------------------------------------
    async def test_config_save_requires_link(self):
        self.request.body = {"values": {"submit_cost": 50}}
        response = await self.panel.handle_config_post("astrbot_plugin_echo_cave")
        self.assertEqual(response.status_code, 409)

    async def test_config_save_updates_and_persists(self):
        await self.link_echo()
        self.request.body = {
            "values": {"submit_cost": 50, "notify": False, "tags": '["a", "b"]'}
        }
        response = await self.panel.handle_config_post("astrbot_plugin_echo_cave")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["saved"])
        self.assertIn("submit_cost", response.data["saved_keys"])
        self.assertEqual(self.echo.config["submit_cost"], 50)
        self.assertEqual(self.echo.config["notify"], False)
        self.assertEqual(self.echo.config["tags"], ["a", "b"])
        self.assertEqual(self.echo.config.saved["submit_cost"], 50)

    async def test_config_save_rejects_unknown_key(self):
        await self.link_echo()
        self.request.body = {"values": {"not_in_schema": 1}}
        response = await self.panel.handle_config_post("astrbot_plugin_echo_cave")
        self.assertEqual(response.status_code, 400)
        self.assertIn("未知配置项", response.data["error"])

    async def test_config_save_rejects_wrong_type(self):
        await self.link_echo()
        self.request.body = {"values": {"submit_cost": "abc"}}
        response = await self.panel.handle_config_post("astrbot_plugin_echo_cave")
        self.assertEqual(response.status_code, 400)
        self.assertIn("必须是整数", response.data["error"])

    async def test_config_save_secret_empty_keeps_old_value(self):
        await self.link_echo()
        self.request.body = {"values": {"token": ""}}
        response = await self.panel.handle_config_post("astrbot_plugin_echo_cave")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.echo.config["token"], "top-secret")

    async def test_config_save_secret_new_value(self):
        await self.link_echo()
        self.request.body = {"values": {"token": "new-secret"}}
        response = await self.panel.handle_config_post("astrbot_plugin_echo_cave")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.echo.config["token"], "new-secret")

    # ------------------------------------------------------------------
    # 预留维护
    # ------------------------------------------------------------------
    async def test_reservations_list(self):
        await self.plugin.points_api.set_points("10001", 100)
        await self.plugin.points_api.reserve_points("10001", 30, "r1")
        response = await self.panel.handle_reservations()
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["id"], "r1")
        self.assertEqual(response.data[0]["amount"], 30)
        self.assertEqual(response.data[0]["status"], "held")

    async def test_cleanup_expired(self):
        clock = FakeClock(datetime(2026, 12, 7, 10, 0, 0, tzinfo=timezone.utc))
        self.plugin.points_api._now = clock
        await self.plugin.points_api.set_points("10001", 100)
        await self.plugin.points_api.reserve_points("10001", 30, "r1", ttl_seconds=10)
        clock.advance(11)
        response = await self.panel.handle_cleanup()
        self.assertEqual(response.data["expired"], 1)
        self.assertEqual(
            await self.plugin.points_api.get_available_points("10001"), 100
        )

    async def test_release_reservation(self):
        await self.plugin.points_api.set_points("10001", 100)
        await self.plugin.points_api.reserve_points("10001", 30, "r1")
        response = await self.panel.handle_release("r1")
        self.assertEqual(response.status_code, 200)
        reservation = await self.plugin.points_api.get_reservation("r1")
        self.assertEqual(reservation.status, "released")

    async def test_release_committed_fails(self):
        await self.plugin.points_api.set_points("10001", 100)
        await self.plugin.points_api.reserve_points("10001", 30, "r1")
        await self.plugin.points_api.commit_reservation("r1")
        response = await self.panel.handle_release("r1")
        self.assertEqual(response.status_code, 400)

    # ------------------------------------------------------------------
    # 页面资源
    # ------------------------------------------------------------------
    async def test_panel_page_uses_module_script_and_waits_for_bridge(self):
        """AstrBot 把 Bridge SDK 注入到 </body> 前，普通脚本会先于 SDK 执行。"""
        html = (
            support.PLUGIN_DIR / "views" / "points-panel" / "index.html"
        ).read_text(encoding="utf-8")
        self.assertIn('type="module"', html)
        script = (
            support.PLUGIN_DIR / "views" / "points-panel" / "app.js"
        ).read_text(encoding="utf-8")
        self.assertIn("AstrBotPluginView", script)
        self.assertIn("waitForBridge", script)


class FakeClock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: int) -> None:
        self.moment += timedelta(seconds=seconds)


if __name__ == "__main__":
    unittest.main(verbosity=2)

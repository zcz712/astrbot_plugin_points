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
    def __init__(self, username="admin", body=None, query=None) -> None:
        self.username = username
        self.body = body if body is not None else {}
        self.query = query if query is not None else {}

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
        self.echo_admin_fake = support.FakeEchoAdmin()
        self.echo_chamber = support.make_echo_star(self.echo_admin_fake)
        self.context.stars = [
            self.echo,
            self.other,
            self.inactive,
            self.echo_chamber,
        ]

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
        self.assertNotIn("total_points", data)
        self.assertEqual(data["reserved"], 30)
        self.assertEqual(data["held_reservations"], 1)
        self.assertEqual(data["managed_plugins"], 3)  # 回声洞 + 未启用插件 + 回声洞新
        self.assertEqual(data["linked_plugins"], 0)
        self.assertEqual(data["managed_authors"], ["zcz712"])

    async def test_plugins_filter_by_author(self):
        response = await self.panel.handle_plugins()
        names = [item["name"] for item in response.data]
        self.assertEqual(
            names,
            [
                "astrbot_plugin_echo_cave",
                "astrbot_plugin_echo_chamber",
                "astrbot_plugin_sleep",
            ],
        )
        self.assertNotIn("astrbot_plugin_other", names)
        self.assertNotIn("astrbot_plugin_points", names)
        echo = next(
            item
            for item in response.data
            if item["name"] == "astrbot_plugin_echo_cave"
        )
        chamber = next(
            item
            for item in response.data
            if item["name"] == "astrbot_plugin_echo_chamber"
        )
        sleep = next(
            item for item in response.data if item["name"] == "astrbot_plugin_sleep"
        )
        self.assertTrue(echo["linked"] is False)
        self.assertTrue(echo["has_config"])
        self.assertFalse(echo["has_echo_admin"])
        self.assertTrue(chamber["has_echo_admin"])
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
    # 用户积分：查询
    # ------------------------------------------------------------------
    async def _seed_users(self):
        await self.plugin.points_api.set_points("10002", 80)
        await self.plugin.points_api.set_points("10001", 30)
        await self.plugin.points_api.reserve_points("10001", 10, "res-1")

    async def test_users_requires_login(self):
        self.request.username = None
        response = await self.panel.handle_users()
        self.assertEqual(response.status_code, 401)
        self.request.body = {"user_id": "10001", "action": "add", "amount": 1}
        response = await self.panel.handle_user_adjust()
        self.assertEqual(response.status_code, 401)
        self.request.username = "admin"

    async def test_users_list_sorted_and_paginated(self):
        await self._seed_users()
        response = await self.panel.handle_users()
        data = response.data
        self.assertEqual(data["total"], 2)
        self.assertEqual(
            [item["key"] for item in data["items"]],
            ["aiocqhttp:10001", "aiocqhttp:10002"],
        )
        first = data["items"][0]
        self.assertEqual(first["points"], 30)
        self.assertEqual(first["reserved"], 10)
        self.assertEqual(first["available"], 20)
        self.assertIn("streak", first)
        self.assertIn("checked_in_today", first)
        self.assertEqual(data["max_points"], 1_000_000)

        self.request.query = {"page_size": "1", "page": "2"}
        data = (await self.panel.handle_users()).data
        self.assertEqual(data["total_pages"], 2)
        self.assertEqual(
            [item["key"] for item in data["items"]], ["aiocqhttp:10002"]
        )

    async def test_users_list_query_filters(self):
        await self._seed_users()
        self.request.query = {"q": "10002"}
        data = (await self.panel.handle_users()).data
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["user_id"], "10002")

        self.request.query = {"q": "@10001"}
        data = (await self.panel.handle_users()).data
        self.assertEqual(data["total"], 1)

        self.request.query = {"q": "不存在", "page_size": "500"}
        data = (await self.panel.handle_users()).data
        self.assertEqual(data["total"], 0)
        self.assertEqual(data["page_size"], 100)

    # ------------------------------------------------------------------
    # 用户积分：调整
    # ------------------------------------------------------------------
    async def _adjust(self, **body):
        self.request.body = body
        return await self.panel.handle_user_adjust()

    async def test_adjust_add_creates_and_updates(self):
        response = await self._adjust(
            user_id="10002", action="add", amount=30
        )
        data = response.data
        self.assertEqual(response.status_code, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["change"]["before"], 0)
        self.assertEqual(data["change"]["after"], 30)
        self.assertEqual(data["profile"]["points"], 30)
        links_or_users = (await self.plugin.store.read()).get("users")
        self.assertEqual(links_or_users["aiocqhttp:10002"]["points"], 30)

    async def test_adjust_accepts_full_key_and_rejects_bad_forms(self):
        response = await self._adjust(
            user_id="aiocqhttp:10002", action="add", amount=5
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["profile"]["key"], "aiocqhttp:10002")

        for bad in (
            {"user_id": "abc", "action": "add", "amount": 1},
            {"user_id": "", "action": "add", "amount": 1},
            {"user_id": "a:b:c", "action": "add", "amount": 1},
        ):
            response = await self._adjust(**bad)
            self.assertEqual(response.status_code, 400, bad)

    async def test_adjust_reduce_only_available(self):
        await self.plugin.points_api.set_points("10001", 100)
        await self.plugin.points_api.reserve_points("10001", 30, "res-1")
        response = await self._adjust(
            user_id="10001", action="reduce", amount=90
        )
        self.assertEqual(response.status_code, 200)
        # 只能扣到冻结线：100 - 90 → max(30, 10) = 30
        self.assertEqual(response.data["change"]["after"], 30)
        self.assertIn("可用积分", response.data["message"])

    async def test_adjust_set_below_reserved_fails(self):
        await self.plugin.points_api.set_points("10001", 100)
        await self.plugin.points_api.reserve_points("10001", 30, "res-1")
        response = await self._adjust(user_id="10001", action="set", amount=10)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            (await self.plugin.store.read())["users"]["aiocqhttp:10001"][
                "points"
            ],
            100,
        )

    async def test_adjust_missing_user_rules(self):
        response = await self._adjust(
            user_id="10002", action="reduce", amount=5
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("没有积分记录", response.data["error"])
        response = await self._adjust(user_id="10002", action="set", amount=10)
        self.assertEqual(response.status_code, 400)
        # 设置为 0 不建档，直接返回零值档案
        response = await self._adjust(user_id="10002", action="set", amount=0)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["profile"]["points"], 0)
        self.assertNotIn(
            "aiocqhttp:10002", (await self.plugin.store.read()).get("users") or {}
        )

    async def test_adjust_add_capped_note(self):
        await self.plugin.points_api.set_points("10001", 999_999)
        response = await self._adjust(
            user_id="10001", action="add", amount=10
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["change"]["delta"], 1)
        self.assertIn("上限", response.data["message"])

    async def test_adjust_invalid_amount_and_action(self):
        for body in (
            {"user_id": "10002", "action": "add", "amount": "abc"},
            {"user_id": "10002", "action": "add", "amount": True},
            {"user_id": "10002", "action": "add", "amount": -1},
            {"user_id": "10002", "action": "multiply", "amount": 1},
            {"user_id": "10002", "action": "add"},
            {"user_id": "10002", "action": "add", "amount": 2_000_000},
        ):
            response = await self._adjust(**body)
            self.assertEqual(response.status_code, 400, body)

    async def test_adjust_uses_qq_instance_platform(self):
        """裸 QQ 号落到 QQ 适配器实例的 ID，而不是写死的 aiocqhttp。"""
        self.context.platform_manager = support.FakePlatformManager(
            [support.FakePlatformInstance("default")]
        )
        response = await self._adjust(user_id="10002", action="add", amount=10)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["profile"]["key"], "default:10002")
        users = (await self.plugin.store.read()).get("users") or {}
        self.assertIn("default:10002", users)

    async def test_adjust_accepts_full_key_verbatim(self):
        """完整用户键原样生效，不受默认平台影响。"""
        self.context.platform_manager = support.FakePlatformManager(
            [support.FakePlatformInstance("default")]
        )
        response = await self._adjust(
            user_id="aiocqhttp:10003", action="add", amount=5
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["profile"]["key"], "aiocqhttp:10003")

    # ------------------------------------------------------------------
    # 回声洞管理代理
    # ------------------------------------------------------------------
    async def _link_chamber(self):
        self.request.body = {"name": support.ECHO_PLUGIN_NAME, "linked": True}
        response = await self.panel.handle_link()
        self.assertEqual(response.status_code, 200)

    async def test_echo_handlers_require_login(self):
        self.request.username = None
        handlers = [
            self.panel.handle_echo_status(),
            self.panel.handle_echo_list(),
            self.panel.handle_echo_create(),
            self.panel.handle_echo_review("1"),
            self.panel.handle_echo_update("1"),
            self.panel.handle_echo_delete("1"),
        ]
        for coroutine in handlers:
            response = await coroutine
            self.assertEqual(response.status_code, 401)

    async def test_echo_status_reasons(self):
        self.context.stars = [
            item
            for item in self.context.stars
            if item.name != support.ECHO_PLUGIN_NAME
        ]
        response = await self.panel.handle_echo_status()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["available"])
        self.assertEqual(response.data["reason"], "not_installed")

        self.context.stars.append(
            support.make_echo_star(author="someone", with_admin=True)
        )
        response = await self.panel.handle_echo_status()
        self.assertEqual(response.data["reason"], "not_managed")

        self.context.stars[-1] = support.make_echo_star(activated=False)
        response = await self.panel.handle_echo_status()
        self.assertEqual(response.data["reason"], "inactive")

        self.context.stars[-1] = support.make_echo_star(with_admin=False)
        response = await self.panel.handle_echo_status()
        self.assertEqual(response.data["reason"], "unsupported")

        self.context.stars[-1] = support.make_echo_star(self.echo_admin_fake)
        response = await self.panel.handle_echo_status()
        self.assertEqual(response.data["reason"], "not_linked")
        self.assertFalse(response.data["linked"])

    async def test_echo_writes_rejected_before_link(self):
        self.request.body = {"approve": True}
        response = await self.panel.handle_echo_review("1")
        self.assertEqual(response.status_code, 409)
        self.assertIn("尚未链接到积分中心", response.data["error"])

    async def test_echo_status_ok_after_link(self):
        await self._link_chamber()
        self.echo_admin_fake.seed(status="pending")
        self.echo_admin_fake.seed(status="approved")
        self.echo_admin_fake.seed(status="rejected")
        response = await self.panel.handle_echo_status()
        data = response.data
        self.assertTrue(data["available"])
        self.assertEqual(data["reason"], "ok")
        self.assertEqual(data["counts"]["pending"], 1)
        self.assertEqual(data["counts"]["approved"], 1)
        self.assertEqual(data["counts"]["rejected"], 1)
        self.assertEqual(data["version"], 1)

    async def test_echo_list_params_passthrough(self):
        await self._link_chamber()
        self.echo_admin_fake.seed(status="pending")
        self.echo_admin_fake.seed(status="approved")
        self.request.query = {
            "status": "pending",
            "mode": "anonymous",
            "q": "内容",
            "page": "2",
            "page_size": "10",
        }
        response = await self.panel.handle_echo_list()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.echo_admin_fake.calls[-1],
            ("list", "pending", "anonymous", "内容", 2, 10),
        )

    async def test_echo_review_flow(self):
        await self._link_chamber()
        self.echo_admin_fake.seed(status="pending")
        self.request.body = {"approve": True, "reason": ""}
        response = await self.panel.handle_echo_review("1")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["ok"])
        self.assertEqual(response.data["echo"]["status"], "approved")
        call = self.echo_admin_fake.calls[-1]
        self.assertEqual(call[0], "review")
        self.assertTrue(call[2])
        self.assertEqual(call[4], "WebUI:admin")

        self.request.body = {"approve": True}
        response = await self.panel.handle_echo_review("1")
        self.assertEqual(response.status_code, 409)

        self.request.body = {"approve": True}
        response = await self.panel.handle_echo_review("99")
        self.assertEqual(response.status_code, 404)

        self.request.body = {"approve": "yes"}
        response = await self.panel.handle_echo_review("1")
        self.assertEqual(response.status_code, 400)

    async def test_echo_create_and_update_and_delete(self):
        await self._link_chamber()
        self.request.body = {"content": "面板添加", "mode": "anonymous"}
        response = await self.panel.handle_echo_create()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["created"]), 1)
        self.assertEqual(
            self.echo_admin_fake.calls[-1][6], "WebUI:admin"
        )

        self.request.body = {"content": "   "}
        response = await self.panel.handle_echo_create()
        self.assertEqual(response.status_code, 400)

        self.request.body = {"content": "新正文", "mode": "public", "nickname": "夜莺"}
        response = await self.panel.handle_echo_update("1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.echo_admin_fake.calls[-1][2]["nickname"], "夜莺")

        self.request.body = {"content": 123}
        response = await self.panel.handle_echo_update("1")
        self.assertEqual(response.status_code, 400)

        self.request.body = {}
        response = await self.panel.handle_echo_update("1")
        self.assertEqual(response.status_code, 400)

        response = await self.panel.handle_echo_delete("1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.echo_admin_fake.echoes, {})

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

    async def test_panel_page_matches_new_features(self):
        """概览不再展示全站总积分；包含用户积分与回声洞管理两个标签页。"""
        html = (
            support.PLUGIN_DIR / "views" / "points-panel" / "index.html"
        ).read_text(encoding="utf-8")
        self.assertNotIn("stat-points", html)
        self.assertNotIn("总积分", html)
        self.assertIn('id="panel-users"', html)
        self.assertIn('id="panel-echo"', html)
        script = (
            support.PLUGIN_DIR / "views" / "points-panel" / "app.js"
        ).read_text(encoding="utf-8")
        self.assertIn("users/adjust", script)
        self.assertIn("echo/status", script)
        self.assertIn("echo/create", script)

    async def test_panel_page_never_uses_blocked_browser_dialogs(self):
        """插件页 iframe 的 sandbox 会拦截 window.confirm/alert，必须用页面内弹窗。"""
        script = (
            support.PLUGIN_DIR / "views" / "points-panel" / "app.js"
        ).read_text(encoding="utf-8")
        html = (
            support.PLUGIN_DIR / "views" / "points-panel" / "index.html"
        ).read_text(encoding="utf-8")
        self.assertNotIn("window.confirm(", script)
        self.assertNotIn("window.alert(", script)
        self.assertNotIn("window.prompt(", script)
        self.assertIn('id="dialog-confirm"', html)
        self.assertIn("confirmDialog", script)

    async def test_panel_page_targets_full_user_key(self):
        """行操作按钮必须携带完整用户键，避免落错平台前缀。"""
        script = (
            support.PLUGIN_DIR / "views" / "points-panel" / "app.js"
        ).read_text(encoding="utf-8")
        self.assertIn("data-user-add=", script)
        self.assertIn("escapeHtml(\n              user.key\n            )", script)
        stale_button = 'data-user-add="${escapeHtml(\n              user.user_id'
        self.assertNotIn(stale_button, script)
        self.assertIn("default_platform", script)


class FakeClock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: int) -> None:
        self.moment += timedelta(seconds=seconds)


if __name__ == "__main__":
    unittest.main(verbosity=2)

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
from types import SimpleNamespace
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

import stub_astrbot  # noqa: E402

stub_astrbot.install()
logging.getLogger("astrbot-test").setLevel(logging.CRITICAL)

import support  # noqa: E402

main = support.load_main()
import panel as panel_module  # noqa: E402

DEFAULT_CONFIG = {
    "checkin_points": 10,
    "timezone": "",
    "max_points": 1_000_000,
    "reservation_ttl_seconds": 600,
    "managed_authors": ["zcz712"],
}
FAKE_SUITE_PLUGIN = "astrbot_plugin_x"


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

    # ------------------------------------------------------------------
    # 用户积分：重置签到状态（调试用，不动积分）
    # ------------------------------------------------------------------
    async def _checkin_reset(self, **body):
        self.request.body = body
        return await self.panel.handle_user_checkin_reset()

    async def test_checkin_reset_requires_login(self):
        self.request.username = None
        self.request.body = {"user_id": "10001", "mode": "yesterday"}
        response = await self.panel.handle_user_checkin_reset()
        self.assertEqual(response.status_code, 401)
        self.request.username = "admin"

    async def test_checkin_reset_yesterday_allows_recheckin_with_streak(self):
        await self.plugin.points_api.checkin("aiocqhttp:10001")
        response = await self._checkin_reset(user_id="10001", mode="yesterday")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["changed"])
        record = (await self.plugin.store.read())["users"]["aiocqhttp:10001"]
        today = self.plugin._today()
        self.assertNotEqual(record["last_checkin"], today)
        self.assertEqual(record["points"], 10)  # 积分不动

        # 解除后可再签：连续天数 +1，积分照常发放
        result = await self.plugin.points_api.checkin("aiocqhttp:10001")
        self.assertFalse(result.already_checked_in)
        self.assertEqual(result.streak, 2)
        self.assertEqual(result.points, 20)

    async def test_checkin_reset_yesterday_noop_when_not_checked_in(self):
        await self.plugin.points_api.add_points("aiocqhttp:10001", 5)
        response = await self._checkin_reset(user_id="10001", mode="yesterday")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["changed"])
        self.assertIn("无需重置", response.data["message"])

    async def test_checkin_reset_clear_wipes_checkin_only(self):
        await self.plugin.points_api.checkin("aiocqhttp:10001")
        response = await self._checkin_reset(user_id="10001", mode="clear")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["changed"])
        record = (await self.plugin.store.read())["users"]["aiocqhttp:10001"]
        self.assertEqual(record["last_checkin"], "")
        self.assertEqual(record["streak"], 0)
        self.assertEqual(record["total_checkin"], 0)
        self.assertEqual(record["points"], 10)  # 积分不变
        # 再次签到按首签处理
        result = await self.plugin.points_api.checkin("aiocqhttp:10001")
        self.assertEqual(result.streak, 1)
        self.assertEqual(result.total_checkin, 1)

    async def test_checkin_reset_validations(self):
        cases = [
            ({"user_id": "10001", "mode": "nope"}, "mode 必须是"),
            ({"user_id": "", "mode": "yesterday"}, "user_id 不能为空"),
            ({"user_id": "abc", "mode": "yesterday"}, "纯数字"),
            ({"user_id": "99999", "mode": "yesterday"}, "没有积分 / 签到记录"),
            ({"mode": "yesterday"}, "user_id 不能为空"),
        ]
        for body, fragment in cases:
            response = await self._checkin_reset(**body)
            self.assertEqual(response.status_code, 400, body)
            self.assertIn(fragment, response.data["error"])
        # 没有记录的用户不会被建档
        self.assertNotIn("aiocqhttp:99999", (await self.plugin.store.read())["users"])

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
    # 积分中心自身设置
    # ------------------------------------------------------------------
    async def test_settings_require_login(self):
        self.request.username = None
        self.assertEqual((await self.panel.handle_settings_get()).status_code, 401)
        self.assertEqual((await self.panel.handle_settings_post()).status_code, 401)
        self.request.username = "admin"

    async def test_settings_get_only_exposes_managed_keys(self):
        data = (await self.panel.handle_settings_get()).data
        self.assertEqual(
            sorted(data["schema"]),
            [
                "checkin_card",
                "checkin_points",
                "max_points",
                "reservation_ttl_seconds",
                "timezone",
            ],
        )
        self.assertNotIn("managed_authors", data["schema"])
        self.assertEqual(data["values"]["checkin_points"], 10)
        self.assertFalse(data["readonly"])

    async def test_settings_get_fills_checkin_card_defaults(self):
        """配置里没有 checkin_card 分组时，读取要按 schema 补齐默认值。"""
        data = (await self.panel.handle_settings_get()).data
        card = data["values"]["checkin_card"]
        self.assertTrue(card["enabled"])
        self.assertEqual(card["card_side"], "auto")
        self.assertEqual(card["layout"], "side")
        self.assertEqual(card["mirror_character"], True)
        self.assertEqual(card["backgrounds"], [])
        self.assertEqual(card["boarding_backgrounds"], [])
        self.assertEqual(card["boarding_background_dir"], "")
        self.assertEqual(card["background_dir"], "")
        self.assertEqual(card["font_path"], "")
        self.assertEqual(card["text"]["title"], "CHECK IN WITH TIANYI")
        self.assertIn("slogan", card["text"])

    async def test_settings_save_merges_checkin_card(self):
        self.request.body = {
            "values": {
                "checkin_card": {
                    "enabled": False,
                    "card_side": "left",
                    "text": {"slogan": "自定义标语 {name}"},
                }
            }
        }
        response = await self.panel.handle_settings_post()
        self.assertEqual(response.status_code, 200, response.data)
        card = self.plugin.config["checkin_card"]
        self.assertFalse(card["enabled"])
        self.assertEqual(card["card_side"], "left")
        self.assertEqual(card["text"]["slogan"], "自定义标语 {name}")
        # backgrounds 由上传接口维护，保存不触碰（未上传过时没有该键）
        self.assertEqual(card.get("backgrounds", []), [])
        self.assertEqual(self.plugin.config.saved["checkin_card"]["enabled"], False)
        # 之后再保存别的设置项，卡片配置保持不变
        self.request.body = {"values": {"checkin_points": 66}}
        response = await self.panel.handle_settings_post()
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.plugin.config["checkin_card"]["card_side"], "left")

    async def test_settings_save_boarding_layout_and_mirror(self):
        self.request.body = {
            "values": {
                "checkin_card": {
                    "layout": "boarding",
                    "mirror_character": False,
                    "text": {"airline_cn": "天依航空"},
                }
            }
        }
        response = await self.panel.handle_settings_post()
        self.assertEqual(response.status_code, 200, response.data)
        card = self.plugin.config["checkin_card"]
        self.assertEqual(card["layout"], "boarding")
        self.assertEqual(card["mirror_character"], False)
        self.assertEqual(card["text"]["airline_cn"], "天依航空")

    async def test_settings_rejects_bad_checkin_card_values(self):
        cases = [
            ({"checkin_card": {"card_side": "center"}}, "之一"),
            ({"checkin_card": {"layout": "ticket"}}, "之一"),
            ({"checkin_card": {"boarding_backgrounds": ["files/x.jpg"]}}, "图池"),
            ({"checkin_card": {"backgrounds": ["files/x.jpg"]}}, "上传或删除"),
            ({"checkin_card": {"text": {"nope": "x"}}}, "未知的卡片文案项"),
            ({"checkin_card": {"nope": 1}}, "未知的签到卡片配置项"),
        ]
        for values, fragment in cases:
            self.request.body = {"values": values}
            response = await self.panel.handle_settings_post()
            self.assertEqual(response.status_code, 400, values)
            self.assertIn(fragment, response.data["error"])
        self.assertNotIn("checkin_card", self.plugin.config)

    async def test_card_background_upload_list_image_delete(self):
        self.request.files = {
            "file": support.FakeUpload("sky.png", b"\x89PNG-data")
        }
        response = await self.panel.handle_card_background_upload()
        self.assertEqual(response.status_code, 200, response.data)
        rel = response.data["path"]
        self.assertEqual(rel, "files/checkin_card/backgrounds/sky.png")
        target = self.data_dir / "files" / "checkin_card" / "backgrounds" / "sky.png"
        self.assertTrue(target.exists())
        self.assertEqual(target.read_bytes(), b"\x89PNG-data")
        self.assertEqual(self.plugin.config["checkin_card"]["backgrounds"], [rel])
        self.assertEqual(self.plugin.config.saved["checkin_card"]["backgrounds"], [rel])

        listing = (await self.panel.handle_card_backgrounds_get()).data
        self.assertEqual(
            listing["items"], [{"path": rel, "name": "sky.png", "exists": True}]
        )

        self.request.query = {"path": rel, "as": "base64"}
        image = await self.panel.handle_card_background_image()
        self.assertIn("data:image/png;base64,", image.data["data_url"])

        self.request.query = {}
        self.request.body = {"path": rel}
        deleted = await self.panel.handle_card_background_delete()
        self.assertTrue(deleted.data["removed_file"])
        self.assertFalse(target.exists())
        self.assertEqual(self.plugin.config["checkin_card"]["backgrounds"], [])

    async def test_card_boarding_background_pool_endpoints(self):
        self.request.query = {"pool": "boarding"}
        self.request.files = {
            "file": support.FakeUpload("moon.png", b"PNGBOARD")
        }
        response = await self.panel.handle_card_background_upload()
        self.assertEqual(response.status_code, 200, response.data)
        rel = response.data["path"]
        self.assertEqual(rel, "files/checkin_card/boarding_backgrounds/moon.png")
        self.assertEqual(
            self.plugin.config["checkin_card"]["boarding_backgrounds"], [rel]
        )
        self.assertEqual(
            self.plugin.config["checkin_card"].get("backgrounds", []), []
        )

        listing = (await self.panel.handle_card_backgrounds_get()).data
        self.assertEqual(
            listing["items"], [{"path": rel, "name": "moon.png", "exists": True}]
        )
        self.request.query = {"pool": "side"}
        side_listing = (await self.panel.handle_card_backgrounds_get()).data
        self.assertEqual(side_listing["items"], [])

        self.request.query = {"pool": "boarding"}
        self.request.body = {"path": rel, "pool": "boarding"}
        deleted = await self.panel.handle_card_background_delete()
        self.assertTrue(deleted.data["removed_file"])
        self.assertEqual(
            self.plugin.config["checkin_card"]["boarding_backgrounds"], []
        )

    async def test_card_boarding_background_dedicated_upload_endpoint(self):
        # Bridge SDK 的 upload 不带查询串：登机牌池走专用端点
        self.request.files = {"file": support.FakeUpload("moon.png", b"PNGBOARD")}
        response = await self.panel.handle_card_boarding_background_upload()
        self.assertEqual(response.status_code, 200, response.data)
        rel = response.data["path"]
        self.assertEqual(rel, "files/checkin_card/boarding_backgrounds/moon.png")
        self.assertEqual(
            self.plugin.config["checkin_card"]["boarding_backgrounds"], [rel]
        )
        self.assertFalse(
            (self.data_dir / "files" / "checkin_card" / "backgrounds").exists()
        )

    async def test_card_background_pool_rejects_unknown_pool(self):
        self.request.query = {"pool": "left"}
        response = await self.panel.handle_card_backgrounds_get()
        self.assertEqual(response.status_code, 400)
        self.request.files = {"file": support.FakeUpload("a.jpg", b"x")}
        self.assertEqual(
            (await self.panel.handle_card_background_upload()).status_code, 400
        )
        self.request.query = {}
        self.request.body = {"path": "files/x.jpg", "pool": "weird"}
        self.assertEqual(
            (await self.panel.handle_card_background_delete()).status_code, 400
        )

    async def test_card_background_upload_rejects_bad_files(self):
        cases = [
            {"file": support.FakeUpload("note.txt", b"x")},  # 扩展名不支持
            {"file": support.FakeUpload("a.jpg", b"")},  # 内容为空
            {},  # 缺 file 字段
        ]
        for files in cases:
            self.request.files = files
            response = await self.panel.handle_card_background_upload()
            self.assertEqual(response.status_code, 400, files)
        self.assertFalse(
            (self.data_dir / "files" / "checkin_card" / "backgrounds").exists()
        )

    async def test_card_background_delete_rejects_paths_outside_data_dir(self):
        self.request.body = {"path": "../../escape.jpg"}
        response = await self.panel.handle_card_background_delete()
        self.assertEqual(response.status_code, 400)
        self.request.body = {"path": ""}
        self.assertEqual(
            (await self.panel.handle_card_background_delete()).status_code, 400
        )

    async def test_settings_save_applies_immediately(self):
        self.request.body = {
            "values": {"checkin_points": 25, "timezone": "Asia/Shanghai"}
        }
        response = await self.panel.handle_settings_post()
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.plugin.config["checkin_points"], 25)
        self.assertEqual(self.plugin.points_api._checkin_points, 25)
        # 写回了配置文件（桩的 save_config_async 记录快照）
        self.assertEqual(self.plugin.config.saved["checkin_points"], 25)

    async def test_settings_save_validates_values(self):
        cases = [
            ({"checkin_points": "abc"}, "必须是整数"),
            ({"checkin_points": -1}, "不能小于"),
            ({"max_points": 99_999_999}, "不能大于"),
            ({"timezone": "Mars Olympus"}, "格式不正确"),
            ({"managed_authors": ["evil"]}, "未知配置项"),
        ]
        # 只有本机时区数据库可用时，才能校验时区名是否存在
        try:
            ZoneInfo("UTC")
            has_tzdata = True
        except Exception:
            has_tzdata = False
        if has_tzdata:
            cases.append(({"timezone": "Mars/Olympus"}, "无法解析"))
        for values, fragment in cases:
            self.request.body = {"values": values}
            response = await self.panel.handle_settings_post()
            self.assertEqual(response.status_code, 400, values)
            self.assertIn(fragment, response.data["error"])
        self.request.body = {"values": "nope"}
        self.assertEqual((await self.panel.handle_settings_post()).status_code, 400)
        self.assertEqual(self.plugin.config["checkin_points"], 10)

    async def test_settings_save_failure_rolls_back(self):
        original = self.plugin.config.save_config_async

        async def broken(values=None):
            raise RuntimeError("disk full")

        self.plugin.config.save_config_async = broken
        self.request.body = {"values": {"checkin_points": 77}}
        response = await self.panel.handle_settings_post()
        self.assertEqual(response.status_code, 500)
        self.plugin.config.save_config_async = original
        # 内存值已回滚，运行参数也保持旧值
        self.assertEqual(self.plugin.config["checkin_points"], 10)
        self.assertEqual(self.plugin.points_api._checkin_points, 10)

    # ------------------------------------------------------------------
    # 同作者插件管理接口的通用解析
    # ------------------------------------------------------------------
    async def test_suite_resolver_maps_reasons(self):
        """用一份临时约定验证通用解析：五种不可用原因与成功路径。"""
        spec = panel_module.SuitePluginSpec(
            label="测试插件",
            attr="echo_admin_api",
            versions=(1,),
            messages={
                "not_installed": "未安装测试插件。",
                "not_managed": "不在可管理作者列表内。",
                "inactive": "测试插件未启用。",
                "unsupported": "缺少受支持的管理接口。",
                "not_linked": "尚未链接。",
            },
        )
        original_stars = self.context.stars
        panel_module.SUITE_PLUGIN_SPECS[FAKE_SUITE_PLUGIN] = spec
        try:

            async def assert_resolves(expected_reason: str, status_code: int):
                admin, reason, message = await self.panel._resolve_suite_admin(
                    FAKE_SUITE_PLUGIN
                )
                self.assertEqual(reason, expected_reason, message)
                guard = self.panel._suite_guard(reason, message)
                if expected_reason == "ok":
                    self.assertIsNone(guard)
                else:
                    self.assertEqual(guard.status_code, status_code)
                return admin

            def make_meta():
                meta = support.make_echo_star(self.echo_admin_fake)
                meta.name = FAKE_SUITE_PLUGIN
                return meta

            self.context.stars = []
            await assert_resolves("not_installed", 404)

            meta = make_meta()
            meta.author = "someone"
            self.context.stars = [meta]
            await assert_resolves("not_managed", 403)

            meta = make_meta()
            meta.activated = False
            self.context.stars = [meta]
            await assert_resolves("inactive", 409)

            meta = make_meta()
            meta.star_cls = SimpleNamespace(
                echo_admin_api=SimpleNamespace(ADMIN_API_VERSION=99)
            )
            self.context.stars = [meta]
            await assert_resolves("unsupported", 409)

            self.context.stars = [make_meta()]
            await assert_resolves("not_linked", 409)

            async with self.plugin.store.links_transaction() as links:
                links.setdefault("links", {})[FAKE_SUITE_PLUGIN] = True
            admin = await assert_resolves("ok", 200)
            self.assertIs(admin, self.echo_admin_fake)
        finally:
            panel_module.SUITE_PLUGIN_SPECS.pop(FAKE_SUITE_PLUGIN, None)
            self.context.stars = original_stars

    async def test_unregistered_suite_plugin_is_not_installed(self):
        admin, reason, message = await self.panel._resolve_suite_admin(
            "astrbot_plugin_nope"
        )
        self.assertIsNone(admin)
        self.assertEqual(reason, "not_installed")

    def test_suite_error_maps_status_code(self):
        class Boom(ValueError):
            status_code = 409

        response = self.panel._suite_error(Boom("x"), "测试")
        self.assertEqual(response.status_code, 409)
        self.assertIn("x", response.data["error"])
        response = self.panel._suite_error(RuntimeError("y"), "测试")
        self.assertEqual(response.status_code, 500)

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
    @staticmethod
    def _panel_scripts() -> str:
        """面板全部 JS 模块的拼接文本，静态断言不依赖拆分方式。"""
        panel_dir = support.PLUGIN_DIR / "views" / "points-panel"
        return "\n".join(
            path.read_text(encoding="utf-8") for path in sorted(panel_dir.glob("*.js"))
        )

    async def test_panel_page_uses_module_script_and_waits_for_bridge(self):
        """AstrBot 把 Bridge SDK 注入到 </body> 前，普通脚本会先于 SDK 执行。"""
        html = (
            support.PLUGIN_DIR / "views" / "points-panel" / "index.html"
        ).read_text(encoding="utf-8")
        self.assertIn('type="module"', html)
        script = self._panel_scripts()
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
        script = self._panel_scripts()
        self.assertIn("users/adjust", script)
        self.assertIn("echo/status", script)
        self.assertIn("echo/create", script)

    async def test_panel_page_never_uses_blocked_browser_dialogs(self):
        """插件页 iframe 的 sandbox 会拦截 window.confirm/alert，必须用页面内弹窗。"""
        script = self._panel_scripts()
        html = (
            support.PLUGIN_DIR / "views" / "points-panel" / "index.html"
        ).read_text(encoding="utf-8")
        self.assertNotIn("window.confirm(", script)
        self.assertNotIn("window.alert(", script)
        self.assertNotIn("window.prompt(", script)
        self.assertIn('id="dialog-confirm"', html)
        self.assertIn("confirmDialog", script)

    async def test_panel_page_has_ledger_tab_and_settings_entry(self):
        """积分流水标签与「积分中心设置」入口必须存在，设置提交走 settings。"""
        html = (
            support.PLUGIN_DIR / "views" / "points-panel" / "index.html"
        ).read_text(encoding="utf-8")
        self.assertIn('data-tab="ledger"', html)
        self.assertIn('id="panel-ledger"', html)
        self.assertIn('id="ledger-table-body"', html)
        script = self._panel_scripts()
        self.assertIn('apiGet("ledger"', script)
        self.assertIn("loadSettings", script)
        self.assertIn("data-settings-entry", script)
        self.assertIn('? "settings"', script)

    async def test_panel_page_targets_full_user_key(self):
        """行操作按钮必须携带完整用户键，避免落错平台前缀。"""
        script = self._panel_scripts()
        self.assertIn('data-user-add="${escapeHtml(', script)
        self.assertIn("user.key", script)
        compact = " ".join(script.split())
        self.assertIn('data-user-add="${escapeHtml( user.key )}', compact)
        self.assertNotIn('data-user-add="${escapeHtml( user.user_id', compact)
        self.assertIn("default_platform", script)

    async def test_panel_page_has_gacha_tab(self):
        """收藏集抽卡标签与 gacha.js 模块引用必须存在。"""
        html = (
            support.PLUGIN_DIR / "views" / "points-panel" / "index.html"
        ).read_text(encoding="utf-8")
        self.assertIn('data-tab="gacha"', html)
        self.assertIn('id="panel-gacha"', html)
        script = self._panel_scripts()
        self.assertIn('apiGet("gacha/status"', script)
        self.assertIn('apiGet("gacha/pools"', script)
        self.assertIn("upload(", script)

    async def test_panel_page_gacha_pool_form_has_no_bundle_fields(self):
        """抽卡价格 = 单抽价 × 次数；「十连价格 / 多抽次数」字段已删除，不许回归。"""
        html = (
            support.PLUGIN_DIR / "views" / "points-panel" / "index.html"
        ).read_text(encoding="utf-8")
        self.assertNotIn("gacha-pool-multi", html)
        self.assertNotIn("gacha-pool-size", html)
        self.assertNotIn("十连价格", html)
        script = self._panel_scripts()
        self.assertNotIn("multi_cost", script)
        self.assertNotIn("multi_size", script)

    async def test_panel_page_renders_checkin_card_settings(self):
        """设置页必须渲染签到卡片分组，并提供背景图池的上传 / 删除入口。"""
        script = self._panel_scripts()
        self.assertIn("cardFieldRow", script)
        self.assertIn("data-card-field", script)
        self.assertIn("data-card-text", script)
        self.assertIn("settings/card-backgrounds/upload", script)
        self.assertIn("settings/card-backgrounds/delete", script)

    async def test_panel_page_has_checkin_reset(self):
        """用户积分行必须有「重置签到」入口与配套弹窗。"""
        script = self._panel_scripts()
        self.assertIn("data-user-checkin-reset", script)
        self.assertIn("users/checkin-reset", script)
        html = (
            support.PLUGIN_DIR / "views" / "points-panel" / "index.html"
        ).read_text(encoding="utf-8")
        self.assertIn('id="dialog-user-checkin"', html)
        self.assertIn('name="checkin-reset-mode"', html)


class FakeStatusError(ValueError):
    """带 status_code 的假管理接口异常（对齐 GachaAdminError 约定）。"""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


class FakeGachaAdmin:
    """抽卡管理接口的假实现（只覆盖面板代理要调用的方法）。"""

    ADMIN_API_VERSION = 1

    def __init__(self) -> None:
        self.pools = [
            {
                "id": 1,
                "key": "demo",
                "name": "测试池",
                "status": "open",
                "single_cost": 10,
                "sort_order": 0,
                "item_count": 2,
                "rarities": [
                    {"key": "普卡", "name": "普卡", "level": 1, "weight": 60}
                ],
            }
        ]
        self.status_counts = {
            "pools": 1,
            "open_pools": 1,
            "items": 2,
            "instances": 5,
        }
        self.fail: Exception | None = None
        self.uploads: list[tuple[int, str, bytes]] = []
        self.zip_uploads: list[tuple[str, bytes]] = []
        self.compress_calls = 0
        self.image_path: Path | None = None
        self.blocks: list[tuple[str, bool, str]] = []

    async def status(self):
        if self.fail is not None:
            raise self.fail
        return dict(self.status_counts)

    async def list_pools(self):
        if self.fail is not None:
            raise self.fail
        return list(self.pools)

    async def create_pool(self, payload):
        if self.fail is not None:
            raise self.fail
        pool = {
            "id": len(self.pools) + 1,
            "key": payload.get("key"),
            "name": payload.get("name"),
            "status": "closed",
        }
        self.pools.append(pool)
        return pool

    async def update_pool(self, pool_id, payload):
        if self.fail is not None:
            raise self.fail
        for pool in self.pools:
            if pool["id"] == int(pool_id):
                pool.update(payload)
                return pool
        raise FakeStatusError("卡池不存在", 404)

    async def delete_pool(self, pool_id):
        if self.fail is not None:
            raise self.fail
        for index, pool in enumerate(self.pools):
            if pool["id"] == int(pool_id):
                self.pools.pop(index)
                return {"deleted": True}
        raise FakeStatusError("卡池不存在", 404)

    async def upload_pool_image(self, pool_id, filename, data):
        if self.fail is not None:
            raise self.fail
        self.uploads.append((int(pool_id), filename, data))
        return {"image": f"images/demo/{filename}", "item": {"key": "card"}}

    async def import_zip(self, filename, data):
        if self.fail is not None:
            raise self.fail
        self.zip_uploads.append((filename, data))
        return {
            "added": [{"name": "今天穿什么", "images": 1}],
            "skipped": ["织梦/织梦_video.mp4"],
            "skipped_total": 1,
            "packs": [
                {"name": "今天穿什么", "images": 1, "has_manifest": False}
            ],
        }

    async def compress_all_images(self):
        if self.fail is not None:
            raise self.fail
        self.compress_calls += 1
        return {
            "compressed": 2,
            "skipped": 1,
            "missing": 0,
            "saved_bytes": 1536 * 1024,
            "updated": 2,
        }

    async def image_file(self, item_id):
        if self.image_path is None:
            raise FakeStatusError("该藏品没有可用的本地图片", 404)
        return self.image_path

    async def search_users(self, keyword=""):
        if self.fail is not None:
            raise self.fail
        return [{"owner_key": "default:10001", "cards": 3, "blocked": False}]

    async def user_detail(self, owner_key):
        if self.fail is not None:
            raise self.fail
        return {
            "owner_key": owner_key,
            "cards": 3,
            "draws": 1,
            "stats": {"draws": 1, "cards": 10, "spent": 90},
            "block": None,
            "inventory": {"items": [], "total": 3, "page": 1, "total_pages": 1},
            "recent_draws": [],
            "gifts": [],
        }

    async def grant(self, owner_key, item_id, count=1):
        return {"instance_ids": [11] * int(count), "count": int(count)}

    async def revoke(self, instance_id):
        return {"removed": {"id": int(instance_id), "name": "测试卡"}}

    async def set_block(self, owner_key, blocked, reason=""):
        self.blocks.append((owner_key, bool(blocked), reason))
        return {"owner_key": owner_key, "blocked": bool(blocked)}

    async def clear_user(self, owner_key):
        return {"owner_key": owner_key, "removed": 3}

    async def list_packs(self):
        return [{"name": "luotianyi", "images": 3, "has_manifest": False}]

    async def import_pack(self, pack_name, *, pool_key=None):
        if self.fail is not None:
            raise self.fail
        return {
            "pool": {"id": 9, "key": pool_key or pack_name, "name": pack_name},
            "created": 3,
            "pool_items": [],
            "skipped": [],
            "packs": [],
        }


class GachaPanelTestCase(unittest.IsolatedAsyncioTestCase):
    """收藏集抽卡面板代理路由测试（假管理接口 + 版本握手）。"""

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
        self.admin = FakeGachaAdmin()

    async def asyncTearDown(self) -> None:
        await self.plugin.terminate()
        main._resolve_data_dir = self._old_resolver
        shutil.rmtree(self._tmpdir, ignore_errors=True)
        with contextlib.suppress(OSError):
            support.TMP_ROOT.rmdir()

    def register_gacha(self) -> None:
        class Star:
            pass

        star_cls = Star()
        star_cls.gacha_admin_api = self.admin
        meta = support.FakeStarMeta(
            panel_module.GACHA_PLUGIN_NAME,
            author="zcz712",
            display_name="收藏集抽卡",
            version="1.0.0",
        )
        meta.star_cls = star_cls
        self.context.stars = [meta]

    async def link_gacha(self) -> None:
        self.register_gacha()
        self.request.body = {
            "name": panel_module.GACHA_PLUGIN_NAME,
            "linked": True,
        }
        response = await self.panel.handle_link()
        self.assertEqual(response.status_code, 200)

    # ------------------------------------------------------------------
    async def test_gacha_status_unavailable_without_plugin(self):
        self.context.stars = []
        response = await self.panel.handle_gacha_status()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["available"])
        self.assertEqual(response.data["reason"], "not_installed")

    async def test_gacha_handlers_require_login(self):
        self.request.username = None
        for handler in (
            self.panel.handle_gacha_status(),
            self.panel.handle_gacha_pools_get(),
            self.panel.handle_gacha_users_get(),
        ):
            response = await handler
            self.assertEqual(response.status_code, 401)

    async def test_gacha_pools_report_not_linked(self):
        self.register_gacha()
        response = await self.panel.handle_gacha_pools_get()
        self.assertEqual(response.status_code, 409)
        self.assertIn("尚未链接", response.data["error"])

    async def test_gacha_pools_proxy_and_error_mapping(self):
        await self.link_gacha()
        response = await self.panel.handle_gacha_pools_get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["items"][0]["key"], "demo")

        self.request.body = {"key": "stage", "name": "舞台池"}
        response = await self.panel.handle_gacha_pools_post()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["pool"]["key"], "stage")

        self.admin.fail = FakeStatusError("该卡池已经发出过藏品", 409)
        response = await self.panel.handle_gacha_pool_delete(1)
        self.assertEqual(response.status_code, 409)
        self.assertIn("已经发出过", response.data["error"])

        self.admin.fail = FakeStatusError("卡池不存在", 404)
        response = await self.panel.handle_gacha_pool_post(999)
        self.assertEqual(response.status_code, 404)

    async def test_gacha_status_reports_counts_when_linked(self):
        await self.link_gacha()
        response = await self.panel.handle_gacha_status()
        self.assertTrue(response.data["available"])
        self.assertTrue(response.data["linked"])
        self.assertEqual(response.data["counts"]["items"], 2)

    async def test_gacha_upload_requires_file_field(self):
        await self.link_gacha()
        self.request.files = {}
        response = await self.panel.handle_gacha_upload(1)
        self.assertEqual(response.status_code, 400)

    async def test_gacha_upload_passes_file_to_admin(self):
        await self.link_gacha()
        self.request.files = {
            "file": support.FakeUpload("card.png", b"png-bytes")
        }
        response = await self.panel.handle_gacha_upload(1)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.admin.uploads, [(1, "card.png", b"png-bytes")])
        self.assertEqual(response.data["item"]["key"], "card")

    async def test_gacha_import_zip_passes_file_to_admin(self):
        await self.link_gacha()
        self.request.files = {
            "file": support.FakeUpload("闪耀.zip", b"zip-bytes")
        }
        response = await self.panel.handle_gacha_import_zip()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.admin.zip_uploads, [("闪耀.zip", b"zip-bytes")])
        self.assertIn("已解压", response.data["message"])
        self.assertIn("今天穿什么", response.data["message"])
        self.assertEqual(response.data["skipped_total"], 1)
        self.assertEqual(len(response.data["packs"]), 1)

    async def test_gacha_import_zip_requires_file_field(self):
        await self.link_gacha()
        self.request.files = {}
        response = await self.panel.handle_gacha_import_zip()
        self.assertEqual(response.status_code, 400)

    async def test_gacha_compress_images_reports_stats(self):
        await self.link_gacha()
        response = await self.panel.handle_gacha_compress_images()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.admin.compress_calls, 1)
        self.assertIn("压缩完成", response.data["message"])
        self.assertIn("1.5 MB", response.data["message"])
        self.assertEqual(response.data["updated"], 2)
        self.assertEqual(response.data["compressed"], 2)

    async def test_gacha_compress_images_maps_admin_error(self):
        await self.link_gacha()
        self.admin.fail = FakeStatusError("运行环境缺少 Pillow", 500)
        response = await self.panel.handle_gacha_compress_images()
        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.admin.compress_calls, 0)

    async def test_gacha_item_image_serves_file(self):
        await self.link_gacha()
        image = self.data_dir / "sample.png"
        image.parent.mkdir(parents=True, exist_ok=True)
        image.write_bytes(b"png")
        self.admin.image_path = image
        response = await self.panel.handle_gacha_item_image(7)
        self.assertEqual(response.data["content_type"], "image/png")
        self.assertTrue(response.data["file"].endswith("sample.png"))

    async def test_gacha_users_and_user_detail(self):
        await self.link_gacha()
        self.request.query = {"q": "10001"}
        response = await self.panel.handle_gacha_users_get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["items"][0]["owner_key"], "default:10001")

        self.request.query = {"key": "default:10001"}
        response = await self.panel.handle_gacha_user_get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["stats"]["spent"], 90)

        self.request.query = {}
        response = await self.panel.handle_gacha_user_get()
        self.assertEqual(response.status_code, 400)

    async def test_gacha_user_block_validates_bool(self):
        await self.link_gacha()
        self.request.body = {"user_key": "default:10001", "blocked": "yes"}
        response = await self.panel.handle_gacha_user_block()
        self.assertEqual(response.status_code, 400)

        self.request.body = {
            "user_key": "default:10001",
            "blocked": True,
            "reason": "作弊",
        }
        response = await self.panel.handle_gacha_user_block()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.admin.blocks[-1], ("default:10001", True, "作弊"))

    async def test_gacha_user_grant_and_revoke(self):
        await self.link_gacha()
        self.request.body = {"user_key": "default:10001", "item_id": 5, "count": 2}
        response = await self.panel.handle_gacha_user_grant()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 2)

        self.request.body = {"user_key": "default:10001"}
        response = await self.panel.handle_gacha_user_grant()
        self.assertEqual(response.status_code, 400)

        self.request.body = {"instance_id": 42}
        response = await self.panel.handle_gacha_user_revoke()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["removed"]["id"], 42)

        self.request.body = {}
        response = await self.panel.handle_gacha_user_revoke()
        self.assertEqual(response.status_code, 400)

    async def test_gacha_user_clear(self):
        await self.link_gacha()
        self.request.body = {"user_key": "default:10001"}
        response = await self.panel.handle_gacha_user_clear()
        self.assertEqual(response.status_code, 200)
        self.assertIn("3 件", response.data["message"])

        self.request.body = {}
        response = await self.panel.handle_gacha_user_clear()
        self.assertEqual(response.status_code, 400)

    async def test_gacha_packs_and_import_require_body(self):
        await self.link_gacha()
        response = await self.panel.handle_gacha_packs_get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["items"][0]["name"], "luotianyi")

        self.request.body = {}
        response = await self.panel.handle_gacha_import_post()
        self.assertEqual(response.status_code, 400)

        self.request.body = {"pack": "luotianyi"}
        response = await self.panel.handle_gacha_import_post()
        self.assertEqual(response.status_code, 200)
        self.assertIn("导入完成", response.data["message"])


class FakeClock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: int) -> None:
        self.moment += timedelta(seconds=seconds)


if __name__ == "__main__":
    unittest.main(verbosity=2)

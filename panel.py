"""积分中心可视化页面的后端接口。

页面文件位于 ``views/points-panel/``，通过 AstrBot 的独立插件页面 Bridge
调用这里的接口。所有接口都要求 Dashboard 已登录（``request.username`` 非空），
并且只允许操作 ``managed_authors`` 作者列表内的插件。

路由在 :mod:`main` 中注册，例如::

    context.register_web_api(
        f"/{PLUGIN_NAME}/overview", panel.handle_overview, ["GET"], "概览"
    )
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from astrbot.api import logger
from astrbot.api.web import error_response, json_response, request

try:  # pragma: no cover - 顶层加载时（单元测试）走 except 分支
    from .points_store import user_record
    from .reservations import PointsAPIError
except ImportError:
    from points_store import user_record  # type: ignore[no-redef]
    from reservations import PointsAPIError  # type: ignore[no-redef]

try:
    from .ledger import KIND_LABELS
except ImportError:  # pragma: no cover - 顶层加载时（单元测试）
    from ledger import KIND_LABELS  # type: ignore[no-redef]

try:
    from .panel_card import CardPanelMixin
    from .panel_gacha import (
        GACHA_ADMIN_SUPPORTED_VERSIONS,
        GACHA_PLUGIN_NAME,
        GachaPanelMixin,
    )
except ImportError:  # pragma: no cover - 顶层加载时（单元测试）
    from panel_card import CardPanelMixin  # type: ignore[no-redef]
    from panel_gacha import (  # type: ignore[no-redef]
        GACHA_ADMIN_SUPPORTED_VERSIONS,
        GACHA_PLUGIN_NAME,
        GachaPanelMixin,
    )

PLUGIN_NAME = "astrbot_plugin_points"
ECHO_PLUGIN_NAME = "astrbot_plugin_echo_chamber"
"""回声洞插件名；面板通过运行时能力探测管理它，不导入其代码。"""

ECHO_ADMIN_SUPPORTED_VERSIONS = (1,)
"""面板支持的回声洞管理接口版本（echo_admin.ADMIN_API_VERSION）。"""

# 积分中心自身可在面板里编辑的配置项；其余（如 managed_authors）只能在
# AstrBot 原生配置页修改。checkin_card 是嵌套分组（object），按 items
# 递归转换，背景图池走专门的上传接口而不是 settings。
SETTINGS_KEYS = (
    "checkin_points",
    "max_points",
    "reservation_ttl_seconds",
    "timezone",
    "checkin_card",
)


@dataclass(frozen=True)
class SuitePluginSpec:
    """同作者插件暴露给面板的管理接口约定。

    面板只依赖 ``ADMIN_API_VERSION`` 与方法签名，不导入对方代码；通过运行时
    探测插件实例上的 ``attr`` 属性完成握手。
    """

    label: str
    attr: str
    versions: tuple[int, ...]
    messages: dict[str, str] = dataclass_field(default_factory=dict)


SUITE_PLUGIN_SPECS: dict[str, SuitePluginSpec] = {
    ECHO_PLUGIN_NAME: SuitePluginSpec(
        label="回声洞",
        attr="echo_admin_api",
        versions=ECHO_ADMIN_SUPPORTED_VERSIONS,
        messages={
            "not_installed": "未安装回声洞插件（astrbot_plugin_echo_chamber）。",
            "not_managed": "回声洞插件作者不在可管理作者列表内。",
            "inactive": "回声洞插件未启用。",
            "unsupported": (
                "回声洞插件缺少受支持的管理接口（需要 v2.2.0 及以上），请升级后重试。"
            ),
            "not_linked": "回声洞尚未链接到积分中心；链接后即可在这里浏览与审核回声。",
        },
    ),
    GACHA_PLUGIN_NAME: SuitePluginSpec(
        label="收藏集抽卡",
        attr="gacha_admin_api",
        versions=GACHA_ADMIN_SUPPORTED_VERSIONS,
        messages={
            "not_installed": (
                "未安装收藏集抽卡插件（astrbot_plugin_collection_gacha）。"
            ),
            "not_managed": "收藏集抽卡插件作者不在可管理作者列表内。",
            "inactive": "收藏集抽卡插件未启用。",
            "unsupported": (
                "收藏集抽卡插件缺少受支持的管理接口"
                "（需要 v1.0.0 及以上），请升级后重试。"
            ),
            "not_linked": (
                "收藏集抽卡尚未链接到积分中心；链接后即可在这里管理卡池与藏品。"
            ),
        },
    ),
}


def _default_request() -> Any:
    """返回当前请求上下文代理；测试里会被替换成假对象。"""
    return request


def _attr(meta: Any, name: str, default: Any = None) -> Any:
    """同时兼容对象属性和字典形式的插件元数据。"""
    if isinstance(meta, Mapping):
        return meta.get(name, default)
    return getattr(meta, name, default)


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in {"1", "true", "yes", "on", "开", "是"}:
        return True
    if text in {"0", "false", "no", "off", "关", "否", ""}:
        return False
    raise ValueError(f"无法把 {value!r} 解析为布尔值")


def _timezone_problem(name: Any) -> str:
    """校验时区名；返回错误文案，空字符串表示通过。

    本机没有可用的时区数据库时（如 Windows 未安装 ``tzdata``）不做解析校验，
    否则合法的 IANA 时区名也会被拒绝；插件运行时会回退到系统时区并告警。
    """
    text = str(name).strip()
    if not text:
        return ""
    if any(char.isspace() for char in text) or ":" in text:
        return f"时区「{text}」格式不正确，请使用 IANA 时区名，例如 Asia/Shanghai"
    try:
        ZoneInfo("UTC")
    except Exception:
        return ""
    try:
        ZoneInfo(text)
    except Exception:
        return f"时区「{text}」无法解析，请使用 IANA 时区名，例如 Asia/Shanghai"
    return ""


class PanelAPI(CardPanelMixin, GachaPanelMixin):
    """积分中心页面的后端实现。"""

    def __init__(self, plugin: Any, request_getter: Any = None) -> None:
        self._plugin = plugin
        self._request_getter = request_getter or _default_request
        # 面板的写操作（链接、配置保存、预留维护）串行化，避免并发写文件
        self._write_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # 基础工具
    # ------------------------------------------------------------------
    @property
    def plugin(self) -> Any:
        return self._plugin

    def _request(self) -> Any:
        return self._request_getter()

    def _username(self) -> str | None:
        request = self._request()
        username = getattr(request, "username", None) if request is not None else None
        return str(username) if username else None

    def _require_auth(self) -> Any | None:
        if self._username() is None:
            return error_response("未登录或登录已过期", status_code=401)
        return None

    async def _body(self) -> dict[str, Any]:
        request = self._request()
        if request is None:
            return {}
        try:
            payload = await request.json(default={})
        except TypeError:  # pragma: no cover - 旧版请求对象
            payload = await request.get_json(silent=True) or {}
        return payload if isinstance(payload, dict) else {}

    def _managed_authors(self) -> list[str]:
        raw = self._plugin.config.get("managed_authors", ["zcz712"])
        if isinstance(raw, str):
            raw = [item.strip() for item in raw.split(",")]
        if not isinstance(raw, (list, tuple)):
            return ["zcz712"]
        authors = [str(item).strip() for item in raw if str(item).strip()]
        return authors or ["zcz712"]

    def _query_str(self, name: str, default: str = "") -> str:
        """读取当前请求的查询参数（``request.query``），缺省返回 ``default``。"""
        req = self._request()
        if req is None:
            return default
        query = getattr(req, "query", None)
        getter = getattr(query, "get", None)
        if getter is None:
            return default
        try:
            value = getter(name, default)
        except Exception:
            return default
        return default if value is None else str(value)

    def _query_int(
        self,
        name: str,
        default: int,
        *,
        minimum: int = 1,
        maximum: int = 100,
    ) -> int:
        raw = self._query_str(name, "")
        if not raw:
            return default
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return default
        return max(minimum, min(value, maximum))

    def _iter_stars(self) -> list[Any]:
        context = getattr(self._plugin, "context", None)
        getter = getattr(context, "get_all_stars", None)
        if getter is None:
            return []
        try:
            stars = getter()
        except Exception:
            logger.exception("积分：读取插件列表失败。")
            return []
        if isinstance(stars, Mapping):
            return list(stars.values())
        try:
            return list(stars)
        except TypeError:
            return []

    def _plugin_info(self, meta: Any) -> dict[str, Any] | None:
        name = str(_attr(meta, "name", "") or "")
        if not name or name == PLUGIN_NAME:
            return None
        author = str(_attr(meta, "author", "") or "")
        if author not in self._managed_authors():
            return None
        activated = _attr(meta, "activated", True) is not False
        display_name = str(_attr(meta, "display_name", "") or name)
        return {
            "name": name,
            "display_name": display_name,
            "author": author,
            "version": str(_attr(meta, "version", "") or ""),
            "activated": activated,
            "has_config": self._schema(meta) is not None,
        }

    def _find_star(self, name: str) -> Any | None:
        for meta in self._iter_stars():
            if str(_attr(meta, "name", "") or "") == name:
                return meta
        return None

    def _validated_star(self, name: str) -> tuple[Any | None, Any | None]:
        """返回 (meta, error_response)。"""
        meta = self._find_star(name)
        if meta is None:
            return None, error_response(f"未找到插件：{name}", status_code=404)
        info = self._plugin_info(meta)
        if info is None:
            return None, error_response("该插件不在可管理作者列表内", status_code=403)
        return meta, None

    # ------------------------------------------------------------------
    # 概览
    # ------------------------------------------------------------------
    async def handle_overview(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        stats = await self._plugin.points_api.get_stats()
        # 全站「总积分」对运营没有决策价值，不再下发给面板（API 侧保留该字段）。
        stats.pop("total_points", None)
        plugins = [
            info
            for meta in self._iter_stars()
            if (info := self._plugin_info(meta)) is not None
        ]
        links = await self._plugin.store.read_links()
        linked = {name for name, value in (links.get("links") or {}).items() if value}
        stats.update(
            {
                "managed_plugins": len(plugins),
                "linked_plugins": len(linked & {item["name"] for item in plugins}),
                "managed_authors": self._managed_authors(),
            }
        )
        return json_response(stats)

    # ------------------------------------------------------------------
    # 插件链接
    # ------------------------------------------------------------------
    async def handle_plugins(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        links = await self._plugin.store.read_links()
        link_map = links.get("links") or {}
        items = []
        for meta in self._iter_stars():
            info = self._plugin_info(meta)
            if info is None:
                continue
            info["linked"] = bool(link_map.get(info["name"], False))
            info["linkable"] = bool(info["activated"])
            info["has_echo_admin"] = self._echo_admin_version(meta) is not None
            items.append(info)
        items.sort(key=lambda item: item["name"])
        return json_response(items)

    async def handle_link(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        body = await self._body()
        name = str(body.get("name") or "").strip()
        if not name:
            return error_response("name 不能为空", status_code=400)
        try:
            linked = _as_bool(body.get("linked", True))
        except ValueError as exc:
            return error_response(str(exc), status_code=400)

        meta, failure = self._validated_star(name)
        if failure is not None:
            return failure
        if _attr(meta, "activated", True) is False and linked:
            return error_response("插件未启用，无法链接", status_code=400)

        async with (
            self._write_lock,
            self._plugin.store.links_transaction() as data,
        ):
            links = data.setdefault("links", {})
            if linked:
                links[name] = True
            else:
                links.pop(name, None)
        return json_response({"ok": True, "name": name, "linked": linked})

    # ------------------------------------------------------------------
    # 配置读取 / 保存
    # ------------------------------------------------------------------
    def _plugin_base_path(self) -> Path | None:
        for module_name, func_name in (
            ("astrbot.api.util", "get_astrbot_plugin_path"),
            ("astrbot.core.utils.astrbot_path", "get_astrbot_plugin_path"),
        ):
            module = sys.modules.get(module_name)
            getter = getattr(module, func_name, None) if module else None
            if getter is None:
                try:
                    imported = __import__(module_name, fromlist=[func_name])
                    getter = getattr(imported, func_name, None)
                except Exception:
                    getter = None
            if getter is not None:
                try:
                    return Path(getter())
                except Exception:
                    continue
        return None

    def _plugin_dir(self, meta: Any) -> Path | None:
        for attr_name in ("plugin_path", "path", "module_path"):
            raw = _attr(meta, attr_name, None)
            if raw:
                path = Path(str(raw))
                return path.parent if path.is_file() else path
        star_cls = _attr(meta, "star_cls", None)
        module = (
            sys.modules.get(getattr(star_cls, "__module__", ""))
            if star_cls
            else None
        )
        module_file = getattr(module, "__file__", None) if module else None
        if module_file:
            return Path(module_file).resolve().parent
        base = self._plugin_base_path()
        root_dir_name = str(_attr(meta, "root_dir_name", "") or "")
        if base is not None and root_dir_name:
            return base / root_dir_name
        return None

    def _schema(self, meta: Any) -> dict[str, Any] | None:
        config = _attr(meta, "config", None)
        schema = getattr(config, "schema", None) if config is not None else None
        if isinstance(schema, Mapping):
            return dict(schema)
        directory = self._plugin_dir(meta)
        if directory is None:
            return None
        schema_file = directory / "_conf_schema.json"
        if not schema_file.exists():
            return None
        try:
            raw = json.loads(schema_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.exception("积分：读取插件配置 schema 失败：%s", schema_file)
            return None
        return raw if isinstance(raw, dict) else None

    def _config_values(self, meta: Any, schema: dict[str, Any]) -> tuple[dict, dict]:
        config = _attr(meta, "config", None)
        values: dict[str, Any] = {}
        secrets: dict[str, bool] = {}
        for key, field in schema.items():
            if not isinstance(field, Mapping):
                continue
            default = field.get("default")
            raw = config.get(key, default) if isinstance(config, Mapping) else default
            if field.get("secret"):
                secrets[key] = bool(raw)
                continue
            values[key] = raw
        return values, secrets

    async def handle_config_get(self, name: str) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        meta, failure = self._validated_star(name)
        if failure is not None:
            return failure
        schema = self._schema(meta)
        if schema is None:
            return json_response(
                {
                    "name": name,
                    "schema": {},
                    "values": {},
                    "secrets": {},
                    "readonly": True,
                    "message": "该插件没有可编辑的 _conf_schema.json。",
                }
            )
        values, secrets = self._config_values(meta, schema)
        readonly = _attr(meta, "config", None) is None
        return json_response(
            {
                "name": name,
                "schema": schema,
                "values": values,
                "secrets": secrets,
                "readonly": readonly,
                "message": (
                    "插件未激活或配置未加载，当前只读。" if readonly else ""
                ),
            }
        )

    @staticmethod
    def _convert_value(key: str, value: Any, field: Mapping) -> Any:
        kind = str(field.get("type") or "string")
        if kind in ("string", "text"):
            return str(value)
        if kind == "int":
            if isinstance(value, bool):
                raise ValueError(f"{key} 必须是整数")
            try:
                return int(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{key} 必须是整数") from exc
        if kind == "float":
            if isinstance(value, bool):
                raise ValueError(f"{key} 必须是数字")
            try:
                return float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{key} 必须是数字") from exc
        if kind == "bool":
            return _as_bool(value)
        if kind == "list":
            if isinstance(value, list):
                return value
            if isinstance(value, str):
                text = value.strip()
                if not text:
                    return []
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    return [item.strip() for item in text.split(",") if item.strip()]
                if not isinstance(parsed, list):
                    raise ValueError(f"{key} 必须是列表")
                return parsed
            raise ValueError(f"{key} 必须是列表")
        if kind in ("object", "dict", "template_list"):
            if isinstance(value, (dict, list)):
                return value
            if isinstance(value, str):
                try:
                    return json.loads(value)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"{key} 必须是合法 JSON") from exc
            raise ValueError(f"{key} 必须是 JSON 对象")
        return value

    async def handle_config_post(self, name: str) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        meta, failure = self._validated_star(name)
        if failure is not None:
            return failure
        if not await self._plugin.points_api.is_linked(name):
            return error_response("请先在「插件链接」里链接该插件", status_code=409)
        schema = self._schema(meta)
        if schema is None:
            return error_response("该插件没有可编辑的配置", status_code=400)
        config = _attr(meta, "config", None)
        if config is None:
            return error_response("插件配置未加载（可能未激活）", status_code=409)

        body = await self._body()
        values = body.get("values")
        if not isinstance(values, dict):
            return error_response("values 必须是对象", status_code=400)

        converted: dict[str, Any] = {}
        for key, value in values.items():
            if key not in schema or not isinstance(schema[key], Mapping):
                return error_response(f"未知配置项：{key}", status_code=400)
            field = schema[key]
            if field.get("secret") and value in ("", None):
                continue
            try:
                converted[key] = self._convert_value(key, value, field)
            except ValueError as exc:
                return error_response(str(exc), status_code=400)

        async with self._write_lock:
            failed = await self._write_config(config, converted, f"插件 {name}")
            if failed is not None:
                return failed

        return json_response(
            {
                "saved": True,
                "needs_reload": False,
                "saved_keys": sorted(converted),
                "message": "配置已保存；如未生效请重载该插件。",
            }
        )

    async def _write_config(
        self, config: Any, converted: dict[str, Any], label: str
    ) -> Any | None:
        """写入并保存配置；保存失败时回滚内存值并返回错误响应。

        调用方需要持有写锁。返回 ``None`` 表示成功。
        """
        previous = {key: config.get(key) for key in converted}
        try:
            for key, value in converted.items():
                config[key] = value
        except TypeError:
            return error_response("配置对象不可写", status_code=500)

        saver = getattr(config, "save_config_async", None)
        try:
            if saver is not None:
                try:
                    await saver(converted)
                except TypeError:
                    await saver()
            else:
                legacy = getattr(config, "save_config", None)
                if legacy is not None:
                    legacy()
        except Exception:
            logger.exception("积分：保存%s的配置失败。", label)
            for key, value in previous.items():
                with contextlib.suppress(Exception):
                    config[key] = value
            return error_response(
                "保存配置失败，请查看 AstrBot 日志", status_code=500
            )
        return None

    # ------------------------------------------------------------------
    # 积分中心自身设置（签到奖励、上限、预留时长、时区）
    # ------------------------------------------------------------------
    def _settings_schema(self) -> dict[str, Any]:
        """积分中心自身可编辑配置的 schema，取自 ``_conf_schema.json``。"""
        schema: Any = getattr(self._plugin.config, "schema", None)
        if not isinstance(schema, Mapping) or not schema:
            schema_file = Path(__file__).resolve().parent / "_conf_schema.json"
            try:
                schema = json.loads(schema_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                logger.exception("积分：读取自身配置 schema 失败：%s", schema_file)
                schema = {}
        return {
            key: field
            for key, field in (schema or {}).items()
            if key in SETTINGS_KEYS and isinstance(field, Mapping)
        }

    async def handle_settings_get(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        schema = self._settings_schema()
        return json_response(
            {
                "name": PLUGIN_NAME,
                "schema": schema,
                "values": {
                    key: self._setting_value(key, field)
                    for key, field in schema.items()
                },
                "secrets": {},
                "readonly": False,
                "message": "保存后立即生效，无需重载插件。",
            }
        )

    def _setting_value(self, key: str, field: Mapping) -> Any:
        """读取一个设置项的当前值；嵌套分组按 schema 补齐缺失的默认值。"""
        raw = self._plugin.config.get(key, field.get("default"))
        if key == "checkin_card":
            return self._fill_group(raw, field)
        return raw

    @staticmethod
    def _fill_group(raw: Any, field: Mapping) -> Any:
        """按 ``items`` 递归补齐分组里缺失的键（两层：分组 / text）。"""
        items = field.get("items") if isinstance(field, Mapping) else None
        base = dict(raw) if isinstance(raw, dict) else {}
        if not isinstance(items, Mapping):
            return base
        filled: dict[str, Any] = {}
        for name, sub in items.items():
            if not isinstance(sub, Mapping):
                continue
            if sub.get("type") == "object" and isinstance(sub.get("items"), Mapping):
                inner = base.get(name)
                filled[name] = PanelAPI._fill_group(
                    inner if isinstance(inner, dict) else {}, sub
                )
            else:
                filled[name] = base.get(name, sub.get("default"))
        return filled

    def _validate_settings_value(
        self, key: str, value: Any, field: Mapping
    ) -> tuple[Any, str]:
        """转换并校验一个设置项；返回 ``(转换后的值, 错误文案)``。"""
        try:
            converted = self._convert_value(key, value, field)
        except ValueError as exc:
            return None, str(exc)
        if key == "checkin_card":
            return self._convert_card_group(key, converted, field)
        if key == "timezone":
            problem = _timezone_problem(converted)
            if problem:
                return None, problem
        slider = field.get("slider")
        if isinstance(slider, Mapping) and isinstance(converted, int):
            minimum = slider.get("min")
            maximum = slider.get("max")
            if isinstance(minimum, int) and converted < minimum:
                return None, f"{key} 不能小于 {minimum}"
            if isinstance(maximum, int) and converted > maximum:
                return None, f"{key} 不能大于 {maximum}"
        return converted, ""

    def _convert_card_group(
        self, key: str, value: Any, field: Mapping
    ) -> tuple[Any, str]:
        """转换 ``checkin_card`` 分组：逐项校验并与现有配置合并。

        ``backgrounds`` / ``boarding_backgrounds`` 不接受通过 settings 修改
        ——两个图池由专门的上传 / 删除接口维护，避免整组保存时误覆盖。
        """
        items = field.get("items") if isinstance(field, Mapping) else None
        if not isinstance(items, Mapping):
            return None, f"{key} 缺少配置定义"
        if "backgrounds" in value or "boarding_backgrounds" in value:
            return None, "图池请在对应排版的「图池」区域上传或删除，随改随生效"

        current = self._plugin.config.get(key)
        merged: dict[str, Any] = dict(current) if isinstance(current, dict) else {}
        for name, sub_value in value.items():
            sub = items.get(name)
            if not isinstance(sub, Mapping):
                return None, f"未知的签到卡片配置项：{name}"
            kind = str(sub.get("type") or "string")
            if kind == "bool":
                merged[name] = _as_bool(sub_value)
            elif kind == "string":
                text = str(sub_value).strip()
                options = sub.get("options")
                if isinstance(options, list) and options and text not in options:
                    labels = sub.get("labels") or options
                    allowed = " / ".join(str(v) for v in labels)
                    return None, f"{name} 只能是 {allowed} 之一"
                merged[name] = text
            elif kind == "object" and name == "text":
                text_items = sub.get("items")
                if not isinstance(text_items, Mapping):
                    return None, "卡片文案缺少配置定义"
                if not isinstance(sub_value, Mapping):
                    return None, "卡片文案必须是对象"
                inner_current = merged.get(name)
                inner = (
                    dict(inner_current) if isinstance(inner_current, dict) else {}
                )
                for text_key, text_value in sub_value.items():
                    if text_key not in text_items:
                        return None, f"未知的卡片文案项：{text_key}"
                    inner[text_key] = str(text_value)
                merged[name] = inner
            else:
                return None, f"签到卡片配置项 {name} 类型不支持"
        return merged, ""

    async def handle_settings_post(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        schema = self._settings_schema()
        config = self._plugin.config
        body = await self._body()
        values = body.get("values")
        if not isinstance(values, dict):
            return error_response("values 必须是对象", status_code=400)

        converted: dict[str, Any] = {}
        for key, value in values.items():
            if key not in schema:
                return error_response(f"未知配置项：{key}", status_code=400)
            result, problem = self._validate_settings_value(key, value, schema[key])
            if problem:
                return error_response(problem, status_code=400)
            converted[key] = result

        async with self._write_lock:
            failed = await self._write_config(config, converted, "积分中心设置")
            if failed is not None:
                return failed
        # 让签到奖励、上限、预留时长立即生效
        self._plugin._sync_api_config()
        return json_response(
            {
                "saved": True,
                "needs_reload": False,
                "saved_keys": sorted(converted),
                "message": "设置已保存并生效。",
            }
        )

    # ------------------------------------------------------------------
    # 维护：预留
    # ------------------------------------------------------------------
    async def handle_reservations(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        data = await self._plugin.store.read()
        records = []
        for reservation_id, record in (data.get("reservations") or {}).items():
            if not isinstance(record, dict):
                continue
            records.append(
                {
                    "id": str(reservation_id),
                    "user_key": record.get("user_key", ""),
                    "amount": record.get("amount", 0),
                    "status": record.get("status", ""),
                    "reason": record.get("reason", ""),
                    "created_at": record.get("created_at", ""),
                    "expires_at": record.get("expires_at", ""),
                }
            )
        records.sort(key=lambda item: str(item["created_at"]), reverse=True)
        return json_response(records)

    async def handle_cleanup(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        async with self._write_lock:
            expired = await self._plugin.points_api.cleanup_expired()
        return json_response({"expired": len(expired), "ids": expired})

    async def handle_release(self, reservation_id: str) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        try:
            from .reservations import PointsAPIError
        except ImportError:  # pragma: no cover
            from reservations import PointsAPIError

        try:
            async with self._write_lock:
                await self._plugin.points_api.release_reservation(
                    reservation_id, reason="manual_release"
                )
        except PointsAPIError as exc:
            return error_response(str(exc), status_code=400)
        return json_response({"ok": True, "id": reservation_id})

    # ------------------------------------------------------------------
    # 用户积分：查询与调整
    # ------------------------------------------------------------------
    async def handle_users(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        query = self._query_str("q")
        platform = self._query_str("platform") or None
        page = self._query_int("page", 1)
        page_size = self._query_int("page_size", 20)
        return json_response(
            await self._plugin.points_api.list_users(
                query=query, platform=platform, page=page, page_size=page_size
            )
        )

    _ADJUST_ACTIONS = ("add", "reduce", "set")

    async def handle_user_adjust(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        body = await self._body()
        action = str(body.get("action") or "").strip().lower()
        user_id = str(body.get("user_id") or "").strip()
        amount_raw = body.get("amount")
        if action not in self._ADJUST_ACTIONS:
            return error_response("action 必须是 add、reduce 或 set", status_code=400)
        if not user_id:
            return error_response("user_id 不能为空", status_code=400)
        if isinstance(amount_raw, bool):
            return error_response("amount 必须是整数", status_code=400)
        try:
            amount = int(amount_raw)
        except (TypeError, ValueError):
            return error_response("amount 必须是整数", status_code=400)
        if amount < 0:
            return error_response("amount 不能为负数", status_code=400)

        api = self._plugin.points_api
        # 先同步运行参数（含默认平台），再解析用户键
        self._plugin._sync_api_config()
        # 不带平台前缀时落到默认 QQ 平台（实例 ID 随部署而异，可能是 default）；
        # QQ 平台的 ID 必须纯数字，避免造出伪用户
        if ":" not in user_id and not user_id.isdigit():
            return error_response(
                "QQ 号必须是纯数字，或使用「平台:用户ID」格式", status_code=400
            )
        try:
            key = api.resolve_key(user_id)
        except PointsAPIError as exc:
            return error_response(str(exc), status_code=400)
        if amount > api.max_points:
            return error_response(
                f"amount 不能超过 {api.max_points}", status_code=400
            )

        store_users = (await self._plugin.store.read()).get("users") or {}
        exists = key in store_users
        profile = await api.get_profile(key)
        if not exists and action != "add":
            if action == "set" and amount == 0:
                return json_response(
                    {
                        "ok": True,
                        "message": "该用户没有积分记录，已视为 0。",
                        "change": {
                            "key": key,
                            "action": "set",
                            "requested": 0,
                            "before": 0,
                            "after": 0,
                            "delta": 0,
                        },
                        "profile": profile,
                    }
                )
            return error_response(
                "该用户没有积分记录，无法执行该操作；可先用「增加」为其建档",
                status_code=400,
            )

        async with self._write_lock:
            try:
                ledger_kwargs = {
                    "reason": "panel_adjust",
                    "actor": f"webui:{self._username() or 'unknown'}",
                }
                if action == "add":
                    change = await api.add_points(key, amount, **ledger_kwargs)
                elif action == "reduce":
                    change = await api.reduce_points(key, amount, **ledger_kwargs)
                else:
                    change = await api.set_points(key, amount, **ledger_kwargs)
            except PointsAPIError as exc:
                return error_response(str(exc), status_code=400)

        logger.info(
            "积分面板：%s 对 %s 执行 %s %s（%s → %s）。",
            self._username(),
            key,
            action,
            amount,
            change.before,
            change.after,
        )
        note = ""
        if action == "add" and change.delta < amount:
            note = f"已达积分上限 {api.max_points}，实际只增加 {change.delta}。"
        elif action == "reduce" and change.after > change.before - amount:
            note = "只扣除了可用积分（冻结部分不受影响）。"
        return json_response(
            {
                "ok": True,
                "message": note,
                "change": {
                    "key": change.key,
                    "action": change.action,
                    "requested": change.requested,
                    "before": change.before,
                    "after": change.after,
                    "delta": change.delta,
                },
                "profile": await api.get_profile(key),
            }
        )

    # ------------------------------------------------------------------
    # 用户积分：重置签到状态（调试用，不动积分）
    # ------------------------------------------------------------------
    async def handle_user_checkin_reset(self) -> Any:
        """解除用户「今日已签到」状态，供调试重复签到；积分不做任何变动。

        ``mode``：
        - ``yesterday``：把 ``last_checkin`` 回退到昨天，连续天数保持，
          再次签到按连续 +1（恢复「今天还没签」的自然状态）；
        - ``clear``：``last_checkin`` / ``streak`` / ``total_checkin`` 清零，
          用于重测首次签到与断签。
        """
        authed = self._require_auth()
        if authed is not None:
            return authed
        body = await self._body()
        mode = str(body.get("mode") or "").strip().lower()
        user_id = str(body.get("user_id") or "").strip()
        if mode not in ("yesterday", "clear"):
            return error_response(
                "mode 必须是 yesterday（回退到昨天）或 clear（清空签到记录）",
                status_code=400,
            )
        if not user_id:
            return error_response("user_id 不能为空", status_code=400)
        api = self._plugin.points_api
        self._plugin._sync_api_config()
        if ":" not in user_id and not user_id.isdigit():
            return error_response(
                "QQ 号必须是纯数字，或使用「平台:用户ID」格式", status_code=400
            )
        try:
            key = api.resolve_key(user_id)
        except PointsAPIError as exc:
            return error_response(str(exc), status_code=400)

        today = self._plugin._today()
        try:
            yesterday = (
                datetime.fromisoformat(today).date() - timedelta(days=1)
            ).isoformat()
        except ValueError:
            yesterday = ""

        async with self._plugin.store.transaction() as data:
            users = data.get("users")
            if not isinstance(users, dict) or key not in users:
                return error_response("该用户没有积分 / 签到记录", status_code=400)
            user = user_record(data, key)
            before = {
                "last_checkin": str(user.get("last_checkin") or ""),
                "streak": int(user.get("streak") or 0),
                "total_checkin": int(user.get("total_checkin") or 0),
            }
            changed = False
            if mode == "yesterday":
                if before["last_checkin"] == today:
                    user["last_checkin"] = yesterday
                    changed = True
            elif before["last_checkin"] or before["streak"] or before["total_checkin"]:
                user["last_checkin"] = ""
                user["streak"] = 0
                user["total_checkin"] = 0
                changed = True
            after = {
                "last_checkin": str(user.get("last_checkin") or ""),
                "streak": int(user.get("streak") or 0),
                "total_checkin": int(user.get("total_checkin") or 0),
            }

        if changed:
            logger.info(
                "积分面板：%s 重置 %s 的签到状态（mode=%s）：%s → %s",
                self._username(),
                key,
                mode,
                before,
                after,
            )
        if not changed:
            message = "该用户今天没有签到记录，无需重置。"
        elif mode == "yesterday":
            message = "已解除今日签到：积分不变，再次签到按连续天数 +1。"
        else:
            message = "已清空签到记录（连续 / 累计归零，积分不变）。"
        return json_response(
            {
                "ok": True,
                "changed": changed,
                "key": key,
                "mode": mode,
                "before": before,
                "after": after,
                "message": message,
            }
        )

    # ------------------------------------------------------------------
    # 积分流水
    # ------------------------------------------------------------------
    async def handle_ledger(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        try:
            data = await self._plugin.ledger.list(
                key=self._query_str("key"),
                keyword=self._query_str("q"),
                kind=self._query_str("kind"),
                page=self._query_int("page", 1),
                page_size=self._query_int("page_size", 20, maximum=200),
            )
        except Exception:
            logger.exception("积分：面板读取积分流水失败。")
            return error_response("积分流水暂时无法读取，请稍后重试", status_code=503)
        data["kinds"] = [
            {"value": value, "label": label} for value, label in KIND_LABELS.items()
        ]
        return json_response(data)

    # ------------------------------------------------------------------
    # 同作者插件的管理接口（运行时可选能力，经版本握手后代理）
    # ------------------------------------------------------------------
    @staticmethod
    def _suite_admin_version(meta: Any, spec: SuitePluginSpec) -> int | None:
        """读取插件暴露的管理接口版本；不受支持时返回 ``None``。"""
        star_cls = _attr(meta, "star_cls", None)
        admin = getattr(star_cls, spec.attr, None) if star_cls else None
        if admin is None:
            return None
        version = getattr(admin, "ADMIN_API_VERSION", None)
        return version if version in spec.versions else None

    @staticmethod
    def _echo_admin_version(meta: Any) -> int | None:
        """读取插件暴露的回声洞管理接口版本；不受支持时返回 ``None``。"""
        return PanelAPI._suite_admin_version(
            meta, SUITE_PLUGIN_SPECS[ECHO_PLUGIN_NAME]
        )

    _SUITE_ADMIN_STATUS = {
        "not_installed": 404,
        "not_managed": 403,
        "inactive": 409,
        "unsupported": 409,
        "not_linked": 409,
    }
    # 兼容旧名
    _ECHO_ADMIN_STATUS = _SUITE_ADMIN_STATUS

    async def _resolve_suite_admin(
        self, plugin_name: str
    ) -> tuple[Any | None, str, str]:
        """定位同作者插件的管理接口。返回 ``(admin, reason, message)``。

        依次检查：已安装 → 作者在可管理列表 → 已启用 → 管理接口版本受支持 →
        已链接到积分中心。
        """
        spec = SUITE_PLUGIN_SPECS.get(plugin_name)
        if spec is None:
            return None, "not_installed", f"未注册的插件：{plugin_name}"
        meta = self._find_star(plugin_name)
        if meta is None:
            return None, "not_installed", spec.messages["not_installed"]
        author = str(_attr(meta, "author", "") or "")
        if author not in self._managed_authors():
            return None, "not_managed", spec.messages["not_managed"]
        if _attr(meta, "activated", True) is False:
            return None, "inactive", spec.messages["inactive"]
        if self._suite_admin_version(meta, spec) is None:
            return None, "unsupported", spec.messages["unsupported"]
        links = await self._plugin.store.read_links()
        if not (links.get("links") or {}).get(plugin_name, False):
            return None, "not_linked", spec.messages["not_linked"]
        star_cls = _attr(meta, "star_cls", None)
        return getattr(star_cls, spec.attr, None), "ok", ""

    async def _resolve_echo_admin(self) -> tuple[Any | None, str, str]:
        """定位回声洞管理接口。返回 ``(admin, reason, message)``。"""
        return await self._resolve_suite_admin(ECHO_PLUGIN_NAME)

    def _suite_guard(self, reason: str, message: str) -> Any | None:
        if reason == "ok":
            return None
        return error_response(
            message, status_code=self._SUITE_ADMIN_STATUS.get(reason, 400)
        )

    def _echo_admin_guard(self, reason: str, message: str) -> Any | None:
        return self._suite_guard(reason, message)

    def _suite_error(self, exc: Exception, label: str) -> Any:
        """把管理接口的业务异常映射为错误响应（约定：``status_code`` 属性）。"""
        status_code = getattr(exc, "status_code", None)
        if isinstance(status_code, int):
            return error_response(str(exc), status_code=status_code)
        logger.exception("积分：%s管理接口执行失败。", label)
        return error_response(f"{label}管理操作失败，请查看日志", status_code=500)

    def _echo_error(self, exc: Exception) -> Any:
        return self._suite_error(exc, "回声洞")

    async def handle_echo_status(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_echo_admin()
        links = await self._plugin.store.read_links()
        payload: dict[str, Any] = {
            "available": reason == "ok",
            "reason": reason,
            "message": message,
            "linked": bool(
                (links.get("links") or {}).get(ECHO_PLUGIN_NAME, False)
            ),
        }
        if reason == "ok":
            status = await admin.get_status()
            payload["counts"] = status.get("counts") or {}
            payload["limits"] = status.get("limits") or {}
            payload["version"] = status.get("version")
        return json_response(payload)

    async def handle_echo_list(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_echo_admin()
        failure = self._echo_admin_guard(reason, message)
        if failure is not None:
            return failure
        try:
            result = await admin.list_echoes(
                status=self._query_str("status"),
                mode=self._query_str("mode"),
                query=self._query_str("q"),
                page=self._query_int("page", 1),
                page_size=self._query_int("page_size", 20, maximum=50),
            )
        except ValueError as exc:
            return self._echo_error(exc)
        return json_response(result)

    async def handle_echo_create(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_echo_admin()
        failure = self._echo_admin_guard(reason, message)
        if failure is not None:
            return failure
        body = await self._body()
        content = body.get("content")
        if not isinstance(content, str) or not content.strip():
            return error_response("content 不能为空", status_code=400)
        mode = str(body.get("mode") or "anonymous").strip().lower()
        try:
            async with self._write_lock:
                created = await admin.create_direct_echo(
                    content=content,
                    mode=mode,
                    nickname=str(body.get("nickname") or ""),
                    author_name=str(body.get("author_name") or ""),
                    batch=bool(body.get("batch", False)),
                    creator=f"WebUI:{self._username()}",
                )
        except ValueError as exc:
            return self._echo_error(exc)
        except Exception:
            logger.exception("积分：面板直接添加回声失败。")
            return error_response("添加回声失败，请查看日志", status_code=500)
        return json_response({"ok": True, "created": created})

    async def handle_echo_review(self, echo_id: str) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_echo_admin()
        failure = self._echo_admin_guard(reason, message)
        if failure is not None:
            return failure
        body = await self._body()
        approve = body.get("approve")
        if not isinstance(approve, bool):
            return error_response("approve 必须是布尔值", status_code=400)
        notify = body.get("notify")
        if notify is not None and not isinstance(notify, bool):
            return error_response("notify 必须是布尔值", status_code=400)
        kwargs: dict[str, Any] = {}
        if notify is not None:
            kwargs["notify"] = notify
        try:
            async with self._write_lock:
                result = await admin.review_echo(
                    echo_id,
                    approve=approve,
                    reason=str(body.get("reason") or ""),
                    reviewer=f"WebUI:{self._username()}",
                    **kwargs,
                )
        except ValueError as exc:
            return self._echo_error(exc)
        except Exception:
            logger.exception("积分：面板审核回声失败。")
            return error_response("审核操作失败，请查看日志", status_code=500)
        return json_response({"ok": True, "echo": result})

    async def handle_echo_update(self, echo_id: str) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_echo_admin()
        failure = self._echo_admin_guard(reason, message)
        if failure is not None:
            return failure
        body = await self._body()
        updates: dict[str, Any] = {}
        for field in ("content", "mode", "nickname", "reject_reason"):
            value = body.get(field)
            if value is None:
                continue
            if not isinstance(value, str):
                return error_response(f"{field} 必须是字符串", status_code=400)
            updates[field] = value
        if not updates:
            return error_response("没有需要更新的字段", status_code=400)
        try:
            async with self._write_lock:
                result = await admin.update_echo(
                    echo_id, editor=f"WebUI:{self._username()}", **updates
                )
        except ValueError as exc:
            return self._echo_error(exc)
        except Exception:
            logger.exception("积分：面板编辑回声失败。")
            return error_response("编辑操作失败，请查看日志", status_code=500)
        return json_response({"ok": True, "echo": result})

    async def handle_echo_delete(self, echo_id: str) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_echo_admin()
        failure = self._echo_admin_guard(reason, message)
        if failure is not None:
            return failure
        try:
            async with self._write_lock:
                result = await admin.delete_echo(
                    echo_id, operator=f"WebUI:{self._username()}"
                )
        except ValueError as exc:
            return self._echo_error(exc)
        except Exception:
            logger.exception("积分：面板删除回声失败。")
            return error_response("删除操作失败，请查看日志", status_code=500)
        return json_response({"ok": True, "echo": result})

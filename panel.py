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
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

try:
    from astrbot.api import logger
except ImportError:  # pragma: no cover - 测试桩
    import logging

    logger = logging.getLogger("astrbot-test")

try:
    from astrbot.api.web import error_response, json_response
except ImportError:  # pragma: no cover - 测试桩会提供同名 helper

    class _SimpleResponse:
        def __init__(self, data: Any, status_code: int = 200) -> None:
            self.data = data
            self.status_code = status_code

    def json_response(data: Any, status_code: int = 200) -> _SimpleResponse:
        return _SimpleResponse(data, status_code)

    def error_response(message: str, status_code: int = 400) -> _SimpleResponse:
        return _SimpleResponse({"error": message}, status_code)


PLUGIN_NAME = "astrbot_plugin_points"


def _default_request() -> Any:
    """返回当前请求上下文代理；测试里会被替换成假对象。"""
    try:
        from astrbot.api.web import request
    except ImportError:  # pragma: no cover
        return None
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


class PanelAPI:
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
            for key, value in converted.items():
                try:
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
                logger.exception("积分：保存插件 %s 的配置失败。", name)
                return error_response(
                    "保存配置失败，请查看 AstrBot 日志", status_code=500
                )

        return json_response(
            {
                "saved": True,
                "needs_reload": False,
                "saved_keys": sorted(converted),
                "message": "配置已保存；如未生效请重载该插件。",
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

"""最小 astrbot 模块桩，用于脱离 AstrBot 本体运行积分插件单元测试。

只实现插件真正用到的接口：指令/权限装饰器、MessageChain、消息组件（Image）、
Star、logger、插件数据目录解析函数，以及独立插件页面用到的 Web API helper。
"""

from __future__ import annotations

import base64
import logging
import sys
import types
from pathlib import Path
from types import SimpleNamespace


class AstrBotConfig(dict):
    """AstrBot 的配置对象（dict 子类）桩。

    支持 ``schema`` 属性与可替换的保存函数，便于面板测试。
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.schema: dict = {}
        self.saved: list[dict] | None = None

    async def save_config_async(self, values=None) -> None:
        if values:
            self.update(values)
        self.saved = dict(self)


class MessageChain:
    def __init__(self, chain=None):
        self.chain = list(chain or [])

    def message(self, text) -> MessageChain:
        self.chain.append({"type": "plain", "text": str(text)})
        return self


class Context:
    """插件上下文桩；具体能力由测试按需挂载。"""


class Star:
    name = "astrbot_plugin_points"
    author = "test"

    def __init__(self, context, config=None):
        self.context = context
        self.config = config if config is not None else {}

    async def initialize(self) -> None:
        return None

    async def terminate(self) -> None:
        return None


class Filter:
    class PermissionType:
        ADMIN = "admin"
        MEMBER = "member"

    @staticmethod
    def command(name=None, alias=None, **kwargs):
        def decorator(func):
            names = {name} if name else set()
            names |= set(alias or ())
            func.__command_names__ = names
            func.__command_kwargs__ = kwargs
            return func

        return decorator

    @staticmethod
    def permission_type(permission_type, **kwargs):
        def decorator(func):
            func.__admin_only__ = permission_type == Filter.PermissionType.ADMIN
            return func

        return decorator


class AstrMessageEvent:
    """事件基类桩（仅用于类型注解）。"""


class Image:
    """``astrbot.api.message_components.Image`` 桩：记录构造参数供断言。"""

    def __init__(self, file: str = "", **kwargs) -> None:
        self.file = file
        self.path = str(kwargs.get("path") or "")
        self.url = ""
        self.data: bytes = kwargs.get("data") or b""

    @staticmethod
    def fromFileSystem(path) -> Image:
        resolved = Path(path).resolve(strict=False)
        return Image(resolved.as_uri(), path=str(resolved))

    @staticmethod
    def fromURL(url: str) -> Image:
        image = Image(url)
        image.url = url
        return image

    @staticmethod
    def fromBase64(base64_data: str) -> Image:
        image = Image(f"base64://{base64_data}")
        image.data = base64.b64decode(base64_data)
        return image

    @staticmethod
    def fromBytes(data: bytes) -> Image:
        image = Image(f"base64://{base64.b64encode(data).decode()}")
        image.data = data
        return image


class _SimpleResponse:
    def __init__(self, data, status_code=200):
        self.data = data
        self.status_code = status_code


def json_response(data, status_code=200):
    return _SimpleResponse(data, status_code)


def error_response(message, status_code=400):
    return _SimpleResponse({"error": message}, status_code)


def file_response(path, filename=None, content_type=None):
    """文件响应桩：记录路径与类型，供上传/图片测试断言。"""
    return _SimpleResponse(
        {"file": str(path), "filename": filename, "content_type": content_type}
    )


def get_astrbot_data_path() -> str:
    return str(Path.cwd() / "data")


def get_astrbot_plugin_path() -> str:
    return str(Path.cwd() / "data" / "plugins")


def install() -> None:
    """把桩模块注入 sys.modules。"""
    astrbot = types.ModuleType("astrbot")
    astrbot.__path__ = []

    api = types.ModuleType("astrbot.api")
    api.AstrBotConfig = AstrBotConfig
    api.logger = logging.getLogger("astrbot-test")
    api.__path__ = []

    event = types.ModuleType("astrbot.api.event")
    event.filter = Filter
    event.AstrMessageEvent = AstrMessageEvent
    event.MessageChain = MessageChain
    event.__path__ = []

    message_components = types.ModuleType("astrbot.api.message_components")
    message_components.Image = Image

    star = types.ModuleType("astrbot.api.star")
    star.Context = Context
    star.Star = Star
    star.__path__ = []

    web = types.ModuleType("astrbot.api.web")
    web.json_response = json_response
    web.error_response = error_response
    web.file_response = file_response
    web.request = SimpleNamespace(username=None)

    util = types.ModuleType("astrbot.api.util")
    util.get_astrbot_plugin_path = get_astrbot_plugin_path

    core = types.ModuleType("astrbot.core")
    core.__path__ = []
    core_utils = types.ModuleType("astrbot.core.utils")
    core_utils.__path__ = []
    astrbot_path = types.ModuleType("astrbot.core.utils.astrbot_path")
    astrbot_path.get_astrbot_data_path = get_astrbot_data_path
    astrbot_path.get_astrbot_plugin_path = get_astrbot_plugin_path

    modules = {
        "astrbot": astrbot,
        "astrbot.api": api,
        "astrbot.api.event": event,
        "astrbot.api.message_components": message_components,
        "astrbot.api.star": star,
        "astrbot.api.web": web,
        "astrbot.api.util": util,
        "astrbot.core": core,
        "astrbot.core.utils": core_utils,
        "astrbot.core.utils.astrbot_path": astrbot_path,
    }
    sys.modules.update(modules)

    astrbot.api = api
    astrbot.core = core
    api.event = event
    api.message_components = message_components
    api.star = star
    api.web = web
    api.util = util
    core.utils = core_utils
    core_utils.astrbot_path = astrbot_path

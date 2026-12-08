"""积分插件测试的公共辅助工具。"""

from __future__ import annotations

import importlib.util
import json
import sys
import uuid
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
TMP_ROOT = Path(__file__).resolve().parent / ".tmp"


def load_main():
    """以顶层模块方式加载插件 main.py，便于直接调用指令处理函数。"""
    if "points_main" in sys.modules:
        return sys.modules["points_main"]
    spec = importlib.util.spec_from_file_location(
        "points_main", PLUGIN_DIR / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["points_main"] = module
    spec.loader.exec_module(module)
    return module


def make_tmp_dir() -> Path:
    """创建独立临时目录。

    手动建目录而不使用 tempfile.mkdtemp：后者在部分 Windows 受限环境下会生成
    仅属主可访问的 ACL，导致后续读写被拒绝。
    """
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    path = TMP_ROOT / f"case-{uuid.uuid4().hex[:8]}"
    path.mkdir()
    return path


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class FakeResult:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeAt:
    """AstrBot At 组件的最小替身。"""

    def __init__(self, qq: str, name: str = "") -> None:
        self.qq = qq
        self.name = name


class FakeEvent:
    def __init__(
        self,
        message_str: str,
        sender_id: str = "10001",
        sender_name: str = "小明",
        umo: str = "aiocqhttp:FriendMessage:10001",
        admin: bool = False,
        messages: list | None = None,
    ) -> None:
        self.message_str = message_str
        self._sender_id = sender_id
        self._sender_name = sender_name
        self._umo = umo
        self._admin = admin
        self._messages = list(messages or [])
        self.role = "admin" if admin else "member"

    def get_sender_id(self) -> str:
        return self._sender_id

    def get_sender_name(self) -> str:
        return self._sender_name

    def get_platform_name(self) -> str:
        return "aiocqhttp"

    def get_platform_id(self) -> str:
        return "aiocqhttp"

    def get_group_id(self) -> str:
        return self._umo.split(":", 2)[2] if "GroupMessage" in self._umo else ""

    def get_messages(self) -> list:
        return list(self._messages)

    @property
    def unified_msg_origin(self) -> str:
        return self._umo

    def is_admin(self) -> bool:
        return self._admin

    def plain_result(self, text: str) -> FakeResult:
        return FakeResult(text)


class FakeStarMeta:
    def __init__(
        self,
        name: str,
        author: str = "zcz712",
        display_name: str = "",
        version: str = "1.0.0",
        activated: bool = True,
        config=None,
        schema=None,
    ) -> None:
        self.name = name
        self.author = author
        self.display_name = display_name or name
        self.version = version
        self.activated = activated
        self.config = config
        self.star_cls = None
        if config is not None and schema is not None:
            config.schema = schema


class FakeContext:
    """指令与面板测试共用的最小上下文。"""

    def __init__(self) -> None:
        self.config = {"wake_prefix": ["/"]}
        self.registered: dict[str, object] = {}
        self.stars: list[FakeStarMeta] = []
        self.web_routes: list[tuple] = []

    def get_config(self) -> dict:
        return self.config

    def get_registered_star(self, name: str):
        return self.registered.get(name)

    def get_all_stars(self):
        return list(self.stars)

    def register_web_api(self, route, handler, methods, desc) -> None:
        self.web_routes.append((route, handler, methods, desc))

    async def send_message(self, umo, message_chain) -> bool:  # pragma: no cover
        return True


async def run_handler(handler, event) -> list[str]:
    results = []
    async for item in handler(event):
        results.append(item.text)
    return results

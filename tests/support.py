"""积分插件测试的公共辅助工具。"""

from __future__ import annotations

import importlib.util
import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

PLUGIN_DIR = Path(__file__).resolve().parents[1]
TMP_ROOT = Path(__file__).resolve().parent / ".tmp"

ECHO_PLUGIN_NAME = "astrbot_plugin_echo_chamber"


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
    """指令结果的桩：plain_result 只有文字，chain_result 带消息链。"""

    def __init__(self, text: str = "", chain: list | None = None) -> None:
        self.text = text
        self.chain = list(chain or [])


class FakeAt:
    """AstrBot At 组件的最小替身。"""

    def __init__(self, qq: str, name: str = "") -> None:
        self.qq = qq
        self.name = name


class FakePlatformMeta:
    """平台实例元数据桩：id 是实例 ID（如 default），name 是适配器类型名。"""

    def __init__(self, platform_id: str = "aiocqhttp", name: str = "aiocqhttp"):
        self.id = platform_id
        self.name = name


class FakePlatformInstance:
    def __init__(self, platform_id: str = "aiocqhttp", name: str = "aiocqhttp"):
        self._meta = FakePlatformMeta(platform_id, name)

    def meta(self) -> FakePlatformMeta:
        return self._meta


class FakePlatformManager:
    def __init__(self, instances=None):
        self._instances = (
            instances if instances is not None else [FakePlatformInstance()]
        )

    def get_insts(self) -> list:
        return list(self._instances)


class FakeEvent:
    def __init__(
        self,
        message_str: str,
        sender_id: str = "10001",
        sender_name: str = "小明",
        umo: str = "aiocqhttp:FriendMessage:10001",
        admin: bool = False,
        messages: list | None = None,
        platform_id: str = "aiocqhttp",
        platform_name: str = "aiocqhttp",
    ) -> None:
        self.message_str = message_str
        self._sender_id = sender_id
        self._sender_name = sender_name
        self._umo = umo
        self._admin = admin
        self._messages = list(messages or [])
        # 实例 ID 与适配器类型名分开模拟：真实部署的实例 ID 可能是 default
        self._platform_id = platform_id
        self._platform_name = platform_name
        self.role = "admin" if admin else "member"

    def get_sender_id(self) -> str:
        return self._sender_id

    def get_sender_name(self) -> str:
        return self._sender_name

    def get_platform_name(self) -> str:
        return self._platform_name

    def get_platform_id(self) -> str:
        return self._platform_id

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

    def chain_result(self, chain: list) -> FakeResult:
        return FakeResult("", chain=list(chain))


class FakeRequest:
    """面板接口用的最小请求对象（登录用户名、查询参数、JSON 体、上传文件）。"""

    def __init__(self, username: str | None = None) -> None:
        self.username = username
        self.body: dict | None = {}
        self.query: dict = {}
        self.files: dict = {}

    async def json(self, default=None):
        return self.body if self.body is not None else default

    async def files(self):
        return dict(self.files)


class FakeUpload:
    """上传文件的最小替身：文件名 + 字节内容。"""

    def __init__(self, filename: str, data: bytes) -> None:
        self.filename = filename
        self.data = data

    async def read(self, length: int = -1) -> bytes:
        return self.data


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
        self.platform_manager = FakePlatformManager()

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


async def run_handler_results(handler, event) -> list[FakeResult]:
    """同 :func:`run_handler`，但保留原始结果对象（可断言消息链）。"""
    results = []
    async for item in handler(event):
        results.append(item)
    return results


# ----------------------------------------------------------------------
# 回声洞管理接口替身（echo_admin_api 的最小实现，记录调用参数）
# ----------------------------------------------------------------------
class FakeEchoAdminError(ValueError):
    """模拟 echo_admin.EchoAdminError 的 status_code 约定。"""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class FakeEchoAdmin:
    """回声洞后台管理接口的最小替身。"""

    ADMIN_API_VERSION = 1

    def __init__(self) -> None:
        self.echoes: dict[str, dict] = {}
        self.next_id = 1
        self.calls: list[tuple] = []

    def seed(
        self,
        echo_id: int | None = None,
        *,
        status: str = "pending",
        mode: str = "anonymous",
        content: str = "内容",
        nickname: str = "",
        reject_reason: str = "",
    ) -> dict:
        eid = echo_id if echo_id is not None else self.next_id
        self.next_id = max(self.next_id, eid + 1)
        echo = {
            "id": eid,
            "content": content,
            "mode": mode,
            "nickname": nickname,
            "status": status,
            "reject_reason": reject_reason,
        }
        self.echoes[str(eid)] = echo
        return echo

    async def get_status(self) -> dict:
        counts = {
            "all": len(self.echoes),
            "pending": 0,
            "approved": 0,
            "rejected": 0,
        }
        for echo in self.echoes.values():
            if echo["status"] in counts:
                counts[echo["status"]] += 1
        return {
            "version": self.ADMIN_API_VERSION,
            "counts": counts,
            "limits": {"max_length": 30, "min_length": 3},
        }

    async def list_echoes(
        self, *, status="", mode="", query="", page=1, page_size=20
    ) -> dict:
        self.calls.append(("list", status, mode, query, page, page_size))
        items = [
            dict(echo)
            for echo in self.echoes.values()
            if (not status or echo["status"] == status)
            and (not mode or echo["mode"] == mode)
            and (not query or query in echo["content"])
        ]
        return {
            "items": items,
            "total": len(items),
            "page": page,
            "page_size": page_size,
            "total_pages": 1,
        }

    async def review_echo(
        self, echo_id, *, approve, reason="", reviewer="", notify=None
    ) -> dict:
        self.calls.append(("review", echo_id, approve, reason, reviewer, notify))
        echo = self.echoes.get(str(echo_id))
        if echo is None:
            raise FakeEchoAdminError(
                f"没有找到编号为 #{echo_id} 的回声", status_code=404
            )
        if approve and echo["status"] == "approved":
            raise FakeEchoAdminError(
                f"#{echo_id} 已经是「已通过」状态", status_code=409
            )
        echo["status"] = "approved" if approve else "rejected"
        echo["reject_reason"] = "" if approve else reason
        return dict(echo)

    async def update_echo(self, echo_id, **updates) -> dict:
        self.calls.append(("update", echo_id, dict(updates)))
        echo = self.echoes.get(str(echo_id))
        if echo is None:
            raise FakeEchoAdminError(
                f"没有找到编号为 #{echo_id} 的回声", status_code=404
            )
        echo.update(updates)
        return dict(echo)

    async def delete_echo(self, echo_id, *, operator="") -> dict:
        self.calls.append(("delete", echo_id, operator))
        echo = self.echoes.pop(str(echo_id), None)
        if echo is None:
            raise FakeEchoAdminError(
                f"没有找到编号为 #{echo_id} 的回声", status_code=404
            )
        return dict(echo)

    async def create_direct_echo(
        self,
        *,
        content,
        mode="anonymous",
        nickname="",
        author_name="",
        batch=False,
        creator="",
    ) -> list[dict]:
        self.calls.append(
            ("create", content, mode, nickname, author_name, batch, creator)
        )
        lines = content.splitlines() if batch else [content]
        created = []
        for line in lines:
            cleaned = line.strip()
            if not cleaned:
                continue
            created.append(
                self.seed(status="approved", mode=mode, content=cleaned)
            )
        return created


def make_echo_star(
    admin: FakeEchoAdmin | None = None,
    *,
    activated: bool = True,
    author: str = "zcz712",
    with_admin: bool = True,
) -> SimpleNamespace:
    """构造面板探测用的回声洞插件元数据。"""

    class EchoStar:
        pass

    star_cls = EchoStar()
    if with_admin:
        star_cls.echo_admin_api = admin if admin is not None else FakeEchoAdmin()
    return SimpleNamespace(
        name=ECHO_PLUGIN_NAME,
        author=author,
        display_name="回声洞",
        version="2.2.0",
        activated=activated,
        config=None,
        star_cls=star_cls,
    )

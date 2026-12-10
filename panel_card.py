"""签到卡片面板接入：背景图池的上传 / 列表 / 缩略图 / 删除。

以混入方式并入 :class:`PanelAPI`。上传保存在 AstrBot 插件配置的文件目录
约定下（``data/plugin_data/astrbot_plugin_points/files/checkin_card/backgrounds/``），
配置值是 ``files/...`` 相对路径列表，与 AstrBot 原生配置页的「文件上传」
控件读写同一份数据：两边增删都能看到同一个图池。
"""

from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Any

from astrbot.api import logger
from astrbot.api.web import (
    error_response,
    file_response,
    json_response,
)

try:
    from .checkin_card import IMAGE_SUFFIXES
except ImportError:  # pragma: no cover - 顶层加载时（单元测试）
    from checkin_card import IMAGE_SUFFIXES  # type: ignore[no-redef]

# AstrBot 配置上传目录约定：files/<key 路径，点转斜杠>/checkin_card.backgrounds
CARD_BACKGROUND_FOLDER = Path("files") / "checkin_card" / "backgrounds"

_IMAGE_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}

# 保留中英文、数字、点、横线、下划线；其余（含路径分隔符）替换为下划线
_FILENAME_SANITIZE_RE = re.compile(r"[^\w.\-一-龥]+")


def _sanitize_filename(name: str) -> str:
    cleaned = _FILENAME_SANITIZE_RE.sub("_", (name or "").strip())
    return cleaned.lstrip(".")[:120]


class CardPanelMixin:
    """积分中心面板对签到卡片背景图池的管理接口。"""

    # ------------------------------------------------------------------
    # 路径与配置
    # ------------------------------------------------------------------
    def _card_uploads_dir(self) -> Path:
        return Path(self._plugin._data_dir) / CARD_BACKGROUND_FOLDER

    def _card_group(self) -> dict[str, Any]:
        group = self._plugin.config.get("checkin_card")
        return dict(group) if isinstance(group, dict) else {}

    def _resolve_rel(self, rel: Any) -> Path | None:
        """把 ``files/...`` 相对路径安全解析到数据目录内。"""
        text = str(rel or "").replace("\\", "/").strip().lstrip("/")
        if not text:
            return None
        base = Path(self._plugin._data_dir).resolve()
        candidate = (base / text).resolve()
        try:
            candidate.relative_to(base)
        except ValueError:
            return None
        return candidate

    async def _save_card_group(self, group: dict[str, Any]) -> Any | None:
        """写回 ``checkin_card`` 分组；返回错误响应或 ``None``（成功）。"""
        async with self._write_lock:
            return await self._write_config(
                self._plugin.config, {"checkin_card": group}, "签到卡片"
            )

    # ------------------------------------------------------------------
    # 接口
    # ------------------------------------------------------------------
    async def handle_card_backgrounds_get(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        entries: dict[str, dict[str, Any]] = {}
        uploads_dir = self._card_uploads_dir()
        if uploads_dir.is_dir():
            for path in sorted(uploads_dir.iterdir()):
                if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
                    continue
                rel = path.relative_to(Path(self._plugin._data_dir)).as_posix()
                entries[rel] = {"path": rel, "name": path.name, "exists": True}
        configured = self._card_group().get("backgrounds")
        if isinstance(configured, list):
            for item in configured:
                resolved = self._resolve_rel(item)
                if resolved is None:
                    continue
                rel = resolved.relative_to(
                    Path(self._plugin._data_dir).resolve()
                ).as_posix()
                if rel not in entries:
                    entries[rel] = {
                        "path": rel,
                        "name": resolved.name,
                        "exists": resolved.is_file(),
                    }
        return json_response({"items": list(entries.values())})

    async def handle_card_background_image(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        resolved = self._resolve_rel(self._query_str("path"))
        if resolved is None or not resolved.is_file():
            return error_response("背景图不存在", status_code=404)
        mime = _IMAGE_MIME.get(resolved.suffix.lower())
        if mime is None:
            return error_response("不支持的图片格式", status_code=400)
        # 前端缩略图走 base64（带登录态的 <img> 拿不到插件 API 的绝对前缀）
        if self._query_str("as") == "base64":
            try:
                data = resolved.read_bytes()
            except OSError:
                return error_response("背景图读取失败", status_code=500)
            encoded = base64.b64encode(data).decode()
            return json_response({"data_url": f"data:{mime};base64,{encoded}"})
        try:
            return file_response(str(resolved), content_type=mime)
        except TypeError:  # pragma: no cover - 旧版签名兼容
            return file_response(str(resolved), content_type=mime)

    async def handle_card_background_upload(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        upload = await self._gacha_upload_file()
        if upload is None:
            return error_response("缺少上传文件字段 file", status_code=400)
        _, filename, data = upload
        filename = _sanitize_filename(filename)
        if not filename:
            return error_response("文件名无效", status_code=400)
        if Path(filename).suffix.lower() not in IMAGE_SUFFIXES:
            joined = " / ".join(ext.lstrip(".") for ext in IMAGE_SUFFIXES)
            return error_response(f"仅支持 {joined} 图片", status_code=400)
        if not data:
            return error_response("上传内容为空", status_code=400)

        uploads_dir = self._card_uploads_dir()
        try:
            uploads_dir.mkdir(parents=True, exist_ok=True)
            target = uploads_dir / filename
            target.write_bytes(data)
        except OSError:
            logger.exception("积分：保存签到卡片底图失败。")
            return error_response("保存上传文件失败", status_code=500)
        rel = target.relative_to(Path(self._plugin._data_dir)).as_posix()

        group = self._card_group()
        backgrounds = group.get("backgrounds")
        if not isinstance(backgrounds, list):
            backgrounds = []
        if rel not in backgrounds:
            backgrounds.append(rel)
        group["backgrounds"] = backgrounds
        failed = await self._save_card_group(group)
        if failed is not None:
            return failed
        return json_response({"uploaded": True, "path": rel, "name": filename})

    async def handle_card_background_delete(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        body = await self._body()
        resolved = self._resolve_rel(body.get("path"))
        if resolved is None:
            return error_response("路径无效", status_code=400)

        uploads_dir = self._card_uploads_dir().resolve()
        removed_file = False
        try:
            resolved.relative_to(uploads_dir)
        except ValueError:
            in_uploads = False
        else:
            in_uploads = True
        if in_uploads and resolved.is_file():
            try:
                resolved.unlink()
                removed_file = True
            except OSError:
                logger.exception("积分：删除签到卡片底图失败。")
                return error_response("删除文件失败", status_code=500)

        group = self._card_group()
        backgrounds = group.get("backgrounds")
        if isinstance(backgrounds, list):
            target = resolved.relative_to(
                Path(self._plugin._data_dir).resolve()
            ).as_posix()
            group["backgrounds"] = [
                item for item in backgrounds if self._norm_rel(item) != target
            ]
            failed = await self._save_card_group(group)
            if failed is not None:
                return failed
        return json_response({"deleted": True, "removed_file": removed_file})

    @staticmethod
    def _norm_rel(item: Any) -> str:
        return str(item or "").replace("\\", "/").strip().lstrip("/")

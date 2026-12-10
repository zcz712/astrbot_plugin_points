"""「收藏集抽卡」面板接入（供积分中心面板代理调用）。

以混入方式并入 :class:`PanelAPI`：积分插件只依赖抽卡插件运行时暴露的
``gacha_admin_api``（版本握手 + ``GachaAdminError.status_code`` 约定），
不导入其代码。上传读取 ``request.files()["file"]``，图片回传用
``astrbot.api.web.file_response``。
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from astrbot.api.web import (
    error_response,
    file_response,
    json_response,
)

GACHA_PLUGIN_NAME = "astrbot_plugin_collection_gacha"
GACHA_ADMIN_SUPPORTED_VERSIONS = (1,)

# 本地图片扩展名 → MIME；与抽卡插件 admin_api.IMAGE_EXTENSIONS 对齐
_IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def _as_bool(value: Any) -> bool:
    """宽松布尔解析（enabled_only 之类的查询参数）。"""
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    return text in {"1", "true", "yes", "on"}


class GachaPanelMixin:
    """积分中心面板对收藏集抽卡管理接口的代理处理函数。"""

    # ------------------------------------------------------------------
    # 基础
    # ------------------------------------------------------------------
    async def _resolve_gacha_admin(self) -> tuple[Any | None, str, str]:
        return await self._resolve_suite_admin(GACHA_PLUGIN_NAME)

    def _gacha_guard(self, reason: str, message: str) -> Any | None:
        return self._suite_guard(reason, message)

    def _gacha_error(self, exc: Exception) -> Any:
        return self._suite_error(exc, "收藏集抽卡")

    async def _gacha_upload_file(self) -> tuple[Any, str, bytes] | None:
        """读取 multipart 上传的 ``file`` 字段；缺失时返回 ``None``。

        兼容两种请求形态：真实 Quart 请求的 ``await request.files()`` 与
        测试替身直接给出的字典属性。
        """
        request_obj = self._request()
        if request_obj is None:
            return None
        files_getter = getattr(request_obj, "files", None)
        if files_getter is None:
            return None
        if callable(files_getter):
            files = await files_getter()
        else:
            files = files_getter
        getter = getattr(files, "get", None)
        upload = getter("file") if callable(getter) else None
        if upload is None:
            return None
        filename = str(getattr(upload, "filename", "") or "")
        data = await upload.read()
        return upload, filename, data

    # ------------------------------------------------------------------
    # 状态 / 卡池
    # ------------------------------------------------------------------
    async def handle_gacha_status(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        links = await self._plugin.store.read_links()
        payload: dict[str, Any] = {
            "available": reason == "ok",
            "reason": reason,
            "message": message,
            "linked": bool(
                (links.get("links") or {}).get(GACHA_PLUGIN_NAME, False)
            ),
        }
        if reason == "ok":
            try:
                payload["counts"] = await admin.status()
            except ValueError as exc:
                return self._gacha_error(exc)
        return json_response(payload)

    async def handle_gacha_pools_get(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        try:
            pools = await admin.list_pools()
        except ValueError as exc:
            return self._gacha_error(exc)
        return json_response({"items": pools})

    async def handle_gacha_pools_post(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        body = await self._body()
        try:
            pool = await admin.create_pool(body)
        except ValueError as exc:
            return self._gacha_error(exc)
        return json_response({"pool": pool, "message": "卡池已创建"})

    async def handle_gacha_pool_post(self, pool_id) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        body = await self._body()
        try:
            pool = await admin.update_pool(pool_id, body)
        except ValueError as exc:
            return self._gacha_error(exc)
        return json_response({"pool": pool, "message": "卡池已保存"})

    async def handle_gacha_pool_delete(self, pool_id) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        try:
            result = await admin.delete_pool(pool_id)
        except ValueError as exc:
            return self._gacha_error(exc)
        return json_response({**result, "message": "卡池已删除"})

    # ------------------------------------------------------------------
    # 稀有度 / 藏品
    # ------------------------------------------------------------------
    async def handle_gacha_rarities_get(self, pool_id) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        try:
            rarities = await admin.list_rarities(pool_id)
        except ValueError as exc:
            return self._gacha_error(exc)
        return json_response({"items": rarities})

    async def handle_gacha_rarities_post(self, pool_id) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        body = await self._body()
        try:
            rarities = await admin.replace_rarities(pool_id, body.get("rarities"))
        except ValueError as exc:
            return self._gacha_error(exc)
        return json_response({"items": rarities, "message": "稀有度已保存"})

    async def handle_gacha_items_get(self, pool_id) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        try:
            data = await admin.list_items(
                pool_id,
                page=self._query_int("page", 1),
                page_size=self._query_int("page_size", 50, maximum=100),
                enabled_only=_as_bool(self._query_str("enabled_only", "")),
            )
        except ValueError as exc:
            return self._gacha_error(exc)
        return json_response(data)

    async def handle_gacha_items_post(self, pool_id) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        body = await self._body()
        try:
            item = await admin.create_item(pool_id, body)
        except ValueError as exc:
            return self._gacha_error(exc)
        return json_response({"item": item, "message": "藏品已创建"})

    async def handle_gacha_item_post(self, item_id) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        body = await self._body()
        try:
            item = await admin.update_item(item_id, body)
        except ValueError as exc:
            return self._gacha_error(exc)
        return json_response({"item": item, "message": "藏品已保存"})

    async def handle_gacha_item_delete(self, item_id) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        try:
            result = await admin.delete_item(item_id)
        except ValueError as exc:
            return self._gacha_error(exc)
        return json_response({**result, "message": "藏品已删除"})

    async def handle_gacha_item_image(self, item_id) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        try:
            path = await admin.image_file(item_id)
        except ValueError as exc:
            return self._gacha_error(exc)
        mime = _IMAGE_MIME.get(Path(path).suffix.lower(), "application/octet-stream")
        # 前端缩略图走 base64（带登录态的 <img> 拿不到插件 API 的绝对前缀）
        if self._query_str("as") == "base64":
            try:
                data = Path(path).read_bytes()
            except OSError:
                return error_response("藏品图片读取失败", status_code=500)
            return json_response(
                {"data_url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}
            )
        try:
            return file_response(str(path), content_type=mime)
        except TypeError:  # pragma: no cover - 旧版签名兼容
            return file_response(str(path), filename=path.name, content_type=mime)

    async def handle_gacha_upload(self, pool_id) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        upload = await self._gacha_upload_file()
        if upload is None:
            return error_response("缺少上传文件字段 file", status_code=400)
        _, filename, data = upload
        if not data:
            return error_response("上传文件为空", status_code=400)
        try:
            result = await admin.upload_pool_image(pool_id, filename, data)
        except ValueError as exc:
            return self._gacha_error(exc)
        return json_response({**result, "message": f"已上传 {filename}"})

    # ------------------------------------------------------------------
    # 目录导入
    # ------------------------------------------------------------------
    async def handle_gacha_packs_get(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        try:
            packs = await admin.list_packs()
        except ValueError as exc:
            return self._gacha_error(exc)
        return json_response({"items": packs})

    async def handle_gacha_import_post(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        body = await self._body()
        name = str(body.get("pack") or "").strip()
        if not name:
            return error_response("pack 不能为空", status_code=400)
        pool_key = str(body.get("pool_key") or "").strip() or None
        try:
            result = await admin.import_pack(name, pool_key=pool_key)
        except ValueError as exc:
            return self._gacha_error(exc)
        message = "导入完成，卡池默认关闭"
        cleaned = result.get("cleaned")
        if cleaned:
            freed = int(cleaned.get("bytes") or 0)
            if freed >= 1024 * 1024:
                size_text = f"{freed / 1024 / 1024:.1f} MB"
            else:
                size_text = f"{freed / 1024:.0f} KB"
            message += f"，已清理源文件释放 {size_text}"
        return json_response({**result, "message": message})

    async def handle_gacha_import_zip(self) -> Any:
        """接收 zip 压缩包，解压到抽卡插件的 packs/ 待导入目录。"""
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        upload = await self._gacha_upload_file()
        if upload is None:
            return error_response("缺少上传文件字段 file", status_code=400)
        _, filename, data = upload
        if not data:
            return error_response("上传文件为空", status_code=400)
        try:
            result = await admin.import_zip(filename, data)
        except ValueError as exc:
            return self._gacha_error(exc)
        added = result.get("added") or []
        if added:
            summary = "、".join(
                f"{item['name']}（{item['images']} 图）" for item in added[:5]
            )
            if len(added) > 5:
                summary += f" 等 {len(added)} 个包"
            message = f"已解压到待导入：{summary}，逐个「导入为卡池」即可"
        else:
            message = "压缩包里没有可导入的图片"
        return json_response({**result, "message": message})

    async def handle_gacha_compress_images(self) -> Any:
        """压缩库内全部藏品图片（数据迁移，缓解聊天记录发图慢）。"""
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        try:
            result = await admin.compress_all_images()
        except ValueError as exc:
            return self._gacha_error(exc)
        saved = int(result.get("saved_bytes") or 0)
        if saved >= 1024 * 1024:
            size_text = f"{saved / 1024 / 1024:.1f} MB"
        else:
            size_text = f"{saved / 1024:.0f} KB"
        message = (
            f"压缩完成：{result.get('compressed', 0)} 张，"
            f"跳过 {result.get('skipped', 0)} 张，释放 {size_text}"
        )
        return json_response({**result, "message": message})

    # ------------------------------------------------------------------
    # 按 QQ 管理
    # ------------------------------------------------------------------
    async def handle_gacha_users_get(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        try:
            users = await admin.search_users(self._query_str("q"))
        except ValueError as exc:
            return self._gacha_error(exc)
        return json_response({"items": users})

    async def handle_gacha_user_get(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        key = self._query_str("key")
        if not key:
            return error_response("缺少 key 参数", status_code=400)
        try:
            detail = await admin.user_detail(key)
        except ValueError as exc:
            return self._gacha_error(exc)
        return json_response(detail)

    async def handle_gacha_user_grant(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        body = await self._body()
        user_key = str(body.get("user_key") or "").strip()
        item_id = body.get("item_id")
        if not user_key or not item_id:
            return error_response("user_key 与 item_id 不能为空", status_code=400)
        try:
            result = await admin.grant(
                user_key, item_id, int(body.get("count") or 1)
            )
        except (ValueError, TypeError) as exc:
            return self._gacha_error(exc)
        return json_response({**result, "message": "已发放"})

    async def handle_gacha_user_revoke(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        body = await self._body()
        instance_id = body.get("instance_id")
        if not instance_id:
            return error_response("instance_id 不能为空", status_code=400)
        try:
            result = await admin.revoke(instance_id)
        except (ValueError, TypeError) as exc:
            return self._gacha_error(exc)
        return json_response({**result, "message": "已回收"})

    async def handle_gacha_user_block(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        body = await self._body()
        user_key = str(body.get("user_key") or "").strip()
        if not user_key:
            return error_response("user_key 不能为空", status_code=400)
        blocked = body.get("blocked")
        if not isinstance(blocked, bool):
            return error_response("blocked 必须是布尔值", status_code=400)
        reason_text = str(body.get("reason") or "").strip()
        try:
            result = await admin.set_block(user_key, blocked, reason_text)
        except ValueError as exc:
            return self._gacha_error(exc)
        verb = "已禁止抽卡" if blocked else "已解除禁抽"
        return json_response({**result, "message": verb})

    async def handle_gacha_user_clear(self) -> Any:
        authed = self._require_auth()
        if authed is not None:
            return authed
        admin, reason, message = await self._resolve_gacha_admin()
        failure = self._gacha_guard(reason, message)
        if failure is not None:
            return failure
        body = await self._body()
        user_key = str(body.get("user_key") or "").strip()
        if not user_key:
            return error_response("user_key 不能为空", status_code=400)
        try:
            result = await admin.clear_user(user_key)
        except ValueError as exc:
            return self._gacha_error(exc)
        removed = result.get("removed", 0)
        return json_response(
            {**result, "message": f"已清空 {removed} 件藏品"}
        )

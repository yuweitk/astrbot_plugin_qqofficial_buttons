# 二次开发：基于 yun474/astrbot_plugin_qqofficial_buttons (MIT) 修改。
# 本文件为新增文件：把“菜单广播”能力引入按钮插件，替代 qqdash 里的广播实现。
"""菜单广播：把某份已配置好的菜单，推送给已知用户/群，或指定 openid 测试。"""

from __future__ import annotations

import asyncio
import copy
import random
from typing import Any

from .bots import qq_platforms
from .media import TemporaryImages, has_local_images
from .models import PERMISSION_TRIGGER

# 单次广播并发数，避免被 QQ 限频
SEND_CONCURRENCY = 3


def _split_umo(umo: str) -> tuple[str, str, str] | None:
    """拆分 umo：platform_id:MessageType:session_id"""
    parts = str(umo or "").split(":", 2)
    if len(parts) != 3:
        return None
    return parts[0], parts[1], parts[2]


def _is_group(message_type: str) -> bool:
    return message_type in ("GroupMessage", "group")


def _is_private(message_type: str) -> bool:
    return message_type in ("FriendMessage", "private")


async def collect_targets(context: Any) -> tuple[list[str], list[str], dict[str, Any]]:
    """收集已知可发送会话。

    返回 (私聊 umo 列表, 群 umo 列表, {platform_id: platform})。
    只保留当前已加载的 QQ 官方平台，避免把其他平台会话算进来。
    """
    platforms: dict[str, Any] = {}
    for platform in qq_platforms(context):
        try:
            platforms[str(platform.meta().id)] = platform
        except Exception:
            continue

    umos: set[str] = set()
    db = context.get_db()
    try:
        conversations = await db.get_conversations()
        for conversation in conversations:
            umo = str(
                getattr(conversation, "user_id", "")
                or getattr(conversation, "umo", "")
                or ""
            )
            if umo:
                umos.add(umo)
    except Exception:
        pass
    try:
        rows = await db.get_umo_senders(limit=5000)
        for row in rows:
            sender = row[0] if isinstance(row, tuple) else row
            umo = str(getattr(sender, "umo", "") or "")
            if umo:
                umos.add(umo)
    except Exception:
        pass

    users: set[str] = set()
    groups: set[str] = set()
    for umo in umos:
        parsed = _split_umo(umo)
        if not parsed:
            continue
        platform_id, message_type, _ = parsed
        if platform_id not in platforms:
            continue
        if _is_private(message_type):
            users.add(umo)
        elif _is_group(message_type):
            groups.add(umo)
    return sorted(users), sorted(groups), platforms


def broadcastable_preset(preset: dict[str, Any]) -> dict[str, Any]:
    """去掉广播场景下不合适的按钮。

    “仅触发者可点击”的按钮依赖 {{at}} 对应的那个人，广播没有触发者，
    build_keyboard 会直接抛错，所以这里过滤掉。
    """
    preset = copy.deepcopy(preset)
    rows = []
    for row in preset.get("rows") or []:
        kept = [
            button
            for button in row
            if (button.get("permission") or {}).get("type") != PERMISSION_TRIGGER
        ]
        if kept:
            rows.append(kept)
    preset["rows"] = rows
    return preset


def _content_for_broadcast(sender: Any, preset: dict[str, Any]) -> str:
    """广播用的正文：{{at}} 没有具体对象，替换成空串。"""
    content = sender.markdown_content(preset)
    return content.replace("{{at}}", "")


async def _send_one(
    platform: Any,
    api: Any,
    umo: str,
    preset: dict[str, Any],
    sender: Any,
) -> tuple[bool, str]:
    parsed = _split_umo(umo)
    if not parsed:
        return False, "会话格式无效"
    _, message_type, session_id = parsed
    try:
        keyboard = sender.build_keyboard(preset, trigger_user="")
        content = _content_for_broadcast(sender, preset)
    except Exception as exc:
        return False, f"构造消息失败：{exc}"

    payload: dict[str, Any] = {
        "markdown": {"content": content},
        "msg_type": 2,
        "msg_seq": random.randint(1, 9999),
    }
    if keyboard.get("content", {}).get("rows"):
        payload["keyboard"] = keyboard

    try:
        if _is_group(message_type):
            await api.post_group_message(group_openid=session_id, **payload)
        elif _is_private(message_type):
            await api.post_c2c_message(openid=session_id, **payload)
        else:
            return False, "不支持的会话类型"
        return True, ""
    except Exception as exc:
        return False, str(exc)[:120]


async def send_to(
    context: Any,
    preset: dict[str, Any],
    sender: Any,
    umos: list[str],
    *,
    platforms: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """向给定 umo 列表发送菜单，返回统计结果。

    本机图片（local://）按平台上传一次临时素材，同平台的所有目标共用，
    发送结束后统一删除，避免重复占用素材库额度。
    """
    if platforms is None:
        _, _, platforms = await collect_targets(context)
    preset = broadcastable_preset(preset)

    def _api_of(platform: Any) -> Any:
        client = (
            platform.get_client()
            if hasattr(platform, "get_client")
            else getattr(platform, "client", None)
        )
        return getattr(client, "api", None)

    # 按平台分组，素材是跟 appid 绑定的，不能跨平台复用
    grouped: dict[str, list[str]] = {}
    for umo in umos:
        parsed = _split_umo(umo)
        if not parsed:
            continue
        grouped.setdefault(parsed[0], []).append(umo)

    sent = 0
    failed = 0
    errors: list[str] = []
    sem = asyncio.Semaphore(SEND_CONCURRENCY)

    for platform_id, group in grouped.items():
        platform = platforms.get(platform_id)
        if platform is None:
            failed += len(group)
            if len(errors) < 10:
                errors.append("平台未加载")
            continue
        api = _api_of(platform)
        if api is None:
            failed += len(group)
            if len(errors) < 10:
                errors.append("无法获取发送接口")
            continue

        # 本机图片先上传成临时素材（每平台一次）
        prepared = preset
        temporary = None
        try:
            needs_upload = (
                getattr(sender, "local_images", None) is not None
                and getattr(sender, "message_mode", "auto") != "content"
                and has_local_images(preset)
            )
            if needs_upload:
                temporary = TemporaryImages(
                    api._http, sender.local_images, sender.log
                )
                prepared = await temporary.apply(preset)
        except Exception as exc:
            failed += len(group)
            if len(errors) < 10:
                errors.append(f"本机图片上传失败：{exc}")
            continue

        async def worker(umo: str) -> None:
            nonlocal sent, failed
            async with sem:
                ok, msg = await _send_one(platform, api, umo, prepared, sender)
                if ok:
                    sent += 1
                else:
                    failed += 1
                    if len(errors) < 10:
                        errors.append(msg)

        try:
            await asyncio.gather(*(worker(u) for u in group))
        finally:
            if temporary is not None:
                await temporary.cleanup()

    return {
        "ok": True,
        "total": sent + failed,
        "sent": sent,
        "failed": failed,
        "errors": errors,
    }

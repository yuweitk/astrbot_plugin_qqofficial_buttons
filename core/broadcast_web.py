# 二次开发：基于 yun474/astrbot_plugin_qqofficial_buttons (MIT) 修改。
# 本文件为新增文件：提供菜单广播的 WebUI 接口。
"""广播接口：统计目标人数、按 openid 测试发送、全量群发。"""

from __future__ import annotations

import re
from typing import Any

from astrbot.api.web import error_response, json_response, request

from . import broadcast
from .bots import qq_platforms

MAX_TEST_IDS = 20
# QQ 官方 openid 是大写十六进制串，但不同版本长度不一，这里只做宽松校验
OPENID_PATTERN = re.compile(r"^[A-Za-z0-9_\-]{6,128}$")


class BroadcastWebApi:
    """按钮工作台「菜单广播」页面的后台接口。"""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin

    def routes(self) -> list[tuple[str, Any, list[str], str]]:
        return [
            ("broadcast/targets", self.targets, ["GET"], "统计可广播的用户与群"),
            ("broadcast/send", self.send, ["POST"], "测试发送或全量群发菜单"),
        ]

    async def targets(self):
        """返回已知私聊用户与群的数量，以及可测试发送的提示。"""
        try:
            users, groups, platforms = await broadcast.collect_targets(self.plugin.context)
        except Exception as exc:
            return error_response(f"读取广播目标失败：{exc}")
        return json_response(
            {
                "users": len(users),
                "groups": len(groups),
                "total": len(users) + len(groups),
                "platforms": len(platforms),
                "samples": {
                    "users": [
                        self._mask(umo) for umo in users[:5]
                    ],
                    "groups": [
                        self._mask(umo) for umo in groups[:5]
                    ],
                },
            }
        )

    @staticmethod
    def _mask(umo: str) -> str:
        parts = str(umo or "").split(":", 2)
        sid = parts[2] if len(parts) == 3 else str(umo)
        return f"{sid[:4]}****{sid[-4:]}" if len(sid) > 8 else "****"

    async def send(self):
        # AstrBot 的 request 代理不接受 silent 参数，用 default 兜底
        body = await request.json(default={}) or {}
        if not isinstance(body, dict):
            return error_response("请求格式不正确")

        preset_id = str(body.get("preset_id") or "").strip()
        if not preset_id:
            return error_response("请先选择要广播的菜单")

        preset = self.plugin.storage.get(preset_id)
        if preset is None:
            return error_response("菜单不存在，可能已被删除")
        if not preset.get("enabled"):
            return error_response("该菜单当前是停用状态，请先在编辑页启用")

        # 广播页允许临时改正文，改完直接发，不回写菜单。
        override = body.get("content_override")
        if isinstance(override, str) and override.strip():
            preset = dict(preset)
            preset["content"] = override

        mode = str(body.get("mode") or "test").strip()

        if mode == "test":
            raw = body.get("openids") or []
            if isinstance(raw, str):
                raw = re.split(r"[\s,，;；]+", raw)
            ids = [str(item).strip() for item in raw if str(item).strip()]
            ids = list(dict.fromkeys(ids))[:MAX_TEST_IDS]
            if not ids:
                return error_response("请至少填写一个用户或群的 openid")
            bad = [item for item in ids if not OPENID_PATTERN.match(item)]
            if bad:
                return error_response(f"这些 openid 格式不正确：{', '.join(bad[:3])}")

            # 测试发送：直接按 openid 构造 umo，需要判断是群还是人
            umos = self._build_test_umos(ids, str(body.get("kind") or "auto"))
            if not umos:
                return error_response("没有可发送的目标")
        else:
            if body.get("confirm") is not True:
                return error_response("全量群发需要二次确认")
            users, groups, _ = await broadcast.collect_targets(self.plugin.context)
            umos = []
            if body.get("include_users", True):
                umos.extend(users)
            if body.get("include_groups", True):
                umos.extend(groups)
            if not umos:
                return error_response("没有已记录的会话，无法群发")

        try:
            result = await broadcast.send_to(
                self.plugin.context, preset, self.plugin.sender, umos
            )
        except Exception as exc:
            return error_response(f"发送失败：{exc}")

        return json_response(result)

    def _build_test_umos(self, ids: list[str], kind: str) -> list[str]:
        """把裸 openid 拼成 umo。

        QQ 官方平台的 umo 形如 platform_id:MessageType:session_id。
        测试发送时用户只填 openid，这里默认按群聊处理；
        kind 传 private 则按私聊处理。
        """
        platforms = {}
        for platform in qq_platforms(self.plugin.context):
            try:
                platforms[str(platform.meta().id)] = platform
            except Exception:
                continue
        if not platforms:
            return []
        platform_id = next(iter(platforms))

        if kind == "private":
            message_type = "FriendMessage"
        elif kind == "group":
            message_type = "GroupMessage"
        else:
            # 自动：以 6 位以上纯大写十六进制无法区分，默认群聊（绝大多数场景）
            message_type = "GroupMessage"
        return [f"{platform_id}:{message_type}:{item}" for item in ids]

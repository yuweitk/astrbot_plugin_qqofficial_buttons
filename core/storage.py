# 二次开发：基于 yun474/astrbot_plugin_qqofficial_buttons (MIT) 修改。
# 本文件改动点：新增群级事件菜单开关（group_switches / set_group_switch /
# pick_menu 的 group_switches 参数 / 「进退群提示」指令）。
from __future__ import annotations

import asyncio
import json
import os
import secrets
import tempfile
from pathlib import Path
from typing import Any

from .models import (
    ButtonValidationError,
    clone_preset,
    default_preset,
    find_event_conflict,
    normalize_preset,
)


def write_json_atomic(path: Path, data: Any) -> None:
    """先写临时文件再替换，写到一半中断也不会留下损坏的文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


class ButtonStorage:
    """Small atomic JSON store used by chat commands and the plugin page."""

    def __init__(
        self,
        path: str | Path,
        *,
        max_rows: int = 5,
        max_per_row: int = 5,
        allow_http_links: bool = False,
        allow_functions: bool = True,
    ) -> None:
        self.path = Path(path)
        self.max_rows = max_rows
        self.max_per_row = max_per_row
        self.allow_http_links = allow_http_links
        self.allow_functions = allow_functions
        self._lock = asyncio.Lock()
        self._data = self._load()

    def _empty_data(self) -> dict[str, Any]:
        return {
            "version": 1,
            "signing_secret": secrets.token_urlsafe(32),
            "presets": [self._starter_preset()],
            # 群主/管理员在群里自助开关进退群提示：{群openid: True/False}
            "group_switches": {},
        }

    def _starter_preset(self) -> dict[str, Any]:
        preset = default_preset()
        if not self.allow_functions:
            hello = preset["rows"][1][0]
            hello["action"] = {"type": "input", "value": "你好，云云"}
        preset["rows"] = [
            row[: self.max_per_row] for row in preset["rows"][: self.max_rows]
        ]
        return self.validate(preset)

    def _load(self) -> dict[str, Any]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            data = self._empty_data()
            self._write(data)
            return data
        # Never replace unreadable/invalid user data with a fresh starter menu.
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("presets"), list):
                raise ValueError("数据结构无效")
            secret = raw.get("signing_secret")
            if not isinstance(secret, str) or not secret:
                raise ValueError("签名密钥缺失")
            # Runtime policy changes must not erase existing menus.
            presets = [
                normalize_preset(item, allow_http_links=True) for item in raw["presets"]
            ]
            self._check_unique(presets)
        except (OSError, ValueError) as exc:
            raise ButtonValidationError(
                f"无法加载菜单数据 {self.path}，原文件已保留：{exc}"
            ) from exc
        switches = raw.get("group_switches")
        if not isinstance(switches, dict):
            switches = {}
        # 只保留布尔值，避免脏数据
        switches = {
            str(k): bool(v) for k, v in switches.items() if isinstance(v, bool)
        }
        return {
            "version": 1,
            "signing_secret": secret,
            "presets": presets,
            "group_switches": switches,
        }

    @staticmethod
    def _check_unique(presets: list[dict[str, Any]]) -> None:
        ids = [item["id"] for item in presets]
        triggers = [trigger for item in presets for trigger in item["triggers"]]
        if len(ids) != len(set(ids)) or len(triggers) != len(set(triggers)):
            raise ButtonValidationError("菜单数据包含重复 ID 或自定义指令")

    def _commit(self, presets: list[dict[str, Any]]) -> None:
        data = self._data | {"presets": presets}
        self._write(data)
        self._data = data

    # ── 群级开关 ──
    # 存储形态两种，读的时候都要兼容：
    #   旧：{群: True/False}                        —— 该群所有事件统一开关
    #   新：{群: {"member_join": True, "member_leave": False}} —— 按事件类型分别开关
    GROUP_EVENT_TYPES = ("member_join", "member_leave", "bot_join", "friend_add")
    # 「进退群提示」总开关只管这两类；bot_join / friend_add 不受它影响
    WELCOME_EVENT_TYPES = ("member_join", "member_leave")

    @property
    def group_switches(self) -> dict[str, Any]:
        return dict(self._data.get("group_switches") or {})

    def group_enabled(self, group: str, event_type: str | None = None) -> bool:
        """该群（或该群的某类事件）是否开启；未设置过视为开启。

        总开关（event_type=None）只反映「进退群」两项：
        bot_join / friend_add 不归它管，所以不算进去。
        """
        setting = self.group_switches.get(str(group), True)
        if isinstance(setting, bool):
            # 旧格式：bool 只代表进退群，bot_join / friend_add 始终放行
            if event_type in (None, *self.WELCOME_EVENT_TYPES):
                return setting
            return True
        if isinstance(setting, dict):
            if event_type is None:
                return any(
                    bool(setting.get(name, True))
                    for name in self.WELCOME_EVENT_TYPES
                )
            if event_type not in self.WELCOME_EVENT_TYPES:
                # 邀请入群、加好友不受进退群总开关影响
                return True
            return bool(setting.get(str(event_type), True))
        return True

    async def set_group_switch(
        self,
        group: str,
        enabled: bool,
        event_type: str | None = None,
    ) -> None:
        """设置群开关。

        event_type 为 None 时是总开关，四种事件同时设置；
        否则只改该事件类型的开关，其余保持不变。
        """
        async with self._lock:
            switches = dict(self._data.get("group_switches") or {})
            current = switches.get(str(group), True)

            if event_type is None:
                # 总开关：只改进退群两类，邀请入群/加好友保持原样
                if isinstance(current, dict):
                    detail = dict(current)
                else:
                    detail = {name: True for name in self.GROUP_EVENT_TYPES}
                    for name in self.WELCOME_EVENT_TYPES:
                        detail[name] = bool(current)
                for name in self.WELCOME_EVENT_TYPES:
                    detail[name] = bool(enabled)
                switches[str(group)] = detail
            else:
                if isinstance(current, dict):
                    detail = dict(current)
                else:
                    # 旧格式是 bool：进退群沿用旧值，其余默认开启
                    detail = {name: True for name in self.GROUP_EVENT_TYPES}
                    for name in self.WELCOME_EVENT_TYPES:
                        detail[name] = bool(current)
                detail[str(event_type)] = bool(enabled)
                switches[str(group)] = detail

            data = self._data | {"group_switches": switches}
            self._write(data)
            self._data = data

    def group_switch_detail(self, group: str) -> dict[str, bool]:
        """把某群开关展开成 {事件类型: 是否开启}，供指令展示。"""
        setting = self.group_switches.get(str(group), True)
        if isinstance(setting, bool):
            return {name: setting for name in self.GROUP_EVENT_TYPES}
        if isinstance(setting, dict):
            return {
                name: bool(setting.get(name, True))
                for name in self.GROUP_EVENT_TYPES
            }
        return {name: True for name in self.GROUP_EVENT_TYPES}

    def _write(self, data: dict[str, Any]) -> None:
        write_json_atomic(self.path, data)

    def validate(self, preset: Any) -> dict[str, Any]:
        return normalize_preset(
            preset,
            max_rows=self.max_rows,
            max_per_row=self.max_per_row,
            allow_http_links=self.allow_http_links,
            allow_functions=self.allow_functions,
        )

    @property
    def signing_secret(self) -> str:
        return self._data["signing_secret"]

    def list(self, *, exposed_only: bool = False) -> list[dict[str, Any]]:
        presets = self._data["presets"]
        if exposed_only:
            presets = [p for p in presets if p["enabled"] and p["expose_to_llm"]]
        return json.loads(json.dumps(presets, ensure_ascii=False))

    def get(self, preset_id: str) -> dict[str, Any] | None:
        for preset in self._data["presets"]:
            if preset["id"] == preset_id:
                return json.loads(json.dumps(preset, ensure_ascii=False))
        return None

    async def save(self, raw: Any) -> dict[str, Any]:
        preset = self.validate(raw)
        async with self._lock:
            used = {
                trigger
                for current in self._data["presets"]
                if current["id"] != preset["id"]
                for trigger in current.get("triggers", [])
            }
            overlap = used.intersection(preset["triggers"])
            if overlap:
                raise ButtonValidationError(
                    f"自定义指令已被其他菜单使用：{sorted(overlap)[0]}"
                )
            presets = list(self._data["presets"])
            for index, current in enumerate(presets):
                if current["id"] == preset["id"]:
                    presets[index] = preset
                    break
            else:
                presets.append(preset)
            conflict = find_event_conflict(presets)
            if conflict:
                raise ButtonValidationError(conflict)
            self._commit(presets)
        return self.get(preset["id"]) or preset

    async def delete(self, preset_id: str) -> bool:
        async with self._lock:
            before = len(self._data["presets"])
            presets = [p for p in self._data["presets"] if p["id"] != preset_id]
            changed = len(presets) != before
            if changed:
                self._commit(presets)
            return changed

    async def duplicate(self, preset_id: str) -> dict[str, Any] | None:
        source = self.get(preset_id)
        if source is None:
            return None
        return await self.save(clone_preset(source))

    async def replace_all(self, raw_presets: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_presets, list):
            raise ValueError("导入数据必须是菜单列表")
        presets = [self.validate(item) for item in raw_presets]
        ids = [item["id"] for item in presets]
        if len(ids) != len(set(ids)):
            raise ValueError("导入数据包含重复的菜单 ID")
        triggers = [trigger for item in presets for trigger in item["triggers"]]
        if len(triggers) != len(set(triggers)):
            raise ValueError("导入数据包含重复的自定义指令")
        conflict = find_event_conflict(presets)
        if conflict:
            raise ValueError(conflict)
        async with self._lock:
            self._commit(presets)
        return self.list()

// 二次开发：基于 yun474/astrbot_plugin_qqofficial_buttons (MIT) 修改。
// 本文件为新增文件：菜单广播页面。复用工作台的菜单数据与 preview.js 渲染。

import { renderMarkdown } from "./preview.js";

const $ = (id) => document.getElementById(id);

export function createBroadcastView({ bridge, toast, confirm }) {
  const state = {
    presets: [],
    selected: null,   // 当前选中的菜单（原始副本）
    loaded: false,
    targets: { users: 0, groups: 0, total: 0 },
  };

  function esc(text) {
    return String(text ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function renderList() {
    const box = $("bc-preset-list");
    if (!box) return;
    const keyword = ($("bc-preset-search")?.value || "").trim().toLowerCase();
    const items = state.presets.filter((p) => {
      if (!keyword) return true;
      return (
        String(p.name || "").toLowerCase().includes(keyword) ||
        String(p.id || "").toLowerCase().includes(keyword)
      );
    });
    if (!items.length) {
      box.innerHTML = '<p class="empty">没有匹配的菜单</p>';
      return;
    }
    box.innerHTML = items
      .map(
        (p) => `
      <button type="button" class="preset-item${state.selected?.id === p.id ? " active" : ""}" data-id="${esc(p.id)}">
        <strong>${esc(p.name || "未命名")}</strong>
        <small>${esc(p.id)}${p.enabled === false ? " · 已停用" : ""}</small>
      </button>`
      )
      .join("");
    for (const btn of box.querySelectorAll(".preset-item")) {
      btn.addEventListener("click", () => selectPreset(btn.dataset.id));
    }
  }

  function selectPreset(id) {
    const preset = state.presets.find((p) => p.id === id);
    if (!preset) return;
    state.selected = JSON.parse(JSON.stringify(preset));
    $("bc-title").textContent = preset.name || "未命名菜单";
    $("bc-subtitle").textContent = preset.enabled === false
      ? "⚠️ 这份菜单当前是停用状态，发送前请先在工作台启用"
      : `菜单 ID：${preset.id}`;
    $("bc-content").value = preset.content || "";
    renderList();
    updatePreview();
  }

  function updatePreview() {
    const box = $("bc-preview");
    if (!box || !state.selected) return;
    const content = $("bc-content").value;
    $("bc-count").textContent = `${content.length} 字`;
    // 用工作台同一套渲染，支持 {{at}}、蓝字指令、子频道标签
    renderMarkdown(box, { ...state.selected, content });

    // 按钮预览
    const bar = $("bc-preview-buttons");
    if (!bar) return;
    const rows = state.selected.rows || [];
    if (!rows.length) {
      bar.innerHTML = "";
      return;
    }
    bar.innerHTML = rows
      .map(
        (row) =>
          `<div class="bc-btn-row">${row
            .map(
              (b) =>
                `<span class="bc-btn-chip style-${b.style}">${esc(b.label || "未命名")}</span>`
            )
            .join("")}</div>`
      )
      .join("");
  }

  async function loadTargets() {
    const label = $("bc-targets");
    try {
      const result = await bridge.apiGet("broadcast/targets");
      if (!result || result.success === false) {
        throw new Error(result?.message || "读取失败");
      }
      const data = result.data || result;
      state.targets = data;
      if (label) {
        label.textContent = `可发送：${data.users || 0} 个私聊用户 / ${data.groups || 0} 个群（仅统计机器人实际记录过的会话）`;
      }
    } catch (err) {
      if (label) label.textContent = `读取广播目标失败：${err.message || err}`;
    }
  }

  async function loadPresets() {
    try {
      const result = await bridge.apiGet("state");
      if (!result || result.success === false) {
        throw new Error(result?.message || "读取菜单失败");
      }
      const data = result.data || result;
      state.presets = data.presets || [];
      renderList();
    } catch (err) {
      toast?.(`读取菜单失败：${err.message || err}`);
    }
  }

  async function testSend() {
    const out = $("bc-test-result");
    if (!state.selected) {
      out.textContent = "请先选择菜单";
      return;
    }
    const raw = $("bc-test-ids").value.trim();
    if (!raw) {
      out.textContent = "请填写至少一个 openid";
      return;
    }
    const ids = raw.split(/[\s,，;；]+/).filter(Boolean);
    out.textContent = "发送中…";
    try {
      const result = await bridge.apiPost("broadcast/send", {
        preset_id: state.selected.id,
        content_override: $("bc-content").value,
        mode: "test",
        kind: $("bc-test-kind").value,
        openids: ids,
      });
      if (result?.success === false) throw new Error(result.message || "发送失败");
      const data = result.data || result;
      out.textContent = `完成：成功 ${data.sent || 0} / ${data.total || 0}，失败 ${data.failed || 0}` +
        (data.errors?.length ? `（${data.errors[0]}）` : "");
    } catch (err) {
      out.textContent = `失败：${err.message || err}`;
    }
  }

  async function sendAll() {
    const out = $("bc-send-result");
    if (!state.selected) {
      out.textContent = "请先选择菜单";
      return;
    }
    const includeUsers = $("bc-inc-users").value === "1";
    const includeGroups = $("bc-inc-groups").value === "1";
    if (!includeUsers && !includeGroups) {
      out.textContent = "至少要勾选一类目标";
      return;
    }
    if (state.targets.total && !(await confirm(`确认把「${state.selected.name}」发送给所有已记录的会话？`))) {
      return;
    }
    out.textContent = "群发中，请稍候…";
    try {
      const result = await bridge.apiPost("broadcast/send", {
        preset_id: state.selected.id,
        content_override: $("bc-content").value,
        mode: "all",
        include_users: includeUsers,
        include_groups: includeGroups,
        confirm: true,
      });
      if (result?.success === false) throw new Error(result.message || "群发失败");
      const data = result.data || result;
      out.textContent = `完成：成功 ${data.sent || 0} / ${data.total || 0}，失败 ${data.failed || 0}` +
        (data.errors?.length ? `（${data.errors[0]}）` : "");
    } catch (err) {
      out.textContent = `失败：${err.message || err}`;
    }
  }

  function bind() {
    $("bc-content")?.addEventListener("input", updatePreview);
    $("bc-preset-search")?.addEventListener("input", renderList);
    $("bc-reset")?.addEventListener("click", () => {
      if (!state.selected) return;
      $("bc-content").value = state.selected.content || "";
      updatePreview();
    });
    $("bc-test-send")?.addEventListener("click", testSend);
    $("bc-send-all")?.addEventListener("click", sendAll);
  }

  bind();

  return {
    async show() {
      if (!state.loaded) {
        state.loaded = true;
        await Promise.all([loadPresets(), loadTargets()]);
      } else {
        await loadTargets();
      }
    },
    // 工作台保存菜单后，这里的数据要跟着新
    async refresh() {
      await loadPresets();
    },
  };
}

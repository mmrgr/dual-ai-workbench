import {
  ACTIVE_STATUSES,
  CHATGPT_MODELS,
  CODEX_EFFORTS,
  CODEX_MODELS,
  COLLAB_LABELS,
  GEMINI_EFFORTS,
  GEMINI_MODELS,
  ICONS,
  PROVIDER_LABELS,
  STATUS_META,
  TABS,
  WORKFLOW_MODES,
} from "./constants.js";
import { esc, renderDiff, renderMarkdown } from "./markdown.js";
import { state } from "./state.js";

export function statusBadge(status) {
  const meta = STATUS_META[status] || { label: status || "未知", tone: "muted" };
  return `<span class="badge badge-${meta.tone}${meta.pulse ? " is-pulse" : ""}"><span class="dot"></span>${esc(meta.label)}</span>`;
}

export function providerLabel(provider) {
  return PROVIDER_LABELS[provider] || provider || "任务";
}

export function windowModeLabel(mode) {
  if (mode === "minimized") return "后台最小化";
  if (mode === "headless") return "完全无头";
  return "可见窗口";
}

function modelPickerHtml(id, nameAttr, presets, currentValue, defaultLabel) {
  const val = String(currentValue || "");
  const isCustom = Boolean(val) && !presets.includes(val);
  const selectVal = !val ? "" : isCustom ? "__custom__" : val;
  return `
    <div class="picker-stack">
      <select ${id ? `id="${id}-sel"` : ""} data-picker-sel="${esc(nameAttr || id)}">
        <option value="" ${selectVal === "" ? "selected" : ""}>${esc(defaultLabel)}</option>
        ${presets.map((m) => `<option value="${esc(m)}" ${selectVal === m ? "selected" : ""}>${esc(m)}</option>`).join("")}
        <option value="__custom__" ${selectVal === "__custom__" ? "selected" : ""}>自定义…</option>
      </select>
      <input
        ${id ? `id="${id}"` : ""}
        ${nameAttr ? `name="${esc(nameAttr)}"` : ""}
        data-picker-input="${esc(nameAttr || id)}"
        class="${isCustom ? "" : "is-hidden"}"
        value="${esc(val)}"
        placeholder="输入网页/CLI 完整模型名"
      />
    </div>
  `;
}

export function deriveProviderStates(snap) {
  const edge = snap?.edge || { edge_running: false, cdp_port: 9335, browser: "edge", window_mode: "minimized", providers: {} };
  const gem = edge.providers?.gemini || { needs_login: true };
  const gpt = edge.providers?.chatgpt || { needs_login: true };
  const codex = snap?.codex || { available: false };
  const prefs = snap?.preferences || {};
  const enabled = prefs.enabled_providers || { gemini: true, chatgpt: true, codex: true };

  const gemState = !enabled.gemini ? "disabled" : edge.cdp_conflict ? "blocked" : !edge.edge_running ? "stopped" : gem.needs_login ? "needs_login" : "signed_in";
  const gptState = !enabled.chatgpt ? "disabled" : edge.cdp_conflict ? "blocked" : !edge.edge_running ? "stopped" : gpt.needs_login ? "needs_login" : "signed_in";
  const cdxState = !enabled.codex ? "disabled" : codex.available ? "ready" : "unavailable";

  return { edge, gem, gpt, codex, prefs, enabled, gemState, gptState, cdxState };
}

export function filteredTasks(tasks) {
  if (state.taskFilter === "all") return tasks;
  if (state.taskFilter === "active") return tasks.filter((t) => ACTIVE_STATUSES.has(t.status));
  if (state.taskFilter === "collab") return tasks.filter((t) => ["compare", "collaborate"].includes(t.provider));
  if (state.taskFilter === "research") return tasks.filter((t) => String(t.provider).endsWith("_research"));
  if (state.taskFilter === "codex") return tasks.filter((t) => t.provider === "codex");
  return tasks.filter((t) => !["compare", "collaborate", "gemini_research", "chatgpt_research", "codex"].includes(t.provider));
}

function renderTopChrome(ctx) {
  const { edge, prefs, gemState, gptState, cdxState } = ctx;
  const tasks = state.snapshot?.tasks || [];
  const activeCount = tasks.filter((t) => ACTIVE_STATUSES.has(t.status)).length;
  const needsAttention = edge.cdp_conflict || gemState === "needs_login" || gptState === "needs_login" || cdxState === "unavailable";

  const gemModelTag = state.overrideGeminiModel.trim() || prefs.gemini_model || "默认";
  const gptModelTag = state.overrideChatGPTModel.trim() || prefs.chatgpt_model || "默认";
  const cdxModelTag = state.overrideCodexModel.trim() || prefs.codex_model || "CLI默认";

  const pills = [
    { id: "gemini", name: "Gemini", status: gemState, tag: gemModelTag },
    { id: "chatgpt", name: "ChatGPT", status: gptState, tag: gptModelTag },
    { id: "codex", name: "Codex", status: cdxState, tag: `${cdxModelTag}·${state.overrideCodexEffort || prefs.codex_effort || "medium"}` },
  ];

  return `
    <header class="top-chrome">
      <div class="brand-row">
        <div class="brand-title">
          <span class="brand-logo">${ICONS.logo}</span>
          <div class="brand-text">
            <div class="brand-heading">
              <strong>Dual AI Workbench</strong>
              <span class="ver-pill">v0.3</span>
            </div>
            <div class="brand-meta">
              ${esc((prefs.browser || edge.browser || "edge").toUpperCase())} :${esc(edge.cdp_port || 9335)}
              · ${esc(windowModeLabel(prefs.window_mode || edge.window_mode || "minimized"))}
              · ${(prefs.execution_control || "guided") === "guided" ? "分步确认" : "流畅直跑"}
            </div>
          </div>
        </div>
        <div class="header-actions">
          <button type="button" class="btn btn-sm ${needsAttention ? "btn-warn-soft" : ""}" id="btn-header-doctor" title="检查浏览器、登录态与 Codex 环境">
            <span class="icon-sm">${ICONS.doctor}</span>
            <span>${state.busyAction === "doctor" ? "体检中…" : "体检"}</span>
          </button>
          <button type="button" class="btn btn-sm btn-icon" id="btn-header-refresh" title="刷新三端状态与任务列表" ${state.busyAction === "refresh" ? "disabled" : ""}>
            <span class="icon-sm ${state.busyAction === "refresh" ? "is-spin" : ""}">${ICONS.refresh}</span>
          </button>
        </div>
      </div>

      <div class="provider-strip" aria-label="三端实时状态">
        ${pills
          .map((p) => {
            const meta = STATUS_META[p.status] || { label: p.status, tone: "muted" };
            return `
              <button type="button" class="provider-pill tone-${meta.tone}" data-pill-provider="${p.id}" title="前往设置与登录管理">
                <div class="pill-top">
                  <span class="pill-left"><span class="dot"></span><span class="pill-name">${esc(p.name)}</span></span>
                  <span class="pill-status">${esc(meta.label)}</span>
                </div>
                <div class="pill-model">${esc(p.tag)}</div>
              </button>
            `;
          })
          .join("")}
      </div>

      <nav class="main-tabs" role="tablist" aria-label="工作台导航">
        ${TABS.map((tab) => {
          const isTasks = tab.id === "tasks";
          return `
            <button
              type="button"
              role="tab"
              aria-selected="${state.activeTab === tab.id}"
              class="main-tab ${state.activeTab === tab.id ? "active" : ""}"
              data-tab="${tab.id}"
            >
              <span>${esc(tab.label)}</span>
              ${isTasks && activeCount > 0 ? `<span class="tab-count">${activeCount}</span>` : ""}
            </button>
          `;
        }).join("")}
      </nav>
    </header>
  `;
}

function renderBanners(ctx) {
  const { edge, gemState, gptState } = ctx;
  const approvals = state.snapshot?.pending_approvals || [];
  const showOnboarding =
    state.activeTab === "run" &&
    !state.onboardingDismissed &&
    ["stopped", "needs_login"].includes(gemState) &&
    ["stopped", "needs_login"].includes(gptState) &&
    !edge.cdp_conflict;

  return `
    ${
      state.toast
        ? `<div class="banner banner-${esc(state.toastTone || "info")}" role="status">
            <span class="banner-text">${esc(state.toast)}</span>
            <button type="button" class="btn-close-icon" id="btn-dismiss-toast" aria-label="关闭提示">${ICONS.x}</button>
          </div>`
        : ""
    }

    ${
      edge.cdp_conflict
        ? `<div class="banner banner-err">
            <div class="banner-text">
              <strong>CDP 端口冲突 (:${esc(edge.cdp_port || 9335)})</strong>
              <div class="muted">${esc(edge.cdp_conflict_reason || "端口被其他浏览器进程或服务占用，网页自动化已阻止以保护你的常规浏览器。")}</div>
            </div>
          </div>`
        : ""
    }

    ${
      approvals.length
        ? `<section class="panel approval-inbox" aria-label="待你拍板">
            <div class="panel-head">
              <div class="panel-title-row">
                <span class="icon-sm tone-warn-text">${ICONS.shield}</span>
                <strong>待你拍板</strong>
                <span class="badge badge-warn">${approvals.length} 项高风险/写入操作</span>
              </div>
            </div>
            <div class="approval-list">
              ${approvals
                .map(
                  (a) => `
                <div class="approval-card">
                  <div class="approval-summary">${esc(a.summary)}</div>
                  <div class="row-gap">
                    <button type="button" class="btn btn-sm btn-primary" data-approval-id="${esc(a.approval_id)}" data-decision="approve" ${state.busyAction ? "disabled" : ""}>批准这次执行</button>
                    <button type="button" class="btn btn-sm" data-approval-id="${esc(a.approval_id)}" data-decision="reject" ${state.busyAction ? "disabled" : ""}>拒绝</button>
                  </div>
                </div>`
                )
                .join("")}
            </div>
          </section>`
        : ""
    }

    ${
      state.recentApproval
        ? `<div class="banner banner-ok">
            <div class="banner-text">
              <strong>已批准 (${esc(state.recentApproval.approval_id.slice(0, 8))})</strong>
              <span class="muted">现在可通知对话继续执行，或复制授权码。</span>
              <div class="row-gap mt-4">
                ${state.caps?.message ? `<button type="button" class="btn btn-xs btn-primary" id="btn-post-approval-notify">通知对话继续执行</button>` : ""}
                <button type="button" class="btn btn-xs" id="btn-post-approval-copy">复制 approval_id</button>
              </div>
            </div>
            <button type="button" class="btn-close-icon" id="btn-post-approval-dismiss" aria-label="关闭">${ICONS.x}</button>
          </div>`
        : ""
    }

    ${
      showOnboarding
        ? `<section class="panel onboarding-card">
            <div class="panel-head">
              <strong>首次使用引导 · 3 步开始静默双端协作</strong>
              <button type="button" class="btn-close-icon" id="btn-onboarding-dismiss" aria-label="不再提示">${ICONS.x}</button>
            </div>
            <ol class="onboarding-steps">
              <li>点击下方打开插件<strong>专用浏览器窗口</strong>，分别登录 Google Gemini 与 ChatGPT（与日常浏览器隔离）。</li>
              <li>登录完成后，在<strong>发起协作</strong>选择模式并提问，浏览器会自动退回后台静默运行、不再抢焦点。</li>
              <li>涉及文件上传或 Codex 改代码时，处于 <strong>分步确认</strong> 模式会先停下等你点批准。</li>
            </ol>
            <div class="row-gap">
              <button type="button" class="btn btn-sm btn-primary" id="btn-onboarding-login" ${state.busyAction ? "disabled" : ""}>打开双端登录窗</button>
              <button type="button" class="btn btn-sm" data-tab="settings">检查设置与模型</button>
            </div>
          </section>`
        : ""
    }
  `;
}

function renderActiveModelChips(ctx, activeModeObj) {
  const { prefs } = ctx;
  const need = new Set(activeModeObj.providers);
  if (need.has("research")) {
    need.add(state.researchProvider === "chatgpt" ? "chatgpt" : "gemini");
  }
  if (state.useGrounding && ["plan_critique", "debate", "research_verify"].includes(activeModeObj.id)) {
    need.add("codex");
  }
  const chips = [];
  if (need.has("gemini")) {
    const m = state.overrideGeminiModel.trim() || prefs.gemini_model || "网页当前";
    const t = state.overrideGeminiThinking || prefs.gemini_thinking_level || "自动";
    chips.push(`<span class="spec-chip"><strong>Gemini</strong> ${esc(m)} · 思考:${esc(t)}</span>`);
  }
  if (need.has("chatgpt")) {
    const m = state.overrideChatGPTModel.trim() || prefs.chatgpt_model || "网页当前";
    const t =
      state.overrideChatGPTThinking === "true" || (state.overrideChatGPTThinking === "" && prefs.chatgpt_thinking === true)
        ? "开启"
        : state.overrideChatGPTThinking === "false" || (state.overrideChatGPTThinking === "" && prefs.chatgpt_thinking === false)
        ? "关闭"
        : "自动";
    chips.push(`<span class="spec-chip"><strong>ChatGPT</strong> ${esc(m)} · Thinking:${esc(t)}</span>`);
  }
  if (need.has("codex")) {
    const m = state.overrideCodexModel.trim() || prefs.codex_model || "CLI默认";
    const e = state.overrideCodexEffort || prefs.codex_effort || "medium";
    chips.push(`<span class="spec-chip"><strong>Codex</strong> ${esc(m)} · ${esc(e)}</span>`);
  }
  return { chips, need };
}

function renderRunResultCard() {
  const r = state.runResult;
  if (!r) return "";

  const canMessage = Boolean(state.caps?.message);

  // Deep Research immediate feedback
  if (r.provider === "gemini_research" || r.provider === "chatgpt_research") {
    return `
      <section class="panel result-panel">
        <div class="panel-head">
          <div class="row-gap">
            <strong>${esc(providerLabel(r.provider))}</strong>
            ${statusBadge(r.status)}
          </div>
          <div class="row-gap">
            <button type="button" class="btn btn-xs btn-primary" data-goto-task="${esc(r.job_id)}">在任务中心跟进 / 确认</button>
            <button type="button" class="btn btn-xs" id="btn-close-result">收起</button>
          </div>
        </div>
        ${r.error ? `<div class="banner banner-err">${esc(r.error)}</div>` : ""}
        ${r.plan_text ? `<div class="muted">Gemini 研究计划预览：</div>${renderMarkdown(r.plan_text)}` : ""}
        ${r.clarification_questions ? `<div class="muted">ChatGPT 澄清问题：</div>${renderMarkdown(r.clarification_questions)}` : ""}
        ${r.report_markdown ? renderMarkdown(r.report_markdown) : `<div class="muted">任务已提交（ID: <code>${esc(r.job_id)}</code>），可在「任务与报告」随时刷新进度或回复。</div>`}
      </section>
    `;
  }

  // Codex CLI immediate feedback
  if (r.provider === "codex" || ("final_message" in r && !r.report_markdown && !r.gemini && !r.chatgpt)) {
    return `
      <section class="panel result-panel">
        <div class="panel-head">
          <div class="row-gap">
            <strong>Codex 执行结果</strong>
            ${statusBadge(r.status || (r.error ? "failed" : "complete"))}
          </div>
          <div class="row-gap">
            ${r.job_id ? `<button type="button" class="btn btn-xs btn-primary" data-goto-task="${esc(r.job_id)}">打开详情与 Diff</button>` : ""}
            ${r.final_message ? `<button type="button" class="btn btn-xs" id="btn-copy-result">复制输出</button>` : ""}
            ${canMessage && r.final_message ? `<button type="button" class="btn btn-xs" id="btn-send-result">发进对话</button>` : ""}
            <button type="button" class="btn btn-xs" id="btn-close-result">收起</button>
          </div>
        </div>
        ${r.error ? `<div class="banner banner-err">${esc(r.error)}</div>` : ""}
        ${r.worktree_path ? `<div class="muted">隔离 Worktree: <code>${esc(r.worktree_path)}</code></div>` : ""}
        ${renderMarkdown(r.final_message || "任务仍在运行或暂无文本输出，可点右上角「打开详情」轮询进度。")}
        ${renderDiff(r.diff_stat, r.diff_patch)}
      </section>
    `;
  }

  // Compare / Collaborate result
  const sources = Array.isArray(r.sources) ? r.sources : [];
  const availableSubTabs = [
    { id: "report", label: "综合报告" },
    ...(r.gemini ? [{ id: "gemini", label: "Gemini" }] : []),
    ...(r.chatgpt ? [{ id: "chatgpt", label: "ChatGPT" }] : []),
    ...(sources.length ? [{ id: "sources", label: `信源 (${sources.length})` }] : []),
  ];
  const curSub = availableSubTabs.some((t) => t.id === state.runResultTab) ? state.runResultTab : availableSubTabs[0].id;

  let bodyHtml = "";
  if (curSub === "report") {
    bodyHtml = renderMarkdown(r.report_markdown || r.synthesis || r.gemini?.response || r.chatgpt?.response || r.error);
  } else if (curSub === "gemini") {
    bodyHtml = `
      <div class="result-meta-bar">模型: ${esc(r.gemini.model_applied || "当前")} · 耗时: ${esc(r.gemini.duration_ms || "-")} ms</div>
      ${r.gemini.error ? `<div class="banner banner-err">${esc(r.gemini.error)}</div>` : ""}
      ${renderMarkdown(r.gemini.response)}
    `;
  } else if (curSub === "chatgpt") {
    bodyHtml = `
      <div class="result-meta-bar">模型: ${esc(r.chatgpt.model_applied || "当前")} · 联网: ${r.chatgpt.web_search_applied ? "开启" : "关闭"} · 耗时: ${esc(r.chatgpt.duration_ms || "-")} ms</div>
      ${r.chatgpt.error ? `<div class="banner banner-err">${esc(r.chatgpt.error)}</div>` : ""}
      ${renderMarkdown(r.chatgpt.response)}
    `;
  } else if (curSub === "sources") {
    bodyHtml = `
      <div class="muted mb-6">
        共同引用 ${(r.shared_sources || []).length} 条 · Gemini 独有 ${(r.unique_gemini_sources || []).length} 条 · ChatGPT 独有 ${(r.unique_chatgpt_sources || []).length} 条
      </div>
      <div class="sources-list">
        ${sources
          .map(
            (url, idx) =>
              `<button type="button" class="source-row" data-open-url="${esc(url)}"><span class="source-idx">${idx + 1}</span><span>${esc(url)}</span></button>`
          )
          .join("")}
      </div>
    `;
  }

  return `
    <section class="panel result-panel">
      <div class="panel-head">
        <div class="row-gap">
          <strong>${esc(COLLAB_LABELS[r.mode] || "协作")}结果</strong>
          ${statusBadge(r.status)}
          ${r.duration_ms ? `<span class="muted">${(r.duration_ms / 1000).toFixed(1)}s</span>` : ""}
        </div>
        <div class="row-gap">
          <button type="button" class="btn btn-xs" id="btn-copy-result"><span class="icon-xs">${ICONS.copy}</span>复制</button>
          ${canMessage ? `<button type="button" class="btn btn-xs btn-primary" id="btn-send-result">发进对话</button>` : ""}
          ${canMessage && !r.rounds ? `<button type="button" class="btn btn-xs" id="btn-result-to-codex">交由 Codex 落地</button>` : ""}
          ${r.job_id ? `<button type="button" class="btn btn-xs" data-goto-task="${esc(r.job_id)}">记录</button>` : ""}
          <button type="button" class="btn btn-xs" id="btn-close-result">收起</button>
        </div>
      </div>
      ${r.error ? `<div class="banner banner-warn">${esc(r.error)}</div>` : ""}
      <div class="subtab-strip">
        ${availableSubTabs
          .map(
            (t) =>
              `<button type="button" class="subtab-btn ${curSub === t.id ? "active" : ""}" data-result-tab="${t.id}">${esc(t.label)}</button>`
          )
          .join("")}
      </div>
      <div class="result-body">${bodyHtml}</div>
    </section>
  `;
}

function renderRunTab(ctx) {
  const { prefs, enabled, codex } = ctx;
  const activeMode = WORKFLOW_MODES.find((m) => m.id === state.workflowMode) || WORKFLOW_MODES[0];
  const customPresets = prefs.custom_presets || [];
  const { chips, need } = renderActiveModelChips(ctx, activeMode);
  const canMessage = Boolean(state.caps?.message);
  const canContext = Boolean(state.caps?.updateModelContext);

  const maxMode = (prefs.codex_max_mode || "workspace-write").toLowerCase();
  const canWorktree = maxMode === "worktree-only" || maxMode === "workspace-write";
  const canWorkspace = maxMode === "workspace-write";
  if (state.codexScope === "workspace" && !canWorkspace) state.codexScope = canWorktree ? "worktree" : "read-only";
  if (state.codexScope === "worktree" && !canWorktree) state.codexScope = "read-only";

  // Check if primary launch button should be blocked by disabled provider
  let blockerReason = "";
  if (activeMode.id === "compare") {
    if (!state.overrideGemini && !state.overrideChatGPT) blockerReason = "请至少选择 Gemini 或 ChatGPT";
    else if (state.overrideGemini && !enabled.gemini) blockerReason = "Gemini 已在设置中停用";
    else if (state.overrideChatGPT && !enabled.chatgpt) blockerReason = "ChatGPT 已在设置中停用";
  } else if (["plan_critique", "debate", "research_verify"].includes(activeMode.id)) {
    if (!enabled.gemini || !enabled.chatgpt) blockerReason = "多模型协作需要同时启用 Gemini 与 ChatGPT";
    else if (state.useGrounding && !enabled.codex) blockerReason = "Codex 已停用，请先启用或取消仓库摘要";
  } else if (activeMode.id === "deep_research") {
    if (!enabled[state.researchProvider]) blockerReason = `${state.researchProvider} 已在设置中停用`;
  } else if (activeMode.id === "codex") {
    if (!enabled.codex) blockerReason = "Codex 已在设置中停用";
    else if (!codex.available) blockerReason = codex.reason || "未检测到本机 codex CLI";
  }

  let optionsHtml = "";
  if (activeMode.id === "compare") {
    const targetVal = state.overrideGemini && state.overrideChatGPT ? "both" : state.overrideGemini ? "gemini" : state.overrideChatGPT ? "chatgpt" : "both";
    optionsHtml = `
      <div class="options-row">
        <div class="seg-control" role="group" aria-label="参与端">
          <button type="button" class="seg-btn ${targetVal === "both" ? "active" : ""}" data-compare-target="both">双端并行</button>
          <button type="button" class="seg-btn ${targetVal === "gemini" ? "active" : ""}" data-compare-target="gemini">仅 Gemini</button>
          <button type="button" class="seg-btn ${targetVal === "chatgpt" ? "active" : ""}" data-compare-target="chatgpt">仅 ChatGPT</button>
        </div>
        <label class="check-pill">
          <input type="checkbox" id="ov-search" ${state.overrideWebSearch ? "checked" : ""} />
          <span>ChatGPT 联网搜索</span>
        </label>
      </div>
    `;
  } else if (["plan_critique", "debate", "research_verify"].includes(activeMode.id)) {
    optionsHtml = `
      <div class="options-stack">
        <div class="options-row">
          <label class="check-pill">
            <input type="checkbox" id="ov-search" ${state.overrideWebSearch ? "checked" : ""} />
            <span>ChatGPT 联网搜索</span>
          </label>
          <label class="check-pill">
            <input type="checkbox" id="use-grounding" ${state.useGrounding ? "checked" : ""} />
            <span>附带本地仓库摘要 (Codex 只读)</span>
          </label>
        </div>
        ${
          state.useGrounding
            ? `<div class="field-inline">
                <label for="ground-cwd">本地仓库绝对路径</label>
                <input id="ground-cwd" value="${esc(state.groundCwd)}" placeholder="例如 C:\\Users\\...\\project（Codex 只读扫描后发给双端）" />
              </div>`
            : ""
        }
      </div>
    `;
  } else if (activeMode.id === "deep_research") {
    optionsHtml = `
      <div class="options-row">
        <div class="seg-control" role="group" aria-label="研究引擎">
          <button type="button" class="seg-btn ${state.researchProvider === "gemini" ? "active" : ""}" data-research-provider="gemini">Gemini Deep Research</button>
          <button type="button" class="seg-btn ${state.researchProvider === "chatgpt" ? "active" : ""}" data-research-provider="chatgpt">ChatGPT Deep Research</button>
        </div>
        <label class="check-pill" title="关闭时将先生成研究计划或澄清问题，等待你在「任务与报告」确认">
          <input type="checkbox" id="research-auto-confirm" ${state.researchAutoConfirm ? "checked" : ""} />
          <span>自动确认计划/澄清</span>
        </label>
      </div>
    `;
  } else if (activeMode.id === "codex") {
    optionsHtml = `
      <div class="options-stack">
        <div class="field-inline">
          <label for="codex-cwd">工作目录（绝对路径）</label>
          <input id="codex-cwd" value="${esc(state.codexCwd)}" placeholder="例如 C:\\repo\\my-project" />
        </div>
        <div class="options-row">
          <div class="seg-control" role="group" aria-label="Codex 写入范围">
            <button type="button" class="seg-btn ${state.codexScope === "read-only" ? "active" : ""}" data-codex-scope="read-only">只读分析</button>
            <button type="button" class="seg-btn ${state.codexScope === "worktree" ? "active" : ""}" data-codex-scope="worktree" ${canWorktree ? "" : "disabled"} title="${canWorktree ? "在隔离 Git worktree 中修改" : "全局权限上限为 read-only"}">
              ${canWorktree ? "" : `<span class="icon-xs">${ICONS.lock}</span>`}隔离 Worktree 写
            </button>
            <button type="button" class="seg-btn ${state.codexScope === "workspace" ? "active" : ""}" data-codex-scope="workspace" ${canWorkspace ? "" : "disabled"} title="${canWorkspace ? "直接写入目标目录" : `全局上限为 ${maxMode}`}">
              ${canWorkspace ? "" : `<span class="icon-xs">${ICONS.lock}</span>`}工作区直写
            </button>
          </div>
          <span class="muted">当前上限：${esc(maxMode)}</span>
        </div>
      </div>
    `;
  }

  return `
    <div class="tab-view">
      <section class="panel">
        <div class="panel-head">
          <strong>1. 选择任务模式</strong>
          ${customPresets.length ? `<span class="muted">${customPresets.length} 个自定义模板</span>` : `<button type="button" class="btn btn-xs btn-ghost" id="btn-goto-presets">+ 自定义模板</button>`}
        </div>

        <div class="mode-grid">
          ${WORKFLOW_MODES.map(
            (m) => `
            <button type="button" class="mode-card ${state.workflowMode === m.id ? "active" : ""}" data-mode="${m.id}">
              <div class="mode-card-head">
                <span class="mode-icon">${ICONS[m.icon]}</span>
                <span class="mode-name">${esc(m.label)}</span>
              </div>
              <div class="mode-desc">${esc(m.shortDesc)}</div>
            </button>`
          ).join("")}
        </div>

        ${
          customPresets.length
            ? `<div class="preset-strip">
                <span class="muted">自定义模板：</span>
                ${customPresets
                  .map(
                    (p) =>
                      `<button type="button" class="preset-chip ${state.selectedCustomPresetId === p.id ? "active" : ""}" data-custom-preset="${esc(p.id)}" title="${esc(p.desc || p.prompt)}">${esc(p.label)}</button>`
                  )
                  .join("")}
                <button type="button" class="preset-chip add" id="btn-goto-presets">+ 管理</button>
              </div>`
            : ""
        }

        <div class="pipeline-strip">
          <span class="pipeline-badge">流程</span>
          <span>${esc(activeMode.pipeline(state))}</span>
        </div>
      </section>

      <section class="panel">
        <div class="panel-head">
          <strong>2. 填写指令与上下文</strong>
          <span class="muted">Ctrl + Enter 快速发起</span>
        </div>

        <textarea id="topic-input" rows="4" placeholder="${esc(activeMode.placeholder)}">${esc(state.topicInput)}</textarea>

        ${optionsHtml}

        <div class="model-bar">
          <div class="spec-chips">${chips.join("")}</div>
          <button type="button" class="btn btn-xs" id="btn-toggle-models" aria-expanded="${state.modelDrawerOpen}">
            <span class="icon-xs">${ICONS.sliders}</span>
            <span>${state.modelDrawerOpen ? "收起模型配置" : "调整模型 / 强度"}</span>
          </button>
        </div>

        ${
          state.modelDrawerOpen
            ? `<div class="drawer-box">
                <div class="panel-head">
                  <span class="muted">本次任务模型与推理强度（留空/默认即继承全局设置）</span>
                  <button type="button" class="btn btn-xs" id="btn-save-flight-default">设为全局默认</button>
                </div>
                <div class="form-grid">
                  ${
                    need.has("gemini")
                      ? `<div class="field">
                          <label>Gemini 模型</label>
                          ${modelPickerHtml("ov-gem-model", "ov-gem-model", GEMINI_MODELS, state.overrideGeminiModel, "继承全局/网页当前")}
                        </div>
                        <div class="field">
                          <label for="ov-gem-thinking">Gemini 思考强度</label>
                          <select id="ov-gem-thinking">
                            <option value="" ${state.overrideGeminiThinking === "" ? "selected" : ""}>继承全局/自动</option>
                            ${GEMINI_EFFORTS.map((e) => `<option value="${e.value}" ${state.overrideGeminiThinking === e.value ? "selected" : ""}>${esc(e.label)}</option>`).join("")}
                          </select>
                        </div>`
                      : ""
                  }
                  ${
                    need.has("chatgpt")
                      ? `<div class="field">
                          <label>ChatGPT 模型</label>
                          ${modelPickerHtml("ov-gpt-model", "ov-gpt-model", CHATGPT_MODELS, state.overrideChatGPTModel, "继承全局/网页当前")}
                        </div>
                        <div class="field">
                          <label for="ov-gpt-thinking">ChatGPT Thinking</label>
                          <select id="ov-gpt-thinking">
                            <option value="" ${state.overrideChatGPTThinking === "" ? "selected" : ""}>继承全局/随模型</option>
                            <option value="true" ${state.overrideChatGPTThinking === "true" ? "selected" : ""}>开启深度思考</option>
                            <option value="false" ${state.overrideChatGPTThinking === "false" ? "selected" : ""}>关闭深度思考</option>
                          </select>
                        </div>`
                      : ""
                  }
                  ${
                    need.has("codex")
                      ? `<div class="field">
                          <label>Codex 模型</label>
                          ${modelPickerHtml("ov-codex-model", "ov-codex-model", CODEX_MODELS, state.overrideCodexModel, "继承全局/CLI配置")}
                        </div>
                        <div class="field">
                          <label for="ov-codex-effort">Codex 推理强度</label>
                          <select id="ov-codex-effort">
                            <option value="" ${state.overrideCodexEffort === "" ? "selected" : ""}>继承全局 (${esc(prefs.codex_effort || "medium")})</option>
                            ${CODEX_EFFORTS.map((e) => `<option value="${e.value}" ${state.overrideCodexEffort === e.value ? "selected" : ""}>${esc(e.label)}</option>`).join("")}
                          </select>
                        </div>`
                      : ""
                  }
                </div>
              </div>`
            : ""
        }

        <div class="launch-footer">
          <div class="launch-primary">
            <button type="button" class="btn btn-primary btn-lg" id="btn-run-primary" ${state.busyAction || blockerReason ? "disabled" : ""}>
              <span class="icon-sm">${ICONS.play}</span>
              <span>${
                state.busyAction === "run"
                  ? `后台静默执行中 · ${state.elapsedSeconds}s`
                  : blockerReason || activeMode.cta
              }</span>
            </button>
          </div>
          ${
            (canMessage || canContext) && ["compare", "plan_critique", "debate", "research_verify", "codex"].includes(activeMode.id)
              ? `<div class="launch-secondary">
                  <span class="muted">或交给主对话 Agent 编排：</span>
                  ${canMessage ? `<button type="button" class="btn btn-xs" id="btn-send-msg">发送预设到对话</button>` : ""}
                  ${canContext ? `<button type="button" class="btn btn-xs" id="btn-attach-ctx">附加上下文胶囊</button>` : ""}
                </div>`
              : ""
          }
        </div>
      </section>

      ${renderRunResultCard()}
    </div>
  `;
}

function renderTaskDetail() {
  const d = state.taskDetail;
  if (!d) {
    return `
      <div class="detail-empty">
        <div class="muted">在左侧选择一条任务，即可查看完整 Markdown 报告、来源链接、Codex Diff 或推进待确认的研究节点。</div>
      </div>
    `;
  }

  const canMessage = Boolean(state.caps?.message);
  const isActive = ACTIVE_STATUSES.has(d.status);
  const canPoll = ["codex", "gemini_research", "chatgpt_research"].includes(d.provider);
  const isResearchWait = ["awaiting_confirmation", "awaiting_clarification"].includes(d.status);
  const bodyMarkdown = d.report_markdown || d.final_message || "";

  return `
    <div class="detail-shell">
      <div class="detail-topbar">
        <button type="button" class="btn btn-xs mobile-back-btn" id="btn-back-tasks">
          <span class="icon-xs">${ICONS.back}</span>返回列表
        </button>
        <div class="row-gap">
          <span class="provider-tag">${esc(providerLabel(d.provider))}</span>
          ${statusBadge(d.status)}
          ${d.duration_ms ? `<span class="muted">${(d.duration_ms / 1000).toFixed(1)}s</span>` : ""}
        </div>
        <div class="row-gap">
          ${canPoll ? `<button type="button" class="btn btn-xs btn-primary" id="btn-poll-task" ${state.busyAction ? "disabled" : ""}>${state.busyAction === "poll" ? "查询中…" : "刷新进度"}</button>` : ""}
          ${isActive ? `<button type="button" class="btn btn-xs btn-danger" id="btn-detail-cancel" ${state.busyAction ? "disabled" : ""}>取消任务</button>` : ""}
          ${bodyMarkdown ? `<button type="button" class="btn btn-xs" id="btn-detail-copy"><span class="icon-xs">${ICONS.copy}</span>复制</button>` : ""}
          ${canMessage && bodyMarkdown ? `<button type="button" class="btn btn-xs" id="btn-detail-to-chat">发进对话</button>` : ""}
        </div>
      </div>

      <div class="detail-title">${esc(d.topic || d.prompt_preview || d.job_id)}</div>

      ${d.error ? `<div class="banner banner-err">${esc(d.error)}</div>` : ""}

      ${
        d.provider === "upload_audit"
          ? `<div class="notice-card">
              <div><strong>上传审计：</strong>目标 ${esc(providerLabel(d.target))} · 自动脱敏 ${esc(d.redactions_applied || 0)} 处</div>
              <div class="muted">${esc((d.files || []).join("、") || "无单独文件")}${d.git_diff_included ? "（包含 git diff）" : ""}</div>
            </div>`
          : ""
      }

      ${d.plan_text ? `<div class="subcard"><strong>Gemini 研究计划</strong>${renderMarkdown(d.plan_text)}</div>` : ""}
      ${d.clarification_questions ? `<div class="subcard"><strong>ChatGPT 澄清问题</strong>${renderMarkdown(d.clarification_questions)}</div>` : ""}

      ${
        isResearchWait
          ? `<div class="subcard research-reply-box">
              <strong>推进研究进度（无需切到浏览器窗口）</strong>
              <textarea id="clarify-input" rows="3" placeholder="${
                d.status === "awaiting_confirmation"
                  ? "可选：补充限制条件或重点方向；留空则按当前计划立即开始研究"
                  : "输入针对上述澄清问题的回答，或留空按默认假设继续"
              }">${esc(state.clarifyInput)}</textarea>
              <div class="row-gap">
                <button type="button" class="btn btn-sm btn-primary" id="btn-confirm-research" ${state.busyAction ? "disabled" : ""}>
                  ${d.status === "awaiting_confirmation" ? "确认开始研究" : "按默认假设继续"}
                </button>
                ${
                  d.status === "awaiting_clarification"
                    ? `<button type="button" class="btn btn-sm" id="btn-reply-research" ${state.busyAction ? "disabled" : ""}>发送澄清回复</button>`
                    : ""
                }
              </div>
            </div>`
          : ""
      }

      ${
        d.saved_path
          ? `<div class="saved-file-bar">
              <div class="muted"><strong>输出文件：</strong><code>${esc(d.saved_path)}</code></div>
              <div class="row-gap">
                <button type="button" class="btn btn-xs" id="btn-open-saved-file">在编辑器打开</button>
                <button type="button" class="btn btn-xs" id="btn-copy-saved-path">复制路径</button>
              </div>
            </div>`
          : ""
      }

      <div class="detail-report">
        ${bodyMarkdown ? renderMarkdown(bodyMarkdown) : `<div class="muted">暂无完整正文输出${isActive ? "（可点击右上角「刷新进度」获取最新进展）" : ""}。</div>`}
      </div>

      ${
        d.provider === "codex"
          ? `<div class="subcard">
              <strong>Codex 执行上下文与增量</strong>
              <div class="muted">工作目录: <code>${esc(d.cwd || "-")}</code>${d.worktree_path ? ` · Worktree: <code>${esc(d.worktree_path)}</code>` : ""}${d.branch ? ` · 分支: <code>${esc(d.branch)}</code>` : ""}</div>
              ${(d.changed_files || []).length ? `<div class="spec-chips mt-4">${d.changed_files.map((f) => `<span class="spec-chip">${esc(f)}</span>`).join("")}</div>` : ""}
              ${renderDiff(d.diff_stat, d.diff_patch)}
              <div class="codex-resume-box">
                <label for="codex-resume-input">继续追问或基于此会话追加要求</label>
                <textarea id="codex-resume-input" rows="2" placeholder="输入后续修改要求或验证命令（将继承或受限于当前权限上限）">${esc(state.codexResumeInput)}</textarea>
                <div class="row-gap">
                  <select id="codex-resume-mode" class="select-auto">
                    <option value="" ${state.codexResumeMode === "" ? "selected" : ""}>继承原任务模式 (${esc(d.mode || "read-only")})</option>
                    <option value="read-only" ${state.codexResumeMode === "read-only" ? "selected" : ""}>切为 read-only（仅分析）</option>
                    <option value="workspace-write" ${state.codexResumeMode === "workspace-write" ? "selected" : ""}>workspace-write（受上限约束）</option>
                  </select>
                  <button type="button" class="btn btn-sm btn-primary" id="btn-codex-resume" ${state.busyAction ? "disabled" : ""}>
                    ${state.busyAction === "resume" ? "恢复中…" : "继续 Codex 会话"}
                  </button>
                </div>
              </div>
            </div>`
          : ""
      }

      ${
        Array.isArray(d.sources) && d.sources.length
          ? `<div class="subcard">
              <strong>引用来源 (${d.sources.length})</strong>
              <div class="sources-list">
                ${d.sources
                  .slice(0, 20)
                  .map((url, idx) => `<button type="button" class="source-row" data-open-url="${esc(url)}"><span class="source-idx">${idx + 1}</span><span>${esc(url)}</span></button>`)
                  .join("")}
              </div>
            </div>`
          : ""
      }

      ${
        d.chat_url
          ? `<div><button type="button" class="btn btn-xs" data-open-url="${esc(d.chat_url)}">在外部打开原网页会话</button></div>`
          : ""
      }
    </div>
  `;
}

function renderTasksTab() {
  const tasks = state.snapshot?.tasks || [];
  const visible = filteredTasks(tasks);
  const filters = [
    ["all", "全部", tasks.length],
    ["active", "待处理", tasks.filter((t) => ACTIVE_STATUSES.has(t.status)).length],
    ["collab", "协作对照", tasks.filter((t) => ["compare", "collaborate"].includes(t.provider)).length],
    ["research", "深度研究", tasks.filter((t) => String(t.provider).endsWith("_research")).length],
    ["codex", "Codex", tasks.filter((t) => t.provider === "codex").length],
    ["other", "文件与单端", tasks.filter((t) => !["compare", "collaborate", "gemini_research", "chatgpt_research", "codex"].includes(t.provider)).length],
  ];

  return `
    <div class="tab-view">
      <section class="panel tasks-toolbar">
        <div class="panel-head">
          <div class="filter-strip">
            ${filters
              .map(
                ([id, label, count]) =>
                  `<button type="button" class="filter-pill ${state.taskFilter === id ? "active" : ""}" data-filter="${id}">${esc(label)} <span class="count-num">${count}</span></button>`
              )
              .join("")}
          </div>
          <button type="button" class="btn btn-xs" id="btn-toggle-history" aria-expanded="${state.historyOpen}">导出 / 清理</button>
        </div>

        ${
          state.historyOpen
            ? `<div class="drawer-box">
                <div class="row-gap">
                  <button type="button" class="btn btn-xs" data-export-history="markdown">导出 Markdown</button>
                  <button type="button" class="btn btn-xs" data-export-history="json">导出 JSON</button>
                  <label class="check-inline"><input id="history-single" type="checkbox" ${state.selectedTaskId ? "" : "disabled"} /> 仅导出当前选中任务</label>
                </div>
                <div class="row-gap mt-4" id="history-clear">
                  <input type="number" id="history-days" min="0" max="365000" value="${esc(state.historyDays)}" placeholder="清理超过 N 天（留空=全部已结束）" style="max-width:210px" />
                  <label class="check-inline"><input id="history-confirm" type="checkbox" ${state.historyConfirm ? "checked" : ""} /> 确认清理（保留进行中与本地产物）</label>
                  <button type="button" class="btn btn-xs btn-danger" id="btn-clear-history" ${state.historyConfirm && !state.busyAction ? "" : "disabled"}>执行清理</button>
                </div>
              </div>`
            : ""
        }
      </section>

      <div class="master-detail ${state.selectedTaskId ? "has-selection" : ""}">
        <div class="task-list-pane">
          ${
            visible.length === 0
              ? `<div class="panel muted">当前分类暂无任务记录。</div>`
              : visible
                  .map(
                    (t) => `
                  <div class="task-row ${state.selectedTaskId === t.job_id ? "selected" : ""}" data-task="${esc(t.job_id)}" tabindex="0">
                    <div class="task-row-top">
                      <span class="provider-tag">${esc(providerLabel(t.provider))}</span>
                      <div class="row-gap">
                        ${t.duration_ms ? `<span class="muted">${(t.duration_ms / 1000).toFixed(1)}s</span>` : ""}
                        ${statusBadge(t.status)}
                        ${
                          ACTIVE_STATUSES.has(t.status)
                            ? `<button type="button" class="btn btn-xs btn-danger" data-cancel="${esc(t.job_id)}">取消</button>`
                            : ""
                        }
                      </div>
                    </div>
                    <div class="task-row-title" title="${esc(t.title)}">${esc(t.title)}</div>
                    ${
                      t.saved_path || t.worktree_path || t.cwd
                        ? `<div class="muted task-row-sub">${esc(t.saved_path || t.worktree_path || t.cwd)}</div>`
                        : ""
                    }
                  </div>`
                  )
                  .join("")
          }
        </div>

        <div class="task-detail-pane">
          ${renderTaskDetail()}
        </div>
      </div>
    </div>
  `;
}

function renderFilesTab(ctx) {
  const { enabled } = ctx;
  const bundleReady = state.bundleResult?.status === "ready" && Boolean(state.bundleResult?.bundle_path);
  const blocked = state.bundleResult?.status === "blocked_by_secrets";
  const canMessage = Boolean(state.caps?.message);

  return `
    <div class="tab-view">
      <section class="panel">
        <div class="panel-head">
          <div class="row-gap">
            <span class="step-num">1</span>
            <strong>本地扫描、敏感凭据拦截与脱敏打包</strong>
          </div>
          <span class="muted">完全在本地执行，绝不擅自上传</span>
        </div>

        <div class="form-grid">
          <div class="field">
            <label for="bundle-cwd">工作区根目录（绝对路径）</label>
            <input id="bundle-cwd" value="${esc(state.bundleCwd)}" placeholder="例如 C:\\repo\\my-project" />
          </div>
          <div class="field">
            <label for="bundle-paths">指定文件或子目录（逗号或换行分隔，留空默认常用代码）</label>
            <input id="bundle-paths" value="${esc(state.bundlePaths)}" placeholder="例如 src/, README.md, server/main.py" />
          </div>
        </div>

        <div class="options-row">
          <label class="check-pill"><input type="checkbox" id="bundle-diff" ${state.bundleGitDiff ? "checked" : ""} /> 附带 git diff</label>
          <label class="check-pill"><input type="checkbox" id="bundle-staged" ${state.bundleStagedOnly ? "checked" : ""} ${state.bundleGitDiff ? "" : "disabled"} /> 仅 staged diff</label>
          <label class="check-pill"><input type="checkbox" id="bundle-redact" ${state.bundleRedact ? "checked" : ""} /> 自动脱敏密钥/凭据</label>
          <button type="button" class="btn btn-sm btn-primary" id="btn-run-bundle" ${state.busyAction ? "disabled" : ""}>
            <span class="icon-xs">${ICONS.folder}</span>
            <span>${state.busyAction === "bundle" ? "扫描中…" : "扫描并预览内容"}</span>
          </button>
        </div>

        ${
          state.bundleResult
            ? `<div class="bundle-preview ${blocked ? "is-blocked" : bundleReady ? "is-ready" : "is-error"}">
                <div class="panel-head">
                  <div class="row-gap">
                    <strong>扫描结果</strong>
                    ${statusBadge(state.bundleResult.status)}
                    ${state.bundleResult.total_bytes ? `<span class="muted">${(state.bundleResult.total_bytes / 1024).toFixed(1)} KB</span>` : ""}
                  </div>
                  ${blocked ? `<button type="button" class="btn btn-xs btn-primary" id="btn-retry-redact">开启自动脱敏并重扫</button>` : ""}
                </div>
                ${state.bundleResult.error ? `<div class="muted">${esc(state.bundleResult.error)}</div>` : ""}
                ${state.bundleResult.message ? `<div class="muted">${esc(state.bundleResult.message)}</div>` : ""}
                ${
                  state.bundleResult.bundle_path
                    ? `<div class="muted">已生成 Markdown 包: <code>${esc(state.bundleResult.bundle_path)}</code></div>`
                    : ""
                }
                ${
                  Array.isArray(state.bundleResult.secrets_found) && state.bundleResult.secrets_found.length
                    ? `<div class="secrets-list">
                        <div class="muted">发现 ${state.bundleResult.secrets_found.length} 处敏感项（已阻止外传）：</div>
                        ${state.bundleResult.secrets_found
                          .map((s) => `<div class="secret-item"><code>${esc(s.file)}:${s.line}</code> · ${esc(s.kind)}</div>`)
                          .join("")}
                      </div>`
                    : ""
                }
                ${
                  state.bundleResult.files_preview?.length
                    ? `<div class="spec-chips">${state.bundleResult.files_preview.map((f) => `<span class="spec-chip">${esc(f.file)} (${f.bytes}B)</span>`).join("")}</div>`
                    : ""
                }
                ${
                  state.bundleResult.redacted_details?.length
                    ? `<div class="muted">已脱敏 ${state.bundleResult.redactions_applied} 处：${state.bundleResult.redacted_details.map((d) => `${esc(d.file)}:${d.line}(${esc(d.kind)})`).join("、")}</div>`
                    : ""
                }
                ${
                  state.bundleResult.skipped_files?.length
                    ? `<details class="muted"><summary>已跳过 ${state.bundleResult.skipped_files.length} 项（.gitignore / 软链接 / 超限）</summary><div class="mt-4">${state.bundleResult.skipped_files.map((f) => `<div>${esc(f)}</div>`).join("")}</div></details>`
                    : ""
                }
              </div>`
            : ""
        }
      </section>

      <section class="panel ${bundleReady ? "" : "panel-muted"}">
        <div class="panel-head">
          <div class="row-gap">
            <span class="step-num">2</span>
            <strong>发送打包代码给网页版 AI 分析</strong>
          </div>
          ${bundleReady ? `<span class="badge badge-ok"><span class="dot"></span>第 1 步已就绪</span>` : `<span class="muted">请先完成第 1 步扫描且无未脱敏密钥</span>`}
        </div>

        <div class="options-row">
          <div class="seg-control" role="group" aria-label="上传目标">
            <button type="button" class="seg-btn ${state.bundleUploadTarget === "gemini" ? "active" : ""}" data-upload-target="gemini" ${enabled.gemini ? "" : "disabled"}>Gemini Web</button>
            <button type="button" class="seg-btn ${state.bundleUploadTarget === "chatgpt" ? "active" : ""}" data-upload-target="chatgpt" ${enabled.chatgpt ? "" : "disabled"}>ChatGPT Web</button>
            <button type="button" class="seg-btn ${state.bundleUploadTarget === "both" ? "active" : ""}" data-upload-target="both" ${enabled.gemini && enabled.chatgpt ? "" : "disabled"}>双端同时</button>
          </div>
        </div>

        <textarea id="bundle-upload-prompt" rows="3" placeholder="例如：请审查这些文件的安全边界、并发风险与关键 Bug，并给出逐行修复建议">${esc(state.bundleUploadPrompt)}</textarea>

        <div class="row-gap">
          <button type="button" class="btn btn-primary btn-sm" id="btn-upload-bundle" ${bundleReady && !state.busyAction ? "" : "disabled"}>
            <span class="icon-xs">${ICONS.send}</span>
            <span>${state.busyAction === "upload" ? `正在静默上传并提问 · ${state.elapsedSeconds}s` : "确认上传并提问"}</span>
          </button>
          ${canMessage && bundleReady ? `<button type="button" class="btn btn-sm" id="btn-send-bundle-chat">把打包路径发进对话</button>` : ""}
        </div>

        ${
          state.bundleUploadResult
            ? `<div class="subcard mt-6">
                <div class="panel-head">
                  <strong>上传问答结果</strong>
                  ${statusBadge(state.bundleUploadResult.status)}
                </div>
                ${state.bundleUploadResult.error ? `<div class="banner banner-err">${esc(state.bundleUploadResult.error)}</div>` : ""}
                ${Object.entries(state.bundleUploadResult.results || {})
                  .map(
                    ([target, res]) => `
                    <div class="subcard">
                      <strong>${esc(target === "gemini" ? "Gemini Web" : "ChatGPT Web")}</strong>
                      ${res.error ? `<div class="banner banner-err">${esc(res.error)}</div>` : renderMarkdown(res.response)}
                    </div>`
                  )
                  .join("")}
              </div>`
            : ""
        }
      </section>
    </div>
  `;
}

function renderSettingsTab(ctx) {
  const { edge, gem, gpt, codex, prefs, enabled, gemState, gptState, cdxState } = ctx;
  const customPresets = prefs.custom_presets || [];

  return `
    <div class="tab-view">
      <section class="panel">
        <div class="panel-head">
          <strong>三端连接、登录与环境体检</strong>
          <div class="row-gap">
            <button type="button" class="btn btn-xs" id="btn-settings-doctor" ${state.busyAction === "doctor" ? "disabled" : ""}>${state.busyAction === "doctor" ? "体检中…" : "一键体检"}</button>
            <button type="button" class="btn btn-xs btn-primary" data-login="both" ${state.busyAction ? "disabled" : ""}>双端登录窗</button>
          </div>
        </div>

        <div class="provider-manage-list">
          <div class="provider-manage-row">
            <div>
              <div class="row-gap"><strong>Gemini Web</strong> ${statusBadge(gemState)}</div>
              <div class="muted">${esc(gem.url || (edge.edge_running ? "浏览器已启动，未打开 Gemini 标签页" : "浏览器待命（将在首次调用时后台最小化启动）"))}</div>
            </div>
            <div class="row-gap">
              <button type="button" class="btn btn-xs" data-toggle-provider="gemini">${enabled.gemini ? "停用" : "启用"}</button>
              <button type="button" class="btn btn-xs" data-login="gemini" ${state.busyAction || !enabled.gemini ? "disabled" : ""}>打开登录窗</button>
            </div>
          </div>

          <div class="provider-manage-row">
            <div>
              <div class="row-gap"><strong>ChatGPT Web</strong> ${statusBadge(gptState)}</div>
              <div class="muted">${esc(gpt.url || (edge.edge_running ? "浏览器已启动，未打开 ChatGPT 标签页" : "浏览器待命（将在首次调用时后台最小化启动）"))}</div>
            </div>
            <div class="row-gap">
              <button type="button" class="btn btn-xs" data-toggle-provider="chatgpt">${enabled.chatgpt ? "停用" : "启用"}</button>
              <button type="button" class="btn btn-xs" data-login="chatgpt" ${state.busyAction || !enabled.chatgpt ? "disabled" : ""}>打开登录窗</button>
            </div>
          </div>

          <div class="provider-manage-row">
            <div>
              <div class="row-gap"><strong>Codex CLI</strong> ${statusBadge(cdxState)}</div>
              <div class="muted">${esc(codex.available ? `${codex.version} · 全局权限上限 ${prefs.codex_max_mode || "workspace-write"}` : codex.reason || "未检测到 codex 命令")}</div>
            </div>
            <div class="row-gap">
              <button type="button" class="btn btn-xs" data-toggle-provider="codex">${enabled.codex ? "停用" : "启用"}</button>
            </div>
          </div>
        </div>

        ${
          state.doctorOpen && state.doctorData
            ? `<div class="drawer-box mt-6">
                <div class="panel-head">
                  <strong>三步环境体检详情</strong>
                  <button type="button" class="btn btn-xs" id="btn-close-doctor">收起</button>
                </div>
                ${(state.doctorData.steps || [])
                  .map(
                    (s) => `
                  <div class="doctor-step">
                    <div>
                      <strong>${esc(s.step)}</strong>
                      <div class="muted">${esc(s.detail)}</div>
                    </div>
                    ${statusBadge(s.ok ? "ready" : "needs_login")}
                  </div>`
                  )
                  .join("")}
                ${
                  (state.doctorData.warnings || []).length
                    ? `<div class="banner banner-warn mt-4">${state.doctorData.warnings.map((w) => `• ${esc(w)}`).join("<br>")}</div>`
                    : `<div class="banner banner-ok mt-4">所有检查项正常。</div>`
                }
              </div>`
            : ""
        }
      </section>

      <section class="panel">
        <div class="panel-head">
          <strong>全局默认模型与推理强度</strong>
          <span class="muted">单次发射未覆盖时生效</span>
        </div>
        <form id="model-prefs-form" class="form-grid">
          <div class="field">
            <label>Gemini 默认模型</label>
            ${modelPickerHtml(null, "gemini_model", GEMINI_MODELS, prefs.gemini_model, "保持网页当前")}
          </div>
          <div class="field">
            <label for="pref-gem-thinking">Gemini 默认思考强度</label>
            <select id="pref-gem-thinking" name="gemini_thinking_level">
              <option value="" ${!prefs.gemini_thinking_level ? "selected" : ""}>自动 / 保持网页</option>
              ${GEMINI_EFFORTS.map((e) => `<option value="${e.value}" ${prefs.gemini_thinking_level === e.value ? "selected" : ""}>${esc(e.label)}</option>`).join("")}
            </select>
          </div>
          <div class="field">
            <label>ChatGPT 默认模型</label>
            ${modelPickerHtml(null, "chatgpt_model", CHATGPT_MODELS, prefs.chatgpt_model, "保持网页当前")}
          </div>
          <div class="field">
            <label for="pref-gpt-thinking">ChatGPT 默认深度思考</label>
            <select id="pref-gpt-thinking" name="chatgpt_thinking">
              <option value="auto" ${prefs.chatgpt_thinking == null ? "selected" : ""}>自动 / 随模型</option>
              <option value="true" ${prefs.chatgpt_thinking === true ? "selected" : ""}>开启 Thinking</option>
              <option value="false" ${prefs.chatgpt_thinking === false ? "selected" : ""}>关闭 Thinking</option>
            </select>
          </div>
          <div class="field">
            <label>Codex 默认模型</label>
            ${modelPickerHtml(null, "codex_model", CODEX_MODELS, prefs.codex_model, "读 CLI 默认配置")}
          </div>
          <div class="field">
            <label for="pref-codex-effort">Codex 默认推理强度</label>
            <select id="pref-codex-effort" name="codex_effort">
              ${CODEX_EFFORTS.map((e) => `<option value="${e.value}" ${prefs.codex_effort === e.value ? "selected" : ""}>${esc(e.label)}</option>`).join("")}
            </select>
          </div>
          <div class="field field-full">
            <button type="submit" class="btn btn-sm btn-primary">保存模型默认设置</button>
          </div>
        </form>
      </section>

      <section class="panel">
        <div class="panel-head">
          <strong>后台静默、过程控制与权限边界</strong>
        </div>
        <form id="policy-prefs-form" class="form-grid">
          <div class="field">
            <label for="pref-control">过程自主权（Guided / Auto）</label>
            <select id="pref-control" name="execution_control">
              <option value="guided" ${prefs.execution_control === "guided" ? "selected" : ""}>分步确认 (Guided · 高风险操作前停下待你拍板)</option>
              <option value="auto" ${prefs.execution_control === "auto" ? "selected" : ""}>流畅直跑 (Auto · 仍受权限上限与密钥拦截保护)</option>
            </select>
          </div>
          <div class="field">
            <label for="pref-window">浏览器防抢焦点策略</label>
            <select id="pref-window" name="window_mode">
              <option value="minimized" ${prefs.window_mode === "minimized" ? "selected" : ""}>后台最小化（推荐 · 不抢焦点、支持人工接管登录）</option>
              <option value="headless" ${prefs.window_mode === "headless" ? "selected" : ""}>完全无头（无可见窗口）</option>
              <option value="normal" ${prefs.window_mode === "normal" ? "selected" : ""}>普通可见窗口</option>
            </select>
          </div>
          <div class="field">
            <label for="pref-browser">专用浏览器引擎</label>
            <select id="pref-browser" name="browser">
              <option value="edge" ${prefs.browser === "edge" ? "selected" : ""}>Microsoft Edge (隔离 Profile)</option>
              <option value="chrome" ${prefs.browser === "chrome" ? "selected" : ""}>Google Chrome (隔离 Profile)</option>
            </select>
          </div>
          <div class="field">
            <label for="pref-max-mode">Codex 最高权限上限</label>
            <select id="pref-max-mode" name="codex_max_mode">
              <option value="read-only" ${prefs.codex_max_mode === "read-only" ? "selected" : ""}>read-only（禁止一切写操作）</option>
              <option value="worktree-only" ${prefs.codex_max_mode === "worktree-only" ? "selected" : ""}>worktree-only（仅限隔离 Worktree 写）</option>
              <option value="workspace-write" ${prefs.codex_max_mode === "workspace-write" ? "selected" : ""}>workspace-write（允许修改工作区）</option>
            </select>
          </div>
          <div class="field">
            <label for="pref-default-mode">Codex 默认执行模式</label>
            <select id="pref-default-mode" name="codex_default_mode">
              <option value="read-only" ${prefs.codex_default_mode === "read-only" ? "selected" : ""}>read-only（默认仅读）</option>
              <option value="workspace-write" ${prefs.codex_default_mode === "workspace-write" ? "selected" : ""}>workspace-write（默认可写）</option>
            </select>
          </div>
          <div class="field">
            <label for="pref-surface">MCP 工具暴露面（刷新 MCP 生效）</label>
            <select id="pref-surface" name="tool_surface">
              <option value="full" ${prefs.tool_surface === "full" ? "selected" : ""}>full（完整工具集）</option>
              <option value="compact" ${prefs.tool_surface === "compact" ? "selected" : ""}>compact（精简高频工具，省上下文）</option>
            </select>
          </div>
          <div class="field field-full">
            <button type="submit" class="btn btn-sm btn-primary">保存运行与安全设置</button>
          </div>
        </form>
      </section>

      <section class="panel" id="custom-presets-section">
        <div class="panel-head">
          <strong>自定义工作流预设 (${customPresets.length})</strong>
          <div class="row-gap">
            <button type="button" class="btn btn-xs" id="btn-preset-json" aria-expanded="${state.presetJsonOpen}">导入 / 导出</button>
            <button type="button" class="btn btn-xs btn-primary" id="btn-toggle-preset-editor">${state.presetEditorOpen ? "取消新建" : "+ 新建预设"}</button>
          </div>
        </div>

        ${
          customPresets.length
            ? `<div class="preset-manage-list">
                ${customPresets
                  .map(
                    (p) => `
                  <div class="preset-manage-row">
                    <div>
                      <strong>${esc(p.label)}</strong>
                      <div class="muted">${esc(p.desc || p.prompt.slice(0, 72))}</div>
                    </div>
                    <div class="row-gap">
                      <button type="button" class="btn btn-xs" data-use-custom-preset="${esc(p.id)}">立即使用</button>
                      <button type="button" class="btn btn-xs btn-danger" data-del-preset="${esc(p.id)}">删除</button>
                    </div>
                  </div>`
                  )
                  .join("")}
              </div>`
            : `<div class="muted">暂无自定义预设，可点击「+ 新建预设」保存常用的 Gem / Custom GPT 组合或固定评审 Prompt。</div>`
        }

        ${
          state.presetEditorOpen
            ? `<form id="preset-form" class="drawer-box mt-6">
                <div class="form-grid">
                  <div class="field"><label>预设名称</label><input name="label" placeholder="如 论文严谨双审" /></div>
                  <div class="field"><label>简短说明</label><input name="desc" placeholder="如 Gemini 查文献 + GPT 审逻辑" /></div>
                  <div class="field"><label>绑定 Gem（可选）</label><input name="gemini_gem" placeholder="Gem 名称或 URL" /></div>
                  <div class="field"><label>绑定 Custom GPT（可选）</label><input name="chatgpt_custom" placeholder="Custom GPT 名称或 URL" /></div>
                </div>
                <div class="field mt-4"><label>核心 Prompt 模板</label><textarea name="prompt" rows="3" placeholder="输入希望套用的标准评审或搜索指令模板"></textarea></div>
                <div class="row-gap mt-4">
                  <label class="check-inline"><input type="checkbox" name="web_search" checked /> 默认开启 ChatGPT 联网</label>
                  <button type="submit" class="btn btn-sm btn-primary">保存自定义预设</button>
                </div>
              </form>`
            : ""
        }

        ${
          state.presetJsonOpen
            ? `<div class="drawer-box mt-6">
                <label for="preset-file" class="muted">导入 JSON 文件（将替换当前全部自定义预设）</label>
                <input type="file" id="preset-file" accept=".json,application/json" />
                <div class="row-gap mt-4">
                  <button type="button" class="btn btn-xs" id="btn-import-presets">导入并替换</button>
                  <button type="button" class="btn btn-xs" id="btn-export-presets">导出当前预设 JSON</button>
                  ${state.presetExport !== null ? `<button type="button" class="btn btn-xs" id="btn-copy-preset-export">复制 JSON</button>` : ""}
                </div>
                ${state.presetExport !== null ? `<textarea readonly rows="4" class="mt-4">${esc(state.presetExport)}</textarea>` : ""}
              </div>`
            : ""
        }
      </section>
    </div>
  `;
}

export function renderAppHtml() {
  const ctx = deriveProviderStates(state.snapshot);
  let body = "";
  if (state.activeTab === "tasks") body = renderTasksTab();
  else if (state.activeTab === "files") body = renderFilesTab(ctx);
  else if (state.activeTab === "settings") body = renderSettingsTab(ctx);
  else body = renderRunTab(ctx);

  return `
    <div class="shell">
      ${renderTopChrome(ctx)}
      <main class="main-content">
        ${renderBanners(ctx)}
        ${body}
      </main>
    </div>
  `;
}

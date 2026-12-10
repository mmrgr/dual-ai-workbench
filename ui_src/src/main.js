import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";
import "./style.css";

const BUILTIN_PRESETS = [
  {
    id: "dual-search",
    label: "双端深度搜索",
    desc: "Gemini + ChatGPT 并行检索并交叉核验",
    providers: ["gemini", "chatgpt"],
    web_search: true,
    builtin: true,
    buildPrompt: (topic, opts) =>
      `请使用 dual-search 协同技能：调用 workbench_compare（${opts.flags}）并行检索 Gemini Web 与 ChatGPT Web，就以下主题给出共识、独有信源与冲突分析报告：\n\n${topic || "（请结合当前对话上下文主题）"}`,
  },
  {
    id: "plan-critique",
    label: "规划 ↔ 反审",
    desc: "GPT 规划方案，Gemini 批判性反审收敛",
    providers: ["gemini", "chatgpt"],
    web_search: false,
    builtin: true,
    buildPrompt: (topic, opts) =>
      `请使用 plan-and-critique 协同技能（${opts.controlHint}）：先请 ChatGPT Web（Thinking/Pro）拟定架构/方案规划，再交由 Gemini Web 做独立批判性反审与漏洞排查，最后汇总分歧与推荐方案给我拍板：\n\n${topic || "（请结合当前对话目标）"}`,
  },
  {
    id: "roundtable",
    label: "三方圆桌讨论",
    desc: "Gemini + GPT + Codex 代码实证辩论",
    providers: ["gemini", "chatgpt", "codex"],
    web_search: true,
    builtin: true,
    buildPrompt: (topic, opts) =>
      `请使用 dual-ai-workbench 发起三方协同讨论（${opts.controlHint}）：先用 codex_run(mode="read-only") 核实本地代码现状，再通过 workbench_compare 并行让 Gemini Web 与 ChatGPT Web 展开讨论与反驳，最后综合代码约束给出可执行结论：\n\n${topic || "（请结合当前工作区与对话问题）"}`,
  },
  {
    id: "codex-exec",
    label: "定稿派发 Codex",
    desc: "将当前结论交给 Codex 写码与验收",
    providers: ["codex"],
    web_search: false,
    builtin: true,
    buildPrompt: (topic, opts) =>
      `请基于已经对齐的方案（${opts.controlHint}），调用 dual-ai-workbench 的 codex_run(mode="workspace-write", worktree=true) 在隔离工作树中实施改动并运行验证测试：\n\n${topic || "（请按当前定稿方案执行）"}`,
  },
];

const state = {
  snapshot: null,
  selectedPreset: BUILTIN_PRESETS[0].id,
  topicInput: "",
  overrideGemini: true,
  overrideChatGPT: true,
  overrideWebSearch: true,
  overrideGeminiModel: "",
  overrideChatGPTModel: "",
  overrideConfirmFirst: true,
  showFlightTweaks: false,
  presetEditorOpen: false,
  doctorOpen: false,
  doctorData: null,
  bundleOpen: false,
  bundleCwd: "",
  bundlePaths: "",
  bundleGitDiff: false,
  bundleRedact: false,
  bundleResult: null,
  taskFilter: "all",
  selectedTaskId: null,
  taskDetail: null,
  clarifyInput: "",
  compareResult: null,
  prefsOpen: false,
  busyAction: "",
  toast: "",
  caps: {},
};

const app = new App({ name: "Dual AI Workbench", version: "0.2.0" }, {});

function applyTheme(ctx) {
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
}

app.ontoolinput = () => render();
app.ontoolresult = (result) => {
  if (result?.structuredContent && typeof result.structuredContent === "object") {
    state.snapshot = result.structuredContent;
  }
  render();
};
app.onhostcontextchanged = (ctx) => applyTheme(ctx);

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function statusBadge(status) {
  if (["complete", "signed_in", "ready"].includes(status)) {
    return `<span class="badge badge-ok">${esc(status)}</span>`;
  }
  if (["running", "planning"].includes(status)) {
    return `<span class="badge badge-info">${esc(status)}</span>`;
  }
  if (["awaiting_confirmation", "awaiting_clarification", "needs_login", "stopped", "partial", "disabled"].includes(status)) {
    return `<span class="badge badge-warn">${esc(status)}</span>`;
  }
  return `<span class="badge badge-err">${esc(status)}</span>`;
}

function providerLabel(provider) {
  const map = {
    gemini_research: "Gemini 研究",
    chatgpt_research: "ChatGPT 研究",
    gemini_chat: "Gemini 对话",
    chatgpt_chat: "ChatGPT 对话",
    gemini_upload: "Gemini 上传",
    chatgpt_upload: "ChatGPT 上传",
    gemini_download: "Gemini 下载",
    chatgpt_download: "ChatGPT 下载",
    compare: "双端对照",
    codex: "Codex CLI",
  };
  return map[provider] || provider || "task";
}

function windowModeLabel(mode) {
  if (mode === "minimized") return "后台最小化（防抢焦点）";
  if (mode === "headless") return "无头后台（Headless）";
  return "可见窗口（Normal）";
}

function allPresets() {
  const custom = (state.snapshot?.preferences?.custom_presets || []).map((p) => ({
    ...p,
    builtin: false,
    buildPrompt: (topic, opts) =>
      `${p.prompt}\n\n${opts.customLine}${topic ? `\n主题/上下文：\n${topic}` : ""}`,
  }));
  return [...BUILTIN_PRESETS, ...custom];
}

async function callApp(name, args = {}) {
  const res = await app.callServerTool({ name, arguments: args });
  if (res?.structuredContent) return res.structuredContent;
  if (res?.content?.[0]?.text) {
    try {
      return JSON.parse(res.content[0].text);
    } catch {
      return { raw: res.content[0].text };
    }
  }
  return {};
}

async function refreshState() {
  state.busyAction = "refresh";
  render();
  try {
    state.snapshot = await callApp("app_get_state");
  } catch (err) {
    state.toast = `刷新失败: ${err?.message || err}`;
  } finally {
    state.busyAction = "";
    render();
  }
}

async function runDoctor() {
  state.doctorOpen = true;
  state.busyAction = "doctor";
  render();
  try {
    state.doctorData = await callApp("app_doctor");
    state.toast = state.doctorData.ready ? "体检通过，三端均已就绪。" : `体检发现 ${(state.doctorData.warnings || []).length} 项提醒。`;
  } catch (err) {
    state.toast = `体检失败: ${err?.message || err}`;
  } finally {
    state.busyAction = "";
    render();
  }
}

async function openLogin(provider) {
  state.busyAction = `login-${provider}`;
  state.toast = "正在拉起专用浏览器登录窗...";
  render();
  try {
    const data = await callApp("app_open_login", { provider });
    state.toast = data.error || data.message || "请在专用浏览器窗口中完成登录。";
    await refreshState();
  } catch (err) {
    state.toast = `打开登录窗失败: ${err?.message || err}`;
  } finally {
    state.busyAction = "";
    render();
  }
}

async function updatePrefs(updates, okMsg) {
  try {
    const data = await callApp("app_save_preferences", updates);
    if (data.error) {
      state.toast = data.error;
    } else if (data.snapshot) {
      state.snapshot = data.snapshot;
      state.toast = okMsg || "偏好设置已保存。";
    } else if (data.preferences && state.snapshot) {
      state.snapshot.preferences = data.preferences;
      state.toast = okMsg || "偏好设置已保存。";
    }
  } catch (err) {
    state.toast = `保存失败: ${err?.message || err}`;
  }
  render();
}

async function toggleProvider(provider) {
  const current = state.snapshot?.preferences?.enabled_providers || { gemini: true, chatgpt: true, codex: true };
  const nextVal = !current[provider];
  await updatePrefs(
    { enabled_providers: { ...current, [provider]: nextVal } },
    `${provider} 已${nextVal ? "启用" : "停用"}。`
  );
}

async function openTaskDetail(taskId) {
  state.selectedTaskId = taskId;
  state.taskDetail = null;
  state.clarifyInput = "";
  render();
  try {
    state.taskDetail = await callApp("app_get_task_detail", { task_id: taskId });
  } catch (err) {
    state.taskDetail = { error: String(err) };
  }
  render();
}

async function cancelTask(taskId) {
  try {
    await callApp("app_cancel_task", { task_id: taskId });
    state.toast = "已发送取消与停止生成指令。";
    await refreshState();
    if (state.selectedTaskId === taskId) {
      await openTaskDetail(taskId);
    }
  } catch (err) {
    state.toast = `取消失败: ${err?.message || err}`;
    render();
  }
}

async function submitResearchReply(jobId, mode) {
  state.busyAction = `research-${jobId}`;
  render();
  try {
    const reply = state.clarifyInput.trim();
    const res =
      mode === "confirm"
        ? await callApp("app_confirm_research", { job_id: jobId, note: reply || null })
        : await callApp("app_reply_research", { job_id: jobId, reply });
    state.toast = res.error || `研究状态更新: ${res.status || "running"}`;
    await refreshState();
    await openTaskDetail(jobId);
  } catch (err) {
    state.toast = `提交失败: ${err?.message || err}`;
  } finally {
    state.busyAction = "";
    render();
  }
}

async function runLiveCompare() {
  const topic = state.topicInput.trim();
  if (!topic) {
    state.toast = "请先输入检索或对照主题。";
    render();
    return;
  }
  const preset = allPresets().find((p) => p.id === state.selectedPreset);
  state.busyAction = "compare";
  state.toast = "正在后台静默并发请求 Gemini + ChatGPT...";
  render();
  try {
    const res = await callApp("app_run_compare", {
      topic,
      use_gemini: state.overrideGemini,
      use_chatgpt: state.overrideChatGPT,
      web_search: state.overrideWebSearch,
      gemini_model: state.overrideGeminiModel.trim() || null,
      chatgpt_model: state.overrideChatGPTModel.trim() || null,
      gemini_gem: preset?.gemini_gem || null,
      chatgpt_custom: preset?.chatgpt_custom || null,
    });
    if (res.error && !res.gemini && !res.chatgpt) {
      state.toast = res.error;
    } else {
      state.compareResult = res;
      state.toast = `双端对照完成 (${res.duration_ms || "-"} ms)。`;
      await refreshState();
    }
  } catch (err) {
    state.toast = `双端对照失败: ${err?.message || err}`;
  } finally {
    state.busyAction = "";
    render();
  }
}

async function sendToChat(text) {
  try {
    await app.sendMessage({ role: "user", content: [{ type: "text", text }] });
    state.toast = "已发送到当前对话。";
  } catch (err) {
    state.toast = `发送失败: ${err?.message || err}`;
  }
  render();
}

async function sendPreset(mode) {
  const preset = allPresets().find((p) => p.id === state.selectedPreset) || BUILTIN_PRESETS[0];
  const controlMode = state.snapshot?.preferences?.execution_control || "guided";
  const confirmNote =
    controlMode === "guided" || state.overrideConfirmFirst
      ? "请先向我确认执行范围、模型/联网开关或敏感文件后再实质操作（Guided 控制模式）"
      : "按我当前参数设置流畅执行，但仍需严格遵守本地敏感信息拦截";
  const flags = [
    `use_gemini=${state.overrideGemini}`,
    `use_chatgpt=${state.overrideChatGPT}`,
    `web_search=${state.overrideWebSearch}`,
    state.overrideGeminiModel.trim() ? `gemini_model=${state.overrideGeminiModel.trim()}` : null,
    state.overrideChatGPTModel.trim() ? `chatgpt_model=${state.overrideChatGPTModel.trim()}` : null,
    preset.gemini_gem ? `gemini_gem=${preset.gemini_gem}` : null,
    preset.chatgpt_custom ? `chatgpt_custom=${preset.chatgpt_custom}` : null,
  ]
    .filter(Boolean)
    .join(", ");
  const prompt = preset.buildPrompt(state.topicInput.trim(), {
    flags,
    controlHint: confirmNote,
    customLine: `[执行参数: ${flags}; 控制策略: ${confirmNote}]`,
  });
  if (mode === "message") {
    await sendToChat(prompt);
  } else {
    try {
      await app.updateModelContext({
        content: [
          {
            type: "text",
            text: prompt,
            _meta: { "com.google.antigravity/ui": { label: `工作台: ${preset.label}` } },
          },
        ],
      });
      state.toast = `已附加「${preset.label}」上下文胶囊。`;
      render();
    } catch (err) {
      state.toast = `附加失败: ${err?.message || err}`;
      render();
    }
  }
}

async function runPrepareBundle() {
  state.busyAction = "bundle";
  render();
  try {
    const paths = state.bundlePaths
      .split(/\r?\n|,/)
      .map((s) => s.trim())
      .filter(Boolean);
    const res = await callApp("app_prepare_bundle", {
      cwd: state.bundleCwd.trim() || null,
      paths: paths.length ? paths : null,
      include_git_diff: state.bundleGitDiff,
      redact: state.bundleRedact,
    });
    state.bundleResult = res;
    state.toast =
      res.status === "blocked_by_secrets"
        ? `检测到 ${(res.secrets_found || []).length} 处疑似敏感凭据，已阻止打包。`
        : res.bundle_path
        ? `上下文包已就绪 (${res.total_bytes} bytes)`
        : res.error || "打包完成。";
  } catch (err) {
    state.toast = `打包失败: ${err?.message || err}`;
  } finally {
    state.busyAction = "";
    render();
  }
}

async function saveCustomPreset(form) {
  const label = form.label.value.trim();
  const prompt = form.prompt.value.trim();
  if (!label || !prompt) {
    state.toast = "预设名称与模板 Prompt 不能为空。";
    render();
    return;
  }
  const existing = [...(state.snapshot?.preferences?.custom_presets || [])];
  existing.push({
    label,
    desc: form.desc.value.trim(),
    prompt,
    gemini_gem: form.gemini_gem.value.trim() || null,
    chatgpt_custom: form.chatgpt_custom.value.trim() || null,
    web_search: form.web_search.checked,
    providers: ["gemini", "chatgpt"],
  });
  await updatePrefs({ custom_presets: existing }, `已添加自定义预设「${label}」。`);
  state.presetEditorOpen = false;
  render();
}

async function deleteCustomPreset(id) {
  const next = (state.snapshot?.preferences?.custom_presets || []).filter((p) => p.id !== id);
  if (state.selectedPreset === id) state.selectedPreset = BUILTIN_PRESETS[0].id;
  await updatePrefs({ custom_presets: next }, "已删除自定义预设。");
}

async function savePreferences(form) {
  await updatePrefs(
    {
      gemini_model: form.gemini_model.value.trim() || null,
      chatgpt_model: form.chatgpt_model.value.trim() || null,
      codex_model: form.codex_model.value.trim() || null,
      codex_effort: form.codex_effort.value,
      codex_default_mode: form.codex_default_mode.value,
      codex_max_mode: form.codex_max_mode.value,
      browser: form.browser.value,
      window_mode: form.window_mode.value,
      execution_control: form.execution_control.value,
      tool_surface: form.tool_surface.value,
    },
    "工作台全局偏好已保存（若切换工具暴露面需刷新 MCP 生效）。"
  );
}

function filteredTasks(tasks) {
  if (state.taskFilter === "all") return tasks;
  if (state.taskFilter === "compare") return tasks.filter((t) => t.provider === "compare");
  if (state.taskFilter === "research") return tasks.filter((t) => String(t.provider).endsWith("_research"));
  if (state.taskFilter === "chat") return tasks.filter((t) => String(t.provider).endsWith("_chat"));
  if (state.taskFilter === "files") return tasks.filter((t) => /upload|download/.test(String(t.provider)));
  if (state.taskFilter === "codex") return tasks.filter((t) => t.provider === "codex");
  return tasks;
}

function renderCompareBox() {
  const c = state.compareResult;
  if (!c) return "";
  return `
    <div class="section">
      <div class="section-title">
        <span>双端并发对照结果 (${esc(c.duration_ms || "-")} ms)</span>
        <div class="row">
          ${
            state.caps?.message
              ? `<button class="btn btn-sm btn-primary" id="btn-send-compare">发送完整对照进对话</button>
                 <button class="btn btn-sm" id="btn-compare-to-codex">交由 Codex 落地</button>`
              : ""
          }
          <button class="btn btn-sm" id="btn-close-compare">收起</button>
        </div>
      </div>
      <div class="compare-grid">
        ${
          c.gemini
            ? `<div class="compare-col">
                <div class="row" style="justify-content:space-between">
                  <strong>Gemini Web</strong>
                  <span class="muted">${esc(c.gemini.duration_ms || "-")} ms | model=${esc(c.gemini.model_applied)}</span>
                </div>
                ${c.gemini.error ? `<div class="notice">${esc(c.gemini.error)}</div>` : ""}
                <pre class="pre-box">${esc(c.gemini.response || "无正文输出")}</pre>
              </div>`
            : ""
        }
        ${
          c.chatgpt
            ? `<div class="compare-col">
                <div class="row" style="justify-content:space-between">
                  <strong>ChatGPT Web</strong>
                  <span class="muted">${esc(c.chatgpt.duration_ms || "-")} ms | search=${esc(c.chatgpt.web_search_applied)}</span>
                </div>
                ${c.chatgpt.error ? `<div class="notice">${esc(c.chatgpt.error)}</div>` : ""}
                <pre class="pre-box">${esc(c.chatgpt.response || "无正文输出")}</pre>
              </div>`
            : ""
        }
      </div>
      ${
        Array.isArray(c.sources) && c.sources.length
          ? `<div class="muted">共同引用 ${(c.shared_sources || []).length} 条 / Gemini 独有 ${(c.unique_gemini_sources || []).length} 条 / GPT 独有 ${(c.unique_chatgpt_sources || []).length} 条</div>`
          : ""
      }
    </div>
  `;
}

function render() {
  const root = document.getElementById("app");
  const snap = state.snapshot;
  const edge = snap?.edge || { edge_running: false, cdp_port: 9335, browser: "edge", window_mode: "minimized", providers: {} };
  const gem = edge.providers?.gemini || { needs_login: true };
  const gpt = edge.providers?.chatgpt || { needs_login: true };
  const codex = snap?.codex || { available: false };
  const prefs = snap?.preferences || {};
  const enabled = prefs.enabled_providers || { gemini: true, chatgpt: true, codex: true };
  const tasks = snap?.tasks || [];
  const visibleTasks = filteredTasks(tasks);
  const canMessage = Boolean(state.caps?.message);
  const canContext = Boolean(state.caps?.updateModelContext);
  const presets = allPresets();

  const gemState = !enabled.gemini ? "disabled" : !edge.edge_running ? "stopped" : gem.needs_login ? "needs_login" : "signed_in";
  const gptState = !enabled.chatgpt ? "disabled" : !edge.edge_running ? "stopped" : gpt.needs_login ? "needs_login" : "signed_in";
  const cdxState = !enabled.codex ? "disabled" : codex.available ? "ready" : "unavailable";

  root.innerHTML = `
    <div class="shell">
      <div class="header">
        <div class="title-group">
          <h1>Dual AI Workbench <span class="muted">v0.2</span></h1>
          <div class="subtitle">${esc((edge.browser || "edge").toUpperCase())} CDP :${esc(edge.cdp_port || 9335)} · ${esc(windowModeLabel(prefs.window_mode || edge.window_mode || "minimized"))}</div>
        </div>
        <div class="row">
          <button class="btn btn-sm" id="btn-doctor">${state.busyAction === "doctor" ? "体检中..." : "一键体检"}</button>
          <button class="btn btn-sm" id="btn-login-both">双端登录窗</button>
          <button class="btn btn-sm" id="btn-refresh" ${state.busyAction === "refresh" ? "disabled" : ""}>刷新</button>
        </div>
      </div>

      ${state.toast ? `<div class="notice">${esc(state.toast)}</div>` : ""}

      <div class="control-bar">
        <div class="row">
          <span class="muted">过程自主权:</span>
          <button class="pill-toggle ${(prefs.execution_control || "guided") === "guided" ? "on" : ""}" id="btn-toggle-control">
            ${(prefs.execution_control || "guided") === "guided" ? "分步确认 (Guided)" : "流畅直跑 (Auto)"}
          </button>
          <span class="muted">窗口:</span>
          <button class="pill-toggle on" id="btn-cycle-window">${esc(prefs.window_mode || "minimized")}</button>
        </div>
        <div class="row">
          <span class="muted">Codex 上限: <strong>${esc(prefs.codex_max_mode || "workspace-write")}</strong></span>
          <span class="muted">工具面: <strong>${esc(prefs.tool_surface || "full")}</strong></span>
        </div>
      </div>

      ${
        state.doctorOpen && state.doctorData
          ? `<div class="section">
              <div class="section-title">
                <span>三步体检与就绪向导</span>
                <button class="btn btn-sm" id="btn-close-doctor">关闭</button>
              </div>
              ${(state.doctorData.steps || [])
                .map(
                  (s) => `<div class="step-row">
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
                  ? `<div class="notice">${state.doctorData.warnings.map((w) => `• ${esc(w)}`).join("<br>")}</div>`
                  : `<div class="notice">所有检查项正常。</div>`
              }
            </div>`
          : ""
      }

      <div class="grid-cards">
        <div class="card ${enabled.gemini ? "" : "disabled-card"}">
          <div class="card-top">
            <span class="card-name">Gemini Web</span>
            ${statusBadge(gemState)}
          </div>
          <div class="muted">${esc(gem.url || (edge.edge_running ? "未打开 Gemini 标签页" : "浏览器待命（静默模式）"))}</div>
          <div class="row">
            <button class="btn btn-sm" data-toggle-provider="gemini">${enabled.gemini ? "停用" : "启用"}</button>
            <button class="btn btn-sm" data-login="gemini">登录窗</button>
          </div>
        </div>

        <div class="card ${enabled.chatgpt ? "" : "disabled-card"}">
          <div class="card-top">
            <span class="card-name">ChatGPT Web</span>
            ${statusBadge(gptState)}
          </div>
          <div class="muted">${esc(gpt.url || (edge.edge_running ? "未打开 ChatGPT 标签页" : "浏览器待命（静默模式）"))}</div>
          <div class="row">
            <button class="btn btn-sm" data-toggle-provider="chatgpt">${enabled.chatgpt ? "停用" : "启用"}</button>
            <button class="btn btn-sm" data-login="chatgpt">登录窗</button>
          </div>
        </div>

        <div class="card ${enabled.codex ? "" : "disabled-card"}">
          <div class="card-top">
            <span class="card-name">Codex CLI</span>
            ${statusBadge(cdxState)}
          </div>
          <div class="muted">${esc(codex.available ? codex.version : (codex.reason || "未检测到 codex"))}</div>
          <div class="row">
            <button class="btn btn-sm" data-toggle-provider="codex">${enabled.codex ? "停用" : "启用"}</button>
            <span class="muted">权限: ${esc(prefs.codex_max_mode || "workspace-write")}</span>
          </div>
        </div>
      </div>

      <div class="section">
        <div class="section-title">
          <span>可控协同发射台</span>
          <div class="row">
            <button class="btn btn-sm" id="btn-toggle-bundle">${state.bundleOpen ? "收起工作区打包" : "工作区脱敏打包"}</button>
            <button class="btn btn-sm" id="btn-toggle-preset-editor">${state.presetEditorOpen ? "取消新建" : "+ 自定义预设"}</button>
          </div>
        </div>

        <div class="presets">
          ${presets
            .map(
              (p) => `<div class="preset-btn ${state.selectedPreset === p.id ? "active" : ""}" data-preset="${esc(p.id)}">
                <div class="row" style="justify-content:space-between;align-items:flex-start">
                  <span class="preset-label">${esc(p.label)}</span>
                  ${!p.builtin ? `<button class="btn btn-sm" data-del-preset="${esc(p.id)}" title="删除预设">×</button>` : ""}
                </div>
                <span class="preset-desc">${esc(p.desc || "自定义工作流")}</span>
              </div>`
            )
            .join("")}
        </div>

        ${
          state.presetEditorOpen
            ? `<form id="preset-form" class="detail-box">
                <div class="prefs-grid">
                  <div class="field"><label>预设名称</label><input name="label" placeholder="如 论文严谨双审" /></div>
                  <div class="field"><label>简短说明</label><input name="desc" placeholder="如 Gemini 查文献 + GPT 审逻辑" /></div>
                  <div class="field"><label>绑定 Gem（可选）</label><input name="gemini_gem" placeholder="Gem 名称或 URL" /></div>
                  <div class="field"><label>绑定 Custom GPT（可选）</label><input name="chatgpt_custom" placeholder="Custom GPT 名称或 URL" /></div>
                </div>
                <div class="field"><label>指令模板</label><textarea name="prompt" rows="2" placeholder="输入发给双端/Agent 的核心指令模板"></textarea></div>
                <div class="row" style="justify-content:space-between">
                  <label class="row"><input type="checkbox" name="web_search" checked /> 默认开启 ChatGPT 联网</label>
                  <button type="submit" class="btn btn-sm btn-primary">保存自定义预设</button>
                </div>
              </form>`
            : ""
        }

        ${
          state.bundleOpen
            ? `<div class="detail-box">
                <div class="section-title"><span>工作区打包与敏感凭据扫描</span></div>
                <div class="prefs-grid">
                  <div class="field"><label>工作区根目录（可选）</label><input id="bundle-cwd" value="${esc(state.bundleCwd)}" placeholder="绝对路径，如 C:\\repo" /></div>
                  <div class="field"><label>文件或目录（逗号或换行分隔）</label><input id="bundle-paths" value="${esc(state.bundlePaths)}" placeholder="src/, main.py" /></div>
                </div>
                <div class="row">
                  <label class="row"><input type="checkbox" id="bundle-diff" ${state.bundleGitDiff ? "checked" : ""} /> 附带 git diff</label>
                  <label class="row"><input type="checkbox" id="bundle-redact" ${state.bundleRedact ? "checked" : ""} /> 自动脱敏替换命中凭据</label>
                  <button class="btn btn-sm btn-primary" id="btn-run-bundle">${state.busyAction === "bundle" ? "扫描中..." : "扫描并生成包"}</button>
                </div>
                ${
                  state.bundleResult
                    ? `<div class="notice">
                        状态: <strong>${esc(state.bundleResult.status)}</strong>
                        ${state.bundleResult.bundle_path ? `<br>文件: ${esc(state.bundleResult.bundle_path)} (${esc(state.bundleResult.total_bytes)} bytes)` : ""}
                        ${state.bundleResult.message ? `<br>${esc(state.bundleResult.message)}` : ""}
                        ${
                          Array.isArray(state.bundleResult.secrets_found) && state.bundleResult.secrets_found.length
                            ? `<br>命中: ${state.bundleResult.secrets_found.map((s) => `${esc(s.file)}:${s.line} (${esc(s.kind)})`).join(" | ")}`
                            : ""
                        }
                      </div>`
                    : ""
                }
              </div>`
            : ""
        }

        <div class="row">
          <label class="row"><input type="checkbox" id="ov-gemini" ${state.overrideGemini ? "checked" : ""} /> Gemini</label>
          <label class="row"><input type="checkbox" id="ov-gpt" ${state.overrideChatGPT ? "checked" : ""} /> ChatGPT</label>
          <label class="row"><input type="checkbox" id="ov-search" ${state.overrideWebSearch ? "checked" : ""} /> GPT 联网</label>
          <label class="row"><input type="checkbox" id="ov-confirm" ${state.overrideConfirmFirst ? "checked" : ""} /> 关键步骤先确认</label>
          <button class="btn btn-sm" id="btn-flight-tweaks">${state.showFlightTweaks ? "收起模型覆写" : "临时覆写模型"}</button>
        </div>

        ${
          state.showFlightTweaks
            ? `<div class="prefs-grid">
                <div class="field"><label>临时 Gemini 模型</label><input id="ov-gem-model" value="${esc(state.overrideGeminiModel)}" placeholder="留空用默认" /></div>
                <div class="field"><label>临时 ChatGPT 模型</label><input id="ov-gpt-model" value="${esc(state.overrideChatGPTModel)}" placeholder="如 Thinking / Pro" /></div>
              </div>`
            : ""
        }

        <textarea id="topic-input" rows="2" placeholder="输入检索、规划或对照主题（侧边栏可直接并发对照，或发送到当前对话执行）">${esc(state.topicInput)}</textarea>
        <div class="row">
          <button class="btn btn-sm btn-primary" id="btn-live-compare" ${state.busyAction === "compare" ? "disabled" : ""}>
            ${state.busyAction === "compare" ? "后台对照中..." : "立即双端对照"}
          </button>
          ${canMessage ? `<button class="btn btn-sm" id="btn-send-msg">发送预设到对话</button>` : ""}
          ${canContext ? `<button class="btn btn-sm" id="btn-attach-ctx">附加上下文胶囊</button>` : ""}
        </div>
      </div>

      ${renderCompareBox()}

      <div class="section">
        <div class="section-title">
          <span>全量活动与研究台账 (${visibleTasks.length}/${tasks.length})</span>
          <div class="tab-strip">
            ${[
              ["all", "全部"],
              ["compare", "对照"],
              ["research", "研究"],
              ["chat", "对话"],
              ["files", "文件"],
              ["codex", "Codex"],
            ]
              .map(([k, label]) => `<button class="tab-btn ${state.taskFilter === k ? "active" : ""}" data-filter="${k}">${label}</button>`)
              .join("")}
          </div>
        </div>
        ${
          visibleTasks.length === 0
            ? `<div class="muted">当前分类暂无任务记录。</div>`
            : `<div class="task-list">
                ${visibleTasks
                  .map(
                    (t) => `<div class="task-item ${state.selectedTaskId === t.job_id ? "selected" : ""}">
                    <div class="task-head">
                      <span class="task-title" data-task="${esc(t.job_id)}" title="${esc(t.title)}">[${esc(providerLabel(t.provider))}] ${esc(t.title)}</span>
                      <div class="row">
                        ${t.duration_ms ? `<span class="muted">${esc(t.duration_ms)}ms</span>` : ""}
                        ${statusBadge(t.status)}
                        ${
                          ["running", "planning", "awaiting_confirmation", "awaiting_clarification"].includes(t.status)
                            ? `<button class="btn btn-sm btn-danger" data-cancel="${esc(t.job_id)}">取消</button>`
                            : ""
                        }
                      </div>
                    </div>
                    <div class="muted">${esc(t.saved_path ? `已保存: ${t.saved_path}` : t.worktree_path ? `Worktree: ${t.worktree_path}` : t.chat_url || t.cwd || "")}</div>
                  </div>`
                  )
                  .join("")}
              </div>`
        }
      </div>

      ${
        state.taskDetail
          ? `<div class="detail-box">
              <div class="section-title">
                <span>详情 (${esc(providerLabel(state.taskDetail.provider))} · ${esc(state.selectedTaskId)})</span>
                <div class="row">
                  ${
                    canMessage && (state.taskDetail.report_markdown || state.taskDetail.final_message)
                      ? `<button class="btn btn-sm" id="btn-detail-to-chat">回传当前对话</button>`
                      : ""
                  }
                  <button class="btn btn-sm" id="btn-close-detail">关闭</button>
                </div>
              </div>
              ${state.taskDetail.error ? `<div class="notice">${esc(state.taskDetail.error)}</div>` : ""}
              ${
                state.taskDetail.plan_text
                  ? `<div class="muted">Gemini 研究计划：</div><pre class="pre-box">${esc(state.taskDetail.plan_text)}</pre>`
                  : ""
              }
              ${
                state.taskDetail.clarification_questions
                  ? `<div class="muted">ChatGPT 澄清问题：</div><pre class="pre-box">${esc(state.taskDetail.clarification_questions)}</pre>`
                  : ""
              }
              ${
                ["awaiting_clarification", "awaiting_confirmation"].includes(state.taskDetail.status)
                  ? `<div class="detail-box" style="background:var(--color-background-primary,#fff)">
                      <div class="muted">在侧边栏直接响应此研究节点（无需切换浏览器窗口）：</div>
                      <textarea id="clarify-input" rows="2" placeholder="${
                        state.taskDetail.status === "awaiting_confirmation"
                          ? "可选：输入补充要求；留空则直接按原计划开始研究"
                          : "输入你的澄清回复或范围约束"
                      }">${esc(state.clarifyInput)}</textarea>
                      <div class="row">
                        <button class="btn btn-sm btn-primary" id="btn-confirm-research" ${state.busyAction ? "disabled" : ""}>
                          ${state.taskDetail.status === "awaiting_confirmation" ? "确认开始研究" : "按默认继续"}
                        </button>
                        ${
                          state.taskDetail.status === "awaiting_clarification"
                            ? `<button class="btn btn-sm" id="btn-reply-research" ${state.busyAction ? "disabled" : ""}>发送澄清回复</button>`
                            : ""
                        }
                      </div>
                    </div>`
                  : ""
              }
              ${
                state.taskDetail.saved_path
                  ? `<div class="notice">本地文件路径: <code>${esc(state.taskDetail.saved_path)}</code></div>`
                  : ""
              }
              ${
                state.taskDetail.report_markdown || state.taskDetail.final_message
                  ? `<pre class="pre-box">${esc(state.taskDetail.report_markdown || state.taskDetail.final_message)}</pre>`
                  : `<div class="muted">暂无完整正文输出。</div>`
              }
              ${
                state.taskDetail.diff_stat || state.taskDetail.diff_patch
                  ? `<div class="muted">变更摘要 (${esc((state.taskDetail.changed_files || []).join(", "))})：</div>
                     <pre class="pre-box">${esc((state.taskDetail.diff_stat || "") + "\n\n" + (state.taskDetail.diff_patch || ""))}</pre>`
                  : ""
              }
              ${
                Array.isArray(state.taskDetail.sources) && state.taskDetail.sources.length
                  ? `<div class="links-list">
                      <span class="muted">引用来源 (${state.taskDetail.sources.length})：</span>
                      ${state.taskDetail.sources
                        .slice(0, 12)
                        .map((url) => `<button class="link-btn" data-open-url="${esc(url)}">${esc(url)}</button>`)
                        .join("")}
                    </div>`
                  : ""
              }
              ${
                state.taskDetail.chat_url
                  ? `<div><button class="link-btn" data-open-url="${esc(state.taskDetail.chat_url)}">打开原网页会话: ${esc(state.taskDetail.chat_url)}</button></div>`
                  : ""
              }
            </div>`
          : ""
      }

      <div class="section">
        <div class="section-title">
          <span>浏览器、权限边界与模型偏好</span>
          <button class="btn btn-sm" id="btn-toggle-prefs">${state.prefsOpen ? "收起" : "展开"}</button>
        </div>
        ${
          state.prefsOpen
            ? `<form id="prefs-form" class="prefs-grid">
                <div class="field">
                  <label>专用浏览器引擎</label>
                  <select name="browser">
                    ${["edge", "chrome"].map((b) => `<option value="${b}" ${prefs.browser === b ? "selected" : ""}>${b}</option>`).join("")}
                  </select>
                </div>
                <div class="field">
                  <label>窗口行为（防抢焦点）</label>
                  <select name="window_mode">
                    ${[
                      ["minimized", "minimized（后台最小化推荐）"],
                      ["headless", "headless（完全无头）"],
                      ["normal", "normal（普通窗口）"],
                    ]
                      .map(([val, lbl]) => `<option value="${val}" ${prefs.window_mode === val ? "selected" : ""}>${lbl}</option>`)
                      .join("")}
                  </select>
                </div>
                <div class="field">
                  <label>过程控制模式</label>
                  <select name="execution_control">
                    ${[
                      ["guided", "guided（关键节点先确认）"],
                      ["auto", "auto（流畅直跑）"],
                    ]
                      .map(([val, lbl]) => `<option value="${val}" ${prefs.execution_control === val ? "selected" : ""}>${lbl}</option>`)
                      .join("")}
                  </select>
                </div>
                <div class="field">
                  <label>Codex 权限上限</label>
                  <select name="codex_max_mode">
                    ${["read-only", "worktree-only", "workspace-write"]
                      .map((m) => `<option value="${m}" ${prefs.codex_max_mode === m ? "selected" : ""}>${m}</option>`)
                      .join("")}
                  </select>
                </div>
                <div class="field">
                  <label>工具暴露面（刷新 MCP 生效）</label>
                  <select name="tool_surface">
                    ${[
                      ["full", "full（完整工具集）"],
                      ["compact", "compact（精简高频工具）"],
                    ]
                      .map(([val, lbl]) => `<option value="${val}" ${prefs.tool_surface === val ? "selected" : ""}>${lbl}</option>`)
                      .join("")}
                  </select>
                </div>
                <div class="field"><label>Gemini 默认模型</label><input name="gemini_model" value="${esc(prefs.gemini_model || "")}" placeholder="Pro / Thinking / Fast" /></div>
                <div class="field"><label>ChatGPT 默认模型</label><input name="chatgpt_model" value="${esc(prefs.chatgpt_model || "")}" placeholder="Thinking / Pro / Auto" /></div>
                <div class="field"><label>Codex 默认模型</label><input name="codex_model" value="${esc(prefs.codex_model || "")}" placeholder="留空读 CLI 配置" /></div>
                <div class="field">
                  <label>Codex 推理强度</label>
                  <select name="codex_effort">
                    ${["low", "medium", "high", "xhigh"].map((e) => `<option value="${e}" ${prefs.codex_effort === e ? "selected" : ""}>${e}</option>`).join("")}
                  </select>
                </div>
                <div class="field">
                  <label>Codex 默认模式</label>
                  <select name="codex_default_mode">
                    ${["read-only", "workspace-write"].map((m) => `<option value="${m}" ${prefs.codex_default_mode === m ? "selected" : ""}>${m}</option>`).join("")}
                  </select>
                </div>
                <div class="field" style="display:flex;align-items:flex-end">
                  <button type="submit" class="btn btn-primary btn-sm">保存全局偏好</button>
                </div>
              </form>`
            : ""
        }
      </div>
    </div>
  `;

  root.querySelector("#btn-refresh")?.addEventListener("click", refreshState);
  root.querySelector("#btn-doctor")?.addEventListener("click", runDoctor);
  root.querySelector("#btn-close-doctor")?.addEventListener("click", () => {
    state.doctorOpen = false;
    render();
  });
  root.querySelector("#btn-login-both")?.addEventListener("click", () => openLogin("both"));
  root.querySelectorAll("[data-login]").forEach((el) => el.addEventListener("click", () => openLogin(el.dataset.login)));
  root.querySelectorAll("[data-toggle-provider]").forEach((el) =>
    el.addEventListener("click", () => toggleProvider(el.dataset.toggleProvider))
  );
  root.querySelector("#btn-toggle-control")?.addEventListener("click", () => {
    const cur = state.snapshot?.preferences?.execution_control || "guided";
    const next = cur === "guided" ? "auto" : "guided";
    updatePrefs({ execution_control: next }, `过程控制模式已切换为 ${next}。`);
  });
  root.querySelector("#btn-cycle-window")?.addEventListener("click", () => {
    const order = ["minimized", "headless", "normal"];
    const cur = state.snapshot?.preferences?.window_mode || "minimized";
    const next = order[(order.indexOf(cur) + 1) % order.length];
    updatePrefs({ window_mode: next }, `窗口模式已切换为 ${windowModeLabel(next)}。`);
  });

  root.querySelectorAll("[data-preset]").forEach((el) =>
    el.addEventListener("click", (e) => {
      if (e.target.closest("[data-del-preset]")) return;
      state.selectedPreset = el.dataset.preset;
      const preset = allPresets().find((p) => p.id === state.selectedPreset);
      if (preset && typeof preset.web_search === "boolean") {
        state.overrideWebSearch = preset.web_search;
      }
      render();
    })
  );
  root.querySelectorAll("[data-del-preset]").forEach((el) =>
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      deleteCustomPreset(el.dataset.delPreset);
    })
  );
  root.querySelector("#btn-toggle-preset-editor")?.addEventListener("click", () => {
    state.presetEditorOpen = !state.presetEditorOpen;
    render();
  });
  root.querySelector("#preset-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    saveCustomPreset(e.target);
  });

  root.querySelector("#btn-toggle-bundle")?.addEventListener("click", () => {
    state.bundleOpen = !state.bundleOpen;
    render();
  });
  root.querySelector("#bundle-cwd")?.addEventListener("input", (e) => (state.bundleCwd = e.target.value));
  root.querySelector("#bundle-paths")?.addEventListener("input", (e) => (state.bundlePaths = e.target.value));
  root.querySelector("#bundle-diff")?.addEventListener("change", (e) => (state.bundleGitDiff = e.target.checked));
  root.querySelector("#bundle-redact")?.addEventListener("change", (e) => (state.bundleRedact = e.target.checked));
  root.querySelector("#btn-run-bundle")?.addEventListener("click", runPrepareBundle);

  root.querySelector("#ov-gemini")?.addEventListener("change", (e) => (state.overrideGemini = e.target.checked));
  root.querySelector("#ov-gpt")?.addEventListener("change", (e) => (state.overrideChatGPT = e.target.checked));
  root.querySelector("#ov-search")?.addEventListener("change", (e) => (state.overrideWebSearch = e.target.checked));
  root.querySelector("#ov-confirm")?.addEventListener("change", (e) => (state.overrideConfirmFirst = e.target.checked));
  root.querySelector("#btn-flight-tweaks")?.addEventListener("click", () => {
    state.showFlightTweaks = !state.showFlightTweaks;
    render();
  });
  root.querySelector("#ov-gem-model")?.addEventListener("input", (e) => (state.overrideGeminiModel = e.target.value));
  root.querySelector("#ov-gpt-model")?.addEventListener("input", (e) => (state.overrideChatGPTModel = e.target.value));
  root.querySelector("#topic-input")?.addEventListener("input", (e) => (state.topicInput = e.target.value));

  root.querySelector("#btn-live-compare")?.addEventListener("click", runLiveCompare);
  root.querySelector("#btn-close-compare")?.addEventListener("click", () => {
    state.compareResult = null;
    render();
  });
  root.querySelector("#btn-send-compare")?.addEventListener("click", () => {
    if (state.compareResult?.report_markdown) sendToChat(state.compareResult.report_markdown);
  });
  root.querySelector("#btn-compare-to-codex")?.addEventListener("click", () => {
    if (state.compareResult?.report_markdown) {
      sendToChat(
        `请先向我确认实施范围与测试标准，再使用 codex_run(worktree=true) 落地以下双端对照后的方案：\n\n${state.compareResult.report_markdown}`
      );
    }
  });

  root.querySelector("#btn-send-msg")?.addEventListener("click", () => sendPreset("message"));
  root.querySelector("#btn-attach-ctx")?.addEventListener("click", () => sendPreset("context"));

  root.querySelectorAll("[data-filter]").forEach((el) =>
    el.addEventListener("click", () => {
      state.taskFilter = el.dataset.filter;
      render();
    })
  );
  root.querySelectorAll("[data-task]").forEach((el) =>
    el.addEventListener("click", () => openTaskDetail(el.dataset.task))
  );
  root.querySelectorAll("[data-cancel]").forEach((el) =>
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      cancelTask(el.dataset.cancel);
    })
  );
  root.querySelector("#btn-close-detail")?.addEventListener("click", () => {
    state.selectedTaskId = null;
    state.taskDetail = null;
    render();
  });
  root.querySelector("#btn-detail-to-chat")?.addEventListener("click", () => {
    const content = state.taskDetail?.report_markdown || state.taskDetail?.final_message;
    if (content) sendToChat(content);
  });
  root.querySelector("#clarify-input")?.addEventListener("input", (e) => (state.clarifyInput = e.target.value));
  root.querySelector("#btn-confirm-research")?.addEventListener("click", () =>
    submitResearchReply(state.selectedTaskId, "confirm")
  );
  root.querySelector("#btn-reply-research")?.addEventListener("click", () =>
    submitResearchReply(state.selectedTaskId, "reply")
  );

  root.querySelectorAll("[data-open-url]").forEach((el) =>
    el.addEventListener("click", () => app.openLink({ url: el.dataset.openUrl }))
  );
  root.querySelector("#btn-toggle-prefs")?.addEventListener("click", () => {
    state.prefsOpen = !state.prefsOpen;
    render();
  });
  root.querySelector("#prefs-form")?.addEventListener("submit", (e) => {
    e.preventDefault();
    savePreferences(e.target);
  });
}

async function init() {
  render();
  try {
    await app.connect();
    state.caps = app.getHostCapabilities() || {};
    applyTheme(app.getHostContext());
    if (!state.snapshot) {
      await refreshState();
    }
  } catch (err) {
    state.toast = `MCP App 初始化失败: ${err?.message || err}`;
    render();
  }
}

init();

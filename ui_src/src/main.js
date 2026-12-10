import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";
import { WORKFLOW_MODES } from "./constants.js";
import { clearToast, showToast, state } from "./state.js";
import "./style.css";
import { deriveProviderStates, renderAppHtml, windowModeLabel } from "./views.js";

const app = new App({ name: "Dual AI Workbench", version: "0.3.0" }, {});
let busyTimerId = null;

const PASS_THROUGH_SCHEMA = {
  "~standard": {
    version: 1,
    vendor: "dual-ai-workbench",
    validate: (value) => ({ value }),
  },
  parse: (value) => value,
};

function mapFocusTab(focusTab) {
  const key = String(focusTab || "").trim().toLowerCase();
  if (["tasks", "history", "research", "detail"].includes(key)) return "tasks";
  if (["files", "bundle", "upload"].includes(key)) return "files";
  if (["settings", "prefs", "doctor", "login"].includes(key)) return "settings";
  return "run";
}

function applySnapshot(snapshot) {
  state.snapshot = snapshot;
  if (!state.hasInitializedTab && snapshot?.focus_tab) {
    state.activeTab = mapFocusTab(snapshot.focus_tab);
    state.hasInitializedTab = true;
  }
  if (!state.researchAutoConfirmTouched && snapshot?.preferences?.execution_control) {
    state.researchAutoConfirm = snapshot.preferences.execution_control === "auto";
  }
}

function applyTheme(ctx) {
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
}

app.ontoolinput = () => render();
app.ontoolresult = (result) => {
  if (result?.structuredContent && typeof result.structuredContent === "object") {
    applySnapshot(result.structuredContent);
  }
  render();
};
app.onhostcontextchanged = (ctx) => applyTheme(ctx);

function stopBusyTimer() {
  if (busyTimerId !== null) {
    clearInterval(busyTimerId);
    busyTimerId = null;
  }
}

function startBusy(action, toastMsg = "") {
  stopBusyTimer();
  state.busyAction = action;
  state.busyStartedAt = Date.now();
  state.elapsedSeconds = 0;
  if (toastMsg) showToast(toastMsg, "info");
  busyTimerId = window.setInterval(() => {
    state.elapsedSeconds = Math.max(0, Math.floor((Date.now() - state.busyStartedAt) / 1000));
    const runBtn = document.querySelector("#btn-run-primary span:last-child");
    if (state.busyAction === "run" && runBtn) {
      runBtn.textContent = `后台静默执行中 · ${state.elapsedSeconds}s`;
    }
    const upBtn = document.querySelector("#btn-upload-bundle span:last-child");
    if (state.busyAction === "upload" && upBtn) {
      upBtn.textContent = `正在静默上传并提问 · ${state.elapsedSeconds}s`;
    }
  }, 1000);
  render();
}

function finishBusy() {
  stopBusyTimer();
  state.busyAction = "";
  state.elapsedSeconds = 0;
}

async function copyText(text, successMsg = "已复制到剪贴板。") {
  const value = String(text ?? "");
  if (!value) return false;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value);
      showToast(successMsg, "ok");
      render();
      return true;
    }
  } catch {
    // Fall back to execCommand below inside sandboxed iframe
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = value;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    showToast(ok ? successMsg : "当前环境不允许写入剪贴板，请手动复制。", ok ? "ok" : "warn");
  } catch {
    showToast("当前环境不允许写入剪贴板，请手动复制。", "warn");
  }
  render();
  return true;
}

function toFileUri(rawPath) {
  const normalized = String(rawPath || "").replace(/\\/g, "/");
  if (/^[a-zA-Z]:\//.test(normalized)) {
    return encodeURI(`file:///${normalized}`);
  }
  if (normalized.startsWith("/")) {
    return encodeURI(`file://${normalized}`);
  }
  return encodeURI(`file:///${normalized}`);
}

async function openFileInSidePane(filePath) {
  if (!filePath) return;
  try {
    const res = await app.request(
      {
        method: "com.google.antigravity/toggle-aux-pane",
        params: { tabType: "fileView", uri: toFileUri(filePath) },
      },
      PASS_THROUGH_SCHEMA
    );
    if (res?.isError) {
      await copyText(filePath, "当前视图不支持直开编辑器标签页，已复制文件路径。");
    }
  } catch {
    await copyText(filePath, "已复制文件路径，可在编辑器 Ctrl+P 快速打开。");
  }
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

async function refreshState(silent = false) {
  if (!silent) {
    state.busyAction = "refresh";
    render();
  }
  try {
    const snap = await callApp("app_get_state");
    applySnapshot(snap);
    if (!silent) showToast("已刷新最新状态与任务列表。", "ok");
  } catch (err) {
    showToast(`刷新失败: ${err?.message || err}`, "err");
  } finally {
    if (!silent) state.busyAction = "";
    render();
  }
}

async function runDoctor() {
  state.activeTab = "settings";
  state.doctorOpen = true;
  state.busyAction = "doctor";
  render();
  try {
    state.doctorData = await callApp("app_doctor");
    showToast(
      state.doctorData.ready
        ? "环境体检通过，三端均已就绪。"
        : `体检发现 ${(state.doctorData.warnings || []).length} 项提醒，请在设置页查看。`,
      state.doctorData.ready ? "ok" : "warn"
    );
  } catch (err) {
    showToast(`体检失败: ${err?.message || err}`, "err");
  } finally {
    state.busyAction = "";
    render();
  }
}

async function openLogin(provider) {
  state.busyAction = `login-${provider}`;
  showToast("正在拉起专用浏览器登录窗口…", "info");
  render();
  try {
    const data = await callApp("app_open_login", { provider });
    showToast(data.error || data.message || "请在弹出的专用浏览器中完成登录，完成后点击「刷新」。", data.error ? "warn" : "info");
    await refreshState(true);
  } catch (err) {
    showToast(`打开登录窗失败: ${err?.message || err}`, "err");
  } finally {
    state.busyAction = "";
    render();
  }
}

async function updatePrefs(updates, okMsg) {
  try {
    const data = await callApp("app_save_preferences", updates);
    if (data.error) {
      showToast(data.error, "err");
    } else if (data.snapshot) {
      applySnapshot(data.snapshot);
      showToast(okMsg || "设置已保存。", "ok");
    } else if (data.preferences && state.snapshot) {
      state.snapshot.preferences = data.preferences;
      showToast(okMsg || "设置已保存。", "ok");
    }
  } catch (err) {
    showToast(`保存失败: ${err?.message || err}`, "err");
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

async function openTaskDetail(taskId, switchTab = false) {
  if (switchTab) state.activeTab = "tasks";
  state.selectedTaskId = taskId;
  state.taskDetail = null;
  state.clarifyInput = "";
  state.codexResumeInput = "";
  state.codexResumeMode = "";
  render();
  try {
    state.taskDetail = await callApp("app_get_task_detail", { task_id: taskId });
  } catch (err) {
    state.taskDetail = { error: String(err) };
  }
  render();
}

async function pollTask(taskId) {
  if (!taskId) return;
  state.busyAction = "poll";
  render();
  try {
    const res = await callApp("app_poll_task", { task_id: taskId, wait_seconds: 3 });
    if (res?.error && !res.job_id) {
      showToast(res.error, "warn");
    } else {
      state.taskDetail = res;
      await refreshState(true);
      showToast(`任务状态：${res.status || "已更新"}`, res.status === "failed" ? "err" : "ok");
    }
  } catch (err) {
    showToast(`查询进度失败: ${err?.message || err}`, "err");
  } finally {
    state.busyAction = "";
    render();
  }
}

async function cancelTask(taskId) {
  if (!taskId) return;
  state.busyAction = "cancel";
  render();
  try {
    const res = await callApp("app_cancel_task", { task_id: taskId });
    showToast(res.error || "已发送取消指令。", res.error ? "warn" : "ok");
    await refreshState(true);
    if (state.selectedTaskId === taskId) {
      await openTaskDetail(taskId, false);
    }
  } catch (err) {
    showToast(`取消失败: ${err?.message || err}`, "err");
  } finally {
    state.busyAction = "";
    render();
  }
}

async function submitResearchReply(jobId, mode) {
  if (!jobId) return;
  state.busyAction = `research-${jobId}`;
  render();
  try {
    const reply = state.clarifyInput.trim();
    const res =
      mode === "confirm"
        ? await callApp("app_confirm_research", { job_id: jobId, note: reply || null })
        : await callApp("app_reply_research", { job_id: jobId, reply });
    if (res.error && res.status === "blocked") {
      showToast(res.error, "err");
    } else {
      showToast(res.error || `研究已推进 (${res.status || "running"})`, res.error ? "warn" : "ok");
    }
    await refreshState(true);
    await openTaskDetail(jobId, false);
  } catch (err) {
    showToast(`提交失败: ${err?.message || err}`, "err");
  } finally {
    state.busyAction = "";
    render();
  }
}

async function submitCodexResume(jobId) {
  const prompt = state.codexResumeInput.trim();
  if (!prompt) {
    showToast("请输入要继续追问或执行的指令。", "warn");
    render();
    return;
  }
  state.busyAction = "resume";
  render();
  try {
    const res = await callApp("app_resume_codex", {
      task_id_or_thread_id: jobId,
      prompt,
      mode: state.codexResumeMode || null,
      effort: state.overrideCodexEffort || null,
      wait_seconds: 15,
    });
    if (res.error && !res.job_id) {
      showToast(res.error, "err");
    } else {
      state.codexResumeInput = "";
      showToast(res.error || `已恢复 Codex 会话 (${res.status || "running"})`, res.error ? "warn" : "ok");
      await refreshState(true);
      await openTaskDetail(res.job_id || jobId, false);
    }
  } catch (err) {
    showToast(`恢复会话失败: ${err?.message || err}`, "err");
  } finally {
    state.busyAction = "";
    render();
  }
}

function getSelectedCustomPreset() {
  if (!state.selectedCustomPresetId) return null;
  return (state.snapshot?.preferences?.custom_presets || []).find((p) => p.id === state.selectedCustomPresetId) || null;
}

async function runPrimaryAction() {
  const mode = state.workflowMode;
  const preset = getSelectedCustomPreset();
  const rawTopic = state.topicInput.trim();
  const combinedTopic = preset
    ? rawTopic
      ? `${preset.prompt}\n\n主题/上下文：\n${rawTopic}`
      : preset.prompt
    : rawTopic;

  if (!combinedTopic) {
    showToast("请先输入任务主题或执行指令。", "warn");
    render();
    return;
  }

  const gptThinking =
    state.overrideChatGPTThinking === "true" ? true : state.overrideChatGPTThinking === "false" ? false : null;

  if (mode === "deep_research") {
    startBusy("run", `正在后台启动 ${state.researchProvider === "chatgpt" ? "ChatGPT" : "Gemini"} Deep Research…`);
    try {
      const res = await callApp("app_start_research", {
        provider: state.researchProvider,
        topic: combinedTopic,
        auto_confirm: Boolean(state.researchAutoConfirm),
        wait_seconds: 12,
      });
      state.runResult = res;
      await refreshState(true);
      if (res.error && res.status === "blocked") {
        showToast(res.error, "err");
      } else if (res.status === "awaiting_confirmation" || res.status === "awaiting_clarification") {
        showToast("已生成研究计划/澄清问题，请确认后继续。", "warn");
      } else if (res.error) {
        showToast(res.error, "warn");
      } else {
        showToast(`深度研究已提交 (${res.status || "running"})`, "ok");
      }
    } catch (err) {
      showToast(`启动深度研究失败: ${err?.message || err}`, "err");
    } finally {
      finishBusy();
      render();
    }
    return;
  }

  if (mode === "codex") {
    const cwd = state.codexCwd.trim();
    if (!cwd) {
      showToast("请填写工作目录的绝对路径。", "warn");
      render();
      return;
    }
    const worktree = state.codexScope === "worktree";
    const codexMode = state.codexScope === "read-only" ? "read-only" : "workspace-write";
    startBusy("run", "正在运行 Codex CLI…");
    try {
      const res = await callApp("app_run_codex", {
        prompt: combinedTopic,
        cwd,
        mode: codexMode,
        model: state.overrideCodexModel.trim() || null,
        effort: state.overrideCodexEffort || null,
        worktree,
        wait_seconds: 15,
      });
      state.runResult = res;
      await refreshState(true);
      showToast(
        res.error || (res.status === "complete" ? "Codex 执行完成。" : `Codex 状态：${res.status || "running"}`),
        res.error ? "err" : "ok"
      );
    } catch (err) {
      showToast(`Codex 执行失败: ${err?.message || err}`, "err");
    } finally {
      finishBusy();
      render();
    }
    return;
  }

  const groundCwd = state.useGrounding ? state.groundCwd.trim() : "";
  if (state.useGrounding && !groundCwd) {
    showToast("已勾选附带仓库摘要，请填写本地仓库绝对路径。", "warn");
    render();
    return;
  }

  startBusy("run", "正在后台静默执行双端协作…");
  try {
    const extended = mode !== "compare" || Boolean(groundCwd);
    const common = {
      topic: combinedTopic,
      web_search: state.overrideWebSearch,
      gemini_model: state.overrideGeminiModel.trim() || null,
      gemini_thinking_level: state.overrideGeminiThinking || null,
      chatgpt_model: state.overrideChatGPTModel.trim() || null,
    };
    const res = extended
      ? await callApp("app_run_collaborate", {
          ...common,
          mode,
          ground_cwd: groundCwd || null,
          chatgpt_thinking: gptThinking,
          codex_model: state.overrideCodexModel.trim() || null,
          codex_effort: state.overrideCodexEffort || null,
        })
      : await callApp("app_run_compare", {
          ...common,
          use_gemini: state.overrideGemini,
          use_chatgpt: state.overrideChatGPT,
          thinking: gptThinking,
          gemini_gem: preset?.gemini_gem || null,
          chatgpt_custom: preset?.chatgpt_custom || null,
        });
    state.runResult = res;
    state.runResultTab = "report";
    if (res.report_markdown || res.job_id) {
      await refreshState(true);
    }
    showToast(
      res.error || (res.status === "complete" ? "协作已完成并记录。" : res.message || "请查看下方结果。"),
      res.error ? (res.status === "partial" ? "warn" : "err") : "ok"
    );
  } catch (err) {
    showToast(`协作失败: ${err?.message || err}`, "err");
  } finally {
    finishBusy();
    render();
  }
}

async function sendToChat(text) {
  try {
    await app.sendMessage({ role: "user", content: [{ type: "text", text }] });
    showToast("已发送到当前对话。", "ok");
  } catch (err) {
    showToast(`发送失败: ${err?.message || err}`, "err");
  }
  render();
}

async function sendPresetToAgent(actionType) {
  const mode = state.workflowMode;
  const preset = getSelectedCustomPreset();
  const topic = state.topicInput.trim();
  const controlMode = state.snapshot?.preferences?.execution_control || "guided";
  const controlNote =
    controlMode === "guided"
      ? "请先向我确认执行范围、权限与关键参数后再实质运行（Guided 模式）"
      : "请按当前已选参数流畅执行，同时严格遵守本地安全拦截";

  const flags = [
    `use_gemini=${state.overrideGemini}`,
    `use_chatgpt=${state.overrideChatGPT}`,
    `web_search=${state.overrideWebSearch}`,
    state.overrideGeminiModel.trim() ? `gemini_model=${state.overrideGeminiModel.trim()}` : null,
    state.overrideGeminiThinking ? `gemini_thinking_level=${state.overrideGeminiThinking}` : null,
    state.overrideChatGPTModel.trim() ? `chatgpt_model=${state.overrideChatGPTModel.trim()}` : null,
    state.overrideChatGPTThinking ? `chatgpt_thinking=${state.overrideChatGPTThinking}` : null,
    state.overrideCodexModel.trim() ? `codex_model=${state.overrideCodexModel.trim()}` : null,
    state.overrideCodexEffort ? `codex_effort=${state.overrideCodexEffort}` : null,
    preset?.gemini_gem ? `gemini_gem=${preset.gemini_gem}` : null,
    preset?.chatgpt_custom ? `chatgpt_custom=${preset.chatgpt_custom}` : null,
  ]
    .filter(Boolean)
    .join(", ");

  let prompt = "";
  if (mode === "codex") {
    const cwdLine = state.codexCwd.trim() ? `，目标目录为 ${state.codexCwd.trim()}` : "";
    const worktreeFlag = state.codexScope === "worktree" ? ", worktree=true" : "";
    const modeArg = state.codexScope === "read-only" ? "read-only" : "workspace-write";
    prompt = `请调用 dual-ai-workbench 的 codex_run(mode="${modeArg}"${worktreeFlag})（${controlNote}${cwdLine}；参数：${flags}）：\n\n${topic || "（请按当前任务目标执行）"}`;
  } else if (mode === "compare") {
    const base = preset ? `${preset.prompt}\n\n` : "";
    prompt = `${base}请使用 dual-search 协同技能：调用 workbench_compare（${flags}）并行检索 Gemini Web 与 ChatGPT Web，并给出共识、独有信源与冲突分析：\n\n${topic || "（请结合当前对话上下文主题）"}`;
  } else {
    const groundNote = state.useGrounding && state.groundCwd.trim() ? `，ground_cwd="${state.groundCwd.trim()}"` : "";
    prompt = `请调用 dual-ai-workbench 的 workbench_collaborate(mode="${mode}"${groundNote}, ${flags})（${controlNote}）：\n\n${topic || "（请结合当前对话目标）"}`;
  }

  if (actionType === "message") {
    await sendToChat(prompt);
    return;
  }
  try {
    const modeObj = WORKFLOW_MODES.find((m) => m.id === mode);
    await app.updateModelContext({
      content: [
        {
          type: "text",
          text: prompt,
          _meta: { "com.google.antigravity/ui": { label: `工作台: ${preset?.label || modeObj?.label || mode}` } },
        },
      ],
    });
    showToast("已附加工作台指令胶囊到下条消息。", "ok");
  } catch (err) {
    showToast(`附加失败: ${err?.message || err}`, "err");
  }
  render();
}

async function resolveApproval(approvalId, decision) {
  state.busyAction = "approval";
  render();
  try {
    const res = await callApp("app_resolve_approval", { approval_id: approvalId, decision });
    if (res.error) throw new Error(res.error);
    if (state.snapshot?.pending_approvals) {
      state.snapshot.pending_approvals = state.snapshot.pending_approvals.filter((a) => a.approval_id !== approvalId);
    }
    if (decision === "approve") {
      state.recentApproval = { approval_id: approvalId };
      showToast(`已批准授权 (${approvalId.slice(0, 8)})。`, "ok");
    } else {
      showToast("已拒绝此次操作。", "info");
    }
  } catch (err) {
    showToast(`审批失败: ${err.message}`, "err");
  } finally {
    state.busyAction = "";
    render();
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
      staged: state.bundleStagedOnly,
      redact: state.bundleRedact,
    });
    state.bundleResult = res;
    if (res.status === "blocked_by_secrets") {
      showToast(`检测到 ${(res.secrets_found || []).length} 处敏感凭据，已安全拦截。`, "warn");
    } else if (res.bundle_path) {
      showToast(`扫描完成，已打包 (${res.total_bytes} bytes)，可进行第 2 步上传。`, "ok");
    } else {
      showToast(res.error || "扫描完成。", res.error ? "err" : "info");
    }
  } catch (err) {
    showToast(`扫描打包失败: ${err?.message || err}`, "err");
  } finally {
    state.busyAction = "";
    render();
  }
}

async function runUploadBundle() {
  const prompt = state.bundleUploadPrompt.trim();
  if (!prompt) {
    showToast("请先输入想对上传代码提出的分析问题。", "warn");
    render();
    return;
  }
  const paths = state.bundlePaths
    .split(/\r?\n|,/)
    .map((s) => s.trim())
    .filter(Boolean);
  startBusy("upload", "正在后台静默上传打包文件并等待分析…");
  try {
    const res = await callApp("app_upload_bundle", {
      prompt,
      target: state.bundleUploadTarget,
      cwd: state.bundleCwd.trim() || null,
      paths: paths.length ? paths : null,
      include_git_diff: state.bundleGitDiff,
      staged: state.bundleStagedOnly,
      redact: state.bundleRedact,
      timeout_seconds: 240,
    });
    state.bundleUploadResult = res;
    await refreshState(true);
    showToast(
      res.error || (res.status === "complete" ? "已上传并收到分析回复。" : `状态：${res.status}`),
      res.status === "complete" ? "ok" : res.status === "partial" ? "warn" : "err"
    );
  } catch (err) {
    showToast(`上传失败: ${err?.message || err}`, "err");
  } finally {
    finishBusy();
    render();
  }
}

async function manageHistory(args) {
  state.busyAction = "history";
  state.historyConfirm = false;
  render();
  try {
    const res = await callApp("app_manage_history", args);
    if (res.error) throw new Error(res.error);
    if (args.action === "clear") {
      state.selectedTaskId = null;
      state.taskDetail = null;
      await refreshState(true);
      showToast(`已清理 ${res.removed} 条记录，保留 ${res.remaining} 条（进行中任务与本地文件未删除）。`, "ok");
    } else {
      showToast(`已导出 ${res.count} 条记录至：${res.path}`, "ok");
    }
  } catch (err) {
    showToast(`历史操作失败: ${err.message}`, "err");
  } finally {
    state.busyAction = "";
    render();
  }
}

async function managePresets(action, file) {
  try {
    if (action === "import" && (!file || file.size > 2_100_000)) {
      throw new Error("请选择不超过 2.1 MB 的 JSON 文件。");
    }
    const args = action === "import" ? { action, content: await file.text() } : { action };
    const res = await callApp("app_manage_presets", args);
    if (res.error) throw new Error(res.error);
    if (action === "import") {
      state.snapshot.preferences = res.preferences;
      if (state.selectedCustomPresetId && !res.preferences.custom_presets.some((p) => p.id === state.selectedCustomPresetId)) {
        state.selectedCustomPresetId = null;
      }
      state.presetExport = null;
      showToast(`已导入 ${res.preferences.custom_presets.length} 个自定义预设。`, "ok");
    } else {
      state.presetExport = res.content;
      showToast("已生成预设 JSON，可复制或保存。", "ok");
      if (state.caps?.downloadFile) {
        const result = await app.downloadFile({
          contents: [
            {
              type: "resource",
              resource: { uri: "file:///workbench-presets.json", mimeType: "application/json", text: res.content },
            },
          ],
        });
        if (!result?.isError) showToast("已导出自定义预设文件。", "ok");
      }
    }
  } catch (err) {
    showToast(`预设操作失败: ${err.message}`, "err");
  }
  render();
}

async function saveCustomPreset(form) {
  const label = form.label.value.trim();
  const prompt = form.prompt.value.trim();
  if (!label || !prompt) {
    showToast("预设名称与核心模板均不能为空。", "warn");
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
  await updatePrefs({ custom_presets: existing }, `已新增自定义预设「${label}」。`);
  state.presetEditorOpen = false;
  render();
}

async function deleteCustomPreset(id) {
  const next = (state.snapshot?.preferences?.custom_presets || []).filter((p) => p.id !== id);
  if (state.selectedCustomPresetId === id) state.selectedCustomPresetId = null;
  await updatePrefs({ custom_presets: next }, "已删除自定义预设。");
}

async function applyFlightAsDefault() {
  const updates = {
    gemini_model: state.overrideGeminiModel.trim(),
    gemini_thinking_level: state.overrideGeminiThinking || "",
    chatgpt_model: state.overrideChatGPTModel.trim(),
    chatgpt_thinking: state.overrideChatGPTThinking || "auto",
    codex_model: state.overrideCodexModel.trim(),
  };
  if (state.overrideCodexEffort) updates.codex_effort = state.overrideCodexEffort;
  await updatePrefs(updates, "已将当前所选模型与推理强度设为全局默认。");
}

function syncEmptyCwd(val) {
  if (!val) return;
  if (!state.groundCwd) state.groundCwd = val;
  if (!state.codexCwd) state.codexCwd = val;
  if (!state.bundleCwd) state.bundleCwd = val;
}

function render() {
  const root = document.getElementById("app");
  if (!root) return;
  root.innerHTML = renderAppHtml();
}

function wireEvents() {
  const root = document.getElementById("app");
  if (!root) return;

  root.addEventListener("click", (e) => {
    const target = e.target;
    if (!(target instanceof Element)) return;

    const copyBtn = target.closest("[data-copy-text]");
    if (copyBtn) {
      copyText(copyBtn.dataset.copyText || "");
      return;
    }

    const openUrlBtn = target.closest("[data-open-url]");
    if (openUrlBtn) {
      const url = openUrlBtn.dataset.openUrl;
      if (url) {
        try {
          app.openLink({ url });
        } catch {
          copyText(url, "已复制链接。");
        }
      }
      return;
    }

    const tabBtn = target.closest("[data-tab]");
    if (tabBtn) {
      state.activeTab = tabBtn.dataset.tab;
      render();
      return;
    }

    const pillBtn = target.closest("[data-pill-provider]");
    if (pillBtn) {
      state.activeTab = "settings";
      render();
      return;
    }

    if (target.closest("#btn-header-refresh")) {
      refreshState(false);
      return;
    }
    if (target.closest("#btn-header-doctor") || target.closest("#btn-settings-doctor")) {
      runDoctor();
      return;
    }
    if (target.closest("#btn-close-doctor")) {
      state.doctorOpen = false;
      render();
      return;
    }
    if (target.closest("#btn-dismiss-toast")) {
      clearToast();
      render();
      return;
    }
    if (target.closest("#btn-onboarding-dismiss")) {
      state.onboardingDismissed = true;
      render();
      return;
    }
    if (target.closest("#btn-onboarding-login")) {
      openLogin("both");
      return;
    }

    const approvalBtn = target.closest("[data-approval-id]");
    if (approvalBtn) {
      resolveApproval(approvalBtn.dataset.approvalId, approvalBtn.dataset.decision);
      return;
    }
    if (target.closest("#btn-post-approval-notify") && state.recentApproval) {
      const id = state.recentApproval.approval_id;
      state.recentApproval = null;
      sendToChat(`我已批准执行，请使用原参数和 approval_id="${id}" 继续完成该操作。`);
      return;
    }
    if (target.closest("#btn-post-approval-copy") && state.recentApproval) {
      copyText(state.recentApproval.approval_id, `已复制 approval_id: ${state.recentApproval.approval_id}`);
      return;
    }
    if (target.closest("#btn-post-approval-dismiss")) {
      state.recentApproval = null;
      render();
      return;
    }

    const modeBtn = target.closest("[data-mode]");
    if (modeBtn) {
      state.workflowMode = modeBtn.dataset.mode;
      render();
      return;
    }

    const customPresetBtn = target.closest("[data-custom-preset]");
    if (customPresetBtn) {
      const id = customPresetBtn.dataset.customPreset;
      state.selectedCustomPresetId = state.selectedCustomPresetId === id ? null : id;
      const preset = getSelectedCustomPreset();
      if (preset) {
        if (typeof preset.web_search === "boolean") state.overrideWebSearch = preset.web_search;
        if (Array.isArray(preset.providers)) {
          state.overrideGemini = preset.providers.includes("gemini");
          state.overrideChatGPT = preset.providers.includes("chatgpt");
          if (preset.providers.length === 1 && preset.providers[0] === "codex") {
            state.workflowMode = "codex";
          } else {
            state.workflowMode = "compare";
          }
        }
        showToast(`已套用模板「${preset.label}」（再次点击可取消）。`, "info");
      }
      render();
      return;
    }

    const useCustomBtn = target.closest("[data-use-custom-preset]");
    if (useCustomBtn) {
      const id = useCustomBtn.dataset.useCustomPreset;
      state.selectedCustomPresetId = id;
      state.activeTab = "run";
      const preset = getSelectedCustomPreset();
      if (preset && typeof preset.web_search === "boolean") state.overrideWebSearch = preset.web_search;
      state.workflowMode = "compare";
      showToast(`已切换至发起协作并套用「${preset?.label || id}」。`, "ok");
      render();
      return;
    }

    if (target.closest("#btn-goto-presets")) {
      state.activeTab = "settings";
      state.presetEditorOpen = true;
      render();
      document.querySelector("#custom-presets-section")?.scrollIntoView({ behavior: "smooth" });
      return;
    }

    const compareTargetBtn = target.closest("[data-compare-target]");
    if (compareTargetBtn) {
      const v = compareTargetBtn.dataset.compareTarget;
      state.overrideGemini = v === "both" || v === "gemini";
      state.overrideChatGPT = v === "both" || v === "chatgpt";
      render();
      return;
    }

    const researchTargetBtn = target.closest("[data-research-provider]");
    if (researchTargetBtn) {
      state.researchProvider = researchTargetBtn.dataset.researchProvider;
      render();
      return;
    }

    const codexScopeBtn = target.closest("[data-codex-scope]");
    if (codexScopeBtn && !codexScopeBtn.disabled) {
      state.codexScope = codexScopeBtn.dataset.codexScope;
      render();
      return;
    }

    if (target.closest("#btn-toggle-models")) {
      state.modelDrawerOpen = !state.modelDrawerOpen;
      render();
      return;
    }
    if (target.closest("#btn-save-flight-default")) {
      applyFlightAsDefault();
      return;
    }
    if (target.closest("#btn-run-primary")) {
      runPrimaryAction();
      return;
    }
    if (target.closest("#btn-send-msg")) {
      sendPresetToAgent("message");
      return;
    }
    if (target.closest("#btn-attach-ctx")) {
      sendPresetToAgent("context");
      return;
    }

    const resultTabBtn = target.closest("[data-result-tab]");
    if (resultTabBtn) {
      state.runResultTab = resultTabBtn.dataset.resultTab;
      render();
      return;
    }
    if (target.closest("#btn-close-result")) {
      state.runResult = null;
      render();
      return;
    }
    if (target.closest("#btn-copy-result") && state.runResult) {
      const text =
        state.runResult.report_markdown ||
        state.runResult.final_message ||
        state.runResult.gemini?.response ||
        state.runResult.chatgpt?.response ||
        "";
      copyText(text, "已复制协作输出。");
      return;
    }
    if (target.closest("#btn-send-result") && state.runResult) {
      const text =
        state.runResult.report_markdown ||
        state.runResult.final_message ||
        state.runResult.gemini?.response ||
        state.runResult.chatgpt?.response;
      if (text) sendToChat(text);
      return;
    }
    if (target.closest("#btn-result-to-codex") && state.runResult?.report_markdown) {
      sendToChat(
        `请先向我确认实施范围与测试标准，再使用 codex_run(worktree=true) 落地以下方案：\n\n${state.runResult.report_markdown}`
      );
      return;
    }
    const gotoTaskBtn = target.closest("[data-goto-task]");
    if (gotoTaskBtn) {
      openTaskDetail(gotoTaskBtn.dataset.gotoTask, true);
      return;
    }

    // Tasks tab handlers
    const filterBtn = target.closest("[data-filter]");
    if (filterBtn) {
      state.taskFilter = filterBtn.dataset.filter;
      render();
      return;
    }
    if (target.closest("#btn-toggle-history")) {
      state.historyOpen = !state.historyOpen;
      state.historyConfirm = false;
      render();
      return;
    }
    const exportHistBtn = target.closest("[data-export-history]");
    if (exportHistBtn && !state.busyAction) {
      const single = document.querySelector("#history-single")?.checked;
      manageHistory({
        action: "export",
        format: exportHistBtn.dataset.exportHistory,
        task_id: single ? state.selectedTaskId : null,
      });
      return;
    }
    if (target.closest("#btn-clear-history") && state.historyConfirm && !state.busyAction) {
      const daysInput = document.querySelector("#history-days");
      if (!daysInput || daysInput.reportValidity()) {
        manageHistory({
          action: "clear",
          keep_active: true,
          older_than_days: state.historyDays === "" ? null : Number(state.historyDays),
        });
      }
      return;
    }

    const cancelBtn = target.closest("[data-cancel]");
    if (cancelBtn) {
      e.stopPropagation();
      cancelTask(cancelBtn.dataset.cancel);
      return;
    }
    const taskRow = target.closest("[data-task]");
    if (taskRow) {
      openTaskDetail(taskRow.dataset.task, false);
      return;
    }
    if (target.closest("#btn-back-tasks")) {
      state.selectedTaskId = null;
      state.taskDetail = null;
      render();
      return;
    }
    if (target.closest("#btn-poll-task") && state.selectedTaskId) {
      pollTask(state.selectedTaskId);
      return;
    }
    if (target.closest("#btn-detail-cancel") && state.selectedTaskId) {
      cancelTask(state.selectedTaskId);
      return;
    }
    if (target.closest("#btn-detail-copy") && state.taskDetail) {
      const text = state.taskDetail.report_markdown || state.taskDetail.final_message || "";
      copyText(text, "已复制任务报告。");
      return;
    }
    if (target.closest("#btn-detail-to-chat") && state.taskDetail) {
      const text = state.taskDetail.report_markdown || state.taskDetail.final_message;
      if (text) sendToChat(text);
      return;
    }
    if (target.closest("#btn-confirm-research") && state.selectedTaskId) {
      submitResearchReply(state.selectedTaskId, "confirm");
      return;
    }
    if (target.closest("#btn-reply-research") && state.selectedTaskId) {
      submitResearchReply(state.selectedTaskId, "reply");
      return;
    }
    if (target.closest("#btn-open-saved-file") && state.taskDetail?.saved_path) {
      openFileInSidePane(state.taskDetail.saved_path);
      return;
    }
    if (target.closest("#btn-copy-saved-path") && state.taskDetail?.saved_path) {
      copyText(state.taskDetail.saved_path, "已复制本地文件路径。");
      return;
    }
    if (target.closest("#btn-codex-resume") && state.selectedTaskId) {
      submitCodexResume(state.selectedTaskId);
      return;
    }

    // Files tab handlers
    if (target.closest("#btn-run-bundle")) {
      runPrepareBundle();
      return;
    }
    if (target.closest("#btn-retry-redact")) {
      state.bundleRedact = true;
      runPrepareBundle();
      return;
    }
    const uploadTargetBtn = target.closest("[data-upload-target]");
    if (uploadTargetBtn && !uploadTargetBtn.disabled) {
      state.bundleUploadTarget = uploadTargetBtn.dataset.uploadTarget;
      render();
      return;
    }
    if (target.closest("#btn-upload-bundle")) {
      runUploadBundle();
      return;
    }
    if (target.closest("#btn-send-bundle-chat") && state.bundleResult?.bundle_path) {
      sendToChat(
        `我已在工作台生成安全打包文件：\`${state.bundleResult.bundle_path}\`（共 ${state.bundleResult.total_bytes} bytes）。请结合需求审查或上传分析：\n\n${state.bundleUploadPrompt.trim()}`
      );
      return;
    }

    // Settings tab handlers
    const toggleProvBtn = target.closest("[data-toggle-provider]");
    if (toggleProvBtn) {
      toggleProvider(toggleProvBtn.dataset.toggleProvider);
      return;
    }
    const loginBtn = target.closest("[data-login]");
    if (loginBtn) {
      openLogin(loginBtn.dataset.login);
      return;
    }
    if (target.closest("#btn-toggle-preset-editor")) {
      state.presetEditorOpen = !state.presetEditorOpen;
      render();
      return;
    }
    const delPresetBtn = target.closest("[data-del-preset]");
    if (delPresetBtn) {
      deleteCustomPreset(delPresetBtn.dataset.delPreset);
      return;
    }
    if (target.closest("#btn-preset-json")) {
      state.presetJsonOpen = !state.presetJsonOpen;
      render();
      return;
    }
    if (target.closest("#btn-import-presets")) {
      const fileInput = document.querySelector("#preset-file");
      managePresets("import", fileInput?.files?.[0]);
      return;
    }
    if (target.closest("#btn-export-presets")) {
      managePresets("export");
      return;
    }
    if (target.closest("#btn-copy-preset-export") && state.presetExport !== null) {
      copyText(state.presetExport, "已复制全部自定义预设 JSON。");
    }
  });

  root.addEventListener("input", (e) => {
    const el = e.target;
    if (!(el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement)) return;

    switch (el.id) {
      case "topic-input":
        state.topicInput = el.value;
        break;
      case "ground-cwd":
        state.groundCwd = el.value;
        syncEmptyCwd(el.value.trim());
        break;
      case "codex-cwd":
        state.codexCwd = el.value;
        syncEmptyCwd(el.value.trim());
        break;
      case "clarify-input":
        state.clarifyInput = el.value;
        break;
      case "codex-resume-input":
        state.codexResumeInput = el.value;
        break;
      case "bundle-cwd":
        state.bundleCwd = el.value;
        syncEmptyCwd(el.value.trim());
        break;
      case "bundle-paths":
        state.bundlePaths = el.value;
        break;
      case "bundle-upload-prompt":
        state.bundleUploadPrompt = el.value;
        break;
      case "history-days":
        state.historyDays = el.value;
        state.historyConfirm = false;
        {
          const cb = document.querySelector("#history-confirm");
          const btn = document.querySelector("#btn-clear-history");
          if (cb) cb.checked = false;
          if (btn) btn.disabled = true;
        }
        break;
      case "ov-gem-model":
        state.overrideGeminiModel = el.value;
        break;
      case "ov-gpt-model":
        state.overrideChatGPTModel = el.value;
        break;
      case "ov-codex-model":
        state.overrideCodexModel = el.value;
        break;
      default:
        break;
    }
  });

  root.addEventListener("change", (e) => {
    const el = e.target;
    if (!(el instanceof HTMLElement)) return;

    if (el.matches("[data-picker-sel]")) {
      const sel = el;
      const key = sel.dataset.pickerSel;
      const stack = sel.closest(".picker-stack");
      const input = stack?.querySelector("[data-picker-input]");
      if (sel.value === "__custom__") {
        if (input) {
          input.classList.remove("is-hidden");
          input.focus();
        }
        return;
      }
      if (input) {
        input.value = sel.value;
        input.classList.add("is-hidden");
      }
      if (key === "ov-gem-model") {
        state.overrideGeminiModel = sel.value;
        render();
      } else if (key === "ov-gpt-model") {
        state.overrideChatGPTModel = sel.value;
        render();
      } else if (key === "ov-codex-model") {
        state.overrideCodexModel = sel.value;
        render();
      }
      return;
    }

    switch (el.id) {
      case "ov-search":
        state.overrideWebSearch = el.checked;
        render();
        break;
      case "use-grounding":
        state.useGrounding = el.checked;
        render();
        break;
      case "research-auto-confirm":
        state.researchAutoConfirm = el.checked;
        state.researchAutoConfirmTouched = true;
        render();
        break;
      case "ov-gem-thinking":
        state.overrideGeminiThinking = el.value;
        render();
        break;
      case "ov-gpt-thinking":
        state.overrideChatGPTThinking = el.value;
        render();
        break;
      case "ov-codex-effort":
        state.overrideCodexEffort = el.value;
        render();
        break;
      case "codex-resume-mode":
        state.codexResumeMode = el.value;
        break;
      case "bundle-diff":
        state.bundleGitDiff = el.checked;
        if (!el.checked) state.bundleStagedOnly = false;
        render();
        break;
      case "bundle-staged":
        state.bundleStagedOnly = el.checked;
        break;
      case "bundle-redact":
        state.bundleRedact = el.checked;
        break;
      case "history-confirm":
        state.historyConfirm = el.checked;
        {
          const btn = document.querySelector("#btn-clear-history");
          if (btn) btn.disabled = !state.historyConfirm || Boolean(state.busyAction);
        }
        break;
      default:
        break;
    }
  });

  root.addEventListener("submit", (e) => {
    const form = e.target;
    if (!(form instanceof HTMLFormElement)) return;
    e.preventDefault();

    if (form.id === "model-prefs-form") {
      updatePrefs(
        {
          gemini_model: form.gemini_model.value.trim(),
          gemini_thinking_level: form.gemini_thinking_level.value,
          chatgpt_model: form.chatgpt_model.value.trim(),
          chatgpt_thinking: form.chatgpt_thinking.value || "auto",
          codex_model: form.codex_model.value.trim(),
          codex_effort: form.codex_effort.value,
        },
        "全局默认模型与推理强度已保存。"
      );
    } else if (form.id === "policy-prefs-form") {
      updatePrefs(
        {
          execution_control: form.execution_control.value,
          window_mode: form.window_mode.value,
          browser: form.browser.value,
          codex_max_mode: form.codex_max_mode.value,
          codex_default_mode: form.codex_default_mode.value,
          tool_surface: form.tool_surface.value,
        },
        `安全与窗口策略已保存（${windowModeLabel(form.window_mode.value)}；若切换工具面需刷新 MCP 生效）。`
      );
    } else if (form.id === "preset-form") {
      saveCustomPreset(form);
    }
  });

  root.addEventListener("keydown", (e) => {
    if (e.target instanceof HTMLTextAreaElement && e.target.id === "topic-input" && (e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      if (!state.busyAction) runPrimaryAction();
      return;
    }
    const taskRow = e.target instanceof Element ? e.target.closest("[data-task]") : null;
    if (taskRow && (e.key === "Enter" || e.key === " ")) {
      e.preventDefault();
      openTaskDetail(taskRow.dataset.task, false);
    }
  });
}

async function init() {
  wireEvents();
  render();
  try {
    await app.connect();
    state.caps = app.getHostCapabilities() || {};
    applyTheme(app.getHostContext());
    if (!state.snapshot) {
      await refreshState(true);
    }
  } catch (err) {
    showToast(`MCP App 初始化失败: ${err?.message || err}`, "err");
    render();
  }
}

init();

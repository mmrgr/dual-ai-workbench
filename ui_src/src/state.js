export const state = {
  snapshot: null,
  caps: {},
  activeTab: "run",
  hasInitializedTab: false,
  onboardingDismissed: false,

  // Workflow launch state
  workflowMode: "compare",
  selectedCustomPresetId: null,
  topicInput: "",
  overrideGemini: true,
  overrideChatGPT: true,
  overrideWebSearch: true,
  useGrounding: false,
  groundCwd: "",

  // Deep research launch state
  researchProvider: "gemini",
  researchAutoConfirm: false,
  researchAutoConfirmTouched: false,

  // Codex launch state
  codexCwd: "",
  codexScope: "read-only", // "read-only" | "worktree" | "workspace"

  // Per-run model & effort overrides
  modelDrawerOpen: false,
  overrideGeminiModel: "",
  overrideGeminiThinking: "",
  overrideChatGPTModel: "",
  overrideChatGPTThinking: "",
  overrideCodexModel: "",
  overrideCodexEffort: "",

  // Active execution result & timer
  busyAction: "",
  busyStartedAt: 0,
  elapsedSeconds: 0,
  runResult: null,
  runResultTab: "report", // "report" | "gemini" | "chatgpt" | "sources"

  // Approvals & post-approval quick continue
  recentApproval: null,

  // Tasks & reports tab
  taskFilter: "all", // "all" | "active" | "collab" | "research" | "codex" | "other"
  selectedTaskId: null,
  taskDetail: null,
  clarifyInput: "",
  codexResumeInput: "",
  codexResumeMode: "",
  historyOpen: false,
  historyDays: "",
  historyConfirm: false,

  // Files & bundle tab
  bundleCwd: "",
  bundlePaths: "",
  bundleGitDiff: false,
  bundleStagedOnly: false,
  bundleRedact: false,
  bundleResult: null,
  bundleUploadTarget: "gemini",
  bundleUploadPrompt: "",
  bundleUploadResult: null,

  // Settings tab
  doctorOpen: false,
  doctorData: null,
  presetEditorOpen: false,
  presetJsonOpen: false,
  presetExport: null,

  // Banner toast
  toast: "",
  toastTone: "info", // "info" | "ok" | "warn" | "err"
};

export function showToast(message, tone = "info") {
  state.toast = message ? String(message) : "";
  state.toastTone = tone;
}

export function clearToast() {
  state.toast = "";
}

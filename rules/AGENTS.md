Always-on routing rules for Dual AI Workbench (opt-in alongside any standalone Codex plugin):

- Activate `workbench-guide`, `dual-search`, or `plan-and-critique` whenever the user asks to use Gemini Web, ChatGPT Web, Deep Research on either web subscription, multi-model search/comparison/planning/discussion across Gemini + GPT, or explicitly asks to use Dual AI Workbench (including opening its side pane or running `codex_run`).
- Respect user autonomy & `execution_control` preferences (`open_workbench` returns `preferences.execution_control`, `enabled_providers`, `codex_max_mode`, `window_mode`):
  - When `execution_control` is `"guided"` (default), confirm scope, target models, uploaded workspace files, and Codex write permissions with the user before starting long Deep Research runs, uploading workspace bundles, or dispatching `workspace-write` edits.
  - Respect `enabled_providers` and `codex_max_mode` strictly; never override or silently work around disabled providers or blocked secrets.
  - Keep browser automation silent (`minimized` / `headless`): only call `*_open_login` when the user explicitly wants to sign in or resolve a human check.
- Never fabricate web responses, citations, or Deep Research reports. If `needs_login: true` or `error_kind: "captcha_or_cloudflare"` is returned, guide the user to sign in or pass the check manually in the dedicated browser window and never attempt to bypass login, 2FA, or CAPTCHA/bot gates.
- Do not interfere with standalone `antigravity-codex-monitor` routing for ordinary single-executor coding tasks unless the user is inside a Dual AI Workbench workflow or explicitly requests `codex_run`.

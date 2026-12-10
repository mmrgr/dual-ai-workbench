---
name: workbench-guide
description: Unified guide for Dual AI Workbench combining Gemini Web, ChatGPT Web (background Edge/Chrome CDP), local Codex CLI, and the interactive side-pane UI.
---

# Dual AI Workbench Guide (v0.2)

Use the `dual-ai-workbench_workbench` MCP tools when collaborating across **Gemini Web**, **ChatGPT Web**, and **local Codex CLI**.

## Core Capabilities & Routing

1. **Dual-End Comparison (`workbench_compare`)**: Prefer `workbench_compare` for side-by-side retrieval and cross-checking across Gemini Web and ChatGPT Web in one parallel call with deduplicated source links and activity tracking.
2. **Gemini Web (`gemini_*`)**: Best for Google-grounded web search, Gems (`gemini_chat(..., gem=...)` / `gemini_use_gem`), long-context uploads (`gemini_upload_and_ask`), file downloads (`gemini_download_file`), and async `gemini_deep_research` (confirmable via `gemini_confirm_research` or the side pane).
3. **ChatGPT Web (`chatgpt_*`)**: Best for OpenAI web search (`chatgpt_chat(..., web_search=True)`), Thinking/Pro planning (`model="Thinking"` / `"Pro"`), `chatgpt_deep_research` (with `clarification_reply`), Custom GPTs/Projects (`custom_gpt=...`), uploads, and Code Interpreter downloads (`chatgpt_download_file`).
4. **Workspace Context Bundling (`workbench_prepare_bundle`, `workbench_upload_workspace`)**: Collects selected local files or `git diff` and scans for credentials/secrets first. If `blocked_by_secrets` is returned, show the flagged files/lines to the user and only proceed after exclusion or explicit `redact=True`.
5. **Codex CLI (`codex_*`)**: Inspect repos (`read-only`), implement changes (`workspace-write`, optional `worktree=True`), resume sessions, and inspect diffs within the user's `codex_max_mode` ceiling.
6. **Interactive Side Pane (`open_workbench`) & Diagnostics (`workbench_doctor`)**: Passive snapshot & UI side pane without launching or foregrounding any browser window.

## Autonomy, Stealth & Reliability Rules

- **No Foreground Focus Stealing**: Normal operations run minimized in the background (`window_mode: "minimized"`) or headless (`"headless"`). Never call `*_open_login` unless manual sign-in or CAPTCHA/Turnstile handling is required.
- **Respect User Governance**: Check `open_workbench` / `prefs.json` settings (`execution_control`, `enabled_providers`, `codex_max_mode`). Under `"guided"` mode, confirm with the user before long research runs, workspace uploads, or Codex write execution.
- **No Blind Retries**: Check `error_kind` (`needs_login`, `captcha_or_cloudflare`, `selector_changed`, `timeout`, `disabled_by_user`, `permission_denied`). On timeout, inspect chat history before resending.
- **Respect `*_applied` Flags**: Check `model_applied`, `web_search_applied`, and `thinking_applied` before claiming a specific mode was active.

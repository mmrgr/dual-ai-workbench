**English** | [简体中文](README.zh-CN.md)

# Dual AI Workbench (Gemini Web + ChatGPT Web + Codex CLI)

[![License: MITNC-1.1](https://img.shields.io/badge/License-MITNC--1.1-red.svg)](LICENSE)

**Dual AI Workbench** is a self-contained 3-in-1 [Antigravity](https://antigravity.google/) plugin built for power users who hold **both Google Gemini and OpenAI ChatGPT/Codex subscriptions**. It unifies **Gemini Web**, **ChatGPT Web**, and **local Codex CLI** behind one MCP server, a 4-tab interactive side-pane UI, and multi-AI collaboration skills—with silent background execution and strict user control over every high-impact step.

---

## Why Dual AI Workbench?

- **One Shared Dedicated Browser Session, Two Isolated Provider Tabs**: Uses a single dedicated Edge or Chrome profile (`~/.gemini/edge-dual-ai-profile` or `~/.gemini/chrome-dual-ai-profile`) over CDP port `9335`, hosting Gemini and ChatGPT on separate tabs protected by independent async locks. Includes CDP process and profile identity validation (`cdp_conflict` detection) plus disconnect/crashed-tab background self-healing.
- **Anti-Focus-Stealing Design (`window_mode: "minimized"` by default)**: Launches minimized via Windows `SW_SHOWMINNOACTIVE`, `--start-minimized`, off-screen initial positioning, and background CDP window-state management—only bringing the browser to the foreground when you explicitly click **Open Login** (`*_open_login`). Includes `safe_click` and bounded `is_enabled_fast` checks to prevent Playwright timeouts when OS-minimized DWM `requestAnimationFrame` is throttled.
- **4-Tab Self-Explanatory Side-Pane UI (`ui/app.html`)**:
  - **发起协作 (Launch)**: 6 focused mode cards (`compare`, `plan_critique`, `debate`, `research_verify`, `deep_research`, `codex`) with live 1-line pipeline previews, context-sensitive options, custom preset chips, and inline Markdown/tabbed results.
  - **任务与报告 (Tasks & Reports)**: Responsive Master-Detail layout (narrow side-pane back navigation & wide full-page split view), live progress polling (`app_poll_task`), rendered Markdown reports, color-highlighted Codex Git Diffs, inline Deep Research plan confirmation & clarification replies, inline Codex session resume (`app_resume_codex`), and Markdown/JSON history export & safe cleanup.
  - **代码与文件 (Files & Context)**: Guided 2-step workflow (Step 1 local secret scan + `.gitignore`/symlink/byte-budget bundling preview + 1-click auto-redact retry → Step 2 confirmed upload to Gemini/ChatGPT/both with `upload_audit` logging).
  - **设置与模型 (Settings & Models)**: Unified provider toggles, login launcher, 3-step `workbench_doctor` diagnostics, global default model & reasoning effort forms, anti-focus browser & Guided/Codex safety controls, and custom preset JSON import/export.
  - Automatically follows Antigravity Light & Dark host theme variables with zero external network assets (strict MCP App CSP).
- **Per-Provider Model Name & Reasoning Effort Selection**:
  - **Gemini Web**: `gemini_model` (e.g. `Auto`, `Fast`, `Thinking`, `Pro`, or custom) and `gemini_thinking_level` (`low` / `medium` / `high`).
  - **ChatGPT Web**: `chatgpt_model` (e.g. `Auto`, `Instant`, `Thinking`, `Pro`, `GPT-4o`, `o3`, or custom) and `chatgpt_thinking` (`auto` / `true` / `false`).
  - **Codex CLI**: `codex_model` (e.g. `gpt-5.4`, `gpt-5.3-codex`, `gpt-5-codex`, `gpt-5`, `o3`, or custom) and `codex_effort` (`low` / `medium` / `high` / `xhigh` / `max` / `ultra`).
  - Configurable both per-run (with **Save as Global Default**) and persistently in `prefs.json`.
- **v0.3.0 Security & Governance Hardening**:
  - **Backend Guided Approval Gateway (`approvals.json`)**: When `execution_control` is `guided`, high-impact model calls (`codex_run`, `codex_resume` with `workspace-write`, `workbench_upload_workspace`, `*_deep_research`, `*_upload_and_ask`, and multi-round `workbench_collaborate`) return `awaiting_approval` with a single-use, request-bound `approval_id` that you approve or reject inside **待你拍板**, plus post-approval 1-click chat resume.
  - **Inherited Codex Resume & Worktree Safety**: `codex_resume` resolves both task IDs and `thread_id`s, re-checks the current `codex_max_mode` ceiling against the inherited write mode, and refuses to fall back to the original workspace if a recorded Git worktree was deleted.
  - **Hardened Workspace Bundler (`workspace_bundle.py`)**: Blocks symlinks and directory traversal, honors `.gitignore` rules, validates file sizes before reading, strictly byte-bounds `git diff`, and logs uploads to `upload_audit`.
  - **Independent Provider Toggles & Tool Surface**: Enable/disable Gemini Web, ChatGPT Web, and Codex CLI independently across both model and UI tools, and switch `tool_surface` between `full` and `compact`.

---

## Architecture

```text
Antigravity Host & Agent
  ├── 4-Tab Side-Pane UI (ui/app.html, Vite singlefile + @modelcontextprotocol/ext-apps)
  │     └── ui_src/src/ (constants.js, markdown.js, state.js, views.js, main.js, style.css)
  └── MCP Server (server/workbench_mcp.py)
        ├── Governance & Approval Gateway (enabled_providers / codex_max_mode / execution_control / ApprovalStore)
        ├── BrowserManager (Edge or Chrome CDP :9335, isolated profile, identity check, minimized default)
        │     ├── Tab 1: GeminiDriver (gemini.google.com + server/selectors.json)
        │     └── Tab 2: ChatGPTDriver (chatgpt.com + server/selectors.json)
        ├── CodexRunner (codex exec --json / resume / --worktree)
        ├── WorkspaceBundler (server/workspace_bundle.py + .gitignore / symlink / secret scanner)
        └── JobStore, ApprovalStore & PrefsStore (jobs.json / approvals.json / prefs.json / bundles/ / exports/ in ${PLUGIN_DATA})
```

---

## Prerequisites

- **OS**: Windows 10/11 (PowerShell 5.1+ / Edge or Chrome; core Python MCP server also supports macOS/Linux with `DUAL_AI_EDGE_PATH` / `DUAL_AI_CHROME_PATH` configured)
- **Python**: 3.10+ with `mcp` and `playwright` installed (`pip install mcp playwright`)
- **Browser**: Microsoft Edge or Google Chrome
- **Codex CLI** *(optional if only using web providers)*: `@openai/codex` installed and available on `PATH`
- **Node.js** *(only needed if modifying and rebuilding `ui_src/`)*: Node.js 18+

---

## Quick Setup

1. **Install the plugin**
   Clone or copy this repository to your Antigravity plugins directory (`~/.gemini/config/plugins/dual-ai-workbench`):

   ```powershell
   git clone https://github.com/mmrgr/dual-ai-workbench.git "$env:USERPROFILE\.gemini\config\plugins\dual-ai-workbench"
   ```

2. **Generate your local `mcp_config.json`**
   Run the helper script (or copy `mcp_config.example.json` to `mcp_config.json` and adjust paths):

   ```powershell
   cd "$env:USERPROFILE\.gemini\config\plugins\dual-ai-workbench"
   .\install.ps1
   ```

   > `mcp_config.json` is listed in `.gitignore` so machine-specific Python and profile paths stay local.

3. **Sign in once to Gemini and ChatGPT**
   Run the login launcher (or open **设置与模型** → **双端登录窗** inside the Dual AI Workbench side pane in Antigravity):

   ```powershell
   .\launch_edge_login.ps1
   # Or use Chrome with an isolated profile:
   .\launch_edge_login.ps1 -Browser chrome
   ```

   Complete Google and OpenAI authentication (including any 2FA or Cloudflare human verification) manually in the dedicated browser window. Once signed in, the plugin operates silently in `minimized` mode.

---

## MCP Tools Overview

| Group | Core Tools | Extra Tools (`tool_surface="full"`) |
| --- | --- | --- |
| **Gemini Web** | `gemini_status`, `gemini_open_login`, `gemini_chat` (supports `gem`), `gemini_deep_research`, `gemini_research_status`, `gemini_confirm_research`, `gemini_upload_and_ask`, `gemini_download_file` | `gemini_new_chat`, `gemini_use_gem`, `gemini_list_chats`, `gemini_open_chat`, `gemini_inspect_ui` |
| **ChatGPT Web** | `chatgpt_status`, `chatgpt_open_login`, `chatgpt_chat` (supports `custom_gpt`), `chatgpt_deep_research`, `chatgpt_research_status`, `chatgpt_upload_and_ask`, `chatgpt_download_file` | `chatgpt_new_chat`, `chatgpt_use_custom`, `chatgpt_list_chats`, `chatgpt_open_chat`, `chatgpt_inspect_ui` |
| **Codex CLI** | `codex_status`, `codex_run`, `codex_resume`, `codex_task_status`, `codex_cancel` | — |
| **Workbench** | `open_workbench`, `workbench_doctor`, `workbench_compare`, `workbench_collaborate`, `workbench_prepare_bundle`, `workbench_upload_workspace`, `workbench_approve` | — |

In addition, app-only UI endpoints (`visibility: ["app"]`) power the interactive side pane directly on user clicks while strictly enforcing `enabled_providers` and `codex_max_mode`: `app_get_state`, `app_doctor`, `app_open_login`, `app_get_task_detail`, `app_poll_task`, `app_cancel_task`, `app_start_research`, `app_reply_research`, `app_confirm_research`, `app_run_compare`, `app_run_collaborate`, `app_prepare_bundle`, `app_upload_bundle`, `app_run_codex`, `app_resume_codex`, `app_resolve_approval`, `app_manage_history`, `app_manage_presets`, and `app_save_preferences`.

In Guided mode, a high-impact model call returns `awaiting_approval` and an `approval_id`. Open or refresh the side pane and choose **待你拍板** to approve or reject (or record an explicit user decision with `workbench_approve`), then click **通知对话继续执行** or retry the request once with that `approval_id`.

Use `workbench_collaborate` for parallel comparison (`compare`), planning and critique (`plan_critique`), two-round debate (`debate`), or cited evidence verification (`research_verify`). With `ground_cwd`, a read-only Codex run produces a repository summary that is shared with Gemini and ChatGPT.

---

## Configuration & Environment Variables

Most settings can be changed live in the side pane and persisted to `prefs.json` (`window_mode`, `browser`, `execution_control`, `tool_surface`, `enabled_providers`, `codex_max_mode`, `codex_default_mode`, `codex_effort`, `gemini_thinking_level`, `chatgpt_thinking`, `custom_presets`, and default models). Environment variables override `prefs.json` when set:

| Variable | Default | Description |
| --- | --- | --- |
| `DUAL_AI_BROWSER` | `edge` (or `prefs.json`) | Browser engine: `edge` or `chrome` |
| `DUAL_AI_WINDOW_MODE` | `minimized` | Window mode: `minimized`, `headless`, or `normal` |
| `DUAL_AI_HEADLESS` | `false` | Legacy override; setting `true` forces `headless` mode |
| `DUAL_AI_CDP_PORT` | `9335` | Dedicated CDP port (`1`–`65535`) |
| `DUAL_AI_PROFILE_DIR` | `~/.gemini/edge-dual-ai-profile` | Isolated Edge profile directory (default Edge `User Data` is blocked) |
| `DUAL_AI_CHROME_PROFILE_DIR` | `~/.gemini/chrome-dual-ai-profile` | Isolated Chrome profile directory (default Chrome `User Data` is blocked) |
| `DUAL_AI_EDGE_PATH` / `DUAL_AI_CHROME_PATH` | Auto-detected | Explicit browser binary path |
| `DUAL_AI_TOOL_SURFACE` | `full` | `full` or `compact` (effective on MCP server restart/refresh) |
| `DUAL_AI_SELECTORS_PATH` | `server/selectors.json` | Override path for externalized Gemini/ChatGPT DOM selectors (hot-reloaded by mtime) |
| `DUAL_AI_STATE_DIR` | `${PLUGIN_DATA}` | Persistent state directory for `jobs.json`, `prefs.json`, `approvals.json`, `bundles/`, and `exports/` |

---

## Development & Testing

- **Run unit & stdio MCP smoke tests**:

  ```powershell
  python -B -m pytest -v -p no:cacheprovider tests
  ```

- **Rebuild the single-file side-pane UI** (`ui/app.html`):

  ```powershell
  cd ui_src
  npm install
  npm run build
  ```

- **Adapt to upstream web UI changes**: Update CSS selectors in `server/selectors.json` (changes hot-reload on the next driver call without restarting the server).

---

## Security & Privacy Notes

- Dedicated Edge/Chrome profiles keep your personal browser profile and cookies isolated; the plugin strictly refuses to launch against system default `User Data` directories and blocks CDP port conflicts with foreign browser instances or mismatched profiles.
- No passwords, cookies, or API tokens are stored by the plugin. Authentication and any anti-bot/CAPTCHA checks are always performed manually by you inside the dedicated browser window—the plugin never attempts to bypass login walls or human verification challenges.
- `workbench_prepare_bundle`, `workbench_upload_workspace`, and `app_upload_bundle` block symlinks, directory traversal, `.gitignore` paths, and `.env*` / key files / API token patterns before sending anything to web providers.

---

## License

The project’s original content is licensed under [MITNC-1.1 (MIT + No Capture)](LICENSE). It is source-available, not OSI-approved open source.

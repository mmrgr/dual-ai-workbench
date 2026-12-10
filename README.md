**English** | [简体中文](README.zh-CN.md)

# Dual AI Workbench (Gemini Web + ChatGPT Web + Codex CLI)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Dual AI Workbench** is a self-contained 3-in-1 [Antigravity](https://antigravity.google/) plugin built for power users who hold **both Google Gemini and OpenAI ChatGPT/Codex subscriptions**. It unifies **Gemini Web**, **ChatGPT Web**, and **local Codex CLI** behind one MCP server, an interactive side-pane workbench UI, and multi-AI collaboration skills—with silent background execution and full user control over every step.

---

## Why Dual AI Workbench?

- **One Shared Dedicated Browser Session, Two Isolated Provider Tabs**: Uses a single dedicated Edge or Chrome profile (`~/.gemini/edge-dual-ai-profile` or `~/.gemini/chrome-dual-ai-profile`) over CDP port `9335`, hosting Gemini and ChatGPT on separate tabs protected by independent async locks.
- **Anti-Focus-Stealing Design (`window_mode: "minimized"` by default)**: Launches minimized via Windows `SW_SHOWMINNOACTIVE`, `--start-minimized`, off-screen initial positioning, and background CDP window-state management—only bringing the browser to the foreground when you explicitly click **Open Login** (`*_open_login`). Includes `safe_click` and bounded `is_enabled_fast` checks to prevent Playwright timeouts when OS-minimized DWM `requestAnimationFrame` is throttled.
- **User-Governed Execution Controls**:
  - **Independent Provider Toggles (`enabled_providers`)**: Enable or disable Gemini Web, ChatGPT Web, and Codex CLI individually from the side pane.
  - **Execution Control (`execution_control`)**: Switch between `guided` (confirm scope, uploads, Deep Research, and write steps before acting) and `auto`.
  - **Codex Permission Ceiling (`codex_max_mode`)**: Lock Codex to `read-only`, `worktree-only`, or `workspace-write`.
  - **Tool Surface Mode (`tool_surface`)**: Choose `full` (all 35 model tools) or `compact` (25 core tools with `gem`/`custom_gpt` folded into `chat` and diagnostic tools hidden).
- **Side-by-Side Structured Comparison (`workbench_compare`)**: Query Gemini Web and ChatGPT Web in parallel, track per-provider timing and `*_applied` flags, and inspect shared vs. unique deduplicated citations.
- **Secret-Checked Workspace Bundling (`workbench_prepare_bundle`, `workbench_upload_workspace`)**: Collect selected workspace files or `git diff` into Markdown and scan locally for `.env` files, private keys, and API tokens before uploading—blocking on matches unless excluded or redacted (`redact=True`).
- **Interactive MCP App Side Pane**: Built-in 3-step `workbench_doctor` diagnostics, live activity ledger across chats/compares/files/research/Codex, inline Deep Research plan confirmation (`gemini_confirm_research`) and clarification replies (`app_reply_research`), in-flight cancellation, and custom workflow presets.

---

## Architecture

```text
Antigravity Host & Agent
  ├── Side-Pane UI (ui/app.html, single-file Vite + @modelcontextprotocol/ext-apps)
  └── MCP Server (server/workbench_mcp.py)
        ├── Governance Gate (enabled_providers / codex_max_mode / execution_control)
        ├── BrowserManager (Edge or Chrome CDP :9335, isolated profile, minimized default)
        │     ├── Tab 1: GeminiDriver (gemini.google.com + server/selectors.json)
        │     └── Tab 2: ChatGPTDriver (chatgpt.com + server/selectors.json)
        ├── CodexRunner (codex exec --json / resume / --worktree)
        ├── WorkspaceBundler (server/workspace_bundle.py + local secret scanner)
        └── JobStore & PrefsStore (jobs.json / prefs.json in ${PLUGIN_DATA})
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
   Run the login launcher (or click **双端登录窗** inside the Dual AI Workbench side pane in Antigravity):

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
| **Workbench** | `open_workbench`, `workbench_doctor`, `workbench_compare`, `workbench_prepare_bundle`, `workbench_upload_workspace` | — |

The bundled MCP App UI (`ui://dual-ai-workbench/app.html`) also uses `app_*` interactive tools (`app_get_state`, `app_doctor`, `app_open_login`, `app_get_task_detail`, `app_cancel_task`, `app_reply_research`, `app_confirm_research`, `app_run_compare`, `app_prepare_bundle`, `app_save_preferences`).

---

## Configuration & Environment Variables

Most settings can be changed live in the side pane and persisted to `prefs.json` (`window_mode`, `browser`, `execution_control`, `tool_surface`, `enabled_providers`, `codex_max_mode`, `custom_presets`, and default models). Environment variables override `prefs.json` when set:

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
| `DUAL_AI_STATE_DIR` | `${PLUGIN_DATA}` | Persistent state directory for `jobs.json`, `prefs.json`, and `bundles/` |

---

## Development & Testing

- **Run unit & stdio MCP smoke tests**:

  ```powershell
  python -m pytest -v -p no:cacheprovider tests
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

- Dedicated Edge/Chrome profiles keep your personal browser profile and cookies isolated; the plugin strictly refuses to launch against system default `User Data` directories.
- No passwords, cookies, or API tokens are stored by the plugin. Authentication and any anti-bot/CAPTCHA checks are always performed manually by you inside the dedicated browser window—the plugin never attempts to bypass login walls or human verification challenges.
- `workbench_prepare_bundle` and `workbench_upload_workspace` automatically scan for `.env*`, key files, private key blocks, and common API token formats before sending anything to web providers.

---

## License

Licensed under the [MIT License](LICENSE).

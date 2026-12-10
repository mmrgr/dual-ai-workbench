# Dual AI Workbench (Gemini Web + ChatGPT Web + Codex CLI) v0.2

A self-contained 3-in-1 Antigravity plugin designed for users who hold **both Gemini and ChatGPT/Codex subscriptions**, featuring silent background operation, structured dual-provider comparison, secret-checked workspace bundling, and full user control over execution.

## Key Capabilities

1. **Gemini Web (`gemini.google.com`)**: chat, Google web grounding, async Deep Research (confirmable directly from the side pane), Gems, file upload/download, and conversation history.
2. **ChatGPT Web (`chatgpt.com`)**: chat, model switching (`Auto` / `Instant` / `Thinking` / `Pro`), Web Search toggle, async Deep Research (including side-pane clarification replies), Custom GPTs / Projects, file upload, and Code Interpreter artifact download.
3. **Codex CLI (`codex exec`)**: local `read-only` review, isolated `--worktree` implementation, session resume, and diff summaries constrained by `codex_max_mode`.
4. **Anti-Focus-Stealing Dual Browser Engine (Edge / Chrome)**:
   - Supports dedicated isolated Edge (`~/.gemini/edge-dual-ai-profile`) or Chrome (`~/.gemini/chrome-dual-ai-profile`) profiles on CDP port `9335`.
   - Defaults to `window_mode: "minimized"` (`SW_SHOWMINNOACTIVE` + `--start-minimized` + background window preservation), only focusing the window when you explicitly open login.
5. **Interactive Side Pane & Governance**:
   - Toggle Gemini / ChatGPT / Codex on/off independently, enforce `execution_control` (`guided` vs `auto`) and `codex_max_mode`, switch `tool_surface` (`full` vs `compact`), run `workbench_doctor`, run live `workbench_compare`, scan & bundle workspace files (`workbench_prepare_bundle`), manage custom presets, and track all chat/compare/file/research/Codex activities.

## Setup

1. Ensure Python 3.10+ has `mcp` and `playwright` installed, Microsoft Edge or Google Chrome is installed, and `codex` CLI is available on PATH.
2. Clone or copy this repository into `~/.gemini/config/plugins/dual-ai-workbench`, then run `.\install.ps1` to auto-generate your local `mcp_config.json` (or copy `mcp_config.example.json` to `mcp_config.json`).
3. Run `.\launch_edge_login.ps1` (or `.\launch_edge_login.ps1 -Browser chrome`, or click **双端登录窗** in the side pane) and sign in to Google and OpenAI manually.

## Building the Side-Pane UI (Development)

```powershell
cd ui_src
npm install
npm run build
```

[English](README.md) | **简体中文**

# Dual AI Workbench（Gemini 网页版 + ChatGPT 网页版 + Codex CLI 三合一工作台）

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Dual AI Workbench** 是一款自包含的三合一 [Antigravity](https://antigravity.google/) 插件，专为**同时拥有 Google Gemini 订阅与 OpenAI ChatGPT/Codex 订阅**的用户设计。它将 **Gemini Web**、**ChatGPT Web** 与 **本地 Codex CLI** 整合在同一个 MCP 服务、交互式侧边栏工作台和跨端协同 Skills 之中，支持后台静默运行、并发交叉对照以及由用户掌控全过程执行边界。

---

## 核心特性

- **单浏览器独立会话，双标签页并发隔离**：复用单个专用 Edge 或 Chrome 配置目录（默认 `~/.gemini/edge-dual-ai-profile` 或 `~/.gemini/chrome-dual-ai-profile`，CDP 端口 `9335`），通过独立异步锁分别驱动 Gemini 与 ChatGPT 标签页。
- **后台静默运行，防页面抢焦点（默认 `window_mode: "minimized"`）**：
  - Windows 下默认以 `SW_SHOWMINNOACTIVE` + `--start-minimized --window-position=-32000,-32000` 后台非激活启动，并在新建标签页时通过 CDP 保持最小化状态，**仅在你主动点击登录窗时才将窗口还原至前台**；
  - 内置 `safe_click` 与 `is_enabled_fast`，避免 Windows 最小化窗口 `requestAnimationFrame` 降频与前端水合重建导致的点击超时。
- **全过程用户自主权与权限护栏**：
  - **三端独立启停开关（`enabled_providers`）**：可在侧边栏随时单独禁用或启用 Gemini Web、ChatGPT Web、Codex CLI；
  - **过程控制模式（`execution_control`）**：支持 `guided`（发起高耗时研究、工作区上传或写改代码前先向你确认）与 `auto`（流畅直跑）；
  - **Codex 权限上限（`codex_max_mode`）**：可限制 Codex 最高仅允许 `read-only`、`worktree-only` 或 `workspace-write`；
  - **工具暴露面切换（`tool_surface`）**：支持 `full`（完整 35 个模型工具）与 `compact`（精简 25 个高频工具，合并 `gem`/`custom_gpt` 至 `chat` 并隐藏调试工具，减少大模型误选）。
- **双端并发结构化对照（`workbench_compare`）**：并行提问 Gemini Web 与 ChatGPT Web，返回各自正文、耗时、`*_applied` 生效状态，以及共同引用 / 独有信源的去重对比清单。
- **工作区打包与本地敏感信息拦截（`workbench_prepare_bundle` / `workbench_upload_workspace`）**：支持聚合选定文件、目录或 `git diff` 为单一 Markdown 上下文包，并在上传前自动扫描 `.env`、私钥块及常见 API Token；命中即拦截并展示文件行号，需剔除或显式开启 `redact=True` 脱敏后再上传。
- **交互式侧边栏工作台**：提供三步 `workbench_doctor` 一键体检、全量任务与产物台账、Deep Research 暂停态内联确认/澄清回复（`gemini_confirm_research` / `app_reply_research`）、运行中一键取消与停止网页生成、以及自定义预设管理。

---

## 整体架构

```text
Antigravity 宿主与主 Agent
  ├── 交互式侧边栏 UI（ui/app.html，单文件 Vite + @modelcontextprotocol/ext-apps）
  └── 统一 MCP Server（server/workbench_mcp.py）
        ├── 用户权限与控制网关（enabled_providers / codex_max_mode / execution_control）
        ├── BrowserManager（Edge / Chrome CDP :9335，独立 Profile，默认后台最小化）
        │     ├── Tab 1: GeminiDriver（gemini.google.com + 外置 server/selectors.json）
        │     └── Tab 2: ChatGPTDriver（chatgpt.com + 外置 server/selectors.json）
        ├── CodexRunner（codex exec --json / resume / --worktree）
        ├── WorkspaceBundler（server/workspace_bundle.py + 本地凭据扫描与脱敏）
        └── JobStore & PrefsStore（${PLUGIN_DATA}/jobs.json 与 prefs.json）
```

---

## 环境要求

- **操作系统**：Windows 10/11（PowerShell 5.1+ 与 Edge/Chrome 开箱支持；Python MCP 核心逻辑亦可在配置浏览器路径后跨平台运行）
- **Python**：3.10+，已安装 `mcp` 与 `playwright`（`pip install mcp playwright`）
- **浏览器**：Microsoft Edge 或 Google Chrome
- **Codex CLI** *（若仅使用网页端可不装）*：已安装 `@openai/codex` 且终端可执行 `codex`
- **Node.js** *（仅二次修改 `ui_src/` 前端时需用）*：Node.js 18+

---

## 快速安装与使用

1. **拉取插件到 Antigravity 插件目录**

   ```powershell
   git clone https://github.com/mmrgr/dual-ai-workbench.git "$env:USERPROFILE\.gemini\config\plugins\dual-ai-workbench"
   ```

2. **生成本机 `mcp_config.json`**
   运行安装脚本自动探测当前环境 Python 与浏览器路径（或复制 `mcp_config.example.json` 为 `mcp_config.json` 后自行修改）：

   ```powershell
   cd "$env:USERPROFILE\.gemini\config\plugins\dual-ai-workbench"
   .\install.ps1
   ```

   > `mcp_config.json` 已加入 `.gitignore`，不会把你的本机路径或个人配置提交到仓库。

3. **首次在专用浏览器窗口登录双端账号**
   运行登录引导脚本（也可在 Antigravity 打开 **Dual AI Workbench** 侧边栏后点击 **双端登录窗**）：

   ```powershell
   .\launch_edge_login.ps1
   # 若希望改用 Chrome 独立配置目录：
   .\launch_edge_login.ps1 -Browser chrome
   ```

   在弹出的专用窗口中手动完成 Google 与 OpenAI 登录（及可能出现的二次验证 / Cloudflare 人机校验）。登录后后续日常调用默认在后台最小化静默运行。

---

## MCP 工具清单

| 分组 | 核心工具（`compact` / `full` 均可用） | 扩展工具（仅 `tool_surface="full"`） |
| --- | --- | --- |
| **Gemini Web** | `gemini_status`、`gemini_open_login`、`gemini_chat`（支持 `gem`）、`gemini_deep_research`、`gemini_research_status`、`gemini_confirm_research`、`gemini_upload_and_ask`、`gemini_download_file` | `gemini_new_chat`、`gemini_use_gem`、`gemini_list_chats`、`gemini_open_chat`、`gemini_inspect_ui` |
| **ChatGPT Web** | `chatgpt_status`、`chatgpt_open_login`、`chatgpt_chat`（支持 `custom_gpt`）、`chatgpt_deep_research`、`chatgpt_research_status`、`chatgpt_upload_and_ask`、`chatgpt_download_file` | `chatgpt_new_chat`、`chatgpt_use_custom`、`chatgpt_list_chats`、`chatgpt_open_chat`、`chatgpt_inspect_ui` |
| **Codex CLI** | `codex_status`、`codex_run`、`codex_resume`、`codex_task_status`、`codex_cancel` | — |
| **工作台协同** | `open_workbench`、`workbench_doctor`、`workbench_compare`、`workbench_prepare_bundle`、`workbench_upload_workspace` | — |

此外还提供仅供侧边栏 UI 调用的 `app_*` 交互工具（`app_get_state`、`app_doctor`、`app_open_login`、`app_get_task_detail`、`app_cancel_task`、`app_reply_research`、`app_confirm_research`、`app_run_compare`、`app_prepare_bundle`、`app_save_preferences`）。

---

## 配置与环境变量

绝大多数选项可直接在侧边栏持久化保存到 `prefs.json`（浏览器引擎、窗口模式、控制模式、工具暴露面、三端开关、Codex 权限上限、自定义预设与默认模型）。若配置了以下环境变量，将优先覆盖持久化偏好：

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DUAL_AI_BROWSER` | `edge`（或读 `prefs.json`） | 浏览器引擎：`edge` 或 `chrome` |
| `DUAL_AI_WINDOW_MODE` | `minimized` | 窗口行为：`minimized`、`headless` 或 `normal` |
| `DUAL_AI_HEADLESS` | `false` | 兼容开关；设为 `true` 时强制无头模式 |
| `DUAL_AI_CDP_PORT` | `9335` | 专用浏览器 CDP 端口（`1`–`65535`） |
| `DUAL_AI_PROFILE_DIR` | `~/.gemini/edge-dual-ai-profile` | 专用 Edge 配置目录（禁止指向系统默认 `User Data`） |
| `DUAL_AI_CHROME_PROFILE_DIR` | `~/.gemini/chrome-dual-ai-profile` | 专用 Chrome 配置目录（禁止指向系统默认 `User Data`） |
| `DUAL_AI_EDGE_PATH` / `DUAL_AI_CHROME_PATH` | 自动探测 | 自定义浏览器可执行文件路径 |
| `DUAL_AI_TOOL_SURFACE` | `full` | 工具暴露模式：`full` 或 `compact`（刷新 MCP 服务后生效） |
| `DUAL_AI_SELECTORS_PATH` | `server/selectors.json` | 外置网页 DOM 选择器配置文件路径（按修改时间热加载） |
| `DUAL_AI_STATE_DIR` | `${PLUGIN_DATA}` | `jobs.json`、`prefs.json` 与 `bundles/` 数据存储目录 |

---

## 本地开发与测试

- **运行单元测试与 stdio MCP 烟雾测试**：

  ```powershell
  python -m pytest -v -p no:cacheprovider tests
  ```

- **重新构建单文件侧边栏前端**（输出 `ui/app.html`）：

  ```powershell
  cd ui_src
  npm install
  npm run build
  ```

- **应对网页前端微调**：修改 `server/selectors.json` 后会在下次调用自动热加载生效，无需改动 Python 驱动或重启服务。

---

## 安全与隐私说明

- 强制使用与你日常浏览器完全隔离的独立 Edge/Chrome Profile，代码中硬性拦截指向系统默认 `User Data` 目录的配置。
- 插件不在任何位置保存账号密码、Cookie 或 API Token；登录、二次验证与人机验证均由你在专用浏览器窗口内手动完成，插件不绕过任何身份校验或人机拦截。
- `workbench_prepare_bundle` 与 `workbench_upload_workspace` 默认在上传前执行本地敏感凭据扫描，一旦发现 `.env`、私钥或疑似密钥即阻断上传流程。

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。

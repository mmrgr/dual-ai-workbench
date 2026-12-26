[English](README.md) | **简体中文**

# Dual AI Workbench（Gemini 网页版 + ChatGPT 网页版 + Codex CLI 三合一工作台）

[![License: MITNC-1.1](https://img.shields.io/badge/License-MITNC--1.1-red.svg)](LICENSE)

**Dual AI Workbench** 是一款自包含的三合一 [Antigravity](https://antigravity.google/) 插件，专为**同时拥有 Google Gemini 订阅与 OpenAI ChatGPT/Codex 订阅**的用户设计。它将 **Gemini Web**、**ChatGPT Web** 与 **本地 Codex CLI** 整合在同一个 MCP 服务、4-Tab 交互式侧边栏工作台和跨端协同 Skills 之中，支持后台静默运行、多模型协作对比与严格的安全审批门控。

---

## 核心特性

- **单浏览器独立会话，双标签页并发隔离**：复用单个专用 Edge 或 Chrome 配置目录（默认 `~/.gemini/edge-dual-ai-profile` 或 `~/.gemini/chrome-dual-ai-profile`，CDP 端口 `9335`），通过独立异步锁分别驱动 Gemini 与 ChatGPT 标签页；内置 CDP 进程与 Profile 身份校验（`cdp_conflict` 冲突检测）以及断连/标签页崩溃自动恢复。
- **后台静默运行，防页面抢焦点（默认 `window_mode: "minimized"`）**：
  - Windows 下默认以 `SW_SHOWMINNOACTIVE` + `--start-minimized --window-position=-32000,-32000` 后台非激活启动，并在新建标签页时通过 CDP 保持最小化状态，**仅在你主动点击登录窗时才将窗口还原至前台**；
  - 内置 `safe_click` 与 `is_enabled_fast`，避免 Windows 最小化窗口 `requestAnimationFrame` 降频与前端水合重建导致的点击超时。
- **4-Tab 清晰自解释侧边栏 UI（`ui/app.html`）**：
  - **发起协作**：收敛 6 张模式卡片（`双端对照` / `方案 ↔ 反审` / `观点辩论` / `研究与核验` / `深度研究` / `Codex 写码`），选中后实时显示 1 行执行流程图示、仅展示当前模式相关参数与自定义模板胶囊，支持 Markdown 富文本与分 Tab 查看结果及信源；
  - **任务与报告**：响应式 Master-Detail 双栏布局（窄侧边栏列表/详情带返回键，宽屏全页左右对照），支持手动刷新进度（`app_poll_task`）、Deep Research 研究计划确认/澄清回复、Codex Git Diff 高亮与会话恢复（`app_resume_codex`），以及历史导出与安全清理；
  - **代码与文件**：清晰拆分为两步（第 1 步本地敏感凭据扫描、`.gitignore`/软链接/字节预算检查与一键自动脱敏重扫 → 第 2 步确认后上传向 Gemini / ChatGPT / 双端提问并写入 `upload_audit`）；
  - **设置与模型**：统一管理三端开关与登录窗、三步 `workbench_doctor` 一键体检、全局默认模型与推理强度、防抢焦点与权限边界，以及自定义预设 JSON 导入导出；
  - 原生适配 Antigravity 浅色/深色宿主主题，全中文状态徽章，零外部网络脚本/字体依赖（满足严格 MCP App CSP）。
- **三端模型名称与推理强度选择**：
  - **Gemini Web**：支持切换 `gemini_model`（`Auto` / `Fast` / `Thinking` / `Pro` 或自定义模型名）与 `gemini_thinking_level`（`low` / `medium` / `high`）；
  - **ChatGPT Web**：支持切换 `chatgpt_model`（`Auto` / `Instant` / `Thinking` / `Pro` / `GPT-4o` / `o3` 或自定义模型名）与 `chatgpt_thinking`（`auto` / `true` / `false`）；
  - **Codex CLI**：支持配置 `codex_model`（`gpt-5.4` / `gpt-5.3-codex` / `gpt-5-codex` / `gpt-5` / `o3` 或自定义）与 `codex_effort`（`low` / `medium` / `high` / `xhigh` / `max` / `ultra`）；
  - 支持单次发射覆盖与「设为全局默认」，持久化保存至 `prefs.json`。
- **v0.3.0 安全护栏与后端控制**：
  - **Guided 后端审批网关（`approvals.json`）**：`execution_control="guided"` 时，高影响操作（`codex_run` / 继承 `workspace-write` 的 `codex_resume`、`workbench_upload_workspace`、`*_deep_research`、`*_upload_and_ask` 及多轮 `workbench_collaborate`）均先返回 `awaiting_approval` 与单次有效、绑定全量请求参数的 `approval_id`，需在「待你拍板」批准后再一键通知对话重试。
  - **Codex 恢复权限与 Worktree 安全检查**：`codex_resume` 支持任务 ID 与 `thread_id` 两种恢复方式，继承原任务写模式时严格复核当前 `codex_max_mode` 上限；若原隔离 worktree 已被删除则拒绝回退修改原工作区。
  - **工作区文件安全扫描强化（`workspace_bundle.py`）**：拦截软链接与目录穿越、自动尊重 `.gitignore`、读取前预检文件大小并严格限制 `git diff` 字节预算。
  - **三端独立开关与工具暴露面切换**：在主模型与 UI 工具入口统一强校验 `enabled_providers`，并支持切换 `tool_surface`（`full` / `compact`）。

---

## 整体架构

```text
Antigravity 宿主与主 Agent
  ├── 4-Tab 交互式侧边栏 UI（ui/app.html，单文件 Vite + @modelcontextprotocol/ext-apps）
  │     └── ui_src/src/（constants.js / markdown.js / state.js / views.js / main.js / style.css）
  └── 统一 MCP Server（server/workbench_mcp.py）
        ├── 用户权限与审批网关（enabled_providers / codex_max_mode / execution_control / ApprovalStore）
        ├── BrowserManager（Edge / Chrome CDP :9335，独立 Profile，进程身份校验，默认后台最小化）
        │     ├── Tab 1: GeminiDriver（gemini.google.com + 外置 server/selectors.json）
        │     └── Tab 2: ChatGPTDriver（chatgpt.com + 外置 server/selectors.json）
        ├── CodexRunner（codex exec --json / resume / --worktree）
        ├── WorkspaceBundler（server/workspace_bundle.py + .gitignore / 软链接 / 密钥扫描与脱敏）
        └── JobStore / ApprovalStore / PrefsStore（${PLUGIN_DATA}/jobs.json、approvals.json、prefs.json、bundles/、exports/）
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
   运行登录引导脚本（也可在 Antigravity 打开 **Dual AI Workbench** 侧边栏「设置与模型」→ **双端登录窗**）：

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
| **工作台协同** | `open_workbench`、`workbench_doctor`、`workbench_compare`、`workbench_collaborate`、`workbench_prepare_bundle`、`workbench_upload_workspace`、`workbench_approve` | — |

此外还提供仅供侧边栏 UI 调用的 `app_*` 交互工具（`visibility: ["app"]`，后端同样强校验 `enabled_providers` 与 `codex_max_mode`）：`app_get_state`、`app_doctor`、`app_open_login`、`app_get_task_detail`、`app_poll_task`、`app_cancel_task`、`app_start_research`、`app_reply_research`、`app_confirm_research`、`app_run_compare`、`app_run_collaborate`、`app_prepare_bundle`、`app_upload_bundle`、`app_run_codex`、`app_resume_codex`、`app_resolve_approval`、`app_manage_history`、`app_manage_presets`、`app_save_preferences`。

---

## 配置与环境变量

绝大多数选项可直接在侧边栏持久化保存到 `prefs.json`（浏览器引擎、窗口模式、控制模式、工具暴露面、三端开关、Codex 权限上限/默认模式/默认推理强度、Gemini/ChatGPT 思考开关、自定义预设与默认模型）。若配置了以下环境变量，将优先覆盖持久化偏好：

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
| `DUAL_AI_STATE_DIR` | `${PLUGIN_DATA}` | 持久化数据目录：`jobs.json`、`prefs.json`、`approvals.json`、`bundles/` 与 `exports/` |

---

## 本地开发与测试

- **运行单元测试与 stdio MCP 烟雾测试**：

  ```powershell
  python -B -m pytest -v -p no:cacheprovider tests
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

- 强制使用与你日常浏览器完全隔离的独立 Edge/Chrome Profile，代码中硬性拦截指向系统默认 `User Data` 目录的配置，并在复用 CDP 端口前校验进程与 Profile 身份。
- 插件不在任何位置保存账号密码、Cookie 或 API Token；登录、二次验证与人机验证均由你在专用浏览器窗口内手动完成，插件不绕过任何身份校验或人机拦截。
- `workbench_prepare_bundle`、`workbench_upload_workspace` 与 `app_upload_bundle` 默认在上传前执行本地软链接/路径越界/`.gitignore`/敏感凭据扫描，一旦发现 `.env`、私钥或疑似密钥即阻断上传流程。

---

## 许可

本项目原创内容采用 [MITNC-1.1（MIT + No Capture）](LICENSE) 许可；它是源代码可见许可，不属于 OSI 定义的开源许可。

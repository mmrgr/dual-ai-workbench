"""Unified Antigravity MCP Server for Gemini Web, ChatGPT Web, Codex CLI, and the interactive MCP App UI."""

import asyncio
import importlib.util
import json
import logging
import os
import sys
import time
import uuid
from functools import wraps
from pathlib import Path
from urllib.parse import urlsplit

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from server.browser_manager import BrowserManager
    from server.chatgpt_driver import ChatGPTDriver
    from server.codex_runner import CodexRunner
    from server.gemini_driver import GeminiDriver
    from server.job_store import JobStore, PrefsStore, resolve_state_dir
    from server.web_common import DEFAULT_SELECTORS_PATH, public_job
    from server.workspace_bundle import prepare_bundle
else:
    from .browser_manager import BrowserManager
    from .chatgpt_driver import ChatGPTDriver
    from .codex_runner import CodexRunner
    from .gemini_driver import GeminiDriver
    from .job_store import JobStore, PrefsStore, resolve_state_dir
    from .web_common import DEFAULT_SELECTORS_PATH, public_job
    from .workspace_bundle import prepare_bundle


logging.basicConfig(stream=sys.stderr, level=logging.WARNING)

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
APP_URI = "ui://dual-ai-workbench/app.html"
DEFAULT_UI_PATH = PLUGIN_ROOT / "ui" / "app.html"

PANE_META = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "Dual AI Workbench"},
            {"type": "global", "title": "Dual AI Workbench"},
        ]
    },
}
APP_ONLY_META = {"ui": {"visibility": ["app"]}}

_FALLBACK_HTML = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Dual AI Workbench</title></head>
<body><main style="font-family:system-ui,sans-serif;padding:16px">
<h2>Dual AI Workbench</h2>
<p>UI bundle not built yet. Run <code>npm install &amp;&amp; npm run build</code> inside <code>ui_src/</code>.</p>
</main></body>
</html>"""


def _app_result(payload: dict) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
        structuredContent=payload,
    )


def _canonical_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}{parts.path}".rstrip("/")
    except ValueError:
        return url


class WorkbenchService:
    """Cohesive runtime container holding shared browser, store, prefs, drivers, and Codex runner."""

    def __init__(self, state_dir: str | Path | None = None, manager: BrowserManager | None = None):
        resolved_dir = resolve_state_dir(state_dir)
        self.store = JobStore(resolved_dir)
        self.prefs = PrefsStore(resolved_dir)
        self.manager = manager if manager is not None else BrowserManager(state_dir=resolved_dir, prefs=self.prefs)
        if getattr(self.manager, "prefs", None) is None:
            self.manager.prefs = self.prefs
        self.gemini = GeminiDriver(manager=self.manager, store=self.store, prefs=self.prefs)
        self.chatgpt = ChatGPTDriver(manager=self.manager, store=self.store, prefs=self.prefs)
        self.codex = CodexRunner(store=self.store, prefs=self.prefs, state_dir=resolved_dir)

    def provider_disabled_error(self, provider: str) -> dict | None:
        enabled = self.prefs.get().get("enabled_providers", {})
        if not enabled.get(provider, True):
            return {
                "provider": provider,
                "status": "blocked",
                "error_kind": "disabled_by_user",
                "error": f"{provider} is disabled in Dual AI Workbench preferences. Re-enable it in the side pane first.",
            }
        return None

    def codex_permission_error(self, mode: str | None, worktree: bool) -> tuple[str, dict | None]:
        prefs = self.prefs.get()
        effective_mode = (mode or prefs.get("codex_default_mode") or "read-only").strip().lower()
        max_mode = (prefs.get("codex_max_mode") or "workspace-write").strip().lower()
        if max_mode == "read-only" and effective_mode == "workspace-write":
            return effective_mode, {
                "provider": "codex",
                "status": "blocked",
                "error_kind": "permission_denied",
                "error": "Codex max permission is locked to 'read-only' in user preferences.",
            }
        if max_mode == "worktree-only" and effective_mode == "workspace-write" and not worktree:
            return effective_mode, {
                "provider": "codex",
                "status": "blocked",
                "error_kind": "permission_denied",
                "error": "Codex max permission is 'worktree-only'. Pass worktree=True or raise codex_max_mode.",
            }
        return effective_mode, None

    def _summarize_task(self, job: dict) -> dict:
        return {
            "job_id": job.get("job_id"),
            "provider": job.get("provider"),
            "status": job.get("status"),
            "title": job.get("topic") or job.get("prompt_preview") or job.get("job_id"),
            "chat_url": job.get("chat_url"),
            "cwd": job.get("cwd"),
            "worktree_path": job.get("worktree_path"),
            "branch": job.get("branch"),
            "mode": job.get("mode"),
            "model": job.get("model"),
            "model_applied": job.get("model_applied"),
            "web_search_applied": job.get("web_search_applied"),
            "effort": job.get("effort"),
            "command_count": job.get("command_count"),
            "changed_files": job.get("changed_files") or [],
            "sources_count": len(job.get("sources") or []),
            "has_report": bool(job.get("report_markdown") or job.get("final_message") or job.get("compare_data")),
            "plan_text": job.get("plan_text") or "",
            "clarification_questions": job.get("clarification_questions") or "",
            "saved_path": job.get("saved_path"),
            "duration_ms": job.get("duration_ms"),
            "error": job.get("error"),
            "created_at": job.get("created_at"),
            "updated_at": job.get("updated_at"),
        }

    def passive_snapshot(self, focus_tab: str | None = None) -> dict:
        """Build a compact state payload without ever launching a browser window."""
        browser_state = self.manager.probe_status()
        codex_probe = self.codex.probe()
        recent_raw = self.store.list_recent(limit=50)
        tasks = [self._summarize_task(j) for j in recent_raw]
        return {
            "focus_tab": focus_tab or "overview",
            "edge": browser_state,
            "codex": codex_probe,
            "tasks": tasks,
            "preferences": self.prefs.get(),
        }

    def doctor(self) -> dict:
        """Run a non-intrusive diagnostic check across dependencies, browser, Codex, selectors, and storage."""
        prefs = self.prefs.get()
        browser_state = self.manager.probe_status()
        codex_probe = self.codex.probe()

        deps = {
            name: importlib.util.find_spec(name) is not None
            for name in ("mcp", "playwright", "pytest")
        }
        profile_valid = True
        profile_error = None
        try:
            self.manager._validate_profile()
        except ValueError as exc:
            profile_valid = False
            profile_error = str(exc)

        selectors_valid = False
        selectors_error = None
        try:
            data = json.loads(DEFAULT_SELECTORS_PATH.read_text(encoding="utf-8"))
            selectors_valid = isinstance(data, dict) and "gemini" in data and "chatgpt" in data
        except (OSError, ValueError) as exc:
            selectors_error = str(exc)

        state_writable = False
        try:
            self.store.state_dir.mkdir(parents=True, exist_ok=True)
            probe_file = self.store.state_dir / ".doctor_write_test"
            probe_file.write_text("ok", encoding="utf-8")
            probe_file.unlink(missing_ok=True)
            state_writable = True
        except OSError:
            state_writable = False

        ui_built = DEFAULT_UI_PATH.is_file() and DEFAULT_UI_PATH.stat().st_size > 1000
        warnings = []
        if not browser_state.get("browser_installed"):
            warnings.append(f"Browser executable not found: {browser_state.get('browser_path')}")
        if not profile_valid:
            warnings.append(profile_error or "Invalid browser profile directory.")
        if not browser_state.get("browser_running"):
            warnings.append("Dedicated browser is stopped (it will start minimized on first web call or when opening login).")
        else:
            for pname in ("gemini", "chatgpt"):
                if browser_state["providers"][pname].get("needs_login"):
                    warnings.append(f"{pname} needs manual sign-in or human check in the dedicated browser window.")
        if not codex_probe.get("available"):
            warnings.append(f"Codex CLI unavailable: {codex_probe.get('reason')}")
        if not selectors_valid:
            warnings.append(f"selectors.json issue: {selectors_error}")
        if not state_writable:
            warnings.append(f"State directory is not writable: {self.store.state_dir}")

        steps = [
            {
                "step": "1. 环境与浏览器检查",
                "ok": bool(deps["mcp"] and deps["playwright"] and browser_state.get("browser_installed") and profile_valid and state_writable),
                "detail": f"Browser={browser_state.get('browser')} ({'found' if browser_state.get('browser_installed') else 'missing'}), window_mode={prefs.get('window_mode')}",
            },
            {
                "step": "2. 双端登录态检查",
                "ok": bool(
                    browser_state.get("browser_running")
                    and not browser_state["providers"]["gemini"]["needs_login"]
                    and not browser_state["providers"]["chatgpt"]["needs_login"]
                ),
                "detail": (
                    "Gemini & ChatGPT signed in"
                    if browser_state.get("browser_running")
                    and not browser_state["providers"]["gemini"]["needs_login"]
                    and not browser_state["providers"]["chatgpt"]["needs_login"]
                    else "Click '双端登录窗' (or launch_edge_login.ps1) to sign in manually."
                ),
            },
            {
                "step": "3. Codex CLI 就绪检查",
                "ok": bool(codex_probe.get("available")),
                "detail": codex_probe.get("version") or codex_probe.get("reason") or "Unavailable",
            },
        ]
        return {
            "ready": len(warnings) == 0,
            "dependencies": deps,
            "browser": browser_state,
            "profile_valid": profile_valid,
            "profile_error": profile_error,
            "codex": codex_probe,
            "selectors_path": str(DEFAULT_SELECTORS_PATH),
            "selectors_valid": selectors_valid,
            "ui_built": ui_built,
            "state_dir": str(self.store.state_dir),
            "state_writable": state_writable,
            "warnings": warnings,
            "steps": steps,
        }

    async def compare(
        self,
        topic: str,
        *,
        use_gemini: bool = True,
        use_chatgpt: bool = True,
        new_chat: bool = True,
        gemini_model: str | None = None,
        chatgpt_model: str | None = None,
        web_search: bool | None = True,
        thinking: bool | None = None,
        gemini_gem: str | None = None,
        chatgpt_custom: str | None = None,
        timeout_seconds: int = 180,
    ) -> dict:
        """Run Gemini Web and ChatGPT Web in parallel on one prompt and produce a structured comparison."""
        if not topic or not topic.strip():
            raise ValueError("Provide a non-empty topic.")
        if not use_gemini and not use_chatgpt:
            raise ValueError("Enable at least one of use_gemini or use_chatgpt.")

        if use_gemini:
            err = self.provider_disabled_error("gemini")
            if err:
                return err
        if use_chatgpt:
            err = self.provider_disabled_error("chatgpt")
            if err:
                return err

        job_id = f"compare_{uuid.uuid4().hex[:10]}"
        started_at = time.monotonic()
        self.store.save({
            "job_id": job_id,
            "provider": "compare",
            "status": "running",
            "topic": topic.strip()[:160],
        })

        tasks = {}
        if use_gemini:
            tasks["gemini"] = self.gemini.chat(
                prompt=topic,
                new_chat=new_chat,
                model=gemini_model,
                gem=gemini_gem,
                timeout_seconds=timeout_seconds,
            )
        if use_chatgpt:
            tasks["chatgpt"] = self.chatgpt.chat(
                prompt=topic,
                new_chat=new_chat,
                model=chatgpt_model,
                web_search=web_search,
                thinking=thinking,
                custom_gpt=chatgpt_custom,
                timeout_seconds=timeout_seconds,
            )

        keys = list(tasks.keys())
        outcomes = await asyncio.gather(*(tasks[k] for k in keys), return_exceptions=True)
        results = {}
        for k, val in zip(keys, outcomes):
            if isinstance(val, Exception):
                results[k] = {"provider": k, "error": str(val), "sources": []}
            else:
                results[k] = val

        gem_res = results.get("gemini") or {}
        gpt_res = results.get("chatgpt") or {}
        gem_sources = gem_res.get("sources") or []
        gpt_sources = gpt_res.get("sources") or []

        gem_canon = {_canonical_url(u): u for u in gem_sources}
        gpt_canon = {_canonical_url(u): u for u in gpt_sources}
        shared_keys = [k for k in gem_canon if k in gpt_canon]
        shared_sources = [gem_canon[k] for k in shared_keys]
        unique_gem = [u for c, u in gem_canon.items() if c not in gpt_canon]
        unique_gpt = [u for c, u in gpt_canon.items() if c not in gem_canon]
        all_sources = list(dict.fromkeys([*gem_sources, *gpt_sources]))

        md_parts = [f"# Dual AI Compare: {topic.strip()[:120]}\n"]
        if use_gemini:
            md_parts.append(
                f"## Gemini Web ({gem_res.get('duration_ms', '-')} ms, model_applied={gem_res.get('model_applied')})\n\n"
                + (gem_res.get("response") or f"_Error: {gem_res.get('error') or 'no output'}_")
            )
        if use_chatgpt:
            md_parts.append(
                f"## ChatGPT Web ({gpt_res.get('duration_ms', '-')} ms, model_applied={gpt_res.get('model_applied')}, web_search={gpt_res.get('web_search_applied')})\n\n"
                + (gpt_res.get("response") or f"_Error: {gpt_res.get('error') or 'no output'}_")
            )
        if all_sources:
            md_parts.append(
                "## 去重来源汇总\n"
                + f"- 双端共同引用 ({len(shared_sources)}): " + (", ".join(shared_sources) or "无") + "\n"
                + f"- Gemini 独有 ({len(unique_gem)}): " + (", ".join(unique_gem) or "无") + "\n"
                + f"- ChatGPT 独有 ({len(unique_gpt)}): " + (", ".join(unique_gpt) or "无")
            )
        report_markdown = "\n\n".join(md_parts)
        duration_ms = int((time.monotonic() - started_at) * 1000)

        any_error = any(bool(r.get("error")) for r in results.values())
        any_success = any(bool(r.get("response")) for r in results.values())
        final_status = "complete" if (any_success and not any_error) else ("partial" if any_success else "failed")

        payload = {
            "job_id": job_id,
            "provider": "compare",
            "status": final_status,
            "topic": topic.strip()[:160],
            "duration_ms": duration_ms,
            "gemini": gem_res if use_gemini else None,
            "chatgpt": gpt_res if use_chatgpt else None,
            "shared_sources": shared_sources,
            "unique_gemini_sources": unique_gem,
            "unique_chatgpt_sources": unique_gpt,
            "sources": all_sources,
            "report_markdown": report_markdown,
            "error": "; ".join(f"{k}: {v.get('error')}" for k, v in results.items() if v.get("error")) or None,
        }
        self.store.save({
            "job_id": job_id,
            "provider": "compare",
            "status": final_status,
            "topic": topic.strip()[:160],
            "duration_ms": duration_ms,
            "sources": all_sources,
            "report_markdown": report_markdown,
            "compare_data": {
                "gemini": {
                    "response": gem_res.get("response", ""),
                    "url": gem_res.get("url"),
                    "duration_ms": gem_res.get("duration_ms"),
                    "model_applied": gem_res.get("model_applied"),
                    "sources": gem_sources,
                    "error": gem_res.get("error"),
                } if use_gemini else None,
                "chatgpt": {
                    "response": gpt_res.get("response", ""),
                    "url": gpt_res.get("url"),
                    "duration_ms": gpt_res.get("duration_ms"),
                    "model_applied": gpt_res.get("model_applied"),
                    "web_search_applied": gpt_res.get("web_search_applied"),
                    "sources": gpt_sources,
                    "error": gpt_res.get("error"),
                } if use_chatgpt else None,
                "shared_sources": shared_sources,
                "unique_gemini_sources": unique_gem,
                "unique_chatgpt_sources": unique_gpt,
            },
            "error": payload["error"],
        })
        return payload

    async def cancel_task(self, task_id: str) -> dict:
        job = self.store.get(task_id)
        if job is None:
            return {"error": f"Task not found: {task_id}"}
        provider = str(job.get("provider") or "")
        if provider == "codex":
            return self.codex.cancel(task_id)
        if provider.startswith("gemini"):
            return await self.gemini.cancel_job(task_id)
        if provider.startswith("chatgpt"):
            return await self.chatgpt.cancel_job(task_id)
        if job.get("status") in {"planning", "awaiting_confirmation", "awaiting_clarification", "running"}:
            job["status"] = "cancelled"
            job["error"] = "Cancelled from Dual AI Workbench."
            self.store.save(job)
        return public_job(job)


def _guarded(svc: WorkbenchService, provider: str, fn):
    @wraps(fn)
    async def wrapper(*args, **kwargs):
        disabled = svc.provider_disabled_error(provider)
        if disabled is not None:
            return disabled
        return await fn(*args, **kwargs)

    return wrapper


def build_server(service: WorkbenchService | None = None) -> tuple[MCPServer, WorkbenchService]:
    svc = service if service is not None else WorkbenchService()
    mcp = MCPServer("dual-ai-workbench", version="1.0.0", log_level="WARNING")
    tool_surface = (os.getenv("DUAL_AI_TOOL_SURFACE") or svc.prefs.get().get("tool_surface") or "full").strip().lower()
    compact = tool_surface == "compact"

    # --- Gemini Web ---
    gemini_core = {
        "gemini_status": svc.gemini.get_status,
        "gemini_open_login": svc.gemini.open_login,
        "gemini_chat": _guarded(svc, "gemini", svc.gemini.chat),
        "gemini_deep_research": _guarded(svc, "gemini", svc.gemini.deep_research),
        "gemini_research_status": _guarded(svc, "gemini", svc.gemini.research_status),
        "gemini_confirm_research": _guarded(svc, "gemini", svc.gemini.confirm_research),
        "gemini_upload_and_ask": _guarded(svc, "gemini", svc.gemini.upload_and_ask),
        "gemini_download_file": _guarded(svc, "gemini", svc.gemini.download_file),
    }
    gemini_extra = {
        "gemini_new_chat": _guarded(svc, "gemini", svc.gemini.new_chat),
        "gemini_use_gem": _guarded(svc, "gemini", svc.gemini.use_gem),
        "gemini_list_chats": _guarded(svc, "gemini", svc.gemini.list_chats),
        "gemini_open_chat": _guarded(svc, "gemini", svc.gemini.open_chat),
        "gemini_inspect_ui": svc.gemini.inspect_ui,
    }
    for name, fn in ({**gemini_core} if compact else {**gemini_core, **gemini_extra}).items():
        mcp.add_tool(fn, name=name, description=fn.__doc__)

    # --- ChatGPT Web ---
    chatgpt_core = {
        "chatgpt_status": svc.chatgpt.get_status,
        "chatgpt_open_login": svc.chatgpt.open_login,
        "chatgpt_chat": _guarded(svc, "chatgpt", svc.chatgpt.chat),
        "chatgpt_deep_research": _guarded(svc, "chatgpt", svc.chatgpt.deep_research),
        "chatgpt_research_status": _guarded(svc, "chatgpt", svc.chatgpt.research_status),
        "chatgpt_upload_and_ask": _guarded(svc, "chatgpt", svc.chatgpt.upload_and_ask),
        "chatgpt_download_file": _guarded(svc, "chatgpt", svc.chatgpt.download_file),
    }
    chatgpt_extra = {
        "chatgpt_new_chat": _guarded(svc, "chatgpt", svc.chatgpt.new_chat),
        "chatgpt_use_custom": _guarded(svc, "chatgpt", svc.chatgpt.use_custom),
        "chatgpt_list_chats": _guarded(svc, "chatgpt", svc.chatgpt.list_chats),
        "chatgpt_open_chat": _guarded(svc, "chatgpt", svc.chatgpt.open_chat),
        "chatgpt_inspect_ui": svc.chatgpt.inspect_ui,
    }
    for name, fn in ({**chatgpt_core} if compact else {**chatgpt_core, **chatgpt_extra}).items():
        mcp.add_tool(fn, name=name, description=fn.__doc__)

    # --- Codex CLI (5 tools) ---
    async def codex_status() -> dict:
        """Check local Codex CLI availability, version, and recent Codex tasks."""
        return svc.codex.get_status()

    async def codex_run(
        prompt: str,
        cwd: str,
        mode: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        worktree: bool = False,
        images: list[str] | None = None,
        wait_seconds: int = 15,
    ) -> dict:
        """Run a scoped Codex CLI task respecting user enabled_providers and codex_max_mode guardrails."""
        disabled = svc.provider_disabled_error("codex")
        if disabled is not None:
            return disabled
        effective_mode, perm_err = svc.codex_permission_error(mode, worktree)
        if perm_err is not None:
            return perm_err
        try:
            return await svc.codex.run(
                prompt=prompt,
                cwd=cwd,
                mode=effective_mode,
                model=model,
                effort=effort,
                worktree=worktree,
                images=images,
                wait_seconds=wait_seconds,
            )
        except ValueError as exc:
            return {"status": "failed", "error": str(exc)}

    async def codex_resume(
        task_id_or_thread_id: str,
        prompt: str,
        mode: str | None = None,
        effort: str | None = None,
        wait_seconds: int = 15,
    ) -> dict:
        """Resume a prior Codex task or thread_id inside its recorded directory or worktree."""
        disabled = svc.provider_disabled_error("codex")
        if disabled is not None:
            return disabled
        if mode is not None:
            prior = svc.store.get(task_id_or_thread_id)
            inferred_worktree = bool(prior and prior.get("worktree_path"))
            _, perm_err = svc.codex_permission_error(mode, inferred_worktree)
            if perm_err is not None:
                return perm_err
        try:
            return await svc.codex.resume(
                task_id_or_thread_id=task_id_or_thread_id,
                prompt=prompt,
                mode=mode,
                effort=effort,
                wait_seconds=wait_seconds,
            )
        except ValueError as exc:
            return {"status": "failed", "error": str(exc)}

    async def codex_task_status(task_id: str | None = None, wait_seconds: int = 0) -> dict:
        """Get status and output for a Codex task, or list recent Codex tasks when task_id is omitted."""
        try:
            return await svc.codex.task_status(task_id=task_id, wait_seconds=wait_seconds)
        except ValueError as exc:
            return {"status": "failed", "error": str(exc)}

    async def codex_cancel(task_id: str) -> dict:
        """Cancel a running Codex task."""
        try:
            return svc.codex.cancel(task_id)
        except ValueError as exc:
            return {"status": "failed", "error": str(exc)}

    for name, fn in {
        "codex_status": codex_status,
        "codex_run": codex_run,
        "codex_resume": codex_resume,
        "codex_task_status": codex_task_status,
        "codex_cancel": codex_cancel,
    }.items():
        mcp.add_tool(fn, name=name, description=fn.__doc__)

    # --- Collaborative Workbench Tools ---
    async def workbench_doctor() -> dict:
        """Run a non-intrusive diagnostic check of dependencies, Edge/Chrome profile, logins, Codex CLI, and state dir."""
        return svc.doctor()

    async def workbench_compare(
        topic: str,
        use_gemini: bool = True,
        use_chatgpt: bool = True,
        new_chat: bool = True,
        gemini_model: str | None = None,
        chatgpt_model: str | None = None,
        web_search: bool | None = True,
        thinking: bool | None = None,
        gemini_gem: str | None = None,
        chatgpt_custom: str | None = None,
        timeout_seconds: int = 180,
    ) -> dict:
        """Run Gemini Web and ChatGPT Web in parallel and return both answers, timings, and deduplicated sources."""
        try:
            return await svc.compare(
                topic=topic,
                use_gemini=use_gemini,
                use_chatgpt=use_chatgpt,
                new_chat=new_chat,
                gemini_model=gemini_model,
                chatgpt_model=chatgpt_model,
                web_search=web_search,
                thinking=thinking,
                gemini_gem=gemini_gem,
                chatgpt_custom=chatgpt_custom,
                timeout_seconds=timeout_seconds,
            )
        except ValueError as exc:
            return {"provider": "compare", "status": "failed", "error": str(exc)}

    async def workbench_prepare_bundle(
        cwd: str | None = None,
        paths: list[str] | None = None,
        include_git_diff: bool = False,
        staged: bool = False,
        max_bytes: int = 180_000,
        max_files: int = 30,
        redact: bool = False,
        allow_flagged_secrets: bool = False,
    ) -> dict:
        """Bundle workspace files and/or git diff into Markdown while scanning (and optionally redacting) secrets."""
        try:
            return prepare_bundle(
                cwd=cwd,
                paths=paths,
                include_git_diff=include_git_diff,
                staged=staged,
                max_bytes=max_bytes,
                max_files=max_files,
                redact=redact,
                allow_flagged_secrets=allow_flagged_secrets,
                state_dir=svc.store.state_dir,
            )
        except ValueError as exc:
            return {"status": "failed", "error": str(exc)}

    async def workbench_upload_workspace(
        prompt: str,
        target: str = "gemini",
        cwd: str | None = None,
        paths: list[str] | None = None,
        include_git_diff: bool = False,
        staged: bool = False,
        redact: bool = False,
        allow_flagged_secrets: bool = False,
        new_chat: bool = True,
        model: str | None = None,
        timeout_seconds: int = 240,
    ) -> dict:
        """Scan and pack workspace context, block if unredacted secrets are found, or upload to Gemini/ChatGPT/both."""
        if target not in {"gemini", "chatgpt", "both"}:
            return {"status": "failed", "error": "target must be 'gemini', 'chatgpt', or 'both'."}
        targets = ("gemini", "chatgpt") if target == "both" else (target,)
        for t in targets:
            disabled = svc.provider_disabled_error(t)
            if disabled is not None:
                return disabled
        try:
            bundle = prepare_bundle(
                cwd=cwd,
                paths=paths,
                include_git_diff=include_git_diff,
                staged=staged,
                redact=redact,
                allow_flagged_secrets=allow_flagged_secrets,
                state_dir=svc.store.state_dir,
            )
        except ValueError as exc:
            return {"status": "failed", "error": str(exc)}

        if bundle.get("blocked"):
            return bundle

        bundle_path = bundle["bundle_path"]
        uploads = []
        if "gemini" in targets:
            uploads.append(("gemini", svc.gemini.upload_and_ask([bundle_path], prompt, new_chat=new_chat, model=model if target == "gemini" else None, timeout_seconds=timeout_seconds)))
        if "chatgpt" in targets:
            uploads.append(("chatgpt", svc.chatgpt.upload_and_ask([bundle_path], prompt, new_chat=new_chat, model=model if target == "chatgpt" else None, timeout_seconds=timeout_seconds)))

        outcomes = await asyncio.gather(*(coro for _, coro in uploads), return_exceptions=True)
        out = {"status": "complete", "bundle": bundle, "results": {}}
        for (name, _), val in zip(uploads, outcomes):
            out["results"][name] = {"error": str(val)} if isinstance(val, Exception) else val
        return out

    for name, fn in {
        "workbench_doctor": workbench_doctor,
        "workbench_compare": workbench_compare,
        "workbench_prepare_bundle": workbench_prepare_bundle,
        "workbench_upload_workspace": workbench_upload_workspace,
    }.items():
        mcp.add_tool(fn, name=name, description=fn.__doc__)

    # --- Side-pane entrypoint tool ---
    @mcp.tool(name="open_workbench", title="Dual AI Workbench", meta=PANE_META)
    async def open_workbench(focus_tab: str | None = None) -> CallToolResult:
        """Open the Dual AI Workbench side pane and return a passive snapshot of all three providers."""
        snapshot = svc.passive_snapshot(focus_tab=focus_tab)
        gem = snapshot["edge"]["providers"]["gemini"]
        gpt = snapshot["edge"]["providers"]["chatgpt"]
        cdx = snapshot["codex"]
        prefs = snapshot["preferences"]
        summary = (
            f"Dual AI Workbench ready ({prefs.get('browser', 'edge')}, window_mode={prefs.get('window_mode', 'minimized')}, "
            f"control={prefs.get('execution_control', 'guided')}, tools={prefs.get('tool_surface', 'full')}). "
            f"CDP ({snapshot['edge']['cdp_port']}): {'running' if snapshot['edge']['edge_running'] else 'stopped'}. "
            f"Gemini: {'needs_login' if gem['needs_login'] else 'signed_in'}. "
            f"ChatGPT: {'needs_login' if gpt['needs_login'] else 'signed_in'}. "
            f"Codex CLI: {cdx.get('version') if cdx.get('available') else 'unavailable'}. "
            f"Tracked tasks: {len(snapshot['tasks'])}."
        )
        return CallToolResult(content=[TextContent(type="text", text=summary)], structuredContent=snapshot)

    # --- App-only UI tools ---
    @mcp.tool(name="app_get_state", meta=APP_ONLY_META)
    async def app_get_state() -> CallToolResult:
        """Refresh workbench state passively for the MCP App UI."""
        return _app_result(svc.passive_snapshot())

    @mcp.tool(name="app_doctor", meta=APP_ONLY_META)
    async def app_doctor() -> CallToolResult:
        """Run full environment and login diagnostics for the MCP App UI."""
        return _app_result(svc.doctor())

    @mcp.tool(name="app_open_login", meta=APP_ONLY_META)
    async def app_open_login(provider: str = "both") -> CallToolResult:
        """Launch or focus the dedicated browser window on Gemini, ChatGPT, or both login tabs."""
        try:
            return _app_result(await svc.manager.open_login_window(provider))
        except (ValueError, RuntimeError, OSError) as exc:
            return _app_result({"error": str(exc), "needs_login": True})

    @mcp.tool(name="app_get_task_detail", meta=APP_ONLY_META)
    async def app_get_task_detail(task_id: str) -> CallToolResult:
        """Fetch full Markdown report, compare breakdown, source links, or Codex diff for one stored task."""
        job = svc.store.get(task_id)
        if job is None:
            return _app_result({"error": f"Task not found: {task_id}"})
        return _app_result(public_job(job))

    @mcp.tool(name="app_cancel_task", meta=APP_ONLY_META)
    async def app_cancel_task(task_id: str) -> CallToolResult:
        """Cancel a running Codex, Deep Research, or web chat task (attempting to click Stop cleanly)."""
        return _app_result(await svc.cancel_task(task_id))

    @mcp.tool(name="app_reply_research", meta=APP_ONLY_META)
    async def app_reply_research(job_id: str, reply: str) -> CallToolResult:
        """Submit a clarification reply (ChatGPT) or plan refinement note (Gemini) directly from the side pane."""
        job = svc.store.get(job_id)
        if job is None:
            return _app_result({"error": f"Task not found: {job_id}"})
        provider = job.get("provider")
        if provider == "chatgpt_research":
            res = await svc.chatgpt.research_status(job_id=job_id, clarification_reply=reply, wait_seconds=5)
            return _app_result(res)
        if provider == "gemini_research":
            res = await svc.gemini.confirm_research(job_id=job_id, note=reply)
            return _app_result(res)
        return _app_result({"error": f"Task {job_id} ({provider}) does not accept research replies."})

    @mcp.tool(name="app_confirm_research", meta=APP_ONLY_META)
    async def app_confirm_research(job_id: str, note: str | None = None) -> CallToolResult:
        """Confirm and start a waiting Gemini or ChatGPT Deep Research job directly from the side pane."""
        job = svc.store.get(job_id)
        if job is None:
            return _app_result({"error": f"Task not found: {job_id}"})
        provider = job.get("provider")
        if provider == "gemini_research":
            return _app_result(await svc.gemini.confirm_research(job_id=job_id, note=note))
        if provider == "chatgpt_research":
            msg = (note or "").strip() or "Please proceed directly with full Deep Research using those assumptions and return a cited Markdown report."
            return _app_result(await svc.chatgpt.research_status(job_id=job_id, clarification_reply=msg, wait_seconds=5))
        return _app_result({"error": f"Task {job_id} ({provider}) is not a Deep Research job."})

    @mcp.tool(name="app_run_compare", meta=APP_ONLY_META)
    async def app_run_compare(
        topic: str,
        use_gemini: bool = True,
        use_chatgpt: bool = True,
        web_search: bool | None = True,
        gemini_model: str | None = None,
        chatgpt_model: str | None = None,
        gemini_gem: str | None = None,
        chatgpt_custom: str | None = None,
    ) -> CallToolResult:
        """Execute a live dual-provider comparison directly from the side pane UI."""
        try:
            res = await svc.compare(
                topic=topic,
                use_gemini=use_gemini,
                use_chatgpt=use_chatgpt,
                web_search=web_search,
                gemini_model=gemini_model,
                chatgpt_model=chatgpt_model,
                gemini_gem=gemini_gem,
                chatgpt_custom=chatgpt_custom,
            )
            return _app_result(res)
        except ValueError as exc:
            return _app_result({"error": str(exc)})

    @mcp.tool(name="app_prepare_bundle", meta=APP_ONLY_META)
    async def app_prepare_bundle(
        cwd: str | None = None,
        paths: list[str] | None = None,
        include_git_diff: bool = False,
        staged: bool = False,
        redact: bool = False,
    ) -> CallToolResult:
        """Scan and bundle workspace files/diff for review from the side pane UI."""
        try:
            return _app_result(
                prepare_bundle(
                    cwd=cwd,
                    paths=paths,
                    include_git_diff=include_git_diff,
                    staged=staged,
                    redact=redact,
                    state_dir=svc.store.state_dir,
                )
            )
        except ValueError as exc:
            return _app_result({"status": "failed", "error": str(exc)})

    @mcp.tool(name="app_save_preferences", meta=APP_ONLY_META)
    async def app_save_preferences(
        gemini_model: str | None = None,
        chatgpt_model: str | None = None,
        codex_model: str | None = None,
        codex_effort: str | None = None,
        codex_default_mode: str | None = None,
        browser: str | None = None,
        window_mode: str | None = None,
        execution_control: str | None = None,
        tool_surface: str | None = None,
        enabled_providers: dict | None = None,
        codex_max_mode: str | None = None,
        custom_presets: list[dict] | None = None,
    ) -> CallToolResult:
        """Persist model, browser stealth, provider governance, and custom preset settings to prefs.json."""
        updates = {}
        raw_map = {
            "gemini_model": gemini_model,
            "chatgpt_model": chatgpt_model,
            "codex_model": codex_model,
            "codex_effort": codex_effort,
            "codex_default_mode": codex_default_mode,
            "browser": browser,
            "window_mode": window_mode,
            "execution_control": execution_control,
            "tool_surface": tool_surface,
            "enabled_providers": enabled_providers,
            "codex_max_mode": codex_max_mode,
            "custom_presets": custom_presets,
        }
        # Preserve explicit None clears for nullable model overrides when provided alongside form saves,
        # while ignoring unset governance fields on partial toggles (like flipping one provider switch).
        for k, v in raw_map.items():
            if v is not None or k in {"gemini_model", "chatgpt_model", "codex_model"} and (
                codex_effort is not None or codex_default_mode is not None or browser is not None
            ):
                updates[k] = v
        try:
            saved = svc.prefs.save(updates)
            return _app_result({"preferences": saved, "snapshot": svc.passive_snapshot()})
        except ValueError as exc:
            return _app_result({"error": str(exc)})

    # --- UI Resource ---
    @mcp.resource(
        APP_URI,
        name="Dual AI Workbench",
        mime_type="text/html;profile=mcp-app",
        meta={"ui": {"prefersBorder": False}},
    )
    def app_html() -> str:
        override = os.getenv("DUAL_AI_APP_HTML")
        path = Path(override).expanduser().resolve() if override else DEFAULT_UI_PATH
        if path.is_file():
            return path.read_text(encoding="utf-8")
        return _FALLBACK_HTML

    return mcp, svc


server, _service = build_server()

if __name__ == "__main__":
    server.run(transport="stdio")

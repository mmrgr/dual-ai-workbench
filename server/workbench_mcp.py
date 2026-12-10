"""Unified Antigravity MCP Server for Gemini Web, ChatGPT Web, Codex CLI, and the interactive MCP App UI."""

import asyncio
import hashlib
import importlib.util
import inspect
import json
import logging
import os
import sys
import time
import uuid
from functools import wraps
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from server.browser_manager import BrowserManager, minimized_browser
    from server.chatgpt_driver import ChatGPTDriver
    from server.codex_runner import CodexRunner
    from server.gemini_driver import GeminiDriver
    from server.job_store import ApprovalStore, JobStore, PrefsStore, resolve_state_dir
    from server.web_common import DEFAULT_SELECTORS_PATH, public_job
    from server.workspace_bundle import prepare_bundle, redact_text
else:
    from .browser_manager import BrowserManager, minimized_browser
    from .chatgpt_driver import ChatGPTDriver
    from .codex_runner import CodexRunner
    from .gemini_driver import GeminiDriver
    from .job_store import ApprovalStore, JobStore, PrefsStore, resolve_state_dir
    from .web_common import DEFAULT_SELECTORS_PATH, public_job
    from .workspace_bundle import prepare_bundle, redact_text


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
        query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                           if not k.lower().startswith("utm_") and k.lower() not in {"gclid", "fbclid"}])
        return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), query, ""))
    except ValueError:
        return url


class WorkbenchService:
    """Cohesive runtime container holding shared browser, store, prefs, drivers, and Codex runner."""

    def __init__(self, state_dir: str | Path | None = None, manager: BrowserManager | None = None):
        resolved_dir = resolve_state_dir(state_dir)
        self.store = JobStore(resolved_dir)
        self.prefs = PrefsStore(resolved_dir)
        self.approvals = ApprovalStore(resolved_dir)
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

    def authorize_action(
        self,
        action: str,
        providers: tuple[str, ...],
        *,
        mode: str | None = None,
        worktree: bool = False,
        high_impact: bool = False,
        approval_id: str | None = None,
        arguments: dict | None = None,
    ) -> dict | None:
        if mode is not None:
            _, denied = self.codex_permission_error(mode, worktree)
            if denied:
                return denied
        for provider in providers:
            denied = self.provider_disabled_error(provider)
            if denied:
                return denied
        if not high_impact or self.prefs.get()["execution_control"] != "guided":
            return None
        args = {k: v for k, v in (arguments or {}).items() if k != "approval_id"}
        text = args.get("prompt") or args.get("topic") or ""
        preview = redact_text(" ".join(text.split()))[0]
        if len(preview) > 180:
            preview = preview[:177] + "..."
        scope = [f"{k}={args[k]}" for k in
                 ("cwd", "ground_cwd", "task_id_or_thread_id", "paths", "file_paths", "images", "include_git_diff",
                  "staged", "redact", "allow_flagged_secrets", "auto_confirm")
                 if args.get(k) is not None]
        summary = "; ".join(filter(None, [
            f"{action} → {' + '.join(providers)}",
            args.get("mode") if args.get("mode") != mode else None,
            f"{mode} ({'worktree' if worktree else 'workspace'})" if mode else None,
            preview, *scope,
        ]))
        # Bind the exact request without persisting the full prompt in approval history.
        binding = hashlib.sha256(json.dumps([providers, mode, worktree, args], sort_keys=True).encode("utf-8")).hexdigest()
        return self.approvals.require(action, summary, binding, approval_id)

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
            "pending_approvals": self.approvals.pending(),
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
        if browser_state.get("cdp_conflict"):
            warnings.append(f"CDP conflict on port {browser_state['cdp_port']}: {browser_state['cdp_conflict_reason']}")
        elif not browser_state.get("browser_running"):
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
        gemini_thinking_level: str | None = None,
        chatgpt_model: str | None = None,
        web_search: bool | None = True,
        thinking: bool | None = None,
        gemini_gem: str | None = None,
        chatgpt_custom: str | None = None,
        timeout_seconds: int = 180,
        grounded_context: str | None = None,
        grounding_task_id: str | None = None,
    ) -> dict:
        """Run Gemini Web and ChatGPT Web in parallel on one prompt and produce a structured comparison."""
        if not topic or not topic.strip():
            raise ValueError("Provide a non-empty topic.")
        if not use_gemini and not use_chatgpt:
            raise ValueError("Enable at least one of use_gemini or use_chatgpt.")

        providers = tuple(name for name, enabled in (("gemini", use_gemini), ("chatgpt", use_chatgpt)) if enabled)
        denied = self.authorize_action("workbench_compare", providers)
        if denied:
            return denied

        job_id = f"compare_{uuid.uuid4().hex[:10]}"
        started_at = time.monotonic()
        self.store.save({
            "job_id": job_id,
            "provider": "compare",
            "status": "running",
            "topic": topic.strip()[:160],
        })

        prompt = f"{topic}\n\nLocal repository context:\n{grounded_context}" if grounded_context else topic
        tasks = {}
        if use_gemini:
            tasks["gemini"] = self.gemini.chat(
                prompt=prompt,
                new_chat=new_chat,
                model=gemini_model,
                thinking_level=gemini_thinking_level,
                gem=gemini_gem,
                timeout_seconds=timeout_seconds,
            )
        if use_chatgpt:
            tasks["chatgpt"] = self.chatgpt.chat(
                prompt=prompt,
                new_chat=new_chat,
                model=chatgpt_model,
                web_search=web_search,
                thinking=thinking,
                custom_gpt=chatgpt_custom,
                timeout_seconds=timeout_seconds,
            )

        keys = list(tasks.keys())
        try:
            outcomes = await asyncio.gather(*(tasks[k] for k in keys), return_exceptions=True)
        except asyncio.CancelledError:
            job = self.store.get(job_id)
            self.store.save({**job, "status": "cancelled", "error": "Comparison interrupted."})
            raise
        results = {}
        for k, val in zip(keys, outcomes):
            if isinstance(val, BaseException):
                results[k] = {"provider": k, "error": str(val) or type(val).__name__, "sources": []}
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
        all_sources = [*gem_canon.values(), *unique_gpt]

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

        any_error = any(r.get("error") or not r.get("response") for r in results.values())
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
        if grounding_task_id:
            payload["grounding_task_id"] = grounding_task_id
        if (self.store.get(job_id) or {}).get("status") == "cancelled":
            payload["status"] = final_status = "cancelled"
        self.store.save({
            "job_id": job_id,
            "provider": "compare",
            "status": final_status,
            **({"grounding_task_id": grounding_task_id} if grounding_task_id else {}),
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

    async def collaborate(
        self,
        topic: str,
        mode: str = "compare",
        ground_cwd: str | None = None,
        new_chat: bool = True,
        gemini_model: str | None = None,
        chatgpt_model: str | None = None,
        web_search: bool = True,
        approval_id: str | None = None,
        timeout_seconds: int = 180,
        *,
        gemini_thinking_level: str | None = None,
        chatgpt_thinking: bool | None = None,
        codex_model: str | None = None,
        codex_effort: str | None = None,
        from_app: bool = False,
    ) -> dict:
        if mode not in {"compare", "plan_critique", "debate", "research_verify"}:
            raise ValueError("Unknown collaboration mode.")
        if not topic.strip() or timeout_seconds <= 0:
            raise ValueError("Provide a non-empty topic and positive timeout_seconds.")
        providers = ("gemini", "chatgpt", "codex") if ground_cwd else ("gemini", "chatgpt")
        args = dict(topic=topic, mode=mode, ground_cwd=ground_cwd, new_chat=new_chat, gemini_model=gemini_model,
                    chatgpt_model=chatgpt_model, web_search=web_search, timeout_seconds=timeout_seconds,
                    gemini_thinking_level=gemini_thinking_level, chatgpt_thinking=chatgpt_thinking,
                    codex_model=codex_model, codex_effort=codex_effort)
        denied = self.authorize_action("workbench_collaborate", providers, mode="read-only" if ground_cwd else None,
                                       high_impact=not from_app and (bool(ground_cwd) or mode != "compare"),
                                       approval_id=approval_id, arguments=args)
        if denied:
            return denied

        job = None
        grounding_id = None
        rounds = {}
        synthesis = ""
        context = ""
        error = None
        started_at = time.monotonic()
        deadline = started_at + timeout_seconds

        async def ask(provider: str, stage: str, prompt: str, *, fresh: bool = True) -> dict:
            if (self.store.get(job["job_id"]) or {}).get("status") == "cancelled":
                return {"error": "Collaboration cancelled."}
            denied = self.authorize_action("workbench_collaborate", (provider,))
            if denied:
                result = denied
            else:
                options = dict(new_chat=fresh, timeout_seconds=max(1, int(deadline - time.monotonic())))
                try:
                    if provider == "gemini":
                        result = await self.gemini.chat(
                            prompt=prompt,
                            model=gemini_model,
                            thinking_level=gemini_thinking_level,
                            **options,
                        )
                    else:
                        model = chatgpt_model or ("Thinking" if mode == "plan_critique" else None)
                        result = await self.chatgpt.chat(
                            prompt=prompt,
                            model=model,
                            web_search=web_search,
                            thinking=chatgpt_thinking,
                            **options,
                        )
                except Exception as exc:
                    result = {"error": str(exc)}
            if not result.get("response"):
                result.setdefault("error", "No response was returned.")
            rounds[stage] = {**result, "provider": provider}
            return result

        def evidence(result):
            return (result.get("response") or "[No answer returned]") + "\n\nSources:\n" + "\n".join(result.get("sources") or [])

        async def execute():
            nonlocal job, grounding_id, context, synthesis
            if ground_cwd:
                ground = await self.codex.run(
                    prompt=("Read the local repository as context for the question below. Summarize relevant "
                            "files, interfaces, constraints, and observed evidence. Do not change files or "
                            "include credentials, secrets, or unrelated file contents.\n\n" + topic),
                    cwd=ground_cwd, mode="read-only", model=codex_model, effort=codex_effort, wait_seconds=0,
                )
                grounding_id = ground.get("job_id")
                while grounding_id and ground.get("status") == "running":
                    ground = await self.codex.task_status(grounding_id, wait_seconds=5)
                if ground.get("status") != "complete" or not ground.get("final_message"):
                    raise ValueError(ground.get("error") or "Codex did not return local repository context.")
                context = redact_text(ground["final_message"])[0].strip()[:12_000]

            if mode == "compare":
                return await self.compare(topic, new_chat=new_chat, gemini_model=gemini_model,
                                          gemini_thinking_level=gemini_thinking_level,
                                          chatgpt_model=chatgpt_model, web_search=web_search,
                                          thinking=chatgpt_thinking,
                                          timeout_seconds=max(1, int(deadline - time.monotonic())),
                                          grounded_context=context, grounding_task_id=grounding_id)

            job = self.store.record_activity("collaborate", topic, status="running", mode=mode, cwd=ground_cwd)
            brief = f"Question:\n{topic}" + (f"\n\nLocal repository context:\n{context}" if context else "")
            if mode == "plan_critique":
                plan = await ask("chatgpt", "Plan", brief + "\n\nDraft a structured plan with alternatives, constraints, steps and acceptance checks.", fresh=new_chat)
                if plan.get("response"):
                    critique = await ask("gemini", "Independent critique", brief + "\n\nIndependently test the plan below: identify failure modes, omissions and validation gaps.\n\n" + evidence(plan), fresh=new_chat)
                    if critique.get("response"):
                        synthesis = (await ask("chatgpt", "Synthesis", brief + "\n\nRevise the plan using the independent critique. Explain which changes you accept, remaining risks and how to verify the result.\n\nPlan:\n" + evidence(plan) + "\n\nCritique:\n" + evidence(critique))).get("response", "")
            elif mode == "debate":
                opening = brief + "\n\nAnswer independently. State your position, evidence, and uncertainty."
                gem, gpt = await asyncio.gather(
                    ask("gemini", "Round 1 — Gemini", opening, fresh=new_chat),
                    ask("chatgpt", "Round 1 — ChatGPT", opening, fresh=new_chat),
                )
                if gem.get("response") and gpt.get("response"):
                    instructions = brief + "\n\nCross-rebut the other model's opening: check evidence, concede valid points and identify unresolved disagreements.\n\n"
                    gem_reply, gpt_reply = await asyncio.gather(
                        ask("gemini", "Round 2 — Gemini", instructions + "ChatGPT opening:\n" + evidence(gpt), fresh=False),
                        ask("chatgpt", "Round 2 — ChatGPT", instructions + "Gemini opening:\n" + evidence(gem), fresh=False),
                    )
                    if gem_reply.get("response") and gpt_reply.get("response"):
                        transcript = "\n\n".join(f"{stage}:\n{evidence(result)}" for stage, result in rounds.items())
                        synthesis = (await ask("chatgpt", "Synthesis", brief + "\n\nSummarize consensus, open disagreements and what evidence would resolve them.\n\n" + transcript)).get("response", "")
            else:
                findings = await ask("gemini", "Cited findings", brief + "\n\nGather cited findings. Give primary source URLs, publication dates and exactly what each source supports.", fresh=new_chat)
                if findings.get("response"):
                    synthesis = (await ask("chatgpt", "Evidence audit", brief + "\n\nAudit each material finding against the cited sources. Check dates, coverage and conflicts; mark anything you could not verify and conclude what the evidence supports.\n\n" + evidence(findings), fresh=new_chat)).get("response", "")

        try:
            with minimized_browser():
                comparison = await asyncio.wait_for(execute(), timeout=timeout_seconds)
            if comparison is not None:
                return comparison
        except asyncio.TimeoutError:
            if grounding_id and not job and not context:
                self.codex.cancel(grounding_id)
            error = "Collaboration timed out."
        except ValueError as exc:
            error = str(exc)
        except asyncio.CancelledError:
            if job:
                self.store.save({**job, "status": "cancelled", "error": "Collaboration interrupted."})
            elif grounding_id and not context:
                self.codex.cancel(grounding_id)
            raise

        if job is None:
            return {"provider": "collaborate", "status": "failed", "error": error, "grounding_task_id": grounding_id}
        errors = [f"{stage}: {r['error']}" for stage, r in rounds.items() if r.get("error")]
        if error:
            errors.append(error)
        sources = {}
        ordered_rounds = list(rounds)
        if mode == "debate":
            ordered_rounds = [stage for stage in (
                "Round 1 — Gemini", "Round 1 — ChatGPT", "Round 2 — Gemini", "Round 2 — ChatGPT", "Synthesis"
            ) if stage in rounds]
        report = [f"# {mode.replace('_', ' ').title()}: {topic.strip()[:120]}"]
        for stage in ordered_rounds:
            result = rounds[stage]
            for url in result.get("sources") or []:
                sources.setdefault(_canonical_url(url), url)
            report.append(f"## {stage}\n\n{result.get('response') or result.get('error')}")
        if sources:
            report.append("## Sources\n\n" + "\n".join(f"- {url}" for url in sources.values()))
        status = "complete" if synthesis and not errors else ("partial" if any(r.get("response") for r in rounds.values()) else "failed")
        if (self.store.get(job["job_id"]) or {}).get("status") == "cancelled":
            status = "cancelled"
        return self.store.save({
            **job, "status": status, "error": "; ".join(errors) or None, "grounding_task_id": grounding_id,
            "rounds": {stage: rounds[stage] for stage in ordered_rounds}, "synthesis": synthesis,
            "sources": list(sources.values()), "report_markdown": "\n\n".join(report),
            "duration_ms": int((time.monotonic() - started_at) * 1000),
        })

    async def cancel_task(self, task_id: str) -> dict:
        job = self.store.get(task_id)
        if job is None:
            return {"error": f"Task not found: {task_id}"}
        provider = str(job.get("provider") or "")
        base_provider = provider.split("_", 1)[0]
        denied = self.authorize_action("app_cancel_task", (base_provider,))
        if denied:
            return denied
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


GUIDED_WEB_ACTIONS = {
    "gemini_deep_research", "chatgpt_deep_research", "gemini_upload_and_ask", "chatgpt_upload_and_ask",
}


def _guarded(svc: WorkbenchService, action: str, provider: str, fn):
    signature = inspect.signature(fn)
    high_impact = action in GUIDED_WEB_ACTIONS

    @wraps(fn)
    async def wrapper(*args, approval_id=None, **kwargs):
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        denied = svc.authorize_action(action, (provider,), high_impact=high_impact,
                                      approval_id=approval_id, arguments=dict(bound.arguments))
        return denied if denied else await fn(*args, **kwargs)

    if high_impact:
        approval = inspect.Parameter("approval_id", inspect.Parameter.KEYWORD_ONLY, default=None, annotation=str | None)
        parameters = list(signature.parameters.values())
        position = next((i for i, parameter in enumerate(parameters) if parameter.kind == inspect.Parameter.VAR_KEYWORD), len(parameters))
        parameters.insert(position, approval)
        wrapper.__signature__ = signature.replace(parameters=parameters)
        wrapper.__doc__ += " In Guided mode, retry with an approved approval_id."
    return wrapper


def build_server(service: WorkbenchService | None = None) -> tuple[MCPServer, WorkbenchService]:
    svc = service if service is not None else WorkbenchService()
    mcp = MCPServer("dual-ai-workbench", version="0.3.0", log_level="WARNING")
    tool_surface = (os.getenv("DUAL_AI_TOOL_SURFACE") or svc.prefs.get().get("tool_surface") or "full").strip().lower()
    compact = tool_surface == "compact"

    # --- Gemini Web ---
    gemini_core = {
        "gemini_status": svc.gemini.get_status,
        "gemini_open_login": svc.gemini.open_login,
        "gemini_chat": svc.gemini.chat,
        "gemini_deep_research": svc.gemini.deep_research,
        "gemini_research_status": svc.gemini.research_status,
        "gemini_confirm_research": svc.gemini.confirm_research,
        "gemini_upload_and_ask": svc.gemini.upload_and_ask,
        "gemini_download_file": svc.gemini.download_file,
    }
    gemini_extra = {
        "gemini_new_chat": svc.gemini.new_chat,
        "gemini_use_gem": svc.gemini.use_gem,
        "gemini_list_chats": svc.gemini.list_chats,
        "gemini_open_chat": svc.gemini.open_chat,
        "gemini_inspect_ui": svc.gemini.inspect_ui,
    }
    for name, fn in ({**gemini_core} if compact else {**gemini_core, **gemini_extra}).items():
        fn = _guarded(svc, name, "gemini", fn)
        mcp.add_tool(fn, name=name, description=fn.__doc__)

    # --- ChatGPT Web ---
    chatgpt_core = {
        "chatgpt_status": svc.chatgpt.get_status,
        "chatgpt_open_login": svc.chatgpt.open_login,
        "chatgpt_chat": svc.chatgpt.chat,
        "chatgpt_deep_research": svc.chatgpt.deep_research,
        "chatgpt_research_status": svc.chatgpt.research_status,
        "chatgpt_upload_and_ask": svc.chatgpt.upload_and_ask,
        "chatgpt_download_file": svc.chatgpt.download_file,
    }
    chatgpt_extra = {
        "chatgpt_new_chat": svc.chatgpt.new_chat,
        "chatgpt_use_custom": svc.chatgpt.use_custom,
        "chatgpt_list_chats": svc.chatgpt.list_chats,
        "chatgpt_open_chat": svc.chatgpt.open_chat,
        "chatgpt_inspect_ui": svc.chatgpt.inspect_ui,
    }
    for name, fn in ({**chatgpt_core} if compact else {**chatgpt_core, **chatgpt_extra}).items():
        fn = _guarded(svc, name, "chatgpt", fn)
        mcp.add_tool(fn, name=name, description=fn.__doc__)

    # --- Codex CLI (5 tools) ---
    async def codex_status() -> dict:
        """Check local Codex CLI availability, version, and recent Codex tasks."""
        denied = svc.authorize_action("codex_status", ("codex",))
        if denied:
            return denied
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
        approval_id: str | None = None,
    ) -> dict:
        """Run a scoped Codex CLI task. In Guided mode, workspace-write requires approval."""
        args = dict(prompt=prompt, cwd=cwd, model=model, effort=effort, images=images, wait_seconds=wait_seconds)
        effective_mode = (mode or svc.prefs.get().get("codex_default_mode") or "read-only").strip().lower()
        args["mode"] = effective_mode
        denied = svc.authorize_action("codex_run", ("codex",), mode=effective_mode, worktree=worktree,
                                      high_impact=effective_mode == "workspace-write", approval_id=approval_id, arguments=args)
        if denied:
            return denied
        try:
            return await svc.codex.run(
                prompt=prompt, cwd=cwd, mode=effective_mode, model=model, effort=effort,
                worktree=worktree, images=images, wait_seconds=wait_seconds,
            )
        except ValueError as exc:
            return {"status": "failed", "error": str(exc)}

    async def codex_resume(
        task_id_or_thread_id: str,
        prompt: str,
        mode: str | None = None,
        effort: str | None = None,
        wait_seconds: int = 15,
        approval_id: str | None = None,
    ) -> dict:
        """Resume a prior Codex task or thread_id. Guided approval applies to inherited workspace-write too."""
        parent = svc.codex.find_job(task_id_or_thread_id)
        prefs = svc.prefs.get()
        effective_mode = (mode or (parent or {}).get("mode") or prefs.get("codex_default_mode") or "read-only").strip().lower()
        inferred_worktree = bool(parent and parent.get("worktree_path"))
        target = parent["job_id"] if parent else task_id_or_thread_id
        args = dict(task_id_or_thread_id=target, prompt=prompt, mode=effective_mode, effort=effort,
                    wait_seconds=wait_seconds, thread_id=(parent or {}).get("thread_id"),
                    cwd=(parent or {}).get("worktree_path") or (parent or {}).get("cwd"))
        denied = svc.authorize_action("codex_resume", ("codex",), mode=effective_mode, worktree=inferred_worktree,
                                      high_impact=bool(parent) and effective_mode == "workspace-write",
                                      approval_id=approval_id, arguments=args)
        if denied:
            return denied
        if parent is None:
            return {"status": "failed", "error": f"No prior Codex task or thread found for {task_id_or_thread_id!r}."}
        try:
            return await svc.codex.resume(
                task_id_or_thread_id=target, prompt=prompt, mode=effective_mode, effort=effort, wait_seconds=wait_seconds,
            )
        except ValueError as exc:
            return {"status": "failed", "error": str(exc)}

    async def codex_task_status(task_id: str | None = None, wait_seconds: int = 0) -> dict:
        """Get status and output for a Codex task, or list recent Codex tasks when task_id is omitted."""
        denied = svc.authorize_action("codex_task_status", ("codex",))
        if denied:
            return denied
        try:
            return await svc.codex.task_status(task_id=task_id, wait_seconds=wait_seconds)
        except ValueError as exc:
            return {"status": "failed", "error": str(exc)}

    async def codex_cancel(task_id: str) -> dict:
        """Cancel a running Codex task."""
        denied = svc.authorize_action("codex_cancel", ("codex",))
        if denied:
            return denied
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
        gemini_thinking_level: str | None = None,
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
                gemini_thinking_level=gemini_thinking_level,
                chatgpt_model=chatgpt_model,
                web_search=web_search,
                thinking=thinking,
                gemini_gem=gemini_gem,
                chatgpt_custom=chatgpt_custom,
                timeout_seconds=timeout_seconds,
            )
        except ValueError as exc:
            return {"provider": "compare", "status": "failed", "error": str(exc)}

    async def workbench_collaborate(
        topic: str,
        mode: Literal["compare", "plan_critique", "debate", "research_verify"] = "compare",
        ground_cwd: str | None = None,
        new_chat: bool = True,
        gemini_model: str | None = None,
        chatgpt_model: str | None = None,
        web_search: bool = True,
        approval_id: str | None = None,
        timeout_seconds: int = 180,
        gemini_thinking_level: str | None = None,
        chatgpt_thinking: bool | None = None,
        codex_model: str | None = None,
        codex_effort: str | None = None,
    ) -> dict:
        """Compare, plan and critique, debate, or audit sources. Grounding shares a read-only Codex repo summary with both web providers."""
        try:
            return await svc.collaborate(
                topic, mode, ground_cwd, new_chat, gemini_model, chatgpt_model,
                web_search, approval_id, timeout_seconds,
                gemini_thinking_level=gemini_thinking_level,
                chatgpt_thinking=chatgpt_thinking,
                codex_model=codex_model,
                codex_effort=codex_effort,
            )
        except (ValueError, OSError, RuntimeError) as exc:
            return {"provider": "collaborate", "status": "failed", "error": str(exc)}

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

    async def _run_workspace_upload(
        svc: WorkbenchService,
        *,
        prompt: str,
        target: str,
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
        targets = ("gemini", "chatgpt") if target == "both" else (target,)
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

        audit_fields = {
            "files": bundle["files_included"],
            "redactions_applied": bundle["redactions_applied"],
            "git_diff_included": bundle["git_diff_included"],
        }
        if bundle["status"] != "ready":
            for name in targets:
                svc.store.record_activity(
                    "upload_audit",
                    "Workspace bundle upload",
                    status=bundle["status"],
                    target=name,
                    **audit_fields,
                )
            return bundle

        async def upload(name: str) -> dict:
            audit = svc.store.record_activity(
                "upload_audit",
                "Workspace bundle upload",
                status="running",
                target=name,
                **audit_fields,
            )
            try:
                driver = getattr(svc, name)
                result = await driver.upload_and_ask(
                    [bundle["bundle_path"]],
                    prompt,
                    new_chat=new_chat,
                    model=model if target != "both" else None,
                    timeout_seconds=timeout_seconds,
                )
                audit["status"] = "failed" if result.get("error") else "complete"
                return result
            except asyncio.CancelledError:
                audit["status"] = "cancelled"
                raise
            except Exception as exc:
                audit["status"] = "failed"
                return {"error": str(exc)}
            finally:
                svc.store.save(audit)

        with minimized_browser():
            results = dict(zip(targets, await asyncio.gather(*(upload(name) for name in targets))))
        failures = sum(bool(result.get("error")) for result in results.values())
        status = "complete" if not failures else ("failed" if failures == len(targets) else "partial")
        return {"status": status, "bundle": bundle, "results": results}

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
        approval_id: str | None = None,
    ) -> dict:
        """Scan and pack workspace context, block if unredacted secrets are found, or upload to Gemini/ChatGPT/both."""
        args = dict(prompt=prompt, target=target, cwd=cwd, paths=paths, include_git_diff=include_git_diff,
                    staged=staged, redact=redact, allow_flagged_secrets=allow_flagged_secrets,
                    new_chat=new_chat, model=model, timeout_seconds=timeout_seconds)
        if target not in {"gemini", "chatgpt", "both"}:
            return {"status": "failed", "error": "target must be 'gemini', 'chatgpt', or 'both'."}
        targets = ("gemini", "chatgpt") if target == "both" else (target,)
        denied = svc.authorize_action("workbench_upload_workspace", targets, high_impact=True,
                                      approval_id=approval_id, arguments=args)
        if denied:
            return denied
        return await _run_workspace_upload(
            svc,
            prompt=prompt,
            target=target,
            cwd=cwd,
            paths=paths,
            include_git_diff=include_git_diff,
            staged=staged,
            redact=redact,
            allow_flagged_secrets=allow_flagged_secrets,
            new_chat=new_chat,
            model=model,
            timeout_seconds=timeout_seconds,
        )

    async def workbench_approve(approval_id: str, decision: Literal["approve", "reject"]) -> dict:
        """Record the user's explicit approve/reject decision. Never call this on your own authority."""
        try:
            return svc.approvals.resolve(approval_id, decision)
        except ValueError as exc:
            return {"status": "failed", "error": str(exc)}

    for name, fn in {
        "workbench_doctor": workbench_doctor,
        "workbench_compare": workbench_compare,
        "workbench_collaborate": workbench_collaborate,
        "workbench_prepare_bundle": workbench_prepare_bundle,
        "workbench_upload_workspace": workbench_upload_workspace,
        "workbench_approve": workbench_approve,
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

    @mcp.tool(name="app_resolve_approval", meta=APP_ONLY_META)
    async def app_resolve_approval(approval_id: str, decision: Literal["approve", "reject"]) -> CallToolResult:
        """Approve or reject one pending action from the side pane."""
        return _app_result(await workbench_approve(approval_id, decision))

    @mcp.tool(name="app_manage_history", meta=APP_ONLY_META)
    async def app_manage_history(
        action: Literal["clear", "export"],
        keep_active: bool = True,
        older_than_days: int | None = None,
        format: Literal["markdown", "json"] = "markdown",
        task_id: str | None = None,
    ) -> CallToolResult:
        """Export history or remove records (without deleting reports or worktrees)."""
        try:
            if action == "export":
                return _app_result(svc.store.export_tasks(format, task_id))
            return _app_result(svc.store.clear_history(keep_active, older_than_days))
        except ValueError as exc:
            return _app_result({"status": "failed", "error": str(exc)})

    @mcp.tool(name="app_manage_presets", meta=APP_ONLY_META)
    async def app_manage_presets(action: Literal["import", "export"], content: str = "") -> CallToolResult:
        """Export custom presets or replace them with a validated JSON array."""
        try:
            if action == "export":
                return _app_result({"content": svc.prefs.export_presets()})
            if not content:
                raise ValueError("Supply a preset JSON file.")
            return _app_result({"preferences": svc.prefs.import_presets(content)})
        except ValueError as exc:
            return _app_result({"error": str(exc)})

    @mcp.tool(name="app_doctor", meta=APP_ONLY_META)
    async def app_doctor() -> CallToolResult:
        """Run full environment and login diagnostics for the MCP App UI."""
        return _app_result(svc.doctor())

    @mcp.tool(name="app_open_login", meta=APP_ONLY_META)
    async def app_open_login(provider: str = "both") -> CallToolResult:
        """Launch or focus the dedicated browser window on Gemini, ChatGPT, or both login tabs."""
        targets = ("gemini", "chatgpt") if provider == "both" else (provider,)
        denied = svc.authorize_action("app_open_login", targets)
        if denied:
            return _app_result(denied)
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
        if provider in {"gemini_research", "chatgpt_research"}:
            denied = svc.authorize_action("app_reply_research", (provider.removesuffix("_research"),))
            if denied:
                return _app_result(denied)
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
        if provider in {"gemini_research", "chatgpt_research"}:
            denied = svc.authorize_action("app_confirm_research", (provider.removesuffix("_research"),))
            if denied:
                return _app_result(denied)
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
        gemini_thinking_level: str | None = None,
        chatgpt_model: str | None = None,
        thinking: bool | None = None,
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
                gemini_thinking_level=gemini_thinking_level,
                chatgpt_model=chatgpt_model,
                thinking=thinking,
                gemini_gem=gemini_gem,
                chatgpt_custom=chatgpt_custom,
            )
            return _app_result(res)
        except ValueError as exc:
            return _app_result({"error": str(exc)})

    @mcp.tool(name="app_run_collaborate", meta=APP_ONLY_META)
    async def app_run_collaborate(
        topic: str,
        mode: Literal["compare", "plan_critique", "debate", "research_verify"] = "compare",
        ground_cwd: str | None = None,
        new_chat: bool = True,
        gemini_model: str | None = None,
        chatgpt_model: str | None = None,
        web_search: bool = True,
        gemini_thinking_level: str | None = None,
        chatgpt_thinking: bool | None = None,
        codex_model: str | None = None,
        codex_effort: str | None = None,
        timeout_seconds: int = 180,
    ) -> CallToolResult:
        """Start a collaboration explicitly requested by the side-pane user."""
        try:
            return _app_result(await svc.collaborate(
                topic, mode, ground_cwd, new_chat, gemini_model, chatgpt_model, web_search,
                timeout_seconds=timeout_seconds,
                gemini_thinking_level=gemini_thinking_level,
                chatgpt_thinking=chatgpt_thinking,
                codex_model=codex_model,
                codex_effort=codex_effort,
                from_app=True,
            ))
        except (ValueError, OSError, RuntimeError) as exc:
            return _app_result({"provider": "collaborate", "status": "failed", "error": str(exc)})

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

    @mcp.tool(name="app_start_research", meta=APP_ONLY_META)
    async def app_start_research(
        provider: Literal["gemini", "chatgpt"],
        topic: str,
        auto_confirm: bool = False,
        wait_seconds: int = 12,
    ) -> CallToolResult:
        """Start a Gemini or ChatGPT Deep Research job directly from the side pane UI."""
        denied = svc.authorize_action("app_start_research", (provider,))
        if denied:
            return _app_result(denied)
        try:
            driver = getattr(svc, provider)
            with minimized_browser():
                res = await driver.deep_research(topic=topic, auto_confirm=auto_confirm, wait_seconds=wait_seconds)
            return _app_result(res)
        except (ValueError, RuntimeError, OSError) as exc:
            return _app_result({"status": "failed", "error": str(exc)})

    @mcp.tool(name="app_poll_task", meta=APP_ONLY_META)
    async def app_poll_task(task_id: str, wait_seconds: int = 3) -> CallToolResult:
        """Poll fresh progress for a Codex or Deep Research task directly from the side pane UI."""
        job = svc.store.get(task_id)
        if job is None:
            return _app_result({"error": f"Task not found: {task_id}"})
        provider = str(job.get("provider") or "")
        if provider == "codex":
            denied = svc.authorize_action("app_poll_task", ("codex",))
            if denied:
                return _app_result(denied)
            try:
                return _app_result(await svc.codex.task_status(task_id=task_id, wait_seconds=wait_seconds))
            except (ValueError, RuntimeError, OSError) as exc:
                return _app_result({"status": "failed", "error": str(exc)})
        if provider == "gemini_research":
            denied = svc.authorize_action("app_poll_task", ("gemini",))
            if denied:
                return _app_result(denied)
            try:
                with minimized_browser():
                    return _app_result(await svc.gemini.research_status(job_id=task_id, wait_seconds=wait_seconds))
            except (ValueError, RuntimeError, OSError) as exc:
                return _app_result({"status": "failed", "error": str(exc)})
        if provider == "chatgpt_research":
            denied = svc.authorize_action("app_poll_task", ("chatgpt",))
            if denied:
                return _app_result(denied)
            try:
                with minimized_browser():
                    return _app_result(await svc.chatgpt.research_status(job_id=task_id, wait_seconds=wait_seconds))
            except (ValueError, RuntimeError, OSError) as exc:
                return _app_result({"status": "failed", "error": str(exc)})
        return _app_result(public_job(job))

    @mcp.tool(name="app_upload_bundle", meta=APP_ONLY_META)
    async def app_upload_bundle(
        prompt: str,
        target: Literal["gemini", "chatgpt", "both"] = "gemini",
        cwd: str | None = None,
        paths: list[str] | None = None,
        include_git_diff: bool = False,
        staged: bool = False,
        redact: bool = False,
        allow_flagged_secrets: bool = False,
        new_chat: bool = True,
        model: str | None = None,
        timeout_seconds: int = 240,
    ) -> CallToolResult:
        """Scan, bundle, and upload workspace files to Gemini/ChatGPT/both when confirmed in the side pane."""
        if not prompt or not prompt.strip():
            return _app_result({"status": "failed", "error": "Provide a non-empty prompt for the uploaded bundle."})
        targets = ("gemini", "chatgpt") if target == "both" else (target,)
        denied = svc.authorize_action("app_upload_bundle", targets)
        if denied:
            return _app_result(denied)
        return _app_result(
            await _run_workspace_upload(
                svc,
                prompt=prompt,
                target=target,
                cwd=cwd,
                paths=paths,
                include_git_diff=include_git_diff,
                staged=staged,
                redact=redact,
                allow_flagged_secrets=allow_flagged_secrets,
                new_chat=new_chat,
                model=model,
                timeout_seconds=timeout_seconds,
            )
        )

    @mcp.tool(name="app_run_codex", meta=APP_ONLY_META)
    async def app_run_codex(
        prompt: str,
        cwd: str,
        mode: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        worktree: bool = False,
        wait_seconds: int = 15,
    ) -> CallToolResult:
        """Run a Codex CLI task directly from the side pane while strictly honoring codex_max_mode."""
        effective_mode = (mode or svc.prefs.get().get("codex_default_mode") or "read-only").strip().lower()
        denied = svc.authorize_action("app_run_codex", ("codex",), mode=effective_mode, worktree=worktree)
        if denied:
            return _app_result(denied)
        try:
            return _app_result(
                await svc.codex.run(
                    prompt=prompt,
                    cwd=cwd,
                    mode=effective_mode,
                    model=model,
                    effort=effort,
                    worktree=worktree,
                    wait_seconds=wait_seconds,
                )
            )
        except ValueError as exc:
            return _app_result({"status": "failed", "error": str(exc)})

    @mcp.tool(name="app_resume_codex", meta=APP_ONLY_META)
    async def app_resume_codex(
        task_id_or_thread_id: str,
        prompt: str,
        mode: str | None = None,
        effort: str | None = None,
        wait_seconds: int = 15,
    ) -> CallToolResult:
        """Resume a Codex task directly from the side pane while honoring inherited mode & codex_max_mode."""
        parent = svc.codex.find_job(task_id_or_thread_id)
        prefs = svc.prefs.get()
        effective_mode = (mode or (parent or {}).get("mode") or prefs.get("codex_default_mode") or "read-only").strip().lower()
        inferred_worktree = bool(parent and parent.get("worktree_path"))
        target = parent["job_id"] if parent else task_id_or_thread_id
        denied = svc.authorize_action("app_resume_codex", ("codex",), mode=effective_mode, worktree=inferred_worktree)
        if denied:
            return _app_result(denied)
        if parent is None:
            return _app_result({"status": "failed", "error": f"No prior Codex task or thread found for {task_id_or_thread_id!r}."})
        try:
            return _app_result(
                await svc.codex.resume(
                    task_id_or_thread_id=target,
                    prompt=prompt,
                    mode=effective_mode,
                    effort=effort,
                    wait_seconds=wait_seconds,
                )
            )
        except ValueError as exc:
            return _app_result({"status": "failed", "error": str(exc)})

    @mcp.tool(name="app_save_preferences", meta=APP_ONLY_META)
    async def app_save_preferences(
        gemini_model: str | None = None,
        gemini_thinking_level: str | None = None,
        chatgpt_model: str | None = None,
        chatgpt_thinking: bool | str | None = None,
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
        """Persist model, reasoning effort, browser stealth, provider governance, and custom preset settings to prefs.json."""
        updates = {}
        raw_map = {
            "gemini_model": gemini_model,
            "gemini_thinking_level": gemini_thinking_level,
            "chatgpt_model": chatgpt_model,
            "chatgpt_thinking": chatgpt_thinking,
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
        # Preserve explicit None clears for nullable model/thinking overrides when provided alongside form saves,
        # while ignoring unset governance fields on partial toggles (like flipping one provider switch).
        is_form_save = codex_effort is not None or codex_default_mode is not None or browser is not None
        nullable_fields = {"gemini_model", "gemini_thinking_level", "chatgpt_model", "chatgpt_thinking", "codex_model"}
        for k, v in raw_map.items():
            if v is not None or (is_form_save and k in nullable_fields):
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

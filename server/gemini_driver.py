"""Drive the signed-in Gemini Web UI through a dedicated Edge tab."""

import asyncio
import json
import re
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError

from .browser_manager import PROVIDERS, BrowserManager, page_host
from .job_store import JobStore, PrefsStore
from .web_common import (
    UI_TIMEOUT,
    LoginRequired,
    UIError,
    choice_pattern,
    extract_markdown,
    is_enabled_fast,
    load_selectors,
    named,
    operation,
    poll,
    public_job,
    safe_click,
    validate_url,
    visible,
)


GEMINI_SPEC = PROVIDERS["gemini"]
GEMINI_ORIGIN = GEMINI_SPEC.origin
APP_URL = GEMINI_SPEC.app_url
ALLOWED_HOSTS = {"gemini.google.com"}

COMPOSER = (
    'rich-textarea [contenteditable="true"], [role="textbox"][contenteditable="true"], '
    'input-area [contenteditable="true"], main textarea, '
    'textarea[aria-label], div[contenteditable="true"][aria-label]'
)
_MODEL_ROOT = (
    'model-response, [data-message-author-role="model"], [data-message-author-role="assistant"], '
    '.model-response-text, message-content'
)
RESPONSES = (
    f":is({_MODEL_ROOT}):not(:is({_MODEL_ROOT}, user-query, "
    '[data-message-author-role="user"]) *):visible'
)
RESPONSE_CONTENT = ".model-response-text, message-content"
REPORT = (
    'deep-research-report, [data-testid="research-report"], immersive-panel .markdown, '
    'immersives-panel .markdown, canvas-panel .markdown, '
    '[role="complementary"] [data-testid="document-content"]'
)
PLAN = 'deep-research-plan, research-plan, [data-testid="research-plan"]'
DOWNLOAD_LINKS = 'a[download], button[aria-label*="Download" i], button[aria-label*="下载" i], a[aria-label*="Download" i], a[aria-label*="下载" i]'
DEFAULT_SELECTORS = {
    "composer": COMPOSER,
    "model_root": _MODEL_ROOT,
    "responses": RESPONSES,
    "response_content": RESPONSE_CONTENT,
    "report": REPORT,
    "plan": PLAN,
    "download_links": DOWNLOAD_LINKS,
}

SIGN_IN = re.compile(r"^(?:sign in(?: to google)?|log in|登录(?: Google)?|登入)$", re.I)
SEND = re.compile(r"^(?:send(?: message| prompt)?|submit|发送(?:消息|提示)?|提交)$", re.I)
STOP = re.compile(r"^(?:stop(?: generating| generation| response| research| researching)?|停止(?:生成|回答|回复|研究)?)$", re.I)
RESEARCH = re.compile(r"^(?:deep research|深度研究|深入研究)(?:\s|$)", re.I)
START_RESEARCH = re.compile(r"^(?:start (?:deep )?research|开始(?:深度|深入)?研究)$", re.I)
RESEARCHING = re.compile(
    r"^(?:researching(?: your topic)?|research in progress|conducting research|gathering sources|"
    r"正在(?:进行)?研究(?:中)?|研究中|正在(?:查找|收集)来源)[.…\s]*$",
    re.I,
)
OPEN_REPORT = re.compile(r"^(?:open (?:the )?(?:research )?report|view (?:research )?report|打开(?:研究)?报告|查看(?:研究)?报告)$", re.I)
ADD_FILES = re.compile(r"^(?:add (?:files|attachments)|attach(?: files)?|upload(?: files)?|添加(?:文件|附件)?|上传(?:文件)?)$", re.I)
UPLOAD = re.compile(r"^(?:upload files|files|from (?:your )?(?:device|computer)|上传文件|文件|从(?:本机|设备|电脑)上传)$", re.I)
MODEL_PICKER = re.compile(
    r"^(?:change model|select model|model selector|model\b|切换模型|选择模型|模型|"
    r"auto|fast|flash(?:-lite)?|thinking|pro|hydrogen|gemini\b|自动|快速|思考|专业)(?:\s|$)",
    re.I,
)
THINKING_PICKER = re.compile(r"^(?:thinking level|reasoning (?:level|effort)|思考(?:级别|程度|强度)|推理(?:级别|强度))(?:\s|$)", re.I)
MODEL_ALIASES = {"fast": ("快速",), "thinking": ("思考", "深度思考"), "pro": ("专业",), "auto": ("自动",)}
LEVEL_ALIASES = {"low": ("低",), "medium": ("中",), "high": ("高",)}


def _gemini_url(value: str, kind: str) -> str | None:
    return validate_url(value, GEMINI_ORIGIN, ALLOWED_HOSTS, rf"/(?:u/\d+/)?{kind}/[^/]+/?")


def _research_pause(job: dict, error: Exception) -> dict:
    result = {**public_job(job), "error": str(error).splitlines()[0]}
    if isinstance(error, LoginRequired):
        result.update(needs_login=True, url=error.url)
    else:
        result["diagnostics"] = {"next": "Inspect the saved research chat, then poll the same job_id."}
    return result


class GeminiDriver:
    """Playwright driver for Gemini Web inside the shared BrowserManager."""

    def __init__(self, manager: BrowserManager | None = None, store: JobStore | None = None, prefs: PrefsStore | None = None):
        self.manager = manager if manager is not None else BrowserManager()
        self.store = store if store is not None else JobStore(self.manager.state_dir)
        self.prefs = prefs if prefs is not None else PrefsStore(self.manager.state_dir)
        self._lock = asyncio.Lock()

    def _sel(self, key: str) -> str:
        selectors = load_selectors("gemini", DEFAULT_SELECTORS)
        if key == "responses" and "responses" not in selectors:
            root = selectors.get("model_root", _MODEL_ROOT)
            return f":is({root}):not(:is({root}, user-query, [data-message-author-role=\"user\"]) *):visible"
        return selectors.get(key, DEFAULT_SELECTORS[key])

    async def _challenge_visible(self, page) -> bool:
        if page_host(page.url) == "sorry.google.com":
            return True
        return await visible(page.locator('iframe[title*="reCAPTCHA" i], form#captcha-form')) is not None

    async def _login(self, page) -> bool:
        if page_host(page.url) in GEMINI_SPEC.auth_hosts:
            return True
        if await self._challenge_visible(page):
            return True
        sign_in = await visible(*named(page, SIGN_IN, ("button", "link")), page.get_by_text(SIGN_IN, exact=True))
        return bool(sign_in is not None and await visible(page.locator(self._sel("composer"))) is None)

    async def _require_gemini(self, page) -> None:
        if await self._login(page):
            raise LoginRequired("gemini", page.url, is_challenge=await self._challenge_visible(page))
        if page_host(page.url) != "gemini.google.com":
            raise UIError("The dedicated Gemini tab is not on gemini.google.com. Reopen with gemini_open_login.")

    async def _session(self):
        page = await self.manager.ensure_tab("gemini")
        await self._require_gemini(page)
        return page

    async def _goto(self, page, url: str) -> None:
        await page.goto(url, wait_until="domcontentloaded", timeout=25000)
        await self._require_gemini(page)

    async def _new_chat(self, page) -> None:
        await self._goto(page, APP_URL)

    async def _composer(self, page):
        composer_sel = self._sel("composer")

        async def find():
            await self._require_gemini(page)
            box = await visible(page.locator(composer_sel))
            return box if box is not None and await box.is_editable() else None

        box = await poll(find, UI_TIMEOUT / 1000)
        if box is None:
            raise UIError("No editable Gemini prompt composer was found.")
        return box

    async def _send(self, page, prompt: str) -> int:
        if not prompt.strip():
            raise UIError("Enter a non-empty prompt.")
        box = await self._composer(page)
        await box.fill(prompt, timeout=UI_TIMEOUT)
        baseline = await page.locator(self._sel("responses")).count()

        async def find_send():
            btn = await visible(*named(page, SEND), page.locator("button.send-button"))
            return btn if btn is not None and await is_enabled_fast(btn) else None

        send = await poll(find_send, 2.0)
        if send is not None:
            await safe_click(send, timeout=UI_TIMEOUT)
        else:
            await box.press("Enter", timeout=UI_TIMEOUT)
        return baseline

    async def _select_model(self, page, model: str | None, thinking_level: str | None) -> tuple[bool | None, bool | None]:
        async def choose(value, aliases, picker_name, selector, fallback=None):
            name = choice_pattern(value.strip(), aliases)
            option_roles = ("menuitem", "menuitemradio", "option", "radio")
            if fallback is not None:
                option = await visible(*named(page, name, option_roles))
                if option is not None and await option.is_enabled():
                    await option.click(timeout=UI_TIMEOUT)
                    return True
            picker = await visible(page.locator(selector), *named(page, picker_name))
            if picker is None and fallback is not None:
                picker = await visible(*named(page, fallback))
            if picker is None or not await picker.is_enabled():
                return False
            label = await picker.get_attribute("aria-label", timeout=UI_TIMEOUT) or ""
            text = await picker.inner_text(timeout=UI_TIMEOUT)
            if name.search(label.strip()) or name.search(text.strip()):
                return True
            await picker.click(timeout=UI_TIMEOUT)

            async def find():
                return await visible(
                    *named(page, name, option_roles),
                    *(named(page, name) if fallback is not None else []),
                    page.get_by_text(name, exact=True),
                )

            option = await poll(find, 1.5)
            if option is not None and await option.is_enabled():
                await option.click(timeout=UI_TIMEOUT)
                return True
            await page.keyboard.press("Escape")
            return False

        async def best_effort(value, *args):
            if value is None:
                return None
            if not value.strip():
                return False
            try:
                return await choose(value, *args)
            except PlaywrightError:
                await self._require_gemini(page)
                await page.keyboard.press("Escape")
                return False

        await self._composer(page)
        model_applied = await best_effort(
            model, MODEL_ALIASES, MODEL_PICKER, 'button.model-selector, button[data-testid="model-picker"]'
        )
        thinking_applied = await best_effort(
            thinking_level, LEVEL_ALIASES, THINKING_PICKER, 'button[data-testid="thinking-level"]', MODEL_PICKER
        )
        return model_applied, thinking_applied

    async def _running(self, page) -> bool:
        return await visible(*named(page, STOP), page.locator("button.stop-button")) is not None

    async def _content(self, node):
        return await visible(node.locator(self._sel("response_content"))) or node

    async def _click_stop(self, page) -> bool:
        stop_btn = await visible(*named(page, STOP), page.locator("button.stop-button"))
        if stop_btn is not None and await stop_btn.is_enabled():
            try:
                await stop_btn.click(timeout=UI_TIMEOUT)
                return True
            except PlaywrightError:
                return False
        return False

    async def _chat(
        self,
        page,
        prompt: str,
        timeout_seconds: int,
        model_applied=None,
        thinking_applied=None,
        *,
        activity_provider: str = "gemini_chat",
        model_label: str | None = None,
    ) -> dict:
        if timeout_seconds <= 0:
            raise UIError("timeout_seconds must be positive.")
        if await self._running(page):
            raise UIError("Gemini is already responding in this chat. Wait or open a new chat.")
        started_at = time.monotonic()
        baseline = await self._send(page, prompt)
        activity_id = f"{activity_provider}_{uuid.uuid4().hex[:10]}"
        self.store.save({
            "job_id": activity_id,
            "provider": activity_provider,
            "status": "running",
            "topic": prompt.strip()[:160],
            "chat_url": page.url,
            "model": model_label,
        })
        previous = None
        unchanged = 0
        cancelled = False

        async def completed():
            nonlocal previous, unchanged, cancelled
            stored = self.store.get(activity_id)
            if stored and stored.get("status") == "cancelled":
                cancelled = True
                await self._click_stop(page)
                return "cancelled"
            await self._require_gemini(page)
            nodes = page.locator(self._sel("responses"))
            if await nodes.count() <= baseline or await self._running(page):
                previous, unchanged = None, 0
                return None
            node = await self._content(nodes.last)
            text = (await node.inner_text(timeout=UI_TIMEOUT)).strip()
            unchanged = unchanged + 1 if text and text == previous else 0
            previous = text
            return node if unchanged >= 2 else None

        node = await poll(completed, timeout_seconds)
        duration_ms = int((time.monotonic() - started_at) * 1000)
        result = {
            "provider": "gemini",
            "needs_login": False,
            "activity_id": activity_id,
            "duration_ms": duration_ms,
            "response": "",
            "sources": [],
            "url": page.url,
            "model_applied": model_applied,
            "thinking_level_applied": thinking_applied,
        }
        diagnostics = {}
        if model_applied is False:
            diagnostics["model"] = "Requested model not found or unavailable; kept the current selection."
        if thinking_applied is False:
            diagnostics["thinking_level"] = "Requested thinking level not found or unavailable."
        if cancelled:
            result["status"] = "cancelled"
            result["error"] = "Cancelled by user."
        elif node is None:
            result["error"] = "Timed out waiting for a new Gemini response to finish."
            result["error_kind"] = "timeout"
            diagnostics["next"] = "Inspect the chat before resending; the prompt may already have been submitted."
        else:
            result["response"], result["sources"] = await extract_markdown(node, page.url)
        if diagnostics:
            result["diagnostics"] = diagnostics

        self.store.save({
            "job_id": activity_id,
            "provider": activity_provider,
            "status": "cancelled" if cancelled else ("failed" if result.get("error") else "complete"),
            "topic": prompt.strip()[:160],
            "chat_url": page.url,
            "model": model_label,
            "model_applied": model_applied,
            "report_markdown": result["response"],
            "sources": result["sources"],
            "duration_ms": duration_ms,
            "error": result.get("error"),
        })
        return result

    @operation("gemini")
    async def get_status(self) -> dict:
        """Return the current Gemini Web URL, page title, and whether manual login is needed."""
        page = await self.manager.ensure_tab("gemini")
        return {
            "provider": "gemini",
            "url": page.url,
            "title": await page.title(),
            "needs_login": await self._login(page),
        }

    @operation("gemini")
    async def open_login(self) -> dict:
        """Focus the dedicated Edge window on Gemini Web so the user can sign in manually."""
        return await self.manager.open_login_window("gemini")

    @operation("gemini")
    async def new_chat(self) -> dict:
        """Start a fresh Gemini chat in the dedicated Gemini tab."""
        page = await self._session()
        await self._new_chat(page)
        return {"provider": "gemini", "url": page.url, "needs_login": False}

    @operation("gemini")
    async def chat(
        self,
        prompt: str,
        new_chat: bool = False,
        model: str | None = None,
        thinking_level: str | None = None,
        gem: str | None = None,
        timeout_seconds: int = 180,
    ) -> dict:
        """Send a prompt to Gemini Web (optionally inside a Gem) and return Markdown with source URLs."""
        page = await self._session()
        if not prompt.strip() or timeout_seconds <= 0:
            raise UIError("Provide a non-empty prompt and a positive timeout.")
        if gem and gem.strip():
            await self._switch_gem(page, gem)
        elif new_chat:
            await self._new_chat(page)
        prefs = self.prefs.get()
        effective_model = model if model is not None else prefs.get("gemini_model")
        effective_thinking = thinking_level if thinking_level is not None else prefs.get("gemini_thinking_level")
        applied, thinking = await self._select_model(page, effective_model, effective_thinking)
        return await self._chat(
            page,
            prompt,
            timeout_seconds,
            applied,
            thinking,
            model_label=effective_model,
        )

    async def _enable_research(self, page) -> None:
        await self._composer(page)
        roles = ("button", "menuitem", "menuitemradio", "option")
        mode = await visible(*named(page, RESEARCH, roles))
        if mode is None:
            tools = re.compile(r"^(?:tools|工具)(?:\s|$)", re.I)
            for label in (tools, ADD_FILES):
                menu = await visible(*named(page, label))
                if menu is None:
                    continue
                await menu.click(timeout=UI_TIMEOUT)
                mode = await poll(lambda: visible(*named(page, RESEARCH, roles)), 2)
                if mode is not None:
                    break
                await page.keyboard.press("Escape")
        if mode is None or not await mode.is_enabled():
            raise UIError("Deep Research is unavailable in this Gemini account or the mode control was not found.")
        await mode.click(timeout=UI_TIMEOUT)

    async def _advance_research(self, page, job: dict, open_report):
        await self._require_gemini(page)
        if not _gemini_url(page.url, "app") or urlsplit(page.url).path != urlsplit(job["chat_url"]).path:
            raise UIError("Gemini did not open the saved research chat. Check that chat history is enabled.")
        if job.get("status") == "cancelled":
            return job
        nodes = page.locator(RESPONSES)
        count = await nodes.count()
        start = await visible(*named(page, START_RESEARCH))
        generating = await self._running(page)
        busy = generating or (
            await visible(
                page.locator('deep-research-progress[aria-busy="true"], [data-testid="research-progress"][aria-busy="true"]'),
                page.get_by_text(RESEARCHING, exact=True),
            )
            is not None
        )

        if job["status"] == "planning":
            if start is None or generating or not await start.is_enabled():
                return None
            plan_node = await visible(page.locator(PLAN))
            if plan_node is None and count > job["_before_plan"]:
                plan_node = await self._content(nodes.last)
            if plan_node is None:
                return None
            plan, _ = await extract_markdown(plan_node, page.url)
            if not plan:
                return None
            job.update(plan_text=plan, _plan_turns=count)
            if not job["_auto_confirm"]:
                job["status"] = "awaiting_confirmation"
            else:
                await start.click(timeout=UI_TIMEOUT)
                job["status"] = "running"
            self.store.save(job)
            return job

        if busy:
            if job["status"] == "awaiting_confirmation":
                job["status"] = "running"
                self.store.save(job)
            return None

        report = await visible(page.locator(REPORT))
        if report is None and start is not None and await start.is_enabled():
            return None
        if report is None and count:
            opener = await visible(
                *named(nodes.last, OPEN_REPORT),
                *named(nodes.last, re.compile(r"^(?:open|打开)$", re.I)),
                *named(page, OPEN_REPORT),
            )
            if opener is not None and await opener.is_enabled():
                await open_report(opener)
                report = await poll(lambda: visible(page.locator(REPORT)), 1)
                if report is None:
                    return None
            else:
                latest = await self._content(nodes.last)
                if (
                    count >= job.get("_plan_turns", 1)
                    and await visible(latest.locator("h1, h2, h3")) is not None
                    and await visible(latest.locator("p, li, table, pre")) is not None
                ):
                    report = latest
        if report is not None:
            markdown, sources = await extract_markdown(report, page.url)
            if markdown and markdown != job.get("plan_text") and not RESEARCHING.fullmatch(markdown):
                job.update(status="complete", report_markdown=markdown, sources=sources, error=None)
                self.store.save(job)
                return job
        return None

    async def _poll_research(self, page, job: dict, seconds: int) -> dict:
        deadline = job.get("_deadline", float("inf"))
        opened = False

        async def open_report(button):
            nonlocal opened
            if not opened:
                await button.click(timeout=UI_TIMEOUT)
                opened = True

        await poll(lambda: self._advance_research(page, job, open_report), min(30, seconds, deadline - time.time()))
        if job["status"] in {"planning", "running"} and time.time() >= deadline:
            job.update(status="failed", error="Research polling timed out. Check the saved chat in Gemini for the final result.")
            self.store.save(job)
        return public_job(job)

    @operation("gemini")
    async def deep_research(
        self,
        topic: str,
        auto_confirm: bool = True,
        wait_seconds: int = 15,
        timeout_seconds: int = 900,
    ) -> dict:
        """Start a Gemini Deep Research job. Confirm its plan if requested and poll briefly."""
        if not topic.strip() or timeout_seconds <= 0 or wait_seconds < 0:
            raise UIError("Provide a topic, a positive timeout_seconds, and a non-negative wait_seconds.")
        page = await self._session()
        await self._new_chat(page)
        await self._enable_research(page)
        baseline = await self._send(page, topic)

        async def chat_url():
            await self._require_gemini(page)
            return _gemini_url(page.url, "app")

        url = await poll(chat_url, min(5, timeout_seconds))
        if url is None:
            raise UIError("Submitted the topic, but Gemini did not assign a resumable chat URL. Check the tab before retrying.")
        job = self.store.save({
            "job_id": str(uuid.uuid4()),
            "provider": "gemini_research",
            "topic": topic,
            "chat_url": url,
            "status": "planning",
            "plan_text": "",
            "report_markdown": "",
            "sources": [],
            "error": None,
            "_before_plan": baseline,
            "_auto_confirm": auto_confirm,
            "_deadline": time.time() + timeout_seconds,
        })
        try:
            await self._poll_research(page, job, min(10, timeout_seconds))
            if job["status"] == "running":
                return await self._poll_research(page, job, wait_seconds)
        except (PlaywrightError, UIError) as exc:
            return _research_pause(job, exc)
        return public_job(job)

    @operation("gemini")
    async def research_status(self, job_id: str | None = None, wait_seconds: int = 0) -> dict:
        """Poll a saved Gemini Deep Research job, or list saved Gemini research jobs when job_id is omitted."""
        if wait_seconds < 0:
            raise UIError("wait_seconds cannot be negative.")
        if job_id is None:
            return {"jobs": [public_job(j) for j in self.store.list_recent(provider="gemini_research")]}
        job = self.store.get(job_id)
        if job is None or job.get("provider") != "gemini_research":
            raise UIError(f"No Gemini Deep Research job found for {job_id!r}.")
        if job["status"] not in {"planning", "running", "awaiting_confirmation"}:
            return public_job(job)
        url = _gemini_url(job["chat_url"], "app")
        if url is None:
            raise UIError("The saved Gemini research job has no valid chat URL.")
        try:
            page = await self._session()
            if not _gemini_url(page.url, "app") or urlsplit(page.url).path != urlsplit(url).path:
                await self._goto(page, url)
            return await self._poll_research(page, job, wait_seconds)
        except (PlaywrightError, UIError) as exc:
            return _research_pause(job, exc)

    async def _find_gem(self, page, name: str) -> str | None:
        links = page.locator('a[href*="/gem/"]:visible')
        for link in await links.all():
            label = await link.get_attribute("aria-label", timeout=UI_TIMEOUT) or ""
            title = await link.inner_text(timeout=UI_TIMEOUT)
            href = await link.get_attribute("href", timeout=UI_TIMEOUT) or ""
            if name.casefold() in {label.strip().casefold(), title.strip().casefold()}:
                url = _gemini_url(href, "gem")
                if url:
                    return url
        return None

    async def _current_gem(self, page):
        await self._require_gemini(page)
        return _gemini_url(page.url, "gem")

    @operation("gemini")
    async def confirm_research(self, job_id: str, note: str | None = None) -> dict:
        """Confirm (and optionally refine) a Gemini Deep Research plan waiting in `awaiting_confirmation`."""
        job = self.store.get(job_id)
        if job is None or job.get("provider") != "gemini_research":
            raise UIError(f"No Gemini Deep Research job found for {job_id!r}.")
        if job.get("status") not in {"awaiting_confirmation", "planning"}:
            return public_job(job)
        url = _gemini_url(job["chat_url"], "app")
        if url is None:
            raise UIError("The saved Gemini research job has no valid chat URL.")
        page = await self._session()
        if not _gemini_url(page.url, "app") or urlsplit(page.url).path != urlsplit(url).path:
            await self._goto(page, url)
        if note and note.strip():
            await self._send(page, note.strip())
            await poll(lambda: visible(*named(page, START_RESEARCH)), 6)
        start = await poll(lambda: visible(*named(page, START_RESEARCH)), 3)
        if start is None or not await start.is_enabled():
            raise UIError("Start research button is not available yet in the Gemini tab.")
        await start.click(timeout=UI_TIMEOUT)
        job["status"] = "running"
        self.store.save(job)
        return public_job(job)

    async def cancel_job(self, job_id: str) -> dict:
        """Mark a Gemini job as cancelled and click Stop in the background tab if generating."""
        job = self.store.get(job_id)
        if job is None:
            raise UIError(f"Task not found: {job_id}")
        if job.get("status") in {"planning", "awaiting_confirmation", "running"}:
            job["status"] = "cancelled"
            job["error"] = "Cancelled from Dual AI Workbench."
            self.store.save(job)
            try:
                if self.manager.endpoint_alive():
                    page = await self.manager.ensure_tab("gemini")
                    await self._click_stop(page)
            except (PlaywrightError, UIError, RuntimeError):
                pass
        return public_job(job)

    async def _switch_gem(self, page, gem: str) -> str:
        name = gem.strip()
        url = _gemini_url(name, "gem")
        if url is None:
            if not name or "://" in name or name.startswith("/"):
                raise UIError("Pass a Gem name or a https://gemini.google.com/gem/... URL.")
            url = await self._find_gem(page, name)
            if url is None:
                await self._goto(page, GEMINI_ORIGIN + "/gems/view")

                async def find():
                    return await self._find_gem(page, name) or await visible(
                        *named(page, re.compile(rf"^{re.escape(name)}$", re.I), ("button", "link"))
                    )

                match = await poll(find, 3)
                if isinstance(match, str):
                    url = match
                elif match is not None:
                    href = await match.get_attribute("href", timeout=UI_TIMEOUT)
                    url = _gemini_url(href, "gem") if href else None
                    if href is None:
                        await match.click(timeout=UI_TIMEOUT)
                        url = await poll(lambda: self._current_gem(page), 3)
            if url is None:
                raise UIError(f"No Gem named {name!r} was found. Try its exact name or Gem URL.")
        if _gemini_url(page.url, "gem") != url:
            await self._goto(page, url)
        if not _gemini_url(page.url, "gem"):
            raise UIError("The requested Gem did not open. Check its URL or sharing permissions.")
        return url

    @operation("gemini")
    async def use_gem(self, gem: str, prompt: str | None = None, timeout_seconds: int = 180) -> dict:
        """Open a Gemini Gem by URL or name and optionally send a prompt."""
        page = await self._session()
        await self._switch_gem(page, gem)
        if prompt is None:
            return {"provider": "gemini", "needs_login": False, "url": page.url}
        return await self._chat(page, prompt, timeout_seconds, model_label=f"Gem:{gem.strip()}")

    async def _attach(self, page, paths: list[str]) -> None:
        candidates = await page.locator('input[type="file"]').all()
        for control in candidates:
            multiple = await control.get_attribute("multiple", timeout=UI_TIMEOUT)
            if len(paths) == 1 or multiple is not None:
                await control.set_input_files(paths, timeout=UI_TIMEOUT)
                return

        attach = await visible(*named(page, ADD_FILES), page.locator("button.upload-button"))
        if attach is None:
            raise UIError("No Gemini attachment control was found.")
        async with page.expect_file_chooser(timeout=UI_TIMEOUT * 2) as event:
            await attach.click(timeout=UI_TIMEOUT)
            upload = await poll(
                lambda: visible(
                    *named(page, UPLOAD, ("menuitem", "option")),
                    *named(page.get_by_role("menu"), UPLOAD),
                    *named(page, re.compile(r"^(?:files|上传文件|文件)$", re.I)),
                ),
                0.8,
            )
            if upload is not None:
                await upload.click(timeout=UI_TIMEOUT)
        chooser = await event.value
        await chooser.set_files(paths, timeout=UI_TIMEOUT)

    @staticmethod
    def _attachment(page, file_path: str):
        p = Path(file_path)
        names = list(dict.fromkeys((p.name, p.stem)))
        selectors = []
        for item in names:
            literal = json.dumps(item, ensure_ascii=False)
            selectors.extend([
                f"[title={literal}]",
                f"[alt={literal}]",
                f"[data-file-name={literal}]",
                f"[aria-label={literal}]",
            ])
            for prefix in ("Remove ", "Remove file ", "移除", "删除"):
                selectors.append(f"[aria-label={json.dumps(prefix + item, ensure_ascii=False)}]")
        loc = page.locator(", ".join(selectors))
        for item in names:
            loc = loc.or_(page.get_by_text(item, exact=True))
            loc = loc.or_(page.locator("uploader-file-preview, .file-preview-chip, [data-testid='attachment-chip']").filter(has_text=item))
        return loc.filter(visible=True)

    @operation("gemini")
    async def upload_and_ask(
        self,
        file_paths: list[str],
        prompt: str,
        new_chat: bool = False,
        model: str | None = None,
        timeout_seconds: int = 240,
    ) -> dict:
        """Attach local files to Gemini Web, wait for upload readiness, and submit the prompt."""
        page = await self._session()
        if not file_paths or not prompt.strip() or timeout_seconds <= 0:
            raise UIError("Provide at least one local file, a non-empty prompt, and a positive timeout.")
        paths = []
        for file in file_paths:
            path = Path(file).expanduser().resolve()
            if not path.is_file():
                raise UIError(f"Not an existing local file: {file!r}.")
            paths.append(str(path))
        if new_chat:
            await self._new_chat(page)
        effective_model = model if model is not None else self.prefs.get().get("gemini_model")
        applied, _ = await self._select_model(page, effective_model, None)
        if await self._running(page):
            raise UIError("Gemini is already responding. Wait or open a new chat before attaching files.")
        chips = [self._attachment(page, path) for path in paths]
        counts = [await chip.count() for chip in chips]
        await self._attach(page, paths)

        async def attached():
            await self._require_gemini(page)
            for chip, before in zip(chips, counts):
                if await chip.count() <= before:
                    return None
            if (
                await visible(
                    page.locator('input-area [role="progressbar"], [data-testid="attachment-chip"][aria-busy="true"]')
                )
                is not None
            ):
                return None
            return True

        if await poll(attached, 10) is None:
            raise UIError("Gemini did not show an attachment chip for every file; the prompt was not sent.")
        return await self._chat(
            page,
            prompt,
            timeout_seconds,
            applied,
            activity_provider="gemini_upload",
            model_label=effective_model,
        )

    async def _chats(self, page, limit: int | None = None) -> list[dict]:
        if limit == 0:
            return []
        links = page.locator('a[href*="/app/"]:visible')
        if not await links.count():
            menu = await visible(
                *named(
                    page,
                    re.compile(r"^(?:main menu|menu|open sidebar|show sidebar|打开主菜单|打开边栏|打开侧边栏|主菜单|菜单|显示侧边栏)$", re.I),
                )
            )
            if menu is not None and await menu.get_attribute("aria-expanded", timeout=UI_TIMEOUT) != "true":
                await menu.click(timeout=UI_TIMEOUT)
                await poll(lambda: visible(links), 1)
        chats = {}
        for link in await links.all():
            url = _gemini_url(await link.get_attribute("href", timeout=UI_TIMEOUT) or "", "app")
            if not url or url in chats:
                continue
            title = (await link.inner_text(timeout=UI_TIMEOUT)).strip() or (
                await link.get_attribute("aria-label", timeout=UI_TIMEOUT) or ""
            ).strip()
            if title:
                chats[url] = {"title": title, "url": url}
                if len(chats) == limit:
                    break
        return list(chats.values())

    @operation("gemini")
    async def list_chats(self, limit: int = 20) -> dict:
        """List recent visible Gemini chat titles and absolute URLs."""
        if limit < 0:
            raise UIError("limit cannot be negative.")
        return {"provider": "gemini", "needs_login": False, "chats": await self._chats(await self._session(), limit)}

    @operation("gemini")
    async def open_chat(self, chat_url_or_title: str) -> dict:
        """Open a Gemini chat by URL, relative /app/... path, or exact title."""
        page = await self._session()
        value = chat_url_or_title.strip()
        url = _gemini_url(value, "app")
        if url is None:
            if not value or "://" in value or value.startswith("/"):
                raise UIError("Pass a Gemini /app/... chat URL or an existing chat title.")
            matches = [c for c in await self._chats(page) if c["title"].casefold() == value.casefold()]
            if len(matches) != 1:
                raise UIError(f"No unique Gemini chat titled {value!r}. Use gemini_list_chats and pass its URL.")
            url = matches[0]["url"]
        await self._goto(page, url)
        if not _gemini_url(page.url, "app"):
            raise UIError("Gemini did not open that chat. Check the URL and chat history.")
        return {"provider": "gemini", "needs_login": False, "url": page.url}

    @operation("gemini")
    async def download_file(self, save_dir: str, match_text: str | None = None, timeout_seconds: int = 30) -> dict:
        """Click a downloadable file/image button or link in the current Gemini chat and save it to save_dir."""
        page = await self._session()
        if timeout_seconds <= 0:
            raise UIError("timeout_seconds must be positive.")
        dest_dir = Path(save_dir).expanduser().resolve()
        if dest_dir.exists() and not dest_dir.is_dir():
            raise UIError(f"save_dir is not a directory: {save_dir!r}")
        dest_dir.mkdir(parents=True, exist_ok=True)

        scope = page.locator(self._sel("responses")).last if await page.locator(self._sel("responses")).count() else page
        if match_text and match_text.strip():
            pat = re.compile(re.escape(match_text.strip()), re.I)
            target = await visible(*named(scope, pat, ("link", "button")), scope.get_by_text(pat))
        else:
            target = await visible(
                scope.locator(self._sel("download_links")),
                *named(scope, re.compile(r"^(?:download|下载(?:图片|文件|原始文件)?)$", re.I), ("button", "link")),
            )
        if target is None:
            raise UIError("No downloadable file link or download button was found in the current Gemini chat.")

        async with page.expect_download(timeout=timeout_seconds * 1000) as dl_event:
            await target.click(timeout=UI_TIMEOUT)
        download = await dl_event.value
        safe_name = Path(download.suggested_filename or "gemini_download.bin").name
        dest = dest_dir / safe_name
        await download.save_as(str(dest))
        self.store.record_activity(
            "gemini_download",
            safe_name,
            chat_url=page.url,
            saved_path=str(dest),
        )
        return {
            "provider": "gemini",
            "needs_login": False,
            "saved_path": str(dest),
            "filename": safe_name,
            "url": page.url,
        }

    @operation("gemini")
    async def inspect_ui(self) -> dict:
        """Inspect visible buttons, composer candidates, and response count on Gemini Web."""
        page = await self.manager.ensure_tab("gemini")
        buttons = []
        for node in (await page.get_by_role("button").filter(visible=True).all())[:60]:
            buttons.append({
                "text": (await node.inner_text(timeout=UI_TIMEOUT)).strip(),
                "aria_label": await node.get_attribute("aria-label", timeout=UI_TIMEOUT),
            })
        composers = []
        for node in await page.locator(COMPOSER).filter(visible=True).all():
            composers.append({
                "aria_label": await node.get_attribute("aria-label", timeout=UI_TIMEOUT),
                "placeholder": await node.get_attribute("placeholder", timeout=UI_TIMEOUT),
            })
        return {
            "provider": "gemini",
            "url": page.url,
            "title": await page.title(),
            "needs_login": await self._login(page),
            "buttons": buttons,
            "composer_candidates": composers,
            "response_container_count": await page.locator(RESPONSES).count(),
        }

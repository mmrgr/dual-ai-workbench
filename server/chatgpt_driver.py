"""Drive the signed-in ChatGPT Web UI through a dedicated Edge tab."""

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


CHATGPT_SPEC = PROVIDERS["chatgpt"]
CHATGPT_ORIGIN = CHATGPT_SPEC.origin
APP_URL = CHATGPT_SPEC.app_url
ALLOWED_HOSTS = {"chatgpt.com", "chat.openai.com"}

COMPOSER = (
    '#prompt-textarea, div#prompt-textarea[contenteditable="true"], '
    '[role="textbox"][contenteditable="true"], main textarea, textarea[data-id="root"]'
)
RESPONSES = '[data-message-author-role="assistant"]:visible, [data-response-body]:visible'
RESPONSE_CONTENT = '.markdown, .prose, [data-markdown-text-style="assistant-message"]'
REPORT = (
    '[data-testid="research-report"], [data-testid="deep-research-report"], '
    'deep-research-report, [role="complementary"] .markdown'
)
DOWNLOAD_LINKS = (
    'a[download], a[href*="sandbox:"], a[href*="/backend-api/files/"], '
    'button[aria-label*="Download" i], button[aria-label*="下载" i], '
    'a[aria-label*="Download" i], a[aria-label*="下载" i]'
)
PLUS_BUTTON = 'button[data-testid="composer-plus-btn"]'
FLOATING_OVERLAY = '[data-composer-overlay-floating-ui="true"]'
DEFAULT_SELECTORS = {
    "composer": COMPOSER,
    "responses": RESPONSES,
    "response_content": RESPONSE_CONTENT,
    "report": REPORT,
    "download_links": DOWNLOAD_LINKS,
    "plus_button": PLUS_BUTTON,
    "floating_overlay": FLOATING_OVERLAY,
}

SIGN_IN = re.compile(r"^(?:log in|sign in|sign up|登录|登入|注册)$", re.I)
SEND = re.compile(r"^(?:send(?: message| prompt)?|submit|发送(?:消息|提示)?|提交)$", re.I)
STOP = re.compile(r"^(?:stop(?: streaming| generating| generation| response| research)?|停止(?:生成|回答|回复|研究)?)$", re.I)
# Avoid matching the sidebar Global Search button ("搜索"); target composer Search the web / 网页搜索.
WEB_SEARCH = re.compile(r"(?:search(?: the web)?|web search|网页搜索|联网搜索)", re.I)
THINKING = re.compile(r"(?:think(?:ing)?|reason(?:ing)?|extended thinking|深度思考|思考|推理)", re.I)
RESEARCH = re.compile(r"(?:deep research|深度研究|深入研究)", re.I)
START_RESEARCH = re.compile(r"^(?:start (?:deep )?research|开始(?:深度|深入)?研究)$", re.I)
RESEARCHING = re.compile(
    r"^(?:researching(?:\s+your\s+topic)?|starting research|gathering sources|searching the web|"
    r"正在(?:进行)?(?:深度)?研究(?:中)?|研究中|正在(?:查找|搜索|收集)来源)[.…\s]*$",
    re.I,
)
TOOLS_MENU = re.compile(r"^(?:tools|add files and more|add files|attach|plus|添加文件等内容|工具|添加文件|更多工具|附件)$", re.I)
UPLOAD = re.compile(r"(?:upload files|upload from computer|add photos & files|添加照片和文件|上传文件|从计算机上传|从电脑上传)", re.I)
MODEL_PICKER = re.compile(
    r"^(?:model selector|choose a model|select model|选择\s*ChatGPT\s*模型|切换模式|切换模型|选择模型|模型|"
    r"chatgpt(?:\s|$)|gpt-[\w.-]+|auto|instant|thinking|pro|o[134])",
    re.I,
)
MODEL_ALIASES = {
    "auto": ("自动",),
    "instant": ("即时", "快速"),
    "thinking": ("思考", "深度思考"),
    "pro": ("专业",),
    "4o": ("GPT-4o",),
    "o3": ("o3",),
}


def _chatgpt_url(value: str, kind: str) -> str | None:
    if kind == "c":
        pattern = r"/(?:c|share)/[^/]+/?"
    elif kind == "g":
        pattern = r"/g/[^/]+(?:/project)?/?"
    else:
        pattern = r"/(?:c|g)/.*"
    return validate_url(value, CHATGPT_ORIGIN, ALLOWED_HOSTS, pattern)


def _research_pause(job: dict, error: Exception) -> dict:
    result = {**public_job(job), "error": str(error).splitlines()[0]}
    if isinstance(error, LoginRequired):
        result.update(needs_login=True, url=error.url)
    else:
        result["diagnostics"] = {"next": "Inspect the saved ChatGPT research chat, then poll the same job_id."}
    return result


class ChatGPTDriver:
    """Playwright driver for ChatGPT Web inside the shared BrowserManager."""

    def __init__(self, manager: BrowserManager | None = None, store: JobStore | None = None, prefs: PrefsStore | None = None):
        self.manager = manager if manager is not None else BrowserManager()
        self.store = store if store is not None else JobStore(self.manager.state_dir)
        self.prefs = prefs if prefs is not None else PrefsStore(self.manager.state_dir)
        self._lock = asyncio.Lock()

    def _sel(self, key: str) -> str:
        return load_selectors("chatgpt", DEFAULT_SELECTORS).get(key, DEFAULT_SELECTORS[key])

    async def _challenge_visible(self, page) -> bool:
        if page_host(page.url) == "challenges.cloudflare.com":
            return True
        return (
            await visible(
                page.locator(
                    'iframe[src*="challenges.cloudflare.com" i], '
                    'iframe[title*="Cloudflare" i], form#challenge-form, #challenge-stage'
                )
            )
            is not None
        )

    async def _login(self, page) -> bool:
        if page_host(page.url) in CHATGPT_SPEC.auth_hosts:
            return True
        if await self._challenge_visible(page):
            return True
        sign_in = await visible(
            page.locator('button[data-testid="login-button"], a[data-testid="login-button"]'),
            *named(page, SIGN_IN, ("button", "link")),
        )
        return bool(sign_in is not None and await visible(page.locator(self._sel("composer"))) is None)

    async def _require_chatgpt(self, page) -> None:
        if await self._login(page):
            raise LoginRequired("chatgpt", page.url, is_challenge=await self._challenge_visible(page))
        if page_host(page.url) not in ALLOWED_HOSTS:
            raise UIError("The dedicated ChatGPT tab is not on chatgpt.com. Reopen with chatgpt_open_login.")

    async def _session(self):
        page = await self.manager.ensure_tab("chatgpt")
        await self._require_chatgpt(page)
        return page

    async def _goto(self, page, url: str) -> None:
        await page.goto(url, wait_until="domcontentloaded", timeout=25000)
        await self._require_chatgpt(page)

    async def _new_chat(self, page) -> None:
        await self._goto(page, APP_URL)

    async def _composer(self, page):
        composer_sel = self._sel("composer")

        async def find():
            await self._require_chatgpt(page)
            box = await visible(page.locator(composer_sel))
            return box if box is not None and await box.is_editable() else None

        box = await poll(find, UI_TIMEOUT / 1000)
        if box is None:
            raise UIError("No editable ChatGPT prompt composer was found.")
        return box

    async def _send(self, page, prompt: str) -> int:
        if not prompt.strip():
            raise UIError("Enter a non-empty prompt.")
        box = await self._composer(page)
        await box.fill(prompt, timeout=UI_TIMEOUT)
        baseline = await page.locator(self._sel("responses")).count()

        async def find_send():
            forms = page.locator("form").filter(has=box)
            scope = forms.first if await forms.count() else page
            btn = await visible(
                scope.locator('button[data-testid="send-button"]'),
                scope.locator('button[type="submit"]'),
                *named(scope, SEND),
            )
            if btn is not None and await is_enabled_fast(btn):
                return btn
            return None

        send = await poll(find_send, 5.0)
        if send is not None:
            await safe_click(send, timeout=UI_TIMEOUT)
        else:
            await box.press("Enter", timeout=UI_TIMEOUT)
        return baseline

    async def _select_model(self, page, model: str | None) -> bool | None:
        if model is None:
            return None
        if not model.strip():
            return False
        name = choice_pattern(model.strip(), MODEL_ALIASES)
        try:
            picker = await visible(
                page.locator('button[data-testid="model-switcher-dropdown-button"]'),
                *named(page, MODEL_PICKER),
            )
            if picker is None or not await picker.is_enabled():
                return False
            label = await picker.get_attribute("aria-label", timeout=UI_TIMEOUT) or ""
            text = await picker.inner_text(timeout=UI_TIMEOUT)
            if name.search(label.strip()) or name.search(text.strip()):
                return True
            await picker.click(timeout=UI_TIMEOUT)

            option_roles = ("menuitem", "menuitemradio", "option", "radio", "button")

            async def find():
                return await visible(
                    *named(page, name, option_roles),
                    page.get_by_text(name, exact=True),
                )

            option = await poll(find, 1.8)
            if option is not None and await option.is_enabled():
                await option.click(timeout=UI_TIMEOUT)
                return True
            await page.keyboard.press("Escape")
            return False
        except PlaywrightError:
            await self._require_chatgpt(page)
            await page.keyboard.press("Escape")
            return False

    async def _set_composer_toggle(self, page, pattern: re.Pattern, desired: bool | None, testid_hint: str) -> bool | None:
        if desired is None:
            return None
        try:
            box = await self._composer(page)
            forms = page.locator("form").filter(has=box)
            if await forms.count():
                scope = forms.first
            elif await page.locator("form").count():
                scope = page.locator("form").last
            else:
                scope = page
            # Only treat exact short labels on the toolbar as direct toggles (never whole popup wrappers).
            direct_pat = re.compile(rf"^(?:{pattern.pattern})(?:\s|$)", re.I)
            direct = await visible(
                scope.locator(f'button[data-testid*="{testid_hint}" i]'),
                *named(scope, direct_pat),
            )
            active_chip = await visible(
                *named(scope, re.compile(rf"^(?:remove|disable|关闭|取消|移除)\s*(?:{pattern.pattern})$", re.I))
            )
            is_active = False
            if active_chip is not None:
                is_active = True
            elif direct is not None:
                pressed = await direct.get_attribute("aria-pressed", timeout=UI_TIMEOUT)
                data_state = await direct.get_attribute("data-state", timeout=UI_TIMEOUT)
                is_active = pressed == "true" or data_state in {"on", "checked", "open"}

            if desired == is_active and (direct is not None or active_chip is not None):
                return True

            if desired and direct is not None and await direct.is_enabled():
                await safe_click(direct, timeout=UI_TIMEOUT)
                return True
            if not desired:
                if active_chip is not None and await active_chip.is_enabled():
                    await safe_click(active_chip, timeout=UI_TIMEOUT)
                    return True
                if direct is not None and is_active and await direct.is_enabled():
                    await safe_click(direct, timeout=UI_TIMEOUT)
                    return True
                return True

            # Open "+" / Tools menu; wait until hydration enables the button and guard aria-expanded.
            async def find_menu_btn():
                try:
                    btn = await visible(scope.locator(self._sel("plus_button")), *named(scope, TOOLS_MENU))
                    if btn is not None and await is_enabled_fast(btn):
                        return btn
                except PlaywrightError:
                    return None
                return None

            menu_btn = await poll(find_menu_btn, 4.0)
            if menu_btn is None:
                return False
            roles = ("menuitem", "menuitemcheckbox", "menuitemradio", "option", "button")
            overlay_sel = self._sel("floating_overlay")
            popup_items = page.locator(f"{overlay_sel} button").filter(has_text=pattern)
            exact_pat = re.compile(rf"^(?:{pattern.pattern})(?:\s|$)", re.I)

            async def find_popup_item():
                return await visible(popup_items, *named(page, exact_pat, roles))

            async def menu_open():
                expanded = await menu_btn.get_attribute("aria-expanded", timeout=UI_TIMEOUT)
                if expanded == "true":
                    return True
                if await visible(page.locator(overlay_sel)) is not None:
                    return True
                if expanded == "false":
                    return False
                return (await find_popup_item()) is not None

            for attempt in range(3):
                try:
                    if not await menu_open():
                        await safe_click(menu_btn, timeout=UI_TIMEOUT)
                    opened = await poll(menu_open, 1.5 if attempt == 0 else 2.0)
                    if not opened:
                        await asyncio.sleep(0.35)
                        continue
                    item = await poll(find_popup_item, 1.8)
                    if item is not None and await is_enabled_fast(item):
                        await safe_click(item, timeout=UI_TIMEOUT)
                        return True
                except PlaywrightError:
                    await self._require_chatgpt(page)
                if await menu_open():
                    await page.keyboard.press("Escape")
                await asyncio.sleep(0.35)
            return False
        except PlaywrightError:
            await self._require_chatgpt(page)
            await page.keyboard.press("Escape")
            return False

    async def _running(self, page) -> bool:
        return (
            await visible(
                page.locator('button[data-testid="stop-button"]'),
                *named(page, STOP),
            )
            is not None
        )

    async def _content(self, node):
        return await visible(node.locator(self._sel("response_content"))) or node

    async def _click_stop(self, page) -> bool:
        stop_btn = await visible(
            page.locator('button[data-testid="stop-button"]'),
            *named(page, STOP),
        )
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
        web_search_applied=None,
        thinking_applied=None,
        *,
        activity_provider: str = "chatgpt_chat",
        model_label: str | None = None,
    ) -> dict:
        if timeout_seconds <= 0:
            raise UIError("timeout_seconds must be positive.")
        if await self._running(page):
            raise UIError("ChatGPT is already responding in this chat. Wait or open a new chat.")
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
            "web_search_applied": web_search_applied,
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
            await self._require_chatgpt(page)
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
            "provider": "chatgpt",
            "needs_login": False,
            "activity_id": activity_id,
            "duration_ms": duration_ms,
            "response": "",
            "sources": [],
            "url": page.url,
            "model_applied": model_applied,
            "web_search_applied": web_search_applied,
            "thinking_applied": thinking_applied,
        }
        diagnostics = {}
        if model_applied is False:
            diagnostics["model"] = "Requested ChatGPT model not found or unavailable; kept current selection."
        if web_search_applied is False:
            diagnostics["web_search"] = "Requested web_search control not found or unavailable."
        if thinking_applied is False:
            diagnostics["thinking"] = "Requested thinking toggle not found or unavailable."
        if cancelled:
            result["status"] = "cancelled"
            result["error"] = "Cancelled by user."
        elif node is None:
            result["error"] = "Timed out waiting for a new ChatGPT response to finish."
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
            "web_search_applied": web_search_applied,
            "report_markdown": result["response"],
            "sources": result["sources"],
            "duration_ms": duration_ms,
            "error": result.get("error"),
        })
        return result

    @operation("chatgpt")
    async def get_status(self) -> dict:
        """Return the current ChatGPT Web URL, page title, and whether manual login is needed."""
        page = await self.manager.ensure_tab("chatgpt")
        return {
            "provider": "chatgpt",
            "url": page.url,
            "title": await page.title(),
            "needs_login": await self._login(page),
        }

    @operation("chatgpt")
    async def open_login(self) -> dict:
        """Focus the dedicated Edge window on ChatGPT Web so the user can sign in manually."""
        return await self.manager.open_login_window("chatgpt")

    @operation("chatgpt")
    async def new_chat(self) -> dict:
        """Start a fresh ChatGPT chat in the dedicated ChatGPT tab."""
        page = await self._session()
        await self._new_chat(page)
        return {"provider": "chatgpt", "url": page.url, "needs_login": False}

    @operation("chatgpt")
    async def chat(
        self,
        prompt: str,
        new_chat: bool = False,
        model: str | None = None,
        web_search: bool | None = None,
        thinking: bool | None = None,
        custom_gpt: str | None = None,
        timeout_seconds: int = 180,
    ) -> dict:
        """Send a prompt to ChatGPT Web (optionally inside a Custom GPT/Project) with tri-state search & thinking."""
        page = await self._session()
        if not prompt.strip() or timeout_seconds <= 0:
            raise UIError("Provide a non-empty prompt and a positive timeout.")
        if custom_gpt and custom_gpt.strip():
            await self._switch_custom(page, custom_gpt)
        elif new_chat:
            await self._new_chat(page)
        prefs = self.prefs.get()
        effective_model = model if model is not None else prefs.get("chatgpt_model")
        effective_thinking = thinking if thinking is not None else prefs.get("chatgpt_thinking")
        model_applied = await self._select_model(page, effective_model)
        search_applied = await self._set_composer_toggle(page, WEB_SEARCH, web_search, "search")
        # Explicit thinking/pro model selection supersedes a conflicting thinking flag when thinking wasn't forced.
        if effective_model and effective_model.strip().casefold() in {"thinking", "pro", "o3"} and thinking is None:
            thinking_applied = None
        else:
            thinking_applied = await self._set_composer_toggle(page, THINKING, effective_thinking, "reason")
        return await self._chat(
            page,
            prompt,
            timeout_seconds,
            model_applied,
            search_applied,
            thinking_applied,
            model_label=effective_model or (f"GPT:{custom_gpt.strip()}" if custom_gpt else None),
        )

    async def _enable_research(self, page) -> None:
        enabled = await self._set_composer_toggle(page, RESEARCH, True, "research")
        if not enabled:
            raise UIError("Deep Research is unavailable in this ChatGPT account or the mode control was not found.")

    async def _advance_research(self, page, job: dict):
        await self._require_chatgpt(page)
        if job.get("status") == "cancelled":
            return job
        nodes = page.locator(RESPONSES)
        count = await nodes.count()
        generating = await self._running(page)
        busy = generating or (
            await visible(
                page.locator('[data-testid*="research-progress" i][aria-busy="true"]'),
                page.get_by_text(RESEARCHING, exact=True),
            )
            is not None
        )

        # Capture the permanent /c/... URL once ChatGPT creates it.
        assigned = _chatgpt_url(page.url, "c")
        if assigned and job.get("chat_url") != assigned:
            job["chat_url"] = assigned
            self.store.save(job)

        if busy:
            if job["status"] == "awaiting_clarification":
                job["status"] = "running"
                self.store.save(job)
            return None

        report = await visible(page.locator(REPORT))
        if report is None and count > job.get("_before_plan", 0):
            latest = await self._content(nodes.last)
            has_structure = (
                await visible(latest.locator("h1, h2, h3")) is not None
                and await visible(latest.locator("p, li, table, pre")) is not None
            )
            start_btn = await visible(*named(page, START_RESEARCH))
            if job["status"] == "planning" and not job.get("_clarified") and not has_structure:
                clarify_text, _ = await extract_markdown(latest, page.url)
                if clarify_text:
                    job["clarification_questions"] = clarify_text
                    job["_clarify_turns"] = count
                    if start_btn is not None and await start_btn.is_enabled():
                        if job.get("_auto_confirm"):
                            await start_btn.click(timeout=UI_TIMEOUT)
                            job["status"] = "running"
                            job["_clarified"] = True
                            self.store.save(job)
                            return None
                        job["status"] = "awaiting_clarification"
                        self.store.save(job)
                        return job
                    if job.get("_auto_confirm"):
                        await self._send(
                            page,
                            "Please proceed directly with full Deep Research using those assumptions and return a cited Markdown report.",
                        )
                        job["status"] = "running"
                        job["_clarified"] = True
                        self.store.save(job)
                        return None
                    job["status"] = "awaiting_clarification"
                    self.store.save(job)
                    return job
            if count > job.get("_clarify_turns", job.get("_before_plan", 0)) or has_structure:
                report = latest

        if report is not None:
            markdown, sources = await extract_markdown(report, page.url)
            if (
                markdown
                and markdown != job.get("clarification_questions")
                and not RESEARCHING.fullmatch(markdown)
            ):
                job.update(status="complete", report_markdown=markdown, sources=sources, error=None)
                self.store.save(job)
                return job
        return None

    async def _poll_research(self, page, job: dict, seconds: int) -> dict:
        deadline = job.get("_deadline", float("inf"))
        await poll(lambda: self._advance_research(page, job), min(30, seconds, deadline - time.time()))
        if job["status"] in {"planning", "running"} and time.time() >= deadline:
            job.update(status="failed", error="ChatGPT Deep Research polling timed out. Check the saved chat for results.")
            self.store.save(job)
        return public_job(job)

    @operation("chatgpt")
    async def deep_research(
        self,
        topic: str,
        auto_confirm: bool = True,
        wait_seconds: int = 15,
        timeout_seconds: int = 900,
    ) -> dict:
        """Start a ChatGPT Deep Research job, optionally auto-confirming clarifying questions."""
        if not topic.strip() or timeout_seconds <= 0 or wait_seconds < 0:
            raise UIError("Provide a topic, a positive timeout_seconds, and a non-negative wait_seconds.")
        page = await self._session()
        await self._new_chat(page)
        await self._enable_research(page)
        baseline = await self._send(page, topic)

        url = await poll(lambda: self._current_chat_url(page), min(5, timeout_seconds)) or page.url
        job = self.store.save({
            "job_id": str(uuid.uuid4()),
            "provider": "chatgpt_research",
            "topic": topic,
            "chat_url": url,
            "status": "planning",
            "clarification_questions": "",
            "report_markdown": "",
            "sources": [],
            "error": None,
            "_before_plan": baseline,
            "_auto_confirm": auto_confirm,
            "_clarified": False,
            "_deadline": time.time() + timeout_seconds,
        })
        try:
            await self._poll_research(page, job, min(10, timeout_seconds))
            if job["status"] == "running":
                return await self._poll_research(page, job, wait_seconds)
        except (PlaywrightError, UIError) as exc:
            return _research_pause(job, exc)
        return public_job(job)

    async def _current_chat_url(self, page) -> str | None:
        await self._require_chatgpt(page)
        return _chatgpt_url(page.url, "c")

    @operation("chatgpt")
    async def research_status(
        self,
        job_id: str | None = None,
        clarification_reply: str | None = None,
        wait_seconds: int = 0,
    ) -> dict:
        """Poll a saved ChatGPT Deep Research job, optionally submitting a clarification reply."""
        if wait_seconds < 0:
            raise UIError("wait_seconds cannot be negative.")
        if job_id is None:
            return {"jobs": [public_job(j) for j in self.store.list_recent(provider="chatgpt_research")]}
        job = self.store.get(job_id)
        if job is None or job.get("provider") != "chatgpt_research":
            raise UIError(f"No ChatGPT Deep Research job found for {job_id!r}.")
        if job["status"] not in {"planning", "running", "awaiting_clarification"}:
            return public_job(job)
        url = _chatgpt_url(job["chat_url"], "c") or (job["chat_url"] if page_host(job["chat_url"]) in ALLOWED_HOSTS else None)
        if url is None:
            raise UIError("The saved ChatGPT research job has no valid chat URL.")
        try:
            page = await self._session()
            if urlsplit(page.url).path != urlsplit(url).path:
                await self._goto(page, url)
            if clarification_reply is not None:
                if not clarification_reply.strip():
                    raise UIError("clarification_reply cannot be empty.")
                await self._send(page, clarification_reply)
                job.update(status="running", _clarified=True, _clarify_turns=await page.locator(RESPONSES).count())
                self.store.save(job)
            return await self._poll_research(page, job, wait_seconds)
        except (PlaywrightError, UIError) as exc:
            return _research_pause(job, exc)

    async def _find_custom(self, page, name: str) -> str | None:
        links = page.locator('a[href*="/g/"]:visible')
        for link in await links.all():
            label = await link.get_attribute("aria-label", timeout=UI_TIMEOUT) or ""
            title = await link.inner_text(timeout=UI_TIMEOUT)
            href = await link.get_attribute("href", timeout=UI_TIMEOUT) or ""
            if name.casefold() in {label.strip().casefold(), title.strip().casefold()}:
                url = _chatgpt_url(href, "g")
                if url:
                    return url
        return None

    async def cancel_job(self, job_id: str) -> dict:
        """Mark a ChatGPT job as cancelled and click Stop in the background tab if generating."""
        job = self.store.get(job_id)
        if job is None:
            raise UIError(f"Task not found: {job_id}")
        if job.get("status") in {"planning", "awaiting_clarification", "running"}:
            job["status"] = "cancelled"
            job["error"] = "Cancelled from Dual AI Workbench."
            self.store.save(job)
            try:
                if self.manager.endpoint_alive():
                    page = await self.manager.ensure_tab("chatgpt")
                    await self._click_stop(page)
            except (PlaywrightError, UIError, RuntimeError):
                pass
        return public_job(job)

    async def _switch_custom(self, page, target: str) -> str:
        name = target.strip()
        url = _chatgpt_url(name, "g")
        if url is None:
            if not name or "://" in name or name.startswith("/"):
                raise UIError("Pass a Custom GPT / Project name or a https://chatgpt.com/g/... URL.")
            url = await self._find_custom(page, name)
            if url is None:
                raise UIError(f"No Custom GPT or Project named {name!r} was found in the sidebar. Pass its URL.")
        if _chatgpt_url(page.url, "g") != url:
            await self._goto(page, url)
        if not _chatgpt_url(page.url, "g"):
            raise UIError("The requested Custom GPT or Project did not open.")
        return url

    @operation("chatgpt")
    async def use_custom(self, target: str, prompt: str | None = None, timeout_seconds: int = 180) -> dict:
        """Open a Custom GPT or ChatGPT Project by /g/... URL or sidebar name and optionally ask a prompt."""
        page = await self._session()
        await self._switch_custom(page, target)
        if prompt is None:
            return {"provider": "chatgpt", "needs_login": False, "url": page.url}
        return await self._chat(page, prompt, timeout_seconds, model_label=f"GPT:{target.strip()}")

    async def _attach(self, page, paths: list[str]) -> None:
        preferred = page.locator(
            'input[type="file"][aria-label*="附加文件" i], input[type="file"][aria-label*="Attach file" i], '
            'input[type="file"]:not([accept*="image"])'
        )
        candidates = (await preferred.all()) or (await page.locator('input[type="file"]').all())
        for control in candidates:
            multiple = await control.get_attribute("multiple", timeout=UI_TIMEOUT)
            if len(paths) == 1 or multiple is not None:
                await control.set_input_files(paths, timeout=UI_TIMEOUT)
                return

        attach = await visible(page.locator('button[data-testid="composer-plus-btn"]'), *named(page, TOOLS_MENU))
        if attach is None:
            raise UIError("No ChatGPT attachment control was found.")
        async with page.expect_file_chooser(timeout=UI_TIMEOUT * 2) as event:
            await attach.click(timeout=UI_TIMEOUT)
            popup_upload = page.locator('[data-composer-overlay-floating-ui="true"] button').filter(has_text=UPLOAD)
            upload = await poll(
                lambda: visible(
                    popup_upload,
                    *named(page, UPLOAD, ("menuitem", "option", "button")),
                    *named(page.get_by_role("menu"), UPLOAD),
                ),
                1.2,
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
            selectors.extend([f"[title={literal}]", f"[alt={literal}]", f"[aria-label={literal}]"])
            for prefix in ("Remove ", "Remove file ", "移除", "删除"):
                selectors.append(f"[aria-label={json.dumps(prefix + item, ensure_ascii=False)}]")
        loc = page.locator(", ".join(selectors))
        for item in names:
            loc = loc.or_(page.get_by_text(item, exact=True))
            loc = loc.or_(page.locator('form [data-testid*="attachment" i], form [data-testid*="file" i]').filter(has_text=item))
        return loc.filter(visible=True)

    @operation("chatgpt")
    async def upload_and_ask(
        self,
        file_paths: list[str],
        prompt: str,
        new_chat: bool = False,
        model: str | None = None,
        timeout_seconds: int = 240,
    ) -> dict:
        """Attach local files to ChatGPT Web, wait for upload completion, and submit the prompt."""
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
        effective_model = model if model is not None else self.prefs.get().get("chatgpt_model")
        applied = await self._select_model(page, effective_model)
        if await self._running(page):
            raise UIError("ChatGPT is already responding. Wait or open a new chat before attaching files.")
        chips = [self._attachment(page, path) for path in paths]
        counts = [await chip.count() for chip in chips]
        await self._attach(page, paths)

        async def attached():
            await self._require_chatgpt(page)
            for chip, before in zip(chips, counts):
                if await chip.count() <= before:
                    return None
            if await visible(page.locator('[role="progressbar"], [data-testid*="upload-progress" i]')) is not None:
                return None
            return True

        if await poll(attached, 12) is None:
            raise UIError("ChatGPT did not show an attachment chip for every file; the prompt was not sent.")
        return await self._chat(
            page,
            prompt,
            timeout_seconds,
            applied,
            activity_provider="chatgpt_upload",
            model_label=effective_model,
        )

    async def _chats(self, page, limit: int | None = None) -> list[dict]:
        if limit == 0:
            return []
        links = page.locator('nav a[href*="/c/"]:visible, a[href*="/c/"]:visible')
        if not await links.count():
            menu = await visible(
                page.locator('button[data-testid="open-sidebar-button"]'),
                *named(page, re.compile(r"^(?:open sidebar|show sidebar|打开侧边栏|显示侧边栏)$", re.I)),
            )
            if menu is not None:
                await menu.click(timeout=UI_TIMEOUT)
                await poll(lambda: visible(links), 1.5)
        chats = {}
        for link in await links.all():
            url = _chatgpt_url(await link.get_attribute("href", timeout=UI_TIMEOUT) or "", "c")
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

    @operation("chatgpt")
    async def list_chats(self, limit: int = 20) -> dict:
        """List recent visible ChatGPT conversation titles and URLs."""
        if limit < 0:
            raise UIError("limit cannot be negative.")
        return {"provider": "chatgpt", "needs_login": False, "chats": await self._chats(await self._session(), limit)}

    @operation("chatgpt")
    async def open_chat(self, chat_url_or_title: str) -> dict:
        """Open a ChatGPT conversation by /c/... URL or exact sidebar title."""
        page = await self._session()
        value = chat_url_or_title.strip()
        url = _chatgpt_url(value, "c")
        if url is None:
            if not value or "://" in value or value.startswith("/"):
                raise UIError("Pass a ChatGPT /c/... URL or an existing chat title.")
            matches = [c for c in await self._chats(page) if c["title"].casefold() == value.casefold()]
            if len(matches) != 1:
                raise UIError(f"No unique ChatGPT chat titled {value!r}. Use chatgpt_list_chats and pass its URL.")
            url = matches[0]["url"]
        await self._goto(page, url)
        if not _chatgpt_url(page.url, "c"):
            raise UIError("ChatGPT did not open that chat. Check the URL and chat history.")
        return {"provider": "chatgpt", "needs_login": False, "url": page.url}

    @operation("chatgpt")
    async def download_file(self, save_dir: str, match_text: str | None = None, timeout_seconds: int = 30) -> dict:
        """Click a downloadable file/artifact link or button in the current ChatGPT chat and save it to save_dir."""
        page = await self._session()
        if timeout_seconds <= 0:
            raise UIError("timeout_seconds must be positive.")
        dest_dir = Path(save_dir).expanduser().resolve()
        if dest_dir.exists() and not dest_dir.is_dir():
            raise UIError(f"save_dir is not a directory: {save_dir!r}")
        dest_dir.mkdir(parents=True, exist_ok=True)

        scope = page.locator(self._sel("responses")).last if await page.locator(self._sel("responses")).count() else page
        dl_sel = self._sel("download_links")
        target = None
        if match_text and match_text.strip():
            pat = re.compile(re.escape(match_text.strip()), re.I)
            # Prefer a download button inside the resource row matching `match_text` (e.g. Code Interpreter cards).
            row = scope.locator('[class*="resource-row"], [role="listitem"], div, span').filter(has_text=pat).filter(
                has=page.locator(dl_sel)
            ).last
            if await row.count():
                candidate = row.locator(dl_sel).first
                if await candidate.count():
                    target = candidate
            if target is None:
                target = await visible(
                    *named(scope, pat, ("link", "button")),
                    scope.get_by_text(pat),
                )
        else:
            target = await visible(
                scope.locator(dl_sel),
                *named(scope, re.compile(r"^(?:download|下载(?:文件|图片)?)$", re.I), ("button", "link")),
            )
            if target is None and await scope.locator(dl_sel).count():
                target = scope.locator(dl_sel).last
        if target is None:
            raise UIError("No downloadable file link or download button was found in the current ChatGPT chat.")

        async with page.expect_download(timeout=timeout_seconds * 1000) as dl_event:
            if hasattr(target, "scroll_into_view_if_needed"):
                try:
                    await target.scroll_into_view_if_needed(timeout=UI_TIMEOUT)
                except PlaywrightError:
                    pass
            # ChatGPT resource-row download buttons use CSS pointer-events-none until hovered;
            # JS click triggers the React download handler reliably without being blocked by the preview overlay.
            if hasattr(target, "evaluate"):
                await target.evaluate("el => el.click()")
            else:
                await target.click(timeout=UI_TIMEOUT, force=True)
        download = await dl_event.value
        safe_name = Path(download.suggested_filename or "chatgpt_download.bin").name
        dest = dest_dir / safe_name
        await download.save_as(str(dest))
        self.store.record_activity(
            "chatgpt_download",
            safe_name,
            chat_url=page.url,
            saved_path=str(dest),
        )
        return {
            "provider": "chatgpt",
            "needs_login": False,
            "saved_path": str(dest),
            "filename": safe_name,
            "url": page.url,
        }

    @operation("chatgpt")
    async def inspect_ui(self) -> dict:
        """Inspect visible buttons, composer candidates, and response count on ChatGPT Web."""
        page = await self.manager.ensure_tab("chatgpt")
        buttons = []
        for node in (await page.get_by_role("button").filter(visible=True).all())[:60]:
            buttons.append({
                "text": (await node.inner_text(timeout=UI_TIMEOUT)).strip(),
                "aria_label": await node.get_attribute("aria-label", timeout=UI_TIMEOUT),
                "testid": await node.get_attribute("data-testid", timeout=UI_TIMEOUT),
            })
        composers = []
        for node in await page.locator(COMPOSER).filter(visible=True).all():
            composers.append({
                "id": await node.get_attribute("id", timeout=UI_TIMEOUT),
                "aria_label": await node.get_attribute("aria-label", timeout=UI_TIMEOUT),
                "placeholder": await node.get_attribute("placeholder", timeout=UI_TIMEOUT),
            })
        return {
            "provider": "chatgpt",
            "url": page.url,
            "title": await page.title(),
            "needs_login": await self._login(page),
            "buttons": buttons,
            "composer_candidates": composers,
            "response_container_count": await page.locator(RESPONSES).count(),
        }

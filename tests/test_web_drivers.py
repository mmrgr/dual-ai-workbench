import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from server.chatgpt_driver import ChatGPTDriver
from server.gemini_driver import GeminiDriver
from server.job_store import JobStore, PrefsStore


class _FakeElement:
    def __init__(self, *, visible=True, editable=True, enabled=True, text="", html="", attrs=None, click_cb=None):
        self._visible = visible
        self._editable = editable
        self._enabled = enabled
        self._text = text
        self._html = html or f"<p>{text}</p>"
        self._attrs = attrs or {}
        self._click_cb = click_cb
        self.filled = []
        self.pressed = []
        self.uploaded = []

    async def is_visible(self):
        return self._visible

    async def is_editable(self):
        return self._editable

    async def is_enabled(self):
        return self._enabled

    async def get_attribute(self, name, timeout=None):
        return self._attrs.get(name)

    async def inner_text(self, timeout=None):
        return self._text

    async def inner_html(self, timeout=None):
        return self._html

    async def fill(self, value, timeout=None):
        self.filled.append(value)

    async def press(self, key, timeout=None):
        self.pressed.append(key)

    async def click(self, timeout=None, force=False):
        if self._click_cb:
            self._click_cb()

    async def set_input_files(self, paths, timeout=None):
        self.uploaded.extend(paths)

    def locator(self, selector):
        return _FakeLocator(lambda: [])


class _FakeLocator:
    def __init__(self, items_fn):
        self._items_fn = items_fn

    def _items(self):
        res = self._items_fn()
        return res if isinstance(res, list) else ([res] if res is not None else [])

    def filter(self, visible=None, has=None, has_text=None):
        items = self._items()
        if visible:
            items = [x for x in items if x._visible]
        if has_text is not None:
            items = [
                x for x in items
                if (has_text.search(x._text) if hasattr(has_text, "search") else str(has_text) in x._text)
            ]
        return _FakeLocator(lambda: items)

    @property
    def first(self):
        items = self._items()
        return items[0] if items else _FakeElement(visible=False, editable=False, enabled=False)

    @property
    def last(self):
        items = self._items()
        return items[-1] if items else _FakeElement(visible=False, editable=False, enabled=False)

    async def count(self):
        return len(self._items())

    async def all(self):
        return self._items()

    def locator(self, selector):
        return _FakeLocator(lambda: [])

    def or_(self, other):
        return _FakeLocator(lambda: self._items() or other._items())


class _FakePage:
    def __init__(self, url, title="Page"):
        self.url = url
        self._title = title
        self.goto_calls = []
        self.keyboard = MagicMock()
        self.keyboard.press = AsyncMock()
        self.locators = {}
        self.roles = {}
        self.texts = {}

    async def title(self):
        return self._title

    async def goto(self, url, wait_until=None, timeout=None):
        self.goto_calls.append(url)
        self.url = url

    def locator(self, selector):
        return _FakeLocator(lambda: self.locators.get(selector, []))

    def get_by_role(self, role, name=None):
        def match():
            entries = self.roles.get(role, [])
            if name is None:
                return entries
            matched = []
            for el in entries:
                label = el._attrs.get("aria-label") or el._text
                if hasattr(name, "search") and name.search(label):
                    matched.append(el)
                elif isinstance(name, str) and label == name:
                    matched.append(el)
            return matched

        return _FakeLocator(match)

    def get_by_text(self, text, exact=False):
        return _FakeLocator(lambda: [])


def test_chatgpt_login_and_cloudflare_guard(tmp_path):
    store = JobStore(tmp_path)
    prefs = PrefsStore(tmp_path)
    page = _FakePage("https://challenges.cloudflare.com/turnstile")
    manager = MagicMock()
    manager.state_dir = tmp_path
    manager.ensure_tab = AsyncMock(return_value=page)

    driver = ChatGPTDriver(manager=manager, store=store, prefs=prefs)
    res = asyncio.run(driver.chat("hello"))
    assert res["needs_login"] is True
    assert res["provider"] == "chatgpt"


def test_chatgpt_chat_tristate_search_and_model(tmp_path):
    store = JobStore(tmp_path)
    prefs = PrefsStore(tmp_path)
    page = _FakePage("https://chatgpt.com/c/999", title="ChatGPT")

    composer = _FakeElement(editable=True)
    send_btn = _FakeElement(attrs={"aria-label": "Send prompt"})
    search_btn = _FakeElement(attrs={"aria-label": "Search", "aria-pressed": "false"})
    model_btn = _FakeElement(text="Auto", attrs={"aria-label": "Model selector"})
    thinking_opt = _FakeElement(text="Thinking", attrs={"aria-label": "Thinking"})
    response_el = _FakeElement(
        text="Verified answer.",
        html='<p>Verified answer <a href="https://openai.com">OpenAI</a>.</p>',
    )

    clicked = {"search": False, "model": False}
    search_btn._click_cb = lambda: clicked.__setitem__("search", True)
    thinking_opt._click_cb = lambda: clicked.__setitem__("model", True)

    sent = {"count": 0}
    send_btn._click_cb = lambda: sent.__setitem__("count", 1)

    from server import chatgpt_driver as cd

    page.locators[cd.COMPOSER] = [composer]
    page.locators['button[data-testid="send-button"]'] = [send_btn]
    page.locators['button[data-testid="model-switcher-dropdown-button"]'] = [model_btn]
    page.locators['button[data-testid*="search" i]'] = [search_btn]
    page.locators[cd.RESPONSES] = []
    # Dynamically return response after send
    page.locators[cd.RESPONSES] = []

    orig_locator = page.locator

    def dyn_locator(sel):
        if sel == cd.RESPONSES:
            return _FakeLocator(lambda: [response_el] if sent["count"] else [])
        return orig_locator(sel)

    page.locator = dyn_locator
    page.roles["menuitem"] = [thinking_opt]

    manager = MagicMock()
    manager.state_dir = tmp_path
    manager.ensure_tab = AsyncMock(return_value=page)

    driver = ChatGPTDriver(manager=manager, store=store, prefs=prefs)
    res = asyncio.run(driver.chat("What changed?", model="Thinking", web_search=True, timeout_seconds=5))

    assert res["needs_login"] is False
    assert res["model_applied"] is True
    assert res["web_search_applied"] is True
    assert res["thinking_applied"] is None
    assert clicked == {"search": True, "model": True}
    assert "Verified answer" in res["response"]
    assert res["sources"] == ["https://openai.com"]


def test_chatgpt_deep_research_clarification_and_reply(tmp_path):
    store = JobStore(tmp_path)
    prefs = PrefsStore(tmp_path)
    page = _FakePage("https://chatgpt.com/c/res-1", title="ChatGPT")

    from server import chatgpt_driver as cd

    composer = _FakeElement(editable=True)
    send_btn = _FakeElement(attrs={"aria-label": "Send prompt"})
    research_btn = _FakeElement(attrs={"aria-label": "Deep research", "aria-pressed": "false"})
    clarify_el = _FakeElement(text="1. Which region? 2. Which timeframe?", html="<p>1. Which region?</p>")
    report_el = _FakeElement(
        text="Final Research Report",
        html='<h1>Final Research Report</h1><p>Findings with <a href="https://example.org/r">source</a>.</p>',
    )

    state = {"turn": 0}

    def on_send():
        state["turn"] += 1

    send_btn._click_cb = on_send
    page.locators[cd.COMPOSER] = [composer]
    page.locators['button[data-testid="send-button"]'] = [send_btn]
    page.locators['button[data-testid*="research" i]'] = [research_btn]

    orig_locator = page.locator

    def dyn_locator(sel):
        if sel == cd.RESPONSES:
            if state["turn"] == 1:
                return _FakeLocator(lambda: [clarify_el])
            if state["turn"] >= 2:
                return _FakeLocator(lambda: [clarify_el, report_el])
            return _FakeLocator(lambda: [])
        if sel == cd.REPORT:
            return _FakeLocator(lambda: [report_el] if state["turn"] >= 2 else [])
        return orig_locator(sel)

    page.locator = dyn_locator
    manager = MagicMock()
    manager.state_dir = tmp_path
    manager.ensure_tab = AsyncMock(return_value=page)

    driver = ChatGPTDriver(manager=manager, store=store, prefs=prefs)
    job = asyncio.run(driver.deep_research("Water systems", auto_confirm=False, wait_seconds=2))
    assert job["status"] == "awaiting_clarification"
    assert "Which region" in job["clarification_questions"]

    done = asyncio.run(
        driver.research_status(job_id=job["job_id"], clarification_reply="China, 2020-2026", wait_seconds=2)
    )
    assert done["status"] == "complete"
    assert "Final Research Report" in done["report_markdown"]
    assert done["sources"] == ["https://example.org/r"]


def test_gemini_driver_uses_prefs_only_when_non_null(tmp_path):
    store = JobStore(tmp_path)
    prefs = PrefsStore(tmp_path)
    prefs.save({"gemini_model": "Pro"})

    page = _FakePage("https://gemini.google.com/app", title="Gemini")
    from server import gemini_driver as gd

    composer = _FakeElement(editable=True)
    send_btn = _FakeElement(attrs={"aria-label": "Send"})
    model_picker = _FakeElement(text="Pro", attrs={"aria-label": "Model selector: Pro"})
    resp = _FakeElement(text="Gemini reply", html="<p>Gemini reply</p>")
    sent = {"ok": False}
    send_btn._click_cb = lambda: sent.__setitem__("ok", True)

    page.locators[gd.COMPOSER] = [composer]
    page.locators["button.send-button"] = [send_btn]
    page.locators['button.model-selector, button[data-testid="model-picker"]'] = [model_picker]

    orig_locator = page.locator

    def dyn_locator(sel):
        if sel == gd.RESPONSES:
            return _FakeLocator(lambda: [resp] if sent["ok"] else [])
        return orig_locator(sel)

    page.locator = dyn_locator
    manager = MagicMock()
    manager.state_dir = tmp_path
    manager.ensure_tab = AsyncMock(return_value=page)

    driver = GeminiDriver(manager=manager, store=store, prefs=prefs)
    res = asyncio.run(driver.chat("hi", timeout_seconds=5))
    assert res["provider"] == "gemini"
    assert res["model_applied"] is True
    assert "Gemini reply" in res["response"]


def test_download_file_saves_to_target_dir(tmp_path):
    store = JobStore(tmp_path)
    prefs = PrefsStore(tmp_path)
    page = _FakePage("https://chatgpt.com/c/dl-1", title="ChatGPT")
    dl_btn = _FakeElement(text="Download result.csv", attrs={"aria-label": "Download result.csv"})

    class _FakeDownload:
        suggested_filename = "../../evil/result.csv"

        async def save_as(self, dest):
            Path(dest).write_text("a,b\n1,2\n", encoding="utf-8")

    class _FakeCtx:
        async def __aenter__(self):
            class _Ev:
                value = asyncio.Future()
            self.ev = _Ev()
            self.ev.value.set_result(_FakeDownload())
            return self.ev

        async def __aexit__(self, *args):
            return False

    page.expect_download = lambda timeout=None: _FakeCtx()
    page.locators['a[download], a[href*="sandbox:"], a[href*="/backend-api/files/"], button[aria-label*="Download" i], button[aria-label*="下载" i], a[aria-label*="Download" i], a[aria-label*="下载" i]'] = [dl_btn]

    manager = MagicMock()
    manager.state_dir = tmp_path
    manager.ensure_tab = AsyncMock(return_value=page)

    driver = ChatGPTDriver(manager=manager, store=store, prefs=prefs)
    out_dir = tmp_path / "downloads"
    res = asyncio.run(driver.download_file(str(out_dir)))
    assert res["needs_login"] is False
    assert res["filename"] == "result.csv"
    assert (out_dir / "result.csv").read_text(encoding="utf-8") == "a,b\n1,2\n"

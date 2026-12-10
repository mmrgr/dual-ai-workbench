import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from server.browser_manager import BrowserManager, SW_SHOWMINNOACTIVE
from server.chatgpt_driver import ChatGPTDriver
from server.gemini_driver import GeminiDriver
from server.job_store import JobStore, PrefsStore
from server.web_common import classify_error, load_selectors
from server.workbench_mcp import WorkbenchService, build_server
from server.workspace_bundle import prepare_bundle
from tests.test_web_drivers import _FakeElement, _FakeLocator, _FakePage


def test_chrome_profile_isolation_and_minimized_launch_args(monkeypatch, tmp_path):
    local_app = tmp_path / "AppData" / "Local"
    default_chrome = local_app / "Google" / "Chrome" / "User Data"
    default_chrome.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("DUAL_AI_BROWSER", "chrome")
    monkeypatch.setenv("DUAL_AI_CHROME_PROFILE_DIR", str(default_chrome))

    prefs = PrefsStore(tmp_path / "state")
    manager = BrowserManager(state_dir=tmp_path / "state", prefs=prefs)
    with pytest.raises(ValueError, match="dedicated Chrome profile"):
        manager._validate_profile()

    dedicated = tmp_path / "chrome-prof"
    monkeypatch.setenv("DUAL_AI_CHROME_PROFILE_DIR", str(dedicated))
    manager._validate_profile()

    args = manager._build_launch_args("chrome", "minimized", force_visible=False)
    assert "--start-minimized" in args
    assert "--window-position=-32000,-32000" in args
    assert "--disable-backgrounding-occluded-windows" in args

    fake_exe = tmp_path / "chrome.exe"
    fake_exe.write_text("exe", encoding="utf-8")
    manager.chrome_path = str(fake_exe)
    with patch("server.browser_manager.subprocess.Popen") as popen_mock:
        manager._launch(force_visible=False)
        assert popen_mock.call_count == 1
        kwargs = popen_mock.call_args.kwargs
        if "startupinfo" in kwargs:
            assert kwargs["startupinfo"].wShowWindow == SW_SHOWMINNOACTIVE


def test_selectors_hot_reload_and_error_classification(tmp_path):
    sel_path = tmp_path / "selectors.json"
    sel_path.write_text(json.dumps({"chatgpt": {"composer": "#custom-box"}}), encoding="utf-8")
    defaults = {"composer": "#default-box", "responses": ".resp"}
    loaded = load_selectors("chatgpt", defaults, path=sel_path)
    assert loaded["composer"] == "#custom-box"
    assert loaded["responses"] == ".resp"

    assert classify_error("Turnstile challenge", is_login=True, url="https://challenges.cloudflare.com/x") == "captcha_or_cloudflare"
    assert classify_error("Sign in required", is_login=True, url="https://accounts.google.com/v3") == "needs_login"
    assert classify_error("No editable prompt composer was found") == "selector_changed"
    assert classify_error("Timed out waiting for response") == "timeout"


def test_chatgpt_plus_menu_waits_for_aria_expanded_hydration(tmp_path):
    store = JobStore(tmp_path)
    prefs = PrefsStore(tmp_path)
    page = _FakePage("https://chatgpt.com/", title="ChatGPT")

    from server import chatgpt_driver as cd

    composer = _FakeElement(editable=True)
    send_btn = _FakeElement(attrs={"aria-label": "Send prompt"})
    plus_btn = _FakeElement(attrs={"aria-label": "Add files and more", "aria-expanded": "false"})
    popup_item = _FakeElement(text="网页搜索", attrs={"aria-label": "网页搜索"})
    resp = _FakeElement(text="Fresh web result", html='<p>Fresh web result <a href="https://example.com">Ex</a></p>')

    state = {"clicks": 0, "search_clicked": False, "sent": False}

    def on_plus():
        state["clicks"] += 1
        # Simulate first click dropped before React hydration; second click expands overlay
        if state["clicks"] >= 2:
            plus_btn._attrs["aria-expanded"] = "true"

    plus_btn._click_cb = on_plus
    popup_item._click_cb = lambda: state.__setitem__("search_clicked", True)
    send_btn._click_cb = lambda: state.__setitem__("sent", True)

    page.locators[cd.COMPOSER] = [composer]
    page.locators[cd.PLUS_BUTTON] = [plus_btn]
    page.locators['button[data-testid="send-button"]'] = [send_btn]
    page.roles["menuitem"] = [popup_item]

    orig_locator = page.locator

    def dyn_locator(sel):
        if sel == cd.RESPONSES:
            return _FakeLocator(lambda: [resp] if state["sent"] else [])
        if sel == cd.FLOATING_OVERLAY:
            return _FakeLocator(lambda: [_FakeElement()] if plus_btn._attrs.get("aria-expanded") == "true" else [])
        return orig_locator(sel)

    page.locator = dyn_locator
    manager = MagicMock()
    manager.state_dir = tmp_path
    manager.ensure_tab = AsyncMock(return_value=page)

    driver = ChatGPTDriver(manager=manager, store=store, prefs=prefs)
    res = asyncio.run(driver.chat("check news", new_chat=True, web_search=True, timeout_seconds=5))
    assert state["clicks"] >= 2
    assert state["search_clicked"] is True
    assert res["web_search_applied"] is True
    assert "Fresh web result" in res["response"]


def test_gemini_confirm_research_transitions_awaiting_confirmation_to_running(tmp_path):
    store = JobStore(tmp_path)
    prefs = PrefsStore(tmp_path)
    page = _FakePage("https://gemini.google.com/app/res-1", title="Gemini")
    composer = _FakeElement(editable=True)
    send_btn = _FakeElement(attrs={"aria-label": "Send"})
    start_btn = _FakeElement(text="Start research", attrs={"aria-label": "Start research"})
    clicked = {"started": False}
    start_btn._click_cb = lambda: clicked.__setitem__("started", True)

    from server import gemini_driver as gd

    page.locators[gd.COMPOSER] = [composer]
    page.locators["button.send-button"] = [send_btn]
    page.roles["button"] = [start_btn]

    job = store.save({
        "job_id": "gem-res-1",
        "provider": "gemini_research",
        "topic": "Battery materials",
        "chat_url": "https://gemini.google.com/app/res-1",
        "status": "awaiting_confirmation",
        "plan_text": "1. Search patents",
    })

    manager = MagicMock()
    manager.state_dir = tmp_path
    manager.ensure_tab = AsyncMock(return_value=page)
    driver = GeminiDriver(manager=manager, store=store, prefs=prefs)
    updated = asyncio.run(driver.confirm_research(job["job_id"], note="Focus on 2024-2026"))
    assert clicked["started"] is True
    assert updated["status"] == "running"
    assert composer.filled == ["Focus on 2024-2026"]


def test_workspace_bundle_blocks_secrets_and_redacts_when_requested(tmp_path):
    ws = tmp_path / "repo"
    ws.mkdir()
    (ws / "app.py").write_text('API_KEY = "sk-proj-1234567890abcdefghijklmnop"\nprint("ok")\n', encoding="utf-8")
    (ws / ".env").write_text("SECRET_TOKEN=supersecrettoken12345\n", encoding="utf-8")

    blocked = prepare_bundle(cwd=str(ws), paths=["app.py", ".env"], state_dir=tmp_path / "state")
    assert blocked["status"] == "blocked_by_secrets"
    assert blocked["blocked"] is True
    assert any(f["kind"] == "openai_key" for f in blocked["secrets_found"])
    assert any(f["kind"] == "sensitive_filename" for f in blocked["secrets_found"])

    redacted = prepare_bundle(cwd=str(ws), paths=["app.py"], redact=True, state_dir=tmp_path / "state")
    assert redacted["status"] == "ready"
    assert redacted["blocked"] is False
    assert redacted["redactions_applied"] >= 1
    bundle_content = Path(redacted["bundle_path"]).read_text(encoding="utf-8")
    assert "[REDACTED:openai_key]" in bundle_content
    assert "sk-proj-1234567890" not in bundle_content


def test_governance_compare_doctor_and_compact_tool_surface(tmp_path):
    svc = WorkbenchService(state_dir=tmp_path / "state")
    svc.prefs.save({
        "browser": "chrome",
        "window_mode": "minimized",
        "execution_control": "guided",
        "enabled_providers": {"gemini": True, "chatgpt": True, "codex": True},
        "codex_max_mode": "read-only",
        "custom_presets": [
            {"label": "文献交叉", "desc": "双端查文献", "prompt": "查近年顶刊", "web_search": True}
        ],
    })
    assert len(svc.prefs.get()["custom_presets"]) == 1

    mcp, _ = build_server(svc)

    async def verify():
        def parse_res(res):
            return res.structured_content if res.structured_content is not None else json.loads(res.content[0].text)

        mock_gem = AsyncMock(return_value={
            "provider": "gemini",
            "response": "Gemini answer",
            "sources": ["https://shared.org/a", "https://gem.org/b"],
            "duration_ms": 120,
            "model_applied": True,
        })
        mock_gpt = AsyncMock(return_value={
            "provider": "chatgpt",
            "response": "GPT answer",
            "sources": ["https://shared.org/a", "https://gpt.org/c"],
            "duration_ms": 150,
            "model_applied": True,
            "web_search_applied": True,
        })
        with patch.object(svc.gemini, "chat", mock_gem), patch.object(svc.chatgpt, "chat", mock_gpt):
            cmp_res = await mcp.call_tool("workbench_compare", {"topic": "Compare water indices"})
            data = parse_res(cmp_res)
            assert data["status"] == "complete"
            assert data["shared_sources"] == ["https://shared.org/a"]
            assert data["unique_gemini_sources"] == ["https://gem.org/b"]
            assert data["unique_chatgpt_sources"] == ["https://gpt.org/c"]

        # Codex max mode locked to read-only blocks workspace-write
        blocked_codex = await mcp.call_tool("codex_run", {"prompt": "edit", "cwd": str(tmp_path), "mode": "workspace-write"})
        assert parse_res(blocked_codex)["error_kind"] == "permission_denied"

        # Disabling chatgpt blocks chatgpt_chat
        svc.prefs.save({"enabled_providers": {"chatgpt": False}})
        blocked_gpt = await mcp.call_tool("chatgpt_chat", {"prompt": "hello"})
        assert parse_res(blocked_gpt)["error_kind"] == "disabled_by_user"

        doc = await mcp.call_tool("workbench_doctor", {})
        doc_data = parse_res(doc)
        assert "steps" in doc_data
        assert len(doc_data["steps"]) == 3

    asyncio.run(verify())

    # Verify compact tool surface trims low-frequency tools
    svc.prefs.save({"tool_surface": "compact"})
    compact_mcp, _ = build_server(svc)
    compact_names = {t.name for t in asyncio.run(compact_mcp.list_tools())}
    assert "gemini_inspect_ui" not in compact_names
    assert "chatgpt_inspect_ui" not in compact_names
    assert {"gemini_chat", "chatgpt_chat", "workbench_compare", "workbench_doctor", "workbench_prepare_bundle"} <= compact_names

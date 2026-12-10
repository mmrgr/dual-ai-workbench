import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from server.browser_manager import BrowserManager, page_host


def test_default_profile_is_isolated_and_port_validated(monkeypatch, tmp_path):
    local_app = tmp_path / "AppData" / "Local"
    default_edge = local_app / "Microsoft" / "Edge" / "User Data"
    default_edge.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("DUAL_AI_PROFILE_DIR", str(default_edge))

    manager = BrowserManager(state_dir=tmp_path / "state")
    with pytest.raises(ValueError, match="dedicated Edge profile"):
        manager._validate_profile()

    monkeypatch.setenv("DUAL_AI_PROFILE_DIR", str(tmp_path / "dedicated"))
    monkeypatch.setenv("DUAL_AI_CDP_PORT", "70000")
    with pytest.raises(ValueError, match="between 1 and 65535"):
        BrowserManager(state_dir=tmp_path / "state")


def test_probe_status_is_passive_when_edge_not_running(monkeypatch, tmp_path):
    monkeypatch.setenv("DUAL_AI_PROFILE_DIR", str(tmp_path / "profile"))
    monkeypatch.setenv("DUAL_AI_CDP_PORT", "9444")
    manager = BrowserManager(state_dir=tmp_path / "state")

    launch_mock = MagicMock()
    monkeypatch.setattr(manager, "_launch", launch_mock)
    monkeypatch.setattr(manager, "endpoint_alive", lambda: False)

    status = manager.probe_status()
    assert status["edge_running"] is False
    assert status["cdp_port"] == 9444
    assert status["providers"]["gemini"]["needs_login"] is True
    assert status["providers"]["chatgpt"]["needs_login"] is True
    launch_mock.assert_not_called()


def test_probe_status_reads_cdp_targets_without_launching(monkeypatch, tmp_path):
    monkeypatch.setenv("DUAL_AI_PROFILE_DIR", str(tmp_path / "profile"))
    manager = BrowserManager(state_dir=tmp_path / "state")
    monkeypatch.setattr(manager, "endpoint_alive", lambda: True)
    monkeypatch.setattr(
        manager,
        "_cdp_targets",
        lambda: [
            {"type": "page", "url": "https://gemini.google.com/app/abc", "title": "Gemini"},
            {"type": "page", "url": "https://auth.openai.com/login", "title": "Sign in"},
        ],
    )

    status = manager.probe_status()
    assert status["edge_running"] is True
    assert status["providers"]["gemini"]["tab_open"] is True
    assert status["providers"]["gemini"]["needs_login"] is False
    assert status["providers"]["chatgpt"]["tab_open"] is True
    assert status["providers"]["chatgpt"]["needs_login"] is True


def test_ensure_tab_assigns_distinct_tabs_for_gemini_and_chatgpt(tmp_path):
    manager = BrowserManager(state_dir=tmp_path / "state")

    gemini_page = MagicMock()
    gemini_page.url = "https://gemini.google.com/app"
    gemini_page.is_closed.return_value = False

    chatgpt_page = MagicMock()
    chatgpt_page.url = "https://chatgpt.com/"
    chatgpt_page.is_closed.return_value = False

    context = MagicMock()
    context.pages = [gemini_page, chatgpt_page]

    browser = MagicMock()
    browser.contexts = [context]
    browser.is_connected.return_value = True

    async def run():
        with patch.object(manager, "_connect_browser", AsyncMock(return_value=browser)):
            t_gem, t_gpt = await asyncio.gather(
                manager.ensure_tab("gemini"),
                manager.ensure_tab("chatgpt"),
            )
            assert t_gem is gemini_page
            assert t_gpt is chatgpt_page

    asyncio.run(run())
    assert page_host("https://CHATGPT.COM/c/123") == "chatgpt.com"

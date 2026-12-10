import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from server.workbench_mcp import APP_URI, WorkbenchService, build_server


def test_server_registers_all_tools_and_passive_workbench(tmp_path):
    svc = WorkbenchService(state_dir=tmp_path / "state")
    svc.manager.probe_status = MagicMock(return_value={
        "edge_running": False,
        "cdp_port": 9335,
        "profile_dir": str(tmp_path / "profile"),
        "providers": {
            "gemini": {"edge_running": False, "tab_open": False, "needs_login": True, "url": None, "title": None},
            "chatgpt": {"edge_running": False, "tab_open": False, "needs_login": True, "url": None, "title": None},
        },
    })
    svc.codex.probe = MagicMock(return_value={"available": True, "version": "codex-cli 0.174.0", "command": ["codex"], "reason": None})
    mcp, _ = build_server(svc)

    async def check():
        tools = await mcp.list_tools()
        by_name = {t.name: t for t in tools}
        for required in (
            "gemini_status", "gemini_chat", "gemini_deep_research", "gemini_research_status",
            "chatgpt_status", "chatgpt_chat", "chatgpt_deep_research", "chatgpt_research_status",
            "codex_status", "codex_run", "codex_resume", "codex_task_status", "codex_cancel",
            "open_workbench", "app_get_state", "app_open_login", "app_get_task_detail",
            "app_cancel_task", "app_save_preferences",
            "gemini_download_file", "chatgpt_download_file",
        ):
            assert required in by_name, f"Missing tool {required}"

        assert by_name["app_get_state"].meta["ui"]["visibility"] == ["app"]
        assert by_name["open_workbench"].meta["ui"]["resourceUri"] == APP_URI

        res = await mcp.call_tool("open_workbench", {})
        assert res.structured_content["edge"]["edge_running"] is False
        assert res.structured_content["codex"]["version"] == "codex-cli 0.174.0"

        saved = await mcp.call_tool("app_save_preferences", {"codex_effort": "high", "chatgpt_model": "Thinking"})
        assert saved.structured_content["preferences"]["codex_effort"] == "high"
        assert saved.structured_content["preferences"]["chatgpt_model"] == "Thinking"

        resources = await mcp.list_resources()
        ui_res = next(r for r in resources if str(r.uri) == APP_URI)
        assert (getattr(ui_res, "mimeType", None) or getattr(ui_res, "mime_type", None)) == "text/html;profile=mcp-app"

    asyncio.run(check())


def test_stdio_mcp_smoke(tmp_path):
    plugin_root = Path(__file__).resolve().parent.parent
    server_script = plugin_root / "server" / "workbench_mcp.py"

    async def run_smoke():
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(server_script)],
            env={
                "DUAL_AI_STATE_DIR": str(tmp_path / "state"),
                "DUAL_AI_PROFILE_DIR": str(tmp_path / "profile"),
                "DUAL_AI_CDP_PORT": "9399",
            },
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = {t.name for t in tools.tools}
                assert {"open_workbench", "gemini_chat", "chatgpt_chat", "codex_run"} <= names

                wb = await session.call_tool("open_workbench", {})
                assert wb.structured_content["edge"]["cdp_port"] == 9399

                res_list = await session.list_resources()
                assert any(str(r.uri) == APP_URI for r in res_list.resources)

                html_res = await session.read_resource(APP_URI)
                content = html_res.contents[0].text
                assert "<html" in content.lower()
                assert "UI bundle not built yet" not in content
                assert "<script src=\"http" not in content.lower()
                assert "<link href=\"http" not in content.lower()
                assert len(content.encode("utf-8")) < 10 * 1024 * 1024

    asyncio.run(run_smoke())

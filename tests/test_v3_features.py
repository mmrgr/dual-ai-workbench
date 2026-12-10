import asyncio
import json
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from server import browser_manager as bm
from server.browser_manager import BrowserManager, minimized_browser
from server.job_store import ApprovalStore, PrefsStore
from server.workbench_mcp import WorkbenchService, build_server
from server.workspace_bundle import prepare_bundle


async def call(mcp, tool, **arguments):
    result = await mcp.call_tool(tool, arguments)
    return result.structured_content if result.structured_content is not None else json.loads(result.content[0].text)


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.delenv("DUAL_AI_TOOL_SURFACE", raising=False)
    svc = WorkbenchService(tmp_path / "state")
    monkeypatch.setattr(svc.manager, "endpoint_alive", lambda: False)
    monkeypatch.setattr(svc.codex, "probe", lambda: {"available": True, "version": "test"})
    return svc


@pytest.mark.parametrize("identifier", ["parent", "thread"])
def test_resume_honors_inherited_permission_and_worktree_policy(service, tmp_path, identifier):
    service.store.save({"job_id": "parent", "provider": "codex", "thread_id": "thread",
                        "cwd": str(tmp_path), "mode": "workspace-write"})
    service.store.save({"job_id": "other", "provider": "gemini_chat", "thread_id": "foreign"})
    service.codex.resume = AsyncMock(return_value={"status": "complete"})
    mcp, _ = build_server(service)

    async def run():
        assert service.codex.find_job(identifier)["job_id"] == "parent"
        assert service.codex.find_job("other") is None
        assert service.codex.find_job("foreign") is None
        service.prefs.save({"codex_max_mode": "read-only"})
        assert (await call(mcp, "codex_resume", task_id_or_thread_id=identifier, prompt="edit"))["error_kind"] == "permission_denied"
        service.prefs.save({"codex_max_mode": "worktree-only"})
        assert (await call(mcp, "codex_resume", task_id_or_thread_id=identifier, prompt="edit"))["error_kind"] == "permission_denied"
        service.codex.resume.assert_not_awaited()
        job = service.store.get("parent")
        service.store.save({**job, "worktree_path": str(tmp_path / "worktree")})
        pending = await call(mcp, "codex_resume", task_id_or_thread_id=identifier, prompt="edit")
        assert pending["status"] == "awaiting_approval"
        assert "workspace-write (worktree)" in pending["summary"]
        assert (await call(mcp, "app_resolve_approval", approval_id=pending["approval_id"], decision="approve"))["status"] == "approved"
        assert (await call(mcp, "codex_resume", task_id_or_thread_id=identifier, prompt="edit",
                           approval_id=pending["approval_id"]))["status"] == "complete"
        assert service.codex.resume.await_args.kwargs["mode"] == "workspace-write"
        assert service.codex.resume.await_args.kwargs["task_id_or_thread_id"] == "parent"
        assert (await call(mcp, "codex_resume", task_id_or_thread_id=identifier, prompt="inspect",
                           mode="read-only"))["status"] == "complete"
        assert service.codex.resume.await_args.kwargs["mode"] == "read-only"

    asyncio.run(run())


def test_resume_never_falls_back_to_original_workspace_for_write(service, tmp_path):
    service.store.save({"job_id": "parent", "provider": "codex", "thread_id": "thread",
                        "cwd": str(tmp_path), "mode": "workspace-write", "worktree_path": str(tmp_path / "deleted")})
    service.prefs.save({"codex_max_mode": "worktree-only", "execution_control": "auto"})
    service.codex._spawn_task = MagicMock()
    mcp, _ = build_server(service)
    result = asyncio.run(call(mcp, "codex_resume", task_id_or_thread_id="thread", prompt="edit"))
    assert result["status"] == "failed"
    assert "Refusing to write in the original workspace" in result["error"]
    service.codex._spawn_task.assert_not_called()


def test_codex_approval_bound_to_full_request_and_policy_rechecked(service, tmp_path):
    service.prefs.save({"codex_default_mode": "workspace-write"})
    service.codex.run = AsyncMock(return_value={"status": "complete"})
    mcp, _ = build_server(service)

    async def run():
        args = {"prompt": "same preview " * 30 + "edit A", "cwd": str(tmp_path)}
        pending = await call(mcp, "codex_run", **args)
        assert pending["status"] == "awaiting_approval"
        approval_id = pending["approval_id"]
        assert (await call(mcp, "codex_run", **args))["approval_id"] == approval_id
        snap = await call(mcp, "app_get_state")
        assert snap["pending_approvals"][0]["approval_id"] == approval_id
        assert "binding" not in snap["pending_approvals"][0]
        await call(mcp, "workbench_approve", approval_id=approval_id, decision="approve")
        changed = {**args, "prompt": args["prompt"][:-1] + "B"}
        new_request = await call(mcp, "codex_run", **changed, approval_id=approval_id)
        assert new_request["status"] == "awaiting_approval"
        assert new_request["approval_id"] != approval_id
        service.prefs.save({"codex_max_mode": "read-only"})
        assert (await call(mcp, "codex_run", **args, approval_id=approval_id))["error_kind"] == "permission_denied"
        service.codex.run.assert_not_awaited()
        service.prefs.save({"codex_max_mode": "workspace-write"})
        assert (await call(mcp, "codex_run", **args, approval_id=approval_id))["status"] == "complete"
        assert (await call(mcp, "codex_run", **args, approval_id=approval_id))["status"] == "awaiting_approval"
        service.codex.run.assert_awaited_once()
        assert service.codex.run.await_args.kwargs["mode"] == "workspace-write"

    asyncio.run(run())


@pytest.mark.parametrize("provider", ["gemini", "chatgpt"])
@pytest.mark.parametrize("suffix,args", [
    ("deep_research", {"topic": "test research"}),
    ("upload_and_ask", {"file_paths": ["review.md"], "prompt": "review"}),
])
def test_direct_model_web_tools_require_approval(service, provider, suffix, args):
    driver = getattr(service, provider)
    driver._session = AsyncMock(side_effect=RuntimeError("driver reached"))
    mcp, _ = build_server(service)

    async def run():
        name = f"{provider}_{suffix}"
        tool = next(tool for tool in await mcp.list_tools() if tool.name == name)
        assert "approval_id" in tool.input_schema["properties"]
        pending = await call(mcp, name, **args)
        assert pending["status"] == "awaiting_approval"
        driver._session.assert_not_awaited()
        await call(mcp, "app_resolve_approval", approval_id=pending["approval_id"], decision="reject")
        assert (await call(mcp, name, **args, approval_id=pending["approval_id"]))["status"] == "rejected"
        driver._session.assert_not_awaited()
        next_request = await call(mcp, name, **args)
        await call(mcp, "workbench_approve", approval_id=next_request["approval_id"], decision="approve")
        assert (await call(mcp, name, **args, approval_id=next_request["approval_id"]))["error"] == "driver reached"
        driver._session.assert_awaited_once()

    asyncio.run(run())


def test_approval_consume_is_atomic_between_store_instances(tmp_path):
    store = ApprovalStore(tmp_path)
    pending = store.require("send", "Send one item", "request-binding")
    approval_id = pending["approval_id"]
    store.resolve(approval_id, "approve")
    with pytest.raises(ValueError, match="already resolved"):
        store.resolve(approval_id, "reject")
    with ThreadPoolExecutor(max_workers=5) as workers:
        results = list(workers.map(lambda _: ApprovalStore(tmp_path).require(
            "send", "Send one item", "request-binding", approval_id
        ), range(12)))
    assert sum(result is None for result in results) == 1
    assert len({r["approval_id"] for r in results if r is not None}) == 1
    records = json.loads((tmp_path / "approvals.json").read_text(encoding="utf-8"))
    assert records[approval_id]["status"] == "consumed"


@pytest.mark.parametrize("provider", ["gemini", "chatgpt"])
def test_app_and_model_actions_enforce_provider_toggles(service, provider):
    service.prefs.save({"execution_control": "auto", "enabled_providers": {provider: False}})
    service.store.save({"job_id": "r1", "provider": f"{provider}_research", "status": "awaiting_confirmation"})
    driver = getattr(service, provider)
    driver._session = AsyncMock()
    service.gemini.confirm_research = AsyncMock()
    service.chatgpt.research_status = AsyncMock(wraps=service.chatgpt.research_status)
    service.manager.open_login_window = AsyncMock()
    mcp, _ = build_server(service)

    async def run():
        for name, args in [
            ("app_reply_research", {"job_id": "r1", "reply": "reply"}),
            ("app_confirm_research", {"job_id": "r1"}),
            ("app_cancel_task", {"task_id": "r1"}),
            ("app_open_login", {"provider": "both"}),
            ("app_run_compare", {"topic": "compare"}),
            ("app_run_collaborate", {"topic": "debate", "mode": "debate"}),
            (f"{provider}_status", {}),
            (f"{provider}_open_login", {}),
            (f"{provider}_inspect_ui", {}),
            ("workbench_upload_workspace", {"prompt": "review", "target": "both"}),
        ]:
            assert (await call(mcp, name, **args))["error_kind"] == "disabled_by_user", name
        driver._session.assert_not_awaited()
        service.manager.open_login_window.assert_not_awaited()
        service.gemini.confirm_research.assert_not_awaited()
        service.chatgpt.research_status.assert_not_awaited()

    asyncio.run(run())


def test_bundle_skips_ignored_traversal_and_preflights_large_files(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "sub").mkdir()
    (repo / "ignored").mkdir()
    (repo / ".gitignore").write_text("# comment\n*.log\n!keep.log\n/only-root.txt\nignored/\n", encoding="utf-8")
    for file in ("debug.log", "keep.log", "only-root.txt", "sub/only-root.txt", "ignored/notes.txt"):
        (repo / file).write_text(file, encoding="utf-8")
    big = repo / "big.txt"
    with big.open("wb") as stream:
        stream.truncate(2_000_000)
    (tmp_path / "outside.txt").write_text("outside-content", encoding="utf-8")
    original_read = Path.read_bytes

    def guarded_read(path):
        assert path != big, "oversize file was read"
        assert path.is_relative_to(repo), "external path was read"
        return original_read(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read)
    result = prepare_bundle(cwd=str(repo), paths=[".", "../outside.txt"], max_bytes=2048, state_dir=tmp_path / "state")
    assert set(result["files_included"]) == {".gitignore", "keep.log", str(Path("sub/only-root.txt"))}
    assert {entry["file"] for entry in result["files_preview"]} == set(result["files_included"])
    assert any("outside workspace" in entry for entry in result["skipped_files"])
    assert any("before reading" in entry for entry in result["skipped_files"])
    assert sum(".gitignore" in entry for entry in result["skipped_files"]) == 3


def test_bundle_rejects_file_links_and_linked_directory_ancestors(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    real_dir = repo / "real"
    real_dir.mkdir()
    (real_dir / "good.txt").write_text("good", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("private", encoding="utf-8")
    try:
        (repo / "external.txt").symlink_to(outside)
        (repo / "internal.txt").symlink_to(real_dir / "good.txt")
        (repo / "linked").symlink_to(real_dir, target_is_directory=True)
    except OSError:
        # Windows test runners may lack SeCreateSymbolicLinkPrivilege.
        original_link = Path.is_symlink
        links = {repo / "internal.txt", repo / "linked"}
        (repo / "internal.txt").touch()
        (repo / "linked").mkdir(exist_ok=True)
        (repo / "linked" / "good.txt").touch()
        monkeypatch.setattr(Path, "is_symlink", lambda path: path in links or original_link(path))
    result = prepare_bundle(cwd=str(repo), paths=[".", "linked/good.txt", "../outside.txt"], state_dir=tmp_path / "state")
    assert result["files_included"] == [str(Path("real/good.txt"))]
    assert any("outside" in line and "outside workspace" in line for line in result["skipped_files"])
    assert any("internal.txt" in line and "symlink" in line for line in result["skipped_files"])
    assert any(str(Path("linked/good.txt")) in line and "symlink" in line for line in result["skipped_files"])


def test_git_diff_is_rooted_filtered_and_strictly_byte_bounded(tmp_path):
    repo = tmp_path / "repo"
    ws = repo / "nested"
    ws.mkdir(parents=True)
    for file in (repo / "outside.txt", ws / "ignored.txt", ws / "edit.txt"):
        file.write_text("initial\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    for file, content in ((repo / "outside.txt", "OUTSIDE"), (ws / "ignored.txt", "IGNORED"), (ws / "edit.txt", "测" * 4000)):
        file.write_text(content, encoding="utf-8")
    (ws / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    result = prepare_bundle(cwd=str(ws), include_git_diff=True, max_bytes=297, state_dir=tmp_path / "state")
    data = Path(result["bundle_path"]).read_bytes()
    assert len(data) == result["total_bytes"] <= 297
    assert "测" in data.decode("utf-8")
    assert b"truncated" in data and b"OUTSIDE" not in data and b"IGNORED" not in data
    assert result["git_diff_included"] is True
    assert any("ignored.txt" in line and ".gitignore" in line for line in result["skipped_files"])
    tiny = prepare_bundle(cwd=str(ws), include_git_diff=True, max_bytes=4, state_dir=tmp_path / "state")
    assert tiny["status"] == "failed"
    assert tiny["git_diff_included"] is False
    assert any("truncated" in line for line in tiny["skipped_files"])


def test_workspace_upload_requires_approval_and_audits_redaction(service, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "readme.md").write_text(
        "safe\n-----BEGIN PRIVATE KEY-----\nTESTPRIVATEKEYCONTENT\n-----END PRIVATE KEY-----\n", encoding="utf-8",
    )
    service.gemini.upload_and_ask = AsyncMock(return_value={"response": "ok"})
    service.chatgpt.upload_and_ask = AsyncMock(return_value={"error": "upload rejected"})
    mcp, _ = build_server(service)

    async def run():
        args = dict(prompt="review", target="both", cwd=str(repo), paths=["readme.md"], redact=True)
        request = await call(mcp, "workbench_upload_workspace", **args)
        assert request["status"] == "awaiting_approval"
        assert not service.store.all(provider="upload_audit")
        service.gemini.upload_and_ask.assert_not_awaited()
        key = request["approval_id"]
        await call(mcp, "app_resolve_approval", approval_id=key, decision="approve")
        result = await call(mcp, "workbench_upload_workspace", approval_id=key, **args)
        assert result["status"] == "partial"
        bundle = result["bundle"]
        assert bundle["redacted_details"] == [{"file": "readme.md", "line": 2, "kind": "private_key", "preview": "----...----"}]
        assert bundle["files_preview"][0]["file"] == "readme.md"
        assert "TESTPRIVATEKEYCONTENT" not in Path(bundle["bundle_path"]).read_text(encoding="utf-8")
        audit = {job["target"]: job for job in service.store.list_recent(provider="upload_audit")}
        assert {name: job["status"] for name, job in audit.items()} == {"gemini": "complete", "chatgpt": "failed"}
        assert all(job["files"] == ["readme.md"] and job["redactions_applied"] == 1 for job in audit.values())

    asyncio.run(run())


def test_compare_is_parallel_and_deduplicates_sources(service):
    async def run():
        gem_started, gpt_started = asyncio.Event(), asyncio.Event()
        async def gem(**kwargs):
            gem_started.set()
            await gpt_started.wait()
            return {"response": "gem", "sources": ["https://example.org/a?utm_source=one", "https://example.org/a?id=2"]}
        async def gpt(**kwargs):
            gpt_started.set()
            await gem_started.wait()
            return {"response": "gpt", "sources": ["https://example.org/a", "https://example.org/a?id=3"]}
        service.gemini.chat, service.chatgpt.chat = gem, gpt
        mcp, _ = build_server(service)
        data = await asyncio.wait_for(call(mcp, "workbench_collaborate", topic="compare"), timeout=2)
        assert data["status"] == "complete"
        assert data["shared_sources"] == ["https://example.org/a?utm_source=one"]
        assert len(data["sources"]) == 3
        assert data["gemini"]["response"] == "gem"
        assert data["chatgpt"]["response"] == "gpt"

    asyncio.run(run())


@pytest.mark.parametrize("mode,expected", [
    ("plan_critique", ["chatgpt", "gemini", "chatgpt"]),
    ("debate", ["gemini", "chatgpt", "gemini", "chatgpt", "chatgpt"]),
    ("research_verify", ["gemini", "chatgpt"]),
])
def test_collaboration_stages_and_model_approval(service, mode, expected):
    steps = []

    async def answer(provider, **kw):
        assert service.manager._background_window_mode() == "minimized"
        steps.append((provider, kw))
        return {"response": f"{provider} result {len(steps)}", "sources": [f"https://example.org/a?utm_source={provider}"]}

    async def gem(**kw):
        return await answer("gemini", **kw)
    async def gpt(**kw):
        return await answer("chatgpt", **kw)
    service.gemini.chat, service.chatgpt.chat = gem, gpt
    service.prefs.save({"window_mode": "normal"})
    mcp, _ = build_server(service)

    async def run():
        args = dict(topic="test topic", mode=mode, web_search=False)
        pending = await call(mcp, "workbench_collaborate", **args)
        assert pending["status"] == "awaiting_approval"
        assert mode in pending["summary"]
        assert not steps
        await call(mcp, "workbench_approve", approval_id=pending["approval_id"], decision="approve")
        data = await call(mcp, "workbench_collaborate", approval_id=pending["approval_id"], **args)
        assert data["status"] == "complete" and len(data["sources"]) == 1
        assert data["synthesis"] == f"chatgpt result {len(steps)}"
        assert [provider for provider, _ in steps] == expected
        assert all(not kw["web_search"] for provider, kw in steps if provider == "chatgpt")
        if mode == "debate":
            assert "chatgpt result 2" in steps[2][1]["prompt"] and "gemini result 1" in steps[3][1]["prompt"]
            assert "result 1" not in steps[1][1]["prompt"]
            assert "open disagreements" in steps[4][1]["prompt"]
        elif mode == "plan_critique":
            assert steps[0][1]["model"] == "Thinking"
            assert "chatgpt result 1" in steps[1][1]["prompt"]
            assert "gemini result 2" in steps[2][1]["prompt"]
        else:
            assert "gemini result 1" in steps[1][1]["prompt"]
            assert "Check dates" in steps[1][1]["prompt"]
        assert service.store.get(data["job_id"])["report_markdown"] == data["report_markdown"]

    asyncio.run(run())


def test_collaboration_grounds_first_and_never_sends_after_failed_grounding(service, tmp_path):
    service.codex.run = AsyncMock(return_value={"status": "running", "job_id": "repo-read"})
    service.codex.task_status = AsyncMock(return_value={"status": "complete", "final_message": "verified repo context"})
    async def answer(**kwargs):
        assert "verified repo context" in kwargs["prompt"]
        service.codex.task_status.assert_awaited()
        return {"response": "answer"}
    service.gemini.chat = AsyncMock(side_effect=answer)
    service.chatgpt.chat = AsyncMock(side_effect=answer)
    mcp, _ = build_server(service)

    async def run():
        args = dict(topic="test topic", ground_cwd=str(tmp_path))
        pending = await call(mcp, "workbench_collaborate", **args)
        assert pending["status"] == "awaiting_approval"
        assert str(tmp_path) in pending["summary"]
        service.codex.run.assert_not_awaited()
        data = await call(mcp, "app_run_collaborate", **args)
        assert data["status"] == "complete" and data["grounding_task_id"] == "repo-read"
        assert service.codex.run.await_args.kwargs["mode"] == "read-only"
        service.gemini.chat.assert_awaited_once()
        service.codex.task_status.return_value = {"status": "failed", "error": "no repo"}
        assert (await call(mcp, "app_run_collaborate", **args))["error"] == "no repo"
        service.gemini.chat.assert_awaited_once()
        service.prefs.save({"enabled_providers": {"codex": False}})
        assert (await call(mcp, "app_run_collaborate", **args))["error_kind"] == "disabled_by_user"
        assert service.codex.run.await_count == 2

    asyncio.run(run())


def test_failed_followup_keeps_usable_collaboration_rounds(service):
    service.gemini.chat = AsyncMock(return_value={"error": "needs login"})
    service.chatgpt.chat = AsyncMock(return_value={"response": "initial plan"})
    service.prefs.save({"execution_control": "auto"})
    data = asyncio.run(service.collaborate("topic", "plan_critique"))
    assert data["status"] == "partial"
    assert "needs login" in data["error"] and "initial plan" in data["report_markdown"]
    assert data["synthesis"] == ""
    service.chatgpt.chat.assert_awaited_once()


def test_cdp_port_identity_blocks_wrong_browser_profile_or_service(service, monkeypatch, tmp_path):
    manager = service.manager
    monkeypatch.setattr(bm.sys, "platform", "win32")
    monkeypatch.setattr(bm.socket, "create_connection", lambda *_a, **_kw: MagicMock())
    monkeypatch.setattr(manager, "configured_browser", lambda: "chrome")
    monkeypatch.setattr(manager, "profile_dir_for", lambda *_args: tmp_path / "dedicated")
    monkeypatch.setattr(manager, "browser_executable", lambda *_args: str(tmp_path / "chrome.exe"))
    monkeypatch.setattr(manager, "endpoint_alive", bm.BrowserManager.endpoint_alive.__get__(manager))
    owner = {"pid": 321, "executable": str(tmp_path / "msedge.exe"), "profile_dir": str(tmp_path / "dedicated")}
    monkeypatch.setattr(manager, "_windows_cdp_owner", lambda: owner)
    launch = MagicMock()
    monkeypatch.setattr(manager, "_launch", launch)
    status = manager.probe_status()
    assert status["cdp_conflict"] and status["cdp_owner"]["pid"] == 321
    assert not status["browser_running"]
    assert service.doctor()["browser"]["cdp_conflict"]
    with pytest.raises(RuntimeError, match="CDP conflict"):
        asyncio.run(manager.ensure_tab("gemini"))
    launch.assert_not_called()

    owner["executable"] = str(tmp_path / "chrome.exe")
    owner["profile_dir"] = str(tmp_path / "wrong-profile")
    assert manager.probe_status()["cdp_conflict"]
    owner["profile_dir"] = str(tmp_path / "dedicated")
    version = {"Browser": "Chrome/150", "User-Agent": "Mozilla/5.0 Chrome/150 Edg/150",
               "webSocketDebuggerUrl": f"ws://localhost:{manager.port}/devtools/browser/test"}

    class Response(BytesIO):
        status = 200

    def open_url(url, **_kwargs):
        if url.endswith("/json/version"):
            return Response(json.dumps(version).encode())
        return Response(b"[]")

    opener = MagicMock()
    opener.open.side_effect = open_url
    monkeypatch.setattr(bm.urllib.request, "build_opener", lambda *_args: opener)
    assert manager.probe_status()["cdp_conflict"]
    version["User-Agent"] = "Mozilla/5.0 Chrome/150"
    status = manager.probe_status()
    assert status["browser_running"] and not status["cdp_conflict"]
    assert status["cdp_product"] == "Chrome/150"
    opener.open.side_effect = OSError("not a CDP service")
    assert manager.probe_status()["cdp_conflict"]


def test_unrelated_tcp_listener_is_reported_as_conflict(tmp_path, monkeypatch):
    manager = BrowserManager(tmp_path)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        manager.port = listener.getsockname()[1]
        if bm.sys.platform == "win32":
            monkeypatch.setattr(manager, "_windows_cdp_owner", lambda: {})
        opener = MagicMock()
        opener.open.side_effect = OSError("not HTTP")
        monkeypatch.setattr(bm.urllib.request, "build_opener", lambda *_args: opener)
        assert manager.probe_status()["cdp_conflict"] is True


def test_browser_recovers_disconnect_and_crashed_tab_without_foreground(tmp_path, monkeypatch):
    manager = BrowserManager(tmp_path)
    old_browser, new_browser = MagicMock(), MagicMock()
    old_browser.is_connected.return_value = False
    new_browser.is_connected.return_value = True
    old_client = MagicMock()
    old_client.stop = AsyncMock()
    manager.browser, manager.playwright = old_browser, old_client

    def page(url):
        p = MagicMock()
        p.url = url
        p.is_closed.return_value = False
        p.goto, p.bring_to_front = AsyncMock(), AsyncMock()
        return p

    crashed, replacement = page("https://gemini.google.com/app"), page("about:blank")
    context = MagicMock()
    context.pages = [crashed]
    context.new_page = AsyncMock(return_value=replacement)
    new_browser.contexts = [context]
    new_client = MagicMock()
    new_client.chromium.connect_over_cdp = AsyncMock(return_value=new_browser)
    fresh = MagicMock()
    fresh.start = AsyncMock(return_value=new_client)
    monkeypatch.setattr(bm, "async_playwright", lambda: fresh)
    monkeypatch.setattr(manager, "_endpoint_ready", AsyncMock(return_value=True))
    monkeypatch.setattr(manager, "configured_window_mode", lambda: "normal")
    window_state = AsyncMock()
    monkeypatch.setattr(manager, "_set_window_state", window_state)

    async def run():
        with minimized_browser():
            assert await manager.ensure_tab("gemini") is crashed
            callback = crashed.once.call_args.args[1]
            callback(crashed)
            assert await manager.ensure_tab("gemini") is replacement
            assert await manager.ensure_tab("gemini") is replacement

    asyncio.run(run())
    old_client.stop.assert_awaited_once()
    new_client.chromium.connect_over_cdp.assert_awaited_once()
    context.new_page.assert_awaited_once()
    replacement.goto.assert_awaited_once()
    assert all(args.args[-1] == "minimized" for args in window_state.await_args_list)
    crashed.bring_to_front.assert_not_awaited()
    replacement.bring_to_front.assert_not_awaited()


def test_history_prune_export_and_preset_round_trip(service, tmp_path):
    base = service.store.state_dir
    store = service.store
    done = store.record_activity("codex", "Recent", final_message="done", _internal="not public")
    old = store.record_activity("gemini_research", "Old", report_markdown="report")
    active = store.record_activity("chatgpt_research", "Active", status="awaiting_clarification")
    raw = store.all()
    past = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    for job in (old, active):
        raw[job["job_id"]]["updated_at"] = past
    store.path.write_text(json.dumps(raw), encoding="utf-8")
    mcp, _ = build_server(service)

    async def run():
        md = await call(mcp, "app_manage_history", action="export", task_id=old["job_id"])
        assert "report" in md["content"] and "Recent" not in md["content"]
        assert Path(md["path"]).parent == base / "exports"
        assert Path(md["path"]).read_text(encoding="utf-8") == md["content"]
        payload = await call(mcp, "app_manage_history", action="export", format="json")
        exported = json.loads(Path(payload["path"]).read_text(encoding="utf-8"))
        assert len(exported) == 3 and all("_internal" not in row for row in exported)
        cleaned = await call(mcp, "app_manage_history", action="clear", older_than_days=30)
        assert cleaned == {"status": "complete", "removed": 1, "remaining": 2}
        assert Path(md["path"]).is_file()
        assert set(store.all()) == {done["job_id"], active["job_id"]}
        assert store.clear_history(keep_active=False)["remaining"] == 0

        preset = {"id": "u-abc", "label": "自定义", "prompt": "plan", "providers": ["codex"], "web_search": False}
        data = await call(mcp, "app_manage_presets", action="import", content=json.dumps([preset]))
        assert data["preferences"]["custom_presets"][0]["providers"] == ["codex"]
        data = await call(mcp, "app_manage_presets", action="export")
        assert json.loads(data["content"])[0]["label"] == "自定义"
        other = PrefsStore(tmp_path / "other").import_presets(data["content"])
        assert other["custom_presets"] == service.prefs.get()["custom_presets"]

    asyncio.run(run())


@pytest.mark.parametrize("content", [
    "not JSON", "{}", '[{"label": true, "prompt": "x"}]', '[{"label": "x", "prompt": "y", "web_search": "false"}]',
    '[{"label": "x", "prompt": "y", "providers": ["other"]}]', '[{"id": "codex-exec", "label": "x", "prompt": "y"}]',
    '[{"id": "same", "label": "x", "prompt": "y"}, {"id": "same", "label": "x", "prompt": "y"}]',
    '[{"label": "x", "prompt": "y", "unknown": "z"}]',
])
def test_invalid_preset_import_leaves_preferences_unmodified(tmp_path, content):
    prefs = PrefsStore(tmp_path)
    prefs.save({"custom_presets": [{"label": "Kept", "prompt": "Original"}], "codex_max_mode": "read-only"})
    before = prefs.get()
    with pytest.raises(ValueError):
        prefs.import_presets(content)
    assert prefs.get() == before


def test_model_and_reasoning_effort_preferences_and_forwarding(service, tmp_path):
    from unittest.mock import patch

    service.prefs.save({"execution_control": "auto"})
    mcp, _ = build_server(service)

    async def run():
        saved = await call(
            mcp,
            "app_save_preferences",
            gemini_model="Pro",
            gemini_thinking_level="high",
            chatgpt_model="Auto",
            chatgpt_thinking="true",
            codex_model="gpt-5.4",
            codex_effort="xhigh",
            codex_default_mode="read-only",
        )
        p = saved["preferences"]
        assert p["gemini_model"] == "Pro"
        assert p["gemini_thinking_level"] == "high"
        assert p["chatgpt_model"] == "Auto"
        assert p["chatgpt_thinking"] is True
        assert p["codex_model"] == "gpt-5.4"
        assert p["codex_effort"] == "xhigh"

        with pytest.raises(ValueError):
            service.prefs.save({"gemini_thinking_level": "extreme"})
        with pytest.raises(ValueError):
            service.prefs.save({"chatgpt_thinking": "maybe"})

        # Clearing nullable model & thinking settings restores None
        cleared = await call(
            mcp,
            "app_save_preferences",
            gemini_model="",
            gemini_thinking_level="",
            chatgpt_model="",
            chatgpt_thinking="auto",
            codex_model="",
            codex_effort="medium",
        )
        cp = cleared["preferences"]
        assert cp["gemini_model"] is None
        assert cp["gemini_thinking_level"] is None
        assert cp["chatgpt_thinking"] is None

        # app_run_collaborate forwards explicit per-run model & effort overrides
        repo = tmp_path / "repo"
        repo.mkdir()
        codex_mock = AsyncMock(return_value={"job_id": "cx1", "status": "complete", "final_message": "Repo context"})
        gem_mock = AsyncMock(return_value={"response": "Gem ok", "sources": []})
        gpt_mock = AsyncMock(return_value={"response": "GPT ok", "sources": []})
        with (
            patch.object(service.codex, "run", codex_mock),
            patch.object(service.gemini, "chat", gem_mock),
            patch.object(service.chatgpt, "chat", gpt_mock),
        ):
            res = await call(
                mcp,
                "app_run_collaborate",
                topic="Design module",
                mode="plan_critique",
                ground_cwd=str(repo),
                gemini_model="Thinking",
                gemini_thinking_level="medium",
                chatgpt_model="Pro",
                chatgpt_thinking=True,
                codex_model="gpt-5.3-codex",
                codex_effort="high",
            )
            assert res["status"] == "complete"
            assert codex_mock.call_args.kwargs["model"] == "gpt-5.3-codex"
            assert codex_mock.call_args.kwargs["effort"] == "high"
            assert gem_mock.call_args.kwargs["model"] == "Thinking"
            assert gem_mock.call_args.kwargs["thinking_level"] == "medium"
            assert gpt_mock.call_args.kwargs["model"] == "Pro"
            assert gpt_mock.call_args.kwargs["thinking"] is True

    asyncio.run(run())


def test_app_only_ui_launch_poll_upload_and_codex_tools(service, tmp_path):
    from unittest.mock import patch

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (repo / "secret.py").write_text('API_KEY = "sk-proj-1234567890abcdefghijklmnop"\n', encoding="utf-8")

    mcp, _ = build_server(service)

    async def run():
        # 1. app_start_research respects provider toggle and forwards to driver
        service.prefs.save({"enabled_providers": {"gemini": False}})
        blocked_res = await call(mcp, "app_start_research", provider="gemini", topic="Water treatment")
        assert blocked_res["error_kind"] == "disabled_by_user"
        service.prefs.save({"enabled_providers": {"gemini": True, "chatgpt": True, "codex": True}})

        with patch.object(
            service.gemini, "deep_research", AsyncMock(return_value={"job_id": "gem-r1", "status": "awaiting_confirmation"})
        ) as start_mock:
            res = await call(mcp, "app_start_research", provider="gemini", topic="Water treatment", auto_confirm=False)
            assert res["job_id"] == "gem-r1"
            start_mock.assert_awaited_once_with(topic="Water treatment", auto_confirm=False, wait_seconds=12)

        # 2. app_poll_task routes codex & research polling and blocks disabled provider
        service.store.save({"job_id": "cx-poll", "provider": "codex", "status": "running", "cwd": str(repo)})
        service.store.save({"job_id": "gem-poll", "provider": "gemini_research", "status": "running", "topic": "T"})
        with patch.object(
            service.codex, "task_status", AsyncMock(return_value={"job_id": "cx-poll", "status": "complete", "final_message": "done"})
        ) as cx_poll, patch.object(
            service.gemini, "research_status", AsyncMock(return_value={"job_id": "gem-poll", "status": "complete", "report_markdown": "# Done"})
        ) as gem_poll:
            assert (await call(mcp, "app_poll_task", task_id="cx-poll", wait_seconds=2))["status"] == "complete"
            cx_poll.assert_awaited_once_with(task_id="cx-poll", wait_seconds=2)
            assert (await call(mcp, "app_poll_task", task_id="gem-poll", wait_seconds=4))["status"] == "complete"
            gem_poll.assert_awaited_once_with(job_id="gem-poll", wait_seconds=4)

        service.prefs.save({"enabled_providers": {"codex": False}})
        assert (await call(mcp, "app_poll_task", task_id="cx-poll"))["error_kind"] == "disabled_by_user"
        service.prefs.save({"enabled_providers": {"codex": True}})

        # 3. app_upload_bundle blocks unredacted secrets, uploads when redacted & records audit
        service.gemini.upload_and_ask = AsyncMock(return_value={"response": "Looks solid"})
        blocked_up = await call(mcp, "app_upload_bundle", prompt="Review", target="gemini", cwd=str(repo), paths=["secret.py"])
        assert blocked_up["status"] == "blocked_by_secrets"
        service.gemini.upload_and_ask.assert_not_awaited()

        ok_up = await call(mcp, "app_upload_bundle", prompt="Review", target="gemini", cwd=str(repo), paths=["app.py"])
        assert ok_up["status"] == "complete"
        assert ok_up["results"]["gemini"]["response"] == "Looks solid"
        service.gemini.upload_and_ask.assert_awaited_once()
        audits = service.store.list_recent(provider="upload_audit")
        assert audits and audits[0]["files"] == ["app.py"] and audits[0]["status"] == "complete"

        # 4. app_run_codex & app_resume_codex strictly enforce codex_max_mode & worktree safety
        service.prefs.save({"codex_max_mode": "read-only"})
        assert (await call(mcp, "app_run_codex", prompt="Edit", cwd=str(repo), mode="workspace-write"))["error_kind"] == "permission_denied"

        service.prefs.save({"codex_max_mode": "worktree-only"})
        assert (await call(mcp, "app_run_codex", prompt="Edit", cwd=str(repo), mode="workspace-write", worktree=False))["error_kind"] == "permission_denied"

        with patch.object(service.codex, "run", AsyncMock(return_value={"job_id": "cx-new", "status": "complete"})) as cx_run:
            ran = await call(mcp, "app_run_codex", prompt="Edit", cwd=str(repo), mode="workspace-write", worktree=True, effort="high")
            assert ran["status"] == "complete"
            cx_run.assert_awaited_once()
            assert cx_run.call_args.kwargs["worktree"] is True

        service.store.save({"job_id": "parent-cx", "provider": "codex", "thread_id": "thr-1", "cwd": str(repo), "mode": "workspace-write", "worktree_path": str(repo / "deleted-wt")})
        assert "Refusing to write" in (await call(mcp, "app_resume_codex", task_id_or_thread_id="parent-cx", prompt="Follow up"))["error"]

        with patch.object(service.codex, "resume", AsyncMock(return_value={"job_id": "parent-cx", "status": "complete"})) as cx_res:
            resumed = await call(mcp, "app_resume_codex", task_id_or_thread_id="parent-cx", prompt="Analyze only", mode="read-only")
            assert resumed["status"] == "complete"
            assert cx_res.call_args.kwargs["mode"] == "read-only"

    asyncio.run(run())

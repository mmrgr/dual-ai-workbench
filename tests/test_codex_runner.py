import asyncio
import json
import sys
from pathlib import Path

import pytest

from server.codex_runner import CodexRunner, resolve_codex_command
from server.job_store import JobStore, PrefsStore


def test_resolve_codex_command_extracts_node_entry_from_cmd_shim(tmp_path):
    npm_dir = tmp_path / "npm"
    pkg_bin = npm_dir / "node_modules" / "@openai" / "codex" / "bin"
    pkg_bin.mkdir(parents=True)
    codex_js = pkg_bin / "codex.js"
    codex_js.write_text("console.log('codex');", encoding="utf-8")

    node_exe = npm_dir / "node.exe"
    node_exe.write_text("", encoding="utf-8")

    shim = npm_dir / "codex.cmd"
    shim.write_text('"%~dp0\\node_modules\\@openai\\codex\\bin\\codex.js" %*\r\n', encoding="utf-8")

    cmd = resolve_codex_command(str(shim))
    assert cmd == [str(node_exe), str(codex_js)]


def test_codex_runner_exec_and_resume_with_fake_cli(tmp_path, monkeypatch):
    work_dir = tmp_path / "repo"
    work_dir.mkdir()
    state_dir = tmp_path / "state"
    runner = CodexRunner(store=JobStore(state_dir), prefs=PrefsStore(state_dir), state_dir=state_dir)

    fake_script = tmp_path / "fake_codex.py"
    fake_script.write_text(
        """
import json, sys, pathlib
args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 0.174.0")
    raise SystemExit(0)
prompt = sys.stdin.read()
out_idx = args.index("-o") + 1
out_file = pathlib.Path(args[out_idx])
is_resume = "resume" in args
if is_resume:
    assert "-C" not in args and "-s" not in args, f"Unsupported resume flags: {args}"
tid = "thread-abc-123"
if not is_resume:
    print(json.dumps({"type": "thread.started", "thread_id": tid}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "command_execution"}}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "file_change", "changes": [{"path": "foo.py"}]}}), flush=True)
out_file.write_text(f"Handled ({'resume' if is_resume else 'run'}): {prompt.strip()}", encoding="utf-8")
""",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        runner,
        "probe",
        lambda: {"available": True, "version": "codex-cli 0.174.0", "command": [sys.executable, str(fake_script)], "reason": None},
    )

    res = asyncio.run(runner.run("Inspect architecture", cwd=str(work_dir), mode="read-only", effort="high", wait_seconds=10))
    assert res["status"] == "complete"
    assert res["thread_id"] == "thread-abc-123"
    assert res["command_count"] == 1
    assert res["changed_files"] == ["foo.py"]
    assert res["final_message"] == "Handled (run): Inspect architecture"

    resumed = asyncio.run(runner.resume(res["job_id"], "Follow up check", wait_seconds=10))
    assert resumed["status"] == "complete"
    assert resumed["parent_job_id"] == res["job_id"]
    assert resumed["final_message"] == "Handled (resume): Follow up check"


def test_codex_runner_rejects_worktree_in_readonly_mode(tmp_path):
    work_dir = tmp_path / "repo"
    work_dir.mkdir()
    runner = CodexRunner(state_dir=tmp_path / "state")
    with pytest.raises(ValueError, match="workspace-write"):
        asyncio.run(runner.run("Edit", cwd=str(work_dir), mode="read-only", worktree=True))

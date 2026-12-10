"""Lightweight asynchronous runner for the local Codex CLI (`codex exec`)."""

import asyncio
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

from .job_store import VALID_CODEX_EFFORTS, VALID_CODEX_MODES, JobStore, PrefsStore, resolve_state_dir
from .web_common import public_job


CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_DIFF_BYTES = 32768


def _absolute(value: str | None) -> Path | None:
    if not value:
        return None
    path = Path(os.path.expanduser(os.path.expandvars(str(value).strip().strip('"'))))
    return path if path.is_absolute() else None


def resolve_codex_command(explicit_path: str | None = None) -> list[str] | None:
    """Resolve `codex` into a CreateProcess-safe command list without cmd.exe quoting issues."""
    candidate = explicit_path or os.getenv("DUAL_AI_CODEX_PATH") or shutil.which("codex")
    if not candidate:
        return None
    shim = Path(candidate).expanduser().resolve()
    if not shim.is_file():
        return None

    if os.name != "nt" or shim.suffix.lower() not in {".cmd", ".bat"}:
        return [str(shim)]

    # Direct sibling .exe if present
    exe_sibling = shim.with_suffix(".exe")
    if exe_sibling.is_file():
        return [str(exe_sibling)]

    try:
        source = shim.read_bytes()[:16385]
    except OSError:
        return [str(shim)]

    text = source.decode("utf-8", errors="replace")
    refs = re.findall(r'"([^"\r\n]*[\\/]@openai[\\/]codex[\\/]bin[\\/]codex\.(?:js|exe))"', text, re.I)
    package = shim.parent / "node_modules" / "@openai" / "codex"
    for ref in refs:
        expanded = re.sub(r"^%(?:~dp0|dp0%)[\\/]?", lambda _: str(shim.parent) + os.sep, ref, flags=re.I)
        ref_path = Path(expanded)
        if ref_path.is_file():
            if ref_path.suffix.lower() == ".exe":
                return [str(ref_path)]
            package = ref_path.parent.parent
            break

    machine = platform.machine().lower()
    arch = {
        "amd64": ("x64", "x86_64"),
        "x86_64": ("x64", "x86_64"),
        "arm64": ("arm64", "aarch64"),
        "aarch64": ("arm64", "aarch64"),
    }.get(machine)
    if arch:
        binary = Path("vendor") / (arch[1] + "-pc-windows-msvc") / "codex" / "codex.exe"
        for root in (
            package / "node_modules" / "@openai" / ("codex-win32-" + arch[0]),
            package.parent / ("codex-win32-" + arch[0]),
            package,
        ):
            if (root / binary).is_file():
                return [str(root / binary)]

    entry = package / "bin" / "codex.js"
    if entry.is_file():
        folders = [shim.parent]
        for key in ("ProgramW6432", "ProgramFiles"):
            if folder := _absolute(os.environ.get(key)):
                folders.append(folder / "nodejs")
        folders.extend(p for part in os.environ.get("PATH", "").split(os.pathsep) if (p := _absolute(part)))
        for folder in folders:
            node = folder / "node.exe"
            if node.is_file():
                return [str(node), str(entry)]
    return [str(shim)]


def _run_git(cwd: Path, args: list[str], timeout: float = 5.0) -> tuple[int, str]:
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        return res.returncode, res.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def _is_git_repo(cwd: Path) -> bool:
    code, out = _run_git(cwd, ["rev-parse", "--is-inside-work-tree"])
    return code == 0 and out.lower() == "true"


def _git_worktrees(cwd: Path) -> dict[str, str]:
    """Map resolved worktree path -> branch name."""
    code, out = _run_git(cwd, ["worktree", "list", "--porcelain"])
    if code != 0 or not out:
        return {}
    result: dict[str, str] = {}
    current_path = None
    current_branch = ""
    for line in out.splitlines() + [""]:
        if not line.strip():
            if current_path:
                result[str(Path(current_path).resolve())] = current_branch
            current_path = None
            current_branch = ""
            continue
        if line.startswith("worktree "):
            current_path = line[9:].strip()
        elif line.startswith("branch "):
            ref = line[7:].strip()
            current_branch = ref.removeprefix("refs/heads/")
    return result


def _git_dirty_paths(cwd: Path) -> set[str]:
    code, out = _run_git(cwd, ["status", "--porcelain"])
    if code != 0 or not out:
        return set()
    paths = set()
    for line in out.splitlines():
        if len(line) > 3:
            entry = line[3:].strip()
            if " -> " in entry:
                entry = entry.split(" -> ", 1)[1].strip()
            paths.add(entry.strip('"'))
    return paths


def _collect_git_summary(target_dir: Path, pre_dirty: set[str], reported_files: list[str], is_worktree: bool) -> tuple[str, str, list[str]]:
    if not _is_git_repo(target_dir):
        return "", "", reported_files
    post_dirty = _git_dirty_paths(target_dir)
    if is_worktree:
        scoped = sorted(post_dirty | set(reported_files))
    else:
        newly_touched = (post_dirty - pre_dirty) | set(reported_files)
        scoped = sorted(newly_touched)
    if not scoped:
        return "", "", []
    _, stat_out = _run_git(target_dir, ["diff", "--stat", "--", *scoped])
    _, patch_out = _run_git(target_dir, ["diff", "--", *scoped])
    if len(patch_out.encode("utf-8", errors="replace")) > MAX_DIFF_BYTES:
        patch_out = patch_out[:MAX_DIFF_BYTES] + "\n... [diff truncated at 32 KB] ..."
    return stat_out, patch_out, scoped


class CodexRunner:
    """Manage background `codex exec` / `codex exec resume` runs and persistent task records."""

    def __init__(
        self,
        store: JobStore | None = None,
        prefs: PrefsStore | None = None,
        state_dir: str | Path | None = None,
    ):
        self.state_dir = resolve_state_dir(state_dir)
        self.store = store if store is not None else JobStore(self.state_dir)
        self.prefs = prefs if prefs is not None else PrefsStore(self.state_dir)
        self._lock = threading.Lock()
        self._processes: dict[str, subprocess.Popen] = {}
        self._events: dict[str, threading.Event] = {}

    def probe(self) -> dict:
        cmd = resolve_codex_command()
        if not cmd:
            return {
                "available": False,
                "version": None,
                "command": None,
                "reason": "Codex CLI not found on PATH. Install @openai/codex or set DUAL_AI_CODEX_PATH.",
            }
        try:
            res = subprocess.run(
                [*cmd, "--version"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                creationflags=CREATE_NO_WINDOW,
            )
            output = (res.stdout or "") + "\n" + (res.stderr or "")
            version = next((ln.strip() for ln in output.splitlines() if re.search(r"\b\d+\.\d+\.\d+\b", ln)), "")
            if res.returncode == 0 and version:
                return {"available": True, "version": version, "command": cmd, "reason": None}
            return {
                "available": False,
                "version": None,
                "command": cmd,
                "reason": f"Codex CLI exited with code {res.returncode}.",
            }
        except (OSError, subprocess.SubprocessError) as exc:
            return {"available": False, "version": None, "command": cmd, "reason": str(exc)}

    def get_status(self) -> dict:
        info = self.probe()
        tasks = [public_job(j) for j in self.store.list_recent(provider="codex", limit=20)]
        running = sum(1 for t in tasks if t.get("status") == "running")
        return {**info, "running_count": running, "recent_tasks": tasks[:10]}

    def _build_exec_cmd(
        self,
        base_cmd: list[str],
        cwd_path: Path,
        mode: str,
        model: str | None,
        effort: str | None,
        worktree: bool,
        images: list[str],
        output_file: Path,
        is_git: bool,
        resume_thread_id: str | None = None,
    ) -> list[str]:
        cmd = [*base_cmd, "exec"]
        if resume_thread_id:
            # `codex exec resume` does not accept `-C` or `-s`; `Popen(..., cwd=cwd_path)` sets working dir
            # and `-c sandbox_mode=...` propagates the requested sandbox policy.
            cmd.extend(["resume", "--json", "-o", str(output_file), "-c", f'sandbox_mode="{mode}"'])
        else:
            cmd.extend(["--json", "-C", str(cwd_path), "-s", mode, "-o", str(output_file)])
        if worktree and not resume_thread_id:
            cmd.append("--worktree")
        if not is_git:
            cmd.append("--skip-git-repo-check")
        if model:
            cmd.extend(["-m", model])
        if effort:
            cmd.extend(["-c", f"model_reasoning_effort={effort}"])
        for img in images:
            cmd.extend(["-i", img])
        if resume_thread_id:
            cmd.append(resume_thread_id)
        cmd.append("-")
        return cmd

    def _spawn_task(
        self,
        *,
        job_id: str,
        cmd: list[str],
        prompt: str,
        cwd_path: Path,
        mode: str,
        model: str | None,
        effort: str | None,
        worktree: bool,
        output_file: Path,
        pre_worktrees: dict[str, str],
        pre_dirty: set[str],
        is_git: bool,
        initial_thread_id: str | None = None,
        parent_job_id: str | None = None,
        existing_worktree_path: str | None = None,
        existing_branch: str | None = None,
    ) -> dict:
        done_event = threading.Event()
        job = self.store.save({
            "job_id": job_id,
            "provider": "codex",
            "status": "running",
            "prompt_preview": prompt.strip()[:240],
            "cwd": str(cwd_path),
            "worktree": worktree,
            "worktree_path": existing_worktree_path,
            "branch": existing_branch,
            "mode": mode,
            "model": model,
            "effort": effort,
            "thread_id": initial_thread_id,
            "parent_job_id": parent_job_id,
            "command_count": 0,
            "changed_files": [],
            "diff_stat": "",
            "diff_patch": "",
            "final_message": "",
            "error": None,
        })

        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd_path),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        with self._lock:
            self._processes[job_id] = proc
            self._events[job_id] = done_event

        if proc.stdin is not None:
            try:
                proc.stdin.write(prompt)
                proc.stdin.close()
            except OSError:
                pass

        stderr_lines: list[str] = []

        def read_stderr():
            if proc.stderr is None:
                return
            for line in proc.stderr:
                stderr_lines.append(line.rstrip("\r\n"))

        def monitor():
            reported_files: list[str] = []
            last_agent_msg = ""
            error_msg = None
            thread_id = initial_thread_id
            cmd_count = 0
            worktree_path = existing_worktree_path
            branch_name = existing_branch

            try:
                if proc.stdout is not None:
                    for raw_line in proc.stdout:
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            event = json.loads(line)
                        except ValueError:
                            continue
                        if not isinstance(event, dict):
                            continue
                        etype = event.get("type")
                        if etype == "thread.started" and event.get("thread_id"):
                            thread_id = str(event["thread_id"])
                        elif etype == "item.completed":
                            item = event.get("item") or {}
                            itype = item.get("type")
                            if itype == "agent_message" and item.get("text"):
                                last_agent_msg = str(item["text"])
                            elif itype == "command_execution":
                                cmd_count += 1
                            elif itype == "file_change":
                                for ch in item.get("changes") or []:
                                    if isinstance(ch, dict) and ch.get("path"):
                                        reported_files.append(str(ch["path"]))
                        elif etype in {"error", "turn.failed"}:
                            msg = event.get("message") or (event.get("error") or {}).get("message")
                            if msg:
                                error_msg = str(msg)
                        if isinstance(event.get("worktree_path"), str):
                            worktree_path = event["worktree_path"]
                        if isinstance(event.get("branch"), str):
                            branch_name = event["branch"]

                proc.wait()
            finally:
                stderr_thread.join(timeout=2)

            file_msg = ""
            try:
                if output_file.is_file():
                    file_msg = output_file.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                pass
            finally:
                output_file.unlink(missing_ok=True)

            final_msg = file_msg or last_agent_msg.strip()
            if worktree and is_git and not worktree_path:
                post_worktrees = _git_worktrees(cwd_path)
                added = [p for p in post_worktrees if p not in pre_worktrees]
                if added:
                    worktree_path = added[0]
                    branch_name = post_worktrees.get(worktree_path) or branch_name

            inspect_dir = Path(worktree_path) if worktree_path and Path(worktree_path).is_dir() else cwd_path
            diff_stat, diff_patch, scoped_files = _collect_git_summary(
                inspect_dir, pre_dirty, reported_files, bool(worktree_path)
            )

            current = self.store.get(job_id) or job
            if current.get("status") == "cancelled":
                final_status = "cancelled"
            elif proc.returncode == 0:
                final_status = "complete"
            else:
                final_status = "failed"
                if not error_msg:
                    tail = [ln for ln in stderr_lines[-6:] if ln.strip() and not ln.startswith("WARNING:")]
                    error_msg = "\n".join(tail) or f"Codex exited with code {proc.returncode}."

            current.update({
                "status": final_status,
                "thread_id": thread_id,
                "worktree_path": worktree_path,
                "branch": branch_name,
                "command_count": cmd_count,
                "changed_files": scoped_files,
                "diff_stat": diff_stat,
                "diff_patch": diff_patch,
                "final_message": final_msg,
                "error": error_msg,
            })
            self.store.save(current)
            with self._lock:
                self._processes.pop(job_id, None)
            done_event.set()

        stderr_thread = threading.Thread(target=read_stderr, daemon=True, name=f"codex-err-{job_id[:8]}")
        stderr_thread.start()
        worker = threading.Thread(target=monitor, daemon=True, name=f"codex-mon-{job_id[:8]}")
        worker.start()
        return public_job(job)

    async def run(
        self,
        prompt: str,
        cwd: str,
        mode: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        worktree: bool = False,
        images: list[str] | None = None,
        wait_seconds: int = 15,
    ) -> dict:
        """Start a scoped Codex CLI run (`read-only` or `workspace-write`) and optionally wait briefly."""
        if not prompt.strip() or wait_seconds < 0:
            raise ValueError("Provide a non-empty prompt and non-negative wait_seconds.")
        cwd_path = Path(cwd).expanduser().resolve()
        if not cwd_path.is_dir():
            raise ValueError(f"Working directory does not exist: {cwd!r}")

        prefs = self.prefs.get()
        eff_mode = (mode or prefs.get("codex_default_mode") or "read-only").strip().lower()
        if eff_mode not in VALID_CODEX_MODES:
            raise ValueError(f"mode must be one of {sorted(VALID_CODEX_MODES)}")
        eff_effort = (effort or prefs.get("codex_effort") or "medium").strip().lower()
        if eff_effort not in VALID_CODEX_EFFORTS:
            raise ValueError(f"effort must be one of {sorted(VALID_CODEX_EFFORTS)}")
        eff_model = model if model is not None else prefs.get("codex_model")

        img_paths = []
        for img in images or []:
            p = Path(img).expanduser().resolve()
            if not p.is_file():
                raise ValueError(f"Image file does not exist: {img!r}")
            img_paths.append(str(p))

        is_git = _is_git_repo(cwd_path)
        if worktree:
            if eff_mode != "workspace-write":
                raise ValueError("worktree=True requires mode='workspace-write'.")
            if not is_git:
                raise ValueError("worktree=True requires a Git repository.")

        probe = self.probe()
        if not probe["available"] or not probe["command"]:
            return {"status": "failed", "error": probe["reason"]}

        pre_worktrees = _git_worktrees(cwd_path) if (worktree and is_git) else {}
        pre_dirty = _git_dirty_paths(cwd_path) if is_git else set()
        job_id = str(uuid.uuid4())
        self.state_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=self.state_dir, prefix=f"codex-{job_id[:8]}-", suffix=".md")
        os.close(fd)
        output_file = Path(tmp_name)

        cmd = self._build_exec_cmd(
            probe["command"], cwd_path, eff_mode, eff_model, eff_effort, worktree, img_paths, output_file, is_git
        )
        self._spawn_task(
            job_id=job_id,
            cmd=cmd,
            prompt=prompt,
            cwd_path=cwd_path,
            mode=eff_mode,
            model=eff_model,
            effort=eff_effort,
            worktree=worktree,
            output_file=output_file,
            pre_worktrees=pre_worktrees,
            pre_dirty=pre_dirty,
            is_git=is_git,
        )
        return await self.task_status(task_id=job_id, wait_seconds=wait_seconds)

    def find_job(self, task_id_or_thread_id: str) -> dict | None:
        target = task_id_or_thread_id.strip()
        if not target:
            return None
        jobs = self.store.all(provider="codex")
        if target in jobs:
            return jobs[target]
        return max(
            (job for job in jobs.values() if job.get("thread_id") == target),
            key=lambda job: job.get("updated_at") or job.get("created_at") or "",
            default=None,
        )

    async def resume(
        self,
        task_id_or_thread_id: str,
        prompt: str,
        mode: str | None = None,
        effort: str | None = None,
        wait_seconds: int = 15,
    ) -> dict:
        """Resume a prior Codex task or thread_id, preserving any created worktree."""
        if not prompt.strip() or wait_seconds < 0:
            raise ValueError("Provide a non-empty prompt and non-negative wait_seconds.")
        parent = self.find_job(task_id_or_thread_id)
        if parent is None:
            raise ValueError(f"No prior Codex task or thread found for {task_id_or_thread_id!r}.")
        thread_id = parent.get("thread_id")
        if not thread_id:
            raise ValueError("The prior Codex task has not emitted a resumable thread_id yet.")

        eff_mode = (mode or parent.get("mode") or self.prefs.get().get("codex_default_mode") or "read-only").strip().lower()
        if eff_mode not in VALID_CODEX_MODES:
            raise ValueError(f"mode must be one of {sorted(VALID_CODEX_MODES)}")

        worktree_path = parent.get("worktree_path")
        worktree_exists = bool(worktree_path and Path(worktree_path).is_dir())
        if worktree_path and not worktree_exists and eff_mode == "workspace-write":
            raise ValueError(f"Recorded worktree no longer exists: {worktree_path!r}. Refusing to write in the original workspace.")
        cwd_str = worktree_path if worktree_exists else parent.get("cwd")
        if not cwd_str or not (cwd_path := Path(cwd_str).expanduser().resolve()).is_dir():
            raise ValueError(f"Working directory does not exist: {cwd_str!r}")

        eff_effort = (effort or parent.get("effort") or "medium").strip().lower()
        if eff_effort not in VALID_CODEX_EFFORTS:
            raise ValueError(f"effort must be one of {sorted(VALID_CODEX_EFFORTS)}")
        eff_model = parent.get("model")

        probe = self.probe()
        if not probe["available"] or not probe["command"]:
            return {"status": "failed", "error": probe["reason"]}

        is_git = _is_git_repo(cwd_path)
        pre_dirty = _git_dirty_paths(cwd_path) if is_git else set()
        job_id = str(uuid.uuid4())
        self.state_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=self.state_dir, prefix=f"codex-{job_id[:8]}-", suffix=".md")
        os.close(fd)
        output_file = Path(tmp_name)

        cmd = self._build_exec_cmd(
            probe["command"],
            cwd_path,
            eff_mode,
            eff_model,
            eff_effort,
            bool(worktree_path),
            [],
            output_file,
            is_git,
            resume_thread_id=thread_id,
        )
        self._spawn_task(
            job_id=job_id,
            cmd=cmd,
            prompt=prompt,
            cwd_path=cwd_path,
            mode=eff_mode,
            model=eff_model,
            effort=eff_effort,
            worktree=bool(worktree_path),
            output_file=output_file,
            pre_worktrees={},
            pre_dirty=pre_dirty,
            is_git=is_git,
            initial_thread_id=thread_id,
            parent_job_id=parent["job_id"],
            existing_worktree_path=worktree_path,
            existing_branch=parent.get("branch"),
        )
        return await self.task_status(task_id=job_id, wait_seconds=wait_seconds)

    async def task_status(self, task_id: str | None = None, wait_seconds: int = 0) -> dict:
        if wait_seconds < 0:
            raise ValueError("wait_seconds cannot be negative.")
        if task_id is None:
            return {"tasks": [public_job(j) for j in self.store.list_recent(provider="codex", limit=30)]}
        job = self.store.get(task_id)
        if job is None or job.get("provider") != "codex":
            raise ValueError(f"No Codex task found for {task_id!r}.")
        if job.get("status") == "running" and wait_seconds > 0:
            event = self._events.get(task_id)
            if event is not None:
                await asyncio.to_thread(event.wait, min(wait_seconds, 30))
                job = self.store.get(task_id) or job
        return public_job(job)

    def cancel(self, task_id: str) -> dict:
        job = self.store.get(task_id)
        if job is None or job.get("provider") != "codex":
            raise ValueError(f"No Codex task found for {task_id!r}.")
        if job.get("status") == "running":
            job["status"] = "cancelled"
            job["error"] = "Cancelled by user."
            self.store.save(job)
            with self._lock:
                proc = self._processes.get(task_id)
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except (OSError, subprocess.SubprocessError):
                    try:
                        proc.kill()
                    except OSError:
                        pass
        return public_job(self.store.get(task_id) or job)

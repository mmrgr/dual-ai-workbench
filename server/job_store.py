"""Atomic local persistence for multi-provider activity, research/Codex jobs, and user governance preferences."""

import json
import os
import tempfile
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path


ACTIVE_STATUSES = frozenset({"running", "planning", "awaiting_confirmation", "awaiting_clarification"})
MAX_STORED_JOBS = 80
MAX_CUSTOM_PRESETS = 20

DEFAULT_PREFS = {
    "gemini_model": None,
    "gemini_thinking_level": None,
    "chatgpt_model": None,
    "chatgpt_thinking": None,
    "codex_model": None,
    "codex_effort": "medium",
    "codex_default_mode": "read-only",
    "browser": "edge",
    "window_mode": "minimized",
    "execution_control": "guided",
    "tool_surface": "full",
    "enabled_providers": {"gemini": True, "chatgpt": True, "codex": True},
    "codex_max_mode": "workspace-write",
    "custom_presets": [],
}
VALID_GEMINI_THINKING = {"low", "medium", "high"}
VALID_CODEX_EFFORTS = {"low", "medium", "high", "xhigh", "max", "ultra"}
VALID_CODEX_MODES = {"read-only", "workspace-write"}
VALID_CODEX_MAX_MODES = {"read-only", "worktree-only", "workspace-write"}
VALID_BROWSERS = {"edge", "chrome"}
VALID_WINDOW_MODES = {"minimized", "headless", "normal"}
VALID_EXECUTION_CONTROLS = {"guided", "auto"}
VALID_TOOL_SURFACES = {"full", "compact"}


def resolve_state_dir(explicit: str | Path | None = None) -> Path:
    """Resolve persistent plugin data directory without literal placeholder tokens."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    raw = (os.getenv("DUAL_AI_STATE_DIR") or "").strip()
    if raw and "${" not in raw:
        return Path(raw).expanduser().resolve()
    profile = os.getenv("DUAL_AI_PROFILE_DIR")
    if profile:
        return (Path(profile).expanduser().resolve().parent / "dual-ai-workbench-data")
    return Path.home() / ".gemini" / "dual-ai-workbench-data"


def _atomic_write_json(path: Path, payload: dict) -> None:
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False
    )
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _prune_jobs(jobs: dict, max_jobs: int = MAX_STORED_JOBS) -> dict:
    if len(jobs) <= max_jobs:
        return jobs
    active = {k: v for k, v in jobs.items() if v.get("status") in ACTIVE_STATUSES}
    inactive = sorted(
        ((k, v) for k, v in jobs.items() if k not in active),
        key=lambda item: item[1].get("updated_at") or item[1].get("created_at") or "",
        reverse=True,
    )
    keep = max(0, max_jobs - len(active))
    pruned = dict(active)
    for k, v in inactive[:keep]:
        pruned[k] = v
    return pruned


class JobStore:
    """Thread-safe atomic JSON store for all workbench activities, research jobs, and Codex tasks."""

    _lock = threading.Lock()

    def __init__(self, state_dir: str | Path | None = None):
        self.state_dir = resolve_state_dir(state_dir)
        self.path = self.state_dir / "jobs.json"

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object in jobs.json.")
        return data

    def all(self, provider: str | None = None) -> dict:
        with self._lock:
            jobs = self._read()
        if provider is None:
            return jobs
        return {k: v for k, v in jobs.items() if v.get("provider") == provider}

    def list_recent(self, provider: str | None = None, limit: int = 50) -> list[dict]:
        items = list(self.all(provider=provider).values())
        items.sort(key=lambda j: j.get("updated_at") or j.get("created_at") or "", reverse=True)
        return items[:limit] if limit >= 0 else items

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            return self._read().get(job_id)

    def save(self, job: dict) -> dict:
        with self._lock:
            jobs = self._read()
            key = job["job_id"]
            now = datetime.now(timezone.utc).isoformat()
            stored = dict(job)
            stored.setdefault("created_at", jobs.get(key, {}).get("created_at", now))
            stored["updated_at"] = now
            jobs[key] = stored
            jobs = _prune_jobs(jobs)
            _atomic_write_json(self.path, jobs)
            return stored

    def record_activity(
        self,
        provider: str,
        title: str,
        *,
        status: str = "complete",
        job_id: str | None = None,
        **fields,
    ) -> dict:
        entry = {
            "job_id": job_id or f"{provider}_{uuid.uuid4().hex[:10]}",
            "provider": provider,
            "status": status,
            "topic": (title or "")[:160],
            **fields,
        }
        return self.save(entry)


    def clear_history(self, keep_active: bool = True, older_than_days: int | None = None) -> dict:
        if older_than_days is not None and (type(older_than_days) is not int or not 0 <= older_than_days <= 365_000):
            raise ValueError("older_than_days must be an integer between 0 and 365000.")
        cutoff = (datetime.now(timezone.utc) - timedelta(days=older_than_days)).isoformat() if older_than_days is not None else None
        with self._lock:
            jobs = self._read()
            kept = {
                key: job for key, job in jobs.items()
                if (keep_active and job.get("status") in ACTIVE_STATUSES)
                or (cutoff is not None and (job.get("updated_at") or job.get("created_at") or "") >= cutoff)
            }
            if len(kept) != len(jobs):
                _atomic_write_json(self.path, kept)
        return {"status": "complete", "removed": len(jobs) - len(kept), "remaining": len(kept)}

    def export_tasks(self, format: str = "markdown", task_id: str | None = None) -> dict:
        if format not in {"markdown", "json"}:
            raise ValueError("format must be 'markdown' or 'json'.")
        if task_id is None:
            jobs = self.list_recent(limit=-1)
        else:
            job = self.get(task_id)
            if job is None:
                raise ValueError(f"Task not found: {task_id}")
            jobs = [job]
        jobs = [{k: v for k, v in job.items() if not k.startswith("_")} for job in jobs]
        if format == "json":
            content = json.dumps(jobs, ensure_ascii=False, indent=2)
        else:
            sections = ["# Dual AI Workbench — Task History"]
            for job in jobs:
                title = job.get("topic") or job.get("prompt_preview") or job["job_id"]
                sections.append(f"## {title}")
                fields = (
                    ("Task", "job_id"), ("Provider", "provider"), ("Status", "status"), ("Updated", "updated_at"),
                    ("Workspace", "cwd"), ("Worktree", "worktree_path"), ("Chat", "chat_url"),
                    ("Saved file", "saved_path"), ("Upload target", "target"), ("Git diff included", "git_diff_included"),
                    ("Redactions", "redactions_applied"), ("Error", "error"),
                )
                sections.append("\n".join(f"- {label}: {job[key]}" for label, key in fields if job.get(key) is not None))
                for key in ("report_markdown", "final_message", "plan_text", "clarification_questions", "diff_stat", "diff_patch"):
                    if job.get(key):
                        sections.append(job[key])
                for label, key in (("Sources", "sources"), ("Changed files", "changed_files"), ("Uploaded files", "files")):
                    if job.get(key):
                        sections.append(f"**{label}**\n\n" + "\n".join(f"- {item}" for item in job[key]))
            content = "\n\n".join(sections) + "\n"
        extension = "md" if format == "markdown" else "json"
        path = self.state_dir / "exports" / f"tasks-{uuid.uuid4().hex[:12]}.{extension}"
        _atomic_write_text(path, content)
        return {"status": "complete", "format": format, "count": len(jobs), "path": str(path), "content": content}


class ApprovalStore:
    """Persist one-shot decisions; check and consume in the same locked transaction."""

    _lock = threading.Lock()

    def __init__(self, state_dir: str | Path | None = None):
        self.path = resolve_state_dir(state_dir) / "approvals.json"

    def _read(self) -> dict:
        try:
            records = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(records, dict):
            raise ValueError("Expected a JSON object in approvals.json.")
        return records

    @staticmethod
    def _public(record: dict) -> dict:
        return {k: v for k, v in record.items() if k != "binding"}

    def pending(self) -> list[dict]:
        with self._lock:
            return [self._public(r) for r in self._read().values() if r["status"] == "awaiting_approval"]

    def require(self, action: str, summary: str, binding: str, approval_id: str | None = None) -> dict | None:
        with self._lock:
            records = self._read()
            requested = records.get(approval_id)

            def matches(record):
                return (record["action"], record["summary"], record["binding"]) == (action, summary, binding)

            if requested and matches(requested):
                if requested["status"] == "approved":
                    requested["status"] = "consumed"
                    _atomic_write_json(self.path, records)
                    return None
                if requested["status"] == "rejected":
                    return {**self._public(requested), "error": "This approval was rejected."}
            for record in records.values():
                if record["status"] == "awaiting_approval" and matches(record):
                    return self._public(record)

            key = uuid.uuid4().hex
            record = {
                "approval_id": key,
                "action": action,
                "summary": summary,
                "binding": binding,
                "status": "awaiting_approval",
                "message": "Open or refresh the side pane to approve or reject this action. If approved, retry with this approval_id.",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            records[key] = record
            _atomic_write_json(self.path, records)
            return self._public(record)

    def resolve(self, approval_id: str, decision: str) -> dict:
        if decision not in {"approve", "reject"}:
            raise ValueError("decision must be 'approve' or 'reject'.")
        with self._lock:
            records = self._read()
            record = records.get(approval_id)
            if record is None or record["status"] != "awaiting_approval":
                raise ValueError("Approval not found or already resolved.")
            record["status"] = "approved" if decision == "approve" else "rejected"
            record["message"] = (
                "Retry the original action with this approval_id."
                if decision == "approve" else "The action was not authorized."
            )
            _atomic_write_json(self.path, records)
            return self._public(record)


def _sanitize_presets(raw_presets: object) -> list[dict]:
    if not isinstance(raw_presets, list):
        raise ValueError("custom_presets must be a list.")
    cleaned = []
    for item in raw_presets[:MAX_CUSTOM_PRESETS]:
        if not isinstance(item, dict):
            raise ValueError("Each custom preset must be an object.")
        label = str(item.get("label") or "").strip()
        prompt = str(item.get("prompt") or "").strip()
        if not label or not prompt:
            raise ValueError("Each custom preset requires non-empty label and prompt.")
        raw_providers = item.get("providers")
        if isinstance(raw_providers, list):
            providers = [p for p in raw_providers if p in {"gemini", "chatgpt", "codex"}]
        else:
            providers = ["gemini", "chatgpt"]
        preset_id = str(item.get("id") or f"custom-{uuid.uuid4().hex[:8]}").strip()
        web_search = item.get("web_search")
        if web_search is not None:
            web_search = bool(web_search)
        cleaned.append({
            "id": preset_id,
            "label": label[:60],
            "desc": str(item.get("desc") or "")[:140].strip(),
            "prompt": prompt,
            "providers": providers or ["gemini", "chatgpt"],
            "web_search": web_search,
            "gemini_gem": str(item.get("gemini_gem") or "").strip() or None,
            "chatgpt_custom": str(item.get("chatgpt_custom") or "").strip() or None,
        })
    return cleaned


class PrefsStore:
    """Thread-safe atomic JSON store for user workflow, browser stealth, and governance defaults."""

    _lock = threading.Lock()

    def __init__(self, state_dir: str | Path | None = None):
        self.state_dir = resolve_state_dir(state_dir)
        self.path = self.state_dir / "prefs.json"

    def _read(self) -> dict:
        prefs = {
            **DEFAULT_PREFS,
            "enabled_providers": dict(DEFAULT_PREFS["enabled_providers"]),
            "custom_presets": [],
        }
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return prefs
        if isinstance(raw, dict):
            for key in DEFAULT_PREFS:
                if key in raw:
                    if key == "enabled_providers" and isinstance(raw[key], dict):
                        prefs[key] = {
                            p: bool(raw[key].get(p, True))
                            for p in ("gemini", "chatgpt", "codex")
                        }
                    elif key == "custom_presets" and isinstance(raw[key], list):
                        prefs[key] = list(raw[key])
                    else:
                        prefs[key] = raw[key]
        return prefs

    def get(self) -> dict:
        with self._lock:
            return self._read()

    def save(self, updates: dict) -> dict:
        if not isinstance(updates, dict):
            raise ValueError("Preferences payload must be an object.")
        with self._lock:
            current = self._read()
            for key in ("gemini_model", "chatgpt_model", "codex_model"):
                if key in updates:
                    val = updates[key]
                    current[key] = str(val).strip() if isinstance(val, str) and val.strip() else None

            if "gemini_thinking_level" in updates:
                raw_lvl = updates["gemini_thinking_level"]
                if raw_lvl is None or (isinstance(raw_lvl, str) and not raw_lvl.strip()):
                    current["gemini_thinking_level"] = None
                else:
                    lvl = str(raw_lvl).strip().lower()
                    if lvl not in VALID_GEMINI_THINKING:
                        raise ValueError(f"Invalid gemini_thinking_level: {lvl!r}")
                    current["gemini_thinking_level"] = lvl

            if "chatgpt_thinking" in updates:
                raw_th = updates["chatgpt_thinking"]
                if raw_th is None or (isinstance(raw_th, str) and raw_th.strip().lower() in {"", "auto", "none"}):
                    current["chatgpt_thinking"] = None
                elif isinstance(raw_th, bool):
                    current["chatgpt_thinking"] = raw_th
                elif isinstance(raw_th, str) and raw_th.strip().lower() in {"true", "on", "1"}:
                    current["chatgpt_thinking"] = True
                elif isinstance(raw_th, str) and raw_th.strip().lower() in {"false", "off", "0"}:
                    current["chatgpt_thinking"] = False
                else:
                    raise ValueError(f"Invalid chatgpt_thinking: {raw_th!r}")

            choice_validators = (
                ("codex_effort", VALID_CODEX_EFFORTS),
                ("codex_default_mode", VALID_CODEX_MODES),
                ("codex_max_mode", VALID_CODEX_MAX_MODES),
                ("browser", VALID_BROWSERS),
                ("window_mode", VALID_WINDOW_MODES),
                ("execution_control", VALID_EXECUTION_CONTROLS),
                ("tool_surface", VALID_TOOL_SURFACES),
            )
            for field, allowed in choice_validators:
                if field in updates and updates[field] is not None:
                    val = str(updates[field]).strip().lower()
                    if val not in allowed:
                        raise ValueError(f"Invalid {field}: {val!r}")
                    current[field] = val

            if "enabled_providers" in updates and updates["enabled_providers"] is not None:
                ep = updates["enabled_providers"]
                if not isinstance(ep, dict):
                    raise ValueError("enabled_providers must be an object.")
                merged_ep = dict(current["enabled_providers"])
                for p in ("gemini", "chatgpt", "codex"):
                    if p in ep:
                        merged_ep[p] = bool(ep[p])
                current["enabled_providers"] = merged_ep

            if "custom_presets" in updates and updates["custom_presets"] is not None:
                current["custom_presets"] = _sanitize_presets(updates["custom_presets"])

            _atomic_write_json(self.path, current)
            return current

    def export_presets(self) -> str:
        return json.dumps(self.get()["custom_presets"], ensure_ascii=False, indent=2)

    def import_presets(self, content: str) -> dict:
        """Validate an exported JSON array before replacing the custom presets."""
        try:
            presets = json.loads(content)
        except (ValueError, RecursionError) as exc:
            raise ValueError("Preset file must contain valid JSON.") from exc
        if not isinstance(presets, list) or len(presets) > MAX_CUSTOM_PRESETS:
            raise ValueError(f"Preset JSON must be an array of up to {MAX_CUSTOM_PRESETS} presets.")
        limits = {"id": 100, "label": 60, "desc": 140, "prompt": 20_000, "gemini_gem": 200, "chatgpt_custom": 200}
        seen = {"dual-search", "plan-critique", "roundtable", "codex-exec"}
        for item in presets:
            if not isinstance(item, dict) or item.keys() - (limits.keys() | {"providers", "web_search"}):
                raise ValueError("Each preset must be an object with supported fields only.")
            for key, limit in limits.items():
                value = item.get(key)
                if value is None and key in {"id", "desc", "gemini_gem", "chatgpt_custom"}:
                    continue
                if not isinstance(value, str) or len(value) > limit or (key in {"id", "label", "prompt"} and not value.strip()):
                    raise ValueError(f"Invalid preset field: {key}.")
            if item.get("id") is not None:
                key = item["id"].strip()
                if key in seen:
                    raise ValueError(f"Duplicate or reserved preset id: {key!r}.")
                seen.add(key)
            if item.get("web_search") is not None and type(item["web_search"]) is not bool:
                raise ValueError("Preset web_search must be a boolean or null.")
            if "providers" in item:
                providers = item["providers"]
                if (not isinstance(providers, list) or not providers
                        or any(p not in ("gemini", "chatgpt", "codex") for p in providers)
                        or len(set(providers)) != len(providers)):
                    raise ValueError("Preset providers must list distinct Gemini, ChatGPT, or Codex keys.")
        return self.save({"custom_presets": presets})

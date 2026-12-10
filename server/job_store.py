"""Atomic local persistence for multi-provider activity, research/Codex jobs, and user governance preferences."""

import json
import os
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path


ACTIVE_STATUSES = frozenset({"running", "planning", "awaiting_confirmation", "awaiting_clarification"})
MAX_STORED_JOBS = 80
MAX_CUSTOM_PRESETS = 20

DEFAULT_PREFS = {
    "gemini_model": None,
    "chatgpt_model": None,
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
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False
    )
    temp = Path(stream.name)
    try:
        with stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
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

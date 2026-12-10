"""Workspace file/diff bundler with local credential scanning and optional redaction."""

import os
import re
import subprocess
import uuid
from bisect import bisect_right
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from pathlib import Path

from .job_store import resolve_state_dir


IGNORED_DIR_NAMES = frozenset({
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
    ".pytest_cache",
})
SENSITIVE_FILENAME_PATTERNS = (
    re.compile(r"^\.env(?:\..+)?$", re.I),
    re.compile(r".*\.(?:pem|key|p12|pfx|jks)$", re.I),
    re.compile(r"^(?:id_rsa|id_ed25519|id_dsa)(?:\.pub)?$", re.I),
    re.compile(r"^.*credentials.*\.json$", re.I),
)
SECRET_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S)),
    ("openai_key", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{20,}\b")),
    ("kv_secret", re.compile(r"(?im)\b(?:api_?key|secret_?key|access_?token|auth_?token|password)\s*[:=]\s*['\"]?[A-Za-z0-9_./+=-]{12,}['\"]?")),
)


def _mask_match(text: str) -> str:
    if len(text) <= 8:
        return "***"
    return f"{text[:4]}...{text[-4:]}"


def _is_sensitive_filename(path: Path) -> bool:
    return any(pat.match(path.name) for pat in SENSITIVE_FILENAME_PATTERNS)


def scan_text_for_secrets(text: str, label: str) -> list[dict]:
    newlines = [match.start() for match in re.finditer("\n", text)]
    findings = []
    for kind, pattern in SECRET_PATTERNS:
        for match in pattern.finditer(text):
            findings.append({
                "file": label,
                "line": bisect_right(newlines, match.start()) + 1,
                "kind": kind,
                "preview": _mask_match(match.group(0)),
            })
    return sorted(findings, key=lambda item: item["line"])


def redact_text(text: str) -> tuple[str, int]:
    count = 0
    out = text
    for kind, pat in SECRET_PATTERNS:
        out, n = pat.subn(f"[REDACTED:{kind}]", out)
        count += n
    return out, count


def _ignore_rules(base: Path | None) -> list[tuple[bool, bool, list[str]]]:
    path = base / ".gitignore" if base else None
    if path is None or path.is_symlink() or not path.is_file() or path.stat().st_size > 64_000:
        return []
    rules = []
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = line.rstrip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        pattern = line[1:] if negated or line.startswith(("\\#", "\\!")) else line
        anchored = pattern.startswith("/") or "/" in pattern.strip("/")
        parts = pattern.strip("/").split("/")
        if parts[0]:
            rules.append((negated, pattern.endswith("/"), parts if anchored else ["**", *parts]))
    return rules


def _glob_matches(parts, pattern) -> bool:
    if not pattern:
        return not parts
    if pattern[0] == "**":
        if len(pattern) == 1:
            return bool(parts)
        return any(_glob_matches(parts[i:], pattern[1:]) for i in range(len(parts) + 1))
    return bool(parts) and fnmatchcase(parts[0], pattern[0]) and _glob_matches(parts[1:], pattern[1:])


def _skip_reason(path: Path, base: Path | None, rules, *, is_dir: bool = False) -> str | None:
    try:
        resolved = Path(os.path.realpath(path))
        if base and (not resolved.is_relative_to(base) or not path.is_relative_to(base)):
            return "outside workspace (path traversal or link)"
        for part in (path, *path.parents):
            if part == base:
                break
            if part.is_symlink() or getattr(part, "is_junction", lambda: False)():
                return "symlink or junction skipped"
        parts = Path(os.path.abspath(path)).relative_to(base).parts if base else path.parts
    except (OSError, ValueError):
        return "could not verify path containment"
    if any(part in IGNORED_DIR_NAMES for part in parts):
        return "excluded directory"
    if base:
        for i in range(1, len(parts) + 1):
            ignored = False
            for negated, dir_only, pattern in rules:
                if (not dir_only or i < len(parts) or is_dir) and _glob_matches(parts[:i], pattern):
                    ignored = not negated
            if ignored:
                return "ignored by .gitignore"
    return None


def _collect_files(base: Path | None, raw_paths: list[str] | None, max_files: int, rules) -> tuple[list[Path], list[str]]:
    collected: list[Path] = []
    skipped: list[str] = []
    seen: set[Path] = set()

    def permitted(path: Path, is_dir: bool = False) -> bool:
        reason = _skip_reason(path, base, rules, is_dir=is_dir)
        if reason:
            skipped.append(f"{path} ({reason})")
        return reason is None

    def add_file(path: Path) -> None:
        resolved = Path(os.path.realpath(path))
        if resolved in seen:
            return
        seen.add(resolved)
        if len(collected) >= max_files:
            skipped.append(f"{path} (max_files limit reached)")
        else:
            collected.append(path)

    for raw in raw_paths or []:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = (base or Path.cwd()) / path
        if not permitted(path, path.is_dir()):
            continue
        if path.is_file():
            add_file(path)
        elif path.is_dir():
            for root, dirs, files in os.walk(path):
                folder = Path(root)
                dirs[:] = sorted(d for d in dirs if permitted(folder / d, True))
                for name in sorted(files):
                    child = folder / name
                    if permitted(child) and child.is_file():
                        add_file(child)
        else:
            skipped.append(f"{raw} (not found or not a regular file)")
    return collected, skipped


def _git_diff(cwd: Path, staged: bool, args: list[str]) -> str:
    cmd = ["git", "-C", str(cwd), "diff", "--relative", "--no-renames", "--no-ext-diff", "--no-textconv"]
    if staged:
        cmd.append("--cached")
    try:
        proc = subprocess.run(
            [*cmd, *args], capture_output=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def _read_git_diff(cwd: Path, staged: bool, permitted) -> str:
    names = _git_diff(cwd, staged, ["--name-only", "-z", "--", "."]).split("\0")
    # Batch literal pathspecs to stay below the Windows command-line limit.
    chunks, current, size = [], [], 0
    for path in names:
        if not path or not permitted(path):
            continue
        spec = f":(literal){path}"
        if current and size + len(spec) > 8_000:
            chunks.append(current)
            current, size = [], 0
        current.append(spec)
        size += len(spec) + 3
    if current:
        chunks.append(current)
    return "".join(_git_diff(cwd, staged, ["--", *batch]) for batch in chunks).strip()


def prepare_bundle(
    *,
    cwd: str | None = None,
    paths: list[str] | None = None,
    include_git_diff: bool = False,
    staged: bool = False,
    max_bytes: int = 180_000,
    max_files: int = 30,
    redact: bool = False,
    allow_flagged_secrets: bool = False,
    state_dir: str | Path | None = None,
) -> dict:
    """Bundle workspace files and/or git diff into Markdown after scanning for secrets."""
    if max_bytes <= 0 or max_files <= 0:
        raise ValueError("max_bytes and max_files must be positive.")
    base = Path(cwd).expanduser().resolve() if cwd else None
    if base is not None and not base.is_dir():
        raise ValueError(f"cwd is not an existing directory: {cwd!r}")
    if not paths and not include_git_diff:
        raise ValueError("Specify paths or enable include_git_diff=True.")
    if include_git_diff and base is None:
        raise ValueError("Specify cwd to include git diff.")

    rules = _ignore_rules(base)
    files, skipped = _collect_files(base, paths, max_files, rules)
    sections: list[str] = []
    files_preview: list[dict] = []
    secrets_found: list[dict] = []
    redacted_details: list[dict] = []
    redactions_applied = 0
    git_diff_included = False
    header = "# Workspace Context Bundle\n\n"
    if max_bytes < len(header) + 64:
        header = ""
    used_bytes = len(header)

    def sensitive(path: Path, label: str) -> bool:
        if not _is_sensitive_filename(path) or allow_flagged_secrets and not redact:
            return False
        if not redact:
            secrets_found.append({"file": label, "line": 0, "kind": "sensitive_filename", "preview": path.name})
        skipped.append(f"{label} (sensitive filename flagged)")
        return True

    def diff_allowed(label: str) -> bool:
        path = base / label
        reason = _skip_reason(path, base, rules)
        if reason:
            skipped.append(f"{label} (git diff: {reason})")
            return False
        return not sensitive(path, label)

    diff_text = _read_git_diff(base, staged, diff_allowed) if include_git_diff else ""
    if diff_text:
        diff_label = "git_diff_staged" if staged else "git_diff"
        findings = scan_text_for_secrets(diff_text, diff_label)
        content, n = redact_text(diff_text) if redact else (diff_text, 0)
        prefix = f"## Git Diff ({'staged' if staged else 'working tree'})\n\n~~~diff\n"
        suffix = "\n~~~\n"
        budget = max_bytes - used_bytes
        data = content.encode("utf-8")
        if len(prefix) + len(data) + len(suffix) > budget:
            prefix = "## Git Diff (truncated)\n\n~~~diff\n"
            room = max(0, budget - len(prefix) - len(suffix))
            content = data[:room].decode("utf-8", errors="ignore")
            skipped.append("git diff truncated to fit max_bytes")
        if not redact:
            secrets_found.extend(findings)
        if content:
            block = prefix + content + suffix
            sections.append(block)
            used_bytes += len(block.encode("utf-8"))
            git_diff_included = True
            if redact:
                redactions_applied += n
                redacted_details.extend(findings)

    for path in files:
        label = str(Path(os.path.abspath(path)).relative_to(base)) if base else str(path)
        reason = _skip_reason(path, base, rules)
        if reason:
            skipped.append(f"{label} ({reason})")
            continue
        if sensitive(path, label):
            continue
        try:
            if path.stat().st_size > max_bytes - used_bytes:
                skipped.append(f"{label} (exceeded max_bytes budget before reading)")
                continue
            raw = path.read_bytes()
        except OSError as exc:
            skipped.append(f"{label} ({exc})")
            continue
        if b"\x00" in raw[:4096]:
            skipped.append(f"{label} (binary file skipped)")
            continue
        text = raw.decode("utf-8", errors="replace")
        findings = scan_text_for_secrets(text, label)
        if not redact:
            secrets_found.extend(findings)
        text, n = redact_text(text) if redact else (text, 0)
        lang = path.suffix.lstrip(".") or "text"
        block = f"## File: {label}\n\n~~~{lang}\n{text}\n~~~\n"
        block_bytes = len(block.encode("utf-8"))
        if used_bytes + block_bytes > max_bytes:
            skipped.append(f"{label} (exceeded max_bytes budget)")
            continue
        sections.append(block)
        files_preview.append({"file": label, "size_bytes": len(raw)})
        used_bytes += block_bytes
        if redact:
            redactions_applied += n
            redacted_details.extend(findings)

    result = {
        "files_included": [item["file"] for item in files_preview],
        "files_preview": files_preview,
        "skipped_files": skipped,
        "git_diff_included": git_diff_included,
        "secrets_found": secrets_found[:50],
        "redactions_applied": redactions_applied,
        "redacted_details": redacted_details[:50],
    }
    if secrets_found and not redact and not allow_flagged_secrets:
        return {**result, "status": "blocked_by_secrets", "blocked": True,
                "message": "Potential credentials or sensitive files were detected. Review findings, exclude them, or pass redact=True before uploading."}
    if not sections:
        return {**result, "status": "failed", "blocked": False,
                "error": "No readable text files or git diff content matched within limits."}

    bundle_dir = resolve_state_dir(state_dir) / "bundles"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    bundle_path = bundle_dir / f"bundle_{stamp}_{uuid.uuid4().hex[:6]}.md"
    bundle_path.write_text(header + "".join(sections), encoding="utf-8", newline="\n")
    return {**result, "status": "ready", "blocked": False, "bundle_path": str(bundle_path), "total_bytes": used_bytes}

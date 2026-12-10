"""Workspace file/diff bundler with local credential scanning and optional redaction."""

import re
import subprocess
import uuid
from datetime import datetime, timezone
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
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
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
    findings = []
    for idx, line in enumerate(text.splitlines(), start=1):
        for kind, pat in SECRET_PATTERNS:
            for match in pat.finditer(line):
                findings.append({
                    "file": label,
                    "line": idx,
                    "kind": kind,
                    "preview": _mask_match(match.group(0)),
                })
    return findings


def redact_text(text: str) -> tuple[str, int]:
    count = 0
    out = text
    for kind, pat in SECRET_PATTERNS:
        out, n = pat.subn(f"[REDACTED:{kind}]", out)
        count += n
    return out, count


def _collect_files(cwd: Path | None, raw_paths: list[str] | None, max_files: int) -> tuple[list[Path], list[str]]:
    collected: list[Path] = []
    skipped: list[str] = []
    seen: set[Path] = set()

    def add_file(fp: Path):
        resolved = fp.resolve()
        if resolved in seen:
            return
        if len(collected) >= max_files:
            skipped.append(f"{resolved} (max_files limit reached)")
            return
        seen.add(resolved)
        collected.append(resolved)

    for raw in raw_paths or []:
        p = Path(raw).expanduser()
        if not p.is_absolute() and cwd is not None:
            p = cwd / p
        p = p.resolve()
        if p.is_file():
            add_file(p)
        elif p.is_dir():
            for child in sorted(p.rglob("*")):
                if any(part in IGNORED_DIR_NAMES for part in child.parts):
                    continue
                if child.is_file():
                    add_file(child)
        else:
            skipped.append(f"{raw} (not found)")
    return collected, skipped


def _read_git_diff(cwd: Path, staged: bool = False) -> str:
    cmd = ["git", "-C", str(cwd), "diff"]
    if staged:
        cmd.append("--cached")
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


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

    files, skipped = _collect_files(base, paths, max_files=max_files)
    diff_text = _read_git_diff(base, staged=staged) if (include_git_diff and base is not None) else ""

    sections: list[str] = []
    included_labels: list[str] = []
    secrets_found: list[dict] = []
    redactions_applied = 0
    used_bytes = 0

    if diff_text:
        diff_label = "git_diff_staged" if staged else "git_diff"
        secrets_found.extend(scan_text_for_secrets(diff_text, diff_label))
        content = diff_text
        if redact:
            content, n = redact_text(content)
            redactions_applied += n
        block = f"## Git Diff ({'staged' if staged else 'working tree'})\n\n```diff\n{content}\n```\n"
        if len(block.encode("utf-8")) <= max_bytes:
            sections.append(block)
            used_bytes += len(block.encode("utf-8"))
        else:
            truncated = content[: max(2000, max_bytes // 2)]
            block = f"## Git Diff (truncated)\n\n```diff\n{truncated}\n```\n"
            sections.append(block)
            used_bytes += len(block.encode("utf-8"))
            skipped.append("git diff truncated to fit max_bytes")

    for file_path in files:
        try:
            rel = str(file_path.relative_to(base)) if base and file_path.is_relative_to(base) else str(file_path)
        except ValueError:
            rel = str(file_path)

        if _is_sensitive_filename(file_path) and not redact and not allow_flagged_secrets:
            secrets_found.append({"file": rel, "line": 0, "kind": "sensitive_filename", "preview": file_path.name})
            skipped.append(f"{rel} (sensitive filename flagged)")
            continue

        try:
            raw_bytes = file_path.read_bytes()
        except OSError as exc:
            skipped.append(f"{rel} ({exc})")
            continue
        if b"\x00" in raw_bytes[:4096]:
            skipped.append(f"{rel} (binary file skipped)")
            continue
        text = raw_bytes.decode("utf-8", errors="replace")
        file_secrets = scan_text_for_secrets(text, rel)
        secrets_found.extend(file_secrets)

        if redact:
            text, n = redact_text(text)
            redactions_applied += n

        lang = file_path.suffix.lstrip(".") or "text"
        block = f"## File: `{rel}`\n\n```{lang}\n{text}\n```\n"
        block_bytes = len(block.encode("utf-8"))
        if used_bytes + block_bytes > max_bytes:
            skipped.append(f"{rel} (exceeded max_bytes budget)")
            continue
        sections.append(block)
        included_labels.append(rel)
        used_bytes += block_bytes

    if secrets_found and not redact and not allow_flagged_secrets:
        return {
            "status": "blocked_by_secrets",
            "blocked": True,
            "files_included": included_labels,
            "skipped_files": skipped,
            "git_diff_included": bool(diff_text),
            "secrets_found": secrets_found[:50],
            "message": "Potential credentials or sensitive files were detected. Review findings, exclude them, or pass redact=True before uploading.",
        }

    if not sections:
        raise ValueError("No readable text files or git diff content matched within limits.")

    resolved_state = resolve_state_dir(state_dir)
    bundle_dir = resolved_state / "bundles"
    bundle_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    bundle_path = bundle_dir / f"bundle_{stamp}_{uuid.uuid4().hex[:6]}.md"
    header = (
        f"# Workspace Context Bundle\n\n"
        f"- Files included: {len(included_labels)}\n"
        f"- Git diff included: {'yes' if diff_text else 'no'}\n"
        f"- Redactions applied: {redactions_applied}\n\n"
    )
    bundle_text = header + "\n".join(sections)
    bundle_path.write_text(bundle_text, encoding="utf-8")
    return {
        "status": "ready",
        "blocked": False,
        "bundle_path": str(bundle_path),
        "files_included": included_labels,
        "skipped_files": skipped,
        "git_diff_included": bool(diff_text),
        "total_bytes": len(bundle_text.encode("utf-8")),
        "secrets_found": secrets_found[:50] if not redact else [],
        "redactions_applied": redactions_applied,
    }

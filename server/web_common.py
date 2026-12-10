"""Shared Playwright helpers, external selector loading, error classification, and driver decorators."""

import asyncio
import json
import os
import re
import time
from functools import wraps
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError

from .html_to_markdown import html_to_markdown


POLL_INTERVAL = 0.4
UI_TIMEOUT = 3500
DEFAULT_SELECTORS_PATH = Path(__file__).resolve().parent / "selectors.json"
_SELECTOR_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}


class UIError(Exception):
    """Recoverable web driver UI or argument error."""


class LoginRequired(UIError):
    """Raised when the user must sign in or pass a human check manually."""

    def __init__(self, provider: str, url: str, message: str | None = None, is_challenge: bool = False):
        hint = message or f"Sign in manually using {provider}_open_login or launch_edge_login.ps1."
        super().__init__(hint)
        self.provider = provider
        self.url = url
        self.is_challenge = is_challenge


def load_selectors(provider: str, defaults: dict[str, str], path: str | Path | None = None) -> dict[str, str]:
    """Load provider CSS selectors from selectors.json (hot-reloaded by mtime) with code defaults."""
    override = path or os.getenv("DUAL_AI_SELECTORS_PATH")
    target = Path(override).expanduser().resolve() if override else DEFAULT_SELECTORS_PATH
    merged = dict(defaults)
    try:
        stat = target.stat()
    except OSError:
        return merged

    cache_key = (str(target), provider)
    cached = _SELECTOR_CACHE.get(cache_key)
    if cached and cached[0] == stat.st_mtime:
        return dict(cached[1])

    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        section = raw.get(provider) if isinstance(raw, dict) else None
        if isinstance(section, dict):
            for key, val in section.items():
                if isinstance(val, str) and val.strip():
                    merged[key] = val.strip()
        _SELECTOR_CACHE[cache_key] = (stat.st_mtime, merged)
    except (OSError, ValueError):
        return merged
    return dict(merged)


def classify_error(message: str, *, is_login: bool = False, is_challenge: bool = False, url: str | None = None) -> str:
    """Classify a web driver error into a predictable action-oriented category."""
    low = (message or "").lower()
    host = ""
    if url:
        try:
            host = (urlsplit(url).hostname or "").lower()
        except ValueError:
            host = ""
    if is_challenge or any(k in low for k in ("cloudflare", "turnstile", "captcha", "recaptcha", "verify you are human")) or host in {"challenges.cloudflare.com", "sorry.google.com"}:
        return "captcha_or_cloudflare"
    if is_login or any(k in low for k in ("sign in", "log in", "needs_login", "login")):
        return "needs_login"
    if any(k in low for k in ("timed out", "timeout")):
        return "timeout"
    if any(k in low for k in ("no editable", "was found", "not found", "not visible", "not enabled", "missing", "unavailable")):
        return "selector_changed"
    if any(k in low for k in ("network", "err_", "connection", "rate limit", "too many requests")):
        return "rate_or_network"
    return "ui_error"


def operation(provider: str):
    """Serialize driver calls per provider and convert Playwright/UI errors to structured dicts."""

    def decorator(fn):
        @wraps(fn)
        async def run(self, *args, **kwargs):
            lock = self._lock
            async with lock:
                try:
                    return await fn(self, *args, **kwargs)
                except LoginRequired as exc:
                    kind = classify_error(str(exc), is_login=True, is_challenge=exc.is_challenge, url=exc.url)
                    return {
                        "provider": exc.provider,
                        "needs_login": True,
                        "error": str(exc),
                        "error_kind": kind,
                        "url": exc.url,
                    }
                except (PlaywrightError, UIError, ValueError, OSError, RuntimeError) as exc:
                    msg = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
                    kind = classify_error(msg)
                    return {
                        "provider": provider,
                        "needs_login": False,
                        "error": msg,
                        "error_kind": kind,
                        "diagnostics": {
                            "operation": fn.__name__,
                            "error_kind": kind,
                            "next": (
                                f"Call {provider}_inspect_ui or update server/selectors.json if the web UI changed."
                                if kind == "selector_changed"
                                else f"Inspect the {provider} chat/tab before retrying."
                            ),
                        },
                    }

        return run

    return decorator


def named(page, pattern, roles=("button",)):
    return [page.get_by_role(role, name=pattern) for role in roles]


async def visible(*locators):
    for locator in locators:
        candidate = locator.filter(visible=True).first
        if await candidate.is_visible():
            return candidate
    return None


async def is_enabled_fast(target, seconds: float = 1.2) -> bool:
    """Bounded is_enabled check compatible with both Playwright Locators and test fakes."""
    try:
        return bool(await asyncio.wait_for(target.is_enabled(), timeout=seconds))
    except (PlaywrightError, asyncio.TimeoutError):
        return False


async def safe_click(target, timeout: int = UI_TIMEOUT) -> None:
    """Click an interactive element, tolerating OS-minimized rAF layout-stability delays."""
    try:
        await target.click(timeout=min(timeout, 1800))
    except PlaywrightError:
        if hasattr(target, "is_enabled") and not await is_enabled_fast(target, 1.5):
            raise
        await target.click(timeout=timeout, force=True)


async def poll(check, seconds: float):
    end = time.monotonic() + max(0.0, seconds)
    while True:
        result = await check()
        if result is not None:
            return result
        remaining = end - time.monotonic()
        if remaining <= 0:
            return None
        await asyncio.sleep(min(POLL_INTERVAL, remaining))


def validate_url(value: str, origin: str, allowed_hosts: set[str], path_pattern: str) -> str | None:
    """Validate an origin-restricted URL without allowing arbitrary redirects."""
    if value.startswith("/") and not value.startswith("//"):
        value = origin + value
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    if (
        url.scheme != "https"
        or (url.hostname or "").lower() not in allowed_hosts
        or not re.fullmatch(path_pattern, url.path)
    ):
        return None
    return url.geturl()


def choice_pattern(value: str, aliases: dict[str, tuple[str, ...]]) -> re.Pattern:
    names = (value, *aliases.get(value.casefold(), ()))
    return re.compile(r"^(?:" + "|".join(map(re.escape, names)) + r")(?:[\s:（(·–—-]|$)", re.I)


async def extract_markdown(node, url: str) -> tuple[str, list[str]]:
    try:
        markdown, sources = html_to_markdown(await node.inner_html(timeout=UI_TIMEOUT), base_url=url)
    except (PlaywrightError, ValueError):
        markdown, sources = "", []
    if not markdown:
        markdown = (await node.inner_text(timeout=UI_TIMEOUT)).strip()
    return markdown, sources


def public_job(job: dict) -> dict:
    return {key: value for key, value in job.items() if not key.startswith("_")}

"""Shared dedicated Edge/Chrome CDP manager hosting isolated background tabs for Gemini and ChatGPT."""

import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from weakref import WeakSet

from playwright.async_api import async_playwright

from .job_store import resolve_state_dir


SW_SHOWMINNOACTIVE = 7
VALID_BROWSERS = {"edge", "chrome"}
VALID_WINDOW_MODES = {"minimized", "headless", "normal"}


_minimized = ContextVar("workbench_minimized", default=False)


@contextmanager
def minimized_browser():
    token = _minimized.set(True)
    try:
        yield
    finally:
        _minimized.reset(token)


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    origin: str
    app_url: str
    hosts: frozenset[str]
    auth_hosts: frozenset[str]


PROVIDERS: dict[str, ProviderSpec] = {
    "gemini": ProviderSpec(
        name="gemini",
        origin="https://gemini.google.com",
        app_url="https://gemini.google.com/app",
        hosts=frozenset({"gemini.google.com", "accounts.google.com", "sorry.google.com"}),
        auth_hosts=frozenset({"accounts.google.com", "sorry.google.com"}),
    ),
    "chatgpt": ProviderSpec(
        name="chatgpt",
        origin="https://chatgpt.com",
        app_url="https://chatgpt.com/",
        hosts=frozenset({"chatgpt.com", "chat.openai.com", "auth.openai.com", "auth0.openai.com", "challenges.cloudflare.com"}),
        auth_hosts=frozenset({"auth.openai.com", "auth0.openai.com", "challenges.cloudflare.com"}),
    ),
}


def page_host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _default_edge_path() -> str:
    env_path = os.getenv("DUAL_AI_EDGE_PATH")
    if env_path:
        return env_path
    for candidate in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ):
        if Path(candidate).is_file():
            return candidate
    return r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"


def _default_chrome_path() -> str:
    env_path = os.getenv("DUAL_AI_CHROME_PATH")
    if env_path:
        return env_path
    local_app = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    for candidate in (
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        local_app / "Google" / "Chrome" / "Application" / "chrome.exe",
    ):
        if candidate.is_file():
            return str(candidate)
    return r"C:\Program Files\Google\Chrome\Application\chrome.exe"


class BrowserManager:
    """Manage one dedicated Edge or Chrome profile and per-provider Playwright tabs."""

    def __init__(self, state_dir: str | Path | None = None, prefs=None):
        self.prefs = prefs
        self.edge_path = _default_edge_path()
        self.chrome_path = _default_chrome_path()
        self.port = int(os.getenv("DUAL_AI_CDP_PORT", "9335"))
        if not 1 <= self.port <= 65535:
            raise ValueError("DUAL_AI_CDP_PORT must be between 1 and 65535.")
        self.state_dir = resolve_state_dir(state_dir)
        self.endpoint = f"http://127.0.0.1:{self.port}"
        self.playwright = None
        self.browser = None
        self._active_browser: str | None = None
        self.tabs: dict[str, object] = {}
        self._connect_lock = asyncio.Lock()
        self._crashed_tabs = WeakSet()
        self._cdp_health: dict = {}

    def configured_browser(self) -> str:
        env = (os.getenv("DUAL_AI_BROWSER") or "").strip().lower()
        if env in VALID_BROWSERS:
            return env
        if self.prefs is not None:
            pref = str(self.prefs.get().get("browser") or "edge").strip().lower()
            if pref in VALID_BROWSERS:
                return pref
        return "edge"

    def configured_window_mode(self) -> str:
        raw_headless = os.getenv("DUAL_AI_HEADLESS")
        if raw_headless is not None and raw_headless.strip().lower() == "true":
            return "headless"
        env_mode = (os.getenv("DUAL_AI_WINDOW_MODE") or "").strip().lower()
        if env_mode in VALID_WINDOW_MODES:
            return env_mode
        if self.prefs is not None:
            pref = str(self.prefs.get().get("window_mode") or "minimized").strip().lower()
            if pref in VALID_WINDOW_MODES:
                return pref
        return "minimized"

    def browser_executable(self, browser_name: str | None = None) -> str:
        name = browser_name or self.configured_browser()
        return self.chrome_path if name == "chrome" else self.edge_path

    def profile_dir_for(self, browser_name: str | None = None) -> Path:
        name = browser_name or self.configured_browser()
        if name == "chrome":
            chrome_env = os.getenv("DUAL_AI_CHROME_PROFILE_DIR")
            if chrome_env:
                return Path(chrome_env).expanduser().resolve()
            edge_env = os.getenv("DUAL_AI_PROFILE_DIR")
            if edge_env and Path(edge_env).name != "edge-dual-ai-profile":
                return (Path(edge_env).expanduser().resolve().parent / "chrome-dual-ai-profile").resolve()
            return (Path.home() / ".gemini" / "chrome-dual-ai-profile").resolve()
        return Path(
            os.getenv("DUAL_AI_PROFILE_DIR") or Path.home() / ".gemini" / "edge-dual-ai-profile"
        ).expanduser().resolve()

    @property
    def user_data_dir(self) -> Path:
        return self.profile_dir_for(self.configured_browser())

    @property
    def headless(self) -> bool:
        return self.configured_window_mode() == "headless"

    def _validate_profile(self, browser_name: str | None = None) -> None:
        name = browser_name or self.configured_browser()
        local_app = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        default_edge = (local_app / "Microsoft" / "Edge" / "User Data").resolve()
        default_chrome = (local_app / "Google" / "Chrome" / "User Data").resolve()
        profile = self.profile_dir_for(name)
        if name == "edge" and profile == default_edge:
            raise ValueError("Configure a dedicated Edge profile, not the default Edge User Data directory.")
        if profile in {default_edge, default_chrome}:
            raise ValueError("Configure a dedicated Chrome profile, not the default Chrome User Data directory.")

    def _windows_cdp_owner(self) -> dict:
        flags = subprocess.CREATE_NO_WINDOW
        options = {"capture_output": True, "text": True, "errors": "replace", "timeout": 5,
                   "stdin": subprocess.DEVNULL, "creationflags": flags, "check": True}
        output = subprocess.run(["netstat.exe", "-ano", "-p", "tcp"], **options).stdout
        listeners = {
            int(fields[-1]) for line in output.splitlines() if len(fields := line.split()) == 5
            and fields[0] == "TCP" and fields[1] in {f"127.0.0.1:{self.port}", f"0.0.0.0:{self.port}"}
            and fields[2].endswith(":0") and fields[-1].isdigit()
        }
        if len(listeners) != 1:
            return {}
        pid = listeners.pop()
        command = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            f"Get-CimInstance Win32_Process -Filter 'ProcessId={pid}' | "
            "Select-Object ExecutablePath,CommandLine | ConvertTo-Json -Compress"
        )
        output = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            **options, encoding="utf-8",
        ).stdout
        process = json.loads(output) if output.strip() else {}
        argv = process.get("CommandLine") or ""
        profile = re.search(r'(?:^|\s)(?:"--user-data-dir=([^"]+)"|--user-data-dir=(?:"([^"]+)"|([^\s"]+)))', argv)
        return {"pid": pid, "executable": process.get("ExecutablePath"),
                "profile_dir": next((p for p in profile.groups() if p), None) if profile else None}

    def _inspect_cdp(self) -> dict:
        health = {"cdp_conflict": False, "cdp_owner": None, "cdp_product": None, "cdp_conflict_reason": None}

        def conflict(reason):
            return {**health, "cdp_conflict": True, "cdp_conflict_reason": reason, "alive": False}

        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=2.5):
                pass
        except ConnectionRefusedError:
            return {**health, "alive": False}
        except OSError:
            return conflict("The port could not be probed.")

        browser_name = self.configured_browser()
        if sys.platform == "win32":
            try:
                owner = self._windows_cdp_owner()
            except (OSError, ValueError, subprocess.SubprocessError):
                return conflict("Could not verify the Windows process listening on the port.")
            health["cdp_owner"] = owner or None
            if (not owner.get("executable") or not owner.get("profile_dir")
                    or Path(owner["executable"]).resolve() != Path(self.browser_executable(browser_name)).resolve()
                    or Path(owner["profile_dir"]).resolve() != self.profile_dir_for(browser_name)):
                return conflict("The port is not owned by the configured browser and dedicated profile.")

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(f"{self.endpoint}/json/version", timeout=1) as response:
                version = json.load(response)
                websocket = urlsplit(version.get("webSocketDebuggerUrl", ""))
                if not (
                    response.status == 200 and websocket.scheme == "ws"
                    and websocket.hostname in {"127.0.0.1", "localhost"}
                    and websocket.port == self.port and websocket.path.startswith("/devtools/browser/")
                ):
                    return conflict("The port does not expose a local browser CDP endpoint.")
                product = version.get("Browser") or ""
                agent = version.get("User-Agent") or ""
                health["cdp_product"] = product
                edge_product = bool(re.match(r"(?:Edg|Edge)/", product, re.I))
                edge_agent = bool(re.search(r"\b(?:Edg|Edge)/", agent, re.I))
                is_chrome = bool(re.match(r"(?:HeadlessChrome|Chrome)/", product, re.I))
                if (browser_name == "chrome" and (not is_chrome or edge_agent)) or (
                    browser_name == "edge" and not (edge_product or is_chrome and (edge_agent or health["cdp_owner"]))
                ):
                    return conflict(f"CDP product does not match the configured {browser_name.title()}.")
        except (OSError, ValueError, AttributeError, TypeError):
            return conflict("The port is in use but /json/version did not return browser metadata.")
        return {**health, "alive": True}

    def endpoint_alive(self) -> bool:
        health = self._inspect_cdp()
        alive = health.pop("alive")
        self._cdp_health = health
        return alive

    def _cdp_targets(self) -> list[dict]:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(f"{self.endpoint}/json/list", timeout=1) as response:
                data = json.load(response)
                return [item for item in data if isinstance(item, dict) and item.get("type") == "page"]
        except (OSError, ValueError):
            return []

    def probe_status(self) -> dict:
        """Passively inspect browser CDP and open provider tabs without launching a window."""
        browser_name = self.configured_browser()
        window_mode = self.configured_window_mode()
        profile_dir = str(self.profile_dir_for(browser_name))
        browser_path = self.browser_executable(browser_name)
        alive = self.endpoint_alive()
        providers = {}
        if not alive:
            for name in PROVIDERS:
                providers[name] = {
                    "edge_running": False,
                    "browser_running": False,
                    "tab_open": False,
                    "needs_login": True,
                    "url": None,
                    "title": None,
                }
            return {
                "edge_running": False,
                "browser_running": False,
                "browser": browser_name,
                "browser_path": browser_path,
                "browser_installed": Path(browser_path).is_file(),
                "window_mode": window_mode,
                "cdp_port": self.port,
                **self._cdp_health,
                "profile_dir": profile_dir,
                "providers": providers,
            }

        targets = self._cdp_targets()
        for name, spec in PROVIDERS.items():
            matched = next((t for t in targets if page_host(t.get("url", "")) in spec.hosts), None)
            if matched is None:
                providers[name] = {
                    "edge_running": True,
                    "browser_running": True,
                    "tab_open": False,
                    "needs_login": True,
                    "url": None,
                    "title": None,
                }
            else:
                url = matched.get("url", "")
                host = page_host(url)
                providers[name] = {
                    "edge_running": True,
                    "browser_running": True,
                    "tab_open": True,
                    "needs_login": host in spec.auth_hosts,
                    "url": url,
                    "title": matched.get("title") or "",
                }
        return {
            "edge_running": True,
            "browser_running": True,
            "browser": browser_name,
            "browser_path": browser_path,
            "browser_installed": Path(browser_path).is_file(),
            "window_mode": window_mode,
            "cdp_port": self.port,
            **self._cdp_health,
            "profile_dir": profile_dir,
            "providers": providers,
        }

    def _build_launch_args(self, browser_name: str, window_mode: str, force_visible: bool = False) -> list[str]:
        profile_dir = self.profile_dir_for(browser_name)
        exe = self.browser_executable(browser_name)
        args = [
            exe,
            f"--remote-debugging-port={self.port}",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
        ]
        effective_mode = "normal" if (force_visible and window_mode == "minimized") else window_mode
        if effective_mode == "headless":
            args.append("--headless=new")
        elif effective_mode == "minimized":
            args.extend(["--start-minimized", "--window-position=-32000,-32000"])
        return args

    def _launch(self, force_visible: bool = False) -> None:
        browser_name = self.configured_browser()
        window_mode = self._background_window_mode()
        exe = self.browser_executable(browser_name)
        if not Path(exe).is_file():
            raise RuntimeError(f"Configured browser executable not found: {exe}")
        profile_dir = self.profile_dir_for(browser_name)
        profile_dir.mkdir(parents=True, exist_ok=True)
        args = self._build_launch_args(browser_name, window_mode, force_visible=force_visible)

        popen_kwargs: dict = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "creationflags": getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        }
        if sys.platform == "win32" and window_mode == "minimized" and not force_visible:
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = SW_SHOWMINNOACTIVE
            popen_kwargs["startupinfo"] = startupinfo

        subprocess.Popen(args, **popen_kwargs)
        self._active_browser = browser_name

    async def _set_window_state(self, context, page, state: str) -> None:
        if not hasattr(context, "new_cdp_session"):
            return
        try:
            session = await context.new_cdp_session(page)
            try:
                win = await session.send("Browser.getWindowForTarget")
                window_id = win.get("windowId")
                if window_id is not None:
                    await session.send(
                        "Browser.setWindowBounds",
                        {"windowId": window_id, "bounds": {"windowState": state}},
                    )
            finally:
                await session.detach()
        except Exception:
            pass

    async def _endpoint_ready(self) -> bool:
        health = await asyncio.to_thread(self._inspect_cdp)
        if health["cdp_conflict"]:
            raise RuntimeError(f"CDP conflict on port {self.port}: {health['cdp_conflict_reason']}")
        return health["alive"]

    def _background_window_mode(self) -> str:
        mode = self.configured_window_mode()
        return "minimized" if _minimized.get() and mode == "normal" else mode

    async def _connect_browser(self, force_visible: bool = False):
        browser_name = self.configured_browser()
        self._validate_profile(browser_name)
        if self.browser is not None and self._active_browser and self._active_browser != browser_name:
            await self.close()
        if self.browser is None or not self.browser.is_connected():
            await self.close()
            if not await self._endpoint_ready():
                self._launch(force_visible=force_visible)
                deadline = asyncio.get_running_loop().time() + 10
                while not await self._endpoint_ready():
                    if asyncio.get_running_loop().time() >= deadline:
                        raise RuntimeError(
                            f"{browser_name.title()} CDP did not start on port {self.port}. Check the port and dedicated profile."
                        )
                    await asyncio.sleep(0.2)
            self.playwright = await async_playwright().start()
            try:
                self.browser = await self.playwright.chromium.connect_over_cdp(self.endpoint, timeout=5000)
                self._active_browser = browser_name
            except (Exception, asyncio.CancelledError):
                await self.close()
                raise
        return self.browser

    def _usable_tab(self, tab) -> bool:
        return tab is not None and not tab.is_closed() and tab not in self._crashed_tabs

    async def ensure_tab(self, provider: str, *, allow_foreground: bool = False):
        """Reconnect or replace a crashed tab before starting a request; never replay a submitted prompt."""
        if provider not in PROVIDERS:
            raise ValueError(f"Unknown web provider: {provider!r}")
        spec = PROVIDERS[provider]
        async with self._connect_lock:
            for attempt in range(2):
                browser = await self._connect_browser(force_visible=allow_foreground)
                page = self.tabs.get(provider)
                try:
                    context = browser.contexts[0]
                    if not self._usable_tab(page):
                        self.tabs.pop(provider, None)
                        assigned = set(self.tabs.values())
                        candidates = [p for p in context.pages if p not in assigned and self._usable_tab(p)]
                        primary = spec.hosts - spec.auth_hosts
                        page = next((p for p in candidates if page_host(p.url) in primary), None)
                        if page is None:
                            page = next((p for p in candidates if page_host(p.url) in spec.auth_hosts), None)
                        new_page = page is None
                        if new_page:
                            page = await context.new_page()
                        page.once("crash", self._crashed_tabs.add)
                        if new_page and not allow_foreground and self._background_window_mode() == "minimized":
                            await self._set_window_state(context, page, "minimized")
                        if new_page:
                            await page.goto(spec.app_url, wait_until="domcontentloaded", timeout=25000)
                        self.tabs[provider] = page
                    if _minimized.get() and not allow_foreground and self._background_window_mode() == "minimized":
                        await self._set_window_state(context, page, "minimized")
                    if not self._usable_tab(page):
                        raise RuntimeError(f"{provider} tab closed or crashed during setup.")
                    return page
                except Exception:
                    if attempt or (browser.is_connected() and (page is None or self._usable_tab(page))):
                        raise

    async def open_login_window(self, provider: str = "both") -> dict:
        if provider not in {"gemini", "chatgpt", "both"}:
            raise ValueError(f"Invalid login provider: {provider!r}")
        if self.headless:
            return {
                "error": "Headless mode cannot accept manual login. Switch window_mode to 'minimized' or 'normal' first.",
                "needs_login": True,
            }
        targets = ("gemini", "chatgpt") if provider == "both" else (provider,)
        urls = {}
        last_page = None
        for name in targets:
            spec = PROVIDERS[name]
            page = await self.ensure_tab(name, allow_foreground=True)
            if page_host(page.url) not in spec.hosts:
                await page.goto(spec.app_url, wait_until="domcontentloaded", timeout=25000)
            urls[name] = page.url
            last_page = page
        if last_page is not None:
            browser = await self._connect_browser(force_visible=True)
            await self._set_window_state(browser.contexts[0], last_page, "normal")
            await last_page.bring_to_front()
        return {
            "provider": provider,
            "browser": self.configured_browser(),
            "urls": urls,
            "url": last_page.url if last_page is not None else None,
            "message": f"Sign in manually in the dedicated {self.configured_browser().title()} window.",
        }

    async def close(self) -> None:
        playwright = self.playwright
        self.playwright = None
        self.browser = None
        self._active_browser = None
        self.tabs.clear()
        self._crashed_tabs.clear()
        if playwright:
            await playwright.stop()

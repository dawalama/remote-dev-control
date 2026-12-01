"""Remote connectivity layer for RDC HomeBase (Tailscale Serve, Cloudflare Tunnel, LAN).

Decouples how remote devices reach HomeBase from the HomeBase application protocol
(HTTP / WebSockets / Caddy). Supports running Tailscale Serve for private dashboard +
per-port dev previews alongside (or instead of) Cloudflare Tunnel + Caddy wildcard previews.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Optional

from .config import Config

logger = logging.getLogger(__name__)

VALID_PROVIDERS = ("local", "tailscale", "cloudflare", "lan")

_MACOS_TAILSCALE_BINS = (
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    "/opt/homebrew/bin/tailscale",
    "/usr/local/bin/tailscale",
)


def find_tailscale_bin() -> Optional[str]:
    """Locate the `tailscale` CLI on PATH or standard macOS app paths."""
    found = shutil.which("tailscale")
    if found:
        return found
    for candidate in _MACOS_TAILSCALE_BINS:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def find_cloudflared_bin() -> Optional[str]:
    """Locate the `cloudflared` CLI on PATH or Homebrew."""
    found = shutil.which("cloudflared")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/cloudflared", "/usr/local/bin/cloudflared"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def detect_lan_ip() -> Optional[str]:
    """Detect the primary non-loopback LAN IP without sending packets."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("10.255.255.255", 1))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        finally:
            sock.close()
    except OSError:
        pass
    return None


def is_cloudflared_running() -> bool:
    """Return True if a `cloudflared tunnel` process is currently running."""
    try:
        import psutil

        for proc in psutil.process_iter(["name", "cmdline"]):
            name = (proc.info.get("name") or "").lower()
            cmdline = proc.info.get("cmdline") or []
            if name == "cloudflared" or any("cloudflared" in part for part in cmdline[:1]):
                return True
    except Exception:
        pass
    return False


def get_tailscale_status() -> dict:
    """Inspect local Tailscale CLI & Serve status."""
    binary = find_tailscale_bin()
    if not binary:
        return {
            "installed": False,
            "running": False,
            "dns_name": None,
            "ips": [],
            "serve_active": False,
        }

    status_info: dict = {
        "installed": True,
        "binary": binary,
        "running": False,
        "backend_state": None,
        "dns_name": None,
        "tailnet": None,
        "account": None,
        "ips": [],
        "serve_active": False,
    }
    try:
        res = subprocess.run(
            [binary, "status", "--json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout)
            backend_state = data.get("BackendState")
            self_node = data.get("Self") or {}
            dns_name = (self_node.get("DNSName") or "").rstrip(".") or None
            current_tailnet = data.get("CurrentTailnet") or {}
            tailnet_name = current_tailnet.get("Name") or None
            users = data.get("User") or {}
            user_id = str(self_node.get("UserID") or "")
            user_info = users.get(user_id) if isinstance(users, dict) else None
            account = (user_info or {}).get("LoginName") if isinstance(user_info, dict) else None
            status_info["backend_state"] = backend_state
            status_info["running"] = backend_state == "Running"
            status_info["dns_name"] = dns_name
            status_info["tailnet"] = tailnet_name
            status_info["account"] = account
            status_info["ips"] = list(self_node.get("TailscaleIPs") or [])
    except Exception as exc:
        status_info["error"] = str(exc)

    if status_info["running"]:
        try:
            serve_res = subprocess.run(
                [binary, "serve", "status", "--json"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
            )
            if serve_res.returncode == 0 and serve_res.stdout.strip():
                serve_data = json.loads(serve_res.stdout)
                status_info["serve_active"] = bool(serve_data.get("Web") or serve_data.get("TCP"))
                status_info["serve_config"] = serve_data
        except Exception:
            pass

    return status_info


def enable_remote(
    provider: str,
    *,
    port: int = 8420,
    previews: bool = True,
    base_domain: Optional[str] = None,
    rdc_domain: Optional[str] = None,
    config: Optional[Config] = None,
) -> dict:
    """Enable a remote connectivity provider and persist settings to config.yml."""
    provider = provider.strip().lower()
    if provider not in ("tailscale", "cloudflare", "lan"):
        return {
            "success": False,
            "error": f"Unsupported provider '{provider}'. Choose one of: tailscale, cloudflare, lan.",
        }

    cfg = config or Config.load()

    if provider == "tailscale":
        ts = get_tailscale_status()
        if not ts["installed"]:
            return {
                "success": False,
                "provider": "tailscale",
                "error": "Tailscale CLI not found. Install Tailscale from https://tailscale.com/download and sign in first.",
            }
        if not ts["running"] or not ts.get("dns_name"):
            return {
                "success": False,
                "provider": "tailscale",
                "error": f"Tailscale is not connected (state: {ts.get('backend_state') or 'unknown'}). Run `tailscale up` first.",
            }

        binary = ts["binary"]
        target = f"http://127.0.0.1:{port}"
        res = subprocess.run(
            [binary, "serve", "--bg", target],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "tailscale serve failed").strip()
            return {
                "success": False,
                "provider": "tailscale",
                "error": err,
            }

        dns_name = ts["dns_name"]
        cfg.remote.provider = "tailscale"
        cfg.remote.tailscale_hostname = dns_name
        cfg.remote.tailscale_previews = previews
        cfg.server.host = "127.0.0.1"
        cfg.save()

        return {
            "success": True,
            "provider": "tailscale",
            "url": f"https://{dns_name}",
            "hostname": dns_name,
            "bind_host": "127.0.0.1",
            "tailscale_previews": previews,
            "caddy_enabled": cfg.caddy.enabled,
            "message": f"Tailscale Serve enabled at https://{dns_name} (private to your tailnet).",
        }

    if provider == "cloudflare":
        cf_bin = find_cloudflared_bin()
        cfg.remote.provider = "cloudflare"
        cfg.server.host = "127.0.0.1"
        if base_domain:
            cfg.caddy.base_domain = base_domain
        if rdc_domain:
            cfg.caddy.rdc_domain = rdc_domain
        if base_domain or rdc_domain:
            cfg.caddy.enabled = True
        cfg.save()

        running = is_cloudflared_running()
        url = f"https://{cfg.caddy.rdc_domain}" if cfg.caddy.enabled else f"http://127.0.0.1:{port}"
        notes: list[str] = []
        if not cf_bin:
            notes.append("cloudflared is not installed (`brew install cloudflared`).")
        elif not running:
            notes.append("Start your tunnel with `cloudflared tunnel run <tunnel-name>`.")
        if not cfg.caddy.enabled:
            notes.append("Pass --domain and --rdc-domain (or enable caddy in ~/.rdc/config.yml) for wildcard previews.")
        notes.append("Tip: put Cloudflare Access in front of public tunnel hostnames for extra defense in depth.")

        return {
            "success": True,
            "provider": "cloudflare",
            "url": url,
            "bind_host": "127.0.0.1",
            "cloudflared_installed": bool(cf_bin),
            "cloudflared_running": running,
            "caddy_enabled": cfg.caddy.enabled,
            "notes": notes,
            "message": f"Cloudflare Tunnel mode configured (bind host locked to 127.0.0.1:{port}).",
        }

    # provider == "lan"
    lan_ip = detect_lan_ip()
    cfg.remote.provider = "lan"
    cfg.server.host = "0.0.0.0"
    cfg.save()
    url = f"http://{lan_ip}:{port}" if lan_ip else f"http://0.0.0.0:{port}"
    return {
        "success": True,
        "provider": "lan",
        "url": url,
        "lan_ip": lan_ip,
        "bind_host": "0.0.0.0",
        "message": f"LAN access enabled on {url}. Restart RDC server (`rdc server restart`) if it is currently bound to 127.0.0.1.",
    }


def disable_remote(*, config: Optional[Config] = None) -> dict:
    """Disable remote access, reset Tailscale Serve if active, and lock bind host to 127.0.0.1."""
    cfg = config or Config.load()
    previous = cfg.remote.provider
    reset_ts = False

    if previous == "tailscale" or cfg.remote.tailscale_hostname:
        binary = find_tailscale_bin()
        if binary:
            try:
                res = subprocess.run(
                    [binary, "serve", "reset"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                reset_ts = res.returncode == 0
            except Exception:
                logger.debug("tailscale serve reset failed", exc_info=True)

    cfg.remote.provider = "local"
    cfg.server.host = "127.0.0.1"
    cfg.save()

    return {
        "success": True,
        "previous_provider": previous,
        "provider": "local",
        "bind_host": "127.0.0.1",
        "tailscale_reset": reset_ts,
        "message": "Remote access disabled. Server bind host set to 127.0.0.1 (local only).",
    }


def get_remote_status(*, config: Optional[Config] = None) -> dict:
    """Return unified remote connectivity status across Tailscale, Cloudflare+Caddy, and LAN."""
    cfg = config or Config.load()
    ts = get_tailscale_status()
    cf_bin = find_cloudflared_bin()
    cf_running = is_cloudflared_running()
    lan_ip = detect_lan_ip()
    port = cfg.server.port
    provider = cfg.remote.provider or "local"

    dashboard_url = f"http://127.0.0.1:{port}"
    if provider == "tailscale":
        host = ts.get("dns_name") or cfg.remote.tailscale_hostname
        if host:
            dashboard_url = f"https://{host}"
    elif provider == "cloudflare" and cfg.caddy.enabled:
        dashboard_url = f"https://{cfg.caddy.rdc_domain}"
    elif provider == "lan" and lan_ip:
        dashboard_url = f"http://{lan_ip}:{port}"

    ts_mgr = get_tailscale_preview_manager()
    return {
        "provider": provider,
        "bind_host": cfg.server.host,
        "port": port,
        "dashboard_url": dashboard_url,
        "tailscale": {
            "installed": ts["installed"],
            "running": ts["running"],
            "dns_name": ts.get("dns_name") or cfg.remote.tailscale_hostname,
            "tailnet": ts.get("tailnet"),
            "account": ts.get("account"),
            "serve_active": ts.get("serve_active", False),
            "previews_enabled": cfg.remote.tailscale_previews,
            "preview_routes": ts_mgr.list_routes() if ts_mgr else [],
        },
        "cloudflare": {
            "installed": bool(cf_bin),
            "running": cf_running,
            "caddy_enabled": cfg.caddy.enabled,
            "rdc_domain": cfg.caddy.rdc_domain if cfg.caddy.enabled else None,
            "base_domain": cfg.caddy.base_domain if cfg.caddy.enabled else None,
        },
        "lan": {
            "ip": lan_ip,
            "url": f"http://{lan_ip}:{port}" if lan_ip else None,
        },
    }


class TailscalePreviewManager:
    """Expose/unexpose running dev server ports privately over Tailscale Serve."""

    def __init__(self, hostname: str, binary: Optional[str] = None):
        self.hostname = hostname.rstrip(".")
        self._binary = binary or find_tailscale_bin()
        self._routes: dict[str, int] = {}  # process_id -> port

    @property
    def available(self) -> bool:
        return bool(self._binary and self.hostname)

    def _run_serve(self, args: list[str]) -> bool:
        if not self._binary:
            return False
        try:
            res = subprocess.run(
                [self._binary, "serve", *args],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode != 0:
                logger.warning("tailscale serve %s failed: %s", " ".join(args), (res.stderr or res.stdout).strip())
                return False
            return True
        except Exception:
            logger.debug("tailscale serve command failed", exc_info=True)
            return False

    async def add_route(self, process_id: str, port: int) -> Optional[str]:
        """Expose a local dev server port at https://<hostname>:<port> on the tailnet."""
        if not self.available or not port:
            return None
        # Never overwrite the main HTTPS port 443 used by the RDC dashboard
        if port == 443:
            return None
        ok = await asyncio.to_thread(
            self._run_serve,
            ["--bg", f"--https={port}", f"http://127.0.0.1:{port}"],
        )
        if not ok:
            return None
        self._routes[process_id] = port
        url = f"https://{self.hostname}:{port}"
        logger.info("Added Tailscale preview route: %s -> 127.0.0.1:%d", url, port)
        return url

    async def remove_route(self, process_id: str) -> None:
        """Stop serving a previously exposed dev server port on the tailnet."""
        port = self._routes.pop(process_id, None)
        if not port:
            return
        await asyncio.to_thread(self._run_serve, [f"--https={port}", "off"])
        logger.info("Removed Tailscale preview route on :%d", port)

    def get_preview_url(self, process_id: str) -> Optional[str]:
        port = self._routes.get(process_id)
        if not port or not self.hostname:
            return None
        return f"https://{self.hostname}:{port}"

    def list_routes(self) -> list[dict]:
        return [
            {
                "process_id": pid,
                "port": port,
                "url": f"https://{self.hostname}:{port}",
            }
            for pid, port in self._routes.items()
        ]

    async def stop(self) -> None:
        """Clean up preview port routes opened by this server process."""
        for pid in list(self._routes.keys()):
            await self.remove_route(pid)


_tailscale_preview_manager: Optional[TailscalePreviewManager] = None


def get_tailscale_preview_manager() -> Optional[TailscalePreviewManager]:
    return _tailscale_preview_manager


def set_tailscale_preview_manager(manager: Optional[TailscalePreviewManager]) -> None:
    global _tailscale_preview_manager
    _tailscale_preview_manager = manager

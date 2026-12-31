"""Process management for long-running project services (dev servers, etc.)."""

from __future__ import annotations

import logging
import subprocess
import signal
import os
import shutil
import threading
from pathlib import Path
from datetime import datetime
from typing import Optional, Callable

import psutil

from ..project_detection import direct_node_dev_command
from .db.models import ActionKind, ProcessConfig, ProcessStatus, ProcessType


# Common dev server commands by stack
DEV_COMMANDS = {
    "react": "npm run dev",
    "vite": "npm run dev",
    "next": "npm run dev",
    "vue": "npm run dev",
    "express": "npm run dev",
    "fastapi": "uvicorn main:app --reload",
    "django": "python manage.py runserver",
    "flask": "flask run --reload",
}


def detect_dev_command(project_path: str, assigned_port: Optional[int] = None) -> Optional[tuple[str, int]]:
    """Detect the appropriate dev command for a project.

    Returns (command, port) or None.
    If assigned_port is given, the command will use that port.
    """
    path = Path(project_path)

    # Check package.json for Node.js projects
    pkg_json = path / "package.json"
    if pkg_json.exists():
        import json
        try:
            pkg = json.loads(pkg_json.read_text())
            scripts = pkg.get("scripts", {})

            if "dev" in scripts:
                # Try to detect the actual tool from the dev script
                dev_script = scripts["dev"]
                port = 3000  # default

                # Detect port from script
                if "--port" in dev_script:
                    parts = dev_script.split("--port")
                    if len(parts) > 1:
                        port_str = parts[1].strip().split()[0]
                        try:
                            port = int(port_str)
                        except ValueError:
                            pass
                elif "5173" in dev_script:  # Vite default
                    port = 5173

                # Return direct tool command to avoid npm wrapper (orphan processes)
                deps = pkg.get("devDependencies", {})
                deps.update(pkg.get("dependencies", {}))

                direct_command = direct_node_dev_command(pkg, dev_script, port)
                if direct_command:
                    return direct_command

                # Fallback to npm run dev if we can't detect the tool
                return ("npm run dev", port)
            elif "start" in scripts:
                return ("npm start", 3000)
        except json.JSONDecodeError:
            pass

    # Check for Python projects
    if (path / "main.py").exists() or (path / "app.py").exists():
        if (path / "requirements.txt").exists():
            reqs = (path / "requirements.txt").read_text().lower()
            if "fastapi" in reqs or "uvicorn" in reqs:
                main_file = "main" if (path / "main.py").exists() else "app"
                return (f"uvicorn {main_file}:app --reload --port 8000", 8000)
            elif "flask" in reqs:
                return ("flask run --reload --port 5000", 5000)
            elif "django" in reqs:
                return ("python manage.py runserver 8000", 8000)

    # Check for pyproject.toml
    if (path / "pyproject.toml").exists():
        toml_content = (path / "pyproject.toml").read_text().lower()
        if "fastapi" in toml_content:
            return ("uvicorn main:app --reload --port 8000", 8000)

    return None


class ProcessManager:
    """Manages long-running processes for projects."""

    # Host runtime proxy processes that forward Docker container ports on macOS/Linux.
    # Never send kill signals to these daemons (doing so kills Docker Desktop / the VM).
    _DOCKER_PROXY_PREFIXES = (
        "com.docke",
        "com.docker",
        "vpnkit",
        "docker-pr",
        "docker-proxy",
        "orbstack",
        "limactl",
        "colima",
        "qemu-system",
    )

    def __init__(self):
        from .db.repositories import get_process_config_repo
        self._repo = get_process_config_repo()

        self._processes: dict[str, ProcessConfig] = {}
        self._monitor_lock = threading.RLock()
        self._subprocesses: dict[str, subprocess.Popen] = {}
        self._log_files: dict[str, object] = {}
        self._docker_containers: dict[str, dict] = {}
        self._last_attach_error: Optional[str] = None
        self._callbacks: dict[str, list[Callable]] = {}
        self._stopping: set[str] = set()  # Processes being intentionally stopped

        # Load existing process states from DB
        self._load_states()

    def _resolve_process(self, process_id: str) -> tuple[Optional[str], Optional[ProcessConfig]]:
        """Look up a tracked process by exact or case-insensitive ID."""
        if process_id in self._processes:
            return process_id, self._processes[process_id]
        target = process_id.lower()
        for key, state in self._processes.items():
            if key.lower() == target or state.id.lower() == target:
                return key, state
        return None, None

    @classmethod
    def _is_docker_proxy_command(cls, command: str) -> bool:
        cmd_l = (command or "").strip().lower()
        return any(cmd_l.startswith(prefix) or prefix in cmd_l for prefix in cls._DOCKER_PROXY_PREFIXES)

    @staticmethod
    def _is_port_accepting_connections(port: int) -> bool:
        """Check whether a local TCP listener is accepting connections on port."""
        import socket

        for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            try:
                with socket.socket(family, socket.SOCK_STREAM) as sock:
                    sock.settimeout(0.3)
                    if sock.connect_ex((host, port)) == 0:
                        return True
            except OSError:
                continue
        return False

    @staticmethod
    def _find_binary(name: str, fallbacks: tuple[str, ...] = ()) -> Optional[str]:
        found = shutil.which(name)
        if found:
            return found
        for candidate in fallbacks:
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return None

    @classmethod
    def _docker_bin(cls) -> Optional[str]:
        return cls._find_binary(
            "docker",
            (
                "/opt/homebrew/bin/docker",
                "/usr/local/bin/docker",
                "/Applications/Docker.app/Contents/Resources/bin/docker",
                "/usr/bin/docker",
            ),
        )

    @classmethod
    def _lsof_bin(cls) -> Optional[str]:
        return cls._find_binary("lsof", ("/usr/sbin/lsof", "/usr/bin/lsof"))

    @classmethod
    def _find_docker_container_for_port(cls, port: int) -> Optional[dict]:
        """Find a running Docker container publishing the given host port."""
        import subprocess as sp

        docker_bin = cls._docker_bin()
        if not docker_bin:
            return None
        try:
            result = sp.run(
                [
                    docker_bin,
                    "ps",
                    "--filter",
                    f"publish={port}",
                    "--format",
                    '{{.ID}}\t{{.Names}}\t{{.Image}}\t{{.Label "com.docker.compose.project"}}',
                ],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if result.returncode != 0 or not result.stdout.strip():
                return None
            first_line = result.stdout.strip().splitlines()[0]
            parts = first_line.split("\t")
            if not parts or not parts[0].strip():
                return None
            return {
                "container_id": parts[0].strip(),
                "container_name": parts[1].strip() if len(parts) > 1 else parts[0].strip(),
                "image": parts[2].strip() if len(parts) > 2 else "",
                "compose_project": parts[3].strip() if len(parts) > 3 else "",
            }
        except Exception:
            return None

    def _load_states(self):
        """Load persisted process states from the database."""
        try:
            states = self._repo.list()
        except Exception as e:
            logging.error(f"Failed to load process states from DB: {e}")
            return

        logging.info(f"Loaded {len(states)} process configs from DB")

        for state in states:
            self._processes[state.id] = state
            self._refresh_detached(state)
            if state.status == ProcessStatus.RUNNING and not state.pid:
                # Docker/external listeners have no local process handle.
                if not state.port or not self._is_port_accepting_connections(state.port):
                    state.status = ProcessStatus.STOPPED
                    self._repo.update_status(state.id, state.status.value)

    def _refresh_detached(self, state: ProcessConfig):
        """Recovered services have no Popen waiter. Recheck on reads and before Stop."""
        if state.status != ProcessStatus.RUNNING or not state.pid or state.id in self._subprocesses:
            return
        try:
            proc = psutil.Process(state.pid)
            # Attached processes may predate registration, but never start after it.
            reused = state.started_at and proc.create_time() > state.started_at.timestamp() + 1
            if not reused and proc.status() != psutil.STATUS_ZOMBIE:
                return
        except psutil.NoSuchProcess:
            pass
        except (psutil.AccessDenied, PermissionError):
            if self._is_pid_alive(state.pid):
                return
        state.status = ProcessStatus.STOPPED
        state.pid = None
        self._repo.update_status(state.id, state.status.value)

    def _is_pid_alive(self, pid: int) -> bool:
        """Check if a process with given PID is still running."""
        try:
            os.kill(pid, 0)  # Signal 0 doesn't kill, just checks existence
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            # Process exists but we don't have permission (still alive)
            return True

    def on(self, event: str, callback: Callable):
        """Register event callback."""
        if event not in self._callbacks:
            self._callbacks[event] = []
        self._callbacks[event].append(callback)

    def _emit(self, event: str, *args):
        """Emit event to callbacks."""
        for callback in self._callbacks.get(event, []):
            try:
                callback(*args)
            except Exception:
                pass

    def register(
        self,
        project: str,
        name: str,
        command: str,
        cwd: str,
        process_type: ProcessType = ProcessType.DEV_SERVER,
        port: Optional[int] = None,
        kind: ActionKind = ActionKind.SERVICE,
        force_update: bool = False,
        description: Optional[str] = None,
        discovered_by: Optional[str] = None,
    ) -> ProcessConfig:
        """Register a new process configuration.

        If force_update is True, updates existing config even if already registered.
        """
        from .db.repositories import resolve_project_id

        process_id = f"{project}-{name}".lower().replace(" ", "-")
        project_id = resolve_project_id(project) or ""

        # Check if already exists and not forcing update
        existing_key, existing = self._resolve_process(process_id)
        if existing and not force_update:
            # Update port if changed
            if port and existing.port != port:
                existing.port = port
                existing.command = command
                self._repo.upsert(existing)
            return existing

        extra_fields = {}
        if description is not None:
            extra_fields["description"] = description
        if discovered_by is not None:
            extra_fields["discovered_by"] = discovered_by

        state = ProcessConfig(
            id=process_id,
            project_id=project_id,
            project=project,
            name=name,
            kind=kind,
            process_type=process_type,
            command=command,
            cwd=cwd,
            port=port,
            **extra_fields,
        )
        self._repo.upsert(state)
        # Keep dict key strictly synchronized with state.id (upsert may reuse an existing legacy ID)
        if existing_key and existing_key != state.id:
            self._processes.pop(existing_key, None)
        if process_id != state.id:
            self._processes.pop(process_id, None)
        self._processes[state.id] = state
        return state

    def start(self, process_id: str, force: bool = False) -> ProcessConfig:
        """Start a registered process.

        Args:
            process_id: ID of the process to start
            force: If True, kill any process using the port before starting
        """
        from .ports import get_port_manager

        resolved_id, state = self._resolve_process(process_id)
        if not state or not resolved_id:
            raise ValueError(f"Process not found: {process_id}")
        process_id = resolved_id

        self._refresh_detached(state)
        # Force kill any process using our port
        if force and state.port:
            self.kill_port(state.port)

        if state.status == ProcessStatus.RUNNING:
            # Check if it's actually still running
            if state.pid and self._is_pid_alive(state.pid):
                raise ValueError(f"Process already running: {process_id} (PID: {state.pid})")
            else:
                # Orphaned state - reset it
                state.status = ProcessStatus.STOPPED
                state.pid = None
                self._repo.upsert(state)

        # Ensure log directory exists
        state.log_path().parent.mkdir(parents=True, exist_ok=True)

        # Open log file
        log_file = open(state.log_path(), "a")
        effective_command = (
            state.command.replace("${PORT}", str(state.port))
            if state.port and "${PORT}" in state.command
            else state.command
        )
        # First-start convenience for freshly bootstrapped/cloned Node services:
        # if package.json exists without node_modules, install deps before running dev.
        cwd_path = Path(state.cwd) if state.cwd else None
        if cwd_path and (cwd_path / "package.json").is_file() and not (cwd_path / "node_modules").is_dir():
            import re as _re
            pm_match = _re.search(r'(?:^|\s)(pnpm|npm|yarn|bun)\s+(?:run\s+)?(?:dev|start|preview)\b', effective_command)
            if pm_match and "install" not in effective_command:
                pm_bin = pm_match.group(1)
                effective_command = f"{pm_bin} install && {effective_command}"
                log_file.write(f"[RDC] node_modules missing in {cwd_path} — running `{pm_bin} install` first.\n")
        log_file.write(f"\n\n=== Process started at {datetime.now().isoformat()} ===\n")
        log_file.write(f"Command: {effective_command}\n")
        log_file.write(f"CWD: {state.cwd}\n")
        log_file.write("=" * 50 + "\n\n")
        log_file.flush()

        self._log_files[process_id] = log_file

        # Start the process
        try:
            env = os.environ.copy()
            # Add common dev environment variables
            env["FORCE_COLOR"] = "1"
            env["NODE_ENV"] = "development"
            if state.port:
                env["PORT"] = str(state.port)
            # If starting a frontend action, point VITE_API_TARGET at the project's backend port
            if "VITE_API_TARGET" not in env and state.name.lower() in ("frontend", "web", "client", "ui", "dev"):
                for sibling in self.list(project=state.project):
                    if sibling.id != state.id and sibling.port and sibling.name.lower() in ("server", "api", "backend"):
                        env["VITE_API_TARGET"] = f"http://localhost:{sibling.port}"
                        break

            user_shell = os.environ.get("SHELL")
            if not user_shell or not os.path.exists(user_shell) or not os.access(user_shell, os.X_OK):
                user_shell = shutil.which("zsh") or shutil.which("bash") or "/bin/sh"

            process = subprocess.Popen(
                effective_command,
                shell=True,
                executable=user_shell,
                cwd=state.cwd,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                env=env,
                start_new_session=True,  # Independent of the RDC server process group
            )

            self._subprocesses[process_id] = process

            state.status = ProcessStatus.RUNNING
            state.pid = process.pid
            state.started_at = datetime.now()
            state.exit_code = None
            state.error = None
            self._repo.upsert(state)

            # Start monitoring thread
            monitor = threading.Thread(
                target=self._monitor_process,
                args=(process_id, process),
                daemon=True,
            )
            monitor.start()

            self._emit("started", process_id, state)

            # Auto-start VNC for web processes if configured
            if state.port and state.port < 10000:  # Likely a web server
                try:
                    from .vnc import get_vnc_manager
                    vnc_manager = get_vnc_manager()
                    # Check if auto-start is desired (can be configured later)
                    # For now, just make it available but don't auto-start
                    pass
                except Exception:
                    pass

        except Exception as e:
            state.status = ProcessStatus.FAILED
            state.error = str(e)
            self._repo.upsert(state)
            log_file.close()
            del self._log_files[process_id]
            raise

        return state

    def stop(self, process_id: str, force: bool = False) -> ProcessConfig:
        """Stop a running process (safely stops Docker containers without killing Docker Desktop)."""
        import subprocess as sp

        resolved_id, state = self._resolve_process(process_id)
        if not state or not resolved_id:
            raise ValueError(f"Process not found: {process_id}")
        process_id = resolved_id

        self._refresh_detached(state)
        if state.status != ProcessStatus.RUNNING:
            return state

        if process_id in self._subprocesses:
            self._stopping.add(process_id)

        sig = signal.SIGKILL if force else signal.SIGTERM
        killed = False

        # Try to kill via subprocess reference first (processes we spawned directly)
        process = self._subprocesses.get(process_id)
        if process:
            try:
                # Kill the entire process group
                os.killpg(os.getpgid(process.pid), sig)
                killed = True
            except ProcessLookupError:
                pass
            except Exception as e:
                state.error = str(e)

        # Check if this is an attached Docker container — stop the container, NEVER the Docker daemon
        docker_info = self._docker_containers.pop(process_id, None)
        if not docker_info and not killed and state.port and not state.pid:
            docker_info = self._find_docker_container_for_port(state.port)

        if docker_info and not killed:
            container_id = docker_info.get("container_id")
            docker_bin = self._docker_bin()
            if container_id and docker_bin:
                try:
                    docker_cmd = [docker_bin, "kill" if force else "stop", container_id]
                    res = sp.run(docker_cmd, capture_output=True, text=True, timeout=15)
                    if res.returncode == 0:
                        killed = True
                        logging.info(f"Stopped Docker container {container_id} for {process_id}")
                except Exception as e:
                    state.error = str(e)

        # If we have a host PID stored, verify it's not a Docker runtime proxy before signaling
        if state.pid and not killed:
            pid_cmd = ""
            try:
                ps_res = sp.run(["ps", "-p", str(state.pid), "-o", "comm="], capture_output=True, text=True, timeout=3)
                pid_cmd = ps_res.stdout.strip()
            except Exception:
                pass
            if not self._is_docker_proxy_command(pid_cmd):
                try:
                    os.killpg(os.getpgid(state.pid), sig)
                    killed = True
                except ProcessLookupError:
                    pass
                except Exception:
                    pass

        # Last resort: find and kill any process using our port (Docker-safe)
        if state.port and not killed:
            self._kill_port_process(state.port, sig)

        state.status = ProcessStatus.STOPPED
        state.pid = None
        state.error = None  # Clear any previous error
        self._repo.upsert(state)

        self._emit("stopped", process_id, state)

        return state

    def get_port_process_info(self, port: int) -> dict | None:
        """Get information about process or Docker container running on a port.

        Returns:
            Dict with pid, command, user info (and Docker container metadata when applicable)
            or None if port is free.
        """
        import subprocess as sp

        lsof_info: dict | None = None
        lsof_bin = self._lsof_bin()
        if lsof_bin:
            try:
                # Use lsof to find process info
                result = sp.run(
                    [lsof_bin, "-i", f":{port}", "-P", "-n"],
                    capture_output=True,
                    text=True,
                    timeout=5
                )
                if result.stdout.strip():
                    lines = result.stdout.strip().split('\n')
                    if len(lines) > 1:  # Skip header
                        # Prefer the LISTEN line (actual server) over clients/tunnels
                        data_lines = lines[1:]
                        chosen = next(
                            (l for l in data_lines if '(LISTEN)' in l),
                            data_lines[0]
                        )
                        # Parse lsof output: COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME
                        parts = chosen.split()
                        if len(parts) >= 3:
                            pid = int(parts[1])
                            full_cmd = parts[0]
                            # Isolate `ps` lookup so failures never discard lsof's listener match
                            try:
                                cmd_result = sp.run(
                                    ["ps", "-p", str(pid), "-o", "args="],
                                    capture_output=True,
                                    text=True,
                                    timeout=5
                                )
                                if cmd_result.returncode == 0 and cmd_result.stdout.strip():
                                    full_cmd = cmd_result.stdout.strip()
                            except Exception:
                                pass
                            lsof_info = {
                                "pid": pid,
                                "command": parts[0],
                                "full_command": full_cmd,
                                "user": parts[2] if len(parts) > 2 else "unknown",
                                "port": port,
                            }
            except Exception as e:
                logging.error(f"Error getting port process info via lsof: {e}")

        is_proxy = bool(
            lsof_info
            and (
                self._is_docker_proxy_command(lsof_info["command"])
                or self._is_docker_proxy_command(lsof_info["full_command"])
            )
        )

        # If lsof saw a Docker runtime proxy (e.g. com.docker.backend on macOS / docker-proxy on Linux)
        # or lsof returned nothing (e.g. root-owned proxy), inspect Docker containers publishing this port.
        if is_proxy or lsof_info is None:
            docker_info = self._find_docker_container_for_port(port)
            if docker_info:
                cname = docker_info["container_name"]
                image = docker_info.get("image") or ""
                return {
                    "pid": None,  # Do not expose/kill host Docker daemon PID
                    "proxy_pid": lsof_info["pid"] if lsof_info else None,
                    "command": f"docker:{cname}",
                    "full_command": f"docker container {cname}" + (f" ({image})" if image else ""),
                    "user": lsof_info["user"] if lsof_info else "docker",
                    "port": port,
                    "is_docker": True,
                    "docker_container_id": docker_info["container_id"],
                    "docker_container_name": cname,
                    "compose_project": docker_info.get("compose_project", ""),
                }

        if is_proxy and lsof_info:
            # Docker Desktop / OrbStack / Lima proxy is listening even if `docker ps` was unavailable
            return {
                **lsof_info,
                "pid": None,
                "proxy_pid": lsof_info["pid"],
                "is_docker": True,
            }

        if lsof_info:
            return lsof_info

        # Final fallback: TCP connect probe catches root-owned or VM-forwarded listeners invisible to lsof
        if self._is_port_accepting_connections(port):
            return {
                "pid": None,
                "command": "external",
                "full_command": f"Listening service on port {port}",
                "user": "unknown",
                "port": port,
                "is_external": True,
            }

        return None

    def attach_to_port(self, process_id: str, port: int) -> tuple[ProcessConfig | None, bool]:
        """Attach to an existing process or Docker container running on a port.

        Args:
            process_id: Our internal process ID to associate with
            port: Port the process is running on

        Returns:
            Tuple of (Updated ProcessConfig or None, verified: True if listener found on port)
        """
        self._last_attach_error = None
        resolved_id, state = self._resolve_process(process_id)
        if not state or not resolved_id:
            self._last_attach_error = f"Action '{process_id}' is not registered (click Sync to refresh actions)"
            logging.warning(f"Process {process_id} not found in our records (known: {list(self._processes.keys())})")
            return None, False
        process_id = resolved_id

        info = self.get_port_process_info(port)
        if not info:
            self._last_attach_error = f"No process or Docker container listening on port {port}"
            logging.warning(f"No process or container found listening on port {port}")
            return None, False

        is_docker_or_external = bool(info.get("is_docker") or info.get("is_external") or info.get("pid") is None)
        if not is_docker_or_external:
            # Verify the host PID is alive (PermissionError means alive but owned by another user)
            try:
                os.kill(info["pid"], 0)
            except ProcessLookupError:
                self._last_attach_error = f"PID {info['pid']} on port {port} exited before attach completed"
                logging.warning(f"PID {info['pid']} found on port {port} but process is no longer alive")
                return None, False
            except PermissionError:
                pass

        if info.get("is_docker") and info.get("docker_container_id"):
            self._docker_containers[process_id] = {
                "container_id": info["docker_container_id"],
                "container_name": info.get("docker_container_name", ""),
                "compose_project": info.get("compose_project", ""),
            }

        # Update state to track this external/Docker process
        state.pid = None if is_docker_or_external else info["pid"]
        state.port = port
        state.status = ProcessStatus.RUNNING
        state.started_at = datetime.now()
        state.error = None
        self._repo.upsert(state)

        target_desc = (
            f"Docker container {info.get('docker_container_name') or info.get('command')}"
            if info.get("is_docker")
            else (f"PID {info['pid']}" if info.get("pid") else "external listener")
        )
        logging.info(f"Attached to existing process: {process_id} -> {target_desc} on port {port}")
        self._emit("started", process_id, state)

        return state, True

    def attach_to_command(self, process_id: str) -> tuple[ProcessConfig | None, bool]:
        """Attach to an existing process by matching command + cwd.

        Searches running processes for one whose command line contains the
        action's command tokens and whose cwd matches the action's cwd.

        Returns:
            Tuple of (Updated ProcessConfig or None, verified: True if match found)
        """
        self._last_attach_error = None
        resolved_id, state = self._resolve_process(process_id)
        if not state or not resolved_id:
            self._last_attach_error = f"Action '{process_id}' is not registered (click Sync to refresh actions)"
            logging.warning(f"Process {process_id} not found")
            return None, False
        process_id = resolved_id

        if not state.command:
            self._last_attach_error = f"Action '{state.name}' has no command configured"
            return None, False

        info = self._find_process_by_command(state.command, state.cwd)
        if not info:
            self._last_attach_error = f"No running process found matching '{state.command}'"
            logging.warning(
                f"No running process found matching command={state.command!r} cwd={state.cwd!r}"
            )
            return None, False

        # Update state to track this external process
        state.pid = info["pid"]
        state.status = ProcessStatus.RUNNING
        state.started_at = datetime.now()
        self._repo.upsert(state)

        logging.info(
            f"Attached to process by command: {process_id} -> PID {info['pid']} "
            f"(matched: {info['full_command']!r})"
        )
        self._emit("started", process_id, state)
        return state, True

    def _find_process_by_command(
        self, command: str, cwd: str | None
    ) -> dict | None:
        """Find a running process matching the given command and cwd.

        Strategy:
        1. Extract key tokens from the command (e.g. 'uv run main.py' → ['uv', 'main.py'])
        2. List all processes with `ps aux`
        3. For candidates whose command line contains all key tokens,
           verify the cwd matches via /proc or lsof -d cwd
        """
        import subprocess as sp

        # Extract meaningful tokens — skip common wrappers/flags
        skip = {"run", "exec", "--reload", "--host", "--port", "--bind", "-m"}
        tokens = [t for t in command.split() if t not in skip and not t.startswith("-")]
        if not tokens:
            return None

        try:
            result = sp.run(
                ["ps", "axo", "pid,args"],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode != 0:
                return None

            candidates: list[tuple[int, str]] = []
            for line in result.stdout.strip().split("\n")[1:]:  # skip header
                line = line.strip()
                if not line:
                    continue
                parts = line.split(None, 1)
                if len(parts) < 2:
                    continue
                try:
                    pid = int(parts[0])
                except ValueError:
                    continue
                args = parts[1]

                # Skip our own server process
                if pid == os.getpid():
                    continue

                # All key tokens must appear in the command line
                if all(t in args for t in tokens):
                    candidates.append((pid, args))

            if not candidates:
                return None

            # If we have a cwd, verify candidates run in the right directory
            if cwd:
                cwd_resolved = str(Path(cwd).resolve())
                for pid, args in candidates:
                    proc_cwd = self._get_process_cwd(pid)
                    if proc_cwd and str(Path(proc_cwd).resolve()) == cwd_resolved:
                        # Verify alive
                        try:
                            os.kill(pid, 0)
                        except (ProcessLookupError, PermissionError):
                            continue
                        return {"pid": pid, "full_command": args}

            # No cwd match or no cwd — take the first alive candidate
            for pid, args in candidates:
                try:
                    os.kill(pid, 0)
                except (ProcessLookupError, PermissionError):
                    continue
                return {"pid": pid, "full_command": args}

            return None
        except Exception as e:
            logging.error(f"Error finding process by command: {e}")
            return None

    @staticmethod
    def _get_process_cwd(pid: int) -> str | None:
        """Get the current working directory of a process."""
        import subprocess as sp
        import sys

        try:
            if sys.platform == "darwin":
                # macOS: use lsof -d cwd
                result = sp.run(
                    ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
                    capture_output=True, text=True, timeout=5,
                )
                for line in result.stdout.split("\n"):
                    if line.startswith("n"):
                        return line[1:]
            else:
                # Linux: read /proc/<pid>/cwd symlink
                link = Path(f"/proc/{pid}/cwd")
                if link.exists():
                    return str(link.resolve())
        except Exception:
            pass
        return None

    def kill_port(self, port: int, force: bool = False) -> dict:
        """Kill any process using the given port.

        Args:
            port: Port number to free up
            force: If True, use SIGKILL instead of SIGTERM

        Returns:
            Dict with killed PIDs and success status
        """
        sig = signal.SIGKILL if force else signal.SIGTERM
        killed_pids = self._kill_port_process(port, sig)

        # Also update any of our tracked processes using this port
        for state in self._processes.values():
            if state.port == port and state.status == ProcessStatus.RUNNING:
                state.status = ProcessStatus.STOPPED
                state.pid = None
                self._repo.upsert(state)

        return {"port": port, "killed_pids": killed_pids, "success": len(killed_pids) > 0}

    def _kill_port_process(self, port: int, sig: int = signal.SIGTERM) -> list[int]:
        """Find and kill any process using the given port (stops Docker containers safely)."""
        import subprocess as sp
        killed_pids: list[int] = []

        # If a Docker container is publishing this port, stop the container instead of killing Docker Desktop
        docker_info = self._find_docker_container_for_port(port)
        docker_bin = self._docker_bin()
        if docker_info and docker_bin:
            try:
                docker_cmd = [docker_bin, "kill" if sig == signal.SIGKILL else "stop", docker_info["container_id"]]
                sp.run(docker_cmd, capture_output=True, text=True, timeout=15)
                return killed_pids
            except Exception:
                pass

        lsof_bin = self._lsof_bin()
        if not lsof_bin:
            return killed_pids

        try:
            # Use lsof to find LISTEN PIDs using this port
            result = sp.run(
                [lsof_bin, "-i", f":{port}", "-P", "-n"],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.stdout.strip():
                pids_to_kill = []
                for line in result.stdout.strip().split('\n')[1:]:
                    parts = line.split()
                    if len(parts) < 2:
                        continue
                    cmd_name = parts[0]
                    if self._is_docker_proxy_command(cmd_name):
                        # Never signal Docker Desktop / OrbStack / Lima runtime daemons
                        continue
                    try:
                        pid = int(parts[1])
                        if pid not in pids_to_kill:
                            pids_to_kill.append(pid)
                        # Also find child processes using pgrep
                        child_result = sp.run(
                            ["pgrep", "-P", str(pid)],
                            capture_output=True,
                            text=True,
                            timeout=5
                        )
                        if child_result.stdout.strip():
                            for child_pid_str in child_result.stdout.strip().split('\n'):
                                try:
                                    child_pid = int(child_pid_str.strip())
                                    if child_pid not in pids_to_kill:
                                        pids_to_kill.append(child_pid)
                                except ValueError:
                                    pass
                    except ValueError:
                        pass

                # Kill all found PIDs (children first, then parents)
                for pid in reversed(pids_to_kill):
                    try:
                        os.kill(pid, sig)
                        killed_pids.append(pid)
                    except (ProcessLookupError, PermissionError):
                        pass
        except Exception:
            pass

        return killed_pids

    def restart(self, process_id: str) -> ProcessConfig:
        """Restart a process."""
        self.stop(process_id)
        return self.start(process_id)

    def _monitor_process(self, process_id: str, process: subprocess.Popen):
        """Monitor a process and update state when it exits."""
        exit_code = process.wait()
        with self._monitor_lock:
            # A previous server or a replaced process must not update the new run.
            if self._subprocesses.get(process_id) is not process:
                return
            self._record_exit(process_id, exit_code)

    def _record_exit(self, process_id: str, exit_code: int):
        # Check if this was an intentional stop
        was_intentional_stop = process_id in self._stopping
        self._stopping.discard(process_id)

        # Close log file
        if process_id in self._log_files:
            try:
                log_file = self._log_files[process_id]
                log_file.write(f"\n\n=== Process exited with code {exit_code} at {datetime.now().isoformat()} ===\n")
                log_file.close()
            except Exception:
                pass
            del self._log_files[process_id]

        # Remove from subprocesses
        if process_id in self._subprocesses:
            del self._subprocesses[process_id]

        # Extract error message if failed (and not intentionally stopped)
        error_msg = None
        if exit_code != 0 and not was_intentional_stop:
            error_msg = self._extract_error(process_id)

        # Update state
        state = self._processes.get(process_id)
        if state:
            # If intentionally stopped, mark as stopped regardless of exit code
            if was_intentional_stop:
                state.status = ProcessStatus.STOPPED
                state.error = None
            else:
                state.status = ProcessStatus.FAILED if exit_code != 0 else ProcessStatus.STOPPED
                state.error = error_msg

            state.exit_code = exit_code
            state.pid = None
            self._repo.update_status(
                state.id,
                state.status.value,
                pid=state.pid,
                exit_code=state.exit_code,
                error=state.error,
            )

            self._emit("exited", process_id, exit_code, state)

    def _extract_error(self, process_id: str, lines: int = 30) -> str:
        """Extract error message from recent logs."""
        logs = self.get_logs(process_id, lines=lines)
        if not logs:
            return "Process exited with error"

        # Look for common error patterns
        error_lines = []
        for line in logs.split("\n"):
            line_lower = line.lower()
            if any(kw in line_lower for kw in ["error", "exception", "failed", "cannot", "unable", "traceback"]):
                error_lines.append(line)

        if error_lines:
            return "\n".join(error_lines[-10:])  # Last 10 error lines

        # Just return last few lines
        return "\n".join(logs.split("\n")[-10:])

    def get(self, process_id: str) -> Optional[ProcessConfig]:
        """Get a process by ID (case-insensitive fallback)."""
        _, state = self._resolve_process(process_id)
        if state:
            self._refresh_detached(state)
        return state

    def remove(self, process_id: str) -> None:
        """Remove a non-running process from tracking."""
        resolved_id, state = self._resolve_process(process_id)
        if state and resolved_id and state.status != ProcessStatus.RUNNING:
            self._processes.pop(resolved_id, None)
            self._docker_containers.pop(resolved_id, None)

    def list(self, project: Optional[str] = None) -> list[ProcessConfig]:
        """List all processes, optionally filtered by project."""
        processes = list(self._processes.values())
        if project:
            processes = [p for p in processes if p.project == project]
        for state in processes:
            self._refresh_detached(state)
        return processes

    def list_running(self) -> list[ProcessConfig]:
        """List only running processes."""
        return [p for p in self.list() if p.status == ProcessStatus.RUNNING]

    def get_logs(self, process_id: str, lines: int = 100) -> str:
        """Get recent log lines for a process (or attached Docker container)."""
        import subprocess as sp

        resolved_id, state = self._resolve_process(process_id)
        if not state or not resolved_id:
            return ""

        # If attached to a Docker container (no local subprocess log), read `docker logs`
        docker_info = self._docker_containers.get(resolved_id)
        if not docker_info and state.status == ProcessStatus.RUNNING and state.port and not state.pid:
            docker_info = self._find_docker_container_for_port(state.port)

        docker_bin = self._docker_bin()
        if docker_info and docker_bin and resolved_id not in self._subprocesses:
            try:
                res = sp.run(
                    [docker_bin, "logs", "--tail", str(lines), docker_info["container_id"]],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                combined = "\n".join(part for part in (res.stdout, res.stderr) if part)
                if combined.strip():
                    return combined
            except Exception:
                pass

        log_path = state.log_path()
        if not log_path.exists():
            return ""

        content = log_path.read_text()
        log_lines = content.split("\n")
        return "\n".join(log_lines[-lines:])

    def auto_detect(self, project: str, project_path: str) -> list[ProcessConfig]:
        """Auto-detect and register dev processes for a project.

        Uses PortManager to assign non-conflicting ports.
        """
        from .ports import get_port_manager

        detected = []
        path = Path(project_path)
        port_manager = get_port_manager()

        # Detect services first, then assign ports
        services_to_register = []

        # Check for frontend
        frontend_dirs = ["frontend", "client", "web", "ui"]
        for frontend_dir in frontend_dirs:
            frontend_path = path / frontend_dir
            if frontend_path.exists():
                result = detect_dev_command(str(frontend_path))
                if result:
                    base_cmd, default_port = result
                    services_to_register.append({
                        "name": "frontend",
                        "base_cmd": base_cmd,
                        "cwd": str(frontend_path),
                        "default_port": default_port,
                    })
                break

        # Check for backend
        backend_dirs = ["backend", "server", "api"]
        for backend_dir in backend_dirs:
            backend_path = path / backend_dir
            if backend_path.exists():
                result = detect_dev_command(str(backend_path))
                if result:
                    base_cmd, default_port = result
                    services_to_register.append({
                        "name": "backend",
                        "base_cmd": base_cmd,
                        "cwd": str(backend_path),
                        "default_port": default_port,
                    })
                break

        # Check root for single-app projects
        if not services_to_register:
            result = detect_dev_command(str(path))
            if result:
                base_cmd, default_port = result
                services_to_register.append({
                    "name": "app",
                    "base_cmd": base_cmd,
                    "cwd": str(path),
                    "default_port": default_port,
                })

        # Assign ports and register
        for svc in services_to_register:
            # Get or assign port
            port = port_manager.assign_port(
                project=project,
                service=svc["name"],
                preferred=svc["default_port"],
            )

            # Adjust command to use assigned port
            cmd = self._adjust_command_port(svc["base_cmd"], port)

            state = self.register(
                project=project,
                name=svc["name"],
                command=cmd,
                cwd=svc["cwd"],
                port=port,
            )
            detected.append(state)

        return detected

    def _adjust_command_port(self, cmd: str, port: int) -> str:
        """Adjust a dev command to use a specific port.

        Priority:
        1. ${PORT} placeholder - explicit, user-defined (from rdc.yml)
        2. Heuristics - fallback for discovered/imported projects
        """
        import re

        # First priority: explicit ${PORT} placeholder
        if "${PORT}" in cmd:
            return cmd.replace("${PORT}", str(port))

        # Strip any existing PORT= env prefixes to avoid stacking
        cmd = re.sub(r'^(PORT=\d+\s*)+', '', cmd).strip()

        # Fallback: heuristics for discovered commands
        # (kept simple - for imported projects without rdc.yml)

        # Makefile & Docker Compose commands: pass PORT via env so compose
        # "${PORT:-3000}:3000" and Makefile targets automatically honor it.
        if re.match(r"^(?:make|docker\s+compose|docker-compose)\b", cmd):
            return f"PORT={port} {cmd}"

        # npm/pnpm/yarn/bun wrappers do not identify the underlying framework. Preserve
        # the project script and pass the assigned port through the environment.
        if re.match(
            r"^(?:npm\s+(?:run\s+)?|pnpm\s+(?:run\s+)?|yarn\s+(?:run\s+)?|bun\s+(?:run\s+)?)(?:dev|start|serve|preview)\b",
            cmd,
        ):
            return f"PORT={port} {cmd}"

        # Direct tool invocations (word boundaries prevent false matches on target/service names)
        if re.search(r"\buvicorn\b", cmd):
            cmd = re.sub(r'--port[=\s]+\d+', '', cmd).strip()
            return f"{cmd} --port {port}"

        if re.search(r"\bvite\b", cmd):
            cmd = re.sub(r'--port[=\s]+\d+', '', cmd).strip()
            return f"{cmd} --port {port}"

        if re.search(r"\bnext\b", cmd):
            cmd = re.sub(r'(?:^|\s)-p[=\s]+\d+', '', cmd).strip()
            return f"{cmd} -p {port}"

        if re.search(r"\bflask\b", cmd):
            cmd = re.sub(r'--port[=\s]+\d+', '', cmd).strip()
            return f"{cmd} --port {port}"

        if re.search(r"\brunserver\b", cmd):
            host_match = re.search(r"\brunserver\s+([\d.]+):\d+\b", cmd)
            host_prefix = f"{host_match.group(1)}:" if host_match else ""
            cmd = re.sub(r'\brunserver(?:\s+(?:[\d.]+:)?\d+)?', 'runserver', cmd).strip()
            return f"{cmd} {host_prefix}{port}"

        # Generic fallback: PORT env var
        return f"PORT={port} {cmd}"

    def find_action(self, project: str, service: str) -> Optional[ProcessConfig]:
        """Look up a registered process by project + service name (case/space tolerant)."""
        canonical = f"{project}-{service}".lower().replace(" ", "-")
        if canonical in self._processes:
            return self._processes[canonical]
        proj_l = project.lower()
        svc_l = service.lower()
        for proc in self._processes.values():
            if proc.project.lower() == proj_l and proc.name.lower() == svc_l:
                return proc
        return None

    def update_port(self, project: str, service: str, new_port: Optional[int]) -> Optional[ProcessConfig]:
        """Update an action's port and rewrite any embedded port flag in its command."""
        state = self.find_action(project, service)
        if not state:
            return None
        old_port = state.port
        state.port = new_port
        if new_port and old_port != new_port:
            state.command = self._update_command_port(state.command, old_port, new_port)
        self._repo.upsert(state)
        return state

    def _update_command_port(self, cmd: str, old_port: Optional[int], new_port: int) -> str:
        """Update port in an existing command (handles --port=N, --port N, -p N, PORT=N, ${PORT})."""
        import re

        if "${PORT}" in cmd:
            return cmd

        updated = cmd
        if old_port:
            updated = re.sub(rf'--port[=\s]+{old_port}\b', f'--port {new_port}', updated)
            updated = re.sub(rf'-p[=\s]+{old_port}\b', f'-p {new_port}', updated)
            updated = re.sub(rf'\bPORT={old_port}\b', f'PORT={new_port}', updated)
            updated = re.sub(rf'(runserver\s+(?:[\d.]+:)?){old_port}\b', rf'\g<1>{new_port}', updated)
            if updated != cmd:
                return updated

        # If command embeds another explicit port flag, replace it cleanly
        if re.search(r'--port[=\s]+\d+\b', updated):
            return re.sub(r'--port[=\s]+\d+\b', f'--port {new_port}', updated)
        if re.search(r'(?:^|\s)-p[=\s]+\d+\b', updated):
            return re.sub(r'((?:^|\s)-p)[=\s]+\d+\b', rf'\1 {new_port}', updated)
        if re.search(r'\bPORT=\d+\b', updated):
            return re.sub(r'\bPORT=\d+\b', f'PORT={new_port}', updated)

        return self._adjust_command_port(updated, new_port)

    def shutdown(self):
        """Detach services on server exit. Only one-shot commands belong to this run."""
        # Serialize with exit callbacks before the lifespan closes SQLite. Children
        # keep their own log descriptors and the next server recovers the saved PIDs.
        with self._monitor_lock:
            for process_id in list(self._subprocesses):
                state = self._processes.get(process_id)
                if state and state.kind == ActionKind.COMMAND:
                    self.stop(process_id, force=True)
            self._subprocesses.clear()
            for log_file in self._log_files.values():
                log_file.close()
            self._log_files.clear()

    def stop_all(self):
        """Stop all running processes."""
        for process_id in list(self._subprocesses.keys()):
            try:
                self.stop(process_id, force=True)
            except Exception:
                pass


# Global process manager
_process_manager: Optional[ProcessManager] = None


def get_process_manager() -> ProcessManager:
    """Get the global process manager."""
    global _process_manager
    if _process_manager is None:
        _process_manager = ProcessManager()
    return _process_manager

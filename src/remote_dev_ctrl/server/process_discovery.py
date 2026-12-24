"""LLM-powered process discovery for projects."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Optional

from pydantic import BaseModel

from ..project_detection import detect_node_framework, detect_script_port
from ..llm import ollama_generate

logger = logging.getLogger(__name__)


class DiscoveredProcess(BaseModel):
    """A process discovered from project config."""
    name: str  # e.g., "frontend", "backend", "worker"
    command: str  # e.g., "npm run dev", "npm run worker:dev"
    description: str  # What this process does
    default_port: Optional[int] = None  # If it's a server
    cwd: Optional[str] = None  # Subdirectory if any
    kind: str = "service"  # "service" or "command"


class ProjectProcessConfig(BaseModel):
    """Process configuration for a project."""
    project: str
    processes: list[DiscoveredProcess]


def read_project_files(project_path: str) -> dict[str, str]:
    """Read relevant config files from a project."""
    path = Path(project_path)
    files = {}
    
    # Root level files
    for filename in ["package.json", "pyproject.toml", "Cargo.toml", "go.mod", "mix.exs", "requirements.txt", "Gemfile", "Makefile", "docker-compose.yml", "docker-compose.yaml", "rdc.yml", "rdc.yaml", ".rdc.yml", ".rdc.yaml", "adt.yml", "adt.yaml", ".adt.yml", ".adt.yaml"]:
        filepath = path / filename
        if filepath.exists():
            try:
                files[filename] = filepath.read_text()[:5000]
            except Exception:
                pass
    
    # Check subdirectories
    for subdir in ["frontend", "backend", "client", "server", "api", "web", "app", "worker", "workers"]:
        subpath = path / subdir
        if subpath.exists() and subpath.is_dir():
            for filename in ["package.json", "pyproject.toml", "Cargo.toml", "go.mod", "Makefile"]:
                filepath = subpath / filename
                if filepath.exists():
                    try:
                        files[f"{subdir}/{filename}"] = filepath.read_text()[:3000]
                    except Exception:
                        pass

    # Check common monorepo parent directories (apps/*, packages/*, services/*)
    for parent_dir in ["apps", "packages", "services"]:
        parent_path = path / parent_dir
        if parent_path.exists() and parent_path.is_dir():
            try:
                for child in sorted(parent_path.iterdir()):
                    if not child.is_dir() or child.name.startswith("."):
                        continue
                    for filename in ["package.json", "pyproject.toml"]:
                        filepath = child / filename
                        if filepath.exists():
                            try:
                                files[f"{parent_dir}/{child.name}/{filename}"] = filepath.read_text()[:3000]
                            except Exception:
                                pass
            except Exception:
                pass
    
    # Check 1-level subdirectories for Elixir/Phoenix (mix.exs) in custom-named app folders (e.g. swim_tracker/)
    _skip_dirs = {"node_modules", "venv", ".venv", "__pycache__", "dist", "build", "target", "_build", "deps", "docs", "tests", "test", "scripts"}
    try:
        for child in sorted(path.iterdir()):
            if not child.is_dir() or child.name.startswith(".") or child.name in _skip_dirs:
                continue
            mix_file = child / "mix.exs"
            if mix_file.exists():
                try:
                    files[f"{child.name}/mix.exs"] = mix_file.read_text()[:3000]
                except Exception:
                    pass
    except Exception:
        pass

    return files


def _validate_config_processes(
    raw_processes: list[DiscoveredProcess],
    project_path: Path,
    config_path: Path,
) -> list[DiscoveredProcess]:
    """Filter out invalid/stale entries (empty commands or non-existent cwd directories)."""
    valid: list[DiscoveredProcess] = []
    for proc in raw_processes:
        if not (proc.command or "").strip():
            logger.warning(
                "Skipping action '%s' from %s: empty command",
                proc.name,
                config_path,
            )
            continue
        if proc.cwd:
            resolved_cwd = Path(proc.cwd) if Path(proc.cwd).is_absolute() else (project_path / proc.cwd)
            if not resolved_cwd.is_dir():
                logger.warning(
                    "Skipping action '%s' from %s: cwd '%s' does not exist (%s)",
                    proc.name,
                    config_path,
                    proc.cwd,
                    resolved_cwd,
                )
                continue
        valid.append(proc)
    return valid


def load_adt_config(
    project_path: str,
    project_name: str | None = None,
    *,
    skip_scaffold_defaults: bool = False,
) -> list[DiscoveredProcess] | None:
    """Load processes/actions from centralized ~/.rdc/projects/<name>.yaml or repo-local rdc.yaml.

    Priority:
      1. Centralized config: ~/.rdc/projects/<project_name>.yaml (keeps repos clean)
      2. Repo-local opt-in config: rdc.yml / rdc.yaml / .rdc.yml / adt.yml inside project_path

    Supports three config formats:
    1. ``actions:`` array — new format with ``kind`` per entry (service/command)
    2. ``processes:`` array — legacy format, all entries become kind=service
    3. ``dev:`` flat section — single dev server shorthand

    Entries with empty commands or non-existent ``cwd`` directories are skipped
    with a warning; if no valid entries remain, returns ``None`` so live discovery
    can take over.
    """
    from .config import project_config_path

    path = Path(project_path)
    candidate_paths: list[Path] = []
    lookup_name = (project_name or path.name or "").strip()
    if lookup_name:
        candidate_paths.append(project_config_path(lookup_name))
    for config_name in ["rdc.yml", "rdc.yaml", ".rdc.yml", ".rdc.yaml", "adt.yml", "adt.yaml", ".adt.yml", ".adt.yaml"]:
        candidate_paths.append(path / config_name)

    for config_path in candidate_paths:
        if config_path.exists():
            try:
                import yaml
                config = yaml.safe_load(config_path.read_text())

                if not isinstance(config, dict):
                    continue

                if skip_scaffold_defaults and config.get("generated_by") == "scaffold":
                    logger.info(
                        "Skipping scaffold-generated config %s during forced rediscovery",
                        config_path,
                    )
                    continue

                raw_processes: list[DiscoveredProcess] = []

                # Format 1: actions array (new — supports kind)
                if "actions" in config and isinstance(config["actions"], list):
                    for entry in config["actions"]:
                        if not isinstance(entry, dict):
                            continue
                        kind = entry.get("kind", "service")
                        if kind not in ("service", "command"):
                            continue  # skip unknown kinds (e.g. future workflow)
                        raw_processes.append(DiscoveredProcess(
                            name=entry.get("name", "unnamed"),
                            command=entry.get("command", ""),
                            description=entry.get("description", ""),
                            default_port=entry.get("port"),
                            cwd=entry.get("cwd"),
                            kind=kind,
                        ))

                # Format 2: explicit processes array (legacy — all service)
                elif "processes" in config and isinstance(config["processes"], list):
                    for proc in config["processes"]:
                        if not isinstance(proc, dict):
                            continue
                        raw_processes.append(DiscoveredProcess(
                            name=proc.get("name", "unnamed"),
                            command=proc.get("command", ""),
                            description=proc.get("description", ""),
                            default_port=proc.get("port"),
                            cwd=proc.get("cwd"),
                            kind="service",
                        ))

                # Format 3: flat dev section (e.g. dev: {command: ..., port: ...})
                elif "dev" in config and isinstance(config["dev"], dict):
                    dev = config["dev"]
                    if dev.get("command"):
                        dev_name = config.get("name", "dev")
                        raw_processes.append(DiscoveredProcess(
                            name=dev_name,
                            command=dev["command"],
                            description=config.get("description", f"Dev server for {dev_name}"),
                            default_port=dev.get("port"),
                            cwd=dev.get("cwd"),
                            kind="service",
                        ))

                processes = _validate_config_processes(raw_processes, path, config_path)
                if processes:
                    print(f"Loaded {len(processes)} actions from {config_path}")
                    return processes
                if raw_processes:
                    logger.warning(
                        "All %d action(s) in %s were invalid; falling back to live discovery",
                        len(raw_processes),
                        config_path,
                    )
            except Exception as e:
                print(f"Failed to load {config_path}: {e}")

    return None


def analyze_with_llm(project_name: str, files: dict[str, str]) -> list[DiscoveredProcess]:
    """Use LLM to analyze project files and discover processes."""
    
    prompt = f"""Analyze this project's configuration files and identify ONLY the long-running dev processes.

Project: {project_name}

Files:
"""
    for filename, content in files.items():
        prompt += f"\n--- {filename} ---\n{content}\n"
    
    prompt += """

Identify ONLY long-running dev processes (servers, workers, watchers). For each, provide:
1. name: A short unique name (e.g., "frontend", "backend", "worker", "api")
2. command: The npm/python command (e.g., "npm run dev", "npm run worker:dev")
3. description: Brief description
4. default_port: Port number if it's a web server, or null for workers
5. cwd: The subdirectory to run the command from. IMPORTANT: If a package.json or pyproject.toml is in a subdirectory (e.g., frontend/package.json), set cwd to that subdirectory name (e.g., "frontend"). Use null only if running from project root.

EXCLUDE these types of scripts:
- Build scripts (build, compile, bundle)
- Test scripts (test, jest, mocha, cypress)
- Lint/format scripts (lint, eslint, prettier, format)
- One-time scripts (seed, migrate, generate, install, clean)
- Type checking (typecheck, tsc)

INCLUDE only:
- Dev servers (dev, start, serve)
- Workers (worker, worker:dev, queue)
- Watch processes (watch, but only if it's a server)

CRITICAL: Look at the file paths! If you see "frontend/package.json", the cwd should be "frontend".

Return ONLY a valid JSON array with NO duplicates:
[
  {"name": "...", "command": "...", "description": "...", "default_port": ..., "cwd": ...}
]
"""

    try:
        response = ollama_generate(prompt)
        if not response:
            return []

        # Extract JSON from response
        response = response.strip()
        
        # Find JSON array in response
        start = response.find('[')
        end = response.rfind(']') + 1
        
        if start >= 0 and end > start:
            json_str = response[start:end]
            data = json.loads(json_str)
            
            processes = [DiscoveredProcess(**p) for p in data]
            return deduplicate_processes(processes)
    except Exception as e:
        print(f"LLM analysis failed: {e}")
    
    return []


def deduplicate_processes(processes: list[DiscoveredProcess]) -> list[DiscoveredProcess]:
    """Remove duplicate processes - only remove obvious duplicates."""
    seen_names = set()
    seen_commands = set()
    unique = []
    
    # Sort by specificity - prefer processes with specific commands
    def specificity(p):
        score = 0
        if p.default_port:
            score += 5
        if p.cwd:
            score += 3
        # Prefer direct commands over npm wrappers
        if 'uvicorn' in p.command:
            score += 2
        if 'npx' in p.command:
            score += 2
        return score
    
    processes = sorted(processes, key=specificity, reverse=True)
    
    for p in processes:
        name = p.name.lower().strip()
        cmd = p.command.lower().strip()
        
        # Skip if exact same name
        if name in seen_names:
            continue
        
        # Skip if exact same command (normalized)
        cmd_normalized = cmd.replace('npm run ', '').replace('npx ', '')
        if cmd_normalized in seen_commands:
            continue
        
        # Skip obvious non-dev scripts that slipped through as services
        if p.kind == "service":
            skip_patterns = ['test', 'lint', 'build', 'seed', 'migrate', 'generate', 'typecheck', 'format', 'clean']
            if any(pattern in name for pattern in skip_patterns):
                continue
            # Ignore CLI flags like `docker compose up --build` when checking command tokens
            cmd_without_flags = re.sub(r'--?[a-z0-9_-]+', '', cmd)
            if any(re.search(rf'\b{pattern}\b', cmd_without_flags) for pattern in skip_patterns):
                continue
        
        # Skip if name is just a tool name that's redundant with another entry
        # e.g., "uvicorn" when we already have "api" or "backend"
        redundant_tool_names = ['uvicorn', 'vite', 'next', 'node', 'python']
        if name in redundant_tool_names and len(unique) > 0:
            # Check if we already have a backend/api/frontend that covers this
            dominated = False
            for existing in unique:
                existing_name = existing.name.lower()
                # If existing is a semantic name and uses same tool, skip the tool-named one
                if existing_name in ['api', 'backend', 'server'] and 'uvicorn' in name:
                    dominated = True
                if existing_name in ['frontend', 'client', 'web'] and name in ['vite', 'next']:
                    dominated = True
            if dominated:
                continue
        
        seen_names.add(name)
        seen_commands.add(cmd_normalized)
        unique.append(p)
    
    return unique


def _node_process_from_package(
    *,
    name: str,
    scripts: dict,
    dependencies: dict,
    cwd: str | None = None,
) -> DiscoveredProcess | None:
    """Infer the primary Node dev process from package metadata."""
    for script_name in ["dev", "start", "serve"]:
        if script_name not in scripts:
            continue

        script_cmd = str(scripts[script_name])
        framework = detect_node_framework(
            project_path=None,
            pkg={"dependencies": dependencies},
            script=script_cmd,
        )
        default_port = detect_script_port(
            script_cmd,
            framework.default_port if framework else 3000,
        )

        description = (
            f"{name.title()} server"
            if name != "app"
            else f"Main application ({script_name})"
        )
        return DiscoveredProcess(
            name=name,
            command=f"npm run {script_name}",
            description=description,
            default_port=default_port,
            cwd=cwd,
        )

    return None


def _detect_compose_app_port(compose_text: str, default: int = 3000) -> int:
    """Extract the first non-database host/container port from docker-compose.yml."""
    db_ports = {5432, 3306, 6379, 27017, 9200}
    # Match patterns like "${PORT:-3000}:3000", "3000:3000", "8000:8000"
    for match in re.finditer(r'(?:\$\{[^:}]+:-(\d+)\}|"?(\d+)):(\d+)', compose_text):
        port = int(match.group(1) or match.group(2) or match.group(3))
        if port not in db_ports:
            return port
    return default


def _parse_makefile_targets_from_text(makefile_text: str) -> set[str]:
    targets: set[str] = set()
    for line in makefile_text.splitlines():
        match = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)\s*:(?!=)", line)
        if match and not match.group(1).startswith("."):
            targets.add(match.group(1))
    return targets


def analyze_with_heuristics(project_path: str, files: dict[str, str]) -> list[DiscoveredProcess]:
    """Fallback heuristic-based discovery without LLM."""
    processes = []
    path = Path(project_path)

    compose_text = files.get("docker-compose.yml") or files.get("docker-compose.yaml") or ""
    makefile_text = files.get("Makefile") or ""
    makefile_targets = _parse_makefile_targets_from_text(makefile_text) if makefile_text else set()
    has_docker_makefile_dev = bool(
        compose_text and "dev" in makefile_targets and "docker" in makefile_text.lower()
    )

    # Check Makefile + Docker Compose dev workflow first when Makefile drives docker compose
    if has_docker_makefile_dev:
        fallback_port = 3000 if "package.json" in files else 8000
        docker_port = _detect_compose_app_port(compose_text, default=fallback_port)
        processes.append(DiscoveredProcess(
            name="dev",
            command="PORT=${PORT} make dev",
            description="Dev server (Docker / Makefile)",
            default_port=docker_port,
            kind="service",
        ))
        for target_name, desc in (
            ("db-migrate", "Run database migrations"),
            ("db-seed", "Seed database"),
        ):
            if target_name in makefile_targets:
                processes.append(DiscoveredProcess(
                    name=target_name,
                    command=f"make {target_name}",
                    description=desc,
                    kind="command",
                ))

    # Check root package.json (skip duplicate root app server if Makefile+Docker already handles dev)
    if "package.json" in files:
        try:
            pkg = json.loads(files["package.json"])
            scripts = pkg.get("scripts", {})
            dependencies = {
                **pkg.get("dependencies", {}),
                **pkg.get("devDependencies", {}),
            }

            if not has_docker_makefile_dev:
                node_process = _node_process_from_package(
                    name="app",
                    scripts=scripts,
                    dependencies=dependencies,
                )
                if node_process:
                    processes.append(node_process)

            # Look for worker scripts
            for script_name, script_cmd in scripts.items():
                if "worker" in script_name.lower():
                    processes.append(DiscoveredProcess(
                        name=script_name.replace(":", "-"),
                        command=f"npm run {script_name}",
                        description=f"Worker process",
                    ))
        except json.JSONDecodeError:
            pass

    # Check root Python servers (FastAPI / Django) when no root server was discovered yet
    if not processes:
        if (path / "manage.py").is_file():
            dj_cmd = (
                "uv run python manage.py runserver 0.0.0.0:${PORT}"
                if "pyproject.toml" in files
                else "python manage.py runserver 0.0.0.0:${PORT}"
            )
            processes.append(DiscoveredProcess(
                name="server",
                command=dj_cmd,
                description="Django dev server",
                default_port=8000,
                kind="service",
            ))
        elif "pyproject.toml" in files and (
            (path / "app" / "main.py").is_file() or (path / "main.py").is_file()
        ):
            target_mod = "app.main:app" if (path / "app" / "main.py").is_file() else "main:app"
            processes.append(DiscoveredProcess(
                name="server",
                command=f"uv run uvicorn {target_mod} --reload --port ${{PORT}}",
                description="API server",
                default_port=8000,
                kind="service",
            ))

    # Check subdirectories
    for subdir in ["frontend", "backend", "client", "server", "api", "web", "app", "worker", "workers"]:
        pkg_key = f"{subdir}/package.json"
        if pkg_key in files:
            try:
                pkg = json.loads(files[pkg_key])
                scripts = pkg.get("scripts", {})
                dependencies = {
                    **pkg.get("dependencies", {}),
                    **pkg.get("devDependencies", {}),
                }

                node_process = _node_process_from_package(
                    name=subdir,
                    scripts=scripts,
                    dependencies=dependencies,
                    cwd=subdir,
                )
                if node_process:
                    processes.append(node_process)

                # Check for worker scripts in subdirs
                for script_name in scripts:
                    if "worker" in script_name.lower():
                        processes.append(DiscoveredProcess(
                            name=f"{subdir}-{script_name.replace(':', '-')}",
                            command=f"npm run {script_name}",
                            description=f"Worker in {subdir}",
                            cwd=subdir,
                        ))
            except json.JSONDecodeError:
                pass

        # Check for Python
        pyproject_key = f"{subdir}/pyproject.toml"
        if pyproject_key in files or (path / subdir / "main.py").exists():
            # Skip app/main.py when root pyproject.toml already registered it as root server
            if subdir == "app" and any(p.name == "server" and not p.cwd for p in processes):
                continue
            port = 8000 if subdir in ["backend", "server", "api"] else 8080
            processes.append(DiscoveredProcess(
                name=subdir,
                command="uvicorn main:app --reload",
                description=f"{subdir.title()} API server",
                default_port=port,
                cwd=subdir,
            ))

    # Check Elixir/Phoenix projects (root mix.exs or 1-level subdir mix.exs)
    for key, content in files.items():
        if key == "mix.exs" or key.endswith("/mix.exs"):
            if ":phoenix" in content:
                mix_cwd = key[:-len("/mix.exs")] if key.endswith("/mix.exs") else None
                processes.append(DiscoveredProcess(
                    name="server",
                    command="PORT=${PORT} mix phx.server",
                    description="Phoenix server",
                    default_port=4000,
                    cwd=mix_cwd,
                    kind="service",
                ))

    # Fallback: standalone Makefile dev target or docker-compose.yml when nothing else matched
    if not processes:
        if "dev" in makefile_targets:
            port = _detect_compose_app_port(compose_text, default=3000) if compose_text else 3000
            processes.append(DiscoveredProcess(
                name="dev",
                command="PORT=${PORT} make dev",
                description="Dev server (Makefile)",
                default_port=port,
                kind="service",
            ))
        elif compose_text:
            port = _detect_compose_app_port(compose_text, default=3000)
            processes.append(DiscoveredProcess(
                name="dev",
                command="PORT=${PORT} docker compose up --build",
                description="Docker Compose dev stack",
                default_port=port,
                kind="service",
            ))

    return processes


def detect_stack(project_path: str) -> dict:
    """Detect project stack, test framework, and directory layout using heuristics.

    Returns dict with keys: stack, test_command, source_dir, test_dir.
    """
    files = read_project_files(project_path)
    path = Path(project_path)

    stack: list[str] = []
    test_command: str | None = None
    source_dir: str | None = None
    test_dir: str | None = None

    # --- Parse package.json ---
    if "package.json" in files:
        try:
            pkg = json.loads(files["package.json"])
            all_deps = {
                **pkg.get("dependencies", {}),
                **pkg.get("devDependencies", {}),
            }
            dep_map = {
                "react": "react",
                "vue": "vue",
                "next": "next",
                "nuxt": "nuxt",
                "vite": "vite",
                "tailwindcss": "tailwind",
                "express": "express",
                "fastify": "fastify",
                "svelte": "svelte",
                "@angular/core": "angular",
                "typescript": "typescript",
            }
            for dep_key, label in dep_map.items():
                if dep_key in all_deps:
                    stack.append(label)

            # Test framework from deps
            test_dep_map = {
                "jest": "jest",
                "vitest": "vitest",
                "mocha": "mocha",
                "cypress": "cypress",
                "playwright": "playwright",
            }
            for dep_key, label in test_dep_map.items():
                if dep_key in all_deps and not test_command:
                    test_command = f"npx {label}"

            # Test command from scripts
            scripts = pkg.get("scripts", {})
            if "test" in scripts and not test_command:
                test_command = "npm test"
        except json.JSONDecodeError:
            pass

    # --- Parse pyproject.toml ---
    if "pyproject.toml" in files:
        content = files["pyproject.toml"]
        stack.append("python")
        lower = content.lower()
        py_dep_map = {
            "fastapi": "fastapi",
            "django": "django",
            "flask": "flask",
            "sqlalchemy": "sqlalchemy",
            "celery": "celery",
            "pydantic": "pydantic",
        }
        for dep_key, label in py_dep_map.items():
            if dep_key in lower:
                stack.append(label)
        if "pytest" in lower:
            if not test_command:
                test_command = "pytest"

    # --- requirements.txt fallback (Python without pyproject.toml) ---
    if "requirements.txt" in files and "python" not in stack:
        stack.append("python")
        lower = files["requirements.txt"].lower()
        for dep_key, label in {"fastapi": "fastapi", "django": "django", "flask": "flask"}.items():
            if dep_key in lower:
                stack.append(label)
        if "pytest" in lower and not test_command:
            test_command = "pytest"

    # --- Cargo.toml (Rust) ---
    if "Cargo.toml" in files:
        stack.append("rust")
        if not test_command:
            test_command = "cargo test"

    # --- go.mod (Go) ---
    if "go.mod" in files:
        stack.append("go")
        if not test_command:
            test_command = "go test ./..."

    # --- Gemfile (Ruby) ---
    if "Gemfile" in files:
        stack.append("ruby")
        lower = files["Gemfile"].lower()
        if "rails" in lower:
            stack.append("rails")
        if "rspec" in lower and not test_command:
            test_command = "bundle exec rspec"

    # --- Docker ---
    if (path / "Dockerfile").exists() or "docker-compose.yml" in files or "docker-compose.yaml" in files:
        stack.append("docker")

    # --- Detect source and test dirs ---
    for candidate in ["src", "lib", "app"]:
        if (path / candidate).is_dir():
            source_dir = candidate
            break

    for candidate in ["tests", "test", "__tests__"]:
        if (path / candidate).is_dir():
            test_dir = candidate
            break

    # Deduplicate stack preserving order
    seen: set[str] = set()
    unique_stack: list[str] = []
    for s in stack:
        if s not in seen:
            seen.add(s)
            unique_stack.append(s)

    return {
        "stack": unique_stack,
        "test_command": test_command,
        "source_dir": source_dir,
        "test_dir": test_dir,
    }


def discover_processes(
    project_name: str,
    project_path: str,
    use_llm: bool = True,
    *,
    ignore_config: bool = False,
    skip_scaffold_defaults: bool = False,
) -> list[DiscoveredProcess]:
    """Discover all runnable processes for a project.
    
    Priority:
    1. rdc.yml config file (explicit, user-defined) — unless ``ignore_config=True``
    2. LLM analysis (smart discovery)
    3. Heuristics (fallback, merged with LLM results)
    
    Args:
        project_name: Name of the project
        project_path: Path to project root
        use_llm: Whether to use LLM for smart discovery (falls back to heuristics if fails)
        ignore_config: Skip centralized and repo-local YAML configs altogether
        skip_scaffold_defaults: Skip YAML configs marked ``generated_by: scaffold``
    
    Returns:
        List of discovered processes
    """
    # First priority: check for centralized ~/.rdc/projects/<name>.yaml or repo-local rdc.yml
    if not ignore_config:
        rdc_processes = load_adt_config(
            project_path,
            project_name=project_name,
            skip_scaffold_defaults=skip_scaffold_defaults,
        )
        if rdc_processes:
            return rdc_processes
    
    # Second priority: LLM + heuristics discovery
    files = read_project_files(project_path)
    
    if not files:
        return []
    
    processes = []
    
    if use_llm:
        processes = analyze_with_llm(project_name, files)
    
    # Always run heuristics to catch anything LLM might have missed
    heuristic_processes = analyze_with_heuristics(project_path, files)
    
    # Merge: add heuristic results that aren't already in LLM results
    llm_names = {p.name.lower() for p in processes}
    llm_cwds = {p.cwd for p in processes if p.cwd}
    
    for hp in heuristic_processes:
        # Add if name not already found and cwd not already covered
        if hp.name.lower() not in llm_names and (not hp.cwd or hp.cwd not in llm_cwds):
            processes.append(hp)
    
    deduped = deduplicate_processes(processes)
    return _validate_config_processes(deduped, Path(project_path), Path(project_path))

"""Tests for project scaffolding, action discovery, config validation, and Make/Docker port control."""

import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from remote_dev_ctrl.scaffold import (
    create_docker_files,
    create_project,
    create_rdc_yaml,
)
from remote_dev_ctrl.server.process_discovery import (
    discover_processes,
    load_adt_config,
)
from remote_dev_ctrl.server.processes import ProcessManager


# ---------------------------------------------------------------------------
# 1. scaffold.py: create_rdc_yaml & create_docker_files
# ---------------------------------------------------------------------------


def test_scaffold_nextjs_docker_makefile_emits_modern_actions_without_stale_frontend(
    monkeypatch, tmp_path
):
    rdc_home = tmp_path / "rdc_home"
    monkeypatch.setenv("RDC_HOME", str(rdc_home))

    proj_dir = tmp_path / "Youth-Soccer-intel"
    proj_dir.mkdir()
    (proj_dir / "docker-compose.yml").write_text(
        'services:\n  web:\n    ports:\n      - "${PORT:-3000}:3000"\n'
    )
    (proj_dir / "Makefile").write_text(
        ".PHONY: dev db-migrate db-seed\n"
        "dev:\n\tdocker compose up --build\n"
        "db-migrate:\n\tdocker compose exec web npx prisma migrate deploy\n"
        "db-seed:\n\tdocker compose exec web npx prisma db seed\n"
    )

    cfg_path = Path(
        create_rdc_yaml(
            proj_dir,
            "Youth-Soccer-intel",
            {
                "type": "fullstack",
                "stack": {"backend": "none", "frontend": "nextjs"},
                "deployment": "docker",
            },
        )
    )
    data = yaml.safe_load(cfg_path.read_text())

    assert "processes" not in data
    assert data["generated_by"] == "scaffold"
    by_name = {a["name"]: a for a in data["actions"]}
    assert "frontend" not in by_name
    assert by_name["dev"]["kind"] == "service"
    assert by_name["dev"]["command"] == "PORT=${PORT} make dev"
    assert by_name["dev"]["port"] == 3000
    assert "cwd" not in by_name["dev"]
    assert by_name["db-migrate"]["kind"] == "command"
    assert by_name["db-migrate"]["command"] == "make db-migrate"
    assert by_name["db-seed"]["kind"] == "command"
    assert by_name["db-seed"]["command"] == "make db-seed"


def test_scaffold_docker_without_makefile_uses_docker_compose_up(monkeypatch, tmp_path):
    monkeypatch.setenv("RDC_HOME", str(tmp_path / "rdc_home"))
    proj_dir = tmp_path / "docker-next"
    proj_dir.mkdir()
    create_docker_files(
        proj_dir,
        "docker-next",
        {"type": "fullstack", "stack": {"backend": "none", "frontend": "nextjs"}},
    )
    compose = (proj_dir / "docker-compose.yml").read_text()
    assert '"${PORT:-3000}:3000"' in compose
    assert '"${PGPORT:-5432}:5432"' in compose

    cfg_path = Path(
        create_rdc_yaml(
            proj_dir,
            "docker-next",
            {
                "type": "fullstack",
                "stack": {"backend": "none", "frontend": "nextjs"},
                "deployment": "docker",
            },
        )
    )
    data = yaml.safe_load(cfg_path.read_text())
    assert data["actions"] == [
        {
            "name": "dev",
            "kind": "service",
            "command": "PORT=${PORT} docker compose up --build",
            "description": "docker-next Docker Compose dev stack",
            "port": 3000,
        }
    ]


def test_scaffold_nextjs_frontend_non_docker_uses_port_3000_and_npm(monkeypatch, tmp_path):
    monkeypatch.setenv("RDC_HOME", str(tmp_path / "rdc_home"))
    proj_dir = tmp_path / "next-site"
    proj_dir.mkdir()
    (proj_dir / "package.json").write_text(
        json.dumps({"name": "next-site", "scripts": {"dev": "next dev"}, "dependencies": {"next": "^15.0.0"}})
    )
    (proj_dir / "package-lock.json").write_text("{}")

    cfg_path = Path(
        create_rdc_yaml(
            proj_dir,
            "next-site",
            {"type": "frontend", "stack": {"frontend": "nextjs"}, "deployment": "vercel"},
        )
    )
    data = yaml.safe_load(cfg_path.read_text())
    assert len(data["actions"]) == 1
    action = data["actions"][0]
    assert action["name"] == "dev"
    assert action["kind"] == "service"
    assert action["command"] == "PORT=${PORT} npm run dev"
    assert action["port"] == 3000
    assert "cwd" not in action


def test_scaffold_django_backend_emits_runserver_with_port_placeholder(monkeypatch, tmp_path):
    monkeypatch.setenv("RDC_HOME", str(tmp_path / "rdc_home"))
    proj_dir = tmp_path / "dj-app"
    proj_dir.mkdir()
    (proj_dir / "pyproject.toml").write_text('[project]\nname = "dj-app"\n')

    cfg_path = Path(
        create_rdc_yaml(
            proj_dir,
            "dj-app",
            {"type": "backend", "stack": {"backend": "django"}, "deployment": "none"},
        )
    )
    data = yaml.safe_load(cfg_path.read_text())
    assert data["actions"][0]["name"] == "server"
    assert data["actions"][0]["kind"] == "service"
    assert data["actions"][0]["command"] == "uv run python manage.py runserver 0.0.0.0:${PORT}"
    assert data["actions"][0]["port"] == 8000


def test_create_project_fullstack_fastapi_react_emits_actions_and_parameterized_compose(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("RDC_HOME", str(tmp_path / "rdc_home"))
    proj_dir = tmp_path / "fs-app"

    create_project(
        proj_dir,
        "fs-app",
        {
            "type": "fullstack",
            "stack": {"backend": "fastapi", "frontend": "react"},
            "database": "postgres",
            "deployment": "docker",
            "description": "Fullstack app",
        },
        register=False,
        install_deps=False,
    )

    compose = (proj_dir / "docker-compose.yml").read_text()
    assert '"${PORT:-8000}:8000"' in compose
    assert '"${PGPORT:-5432}:5432"' in compose

    makefile = (proj_dir / "Makefile").read_text()
    assert "--port $${PORT:-8000}" in makefile

    cfg_path = tmp_path / "rdc_home" / "projects" / "fs-app.yaml"
    data = yaml.safe_load(cfg_path.read_text())
    by_name = {a["name"]: a for a in data["actions"]}
    assert by_name["server"]["command"] == "uv run uvicorn app.main:app --reload --port ${PORT}"
    assert by_name["server"]["port"] == 8000
    assert by_name["frontend"]["command"] == "PORT=${PORT} pnpm dev"
    assert by_name["frontend"]["port"] == 5173
    assert by_name["frontend"]["cwd"] == "frontend"
    assert by_name["test"]["kind"] == "command"
    assert by_name["lint"]["kind"] == "command"


# ---------------------------------------------------------------------------
# 2. process_discovery.py: validation, logging fix, heuristics
# ---------------------------------------------------------------------------


def test_load_adt_config_skips_missing_cwd_and_falls_back_to_live_discovery(
    monkeypatch, tmp_path, capsys
):
    rdc_home = tmp_path / "rdc_home"
    monkeypatch.setenv("RDC_HOME", str(rdc_home))

    proj_dir = tmp_path / "Youth-Soccer-intel"
    proj_dir.mkdir()
    (proj_dir / "docker-compose.yml").write_text(
        'services:\n  web:\n    ports:\n      - "${PORT:-3000}:3000"\n'
    )
    (proj_dir / "Makefile").write_text(
        "dev:\n\tdocker compose up --build\n"
        "db-migrate:\n\tdocker compose exec web npm run migrate\n"
        "db-seed:\n\tdocker compose exec web npm run seed\n"
    )

    # Write stale legacy scaffold config pointing at non-existent frontend/
    cfg_file = rdc_home / "projects" / "Youth-Soccer-intel.yaml"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text(
        "processes:\n"
        "  - name: frontend\n"
        "    command: pnpm dev\n"
        "    port: 5173\n"
        "    cwd: frontend\n"
    )

    # load_adt_config must reject the invalid cwd and return None
    assert load_adt_config(str(proj_dir), project_name="Youth-Soccer-intel") is None

    # discover_processes must therefore fall back to live discovery
    discovered = discover_processes("Youth-Soccer-intel", str(proj_dir), use_llm=False)
    by_name = {p.name: p for p in discovered}
    assert "frontend" not in by_name
    assert by_name["dev"].command == "PORT=${PORT} make dev"
    assert by_name["dev"].default_port == 3000
    assert by_name["dev"].kind == "service"
    assert by_name["db-migrate"].kind == "command"
    assert by_name["db-seed"].kind == "command"

    # Now write valid centralized config and confirm printed message logs config_path, NOT .adt.yaml
    cfg_file.write_text(
        "actions:\n"
        "  - name: dev\n"
        "    kind: service\n"
        "    command: PORT=${PORT} make dev\n"
        "    port: 3000\n"
    )
    loaded = load_adt_config(str(proj_dir), project_name="Youth-Soccer-intel")
    assert loaded is not None and len(loaded) == 1
    out = capsys.readouterr().out
    assert str(cfg_file) in out
    assert ".adt.yaml" not in out


def test_load_adt_config_skip_scaffold_defaults_flag(monkeypatch, tmp_path):
    rdc_home = tmp_path / "rdc_home"
    monkeypatch.setenv("RDC_HOME", str(rdc_home))
    proj_dir = tmp_path / "demo"
    proj_dir.mkdir()

    cfg_file = rdc_home / "projects" / "demo.yaml"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text(
        "name: demo\n"
        "generated_by: scaffold\n"
        "actions:\n"
        "  - name: dev\n"
        "    kind: service\n"
        "    command: PORT=${PORT} npm run dev\n"
        "    port: 3000\n"
    )

    assert load_adt_config(str(proj_dir), project_name="demo", skip_scaffold_defaults=False) is not None
    assert load_adt_config(str(proj_dir), project_name="demo", skip_scaffold_defaults=True) is None


# ---------------------------------------------------------------------------
# 3. processes.py: _adjust_command_port & _update_command_port
# ---------------------------------------------------------------------------


def test_adjust_command_port_handles_make_and_docker_compose():
    adjust = lambda cmd, port: ProcessManager._adjust_command_port(object(), cmd, port)

    assert adjust("PORT=${PORT} make dev", 4321) == "PORT=4321 make dev"
    assert adjust("make dev", 4321) == "PORT=4321 make dev"
    assert adjust("make dev-next", 4321) == "PORT=4321 make dev-next"
    assert adjust("PORT=3000 make dev", 4321) == "PORT=4321 make dev"
    assert adjust("docker compose up --build", 4321) == "PORT=4321 docker compose up --build"
    assert adjust("docker compose up web-next", 4321) == "PORT=4321 docker compose up web-next"
    assert adjust("docker-compose up", 4321) == "PORT=4321 docker-compose up"
    assert adjust("yarn dev", 4321) == "PORT=4321 yarn dev"
    assert adjust("bun run dev", 4321) == "PORT=4321 bun run dev"
    assert adjust("python manage.py runserver 0.0.0.0:8000", 4321) == "python manage.py runserver 0.0.0.0:4321"
    assert adjust("uv run uvicorn app.main:app --reload --port 8000", 8100) == "uv run uvicorn app.main:app --reload --port 8100"


def test_update_command_port_preserves_host_and_handles_make():
    pm = object.__new__(ProcessManager)
    assert pm._update_command_port("PORT=3000 make dev", 3000, 4321) == "PORT=4321 make dev"
    assert pm._update_command_port("PORT=${PORT} make dev", 3000, 4321) == "PORT=${PORT} make dev"
    assert (
        pm._update_command_port("python manage.py runserver 0.0.0.0:8000", 8000, 8123)
        == "python manage.py runserver 0.0.0.0:8123"
    )


# ---------------------------------------------------------------------------
# 4. app.py: POST /projects/{project}/detect-actions integration
# ---------------------------------------------------------------------------


def test_detect_actions_reloads_updated_yaml_clears_stale_and_preserves_kind(
    monkeypatch, tmp_path
):
    from fastapi.testclient import TestClient
    import uuid
    import remote_dev_ctrl.server.processes as proc_mod
    import remote_dev_ctrl.server.ports as ports_mod
    from remote_dev_ctrl.server.config import project_config_path
    from remote_dev_ctrl.server.db.models import Project
    from remote_dev_ctrl.server.db.repositories import EventRepository, ProjectRepository, get_process_config_repo
    from remote_dev_ctrl.server import app as app_mod

    monkeypatch.setattr(proc_mod, "_process_manager", None)
    monkeypatch.setattr(ports_mod, "_port_manager", None)
    monkeypatch.setattr(app_mod, "event_repo", EventRepository())
    pm = proc_mod.get_process_manager()
    monkeypatch.setattr(app_mod, "process_manager", pm)

    proj_name = f"Youth-Soccer-intel-{uuid.uuid4().hex[:6]}"
    proj_dir = tmp_path / proj_name
    proj_dir.mkdir()
    proj = ProjectRepository().create(
        Project(name=proj_name, path=str(proj_dir), description="Soccer Intel")
    )

    # Seed stale frontend / 5173 entry in process manager + port manager
    pm.register(
        project=proj.name,
        name="frontend",
        command="PORT=5173 pnpm dev",
        cwd=str(proj_dir / "frontend"),
        port=5173,
        force_update=True,
    )
    ports_mod.get_port_manager().assign_port(proj.name, "frontend", preferred=5173)

    # Write updated modern centralized YAML (as fixed by user)
    cfg_file = project_config_path(proj.name)
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text(
        yaml.safe_dump(
            {
                "actions": [
                    {
                        "name": "dev",
                        "kind": "service",
                        "command": "PORT=${PORT} make dev",
                        "description": "Local Docker dev server",
                        "port": 3000,
                    },
                    {
                        "name": "dev-neon",
                        "kind": "service",
                        "command": "PORT=${PORT} make dev-neon",
                        "description": "Neon dev server",
                        "port": 3000,
                    },
                    {
                        "name": "db-migrate",
                        "kind": "command",
                        "command": "make db-migrate",
                        "description": "Run DB migrations",
                    },
                    {
                        "name": "db-seed",
                        "kind": "command",
                        "command": "make db-seed",
                        "description": "Seed DB",
                    },
                ]
            },
            sort_keys=False,
        )
    )

    from remote_dev_ctrl.server.auth import Role, get_auth_manager
    client = TestClient(app_mod.app)
    token, _ = get_auth_manager().create_token("test-admin", Role.ADMIN)
    headers = {"Authorization": f"Bearer {token}"}

    resp = client.post(
        f"/projects/{proj.name}/detect-actions?force_rediscover=true&use_llm=false",
        headers=headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["method"] == "rdc.yaml"

    detected_by_name = {d["name"]: d for d in body["detected"]}
    assert set(detected_by_name.keys()) == {"dev", "dev-neon", "db-migrate", "db-seed"}
    assert detected_by_name["dev"]["kind"] == "service"
    assert detected_by_name["dev"]["command"] == f"PORT={detected_by_name['dev']['port']} make dev"
    assert detected_by_name["dev-neon"]["kind"] == "service"
    assert detected_by_name["db-migrate"]["kind"] == "command"
    assert detected_by_name["db-migrate"]["port"] is None
    assert detected_by_name["db-seed"]["kind"] == "command"
    assert detected_by_name["db-seed"]["port"] is None

    # Stale frontend action must be gone from both memory and DB, and its port released
    assert pm.find_action(proj.name, "frontend") is None
    db_rows = {r.name: r for r in get_process_config_repo().list(proj.id)}
    assert set(db_rows.keys()) == {"dev", "dev-neon", "db-migrate", "db-seed"}
    assert db_rows["db-migrate"].kind.value == "command"
    assert db_rows["db-migrate"].description == "Run DB migrations"
    assert ports_mod.get_port_manager().get_port(proj.name, "frontend") is None


def test_detect_actions_force_rediscover_bypasses_stale_scaffold_yaml(
    monkeypatch, tmp_path
):
    from fastapi.testclient import TestClient
    import uuid
    import remote_dev_ctrl.server.processes as proc_mod
    import remote_dev_ctrl.server.ports as ports_mod
    from remote_dev_ctrl.server.config import project_config_path
    from remote_dev_ctrl.server.db.models import Project
    from remote_dev_ctrl.server.db.repositories import ProjectRepository
    from remote_dev_ctrl.server import app as app_mod

    monkeypatch.setattr(proc_mod, "_process_manager", None)
    monkeypatch.setattr(ports_mod, "_port_manager", None)
    pm = proc_mod.get_process_manager()
    monkeypatch.setattr(app_mod, "process_manager", pm)

    proj_name = f"rewritten-app-{uuid.uuid4().hex[:6]}"
    proj_dir = tmp_path / proj_name
    proj_dir.mkdir()
    # Repo was later rewritten to Docker + Makefile + Next.js
    (proj_dir / "docker-compose.yml").write_text(
        'services:\n  web:\n    ports:\n      - "${PORT:-3000}:3000"\n'
    )
    (proj_dir / "Makefile").write_text(
        "dev:\n\tdocker compose up --build\n"
    )

    proj = ProjectRepository().create(
        Project(name=proj_name, path=str(proj_dir), description="Rewritten app")
    )

    # Centralized YAML still holds untouched scaffold defaults (valid cwd=None, wrong command)
    cfg_file = project_config_path(proj.name)
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text(
        yaml.safe_dump(
            {
                "name": proj.name,
                "generated_by": "scaffold",
                "actions": [
                    {
                        "name": "server",
                        "kind": "service",
                        "command": "uv run uvicorn app.main:app --reload --port ${PORT}",
                        "port": 8000,
                    }
                ],
            },
            sort_keys=False,
        )
    )

    from remote_dev_ctrl.server.auth import Role, get_auth_manager
    client = TestClient(app_mod.app)
    token, _ = get_auth_manager().create_token("test-admin", Role.ADMIN)
    headers = {"Authorization": f"Bearer {token}"}

    resp = client.post(
        f"/projects/{proj.name}/detect-actions?force_rediscover=true&use_llm=false",
        headers=headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["method"] == "heuristics"
    names = {d["name"]: d for d in body["detected"]}
    assert "dev" in names
    assert "make dev" in names["dev"]["command"]
    assert "server" not in names


# ---------------------------------------------------------------------------
# 5. Docker & mixed-case process attachment, safe stop, and log fallback
# ---------------------------------------------------------------------------


def test_attach_to_docker_port_mixed_case_id_and_safe_stop(monkeypatch, tmp_path):
    """Attaching to a Docker Desktop published port works with mixed-case IDs and stops the container safely."""
    import subprocess as sp
    import uuid
    from fastapi.testclient import TestClient
    import remote_dev_ctrl.server.processes as proc_mod
    import remote_dev_ctrl.server.ports as ports_mod
    from remote_dev_ctrl.server.auth import Role, get_auth_manager
    from remote_dev_ctrl.server.db.models import ProcessConfig, Project
    from remote_dev_ctrl.server.db.repositories import EventRepository, ProjectRepository, get_process_config_repo
    from remote_dev_ctrl.server import app as app_mod

    monkeypatch.setattr(proc_mod, "_process_manager", None)
    monkeypatch.setattr(ports_mod, "_port_manager", None)
    monkeypatch.setattr(app_mod, "event_repo", EventRepository())

    proj_name = f"Youth-Soccer-intel-{uuid.uuid4().hex[:6]}"
    proj_dir = tmp_path / proj_name
    proj_dir.mkdir()
    proj = ProjectRepository().create(
        Project(name=proj_name, path=str(proj_dir), description="Soccer Intel")
    )

    # Simulate a legacy mixed-case DB row like "Youth-Soccer-intel-dev"
    legacy_id = f"{proj_name}-dev"
    get_process_config_repo().upsert(
        ProcessConfig(
            id=legacy_id,
            project_id=proj.id,
            project=proj.name,
            name="dev",
            command="PORT=3000 make dev",
            cwd=str(proj_dir),
            port=3000,
        )
    )

    pm = proc_mod.get_process_manager()
    monkeypatch.setattr(app_mod, "process_manager", pm)
    # Re-register (simulating detect-actions upsert reusing legacy mixed-case ID)
    registered = pm.register(
        project=proj.name,
        name="dev",
        command="PORT=3000 make dev",
        cwd=str(proj_dir),
        port=3000,
        force_update=True,
    )
    assert registered.id == legacy_id
    assert pm.get(legacy_id) is not None
    assert pm.get(legacy_id.lower()) is not None

    docker_calls: list[list[str]] = []

    def fake_run(cmd, *args, **kwargs):
        bin_name = Path(cmd[0]).name
        if bin_name == "lsof" and cmd[1:2] == ["-i"]:
            return sp.CompletedProcess(
                cmd,
                0,
                stdout=(
                    "COMMAND   PID USER   FD   TYPE DEVICE SIZE/OFF NODE NAME\n"
                    "com.docke 64922 dawa 187u IPv6 0x7982 0t0 TCP *:3000 (LISTEN)\n"
                ),
                stderr="",
            )
        if bin_name == "ps" and cmd[1:2] == ["-p"]:
            return sp.CompletedProcess(cmd, 0, stdout="/Applications/Docker.app/Contents/MacOS/com.docker.backend\n", stderr="")
        if bin_name == "docker" and cmd[1:2] == ["ps"]:
            return sp.CompletedProcess(
                cmd,
                0,
                stdout="abc123def456\tyouth-soccer-web-1\tyouth-soccer-web:latest\tyouth-soccer-intel\n",
                stderr="",
            )
        if bin_name == "docker" and cmd[1:2] == ["stop"]:
            docker_calls.append([bin_name, *cmd[1:]])
            return sp.CompletedProcess(cmd, 0, stdout="abc123def456\n", stderr="")
        if bin_name == "docker" and cmd[1:2] == ["logs"]:
            return sp.CompletedProcess(cmd, 0, stdout="Ready on http://0.0.0.0:3000\n", stderr="")
        return sp.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(sp, "run", fake_run)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/local/bin/docker" if name == "docker" else None)

    killpg_calls: list[tuple[int, int]] = []
    monkeypatch.setattr("os.killpg", lambda pgid, sig: killpg_calls.append((pgid, sig)))

    client = TestClient(app_mod.app)
    token, _ = get_auth_manager().create_token("test-admin", Role.ADMIN)
    headers = {"Authorization": f"Bearer {token}"}

    # Attach via the mixed-case ID (as sent by the UI)
    resp = client.post(f"/actions/{legacy_id}/attach?port=3000", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "running"
    assert body["port"] == 3000
    # Must NOT store Docker Desktop's daemon PID
    assert body["pid"] is None

    # Logs fallback should read `docker logs` for the attached container
    assert "Ready on http://0.0.0.0:3000" in pm.get_logs(legacy_id)

    # Stopping must call `docker stop <container_id>` and NEVER killpg Docker Desktop
    stopped = pm.stop(legacy_id)
    assert stopped.status.value == "stopped"
    assert docker_calls == [["docker", "stop", "abc123def456"]]
    assert killpg_calls == []


def test_attach_to_port_falls_back_to_tcp_probe_and_allows_permission_error_pid(
    monkeypatch, tmp_path
):
    """Attach succeeds when lsof misses a Docker/root listener (TCP probe) or os.kill raises PermissionError."""
    import subprocess as sp
    import uuid
    import remote_dev_ctrl.server.processes as proc_mod
    from remote_dev_ctrl.server.db.models import Project
    from remote_dev_ctrl.server.db.repositories import ProjectRepository

    monkeypatch.setattr(proc_mod, "_process_manager", None)
    pm = proc_mod.get_process_manager()

    proj_name = f"ext-proj-{uuid.uuid4().hex[:6]}"
    proj_dir = tmp_path / proj_name
    proj_dir.mkdir()
    ProjectRepository().create(Project(name=proj_name, path=str(proj_dir), description="Ext"))

    state = pm.register(
        project=proj_name,
        name="dev",
        command="PORT=3000 make dev",
        cwd=str(proj_dir),
        port=3000,
        force_update=True,
    )

    # Case 1: lsof empty, docker unavailable, but TCP port IS accepting connections
    monkeypatch.setattr(sp, "run", lambda *a, **kw: sp.CompletedProcess(a[0], 1, stdout="", stderr=""))
    monkeypatch.setattr("shutil.which", lambda name: None)
    monkeypatch.setattr(proc_mod.ProcessManager, "_is_port_accepting_connections", staticmethod(lambda p: p == 3000))

    attached, verified = pm.attach_to_port(state.id, 3000)
    assert verified is True
    assert attached is not None
    assert attached.status.value == "running"
    assert attached.pid is None

    # Case 2: lsof finds another user's process and os.kill(pid, 0) raises PermissionError (process IS alive)
    def fake_lsof_root(cmd, *args, **kwargs):
        if Path(cmd[0]).name == "lsof" and cmd[1:2] == ["-i"]:
            return sp.CompletedProcess(
                cmd,
                0,
                stdout="COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME\nnode 99999 root 20u IPv4 0x1 0t0 TCP *:3001 (LISTEN)\n",
                stderr="",
            )
        return sp.CompletedProcess(cmd, 0, stdout="node server.js\n", stderr="")

    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/lsof" if name == "lsof" else None)
    monkeypatch.setattr(sp, "run", fake_lsof_root)
    monkeypatch.setattr("os.kill", lambda pid, sig: (_ for _ in ()).throw(PermissionError("Operation not permitted")))

    attached2, verified2 = pm.attach_to_port(state.id, 3001)
    assert verified2 is True
    assert attached2 is not None
    assert attached2.pid == 99999

    # Case 3: failures report specific root-cause detail
    _, ok_missing = pm.attach_to_port("nonexistent-action", 3000)
    assert ok_missing is False
    assert "not registered" in (pm._last_attach_error or "")

    monkeypatch.setattr(sp, "run", lambda *a, **kw: sp.CompletedProcess(a[0], 1, stdout="", stderr=""))
    monkeypatch.setattr(proc_mod.ProcessManager, "_is_port_accepting_connections", staticmethod(lambda p: False))
    _, ok_closed = pm.attach_to_port(state.id, 39999)
    assert ok_closed is False
    assert "No process or Docker container listening on port 39999" in (pm._last_attach_error or "")


def test_cli_add_creates_project_and_default_workstream_channel(monkeypatch, tmp_path):
    """`rdc add <path>` must create the default `#<project>` workstream channel so it shows in the sidebar."""
    import uuid
    from typer.testing import CliRunner
    from remote_dev_ctrl.cli import app as cli_app
    from remote_dev_ctrl.server.channel_manager import get_channel_manager
    from remote_dev_ctrl.server.db.repositories import ProjectRepository

    proj_name = f"family-habit-{uuid.uuid4().hex[:6]}"
    repo_dir = tmp_path / proj_name
    repo_dir.mkdir()
    (repo_dir / "package.json").write_text(
        json.dumps({"name": proj_name, "scripts": {"dev": "next dev"}, "dependencies": {"next": "^15.0.0"}})
    )
    monkeypatch.setattr("remote_dev_ctrl.llm.llm_generate", lambda *a, **kw: None)

    runner = CliRunner()
    result = runner.invoke(cli_app, ["add", str(repo_dir), "-n", proj_name, "-d", "Family habits"])
    assert result.exit_code == 0, result.output

    proj = ProjectRepository().get(proj_name)
    assert proj is not None
    ch = get_channel_manager().get_project_default_channel(proj.id)
    assert ch is not None
    assert ch.name == f"#{proj_name}"


def test_cli_add_signals_running_server_worker_pid(monkeypatch, tmp_path):
    """`_notify_running_server_projects_changed` sends SIGUSR1 to worker.pid (preferred over server.pid)."""
    import signal
    from remote_dev_ctrl.cli import _notify_running_server_projects_changed

    rdc_home = tmp_path / "rdc_home"
    rdc_home.mkdir()
    monkeypatch.setenv("RDC_HOME", str(rdc_home))
    (rdc_home / "worker.pid").write_text("42424")
    (rdc_home / "server.pid").write_text("11111")

    signaled: list[tuple[int, int]] = []
    monkeypatch.setattr("os.kill", lambda pid, sig: signaled.append((pid, sig)))

    assert _notify_running_server_projects_changed() is True
    assert signaled == [(42424, signal.SIGUSR1)]

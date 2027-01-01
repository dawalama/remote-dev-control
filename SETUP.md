# Quick setup

Choose one installation method. The package includes the dashboard. Use the source checkout for changes on `main` that have yet to reach PyPI.

## Install the package

Install [dbmate](https://github.com/amacneil/dbmate#installation) for database migrations. On macOS, run `brew install dbmate`. Then install RDC with `uv tool install rdc` or `pip install rdc` in a Python 3.11+ environment.

## Install from source

Install Git, [uv](https://docs.astral.sh/uv/), dbmate, Node.js and pnpm. The [installer](install.sh) automates the checkout and build. To do it manually, run the following commands.

```bash
git clone https://github.com/dawalama/remote-dev-control.git
cd remote-dev-control
uv sync
pnpm --dir frontend install
pnpm --dir frontend run build
source .venv/bin/activate
```

## Start and sign in

```bash
rdc --version
rdc setup
rdc server start -d
rdc server status
```

Open [the dashboard](http://127.0.0.1:8420) on the host. On the first daemon start, RDC saves the initial admin token in `~/.rdc/.initial-admin-token`. Keep it private. For a phone or tablet, follow the [remote access](README.md#3-connect-from-your-phone-recommended-tailscale) and [pairing](docs/human-guide.md#pair-a-phone-or-tablet) instructions.

## Connect a project

Use the **Welcome** screen to connect a folder or create a project. To register the current directory from the CLI, change into that directory first.

```bash
rdc collections list
rdc add . --collection "Personal"
```

The list includes IDs. You can pass either an ID or a quoted name. RDC offers to create a missing collection. Use `rdc add .` for Unclassified. If the project is already registered, use `rdc collections move my-project "Personal"` with an existing destination. [Check which workstreams move](docs/human-guide.md#move-between-collections) before confirming.

With a source checkout, you can run `~/remote-dev-control/.venv/bin/rdc add . -c "Personal"` from another repository without activating the environment.

## Configure agents and voice

Use `rdc wrapper list` to check which agent CLIs are ready. A signed-in CLI can run Goals. For features that require a separate API key, use **System Settings → API Keys** or the [vault’s hidden prompt](docs/configuration.md#secrets-vault). See [speech settings](docs/configuration.md#speech-to-text) for transcription options.

## Update an existing installation

Use the same installation method you started with. For an installed package, run `uv tool upgrade rdc` or `pip install --upgrade rdc`. For a checkout on `main`, run the following from the repository root.

```bash
git pull --ff-only
uv sync
pnpm --dir frontend install
pnpm --dir frontend run build
source .venv/bin/activate
```

Check `rdc --version`. Let one-off commands finish, then run `rdc server restart` and reload the dashboard. [Project services stay running](docs/human-guide.md#starting-the-server). Check **Services** before launching another instance.

## Next steps

- [Human guide](docs/human-guide.md) for workstreams, Goals, terminal logs and touch controls
- [Configuration](docs/configuration.md) for project defaults and server settings
- [AI agent guide](docs/ai-agent-guide.md) for automation and API examples
- [MCP setup](docs/mcp-setup.md) for IDE integration

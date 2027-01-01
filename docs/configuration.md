# Configuration Reference

RDC configuration lives at `~/.rdc/config.yml` (or `$RDC_HOME/config.yml`).

## Full Example

```yaml
# Server settings
server:
  host: 127.0.0.1        # Bind address (use 0.0.0.0 for LAN access)
  port: 8420              # Server port
  tls:
    enabled: false
    cert_file: null
    key_file: null

# LLM Providers
# API keys should be stored in vault: rdc config set-secret KEY
providers:
  anthropic:
    type: anthropic
    default: true
    # Key from vault: ANTHROPIC_API_KEY
  openai:
    type: openai
    # Key from vault: OPENAI_API_KEY
  ollama:
    type: ollama
    model: llama3.2:3b    # Default Ollama model

# Agent settings
agents:
  default_provider: anthropic   # Which provider to use by default
  max_concurrent: 3             # Max simultaneous agent runs
  auto_spawn: false             # Auto-spawn terminals for new projects

# Communication channels
channels:
  telegram:
    enabled: false
    token: ${TELEGRAM_BOT_TOKEN}  # Env var substitution supported
    allowed_users: []             # Telegram user IDs (empty = deny all; bot replies with your ID)
  web:
    enabled: true

# Visual streaming (optional)
visual:
  neko:
    enabled: false
    image: "ghcr.io/m1k1o/neko:firefox"
  terminal:
    enabled: false
```

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `RDC_HOME` | `~/.rdc` | RDC home directory (mode `0700`) |
| `RDC_TOKEN` | — | Bearer token used by `rdc-mcp` and API clients |
| `RDC_TRUST_PROXY` | `0` | Set to `1` only behind a trusted reverse proxy to honor `X-Forwarded-For` |

Config values support `${VAR_NAME}` syntax for environment variable substitution.

## Speech to text

Hold to talk sends recorded audio to RDC at `POST /stt/transcribe`. The default `auto` mode tries configured providers in order, starting with local transcription, then Deepgram, then OpenAI. If local transcription fails, audio may go to a configured cloud provider. Use `local` to prevent cloud fallback for transcription.

For an existing local Whisper server, set these variables in the RDC server environment. Substitute your server’s endpoint and model name.

```sh
export RDC_STT_PROVIDER=local
export RDC_LOCAL_STT_URL=http://127.0.0.1:8000/v1/audio/transcriptions
export RDC_LOCAL_STT_MODEL=whisper-large-v3-turbo
```

The corresponding settings are `channels.voice.stt_provider`, `channels.voice.local_stt_url`, and `channels.voice.local_stt_model`. For cloud transcription, choose `deepgram` or `openai` and configure the corresponding provider key. Restart RDC after changing its environment.

Authenticated `GET /stt/status` lists configured providers in priority order. It does not test their reachability. Use HTTPS on a phone or tablet and allow microphone access in the browser.

## Secrets Vault

Use **System Settings → API Keys** or run the command below with the key name. Enter the value at the hidden prompt. This keeps it out of the command history.

```bash
rdc config set-secret OPENAI_API_KEY
```

RDC stores values in `~/.rdc/secrets.json`. Install `age` before saving keys for encryption at rest. Without `age`, the fallback uses reversible base64 encoding.

## Per-Project Configuration

All per-project YAML configs are stored centrally under `~/.rdc/projects/<project-name>.yaml` so connecting an existing repository never leaves untracked files inside the repo:

```text
~/.rdc/
  config.yml
  projects/
    my-app.yaml
    api-service.yaml
```

If a repository explicitly commits an opt-in `rdc.yaml` / `rdc.yml`, RDC will still read it as a fallback when no centralized override exists.

Each registered project also stores runtime settings in the database:

- **Terminal command** — Default command when spawning terminals for this project
- **Actions / Process configs** — Auto-discovered or YAML-defined dev servers and verification commands
- **Agent settings & Routing Profile** — Provider overrides and multi-model tier routing (`balanced` / `max_quality` / `fast`)
- **Stack profile** — Auto-detected language, framework, package manager

Use **Project Settings → General** for collection assignment, **Profile** for the detected stack, **Terminal** for launch settings and **Actions** for services and commands. [Workstream Settings](human-guide.md#choose-the-right-settings) controls project links.

## Authentication

Authentication is **always enabled** using hashed bearer tokens stored in `~/.rdc/data/auth.db`.

- On first startup in an interactive terminal, RDC prints an initial `admin` token. In daemon mode (`rdc server start -d`), it writes the initial token to `~/.rdc/.initial-admin-token` (mode `0600`) instead of `server.log`.
- Manage tokens with `rdc token create`, `rdc token list`, and `rdc token revoke`.
- **Roles:**
  - `admin`: full server control (tokens, config, system restart, plus all operator permissions).
  - `operator`: interactive terminal and agent execution on the host (shell-equivalent access for projects and terminals).
  - `viewer`: read-only access to status, logs, and sessions (cannot control terminals, agents, or browse host directories).
- Paired device tokens inherit their parent's expiration (default 30 days) and are automatically revoked when their parent token is revoked.

## Network Access

To access RDC from other devices on your network:

```yaml
server:
  host: 0.0.0.0    # Listen on all interfaces
  port: 8420
```

Then access from other devices via `http://<your-ip>:8420`.

For TLS (HTTPS):
```yaml
server:
  tls:
    enabled: true
    cert_file: /path/to/cert.pem
    key_file: /path/to/key.pem
```

## Caddy Reverse Proxy

RDC includes a built-in Caddy integration for subdomain-based routing. This is useful when combined with a tunnel (like Cloudflare Tunnel) to expose your dashboard and dev server previews to the internet.

### How it works

When enabled, RDC starts a Caddy process alongside the server. Each dev server process gets a subdomain like `frontend-myapp.yourdomain.com` that proxies to the local port. The RDC dashboard itself gets a dedicated subdomain.

Caddy is managed entirely via its admin API — RDC maintains the JSON config in memory and pushes atomic reloads on every route change (zero downtime).

### Configuration

```yaml
caddy:
  enabled: true                         # Enable Caddy reverse proxy
  base_domain: yourdomain.com           # Root domain for subdomains
  rdc_domain: rdc.yourdomain.com        # Dashboard subdomain
  listen_port: 8888                     # Caddy HTTP listener (tunnel points here)
  admin_port: 2019                      # Caddy admin API (localhost only)
```

| Field | Default | Description |
|-------|---------|-------------|
| `enabled` | `false` | Start Caddy on server boot |
| `base_domain` | `example.com` | Root domain for preview subdomains |
| `rdc_domain` | `rdc.example.com` | Dashboard subdomain |
| `listen_port` | `8888` | HTTP port Caddy listens on |
| `admin_port` | `2019` | Caddy admin API port |

### Caddy binary

RDC auto-downloads Caddy to `~/.rdc/bin/caddy` if it's not found in `$PATH`. You can also install it manually:

```bash
# macOS
brew install caddy

# Or let RDC download it automatically on first start
```

### Route assignment

When you start a process, RDC generates a subdomain from the project and process name:

| Project | Process | Subdomain |
|---------|---------|-----------|
| myapp | frontend | `myapp-frontend.yourdomain.com` |
| myapp | server | `myapp-server.yourdomain.com` |
| api | dev | `api-dev.yourdomain.com` |

Routes are added and removed dynamically as processes start and stop.

### With Cloudflare Tunnel

For Cloudflare setup options, run `rdc remote enable --help`. For private access from a phone, see the [Tailscale instructions](../README.md#3-connect-from-your-phone-recommended-tailscale).

```
Internet → Cloudflare Tunnel → Caddy (:8888) → RDC (:8420) / Dev servers
```

Key points:
- Cloudflare handles TLS termination — Caddy runs in HTTP mode (`automatic_https` is disabled)
- Point `*.yourdomain.com` at the tunnel in your `cloudflared` config
- Caddy's `listen_port` must match the `cloudflared` ingress service port
- No port forwarding or static IP needed

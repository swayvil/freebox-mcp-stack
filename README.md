# freebox-mcp-stack

Self-hosted MCP (Model Context Protocol) services running in a Linux VM on a **Freebox Delta**, exposed securely on the internet and usable from the **Claude apps** (web, desktop, iPhone) as custom connectors.

The first service, **`yt-mcp`**, fetches YouTube metadata and transcripts so Claude can summarize, translate or analyze any video with subtitles.

---

## 1. Overview

### 1.1 Principle

The Claude apps only call third-party services through **remote MCP servers** (custom connectors), reached **from Anthropic's cloud**: the server must be public, on port **443**, and protected by OAuth. Here, security relies on TLS + OAuth 2.1 + username/password + TOTP. The server only fetches the transcript; Claude runs the prompt itself, so no Claude API key is needed.

### 1.2 Architecture

```
iPhone (Claude app) ──▶ Anthropic (MCP connector) ──HTTPS──┐
                                                            ▼
Browser (one-time login) ──HTTPS──▶ Freebox Delta (NAT 80/443)
                                        │
                                        ▼
                         VM Debian 12 arm64 (on the Freebox SSD)
                         └─ Docker Compose
                            ├─ caddy     Reverse proxy + Let's Encrypt certificates
                            │            (only container exposing ports)
                            ├─ authelia  Identity: login/password + TOTP,
                            │            OpenID Connect provider, SSO for web apps
                            └─ yt-mcp    MCP server (Python / FastMCP + yt-dlp)
                                         OAuth delegated to Authelia
```

### 1.3 Endpoints

| URL | Role |
|---|---|
| `https://auth.example.duckdns.org` | Authelia login portal and OIDC provider |
| `https://yt.example.duckdns.org/mcp` | MCP endpoint (Claude connector URL) |
| `https://yt.example.duckdns.org/health` | Health check (`ok`) |

---

## 2. Repository layout

The examples use `example.duckdns.org` as `DOMAIN`.

The repository lives on the Mac (`~/workspace/freebox-mcp-stack`) and is the single source of truth. `sync.sh` copies it to `/opt/freebox-mcp-stack` on the VM.

```
freebox-mcp-stack/
├── README.md
├── .gitignore                  what never enters Git
├── .rsync-exclude              what is never copied to the VM
├── sync.sh                     Mac → VM copy (rsync over SSH), then installs ops/crontab
├── ops/
│   ├── setup-vm.sh             one-time VM setup and hardening
│   └── crontab                 scheduled tasks of the VM user
├── .env.example                template of the VM .env (domain, e-mail, secrets)
├── secrets.env                 personal secret notes (NOT in Git, NOT synced)
├── ssh/                        SSH key pair for the VM (NOT in Git, NOT synced)
├── docker-compose.yml
├── caddy/
│   └── Caddyfile
├── authelia/
│   └── config/
│       ├── configuration.yml   templated: domain and secrets injected at startup
│       ├── users_database.example.yml
│       └── users_database.yml  real users and password hashes (NOT in Git, synced)
└── services/
    └── yt-mcp/
        ├── Dockerfile
        ├── requirements.txt
        └── server.py
```

Files that exist **only on the VM**:

| Path on the VM | Content |
|---|---|
| `/opt/freebox-mcp-stack/.env` | Domain, e-mail and secrets injected into the containers (§4.1) |
| `/opt/freebox-mcp-stack/authelia/secrets/` | Authelia secrets (`session_secret`, `storage_key`, `reset_jwt`, `oidc_hmac`, `oidc_jwks.pem`, `oidc_client_secret_digest`) (§4.2) |
| `/opt/freebox-mcp-stack/authelia/config/db.sqlite3`, `notification.txt` | Created by Authelia at runtime |

---

## 3. Infrastructure

| Item | Setting |
|---|---|
| VM | Freebox OS VM `freebox-mcp-stack`: Debian 12 arm64, 2 CPUs, 1024 MB RAM, 30 GB disk on the SSD, user `freebox`, SSH key only, no access to Freebox disks |
| LAN | DHCP lease `192.168.0.50`; SSH shortcut `ssh freebox-mcp-stack` (`~/.ssh/config`, key in `ssh/id_ed25519`) |
| Ports | Freebox port forwarding to the VM: 443 TCP, 443 UDP (HTTP/3), 80 TCP. Never port 22 |
| Domain | DuckDNS subdomain, set as `DOMAIN` in `.env` (IPv4 only); sub-subdomains resolve automatically; IP refreshed by a cron on the VM (`~/duckdns/duck.sh`) |
| Base setup and hardening | [`ops/setup-vm.sh`](ops/setup-vm.sh), run once from the Mac: `ssh freebox-mcp-stack 'sudo bash -s' < ops/setup-vm.sh` (idempotent). Installs `rsync` and `cron` (missing from the Freebox Debian image), unattended upgrades, SSH key only, `ufw` (SSH from LAN only, 80/443 open), 2 GB swap |
| Runtime | Docker Engine + Compose plugin; user `freebox` in the `docker` group |

Memory: the stack fits in 1 GB of RAM thanks to the swap and a per-container `mem_limit` in `docker-compose.yml`.

---

## 4. Configuration and secrets

**No secret and no installation-specific value is stored in the repository.** They are injected when the containers are created, from two places that exist only on the VM:

### 4.1 `/opt/freebox-mcp-stack/.env`

Created from [`.env.example`](.env.example) (`chmod 600`). Docker Compose reads it automatically and passes the values to the containers: Caddy uses `{$DOMAIN}` / `{$ACME_EMAIL}`, Authelia uses `{{ env "DOMAIN" }}`, and `yt-mcp` receives its settings as environment variables.

| Variable | Content |
|---|---|
| `DOMAIN` | Base domain, e.g. `example.duckdns.org` (services on `auth.<DOMAIN>` and `yt.<DOMAIN>`) |
| `ACME_EMAIL` | E-mail for Let's Encrypt |
| `OIDC_CLIENT_SECRET` | Plain secret of the `yt-mcp` OIDC client |
| `JWT_SIGNING_KEY` | Signing key for the tokens issued by the MCP server (`openssl rand -hex 32`) |

Compose refuses to start if a required variable is missing.

### 4.2 `/opt/freebox-mcp-stack/authelia/secrets/`

Files read by Authelia (`*_FILE` variables and `{{ secret "…" }}` templates):

```bash
cd /opt/freebox-mcp-stack/authelia/secrets && chmod 700 .
for f in session_secret storage_key reset_jwt oidc_hmac; do openssl rand -hex 64 > "$f"; done
openssl genrsa -out oidc_jwks.pem 4096
# Digest of OIDC_CLIENT_SECRET ("Digest: $pbkdf2-sha512$..." from the pbkdf2 command in .env.example)
printf '%s' '$pbkdf2-sha512$...' > oidc_client_secret_digest
chmod 600 *
```

### 4.3 Other local-only files

| File | Content | Git | Synced |
|---|---|---|---|
| `authelia/config/users_database.yml` | Users and argon2 password hashes (from [`users_database.example.yml`](authelia/config/users_database.example.yml)) | no | yes |
| `secrets.env` (Mac) | Personal notes of secrets to keep in a password manager | no | no |
| `ssh/` (Mac) | SSH key pair for the VM | no | no |

## 5. Components

### 5.1 Caddy (`caddy/Caddyfile`)

- `auth.example.duckdns.org` → `authelia:9091`
- `yt.example.duckdns.org` → `yt-mcp:8000` (no `forward_auth`: the MCP server handles OAuth itself)
- Reusable `(protected)` snippet to put a web app behind Authelia with `import protected`.

Certificates are obtained and renewed automatically (Let's Encrypt).

### 5.2 Authelia (`authelia/config/`)

- File-based users, `two_factor` policy on `*.example.duckdns.org`, brute-force regulation.
- Filesystem notifier: one-time codes are not emailed; read them in `/opt/freebox-mcp-stack/authelia/config/notification.txt`.
- OIDC client `yt-mcp`:
  - `redirect_uris`: `https://yt.example.duckdns.org/auth/callback`
  - `audience`: `https://yt.example.duckdns.org/mcp` and `https://yt.example.duckdns.org` (required: the MCP server requests this resource)
  - `access_token_signed_response_alg: RS256`

### 5.3 MCP server `yt-mcp` (`services/yt-mcp/`)

Python, **FastMCP** + **yt-dlp** (+ Deno, required by yt-dlp for YouTube). OAuth is handled by FastMCP's `OIDCProxy`, which delegates login to Authelia; only Claude's redirect URIs may register.

| Tool | Description |
|---|---|
| `get_transcript(url, lang?, with_timestamps?, offset?, max_chars?)` | Cleaned transcript with title, channel, publication date, duration and description. Language order: the video's language, then English, then the first available language (manual subtitles before auto-generated captions in each case); `lang` forces a language when manual subtitles exist in it |
| `get_video_metadata(url)` | Title, description, publication date, channel, duration, chapters, available subtitle languages |

- **Pagination**: Claude limits a tool result to ~150,000 characters. `get_transcript` returns at most `max_chars` (100,000 by default) with `total_chars` and `next_offset`; call again with `offset=next_offset` until it is `null`.
- yt-dlp only reads metadata and subtitle files, **never downloads the video**, and does no speech recognition: videos without subtitles return an explicit error.
- Transcripts are cached in the `yt_mcp_data` volume.

---

## 6. Deployment

1. Edit files in the local repository (Mac).
2. Copy them to the VM (never deletes anything there) and install the crontab:
   ```bash
   ~/workspace/freebox-mcp-stack/sync.sh
   ```
   If rsync reports `failed to set times on "/opt/freebox-mcp-stack/authelia/config": Operation not permitted` (or `Permission denied` in that directory), the directory belongs to `root` and the script stops before installing the crontab. Fix it on the VM, then run `sync.sh` again:
   ```bash
   sudo chown freebox: /opt/freebox-mcp-stack/authelia/config \
     /opt/freebox-mcp-stack/authelia/config/configuration.yml \
     /opt/freebox-mcp-stack/authelia/config/users_database.yml
   ls -ld /opt/freebox-mcp-stack/authelia/config    # must show freebox freebox
   ```
3. Apply on the VM:
   ```bash
   cd /opt/freebox-mcp-stack
   docker compose up -d --build                     # build and (re)start what changed
   docker compose restart authelia                  # after an Authelia config change
   docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile   # Caddyfile only
   ```
4. Test from the VM (§7).
5. If everything works, commit and push on the Mac.

---

## 7. Testing from the VM

All commands run on the VM, from `/opt/freebox-mcp-stack`. Replace the video URL with any video to check.

```bash
cd /opt/freebox-mcp-stack
VIDEO="https://youtu.be/IT4tCe0j0Ek"
```

### 7.1 Services and endpoints

```bash
docker compose ps                                     # all three containers "Up" / "healthy"
curl -s https://yt.example.duckdns.org/health        # → ok
curl -s https://auth.example.duckdns.org/.well-known/openid-configuration | head -c 200
curl -si https://yt.example.duckdns.org/mcp | head -n 1   # → HTTP/2 401 (OAuth required)
```

### 7.2 YouTube access (yt-dlp)

```bash
# Subtitle tracks available for the video (manual and automatic)
docker compose exec yt-mcp yt-dlp --list-subs "$VIDEO"
```

### 7.3 Transcript, as returned to Claude

Calls the server's code directly inside the container, without OAuth:

```bash
docker compose exec -e VIDEO="$VIDEO" yt-mcp python -c "
import json, os, server
r = server.transcript_sync(os.environ['VIDEO'], None, False, 0, 1000)
r.pop('description', None)
print(json.dumps(r, ensure_ascii=False, indent=2))"
```

Expected: `title`, `language` (the subtitle track used, in the video's language), `source` (manual or automatic subtitles), `total_chars`, `next_offset` and the first 1,000 characters of `transcript`. Arguments of `transcript_sync`: URL, language (`None` = automatic choice), timestamps (`True`/`False`), offset, maximum characters.

### 7.4 Metadata

```bash
docker compose exec -e VIDEO="$VIDEO" yt-mcp python -c "
import json, os, server
r = server.metadata_sync(os.environ['VIDEO'])
r['description'] = r['description'][:200]
print(json.dumps(r, ensure_ascii=False, indent=2))"
```

### 7.5 Language detection

To understand which subtitle track is chosen (useful for auto-dubbed videos, which have one `-orig` track per dubbed language):

```bash
docker compose exec -e VIDEO="$VIDEO" yt-mcp python -c "
import os, server
i = server.fetch_info(server.video_id(os.environ['VIDEO']))
print('yt-dlp language :', i.get('language'))
for f in i.get('formats', []):
    if f.get('acodec') not in (None, 'none') and f.get('language'):
        print(' audio', f.get('format_id'), f.get('language'), f.get('language_preference'), f.get('format_note'))
print('chosen track    :', server.pick_track(i, None))"
```

### 7.6 Cache and logs

Transcripts are cached in the `yt_mcp_data` volume; to force a fresh fetch, clear the cache:

```bash
docker compose exec yt-mcp sh -c 'rm -f /data/cache/*.json'
docker compose logs --since 10m yt-mcp
```

---

## 8. Claude connector

1. claude.ai or Claude Desktop: **Customize → Connectors → + → Add custom connector**.
2. Name `YouTube Transcript`, URL `https://yt.example.duckdns.org/mcp`.
3. **Authentication**: *Sign in now*. **OAuth client**: *Use Claude's published identity* (fallback: *Register automatically*). No request headers.
4. **Connect** → Authelia login (`freebox`, password, TOTP).
5. On the iPhone, enable the connector in a conversation from the tools menu.

A connector must be deleted and re-created to change its URL or settings.

---

## 9. Adding services

| To add… | Do |
|---|---|
| Another MCP server | New `services/<name>/` modeled on `yt-mcp`; new Authelia OIDC client (`redirect_uris` `https://<name>.example.duckdns.org/auth/callback`, `audience` `https://<name>.example.duckdns.org/mcp`); a Caddy site block; a Compose service; its `.env` on the VM; a new Claude connector |
| A private web app | Compose service + Caddy block with `import protected` |
| A public site | Compose service + plain Caddy block |

---

## 10. Operations

**Scheduled tasks**: `ops/crontab` is the VM user's crontab, installed automatically by `sync.sh` (do not edit it with `crontab -e` on the VM). It runs:
- the DuckDNS IP refresh every 30 minutes (`~/duckdns/duck.sh`, VM only, holds the token);
- a weekly rebuild of `yt-mcp` with the latest yt-dlp (Monday 4 am, log in `~/yt-mcp-update.log`), since YouTube changes often.

**Caddy and Authelia**: versions pinned (`caddy:2`, `authelia:4.39`); update monthly with `docker compose pull caddy authelia && docker compose up -d`.

**Backups**: configuration and code in this Git repository (private remote if pushed); SSH private key and `secrets.env` values in the password manager.

**Monitoring**: `docker compose ps`, `docker stats --no-stream`, `docker compose logs --since 1h yt-mcp`.

---

## 11. Roadmap

- **Videos without subtitles**: extract the audio track and send it to a Whisper-type speech-to-text API, asynchronously (Claude limits a tool call to 240 s).
- **Summary library**: `save_summary` tool writing Markdown notes (synced to Obsidian), then `search_library`.
- **Other sources**: podcasts, web articles, PDFs — each as a new MCP tool.

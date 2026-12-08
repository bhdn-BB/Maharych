# Running without Docker on Windows

Application address: **http://localhost:8090**. Nginx runs on the host and proxies Next.js on 127.0.0.1:3000 and the Go REST/WebSocket API on 127.0.0.1:8080. The AI service (HTTP 8000, gRPC 50051), PostgreSQL 5432, RabbitMQ 5672 and the PDF worker run locally. Nginx does not replace these processes.

This is a local development/demo mode. It needs no Docker Engine but does need the dependencies installed. Nginx for Windows has official scaling limits; a server deployment needs a separate Linux/TLS setup. The Go API and Python gRPC ports listen on all interfaces; the local Nginx listener does not make them private, so do not expose them to an external network. See the [official Windows notes](https://nginx.org/en/docs/windows.html).

## Prerequisites

- Go matching `backend/go.mod` (1.25.5); `go version` works.
- Node.js 22+ and pnpm 10.28.0 (as in the frontend Dockerfile); `node --version` and `pnpm --version` work.
- Python 3.11 or a compatible Python for the AI and worker dependencies; `py -3.11 --version` works.
- FFmpeg on PATH; `ffmpeg -version` works.
- Local PostgreSQL and RabbitMQ (RabbitMQ needs Erlang). The PostgreSQL user must be able to create tables in a **separate training database**; do not run migrations against a database with important data.
- A working Gemini API key is needed for a real interview, not for checking the Nginx configuration.

Installing PostgreSQL/RabbitMQ as Windows services depends on how you install them; the project scripts do not change system services and do not delete volumes or databases.

## One-time setup

In PowerShell from the project root:

```powershell
./tools/install-nginx.ps1
./tools/local.ps1 -Action Init
./tools/local.ps1 -Action Check
```

The installer downloads the official Nginx 1.31.7 Windows ZIP into `.tools/nginx` without a system install. `Init` creates `deploy/local/.env` from `deploy/local/.env.example` and generates two different secrets; it never overwrites an existing file. Do not publish it. Fill in `DB_PASSWORD`, the Gemini key and, if needed, OAuth. Keep the 127.0.0.1 addresses instead of the Docker names `db`, `voice_ai`, `rabbitmq`.

Create a virtual environment and install the dependencies:

```powershell
py -3.11 -m venv .venv-local
./.venv-local/Scripts/python.exe -m pip install -r voice_ai_service/requirements-dev.txt -r feedback_service/requirements.txt
Set-Location frontend
pnpm install --frozen-lockfile
Set-Location ..
```

If Python lives elsewhere, use that path instead of `py -3.11`. `tools/local.ps1` accepts `-Python`, `-Node`, `-Go` and `-Nginx` with an absolute path to the executable. Python is checked by running `--version`; the file merely existing is not enough.

Create the database in PostgreSQL if it does not exist yet, with your own account:

```powershell
psql -h 127.0.0.1 -U postgres -d postgres -c "CREATE DATABASE maharych;"
```

If the database already exists, skip this command; do not drop it to restart. Start the local RabbitMQ service the usual way. Check with `pg_isready -h 127.0.0.1 -p 5432` and `rabbitmq-diagnostics ping`.

Migrations and API build:

```powershell
./tools/local.ps1 -Action Migrate
./tools/local.ps1 -Action BuildBackend
./tools/local.ps1 -Action NginxTest
```

Continue only after the previous command succeeds. The AI migration changes the configured training database; Go also runs its own migrations at startup. The script turns the DB settings into `postgresql+asyncpg://` for the AI service and `postgresql://` for Go and the worker; passwords are URL-encoded and never printed.

## Starting the components

Open four terminals in the project root and leave the processes running:

```powershell
# Terminal 1: AI HTTP + gRPC + outbox publisher (in-process relay)
./tools/local.ps1 -Action Voice
```

```powershell
# Terminal 2: PDF worker
./tools/local.ps1 -Action Worker
```

```powershell
# Terminal 3: Go API
./tools/local.ps1 -Action Backend
```

```powershell
# Terminal 4: Next.js development server
./tools/local.ps1 -Action Frontend
```

In a separate PowerShell, start Nginx in the background and check the routes:

```powershell
./tools/local.ps1 -Action Nginx
Invoke-RestMethod http://localhost:8090/nginx-health
Invoke-RestMethod http://localhost:8090/api/v1/health
Invoke-RestMethod http://127.0.0.1:8000/health
./tools/local.ps1 -Action Check
```

Open **http://localhost:8090**. Password sign-in does not need Google OAuth. For OAuth the redirect URI is `http://localhost:8090/api/auth/callback/google`; the client ID is the same in Go and Next.js. After changing `.env`, restart the affected processes.

## Proxying and audio

`deploy/nginx/nginx.conf` keeps the URI and query parameters for Go, sends `/api/auth/` to Next.js and forwards Upgrade/Connection for the WebSocket. The upstream read/send timeout is 600 s, so a recording of up to 120 s is not cut by a short default timeout. This is an idle timeout, not a limit on the session length. See [WebSocket proxying in Nginx](https://nginx.org/en/docs/http/websocket.html).

`client_max_body_size 10m` limits HTTP bodies; it does not check WebSocket frame size after the upgrade. The 8 MiB and 120 s audio limits are enforced by the application. The access log uses `$uri` without the query string; the error log may still contain a diagnostic URL, so do not share raw logs.

## Checks

`NginxTest`, `Check` and the `/api/v1/health` response through **8090** confirm the configuration and availability. Only a full voice session → result → history → PDF confirms the integration.

## Stopping

```powershell
./tools/local.ps1 -Action NginxStop
```

Press Ctrl+C in the application terminals. PostgreSQL and RabbitMQ stay as local services. The command does not stop other processes and does not delete data. The Nginx runtime lives in `tmp/native-nginx`, the API binary in `tmp/native/maharych-api.exe`.

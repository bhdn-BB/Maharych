# Maharych – AI oral interview trainer

Maharych is a web application for practising technical interviews by voice. The candidate picks a role, level, interview type (behavioral, algorithms or system design), language (Ukrainian or English) and an interviewer voice. An AI interviewer asks five main questions, each followed by up to two follow-ups that depend on the previous answers. Answers are recorded in the browser, transcribed and scored by Gemini. At the end the candidate gets a score from 0 to 100, recommendations and a PDF report.

![Home page](assets/home.png)

## Screenshots

| Interview setup | Live interview |
| --- | --- |
| ![Interview setup: level, position, type, language and voice](assets/setup.png) | ![Live interview: question audio, voice answer and transcript](assets/interview.png) |

| Interview result |
| --- |
| ![Interview result: score, recommendation, strengths, areas to improve and questions](assets/result.png) |

Screenshots are stored in [`assets/`](assets/).

## Documentation

Further documentation:

- [Adaptive interview contract](docs/architecture/adaptive-interview.md): REST, WebSocket and gRPC messages, events, completion and recovery
- [Service boundaries](docs/architecture/service-boundaries.md): authentication, gateway, RabbitMQ flows and data ownership
- [Database](docs/architecture/database.md): tables, question bank and [ER diagram](docs/architecture/er-diagram.png)
- [Interview module design](docs/architecture/design-patterns.md): CQRS split and SOLID notes
- [Prompts](voice_ai_service/prompts/README.md): how prompts are built and what context the model gets
- [Native Windows run](docs/development/native-runbook.md) and [load tests](tests/load/README.md)
- Service READMEs: [backend](backend/README.md), [frontend](frontend/README.md), [voice AI](voice_ai_service/README.md), [PDF worker](feedback_service/README.md)

## Containers

Docker Compose starts eight containers. Only Nginx is published (`localhost:8090`); PostgreSQL binds to loopback for local tools. Everything else stays on the internal network.

```mermaid
flowchart LR
    Browser([Browser]) -->|HTTP / WebSocket :8090| Nginx[nginx<br/>reverse proxy]

    subgraph compose [Docker Compose network]
        Nginx -->|"/ and /api/auth/*"| Frontend[frontend<br/>Next.js + NextAuth :3000]
        Nginx -->|"/api/v1/* and WebSocket"| Backend[backend<br/>Go API :8080]
        Frontend -->|server-side auth calls| Backend
        Backend -->|gRPC :50051 audio stream| VoiceAI[voice_ai<br/>FastAPI + gRPC :8000]
        Backend -->|internal HTTP: feedback, PDF,<br/>resume parse, delete| VoiceAI
        Backend <-->|finish requested / finished| MQ[(rabbitmq)]
        VoiceAI <-->|finish requested / finished| MQ
        Relay[feedback_relay<br/>outbox publisher] -->|feedback.ready| MQ
        MQ -->|feedback.pdf| Worker[feedback_worker<br/>PDF renderer]
        Backend --> DB[(db<br/>PostgreSQL 17)]
        VoiceAI --> DB
        Relay -->|feedback_outbox| DB
        Worker -->|feedback_reports| DB
    end

    VoiceAI -->|HTTPS| Gemini[[Google Gemini API<br/>LLM + TTS]]
    Frontend -->|OAuth| Google[[Google OAuth]]
```

| Container | Source | Responsibility |
| --- | --- | --- |
| `nginx` | `deploy/nginx/docker.conf` | Single entry point; routes `/api/auth/*` to NextAuth and `/api/v1/*` (incl. WebSocket) to Go |
| `frontend` | `frontend/` | Next.js UI, NextAuth session, Google OAuth, REST/WebSocket client, audio recording and playback |
| `backend` | `backend/` | Go API: registration with email code, JWT, Google ID-token check, profiles, interview options, interview lifecycle, WebSocket ↔ gRPC bridge |
| `voice_ai` | `voice_ai_service/` | Python interview agent: question selection, Gemini evaluation and generation, Gemini TTS, conversation state (Alembic schema) |
| `feedback_relay` | `voice_ai_service/` (`relay.py`) | Publishes the transactional outbox to RabbitMQ |
| `feedback_worker` | `feedback_service/` | Renders the PDF report from the event and stores it in PostgreSQL |
| `db` | `postgres:17-alpine` | One database `maharych`, 11 tables (see [database.md](docs/architecture/database.md)) |
| `rabbitmq` | `rabbitmq:3.13-alpine` | Finish requests, finish results and PDF events, with retry queues and DLQs |

## Agentic interview loop

The interviewer is an agent loop in `voice_ai_service/src/voice_ai_service/services/interview/session.py`. Every recording goes to Gemini together with the instructions. Gemini returns the transcript, the candidate's intent and a score. The agent then decides what happens next. State is saved in PostgreSQL under a row lock after every step, so a reconnect continues from the same point.

```mermaid
flowchart TD
    Start([Interview started]) --> Select[Pick 5 anchor questions from the question bank<br/>focus · language · role · level · skip recently used]
    Select --> Main[Generate main question i<br/>anchor + CV + stack + history]
    Main --> Speak[Gemini TTS → MP3 → browser]
    Speak --> Rec[/Candidate records an answer ≤ 120 s/]
    Rec --> Eval[Gemini: transcript + intent + 3 scores<br/>correctness · completeness · reasoning]
    Eval --> Route{Intent}

    Route -->|silence / empty / not addressed| Retry{First time<br/>for this question?}
    Retry -->|yes| Again[“Not heard”: record again] --> Rec
    Retry -->|no| Skip[Skip without a score]

    Route -->|repeat request| RepLimit{Repeat + explain<br/>used < 2?}
    Route -->|clarification request| RepLimit
    RepLimit -->|yes, repeat| Replay[Browser replays the saved audio] --> Rec
    RepLimit -->|yes, explain| Explain[Explain the question without hints] --> Speak
    RepLimit -->|no| Answer

    Route -->|“I don't know”| Refused[Score 0, topic closed] --> Next
    Route -->|answer| Answer[Save score and transcript]

    Answer --> FU{Follow-ups asked<br/>for this topic < 2?}
    FU -->|yes| Follow[Generate a follow-up from the gaps<br/>in the answers so far] --> Speak
    FU -->|no| Next
    Skip --> Next{i < 5?}
    Next -->|yes, i + 1| Main
    Next -->|no| Summary[Gemini summary + recommendations<br/>score 0–100 computed by code]
    Summary --> Outbox[(feedback + outbox<br/>one transaction)]
    Outbox --> PDF[RabbitMQ → PDF worker → PDF report]
```

Limits: at most 15 scored answers (5 × (1 + 2)). One retry per question. Repeat and explain share a limit of two per question. Counters reset for each new question. The final score is calculated by the server, not by the model.

## AI models

| Purpose | Model (default) | Setting |
| --- | --- | --- |
| Transcription, intent and scoring of the audio answer; question, follow-up and summary generation | `gemini-3.8-flash` | `GEMINI_MODEL` (several comma-separated models = fallback on 429/5xx) |
| Question speech (TTS) | `gemini-3.8-flash-tts`, voices `Kore`, `Aoede`, `Charon`, `Puck` | `GEMINI_TTS_MODEL` |
| CV text extraction (PDF/DOCX) | no model: LangChain document loaders | – |

Gemini was chosen because one provider with one API key handles audio input, scoring and speech synthesis. The answer is scored directly from the recording, without a separate speech-to-text service. Gemini 3.8 Flash also had the lowest audio-input price among the providers compared.

## Interview cost

Paid-tier Gemini prices (December 2026, per 1M tokens):

| Model | Input | Output |
| --- | --- | --- |
| gemini-3.8-flash | $0.75 (text and audio) | $3.75 (text) |
| gemini-3.8-flash-tts | $0.50 (text) | $9.00 (audio) |

Cost measured on three full live interviews in Docker (Junior Frontend – algorithms, Middle Backend – system design, Senior Data Science; 44 answers in total), taken from the Gemini API balance before and after the runs:

| Unit | Cost |
| --- | --- |
| 3 interviews (44 answers) | $0.47 |
| **1 interview (up to 15 answers)** | **≈ $0.16** |
| 1 answer | ≈ $0.01 |
| 100 interviews with feedback | ≈ $16 |

The free tier is enough for development.

## Latency

Measured in the same three live interviews.

Response time seen by the candidate:

| Stage | Measurements | Median, s | 95th percentile, s | Max, s |
| --- | --- | --- | --- | --- |
| Answer sent → transcript shown | 43 | 15.9 | 46.0 | 48.0 |
| Answer sent → next question text | 38 | 15.8 | 46.1 | 48.0 |
| Answer sent → next question spoken | 38 | 25.9 | 55.0 | 56.4 |
| Last answer → final result | 3 | 17.2 | 42.6 | 45.4 |
| Interview ended → PDF report available | 3 | 2.1 | 2.6 | 2.6 |

Answer processing time by stage:

| Stage | Measurements | Median, s | 95th percentile, s |
| --- | --- | --- | --- |
| Audio check (ffprobe) | 44 | 0.4 | 1.3 |
| Transcription and scoring (Gemini API) | 44 | 12.8 | 39.5 |
| Next question generation (Gemini API) | 38 | 2.4 | 6.2 |
| Question speech (Gemini TTS) | 38 | 8.1 | 12.3 |
| Interview summary (Gemini API) | 3 | 3.6 | 4.6 |

Most of the time is one Gemini call that transcribes and scores the answer. The mean time to the next question text is 18.3 s.

## Project structure

```text
backend/                Go API (Gin + GORM)
  src/cmd/server/         entry point, dependency wiring, routes
  src/cmd/mock-ai/        mock AI service for local checks
  src/internal/           auth, profile, interview, interviewoption, feedback,
                          audio (WebSocket ↔ gRPC), broker, mail, middleware, model, database
  docs/                   generated Swagger (make swagger)
frontend/               Next.js 16 + React + TypeScript
  src/app/                routes: (auth), (main), interview, api (NextAuth)
  src/components/pages/   page components (auth, home, setup, interview, dashboard, profile)
  src/hooks/              audio recording and question playback (use-audio-stream, use-question-audio)
  src/api/                REST and WebSocket clients
  tests/                  Vitest tests
voice_ai_service/       Python interview agent, clean architecture
  src/voice_ai_service/
    domain/               models, persisted interview state, errors
    interfaces/           ports (repositories, LLM, speech, audio)
    services/interview/   agent loop, transitions, question bank, policy, generation
    infrastructure/       PostgreSQL + Alembic, Gemini, FFmpeg, RabbitMQ, document loaders
    routers/, grpc/       internal HTTP (FastAPI) and gRPC transports
    di/                   dishka dependency container
  prompts/                prompt templates (*.txt)
  tests/                  unit and repository tests
feedback_service/       RabbitMQ consumer that renders PDF reports (ReportLab)
proto/                  shared gRPC contract ai_service.proto + generator
deploy/nginx/           Nginx config for Docker (docker.conf) and native Windows (nginx.conf)
deploy/local/           environment example for the native run
tests/                  system tests, LLM evaluation, Postman collection, JMeter load tests
tools/                  native run (local.ps1), preflight, Nginx checks, test report, repo check
docs/                   architecture, database, native runbook
.github/workflows/      CI: Go, frontend, Python, repository checks
docker-compose.yml      full local stack
```

The empty `backend/tests/`, `frontend/docs/` and `voice_ai_service/docs/` directories are reserved. `project.json` and `nx.json` are optional Nx task descriptors; the commands below do not need Nx.

## How to run

Requirements: Docker Desktop with Compose v2 and a Gemini API key.

1. Create the environment files (existing ones are not overwritten):

   ```powershell
   if (-not (Test-Path .env)) { Copy-Item .env.example .env }
   if (-not (Test-Path voice_ai_service/.env)) { Copy-Item voice_ai_service/.env.example voice_ai_service/.env }
   ```

   ```bash
   [ -f .env ] || cp .env.example .env
   [ -f voice_ai_service/.env ] || cp voice_ai_service/.env.example voice_ai_service/.env
   ```

2. In `.env` set `JWT_SECRET` and `NEXTAUTH_SECRET` (different random strings, at least 32 characters), `POSTGRES_PASSWORD` and `RABBITMQ_PASSWORD`. Google OAuth (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`) is optional. SMTP (`SMTP_*`) is optional too: without it, registration works without an email code. In `voice_ai_service/.env` set `GEMINI_API_KEY`. If the root `.env` also sets it, the root value wins.
3. Start the stack:

   ```bash
   docker compose up --build -d
   docker compose ps                 # status and health checks
   docker compose logs -f voice_ai   # logs of one service
   ```

4. Open **http://localhost:8090**. Swagger: http://localhost:8090/swagger/index.html; health: http://localhost:8090/api/v1/health. The Google OAuth callback is `http://localhost:8090/api/auth/callback/google`.
5. Stop the stack with `docker compose stop` or `docker compose down`; data stays in the volumes. `docker compose down -v` also deletes the database and RabbitMQ data.

Without Docker on Windows, follow the [native runbook](docs/development/native-runbook.md). To develop a single service, see its README.

## Tests

| Part | Command (from the service directory) |
| --- | --- |
| Go API | `go vet ./...` · `go test ./...` · `go build ./src/cmd/server` |
| Frontend | `pnpm install` · `pnpm lint` · `pnpm typecheck` · `pnpm test` · `pnpm build` |
| Voice AI | `pip install -r requirements-dev.txt`, then `PYTHONPATH=src python -m unittest discover -s tests` |
| PDF worker | `python -m unittest discover -s . -p 'test_*.py' -v` |
| All suites + coverage | `python tools/test_report.py` (add `--system` against a running stack) |
| Load (JMeter) | see [tests/load/README.md](tests/load/README.md) |

After editing `proto/ai_service/v1/ai_service.proto`, regenerate the Go and Python clients with `python proto/generate.py`. After changing Swagger annotations, run `make swagger` in `backend/`.

Tests with provider substitutes do not prove the live microphone → Gemini → result → PDF flow. Only a real session confirms it.

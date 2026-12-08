# Service boundaries

The repository holds four applications: Next.js, the Go API, Voice AI and the PDF worker. Authentication and the audio gateway are modules of the Go backend, not separate processes.

| Directory | Responsibility | Runs as |
| --- | --- | --- |
| `backend/src/internal/auth/` | Registration, password hashing (bcrypt), email confirmation with a 6-digit code (SMTP), Google ID-token validation, users in PostgreSQL, JWT issuing | Module of the Go API (port 8080) |
| `backend/` | Profile and resume parsing, interview options, interviews (start, history, end, delete), feedback/PDF, JWT and owner checks, REST API | Go service, port 8080 |
| `backend/src/internal/audio/` | One-time WebSocket tickets, WebSocket ↔ gRPC audio bridge, AI startup context, voice previews | Gateway inside the backend |
| `voice_ai_service/` | Gemini, adaptive dialogue, TTS, scoring, feedback content | Python service |
| `frontend/` | Next.js UI, NextAuth session, Google OAuth redirect/callback, REST/WebSocket client | Next.js application |
| `feedback_service/` | RabbitMQ worker that renders and stores PDF reports | Python worker |

```mermaid
flowchart LR
    Frontend[Next.js / NextAuth] -->|REST, WebSocket| Backend[Go API + auth + gateway]
    Backend -->|users + business data| DB[(PostgreSQL)]
    Backend -->|audio gRPC| AI[Voice AI]
    Backend -->|interview.finish.requested| MQ[RabbitMQ]
    MQ -->|finish request| AI
    AI -->|interview.finished| MQ
    MQ -->|terminal status| Backend
    AI -->|conversation + feedback + outbox| DB
    AI -->|feedback.ready| MQ
    MQ -->|feedback.pdf| Feedback[PDF worker]
    Feedback -->|PDF| DB
    Frontend -->|Google OAuth| Google[Google]
    Backend -->|ID token validation| Google
```

## Authentication

NextAuth runs on the Next.js server and handles Google OAuth and the web session. For a password sign-in it sends the email and password to the Go API; for a Google sign-in it sends the Google ID token. The `auth` module checks the data, finds or creates the user and returns `{ user: { id, email }, token }`.

Public routes: `/api/v1/auth/register`, `/login`, `/google`, `/verify-email`, `/resend-code`. When SMTP is configured, a password registration gets its token only after the emailed code is confirmed. There is no internal HTTP proxy and no separate auth process. REST middleware validates the JWT. The WebSocket accepts a one-time ticket that was issued for a valid JWT. Both check the interview owner. The JWT uses HS256 with a string `sub`, `email`, `iat` and a 24-hour `exp`.

The Go backend needs `JWT_SECRET` to issue and validate API tokens. NextAuth uses its own session secret. The Google client ID is the same in Go and Next.js; the client secret is used only by the Next.js server. In Compose, OAuth settings come from the root `.env`; for a local Go run there is `backend/.env.example`. Without a Google client ID, `/auth/google` returns 503 and password sign-in still works.

## PostgreSQL

The backend owns the users and business tables and migrates them at startup (GORM `AutoMigrate`). A nullable `google_sub` lets several password-only accounts coexist.

Voice AI and the PDF worker use the same PostgreSQL instance for their own tables; Voice AI migrates them with Alembic. See [database.md](database.md).

## Transitions, completion and PDF

The Go interview service checks the owner and stores the public status. The audio gateway adapts the WebSocket to gRPC. Voice AI handles the start and every answer with a request-scoped coordinator under a row lock. State, answer records, feedback and the outbox row are written in one transaction. The HTTP finish path and the gRPC stream share the same completion logic.

Ending an interview is asynchronous. `POST /interviews/{id}/end` sets the status to `finalizing`, publishes `interview.finish.requested` (publisher confirms, mandatory flag) and returns `202`. Voice AI finishes the dialogue idempotently and publishes `interview.finished` `{interview_id, stage}`; the backend stores `completed` or `abandoned`. A failed attempt is retried through `interview.finish.retry` (10 s TTL). After 5 attempts the request goes to the DLQ `interview.finish.dlq`, `stage: failed` is sent and the interview returns to `in_progress`. Calling `end` again while the status is `finalizing` republishes the request.

The outbox publisher sends a **self-contained** event (position, feedback, questions and answers) to the exchange `maharych.events` (routing key `feedback.ready`, queue `feedback.pdf`). It marks the row as published only after the broker confirms it. Rows are selected with `FOR UPDATE SKIP LOCKED`, so several replicas never publish the same row. A failure of one row is stored in `attempts`/`last_error` and does not block the others. The PDF worker does not read Voice AI tables: it renders the PDF from the event and writes it to `feedback_reports` idempotently. Failures go to `feedback.pdf.retry` (TTL) and, after `PDF_MAX_ATTEMPTS`, to `feedback.pdf.dlq`; an invalid event goes to the DLQ at once. The Voice AI `/health` endpoint returns 503 when the relay or the consumer has stopped, and the worker updates a heartbeat file for its health check.

Topology names are duplicated in Go (`backend/src/internal/broker`) and Python; contract tests check that they match. Tests with substitute providers do not prove the live microphone → Gemini → PDF flow.

## When to split out processes

A separate auth service makes sense for several products with shared accounts or for an independently deployed identity system. For this application a Go module is enough.

The gateway could be split out to scale routing or audio connections across several public APIs. For now the owner check, AI context preparation and the WebSocket bridge stay in the backend.

The PDF worker stays separate; Voice AI produces the scores and feedback content.

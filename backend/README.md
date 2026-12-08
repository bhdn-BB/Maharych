# Backend

The Go API source is in `src/`. Entry points are in `src/cmd/`; domain handlers, services, repositories, models, and generated gRPC code are in `src/internal/`.

Authentication is implemented in `src/internal/auth/` within this API process. It handles `/api/v1/auth/register`, `/login`, `/google`, `/verify-email` and `/resend-code` directly (password sign-up returns 202 and emails a 6-digit code when SMTP is configured), owns users-table migrations, hashes/verifies passwords, validates Google ID tokens, and issues JWTs. REST handlers validate those JWTs and interview ownership; the audio WebSocket is authorized by a one-time ticket from `POST /api/v1/interviews/{id}/audio-ticket`. NextAuth in Next.js handles Google OAuth and the web session. Configure `JWT_SECRET` and the same `GOOGLE_CLIENT_ID` as the frontend; no Google client secret is needed in Go. Existing users and JWT claims are preserved. See [service boundaries](../docs/architecture/service-boundaries.md).

Copy `.env.example` to `.env`, then run `make run` from this directory after configuring the environment variables used by `src/internal/config/`. Run `make build` to build the API binary. API reference files are in `docs/`.

Unit tests follow the Go convention and live beside the code they exercise: `*_test.go` files in each module of `src/internal/` (`audio`, `auth`, `config`, `feedback`, `health`, `interview`, `interviewoption`, `middleware`, `model`, `profile`). Run them from this directory with `make test` (`go test ./...`). The separate `tests/` directory is reserved (empty); system and load tests live in the root `tests/`.

The candidate profile module exposes authenticated `GET /api/v1/profile` and `PUT /api/v1/profile`. It stores one profile per user through a repository interface and validates profile data in the service layer. `POST /api/v1/profile/resume/parse` forwards a PDF/DOCX CV to the AI service and returns its text. Starting an interview requires a profile and valid seeded options. The audio gateway reads these records and sends startup context to the AI stream before forwarding audio.

New interviews use adaptive scenarioVersion 2, with role, level, `behavioral`, `algorithms` or `system-design` focus, `uk`/`en` language and an interviewer voice. Behavioral covers motivation, teamwork and learning; algorithms is an oral coding interview about algorithms and time/space complexity; system design uses the candidate's CV, specialization and service/budget tradeoffs. Task-based starts (`taskId`) are rejected.

Completed AI feedback is available through authenticated `GET /api/v1/interviews/{id}/feedback`. The handler checks interview ownership before its repository calls the internal AI HTTP endpoint. Set `AI_SERVICE_HTTP_URL` to the private AI service address (`http://voice_ai:8000` in Docker Compose); it defaults to `http://localhost:8000` for local development.

`GET /api/v1/interviews/{id}/report.pdf` applies the same ownership check and returns the PDF after the RabbitMQ feedback worker has generated it. It returns 404 while the report is pending.

Authenticated `GET /api/v1/interviews?page=1&pageSize=10` returns the current user's paginated interview history. `POST /api/v1/interviews/{id}/end` requests asynchronous finalization through RabbitMQ (202, status `finalizing`); `DELETE /api/v1/interviews/{id}` removes the interview and its AI-side data.

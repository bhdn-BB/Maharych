# Database

**One PostgreSQL 17 database, `maharych`, with 11 tables.** Three services share the database, but each one owns its own tables:

| Owner | Tables | How the schema is created |
|---|---|---|
| Go API (`backend/`) | `users`, `email_verifications`, `profiles`, `interview_options`, `interviews` | GORM `AutoMigrate` at startup (`backend/src/internal/database/db.go`) |
| Python voice_ai (`voice_ai_service/`) | `conversations`, `question_records`, `interview_question_bank`, `feedback_outbox`, `feedback_reports`, `alembic_version` | Alembic at startup (`infrastructure/db/alembic/versions/0001_initial.py`, single revision `0001`) |
| feedback_worker (`feedback_service/`) | only writes to `feedback_reports` | creates no schema |

RabbitMQ is a message broker, not a database: it only carries events. The CV is not stored as a file (no S3 needed): `profiles.resume` holds the extracted text.

## Relationships

Full ER diagram with columns: [`er-diagram.png`](er-diagram.png) (draw.io source: `er-diagram.drawio`).

```mermaid
erDiagram
    users ||--o| profiles : "user_id"
    users ||--o| email_verifications : "user_id (FK)"
    users ||--o{ interviews : "user_id"
    interviews ||--o| conversations : "id = interview_id"
    conversations ||--o{ question_records : "conversation_id (FK)"
    interviews ||--o| feedback_outbox : "id = interview_id"
    interviews ||--o| feedback_reports : "id = interview_id"
    interview_question_bank }o..o{ conversations : "selected questions copied into state_json"
    interview_options }o..o{ interviews : "level / position / focus keys"
```

Real PostgreSQL foreign keys: `question_records.conversation_id → conversations.id` and `email_verifications.user_id → users.id` (`ON DELETE CASCADE`). The other relationships are logical and kept by code, because the tables belong to different services.

```
                Go API                                   Python voice_ai
┌──────────┐   ┌────────────┐                 ┌───────────────┐   ┌──────────────────┐
│ users    │──►│ profiles   │ CV, stack ─gRPC─►│ conversations │──►│ question_records │
│          │   └────────────┘                 │ state_json    │   └──────────────────┘
│          │   ┌────────────┐  interview_id   │ feedback_json │
│          │──►│ interviews │────────────────►│               │◄── interview_question_bank
└──────────┘   └────────────┘                 └───────┬───────┘     (5 questions per session)
                     ▲                                │ completion
  interview_options ─┘ (setup choices)                ▼
                                               feedback_outbox ─relay─► RabbitMQ
                                                                           │
                                               feedback_reports ◄─ PDF ─ feedback_worker
```

## Tables

Go tables have `created_at` and `updated_at`. There is no soft delete (`deleted_at`): `DELETE /api/v1/interviews/{id}` removes the interview in Go and, through the internal Voice AI HTTP API, its `conversations`, `question_records`, `feedback_outbox` and `feedback_reports` rows.

### Go API

| Table | Main columns | Purpose |
|---|---|---|
| `users` | `id`, `created_at`, `updated_at`, `email` (unique), `password` (bcrypt hash, empty for Google-only accounts), `google_sub` (unique, nullable), `email_verified` | Accounts. `email_verified` becomes true after the emailed code or a Google sign-in with a verified email. Plain passwords are never stored; the hash and `google_sub` are never returned by the API. |
| `email_verifications` | `user_id` (PK, FK → users), `code_hash`, `expires_at`, `sent_at`, `attempts` | Hash of the 6-digit email confirmation code (the code itself is not stored), expiry and attempt counter. |
| `profiles` | `user_id` (PK), `name`, `surname`, `phone_number`, `linked_in_url`, `git_hub_url`, `years_of_experience`, `tech_stack` (jsonb), `resume` (text), `created_at`, `updated_at` | Candidate profile, one per user. The CV and stack for the prompts come from here. |
| `interview_options` | `id`, `created_at`, `updated_at`, `category` + `key` (unique), `label`, `description`, `icon`, `sort_order` | Choices on the setup page: levels, positions, interview types. Seeded by `database/seed.go` when the table is empty; the `behavioral` option is added to existing databases. |
| `interviews` | `id` (uuid), `user_id`, `level`, `position`, `focus`, `language`, `voice_id`, `scenario_version`, `status`, `started_at`, `ended_at`, `created_at`, `updated_at` | The interview record on the Go side; `status` is `in_progress`, `finalizing`, `completed` or `abandoned`. |

### Python voice_ai

| Table | Main columns | Purpose |
|---|---|---|
| `conversations` | `id`, `interview_id` (unique), `state_json`, `feedback_json`, `candidate_email` (index), `position_title`, `stage`, `overall_score`, `recommendation` | Main session table. `state_json` holds the whole adaptive interview state: history, selected bank questions, clarification counters, scores. It is updated under a row lock and is the source of truth, not process memory. `feedback_json` is the summary; `overall_score` and `recommendation` are deliberate copies for SQL queries without JSON parsing. |
| `question_records` | `id`, `conversation_id` (FK, index), `topic_index`, `question`, `question_type` (behavioral/algorithms/system-design), `candidate_answer`, `score`, `comment` | One row per answer or skip: question, transcript, score, comment. |
| `interview_question_bank` | `id`, `key` + `language` (unique), `focus`, `topic_index` (0–4), `role`, `level` (`*` = any), `question`, `criteria`, `source_url`, `provenance`, `active` | Bank of anchor questions (uk/en; behavioral, algorithms, system-design) from `seeds/question_bank.py`, loaded by the initial migration; there is no admin panel. 291 questions (582 rows): 201 general (`level = *`, aimed at middle) and 30 each for junior, senior and lead. Each session picks one question for each of the 5 topics with weight `1 + 2·role match + 4·level match`; questions from the candidate's last 10 interviews of the same type are skipped while the topic has others. Selected questions are copied into `state_json`, so bank changes do not affect running interviews. `source_url` is the material the question is based on. |
| `feedback_outbox` | `interview_id` (PK), `published`, `attempts`, `created_at`, `published_at`, `last_error` | Outbox: the row is written in the same transaction as the interview completion. `feedback_relay` publishes it to RabbitMQ as a self-contained event (feedback, questions and answers) and retries on errors. |
| `feedback_reports` | `interview_id` (PK), `pdf_data` (bytea) | Finished PDF report as bytes, written by `feedback_worker`. |
| `alembic_version` | `version_num` | Service table: current Python migration revision. |

## Data path of one interview

```
1. Sign-up / sign-in          → users (+ email_verifications until the code is confirmed)
2. Profile + CV               → profiles            (voice_ai HTTP parses the CV, Go stores it)
3. Interview setup            → interviews          (choices from interview_options)
4. WebSocket → gRPC start     → conversations       (state_json + 5 questions from interview_question_bank)
5. Every answer               → question_records    + conversations.state_json update
6. Completion                 → conversations.feedback_json + feedback_outbox (one transaction)
7. relay → RabbitMQ → worker  → feedback_reports    (PDF)
```

## How to look at the data

While Docker Compose is running:

```powershell
docker compose exec db psql -U postgres -d maharych
```

```sql
\dt                                   -- list tables
\d conversations                      -- table structure
SELECT category, key, label FROM interview_options ORDER BY category, sort_order;
SELECT focus, language, topic_index, role, level, key FROM interview_question_bank ORDER BY 1, 2, 3;
SELECT id, user_id, level, position, focus, language, status FROM interviews ORDER BY started_at DESC;
SELECT interview_id, stage, overall_score FROM conversations;
SELECT interview_id, published, attempts, last_error FROM feedback_outbox;
SELECT interview_id, length(pdf_data) AS bytes FROM feedback_reports;
```

`\q` exits. These queries only read data. Profiles, answers and reports contain personal data, so use a test account for demonstrations.

In the native run without Docker, the same single database is used: all services read one `DB_NAME` from `deploy/local/.env` (see the [native runbook](../development/native-runbook.md)).

Go models: `backend/src/internal/model/`; Python models: `voice_ai_service/src/voice_ai_service/infrastructure/db/tables.py`.

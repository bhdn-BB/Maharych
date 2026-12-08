# Voice AI service

Python source is in `src/voice_ai_service/`, layered as a clean architecture; dependencies point inwards:

| Package | Role |
| --- | --- |
| `domain/` | Pydantic models, persisted `InterviewState`, provider schemas and shared errors (`errors.py`). No I/O. |
| `interfaces/` | `Protocol` ports the services depend on: repositories, LLM, speech, audio decoder/encoder, document reader. |
| `services/` | Application logic: `interview/` (session rules, locked transitions, lifecycle, storage, policy, generation, question bank), audio validation, TTS, resume, prompts, timing. |
| `infrastructure/` | Adapters: `db/` (SQLModel tables, PostgreSQL repositories, seeds, Alembic), `llm/` (Gemini), `audio/` (FFmpeg), `documents/` (LangChain loaders), `broker/` (RabbitMQ outbox relay and finish consumer). |
| `routers/`, `grpc/` | HTTP (FastAPI) and gRPC transports; map domain errors to status codes. |
| `di/` | [dishka](https://dishka.readthedocs.io/) providers and `make_container(settings)`. |

`main.py` (FastAPI + gRPC + broker tasks) and `relay.py` (standalone outbox relay) build one container per process. `APP` scope holds settings, the DB engine, provider clients and stateless services; every unit of work – an HTTP request, a gRPC stream message, a broker message, an outbox batch – opens a `REQUEST` scope with a single database session shared by the repositories and services in it.

Prompt templates live in `prompts/` at the service root and must be shipped with the application. `services/interview/session.py` owns interview transitions, `generation.py` uses the LangChain agent and structured output parser, and `policy.py` composes the interview instructions. The agent receives conversation history from the persisted snapshot as context. PostgreSQL remains the transactional source of memory, records and feedback rather than a separate agent checkpointer. `infrastructure/db/seeds/question_bank.py` holds the whole question bank and is imported by the initial migration, so keep it importable.

Copy `.env.example` to `.env` and configure the credentials and database URL. After installing `requirements.txt`, start the service from `src/` with `uvicorn voice_ai_service.main:app --reload`.

New interviews use scenarioVersion 2: five oral questions, each followed by two context-dependent clarifications, in Ukrainian or English. Gemini transcribes and evaluates complete WebM/Opus answers. The server computes a 0–100 score from correctness, completeness and reasoning, then aggregates the latest score per main question. Gemini TTS returns WAV, converted to MP3 with FFmpeg. Set `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_TTS_MODEL`, and optionally `TTS_VOICE_UK` and `TTS_VOICE_EN` (Gemini voice names such as `Kore`). A separate Google Cloud TTS key is not used. Install FFmpeg outside Docker; the image includes it. The TTS request follows the [Gemini speech API](https://ai.google.dev/gemini-api/docs/speech-generation).

The supported modes are `behavioral`, `algorithms` and `system-design`. Behavioral interviews explore motivation, teamwork and learning, using examples from work, studies or personal projects. Oral algorithms questions and their assessment cover correctness, edge cases, alternative approaches, and both time and space complexity in Big O notation; written code is not required. System design questions and their assessment use the actual CV, stack, experience and target role. AI/ML profiles emphasize AI services and inference costs, frontend profiles emphasize client architecture and API/delivery boundaries. The candidate explains service choices and budget, performance and reliability tradeoffs. Hypothetical budgets/workloads must be stated explicitly; missing CV details and current provider prices must not be invented.

Interviews use the adaptive gRPC stream with one recording per question. See [the stream contract](../docs/architecture/adaptive-interview.md).

The `tests/` directory contains unit and repository tests. The `docs/` directory is reserved (empty).

Run `alembic -c src/voice_ai_service/infrastructure/db/alembic.ini upgrade head` from this directory before starting the service outside Docker. The Docker image runs migrations on startup. A gRPC interview reuses the same AI conversation row when its `interview_id` is seen again. Repository tests run with `python -m unittest discover -s tests` and require `aiosqlite` in the test environment.

The schema is created by a single initial migration, `infrastructure/db/alembic/versions/0001_initial.py` (revision `0001`), which also seeds the question bank. Each AI conversation stores a JSON state snapshot and final feedback. The gRPC startup restores the snapshot for an existing interview ID; a successful answer commits its question record and the updated snapshot together.

Adaptive transitions reload the snapshot under a PostgreSQL row lock, committing answer records, next question, feedback and PDF outbox atomically. Every answer has a UUID and question ID; duplicates replay persisted state, conflicting payloads or stale questions are rejected. The snapshot stores digests, not raw audio. Run tests with `PYTHONPATH=src python -m unittest discover -s tests` after installing `requirements-dev.txt`.

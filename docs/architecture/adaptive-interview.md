# Adaptive interview contract, version 2

New sessions use adaptive dialogue (scenarioVersion 2). The gRPC stream rejects the old task-based scenario.

## Service boundaries

Browser → REST/WebSocket → Go (JWT, owner checks, public interview lifecycle) → gRPC → Python (dialogue, transcription, evaluation, Gemini TTS). PostgreSQL stores committed state and PDF outbox. RabbitMQ → PDF worker renders one report per interview. Auth/gateway stay in Go; no new deployment unit is introduced for TTS.

Version 2 uses explicit bounded transitions in `AdaptiveDialogue`.

## Startup and answers

`POST /api/v1/interviews` accepts `level`, `position`, `focus`, `language` (`uk` default, or `en`) and creates scenarioVersion 2. The supported modes are `behavioral`, `algorithms` and `system-design`; new starts with `taskId` are rejected. The task catalog routes are removed. Startup options are prepared by Go from owned, persisted context. Behavioral asks about motivation, teamwork and learning using the candidate's own examples. Algorithms requires oral algorithm explanations and time/space complexity. System design uses the candidate's CV, stack, experience and role, with service choices and explicit budget/workload assumptions.

First request a one-time ticket with the authenticated `POST /api/v1/interviews/{id}/audio-ticket` (valid 30 s, single use), then connect to `/api/v1/interviews/{id}/audio?ticket=...`. The JWT itself is never put in the URL; do not log the query string anyway. First send `{"type":"start_recording","answerId":"<UUID>","questionId":"<UUID>"}` and wait for the `recording` stage. That reserves the only attempt before microphone access. Then send this JSON text message, immediately followed by one complete WebM/Opus recording of at most 120 seconds:

```json
{"type":"answer","answerId":"<UUID>","questionId":"<current question UUID>"}
```

Go forwards both IDs and audio to gRPC. Python validates WebM and decoded duration, locks the conversation row, reloads state, verifies the reserved attempt and current question, calls Gemini, generates the next question/summary, and commits. Duplicate recordings and stale questions are rejected. A microphone failure can send `skip_recording` with the same IDs.

Each recorded answer to a main question or its first follow-up generates a further follow-up based on the answers so far; the answer to the second follow-up advances to the next main question. Five main questions with two follow-ups each bound the session to fifteen answers; interviews persisted before this change keep their original three main questions and one follow-up. Main questions are anchored to the question bank (about 200 bilingual entries, one topic per main question). Each recording is routed by the candidate's intent, which Gemini returns with the transcript: an answer is scored as above; "I don't know" is scored 0 (`refused`) and closes the topic; a request to repeat keeps the same question and the browser replays its saved audio (no generation, no TTS); a request to explain generates a short clarification without hinting at the answer and speaks it; silence (< 1 s of voice), an empty transcript or speech not addressed to the interviewer returns the attempt once ("not heard") and skips the question without a score the second time. Repeat and explain share a limit of two per question (a third request is assessed as an answer); counters reset with every new question ID. Corrupt or oversized recordings still consume the attempt and skip the question without a score. Scores are computed on the server from three dimensions, then averaged across answered main questions; summary generation cannot override numeric scores.

## Events and audio

JSON events use `type`, `questionId`, `answerId`, `eventId`, `stage`, `currentQuestion`, `totalQuestions` and type-specific `text`, `transcription`, `error` or `reason`. A `STAGE_UPDATE` after an answer carries `reason`: `repeat` (replay the cached question audio, or send `replay_audio` if none), `not_heard` (record again) or `skipped`. `TRANSCRIPTION` acknowledges a committed answer. `AI_TEXT` carries the next question or final summary. `STAGE_UPDATE` describes the restored/current question. `INTERVIEW_FINISHED` is a typed terminal event; `[FEEDBACK]` text parsing is unnecessary.

An `AI_AUDIO` JSON event with `questionId` and `audioMimeType: "audio/mpeg"` precedes its binary MP3. The server sends the text first, but the browser holds it until question audio finishes; if synthesis or playback fails, the text is shown immediately. The browser ignores audio for a stale question, stops playback before recording and provides manual replay if autoplay is blocked. TTS errors leave the saved question intact.

Commands: `{"type":"replay_audio","questionId":"..."}` and `{"type":"finish"}`. The UI's End button uses the owner-checked REST `POST /interviews/{id}/end`: Go sets the status `finalizing`, publishes `interview.finish.requested` to RabbitMQ and answers `202`; the client polls `GET /interviews/{id}` until the status is `completed` or `abandoned` (details in [service boundaries](service-boundaries.md)). Both paths are idempotent. A completed AI terminal event also persists the public Go status before being forwarded to the browser.

## Completion and recovery

Public statuses are `in_progress`, `finalizing` (end requested, AI still finalizing), `completed`, `abandoned`. A partial report exists when ending after an accepted answer; it sets `partial: true`. No answers means abandoned without a score/PDF. Report `score_scale` is 100 for new sessions; absent/10 means legacy scale. Questions and transcripts are returned by the existing owner-checked feedback API.

Reconnect loads the saved snapshot under the same row lock. A reserved but unfinished recording is skipped; its audio cannot be resent. A process-local session dictionary is not authoritative for adaptive state. TTS runs after commit and can be retried independently.

Voice AI's internal HTTP API only finishes, reads feedback/PDF, deletes interview data, parses resumes and previews voices; answers are accepted only through the gRPC stream, so nothing bypasses the lock/ID contract. AI HTTP and gRPC ports remain private in Compose. Go owns public status; AI owns its conversation tables. Existing Go AutoMigrate adds language/scenarioVersion while Alembic continues to own AI tables.

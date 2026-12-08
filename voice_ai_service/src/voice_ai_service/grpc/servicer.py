"""Durable interview stream: reload under a row lock for every state transition."""
import asyncio
import logging
import uuid
import time

from dishka import AsyncContainer

from voice_ai_service.domain.errors import LLMProviderError, SilentAudioError
from voice_ai_service.grpc.genproto.ai_service.v1 import ai_service_pb2 as pb
from voice_ai_service.grpc.genproto.ai_service.v1 import ai_service_pb2_grpc
from voice_ai_service.grpc.mappers import options_to_candidate, options_to_position
from voice_ai_service.services.interview.session import main_question_count
from voice_ai_service.services.interview.transition import InterviewTransition
from voice_ai_service.services.timing import format_timings, stage, start_timings
from voice_ai_service.services.tts import SpeechSynthesizer

logger = logging.getLogger(__name__)

PROVIDER_UNAVAILABLE = ("The AI service is temporarily unavailable (rate limit or outage), so your answer "
                        "was not evaluated. The question is kept — record your answer again in a minute.")
ANSWER_NOT_UNDERSTOOD = ("Your answer could not be processed (no clear speech was detected), "
                         "so this question was skipped without a score.")


NO_SPEECH = ("We could not hear you — the recording was silent (is the microphone muted or the wrong one "
             "selected?). This question was skipped without a score.")


def _causes(exc: BaseException):
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def provider_outage(exc: BaseException) -> bool:
    """True when a retryable Gemini failure (429, 5xx, timeout) is anywhere in the cause chain."""
    return any(isinstance(e, LLMProviderError) and e.retryable for e in _causes(exc))


def retry_message(exc: BaseException) -> str | None:
    """Failures that are not the candidate's answer (AI outage): keep the question and say why."""
    return PROVIDER_UNAVAILABLE if provider_outage(exc) else None


def skip_message(exc: BaseException) -> str:
    """Why an answer was skipped: a silent recording, or speech that could not be processed."""
    return NO_SPEECH if any(isinstance(e, SilentAudioError) for e in _causes(exc)) else ANSWER_NOT_UNDERSTOOD


# Why the stage changed after a recorded answer, for turns that keep the same question.
# repeat: the browser replays the question audio it already has (nothing is synthesized);
# not_heard: the recording was silent or not addressed to the interviewer, record again;
# skipped: the second such recording skipped the question without a score.
TURN_REASONS = {"repeat": "repeat", "retry": "not_heard", "skip": "skipped"}
SILENT_TURNS = frozenset({"repeat", "retry"})


def turn_kind(state, request) -> str:
    """The outcome of this request's recorded answer; empty for commands and startup."""
    return (state.get("last_turn") or {}).get("kind", "") if request.audio_data else ""


def event(kind, state, answer_id="", **kwargs):
    topic = state.get("current_topic")
    return pb.AudioStreamResponse(type=kind, stage=state["stage"],
        current_question=topic.index if topic else 0,
        total_questions=main_question_count(state) if state.get("scenario_version") == 2 else 1,
        question_id=state.get("question_id", ""), answer_id=answer_id,
        event_id=str(uuid.uuid4()), **kwargs)


async def audio_events(state, synthesizer: SpeechSynthesizer, voice_id="", timings=None):
    if state["stage"] != "questioning":
        return
    try:
        with stage("tts", timings):
            text = state.get("speech_text") or state["current_topic"].main_question
            audio = await synthesizer.synthesize(text, state.get("language", "en"), voice_id)
        yield event(pb.AudioStreamResponse.AI_AUDIO, state, ai_audio_data=audio, audio_mime_type="audio/mpeg")
    except Exception:
        logger.warning("Question speech synthesis unavailable")
        yield event(pb.AudioStreamResponse.ERROR, state,
                    error="Could not generate speech. Read the question or retry audio.")


class AIServiceServicer(ai_service_pb2_grpc.AIServiceServicer):
    """Each stream message is one unit of work: a fresh dishka REQUEST scope (one DB session)."""

    def __init__(self, container: AsyncContainer) -> None:
        self._container = container

    async def StreamInterview(self, request_iterator, context):
        synthesizer = await self._container.get(SpeechSynthesizer)
        interview_id, state = None, None
        voice_id = ""
        mime_type = "audio/webm"
        async for request in request_iterator:
            starting = state is None
            started_at = time.monotonic()
            timings = start_timings()
            try:
                async with asyncio.timeout(60):
                    async with self._container() as request_container:
                        transcript = ""
                        transition = await request_container.get(InterviewTransition)
                        if starting:
                            if not request.HasField("options"):
                                raise ValueError("First message must contain startup options")
                            opts = request.options
                            voice_id = opts.voice_id
                            interview_id = str(uuid.UUID(opts.interview_id))
                            mime_type = opts.metadata.mime_type or "audio/webm"
                            candidate, position = options_to_candidate(opts), options_to_position(opts)
                            state, text = await transition.start(
                                interview_id, candidate, position, opts.scenario_version,
                                opts.language, opts.focus,
                            )
                        else:
                            state, transcript, text = await transition.apply(
                                interview_id, request.command, request.question_id, request.answer_id,
                                bytes(request.audio_data), mime_type,
                            )
                logger.info("Interview transition committed interview_id=%s answer_id=%s processing_ms=%d",
                            interview_id, request.answer_id, round((time.monotonic() - started_at) * 1000))
                if transcript:
                    transcription_event = event(pb.AudioStreamResponse.TRANSCRIPTION, state, request.answer_id, transcription=transcript)
                    transcription_event.question_id = request.question_id
                    yield transcription_event
                if text:
                    yield event(pb.AudioStreamResponse.AI_TEXT, state, request.answer_id, ai_text=text)
                if state["stage"] in {"finished", "abandoned"}:
                    yield event(pb.AudioStreamResponse.INTERVIEW_FINISHED, state, request.answer_id)
                elif state["stage"] == "questioning":
                    kind = "" if starting else turn_kind(state, request)
                    yield event(pb.AudioStreamResponse.STAGE_UPDATE, state, request.answer_id,
                                reason=TURN_REASONS.get(kind, ""))
                    if kind not in SILENT_TURNS:
                        async for message in audio_events(state, synthesizer, voice_id, timings):
                            yield message
                else:
                    yield event(pb.AudioStreamResponse.STAGE_UPDATE, state, request.answer_id)
                timings["total"] = (time.monotonic() - started_at) * 1000
                logger.info("stage_timings interview_id=%s answer_id=%s command=%s %s", interview_id,
                            request.answer_id, "start" if starting else request.command or "answer",
                            format_timings(timings))
            except Exception as exc:
                logger.warning("Interview processing failed for interview_id=%s", interview_id, exc_info=True)
                if not starting and request.audio_data and retry_message(exc):
                    try:
                        async with asyncio.timeout(60), self._container() as request_container:
                            transition = await request_container.get(InterviewTransition)
                            state, _, _ = await transition.apply(interview_id, "release_recording", request.question_id, request.answer_id, b"", mime_type)
                        yield pb.AudioStreamResponse(type=pb.AudioStreamResponse.ERROR, answer_id=request.answer_id,
                                                     error=retry_message(exc))
                        yield event(pb.AudioStreamResponse.STAGE_UPDATE, state)
                        continue
                    except Exception:
                        logger.warning("Could not release attempt after provider outage interview_id=%s", interview_id, exc_info=True)
                elif not starting and request.audio_data:
                    try:
                        async with asyncio.timeout(60), self._container() as request_container:
                            transition = await request_container.get(InterviewTransition)
                            state, _, text = await transition.apply(interview_id, "skip_recording", request.question_id, request.answer_id, b"", mime_type)
                        yield pb.AudioStreamResponse(type=pb.AudioStreamResponse.ERROR, answer_id=request.answer_id,
                                                     error=skip_message(exc))
                        if text:
                            yield event(pb.AudioStreamResponse.AI_TEXT, state, ai_text=text)
                        if state["stage"] in {"finished", "abandoned"}:
                            yield event(pb.AudioStreamResponse.INTERVIEW_FINISHED, state)
                        else:
                            yield event(pb.AudioStreamResponse.STAGE_UPDATE, state)
                            async for message in audio_events(state, synthesizer, voice_id):
                                yield message
                        continue
                    except Exception:
                        logger.warning("Could not advance after failed recording interview_id=%s", interview_id, exc_info=True)
                yield pb.AudioStreamResponse(type=pb.AudioStreamResponse.ERROR, answer_id=request.answer_id,
                    error="Recording or processing failed. Reconnect to skip this question.")
                if starting:
                    state = None

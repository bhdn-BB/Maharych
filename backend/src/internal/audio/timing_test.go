package audio

import (
	"testing"
	"time"

	"maharych-api/src/internal/genproto/aiservicepb"
)

func fakeClock() (*answerClock, *time.Time) {
	now := time.Unix(1_700_000_000, 0)
	clock := newAnswerClock()
	clock.now = func() time.Time { return now }
	clock.logf = func(string, ...any) {}
	return clock, &now
}

func TestAnswerClockReportsMilestonesUntilNextAudio(t *testing.T) {
	clock, now := fakeClock()
	clock.start("a1")
	*now = now.Add(1200 * time.Millisecond)
	if line := clock.observe(aiservicepb.AudioStreamResponse_TRANSCRIPTION); line != "" {
		t.Fatalf("transcript must not finish the answer, got %q", line)
	}
	*now = now.Add(800 * time.Millisecond)
	clock.observe(aiservicepb.AudioStreamResponse_AI_TEXT)
	clock.observe(aiservicepb.AudioStreamResponse_STAGE_UPDATE) // ignored
	*now = now.Add(1500 * time.Millisecond)
	line := clock.observe(aiservicepb.AudioStreamResponse_AI_AUDIO)
	want := "answer_timing answer_id=a1 transcript_ms=1200 next_text_ms=2000 next_audio_ms=3500"
	if line != want {
		t.Fatalf("got %q, want %q", line, want)
	}
	if line := clock.observe(aiservicepb.AudioStreamResponse_AI_AUDIO); line != "" {
		t.Fatalf("replayed audio without a new answer must not be timed, got %q", line)
	}
}

func TestAnswerClockIgnoresEventsBeforeAnyAnswer(t *testing.T) {
	clock, _ := fakeClock()
	if line := clock.observe(aiservicepb.AudioStreamResponse_AI_AUDIO); line != "" {
		t.Fatalf("first question audio is not an answer round-trip, got %q", line)
	}
}

func TestAnswerClockEndsOnErrorAndFinish(t *testing.T) {
	for _, kind := range []aiservicepb.AudioStreamResponse_ResponseType{
		aiservicepb.AudioStreamResponse_ERROR, aiservicepb.AudioStreamResponse_INTERVIEW_FINISHED,
	} {
		clock, now := fakeClock()
		clock.start("a2")
		*now = now.Add(time.Second)
		if line := clock.observe(kind); line == "" {
			t.Fatalf("%v must close the measurement", kind)
		}
	}
}

package audio

import (
	"fmt"
	"log"
	"strings"
	"sync"
	"time"

	"maharych-api/src/internal/genproto/aiservicepb"
)

// answerClock measures, for the answer in flight, how long after the audio
// blob reached Go each response milestone was forwarded to the browser.
// The interview is sequential, so one clock per connection is enough.
// It logs durations and the client-generated answer ID only.
type answerClock struct {
	mu         sync.Mutex
	now        func() time.Time
	logf       func(string, ...any)
	answerID   string
	started    time.Time
	milestones []string
}

func newAnswerClock() *answerClock {
	return &answerClock{now: time.Now, logf: log.Printf}
}

func (c *answerClock) start(answerID string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.answerID, c.started, c.milestones = answerID, c.now(), nil
}

// observe records a forwarded response and returns the finished log line, if any.
func (c *answerClock) observe(kind aiservicepb.AudioStreamResponse_ResponseType) string {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.started.IsZero() {
		return ""
	}
	name, final := "", false
	switch kind {
	case aiservicepb.AudioStreamResponse_TRANSCRIPTION:
		name = "transcript"
	case aiservicepb.AudioStreamResponse_AI_TEXT:
		name = "next_text"
	case aiservicepb.AudioStreamResponse_AI_AUDIO:
		name, final = "next_audio", true
	case aiservicepb.AudioStreamResponse_INTERVIEW_FINISHED:
		name, final = "finished", true
	case aiservicepb.AudioStreamResponse_ERROR:
		name, final = "error", true
	default:
		return ""
	}
	c.milestones = append(c.milestones, fmt.Sprintf("%s_ms=%d", name, c.now().Sub(c.started).Milliseconds()))
	if !final {
		return ""
	}
	line := fmt.Sprintf("answer_timing answer_id=%s %s", c.answerID, strings.Join(c.milestones, " "))
	c.started, c.milestones = time.Time{}, nil
	c.logf("%s", line)
	return line
}

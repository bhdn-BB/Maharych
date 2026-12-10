package audio

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"maharych-api/src/internal/genproto/aiservicepb"
	"maharych-api/src/internal/model"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"
	"github.com/gorilla/websocket"
	"google.golang.org/grpc"
)

// recordingInterviews returns one interview and records the terminal stage saved by the stream.
type recordingInterviews struct {
	interview *model.Interview
	saveErr   error
	mu        sync.Mutex
	saved     []string
}

func (r *recordingInterviews) Get(context.Context, string, uint) (*model.Interview, error) {
	return r.interview, nil
}

func (r *recordingInterviews) SaveStreamTerminal(_ context.Context, _ *model.Interview, stage string) error {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.saved = append(r.saved, stage)
	return r.saveErr
}

func (r *recordingInterviews) savedStages() []string {
	r.mu.Lock()
	defer r.mu.Unlock()
	return append([]string(nil), r.saved...)
}

type fakeAI struct {
	stream *fakeStream
	err    error
}

func (f fakeAI) StreamInterview(context.Context, ...grpc.CallOption) (grpc.BidiStreamingClient[aiservicepb.AudioStreamRequest, aiservicepb.AudioStreamResponse], error) {
	if f.err != nil {
		return nil, f.err
	}
	return f.stream, nil
}

// rejectingStream fails every Send, as a broken AI connection does.
type rejectingStream struct{ *fakeStream }

func (rejectingStream) Send(*aiservicepb.AudioStreamRequest) error {
	return errors.New("connection reset")
}

type rejectingAI struct{ stream rejectingStream }

func (f rejectingAI) StreamInterview(context.Context, ...grpc.CallOption) (grpc.BidiStreamingClient[aiservicepb.AudioStreamRequest, aiservicepb.AudioStreamResponse], error) {
	return f.stream, nil
}

const candidateID = 7

func liveInterview() *model.Interview {
	return &model.Interview{
		ID:     uuid.MustParse("628b8e76-c5ab-4d67-854c-70c31b2eca16"),
		UserID: candidateID, Level: "middle", Position: "backend", Focus: "algorithms",
		Status: "in_progress", ScenarioVersion: 2,
	}
}

func startupFor(profiles testProfiles) *StartupBuilder {
	user := &model.User{Email: "candidate@example.com"}
	user.ID = candidateID
	return NewStartupBuilder(testUsers{user}, profiles, testOptions{
		"position:backend": {Label: "Backend"},
		"focus:algorithms": {Label: "Algorithms"},
	})
}

func completeProfile() testProfiles {
	return testProfiles{&model.Profile{UserID: candidateID, Name: "Oksana", Surname: "Shevchenko"}}
}

// serveStream exposes h.Stream on a real HTTP server and returns the ws:// URL with a fresh ticket.
func serveStream(t *testing.T, h *Handler, interviewID string) string {
	t.Helper()
	gin.SetMode(gin.TestMode)
	router := gin.New()
	router.GET("/interviews/:id/audio", h.Stream)
	srv := httptest.NewServer(router)
	t.Cleanup(srv.Close)
	ticket, err := h.tickets.Issue(candidateID, interviewID)
	if err != nil {
		t.Fatal(err)
	}
	return "ws" + strings.TrimPrefix(srv.URL, "http") + "/interviews/" + interviewID + "/audio?ticket=" + ticket
}

func dial(t *testing.T, url string) *websocket.Conn {
	t.Helper()
	client, _, err := websocket.DefaultDialer.Dial(url, nil)
	if err != nil {
		t.Fatalf("dial: %v", err)
	}
	t.Cleanup(func() { client.Close() })
	_ = client.SetReadDeadline(time.Now().Add(5 * time.Second))
	return client
}

func expectClose(t *testing.T, client *websocket.Conn, code int, reason string) {
	t.Helper()
	for {
		_, _, err := client.ReadMessage()
		if err == nil {
			continue
		}
		var closeErr *websocket.CloseError
		if !errors.As(err, &closeErr) || closeErr.Code != code || !strings.Contains(closeErr.Text, reason) {
			t.Fatalf("want close %d %q, got %v", code, reason, err)
		}
		return
	}
}

func TestStreamRejectsInvalidSetupBeforeUpgrade(t *testing.T) {
	legacy := liveInterview()
	legacy.ScenarioVersion = 1
	for _, tc := range []struct {
		name      string
		interview *model.Interview
		startup   *StartupBuilder
		status    int
	}{
		{"profile missing", liveInterview(), startupFor(testProfiles{}), http.StatusConflict},
		{"legacy interview", legacy, startupFor(completeProfile()), http.StatusUnprocessableEntity},
		{"account missing", liveInterview(), NewStartupBuilder(testUsers{}, completeProfile(), testOptions{}), http.StatusInternalServerError},
	} {
		t.Run(tc.name, func(t *testing.T) {
			h := NewHandler(&recordingInterviews{interview: tc.interview}, tc.startup, fakeAI{stream: newFakeStream()}, nil)
			ticket, _ := h.tickets.Issue(candidateID, "i-1")
			rec := httptest.NewRecorder()
			router := gin.New()
			router.GET("/interviews/:id/audio", h.Stream)
			router.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/interviews/i-1/audio?ticket="+ticket, nil))
			if rec.Code != tc.status {
				t.Fatalf("status %d: %s", rec.Code, rec.Body.String())
			}
		})
	}
}

func TestStreamRequiresWebSocketHandshake(t *testing.T) {
	h := NewHandler(&recordingInterviews{interview: liveInterview()}, startupFor(completeProfile()), fakeAI{stream: newFakeStream()}, nil)
	ticket, _ := h.tickets.Issue(candidateID, "i-1")
	gin.SetMode(gin.TestMode)
	router := gin.New()
	router.GET("/interviews/:id/audio", h.Stream)
	rec := httptest.NewRecorder()
	router.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/interviews/i-1/audio?ticket="+ticket, nil))
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("a plain HTTP request must fail the upgrade, got %d", rec.Code)
	}
}

func TestStreamClosesWhenAIServiceIsUnavailable(t *testing.T) {
	h := NewHandler(&recordingInterviews{interview: liveInterview()}, startupFor(completeProfile()), fakeAI{err: errors.New("unavailable")}, nil)
	expectClose(t, dial(t, serveStream(t, h, "i-1")), websocket.CloseInternalServerErr, "AI service unavailable")

	h = NewHandler(&recordingInterviews{interview: liveInterview()}, startupFor(completeProfile()), rejectingAI{rejectingStream{newFakeStream()}}, nil)
	expectClose(t, dial(t, serveStream(t, h, "i-1")), websocket.CloseInternalServerErr, "AI service unavailable")
}

func TestStreamRelaysAFullSession(t *testing.T) {
	stream := newFakeStream()
	interviews := &recordingInterviews{interview: liveInterview()}
	h := NewHandler(interviews, startupFor(completeProfile()), fakeAI{stream: stream}, nil)
	client := dial(t, serveStream(t, h, "i-1"))

	// The startup options are the first message on the gRPC stream.
	deadline := time.Now().Add(3 * time.Second)
	for len(stream.sentCopy()) == 0 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if sent := stream.sentCopy(); len(sent) == 0 || sent[0].Options == nil || sent[0].Options.Candidate.Name != "Oksana" {
		t.Fatalf("startup options were not sent first: %+v", sent)
	}

	// A command and an answer blob reach the AI service.
	_ = client.WriteMessage(websocket.TextMessage, []byte(`{"type":"start_recording","questionId":"q1","answerId":"a1"}`))
	_ = client.WriteMessage(websocket.TextMessage, []byte(`{"type":"answer","questionId":"q1","answerId":"a1"}`))
	_ = client.WriteMessage(websocket.PingMessage, nil) // control frames are not forwarded
	_ = client.WriteMessage(websocket.BinaryMessage, []byte("webm"))

	// Interviewer speech arrives as a JSON event followed by the audio bytes.
	stream.recv <- &aiservicepb.AudioStreamResponse{Type: aiservicepb.AudioStreamResponse_AI_AUDIO, AiAudioData: []byte("mp3"), AudioMimeType: "audio/mpeg"}
	if _, data, err := client.ReadMessage(); err != nil || !strings.Contains(string(data), `"AI_AUDIO"`) {
		t.Fatalf("audio event: %q %v", data, err)
	}
	if kind, data, err := client.ReadMessage(); err != nil || kind != websocket.BinaryMessage || string(data) != "mp3" {
		t.Fatalf("audio bytes: %d %q %v", kind, data, err)
	}

	stream.recv <- &aiservicepb.AudioStreamResponse{Type: aiservicepb.AudioStreamResponse_INTERVIEW_FINISHED, Stage: "finished"}
	if _, data, err := client.ReadMessage(); err != nil || !strings.Contains(string(data), `"INTERVIEW_FINISHED"`) {
		t.Fatalf("finish event: %q %v", data, err)
	}
	if got := interviews.savedStages(); len(got) != 1 || got[0] != "finished" {
		t.Fatalf("terminal stage not saved: %v", got)
	}

	// Client frames travel on their own goroutine; wait until both reached the AI stream.
	relayed := func() (commands, blobs int) {
		for _, r := range stream.sentCopy() {
			if r.Command == "start_recording" && r.AnswerId == "a1" {
				commands++
			}
			if string(r.AudioData) == "webm" && r.AnswerId == "a1" {
				blobs++
			}
		}
		return commands, blobs
	}
	deadline = time.Now().Add(3 * time.Second)
	for c, b := relayed(); (c != 1 || b != 1) && time.Now().Before(deadline); c, b = relayed() {
		time.Sleep(10 * time.Millisecond)
	}
	if c, b := relayed(); c != 1 || b != 1 {
		t.Fatalf("client frames not relayed: %+v", stream.sentCopy())
	}
}

func TestStreamReportsAFailedResultSave(t *testing.T) {
	stream := newFakeStream()
	interviews := &recordingInterviews{interview: liveInterview(), saveErr: errors.New("database is down")}
	client := dial(t, serveStream(t, NewHandler(interviews, startupFor(completeProfile()), fakeAI{stream: stream}, nil), "i-1"))
	stream.recv <- &aiservicepb.AudioStreamResponse{Type: aiservicepb.AudioStreamResponse_INTERVIEW_FINISHED, Stage: "finished"}
	expectClose(t, client, websocket.CloseInternalServerErr, "could not save interview result")
}

func TestBridgeRejectsMalformedJSON(t *testing.T) {
	client, finished := startBridge(t, newFakeStream())
	_ = client.WriteMessage(websocket.TextMessage, []byte(`{"type":`))
	expectClose(t, client, websocket.CloseProtocolError, "malformed message")
	waitFor(t, finished, "bridge shutdown")
}

func TestBridgeStopsWhenAIStreamRejectsFrames(t *testing.T) {
	stream := rejectingStream{newFakeStream()}
	finished := make(chan struct{})
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ws, err := (&websocket.Upgrader{}).Upgrade(w, r, nil)
		if err != nil {
			return
		}
		NewBridge(ws, stream).Run(stream.cancel)
		close(finished)
	}))
	t.Cleanup(srv.Close)
	client := dial(t, "ws"+strings.TrimPrefix(srv.URL, "http"))
	_ = client.WriteMessage(websocket.TextMessage, []byte(`{"type":"finish"}`))
	waitFor(t, finished, "bridge shutdown after a command could not be sent")

	srv2 := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ws, err := (&websocket.Upgrader{}).Upgrade(w, r, nil)
		if err != nil {
			return
		}
		NewBridge(ws, rejectingStream{newFakeStream()}).Run(func() {})
	}))
	t.Cleanup(srv2.Close)
	blobClient := dial(t, "ws"+strings.TrimPrefix(srv2.URL, "http"))
	_ = blobClient.WriteMessage(websocket.BinaryMessage, []byte("webm"))
	if _, _, err := blobClient.ReadMessage(); err == nil {
		t.Fatal("the bridge must close after an audio frame could not be sent")
	}
}

func TestBridgePingsAndEnforcesTheSessionLimit(t *testing.T) {
	oldPing, oldLimit := pingInterval, maxSessionDuration
	pingInterval, maxSessionDuration = 50*time.Millisecond, 400*time.Millisecond
	t.Cleanup(func() { pingInterval, maxSessionDuration = oldPing, oldLimit })

	client, finished := startBridge(t, newFakeStream())
	pinged := make(chan struct{}, 1)
	client.SetPingHandler(func(string) error {
		select {
		case pinged <- struct{}{}:
		default:
		}
		return nil
	})
	_ = client.SetReadDeadline(time.Now().Add(5 * time.Second))
	expectClose(t, client, websocket.CloseNormalClosure, "session time limit reached")
	waitFor(t, pinged, "a keep-alive ping")
	waitFor(t, finished, "bridge shutdown")
}

func TestBridgeStopsWhenClientIsGone(t *testing.T) {
	stream := newFakeStream()
	client, finished := startBridge(t, stream)
	_ = client.Close() // the AI event below can no longer be delivered
	stream.recv <- &aiservicepb.AudioStreamResponse{Type: aiservicepb.AudioStreamResponse_AI_TEXT, AiText: "late"}
	waitFor(t, finished, "bridge shutdown")
}

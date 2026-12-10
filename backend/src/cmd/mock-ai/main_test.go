package main

import (
	"context"
	"net"
	"strings"
	"testing"
	"time"

	"maharych-api/src/internal/genproto/aiservicepb"

	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
)

func startMock(t *testing.T) aiservicepb.AIServiceClient {
	t.Helper()
	oldT, oldThink, oldFeedback := delayTranscribe, delayThink, delayFeedback
	delayTranscribe, delayThink, delayFeedback = 0, 0, 0
	t.Cleanup(func() { delayTranscribe, delayThink, delayFeedback = oldT, oldThink, oldFeedback })

	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	srv := newServer()
	go func() { _ = srv.Serve(ln) }()
	t.Cleanup(srv.Stop)
	conn, err := grpc.NewClient(ln.Addr().String(), grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	return aiservicepb.NewAIServiceClient(conn)
}

func TestMockRunsAWholeInterview(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	stream, err := startMock(t).StreamInterview(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if err := stream.Send(&aiservicepb.AudioStreamRequest{Options: &aiservicepb.AudioStreamStartupOptions{
		Candidate: &aiservicepb.CandidateInfo{Name: "Oksana", Surname: "Shevchenko"},
		Position: &aiservicepb.PositionInfo{
			Title: "Backend", Grade: aiservicepb.Grade_GRADE_SENIOR, Department: "Platform",
			RequiredSkills: []string{"Go", "PostgreSQL"},
		},
	}}); err != nil {
		t.Fatal(err)
	}
	if first, err := stream.Recv(); err != nil || first.Stage != stageQuestioning {
		t.Fatalf("first message: %+v %v", first, err)
	}
	greeting, err := stream.Recv()
	if err != nil || !strings.Contains(greeting.AiText, "Hello, Oksana!") || !strings.Contains(greeting.AiText, "Go, PostgreSQL") {
		t.Fatalf("greeting: %+v %v", greeting, err)
	}

	// Empty frames are ignored; every chunksPerAnswer audio frames complete one answer.
	_ = stream.Send(&aiservicepb.AudioStreamRequest{})
	for i := 0; i < totalTopics*chunksPerAnswer; i++ {
		if err := stream.Send(&aiservicepb.AudioStreamRequest{AudioData: []byte{1}}); err != nil {
			t.Fatal(err)
		}
	}
	var transcriptions int
	for {
		msg, err := stream.Recv()
		if err != nil {
			t.Fatalf("stream ended early after %d transcriptions: %v", transcriptions, err)
		}
		if msg.Type == aiservicepb.AudioStreamResponse_TRANSCRIPTION {
			transcriptions++
		}
		if strings.HasPrefix(msg.AiText, "[FEEDBACK] Oksana") {
			if !strings.Contains(msg.AiText, "senior Backend") {
				t.Fatalf("feedback: %q", msg.AiText)
			}
			break
		}
	}
	if transcriptions != totalTopics {
		t.Fatalf("transcriptions: %d", transcriptions)
	}
	if err := stream.CloseSend(); err != nil {
		t.Fatal(err)
	}
}

func TestMockRequiresStartupOptionsFirst(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	stream, err := startMock(t).StreamInterview(ctx)
	if err != nil {
		t.Fatal(err)
	}
	_ = stream.Send(&aiservicepb.AudioStreamRequest{AudioData: []byte{1}})
	msg, err := stream.Recv()
	if err != nil || msg.Type != aiservicepb.AudioStreamResponse_ERROR {
		t.Fatalf("want an error event, got %+v %v", msg, err)
	}
}

func TestMockGreetingWithoutSkillsAndGradeNames(t *testing.T) {
	greeting := buildGreeting(&session{candidateName: "Ada Lovelace", grade: "junior", positionTitle: "Data"})
	if !strings.Contains(greeting, "Hello, Ada!") || !strings.Contains(greeting, "your skills") {
		t.Fatalf("greeting: %q", greeting)
	}
	for grade, want := range map[aiservicepb.Grade]string{
		aiservicepb.Grade_GRADE_INTERN: "intern", aiservicepb.Grade_GRADE_JUNIOR: "junior",
		aiservicepb.Grade_GRADE_MIDDLE: "middle", aiservicepb.Grade_GRADE_SENIOR: "senior",
		aiservicepb.Grade_GRADE_LEAD: "lead", aiservicepb.Grade_GRADE_UNSPECIFIED: "middle",
	} {
		if got := gradeString(grade); got != want {
			t.Errorf("gradeString(%v) = %q", grade, got)
		}
	}
}

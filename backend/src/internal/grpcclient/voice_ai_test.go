package grpcclient

import (
	"context"
	"net"
	"testing"
	"time"

	"maharych-api/src/internal/genproto/aiservicepb"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

func TestConnectReachesAIService(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	server := grpc.NewServer()
	aiservicepb.RegisterAIServiceServer(server, aiservicepb.UnimplementedAIServiceServer{})
	go func() { _ = server.Serve(ln) }()
	defer server.Stop()

	client, closer, err := Connect(ln.Addr().String())
	if err != nil {
		t.Fatalf("Connect: %v", err)
	}
	defer closer()

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	stream, err := client.StreamInterview(ctx)
	if err != nil {
		t.Fatalf("open stream: %v", err)
	}
	if _, err := stream.Recv(); status.Code(err) != codes.Unimplemented {
		t.Fatalf("expected the call to reach the server (Unimplemented), got %v", err)
	}
}

func TestConnectRejectsMalformedTarget(t *testing.T) {
	if _, _, err := Connect("dns://bad host\x00"); err == nil {
		t.Fatal("malformed target was accepted")
	}
}

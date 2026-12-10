package broker

import (
	"context"
	"errors"
	"fmt"
	"os"
	"strings"
	"sync"
	"testing"
	"time"
)

const unreachable = "amqp://guest:guest@127.0.0.1:1/"

func TestPublishReportsUnreachableBroker(t *testing.T) {
	c := New(unreachable)
	defer c.Close()
	if err := c.Publish(context.Background(), FinishedKey, []byte(`{}`)); err == nil || !strings.Contains(err.Error(), "connect to broker") {
		t.Fatalf("expected connection error, got %v", err)
	}
}

func TestConsumeStopsWhenContextEnds(t *testing.T) {
	c := New(unreachable)
	ctx, cancel := context.WithTimeout(context.Background(), 1500*time.Millisecond)
	defer cancel()
	done := make(chan struct{})
	go func() {
		c.Consume(ctx, "q", "k", func(context.Context, []byte) error { return nil })
		close(done)
	}()
	select {
	case <-done:
	case <-time.After(10 * time.Second):
		t.Fatal("Consume kept retrying after the context ended")
	}
}

func TestCloseWithoutConnection(t *testing.T) {
	New(unreachable).Close()
}

// rabbit returns a client for TEST_RABBITMQ_URL or skips the test.
func rabbit(t *testing.T) *Client {
	t.Helper()
	url := os.Getenv("TEST_RABBITMQ_URL")
	if url == "" {
		t.Skip("TEST_RABBITMQ_URL is not set")
	}
	c := New(url)
	t.Cleanup(c.Close)
	return c
}

func deleteQueue(t *testing.T, c *Client, queue string) {
	conn, err := c.connection()
	if err != nil {
		return
	}
	if ch, err := conn.Channel(); err == nil {
		_, _ = ch.QueueDelete(queue, false, false, false)
		_ = ch.Close()
	}
}

func TestPublishWithoutBoundQueueIsUnroutable(t *testing.T) {
	c := rabbit(t)
	key := fmt.Sprintf("test.unrouted.%d", time.Now().UnixNano())
	if err := c.Publish(context.Background(), key, []byte(`{}`)); !errors.Is(err, ErrUnroutable) {
		t.Fatalf("expected ErrUnroutable, got %v", err)
	}
}

func TestConsumeAcksRequeuesAndDiscards(t *testing.T) {
	c := rabbit(t)
	suffix := time.Now().UnixNano()
	queue, key := fmt.Sprintf("test.queue.%d", suffix), fmt.Sprintf("test.key.%d", suffix)
	t.Cleanup(func() { deleteQueue(t, c, queue) })

	var mu sync.Mutex
	seen := map[string]int{}
	handled := make(chan string, 10)
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	go c.Consume(ctx, queue, key, func(_ context.Context, body []byte) error {
		mu.Lock()
		seen[string(body)]++
		n := seen[string(body)]
		mu.Unlock()
		switch {
		case string(body) == "retry" && n == 1:
			return errors.New("temporary failure")
		case string(body) == "bad":
			handled <- "bad"
			return ErrDiscard
		}
		handled <- string(body)
		return nil
	})

	// The queue exists once the consumer declared it; publishing earlier would be unroutable.
	deadline := time.Now().Add(10 * time.Second)
	for {
		err := c.Publish(ctx, key, []byte("ok"))
		if err == nil {
			break
		}
		if !errors.Is(err, ErrUnroutable) || time.Now().After(deadline) {
			t.Fatalf("publish: %v", err)
		}
		time.Sleep(100 * time.Millisecond)
	}
	for _, body := range []string{"retry", "bad"} {
		if err := c.Publish(ctx, key, []byte(body)); err != nil {
			t.Fatalf("publish %s: %v", body, err)
		}
	}
	got := map[string]bool{}
	for len(got) < 3 {
		select {
		case b := <-handled:
			got[b] = true
		case <-ctx.Done():
			t.Fatalf("handled only %v", got)
		}
	}
	mu.Lock()
	defer mu.Unlock()
	if seen["retry"] != 2 || seen["bad"] != 1 || seen["ok"] != 1 {
		t.Fatalf("unexpected deliveries: %v", seen)
	}
}

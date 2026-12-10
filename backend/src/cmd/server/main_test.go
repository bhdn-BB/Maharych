package main

import (
	"context"
	"encoding/json"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"maharych-api/src/internal/config"
	"maharych-api/src/internal/testdb"
)

func testConfig(t *testing.T) *config.Config {
	t.Helper()
	return &config.Config{
		JWTSecret:         "server-wiring-test-secret-0123456789abcdef",
		CORSOrigins:       []string{"http://localhost:8090"},
		DB:                config.DB{URL: testdb.DSN(t, "test_server")},
		AIServiceGRPCAddr: "127.0.0.1:1",
		AIServiceHTTPURL:  "http://127.0.0.1:1",
		RabbitMQURL:       os.Getenv("TEST_RABBITMQ_URL"),
		SMTP:              config.SMTP{Host: "127.0.0.1", Port: "1", User: "noreply@example.com", Password: "secret", From: "Maharych"},
	}
}

func TestNewAppWiresPublicAndProtectedRoutes(t *testing.T) {
	a, err := newApp(testConfig(t))
	if err != nil {
		t.Fatalf("newApp: %v", err)
	}
	defer a.close()

	call := func(method, path string, header map[string]string) *httptest.ResponseRecorder {
		req := httptest.NewRequest(method, path, nil)
		for k, v := range header {
			req.Header.Set(k, v)
		}
		rec := httptest.NewRecorder()
		a.router.ServeHTTP(rec, req)
		return rec
	}

	if rec := call(http.MethodGet, "/api/v1/health", nil); rec.Code != http.StatusOK {
		t.Errorf("health: %d", rec.Code)
	}
	rec := call(http.MethodGet, "/api/v1/interview-options", nil)
	var options struct{ Levels, Positions, Focuses []any }
	if rec.Code != http.StatusOK || json.Unmarshal(rec.Body.Bytes(), &options) != nil || len(options.Levels) != 4 || len(options.Focuses) != 3 {
		t.Errorf("seeded options: %d %s", rec.Code, rec.Body.String())
	}
	for _, path := range []string{"/api/v1/profile", "/api/v1/interviews", "/api/v1/voices/anna/preview"} {
		if rec := call(http.MethodGet, path, nil); rec.Code != http.StatusUnauthorized {
			t.Errorf("%s without a token: %d", path, rec.Code)
		}
	}
	if rec := call(http.MethodGet, "/api/v1/interviews/x/audio", nil); rec.Code != http.StatusUnauthorized {
		t.Errorf("audio socket without a ticket: %d", rec.Code)
	}
	if rec := call(http.MethodGet, "/swagger/index.html", nil); rec.Code != http.StatusOK {
		t.Errorf("swagger UI: %d", rec.Code)
	}
	preflight := call(http.MethodOptions, "/api/v1/profile", map[string]string{
		"Origin": "http://localhost:8090", "Access-Control-Request-Method": "PUT",
	})
	if preflight.Header().Get("Access-Control-Allow-Origin") != "http://localhost:8090" {
		t.Errorf("CORS preflight: %d %v", preflight.Code, preflight.Header())
	}
}

func TestNewAppWithoutOptionalServices(t *testing.T) {
	cfg := testConfig(t)
	cfg.RabbitMQURL, cfg.SMTP = "", config.SMTP{}
	a, err := newApp(cfg)
	if err != nil {
		t.Fatalf("newApp: %v", err)
	}
	a.close()
}

func TestNewAppReportsBadSettings(t *testing.T) {
	cfg := testConfig(t)
	cfg.SMTP.From = "<broken@"
	if _, err := newApp(cfg); err == nil || !strings.Contains(err.Error(), "smtp") {
		t.Errorf("invalid SMTP_FROM: %v", err)
	}
	cfg = testConfig(t)
	cfg.DB.URL = "host=127.0.0.1 port=1 user=x dbname=x sslmode=disable connect_timeout=2"
	if _, err := newApp(cfg); err == nil || !strings.Contains(err.Error(), "database connection failed") {
		t.Errorf("unreachable database: %v", err)
	}
}

func TestRunServesUntilCancelledAndReportsBusyPort(t *testing.T) {
	cfg := testConfig(t)

	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := ln.Addr().String()
	_ = ln.Close()

	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- run(ctx, cfg, addr) }()
	deadline := time.Now().Add(10 * time.Second)
	for {
		res, err := http.Get("http://" + addr + "/api/v1/health")
		if err == nil {
			_ = res.Body.Close()
			if res.StatusCode != http.StatusOK {
				t.Fatalf("health over HTTP: %d", res.StatusCode)
			}
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("server did not start: %v", err)
		}
		time.Sleep(50 * time.Millisecond)
	}
	cancel()
	if err := <-done; err != nil {
		t.Fatalf("graceful shutdown: %v", err)
	}

	busy, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer busy.Close()
	if err := run(context.Background(), cfg, busy.Addr().String()); err == nil || !strings.Contains(err.Error(), "server failed to start") {
		t.Fatalf("busy port: %v", err)
	}

	cfg.DB.URL = "host=127.0.0.1 port=1 user=x dbname=x sslmode=disable connect_timeout=2"
	if err := run(context.Background(), cfg, "127.0.0.1:0"); err == nil {
		t.Fatal("run must fail without a database")
	}
}

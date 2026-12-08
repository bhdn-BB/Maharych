package auth

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/gin-gonic/gin"
)

func TestEmailVerificationHTTPContract(t *testing.T) {
	gin.SetMode(gin.TestMode)
	f := newVerificationFixture()
	handler := NewHandler(f.svc)
	router := gin.New()
	router.POST("/auth/register", handler.Register)
	router.POST("/auth/login", handler.Login)
	router.POST("/auth/verify-email", handler.VerifyEmail)
	router.POST("/auth/resend-code", handler.ResendCode)

	post := func(path, body string) (int, map[string]any) {
		t.Helper()
		req := httptest.NewRequest(http.MethodPost, path, bytes.NewBufferString(body))
		req.Header.Set("Content-Type", "application/json")
		res := httptest.NewRecorder()
		router.ServeHTTP(res, req)
		var payload map[string]any
		_ = json.Unmarshal(res.Body.Bytes(), &payload)
		return res.Code, payload
	}

	code, body := post("/auth/register", `{"email":"a@example.com","password":"Secret-Password1"}`)
	if code != http.StatusAccepted || body["verification_required"] != true || body["token"] != nil {
		t.Fatalf("register: %d %v", code, body)
	}
	code, body = post("/auth/login", `{"email":"a@example.com","password":"Secret-Password1"}`)
	if code != http.StatusForbidden || body["code"] != "email_not_confirmed" {
		t.Fatalf("login before confirmation: %d %v", code, body)
	}
	code, body = post("/auth/verify-email", `{"email":"a@example.com","password":"Secret-Password1","code":"12ab"}`)
	if code != http.StatusBadRequest || body["code"] != "invalid_code" {
		t.Fatalf("malformed code: %d %v", code, body)
	}
	code, body = post("/auth/verify-email", `{"email":"a@example.com","password":"Secret-Password1","code":"`+f.mailer.lastCode(t)+`"}`)
	if code != http.StatusOK || body["token"] == "" || body["token"] == nil {
		t.Fatalf("verify: %d %v", code, body)
	}
	if code, _ = post("/auth/resend-code", `{"email":"nobody@example.com"}`); code != http.StatusAccepted {
		t.Fatalf("resend for unknown email: %d", code)
	}
}

package auth

import (
	"bytes"
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"testing"

	"maharych-api/src/internal/model"

	"github.com/gin-gonic/gin"
)

// failingSaveUsers lets registration work but fails when the confirmed account is saved.
type failingSaveUsers struct{ *memoryUsers }

func (failingSaveUsers) Save(context.Context, *model.User) error {
	return errors.New("database is down")
}

// failingUpsertCodes cannot store a new code.
type failingUpsertCodes struct{ *memoryCodes }

func (failingUpsertCodes) Upsert(context.Context, *model.EmailVerification) error {
	return errors.New("database is down")
}

func verificationRouter(svc *Service) func(path, body string) int {
	gin.SetMode(gin.TestMode)
	h := NewHandler(svc)
	router := gin.New()
	router.POST("/auth/verify-email", h.VerifyEmail)
	router.POST("/auth/resend-code", h.ResendCode)
	return func(path, body string) int {
		req := httptest.NewRequest(http.MethodPost, path, bytes.NewBufferString(body))
		req.Header.Set("Content-Type", "application/json")
		rec := httptest.NewRecorder()
		router.ServeHTTP(rec, req)
		return rec.Code
	}
}

const (
	account  = `"email":"a@example.com","password":"Secret-Password1"`
	verifyOK = `{` + account + `,"code":"123456"}`
)

func TestVerifyEmailHandlerErrors(t *testing.T) {
	f := newVerificationFixture()
	if _, _, err := f.svc.Register(context.Background(), "a@example.com", "Secret-Password1"); err != nil {
		t.Fatal(err)
	}
	post := verificationRouter(f.svc)

	if code := post("/auth/verify-email", `{`); code != http.StatusBadRequest {
		t.Errorf("malformed JSON: %d", code)
	}
	if code := post("/auth/verify-email", `{"email":"a@example.com","password":"Wrong-Password1","code":"123456"}`); code != http.StatusUnauthorized {
		t.Errorf("wrong password: %d", code)
	}
	if code := post("/auth/verify-email", `{`+account+`,"code":"654321"}`); code != http.StatusBadRequest {
		t.Errorf("wrong code: %d", code)
	}

	broken := newVerificationFixture()
	broken.svc.repo = failingSaveUsers{broken.users}
	if _, _, err := broken.svc.Register(context.Background(), "a@example.com", "Secret-Password1"); err != nil {
		t.Fatal(err)
	}
	if code := verificationRouter(broken.svc)("/auth/verify-email", verifyOK); code != http.StatusInternalServerError {
		t.Errorf("storage failure: %d", code)
	}
}

func TestResendCodeHandlerErrors(t *testing.T) {
	f := newVerificationFixture()
	if _, _, err := f.svc.Register(context.Background(), "a@example.com", "Secret-Password1"); err != nil {
		t.Fatal(err)
	}
	post := verificationRouter(f.svc)
	if code := post("/auth/resend-code", `{"email":`); code != http.StatusBadRequest {
		t.Errorf("malformed JSON: %d", code)
	}

	f.clock = f.clock.Add(verificationResendWait) // the resend window is open again
	f.mailer.fail = true
	if code := post("/auth/resend-code", `{"email":"a@example.com"}`); code != http.StatusBadGateway {
		t.Errorf("mail failure: %d", code)
	}
	if _, ok := f.codes.rows[1]; ok {
		t.Error("an undelivered code must be removed so the user can retry")
	}

	f.mailer.fail = false
	f.svc.codes = failingUpsertCodes{f.codes}
	if code := post("/auth/resend-code", `{"email":"a@example.com"}`); code != http.StatusInternalServerError {
		t.Errorf("storage failure: %d", code)
	}
}

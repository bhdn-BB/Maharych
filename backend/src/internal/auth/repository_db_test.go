package auth

import (
	"context"
	"errors"
	"regexp"
	"testing"
	"time"

	"maharych-api/src/internal/model"
	"maharych-api/src/internal/testdb"

	"gorm.io/gorm"
)

func TestUserRepositoryRoundTrip(t *testing.T) {
	db := testdb.Open(t, "test_auth")
	repo := NewUserRepository(db)
	ctx := context.Background()

	sub := "google-subject-1"
	user := &model.User{Email: "a@example.com", GoogleSub: &sub}
	if err := repo.Create(ctx, user); err != nil || user.ID == 0 {
		t.Fatalf("Create: id=%d err=%v", user.ID, err)
	}
	for name, find := range map[string]func() (*model.User, error){
		"id":         func() (*model.User, error) { return repo.FindByID(ctx, user.ID) },
		"email":      func() (*model.User, error) { return repo.FindByEmail(ctx, "a@example.com") },
		"google sub": func() (*model.User, error) { return repo.FindByGoogleSub(ctx, sub) },
	} {
		got, err := find()
		if err != nil || got.ID != user.ID {
			t.Fatalf("find by %s: %+v, %v", name, got, err)
		}
	}

	user.EmailVerified = true
	if err := repo.Save(ctx, user); err != nil {
		t.Fatalf("Save: %v", err)
	}
	if got, _ := repo.FindByID(ctx, user.ID); !got.EmailVerified {
		t.Fatal("Save did not persist email_verified")
	}
	if _, err := repo.FindByEmail(ctx, "missing@example.com"); !errors.Is(err, gorm.ErrRecordNotFound) {
		t.Fatalf("missing user: %v", err)
	}
	if err := repo.Create(ctx, &model.User{Email: "a@example.com"}); err == nil {
		t.Fatal("duplicate e-mail was accepted")
	}
}

func TestVerificationRepositoryLimitsAttempts(t *testing.T) {
	db := testdb.Open(t, "test_auth")
	ctx := context.Background()
	user := &model.User{Email: "code@example.com"}
	if err := NewUserRepository(db).Create(ctx, user); err != nil {
		t.Fatal(err)
	}
	codes := NewVerificationRepository(db)
	now := time.Now().UTC().Truncate(time.Second)
	if err := codes.Upsert(ctx, &model.EmailVerification{UserID: user.ID, CodeHash: "first", ExpiresAt: now.Add(time.Minute), SentAt: now}); err != nil {
		t.Fatalf("Upsert: %v", err)
	}
	if ok, err := codes.ConsumeAttempt(ctx, user.ID, 2); !ok || err != nil {
		t.Fatalf("first attempt: %v %v", ok, err)
	}
	// A resend replaces the code and resets the counter.
	if err := codes.Upsert(ctx, &model.EmailVerification{UserID: user.ID, CodeHash: "second", ExpiresAt: now.Add(time.Minute), SentAt: now}); err != nil {
		t.Fatalf("second Upsert: %v", err)
	}
	got, err := codes.Get(ctx, user.ID)
	if err != nil || got.CodeHash != "second" || got.Attempts != 0 {
		t.Fatalf("Get after resend: %+v, %v", got, err)
	}
	for i, want := range []bool{true, true, false} {
		if ok, err := codes.ConsumeAttempt(ctx, user.ID, 2); ok != want || err != nil {
			t.Fatalf("attempt %d: got %v (%v), want %v", i+1, ok, err, want)
		}
	}
	if err := codes.Delete(ctx, user.ID); err != nil {
		t.Fatalf("Delete: %v", err)
	}
	if _, err := codes.Get(ctx, user.ID); !errors.Is(err, gorm.ErrRecordNotFound) {
		t.Fatalf("code still present: %v", err)
	}
}

func TestRandomCodeHasSixDigits(t *testing.T) {
	re := regexp.MustCompile(`^\d{6}$`)
	for i := 0; i < 50; i++ {
		code, err := randomCode()
		if err != nil || !re.MatchString(code) {
			t.Fatalf("randomCode() = %q, %v", code, err)
		}
	}
}

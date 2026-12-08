package auth

import (
	"context"
	"errors"
	"regexp"
	"strings"
	"testing"
	"time"

	"maharych-api/src/internal/model"

	"gorm.io/gorm"
)

type memoryCodes struct {
	rows map[uint]*model.EmailVerification
}

func (r *memoryCodes) Get(_ context.Context, id uint) (*model.EmailVerification, error) {
	if v, ok := r.rows[id]; ok {
		copied := *v
		return &copied, nil
	}
	return nil, gorm.ErrRecordNotFound
}
func (r *memoryCodes) Upsert(_ context.Context, v *model.EmailVerification) error {
	copied := *v
	r.rows[v.UserID] = &copied
	return nil
}
func (r *memoryCodes) ConsumeAttempt(_ context.Context, id uint, limit int) (bool, error) {
	v, ok := r.rows[id]
	if !ok || v.Attempts >= limit {
		return false, nil
	}
	v.Attempts++
	return true, nil
}
func (r *memoryCodes) Delete(_ context.Context, id uint) error {
	delete(r.rows, id)
	return nil
}

type sentMail struct{ to, subject, body string }

type memoryMailer struct {
	sent []sentMail
	fail bool
}

func (m *memoryMailer) Send(_ context.Context, to, subject, body string) error {
	if m.fail {
		return errors.New("smtp down")
	}
	m.sent = append(m.sent, sentMail{to, subject, body})
	return nil
}

var sixDigits = regexp.MustCompile(`\b\d{6}\b`)

func (m *memoryMailer) lastCode(t *testing.T) string {
	t.Helper()
	if len(m.sent) == 0 {
		t.Fatal("no email was sent")
	}
	code := sixDigits.FindString(m.sent[len(m.sent)-1].body)
	if code == "" {
		t.Fatal("email has no 6-digit code")
	}
	return code
}

type verificationFixture struct {
	svc    *Service
	users  *memoryUsers
	codes  *memoryCodes
	mailer *memoryMailer
	clock  time.Time
}

func newVerificationFixture() *verificationFixture {
	f := &verificationFixture{
		users:  &memoryUsers{},
		codes:  &memoryCodes{rows: map[uint]*model.EmailVerification{}},
		mailer: &memoryMailer{},
		clock:  time.Date(2026, 11, 27, 12, 0, 0, 0, time.UTC),
	}
	f.svc = NewService(f.users, "shared-secret-for-tests", "").WithEmailVerification(f.codes, f.mailer)
	f.svc.now = func() time.Time { return f.clock }
	f.svc.newCode = func() (string, error) { return "123456", nil }
	return f
}

func TestRegistrationRequiresEmailCode(t *testing.T) {
	f := newVerificationFixture()
	ctx := context.Background()

	user, token, err := f.svc.Register(ctx, "Candidate@Example.com", "Secret-Password1")
	if err != nil || token != "" || user.EmailVerified {
		t.Fatalf("register must not sign in before confirmation: token=%q verified=%v err=%v", token, user.EmailVerified, err)
	}
	mail := f.mailer.sent[0]
	if mail.to != "candidate@example.com" || mail.subject != verificationSubject || !strings.Contains(mail.body, "10 minutes") {
		t.Fatalf("unexpected email: %+v", mail)
	}
	if stored := f.codes.rows[user.ID]; strings.Contains(stored.CodeHash, f.mailer.lastCode(t)) {
		t.Fatal("the code must be stored hashed")
	}

	if _, _, err := f.svc.Login(ctx, user.Email, "Secret-Password1"); !errors.Is(err, ErrEmailUnconfirmed) {
		t.Fatalf("login before confirmation: %v", err)
	}
	if len(f.mailer.sent) != 1 {
		t.Fatal("login within a minute must not send another code")
	}

	code := f.mailer.lastCode(t)
	if _, _, err := f.svc.VerifyEmail(ctx, user.Email, "Wrong-Password1", code); !errors.Is(err, ErrInvalidCredentials) {
		t.Fatalf("verification must require the password: %v", err)
	}
	if _, _, err := f.svc.VerifyEmail(ctx, user.Email, "Secret-Password1", "654321"); !errors.Is(err, ErrInvalidCode) {
		t.Fatalf("wrong code: %v", err)
	}
	verified, token, err := f.svc.VerifyEmail(ctx, "CANDIDATE@example.com", "Secret-Password1", code)
	if err != nil || token == "" || !verified.EmailVerified {
		t.Fatalf("verify: token=%q err=%v", token, err)
	}
	if _, ok := f.codes.rows[user.ID]; ok {
		t.Fatal("a used code must be deleted")
	}
	if _, token, err := f.svc.Login(ctx, user.Email, "Secret-Password1"); err != nil || token == "" {
		t.Fatalf("login after confirmation: %v", err)
	}
	if _, _, err := f.svc.Register(ctx, user.Email, "Another-Password2"); !errors.Is(err, ErrEmailAlreadyRegistered) {
		t.Fatalf("a confirmed email cannot be registered again: %v", err)
	}
}

func TestCodeExpiresAndLimitsAttempts(t *testing.T) {
	f := newVerificationFixture()
	ctx := context.Background()
	codes := []string{"111111", "222222"}
	f.svc.newCode = func() (string, error) {
		code := codes[0]
		codes = codes[1:]
		return code, nil
	}
	user, _, _ := f.svc.Register(ctx, "a@example.com", "Secret-Password1")

	for i := 0; i < verificationMaxTries; i++ {
		if _, _, err := f.svc.VerifyEmail(ctx, user.Email, "Secret-Password1", "999999"); !errors.Is(err, ErrInvalidCode) {
			t.Fatalf("attempt %d: %v", i, err)
		}
	}
	if _, _, err := f.svc.VerifyEmail(ctx, user.Email, "Secret-Password1", "111111"); !errors.Is(err, ErrInvalidCode) {
		t.Fatal("the right code must be refused after too many attempts")
	}

	if err := f.svc.ResendCode(ctx, user.Email); err != nil || len(f.mailer.sent) != 1 {
		t.Fatalf("resend within a minute must be ignored: sent=%d err=%v", len(f.mailer.sent), err)
	}
	f.clock = f.clock.Add(verificationResendWait)
	if err := f.svc.ResendCode(ctx, user.Email); err != nil || len(f.mailer.sent) != 2 {
		t.Fatalf("resend after a minute: sent=%d err=%v", len(f.mailer.sent), err)
	}

	f.clock = f.clock.Add(verificationCodeTTL)
	if _, _, err := f.svc.VerifyEmail(ctx, user.Email, "Secret-Password1", "222222"); !errors.Is(err, ErrInvalidCode) {
		t.Fatalf("an expired code must be refused: %v", err)
	}
}

func TestResendDoesNotRevealAccounts(t *testing.T) {
	f := newVerificationFixture()
	if err := f.svc.ResendCode(context.Background(), "nobody@example.com"); err != nil || len(f.mailer.sent) != 0 {
		t.Fatalf("unknown email: sent=%d err=%v", len(f.mailer.sent), err)
	}
}

func TestUnconfirmedEmailCanBeReclaimed(t *testing.T) {
	f := newVerificationFixture()
	ctx := context.Background()
	squatter, _, _ := f.svc.Register(ctx, "victim@example.com", "Squatter-Pass1")
	f.clock = f.clock.Add(verificationResendWait)

	owner, _, err := f.svc.Register(ctx, "victim@example.com", "Owner-Password1")
	if err != nil || owner.ID != squatter.ID {
		t.Fatalf("the owner must be able to register an unconfirmed email: %v", err)
	}
	code := f.mailer.lastCode(t)
	if _, _, err := f.svc.VerifyEmail(ctx, owner.Email, "Squatter-Pass1", code); !errors.Is(err, ErrInvalidCredentials) {
		t.Fatal("the replaced password must not confirm the account")
	}
	if _, _, err := f.svc.VerifyEmail(ctx, owner.Email, "Owner-Password1", code); err != nil {
		t.Fatal(err)
	}
}

func TestMailFailureLetsUserRetry(t *testing.T) {
	f := newVerificationFixture()
	ctx := context.Background()
	f.mailer.fail = true
	if _, _, err := f.svc.Register(ctx, "a@example.com", "Secret-Password1"); !errors.Is(err, ErrMailDelivery) {
		t.Fatalf("register with SMTP down: %v", err)
	}
	f.mailer.fail = false
	if err := f.svc.ResendCode(ctx, "a@example.com"); err != nil || len(f.mailer.sent) != 1 {
		t.Fatalf("a failed send must not block an immediate retry: sent=%d err=%v", len(f.mailer.sent), err)
	}
}

func TestGoogleLinkDropsUnprovenPassword(t *testing.T) {
	f := newVerificationFixture()
	ctx := context.Background()
	squatter, _, _ := f.svc.Register(ctx, "owner@example.com", "Squatter-Pass1")

	f.svc.googleClientID = testAudience
	f.svc.verifyGoogle = googleService(f.users, verified("g-owner", "owner@example.com")).verifyGoogle
	linked, token, err := f.svc.GoogleAuth(ctx, "valid")
	if err != nil || token == "" || linked.ID != squatter.ID {
		t.Fatalf("google link: %v", err)
	}
	if !linked.EmailVerified || linked.CheckPassword("Squatter-Pass1") {
		t.Fatal("linking Google to an unconfirmed account must confirm it and drop the old password")
	}
	if _, ok := f.codes.rows[linked.ID]; ok {
		t.Fatal("the pending code must be removed")
	}
}

func TestGoogleLinkKeepsConfirmedPassword(t *testing.T) {
	f := newVerificationFixture()
	ctx := context.Background()
	user, _, _ := f.svc.Register(ctx, "owner@example.com", "Owner-Password1")
	if _, _, err := f.svc.VerifyEmail(ctx, user.Email, "Owner-Password1", f.mailer.lastCode(t)); err != nil {
		t.Fatal(err)
	}
	f.svc.googleClientID = testAudience
	f.svc.verifyGoogle = googleService(f.users, verified("g-owner", "owner@example.com")).verifyGoogle
	if _, _, err := f.svc.GoogleAuth(ctx, "valid"); err != nil {
		t.Fatal(err)
	}
	if !user.CheckPassword("Owner-Password1") {
		t.Fatal("a confirmed owner's password must survive linking Google")
	}
}

func TestWithoutSMTPRegistrationSignsInDirectly(t *testing.T) {
	svc := NewService(&memoryUsers{}, "shared-secret", "")
	user, token, err := svc.Register(context.Background(), "a@example.com", "Secret-Password1")
	if err != nil || token == "" {
		t.Fatalf("register without SMTP: %v", err)
	}
	if _, token, err := svc.Login(context.Background(), user.Email, "Secret-Password1"); err != nil || token == "" {
		t.Fatalf("login without SMTP: %v", err)
	}
}

package auth

import (
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"log"
	"math/big"
	"strings"
	"time"

	"maharych-api/src/internal/mail"
	"maharych-api/src/internal/model"

	"gorm.io/gorm"
	"gorm.io/gorm/clause"
)

const (
	verificationCodeTTL    = 10 * time.Minute
	verificationResendWait = 60 * time.Second
	verificationMaxTries   = 5
	verificationSubject    = "Your Maharych verification code"
)

var (
	ErrEmailUnconfirmed = errors.New("email address is not confirmed")
	ErrInvalidCode      = errors.New("invalid or expired verification code")
	ErrMailDelivery     = errors.New("could not send the verification email")
)

// VerificationRepository stores the pending code of each unconfirmed account.
type VerificationRepository interface {
	Get(ctx context.Context, userID uint) (*model.EmailVerification, error)
	Upsert(ctx context.Context, v *model.EmailVerification) error
	// ConsumeAttempt atomically counts one attempt; false when the limit is already reached.
	ConsumeAttempt(ctx context.Context, userID uint, limit int) (bool, error)
	Delete(ctx context.Context, userID uint) error
}

type verificationRepo struct{ db *gorm.DB }

func NewVerificationRepository(db *gorm.DB) VerificationRepository {
	return &verificationRepo{db: db}
}

func (r *verificationRepo) Get(ctx context.Context, userID uint) (*model.EmailVerification, error) {
	var v model.EmailVerification
	if err := r.db.WithContext(ctx).First(&v, "user_id = ?", userID).Error; err != nil {
		return nil, err
	}
	return &v, nil
}

func (r *verificationRepo) Upsert(ctx context.Context, v *model.EmailVerification) error {
	return r.db.WithContext(ctx).Omit("User").Clauses(clause.OnConflict{
		Columns:   []clause.Column{{Name: "user_id"}},
		DoUpdates: clause.AssignmentColumns([]string{"code_hash", "expires_at", "sent_at", "attempts"}),
	}).Create(v).Error
}

func (r *verificationRepo) ConsumeAttempt(ctx context.Context, userID uint, limit int) (bool, error) {
	result := r.db.WithContext(ctx).Model(&model.EmailVerification{}).
		Where("user_id = ? AND attempts < ?", userID, limit).
		Update("attempts", gorm.Expr("attempts + 1"))
	return result.RowsAffected == 1, result.Error
}

func (r *verificationRepo) Delete(ctx context.Context, userID uint) error {
	return r.db.WithContext(ctx).Delete(&model.EmailVerification{}, "user_id = ?", userID).Error
}

// WithEmailVerification turns on code confirmation of password accounts. Without it
// (SMTP not configured) password accounts sign in without confirmation.
func (s *Service) WithEmailVerification(codes VerificationRepository, sender mail.Sender) *Service {
	s.codes = codes
	s.mailer = sender
	return s
}

func (s *Service) verificationEnabled() bool { return s.codes != nil && s.mailer != nil }

func (s *Service) codeHash(userID uint, code string) string {
	mac := hmac.New(sha256.New, []byte(s.jwtSecret))
	fmt.Fprintf(mac, "email-verification:%d:%s", userID, code)
	return hex.EncodeToString(mac.Sum(nil))
}

func randomCode() (string, error) {
	n, err := rand.Int(rand.Reader, big.NewInt(1_000_000))
	if err != nil {
		return "", err
	}
	return fmt.Sprintf("%06d", n.Int64()), nil
}

// issueCode emails a fresh code unless one was sent less than verificationResendWait ago.
func (s *Service) issueCode(ctx context.Context, user *model.User) error {
	now := s.now()
	if pending, err := s.codes.Get(ctx, user.ID); err == nil && now.Sub(pending.SentAt) < verificationResendWait {
		return nil
	}
	code, err := s.newCode()
	if err != nil {
		return fmt.Errorf("generate code: %w", err)
	}
	record := &model.EmailVerification{
		UserID:    user.ID,
		CodeHash:  s.codeHash(user.ID, code),
		ExpiresAt: now.Add(verificationCodeTTL),
		SentAt:    now,
	}
	if err := s.codes.Upsert(ctx, record); err != nil {
		return fmt.Errorf("store code: %w", err)
	}
	body := fmt.Sprintf("Hello,\n\nYour Maharych verification code is: %s\n\n"+
		"Enter it on the sign-up page to confirm your email address. The code expires in %d minutes.\n\n"+
		"If you did not create a Maharych account, you can ignore this email.\n\n— Maharych",
		code, int(verificationCodeTTL.Minutes()))
	if err := s.mailer.Send(ctx, user.Email, verificationSubject, body); err != nil {
		// Free the resend window so the user can retry immediately.
		_ = s.codes.Delete(ctx, user.ID)
		log.Printf("verification email to user %d failed: %v", user.ID, err)
		return ErrMailDelivery
	}
	return nil
}

// VerifyEmail confirms the address with the emailed code and signs the user in. The
// password is required too, so only whoever set the current password can confirm it.
func (s *Service) VerifyEmail(ctx context.Context, email, password, code string) (*model.User, string, error) {
	user, err := s.repo.FindByEmail(ctx, strings.ToLower(strings.TrimSpace(email)))
	if err != nil || !user.CheckPassword(password) {
		return nil, "", ErrInvalidCredentials
	}
	if !user.EmailVerified {
		if !s.verificationEnabled() {
			return nil, "", ErrInvalidCode
		}
		if err := s.checkCode(ctx, user, strings.TrimSpace(code)); err != nil {
			return nil, "", err
		}
		user.EmailVerified = true
		if err := s.repo.Save(ctx, user); err != nil {
			return nil, "", fmt.Errorf("confirm email: %w", err)
		}
		_ = s.codes.Delete(ctx, user.ID)
	}
	token, err := s.generateJWT(user)
	if err != nil {
		return nil, "", fmt.Errorf("failed to generate token: %w", err)
	}
	return user, token, nil
}

func (s *Service) checkCode(ctx context.Context, user *model.User, code string) error {
	pending, err := s.codes.Get(ctx, user.ID)
	if err != nil || !s.now().Before(pending.ExpiresAt) {
		return ErrInvalidCode
	}
	allowed, err := s.codes.ConsumeAttempt(ctx, user.ID, verificationMaxTries)
	if err != nil {
		return fmt.Errorf("count attempt: %w", err)
	}
	if !allowed || !hmac.Equal([]byte(pending.CodeHash), []byte(s.codeHash(user.ID, code))) {
		return ErrInvalidCode
	}
	return nil
}

// ResendCode emails a new code to an unconfirmed account. It reports success for unknown
// or confirmed addresses as well, so the endpoint does not reveal which emails exist.
func (s *Service) ResendCode(ctx context.Context, email string) error {
	if !s.verificationEnabled() {
		return nil
	}
	user, err := s.repo.FindByEmail(ctx, strings.ToLower(strings.TrimSpace(email)))
	if err != nil || user.EmailVerified {
		return nil
	}
	return s.issueCode(ctx, user)
}

package auth

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"

	"maharych-api/src/internal/mail"
	"maharych-api/src/internal/model"

	"github.com/golang-jwt/jwt/v5"
	"google.golang.org/api/idtoken"
	"gorm.io/gorm"
)

var (
	ErrEmailAlreadyRegistered = errors.New("email already registered")
	ErrInvalidCredentials     = errors.New("invalid credentials")
	ErrInvalidGoogleToken     = errors.New("invalid google token")
	ErrInvalidTokenClaims     = errors.New("invalid token claims")
	ErrEmailNotVerified       = errors.New("email not verified")
	ErrGoogleDisabled         = errors.New("Google sign-in is not configured")
)

type Service struct {
	repo           UserRepository
	jwtSecret      string
	googleClientID string
	// verifyGoogle checks signature, issuer, expiry and audience of a Google ID token.
	// Tests substitute it; production always uses idtoken.Validate.
	verifyGoogle func(ctx context.Context, token, audience string) (*idtoken.Payload, error)
	// Email confirmation of password accounts; both nil when SMTP is not configured.
	codes   VerificationRepository
	mailer  mail.Sender
	now     func() time.Time
	newCode func() (string, error)
}

func NewService(repo UserRepository, jwtSecret, googleClientID string) *Service {
	return &Service{
		repo:           repo,
		jwtSecret:      jwtSecret,
		googleClientID: googleClientID,
		verifyGoogle:   idtoken.Validate,
		now:            time.Now,
		newCode:        randomCode,
	}
}

// Register creates a password account. With email confirmation enabled it returns no token:
// the account stays unconfirmed until VerifyEmail. An unconfirmed address can be registered
// again (the new password replaces the old one), so nobody can squat on someone else's email.
func (s *Service) Register(ctx context.Context, email, password string) (*model.User, string, error) {
	email = strings.ToLower(strings.TrimSpace(email))
	if err := ValidatePassword(password); err != nil {
		return nil, "", err
	}

	user, _ := s.repo.FindByEmail(ctx, email)
	if user != nil && (user.EmailVerified || user.GoogleSub != nil || !s.verificationEnabled()) {
		return nil, "", ErrEmailAlreadyRegistered
	}
	if user == nil {
		user = &model.User{Email: email}
	}
	if err := user.SetPassword(password); err != nil {
		return nil, "", fmt.Errorf("failed to hash password: %w", err)
	}
	if user.ID == 0 {
		if err := s.repo.Create(ctx, user); err != nil {
			return nil, "", fmt.Errorf("failed to create user: %w", err)
		}
	} else if err := s.repo.Save(ctx, user); err != nil {
		return nil, "", fmt.Errorf("failed to update user: %w", err)
	}

	if s.verificationEnabled() {
		if err := s.issueCode(ctx, user); err != nil {
			return nil, "", err
		}
		return user, "", nil
	}

	token, err := s.generateJWT(user)
	if err != nil {
		return nil, "", fmt.Errorf("failed to generate token: %w", err)
	}

	return user, token, nil
}

func (s *Service) Login(ctx context.Context, email, password string) (*model.User, string, error) {
	email = strings.ToLower(email)

	user, err := s.repo.FindByEmail(ctx, email)
	if errors.Is(err, gorm.ErrRecordNotFound) {
		return nil, "", ErrInvalidCredentials
	}
	if err != nil {
		// A database failure is not a wrong password: report it as a server error.
		return nil, "", fmt.Errorf("find user: %w", err)
	}

	if !user.CheckPassword(password) {
		return nil, "", ErrInvalidCredentials
	}

	if !user.EmailVerified && s.verificationEnabled() {
		if err := s.issueCode(ctx, user); err != nil {
			return nil, "", err
		}
		return nil, "", ErrEmailUnconfirmed
	}

	token, err := s.generateJWT(user)
	if err != nil {
		return nil, "", fmt.Errorf("failed to generate token: %w", err)
	}

	return user, token, nil
}

func (s *Service) GoogleAuth(ctx context.Context, idTokenStr string) (*model.User, string, error) {
	if s.googleClientID == "" {
		return nil, "", ErrGoogleDisabled
	}
	payload, err := s.verifyGoogle(ctx, idTokenStr, s.googleClientID)
	if err != nil {
		return nil, "", ErrInvalidGoogleToken
	}

	googleSub, _ := payload.Claims["sub"].(string)
	email, _ := payload.Claims["email"].(string)
	emailVerified, _ := payload.Claims["email_verified"].(bool)

	if googleSub == "" || email == "" {
		return nil, "", ErrInvalidTokenClaims
	}

	if !emailVerified {
		return nil, "", ErrEmailNotVerified
	}

	email = strings.ToLower(email)

	// Try to find user by Google subject ID
	if user, err := s.repo.FindByGoogleSub(ctx, googleSub); err == nil {
		token, err := s.generateJWT(user)
		if err != nil {
			return nil, "", fmt.Errorf("failed to generate token: %w", err)
		}
		return user, token, nil
	}

	// Try to find existing user by email (account linking)
	if user, err := s.repo.FindByEmail(ctx, email); err == nil {
		user.GoogleSub = &googleSub
		if !user.EmailVerified {
			// Whoever set this password never proved the address; Google just did.
			user.Password = ""
			user.EmailVerified = true
			if s.codes != nil {
				_ = s.codes.Delete(ctx, user.ID)
			}
		}
		if err := s.repo.Save(ctx, user); err != nil {
			return nil, "", fmt.Errorf("failed to link google account: %w", err)
		}
		token, err := s.generateJWT(user)
		if err != nil {
			return nil, "", fmt.Errorf("failed to generate token: %w", err)
		}
		return user, token, nil
	}

	// Create new user
	user := &model.User{
		Email:         email,
		GoogleSub:     &googleSub,
		EmailVerified: true,
	}
	if err := s.repo.Create(ctx, user); err != nil {
		return nil, "", fmt.Errorf("failed to create user: %w", err)
	}

	token, err := s.generateJWT(user)
	if err != nil {
		return nil, "", fmt.Errorf("failed to generate token: %w", err)
	}

	return user, token, nil
}

func (s *Service) generateJWT(user *model.User) (string, error) {
	claims := jwt.MapClaims{
		"sub":   fmt.Sprintf("%d", user.ID),
		"email": user.Email,
		"exp":   time.Now().Add(24 * time.Hour).Unix(),
		"iat":   time.Now().Unix(),
	}

	token := jwt.NewWithClaims(jwt.SigningMethodHS256, claims)
	return token.SignedString([]byte(s.jwtSecret))
}

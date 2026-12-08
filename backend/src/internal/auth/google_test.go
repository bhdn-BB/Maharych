package auth

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"

	"maharych-api/src/internal/model"

	"github.com/golang-jwt/jwt/v5"
	"google.golang.org/api/idtoken"
)

const (
	testSecret   = "google-test-secret-at-least-32-chars!"
	testAudience = "client-id.apps.googleusercontent.com"
)

// googleService accepts exactly the token "valid" for testAudience with the given claims.
func googleService(users *memoryUsers, claims map[string]any) *Service {
	svc := NewService(users, testSecret, testAudience)
	svc.verifyGoogle = func(_ context.Context, token, audience string) (*idtoken.Payload, error) {
		if token != "valid" || audience != testAudience {
			return nil, errors.New("signature or audience mismatch")
		}
		return &idtoken.Payload{Claims: claims}, nil
	}
	return svc
}

func verified(sub, email string) map[string]any {
	return map[string]any{"sub": sub, "email": email, "email_verified": true}
}

func claimsOf(t *testing.T, token string) jwt.MapClaims {
	t.Helper()
	parsed, err := jwt.Parse(token, func(*jwt.Token) (any, error) { return []byte(testSecret), nil },
		jwt.WithValidMethods([]string{"HS256"}), jwt.WithExpirationRequired())
	if err != nil {
		t.Fatalf("issued token does not validate: %v", err)
	}
	return parsed.Claims.(jwt.MapClaims)
}

func TestGoogleRejectsUntrustedOrIncompleteTokens(t *testing.T) {
	cases := map[string]struct {
		token  string
		claims map[string]any
		want   error
	}{
		"bad signature or audience": {"forged", verified("g1", "a@example.com"), ErrInvalidGoogleToken},
		"missing subject":           {"valid", map[string]any{"email": "a@example.com", "email_verified": true}, ErrInvalidTokenClaims},
		"missing email":             {"valid", map[string]any{"sub": "g1", "email_verified": true}, ErrInvalidTokenClaims},
		"unverified email":          {"valid", map[string]any{"sub": "g1", "email": "a@example.com"}, ErrEmailNotVerified},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			users := &memoryUsers{}
			_, token, err := googleService(users, tc.claims).GoogleAuth(context.Background(), tc.token)
			if !errors.Is(err, tc.want) || token != "" || len(users.users) != 0 {
				t.Fatalf("got err=%v token=%q users=%d, want %v and no account", err, token, len(users.users), tc.want)
			}
		})
	}
}

func TestGoogleCreatesAccountWithoutLeakingSubject(t *testing.T) {
	users := &memoryUsers{}
	user, token, err := googleService(users, verified("google-sub-1", "New.User@Example.com")).GoogleAuth(context.Background(), "valid")
	if err != nil {
		t.Fatal(err)
	}
	if user.Email != "new.user@example.com" || len(users.users) != 1 {
		t.Fatalf("unexpected account %+v", user)
	}
	claims := claimsOf(t, token)
	if claims["sub"] != "1" || claims["role"] != nil {
		t.Fatalf("unexpected claims %v", claims)
	}
	if strings.Contains(fmt.Sprint(claims), "google-sub-1") {
		t.Fatal("Google subject must never appear in the API token")
	}
}

func TestGoogleSignsInExistingSubject(t *testing.T) {
	sub := "g-known"
	users := &memoryUsers{users: []*model.User{{ID: 4, Email: "known@example.com", GoogleSub: &sub}}}
	user, token, err := googleService(users, verified(sub, "known@example.com")).GoogleAuth(context.Background(), "valid")
	if err != nil || user.ID != 4 || claimsOf(t, token)["sub"] != "4" || len(users.users) != 1 {
		t.Fatalf("known Google subject must sign in to the same account: %+v %v", user, err)
	}
}

func TestGoogleLinksPasswordAccountByEmail(t *testing.T) {
	users := &memoryUsers{users: []*model.User{{ID: 2, Email: "dev@example.com", Password: "bcrypt-hash", EmailVerified: true}}}
	user, _, err := googleService(users, verified("g-dev", "DEV@example.com")).GoogleAuth(context.Background(), "valid")
	if err != nil || user.ID != 2 || user.GoogleSub == nil || *user.GoogleSub != "g-dev" {
		t.Fatalf("existing account must be linked, not duplicated: %+v %v", user, err)
	}
	if user.Password != "bcrypt-hash" || len(users.users) != 1 {
		t.Fatalf("linking must keep a confirmed account's password: %+v", user)
	}
}

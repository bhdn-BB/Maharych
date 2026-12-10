package middleware

import (
	"net/http"
	"net/http/httptest"
	"strconv"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/golang-jwt/jwt/v5"
)

func TestAuthRequired(t *testing.T) {
	gin.SetMode(gin.TestMode)
	const secret = "middleware-test-secret-0123456789abcd"
	router := gin.New()
	router.GET("/me", AuthRequired(secret), func(c *gin.Context) {
		user := CurrentUser(c)
		c.String(http.StatusOK, strconv.Itoa(int(user.ID))+" "+user.Email)
	})
	valid, _ := jwt.NewWithClaims(jwt.SigningMethodHS256, jwt.MapClaims{
		"sub": "42", "email": "a@example.com", "exp": time.Now().Add(time.Hour).Unix(),
	}).SignedString([]byte(secret))
	foreign, _ := jwt.NewWithClaims(jwt.SigningMethodHS256, jwt.MapClaims{
		"sub": "42", "exp": time.Now().Add(time.Hour).Unix(),
	}).SignedString([]byte("another-secret"))

	for _, tc := range []struct {
		name, header string
		status       int
		body         string
	}{
		{"no header", "", http.StatusUnauthorized, ""},
		{"not bearer", "Basic abc", http.StatusUnauthorized, ""},
		{"foreign signature", "Bearer " + foreign, http.StatusUnauthorized, ""},
		{"valid token", "Bearer " + valid, http.StatusOK, "42 a@example.com"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			req := httptest.NewRequest(http.MethodGet, "/me", nil)
			if tc.header != "" {
				req.Header.Set("Authorization", tc.header)
			}
			rec := httptest.NewRecorder()
			router.ServeHTTP(rec, req)
			if rec.Code != tc.status || (tc.body != "" && rec.Body.String() != tc.body) {
				t.Fatalf("got %d %q", rec.Code, rec.Body.String())
			}
		})
	}
}

func TestCORSAllowsOnlyConfiguredOrigins(t *testing.T) {
	gin.SetMode(gin.TestMode)
	router := gin.New()
	router.Use(CORS([]string{"http://localhost:8090"}))
	router.GET("/x", func(c *gin.Context) { c.Status(http.StatusOK) })

	preflight := func(origin string) *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodOptions, "/x", nil)
		req.Header.Set("Origin", origin)
		req.Header.Set("Access-Control-Request-Method", "PUT")
		rec := httptest.NewRecorder()
		router.ServeHTTP(rec, req)
		return rec
	}
	ok := preflight("http://localhost:8090")
	if ok.Header().Get("Access-Control-Allow-Origin") != "http://localhost:8090" || ok.Header().Get("Access-Control-Allow-Credentials") != "true" {
		t.Fatalf("allowed origin rejected: %d %v", ok.Code, ok.Header())
	}
	if bad := preflight("http://evil.example"); bad.Header().Get("Access-Control-Allow-Origin") != "" {
		t.Fatalf("foreign origin allowed: %v", bad.Header())
	}
}

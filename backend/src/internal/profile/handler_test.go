package profile

import (
	"bytes"
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"maharych-api/src/internal/middleware"
	"maharych-api/src/internal/model"
	"maharych-api/src/internal/testdb"

	"github.com/gin-gonic/gin"
	"github.com/golang-jwt/jwt/v5"
)

const testSecret = "profile-handler-test-secret-0123456789"

func bearer(t *testing.T, userID string) string {
	t.Helper()
	signed, err := jwt.NewWithClaims(jwt.SigningMethodHS256, jwt.MapClaims{
		"sub": userID, "email": "u@example.com", "exp": time.Now().Add(time.Hour).Unix(),
	}).SignedString([]byte(testSecret))
	if err != nil {
		t.Fatal(err)
	}
	return "Bearer " + signed
}

type brokenRepository struct{}

func (brokenRepository) FindByUserID(context.Context, uint) (*model.Profile, error) {
	return nil, errors.New("database is down")
}
func (brokenRepository) Upsert(context.Context, *model.Profile) error {
	return errors.New("database is down")
}

func profileRouter(repo Repository) *gin.Engine {
	gin.SetMode(gin.TestMode)
	router := gin.New()
	h := NewHandler(NewService(repo))
	group := router.Group("/api", middleware.AuthRequired(testSecret))
	group.GET("/profile", h.Get)
	group.PUT("/profile", h.Put)
	return router
}

func call(t *testing.T, router *gin.Engine, method, body string) *httptest.ResponseRecorder {
	req := httptest.NewRequest(method, "/api/profile", bytes.NewBufferString(body))
	req.Header.Set("Authorization", bearer(t, "7"))
	req.Header.Set("Content-Type", "application/json")
	rec := httptest.NewRecorder()
	router.ServeHTTP(rec, req)
	return rec
}

func TestProfileHandlerLifecycle(t *testing.T) {
	router := profileRouter(&memoryRepository{profiles: map[uint]*model.Profile{}})
	if rec := call(t, router, http.MethodGet, ""); rec.Code != http.StatusNotFound {
		t.Fatalf("missing profile: %d", rec.Code)
	}
	if rec := call(t, router, http.MethodPut, "{"); rec.Code != http.StatusBadRequest {
		t.Fatalf("malformed JSON: %d", rec.Code)
	}
	if rec := call(t, router, http.MethodPut, `{"name":"A","surname":"Bb","phoneNumber":"+380501234567","yearsOfExperience":1}`); rec.Code != http.StatusBadRequest {
		t.Fatalf("too short name: %d", rec.Code)
	}
	valid := `{"name":"Oksana","surname":"Shevchenko","phoneNumber":"+380501234567","yearsOfExperience":3,` +
		`"linkedinUrl":"https://linkedin.com/in/o","githubUrl":"https://github.com/o","techStack":["Go"],"resume":"CV"}`
	if rec := call(t, router, http.MethodPut, valid); rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"linkedinUrl":"https://linkedin.com/in/o"`) {
		t.Fatalf("valid profile: %d %s", rec.Code, rec.Body.String())
	}
	if rec := call(t, router, http.MethodGet, ""); rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"name":"Oksana"`) {
		t.Fatalf("saved profile: %d %s", rec.Code, rec.Body.String())
	}
}

func TestProfileHandlerReportsStorageFailure(t *testing.T) {
	router := profileRouter(brokenRepository{})
	if rec := call(t, router, http.MethodGet, ""); rec.Code != http.StatusInternalServerError {
		t.Fatalf("GET: %d", rec.Code)
	}
	valid := `{"name":"Oksana","surname":"Shevchenko","phoneNumber":"+380501234567","yearsOfExperience":3}`
	if rec := call(t, router, http.MethodPut, valid); rec.Code != http.StatusInternalServerError {
		t.Fatalf("PUT: %d", rec.Code)
	}
}

func TestProfileRejectsUnsafeURLs(t *testing.T) {
	years := 2
	base := PutRequest{Name: "Oksana", Surname: "Shevchenko", PhoneNumber: "+380501234567", YearsOfExperience: &years}
	for _, url := range []string{"javascript:alert(1)", "ftp://example.com", "https://", "https://example.com/" + strings.Repeat("a", 500)} {
		req := base
		req.GitHubURL = url
		if _, err := makeProfile(1, req); !errors.Is(err, ErrInvalid) {
			t.Errorf("URL %q accepted", url)
		}
	}
}

type statusParser struct {
	status int
	err    error
}

func (p statusParser) Parse(context.Context, string, []byte) (int, []byte, error) {
	return p.status, nil, p.err
}

func TestResumeServiceReportsUpstreamFailure(t *testing.T) {
	for _, p := range []statusParser{{status: http.StatusBadGateway}, {err: errors.New("connection refused")}} {
		if _, _, err := NewResumeService(p).Parse(context.Background(), "pdf", []byte("%PDF")); err == nil || !strings.Contains(err.Error(), "resume extraction unavailable") {
			t.Errorf("parser %+v: %v", p, err)
		}
	}
	if status, _, err := NewResumeService(statusParser{status: http.StatusOK}).Parse(context.Background(), "docx", []byte("PK")); err != nil || status != http.StatusOK {
		t.Fatalf("successful parse: %d %v", status, err)
	}
}

func TestRepositoryUpsertReplacesProfile(t *testing.T) {
	db := testdb.Open(t, "test_profile")
	ctx := context.Background()
	user := model.User{Email: "p@example.com"}
	if err := db.Create(&user).Error; err != nil {
		t.Fatal(err)
	}
	repo := NewRepository(db)
	p := &model.Profile{UserID: user.ID, Name: "Oksana", Surname: "Shevchenko", PhoneNumber: "+380501234567", YearsOfExperience: 1, TechStack: []string{"Go"}}
	if err := repo.Upsert(ctx, p); err != nil {
		t.Fatalf("insert: %v", err)
	}
	p2 := *p
	p2.YearsOfExperience, p2.TechStack, p2.Resume = 4, []string{"Go", "React"}, "CV"
	if err := repo.Upsert(ctx, &p2); err != nil {
		t.Fatalf("update: %v", err)
	}
	got, err := repo.FindByUserID(ctx, user.ID)
	if err != nil || got.YearsOfExperience != 4 || len(got.TechStack) != 2 || got.Resume != "CV" {
		t.Fatalf("FindByUserID: %+v, %v", got, err)
	}
	if _, err := NewService(repo).Get(ctx, user.ID+100); !errors.Is(err, ErrNotFound) {
		t.Fatalf("missing profile: %v", err)
	}
}

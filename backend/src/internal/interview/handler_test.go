package interview

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"maharych-api/src/internal/broker"
	"maharych-api/src/internal/middleware"
	"maharych-api/src/internal/model"

	"github.com/gin-gonic/gin"
)

func router(service *Service) *gin.Engine {
	gin.SetMode(gin.TestMode)
	handler := NewHandler(service)
	r := gin.New()
	r.Use(func(c *gin.Context) { c.Set("authUser", middleware.AuthUser{ID: 7}) })
	r.POST("/interviews", handler.Start)
	r.POST("/interviews/:id/end", handler.End)
	r.GET("/interviews/:id", handler.Get)
	r.GET("/interviews", handler.List)
	return r
}

func do(r *gin.Engine, method, path, body string) *httptest.ResponseRecorder {
	response := httptest.NewRecorder()
	request := httptest.NewRequest(method, path, strings.NewReader(body))
	request.Header.Set("Content-Type", "application/json")
	r.ServeHTTP(response, request)
	return response
}

var allOptions = testOptionReader{"level:middle": true, "position:backend": true, "focus:behavioral": true}

func TestStartHandlerStatusMapping(t *testing.T) {
	valid := `{"level":"middle","position":"backend","focus":"behavioral","language":"en","voiceId":"anna"}`
	cases := map[string]struct {
		profile bool
		body    string
		want    int
	}{
		"created":            {true, valid, http.StatusCreated},
		"malformed JSON":     {true, `{`, http.StatusBadRequest},
		"missing level":      {true, `{"position":"backend","focus":"behavioral"}`, http.StatusBadRequest},
		"unsupported voice":  {true, `{"level":"middle","position":"backend","focus":"behavioral","voiceId":"robot"}`, http.StatusBadRequest},
		"unknown position":   {true, `{"level":"middle","position":"pilot","focus":"behavioral"}`, http.StatusBadRequest},
		"profile incomplete": {false, valid, http.StatusConflict},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			repo := &testRepository{}
			response := do(router(NewService(repo, testProfileReader{exists: tc.profile}, allOptions, nil)),
				http.MethodPost, "/interviews", tc.body)
			if response.Code != tc.want {
				t.Fatalf("status %d, want %d: %s", response.Code, tc.want, response.Body.String())
			}
			if (tc.want == http.StatusCreated) != (repo.created == 1) {
				t.Fatalf("persistence mismatch: %d creates for status %d", repo.created, response.Code)
			}
		})
	}
}

func TestStartHandlerReturnsCreatedInterview(t *testing.T) {
	response := do(router(NewService(&testRepository{}, testProfileReader{exists: true}, allOptions, nil)),
		http.MethodPost, "/interviews", `{"level":"middle","position":"backend","focus":"behavioral"}`)
	var body Response
	if err := json.Unmarshal(response.Body.Bytes(), &body); err != nil {
		t.Fatal(err)
	}
	if body.Status != StatusInProgress || body.Language != "uk" {
		t.Fatalf("unexpected interview %+v", body)
	}
}

type failingOptions struct{}

func (failingOptions) FindByCategoryAndKey(context.Context, string, string) (*model.InterviewOption, error) {
	return nil, errors.New("db down")
}

func TestStartHandlerHidesStorageErrors(t *testing.T) {
	response := do(router(NewService(&testRepository{}, testProfileReader{exists: true}, failingOptions{}, nil)),
		http.MethodPost, "/interviews", `{"level":"middle","position":"backend","focus":"behavioral"}`)
	if response.Code != http.StatusInternalServerError || strings.Contains(response.Body.String(), "db down") {
		t.Fatalf("got %d %s", response.Code, response.Body.String())
	}
}

func TestEndHandlerStatusMapping(t *testing.T) {
	cases := map[string]struct {
		existing *model.Interview
		findErr  error
		finisher Finisher
		want     int
	}{
		"finalization accepted": {&model.Interview{UserID: 7, Status: StatusInProgress}, nil, &fakeFinisher{}, http.StatusAccepted},
		"already completed":     {&model.Interview{UserID: 7, Status: StatusCompleted}, nil, &fakeFinisher{}, http.StatusOK},
		"not found":             {nil, nil, &fakeFinisher{}, http.StatusNotFound},
		"unknown status":        {&model.Interview{UserID: 7, Status: "draft"}, nil, &fakeFinisher{}, http.StatusBadRequest},
		"no broker configured":  {&model.Interview{UserID: 7, Status: StatusInProgress}, nil, nil, http.StatusServiceUnavailable},
		"broker rejects":        {&model.Interview{UserID: 7, Status: StatusInProgress}, nil, &fakeFinisher{err: errors.New("nack")}, http.StatusServiceUnavailable},
		"storage fails":         {nil, errors.New("db down"), &fakeFinisher{}, http.StatusServiceUnavailable},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			repo := &testRepository{existing: tc.existing, findErr: tc.findErr}
			response := do(router(NewService(repo, nil, nil, tc.finisher)), http.MethodPost, "/interviews/i1/end", "")
			if response.Code != tc.want {
				t.Fatalf("status %d, want %d: %s", response.Code, tc.want, response.Body.String())
			}
		})
	}
}

func TestGetHandlerStatusMapping(t *testing.T) {
	cases := map[string]struct {
		repo *testRepository
		want int
	}{
		"owner":         {&testRepository{existing: &model.Interview{UserID: 7, Status: StatusCompleted}}, http.StatusOK},
		"not found":     {&testRepository{}, http.StatusNotFound},
		"storage fails": {&testRepository{findErr: errors.New("db down")}, http.StatusInternalServerError},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			if response := do(router(NewService(tc.repo, nil, nil, nil)), http.MethodGet, "/interviews/i1", ""); response.Code != tc.want {
				t.Fatalf("status %d, want %d", response.Code, tc.want)
			}
		})
	}
}

type failingList struct{ testRepository }

func (failingList) ListByUser(context.Context, uint, int, int) ([]model.Interview, int64, error) {
	return nil, 0, errors.New("db down")
}

func TestListHandlerValidatesPagination(t *testing.T) {
	cases := map[string]struct {
		query string
		want  int
	}{
		"defaults":           {"", http.StatusOK},
		"explicit page":      {"?page=2&pageSize=50", http.StatusOK},
		"page zero":          {"?page=0", http.StatusBadRequest},
		"page not a number":  {"?page=x", http.StatusBadRequest},
		"page size too big":  {"?pageSize=51", http.StatusBadRequest},
		"page size negative": {"?pageSize=-1", http.StatusBadRequest},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			repo := &testRepository{}
			response := do(router(NewService(repo, nil, nil, nil)), http.MethodGet, "/interviews"+tc.query, "")
			if response.Code != tc.want {
				t.Fatalf("status %d, want %d", response.Code, tc.want)
			}
			if tc.want == http.StatusOK && repo.listUser != 7 {
				t.Fatalf("list must be scoped to the caller, got user %d", repo.listUser)
			}
		})
	}
	if response := do(router(NewService(&failingList{}, nil, nil, nil)), http.MethodGet, "/interviews", ""); response.Code != http.StatusInternalServerError {
		t.Fatalf("storage failure: status %d", response.Code)
	}
}

type recordingPublisher struct {
	key  string
	body []byte
}

func (p *recordingPublisher) Publish(_ context.Context, key string, body []byte) error {
	p.key, p.body = key, body
	return nil
}

func TestBrokerFinisherPublishesFinishRequest(t *testing.T) {
	publisher := &recordingPublisher{}
	if err := NewBrokerFinisher(publisher).RequestFinish(context.Background(), "i1"); err != nil {
		t.Fatal(err)
	}
	if publisher.key != broker.FinishRequestedKey || string(publisher.body) != `{"interview_id":"i1"}` {
		t.Fatalf("published %q %s", publisher.key, publisher.body)
	}
}

type fakePurger struct {
	ids []string
	err error
}

func (p *fakePurger) DeleteInterview(_ context.Context, id string) error {
	p.ids = append(p.ids, id)
	return p.err
}

func TestDeleteHandler(t *testing.T) {
	cases := map[string]struct {
		existing    *model.Interview
		purgeErr    error
		want        int
		wantPurged  int
		wantDeleted int
	}{
		"completed":       {&model.Interview{UserID: 7, Status: StatusCompleted}, nil, http.StatusNoContent, 1, 1},
		"in progress":     {&model.Interview{UserID: 7, Status: StatusInProgress}, nil, http.StatusNoContent, 1, 1},
		"finalizing":      {&model.Interview{UserID: 7, Status: StatusFinalizing}, nil, http.StatusConflict, 0, 0},
		"not found":       {nil, nil, http.StatusNotFound, 0, 0},
		"AI side failing": {&model.Interview{UserID: 7, Status: StatusCompleted}, errors.New("down"), http.StatusServiceUnavailable, 1, 0},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			repo := &testRepository{existing: tc.existing}
			purger := &fakePurger{err: tc.purgeErr}
			handler := NewHandler(NewService(repo, nil, nil, nil).WithPurger(purger))
			w := httptest.NewRecorder()
			c, _ := gin.CreateTestContext(w)
			c.Request = httptest.NewRequest(http.MethodDelete, "/interviews/x", nil)
			c.Params = gin.Params{{Key: "id", Value: "x"}}
			c.Set("authUser", middleware.AuthUser{ID: 7})
			handler.Delete(c)
			if w.Code != tc.want || len(purger.ids) != tc.wantPurged || repo.deleted != tc.wantDeleted {
				t.Fatalf("status=%d purged=%d deleted=%d, want %d/%d/%d", w.Code, len(purger.ids), repo.deleted, tc.want, tc.wantPurged, tc.wantDeleted)
			}
		})
	}
}

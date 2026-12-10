package audio

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"maharych-api/src/internal/interview"
	"maharych-api/src/internal/middleware"
	"maharych-api/src/internal/model"

	"github.com/gin-gonic/gin"
	"github.com/golang-jwt/jwt/v5"
)

const audioSecret = "audio-handler-test-secret-0123456789ab"

type stubInterviews struct {
	interview *model.Interview
	err       error
}

func (s stubInterviews) Get(context.Context, string, uint) (*model.Interview, error) {
	return s.interview, s.err
}
func (stubInterviews) SaveStreamTerminal(context.Context, *model.Interview, string) error { return nil }

func audioRouter(h *Handler) *gin.Engine {
	gin.SetMode(gin.TestMode)
	router := gin.New()
	router.POST("/api/interviews/:id/audio-ticket", middleware.AuthRequired(audioSecret), h.Ticket)
	router.GET("/api/interviews/:id/ws", h.Stream)
	return router
}

func authHeader(t *testing.T) string {
	signed, err := jwt.NewWithClaims(jwt.SigningMethodHS256, jwt.MapClaims{
		"sub": "5", "email": "c@example.com", "exp": time.Now().Add(time.Hour).Unix(),
	}).SignedString([]byte(audioSecret))
	if err != nil {
		t.Fatal(err)
	}
	return "Bearer " + signed
}

func TestTicketEndpoint(t *testing.T) {
	for _, tc := range []struct {
		name   string
		repo   stubInterviews
		status int
	}{
		{"own interview", stubInterviews{interview: &model.Interview{Status: "in_progress"}}, http.StatusOK},
		{"unknown interview", stubInterviews{err: interview.ErrNotFound}, http.StatusNotFound},
		{"storage failure", stubInterviews{err: errors.New("down")}, http.StatusInternalServerError},
	} {
		t.Run(tc.name, func(t *testing.T) {
			req := httptest.NewRequest(http.MethodPost, "/api/interviews/i-1/audio-ticket", nil)
			req.Header.Set("Authorization", authHeader(t))
			rec := httptest.NewRecorder()
			audioRouter(NewHandler(tc.repo, nil, nil, nil)).ServeHTTP(rec, req)
			if rec.Code != tc.status {
				t.Fatalf("status %d: %s", rec.Code, rec.Body.String())
			}
			if tc.status == http.StatusOK && !strings.Contains(rec.Body.String(), `"ticket":"`) {
				t.Fatalf("no ticket in %s", rec.Body.String())
			}
		})
	}
}

func TestStreamRejectsBeforeUpgrade(t *testing.T) {
	for _, tc := range []struct {
		name         string
		repo         stubInterviews
		ticketFor    string // interview the ticket is bound to; empty means no ticket
		forgedTicket bool
		status       int
	}{
		{"missing ticket", stubInterviews{}, "", false, http.StatusUnauthorized},
		{"forged ticket", stubInterviews{}, "", true, http.StatusUnauthorized},
		{"ticket for another interview", stubInterviews{}, "i-2", false, http.StatusUnauthorized},
		{"interview deleted", stubInterviews{err: interview.ErrNotFound}, "i-1", false, http.StatusNotFound},
		{"storage failure", stubInterviews{err: errors.New("down")}, "i-1", false, http.StatusInternalServerError},
		{"already finished", stubInterviews{interview: &model.Interview{Status: "completed"}}, "i-1", false, http.StatusBadRequest},
		{"AI service not connected", stubInterviews{interview: &model.Interview{Status: "in_progress"}}, "i-1", false, http.StatusServiceUnavailable},
	} {
		t.Run(tc.name, func(t *testing.T) {
			h := NewHandler(tc.repo, nil, nil, nil)
			url := "/api/interviews/i-1/ws"
			switch {
			case tc.forgedTicket:
				url += "?ticket=forged"
			case tc.ticketFor != "":
				ticket, err := h.tickets.Issue(5, tc.ticketFor)
				if err != nil {
					t.Fatal(err)
				}
				url += "?ticket=" + ticket
			}
			rec := httptest.NewRecorder()
			audioRouter(h).ServeHTTP(rec, httptest.NewRequest(http.MethodGet, url, nil))
			if rec.Code != tc.status {
				t.Fatalf("status %d: %s", rec.Code, rec.Body.String())
			}
		})
	}
}

func TestGradeForLevel(t *testing.T) {
	for _, level := range []string{"junior", "middle", "senior", "lead"} {
		if _, ok := gradeForLevel(level); !ok {
			t.Errorf("level %q not mapped", level)
		}
	}
	if _, ok := gradeForLevel("intern"); ok {
		t.Error("unknown level mapped")
	}
}

package feedback

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"maharych-api/src/internal/interview"
	"maharych-api/src/internal/middleware"
	"maharych-api/src/internal/model"

	"github.com/gin-gonic/gin"
)

type stubInterviews struct{ err error }

func (s stubInterviews) Get(context.Context, string, uint) (*model.Interview, error) {
	if s.err != nil {
		return nil, s.err
	}
	return &model.Interview{}, nil
}

type stubReports struct {
	report    *Report
	reportErr error
	pdf       []byte
	pdfErr    error
}

func (s stubReports) GetByInterviewID(context.Context, string) (*Report, error) {
	return s.report, s.reportErr
}

func (s stubReports) GetPDFByInterviewID(context.Context, string) ([]byte, error) {
	return s.pdf, s.pdfErr
}

// reportsOnly has no PDF capability, like a JSON-only feedback backend.
type reportsOnly struct{}

func (reportsOnly) GetByInterviewID(context.Context, string) (*Report, error) { return &Report{}, nil }

func serve(t *testing.T, handler gin.HandlerFunc, path string) *httptest.ResponseRecorder {
	t.Helper()
	gin.SetMode(gin.TestMode)
	router := gin.New()
	router.Use(func(c *gin.Context) { c.Set("authUser", middleware.AuthUser{ID: 1}) })
	router.GET("/interviews/:id/*rest", handler)
	response := httptest.NewRecorder()
	router.ServeHTTP(response, httptest.NewRequest(http.MethodGet, path, nil))
	return response
}

func TestGetFeedbackStatusMapping(t *testing.T) {
	cases := map[string]struct {
		interviews stubInterviews
		reports    stubReports
		want       int
	}{
		"interview lookup fails": {stubInterviews{err: errors.New("db down")}, stubReports{}, http.StatusInternalServerError},
		"report not ready":       {stubInterviews{}, stubReports{reportErr: ErrNotReady}, http.StatusNotFound},
		"report service fails":   {stubInterviews{}, stubReports{reportErr: errors.New("timeout")}, http.StatusBadGateway},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			response := serve(t, NewHandler(tc.interviews, tc.reports).Get, "/interviews/i1/feedback")
			if response.Code != tc.want {
				t.Fatalf("status %d, want %d", response.Code, tc.want)
			}
		})
	}
}

func TestGetPDFStatusMapping(t *testing.T) {
	cases := map[string]struct {
		interviews stubInterviews
		reports    Repository
		want       int
	}{
		"foreign interview":      {stubInterviews{err: interview.ErrNotFound}, stubReports{}, http.StatusNotFound},
		"interview lookup fails": {stubInterviews{err: errors.New("db down")}, stubReports{}, http.StatusInternalServerError},
		"backend without PDF":    {stubInterviews{}, reportsOnly{}, http.StatusBadGateway},
		"PDF not ready":          {stubInterviews{}, stubReports{pdfErr: ErrNotReady}, http.StatusNotFound},
		"PDF service fails":      {stubInterviews{}, stubReports{pdfErr: errors.New("timeout")}, http.StatusBadGateway},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			response := serve(t, NewHandler(tc.interviews, tc.reports).GetPDF, "/interviews/i1/report.pdf")
			if response.Code != tc.want {
				t.Fatalf("status %d, want %d", response.Code, tc.want)
			}
		})
	}
}

func TestGetPDFStreamsOwnerReportAsAttachment(t *testing.T) {
	pdf := []byte("%PDF-1.7 report")
	response := serve(t, NewHandler(stubInterviews{}, stubReports{pdf: pdf}).GetPDF, "/interviews/i1/report.pdf")
	if response.Code != http.StatusOK || response.Header().Get("Content-Type") != "application/pdf" {
		t.Fatalf("status %d, content type %q", response.Code, response.Header().Get("Content-Type"))
	}
	if !strings.Contains(response.Header().Get("Content-Disposition"), "attachment") || response.Body.String() != string(pdf) {
		t.Fatalf("unexpected download: %q / %q", response.Header().Get("Content-Disposition"), response.Body.String())
	}
}

func TestHTTPRepositoryPDF(t *testing.T) {
	cases := map[string]struct {
		status  int
		body    string
		wantErr error
		wantAny bool
	}{
		"valid PDF":       {http.StatusOK, "%PDF-1.7 body", nil, false},
		"not generated":   {http.StatusNotFound, "", ErrNotReady, false},
		"upstream failed": {http.StatusInternalServerError, "", nil, true},
		"not a PDF":       {http.StatusOK, "<html>", nil, true},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != "/api/v1/interview/by-interview-id/i%2F1/report.pdf" && r.URL.RawPath != "/api/v1/interview/by-interview-id/i%2F1/report.pdf" {
					t.Errorf("interview ID must be path-escaped, got %s", r.URL.EscapedPath())
				}
				w.WriteHeader(tc.status)
				_, _ = w.Write([]byte(tc.body))
			}))
			defer server.Close()
			pdf, err := NewHTTPRepository(server.URL+"/").GetPDFByInterviewID(context.Background(), "i/1")
			switch {
			case tc.wantErr != nil && !errors.Is(err, tc.wantErr):
				t.Fatalf("want %v, got %v", tc.wantErr, err)
			case tc.wantAny && err == nil:
				t.Fatal("expected an error")
			case tc.wantErr == nil && !tc.wantAny && (err != nil || string(pdf) != tc.body):
				t.Fatalf("got %q, %v", pdf, err)
			}
		})
	}
}

func TestHTTPRepositoryReportErrors(t *testing.T) {
	for name, handler := range map[string]http.HandlerFunc{
		"upstream failed": func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusBadGateway) },
		"malformed JSON":  func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write([]byte("{")) },
	} {
		t.Run(name, func(t *testing.T) {
			server := httptest.NewServer(handler)
			defer server.Close()
			if _, err := NewHTTPRepository(server.URL).GetByInterviewID(context.Background(), "i1"); err == nil || errors.Is(err, ErrNotReady) {
				t.Fatalf("expected a service error, got %v", err)
			}
		})
	}
	unreachable := NewHTTPRepository("http://127.0.0.1:1")
	if _, err := unreachable.GetByInterviewID(context.Background(), "i1"); err == nil {
		t.Fatal("expected a connection error for the report")
	}
	if _, err := unreachable.GetPDFByInterviewID(context.Background(), "i1"); err == nil {
		t.Fatal("expected a connection error for the PDF")
	}
}

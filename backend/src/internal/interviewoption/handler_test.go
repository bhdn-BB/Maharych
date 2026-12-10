package interviewoption

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"testing"

	"maharych-api/src/internal/database"
	"maharych-api/src/internal/model"
	"maharych-api/src/internal/testdb"

	"github.com/gin-gonic/gin"
)

type failingRepository struct{}

func (failingRepository) FindAllOrdered(context.Context) ([]model.InterviewOption, error) {
	return nil, errors.New("database is down")
}

func (failingRepository) FindByCategoryAndKey(context.Context, string, string) (*model.InterviewOption, error) {
	return nil, errors.New("database is down")
}

func serve(repo Repository) *httptest.ResponseRecorder {
	gin.SetMode(gin.TestMode)
	router := gin.New()
	router.GET("/interview-options", NewHandler(NewService(repo)).GetAll)
	rec := httptest.NewRecorder()
	router.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/interview-options", nil))
	return rec
}

func TestGetAllReturnsGroupedOptions(t *testing.T) {
	rec := serve(optionFixture{
		{Category: "level", Key: "junior"},
		{Category: "position", Key: "backend"},
		{Category: "focus", Key: "algorithms"},
	})
	var body OptionsResponse
	if rec.Code != http.StatusOK || json.Unmarshal(rec.Body.Bytes(), &body) != nil {
		t.Fatalf("status %d: %s", rec.Code, rec.Body.String())
	}
	if len(body.Levels) != 1 || len(body.Positions) != 1 || len(body.Focuses) != 1 {
		t.Fatalf("options not grouped: %+v", body)
	}
}

func TestGetAllReportsRepositoryFailure(t *testing.T) {
	if rec := serve(failingRepository{}); rec.Code != http.StatusInternalServerError {
		t.Fatalf("status %d", rec.Code)
	}
}

func TestRepositoryReadsSeededOptions(t *testing.T) {
	db := testdb.Open(t, "test_interviewoption")
	database.Seed(db)
	repo := NewRepository(db)
	all, err := repo.FindAllOrdered(context.Background())
	if err != nil || len(all) != 13 {
		t.Fatalf("FindAllOrdered: %d options, %v", len(all), err)
	}
	for i := 1; i < len(all); i++ {
		prev, cur := all[i-1], all[i]
		if prev.Category > cur.Category || (prev.Category == cur.Category && prev.SortOrder > cur.SortOrder) {
			t.Fatalf("options not ordered at %d: %+v then %+v", i, prev, cur)
		}
	}
	option, err := repo.FindByCategoryAndKey(context.Background(), "focus", "behavioral")
	if err != nil || option.Label != "Behavioral" {
		t.Fatalf("FindByCategoryAndKey: %+v, %v", option, err)
	}
	if _, err := repo.FindByCategoryAndKey(context.Background(), "focus", "missing"); err == nil {
		t.Fatal("missing option was found")
	}
}

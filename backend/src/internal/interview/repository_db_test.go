package interview

import (
	"context"
	"errors"
	"testing"
	"time"

	"maharych-api/src/internal/model"
	"maharych-api/src/internal/testdb"
)

func newInterview(userID uint, startedAt time.Time, version int) *model.Interview {
	return &model.Interview{UserID: userID, Level: "middle", Position: "backend", Focus: "algorithms",
		Status: "in_progress", StartedAt: startedAt, ScenarioVersion: version, Language: "uk"}
}

func TestRepositoryCRUDAndOwnership(t *testing.T) {
	repo := NewRepository(testdb.Open(t, "test_interview"))
	ctx := context.Background()
	base := time.Date(2026, 11, 1, 10, 0, 0, 0, time.UTC)

	first, second := newInterview(1, base, 2), newInterview(1, base.Add(time.Hour), 2)
	legacy, foreign := newInterview(1, base.Add(2*time.Hour), 1), newInterview(2, base, 2)
	for _, i := range []*model.Interview{first, second, legacy, foreign} {
		if err := repo.Create(ctx, i); err != nil {
			t.Fatalf("Create: %v", err)
		}
	}

	if got, err := repo.FindByIDAndUser(ctx, first.ID.String(), 1); err != nil || got.ID != first.ID {
		t.Fatalf("FindByIDAndUser: %+v, %v", got, err)
	}
	if _, err := repo.FindByIDAndUser(ctx, foreign.ID.String(), 1); !errors.Is(err, ErrNotFound) {
		t.Fatalf("another user's interview: %v", err)
	}
	if _, err := repo.FindByID(ctx, legacy.ID.String()); !errors.Is(err, ErrNotFound) {
		t.Fatalf("pre-v2 interview must be hidden: %v", err)
	}
	if got, err := repo.FindByID(ctx, foreign.ID.String()); err != nil || got.UserID != 2 {
		t.Fatalf("FindByID: %+v, %v", got, err)
	}

	items, total, err := repo.ListByUser(ctx, 1, 1, 0)
	if err != nil || total != 2 || len(items) != 1 || items[0].ID != second.ID {
		t.Fatalf("ListByUser page 1: total=%d items=%+v err=%v", total, items, err)
	}
	items, _, _ = repo.ListByUser(ctx, 1, 1, 1)
	if len(items) != 1 || items[0].ID != first.ID {
		t.Fatalf("ListByUser page 2: %+v", items)
	}

	ended := base.Add(30 * time.Minute)
	first.Status, first.EndedAt = "completed", &ended
	if err := repo.Save(ctx, first); err != nil {
		t.Fatalf("Save: %v", err)
	}
	if got, _ := repo.FindByID(ctx, first.ID.String()); got.Status != "completed" || got.EndedAt == nil {
		t.Fatalf("Save not persisted: %+v", got)
	}

	// Delete is scoped to the owner.
	stolen := *foreign
	stolen.UserID = 1
	_ = repo.Delete(ctx, &stolen)
	if _, err := repo.FindByID(ctx, foreign.ID.String()); err != nil {
		t.Fatalf("Delete removed another user's interview: %v", err)
	}
	if err := repo.Delete(ctx, first); err != nil {
		t.Fatalf("Delete: %v", err)
	}
	if _, err := repo.FindByID(ctx, first.ID.String()); !errors.Is(err, ErrNotFound) {
		t.Fatalf("interview not deleted: %v", err)
	}
}

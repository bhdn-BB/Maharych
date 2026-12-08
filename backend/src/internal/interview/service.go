package interview

import (
	"context"
	"errors"

	"maharych-api/src/internal/model"
)

// Interview lifecycle statuses stored in interviews.status.
const (
	StatusInProgress = "in_progress"
	StatusFinalizing = "finalizing"
	StatusCompleted  = "completed"
	StatusAbandoned  = "abandoned"
)

var (
	ErrNotFound        = errors.New("interview not found")
	ErrNotInProgress   = errors.New("interview is not in progress")
	ErrProfileRequired = errors.New("candidate profile required")
	ErrInvalidOption   = errors.New("invalid interview option")
	// ErrFinalizerUnavailable means finalization cannot be requested (no broker configured).
	ErrFinalizerUnavailable = errors.New("interview finalization is unavailable")
	// ErrFinalizing means the report is being built; deleting now would race the PDF worker.
	ErrFinalizing = errors.New("interview report is being prepared")
)

// Purger removes the AI-side data of an interview (conversation, answers, report). It must be
// idempotent so a retried delete succeeds after a partial failure.
type Purger interface {
	DeleteInterview(ctx context.Context, interviewID string) error
}

type profileReader interface {
	Get(ctx context.Context, userID uint) (*model.Profile, error)
}

type optionReader interface {
	FindByCategoryAndKey(ctx context.Context, category, key string) (*model.InterviewOption, error)
}

// Service exposes the existing interview API while separating commands from queries.
type Service struct {
	*Commands
	*Queries
}

// Commands owns operations that change interview state.
type Commands struct {
	repo     CommandRepository
	profiles profileReader
	options  optionReader
	finisher Finisher
	purger   Purger
}

// Queries owns read-only interview operations.
type Queries struct {
	repo QueryRepository
}

// NewService wires the interview domain. The finisher may be nil only when finalization is
// intentionally unavailable; End then fails explicitly instead of completing without the AI.
func NewService(repo Repository, profiles profileReader, options optionReader, finisher Finisher) *Service {
	return &Service{
		Commands: &Commands{repo: repo, profiles: profiles, options: options, finisher: finisher},
		Queries:  &Queries{repo: repo},
	}
}

// WithPurger enables deleting interviews together with their AI-side data.
func (s *Service) WithPurger(purger Purger) *Service {
	s.Commands.purger = purger
	return s
}

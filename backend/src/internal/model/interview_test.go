package model

import (
	"testing"

	"github.com/google/uuid"
)

func TestBeforeCreateAssignsIDOnlyWhenMissing(t *testing.T) {
	var fresh Interview
	if err := fresh.BeforeCreate(nil); err != nil || fresh.ID == uuid.Nil {
		t.Fatalf("no ID assigned: %v", err)
	}
	fixed := uuid.New()
	existing := Interview{ID: fixed}
	_ = existing.BeforeCreate(nil)
	if existing.ID != fixed {
		t.Fatal("existing ID was replaced")
	}
}

func TestIsSupportedInterviewFocus(t *testing.T) {
	for _, key := range []string{"algorithms", "system-design", "behavioral"} {
		if !IsSupportedInterviewFocus(key) {
			t.Errorf("%q not supported", key)
		}
	}
	for _, key := range []string{"", "frontend", "Algorithms"} {
		if IsSupportedInterviewFocus(key) {
			t.Errorf("%q supported", key)
		}
	}
}

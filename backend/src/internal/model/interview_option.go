package model

import "time"

// IsSupportedInterviewFocus reports whether a new oral interview supports this focus.
func IsSupportedInterviewFocus(key string) bool {
	return key == "algorithms" || key == "system-design" || key == "behavioral"
}

type InterviewOption struct {
	ID          uint      `gorm:"primaryKey" json:"id"`
	CreatedAt   time.Time `json:"-"`
	UpdatedAt   time.Time `json:"-"`
	Category    string    `gorm:"not null;size:20;index;uniqueIndex:idx_interview_options_category_key" json:"category"`
	Key         string    `gorm:"not null;size:30;uniqueIndex:idx_interview_options_category_key" json:"key"`
	Label       string    `gorm:"not null;size:50" json:"label"`
	Description *string   `gorm:"size:100" json:"description,omitempty"`
	Icon        string    `gorm:"not null;size:30" json:"icon"`
	SortOrder   int       `gorm:"not null;default:0" json:"sortOrder"`
}

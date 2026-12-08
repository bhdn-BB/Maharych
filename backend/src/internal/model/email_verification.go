package model

import "time"

// EmailVerification is the pending confirmation code of an account (at most one per user).
// Only an HMAC of the code is stored.
type EmailVerification struct {
	UserID    uint      `gorm:"primaryKey;autoIncrement:false"`
	User      User      `gorm:"constraint:OnDelete:CASCADE"`
	CodeHash  string    `gorm:"size:64;not null"`
	ExpiresAt time.Time `gorm:"not null"`
	SentAt    time.Time `gorm:"not null"`
	Attempts  int       `gorm:"not null;default:0"`
}

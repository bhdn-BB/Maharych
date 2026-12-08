package database

import (
	"fmt"
	"log"
	"os"
	"time"

	"maharych-api/src/internal/model"

	"gorm.io/driver/postgres"
	"gorm.io/gorm"
	"gorm.io/gorm/logger"
)

// Connection pool limits of the API process.
const (
	maxOpenConns = 40
	maxIdleConns = 20
)

func Connect(dsn string) (*gorm.DB, error) {
	db, err := gorm.Open(postgres.Open(dsn), &gorm.Config{
		// SQL goes to the log without bound values, so e-mail addresses, password hashes
		// and Google account IDs never reach it; "not found" is a normal outcome, not an error.
		Logger: logger.New(log.New(os.Stdout, "", log.LstdFlags), logger.Config{
			SlowThreshold:             200 * time.Millisecond,
			LogLevel:                  logger.Warn,
			IgnoreRecordNotFoundError: true,
			ParameterizedQueries:      true,
		}),
	})
	if err != nil {
		return nil, fmt.Errorf("failed to connect to database: %w", err)
	}
	sqlDB, err := db.DB()
	if err != nil {
		return nil, fmt.Errorf("database handle: %w", err)
	}
	// Without a cap every concurrent request opens its own connection, and under load
	// PostgreSQL (max_connections = 100, shared with voice_ai_service and feedback_service)
	// rejects them with "too many clients". With a cap, extra requests wait for a free one.
	sqlDB.SetMaxOpenConns(maxOpenConns)
	sqlDB.SetMaxIdleConns(maxIdleConns)
	sqlDB.SetConnMaxLifetime(30 * time.Minute)
	sqlDB.SetConnMaxIdleTime(5 * time.Minute)
	return db, nil
}

func Migrate(db *gorm.DB) error {
	migrator := db.Migrator()
	addsVerifiedColumn := migrator.HasTable(&model.User{}) && !migrator.HasColumn(&model.User{}, "EmailVerified")
	if err := db.AutoMigrate(&model.User{}, &model.EmailVerification{}, &model.InterviewOption{}, &model.Interview{}, &model.Profile{}); err != nil {
		return fmt.Errorf("migrate schema: %w", err)
	}
	if addsVerifiedColumn {
		// Accounts linked to Google already proved their address; password accounts
		// confirm it with a code on their next sign-in.
		if err := db.Model(&model.User{}).Where("google_sub IS NOT NULL").Update("email_verified", true).Error; err != nil {
			return fmt.Errorf("backfill email_verified: %w", err)
		}
	}
	return nil
}

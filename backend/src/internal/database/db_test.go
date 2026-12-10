package database

import (
	"os"
	"strings"
	"testing"

	"maharych-api/src/internal/model"
)

func TestConnectReportsUnreachableDatabase(t *testing.T) {
	if _, err := Connect("host=127.0.0.1 port=1 user=x dbname=x sslmode=disable connect_timeout=2"); err == nil {
		t.Fatal("expected an error for an unreachable database")
	}
}

// testDSN returns TEST_DATABASE_URL when it points to a disposable *_test database.
func testDSN(t *testing.T) string {
	t.Helper()
	dsn := os.Getenv("TEST_DATABASE_URL")
	if dsn == "" {
		t.Skip("TEST_DATABASE_URL is not set")
	}
	if !strings.Contains(dsn, "_test") {
		t.Fatal("TEST_DATABASE_URL must point to a disposable *_test database")
	}
	return dsn
}

func TestMigrateBackfillsVerifiedGoogleAccountsAndSeedIsIdempotent(t *testing.T) {
	db, err := Connect(testDSN(t))
	if err != nil {
		t.Fatalf("Connect: %v", err)
	}
	sqlDB, _ := db.DB()
	defer sqlDB.Close()
	if got := sqlDB.Stats().MaxOpenConnections; got != maxOpenConns {
		t.Fatalf("pool limit = %d, want %d", got, maxOpenConns)
	}
	if err := db.Exec("DROP SCHEMA public CASCADE; CREATE SCHEMA public").Error; err != nil {
		t.Fatalf("reset schema: %v", err)
	}

	// A database from before e-mail verification: users table without email_verified.
	if err := db.AutoMigrate(&model.User{}); err != nil {
		t.Fatal(err)
	}
	if err := db.Migrator().DropColumn(&model.User{}, "EmailVerified"); err != nil {
		t.Fatal(err)
	}
	sub := "google-subject"
	if err := db.Exec("INSERT INTO users (created_at, updated_at, email, google_sub) VALUES (now(), now(), 'g@example.com', ?), (now(), now(), 'p@example.com', NULL)", sub).Error; err != nil {
		t.Fatal(err)
	}

	if err := Migrate(db); err != nil {
		t.Fatalf("Migrate: %v", err)
	}
	var users []model.User
	db.Order("email").Find(&users)
	if len(users) != 2 || !users[0].EmailVerified || users[1].EmailVerified {
		t.Fatalf("backfill wrong: %+v", users)
	}
	if err := Migrate(db); err != nil {
		t.Fatalf("second Migrate: %v", err)
	}

	Seed(db)
	Seed(db)
	var options, behavioral int64
	db.Model(&model.InterviewOption{}).Count(&options)
	db.Model(&model.InterviewOption{}).Where("category = ? AND key = ?", "focus", "behavioral").Count(&behavioral)
	if options != 13 || behavioral != 1 {
		t.Fatalf("seed not idempotent: %d options, %d behavioral", options, behavioral)
	}
}

// Package testdb gives repository tests an isolated PostgreSQL schema in the disposable
// database named by TEST_DATABASE_URL; without that variable the test is skipped.
package testdb

import (
	"os"
	"strings"
	"testing"

	"maharych-api/src/internal/database"

	"gorm.io/gorm"
)

// Open recreates schema, migrates it and returns a connection that works inside it.
// Each package uses its own schema because packages are tested in parallel.
func Open(t testing.TB, schema string) *gorm.DB {
	t.Helper()
	db, err := database.Connect(DSN(t, schema))
	if err != nil {
		t.Fatalf("connect to schema %s: %v", schema, err)
	}
	t.Cleanup(func() {
		if raw, err := db.DB(); err == nil {
			_ = raw.Close()
		}
	})
	if err := database.Migrate(db); err != nil {
		t.Fatalf("migrate: %v", err)
	}
	return db
}

// DSN recreates an empty schema and returns a connection string whose search_path points to it.
func DSN(t testing.TB, schema string) string {
	t.Helper()
	dsn := testDSN(t)
	admin, err := database.Connect(dsn)
	if err != nil {
		t.Fatalf("connect: %v", err)
	}
	if err := admin.Exec("DROP SCHEMA IF EXISTS " + schema + " CASCADE; CREATE SCHEMA " + schema).Error; err != nil {
		t.Fatalf("reset schema %s: %v", schema, err)
	}
	if raw, err := admin.DB(); err == nil {
		_ = raw.Close()
	}
	return withSearchPath(dsn, schema)
}

func testDSN(t testing.TB) string {
	t.Helper()
	dsn := strings.TrimSpace(os.Getenv("TEST_DATABASE_URL"))
	if dsn == "" {
		t.Skip("TEST_DATABASE_URL is not set")
	}
	if !strings.Contains(dsn, "_test") {
		t.Fatal("TEST_DATABASE_URL must point to a disposable *_test database")
	}
	return dsn
}

func withSearchPath(dsn, schema string) string {
	if !strings.Contains(dsn, "://") {
		return dsn + " search_path=" + schema
	}
	if strings.Contains(dsn, "?") {
		return dsn + "&search_path=" + schema
	}
	return dsn + "?search_path=" + schema
}

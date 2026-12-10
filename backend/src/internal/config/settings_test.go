package config

import "testing"

func TestDSNPrefersURL(t *testing.T) {
	if got := (DB{URL: "postgres://u:p@h/db", Host: "ignored"}).DSN(); got != "postgres://u:p@h/db" {
		t.Fatalf("DSN() = %q", got)
	}
	want := "host=db port=5432 user=postgres password=secret dbname=maharych sslmode=disable"
	if got := (DB{Host: "db", Port: "5432", User: "postgres", Password: "secret", Name: "maharych"}).DSN(); got != want {
		t.Fatalf("DSN() = %q, want %q", got, want)
	}
}

func TestSMTPEnabledNeedsHostUserAndPassword(t *testing.T) {
	full := SMTP{Host: "smtp.example.com", User: "u@example.com", Password: "secret"}
	if !full.Enabled() {
		t.Fatal("complete settings are disabled")
	}
	for _, s := range []SMTP{{User: "u", Password: "p"}, {Host: "h", Password: "p"}, {Host: "h", User: "u", Password: "  "}} {
		if s.Enabled() {
			t.Errorf("incomplete settings enabled: %+v", s)
		}
	}
}

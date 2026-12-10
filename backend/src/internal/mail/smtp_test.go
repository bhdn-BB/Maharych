package mail

import (
	"context"
	"net"
	"net/textproto"
	"strings"
	"testing"
	"time"
)

func TestNewSMTPRequiresHostUserAndPassword(t *testing.T) {
	cases := [][3]string{{"", "user@example.com", "secret"}, {"smtp.example.com", "", "secret"}, {"smtp.example.com", "user@example.com", "  "}}
	for _, c := range cases {
		if _, err := NewSMTP(c[0], "", c[1], c[2], ""); err == nil {
			t.Errorf("NewSMTP(%q, %q, %q) accepted incomplete settings", c[0], c[1], c[2])
		}
	}
}

func TestNewSMTPNormalisesSettings(t *testing.T) {
	s, err := NewSMTP(" smtp.example.com ", "", " user@example.com ", "abcd efgh ijkl", "Maharych")
	if err != nil {
		t.Fatalf("NewSMTP: %v", err)
	}
	if s.port != "587" || s.host != "smtp.example.com" || s.password != "abcdefghijkl" {
		t.Fatalf("settings not normalised: port=%q host=%q password=%q", s.port, s.host, s.password)
	}
	if got := s.From(); got != `"Maharych" <user@example.com>` {
		t.Fatalf("From() = %q", got)
	}
}

func TestParseFrom(t *testing.T) {
	cases := []struct{ from, name, address string }{
		{"", "", "user@example.com"},
		{"Maharych", "Maharych", "user@example.com"},
		{"Maharych <noreply@example.com>", "Maharych", "noreply@example.com"},
	}
	for _, c := range cases {
		got, err := parseFrom(c.from, "user@example.com")
		if err != nil || got.Name != c.name || got.Address != c.address {
			t.Errorf("parseFrom(%q) = %+v, %v", c.from, got, err)
		}
	}
	if _, err := NewSMTP("smtp.example.com", "587", "user@example.com", "secret", "<broken@"); err == nil {
		t.Fatal("invalid SMTP_FROM was accepted")
	}
}

func TestMessageHasHeadersAndCRLFBody(t *testing.T) {
	s, _ := NewSMTP("smtp.example.com", "587", "user@example.com", "secret", "Maharych <noreply@example.com>")
	msg := string(s.message("to@example.com", "Код підтвердження", "line 1\nline 2"))
	for _, want := range []string{
		"From: \"Maharych\" <noreply@example.com>\r\n", "To: to@example.com\r\n", "Subject: Код підтвердження\r\n",
		"Content-Type: text/plain; charset=UTF-8\r\n", "@example.com>\r\n", "\r\n\r\nline 1\r\nline 2\r\n",
	} {
		if !strings.Contains(msg, want) {
			t.Errorf("message lacks %q:\n%s", want, msg)
		}
	}
}

func TestSendRejectsInvalidRecipient(t *testing.T) {
	s, _ := NewSMTP("127.0.0.1", "587", "user@example.com", "secret", "")
	if err := s.Send(context.Background(), "not an address", "s", "b"); err == nil || !strings.Contains(err.Error(), "invalid recipient") {
		t.Fatalf("expected invalid recipient error, got %v", err)
	}
}

func TestSendReportsUnreachableServer(t *testing.T) {
	ln, _ := net.Listen("tcp", "127.0.0.1:0")
	host, port, _ := net.SplitHostPort(ln.Addr().String())
	_ = ln.Close()
	s, _ := NewSMTP(host, port, "user@example.com", "secret", "")
	s.timeout = 2 * time.Second
	if err := s.Send(context.Background(), "to@example.com", "s", "b"); err == nil || !strings.Contains(err.Error(), "connect to SMTP server") {
		t.Fatalf("expected connection error, got %v", err)
	}
}

// fakeSMTP answers EHLO with the given extension and every other command with 500.
func fakeSMTP(t *testing.T, extension string) (host, port string) {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = ln.Close() })
	go func() {
		conn, err := ln.Accept()
		if err != nil {
			return
		}
		defer conn.Close()
		tp := textproto.NewConn(conn)
		_ = tp.PrintfLine("220 localhost ESMTP")
		for {
			line, err := tp.ReadLine()
			if err != nil {
				return
			}
			switch strings.ToUpper(strings.Fields(line + " x")[0]) {
			case "EHLO":
				_ = tp.PrintfLine("250-localhost")
				_ = tp.PrintfLine("250 %s", extension)
			case "QUIT":
				_ = tp.PrintfLine("221 bye")
				return
			default:
				_ = tp.PrintfLine("500 not supported")
			}
		}
	}()
	host, port, _ = net.SplitHostPort(ln.Addr().String())
	return host, port
}

func TestSendRequiresStartTLS(t *testing.T) {
	host, port := fakeSMTP(t, "AUTH PLAIN")
	s, _ := NewSMTP(host, port, "user@example.com", "secret", "")
	if err := s.Send(context.Background(), "to@example.com", "s", "b"); err == nil || !strings.Contains(err.Error(), "does not offer STARTTLS") {
		t.Fatalf("expected STARTTLS requirement, got %v", err)
	}
}

func TestSendReportsFailedStartTLS(t *testing.T) {
	host, port := fakeSMTP(t, "STARTTLS")
	s, _ := NewSMTP(host, port, "user@example.com", "secret", "")
	if err := s.Send(context.Background(), "to@example.com", "s", "b"); err == nil || !strings.Contains(err.Error(), "SMTP STARTTLS") {
		t.Fatalf("expected STARTTLS failure, got %v", err)
	}
}

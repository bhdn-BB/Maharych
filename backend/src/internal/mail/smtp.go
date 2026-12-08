// Package mail sends transactional email (verification codes) over SMTP.
package mail

import (
	"context"
	"crypto/rand"
	"crypto/tls"
	"encoding/hex"
	"fmt"
	"net"
	netmail "net/mail"
	"net/smtp"
	"strings"
	"time"
)

// Sender delivers one plain-text message.
type Sender interface {
	Send(ctx context.Context, to, subject, body string) error
}

// SMTP sends through an authenticated SMTP server: STARTTLS on port 587, implicit TLS on 465.
type SMTP struct {
	host     string
	port     string
	user     string
	password string
	from     netmail.Address
	timeout  time.Duration
}

// NewSMTP builds a sender. from may be a full address ("Maharych <a@b.c>") or only a
// display name, in which case the authenticated user is the address.
func NewSMTP(host, port, user, password, from string) (*SMTP, error) {
	host, port, user = strings.TrimSpace(host), strings.TrimSpace(port), strings.TrimSpace(user)
	password = strings.ReplaceAll(strings.TrimSpace(password), " ", "")
	if host == "" || user == "" || password == "" {
		return nil, fmt.Errorf("SMTP host, user and password are required")
	}
	if port == "" {
		port = "587"
	}
	sender, err := parseFrom(strings.TrimSpace(from), user)
	if err != nil {
		return nil, err
	}
	return &SMTP{host: host, port: port, user: user, password: password, from: sender, timeout: 15 * time.Second}, nil
}

func parseFrom(from, user string) (netmail.Address, error) {
	if from == "" {
		return netmail.Address{Address: user}, nil
	}
	if strings.Contains(from, "@") {
		parsed, err := netmail.ParseAddress(from)
		if err != nil {
			return netmail.Address{}, fmt.Errorf("invalid SMTP_FROM: %w", err)
		}
		return *parsed, nil
	}
	return netmail.Address{Name: from, Address: user}, nil
}

// From returns the formatted sender address.
func (s *SMTP) From() string { return s.from.String() }

func (s *SMTP) Send(ctx context.Context, to, subject, body string) error {
	recipient, err := netmail.ParseAddress(to)
	if err != nil {
		return fmt.Errorf("invalid recipient: %w", err)
	}
	ctx, cancel := context.WithTimeout(ctx, s.timeout)
	defer cancel()

	address := net.JoinHostPort(s.host, s.port)
	dialer := &net.Dialer{}
	var conn net.Conn
	if s.port == "465" {
		conn, err = (&tls.Dialer{NetDialer: dialer, Config: &tls.Config{ServerName: s.host, MinVersion: tls.VersionTLS12}}).DialContext(ctx, "tcp", address)
	} else {
		conn, err = dialer.DialContext(ctx, "tcp", address)
	}
	if err != nil {
		return fmt.Errorf("connect to SMTP server: %w", err)
	}
	if deadline, ok := ctx.Deadline(); ok {
		_ = conn.SetDeadline(deadline)
	}
	client, err := smtp.NewClient(conn, s.host)
	if err != nil {
		_ = conn.Close()
		return fmt.Errorf("SMTP handshake: %w", err)
	}
	defer client.Close()

	if s.port != "465" {
		if ok, _ := client.Extension("STARTTLS"); !ok {
			return fmt.Errorf("SMTP server does not offer STARTTLS")
		}
		if err := client.StartTLS(&tls.Config{ServerName: s.host, MinVersion: tls.VersionTLS12}); err != nil {
			return fmt.Errorf("SMTP STARTTLS: %w", err)
		}
	}
	if err := client.Auth(smtp.PlainAuth("", s.user, s.password, s.host)); err != nil {
		return fmt.Errorf("SMTP authentication failed: %w", err)
	}
	if err := client.Mail(s.from.Address); err != nil {
		return fmt.Errorf("SMTP MAIL FROM: %w", err)
	}
	if err := client.Rcpt(recipient.Address); err != nil {
		return fmt.Errorf("SMTP RCPT TO: %w", err)
	}
	writer, err := client.Data()
	if err != nil {
		return fmt.Errorf("SMTP DATA: %w", err)
	}
	if _, err := writer.Write(s.message(recipient.Address, subject, body)); err != nil {
		_ = writer.Close()
		return fmt.Errorf("write message: %w", err)
	}
	if err := writer.Close(); err != nil {
		return fmt.Errorf("SMTP message rejected: %w", err)
	}
	return client.Quit()
}

func (s *SMTP) message(to, subject, body string) []byte {
	id := make([]byte, 12)
	_, _ = rand.Read(id)
	domain := s.from.Address[strings.LastIndex(s.from.Address, "@")+1:]
	headers := []string{
		"From: " + s.from.String(),
		"To: " + to,
		"Subject: " + subject,
		"Date: " + time.Now().UTC().Format(time.RFC1123Z),
		"Message-ID: <" + hex.EncodeToString(id) + "@" + domain + ">",
		"MIME-Version: 1.0",
		"Content-Type: text/plain; charset=UTF-8",
		"Content-Transfer-Encoding: 8bit",
	}
	text := strings.ReplaceAll(strings.ReplaceAll(body, "\r\n", "\n"), "\n", "\r\n")
	return []byte(strings.Join(headers, "\r\n") + "\r\n\r\n" + text + "\r\n")
}

package mail

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/base64"
	"encoding/pem"
	"math/big"
	"net"
	"net/textproto"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"
)

// serverCert is a self-signed certificate for 127.0.0.1. TestMain makes it a trusted root through
// SSL_CERT_FILE, which Go reads when it first loads the system pool on Linux.
var serverCert tls.Certificate

func TestMain(m *testing.M) {
	dir, err := os.MkdirTemp("", "smtp-tls")
	if err != nil {
		panic(err)
	}
	key, _ := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	template := &x509.Certificate{
		SerialNumber:          big.NewInt(1),
		Subject:               pkix.Name{CommonName: "test SMTP server"},
		NotBefore:             time.Now().Add(-time.Hour),
		NotAfter:              time.Now().Add(time.Hour),
		IPAddresses:           []net.IP{net.ParseIP("127.0.0.1")},
		KeyUsage:              x509.KeyUsageDigitalSignature | x509.KeyUsageCertSign,
		ExtKeyUsage:           []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
		BasicConstraintsValid: true,
		IsCA:                  true,
	}
	der, err := x509.CreateCertificate(rand.Reader, template, template, &key.PublicKey, key)
	if err != nil {
		panic(err)
	}
	certPEM := pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der})
	keyDER, _ := x509.MarshalECPrivateKey(key)
	keyPEM := pem.EncodeToMemory(&pem.Block{Type: "EC PRIVATE KEY", Bytes: keyDER})
	if serverCert, err = tls.X509KeyPair(certPEM, keyPEM); err != nil {
		panic(err)
	}
	path := filepath.Join(dir, "ca.pem")
	if err := os.WriteFile(path, certPEM, 0o600); err != nil {
		panic(err)
	}
	_ = os.Setenv("SSL_CERT_FILE", path)
	code := m.Run()
	_ = os.RemoveAll(dir)
	os.Exit(code)
}

func requireLinuxRoots(t *testing.T) {
	t.Helper()
	if runtime.GOOS != "linux" {
		t.Skip("SSL_CERT_FILE overrides the system roots only on Linux")
	}
}

// smtpSession records what a TLS-capable fake SMTP server received.
type smtpSession struct {
	mu   sync.Mutex
	auth string
	from string
	rcpt string
	data string
}

type smtpBehaviour struct {
	implicitTLS bool   // port 465: TLS from the first byte
	rejectRcpt  bool   // answer RCPT TO with 550
	rejectData  bool   // answer the end of DATA with 554
	rejectAuth  bool   // answer AUTH with 535
	rejectMail  bool   // answer MAIL FROM with 550
	failDataCmd bool   // answer DATA with 451
	addr        string // listen address; random port when empty
}

func fakeTLSSMTP(t *testing.T, b smtpBehaviour) (host, port string, session *smtpSession) {
	t.Helper()
	addr := b.addr
	if addr == "" {
		addr = "127.0.0.1:0"
	}
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		t.Skipf("cannot listen on %s: %v", addr, err)
	}
	t.Cleanup(func() { _ = ln.Close() })
	session = &smtpSession{}
	tlsConfig := &tls.Config{Certificates: []tls.Certificate{serverCert}}
	go func() {
		conn, err := ln.Accept()
		if err != nil {
			return
		}
		if b.implicitTLS {
			conn = tls.Server(conn, tlsConfig)
		}
		defer func() { _ = conn.Close() }()
		tp := textproto.NewConn(conn)
		reply := func(format string, args ...any) { _ = tp.PrintfLine(format, args...) }
		reply("220 localhost ESMTP")
		secure := b.implicitTLS
		for {
			line, err := tp.ReadLine()
			if err != nil {
				return
			}
			verb := strings.ToUpper(strings.Fields(line + " x")[0])
			switch {
			case verb == "EHLO" && !secure:
				reply("250-localhost")
				reply("250 STARTTLS")
			case verb == "EHLO":
				reply("250-localhost")
				reply("250 AUTH PLAIN")
			case verb == "STARTTLS":
				reply("220 ready")
				conn = tls.Server(conn, tlsConfig)
				tp = textproto.NewConn(conn)
				secure = true
			case verb == "AUTH":
				if b.rejectAuth {
					reply("535 authentication failed")
					continue
				}
				fields := strings.Fields(line)
				decoded, _ := base64.StdEncoding.DecodeString(fields[len(fields)-1])
				session.mu.Lock()
				session.auth = string(decoded)
				session.mu.Unlock()
				reply("235 ok")
			case verb == "MAIL":
				if b.rejectMail {
					reply("550 sender rejected")
					continue
				}
				session.mu.Lock()
				session.from = line
				session.mu.Unlock()
				reply("250 ok")
			case verb == "RCPT":
				if b.rejectRcpt {
					reply("550 no such user")
					continue
				}
				session.mu.Lock()
				session.rcpt = line
				session.mu.Unlock()
				reply("250 ok")
			case verb == "DATA":
				if b.failDataCmd {
					reply("451 try later")
					continue
				}
				reply("354 go ahead")
				body, err := tp.ReadDotBytes()
				if err != nil {
					return
				}
				session.mu.Lock()
				session.data = string(body)
				session.mu.Unlock()
				if b.rejectData {
					reply("554 rejected")
				} else {
					reply("250 queued")
				}
			case verb == "QUIT":
				reply("221 bye")
				return
			default:
				reply("500 unknown")
			}
		}
	}()
	host, port, _ = net.SplitHostPort(ln.Addr().String())
	return host, port, session
}

func TestSendDeliversOverSTARTTLS(t *testing.T) {
	requireLinuxRoots(t)
	host, port, session := fakeTLSSMTP(t, smtpBehaviour{})
	s, _ := NewSMTP(host, port, "user@example.com", "app password", "Maharych <noreply@example.com>")
	if err := s.Send(context.Background(), "Candidate <to@example.com>", "Код", "line 1\nline 2"); err != nil {
		t.Fatalf("Send: %v", err)
	}
	session.mu.Lock()
	defer session.mu.Unlock()
	if session.auth != "\x00user@example.com\x00apppassword" {
		t.Errorf("AUTH PLAIN credentials: %q", session.auth)
	}
	if !strings.Contains(session.from, "<noreply@example.com>") || !strings.Contains(session.rcpt, "<to@example.com>") {
		t.Errorf("envelope: %q %q", session.from, session.rcpt)
	}
	if !strings.Contains(session.data, "Subject: Код") || !strings.Contains(session.data, "line 1\nline 2") {
		t.Errorf("message: %q", session.data)
	}
}

func TestSendDeliversOverImplicitTLS(t *testing.T) {
	requireLinuxRoots(t)
	host, port, session := fakeTLSSMTP(t, smtpBehaviour{implicitTLS: true, addr: "127.0.0.1:465"})
	s, _ := NewSMTP(host, port, "user@example.com", "secret", "")
	if err := s.Send(context.Background(), "to@example.com", "s", "b"); err != nil {
		t.Fatalf("Send: %v", err)
	}
	session.mu.Lock()
	defer session.mu.Unlock()
	if session.data == "" {
		t.Fatal("no message was delivered")
	}
}

func TestSendReportsEachRejectedSMTPStep(t *testing.T) {
	requireLinuxRoots(t)
	for _, tc := range []struct {
		name string
		b    smtpBehaviour
		want string
	}{
		{"authentication", smtpBehaviour{rejectAuth: true}, "SMTP authentication failed"},
		{"sender", smtpBehaviour{rejectMail: true}, "SMTP MAIL FROM"},
		{"recipient", smtpBehaviour{rejectRcpt: true}, "SMTP RCPT TO"},
		{"data command", smtpBehaviour{failDataCmd: true}, "SMTP DATA"},
		{"message", smtpBehaviour{rejectData: true}, "SMTP message rejected"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			host, port, _ := fakeTLSSMTP(t, tc.b)
			s, _ := NewSMTP(host, port, "user@example.com", "secret", "")
			if err := s.Send(context.Background(), "to@example.com", "s", "b"); err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Fatalf("want %q, got %v", tc.want, err)
			}
		})
	}
}

func TestSendReportsAServerThatIsNotSMTP(t *testing.T) {
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = ln.Close() })
	go func() {
		conn, err := ln.Accept()
		if err == nil {
			_, _ = conn.Write([]byte("HTTP/1.1 400 Bad Request\r\n\r\n"))
			_ = conn.Close()
		}
	}()
	host, port, _ := net.SplitHostPort(ln.Addr().String())
	s, _ := NewSMTP(host, port, "user@example.com", "secret", "")
	if err := s.Send(context.Background(), "to@example.com", "s", "b"); err == nil || !strings.Contains(err.Error(), "SMTP handshake") {
		t.Fatalf("want handshake error, got %v", err)
	}
}

package rn

import (
	"errors"
	"net"
	"os"
	"testing"
	"time"
)

// `rn up --forward 22` must not hand the app this machine's sshd: a backend is judged by the rule of `net forward`.
func TestBackendRefusesSSHD(t *testing.T) {
	dialer := net.Dialer{Timeout: time.Second}
	conn, err := dialer.DialContext(t.Context(), "tcp", "127.0.0.1:22")
	if os.Getuid() == 0 || err != nil {
		t.Skip("needs a system listener on port 22 and an account that is not root")
	}
	_ = conn.Close()
	if backend, err := backendConnect(t.Context(), 22, time.Second); !errors.Is(err, errBackendOwner) {
		if err == nil {
			_ = backend.Close()
		}
		t.Errorf("port 22: %v, want %v", err, errBackendOwner)
	}
}

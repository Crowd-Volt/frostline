package slots

import (
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/cli/arbiter"
)

// fakeBoostService answers one boost.lease per connection with reply ("" answers nothing) and reports when each connection ends.
func fakeBoostService(t *testing.T, reply string) (socket string, asked chan map[string]any, closed chan struct{}) {
	t.Helper()
	dir, err := os.MkdirTemp("/tmp", "bl") //nolint:usetesting // t.TempDir may be longer than sun_path allows
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	socket = filepath.Join(dir, "nsd.sock")
	var lc net.ListenConfig
	listener, err := lc.Listen(t.Context(), "unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	asked, closed = make(chan map[string]any, 4), make(chan struct{}, 4)
	go func() {
		for {
			conn, err := listener.Accept()
			if err != nil {
				return
			}
			go func() {
				defer func() { _ = conn.Close() }()
				head := make([]byte, 4)
				if _, err := io.ReadFull(conn, head); err != nil {
					return
				}
				body := make([]byte, binary.BigEndian.Uint32(head))
				if _, err := io.ReadFull(conn, body); err != nil {
					return
				}
				var request map[string]any
				_ = json.Unmarshal(body, &request)
				asked <- request
				if reply != "" {
					frame := binary.BigEndian.AppendUint32(nil, uint32(len(reply))) //nolint:gosec // a test reply
					_, _ = conn.Write(append(frame, reply...))
				}
				_, _ = io.Copy(io.Discard, conn) // the connection is the lease: it lasts until the core closes it
				closed <- struct{}{}
			}()
		}
	}()
	return socket, asked, closed
}

func TestBoostLeaseHoldsTheConnectionUntilRelease(t *testing.T) {
	socket, asked, closed := fakeBoostService(t, `{"ok":true,"granted":true}`)
	release, why, err := BoostLease(socket)(t.Context(), "d1")
	if err != nil || release == nil || why != "" {
		t.Fatalf("granted: release %v, why %q, err %v", release != nil, why, err)
	}
	if req := <-asked; req["op"] != "boost.lease" || req["device"] != "d1" {
		t.Fatalf("request %v", req)
	}
	select {
	case <-closed:
		t.Fatal("the lease ended before release")
	case <-time.After(100 * time.Millisecond):
	}
	release()
	select {
	case <-closed:
	case <-time.After(5 * time.Second):
		t.Fatal("release did not end the lease")
	}
}

func TestBoostLeaseWithoutAGrantIsNoBoost(t *testing.T) {
	for name, reply := range map[string]string{
		"refused by count": `{"ok":true,"granted":false,"why":"every launch boost of this box is taken"}`,
		"granted as text":  `{"ok":true,"granted":"true","why":"every launch boost of this box is taken"}`,
		"granted absent":   `{"ok":true,"why":"every launch boost of this box is taken"}`,
	} {
		t.Run(name, func(t *testing.T) {
			socket, _, closed := fakeBoostService(t, reply)
			release, why, err := BoostLease(socket)(t.Context(), "d1")
			if err != nil || release != nil || why != "every launch boost of this box is taken" {
				t.Fatalf("release %v, why %q, err %v", release != nil, why, err)
			}
			select {
			case <-closed:
			case <-time.After(5 * time.Second):
				t.Fatal("no grant left the connection open")
			}
		})
	}
}

func TestBoostLeaseRefusalIsAnError(t *testing.T) {
	socket, _, _ := fakeBoostService(t, `{"ok":false,"err":"alice is not a member of this box","code":"not-member"}`)
	release, _, err := BoostLease(socket)(t.Context(), "d1")
	var refusal *arbiter.Refusal
	if release != nil || !errors.As(err, &refusal) || refusal.Code != "not-member" {
		t.Fatalf("release %v, err %v", release != nil, err)
	}
}

func TestBoostLeaseWithoutTheServiceIsAnError(t *testing.T) {
	release, _, err := BoostLease(filepath.Join(t.TempDir(), "absent.sock"))(t.Context(), "d1")
	if release != nil || !errors.Is(err, arbiter.ErrUnreachable) {
		t.Fatalf("release %v, err %v", release != nil, err)
	}
}

// A service that does not answer costs the launch at most boostAskTimeout, then no boost.
func TestBoostLeaseGivesUpOnASilentService(t *testing.T) {
	socket, _, _ := fakeBoostService(t, "")
	start := time.Now()
	release, _, err := BoostLease(socket)(t.Context(), "d1")
	if release != nil || err == nil {
		t.Fatalf("release %v, err %v", release != nil, err)
	}
	if took := time.Since(start); took < boostAskTimeout-100*time.Millisecond || took > boostAskTimeout+2*time.Second {
		t.Fatalf("gave up after %v, want about %v", took, boostAskTimeout)
	}
}

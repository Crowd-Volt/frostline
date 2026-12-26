package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/ctrl"
	"frostline/ports"
)

// A deadline that cuts a read off must be a timed-out read: the observation verbs turn that into their own answer (an unmet
// expectation, a wait that ran out) and anything else into a device failure. The error comes from a real socket whose peer
// never answers: it is the closed connection or the socket's own timeout, never the context's error.
func TestAReadCutOffByItsDeadlineIsClassifiedAsTimedOut(t *testing.T) {
	t.Parallel()
	listener, err := net.Listen("unix", filepath.Join(t.TempDir(), "s")) //nolint:noctx // a test socket
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	go func() {
		for {
			conn, acceptErr := listener.Accept()
			if acceptErr != nil {
				return
			}
			go func() { _, _ = io.Copy(io.Discard, conn); _ = conn.Close() }()
		}
	}()
	client := ctrl.Client{Dial: func(ctx context.Context) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(ctx, "unix", listener.Addr().String())
	}}
	for range 20 {
		ctx, cancel := context.WithTimeout(t.Context(), 5*time.Millisecond)
		_, callErr := client.Call(ctx, "tree", json.RawMessage(`{}`))
		cancel()
		var read *ports.ReadError
		if callErr == nil || !errors.As(ClassifyRead(callErr), &read) || read.Kind != ports.ReadTimedOut {
			t.Fatalf("%v is %+v", callErr, read)
		}
	}
	// A peer that goes away is not a timeout.
	var read *ports.ReadError
	for left, kind := range map[bool]ports.ReadKind{false: ports.ReadRelaunching, true: ports.ReadRelaunchLeft} { // one ends by itself, one never does
		if !errors.As(ClassifyRead(fmt.Errorf("open: %w", &RelaunchError{Abandoned: left})), &read) || read.Kind != kind {
			t.Errorf("a relaunch, abandoned %v: %v", left, read.Kind)
		}
	}
	if !errors.As(ClassifyRead(io.ErrUnexpectedEOF), &read) || read.Kind != ports.ReadFailed {
		t.Fatalf("a dropped connection is %+v", read)
	}
}

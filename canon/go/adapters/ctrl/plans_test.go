package ctrl

// REVIEW-1764 S1: a supervisor started before the update does not advertise "plan"; it would close the connection on the
// method with nothing said, which reads as an unknown outcome.

import (
	"context"
	"encoding/binary"
	"io"
	"net"
	"testing"
)

func TestOnlyAServerThatAdvertisesPlanTakesPlans(t *testing.T) {
	const identity = `"v":2,"session":"s","epoch":"00000000000000000000000000000000","generation":4`
	for result, want := range map[string]bool{"{" + identity + "}": false, "{" + identity + `,"plan":1}`: true} {
		near, far := net.Pipe()
		done := make(chan error, 1)
		go func() {
			var size [4]byte
			if _, err := io.ReadFull(far, size[:]); err != nil {
				done <- err
				return
			}
			if _, err := io.ReadFull(far, make([]byte, binary.BigEndian.Uint32(size[:]))); err != nil {
				done <- err
				return
			}
			body := []byte(`{"jsonrpc":"2.0","id":1,"result":` + result + `}`)
			binary.BigEndian.PutUint32(size[:], uint32(len(body))) //nolint:gosec // fixed-size reply fixture
			_, err := far.Write(append(size[:], body...))
			done <- err
		}()
		client := NewPersistent(func(context.Context) (net.Conn, error) { return near, nil })
		got, err := client.ConnectedIdentity(t.Context())
		if err != nil || <-done != nil {
			t.Fatalf("%s: %v", result, err)
		}
		if takes := client.Bind(got).TakesPlans(); takes != want {
			t.Errorf("%s: takes plans %v, want %v", result, takes, want)
		}
		// The identity says nothing about plans, so the device broker's rebuilt identity still matches it.
		if got != (Identity{Session: "s", Epoch: "00000000000000000000000000000000", Generation: 4, Version: 2}) {
			t.Errorf("%s: identity %+v", result, got)
		}
		client.Retire()
		_ = far.Close()
	}
}

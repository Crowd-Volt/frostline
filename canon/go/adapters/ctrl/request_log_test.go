package ctrl

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"net"
	"strconv"
	"testing"

	"frostline/domain/model"
	"frostline/ports"
)

// logDevice is a device whose control server answers every request with result ("" closes the connection without an answer).
func logDevice(scope ports.Scope, result string) *TapDevice {
	return &TapDevice{Owner: "alice", Scope: scope, Client: Client{Dial: func(context.Context) (net.Conn, error) {
		client, server := net.Pipe()
		go func() {
			defer func() { _ = server.Close() }()
			var size uint32
			if binary.Read(server, binary.BigEndian, &size) != nil || size > maxRequest {
				return
			}
			raw := make([]byte, size)
			var req request
			if _, err := io.ReadFull(server, raw); err != nil || json.Unmarshal(raw, &req) != nil || result == "" {
				return
			}
			body := []byte(`{"jsonrpc":"2.0","id":` + strconv.FormatUint(uint64(req.ID), 10) + `,"result":` + result + `}`)
			_ = binary.Write(server, binary.BigEndian, uint32(len(body))) //nolint:gosec // a short reply
			_, _ = server.Write(body)
		}()
		return client, nil
	}}}
}

// Recovery sends an input again only behind a fence: the device's request log is believed when it answers for the receiver the input
// was sent to, and a fence that could not be confirmed is never one.
func TestTheRequestLogIsBelievedOnlyFromTheReceiverAsked(t *testing.T) {
	t.Parallel()
	scope := ports.Scope{Session: model.SessionKey{DeviceID: "d1", Generation: 1}, AppEpoch: 2}
	receiver := model.ReceiverIdentity{Epoch: "0123456789abcdef0123456789abcdef", Generation: 3}
	answer := func(state, epoch string, generation int) string {
		return `{"state":"` + state + `","epoch":"` + epoch + `","generation":` + strconv.Itoa(generation) + `}`
	}
	mine, other := string(receiver.Epoch), "ffffffffffffffffffffffffffffffff"
	for name, c := range map[string]struct {
		fails   error // what both calls fail with
		seenErr error
		result  string
		seen    ports.RequestStatus
		fenced  bool
	}{
		"fenced":              {result: answer("tombstoned", mine, 3), fenced: true, seen: ports.RequestTombstoned},
		"already seen":        {result: answer("seen", mine, 3), seen: ports.RequestSeen},
		"not seen":            {result: answer("not_seen", mine, 3), seen: ports.RequestNotSeen},
		"a word it never has": {result: answer("maybe", mine, 3), seenErr: ErrProtocol},
		"another process":     {result: answer("tombstoned", other, 3), fails: ErrStale},
		"another generation":  {result: answer("tombstoned", mine, 4), fails: ports.ErrStaleGeneration},
		"no answer":           {fails: io.EOF},
	} {
		d := logDevice(scope, c.result)
		fenced, err := d.Tombstone(t.Context(), scope, receiver, "r1")
		if fenced != c.fenced || !errors.Is(err, c.fails) || (c.fails == nil) != (err == nil) {
			t.Errorf("%s: tombstone %v %v, want %v %v", name, fenced, err, c.fenced, c.fails)
		}
		want := errors.Join(c.fails, c.seenErr)
		seen, err := d.Seen(t.Context(), scope, receiver, "r1")
		if (want == nil) != (err == nil) || want != nil && !errors.Is(err, c.fails) && !errors.Is(err, c.seenErr) || err == nil && seen != c.seen {
			t.Errorf("%s: seen %v %v, want %v %v", name, seen, err, c.seen, want)
		}
	}
	d := logDevice(ports.Scope{Session: model.SessionKey{DeviceID: "d1", Generation: 2}, AppEpoch: 2}, answer("tombstoned", mine, 3))
	if fenced, err := d.Tombstone(t.Context(), scope, receiver, "r1"); fenced || !errors.Is(err, ports.ErrStaleGeneration) {
		t.Errorf("a fence of another session's device: %v %v", fenced, err)
	}
}

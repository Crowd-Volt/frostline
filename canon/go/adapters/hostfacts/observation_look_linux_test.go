package hostfacts

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"io"
	"net"
	"testing"

	"frostline/adapters/ctrl"
)

// The number of a reader that searches reaches the phone, and a plain read has none.
func TestASearchSaysItsNumber(t *testing.T) {
	t.Parallel()
	asked := make(chan uint32, 1)
	dial := func(context.Context) (net.Conn, error) {
		local, remote := net.Pipe()
		go func() { // a control server that knows such looks; it answers the ping and hangs up on the look
			defer func() { _ = remote.Close() }()
			for {
				var size [4]byte
				if _, err := io.ReadFull(remote, size[:]); err != nil {
					return
				}
				body := make([]byte, binary.BigEndian.Uint32(size[:]))
				var request struct { //nolint:govet // read order
					ID     json.RawMessage `json:"id"`
					Method string          `json:"method"`
					Params struct {
						Reader uint32 `json:"reader"`
					} `json:"params"`
				}
				if _, err := io.ReadFull(remote, body); err != nil || json.Unmarshal(body, &request) != nil {
					return
				}
				if request.Method != "ping" {
					asked <- request.Params.Reader
					return
				}
				reply := []byte(`{"jsonrpc":"2.0","id":` + string(request.ID) + `,"result":{"v":2,"session":"test","epoch":"00000000000000000000000000000000","generation":4,"plan":1,"facts":1,"looks":1}}`)
				binary.BigEndian.PutUint32(size[:], uint32(len(reply))) //nolint:gosec // a fixed reply
				if _, err := remote.Write(append(size[:], reply...)); err != nil {
					return
				}
			}
		}()
		return local, nil
	}
	identity, client, err := ctrl.Client{Dial: dial}.Identify(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	o := observer{session: &ObservationSession{control: client, identity: identity, displayPoints: true}}
	if _, err = o.Search(t.Context(), 7); err == nil || <-asked != 7 {
		t.Errorf("a search did not say its number: %v", err)
	}
	if _, err = o.Read(t.Context(), false); err == nil || <-asked != 0 {
		t.Errorf("a plain read said one: %v", err)
	}
}

// The processes that draw above the app are asked for the same look as the app.
func TestAHostedProcessIsAskedForTheSameLook(t *testing.T) {
	t.Parallel()
	for want, look := range map[string]ctrl.Look{"": {}, "all": {All: true}, " hit": {Hit: true}, "all hit": {All: true, Hit: true}, " on=7": {Reader: 7}} {
		if got := hostedLook(look); got != want {
			t.Errorf("%+v: %q, want %q", look, got, want)
		}
	}
}

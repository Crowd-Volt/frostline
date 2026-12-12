package slots

import (
	"context"
	"encoding/json"
	"time"

	"frostline/cli/arbiter"
)

// boostAskTimeout bounds the question for a launch-boost token: the boost is opportunistic, a slow service means no boost.
const boostAskTimeout = 2 * time.Second

// BoostLease asks the namespace service at socket ("" is the default socket) for one of the box's launch-boost tokens
// (`boost.lease`, canon/docs/ARBITER.md). The connection is the lease: release closes it, and the service ends it by itself at its
// cap. A box with no token free answers release nil and why.
func BoostLease(socket string) func(ctx context.Context, device string) (release func(), why string, err error) {
	return func(ctx context.Context, device string) (func(), string, error) {
		ask, cancel := context.WithTimeout(ctx, boostAskTimeout)
		defer cancel()
		conn, err := arbiter.Dial(ask, socket)
		if err != nil {
			return nil, "", err //nolint:wrapcheck // the client's own sentence
		}
		reply, err := conn.Call(ask, "boost.lease", arbiter.Fields{"device": arbiter.String(device)})
		if err != nil {
			_ = conn.Close()
			return nil, "", err //nolint:wrapcheck // as above
		}
		reply.Close()
		var granted bool
		if raw, ok := reply.Fields["granted"]; !ok || json.Unmarshal(raw, &granted) != nil || !granted {
			_ = conn.Close()
			why, _ := reply.String("why")
			return nil, why, nil
		}
		return func() { _ = conn.Close() }, "", nil
	}
}

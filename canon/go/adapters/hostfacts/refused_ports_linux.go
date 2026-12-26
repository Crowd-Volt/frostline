package hostfacts

import (
	"context"
	"encoding/json"
	"time"

	"frostline/cli/arbiter"
	"frostline/ports"
)

// refusedPortsTimeout bounds what a read of a log waits for the namespace service: the log is the answer, this is an addition to it.
const refusedPortsTimeout = time.Second

// RefusedPorts asks the namespace service at socket ("" for its own place) which ports of this machine the device of a launch unit was refused
// (frostline_nsd.op_localhost_asked). A service that does not answer, or is older, has nothing to tell.
func RefusedPorts(socket string) func(ctx context.Context, unit string) []ports.RefusedPort {
	client := &arbiter.Client{Socket: socket}
	return func(ctx context.Context, unit string) []ports.RefusedPort {
		ctx, cancel := context.WithTimeout(ctx, refusedPortsTimeout)
		defer cancel()
		reply, err := client.Call(ctx, "localhost.asked", arbiter.Fields{"unit": arbiter.String(unit)})
		if err != nil {
			return nil
		}
		defer reply.Close()
		var rows [][3]json.RawMessage
		if json.Unmarshal(reply.Fields["ports"], &rows) != nil {
			return nil
		}
		out := make([]ports.RefusedPort, 0, len(rows))
		for _, row := range rows {
			var p ports.RefusedPort
			if json.Unmarshal(row[0], &p.Protocol) == nil && json.Unmarshal(row[1], &p.Port) == nil && json.Unmarshal(row[2], &p.Asked) == nil {
				out = append(out, p)
			}
		}
		return out
	}
}

//go:build linux

package serve

import (
	"context"
	"fmt"
	"os"
	"strconv"
)

// ReapLeftovers ends the session processes an earlier broker of this unit left running (reapLeftovers). The broker runs
// it once, before it accepts a session. Without a readable cgroup it ends nothing: no process can then be told to be the
// unit's.
func (b *MCPBroker) ReapLeftovers(ctx context.Context) {
	own, err := os.ReadFile("/proc/self/cgroup")
	if err != nil {
		b.warn(ctx, "mcp broker: cannot read its cgroup, so leftover sessions are not ended", err)
		return
	}
	if left := reapLeftovers(inCgroup(string(own)), orDefault(b.Grace, pipeGrace)); left > 0 {
		b.warn(ctx, "mcp broker: leftover processes outlived SIGKILL", fmt.Errorf("%d", left))
	}
}

// inCgroup reports whether a process's cgroup is want, both as /proc/PID/cgroup spells it.
func inCgroup(want string) func(pid int) bool {
	return func(pid int) bool {
		got, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/cgroup") // #nosec G304 -- procfs
		return err == nil && string(got) == want
	}
}

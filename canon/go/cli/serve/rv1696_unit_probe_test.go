package serve

// REVIEW-1690b-1696 probe B2 (goes in canon/go/cli/serve/). The member serve is the process the tailnet reaches. Without
// NoNewPrivileges, a setuid-root binary it executes still runs with euid 0. Measured on dev-box with the exact #1696
// hardening set: `passwd -S` read /etc/shadow. An empty bounding set removes capabilities, but it does not change euid. An
// euid-0 process reads root-only files and is admitted by the core as uid 0, so it gets RoleRoot (policy.go Admit, first row).
// The unit must keep setuid execution off by one of two means:
//   - NoNewPrivileges=yes, together with an explicit core admission row for the serve cgroup (see the review's NNP ruling);
//   - NoExecPaths=/ with ExecPaths= naming only the kit's client directory. The Go serve execs nothing (a token's MCP
//     session runs in the MCP broker), so this costs nothing, and nothing outside that directory can be executed at all.

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestRV1696ServeUnitCannotRunSetuid(t *testing.T) {
	data, err := os.ReadFile(filepath.Join("..", "..", "..", "stack", "kit", "systemd", "frostline-serve@.service")) // #nosec G304 -- the repo's own unit
	if err != nil {
		t.Skipf("the kit's unit is not beside this tree: %v", err)
	}
	set := map[string][]string{}
	for _, l := range strings.Split(string(data), "\n") {
		l = strings.TrimSpace(l)
		if k, v, ok := strings.Cut(l, "="); ok && !strings.HasPrefix(l, "#") {
			set[k] = append(set[k], v)
		}
	}
	nnp := len(set["NoNewPrivileges"]) > 0 && set["NoNewPrivileges"][len(set["NoNewPrivileges"])-1] == "yes"
	noexec := false
	for _, v := range set["NoExecPaths"] {
		if strings.TrimSpace(v) == "/" {
			noexec = true
		}
	}
	for _, v := range set["ExecPaths"] {
		for _, p := range strings.Fields(v) {
			if !strings.HasPrefix(p, "@PREFIX@/libexec/frostline-client") {
				t.Errorf("ExecPaths names %q: only the kit's client directory may be executable", p)
			}
		}
	}
	if !nnp && !noexec {
		t.Fatal("frostline-serve@.service has neither NoNewPrivileges=yes nor NoExecPaths=/: a setuid binary run by a compromised serve gets euid 0")
	}
}

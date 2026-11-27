package serve

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The unit runs serve as the member (User=%i), sets no implementation switch (the root-owned /etc/frostline/serve-impl decides),
// names neither the service user nor root, and carries the sandbox the Go serve can live in: it never execs, so it takes no
// privilege (REVIEW-1684 finding 5).
func TestServeUnitRunsAsTheMember(t *testing.T) {
	data, err := os.ReadFile(filepath.Join("..", "..", "..", "stack", "kit", "systemd", "frostline-serve@.service")) // #nosec G304 -- the repo's own unit
	if err != nil {
		t.Skipf("the kit's unit is not beside this tree: %v", err)
	}
	unit := string(data)
	var lines []string
	for _, l := range strings.Split(unit, "\n") {
		if l = strings.TrimSpace(l); l != "" && !strings.HasPrefix(l, "#") {
			lines = append(lines, l)
		}
	}
	has := func(want string) bool {
		for _, l := range lines {
			if l == want {
				return true
			}
		}
		return false
	}
	for _, want := range []string{"User=%i", "ExecStart=@PREFIX@/libexec/frostline-client/frostline-linux-arm64 serve",
		"Restart=on-failure", "Wants=frostline-core.service", "ConditionPathExists=!/etc/frostline/core-switch.lock",
		"NoExecPaths=/", "ExecPaths=@PREFIX@/libexec/frostline-client/", "ProtectProc=invisible", "CapabilityBoundingSet=", "AmbientCapabilities=", "ProtectSystem=strict", "ProtectHome=tmpfs", "PrivateTmp=yes",
		"PrivateDevices=yes", "ProtectKernelTunables=yes", "ProtectKernelModules=yes", "ProtectKernelLogs=yes", "ProtectControlGroups=yes",
		"ProtectClock=yes", "ProtectHostname=yes", "RestrictNamespaces=yes", "RestrictRealtime=yes", "RestrictSUIDSGID=yes", "LockPersonality=yes",
		"MemoryDenyWriteExecute=yes", "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK", "SystemCallArchitectures=native",
		"SystemCallFilter=@system-service", "UMask=0077"} {
		if !has(want) {
			t.Errorf("the unit lacks %q", want)
		}
	}
	for _, l := range lines {
		if strings.Contains(l, "@SVC_USER@") || strings.HasPrefix(l, "User=") && l != "User=%i" || strings.HasPrefix(l, "Environment=FROSTLINE_SERVE_IMPL") || strings.HasPrefix(l, "PartOf=") ||
			strings.HasPrefix(l, "NoNewPrivileges=") {
			t.Errorf("the unit has %q", l)
		}
	}
}

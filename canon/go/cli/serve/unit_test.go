package serve

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// The unit runs serve as the member (User=%i), sets no environment switch (there is one serve),
// names neither the service user nor root, and carries the sandbox the Go serve can live in: it execs nothing (a token's MCP session runs in the MCP broker) and
// nothing else is executable, so it takes no privilege (REVIEW-1684 finding 5).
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
			strings.HasPrefix(l, "NoNewPrivileges=") { // the broker refuses NNP peers (peerOK): see the note there before serve gets NNP
			t.Errorf("the unit has %q", l)
		}
	}
}

// Serve execs nothing: a token's MCP session runs in the member's MCP broker (frostline-mcp@NAME). No text invites a drop-in that would let it (REVIEW-1704 B1); the forward broker is its own unit, run as
// the member, started by its socket, and the socket is the member's alone.
func TestForwardBrokerUnitsAndNoExecDropIn(t *testing.T) {
	read := func(name string) string {
		data, err := os.ReadFile(filepath.Join("..", "..", "..", "stack", "kit", "systemd", name)) // #nosec G304 -- the repo's own unit
		if err != nil {
			t.Skipf("the kit's unit is not beside this tree: %v", err)
		}
		return string(data)
	}
	serve, service, socket := read("frostline-serve@.service"), read("frostline-forward@.service"), read("frostline-forward@.socket")
	for _, banned := range []string{"allows it with a drop-in", "serve never execs", "execs only the kit front", "ExecPaths=/usr"} {
		if strings.Contains(serve, banned) {
			t.Errorf("the serve unit says %q", banned)
		}
	}
	if !strings.Contains(serve, "execs nothing") || !strings.Contains(serve, "MCP broker") {
		t.Error("the serve unit says what serve execs (nothing) and where an MCP session runs (the MCP broker)")
	}
	if !strings.Contains(serve, "NoExecPaths=/\n") || strings.Contains(serve, "CapabilityBoundingSet=CAP") {
		t.Error("the serve unit must keep NoExecPaths=/ and its empty capability bounding set")
	}
	for _, want := range []string{"User=%i", "_forward-broker", "Requires=frostline-forward@%i.socket"} {
		if !strings.Contains(service, want) {
			t.Errorf("the broker unit lacks %s", want)
		}
	}
	for _, want := range []string{"ListenStream=/run/frostline/forward/%i.sock", "SocketUser=%i", "SocketMode=0600"} {
		if !strings.Contains(socket, want) {
			t.Errorf("the broker socket lacks %s", want)
		}
	}
	if strings.Contains(service, "NoNewPrivileges=yes") {
		t.Error("the broker runs sudo: it cannot set NoNewPrivileges")
	}
}

// The broker unit's settings are the ones measured against the real lease on lab 5: the capability bound, the seccomp filter and
// the loopback-only address list, and none of the settings that give the unit a mount namespace, which break it (the helper starts
// the svc agent in the unit's namespace and the core refuses a service-uid peer that is not in its own). They do NOT contain uid 0
// (REVIEW-1708: PID 1 and root-owned files stay reachable from inside); the boundary is the peer check, the broker's own re-check
// of the words, and root never reading the stream (stack/tools/tests/test_forward_root_never_reads_the_stream.py). The test
// below pins that the unit says so.
func TestForwardBrokerUnitIsTheMeasuredSandbox(t *testing.T) {
	data, err := os.ReadFile(filepath.Join("..", "..", "..", "stack", "kit", "systemd", "frostline-forward@.service")) // #nosec G304 -- the repo's own unit
	if err != nil {
		t.Skipf("the kit's unit is not beside this tree: %v", err)
	}
	lines := strings.Split(string(data), "\n")
	has := func(line string) bool { return slices.Contains(lines, line) }
	for _, want := range []string{
		"CapabilityBoundingSet=CAP_SETUID CAP_SETGID CAP_AUDIT_WRITE CAP_NET_ADMIN CAP_KILL CAP_SYS_RESOURCE CAP_DAC_READ_SEARCH",
		"AmbientCapabilities=", "RestrictSUIDSGID=yes", "MemoryDenyWriteExecute=yes",
		"RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK", "SystemCallFilter=@system-service", "UMask=0022",
		"IPAddressAllow=localhost", "IPAddressDeny=any",
	} {
		if !has(want) {
			t.Errorf("the broker unit lacks %q", want)
		}
	}
	if !strings.Contains(string(data), "THIS UNIT DOES NOT CONTAIN ROOT") || !strings.Contains(string(data), "NEVER reads the remote stream") {
		t.Error("the unit must state the real boundary (it does not contain uid 0; root never reads the stream)")
	}
	if strings.Contains(string(data), "root in here cannot") {
		t.Error("the unit claims it contains root")
	}
	for _, l := range lines {
		if strings.HasPrefix(l, "#") {
			continue
		}
		for _, banned := range []string{"ProtectSystem=", "ProtectHome=", "ProtectProc=", "ProcSubset=", "ProtectKernelTunables=", "ProtectKernelModules=",
			"ProtectKernelLogs=", "ProtectControlGroups=", "PrivateTmp=", "PrivateDevices=", "ReadWritePaths=", "ReadOnlyPaths=", "InaccessiblePaths=",
			"TemporaryFileSystem=", "BindPaths=", "NoExecPaths=", "NoNewPrivileges=", "UMask=0077", "CAP_DAC_OVERRIDE", "CAP_SYS_ADMIN", "CAP_SYS_PTRACE"} {
			if strings.Contains(l, banned) {
				t.Errorf("the broker unit has %q, which was measured to break the lease (a mount namespace) or is not needed", l)
			}
		}
	}
}

// The MCP broker is its own unit, run as the member and started by the member's own socket. Its settings are the ones measured on
// lab 5 against a real Code Mode session: the capability set sudo needs, the syscall filter with the sandbox group the contained worker
// needs (Landlock and seccomp), AF_UNIX only and no IP, and NONE of the settings that give the unit a mount namespace, which break
// Code Mode (a device call runs `sudo -u frostline ... run-session`, and the core refuses a service-uid peer that is not in its own
// mount namespace). The unit says that it does not contain the member. NoNewPrivileges stays off: sudo needs setuid.
func TestMCPBrokerUnitIsTheMeasuredSandbox(t *testing.T) {
	read := func(name string) string {
		data, err := os.ReadFile(filepath.Join("..", "..", "..", "stack", "kit", "systemd", name)) // #nosec G304 -- the repo's own unit
		if err != nil {
			t.Skipf("the kit's unit is not beside this tree: %v", err)
		}
		return string(data)
	}
	service, socket := read("frostline-mcp@.service"), read("frostline-mcp@.socket")
	var lines []string
	for _, l := range strings.Split(service, "\n") {
		if l = strings.TrimSpace(l); l != "" && !strings.HasPrefix(l, "#") {
			lines = append(lines, l)
		}
	}
	for _, want := range []string{"User=%i", "ExecStart=@PREFIX@/libexec/frostline-client/frostline-linux-arm64 _mcp-broker", "Requires=frostline-mcp@%i.socket",
		"CapabilityBoundingSet=CAP_SETUID CAP_SETGID", "AmbientCapabilities=", "RestrictSUIDSGID=yes", "RestrictAddressFamilies=AF_UNIX", "IPAddressDeny=any",
		"RestrictNamespaces=yes", "SystemCallFilter=@system-service @sandbox", "KillMode=control-group", "UMask=0077", "LockPersonality=yes"} {
		if !slices.Contains(lines, want) {
			t.Errorf("the MCP broker unit lacks %q", want)
		}
	}
	for _, l := range lines {
		for _, banned := range []string{"ProtectSystem=", "ProtectHome=", "ProtectProc=", "ProcSubset=", "ProtectKernelTunables=", "ProtectKernelModules=",
			"ProtectKernelLogs=", "ProtectControlGroups=", "PrivateTmp=", "PrivateDevices=", "ReadWritePaths=", "ReadOnlyPaths=", "InaccessiblePaths=",
			"TemporaryFileSystem=", "BindPaths=", "BindReadOnlyPaths=", "ExecPaths=", "NoExecPaths=", "NoNewPrivileges=", "MemoryDenyWriteExecute=",
			"SecureBits=", "@SVC_USER@"} {
			if strings.Contains(l, banned) {
				t.Errorf("the MCP broker unit has %q: it gives the unit a mount namespace, or stops sudo or the contained worker, which was measured to break Code Mode", l)
			}
		}
		if strings.HasPrefix(l, "User=") && l != "User=%i" {
			t.Errorf("the MCP broker unit has %q", l)
		}
	}
	if !strings.Contains(service, "THIS UNIT DOES NOT CONTAIN THE MEMBER") || !strings.Contains(service, "NoNewPrivileges is NOT") {
		t.Error("the unit must state what it does not hold")
	}
	for _, want := range []string{"ListenStream=/run/frostline/mcp/%i.sock", "SocketUser=%i", "SocketMode=0600"} {
		if !strings.Contains(socket, want) {
			t.Errorf("the MCP broker socket lacks %s", want)
		}
	}
	if serve := read("frostline-serve@.service"); !strings.Contains(serve, "NoExecPaths=/\n") {
		t.Error("serve keeps NoExecPaths=/")
	}
}

package serve

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// unitDir is the kit's user units.
var unitDir = filepath.Join("..", "..", "..", "stack", "kit", "systemd") //nolint:gochecknoglobals // a constant path

// readUnit reads one of the kit's units. A tree without the kit beside it (the Go module tested alone) skips; a kit that lacks the
// unit fails: a skip here once hid units that had been renamed.
func readUnit(t *testing.T, name string) string {
	t.Helper()
	if _, err := os.Stat(unitDir); err != nil {
		t.Skipf("the kit's units are not beside this tree: %v", err)
	}
	data, err := os.ReadFile(filepath.Join(unitDir, name)) // #nosec G304 -- the repo's own unit
	if err != nil {
		t.Fatalf("the kit has no unit %s: %v", name, err)
	}
	return string(data)
}

// directives are the unit's lines that are not comments or blank, in order, and the section each is in.
func directives(unit string) (all []string, bySection map[string][]string) {
	bySection = map[string][]string{}
	section := ""
	for _, l := range strings.Split(unit, "\n") {
		l = strings.TrimSpace(l)
		switch {
		case l == "" || strings.HasPrefix(l, "#"):
		case strings.HasPrefix(l, "["):
			section = l
		default:
			all = append(all, l)
			bySection[section] = append(bySection[section], l)
		}
	}
	return all, bySection
}

// What a USER unit cannot hold. A user manager without CAP_SYS_ADMIN (every one of an ordinary account) turns each seccomp-based
// directive into NoNewPrivileges for the unit (measured on systemd 255: the process shows NoNewPrivs 1), and the core and the brokers
// refuse a NoNewPrivs peer: it is how they tell a contained worker from a person. A directive that gives the unit a mount namespace
// needs a user namespace, which Ubuntu's AppArmor restriction denies a user manager. So no unit of the kit carries one of these;
// a unit that must is a change to the core's admission first.
var forbidden = []string{ //nolint:gochecknoglobals // a constant list
	"NoNewPrivileges=", "SystemCallFilter=", "SystemCallArchitectures=", "SystemCallLog=", "RestrictAddressFamilies=", "RestrictRealtime=",
	"RestrictSUIDSGID=", "RestrictNamespaces=", "RestrictFileSystems=", "LockPersonality=", "MemoryDenyWriteExecute=", "ProtectKernelModules=",
	"ProtectKernelLogs=", "ProtectClock=", "ProtectHostname=", "CapabilityBoundingSet=", "AmbientCapabilities=",
	"ProtectSystem=", "ProtectHome=", "ProtectProc=", "ProcSubset=", "PrivateTmp=", "PrivateDevices=", "PrivateUsers=", "PrivateNetwork=",
	"ProtectKernelTunables=", "ProtectControlGroups=", "ReadWritePaths=", "ReadOnlyPaths=", "InaccessiblePaths=", "NoExecPaths=",
	"ExecPaths=", "TemporaryFileSystem=", "BindPaths=", "BindReadOnlyPaths=", "User=", "Group=", "DynamicUser=",
}

func TestKitUnitsHoldNothingAUserManagerTurnsIntoNoNewPrivs(t *testing.T) {
	for _, name := range []string{"frostline-serve.service", "frostline-mcp-broker.service", "frostline-forward-broker.service",
		"frostline-mcp-broker.socket", "frostline-forward-broker.socket"} {
		unit := readUnit(t, name)
		all, _ := directives(unit)
		for _, l := range all {
			for _, banned := range forbidden {
				if strings.HasPrefix(l, banned) {
					t.Errorf("%s has %q: a user unit cannot hold it (see the note in this test)", name, l)
				}
			}
		}
		if strings.Contains(unit, "@SVC_USER@") || strings.Contains(unit, "%i") || strings.Contains(unit, "sudo -n") {
			t.Errorf("%s still names the old per-member system units", name)
		}
	}
}

// Serve runs as the account (a user unit has no User=), execs nothing and sets no environment switch (there is one serve), and says
// plainly what it does not contain.
func TestServeUnitRunsAsTheAccount(t *testing.T) {
	unit := readUnit(t, "frostline-serve.service")
	all, sections := directives(unit)
	want := []string{"Type=simple", "ExecStart=@PREFIX@/libexec/frostline-client/frostline-linux-arm64 serve", "Restart=on-failure", "RestartSec=2",
		"TimeoutStopSec=15", "CPUWeight=400", "UMask=0077", "MemoryMax=2G", "TasksMax=512", "LimitNOFILE=4096"}
	if !slices.Equal(sections["[Service]"], want) {
		t.Errorf("serve's [Service] is %q, want exactly %q", sections["[Service]"], want)
	}
	for _, line := range []string{"Wants=frostline-core.socket", "After=frostline-core.socket", "ConditionPathExists=!/etc/frostline/core-switch.lock"} {
		if !slices.Contains(sections["[Unit]"], line) {
			t.Errorf("serve lacks %q", line)
		}
	}
	if !slices.Equal(sections["[Install]"], []string{"WantedBy=default.target"}) {
		t.Errorf("serve's [Install] is %q", sections["[Install]"])
	}
	for _, l := range all {
		if strings.HasPrefix(l, "PartOf=") || strings.HasPrefix(l, "Environment=FROSTLINE_SERVE_IMPL") || strings.HasPrefix(l, "Requires=frostline-core") {
			t.Errorf("serve has %q: a core stop must not take it down", l)
		}
	}
	for _, say := range []string{"WHAT THIS UNIT DOES NOT CONTAIN", "execs nothing", "MCP broker", "NoNewPrivs", "team.json"} {
		if !strings.Contains(unit, say) {
			t.Errorf("the serve unit does not say %q", say)
		}
	}
}

// The brokers are units of their own, started by their sockets, which sit in the account's own runtime directory, mode 0600. Each
// [Service] section is an allowlist: a line is added only after it was measured to keep the core reachable from the session.
func TestBrokerUnitsAndTheirSockets(t *testing.T) {
	for _, c := range []struct {
		name, socket, front, listen string
		service                     []string
	}{
		{"mcp", "frostline-mcp-broker.socket", "_mcp-broker", "ListenStream=%t/frostline/mcp.sock",
			[]string{"Type=simple", "ExecStart=@PREFIX@/libexec/frostline-client/frostline-linux-arm64 _mcp-broker", "Restart=on-failure", "RestartSec=2",
				"TimeoutStopSec=20", "KillMode=control-group", "UMask=0077", "MemoryMax=2G", "TasksMax=512", "LimitNOFILE=8192"}},
		{"forward", "frostline-forward-broker.socket", "_forward-broker", "ListenStream=%t/frostline/forward.sock",
			[]string{"Type=simple", "ExecStart=@PREFIX@/libexec/frostline-client/frostline-linux-arm64 _forward-broker", "Restart=on-failure", "RestartSec=2",
				"TimeoutStopSec=15", "KillMode=control-group", "UMask=0077", "MemoryMax=1G", "TasksMax=256", "LimitNOFILE=4096"}},
	} {
		service := readUnit(t, "frostline-"+c.name+"-broker.service")
		_, sections := directives(service)
		if !slices.Equal(sections["[Service]"], c.service) {
			t.Errorf("the %s broker's [Service] is %q, want exactly %q", c.name, sections["[Service]"], c.service)
		}
		for _, line := range []string{"Requires=frostline-" + c.name + "-broker.socket", "After=frostline-" + c.name + "-broker.socket frostline-core.socket"} {
			if !slices.Contains(sections["[Unit]"], line) {
				t.Errorf("the %s broker lacks %q", c.name, line)
			}
		}
		if len(sections["[Install]"]) != 0 {
			t.Errorf("the %s broker is started by its socket, not enabled: %q", c.name, sections["[Install]"])
		}
		if !strings.Contains(service, "WHAT THIS UNIT DOES NOT CONTAIN") || !strings.Contains(service, "NoNewPrivileges") {
			t.Errorf("the %s broker unit must state what it does not hold, and why", c.name)
		}
		_, socket := directives(readUnit(t, c.socket))
		want := []string{c.listen, "SocketMode=0600", "DirectoryMode=0700", "RemoveOnStop=yes"}
		if !slices.Equal(socket["[Socket]"], want) {
			t.Errorf("the %s broker socket is %q, want %q", c.name, socket["[Socket]"], want)
		}
		if !slices.Equal(socket["[Install]"], []string{"WantedBy=sockets.target"}) {
			t.Errorf("the %s broker socket's [Install] is %q", c.name, socket["[Install]"])
		}
	}
	if forward := readUnit(t, "frostline-forward-broker.service"); strings.Contains(forward, "ExecStart=sudo") || strings.Contains(forward, "frostline_mount.py") {
		t.Error("the forward broker runs the member's own agent: no sudo and no root helper")
	}
}

// The cgroup the brokers require of their peer is where the member's own user manager puts frostline-serve.service.
func TestMemberCgroupIsTheMembersUserUnit(t *testing.T) {
	if got, want := MemberCgroup(1001), "0::/user.slice/user-1001.slice/user@1001.service/app.slice/frostline-serve.service"; got != want {
		t.Fatalf("MemberCgroup(1001) = %q, want %q", got, want)
	}
}

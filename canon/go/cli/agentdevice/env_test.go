package agentdevice

import (
	"strings"
	"testing"

	"frostline/cli/callerio"
	"frostline/schema"
)

// The environment a front call carries to the core never holds the adapter's URL or secret, whatever the catalog keeps.
func TestKeptEnvironmentNeverCarriesAgentDeviceVariables(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv(EnvToken, testSecret)
	t.Setenv(EnvBaseURL, "http://127.0.0.1:1")
	t.Setenv("AGENT_DEVICE_SESSION", "s")
	for name, value := range callerio.KeptEnv(t.Context(), catalog.EnvKeep) {
		if strings.HasPrefix(name, "AGENT_DEVICE") || strings.Contains(value, testSecret) {
			t.Fatalf("the call environment keeps %s", name)
		}
	}
}

func TestDaemonVersionIsSemver(t *testing.T) {
	for _, release := range []string{"", "4.38.30", "canon/4.38.30 (dirty)", "..", "x+y"} {
		if v := daemonVersion(release); !semverPattern.MatchString(v) {
			t.Fatalf("%q -> %q", release, v)
		}
	}
}

func TestChildEnvironmentReplacesInheritedDaemonVariables(t *testing.T) {
	env := childEnvironment([]string{"PATH=/usr/bin", EnvToken + "=old", "AGENT_DEVICE_DAEMON_TRANSPORT=socket"}, "http://127.0.0.1:9", "new")
	joined := strings.Join(env, "\n")
	if strings.Contains(joined, "old") || strings.Contains(joined, "TRANSPORT") || !strings.Contains(joined, EnvToken+"=new") ||
		!strings.Contains(joined, EnvBaseURL+"=http://127.0.0.1:9") {
		t.Fatalf("env: %v", env)
	}
}

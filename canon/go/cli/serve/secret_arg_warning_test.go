package serve

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/schema"
)

// A --secret-arg value is in the app's command line, which every account on a team box can read (/proc has no hidepid;
// MEASURED metal-16 12-08 on a team box). up warns once on stderr and goes on.
func TestSecretArgWarnsOnATeamBoxOnly(t *testing.T) {
	dir := t.TempDir()
	team := func(name, members string) string {
		path := filepath.Join(dir, name)
		if err := os.WriteFile(path, []byte(`{"v":1,"box_slots":12,"members":{`+members+`}}`), 0o600); err != nil {
			t.Fatal(err)
		}
		return path
	}
	one := team("one.json", `"alice":{"uid":1000,"port":7401,"net":0,"slots":6,"admin":true}`)
	two := team("two.json", `"alice":{"uid":1000,"port":7401,"net":0,"slots":6,"admin":true},"bob":{"uid":1001,"port":7402,"net":1,"slots":6,"admin":false}`)
	secretArg := schema.RawArgs{"app_arg": json.RawMessage(`["--plain",{"secret":"KEY"}]`)}
	secretEnv := schema.RawArgs{"secret_env": json.RawMessage(`["TOKEN=KEY"]`)}
	plain := schema.RawArgs{"app_arg": json.RawMessage(`["--plain"]`)}
	owner := uint32(os.Getuid()) //nolint:gosec // the test's own uid
	for _, c := range []struct {
		name string
		args schema.RawArgs
		path string
		warn bool
	}{
		{"secret arg, two members", secretArg, two, true},
		{"secret arg, one member", secretArg, one, false},
		{"secret arg, personal box", secretArg, filepath.Join(dir, "missing.json"), false},
		{"secret env, two members", secretEnv, two, false},
		{"plain arg, two members", plain, two, false},
	} {
		line := SecretArgWarning(c.args, c.path, owner)
		if (line != "") != c.warn {
			t.Fatalf("%s: warning %q", c.name, line)
		}
		if c.warn && (!strings.Contains(line, "--secret-arg") || !strings.Contains(line, "--secret-env") || strings.Contains(line, "\n")) {
			t.Fatalf("%s: the warning must be one line naming --secret-arg and --secret-env: %q", c.name, line)
		}
	}
}

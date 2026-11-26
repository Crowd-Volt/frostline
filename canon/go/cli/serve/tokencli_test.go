package serve

import (
	"bytes"
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"
)

func tokenRun(t *testing.T, dirs Dirs, args ...string) (int, string, string) {
	t.Helper()
	var out, errs bytes.Buffer
	code := TokenCommand(context.Background(), args, dirs, time.Now, &out, &errs)
	return code, out.String(), errs.String()
}

// The box form of the token verbs: create shows the secret once and nothing else on stdout, ls lists without secrets, revoke
// removes, and every refusal the Python form made is still a refusal with a clear next step.
func TestTokenCommand(t *testing.T) {
	dirs := DefaultDirs(t.TempDir())

	code, out, errs := tokenRun(t, dirs, "create", "--name", "ci", "--scope", "drive,install", "--device", "d1", "--device", "d2", "--ttl", "8h")
	secret := strings.TrimSpace(out)
	if code != 0 || !tokenText.MatchString(secret) || strings.Count(out, "\n") != 1 || strings.Contains(errs, secret) {
		t.Fatalf("create: %d %q %q", code, out, errs)
	}
	if _, err := NewTokens(dirs.Config, time.Now).Authenticate(context.Background(), secret); err != nil {
		t.Fatalf("the created token does not authenticate: %v", err)
	}

	code, out, _ = tokenRun(t, dirs, "ls")
	var list []TokenInfo
	if code != 0 || json.Unmarshal([]byte(out), &list) != nil || len(list) != 1 || list[0].Name != "ci" || len(list[0].Devices) != 2 ||
		strings.Contains(out, secret) || list[0].Expires-list[0].Created != int64(8*time.Hour/time.Second) {
		t.Fatalf("ls: %d %q", code, out)
	}

	for name, args := range map[string][]string{
		"no subcommand":            {},
		"unknown subcommand":       {"rm"},
		"no name":                  {"create", "--scope", "drive"},
		"no scope":                 {"create", "--name", "x"},
		"build scope":              {"create", "--name", "x", "--scope", "build"},
		"unknown scope":            {"create", "--name", "x", "--scope", "root"},
		"a bad name":               {"create", "--name", "../x", "--scope", "drive"},
		"a name in use":            {"create", "--name", "ci", "--scope", "drive"},
		"a bad device":             {"create", "--name", "x", "--scope", "drive", "--device", "a/b"},
		"admin pinned":             {"create", "--name", "x", "--scope", "admin", "--device", "d1"},
		"agent device":             {"create", "--name", "x", "--scope", "drive", "--agent-device"},
		"ttl too long":             {"create", "--name", "x", "--scope", "drive", "--ttl", "9999d"},
		"ttl overflow wraps short": {"create", "--name", "x", "--scope", "drive", "--ttl", "213504d"},
		"ttl garbage":              {"create", "--name", "x", "--scope", "drive", "--ttl", "soon"},
		"extra argument":           {"create", "--name", "x", "--scope", "drive", "stray"},
		"revoke no name":           {"revoke"},
		"revoke an unknown name":   {"revoke", "ghost"},
		"ls with an argument":      {"ls", "x"},
	} {
		if c, o, _ := tokenRun(t, dirs, args...); c != 2 || o != "" {
			t.Errorf("%s: exit %d, stdout %q", name, c, o)
		}
	}
	if list, _ := NewTokens(dirs.Config, time.Now).List(context.Background()); len(list) != 1 {
		t.Fatalf("a refused create left %d tokens", len(list))
	}

	code, out, _ = tokenRun(t, dirs, "revoke", "ci")
	if code != 0 || !strings.Contains(out, `"revoked": "ci"`) {
		t.Fatalf("revoke: %d %q", code, out)
	}
	if _, err := NewTokens(dirs.Config, time.Now).Authenticate(context.Background(), secret); err == nil {
		t.Fatal("a revoked token authenticates")
	}
	if code, out, _ = tokenRun(t, dirs, "ls"); code != 0 || strings.TrimSpace(out) != "[]" {
		t.Fatalf("ls after revoke: %d %q", code, out)
	}
}

func TestParseTTL(t *testing.T) {
	for in, want := range map[string]time.Duration{"": 0, "90m": 90 * time.Minute, "8h": 8 * time.Hour, "30d": 30 * 24 * time.Hour, "45": 45 * time.Second, "10s": 10 * time.Second} {
		if got, err := parseTTL(in); err != nil || got != want {
			t.Errorf("%q: %v %v", in, got, err)
		}
	}
	for _, in := range []string{"0h", "-1d", "h", "1.5h", "x", "9x"} {
		if _, err := parseTTL(in); err == nil {
			t.Errorf("%q parsed", in)
		}
	}
}

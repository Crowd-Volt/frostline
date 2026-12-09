package callerio

import (
	"encoding/json"
	"maps"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/schema"
)

func TestLaunchSecretsResolvesReferencedPrivateValues(t *testing.T) {
	home := t.TempDir()
	path := filepath.Join(home, "launch.json")
	if err := os.WriteFile(path, []byte(`{"fixture":{"password":"owner-only","number":1e3},"count":4,"unused":"unused"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	args := schema.RawArgs{
		"secrets":    json.RawMessage(`"~/launch.json"`),
		"secret_env": json.RawMessage(`["PASS=fixture.password","COUNT=count"]`),
		"app_arg":    json.RawMessage(`[{"secret":"fixture.number"}]`),
	}
	values, err := LaunchSecrets(t.Context(), args, home, nil)
	if err != nil || !maps.Equal(values, map[string]string{"fixture.password": "owner-only", "fixture.number": "1000.0", "count": "4"}) {
		t.Fatal("incorrect launch values")
	}
	if _, ok := args["secrets"]; ok {
		t.Fatal("secret path survived caller preparation")
	}
}

func TestLaunchSecretsRefusesUnsafeInputWithoutEchoingIt(t *testing.T) {
	args := func(path json.RawMessage) schema.RawArgs {
		return schema.RawArgs{"secrets": path, "app_arg": json.RawMessage(`[{"secret":"KEY"}]`)}
	}
	const marker = "value-that-must-stay-private"
	for _, data := range []string{
		`{"OTHER":"` + marker + `"}`,
		`{"KEY":true,"OTHER":"` + marker + `"}`,
		`{"KEY":"` + strings.Repeat(marker, 200) + `"}`,
		`{"KEY":"` + marker + `","KEY":"other"}`,
		strings.Repeat(marker, maxLaunchSecretsSource/len(marker)+1),
	} {
		if _, err := LaunchSecrets(t.Context(), args(json.RawMessage(`"-"`)), "", strings.NewReader(data)); err == nil || strings.Contains(err.Error(), marker) {
			t.Fatal("invalid stdin was accepted or echoed")
		}
	}
	home := t.TempDir()
	path := filepath.Join(home, "shared.json")
	if err := os.WriteFile(path, []byte(`{"KEY":"`+marker+`"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(path, 0o644); err != nil { //nolint:gosec // fixture for an unsafe file
		t.Fatal(err)
	}
	if _, err := LaunchSecrets(t.Context(), args(json.RawMessage(`"~/shared.json"`)), home, nil); err == nil || strings.Contains(err.Error(), marker) {
		t.Fatal("shared secret file was accepted or echoed")
	}
}

func TestLaunchSecretLookupParityAndSourceBounds(t *testing.T) {
	for _, tc := range []struct {
		input, want string
	}{
		{`{"fixture.key":"flat","fixture":{"key":"nested"}}`, "flat"},
		{`{"fixture.key":null,"fixture":{"key":"nested"}}`, "nested"},
		{`{"fixture.key":-0}`, "0"},
		{`{"fixture.key":1e16}`, "1e+16"},
		{`{"fixture.key":1e-5}`, "1e-05"},
		{`{"fixture.key":"x"}` + strings.Repeat(" ", maxLaunchSecretsSource), ""},
	} {
		args := schema.RawArgs{"secrets": json.RawMessage(`"-"`), "app_arg": json.RawMessage(`[{"secret":"fixture.key"}]`)}
		values, err := LaunchSecrets(t.Context(), args, "", strings.NewReader(tc.input))
		if tc.want == "" {
			if err == nil {
				t.Fatal("accepted oversized valid JSON")
			}
		} else if err != nil || values["fixture.key"] != tc.want {
			t.Fatalf("lookup returned %v, %v; want %s", values, err, tc.want)
		}
	}
}

func TestLaunchSecretFileMustBelongToCaller(t *testing.T) {
	if os.Getuid() != 0 {
		t.Skip("changing a private fixture's owner requires root")
	}
	home := t.TempDir()
	path := filepath.Join(home, "foreign.json")
	if err := os.WriteFile(path, []byte(`{"key":"fixture"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chown(path, 65534, -1); err != nil {
		t.Fatal(err)
	}
	args := schema.RawArgs{"secrets": json.RawMessage(`"~/foreign.json"`), "app_arg": json.RawMessage(`[{"secret":"key"}]`)}
	if _, err := LaunchSecrets(t.Context(), args, home, nil); err == nil {
		t.Fatal("accepted a file owned by another UID")
	}
}

func TestLaunchSecretEnvRejectsSeparators(t *testing.T) {
	for _, input := range []string{`{"key":"a\tb"}`, `{"key":"a\nb"}`, `{"key":"a\rb"}`} {
		args := schema.RawArgs{"secrets": json.RawMessage(`"-"`), "secret_env": json.RawMessage(`["TOKEN=key"]`)}
		if _, err := LaunchSecrets(t.Context(), args, "", strings.NewReader(input)); err == nil {
			t.Fatal("accepted a separator in a launch environment value")
		}
	}
}

// An up call that does not decode is reported as invalid arguments, not as a --secrets mistake (REVIEW-1561-r1 nit 5).
func TestLaunchSecretsBlamesArgumentsOnlyForSecretMistakes(t *testing.T) {
	_, err := LaunchSecrets(t.Context(), schema.RawArgs{"no_such_option": json.RawMessage(`1`)}, t.TempDir(), nil)
	if err == nil || strings.Contains(err.Error(), "--secret") || err.Error() != "invalid up arguments" {
		t.Fatalf("%v", err)
	}
	_, err = LaunchSecrets(t.Context(), schema.RawArgs{"secrets": json.RawMessage(`"-"`)}, t.TempDir(), strings.NewReader(`{}`))
	if err == nil || !strings.Contains(err.Error(), "--secrets requires") {
		t.Fatalf("a --secrets mistake: %v", err)
	}
}

// SEC-2490 INFO-3: a --secret-env name the loader reserves (__mldr_*) is refused the way exec --env refuses it, before any value is read.
func TestLaunchSecretEnvRefusesLoaderNames(t *testing.T) {
	for _, spec := range []string{"__mldr_secret_argv=key", "__mldr_vchroot=key", "__mldr_=key"} {
		args := schema.RawArgs{"secrets": json.RawMessage(`"-"`), "secret_env": json.RawMessage(`["` + spec + `"]`)}
		_, err := LaunchSecrets(t.Context(), args, "", strings.NewReader(`{"key":"v"}`))
		if err == nil || !strings.Contains(err.Error(), "reserved") {
			t.Fatalf("%s: %v", spec, err)
		}
	}
	args := schema.RawArgs{"secrets": json.RawMessage(`"-"`), "secret_env": json.RawMessage(`["__MLDR_SECRET_ARGV=key","mldr_x=key"]`)}
	if _, err := LaunchSecrets(t.Context(), args, "", strings.NewReader(`{"key":"v"}`)); err != nil {
		t.Fatalf("names outside the case-sensitive __mldr_ prefix stay allowed: %v", err)
	}
}

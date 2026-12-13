package service

import (
	"errors"
	"strings"
	"testing"
)

func TestTheKitAllowlistLoadsAndKeepsTheNeverListOut(t *testing.T) {
	k, err := EnvKeepFromSchema(catalog(t).EnvKeep)
	if err != nil {
		t.Fatal(err)
	}
	for _, ok := range []string{"FROSTLINE_OUTPUT", "FROSTLINE_DYLD_CACHE", "NO_COLOR", "FROSTLINE_CHILD_ENV_X", "FROSTLINE_UITEST_A"} {
		if !k.Allowed(ok) {
			t.Errorf("%s refused", ok)
		}
	}
	for _, n := range never() {
		if k.Allowed(n) {
			t.Errorf("%s allowed", n)
		}
	}
	if err := k.Check(map[string]string{"NO_COLOR": "1", "PATH": "/x"}); !errors.Is(err, ErrEnv) {
		t.Fatal(err)
	}
}

// The caller's FROSTLINE_WARM_POOL reaches the core with each call: the stop tail lets it lower the box's pool for that caller's
// refills (hostfacts poolConfig), so `FROSTLINE_WARM_POOL=0 frostline down` turns that refill off.
func TestTheCallersWarmPoolBoundCrossesToTheCore(t *testing.T) {
	k, err := EnvKeepFromSchema(catalog(t).EnvKeep)
	if err != nil {
		t.Fatal(err)
	}
	if !k.Allowed("FROSTLINE_WARM_POOL") {
		t.Fatal("FROSTLINE_WARM_POOL is not on verbs.json env_keep")
	}
	if err := k.Check(map[string]string{"FROSTLINE_WARM_POOL": "0"}); err != nil {
		t.Fatal(err)
	}
}

func TestAnAllowlistThatNamesANeverVariableIsRefused(t *testing.T) {
	for _, bad := range []string{`["PATH"]`, `["FROSTLINE_STEP_*"]`, `["FROSTLINE_*"]`, `["LD_*"]`, `["lower"]`, `["A","A_B*"]`, `{"a":1}`} {
		if _, err := ParseEnvKeep([]byte(bad)); err == nil {
			t.Errorf("accepted %s", bad)
		}
	}
}

func TestLocaleValuesAreCheckedByTheCore(t *testing.T) {
	k, err := ParseEnvKeep([]byte(`["LANG","LC_ALL","LC_CTYPE"]`))
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"LANG", "LC_ALL", "LC_CTYPE"} {
		for value, ok := range map[string]bool{"en_US.UTF-8": true, "C": true, "..@x": false, "@x": false, "a/b": false,
			"en_US.UTF-8\n": false, strings.Repeat("a", 65): false, "": false} {
			err := k.Check(map[string]string{name: value})
			if (err == nil) != ok || (err != nil && !errors.Is(err, ErrEnv)) {
				t.Errorf("%s=%q: %v, want accepted %t", name, value, err, ok)
			}
		}
	}
}

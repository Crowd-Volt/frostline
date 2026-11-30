package service

import (
	"errors"
	"path/filepath"
	"strings"
	"testing"
)

func TestTheKitAllowlistLoadsAndKeepsTheNeverListOut(t *testing.T) {
	k, err := LoadEnvKeep(filepath.Join("..", "..", "stack", "tools", "verbs", "env_keep.json"))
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
	if err := k.Check(map[string]string{"NO_COLOR": "1", "SUDO_USER": "root"}); !errors.Is(err, ErrEnv) {
		t.Fatal(err)
	}
}

func TestAnAllowlistThatNamesANeverVariableIsRefused(t *testing.T) {
	for _, bad := range []string{`["SUDO_USER"]`, `["FROSTLINE_*"]`, `["LD_*"]`, `["lower"]`, `["A","A_B*"]`, `{"a":1}`} {
		if _, err := ParseEnvKeep([]byte(bad)); err == nil {
			t.Errorf("accepted %s", bad)
		}
	}
}

func TestMemberChildEnvKeepsSwitchesAndDropsPaths(t *testing.T) {
	env := map[string]string{"FROSTLINE_CHILD_ENV_A": "1", "FROSTLINE_UITEST_B": "/home/x", "FROSTLINE_UITARGET_C": "a b",
		"NO_COLOR": "/x"}
	note := DropMemberChildEnv(env)
	if _, ok := env["FROSTLINE_CHILD_ENV_A"]; !ok || len(env) != 2 || env["NO_COLOR"] != "/x" {
		t.Fatal(env)
	}
	if !strings.HasSuffix(note, "dropped: FROSTLINE_UITARGET_C, FROSTLINE_UITEST_B\n") {
		t.Fatal(note)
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

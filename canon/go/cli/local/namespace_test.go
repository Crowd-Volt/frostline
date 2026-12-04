package local

import (
	"os"
	"slices"
	"strings"
	"testing"
)

// namespaceCall runs InNamespace against a launcher that writes down the arguments it was run with.
func namespaceCall(t *testing.T) (kit, path string, up string, args, env []string) {
	t.Helper()
	kit = t.TempDir()
	tools := kit + "/stack/tools"
	if err := os.MkdirAll(tools, 0o700); err != nil {
		t.Fatal(err)
	}
	script := "#!/bin/sh\necho \"$@\" > '" + kit + "/up'\n"
	if err := os.WriteFile(tools+"/frostline_launch.py", []byte(script), 0o700); err != nil { //nolint:gosec // a test's own program
		t.Fatal(err)
	}
	path, args, env = InNamespace(kit, []string{"doctor"})
	asked, err := os.ReadFile(kit + "/up") //nolint:gosec // the test's own file
	if err != nil {
		t.Fatal(err)
	}
	return kit, path, strings.TrimSpace(string(asked)), args, env
}

// Every box has one model: a verb the core does not serve runs through the kit's launcher, never beside it. The namespace is the
// account's: a call under another HOME names no state folder at all (it once did, and the service replaced the namespace).
func TestInNamespaceNamesNoStateFolderFromHOME(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	for _, inside := range []string{"", namespaceState} {
		t.Setenv("FROSTLINE_STATE", inside)
		kit, path, up, args, env := namespaceCall(t)
		if path != kit+"/stack/tools/frostline_launch.py" || up != "up" {
			t.Fatalf("FROSTLINE_STATE=%q: path %s, up %q", inside, path, up)
		}
		want := "enter -- /usr/bin/python3 -B " + kit + "/stack/tools/frostline_client.py doctor"
		if strings.Join(args, " ") != want {
			t.Fatalf("args %v", args)
		}
		if !slices.Contains(env, "FROSTLINE_HOME="+kit) || !slices.Contains(env, "FROSTLINE_STATE=/var/lib/frostline") {
			t.Fatalf("env %v", env)
		}
	}
}

// A folder the person set is named to the service on both requests, so the one that is not the account's is refused and nothing
// runs against the account's state in its place. The verb itself sees one state and one kit, the namespace's: 4.38.18 left the
// person's entry ahead of it, and Python read that one.
func TestInNamespacePassesTheStateFolderThePersonSet(t *testing.T) {
	t.Setenv("FROSTLINE_STATE", "/elsewhere/state/")
	t.Setenv("FROSTLINE_HOME", "/elsewhere/kit")
	kit, _, up, args, env := namespaceCall(t)
	named := slices.DeleteFunc(slices.Clone(env), func(entry string) bool {
		return !strings.HasPrefix(entry, "FROSTLINE_HOME=") && !strings.HasPrefix(entry, "FROSTLINE_STATE=")
	})
	if !slices.Equal(named, []string{"FROSTLINE_HOME=" + kit, "FROSTLINE_STATE=/var/lib/frostline"}) {
		t.Fatalf("env %v", named)
	}
	if up != "up --state /elsewhere/state" || strings.Join(args[:4], " ") != "enter --state /elsewhere/state --" {
		t.Fatalf("up %q, args %v", up, args)
	}
}

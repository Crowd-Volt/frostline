package local

import (
	"slices"
	"strings"
	"testing"
)

// Every box has one model: a verb the core does not serve runs through the kit's launcher, never beside it.
func TestInNamespaceRunsThroughTheKitLauncher(t *testing.T) {
	kit := t.TempDir()
	path, args, env := InNamespace(kit, "/state", []string{"doctor"})
	if path != kit+"/stack/tools/frostline_launch.py" {
		t.Fatalf("path %s", path)
	}
	want := "enter -- /usr/bin/python3 -B " + kit + "/stack/tools/frostline_client.py doctor"
	if strings.Join(args, " ") != want {
		t.Fatalf("args %v", args)
	}
	if !slices.Contains(env, "FROSTLINE_HOME="+kit) || !slices.Contains(env, "FROSTLINE_STATE=/var/lib/frostline") {
		t.Fatalf("env %v", env)
	}
}

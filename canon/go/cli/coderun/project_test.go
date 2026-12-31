package coderun

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/codemode"
	"frostline/codemode/runjson"
)

// fakeFront is a front that answers its words, its folder and what it reads of the environment.
func fakeFront(t *testing.T) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "frostline")
	script := "#!/bin/sh\necho a note\nprintf '{\"ok\":true,\"words\":\"%s\",\"cwd\":\"%s\",\"session\":\"%s\",\"child\":\"%s\"}\\n' \"$*\" \"$(pwd -P)\" \"$FROSTLINE_SESSION\" \"$FROSTLINE_MCP_CHILD\"\n"
	if err := os.WriteFile(path, []byte(script), 0o700); err != nil { //nolint:gosec // a program of the test's own
		t.Fatal(err)
	}
	return path
}

// The command runs in the project's folder with the caller's session, and always as the one that starts no program of the project.
func TestAProjectOpensThroughRnUpWithARunningMetro(t *testing.T) {
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	project := filepath.Join(root, "app")
	if err = os.Mkdir(project, 0o700); err != nil {
		t.Fatal(err)
	}
	agent := &Projects{Environ: []string{"PATH=/usr/bin:/bin", "FROSTLINE_SESSION=s1"}, Folders: codemode.NewFolders(root, nil, "/nowhere")}
	for _, given := range []string{"app", project} {
		got := agent.open(context.Background(), fakeFront(t), "a-1", given, []string{"--port", "8090"}, nil)
		if got["words"] != "--device a-1 rn up --port 8090 --running-metro --json" || got["cwd"] != project || got["session"] != "s1" || got["child"] != "" {
			t.Errorf("%s: %s", given, runjson.Encode(got))
		}
	}
	got := agent.open(context.Background(), fakeFront(t), "", "app", nil, []string{"FROSTLINE_SESSION=said"})
	if got["words"] != "rn up --running-metro --json" || got["session"] != "said" {
		t.Errorf("without a phone: %s", runjson.Encode(got))
	}
}

// A hint names no folder of the machine: a script would not get it then.
func TestAProjectsHintNamesNoFolder(t *testing.T) {
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	front := filepath.Join(t.TempDir(), "frostline")
	script := "#!/bin/sh\nprintf '{\"ok\":true,\"message\":\"no Metro\",\"hint\":\"in a shell in the project, %s\"}\\n' \"$(pwd -P)\"\nexit 1\n"
	if err = os.WriteFile(front, []byte(script), 0o700); err != nil { //nolint:gosec // a program of the test's own
		t.Fatal(err)
	}
	got := (&Projects{Environ: []string{"PATH=/usr/bin:/bin"}, Own: true}).open(context.Background(), front, "", root, nil, nil)
	if got["ok"] != false || got["message"] != "no Metro" || got["hint"] != "in a shell in the project" {
		t.Errorf("answer %s", runjson.Encode(got))
	}
}

// An agent opens a project only in the folders its tools read from; a shell of the person's own opens any, and a file is none.
func TestAnAgentOpensAProjectOnlyInItsFolders(t *testing.T) {
	inside, outside := t.TempDir(), t.TempDir()
	agent := &Projects{Environ: []string{"PATH=/usr/bin:/bin"}, Folders: codemode.NewFolders(inside, nil, "/nowhere")}
	if got := agent.open(context.Background(), fakeFront(t), "", outside, nil, nil); got["error"] != "file-outside" || strings.Contains(runjson.Text(got["message"]), outside) {
		t.Errorf("outside: %s", runjson.Encode(got))
	}
	none := &Projects{Environ: agent.Environ, Folders: codemode.NewFolders("/", nil, "/nowhere")}
	if got := none.open(context.Background(), fakeFront(t), "", outside, nil, nil); got["error"] != "file-outside" {
		t.Errorf("without folders: %s", runjson.Encode(got))
	}
	own := &Projects{Environ: agent.Environ, Own: true}
	if got := own.open(context.Background(), fakeFront(t), "", outside, nil, nil); !runjson.Truthy(got["ok"]) {
		t.Errorf("a shell: %s", runjson.Encode(got))
	}
	file := filepath.Join(inside, "notes.txt")
	if err := os.WriteFile(file, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if got := agent.open(context.Background(), fakeFront(t), "", "notes.txt", nil, nil); got["error"] != "usage" {
		t.Errorf("a file: %s", runjson.Encode(got))
	}
}

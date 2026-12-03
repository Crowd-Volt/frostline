package refusal

import (
	"strings"
	"testing"

	"frostline/render"
)

// The older ssh client asks for a look with a file under /tmp/frostline-look.XXXX. That call is told what to install; its other
// shape (`look --inline-png`), a person's own look, and every other verb are left alone.
func TestOlderClientLookIsToldWhatToInstall(t *testing.T) {
	message, next := OlderClient([]string{"look", "/tmp/frostline-look.Ab3dEf9x/screen.png", "--labels", "5"}, "alice")
	if !strings.Contains(message, "this frostline client is older than the box: install the current laptop client") ||
		!strings.Contains(message, "`sudo frostline team invite alice`") || !strings.HasPrefix(next, "sudo frostline team invite alice") {
		t.Fatalf("%q %q", message, next)
	}
	if message, next = OlderClient([]string{"look", "/tmp/frostline-look.x/screen.png"}, ""); !strings.Contains(message, "team invite NAME`") || !strings.HasPrefix(next, "sudo frostline team invite NAME") {
		t.Fatalf("no account known: %q %q", message, next)
	}
	for _, argv := range [][]string{
		{"look", "--inline-png", "--json"}, {"look", "--image"}, {"look", "out.png"}, {"look", "/tmp/other/screen.png"},
		{"look", "/tmp/frostline-look.x/other.png"}, {"screenshot", "/tmp/frostline-look.x/screen.png"}, {"tap", "/tmp/frostline-look.x/screen.png"}, nil,
	} {
		if message, _ := OlderClient(argv, "alice"); message != "" {
			t.Fatalf("%q was answered as the older client: %q", argv, message)
		}
	}
}

// Command puts a removed spelling ahead of the older client, with the kind the front prints each under.
func TestCommandKinds(t *testing.T) {
	if kind, text, _, _ := Command([]string{"use", "d2"}, nil); kind != render.ClientRemoved || !strings.Contains(text, "--device NAME") {
		t.Fatalf("%q %q", kind, text)
	}
	if kind, text, next, _ := Command([]string{"look", "/tmp/frostline-look.x/screen.png"}, nil); kind != render.ClientUsage || text == "" || next == "" {
		t.Fatalf("%q %q %q", kind, text, next)
	}
	if kind, text, next, _ := Command([]string{"look", "--only", "buttons"}, nil); text != "" || next != "" || kind != "" {
		t.Fatalf("a plain look was refused: %q %q %q", kind, text, next)
	}
}

// A scoreboard flow (.json) runs on the person's own machine; a YAML flow, whatever options come before it, is a flow of the box.
func TestAJSONFlowRunsLocally(t *testing.T) {
	for _, argv := range [][]string{
		{"test", "flow", "board.json"}, {"test", "flow", "--app", "X", "board.JSON"}, {"test", "flow", "-e", "A=b", "--output", "out", "dir/x.json", "--live"},
	} {
		if kind, text, _, _ := Command(argv, func(path string) bool { return path == "test flow" }); kind != render.ClientRemoved || !strings.Contains(text, "frostline net forward PORT") {
			t.Errorf("%q: %q %q", argv, kind, text)
		}
	}
	for _, argv := range [][]string{
		{"test", "flow", "x.yaml"}, {"test", "flow", "--app", "x.json", "x.yaml"}, {"test", "flow", "-e", "A=x.json", "x.yml"}, {"test", "flow", "--", "x.json"}, {"test", "flow"},
	} {
		if _, text, _, _ := Command(argv, func(path string) bool { return path == "test flow" }); text != "" {
			t.Errorf("%q was refused: %q", argv, text)
		}
	}
}

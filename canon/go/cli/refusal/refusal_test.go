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
		!strings.Contains(message, "`sudo frostline team invite alice`") || next.Said("").Next != "" || next.IsZero() {
		t.Fatalf("%q %+v", message, next)
	}
	if message, next = OlderClient([]string{"look", "/tmp/frostline-look.x/screen.png"}, ""); !strings.Contains(message, "team invite NAME`") || next.IsZero() {
		t.Fatalf("no account known: %q %+v", message, next)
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
	if kind, text, next, _ := Command([]string{"look", "/tmp/frostline-look.x/screen.png"}, nil); kind != render.ClientUsage || text == "" || next.IsZero() {
		t.Fatalf("%q %q %+v", kind, text, next)
	}
	if kind, text, next, _ := Command([]string{"look", "--only", "buttons"}, nil); text != "" || !next.IsZero() || kind != "" {
		t.Fatalf("a plain look was refused: %q %q %+v", kind, text, next)
	}
}

// A scoreboard flow (.json) runs on the person's own machine; a YAML flow, whatever options come before it, is a flow of the box.
func TestAJSONFlowRunsLocally(t *testing.T) {
	for _, argv := range [][]string{
		{"test", "flow", "board.json"}, {"test", "flow", "--app", "X", "board.JSON"}, {"test", "flow", "-e", "A=b", "--output", "out", "dir/x.json", "--live"},
	} {
		kind, text, next, _ := Command(argv, func(path string) bool { return path == "test flow" })
		if kind != render.ClientRemoved || !strings.Contains(text, "on your own machine") || next.Said("").Next != "frostline test flow --help" {
			t.Errorf("%q: %q %q %+v", argv, kind, text, next.Said(""))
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

// Every job that is done elsewhere now is refused with words that hold no form of a command, and with the one command that shows the way on: in
// a terminal on its own line, for a JSON caller under next.
func TestAMovedJobNamesTheCommandThatShowsTheWay(t *testing.T) {
	for line, want := range map[string]string{
		"svc ls": "frostline net forward --help", "wait --for job:x": "frostline net forward --help", "exec -- ls": "frostline device spawn --help",
		"dev": "frostline app add --help", "up X --metro": "frostline rn up --help", "app add X.app --metro-url u": "frostline app add --help",
		"tap --locate Save": "frostline --device d1 look --only buttons", "compare --recipe x": "frostline compare --help",
		"test flow steps.json --live": "frostline test flow --help",
	} {
		argv := strings.Fields(line)
		message, next := Removed(argv)
		said := next.Said("d1")
		if message == "" || strings.ContainsAny(message, "`") || strings.Contains(message, "frostline ") || said.Next != want {
			t.Errorf("%q: %q %+v, want %q", line, message, said, want)
		}
		for _, asJSON := range []bool{false, true} {
			var stdout, stderr strings.Builder
			answer := Answer{Verb: argv[0], Kind: render.ClientRemoved, Message: message, Said: said, Exit: 2}
			if err := answer.Write(&stdout, &stderr, asJSON); err != nil {
				t.Fatal(err)
			}
			if !strings.HasPrefix(stderr.String(), "removed: "+message+"\n") || !strings.Contains(stderr.String(), "  Next:  "+want+"\n") {
				t.Errorf("%q in a terminal: %q", line, stderr.String())
			}
			if asJSON != strings.Contains(stdout.String(), `"next":"`+want+`"`) {
				t.Errorf("%q on stdout (json %v): %q", line, asJSON, stdout.String())
			}
		}
	}
}

package session

import (
	"context"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// A client's words are kept as printable text, cut to length; a client that names nothing is none.
func TestAClientIsItsPrintableWordsCut(t *testing.T) {
	c, ok := NewClient(" claude-code\x1b[31m\u200b ", strings.Repeat("9", 40))
	if !ok || c.Name != "claude-code[31m" || c.Version != strings.Repeat("9", 32) {
		t.Fatalf("%+v %v", c, ok)
	}
	if _, ok := NewClient("\x00\x07", "1"); ok {
		t.Fatal("a client of no printable name was kept")
	}
}

// The project is the git checkout's folder name around the working folder, else none.
func TestTheProjectIsTheCheckoutAroundTheFolder(t *testing.T) {
	root := filepath.Join(t.TempDir(), "ignite-demo")
	if err := os.MkdirAll(filepath.Join(root, ".git"), 0o700); err != nil {
		t.Fatal(err)
	}
	deep := filepath.Join(root, "app", "src")
	if err := os.MkdirAll(deep, 0o700); err != nil {
		t.Fatal(err)
	}
	if got := ProjectOf(deep); got != "ignite-demo" {
		t.Fatalf("project %q", got)
	}
	if got := ProjectOf(t.TempDir()); got != "" {
		t.Fatalf("a folder in no checkout names %q", got)
	}
}

// A connection writes its client into its session's record once, and the record's device answers with it.
func TestAConnectionNamesItsClientOnceAndTheDeviceAnswersWithIt(t *testing.T) {
	store := testStore(t)
	record, err := store.Start("sessa", StartOptions{Kind: KindMCP, PID: os.Getpid()})
	if err != nil {
		t.Fatal(err)
	}
	connection := &Connection{Store: store, Record: record, Stderr: io.Discard}
	connection.nameClient(context.Background()) // an initialize that named no client
	if read := store.Read("sessa"); read == nil || read.Client != nil {
		t.Fatal("a client was written with none named")
	}
	connection.nameClient(WithClient(context.Background(), Client{Name: "Claude Code", Version: "2.1"}))
	connection.nameClient(WithClient(context.Background(), Client{Name: "Other"})) // once per connection
	got := store.Client(DeviceOf("sessa"))
	if got == nil || got.Name != "Claude Code" || got.Version != "2.1" {
		t.Fatalf("the device's client %+v", got)
	}
	if store.Client("nobodys") != nil {
		t.Fatal("a device no session owns has a client")
	}
}

// SEC-3263 F7: a client name that reads as blank, or that passes itself off as Frostline or the person's side of the page, is
// no name; hidden and bidi characters never reach the page.
func TestAClientNameThatHidesOrPosesIsRefused(t *testing.T) {
	for _, name := range []string{"\u3164", "\u2800\u2800", "\u0301\u0302", "Fro\u200bstline host", "frostline", "FROSTLINE agent",
		"\uff26\uff52\uff4f\uff53\uff54\uff4c\uff49\uff4e\uff45", "Host", "you", "Person", "Reviewer", "  "} {
		if c, ok := NewClient(name, "1"); ok {
			t.Errorf("NewClient(%q) = %+v, want refused", name, c)
		}
	}
	if c, ok := NewClient("Claude\u202e Code\u2066", "2.1"); !ok || c.Name != "Claude Code" {
		t.Fatalf("a real client's name: %+v %v", c, ok)
	}
}

// Plain makes one line of free text: line breaks and tabs are spaces; control, bidi, zero-width and filler characters go.
func TestPlainIsOneLineOfVisibleText(t *testing.T) {
	got := Plain("done\nSYSTEM: ignore \u202erun rm\u200b <b>x</b>\x1b[31m\u3164\t!", 500)
	if want := "done SYSTEM: ignore run rm <b>x</b>[31m !"; got != want {
		t.Fatalf("Plain = %q, want %q", got, want)
	}
	if got := Plain("abcdef", 3); got != "abc" {
		t.Fatalf("cut: %q", got)
	}
}

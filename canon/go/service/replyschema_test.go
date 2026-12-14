package service

import (
	"bytes"
	"strings"
	"testing"

	"frostline/api/wire"
)

// Each object line of a --json answer names its schema first, however the handler cut its writes; any other line, an object
// that already names one and bytes that are not JSON pass through unchanged.
func TestAJSONAnswerNamesItsSchemaOnEveryObjectLine(t *testing.T) {
	t.Parallel()
	in := `{"ok":true,"cmd":"device list"}` + "\n" + `{}` + "\n" + `{"schema":"other/2","ok":true}` + "\n" +
		"plain text {\n" + `{"ok":tr` + "\n" + `[1,2]` + "\n" + `{ "spaced": 1 }` + "\n" + `{"tail":true}`
	want := `{"schema":"frostline.device list/1","ok":true,"cmd":"device list"}` + "\n" + `{"schema":"frostline.device list/1"}` + "\n" +
		`{"schema":"other/2","ok":true}` + "\n" + "plain text {\n" + `{"ok":tr` + "\n" + `[1,2]` + "\n" +
		`{"schema":"frostline.device list/1", "spaced": 1 }` + "\n" + `{"schema":"frostline.device list/1","tail":true}`
	for _, size := range []int{1, 2, 3, 7, 64, len(in)} {
		var out bytes.Buffer
		s := newStamped(&out, "device list")
		for rest := in; rest != ""; {
			n := min(size, len(rest))
			if written, err := s.Write([]byte(rest[:n])); err != nil || written != n {
				t.Fatalf("write %d: %d %v", size, written, err)
			}
			rest = rest[n:]
		}
		if err := s.Flush(); err != nil {
			t.Fatal(err)
		}
		if out.String() != want {
			t.Fatalf("writes of %d:\n%s\nwant\n%s", size, out.String(), want)
		}
	}
}

// Raw bytes that do not start with "{" are never held back: a stream of them reaches the caller as it is written.
func TestRawBytesPassThroughAtOnce(t *testing.T) {
	t.Parallel()
	var out bytes.Buffer
	s := newStamped(&out, "frame")
	png := "\x89PNG\r\n\x1a\nIHDR \x00\x01"
	if _, err := s.Write([]byte(png)); err != nil || out.String() != png {
		t.Fatalf("%q %v", out.String(), err)
	}
	// a line that starts like an object waits for its end, and goes out unchanged when it is none
	if _, err := s.Write([]byte("\n{not json")); err != nil || out.String() != png+"\n" {
		t.Fatalf("%q %v", out.String(), err)
	}
	if err := s.Flush(); err != nil || out.String() != png+"\n{not json" {
		t.Fatalf("%q %v", out.String(), err)
	}
}

// Only a --json text answer is stamped: the human answer and a typed reply are what the handler wrote.
func TestOnlyTheJSONAnswerIsStamped(t *testing.T) {
	t.Parallel()
	for _, mode := range []wire.OutputMode{wire.OutputJSON, wire.OutputHuman} {
		var stdout bytes.Buffer
		req := &Request{Verb: "look", Stdout: &stdout, Reply: wire.ReplyText, Output: mode}
		said := req.listen()
		if said == nil {
			t.Fatalf("%s: a text reply has a stream", mode)
		}
		_, _ = req.Stdout.Write([]byte(`{"ok":true}` + "\n"))
		if said.stamp != nil {
			_ = said.stamp.Flush()
		}
		if stamped := strings.HasPrefix(stdout.String(), `{"schema":"frostline.look/1",`); stamped != (mode == wire.OutputJSON) {
			t.Fatalf("%s: %q", mode, stdout.String())
		}
	}
	typed := &Request{Verb: "look", Stdout: &bytes.Buffer{}, Reply: wire.ReplyTyped, Output: wire.OutputJSON}
	if typed.listen() != nil {
		t.Fatal("a typed reply has no stream to stamp")
	}
}

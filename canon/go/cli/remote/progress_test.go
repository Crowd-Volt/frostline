package remote

import (
	"bytes"
	"testing"
	"time"
)

func TestTheUploadLineIsRedrawnAtMostEveryInterval(t *testing.T) {
	var out bytes.Buffer
	line := terminal{w: &out, cols: 80}.upload("Probe.app", 120_500_000)
	if line == nil {
		t.Fatal("a terminal and 120 MB to send have a line")
		return
	}
	at := line.drawn
	line.now = func() time.Time { return at }
	line.add(41_200_000) // at once after the first draw: not drawn
	at = at.Add(uploadRedraw)
	line.add(0)
	line.add(79_300_000) // the last byte takes the line away
	line.erase()
	want := "\r\x1b[K  Uploading Probe.app  0 B of 120 MB (0%)\r\x1b[K  Uploading Probe.app  41.2 MB of 120 MB (34%)\r\x1b[K"
	if out.String() != want {
		t.Fatalf("drew %q", out.String())
	}
}

func TestTheUploadLineFitsANarrowTerminal(t *testing.T) {
	var out bytes.Buffer
	terminal{w: &out, cols: 20}.upload("Probe.app", 120_500_000)
	if want := "\r\x1b[K  Uploading Probe.a"; out.String() != want {
		t.Fatalf("drew %q", out.String())
	}
}

// A file name is the caller's bytes: none of them may move the cursor, recolour or clear the terminal.
func TestTheUploadLineNeverPrintsAControlByteOfTheName(t *testing.T) {
	var out bytes.Buffer
	name := "a\x1b[31mb\x1b]0;title\ac\rd\ne\tf\x7fg\u0085h\u009b2Ji\xffj\x9bk.ipa"
	terminal{w: &out, cols: 80}.upload(name, 120_500_000)
	if want := "\r\x1b[K  Uploading abcdefghi?j?k.ipa  0 B of 120 MB (0%)"; out.String() != want {
		t.Fatalf("drew %q", out.String())
	}
}

// A wide character takes two columns: counted as one, the line would wrap and could not be redrawn.
func TestTheUploadLineFitsANarrowTerminalWithAWideName(t *testing.T) {
	var out bytes.Buffer
	terminal{w: &out, cols: 20}.upload("アプリアプリ.app", 120_500_000)
	if want := "\r\x1b[K  Uploading アプリ"; out.String() != want {
		t.Fatalf("drew %q", out.String())
	}
}

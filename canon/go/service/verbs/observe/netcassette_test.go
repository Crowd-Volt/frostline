package observeverbs

import (
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/netcalls"
)

func TestNetRecordAndReplayRoundTrip(t *testing.T) {
	t.Parallel()
	const seenList = `{"status":"ok","began":false,"since":1000.5,"from_start":true,"ever":2,"calls":[` +
		`{"n":1,"leg":0,"method":"GET","url":"https://api.example.test/v1/feed?city=nyc","kind":"data","begin":1,"end":1.1,"done":true,"status":200,"size":17},` +
		`{"n":2,"leg":0,"method":"POST","url":"https://api.example.test/v1/orders","kind":"data","begin":2,"end":2.1,"done":true,"status":201,"size":8}]}`
	const fullOne = `{"status":"ok","from_start":true,"since":1,"call":{"n":1,"leg":0,"method":"GET","url":"https://api.example.test/v1/feed?city=nyc",` +
		`"begin":1,"end":1.1,"done":true,"status":200,"size":17,"got":{"Content-Type":"application/json","Set-Cookie":"sid=secret","Content-Length":"17"},` +
		`"body":"eyJldmVudHMiOlsxLDJdfQ=="}}`

	device := toolDevice(map[string]string{
		"net-load":  netLoaded,
		"net-calls": seenList,
		"net-call":  fullOne,
	})
	rig := newRig(device)

	// 1. Record cassette via Artifact delivery.
	var delivered []byte
	var artifactMeta wire.Artifact
	rig.artifact = func(meta wire.Artifact, file *os.File) error {
		artifactMeta = meta
		var rerr error
		delivered, rerr = io.ReadAll(file)
		return rerr
	}
	rec := rig.serve(t, "net", `{"action":"record","out":"/tmp/snapshot.json","match":"path"}`)
	if !rec.flag("ok") || rec.code != 0 {
		t.Fatalf("net record failed: code=%d out=%s", rec.code, rec.stdout)
	}
	if artifactMeta.Name != "out" || artifactMeta.Kind != wire.ArtifactFile || len(delivered) == 0 {
		t.Fatalf("unexpected artifact: %+v bytes=%d", artifactMeta, len(delivered))
	}
	cassette, err := netcalls.ParseCassette(delivered)
	if err != nil {
		t.Fatalf("ParseCassette: %v\n%s", err, string(delivered))
	}
	if len(cassette.Entries) != 1 || cassette.Entries[0].Body != `{"events":[1,2]}` || cassette.Match != netcalls.MatchPath {
		t.Fatalf("unexpected cassette entries: %+v", cassette)
	}
	if _, leaked := cassette.Entries[0].Headers["Set-Cookie"]; leaked {
		t.Fatalf("Set-Cookie leaked in recorded cassette")
	}

	// 2. Replay the recorded cassette with --strict on the device book.
	cassettePath := filepath.Join(t.TempDir(), "snapshot.json")
	if err = os.WriteFile(cassettePath, delivered, 0o600); err != nil {
		t.Fatalf("write temp cassette: %v", err)
	}
	inFile, err := os.Open(cassettePath) //nolint:gosec // temp cassette written by this test
	if err != nil {
		t.Fatalf("open cassette: %v", err)
	}
	defer func() { _ = inFile.Close() }()

	rig.input = inFile
	got := rig.serve(t, "net", `{"action":"replay","file":"snapshot.json","strict":true}`)
	if !got.flag("ok") || got.str("in_force") != "now" || !strings.Contains(got.str("next"), "relaunch") {
		t.Fatalf("unexpected replay reply: %s", got.stdout)
	}
	book := netcalls.ReadBook(device.netBook)
	if len(book.Fakes) != 2 {
		t.Fatalf("expected strict catch-all + 1 entry, got %d fakes: %+v", len(book.Fakes), book.Fakes)
	}
	if book.Fakes[0].Fail != "offline" {
		t.Fatalf("expected catch-all offline at index 0, got %+v", book.Fakes[0])
	}
	if !book.Fakes[1].Meets("GET", "https://api.example.test/v1/feed?city=miami") {
		t.Fatalf("expected path match on replayed entry, regex=%q", book.Fakes[1].Regex)
	}
	if string(book.Fakes[1].Body) != `{"events":[1,2]}` {
		t.Fatalf("unexpected replayed body %q", string(book.Fakes[1].Body))
	}
}

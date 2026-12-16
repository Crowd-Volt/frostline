//go:build linux

package run

import (
	"archive/tar"
	"bytes"
	"context"
	"encoding/base64"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/codemode/artifacts"
	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
	"frostline/codemode/runverbs"
)

// test_run_artifacts: own and retrieve complete Code Mode outputs from more than one run.

type arArea struct {
	t     *testing.T
	alice runjson.Object
	bob   runjson.Object
	home  string
}

func arNewArea(t *testing.T) *arArea {
	t.Helper()
	home, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv("FROSTLINE_SERVE_SPOOL", filepath.Join(home, "spool"))
	t.Setenv("FROSTLINE_SERVE_HOME", filepath.Join(home, "conf"))
	t.Setenv("FROSTLINE_SESSION", "")
	return &arArea{t: t, home: home,
		alice: runjson.Object{"name": "alice", "hash": strings.Repeat("a", 64), "scopes": []any{"drive"}, "devices": []any{"test1"}},
		bob:   runjson.Object{"name": "bob", "hash": strings.Repeat("b", 64), "scopes": []any{"drive"}, "devices": []any{"test2"}}}
}

// arArtifactCLI writes what screenshot, record and snapshot write.
func arArtifactCLI(argv []string) jsonValue {
	failed := func(err error) jsonValue { return runjson.Object{"ok": false, "error": "io", "message": err.Error()} }
	switch argv[3] {
	case "screenshot":
		if err := os.WriteFile(argv[len(argv)-1], []byte("screenshot-fixture"), 0o600); err != nil {
			return failed(err)
		}
	case "record":
		output := argv[len(argv)-1]
		// the manifest emits options before the target; genericCall appends a cap by default, so this fixture always has one
		if err := os.MkdirAll(output, 0o700); err != nil {
			return failed(err)
		}
		if err := os.WriteFile(filepath.Join(output, "frames.bin"), bytes.Repeat([]byte("frame\x00"), 50000), 0o600); err != nil {
			return failed(err)
		}
		if err := os.WriteFile(filepath.Join(output, "frames.json"), []byte(`{"frames": 120}`), 0o600); err != nil {
			return failed(err)
		}
	}
	return runjson.Object{"ok": true}
}

func (a *arArea) broker(token runjson.Object, runID string) *Broker {
	a.t.Helper()
	devices, _ := token["devices"].([]any)
	b, err := NewBroker(&BrokerOptions{Caller: &fakeCaller{reply: arArtifactCLI}, RunID: runID, Device: runjson.Text(devices[0]),
		Token: token, State: filepath.Join(a.home, "state")})
	if err != nil {
		a.t.Fatal(err)
	}
	return b
}

func (a *arArea) artifacts(b *Broker, action string, options runjson.Object) runjson.Object {
	args := runjson.Object{"action": action}
	for k, v := range options {
		args[k] = v
	}
	return b.HandleValue(context.Background(), runjson.Object{"op": "artifacts", "args": args})
}

// The MCP broker sends the token's name and id (REVIEW-1712b B1): its files are its own, never the member's shared
// state/code-mode-files, where a pinned token could list every device's takes and reports.
func TestANamedScopedAuthorityNeverUsesTheSharedArea(t *testing.T) {
	a := arNewArea(t)
	state := filepath.Join(a.home, "state")
	shared, err := runverbs.ArtifactRoot(nil, state)
	if err != nil {
		t.Fatal(err)
	}
	mine, err := runverbs.ArtifactRoot(a.alice, state)
	if err != nil {
		t.Fatal(err)
	}
	if mine == shared || filepath.Dir(mine) != filepath.Join(a.home, "spool") || filepath.Base(mine) != "alice-"+strings.Repeat("a", 12) {
		t.Fatalf("alice's area %s (shared %s)", mine, shared)
	}
	if bobs, _ := runverbs.ArtifactRoot(a.bob, state); bobs == mine {
		t.Fatalf("bob shares alice's area %s", mine)
	}
}

// REVIEW-goru-jail finding 1: a non-admin or pinned authority that arrives without a valid name and id fails the run
// (permission) before any worker starts; it never falls back to state/code-mode-files.
func TestADelegatedAuthorityWithoutANameAndIDIsRefusedNeverGivenTheSharedArea(t *testing.T) {
	a := arNewArea(t)
	state := filepath.Join(a.home, "state")
	good := `"name": "alice", "hash": "` + strings.Repeat("a", 64) + `"`
	for _, raw := range []string{
		`{"scopes": ["drive"], "devices": []}`,
		`{"scopes": ["drive"], "devices": ["test1"]}`,
		`{"scopes": ["install"], "devices": []}`,
		`{"scopes": ["admin"], "devices": ["test1"]}`,
		`{"scopes": ["drive"], "devices": ["test1"], "name": "alice"}`,
		`{"scopes": ["drive"], "devices": ["test1"], "hash": "` + strings.Repeat("a", 64) + `"}`,
		`{"scopes": ["drive"], "devices": ["test1"], "name": "alice", "hash": "` + strings.Repeat("A", 64) + `"}`,
		`{"scopes": ["drive"], "devices": ["test1"], "name": "../x", "hash": "` + strings.Repeat("a", 64) + `"}`,
		`{"scopes": ["drive"], "devices": ["test1"], ` + good + `, "hash": "` + strings.Repeat("a", 63) + `"}`,
	} {
		authority := arObj(t, raw)
		var refused *runpolicy.Refused
		if _, err := runverbs.ArtifactRoot(authority, state); !errors.As(err, &refused) {
			t.Fatalf("%s: artifact root %v", raw, err)
		}
		if _, err := NewBroker(&BrokerOptions{Caller: &fakeCaller{reply: arArtifactCLI}, RunID: "r", Device: "test1", Token: authority}); !errors.As(err, &refused) {
			t.Fatalf("%s: a broker started: %v", raw, err)
		}
	}
	// an unpinned administrator, and a call with no authority at all, keep the shared area
	admin := arObj(t, `{"scopes": ["admin"], "devices": []}`)
	shared, _ := runverbs.ArtifactRoot(nil, state)
	if got, err := runverbs.ArtifactRoot(admin, state); err != nil || got != shared {
		t.Fatalf("the administrator's area %s %v, want %s", got, err, shared)
	}
	if _, err := NewBroker(&BrokerOptions{Caller: &fakeCaller{reply: arArtifactCLI}, RunID: "r", Device: "test1", Token: admin}); err != nil {
		t.Fatalf("the administrator's broker: %v", err)
	}
}

func TestAScopedMemberListsAcrossRunsAndReadsOneRangeAtATime(t *testing.T) {
	a := arNewArea(t)
	second := a.broker(a.alice, "script-two")
	root, err := runverbs.ArtifactRoot(a.alice, filepath.Join(a.home, "state"))
	if err != nil {
		t.Fatal(err)
	}
	source := filepath.Join(root, "out", ".code", "shot.png")
	if err = os.MkdirAll(filepath.Dir(source), 0o700); err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(source, []byte("screenshot-fixture"), 0o600); err != nil {
		t.Fatal(err)
	}
	shot, err := artifacts.Publish(root, source, "screenshot", "script-one", "", artifacts.MaxArtifact)
	if err != nil {
		t.Fatal(err)
	}
	recorded, err := second.genericCall(context.Background(), &step{c: &call{}, seq: 1, t0: time.Now(), op: "device", repeat: 1},
		runjson.Object{"name": "record", "args": runjson.Object{"pos": []any{"out/movie"}, "flags": runjson.Object{"max-mb": 10}}})
	if err != nil {
		t.Fatal(err)
	}
	take, _ := recorded["artifact"].(runjson.Object)
	if shot["run"] != "script-one" || take["run"] != "script-two" {
		t.Fatalf("handles %v %v", shot, take)
	}
	if keys := strings.Join(sortedKeys(shot), ","); keys != "bytes,created,id,kind,run" {
		t.Fatalf("the handle's keys %s", keys)
	}
	if size, _ := runjson.Int(take["bytes"]); take["kind"] != "recording" || size <= 4*artifacts.MaxRange {
		t.Fatalf("take %v", take)
	}
	same := func(x, y any) bool { return bytes.Equal(runjson.Encode(x), runjson.Encode(y)) }
	page := a.artifacts(second, "list", runjson.Object{"limit": 1})
	if !same(page["artifacts"], []any{take}) {
		t.Fatalf("first page %v, want the take", page)
	}
	if rest := a.artifacts(second, "list", runjson.Object{"cursor": page["next"]}); !same(rest["artifacts"], []any{shot}) {
		t.Fatalf("second page %v, want the shot", rest)
	}
	if read := a.artifacts(second, "read", runjson.Object{"id": shot["id"]}); read["data_b64"] != base64.StdEncoding.EncodeToString([]byte("screenshot-fixture")) {
		t.Fatalf("read %v", read)
	}
	var whole bytes.Buffer
	var offset any = 0
	chunks := 0
	for offset != nil {
		chunk := a.artifacts(second, "read", runjson.Object{"id": take["id"], "range": runjson.Object{"offset": offset, "length": artifacts.MaxRange}})
		if !same(chunk["offset"], offset) {
			t.Fatalf("chunk at %v: %v", offset, chunk)
		}
		data, decodeErr := base64.StdEncoding.DecodeString(runjson.Text(chunk["data_b64"]))
		if decodeErr != nil || len(data) > artifacts.MaxRange {
			t.Fatalf("chunk at %v: %d bytes %v", offset, len(data), decodeErr)
		}
		whole.Write(data)
		offset = chunk["next"]
		chunks++
	}
	if chunks <= 4 {
		t.Fatalf("the take came in %d chunks", chunks)
	}
	files := map[string]string{}
	archive := tar.NewReader(&whole)
	for {
		header, nextErr := archive.Next()
		if errors.Is(nextErr, io.EOF) {
			break
		}
		if nextErr != nil {
			t.Fatal(nextErr)
		}
		data, readErr := io.ReadAll(archive)
		if readErr != nil {
			t.Fatal(readErr)
		}
		files[header.Name] = string(data)
	}
	if files["frames.bin"] != strings.Repeat("frame\x00", 50000) || files["frames.json"] != `{"frames": 120}` {
		t.Fatalf("the take's files: %d bytes of frames, metadata %q", len(files["frames.bin"]), files["frames.json"])
	}
	other := a.broker(a.bob, "script-three")
	if listed := a.artifacts(other, "list", nil); !same(listed["artifacts"], []any{}) {
		t.Fatalf("bob lists %v", listed)
	}
	if read := a.artifacts(other, "read", runjson.Object{"id": shot["id"]}); read["error"] != "not-found" {
		t.Fatalf("bob reads alice's shot: %v", read)
	}
	if listed := a.artifacts(other, "list", runjson.Object{"cursor": take["id"]}); listed["error"] != "not-found" {
		t.Fatalf("bob pages from alice's take: %v", listed)
	}
	if read := a.artifacts(second, "read", runjson.Object{"id": take["id"], "range": runjson.Object{"length": artifacts.MaxRange + 1}}); read["error"] != "usage" {
		t.Fatalf("a range past the limit: %v", read)
	}
}

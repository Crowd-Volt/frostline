package artifacts

import (
	"archive/tar"
	"bytes"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
	"testing"

	"frostline/codemode/runjson"
)

// area is a caller's artifact root with its out/.code workspace.
func area(t *testing.T) (string, string) {
	t.Helper()
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	work := filepath.Join(root, "out", Workspace)
	if err := os.MkdirAll(work, 0o700); err != nil {
		t.Fatal(err)
	}
	return root, work
}

func publishBytes(t *testing.T, root, name string, data []byte, kind, run, session string) runjson.Object {
	t.Helper()
	source := filepath.Join(root, "out", Workspace, name)
	if err := os.WriteFile(source, data, 0o600); err != nil {
		t.Fatal(err)
	}
	handle, err := Publish(root, source, kind, run, session, MaxArtifact)
	if err != nil {
		t.Fatal(err)
	}
	return handle
}

func errorCode(err error) string {
	var refusal *Error
	if errors.As(err, &refusal) {
		return refusal.Code
	}
	return ""
}

func ids(t *testing.T, root, session string) []string {
	t.Helper()
	page, err := List(root, runjson.Object{}, session)
	if err != nil {
		t.Fatal(err)
	}
	var out []string
	for _, row := range page["artifacts"].([]any) { //nolint:forcetypeassert // the reply's shape
		out = append(out, row.(runjson.Object)["id"].(string)) //nolint:forcetypeassert // the reply's shape
	}
	return out
}

func TestAHandleKeepsItsSessionInTheCatalogOnly(t *testing.T) {
	root, _ := area(t)
	shot := publishBytes(t, root, "a.png", []byte("a.png"), "screenshot", "r-a.png", "sessa")
	if _, has := shot["session"]; has {
		t.Error("the public handle names its session")
	}
	id := shot["id"].(string)                                                            //nolint:forcetypeassert // the reply's shape
	stored, err := os.ReadFile(filepath.Join(root, "out", Directory, id, "handle.json")) //nolint:gosec // the test's own catalog
	if err != nil {
		t.Fatal(err)
	}
	// json.dumps(item): Python's separators and key order, so the Python module reads and writes the same store.
	format := regexp.MustCompile(`^\{"id": "` + id + `", "kind": "screenshot", "bytes": 5, "created": "\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{6})?\+00:00", "run": "r-a.png", "session": "sessa"\}$`)
	if !format.Match(stored) {
		t.Errorf("handle.json %s", stored)
	}
	if len(id) != 32 || id[12] != '4' || !strings.ContainsRune("89ab", rune(id[16])) {
		t.Errorf("not a uuid4 hex: %s", id)
	}
}

func TestASessionNeverReadsAnotherSessions(t *testing.T) {
	root, _ := area(t)
	mine := publishBytes(t, root, "a.png", []byte("a.png"), "screenshot", "r-a", "sessa")
	theirs := publishBytes(t, root, "b.png", []byte("b.png"), "screenshot", "r-b", "sessb")
	loose := publishBytes(t, root, "c.png", []byte("c.png"), "screenshot", "r-c", "")
	listed := ids(t, root, "sessa")
	if len(listed) != 2 || !contains(listed, mine["id"]) || !contains(listed, loose["id"]) {
		t.Errorf("sessa lists %v", listed)
	}
	read, err := Read(root, runjson.Object{"id": mine["id"]}, "sessa")
	if err != nil || read["data_b64"] != "YS5wbmc=" {
		t.Errorf("read %v, %v", read, err)
	}
	read, err = Read(root, runjson.Object{"id": loose["id"]}, "sessa")
	if err != nil || !bytes.Equal(runjson.Encode(read["artifact"]), runjson.Encode(loose)) {
		t.Errorf("loose %v, %v", read, err)
	}
	for _, reader := range []string{"sessa", ""} {
		_, err := Read(root, runjson.Object{"id": theirs["id"]}, reader)
		if errorCode(err) != "permission" || !strings.Contains(err.Error(), "an agent reads only its own session's") {
			t.Errorf("%q read another session's: %v", reader, err)
		}
	}
	if listed := ids(t, root, ""); len(listed) != 1 || listed[0] != loose["id"] {
		t.Errorf("no session lists %v", listed)
	}
}

func TestAHandleWrittenBeforeSessionsIsNoSessions(t *testing.T) {
	root, _ := area(t)
	publishBytes(t, root, "theirs.png", []byte("x"), "screenshot", "r", "sessb")
	old := publishBytes(t, root, "old.png", []byte("y"), "screenshot", "r", "")
	path := filepath.Join(root, "out", Directory, old["id"].(string), "handle.json") //nolint:forcetypeassert // the reply's shape
	stored, err := os.ReadFile(path)                                                 //nolint:gosec // the test's own catalog
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, regexp.MustCompile(`, "session": ""`).ReplaceAll(stored, nil), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, session := range []string{"", "sessa"} {
		if listed := ids(t, root, session); len(listed) != 1 || listed[0] != old["id"] {
			t.Errorf("%q lists %v", session, listed)
		}
	}
}

func TestACallerListsAcrossRunsAndReadsOneRangeAtATime(t *testing.T) {
	root, work := area(t)
	shot := publishBytes(t, root, "shot.png", []byte("screenshot-fixture"), "screenshot", "script-one", "")
	movie := filepath.Join(work, "movie")
	if err := os.MkdirAll(filepath.Join(movie, "sub"), 0o700); err != nil {
		t.Fatal(err)
	}
	frames := bytes.Repeat([]byte("frame\x00"), 50000)
	for name, data := range map[string][]byte{"frames.bin": frames, "frames.json": []byte(`{"frames": 120}`), "sub/empty": nil} {
		if err := os.WriteFile(filepath.Join(movie, name), data, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	take, err := Publish(root, movie, "recording", "script-two", "", MaxArtifact)
	if err != nil {
		t.Fatal(err)
	}
	if keys := strings.Join(sortedKeys(shot), ","); keys != "bytes,created,id,kind,run" || shot["run"] != "script-one" || take["run"] != "script-two" {
		t.Errorf("handles %v %v", shot, take)
	}
	size, _ := runjson.Int(take["bytes"])
	if take["kind"] != "recording" || size <= 4*MaxRange || size%recordSize != 0 {
		t.Errorf("take %v", take)
	}
	page, err := List(root, runjson.Object{"limit": json.Number("1")}, "")
	if err != nil || len(page["artifacts"].([]any)) != 1 || page["next"] != take["id"] { //nolint:forcetypeassert // the reply's shape
		t.Fatalf("page %v, %v", page, err)
	}
	rest, err := List(root, runjson.Object{"cursor": page["next"]}, "")
	if err != nil || !bytes.Equal(runjson.Encode(rest["artifacts"]), runjson.Encode([]any{shot})) || rest["next"] != nil {
		t.Errorf("rest %v, %v", rest, err)
	}
	read, err := Read(root, runjson.Object{"id": shot["id"]}, "")
	if err != nil || read["data_b64"] != base64.StdEncoding.EncodeToString([]byte("screenshot-fixture")) || read["next"] != nil {
		t.Errorf("read %v, %v", read, err)
	}
	var whole bytes.Buffer
	var offset any = json.Number("0")
	chunks := 0
	for offset != nil {
		chunk, err := Read(root, runjson.Object{"id": take["id"], "offset": offset, "length": json.Number("65536")}, "")
		if err != nil || chunk["offset"] != offset {
			t.Fatalf("chunk at %v: %v, %v", offset, chunk["offset"], err)
		}
		data, _ := base64.StdEncoding.DecodeString(chunk["data_b64"].(string)) //nolint:forcetypeassert // the reply's shape
		whole.Write(data)
		offset = chunk["next"]
		chunks++
	}
	if chunks <= 4 || int64(whole.Len()) != size {
		t.Errorf("%d chunks, %d bytes", chunks, whole.Len())
	}
	members := map[string][]byte{}
	archive := tar.NewReader(&whole)
	for {
		header, err := archive.Next()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			t.Fatal(err)
		}
		data, _ := io.ReadAll(archive)
		members[header.Name] = data
		if want := map[byte]int64{tar.TypeDir: 0o700, tar.TypeReg: 0o600}[header.Typeflag]; header.Mode != want || header.Uid != 0 || header.ModTime.Unix() != 0 {
			t.Errorf("%s: mode %o uid %d mtime %v", header.Name, header.Mode, header.Uid, header.ModTime)
		}
	}
	if !bytes.Equal(members["frames.bin"], frames) || string(members["frames.json"]) != `{"frames": 120}` || len(members) != 4 {
		t.Errorf("members %v", sortedKeys(members))
	}
	other, _ := area(t)
	if _, err := Read(other, runjson.Object{"id": shot["id"]}, ""); errorCode(err) != "not-found" {
		t.Errorf("another caller read it: %v", err)
	}
	if _, err := List(other, runjson.Object{"cursor": take["id"]}, ""); errorCode(err) != "not-found" {
		t.Errorf("another caller's cursor: %v", err)
	}
	if listed := ids(t, other, ""); len(listed) != 0 {
		t.Errorf("another caller lists %v", listed)
	}
	if _, err := Read(root, runjson.Object{"id": take["id"], "length": json.Number("65537")}, ""); errorCode(err) != "usage" {
		t.Errorf("a range past the limit: %v", err)
	}
}

func TestOptionsAreCheckedAsPythonChecksThem(t *testing.T) {
	root, _ := area(t)
	shot := publishBytes(t, root, "a", []byte("12345"), "output", "r", "")
	for _, page := range []runjson.Object{{"limit": json.Number("0")}, {"limit": json.Number("51")}, {"limit": json.Number("5.0")},
		{"limit": "5"}, {"limit": true}, {"limit": nil}, {"cursor": "nope"}, {"cursor": json.Number("1")}, {"cursor": strings.Repeat("A", 32)}} {
		if _, err := List(root, page, ""); errorCode(err) != "usage" || err.Error() != "list needs a valid cursor and limit from 1 to 50" {
			t.Errorf("%v: %v", page, err)
		}
	}
	if _, err := List(root, runjson.Object{"cursor": nil, "limit": json.Number("50")}, ""); err != nil {
		t.Errorf("a null cursor is the first page: %v", err)
	}
	usage := "range needs a nonnegative offset and length from 1 to 65536"
	for _, request := range []runjson.Object{{"offset": json.Number("-1")}, {"length": json.Number("0")}, {"offset": json.Number("1.0")},
		{"length": nil}, {"offset": false}, {"offset": json.Number("-99999999999999999999999")}} {
		request["id"] = shot["id"]
		if _, err := Read(root, request, ""); errorCode(err) != "usage" || err.Error() != usage {
			t.Errorf("%v: %v", request, err)
		}
	}
	for _, id := range []any{nil, json.Number("1"), "x", strings.ToUpper(shot["id"].(string))} { //nolint:forcetypeassert // the reply's shape
		if _, err := Read(root, runjson.Object{"id": id}, ""); errorCode(err) != "usage" || err.Error() != "expected an artifact ID" {
			t.Errorf("%v: %v", id, err)
		}
	}
	for offset, want := range map[string]string{"6": "usage", "99999999999999999999999": "usage", "5": ""} {
		read, err := Read(root, runjson.Object{"id": shot["id"], "offset": json.Number(offset)}, "")
		if errorCode(err) != want || (want == "usage" && err.Error() != "offset is past the end of this artifact") {
			t.Errorf("offset %s: %v", offset, err)
		}
		if want == "" && (read["bytes"] != json.Number("0") || read["next"] != nil || read["data_b64"] != "") {
			t.Errorf("at the end: %v", read)
		}
	}
	read, err := Read(root, runjson.Object{"id": shot["id"], "offset": json.Number("1"), "length": json.Number("2")}, "")
	if err != nil || read["data_b64"] != base64.StdEncoding.EncodeToString([]byte("23")) || read["next"] != json.Number("3") {
		t.Errorf("a middle range: %v, %v", read, err)
	}
	if _, err := Read(root, runjson.Object{"id": strings.Repeat("0", 32)}, ""); errorCode(err) != "not-found" ||
		err.Error() != "no artifact with this ID in your output area" {
		t.Errorf("an unknown ID: %v", err)
	}
}

func TestLinksAndFailedPublicationsLeaveNoReadableHandle(t *testing.T) {
	root, work := area(t)
	path := filepath.Join(work, "take")
	if err := os.Mkdir(path, 0o700); err != nil {
		t.Fatal(err)
	}
	secret := filepath.Join(t.TempDir(), "private")
	if err := os.WriteFile(secret, []byte("private"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(secret, filepath.Join(path, "alias")); err != nil {
		t.Fatal(err)
	}
	if _, err := Publish(root, path, "take", "r", "", MaxArtifact); errorCode(err) != "path" || !strings.Contains(err.Error(), "link") {
		t.Errorf("a link inside: %v", err)
	}
	if err := os.Symlink(secret, filepath.Join(work, "link")); err != nil {
		t.Fatal(err)
	}
	if _, err := Publish(root, filepath.Join(work, "link"), "take", "r", "", MaxArtifact); err == nil || !errors.Is(err, syscall.ELOOP) {
		t.Errorf("a link itself: %v", err)
	}
	fifo := filepath.Join(work, "dir")
	if err := os.Mkdir(fifo, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(filepath.Join(fifo, "pipe"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Publish(root, fifo, "take", "r", "", MaxArtifact); errorCode(err) != "path" || err.Error() != "artifact contains a special file" {
		t.Errorf("a FIFO inside: %v", err)
	}
	if _, err := Publish(root, filepath.Join(fifo, "pipe"), "take", "r", "", MaxArtifact); errorCode(err) != "path" ||
		err.Error() != "artifact must be a regular file or directory" {
		t.Errorf("a FIFO: %v", err)
	}
	big := filepath.Join(work, "big")
	if err := os.WriteFile(big, make([]byte, 1000), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Publish(root, big, "take", "r", "", 999); errorCode(err) != "budget" || err.Error() != "artifact exceeds the caller byte limit" {
		t.Errorf("over the limit: %v", err)
	}
	if _, err := Publish(root, path, "take", "r", "", 1); errorCode(err) != "path" {
		t.Errorf("a folder with a link, one byte allowed: %v", err)
	}
	if err := os.Remove(filepath.Join(path, "alias")); err != nil {
		t.Fatal(err)
	}
	if _, err := Publish(root, path, "take", "r", "", 10239); errorCode(err) != "budget" {
		t.Errorf("an empty folder's archive is one record: %v", err)
	}
	if listed := ids(t, root, ""); len(listed) != 0 {
		t.Errorf("listed %v", listed)
	}
	leftover, _ := filepath.Glob(filepath.Join(root, "out", Directory, ".publish-*"))
	if len(leftover) != 0 {
		t.Errorf("stages left %v", leftover)
	}
	if handle, err := Publish(root, path, "take", "r", "", 10240); err != nil || handle["bytes"] != json.Number("10240") {
		t.Errorf("an empty folder: %v, %v", handle, err)
	}
}

func TestOnlyTheOutputAreaIsPublishedAndTheCatalogIsNoLink(t *testing.T) {
	root, work := area(t)
	outside := filepath.Join(root, "elsewhere")
	if err := os.WriteFile(outside, []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct{ source, kind string }{{outside, "output"}, {work, "output"}, {filepath.Join(work, "a"), "movie"},
		{"out/.code/a", "output"}} {
		if _, err := Publish(root, c.source, c.kind, "r", "", MaxArtifact); errorCode(err) != "path" ||
			err.Error() != "artifact must be in the caller output area" {
			t.Errorf("%v: %v", c, err)
		}
	}
	if _, err := Publish(root, work+"/../../elsewhere", "output", "r", "", MaxArtifact); !errors.Is(err, errUnsafe) {
		t.Errorf("a parent name: %v", err)
	}
	linked, _ := area(t)
	if err := os.Symlink(t.TempDir(), filepath.Join(linked, "out", Directory)); err != nil {
		t.Fatal(err)
	}
	if _, err := List(linked, runjson.Object{}, ""); errorCode(err) != "path" || err.Error() != "artifact output area cannot be a link" {
		t.Errorf("a linked catalog: %v", err)
	}
	if _, err := Catalog("relative/root", false); errorCode(err) != "path" {
		t.Errorf("a relative root: %v", err)
	}
	fresh, err := Catalog(filepath.Join(t.TempDir(), "a", "b"), true)
	if info, statErr := os.Stat(fresh); err != nil || statErr != nil || info.Mode().Perm() != 0o700 {
		t.Errorf("made %s: %v %v", fresh, err, statErr)
	}
}

func TestABrokenHandleHidesTheCatalog(t *testing.T) {
	root, _ := area(t)
	shot := publishBytes(t, root, "a", []byte("x"), "output", "r", "")
	path := filepath.Join(root, "out", Directory, shot["id"].(string), "handle.json")                                                                  //nolint:forcetypeassert // the reply's shape
	for _, text := range []string{`{"id": "x"}`, `[]`, `{"id": "` + shot["id"].(string) + `", "kind": "movie", "bytes": 1, "created": "", "run": ""}`, //nolint:forcetypeassert // the reply's shape
		`{"id": "` + shot["id"].(string) + `", "kind": "output", "bytes": 1.0, "created": "", "run": ""}`,   //nolint:forcetypeassert // the reply's shape
		`{"id": "` + shot["id"].(string) + `", "kind": "output", "bytes": 1, "created": "", "run": ""} x`} { //nolint:forcetypeassert // the reply's shape
		if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, err := List(root, runjson.Object{}, ""); errorCode(err) != "not-found" {
			t.Errorf("%s: %v", text, err)
		}
	}
	if err := os.WriteFile(path, []byte(`{"id": "`+shot["id"].(string)+`", "kind": "output", "bytes": 1, "created": "", "run": "", "session": 5}`), 0o600); err != nil { //nolint:forcetypeassert // the reply's shape
		t.Fatal(err)
	}
	if listed := ids(t, root, "s"); len(listed) != 0 {
		t.Errorf("a session of another type is another session's: %v", listed)
	}
}

func TestPythonsJSONStrings(t *testing.T) {
	for in, want := range map[string]string{"r-1": `"r-1"`, "a\"b\\c\n\t\x01\x7f": `"a\"b\\c\n\t\u0001\u007f"`, "é😀": `"\u00e9\ud83d\ude00"`} {
		if got := pyString(in); got != want {
			t.Errorf("%q: %s, want %s", in, got, want)
		}
	}
}

// TestTheStoreIsPythonsStore publishes with each module and reads with the other: the Python CLI keeps using the store this
// package writes. A folder's archive is byte for byte what Python 3.12's tarfile writes.
func TestTheStoreIsPythonsStore(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("no python3")
	}
	tools, err := filepath.Abs(filepath.Join("..", "..", "..", "stack", "tools"))
	if err != nil || !exists(filepath.Join(tools, "frostline_artifacts.py")) {
		t.Skip("no Python module beside the Go source")
	}
	run := func(code string, args ...string) string {
		t.Helper()
		cmd := exec.CommandContext(t.Context(), python, append([]string{"-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); " + code, tools}, args...)...) // #nosec G204 -- the test's own oracle
		out, runErr := cmd.CombinedOutput()
		if runErr != nil {
			t.Fatalf("python: %v\n%s", runErr, out)
		}
		return strings.TrimSpace(string(out))
	}
	if version := run("print(sys.version_info >= (3, 12))"); version != "True" {
		t.Skip("the archive is compared with Python 3.12's tarfile")
	}
	root, work := area(t)
	tree := filepath.Join(work, "tree")
	long := strings.Repeat("n", 120)
	for _, dir := range []string{"a/b/c", long, "é"} {
		if mkErr := os.MkdirAll(filepath.Join(tree, dir), 0o700); mkErr != nil {
			t.Fatal(mkErr)
		}
	}
	for name, size := range map[string]int{"a/b/c/f": 700, long + "/x": 3, "é/ü": 10, "top": 10241, "bad\xff": 1, "empty": 0} {
		if writeErr := os.WriteFile(filepath.Join(tree, name), bytes.Repeat([]byte{'z'}, size), 0o600); writeErr != nil {
			t.Fatal(writeErr)
		}
	}
	mine, err := Publish(root, tree, "take", "go-run", "sessa", MaxArtifact)
	if err != nil {
		t.Fatal(err)
	}
	pythonID := run(`import frostline_artifacts as A; from pathlib import Path; r = Path(sys.argv[2]); `+
		`print(A.publish(r, r / "out/.code/tree", "take", "py-run", session="sessa")["id"])`, root)
	got, err := Read(root, runjson.Object{"id": pythonID, "length": json.Number("65536")}, "sessa")
	if err != nil {
		t.Fatal(err)
	}
	ours, err := Read(root, runjson.Object{"id": mine["id"], "length": json.Number("65536")}, "sessa")
	if err != nil {
		t.Fatal(err)
	}
	if got["data_b64"] != ours["data_b64"] || got["next"] != ours["next"] {
		t.Errorf("the archives differ: Go %v bytes, Python %v", ours["artifact"], got["artifact"])
	}
	listed := run(`import frostline_artifacts as A, json; from pathlib import Path; `+
		`print(json.dumps(sorted(r["run"] for r in A.list_artifacts(Path(sys.argv[2]), session="sessa")["artifacts"])))`, root)
	if listed != `["go-run", "py-run"]` {
		t.Errorf("Python lists %s", listed)
	}
}

func exists(path string) bool {
	_, err := os.Stat(path)
	return err == nil
}

func contains(list []string, v any) bool {
	for _, item := range list {
		if item == v {
			return true
		}
	}
	return false
}

func sortedKeys[V any](m map[string]V) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	for i := range keys {
		for j := i + 1; j < len(keys); j++ {
			if keys[j] < keys[i] {
				keys[i], keys[j] = keys[j], keys[i]
			}
		}
	}
	return keys
}

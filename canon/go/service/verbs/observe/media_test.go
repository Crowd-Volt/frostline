package observeverbs

import (
	"archive/tar"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// sent is what a call handed the caller as an artifact.
type sent struct {
	name string
	kind wire.ArtifactKind
	body []byte
}

type mediaCase struct {
	env     map[string]string
	device  string
	account string
	input   []byte
	owner   bool
}

// serve runs one verb through its registered handler over a world, as the service user unless the case names a member.
func (m *mediaCase) serve(t *testing.T, verbs *Verbs, verb, args string) (service.Reply, map[string]json.RawMessage, []sent) {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := service.SchemaDecoder(&cat, verb)([]byte(args))
	if err != nil {
		t.Fatalf("decode %s: %v", args, err)
	}
	var out bytes.Buffer
	var artifacts []sent
	call := &service.Request{
		Caller: service.Caller{Principal: principal.Principal{}, RunOwnerOnly: m.owner},
		Verb:   wire.VerbName(verb),
		Args:   decoded,
		Stdout: &out,
		Stderr: io.Discard,
		Reply:  wire.ReplyText,
		Output: wire.OutputJSON,
		Commit: func() error { return nil },
		Env:    m.env,
		Device: wire.DeviceID(m.device),
		Artifact: func(a wire.Artifact, f *os.File) error {
			body, rerr := io.ReadAll(f)
			artifacts = append(artifacts, sent{name: string(a.Name), kind: a.Kind, body: body})
			return rerr
		},
	}
	if m.account != "" {
		call.Principal = principal.Principal{Account: m.account, UID: 1001}
	}
	if m.input != nil {
		file, ferr := os.CreateTemp(t.TempDir(), "in-*.tar")
		if ferr != nil {
			t.Fatal(ferr)
		}
		if _, ferr = file.Write(m.input); ferr != nil {
			t.Fatal(ferr)
		}
		call.InputFile, call.InputKind = file, wire.FDInDir
	}
	reply, _ := verbs.handler(verb)(t.Context(), call)
	var body map[string]json.RawMessage
	if text := bytes.TrimSpace(out.Bytes()); len(text) > 0 {
		if err = json.Unmarshal(text, &body); err != nil {
			t.Fatalf("answer %q: %v", out.String(), err)
		}
	}
	return reply, body, artifacts
}

func mediaVerbs(w *oracleWorld, media ports.MediaOpener) *Verbs {
	clock := Clock{Now: func() time.Time { return time.Unix(0, int64(w.Now*1e9)) }}
	return &Verbs{Logs: &worldHost{w: w, alive: true, session: "ready"}, Clock: clock, Media: media}
}

func text(t *testing.T, raw json.RawMessage) string {
	t.Helper()
	var s string
	_ = json.Unmarshal(raw, &s)
	return s
}

func tarOf(t *testing.T, files map[string]string) []byte {
	t.Helper()
	var buf bytes.Buffer
	w := tar.NewWriter(&buf)
	for name, body := range files {
		if err := w.WriteHeader(&tar.Header{Name: name, Mode: 0o644, Size: int64(len(body)), Typeflag: tar.TypeReg}); err != nil {
			t.Fatal(err)
		}
		if _, err := w.Write([]byte(body)); err != nil {
			t.Fatal(err)
		}
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	return buf.Bytes()
}

func untar(t *testing.T, body []byte) map[string]string {
	t.Helper()
	out := map[string]string{}
	r := tar.NewReader(bytes.NewReader(body))
	for {
		h, err := r.Next()
		if err != nil {
			return out
		}
		data, _ := io.ReadAll(r)
		out[h.Name] = string(data)
	}
}

type fakeMedia struct {
	reply string
	sent  []string
	scale int64
}

func (f *fakeMedia) TimeScale() int64 { return max(1, f.scale) }
func (f *fakeMedia) Close()           {}
func (f *fakeMedia) Command(_ context.Context, verb, argument string, _ time.Duration) (json.RawMessage, error) {
	f.sent = append(f.sent, verb+" "+argument)
	return json.RawMessage(f.reply), nil
}
func (f *fakeMedia) opener() ports.MediaOpener {
	return func(context.Context, model.DeviceID) (ports.Media, error) { return f, nil }
}

// Many tiny entries are cheap to send and would hold every descriptor: the core holds a bounded number of them in all.
func TestFolderEntriesAreCountedInAllAndGivenBack(t *testing.T) {
	old := tarOpenLimit
	tarOpenLimit = tarOpen.Load() + 3
	defer func() { tarOpenLimit = old }()
	many := map[string]string{}
	for _, name := range []string{"a", "b", "c", "d", "e"} {
		many[name] = "x"
	}
	input, err := os.CreateTemp(t.TempDir(), "in-*.tar")
	if err != nil {
		t.Fatal(err)
	}
	if _, err = input.Write(tarOf(t, many)); err != nil {
		t.Fatal(err)
	}
	before := tarOpen.Load()
	if _, err = readTar(input, func(string) bool { return true }, 1<<20); !errors.Is(err, errTarBusy) {
		t.Fatalf("five entries over a limit of three: %v", err)
	}
	if got := tarOpen.Load(); got != before {
		t.Errorf("a refused folder left %d files counted", got-before)
	}
	delete(many, "d")
	delete(many, "e")
	if _, err = input.Seek(0, 0); err != nil {
		t.Fatal(err)
	}
	input2, _ := os.CreateTemp(t.TempDir(), "in-*.tar")
	_, _ = input2.Write(tarOf(t, many))
	files, err := readTar(input2, func(string) bool { return true }, 1<<20)
	if err != nil || tarOpen.Load() != before+3 {
		t.Fatalf("three entries: %v, counted %d", err, tarOpen.Load()-before)
	}
	files.close()
	files.close()
	if got := tarOpen.Load(); got != before {
		t.Errorf("closed twice, %d files still counted", got-before)
	}
}

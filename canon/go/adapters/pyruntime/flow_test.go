package pyruntime

import (
	"archive/tar"
	"bytes"
	"context"
	"errors"
	"frostline/ports/fake"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/ports"
)

type entry struct {
	name, body string
	link       string
	kind       byte
}

func tarOf(t *testing.T, entries ...entry) *os.File {
	t.Helper()
	var buf bytes.Buffer
	w := tar.NewWriter(&buf)
	for _, e := range entries {
		kind := e.kind
		if kind == 0 {
			kind = tar.TypeReg
		}
		head := &tar.Header{Name: e.name, Typeflag: kind, Mode: 0o777, Size: int64(len(e.body)), Linkname: e.link}
		if kind != tar.TypeReg {
			head.Size = 0
		}
		if err := w.WriteHeader(head); err != nil {
			t.Fatal(err)
		}
		if kind == tar.TypeReg {
			if _, err := w.Write([]byte(e.body)); err != nil {
				t.Fatal(err)
			}
		}
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	file, err := os.CreateTemp(t.TempDir(), "tree-*.tar")
	if err != nil {
		t.Fatal(err)
	}
	if _, err = file.Write(buf.Bytes()); err != nil {
		t.Fatal(err)
	}
	if _, err = file.Seek(0, io.SeekStart); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	return file
}

func TestFlowTreeUnpacksPlainFilesOwnerOnly(t *testing.T) {
	dest := filepath.Join(t.TempDir(), "flow")
	err := extractFlowTree(t.Context(), tarOf(t, entry{name: "sub/", kind: tar.TypeDir}, entry{name: "login.yaml", body: "appId: x"},
		entry{name: "sub/a.yaml", body: "- back"}, entry{name: "deep/er/b.yaml", body: "- back"}), dest)
	if err != nil {
		t.Fatal(err)
	}
	for name, want := range map[string]string{"login.yaml": "appId: x", "sub/a.yaml": "- back", "deep/er/b.yaml": "- back"} {
		body, readErr := os.ReadFile(filepath.Join(dest, name)) //nolint:gosec // a test folder
		if readErr != nil || string(body) != want {
			t.Errorf("%s: %q %v", name, body, readErr)
		}
		if st, statErr := os.Stat(filepath.Join(dest, name)); statErr != nil || st.Mode().Perm() != 0o600 {
			t.Errorf("%s: the archive's mode must not be taken (%v)", name, statErr)
		}
	}
	if st, statErr := os.Stat(filepath.Join(dest, "sub")); statErr != nil || st.Mode().Perm() != 0o700 {
		t.Errorf("folder mode (%v)", statErr)
	}
}

func TestFlowTreeRefusesWhatIsNotPlain(t *testing.T) {
	for name, entries := range map[string][]entry{
		"a link":             {{name: "x.yaml", kind: tar.TypeSymlink, link: "/etc/passwd"}},
		"a hard link":        {{name: "x.yaml", kind: tar.TypeLink, link: "y"}},
		"a device":           {{name: "x", kind: tar.TypeChar}},
		"a fifo":             {{name: "x", kind: tar.TypeFifo}},
		"a parent":           {{name: "../x.yaml", body: "x"}},
		"an absolute name":   {{name: "/x.yaml", body: "x"}},
		"a nested parent":    {{name: "a/../../x.yaml", body: "x"}},
		"a backslash":        {{name: `a\x.yaml`, body: "x"}},
		"the same twice":     {{name: "x.yaml", body: "1"}, {name: "x.yaml", body: "2"}},
		"a file over a dir":  {{name: "a", body: "1"}, {name: "a/b.yaml", body: "2"}},
		"too deep":           {{name: strings.Repeat("d/", flowTreeDepth) + "x.yaml", body: "x"}},
		"a dot name":         {{name: "./x.yaml", body: "x"}},
		"an empty directory": {{name: "", kind: tar.TypeDir}},
	} {
		t.Run(name, func(t *testing.T) {
			dest := filepath.Join(t.TempDir(), "flow")
			if err := extractFlowTree(t.Context(), tarOf(t, entries...), dest); !errors.Is(err, errFlowTree) {
				t.Fatalf("error %v, want %v", err, errFlowTree)
			}
			outside := filepath.Join(filepath.Dir(dest), "x.yaml")
			if _, err := os.Lstat(outside); err == nil {
				t.Fatal("a file was written outside the folder")
			}
		})
	}
}

func TestFlowTreeLimits(t *testing.T) {
	many := make([]entry, 0, flowTreeEntries+1)
	for i := 0; i <= flowTreeEntries; i++ {
		many = append(many, entry{name: "f" + strings.Repeat("x", 3) + string(rune('a'+i%26)) + "/" + itoa(i), body: ""})
	}
	if err := extractFlowTree(t.Context(), tarOf(t, many...), filepath.Join(t.TempDir(), "flow")); !errors.Is(err, errFlowTree) {
		t.Errorf("%d entries: %v", len(many), err)
	}
	if err := extractFlowTree(t.Context(), nil, filepath.Join(t.TempDir(), "flow")); !errors.Is(err, errFlowTree) {
		t.Errorf("no archive: %v", err)
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if err := extractFlowTree(ctx, tarOf(t, entry{name: "x.yaml", body: "x"}), filepath.Join(t.TempDir(), "flow")); err == nil {
		t.Error("a cancelled call unpacked")
	}
}

// A folder made as the parent of a file counts like a folder named in the archive, or one path could make thirty-one for each entry.
func TestFlowTreeCountsImplicitFolders(t *testing.T) {
	deep := strings.Repeat("d/", 30)
	var entries []entry
	for i := 0; i < flowTreeEntries/30; i++ {
		entries = append(entries, entry{name: "n" + itoa(i) + "/" + deep + "f", body: ""})
	}
	if err := extractFlowTree(t.Context(), tarOf(t, entries...), filepath.Join(t.TempDir(), "flow")); !errors.Is(err, errFlowTree) {
		t.Fatalf("%d paths of thirty folders each were unpacked: %v", len(entries), err)
	}
	if err := extractFlowTree(t.Context(), tarOf(t, entry{name: "a/b/c/x.yaml", body: "x"}, entry{name: "a/b/y.yaml", body: "y"}), filepath.Join(t.TempDir(), "flow")); err != nil {
		t.Fatalf("shared parents were refused: %v", err)
	}
}

func itoa(i int) string {
	var b []byte
	for ; i > 0; i /= 10 {
		b = append([]byte{byte('0' + i%10)}, b...)
	}
	if len(b) == 0 {
		return "0"
	}
	return string(b)
}

func TestFlowOutputIsPlainFilesOnly(t *testing.T) {
	work := t.TempDir()
	out := filepath.Join(work, "output")
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	must(os.MkdirAll(filepath.Join(out, "shots"), 0o700))
	must(os.WriteFile(filepath.Join(out, "report.json"), []byte("{}"), 0o600))
	must(os.WriteFile(filepath.Join(out, "shots", "1.png"), []byte("png"), 0o600))
	must(os.Symlink("/etc/passwd", filepath.Join(out, "link")))
	reader, size, err := packFlowOutput(t.Context(), out)
	if err != nil || reader == nil || size < 1 {
		t.Fatalf("pack: %v %v %d", reader, err, size)
	}
	defer func() { _ = reader.Close() }()
	got := map[string]string{}
	tr := tar.NewReader(reader)
	for {
		head, nextErr := tr.Next()
		if errors.Is(nextErr, io.EOF) {
			break
		}
		must(nextErr)
		if head == nil {
			t.Fatal("no header")
		}
		body, _ := io.ReadAll(tr)
		got[head.Name] = string(body)
		if head.Typeflag != tar.TypeReg && head.Typeflag != tar.TypeDir {
			t.Errorf("%s: type %c", head.Name, head.Typeflag)
		}
	}
	if got["report.json"] != "{}" || got["shots/1.png"] != "png" || len(got) != 3 {
		t.Errorf("archive holds %v", got)
	}
	if _, ok := got["link"]; ok {
		t.Error("a link went into the caller's folder")
	}
	if reader, size, err = packFlowOutput(t.Context(), filepath.Join(work, "none")); reader != nil || size != 0 || err != nil {
		t.Errorf("no output folder: %v %d %v", reader, size, err)
	}
	empty := filepath.Join(work, "empty")
	must(os.Mkdir(empty, 0o700))
	if reader, _, err = packFlowOutput(t.Context(), empty); reader != nil || err != nil {
		t.Errorf("an empty output folder is nothing to hand over: %v %v", reader, err)
	}
}

func TestFlowPictureIsTheEnginesOwnPlainFile(t *testing.T) {
	work := t.TempDir()
	if file, _, err := openFlowPicture(filepath.Join(work, "failure.png")); file != nil || err != nil {
		t.Fatalf("no picture: %v %v", file, err)
	}
	path := filepath.Join(work, "failure.png")
	if err := os.WriteFile(path, []byte("png"), 0o600); err != nil {
		t.Fatal(err)
	}
	file, size, err := openFlowPicture(path)
	if err != nil || file == nil || size != 3 {
		t.Fatalf("picture: %v %d %v", file, size, err)
	}
	_ = file.Close()
	if err = os.Remove(path); err != nil {
		t.Fatal(err)
	}
	if err = os.Symlink("/etc/passwd", path); err != nil {
		t.Fatal(err)
	}
	if file, _, err = openFlowPicture(path); file != nil {
		t.Errorf("a link was taken as the picture (%v)", err)
	}
}

// The engine runs in a private run folder that holds the caller's files and leaves what the caller asked for.
func TestFlowsRunTheEngineInARunFolder(t *testing.T) {
	r := wrapper(t, `
set -e
test "$1 $2 $3 $4 $5" = "--run-owner-only --device d1 test flow" || { echo "argv: $*" >&2; exit 90; }
test "$(cat "$FROSTLINE_CORE_IO_DIR/flow/sub/a.yaml")" = "- back"
test "$(cat "$FROSTLINE_CORE_IO_DIR/flow/login.yaml")" = "appId: x"
test "$(head -c 8 | tr -d '"')" = "TOKEN=s" || exit 91
mkdir "$FROSTLINE_CORE_IO_DIR/output"
echo '{}' > "$FROSTLINE_CORE_IO_DIR/output/report.json"
printf png > "$FROSTLINE_CORE_IO_DIR/failure.png"
echo '{"ok":false}'
exit 11`)
	made := fake.Workspace{Dir: t.TempDir()}
	flows := Flows{CLI: r, Work: &made}
	var stdout bytes.Buffer
	step := &ports.FlowStep{Stdout: &stdout, Stderr: io.Discard, Device: "d1", RunOwnerOnly: true, Output: "json", Args: []string{"flow", "/home/u/login.yaml"},
		Stdin: strings.NewReader("TOKEN=\"secret\"\n"), WantOutput: true, WantPicture: true,
		Tree: func(dst io.Writer, _ int64) (int64, error) {
			file := tarOf(t, entry{name: "login.yaml", body: "appId: x"}, entry{name: "sub/a.yaml", body: "- back"})
			return io.Copy(dst, file)
		}}
	ran, err := flows.Run(t.Context(), step)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = errors.Join(ran.Output.Close(), ran.Picture.Close()) }()
	if ran.Code != 11 || !ran.Started || ran.Output == nil || ran.Picture == nil || ran.PictureSize != 3 {
		t.Fatalf("ran %+v", ran)
	}
	if strings.TrimSpace(stdout.String()) != `{"ok":false}` {
		t.Errorf("the engine's answer %q", stdout.String())
	}
	if _, statErr := os.Stat(made.Made[0]); !errors.Is(statErr, os.ErrNotExist) {
		t.Errorf("the run folder was kept: %v", statErr)
	}
	body, _ := io.ReadAll(ran.Picture)
	if string(body) != "png" {
		t.Errorf("picture %q", body)
	}
}

func TestFlowsStopBeforeTheEngineWhenTheFolderIsBad(t *testing.T) {
	r := wrapper(t, `echo ran > "$FROSTLINE_CORE_IO_DIR/../ran"; exit 0`)
	made := fake.Workspace{Dir: t.TempDir()}
	flows := Flows{CLI: r, Work: &made}
	step := &ports.FlowStep{Stdout: io.Discard, Stderr: io.Discard, Output: "json",
		Tree: func(dst io.Writer, _ int64) (int64, error) {
			return io.Copy(dst, tarOf(t, entry{name: "../x.yaml", body: "x"}))
		}}
	ran, err := flows.Run(t.Context(), step)
	if !errors.Is(err, errFlowTree) || ran.Started {
		t.Fatalf("ran %+v err %v", ran, err)
	}
	if _, statErr := os.Stat(filepath.Join(filepath.Dir(made.Made[0]), "ran")); statErr == nil {
		t.Error("the engine ran on a refused folder")
	}
	if _, statErr := os.Stat(made.Made[0]); !errors.Is(statErr, os.ErrNotExist) {
		t.Errorf("the run folder was kept: %v", statErr)
	}
}

// Every failure of the host's part of a flow names what failed without the run folder, which is the core's private one: the folder's
// path is only in the detail (Error, for the core's log).
func TestFlowsNameWhatFailedWithoutTheRunFolder(t *testing.T) {
	good := func(dst io.Writer, _ int64) (int64, error) {
		return io.Copy(dst, tarOf(t, entry{name: "x.yaml", body: "x"}))
	}
	for name, tc := range map[string]struct {
		script string
		edit   func(*Runner, *fake.Workspace, *ports.FlowStep)
		what   string
		host   bool
	}{
		"no folder": {"exit 0", func(_ *Runner, w *fake.Workspace, _ *ports.FlowStep) {
			w.ScratchFails = errors.Join(errors.New("mkdir "+w.Dir+"/archive-1: no space left on device"), &ports.HostRefusal{Message: "/proc is mounted with hidepid"})
		}, "the flow's folder could not be made", true},
		"a bad folder": {"exit 0", func(_ *Runner, _ *fake.Workspace, s *ports.FlowStep) {
			s.Tree = func(dst io.Writer, _ int64) (int64, error) {
				return io.Copy(dst, tarOf(t, entry{name: "../x.yaml", body: "x"}))
			}
		}, errFlowTree.Error(), false},
		"no engine": {"exit 0", func(r *Runner, _ *fake.Workspace, _ *ports.FlowStep) { r.Wrapper += "-gone" },
			"the flow's engine could not be started", false},
		"a picture that is a link": {`ln -s /etc/passwd "$FROSTLINE_CORE_IO_DIR/failure.png"; exit 1`, func(_ *Runner, _ *fake.Workspace, s *ports.FlowStep) {
			s.WantPicture = true
		}, "the failure picture could not be taken", false},
	} {
		t.Run(name, func(t *testing.T) {
			r := wrapper(t, tc.script)
			made := fake.Workspace{Dir: t.TempDir()}
			step := &ports.FlowStep{Stdout: io.Discard, Stderr: io.Discard, Output: "json", Args: []string{"flow", "/f/x.yaml"}, Tree: good}
			tc.edit(r, &made, step)
			ran, err := (Flows{CLI: r, Work: &made}).Run(t.Context(), step)
			defer func() { _ = closeAll(ran.Output, ran.Picture) }()
			var named *ports.PrivateError
			if !errors.As(err, &named) || named.What != tc.what || strings.Contains(named.What, made.Dir) {
				t.Fatalf("err %v, want what failed %q without %s", err, tc.what, made.Dir)
			}
			if host := (*ports.HostRefusal)(nil); errors.As(err, &host) != tc.host {
				t.Fatalf("the box's refusal under %v: %t", err, !tc.host)
			}
		})
	}
}

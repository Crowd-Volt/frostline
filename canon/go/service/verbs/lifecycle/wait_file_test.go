package lifecycleverbs

import (
	"os"
	"strings"
	"testing"

	"frostline/ports"
)

type fakeFileWatch struct {
	look  map[string]ports.FileLook
	asked []string
}

func (f *fakeFileWatch) Look(path string) ports.FileLook {
	f.asked = append(f.asked, path)
	if l, ok := f.look[path]; ok {
		if l.Real == "" {
			l.Real = path
		}
		return l
	}
	return ports.FileLook{Real: path, Account: "svc"}
}

func fileRig(t *testing.T, files *fakeFileWatch) *waitRig {
	t.Helper()
	r := newWaitRig(t, nil, os.ErrNotExist, nil)
	r.h.Files = files
	return r
}

// A file is the core's own to look at: it is done when it exists and is not empty, and what was seen is its own words.
func TestWaitForAFileIsDoneWhenItHoldsBytes(t *testing.T) {
	t.Parallel()
	files := &fakeFileWatch{look: map[string]ports.FileLook{"/tmp/x": {Exists: true, Bytes: 12}}}
	_, obj, text := fileRig(t, files).run(t, `{"cond":["file","/tmp/x"]}`)
	seen, _ := obj["seen"].(map[string]any)
	if obj["ok"] != true || obj["for"] != "file" || obj["arg"] != "/tmp/x" || seen["exists"] != true || seen["bytes"] != 12.0 {
		t.Fatalf("%q", text)
	}
	if len(files.asked) != 1 {
		t.Fatalf("asked %v", files.asked)
	}
}

func TestWaitForAFileThatIsEmptyOrAbsentKeepsWaiting(t *testing.T) {
	t.Parallel()
	for name, look := range map[string]ports.FileLook{"empty": {Exists: true}, "absent": {}, "odd": {Errno: 20}} {
		files := &fakeFileWatch{look: map[string]ports.FileLook{"/tmp/x": look}}
		o, obj, text := fileRig(t, files).run(t, `{"cond":["file","/tmp/x"],"timeout":1}`)
		if o.Code != 5 || obj["error"] != "timeout" || len(files.asked) < 2 {
			t.Errorf("%s: %d %q asked %d", name, o.Code, text, len(files.asked))
		}
	}
}

func TestWaitForAFileTheServiceCannotReadStopsWithItsWords(t *testing.T) {
	t.Parallel()
	files := &fakeFileWatch{look: map[string]ports.FileLook{"/srv/x/y": {Denied: true, Account: "svc"}}}
	o, obj, text := fileRig(t, files).run(t, `{"cond":["file","/srv/x/y"]}`)
	if o.Code != 1 || obj["why"] != "permission" || !strings.Contains(obj["message"].(string), "cannot look at /srv/x/y as svc (permission denied)") || //nolint:forcetypeassert // a test reads the JSON it asked for
		obj["next"] != "pick a path you can read, or fix its folder: chmod a+rX /srv/x" {
		t.Fatalf("%+v %q", o, text)
	}
	files = &fakeFileWatch{look: map[string]ports.FileLook{"/srv/a b/y": {Denied: true, Account: "svc"}}}
	if _, obj, _ = fileRig(t, files).run(t, `{"cond":["file","/srv/a b/y"]}`); obj["next"] != "pick a path you can read, or fix its folder: chmod a+rX '/srv/a b'" {
		t.Fatalf("a folder with a space: %q", obj["next"])
	}
}

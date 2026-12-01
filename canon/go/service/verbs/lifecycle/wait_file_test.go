package lifecycleverbs

import (
	"context"
	"encoding/json"
	"os"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/service"
)

type fakeFileWatch struct {
	look  map[string]ports.FileLook
	trees map[string]string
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

func (f *fakeFileWatch) DeviceTrees() (map[string]string, error) { return f.trees, nil }

func fileRig(t *testing.T, files *fakeFileWatch) *waitRig {
	t.Helper()
	r := newWaitRig(t, nil, os.ErrNotExist, nil)
	r.h.Files = files
	r.h.Owners = func(context.Context) (map[string]string, error) {
		return map[string]string{"alice": "alice", "bob": "bob"}, nil
	}
	return r
}

// A file is the core's own to look at: it is done when it exists and is not empty, and what was seen is its own words.
func TestWaitForAFileIsDoneWhenItHoldsBytes(t *testing.T) {
	t.Parallel()
	files := &fakeFileWatch{look: map[string]ports.FileLook{"/tmp/x": {Exists: true, Bytes: 12}}}
	_, obj, text := fileRig(t, files).run(t, "", false, "", `{"cond":["file","/tmp/x"]}`)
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
		o, obj, text := fileRig(t, files).run(t, "", false, "", `{"cond":["file","/tmp/x"],"timeout":1}`)
		if o.Code != 5 || obj["error"] != "timeout" || len(files.asked) < 2 {
			t.Errorf("%s: %d %q asked %d", name, o.Code, text, len(files.asked))
		}
	}
}

func TestWaitForAFileTheServiceCannotReadStopsWithItsWords(t *testing.T) {
	t.Parallel()
	files := &fakeFileWatch{look: map[string]ports.FileLook{"/srv/x/y": {Denied: true, Account: "svc"}}}
	o, obj, text := fileRig(t, files).run(t, "", false, "", `{"cond":["file","/srv/x/y"]}`)
	if o.Code != 1 || obj["why"] != "permission" || !strings.Contains(obj["message"].(string), "cannot look at /srv/x/y as svc (permission denied)") || //nolint:forcetypeassert // a test reads the JSON it asked for
		obj["next"] != "pick a path you can read, or fix its folder: chmod a+rX /srv/x" {
		t.Fatalf("%+v %q", o, text)
	}
}

// A member of a shared box names only a path inside a device they own, links resolved; an admin and a box with no accounts look
// anywhere. The refusal reads nothing of the file.
func TestAMemberWaitsForAFileOnlyInsideTheirOwnDevice(t *testing.T) {
	t.Parallel()
	trees := map[string]string{"alice": "/s/devices/alice", "bob": "/s/devices/bob"}
	files := &fakeFileWatch{trees: trees, look: map[string]ports.FileLook{
		"/s/devices/alice/f": {Exists: true, Bytes: 1},
		"/s/devices/bob/f":   {Exists: true, Bytes: 1},
		"/etc/passwd":        {Exists: true, Bytes: 1},
		"link-to-bob":        {Real: "/s/devices/bob/f", Exists: true, Bytes: 1},
	}}
	for arg, ok := range map[string]bool{"/s/devices/alice/f": true, "/s/devices/bob/f": false, "/etc/passwd": false, "link-to-bob": false} {
		o, obj, text := fileRig(t, files).run(t, "alice", true, "alice", `{"cond":["file","`+arg+`"]}`)
		if ok && o.Err != nil {
			t.Errorf("%s: %+v %q", arg, o, text)
		}
		if !ok && (o.Code != 1 || obj["why"] != "denied" || !strings.Contains(obj["next"].(string), "PATH inside one of your own devices")) { //nolint:forcetypeassert // a test reads the JSON it asked for
			t.Errorf("%s: %+v %q", arg, o, text)
		}
	}
}

// A member names an absolute place only, and a Code Mode run is a member's call whoever drives it: an admin's run is held to the
// admin's own devices too.
func TestARelativePathAndAnAdminsCodeModeRunAreHeldToOwnDevices(t *testing.T) {
	t.Parallel()
	trees := map[string]string{"alice": "/s/devices/alice", "carol": "/s/devices/carol"}
	files := &fakeFileWatch{trees: trees, look: map[string]ports.FileLook{"x/y": {Exists: true, Bytes: 1}, "/etc/passwd": {Exists: true, Bytes: 1},
		"/s/devices/carol/f": {Exists: true, Bytes: 1}}}
	_, obj, _ := fileRig(t, files).run(t, "alice", true, "alice", `{"cond":["file","x/y"]}`)
	if obj["why"] != "denied" || len(files.asked) != 0 {
		t.Fatalf("a relative path of a member: %v asked %v", obj, files.asked)
	}
	rig := fileRig(t, files)
	rig.h.Facts = teamFacts{}
	rig.h.Owners = func(context.Context) (map[string]string, error) { return map[string]string{"carol": "carol"}, nil }
	call := func(arg string, codeMode bool) map[string]any {
		var out, errOut statusOut
		c := &service.Request{Caller: service.Caller{Principal: principal.Principal{Account: "carol", Role: principal.RoleMember}, Team: true, RunOwnerOnly: codeMode},
			Args: decoded(t, "wait", `{"cond":["file","`+arg+`"]}`), Device: "carol", Output: wire.OutputJSON, Stdout: &out, Stderr: &errOut}
		_, _ = rig.h.Handle(t.Context(), through(&rig.h.Reads, service.ReadHanded, c))
		var obj map[string]any
		_ = json.Unmarshal([]byte(out.String()), &obj)
		return obj
	}
	if obj := call("/etc/passwd", true); obj["why"] != "denied" {
		t.Fatalf("an admin's Code Mode run: %v", obj)
	}
	if obj := call("/s/devices/carol/f", true); obj["ok"] != true {
		t.Fatalf("an admin's Code Mode run inside their own device: %v", obj)
	}
	if obj := call("/etc/passwd", false); obj["ok"] != true {
		t.Fatalf("an admin's own call looks anywhere: %v", obj)
	}
}

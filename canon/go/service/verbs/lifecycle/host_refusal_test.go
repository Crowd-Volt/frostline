package lifecycleverbs

import (
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
)

// hostWords is the workspace adapter's refusal of a /proc mounted with hidepid: the cause and the administrator's fix.
const hostWords = "/proc is mounted hidepid=noaccess, and the dispatcher is not in its gid= group, which hides this account's device " +
	"processes from Frostline. Frostline works with /proc hidepid=invisible (what a team box mounts) or with no hidepid. Fix: on a " +
	"team box, run the kit's installer again (its team sync mounts /proc hidepid=invisible,gid=frostline-proc and writes the fstab " +
	"line); on another box, sudo mount --options-source=mtab -o remount,hidepid=invisible /proc and use hidepid=invisible on the " +
	"/proc line of /etc/fstab."

// A workspace the box's own setup refuses (ports.HostRefusal) is answered by test and device spawn in the refusal's words; any other
// staging failure keeps the verb's own words, which name no private folder.
func TestStagingAnswersTheBoxsOwnRefusalInItsWords(t *testing.T) {
	t.Parallel()
	calls := map[string]func(*testing.T, *testStage) (service.Reply, error){
		"test": func(t *testing.T, s *testStage) (service.Reply, error) {
			t.Helper()
			c, _, _ := s.request(t, `{"target":"/p/Demo.xctestrun"}`, nil)
			return s.handle.Handle(t.Context(), c)
		},
		"device spawn": func(t *testing.T, s *testStage) (service.Reply, error) {
			t.Helper()
			c, _, _ := spawnCall(t, s, `{"program":"/usr/bin/t"}`, 0, nil)
			return (Spawn{s.handle}).Handle(t.Context(), c)
		},
	}
	for verb, call := range calls {
		for name, tc := range map[string]struct {
			fails error
			want  string
		}{
			"the box's refusal": {fmt.Errorf("private caller I/O is unavailable: %w", &ports.HostRefusal{Message: hostWords}), hostWords},
			"any other":         {errors.New("private caller I/O is unavailable: /state/core-io is not the core's"), "could not stage the "},
		} {
			t.Run(verb+"/"+name, func(t *testing.T) {
				t.Parallel()
				s := newTestStage(t)
				s.handle.Work.(*fake.Workspace).ScratchFails = tc.fails //nolint:forcetypeassert // the stage's own fake
				_, err := call(t, s)
				var f *service.Failure
				if !errors.As(err, &f) || f.Code != wire.CodeDeviceFailure || !strings.HasPrefix(f.Message, tc.want) || strings.Contains(f.Message, "core-io") ||
					(f.Said().Hint == hostHint) != (tc.want == hostWords) {
					t.Fatalf("got %v (%+v), want a device failure saying %q", err, f.Said(), tc.want)
				}
			})
		}
	}
}

// record answers the box's refusal of its take's folder in the refusal's words, under the class it always used.
func TestRecordAnswersTheBoxsOwnRefusalInItsWords(t *testing.T) {
	t.Parallel()
	s := newTestStage(t)
	c, out, _ := s.request(t, `{"target":"/p/Demo.xctestrun"}`, nil)
	c.Verb = "record"
	fixed := time.Date(2026, 12, 8, 12, 0, 0, 0, time.UTC)
	take := "/tmp/take"
	r := &recordCall{Record: &Record{Reads: Reads{Now: func() time.Time { return fixed }}}, c: c, args: &schema.RecordArgs{Out: &take},
		started: fixed, echo: echoSet{}}
	r.custodyFailure(&ports.HostRefusal{Message: hostWords})
	if obj := answerOf(t, out); obj["error"] != "publication" || obj["message"] != hostWords || obj["next"] != nil || obj["hint"] != hostHint {
		t.Fatalf("answer %v", obj)
	}
}

// state push stages its source in the private root too: the box's refusal is answered in its words, any other in push's own.
func TestStatePushAnswersTheBoxsOwnRefusalInItsWords(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		fails error
		want  string
	}{
		"the box's refusal": {fmt.Errorf("make the push folder: %w", &ports.HostRefusal{Message: hostWords}), hostWords},
		"any other":         {errors.New("create private output directory: /state/core-io/push-1: no space"), "the source could not be staged"},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			h := &pushHarness{files: &fakeFiles{entries: []ports.PushEntry{{Name: "f"}}, stageErr: tc.fails}, apps: probeApps()}
			c := &service.Request{
				Caller: service.Caller{Principal: member}, Stdout: &strings.Builder{}, Output: wire.OutputJSON,
				Args: pushArgs(t, `{"app":"Probe","source":"/c/f"}`), InputFile: plistFile(t, "source"), InputKind: wire.FDInFile,
				Device: "alice",
			}
			_, err := h.handler(t).Handle(t.Context(), c)
			var f *service.Failure
			if !errors.As(err, &f) || f.Code != wire.CodeDeviceFailure || f.Message != tc.want || (f.Said().Hint == hostHint) != (tc.want == hostWords) {
				t.Fatalf("got %v, want a device failure saying %q", err, tc.want)
			}
		})
	}
}

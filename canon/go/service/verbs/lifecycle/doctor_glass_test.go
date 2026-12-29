package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"io/fs"
	"os"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/ports"
)

// runLogs is the head of each run's log by its folder.
type runLogs map[model.GuestPath]string

type runLog struct{ *bytes.Reader }

func (runLog) Close() error                     { return nil }
func (l runLog) Size() int64                    { return l.Reader.Size() }
func (runLog) Identity() (device, inode uint64) { return 1, 1 }

func (l runLogs) Open(_ context.Context, dir model.GuestPath, name string) (ports.LogFile, error) {
	text, ok := l[dir]
	if !ok || name != "stderr.log" {
		return nil, fs.ErrNotExist
	}
	return runLog{bytes.NewReader([]byte(text))}, nil
}

var _ io.ReaderAt = runLog{}

// The display draws Liquid Glass with numbers read in one build of Apple's QuartzCore. On a build nobody has read it refuses and says so in
// the run's log; doctor says it in one line, for the devices that are up, and without a word of the log itself, which the app writes too.
func TestDoctorSaysWhichDeviceHasNoGlass(t *testing.T) {
	const refuse = "frostline-glass-ca refuse: no row for this QuartzCore\n"
	session := func(id, device, state, variant string, pid int) string {
		raw, _ := json.Marshal(map[string]any{"id": id, "device": device, "state": state, "variant": variant, "app_run": "/s/launch/r/" + id,
			"prefix": "/s/dn-" + id + "/p", "t_up": 1000, "bound_end": 1300, "supervisor_pid": pid, "supervisor_t": 1099.5})
		return string(raw)
	}
	r1, r2 := model.NewGuestPath("/s/launch/r/r1"), model.NewGuestPath("/s/launch/r/r2")
	const later = "services+runtime.ios-27.3-24C64-arm64"
	for name, c := range map[string]struct {
		docs map[string]string
		logs runLogs
		saw  string
	}{
		"a build nobody has read": {map[string]string{"a": session("r1", "a", "ready", later, 4242), "b": session("r2", "b", "ready", "services", 4242)},
			runLogs{r1: "dyld: first\n" + refuse + "more\n", r2: "frostline-glass-ca installed base=0x1 glass_slot=4\n"}, "a (iOS 27.3)"},
		"its first line, on the default iOS": {map[string]string{"solo": session("r1", "", "ready", "services", 4242)}, runLogs{r1: refuse}, "solo (the default iOS)"},
		"the word inside an app's line":      {map[string]string{"a": session("r1", "a", "ready", later, 4242)}, runLogs{r1: "app: " + refuse}, ""},
		"past the head":                      {map[string]string{"a": session("r1", "a", "ready", later, 4242)}, runLogs{r1: strings.Repeat("x\n", glassHead/2) + refuse}, ""},
		"no log":                             {map[string]string{"a": session("r1", "a", "ready", later, 4242)}, runLogs{}, ""},
		"a device that ended":                {map[string]string{"a": session("r1", "a", "ended", later, 4242)}, runLogs{r1: refuse}, ""},
		"the runtime's own work":             {map[string]string{"bgcache": session("r1", "bgcache", "ready", later, 4242)}, runLogs{r1: refuse}, ""},
	} {
		t.Run(name, func(t *testing.T) {
			rec := &recorder{answers: map[string]map[string]json.RawMessage{"doctor": hostAnswer(t, "ok")}}
			reads := psReads(t, c.docs)
			reads.State, reads.Procs, reads.BgFrozen, reads.Logs = rec, nil, func() *lifecycle.BgPause { return nil }, c.logs
			var out statusOut
			if _, err := (&Doctor{Reads: reads}).Handle(t.Context(), memberCall(t, "doctor", `{}`, "alice", &out, wire.OutputJSON)); err != nil {
				t.Fatal(err)
			}
			obj := jsonOut(t, &out)
			var saw []string
			checks, _ := obj["checks"].([]any)
			for _, ch := range checks {
				if row, _ := ch.(map[string]any); row["name"] == "glass" {
					saw = append(saw, strField(row, "saw"))
					// a device on the default iOS is not sent to the default iOS
					beside := strings.Contains(c.saw, "iOS 27")
					if fix := strField(row, "fix"); row["status"] != "warn" || obj["status"] != "warn" || !strings.Contains(fix, "frostline update") ||
						strings.Contains(fix, "without --runtime") != beside {
						t.Fatalf("%v", obj)
					}
				}
			}
			if c.saw == "" && len(saw) != 0 || c.saw != "" && (len(saw) != 1 || !strings.HasPrefix(saw[0], "no Liquid Glass on "+c.saw+": ")) {
				t.Fatalf("wanted %q, got %q", c.saw, saw)
			}
		})
	}
}

// The word doctor looks for is the display's own, and each of its refusals begins with it.
func TestTheDisplayRefusesGlassInTheWordsDoctorLooksFor(t *testing.T) {
	source, err := os.ReadFile("../../../../../runtime/arm-display/glass/glass_ca.c")
	if err != nil {
		t.Skip("the runtime's sources are not beside this copy")
	}
	if n := strings.Count(string(source), `fprintf(stderr, "`+glassRefused); n != 3 || n != strings.Count(string(source), "frostline-glass-ca refuse") {
		t.Fatalf("%d refusals begin with the word", n)
	}
}

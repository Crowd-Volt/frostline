package observeverbs

import (
	"encoding/json"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/private"
	"frostline/service"
)

// `--run last` never opens a private device's run without its key: not as the newest run of the box, and not as the last session of a
// device whose word has ended while its record still names the run.
func TestTheLastRunIsNeverAPrivateDevices(t *testing.T) {
	t.Parallel()
	const key, own, run = "made-up-key-of-a-private-device-in-a-test", "run-own", "agent-20261203T000000-000000001-mine"
	for name, tc := range map[string]struct {
		device, key, want string
		ended             bool
	}{
		"from no device":                         {want: own},
		"on the device, with its key":            {device: "mine", key: key, want: run},
		"after its word ended":                   {device: "mine", ended: true},
		"after its word ended, with the old key": {device: "mine", key: key, ended: true},
	} {
		w := reviewWorld(map[string]string{"runs": "/", "runs/" + own: "/", "runs/" + own + "/run-sh.log": "own\n", "runs/" + run: "/", "runs/" + run + "/run-sh.log": "signed in as Whisper\n"})
		newest := w.World["runs/"+run]
		newest.Mtime = 2000
		w.World["runs/"+run] = newest
		host := &worldHost{w: w}
		if tc.device != "" {
			doc, err := json.Marshal(map[string]any{"id": run, "device": "mine", "state": "ended", "run": "/s/runs/" + run, "boot_id": "boot", "supervisor_pid": 7, "t_up": w.Now - 100})
			if err != nil {
				t.Fatal(err)
			}
			w.Sessions["mine"], host.session = doc, "mine"
		}
		book := private.Open(t.TempDir())
		word, err := book.Give("mine", key, time.Now())
		if err != nil || word == nil {
			t.Fatal(word, err)
		}
		if err := book.MarkRun(run, private.Mark{Device: "mine", ID: word.ID}); err != nil {
			t.Fatal(err)
		}
		if tc.ended {
			if err := book.End("mine", word.ID); err != nil {
				t.Fatal(err)
			}
		}
		c := &service.Request{Device: wire.DeviceID(tc.device)}
		c.SetKey(book, tc.key)
		v := &Verbs{Logs: host, Clock: Clock{Now: func() time.Time { return time.Unix(int64(w.Now), 0) }}}
		got, _, f := v.runCall(c, nil).runArg(t.Context(), "last")
		if got != tc.want || (f != nil) != (tc.want == "") {
			t.Errorf("%s: opens %q, want %q (%v)", name, got, tc.want, f)
		}
		if f != nil && (string(f.Fields["newest_run"]) == `"`+run+`"`) {
			t.Errorf("%s: the refusal names it", name)
		}
	}
}

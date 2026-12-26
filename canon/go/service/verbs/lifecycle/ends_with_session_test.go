package lifecycleverbs

import (
	"encoding/json"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
	agentsession "frostline/session"
)

// A device that an agent's shell starts without a name goes down after the agent's session, with its app data. The `up` that starts it says so,
// to a program and to a reader, with the way to keep one; no other `up` does.
func TestAnUpSaysThatTheDeviceEndsWithTheSession(t *testing.T) {
	anon, named := &agentsession.Record{ID: "sessa", Anon: true}, &agentsession.Record{ID: "sessa"}
	for _, tc := range []struct {
		shell           *agentsession.Record // the session whose agent's shell typed it, nil for a person's
		name, device    string
		session, reply  string
		script          bool
		says, saysOfApp bool // that the device ends, that its app data does
	}{
		{name: "an agent's shell, no name", device: "a-sessa", session: "sessa", shell: anon, says: true, saysOfApp: true},
		{name: "a script of that shell", device: "a-sessa", session: "sessa", shell: anon, script: true, says: true, saysOfApp: true},
		{name: "a session with a name keeps the data", device: "a-sessa", session: "sessa", shell: named, says: true},
		{name: "a device with a name", device: "desk", session: "sessa", shell: anon},
		{name: "another session's device", device: "a-other", session: "sessa", shell: anon},
		{name: "the device started without --device", session: "sessa", shell: anon},
		{name: "a person's shell", device: ""},
		{name: "a person's shell, a device with a name", device: "desk"},
		{name: "a person's shell that names the session", device: "a-sessa", session: "sessa"},
		{name: "a script of the session, which has its own words", device: "a-sessa", session: "sessa", script: true},
		{name: "it ran before", device: "a-sessa", session: "sessa", shell: anon, reply: `{"ok":true,"already":true,"state":"ready"}`},
		{name: "it did not start", device: "a-sessa", session: "sessa", shell: anon, reply: `{"ok":false,"error":"launch-failed","message":"no"}`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			for _, output := range []wire.OutputMode{wire.OutputJSON, wire.OutputHuman} {
				var reply ports.Report
				if tc.reply == "" {
					tc.reply = `{"ok":true,"state":"ready"}`
				}
				if err := json.Unmarshal([]byte(tc.reply), &reply); err != nil {
					t.Fatal(err)
				}
				var out strings.Builder
				h := &Up{Runtime: &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: reply}}, Sessions: runningSessions{}, Saved: &fakeSaved{stores: []appdata.Store{}}}
				c := &service.Request{Output: output, Stdout: &out, Stderr: &out, Args: upArgs(t), Device: wire.DeviceID(tc.device)}
				c.RunOwnerOnly, c.Session = tc.script, tc.session
				c.SetShell(func() *agentsession.Record { return tc.shell })
				if _, err := h.Handle(t.Context(), c); err != nil {
					t.Fatal(err)
				}
				said := out.String()
				if output == wire.OutputJSON {
					var answer map[string]any
					if err := json.Unmarshal([]byte(said), &answer); err != nil {
						t.Fatalf("%v: %s", err, said)
					}
					said = str(answer, "ends_with_session")
				}
				ends, app, way := strings.Contains(said, "ends with your agent session"), strings.Contains(said, "app data"), strings.Contains(said, "--device NAME")
				_, then, _ := strings.Cut(said, "--device NAME")
				_, then, _ = strings.Cut(then, ". ")
				tells := strings.Contains(then, "take it down or tell the person") && len(strings.Fields(strings.SplitN(then, "\n", 2)[0])) <= 12
				if ends != tc.says || way != tc.says || app != tc.saysOfApp || tells != tc.says {
					t.Errorf("%s reads %q", output, said)
				}
			}
		})
	}
}

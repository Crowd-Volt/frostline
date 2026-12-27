package lifecycleverbs

import (
	"context"
	"encoding/json"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

// fakedSession is a session store whose one record says how many fakes its launch took.
type fakedSession struct {
	runningSessions

	doc string
}

func (s fakedSession) Get(context.Context, string) ([]byte, bool, error) {
	return []byte(s.doc), s.doc != "", nil
}

// Fakes wait under a device's name, and the next `up` of that name takes them, whoever asked for them. It says so, to a program and to a reader.
func TestUpSaysThatFakesWaitedForIt(t *testing.T) {
	for _, tc := range []struct{ name, doc, reply, says string }{
		{"one", `{"id":"r1","net_fakes":1}`, `{"ok":true,"state":"ready"}`, "1 fake that waited for this start answers in the server's place: frostline net calls shows it"},
		{"three", `{"id":"r1","net_fakes":3}`, `{"ok":true,"state":"ready"}`, "3 fakes that waited for this start answer in the server's place"},
		{"none", `{"id":"r1"}`, `{"ok":true,"state":"ready"}`, ""},
		{"it ran before", `{"id":"r1","net_fakes":1}`, `{"ok":true,"already":true,"state":"ready"}`, ""},
	} {
		for _, output := range []wire.OutputMode{wire.OutputJSON, wire.OutputHuman} {
			var reply ports.Report
			if err := json.Unmarshal([]byte(tc.reply), &reply); err != nil {
				t.Fatal(err)
			}
			var out strings.Builder
			h := &Up{Runtime: &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: reply}}, Sessions: fakedSession{doc: tc.doc}, Saved: &fakeSaved{stores: []appdata.Store{}}}
			c := &service.Request{Output: output, Stdout: &out, Stderr: &out, Args: upArgs(t), Device: "desk"}
			if _, err := h.Handle(t.Context(), c); err != nil {
				t.Fatal(err)
			}
			if said := out.String(); strings.Contains(said, "waited for this start") != (tc.says != "") || !strings.Contains(said, tc.says) {
				t.Errorf("%s, %s reads %q", tc.name, output, said)
			}
		}
	}
}

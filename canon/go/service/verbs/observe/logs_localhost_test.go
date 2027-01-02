package observeverbs

import (
	"context"
	"encoding/json"
	"os"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/service"
)

// The app's "connection refused" at localhost is the device's own wall: a live read of any log says so once a port, with the command that opens
// it, and says nothing when no port was refused.
func TestLogsTellWhichPortsOfThisMachineTheAppWasRefused(t *testing.T) {
	refused := []ports.RefusedPort{{Protocol: "tcp", Port: 3000, Asked: "localhost"}, {Protocol: "tcp", Port: 8081, Asked: "address"}, {Protocol: "udp", Port: 5353, Asked: "localhost"}}
	var asked []string
	verbs := &Verbs{Refused: func(_ context.Context, unit string) []ports.RefusedPort { asked = append(asked, unit); return refused }}
	rec := parseRecord([]byte(`{"unit":"ios-linux-app-x","run":"/r"}`))
	if rec == nil {
		t.Fatal("the record of the session was not read")
	}
	reply := func(device string) *object {
		l := &logsCall{Verbs: verbs, device: device}
		return l.withRefused(t.Context(), rec, newObject().set("ok", true).set("source", "js").set("lines", []string{}))
	}
	got := reply("d1")
	if len(asked) != 1 || asked[0] != "ios-linux-app-x.service" {
		t.Fatalf("asked about %v", asked)
	}
	human := logsHuman(got)
	for _, want := range []string{"localhost:3000 and was refused: this launch has a localhost of its own", "\n    frostline --device d1 net forward 3000 --localhost\n",
		"port 8081 at this machine's own address", "net forward 8081 --localhost\n    then the app asks for localhost:8081\n", "localhost:5353 and was refused", "(udp, which no forward carries)", "\n    frostline --device d1 status\n", "start the app again with --machine-localhost"} {
		if !strings.Contains(human, want) {
			t.Errorf("a person does not read %q in\n%s", want, human)
		}
	}
	var lines []refusedPortLine
	if err := json.Unmarshal(got.values["localhost_refused"], &lines); err != nil || len(lines) != 3 || lines[0].Port != 3000 || lines[0].Next != "frostline --device d1 net forward 3000 --localhost" {
		t.Fatalf("a program reads %s (%v)", got.values["localhost_refused"], err)
	}
	if human = logsHuman(reply("solo")); !strings.Contains(human, "\n    frostline net forward 3000 --localhost\n") {
		t.Errorf("the device of no name: %s", human)
	}
	far := &logsCall{Verbs: verbs, device: "d1", c: &service.Request{Caller: service.Caller{Origin: wire.OriginServe}}}
	human = logsHuman(far.withRefused(t.Context(), rec, newObject().set("ok", true).set("source", "js").set("lines", []string{})))
	for _, want := range []string{"the server on that port is the box's", "\n    a forward opens it that is started on the box itself: net forward 3000 --localhost\n", "port 8081 at the box's own address"} {
		if !strings.Contains(human, want) || strings.Contains(human, "this machine's") {
			t.Errorf("a person at another machine does not read %q in\n%s", want, human)
		}
	}
	refused = nil
	if human = logsHuman(reply("d1")); strings.Contains(human, "localhost") {
		t.Errorf("nothing was refused, and it says %s", human)
	}
}

// Every way a live read ends carries them: with lines, with a log that is not there yet, and the bounded read of a script. A run's stored logs do not.
func TestEveryLiveReadCarriesTheRefusedPorts(t *testing.T) {
	t.Parallel()
	var w oracleWorld
	if err := json.Unmarshal(logsOracle, &w); err != nil {
		t.Fatal(err)
	}
	session := map[string]any{}
	if err := json.Unmarshal(w.Sessions["solo-ready"], &session); err != nil {
		t.Fatal(err)
	}
	session["unit"] = "ios-linux-app-x"
	raw, err := json.Marshal(session)
	if err != nil {
		t.Fatal(err)
	}
	w.Sessions["solo-ready"] = raw
	host := &worldHost{w: &w, alive: true, session: "solo-ready"}
	for args, want := range map[string]bool{
		`{}`: true, `{"native":true}`: true, `{"app_stdout":true}`: true, `{"native":true,"tail":5,"broker_window":""}`: true,
		`{"run":"r-live","launcher":true}`: false,
	} {
		for _, there := range []bool{true, false} {
			use := ports.LogHost(host)
			if !there {
				use = missingLogs{host}
			}
			_, got := servedLogsOf(t, use, &w, args, func(v *Verbs) {
				v.Refused = func(context.Context, string) []ports.RefusedPort {
					return []ports.RefusedPort{{Protocol: "tcp", Port: 3000, Asked: "localhost"}}
				}
			})
			if told := strings.Contains(string(got["localhost_refused"]), "net forward 3000 --localhost"); told != (want && string(got["ok"]) == "true") || want && string(got["ok"]) != "true" {
				t.Errorf("%s, the log is there: %t: %v", args, there, got)
			}
		}
	}
}

// An app's Logger lines are missing from its stderr because of how the phone was started: the first read says so, and how to have them. A
// launch with them, a later read, another log and a record that names no variant say nothing.
func TestTheFirstNativeReadSaysThatLoggerLinesAreOff(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		variant any
		args    string
		told    bool
	}{
		{"warm+pwkbd", `{"native":true}`, true},
		{"", `{"native":true}`, true},
		{"warm+pwkbd", `{"native":true,"tail":5,"broker_window":""}`, true},
		{"warm+applogs+pwkbd", `{"native":true}`, false},
		{"warm+applogs", `{"native":true,"tail":5,"broker_window":""}`, false},
		{"warm", `{"native":true,"cursor":0}`, false},
		{"warm", `{"native":true,"tail":5,"broker_window":"0:0:0"}`, false},
		{"warm", `{}`, false},
		{"warm", `{"app_stdout":true}`, false},
		{nil, `{"native":true}`, false},
	} {
		var w oracleWorld
		if err := json.Unmarshal(logsOracle, &w); err != nil {
			t.Fatal(err)
		}
		session := map[string]any{}
		if err := json.Unmarshal(w.Sessions["solo-ready"], &session); err != nil {
			t.Fatal(err)
		}
		delete(session, "variant")
		if c.variant != nil {
			session["variant"] = c.variant
		}
		raw, err := json.Marshal(session)
		if err != nil {
			t.Fatal(err)
		}
		w.Sessions["solo-ready"] = raw
		host := &worldHost{w: &w, alive: true, session: "solo-ready"}
		_, got := servedLogsOf(t, host, &w, c.args, func(*Verbs) {})
		if told := strings.Contains(string(got["logger"]), "frostline up APP --app-logs"); told != c.told || string(got["ok"]) != "true" {
			t.Errorf("variant %v, %s: %v", c.variant, c.args, got)
		}
	}
	human := logsHuman(newObject().set("ok", true).set("source", "native").set("lines", []string{"a line"}).set("logger", loggerOff))
	if !strings.Contains(human, "\n  the app's Logger and os_log lines are off in this launch") {
		t.Errorf("a person reads %q", human)
	}
}

// missingLogs has the sessions and none of the logs.
type missingLogs struct{ *worldHost }

func (missingLogs) Open(context.Context, model.GuestPath, string) (ports.LogFile, error) {
	return nil, os.ErrNotExist
}

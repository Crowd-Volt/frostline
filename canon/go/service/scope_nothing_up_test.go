package service

// REVIEW-1764 S3: a member with nothing up who runs `frostline key return` is told no app is running, as before, not that the
// call "needs a check Frostline cannot make yet".

import (
	"context"
	"io"
	"log/slog"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/service/authz"
)

func TestAnInputWithNothingUpSaysNoAppIsRunning(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct { //nolint:govet // the fields read in the order of the case
		name, verb, device string
		live, started      []string
		sessionsErr        error
		want               bool
	}{
		{name: "key, nothing ever started", verb: "key", want: true},
		{name: "swipe, nothing ever started", verb: "swipe", want: true},
		{name: "type, nothing ever started", verb: "type", want: true},
		{name: "a session is recorded on the default device: not ours to answer", verb: "key", started: []string{"alice"}},
		{name: "another name", verb: "key", device: "alice-9"},
		{name: "the records cannot be read", verb: "key", sessionsErr: context.DeadlineExceeded},
		{name: "not an input verb", verb: "tap"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			sessions := &scopeSessions{live: map[string][]string{"alice": tc.live}, started: tc.started, err: tc.sessionsErr}
			server := &Server{cfg: Config{Facts: scopeFacts{map[string]string{}}, Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
				Sessions: sessions, Natives: liveNatives(t, nil)}}
			verb := &Verb{Name: tc.verb, Impl: ImplGo}
			w := &wire.Call{Verb: wire.VerbName(tc.verb), Device: wire.DeviceID(tc.device), Reply: wire.ReplyText, Output: wire.OutputJSON}
			caller := authz.Caller{Team: true, Account: "alice"}
			grant, deferred, denial, refusal := server.permit(caller, verb, w, noArgs{})
			if grant.Valid() || denial != nil && tc.want || refusal != nil {
				t.Fatalf("permit: %v %v %v %v", grant.Valid(), deferred.Valid(), denial, refusal)
			}
			printed, out, ok := server.nothingRunning(t.Context(), caller, verb, w, noArgs{}, deferred)
			if ok != tc.want {
				t.Fatalf("answered %v, want %v (device %q): %s", ok, tc.want, w.Device, printed)
			}
			if !ok {
				return
			}
			// The reply's words are the input verbs' own (service/verbs/input: nothing_running_test.go pins them for a named
			// device); this stage must hand that verb the resolved device, or the reply loses the device and its next command
			// (REVIEW-1780 B1).
			for _, part := range []string{`"ok":false`, `"cmd":"` + tc.verb + `"`, `"device":"alice"`} {
				if !strings.Contains(string(printed), part) {
					t.Errorf("reply lacks %s: %s", part, printed)
				}
			}
			if out.Code == 0 {
				t.Errorf("outcome %+v", out)
			}
		})
	}
}

// Ruling 11-29: a `down` of a device that was never started says there is no session there, whatever the device is called
// (stock answered no-session, exit 3). Only a native that asks for it is answered for a named device: the input verbs keep
// their refusal for another name (TestAnInputWithNothingUpSaysNoAppIsRunning).
func TestADownOfANamedDeviceNeverStartedIsAnsweredAsNothingRunning(t *testing.T) {
	t.Parallel()
	answer := func(call *Request) Reply {
		_, _ = call.Stdout.Write([]byte(`{"ok":false,"cmd":"down","error":"no-session"}` + "\n"))
		return Reply{Code: 3}
	}
	idleHandler := func(context.Context, *Request) (Reply, error) { return Reply{}, nil }
	natives, err := NewNatives(
		Native{Name: "down", Handle: idleHandler, Repeat: Converges, Gate: GrantRequired, OnLiveDevice: true, NothingRunning: answer, NothingRunningNamed: true},
		Native{Name: "key", Handle: idleHandler, Repeat: Journaled, Gate: GrantRequired, OnLiveDevice: true, NothingRunning: answer})
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		name, verb, device string
		started            []string
		want               bool
	}{
		{name: "a named device, nothing ever started", verb: "down", device: "alice-9", want: true},
		{name: "the default device, nothing ever started", verb: "down", want: true},
		{name: "a named device with a record: the stop is the handler's", verb: "down", device: "alice-9", started: []string{"alice-9"}},
		{name: "another verb keeps its refusal for a named device", verb: "key", device: "alice-9"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			server := &Server{cfg: Config{Facts: scopeFacts{map[string]string{}}, Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
				Sessions: &scopeSessions{live: map[string][]string{}, started: tc.started}, Natives: natives}}
			verb := &Verb{Name: tc.verb, Impl: ImplGo}
			w := &wire.Call{Verb: wire.VerbName(tc.verb), Device: wire.DeviceID(tc.device), Reply: wire.ReplyText, Output: wire.OutputJSON}
			caller := authz.Caller{Team: true, Account: "alice"}
			_, deferred, _, refusal := server.permit(caller, verb, w, noArgs{})
			if refusal != nil {
				t.Fatalf("refused: %v", refusal)
			}
			printed, out, ok := server.nothingRunning(t.Context(), caller, verb, w, noArgs{}, deferred)
			if ok != tc.want {
				t.Fatalf("answered %v, want %v: %s", ok, tc.want, printed)
			}
			if ok && (out.Code != 3 || !strings.Contains(string(printed), `"no-session"`)) {
				t.Fatalf("outcome %+v %s", out, printed)
			}
		})
	}
}

// `forward` on a device nobody owns yet is answered for a device its caller may start (their own names and namespace u<uid>-NAME,
// where a client arms forwards before `up`), and refused for any other, as stock `forward` did (frostline_users.device_check).
func TestAForwardOfADeviceNeverStartedIsAnsweredOnlyForADeviceTheCallerMayStart(t *testing.T) {
	t.Parallel()
	answer := func(call *Request) Reply {
		_, _ = call.Stdout.Write([]byte(`{"ok":true,"cmd":"forward","device":"` + string(call.Device) + `"}` + "\n"))
		return Reply{}
	}
	idleHandler := func(context.Context, *Request) (Reply, error) { return Reply{}, nil }
	natives, err := NewNatives(Native{Name: "forward", Handle: idleHandler, Repeat: Converges, Gate: GrantRequired, OwnDevice: true,
		NothingRunning: answer, NothingRunningNamed: true, StartScoped: true})
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		name, device string
		want         bool
	}{
		{name: "the default device", device: "alice", want: true},
		{name: "a name in their own namespace", device: "u1001-web", want: true},
		{name: "another member's namespace", device: "u1002-web"},
		{name: "a plain name outside every namespace", device: "web-dev"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			server := &Server{cfg: Config{Facts: scopeFacts{map[string]string{}}, Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
				Sessions: &scopeSessions{live: map[string][]string{}}, Natives: natives}}
			verb := &Verb{Name: "forward", Impl: ImplGo}
			w := &wire.Call{Verb: "forward", Device: wire.DeviceID(tc.device), Reply: wire.ReplyText, Output: wire.OutputJSON}
			caller := authz.Caller{Team: true, Account: "alice"}
			_, deferred, _, refusal := server.permit(caller, verb, w, noArgs{})
			if refusal != nil {
				t.Fatalf("refused: %v", refusal)
			}
			printed, _, ok := server.nothingRunning(t.Context(), caller, verb, w, noArgs{}, deferred)
			if ok != tc.want || (ok && !strings.Contains(string(printed), `"device":"`+tc.device+`"`)) {
				t.Fatalf("answered %v, want %v: %s", ok, tc.want, printed)
			}
		})
	}
}

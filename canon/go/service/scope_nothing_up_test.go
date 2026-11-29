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
			printed, out, ok := server.nothingRunning(t.Context(), caller, verb, w, deferred)
			if ok != tc.want {
				t.Fatalf("answered %v, want %v (device %q): %s", ok, tc.want, w.Device, printed)
			}
			if !ok {
				return
			}
			for _, part := range []string{`"ok":false`, `"cmd":"` + tc.verb + `"`, `"error":"no-session"`, `"why":"never-started"`,
				`"message":"no app is running: nothing has been started on device alice"`,
				`"next":"frostline --device alice up NAME   (frostline apps lists the names)"`} {
				if !strings.Contains(string(printed), part) {
					t.Errorf("reply lacks %s: %s", part, printed)
				}
			}
			if out.Code == 0 || out.Err == nil || out.Err.Effect != wire.EffectNone {
				t.Errorf("outcome %+v %+v", out, out.Err)
			}
		})
	}
}

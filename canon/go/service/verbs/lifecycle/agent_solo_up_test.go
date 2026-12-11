package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
	agentsession "frostline/session"
)

// storeKeyedSessions keys records as the real session store does (sqlite ValidSessionKey): the session started without
// --device is at @solo and the key "" is refused. The solo session is ready while live is set.
type storeKeyedSessions struct {
	DownSessions
	live bool
}

func (s storeKeyedSessions) Get(_ context.Context, key string) ([]byte, bool, error) {
	switch {
	case key == "":
		return nil, false, errors.New(`sqlite: invalid session record: session key ""`)
	case key == soloKey && s.live:
		return []byte(`{"id":"person-1","state":"ready"}`), true, nil
	}
	return nil, false, nil
}

func (storeKeyedSessions) Changed(string) <-chan struct{} { return nil }

// SEC-2584 M1: the up handler reads the session started without --device under its store key, as every lifecycle read does.
func TestUpReadsTheSoloSessionUnderItsStoreKey(t *testing.T) {
	t.Parallel()
	h := &Up{Sessions: storeKeyedSessions{live: true}}
	if r := h.read(t.Context(), ""); r == nil || str(r.doc, "id") != "person-1" {
		t.Fatalf("the up handler did not find the solo session's record under %s: %+v", soloKey, r)
	}
}

// SEC-2584 L1, L2: an agent's up naming no device checks again, under the claims lock (the server's claim of the solo session,
// session.Started.Owned), that its session names the session started without --device, running or not, and claims nothing: no
// launch token, nothing to settle. A session that stopped naming it since custody looked is refused before any launch.
func TestAnAgentsUpOfTheSoloSessionOnlyChecksItsSessionNamesIt(t *testing.T) {
	t.Parallel()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	launch := func(live bool, claim error) (checks []string, settled int, booted bool, token, out string) {
		t.Helper()
		reply := ports.Report{"ok": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`)}
		boot := &countedBoot{launcherStub: &launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: reply}}}
		h := &Up{Runtime: boot, Sessions: storeKeyedSessions{live: live}}
		args, derr := service.NativeDecoders(&cat)["up"](json.RawMessage(`{"target":"Demo"}`))
		if derr != nil {
			t.Fatal(derr)
		}
		var text strings.Builder
		c := &service.Request{Output: wire.OutputJSON, Stdout: &text, Stderr: &strings.Builder{}, Args: args}
		c.RunOwnerOnly, c.Session = true, "sessa"
		c.SetCustody(holdingA, func(caller string, started *agentsession.Started) error {
			checks = append(checks, fmt.Sprintf("%s:%q found=%t", caller, started.Name, started.Found))
			return claim
		}, func(string, string, string) error { settled++; return nil }, nil)
		if _, herr := h.Handle(t.Context(), c); herr != nil {
			t.Fatal(herr)
		}
		return checks, settled, boot.boots > 0, boot.launch, text.String()
	}
	for _, live := range []bool{false, true} {
		if checks, settled, booted, token, out := launch(live, nil); strings.Join(checks, ",") != `sessa:"" found=false` || settled != 0 ||
			!booted || token != "" {
			t.Errorf("live %v: the up of the session its session names: checks %v settled %d booted %v token %q: %s", live, checks, settled, booted, token, out)
		}
		if checks, _, booted, _, out := launch(live, agentsession.ErrNotNamed); len(checks) != 1 || booted ||
			!strings.Contains(out, `"refused_by":"custody"`) || !strings.Contains(out, "does not name it") {
			t.Errorf("live %v: an agent session that stopped naming solo started it: checks %v booted %v: %s", live, checks, booted, out)
		}
	}
}

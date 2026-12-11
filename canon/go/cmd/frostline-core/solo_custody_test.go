package main

import (
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/api/wire"
)

// An agent's call that names "solo" gets exactly the answer the same call naming no device gets: serveCall's mapping of "solo"
// to "" opens nothing to an agent that "" does not already open. The person's unnamed session is up and ready in the box, and
// the calling agent session holds no device. The mapping happens before custody, so custody judges both calls alike.
func TestAnAgentNamingSoloGetsWhatNamingNoDeviceGets(t *testing.T) {
	g := newGateBox(t)
	agentBook(t, g)
	seedSession(t, g.owners, sqlite.SoloSession,
		[]byte(fmt.Sprintf(`{"id":"s1","boot_id":"b","state":"ready","t_up":5.0,"supervisor_pid":%d}`, os.Getpid())))
	for verb, args := range map[string]string{"look": `{}`, "tap": `{"x":10,"y":20}`} {
		t.Run(verb, func(t *testing.T) {
			answer := func(device string) string {
				before := g.spy.ranCount(verb)
				c := agentCall(verb, device, args, sessionA, wire.OriginCodeMode)
				r := g.send(t, verb, &c)
				return fmt.Sprintf("accepted %v ran %d custody-refused %v exit %s out %s err %q", r.accepted, g.spy.ranCount(verb)-before,
					custodyRefused(r), exitText(r.exit), untimed(t, r.out), r.errText)
			}
			none, solo, nobody := answer(""), answer("solo"), answer("nobody")
			if solo != none {
				t.Fatalf("%s: naming \"solo\" answered differently from naming no device:\n  \"\":     %s\n  \"solo\": %s", verb, none, solo)
			}
			t.Logf("%s:\n  \"\"/\"solo\": %s\n  \"nobody\":  %s", verb, none, nobody)
		})
	}
}

// exitText is an exit without its timings, which differ from call to call.
func exitText(e *wire.Exit) string {
	if e == nil {
		return "none"
	}
	return fmt.Sprintf("%d %q", e.Code, e.Error)
}

// untimed is a reply's lines with the "ms" field taken out of each JSON line.
func untimed(t *testing.T, out string) string {
	t.Helper()
	var lines []string
	for line := range strings.Lines(out) {
		row := map[string]any{}
		if err := json.Unmarshal([]byte(line), &row); err != nil {
			lines = append(lines, strings.TrimSpace(line)) // a line the legacy runner prints as is
			continue
		}
		delete(row, "ms")
		raw, err := json.Marshal(row)
		if err != nil {
			t.Fatal(err)
		}
		lines = append(lines, string(raw))
	}
	return strings.Join(lines, " | ")
}

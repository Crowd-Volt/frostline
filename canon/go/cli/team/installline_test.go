package team

import (
	"encoding/json"
	"regexp"
	"strings"
	"testing"
)

// The founder's ask (p-invite-short): one short line a person can read, pinned first, with only the short code secret in it.
// The -w tail is what a failed curl prints and exits with, so `| sh` never ends 0 in silence.
var installLine = regexp.MustCompile(`^curl -q -fsS --connect-timeout 20 --pinnedpubkey sha256//[A-Za-z0-9+/]{43}= -k https://box\.tail\.ts\.net:7401/i/[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}` +
	` -w '\\necho frostline not installed: check your VPN or get a new line >&2;exit 1' \| sh$`)

// lineTail ends every install line: see installLine.
const lineTail = ` -w '\necho frostline not installed: check your VPN or get a new line >&2;exit 1' | sh`

func TestInstallLineIsShortAndPinned(t *testing.T) {
	env, _, out, _ := newEnv(t, 0)
	if code := runTeam(env, true, "add", "alice", "--host", "box.tail.ts.net"); code != 0 {
		t.Fatalf("code %d: %s", code, out)
	}
	var got teamOutcome
	if err := json.Unmarshal(out.Bytes(), &got); err != nil {
		t.Fatal(err)
	}
	if !installLine.MatchString(got.Install) || len(got.Install) > 240 {
		t.Fatalf("install line (%d chars) %q", len(got.Install), got.Install)
	}
	if strings.Index(got.Install, "--pinnedpubkey") > strings.Index(got.Install, " -k ") {
		t.Fatalf("the pin must come before -k: %q", got.Install)
	}
}

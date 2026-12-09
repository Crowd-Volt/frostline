package team

import (
	"encoding/json"
	"regexp"
	"strings"
	"testing"
)

// The founder's ask (p-invite-short): one short line a person can read, pinned first, with only the short code secret in it.
var installLine = regexp.MustCompile(`^curl -q -fsS --pinnedpubkey sha256//[A-Za-z0-9+/]{43}= -k https://box\.tail\.ts\.net:7401/i/[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4} \| sh$`)

func TestInstallLineIsShortAndPinned(t *testing.T) {
	env, _, out, _ := newEnv(t, 0)
	if code := runTeam(env, true, "add", "alice", "--host", "box.tail.ts.net"); code != 0 {
		t.Fatalf("code %d: %s", code, out)
	}
	var got teamOutcome
	if err := json.Unmarshal(out.Bytes(), &got); err != nil {
		t.Fatal(err)
	}
	if !installLine.MatchString(got.Install) || len(got.Install) > 160 {
		t.Fatalf("install line (%d chars) %q", len(got.Install), got.Install)
	}
	if strings.Index(got.Install, "--pinnedpubkey") > strings.Index(got.Install, " -k ") {
		t.Fatalf("the pin must come before -k: %q", got.Install)
	}
}

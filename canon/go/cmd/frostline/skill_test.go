package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"testing"

	"frostline/cli/frontdocs"
	"frostline/schema"
)

// skillRig is a laptop with the context "box" and its own home folder.
func skillRig(t *testing.T) (r *rig, home string) {
	t.Helper()
	r, home = newRig(t, ""), t.TempDir()
	r.save(t, "box", "")
	getenv := r.app.getenv
	r.app.getenv = func(key string) string {
		if key == "HOME" {
			return home
		}
		return getenv(key)
	}
	return r, home
}

// The DJ team, 11-29: `skill --install` through a laptop context installed on the box and printed a box path.
func TestSkillInstallThroughAContextWritesOnThisMachine(t *testing.T) {
	r, home := skillRig(t)
	if code := r.run(t, "--json", "mcp", "skill", "--install"); code != 0 {
		t.Fatalf("code %d: %s %s", code, r.stdout, r.stderr)
	}
	want := filepath.Join(home, ".claude", "skills", "frostline", "SKILL.md")
	var reply struct {
		Installed, Context string
		OK                 bool
	}
	if err := json.Unmarshal(r.stdout.Bytes(), &reply); err != nil || !reply.OK || reply.Installed != want || reply.Context != "box" {
		t.Fatalf("%v %s", err, r.stdout)
	}
	got, err := os.ReadFile(want) //nolint:gosec // a path under the test's own folder
	if err != nil || string(got) != schema.AgentSkillText() || !strings.HasPrefix(string(got), "---\nname: frostline\n") {
		t.Fatalf("%v %.80q", err, got)
	}
	if r.got.n != 0 || *r.local != 0 {
		t.Fatalf("the box got %d calls and %d local fallbacks ran: nothing is installed anywhere but here", r.got.n, *r.local)
	}
}

func TestTheEmbeddedSkillIsTheShippedOne(t *testing.T) {
	shipped, err := os.ReadFile("../../../docs/agent/SKILL.md")
	if err != nil || string(shipped) != schema.AgentSkill() {
		t.Fatalf("run go run ./cmd/schemagen: %v", err)
	}
}

func TestSkillInstallDirNamesTheRealPathAndReplacesALink(t *testing.T) {
	r, _ := skillRig(t)
	work := t.TempDir()
	t.Chdir(work)
	other := filepath.Join(t.TempDir(), "other.md")
	if err := os.WriteFile(other, []byte("mine\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir("skills", 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(other, filepath.Join("skills", "SKILL.md")); err != nil {
		t.Fatal(err)
	}
	if code := r.run(t, "mcp", "skill", "--install", "--dir", "skills"); code != 0 {
		t.Fatalf("code %d: %s %s", code, r.stdout, r.stderr)
	}
	here, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	want := filepath.Join(here, "skills", "SKILL.md")
	if !strings.Contains(r.stdout.String(), "Installed "+want+" on this machine") {
		t.Fatalf("%s", r.stdout)
	}
	if got, err := os.ReadFile(want); err != nil || string(got) != schema.AgentSkillText() { //nolint:gosec // a path under the test's own folder
		t.Fatalf("%v %.80q", err, got)
	}
	if got, err := os.ReadFile(other); err != nil || string(got) != "mine\n" { //nolint:gosec // a path under the test's own folder
		t.Fatalf("the link's target was written through: %v %q", err, got)
	}
	if left, err := filepath.Glob(filepath.Join(work, "skills", ".SKILL-*")); err != nil || len(left) != 0 {
		t.Fatalf("%v %v", err, left)
	}
}

func TestSkillThroughAContextPrintsAndRefusesHere(t *testing.T) {
	r, home := skillRig(t)
	if code := r.run(t, "mcp", "skill"); code != 0 || !strings.Contains(r.stdout.String(), "frostline mcp skill --install") {
		t.Fatalf("code %d: %s", code, r.stdout)
	}
	if code := r.run(t, "mcp", "skill", "--print"); code != 0 || r.stdout.String() != schema.AgentSkillText() {
		t.Fatalf("code %d: %.80q %s", code, r.stdout, r.stderr)
	}
	if code := r.run(t, "mcp", "skill", "--help"); code != 2 || !strings.Contains(strings.ToLower(r.stdout.String()+r.stderr.String()), "usage: frostline mcp skill --install") {
		t.Fatalf("code %d: %s %s", code, r.stdout, r.stderr)
	}
	for _, args := range [][]string{{"mcp", "skill", "--dir", "d"}, {"mcp", "skill", "--install", "--print"}, {"mcp", "skill", "--install", "--bogus"}, {"mcp", "skill", "--install", "--dir="}} {
		if code := r.run(t, args...); code != 2 {
			t.Fatalf("%v: code %d: %s %s", args, code, r.stdout, r.stderr)
		}
	}
	if _, err := os.Stat(filepath.Join(home, ".claude")); !os.IsNotExist(err) {
		t.Fatalf("something was installed: %v", err)
	}
	if r.got.n != 0 {
		t.Fatalf("the box got %d calls", r.got.n)
	}
}

func TestHelpTeamAnswersOnTheBoxAndThroughAContext(t *testing.T) {
	laptop, _ := skillRig(t)
	box := newRig(t, "")
	for name, r := range map[string]*rig{"laptop": laptop, "box": box} {
		if code := r.run(t, "help", "team"); code != 0 || r.stdout.String() != frontdocs.TeamGuide || r.got.n != 0 || *r.local != 0 {
			t.Fatalf("%s: code %d, %d box calls, %d fallbacks: %s %s", name, code, r.got.n, *r.local, r.stdout, r.stderr)
		}
		var reply struct {
			Topic, Guide string
			OK           bool
		}
		if code := r.run(t, "--json", "help", "team"); code != 0 || json.Unmarshal(r.stdout.Bytes(), &reply) != nil || !reply.OK || reply.Guide != frontdocs.TeamGuide {
			t.Fatalf("%s: %s", name, r.stdout)
		}
	}
}

// help team replaced the skill's Teammate setup section: every verb it names must exist.
func TestHelpTeamNamesRealVerbs(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	local := []string{"connect", "login", "context", "team", "serve", "token", "mcp", "help", "version"} // answered by the front itself
	for _, found := range regexp.MustCompile(`frostline ([a-z][a-z-]+)`).FindAllStringSubmatch(frontdocs.TeamGuide, -1) {
		verb := found[1]
		if _, ok := catalog.Verbs[verb]; !ok && !slices.Contains(local, verb) && verb != "help" {
			t.Errorf("help team names frostline %s, which is no verb", verb)
		}
	}
	if !strings.Contains(frontdocs.TeamGuide, "frostline mcp install --device NAME") {
		t.Error("help team must name the one command that sets up a laptop's agents")
	}
}

package main

import (
	"crypto/sha256"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/https"
	"frostline/cli/frontdocs"
	"frostline/schema"
)

// A copy its owner edited after frostline wrote it is never overwritten by `mcp skill --refresh`, the command `frostline
// update` has the new front run: it is no longer a text any build wrote, so it stays byte for byte and the
// reply names it as kept. A copy that is exactly an older build's text is refreshed.
func TestRefreshNeverOverwritesAHandEditedCopy(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("refresh refuses root")
	}
	home := t.TempDir()
	edit, stale := filepath.Join(home, ".claude", skillPath), filepath.Join(home, ".codex", skillPath)
	wrote := schema.StampSkill("---\nname: frostline\ndescription: an older build's text\n---\n\nRun `frostline add APP`.\n")
	edited := wrote + "\nMy own note: always pass --device lab.\n"
	for path, text := range map[string]string{edit: edited, stale: wrote} {
		if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(text), 0o644); err != nil { //nolint:gosec // a skill file is not secret
			t.Fatal(err)
		}
	}
	app, stdout, stderr := mcpApp(t, t.TempDir(), "/bin/true", "")
	getenv := app.getenv
	app.getenv = func(key string) string {
		if key == "HOME" {
			return home
		}
		return getenv(key)
	}
	code := app.run(t.Context(), []string{"mcp", "skill", "--refresh", "--json"})
	got, _ := os.ReadFile(edit) //nolint:gosec // the test's own file
	if string(got) != edited {
		t.Fatalf("the edited copy was overwritten (exit %d): %.80q", code, got)
	}
	var reply struct {
		Version string `json:"version"`
		frontdocs.SkillReport
		OK bool `json:"ok"`
	}
	if err := json.Unmarshal(stdout.Bytes(), &reply); err != nil || code != 0 || !reply.OK || reply.Version != schema.AgentSkillVersion() ||
		len(reply.Copies) != 1 || reply.Copies[0] != stale || len(reply.Kept) != 1 || !strings.HasPrefix(reply.Kept[0], edit+" ") {
		t.Fatalf("exit %d %v: %s %s", code, err, stdout, stderr)
	}
	if got, _ := os.ReadFile(stale); string(got) != schema.AgentSkillText() { //nolint:gosec // the test's own file
		t.Fatalf("the unedited copy was not refreshed: %.80q", got)
	}
	for _, args := range [][]string{{"--refresh", "--install"}, {"--refresh", "--print"}, {"--refresh", "--dir", "x"}} {
		stdout.Reset()
		if code := app.run(t.Context(), append([]string{"mcp", "skill"}, args...)); code != 2 || !strings.Contains(stdout.String()+stderr.String(), "goes alone") {
			t.Errorf("%v: %d %s", args, code, stdout)
		}
	}
}

const skillPath = "skills/frostline/SKILL.md"

// Laptops of the team box kept the 11-29 skill through every `frostline update`: the update now has the front it installed
// run the one refresh (`mcp skill --refresh`), in the caller's environment (FROSTLINE_SKILL_REFRESH=0 included), and
// reports what it did.
func TestUpdateHasTheNewFrontRefreshTheSkill(t *testing.T) {
	home := t.TempDir()
	marker := filepath.Join(t.TempDir(), "argv")
	newFront := []byte("#!/bin/sh\nprintf '%s ' \"$@\" \"$HOME\" \"$FROSTLINE_SKILL_REFRESH\" > " + marker + "\n" +
		`printf '{"cmd":"mcp skill","skills":["/h/.claude/skills/frostline/SKILL.md"],"skills_kept":["/h/.codex/skills/frostline/SKILL.md differs"],"ok":true}\n'` + "\n")
	url, pin, _ := aKitBoxOf(t, 1, newFront)
	r, exe := laptop(t, map[string]string{"HOME": home, "FROSTLINE_SKILL_REFRESH": "0"})
	saveBox(t, r, url, pin)
	if code := r.run(t, "update", "--json"); code != 0 || readFile(exe) != string(newFront) {
		t.Fatalf("update: %d %s %s", code, r.stdout, r.stderr)
	}
	var reply struct {
		frontdocs.SkillReport
		Changed bool `json:"changed"`
	}
	if err := json.Unmarshal(r.stdout.Bytes(), &reply); err != nil || !reply.Changed || len(reply.Copies) != 1 ||
		reply.Copies[0] != "/h/.claude/skills/frostline/SKILL.md" || len(reply.Kept) != 1 {
		t.Fatalf("%v %s", err, r.stdout)
	}
	if got := readFile(marker); got != "mcp skill --refresh --json "+home+" 0 " {
		t.Fatalf("the new front ran with %q", got)
	}
	r.app.selfBuild = func() (https.Build, error) {
		return https.Build{Target: "linux-arm64", Digest: sha256.Sum256(newFront)}, nil
	}
	if err := os.Remove(marker); err != nil {
		t.Fatal(err)
	}
	if code := r.run(t, "update"); code != 0 || strings.Contains(r.stdout.String(), "agent skill") || readFile(marker) == "mcp skill --refresh --json "+home+" 0 " {
		t.Fatalf("an update that changed nothing refreshed: %d %s", code, r.stdout)
	}
}

// A new front that fails the refresh leaves the update done and says what to run, a refusal under sudo included (exit 2);
// one built before --refresh refuses that flag (exit 2, naming it), carries no newer skill, and the update says nothing of it.
func TestUpdateSaysWhenTheSkillWasNotRefreshed(t *testing.T) {
	older := `printf '{"error":"usage","message":"mcp skill takes --install [--dir DIR] or --print, not --refresh","ok":false}\n'`
	for seed, script := range map[byte]string{1: "#!/bin/sh\nexit 1\n", 2: "#!/bin/sh\n" + older + "\nexit 2\n", 3: "#!/bin/sh\nexit 2\n"} {
		url, pin, _ := aKitBoxOf(t, seed, []byte(script))
		r, _ := laptop(t, map[string]string{"HOME": t.TempDir()})
		saveBoxAs(t, r, "box", seed, url, pin, true)
		code := r.run(t, "update", "--json")
		said := strings.Contains(r.stdout.String(), `"skill_note":"the new front did not refresh the agent skill; run frostline mcp skill --refresh"`)
		if code != 0 || said != (seed != 2) || strings.Contains(r.stdout.String(), `"skills"`) {
			t.Fatalf("front %d: %d %s %s", seed, code, r.stdout, r.stderr)
		}
	}
}

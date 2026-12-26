package mcpinstall

import (
	"bytes"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	"frostline/cli/frontdocs"
	"frostline/domain/nextstep"
	"frostline/schema"
)

// skillName is where an agent reads the skill, under its config folder.
var skillName = filepath.Join("skills", serverName, "SKILL.md") //nolint:gochecknoglobals // a fixed path

// RefreshOff is the switch that keeps every refresh from writing (`FROSTLINE_SKILL_REFRESH=0`): at start, `mcp skill
// --refresh` and the one `frostline update` has its new front run.
const RefreshOff = "FROSTLINE_SKILL_REFRESH"

// RefreshSkills brings each copy of the agent skill already on this machine to the text of this build, which carries it
// (BUG-skill-copies-never-refresh: the copies stayed at the build that wrote them, and agents followed verbs since moved). It
// runs as `frostline mcp` starts, as the agent's user, and as `mcp skill --refresh`, which a client `update` has its new
// front run; so a client update, its rollback or a kit upgrade reaches the copies by the next agent session. The copies are
// the skills/frostline/SKILL.md of the folders skillCopies names. It only refreshes:
//   - a folder without the skill gets none, and a file that is not this skill (its front matter) stays;
//   - only a copy that is exactly a text some build installed (schema.IsBuildSkill) is rewritten: any other was edited by
//     its owner, or never was frostline's, and stays, named;
//   - a copy that cannot be replaced safely (a link out of its folder, a read-only or hard-linked file) stays, and is named.
//
// One file reached by two names (a linked folder) is one copy.
//
// -> the paths rewritten, and why a copy with other text was left.
func RefreshSkills(getenv func(string) string) (updated, left []string) {
	if getenv(RefreshOff) == "0" {
		return nil, nil
	}
	copies, err := skillCopies(getenv)
	if err != nil {
		return nil, nil
	}
	text := []byte(schema.AgentSkillText())
	seen := map[string]bool{}
	for _, to := range copies {
		old, err := to.read()
		if err != nil || !old.exists || !isAgentSkill(old.data) {
			continue // a copy that cannot be read is often a link to another one, which is refreshed by its own name
		}
		path := realPath(to.path())
		switch {
		case seen[path] || bytes.Equal(old.data, text):
			continue
		case !schema.IsBuildSkill(string(old.data)):
			left = append(left, path+" is not a text frostline wrote, so it is kept as edited")
		default:
			if err := old.editable(); err != nil {
				left = append(left, path+" "+err.Error())
			} else if err := apply([]write{{to: to, old: old, data: text}}, nextstep.Step{}); err != nil {
				left = append(left, path+": "+err.Error())
			} else {
				updated = append(updated, path)
			}
		}
		seen[path] = true
	}
	return updated, left
}

// realPath is path with its links resolved; a path that cannot be resolved is itself.
func realPath(path string) string {
	if resolved, err := filepath.EvalSymlinks(path); err == nil {
		return resolved
	}
	return path
}

// skillCopies is every place an agent reads this skill from: Claude Code's and Codex's folders as mcp install finds them
// (CLAUDE_CONFIG_DIR, CODEX_HOME), then ~/.claude, each ~/.claude-NAME (a CLAUDE_CONFIG_DIR a user switches to), ~/.codex,
// ~/.agents and ~/.cursor.
func skillCopies(getenv func(string) string) ([]file, error) {
	all, err := agents(getenv)
	if err != nil {
		return nil, err
	}
	var copies []file
	for _, a := range all {
		switch {
		case a.skill != nil:
			copies = append(copies, *a.skill)
		case a.name == "codex":
			copies = append(copies, file{folder: a.config.folder, name: skillName})
		}
	}
	home := getenv("HOME")
	folders := []string{".claude"}
	if entries, err := os.ReadDir(home); err == nil {
		for _, e := range entries {
			if strings.HasPrefix(e.Name(), ".claude-") {
				folders = append(folders, e.Name())
			}
		}
	}
	for _, folder := range append(folders, ".codex", ".agents", ".cursor") {
		copies = append(copies, file{folder: filepath.Join(home, folder), name: skillName})
	}
	return copies, nil
}

// Refresher is RefreshSkills for `mcp skill --refresh`.
func Refresher(getenv func(string) string) func() (updated, left []string) {
	return func() ([]string, []string) { return RefreshSkills(getenv) }
}

// RefreshAtStart is RefreshSkills as `frostline mcp` starts (on the box, or through a context on a laptop), with what it did on
// stderr: stdout is the agent's protocol. Not as root, who has no agent's copies.
func RefreshAtStart(getenv func(string) string, uid func() int, stderr io.Writer) {
	if uid != nil && uid() == 0 {
		return
	}
	updated, left := RefreshSkills(getenv)
	for _, path := range updated {
		_, _ = fmt.Fprintf(stderr, "frostline: the agent skill at %s now has this build's text\n", path)
	}
	for _, why := range left {
		_, _ = fmt.Fprintf(stderr, "frostline: the agent skill %s%s\n", why, frontdocs.ReplaceHint)
	}
}

// isAgentSkill is true for a file that is this skill in some build: its front matter names it.
func isAgentSkill(data []byte) bool {
	head, _, found := bytes.Cut(bytes.TrimPrefix(data, []byte("---\n")), []byte("\n---\n"))
	if !found || !bytes.HasPrefix(data, []byte("---\n")) {
		return false
	}
	for _, line := range bytes.Split(head, []byte("\n")) {
		if string(bytes.TrimSpace(line)) == "name: "+serverName {
			return true
		}
	}
	return false
}

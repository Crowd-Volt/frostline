package frontdocs

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	"frostline/domain/nextstep"
	"frostline/render"
	"frostline/schema"
)

// SkillUsage is the usage line of `frostline mcp skill`.
const SkillUsage = "frostline mcp skill --install [--dir DIR]   |   frostline mcp skill --refresh   |   frostline mcp skill --print"

// Refusal is a command the front refuses: what the caller reads, and what to run instead.
type Refusal struct {
	Kind    render.ClientErrorKind
	Message string
	Next    nextstep.Step
}

func (r *Refusal) Error() string { return r.Message }

func skillHelp() nextstep.Step { return nextstep.Help("mcp skill") }

// skillStep is a call of `mcp skill`, whose words only skillArguments reads (the catalog's parser knows none of them).
func skillStep(options ...string) nextstep.Step {
	return nextstep.Frostline(append([]string{"mcp", "skill"}, options...)...)
}

// getSkill is how to get the skill: into the folder where the agent reads it, or as text.
func getSkill() nextstep.Step {
	return skillStep("--install").Or(skillStep("--print")).
		Hint("--install writes it into ~/.claude/skills on this machine, --print shows it")
}

// Machine is where `frostline mcp skill` runs: the caller's own, which reaches a box through the context it names, if any.
type Machine struct {
	Out     io.Writer
	Refresh func() (updated, kept []string) // --refresh: mcpinstall.Refresher, bound by the caller (it imports this package)
	Euid    func() int                      // nil: os.Geteuid
	Home    string
	Context string
	JSON    bool
}

// Skill answers `frostline mcp skill ARGS` on the machine that asked, with or without a context: --install writes there and
// --print prints there. The text is the one this front was built with; a laptop's front is the build its box pins
// (frostline update), so it describes that box's verbs. Nothing is sent to the box.
func (m *Machine) Skill(args []string) error {
	install, show, refresh, dir, err := skillArguments(args)
	switch {
	case err != nil:
		return err
	case show && (install || dir != "" || refresh):
		return &Refusal{Kind: render.ClientUsage, Message: "--print goes alone", Next: skillHelp()}
	case refresh && (install || dir != ""):
		return &Refusal{Kind: render.ClientUsage, Message: "--refresh goes alone", Next: skillHelp()}
	case show:
		return m.say(schema.AgentSkillText())
	case refresh && m.euid() == 0:
		return &Refusal{Kind: render.ClientUsage, Message: "run frostline mcp skill --refresh as yourself, not with sudo: it refreshes your own agents' copies. Nothing was written",
			Next: skillStep("--refresh").Hint("as yourself, not with sudo")}
	case refresh:
		updated, kept := m.Refresh()
		return m.reportRefresh(SkillReport{Copies: updated, Kept: kept})
	case dir != "" && !install:
		return &Refusal{Kind: render.ClientUsage, Message: "--dir goes with --install", Next: skillStep("--install", "--dir", dir)}
	case !install:
		return m.report("")
	}
	path, err := installSkill([]byte(schema.AgentSkillText()), dir, m.Home)
	if err != nil {
		return &Refusal{Kind: render.ClientPublication, Message: "could not install the skill on this machine: " + err.Error(),
			Next: skillStep("--print").Hint("--install with --dir and a folder you can write puts it there; --print shows the text, to save it yourself")}
	}
	return m.report(path)
}

func skillArguments(args []string) (install, show, refresh bool, dir string, err error) {
	for i := 0; i < len(args); i++ {
		flag, value, inline := strings.Cut(args[i], "=")
		switch {
		case args[i] == "-h" || args[i] == "--help":
			return false, false, false, "", &Refusal{Kind: render.ClientUsage, Message: "usage: " + SkillUsage, Next: getSkill()}
		case args[i] == "--install":
			install = true
		case args[i] == "--print":
			show = true
		case args[i] == "--refresh":
			refresh = true
		case flag == "--dir" && (inline || i+1 < len(args)):
			if !inline {
				i++
				value = args[i]
			}
			if value == "" {
				return false, false, false, "", &Refusal{Kind: render.ClientUsage, Message: "--dir needs a folder", Next: skillHelp()}
			}
			dir = value
		default:
			return false, false, false, "", &Refusal{Kind: render.ClientUsage,
				Message: "mcp skill takes --install [--dir DIR], --refresh or --print, not " + args[i], Next: skillHelp()}
		}
	}
	return install, show, refresh, dir, nil
}

// installSkill writes SKILL.md into dir (default HOME/.claude/skills/frostline) and returns the file's absolute path. A new
// file is renamed over the old one, so a link left at that name is replaced and never written through.
func installSkill(text []byte, dir, home string) (string, error) {
	rest, underHome := strings.CutPrefix(dir, "~/")
	if (dir == "" || underHome) && home == "" {
		return "", errors.New("HOME is not set")
	}
	switch {
	case dir == "":
		dir = filepath.Join(home, ".claude", "skills", "frostline")
	case underHome:
		dir = filepath.Join(home, rest)
	}
	dir, err := filepath.Abs(dir)
	if err != nil {
		return "", fmt.Errorf("resolve the folder: %w", err)
	}
	if err = os.MkdirAll(dir, 0o750); err != nil {
		return "", fmt.Errorf("make the folder: %w", err)
	}
	file, err := os.CreateTemp(dir, ".SKILL-*.md")
	if err != nil {
		return "", fmt.Errorf("write in the folder: %w", err)
	}
	defer func() { _ = os.Remove(file.Name()) }() // gone already once renamed
	_, err = file.Write(text)
	err = errors.Join(err, file.Chmod(0o644), file.Close())
	path := filepath.Join(dir, "SKILL.md")
	if err == nil {
		err = os.Rename(file.Name(), path)
	}
	if err != nil {
		return "", fmt.Errorf("write %s: %w", path, err)
	}
	return path, nil
}

// report names where the skill was installed on this machine or, for bare `skill`, how to get it.
func (m *Machine) report(installed string) error {
	var next nextstep.Said
	if installed == "" {
		next = getSkill().Said("")
	}
	if m.JSON {
		err := json.NewEncoder(m.Out).Encode(struct {
			Command   string `json:"cmd"`
			Context   string `json:"context,omitempty"`
			Installed string `json:"installed,omitempty"`
			nextstep.Said
			OK bool `json:"ok"`
		}{"mcp skill", m.Context, installed, next, true})
		if err != nil {
			return fmt.Errorf("print the result: %w", err)
		}
		return nil
	}
	if installed != "" {
		return m.say("Installed " + installed + " on this machine\n")
	}
	lines := strings.Join(next.Lines(), "\n") + "\n"
	if m.Context == "" {
		return m.say("This front carries the agent skill.\n" + lines)
	}
	return m.say("This front carries the agent skill for the box in context " + m.Context + ".\n" + lines)
}

func (m *Machine) say(text string) error {
	if _, err := io.WriteString(m.Out, text); err != nil {
		return fmt.Errorf("print: %w", err)
	}
	return nil
}

// ReplaceHint follows a copy a refresh kept: what puts this build's text there anyway.
const ReplaceHint = "; to replace it with this build's text: frostline mcp skill --install --dir ITS_FOLDER"

func (m *Machine) euid() int {
	if m.Euid != nil {
		return m.Euid()
	}
	return os.Geteuid()
}

// SkillReport is what a refresh did to this machine's installed copies of the skill: `mcp skill --refresh`, and the update
// that had its new front run it (Note: why it did not).
type SkillReport struct {
	Note   string   `json:"skill_note,omitempty"`
	Copies []string `json:"skills,omitempty"`      // rewritten to this build's text
	Kept   []string `json:"skills_kept,omitempty"` // left, each with why: edited by its owner, or not safe to replace
}

// Human is the report's lines, each after a newline.
func (r *SkillReport) Human() string {
	var out strings.Builder
	for _, path := range r.Copies {
		out.WriteString("\nrefreshed the agent skill at " + path)
	}
	for _, why := range r.Kept {
		out.WriteString("\nthe agent skill " + why + ReplaceHint)
	}
	if r.Note != "" {
		out.WriteString("\n" + r.Note)
	}
	return out.String()
}

func (m *Machine) reportRefresh(done SkillReport) error {
	if m.JSON {
		err := json.NewEncoder(m.Out).Encode(struct {
			Command string `json:"cmd"`
			Version string `json:"version"`
			SkillReport
			OK bool `json:"ok"`
		}{"mcp skill", schema.AgentSkillVersion(), done, true})
		if err != nil {
			return fmt.Errorf("print the result: %w", err)
		}
		return nil
	}
	return m.say(strings.TrimPrefix(done.Human()+"\n", "\n") + "Skill version " + schema.AgentSkillVersion() + "\n")
}

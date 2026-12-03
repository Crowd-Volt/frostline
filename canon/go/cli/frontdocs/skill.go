package frontdocs

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"

	"frostline/render"
	"frostline/schema"
)

// SkillUsage is the usage line of `frostline mcp skill`.
const SkillUsage = "frostline mcp skill --install [--dir DIR]   |   frostline mcp skill --print"

// Refusal is a command the front refuses: what the caller reads, and what to run instead.
type Refusal struct {
	Kind          render.ClientErrorKind
	Message, Next string
}

func (r *Refusal) Error() string { return r.Message }

// Machine is where `frostline mcp skill` runs: the caller's own, which reaches a box through the context it names, if any.
type Machine struct {
	Out     io.Writer
	Home    string
	Context string
	JSON    bool
}

// Skill answers `frostline mcp skill ARGS` on the machine that asked, with or without a context: --install writes there and
// --print prints there. The text is the one this front was built with; a laptop's front is the build its box pins
// (frostline update), so it describes that box's verbs. Nothing is sent to the box.
func (m *Machine) Skill(args []string) error {
	install, show, dir, err := skillArguments(args)
	switch {
	case err != nil:
		return err
	case show && (install || dir != ""):
		return &Refusal{Kind: render.ClientUsage, Message: "--print goes alone", Next: SkillUsage}
	case show:
		return m.say(schema.AgentSkill())
	case dir != "" && !install:
		return &Refusal{Kind: render.ClientUsage, Message: "--dir goes with --install", Next: "frostline mcp skill --install --dir " + dir}
	case !install:
		return m.report("")
	}
	path, err := installSkill([]byte(schema.AgentSkill()), dir, m.Home)
	if err != nil {
		return &Refusal{Kind: render.ClientPublication, Message: "could not install the skill on this machine: " + err.Error(),
			Next: "frostline mcp skill --install --dir A_WRITABLE_DIR"}
	}
	return m.report(path)
}

func skillArguments(args []string) (install, show bool, dir string, err error) {
	for i := 0; i < len(args); i++ {
		flag, value, inline := strings.Cut(args[i], "=")
		switch {
		case args[i] == "-h" || args[i] == "--help":
			return false, false, "", &Refusal{Kind: render.ClientUsage, Message: "usage: " + SkillUsage, Next: "frostline mcp skill --install"}
		case args[i] == "--install":
			install = true
		case args[i] == "--print":
			show = true
		case flag == "--dir" && (inline || i+1 < len(args)):
			if !inline {
				i++
				value = args[i]
			}
			if value == "" {
				return false, false, "", &Refusal{Kind: render.ClientUsage, Message: "--dir needs a folder", Next: SkillUsage}
			}
			dir = value
		default:
			return false, false, "", &Refusal{Kind: render.ClientUsage, Message: "mcp skill takes --install [--dir DIR] or --print, not " + args[i], Next: SkillUsage}
		}
	}
	return install, show, dir, nil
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
	next := ""
	if installed == "" {
		next = "frostline mcp skill --install   (into ~/.claude/skills/frostline on this machine) or frostline mcp skill --print"
	}
	if m.JSON {
		err := json.NewEncoder(m.Out).Encode(struct {
			Command   string `json:"cmd"`
			Context   string `json:"context,omitempty"`
			Installed string `json:"installed,omitempty"`
			Next      string `json:"next,omitempty"`
			OK        bool   `json:"ok"`
		}{"mcp skill", m.Context, installed, next, true})
		if err != nil {
			return fmt.Errorf("print the result: %w", err)
		}
		return nil
	}
	if installed != "" {
		return m.say("Installed " + installed + " on this machine\n")
	}
	if m.Context == "" {
		return m.say("This front carries the agent skill.\n  Next:  " + next + "\n")
	}
	return m.say("This front carries the agent skill for the box in context " + m.Context + ".\n  Next:  " + next + "\n")
}

func (m *Machine) say(text string) error {
	if _, err := io.WriteString(m.Out, text); err != nil {
		return fmt.Errorf("print: %w", err)
	}
	return nil
}

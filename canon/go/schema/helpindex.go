package schema

import (
	_ "embed"
	"encoding/json"
	"sync"
)

// HelpGroup is one titled group of commands in the top help.
type HelpGroup struct {
	Title string
	Verbs []string
}

// HelpIndexData is help_index.json, beside this file: the short line of every command and the top help's groups, the one
// place a command's human summary is written (help --json adds them as `short`).
type HelpIndexData struct {
	Summaries   map[string]string
	SeeAlso     map[string][]string `json:"see_also"`
	Flags       map[string]string   // "VERB --flag" (or "VERB name" for an argument): the human line; --help-all shows the full text
	Title       string
	LaptopGroup HelpGroup `json:"laptop_group"`
	Start       HelpGroup // the newcomer's commands: the only group `frostline --help` shows (help --all shows Groups)
	Groups      []HelpGroup
	Try         []string // `frostline --help` opens with these examples ("COMMAND  (remark)")
	More        []string
	Guides      []string // topics the CLI answers with a guide (frostline_skill.GUIDE_TOPICS): `help NAME` is not the verb's page
}

//go:embed help_index.json
var helpIndexJSON string

var helpIndex = sync.OnceValue(func() *HelpIndexData {
	// TestHelpIndexParses holds the file whole; a page without the index still renders (no groups, no short lines), so a
	// bad file cannot stop the CLI.
	var index HelpIndexData
	if json.Unmarshal([]byte(helpIndexJSON), &index) != nil {
		return &HelpIndexData{}
	}
	return &index
})

// HelpIndex is the parsed help_index.json embedded in this binary.
func HelpIndex() *HelpIndexData { return helpIndex() }

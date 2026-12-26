package refusal

import (
	"encoding/json"
	"fmt"
	"io"
	"slices"
	"strings"
	"sync"

	"frostline/codemode"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/render"
	"frostline/schema"
)

// Renamed is the answer to an old name (removed_verbs.json): what it is now, the caller's own command rewritten, and the old
// flags that have no successor. Use is "" for a name with no successor.
type Renamed struct {
	Old     string
	Use     string
	Message string
	Next    nextstep.Step
	Dropped []string
}

type removedRow struct {
	Use     *string    `json:"use"`
	Rewrite *rewriting `json:"rewrite"`
	Note    string     `json:"note"`
}

type rewriting struct {
	Flags   map[string]json.RawMessage `json:"flags"`
	Default map[string]string          `json:"default"`
	Pos     []string                   `json:"pos"`
	Add     []string                   `json:"add"`
	Valued  []string                   `json:"valued"`
}

type removedTable struct {
	Verbs    map[string]removedRow `json:"verbs"`
	CodeMode map[string]*string    `json:"code_mode"`
	FL       map[string]string     `json:"fl"`
}

var loadTable = sync.OnceValue(func() *removedTable {
	var table removedTable
	if err := json.Unmarshal(schema.RemovedNames(), &table); err != nil {
		return &removedTable{}
	}
	return &table
})

// secretFlags make a command's positional words secret: their values never echo into the rewritten command.
var secretFlags = []string{"--secret"}

// placeholder reports whether a key word stands for any positional word (`doctor RUN`, `test PROJECT`).
func placeholder(word string) bool {
	return word != "" && strings.ToUpper(word) == word && strings.Trim(word, "ABCDEFGHIJKLMNOPQRSTUVWXYZ") == ""
}

// couldBeOld reports whether the command can match a key of the table: the generated key list is read line by line, so the
// call of a current verb (the common one) is cleared with no allocation and the table is never parsed.
func couldBeOld(own []string) bool {
	if schema.RemovedVerbKeys() == "" {
		return true // no key list: parse the table rather than miss an old name
	}
	for keys := schema.RemovedVerbKeys(); keys != ""; {
		var key string
		key, keys, _ = strings.Cut(keys, "\n")
		verb, rest, more := strings.Cut(key, " ")
		if verb != own[0] {
			continue
		}
		if !more {
			return true
		}
		if !strings.HasPrefix(rest, "-") {
			if placeholder(rest) || len(own) > 1 && own[1] == rest {
				return true
			}
			continue
		}
		for _, token := range own[1:] {
			if flag, _, _ := strings.Cut(token, "="); flag == rest {
				return true
			}
		}
	}
	return false
}

// Rename answers argv when it names an old word: a removed verb or path, a removed flag of a verb, or an old positional form.
// known reports whether a path (words joined by spaces) is an operation of this catalog; a placeholder key matches only a word
// that is not one. It returns nil for a command that is not old.
func Rename(argv []string, known func(string) bool) *Renamed {
	if len(argv) == 0 {
		return nil
	}
	own := argv
	if end := slices.Index(own, "--"); end >= 0 {
		own = own[:end]
	}
	if len(own) == 0 || strings.HasPrefix(own[0], "-") {
		return nil
	}
	var tail []string // what follows `--`: the app's words, kept as they are
	if len(own) < len(argv) {
		tail = argv[len(own):]
	}
	if !couldBeOld(own) {
		return nil // the common call: no old name starts with this word, and the table is never parsed
	}
	table := loadTable()
	if known == nil {
		known = func(string) bool { return false }
	}
	// The longest word key first: `snapshot save` before `snapshot`; then a placeholder; then the flag keys of the verb.
	var key string
	var row removedRow
	words := 1
	if len(own) > 1 && !strings.HasPrefix(own[1], "-") {
		if r, ok := table.Verbs[own[0]+" "+own[1]]; ok {
			key, row, words = own[0]+" "+own[1], r, 2
		}
	}
	if key == "" {
		if r, ok := table.Verbs[own[0]]; ok {
			key, row = own[0], r
		}
	}
	if key == "" && len(own) > 1 && !strings.HasPrefix(own[1], "-") && !known(own[0]+" "+own[1]) {
		for k, r := range table.Verbs {
			verb, rest, ok := strings.Cut(k, " ")
			if ok && verb == own[0] && placeholder(rest) {
				key, row = k, r
				break
			}
		}
	}
	if key != "" {
		return rename(key, row, own[0], own[words:], tail)
	}
	// Flag keys: every removed flag of this verb the caller passed, merged into one rewrite.
	merged := &rewriting{Flags: map[string]json.RawMessage{}, Default: map[string]string{}}
	var first string
	var use *string
	for _, token := range own[1:] {
		flag, _, _ := strings.Cut(token, "=")
		k := own[0] + " " + flag
		r, ok := table.Verbs[k]
		if !ok || !strings.HasPrefix(flag, "-") {
			continue
		}
		if first == "" {
			first, use = k, r.Use
		}
		if r.Rewrite == nil {
			return rename(k, r, own[0], own[1:], tail)
		}
		for f, v := range r.Rewrite.Flags {
			merged.Flags[f] = v
		}
		merged.Valued = append(merged.Valued, r.Rewrite.Valued...)
	}
	if first == "" {
		return nil
	}
	answer := rename(first, removedRow{Use: use, Rewrite: merged}, own[0], own[1:], tail)
	if len(answer.Dropped) == 0 && answer.Use == own[0] {
		flags := make([]string, 0, len(merged.Flags))
		for f := range merged.Flags {
			if slices.ContainsFunc(own[1:], func(t string) bool { return t == f || strings.HasPrefix(t, f+"=") }) {
				flags = append(flags, f)
			}
		}
		slices.Sort(flags)
		answer.Old = own[0] + " " + strings.Join(flags, " ")
		answer.Message = strings.Join(flags, ", ") + " of " + own[0] + " changed"
	}
	return answer
}

func rename(key string, row removedRow, verb string, args, tail []string) *Renamed {
	answer := &Renamed{Old: key}
	old := key
	if strings.Contains(key, " -") || placeholder(strings.TrimPrefix(key, verb+" ")) {
		old = verb
	}
	if row.Use == nil || *row.Use == "" {
		if strings.Contains(key, " -") {
			old = key // a removed flag of a verb that stays: name the flag, not the verb
		}
		answer.Next = nextstep.Frostline("help")
		rest, removedNote := strings.CutPrefix(row.Note, "removed: ")
		switch {
		case row.Note == "":
			answer.Message = old + " was removed"
		case removedNote || row.Note == "removed with no successor":
			answer.Message = old + " was removed. " + rest
		default:
			answer.Message = row.Note // a name removed before successors were recorded: its line says what to run
		}
		return answer
	}
	use := *row.Use
	answer.Use = use
	answer.Message = old + " is now " + use
	if row.Note != "" {
		answer.Message += ". " + row.Note
	}
	if row.Rewrite == nil {
		answer.Next = nextstep.Help(use)
		return answer
	}
	words, dropped := rewrite(row.Rewrite, args)
	words = append(words, tail...)
	answer.Dropped = dropped
	if len(dropped) > 0 {
		answer.Next = nextstep.Help(use)
		return answer
	}
	if slices.ContainsFunc(args, func(t string) bool { return slices.Contains(secretFlags, t) }) {
		answer.Next = nextstep.Help(use).Hint("the call is now: " + use + withoutSecrets(words, row.Rewrite) + ", with your secret in the place of \u2026")
		return answer
	}
	answer.Next = nextstep.Frostline(append(strings.Fields(use), words...)...)
	return answer
}

// rewrite maps the old arguments to the new command's words, and names the old flags that have no successor.
func rewrite(rw *rewriting, args []string) ([]string, []string) {
	var out, positional, dropped []string
	given := map[string]bool{}
	for i := 0; i < len(args); i++ {
		token := args[i]
		if !strings.HasPrefix(token, "-") || token == "-" {
			positional = append(positional, token)
			continue
		}
		flag, value, inline := strings.Cut(token, "=")
		takes := slices.Contains(rw.Valued, flag) || slices.Contains(rw.Pos, flag) // a flag that a word becomes now has a value: `screenshot --out FILE`
		if takes && !inline && i+1 < len(args) {
			value, inline = args[i+1], true
			i++
		}
		target, mapped := rw.Flags[flag]
		switch {
		case !mapped:
			out = appendFlag(out, flag, value, inline)
			given[flag] = true
		case string(target) == "null":
			dropped = append(dropped, flag+" was removed")
		default:
			var name string
			var list []string
			if json.Unmarshal(target, &name) == nil {
				if name != "" {
					out = appendFlag(out, name, value, inline)
					given[name] = true
				}
			} else if json.Unmarshal(target, &list) == nil {
				out = append(out, list...)
			}
		}
	}
	var words []string
	words = append(words, rw.Add...)
	for i, word := range positional {
		if i < len(rw.Pos) && rw.Pos[i] != "" {
			words = append(words, rw.Pos[i], word)
			given[rw.Pos[i]] = true
		} else {
			words = append(words, word)
		}
	}
	words = append(words, out...)
	defaults := make([]string, 0, len(rw.Default))
	for flag := range rw.Default {
		defaults = append(defaults, flag)
	}
	slices.Sort(defaults)
	for _, flag := range defaults {
		if !given[flag] {
			words = append(words, flag, rw.Default[flag])
		}
	}
	return words, dropped
}

func appendFlag(out []string, flag, value string, has bool) []string {
	if has {
		return append(out, flag, value)
	}
	return append(out, flag)
}

// withoutSecrets is the words as a shell reads them, with an ellipsis for every positional value: one of them is the secret.
func withoutSecrets(words []string, rw *rewriting) string {
	var b strings.Builder
	afterValued := false
	for _, word := range words {
		b.WriteByte(' ')
		isFlag := strings.HasPrefix(word, "-") && word != "-"
		if !isFlag && !afterValued && !slices.Contains(rw.Add, word) {
			b.WriteString("…")
		} else {
			b.WriteString(observe.ShellQuote(word))
		}
		afterValued = isFlag
	}
	return b.String()
}

// CodeModeRename is the TypeError text for an old Code Mode name (`state.pushFile`, `tapLabel`, `fl.wait_until`), or "".
func CodeModeRename(path string) (string, bool) {
	table := loadTable()
	if helper, ok := strings.CutPrefix(path, "fl."); ok {
		if now, found := table.FL[helper]; found {
			return now, true
		}
		return "", false
	}
	now, ok := table.CodeMode[path]
	if !ok {
		return "", false
	}
	if now == nil {
		return "", true
	}
	return *now, true
}

// Write answers an old name (removed_verbs.json) with exit 2 before anything runs: the new path, the caller's command
// rewritten for the device of the call, the Code Mode form and its signature when the path is on the agent surface, and the old flags with no
// successor.
func (renamed *Renamed) Write(stdout, stderr io.Writer, verb, device string, asJSON bool) int {
	code := "renamed"
	if renamed.Use == "" {
		code = "removed"
	}
	said := renamed.Next.Said(device)
	_, _ = fmt.Fprintf(stderr, "frostline: %s. Run: %s\n", renamed.Message, said.Next)
	if said.Hint != "" {
		_, _ = fmt.Fprintf(stderr, "  Hint:  %s\n", said.Hint)
	}
	for _, line := range renamed.Dropped {
		_, _ = fmt.Fprintf(stderr, "  %s\n", line)
	}
	if !asJSON {
		return 2
	}
	reply := struct {
		Command   string   `json:"cmd"`
		Error     string   `json:"error"`
		Code      string   `json:"code"`
		Message   string   `json:"message"`
		Next      string   `json:"next"`
		Hint      string   `json:"hint,omitempty"`
		Use       string   `json:"use,omitempty"`
		CodeMode  string   `json:"code_mode,omitempty"`
		Signature string   `json:"signature,omitempty"`
		Dropped   []string `json:"dropped,omitempty"`
		Exit      int      `json:"exit"`
		OK        bool     `json:"ok"`
	}{Command: verb, Error: string(render.ClientRemoved), Code: code, Message: renamed.Message, Next: said.Next, Hint: said.Hint, Use: renamed.Use,
		Dropped: renamed.Dropped, Exit: 2}
	if renamed.Use != "" {
		if surface, err := codemode.Load(nil); err == nil {
			path := "d." + codemode.PathOf(renamed.Use)
			for _, entry := range surface.Entries() {
				if entry.Path == path {
					reply.CodeMode, reply.Signature = path, entry.Signature
				}
			}
		}
	}
	if err := json.NewEncoder(stdout).Encode(reply); err != nil {
		_, _ = fmt.Fprintf(stderr, "frostline: %v\n", err)
		return 1
	}
	return 2
}

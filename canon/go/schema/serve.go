package schema

import (
	"bytes"
	"encoding/json"
	"fmt"
	"slices"
	"strings"

	"frostline/domain/lazyre"
	"frostline/domain/waitcond"
)

// localeName is a plain locale name (C, POSIX, en_US.UTF-8, de_DE@euro): the only form the core reads from LANG, LC_ALL
// and LC_CTYPE, to choose between its two sets of status marks.
var localeName = lazyre.New(`^[A-Za-z0-9][A-Za-z0-9_.@+-]{0,63}$`) //nolint:gochecknoglobals // a compiled constant

// EnvKept reports whether a caller-environment entry may cross to the core: its name is on the allowlist (keep: NAME or
// NAME_* families, from verbs/env_keep.json) and, for the locale settings, its value is a plain locale name. The front
// filters its own environment with it and serve filters what a remote client sent, so the two cannot disagree.
func EnvKept(keep []string, name, value string) bool {
	if (name == "LANG" || name == "LC_ALL" || name == "LC_CTYPE") && !localeName.MatchString(value) {
		return false
	}
	for _, pattern := range keep {
		prefix, wildcard := strings.CutSuffix(pattern, "*")
		if name == pattern || (wildcard && strings.HasPrefix(name, prefix)) {
			return true
		}
	}
	return false
}

// ServeScopes maps every verb name of the catalog to the token scopes that may call it through serve (the
// manifest guard's serve_scope): a token holding any one of them may, and an admin token may call every verb that has at
// least one. An empty list is a verb serve never carries. The map is built from the generated catalog, so the scope of a
// verb is decided where the verb is defined (verbs/<verb>.json) and a verb that declares none fails here, at startup,
// instead of being served by default. An action sub-form ("net status") that declares another scope than its verb has a key of its own;
// a path verb ("state clear") is a verb of its own.
func (c *Catalog) ServeScopes() (map[string][]string, error) {
	out := make(map[string][]string, len(c.Verbs))
	declared := func(name string, v Verb) ([]string, error) {
		var man struct {
			Guard struct {
				ServeScope *[]string `json:"serve_scope"`
			} `json:"guard"`
		}
		if err := json.Unmarshal(v.Manifest, &man); err != nil || man.Guard.ServeScope == nil {
			return nil, fmt.Errorf("schema: verb %q declares no guard.serve_scope", name)
		}
		return append([]string{}, *man.Guard.ServeScope...), nil
	}
	parents := c.PathParents()
	for name, v := range c.Verbs {
		if strings.Contains(name, " ") && !v.PathVerb() {
			continue
		}
		scopes, err := declared(name, v)
		if err != nil {
			return nil, err
		}
		out[name] = scopes
		if parents[name] {
			out[name] = nil // the word that introduces path verbs is no verb: serve carries none of it
		}
	}
	// A sub-form ("net status") is served under its verb's scope unless it declares another one: then its full path is a key
	// of its own, and the policy reads it for a call that names that action. A sub-form that equals its verb's adds no key. A
	// form that is not an action ("run -", "test xctest --headless") is served as its verb: it must not declare another scope.
	// A path verb is served as itself and has no top-level verb to compare with.
	for name, v := range c.Verbs {
		top, rest, isSub := strings.Cut(name, " ")
		if !isSub || v.PathVerb() {
			continue
		}
		scopes, err := declared(name, v)
		if err != nil {
			return nil, err
		}
		parent, ok := out[top]
		if !ok {
			continue // a sub-form of a verb the catalog does not carry
		}
		switch {
		case slices.Equal(scopes, parent):
		case !strings.Contains(rest, " ") && !strings.HasPrefix(rest, "-"):
			out[name] = scopes
		default:
			return nil, fmt.Errorf("schema: %q declares serve_scope %v but its verb %q declares %v: serve applies the verb's", name, scopes, top, parent)
		}
	}
	return out, nil
}

// PinnedRule is what a device-pinned token may not do with one verb (the manifest guard's serve_pinned): the whole verb
// ("refuse": one that lists every device of the account, or whose default is the member's newest run on any device), the
// listed flags (each names another device's run or state), or a flag whose value names a refused word. Args maps each
// refused flag to the member of the typed arguments object that carries it; Values and Unprivileged map such a member to the
// refused words, for a pinned token and for every non-admin token. A value is judged by ValueWord, which reads it the way
// the verb does, never by its first word.
type PinnedRule struct {
	Args         map[string]string
	Values       map[string][]string
	Unprivileged map[string][]string
	readers      map[string]valueReader
	Refuse       bool
}

// valueReader reads one member a value rule judges: the word the verb acts on (ok false when the verb refuses the value as
// usage, so nothing runs), and the words it can answer, which a rule's lists must come from.
type valueReader struct {
	read  func(words []string) (word string, ok bool)
	words []string
}

// pinnedValueReaders are the members a serve_pinned value rule may judge, each read through the verb's own parser: a
// `wait --for` alias (job, run) or a `cond:arg` spelling resolves to the condition the core would wait for. A value rule on
// any other member, or a word its reader never answers (an alias), is a startup error, so a rule cannot match a spelling
// the verb does not run while the verb runs another.
var pinnedValueReaders = map[string]map[string]valueReader{ //nolint:gochecknoglobals // a constant table
	"wait": {"cond": {read: waitCondition, words: waitcond.Conditions}},
}

func waitCondition(words []string) (string, bool) {
	cond, _, _, refusal := waitcond.Parse(words)
	return cond, refusal == ""
}

// ValueWord reads the value-ruled member of a call's arguments as the verb reads it: the word its rule lists are matched
// against, and runs false when the member is absent or the verb refuses the value as usage. A value that is not a list of
// strings is an error: the verb's argument decoder refuses it too, and a reading is never guessed.
func (r PinnedRule) ValueWord(member string, raw json.RawMessage) (word string, runs bool, err error) {
	reader, ok := r.readers[member]
	if !ok { // ServePinned gives every value rule a reader; a PinnedRule made another way (a zero value) refuses, never admits
		return "", false, fmt.Errorf("no reader for the argument %q", member)
	}
	if t := strings.TrimSpace(string(raw)); t == "" || t == "null" {
		return "", false, nil
	}
	var words []string
	if json.Unmarshal(raw, &words) != nil {
		return "", false, fmt.Errorf("the argument %q is not a list of words", member)
	}
	word, runs = reader.read(words)
	return word, runs, nil
}

// pinnedRule is a manifest's guard.serve_pinned as verbs.json writes it.
type pinnedRule struct {
	Values       map[string][]string `json:"values"`
	Unprivileged map[string][]string `json:"unprivileged_values"`
	Flags        []string            `json:"flags"`
	Refuse       bool                `json:"refuse"`
}

// pinnedManifest reads a verb's serve_pinned rule (found false when it has none). A manifest that does not decode, or a rule with a key
// this reader does not know (a typo such as "unprivileged_value"), is an error: a rule is never dropped or half read in silence.
func pinnedManifest(name string, manifest json.RawMessage) (rule pinnedRule, found bool, err error) {
	if len(bytes.TrimSpace(manifest)) == 0 {
		return pinnedRule{}, false, nil
	}
	var man struct {
		Guard struct {
			Pinned json.RawMessage `json:"serve_pinned"`
		} `json:"guard"`
	}
	if err := json.Unmarshal(manifest, &man); err != nil {
		return pinnedRule{}, false, fmt.Errorf("schema: verb %q has a manifest that does not decode: %w", name, err)
	}
	if len(man.Guard.Pinned) == 0 || string(man.Guard.Pinned) == "null" {
		return pinnedRule{}, false, nil
	}
	dec := json.NewDecoder(bytes.NewReader(man.Guard.Pinned))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&rule); err != nil {
		return pinnedRule{}, false, fmt.Errorf("schema: verb %q serve_pinned: %w", name, err)
	}
	return rule, true, nil
}

// ServePinned maps every verb name that has a serve_pinned rule to it. A flag the verb's grammar does not have is
// an error at startup, so a rule cannot silently stop applying when a flag is renamed.
func (c *Catalog) ServePinned() (map[string]PinnedRule, error) {
	out := make(map[string]PinnedRule)
	for name, v := range c.Verbs {
		if strings.Contains(name, " ") && !v.PathVerb() {
			continue
		}
		p, found, err := pinnedManifest(name, v.Manifest)
		if err != nil {
			return nil, err
		}
		if !found {
			continue
		}
		member := func(flag string) (string, error) {
			if v.Grammar() != nil {
				for _, a := range v.Grammar().Arguments {
					if slices.Contains(a.Flags, flag) {
						return a.Name, nil
					}
				}
			}
			return "", fmt.Errorf("schema: verb %q serve_pinned names the flag %q, which its grammar does not have", name, flag)
		}
		rule := PinnedRule{Refuse: p.Refuse, Args: make(map[string]string, len(p.Flags)), Values: map[string][]string{}, Unprivileged: map[string][]string{}}
		for _, flag := range p.Flags {
			m, err := member(flag)
			if err != nil {
				return nil, err
			}
			rule.Args[flag] = m
		}
		for target, from := range map[*map[string][]string]map[string][]string{&rule.Values: p.Values, &rule.Unprivileged: p.Unprivileged} {
			for flag, words := range from {
				m, err := member(flag)
				if err != nil {
					return nil, err
				}
				if len(words) == 0 {
					return nil, fmt.Errorf("schema: verb %q serve_pinned lists no words for %q", name, flag)
				}
				reader, ok := pinnedValueReaders[name][m]
				if !ok {
					return nil, fmt.Errorf("schema: verb %q serve_pinned judges the value of %q, which no reader reads as the verb does", name, flag)
				}
				for _, w := range words {
					if !slices.Contains(reader.words, w) {
						return nil, fmt.Errorf("schema: verb %q serve_pinned lists %q for %q, which its reader never answers (one of %v)", name, w, flag, reader.words)
					}
				}
				if rule.readers == nil {
					rule.readers = map[string]valueReader{}
				}
				rule.readers[m] = reader
				(*target)[m] = words
			}
		}
		if !rule.Refuse && len(rule.Args) == 0 && len(rule.Values) == 0 && len(rule.Unprivileged) == 0 {
			return nil, fmt.Errorf("schema: verb %q has an empty serve_pinned rule", name)
		}
		out[name] = rule
	}
	return out, nil
}

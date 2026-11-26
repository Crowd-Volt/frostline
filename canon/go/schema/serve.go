package schema

import (
	"encoding/json"
	"fmt"
	"regexp"
	"slices"
	"strings"
)

// localeName is a plain locale name (C, POSIX, en_US.UTF-8, de_DE@euro): the only form the core reads from LANG, LC_ALL
// and LC_CTYPE, to choose between its two sets of status marks.
var localeName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.@+-]{0,63}$`) //nolint:gochecknoglobals // a compiled constant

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

// ServeScopes maps every verb name and alias of the catalog to the token scopes that may call it through serve (the
// manifest guard's serve_scope): a token holding any one of them may, and an admin token may call every verb that has at
// least one. An empty list is a verb serve never carries. The map is built from the generated catalog, so the scope of a
// verb is decided where the verb is defined (verbs/<verb>.json) and a verb that declares none fails here, at startup,
// instead of being served by default. Sub-forms ("data list") are rows of their top-level verb.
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
	for name, v := range c.Verbs {
		if strings.Contains(name, " ") {
			continue
		}
		scopes, err := declared(name, v)
		if err != nil {
			return nil, err
		}
		out[name] = scopes
		for _, alias := range v.Aliases {
			out[alias] = scopes
		}
	}
	// A sub-form ("data list") is served as its top-level verb, so the one scope list is the verb's. A sub-form that
	// declares a different one would be ignored silently: refuse it here instead.
	for name, v := range c.Verbs {
		top, _, isSub := strings.Cut(name, " ")
		if !isSub {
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
		if !slices.Equal(scopes, parent) {
			return nil, fmt.Errorf("schema: %q declares serve_scope %v but its verb %q declares %v: serve applies the verb's", name, scopes, top, parent)
		}
	}
	return out, nil
}

// PinnedRule is what a device-pinned token may not do with one verb (the manifest guard's serve_pinned): the whole verb
// ("refuse": one that lists every device of the account, or whose default is the member's newest run on any device), the
// listed flags (each names another device's run or state), or a flag whose value starts with a refused word. Args maps each
// refused flag to the member of the typed arguments object that carries it; Values and Unprivileged map such a member to the
// refused first words of its string value, for a pinned token and for every non-admin token.
type PinnedRule struct {
	Args         map[string]string
	Values       map[string][]string
	Unprivileged map[string][]string
	Refuse       bool
}

// ServePinned maps every verb name and alias that has a serve_pinned rule to it. A flag the verb's grammar does not have is
// an error at startup, so a rule cannot silently stop applying when a flag is renamed.
func (c *Catalog) ServePinned() (map[string]PinnedRule, error) {
	out := make(map[string]PinnedRule)
	for name, v := range c.Verbs {
		if strings.Contains(name, " ") {
			continue
		}
		var man struct {
			Guard struct {
				Pinned *struct {
					Values       map[string][]string `json:"values"`
					Unprivileged map[string][]string `json:"unprivileged_values"`
					Flags        []string            `json:"flags"`
					Refuse       bool                `json:"refuse"`
				} `json:"serve_pinned"`
			} `json:"guard"`
		}
		if err := json.Unmarshal(v.Manifest, &man); err != nil || man.Guard.Pinned == nil {
			continue
		}
		member := func(flag string) (string, error) {
			if v.Grammar != nil {
				for _, a := range v.Grammar.Arguments {
					if slices.Contains(a.Flags, flag) {
						return a.Name, nil
					}
				}
			}
			return "", fmt.Errorf("schema: verb %q serve_pinned names the flag %q, which its grammar does not have", name, flag)
		}
		p := man.Guard.Pinned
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
				(*target)[m] = words
			}
		}
		if !rule.Refuse && len(rule.Args) == 0 && len(rule.Values) == 0 && len(rule.Unprivileged) == 0 {
			return nil, fmt.Errorf("schema: verb %q has an empty serve_pinned rule", name)
		}
		out[name] = rule
		for _, alias := range v.Aliases {
			out[alias] = rule
		}
	}
	return out, nil
}

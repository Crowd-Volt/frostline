// Package schema describes the command grammar and its argument types.
package schema

import (
	"bytes"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
)

// Suppress marks a value hidden by argparse.
const Suppress = "==SUPPRESS=="

// Reach is what an argument names besides the call's own device (verbs.json `reach`, required on every argument; the
// core's custody check reads it, REVIEW-2006 G6).
type Reach string

// The reaches an argument declares.
const (
	ReachNone     Reach = "none"
	ReachDevice   Reach = "device"   // a device name
	ReachSession  Reach = "session"  // an agent session id: its a-ID device
	ReachRun      Reach = "run"      // a run or device session, by id
	ReachSnapshot Reach = "snapshot" // an app-data snapshot, by name
	ReachEvery    Reach = "every"    // every device of the account
)

// Valid says whether r is a reach the catalog may declare.
func (r Reach) Valid() bool {
	switch r {
	case ReachNone, ReachDevice, ReachSession, ReachRun, ReachSnapshot, ReachEvery:
		return true
	}
	return false
}

// IOKind describes how an argument transfers caller-owned files.
type IOKind string

// Supported argument I/O behaviors.
const (
	InFile         IOKind = "in-file"
	InDir          IOKind = "in-dir"
	OutFile        IOKind = "out-file"
	OutDir         IOKind = "out-dir"
	EnvFile        IOKind = "env-file"
	AppOrPath      IOKind = "app-or-path"
	TestBundle     IOKind = "test-bundle"
	FlowTree       IOKind = "flow-tree" // a flow file: the folder it brings along goes with it
	DeferredOutDir IOKind = "deferred-out-dir"
)

// Argument holds a single positional or flag specification.
type Argument struct {
	Name         string
	Flags        []string
	Action       string
	Type         string
	Choices      []json.RawMessage
	Nargs        Arity
	Default      json.RawMessage
	Help         *string
	AdvancedHelp *string `json:"advanced_help"`
	Metavar      Labels
	Const        json.RawMessage
	IOKind       IOKind       `json:"io_kind"`
	Reach        Reach        `json:"reach"`
	IOWhen       *IOWhen      `json:"io_when"`
	ChoiceHelp   []ChoiceHelp `json:"choice_help"`
	Required     bool
	// Front marks an argument the front consumes itself (look --compare, cli/frontargs): the core refuses a call that names it,
	// and the Python parser builds it from the catalog instead of declaring it.
	Front bool
}

// FrontGiven lists the arguments of g marked Front that args names: a value that is not null and not the one the parser fills
// in on its own.
func (g *Grammar) FrontGiven(args RawArgs) []*Argument {
	var given []*Argument
	for _, a := range g.Arguments {
		value := bytes.TrimSpace(args[a.Name])
		if a.Front && len(value) > 0 && !bytes.Equal(value, []byte("null")) && !bytes.Equal(value, bytes.TrimSpace(a.Default)) {
			given = append(given, a)
		}
	}
	return given
}

// IOWhen changes an argument's IOKind by the value of another argument: motion's folder is the one its readers read and the one
// stop writes.
type IOWhen struct {
	Kinds map[string]IOKind
	Arg   string
}

// KindIn is the argument's I/O kind for these arguments.
func (a *Argument) KindIn(args RawArgs) IOKind {
	if a.IOWhen == nil {
		return a.IOKind
	}
	var value string
	if json.Unmarshal(args[a.IOWhen.Arg], &value) == nil {
		if kind, ok := a.IOWhen.Kinds[value]; ok {
			return kind
		}
	}
	return a.IOKind
}

// ChoiceHelp holds the label and summary for a subcommand.
type ChoiceHelp struct {
	Name    string
	Help    *string
	Metavar string
}

// Group describes a help or mutually exclusive argument group.
type Group struct {
	Title       string
	Description *string
	Members     []int
	Required    bool
}

// Grammar describes a parser and its presentation.
type Grammar struct {
	VerbHints      map[string]string `json:"verb_hints"`
	FlagHints      map[string]string `json:"flag_hints"`
	ExtraVerbs     []string          `json:"extra_verbs"`
	Prog           string
	Description    string
	Epilog         string
	AdvancedEpilog *string `json:"advanced_epilog"`
	Usage          *string
	Formatter      string
	Defaults       map[string]json.RawMessage
	Arguments      []*Argument
	Groups         []Group
	Mutex          []Group
	AllowAbbrev    bool `json:"allow_abbrev"`
}

// Verb holds a catalog route and its parser metadata.
type Verb struct {
	grammar  func() *Grammar
	Name     string
	Impl     string
	Inherits string
	Manifest json.RawMessage
}

// Grammar is the verb's parser, nil for a verb without one. It is decoded when it is first asked for: a call reads one or two of them.
func (v Verb) Grammar() *Grammar { //nolint:gocritic // a Verb is a value of the catalog map
	if v.grammar == nil {
		return nil
	}
	return v.grammar()
}

// WithGrammar is the verb with the parser g.
func (v Verb) WithGrammar(g *Grammar) Verb { //nolint:gocritic // a Verb is a value of the catalog map
	v.grammar = func() *Grammar { return g }
	return v
}

// verbRow is a verb as schemagen writes it; an empty grammar is none.
type verbRow struct{ key, name, impl, inherits, manifest, grammar string }

func (r *verbRow) decode() (*Grammar, error) {
	g := new(Grammar)
	if err := json.Unmarshal([]byte(r.grammar), g); err != nil {
		return nil, fmt.Errorf("decode the generated grammar of %s: %w", r.key, err)
	}
	return g, nil
}

func (r *verbRow) verb() Verb {
	v := Verb{Name: r.name, Impl: r.impl, Inherits: r.inherits, Manifest: json.RawMessage(r.manifest)}
	if r.grammar != "" {
		v.grammar = sync.OnceValue(func() *Grammar {
			g, err := r.decode()
			if err != nil { // TestEveryGrammarDecodes: not in a program that was built from a tested tree
				return &Grammar{}
			}
			return g
		})
	}
	return v
}

// PathVerb reports a row that is a verb of its own on the wire: `state clear` is called as "state clear", with its own guard,
// scope, role and handler, not as a form of a verb "state" (the manifest says path_verb). The words that only introduce such
// a row (`state`) are not verbs a caller can name.
func (v Verb) PathVerb() bool { //nolint:gocritic // a Verb is a value of the catalog map
	var man struct {
		PathVerb bool `json:"path_verb"`
	}
	return bytes.Contains(v.Manifest, []byte(`"path_verb"`)) && json.Unmarshal(v.Manifest, &man) == nil && man.PathVerb
}

// PathParents is the words that only introduce path verbs.
// A catalog from Commands answers from an index built once, so a call does not decode every manifest again.
func (c *Catalog) PathParents() map[string]bool {
	if c.parents != nil {
		return c.parents
	}
	parents, _ := c.pathIndex()
	return parents
}

// pathIndex lists the words that introduce path verbs and the names of the path verbs.
func (c *Catalog) pathIndex() (parents, names map[string]bool) {
	parents, names = map[string]bool{}, map[string]bool{}
	for name, v := range c.Verbs {
		if parent, _, ok := strings.Cut(name, " "); ok && v.PathVerb() {
			parents[parent], names[name] = true, true
		}
	}
	return parents, names
}

// Callable reports a row a caller can name as a verb: a top-level verb that is not a bare path word, or a path verb. The other
// rows with a space ("net probe") are forms of their verb.
func (c *Catalog) Callable(name string) bool {
	v, ok := c.Verbs[name]
	if !ok {
		return false
	}
	if strings.Contains(name, " ") {
		if c.paths != nil {
			return c.paths[name]
		}
		return v.PathVerb()
	}
	return !c.PathParents()[name]
}

// Catalog indexes parser metadata by command.
type Catalog struct {
	Verbs        map[string]Verb
	Uncatalogued map[string]Grammar
	parents      map[string]bool // the words that introduce path verbs, from Commands
	paths        map[string]bool // the names of the path verbs, from Commands
	EnvKeep      []string
	Root         Grammar
}

// Parser returns the configured parser or nil for a command without one.
func (c *Catalog) Parser(name string) *Grammar {
	if name == "" {
		return &c.Root
	}
	if verb, found := c.Verbs[name]; found {
		return verb.Grammar()
	}
	if parser, found := c.Uncatalogued[name]; found {
		return &parser
	}
	return nil
}

// HelpText selects ordinary or advanced help.
func (a *Argument) HelpText(advanced bool) *string {
	if advanced && a.AdvancedHelp != nil {
		return a.AdvancedHelp
	}
	return a.Help
}

// DisplayName identifies the argument in diagnostics.
func (a *Argument) DisplayName() string {
	if len(a.Flags) > 0 {
		return strings.Join(a.Flags, "/")
	}
	if len(a.Metavar) > 0 {
		return a.Metavar[0]
	}
	return a.Name
}

// Arity describes how many tokens an argument consumes.
type Arity struct {
	Pattern string
	Count   int
}

// UnmarshalJSON decodes argparse's integer and symbolic arities.
func (arity *Arity) UnmarshalJSON(raw []byte) error {
	arity.Count = 1
	if bytes.Equal(raw, []byte("null")) {
		return nil
	}
	if len(raw) > 0 && raw[0] == '"' {
		return json.Unmarshal(raw, &arity.Pattern)
	}
	arity.Pattern = "fixed"
	return json.Unmarshal(raw, &arity.Count)
}

// Labels contains the display names for an argument's values.
type Labels []string

// UnmarshalJSON accepts both single labels and argparse metavar tuples.
func (labels *Labels) UnmarshalJSON(raw []byte) error {
	if len(raw) > 0 && raw[0] == '"' {
		var label string
		if err := json.Unmarshal(raw, &label); err != nil {
			return err
		}
		*labels = Labels{label}
		return nil
	}
	return json.Unmarshal(raw, (*[]string)(labels))
}

// Commands loads an independent command catalog.
func Commands() (Catalog, error) {
	var catalog Catalog
	if err := json.Unmarshal([]byte(catalogJSON), &catalog); err != nil {
		return Catalog{}, fmt.Errorf("decode generated grammar: %w", err)
	}
	catalog.Verbs = make(map[string]Verb, len(verbRows))
	for i := range verbRows {
		catalog.Verbs[verbRows[i].key] = verbRows[i].verb()
	}
	catalog.parents, catalog.paths = catalog.pathIndex()
	return catalog, nil
}

// RouteStatus describes a registered verb's cutover status.
type RouteStatus string

const (
	// RouteCore registers the verb for typed calls only.
	RouteCore RouteStatus = "core"
	// RoutePublic also routes the installed CLI verb through core.
	RoutePublic RouteStatus = "public"
)

// CoreRoute returns the status and whether the verb is catalogued.
// An empty status denotes a verb without core registration.
func CoreRoute(verb string) (RouteStatus, bool) {
	status, known := coreRoutes[verb]
	return status, known
}

// RouteVerb is the verb a call names: its first word, or the two words of a path verb (`state clear`), each routed on its own.
func (c *Catalog) RouteVerb(tokens []string) string {
	if len(tokens) == 0 {
		return ""
	}
	if len(tokens) < 2 || !c.PathParents()[tokens[0]] {
		return tokens[0]
	}
	for _, token := range tokens[1:] {
		if strings.HasPrefix(token, "-") {
			continue
		}
		if _, ok := c.Verbs[tokens[0]+" "+token]; ok {
			return tokens[0] + " " + token
		}
		break
	}
	return tokens[0]
}

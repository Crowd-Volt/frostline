// Package schema describes the command grammar and its argument types.
package schema

import (
	"bytes"
	"encoding/json"
	"fmt"
	"strings"
)

// Suppress marks a value hidden by argparse.
const Suppress = "==SUPPRESS=="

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
	IOWhen       *IOWhen      `json:"io_when"`
	ChoiceHelp   []ChoiceHelp `json:"choice_help"`
	Required     bool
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
	Name     string
	Aliases  []string
	Impl     string
	Grammar  *Grammar
	Inherits string
	Manifest json.RawMessage
}

// Catalog indexes parser metadata by command.
type Catalog struct {
	Verbs        map[string]Verb
	Uncatalogued map[string]Grammar
	EnvKeep      []string
	Root         Grammar
}

// Parser returns the configured parser or nil for a command without one.
func (c *Catalog) Parser(name string) *Grammar {
	if name == "" {
		return &c.Root
	}
	if verb, found := c.Verbs[name]; found {
		return verb.Grammar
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

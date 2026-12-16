// Package runverbs reads the Code Mode route contract and translates typed options into bounded CLI calls
// (frostline_run_verbs.py), with the parts of frostline_code_mode.py and frostline_run.py the broker shares with it: the
// device methods, their shapes and routes, and the hints a script may read.
//
// Options are decoded JSON (runjson.Object, numbers json.Number). Python iterates an agent's options in the order it wrote
// them; Go maps have none, so options are read in sorted key order (which only changes which of two bad options is named
// first, and the order of flags on the command line).
package runverbs

import (
	_ "embed"
	"encoding/json"
	"errors"
	"slices"
	"sort"
	"sync"

	"frostline/codemode/runjson"
)

// catalogJSON is the part of verbs.json the routes need (TestCatalogTableIsVerbsJSON keeps it in step: go test
// ./codemode/runverbs -run CatalogTable -update rewrites it): every operation's name, the serve_pinned rule and spelled flags of
// the operations that have one, and each JSON-step route with its scope (the route's own, else its operation's serve_scope).
//
//go:embed catalog.json
var catalogJSON []byte

// Route is one JSON-step route of the broker (code_mode.routes()[name]).
type Route struct {
	Raw           runjson.Object    `json:"-"`     // the whole route, as verbs.json writes it (with its scope)
	Flags         map[string]string `json:"flags"` // --flag: its kind
	AdminFlags    map[string]string `json:"admin_flags"`
	Name          string            `json:"-"`
	Scope         []string          `json:"-"`
	CLI           []string          `json:"cli"`
	Pos           []string          `json:"pos"`
	RequiredFlags []string          `json:"required_flags"`
	Choices       [][]string        `json:"choices"`
	MinPos        int               `json:"min_pos"`
	PosFirst      bool              `json:"pos_first"`
	Screen        bool              `json:"screen"`
}

// pinnedOp is an operation's serve_pinned rule and the flags its arguments spell.
type pinnedOp struct {
	Flags []string   `json:"flags"`
	Rule  pinnedRule `json:"rule"`
}

type pinnedRule struct {
	Values       map[string][]string `json:"values"`
	Unprivileged map[string][]string `json:"unprivileged_values"`
	Flags        []string            `json:"flags"`
	Refuse       bool                `json:"refuse"`
}

type catalogTable struct {
	Routes     map[string]*Route   `json:"-"`
	Pinned     map[string]pinnedOp `json:"pinned"`
	Operations map[string]string   `json:"route_operations"`
	Names      []string            `json:"names"`
}

var catalog = sync.OnceValues(func() (*catalogTable, error) { //nolint:gochecknoglobals // the embedded table, decoded once
	return decodeCatalog(catalogJSON)
})

func decodeCatalog(data []byte) (*catalogTable, error) {
	var raw struct {
		Routes map[string]json.RawMessage `json:"routes"`
		catalogTable
	}
	if err := json.Unmarshal(data, &raw); err != nil {
		return nil, err
	}
	table := raw.catalogTable
	table.Routes = make(map[string]*Route, len(raw.Routes))
	for name, body := range raw.Routes {
		var route Route
		if err := json.Unmarshal(body, &route); err != nil {
			return nil, err
		}
		whole, ok := runjson.DecodeObject(body)
		if !ok {
			return nil, errors.New("route " + name + " is not an object")
		}
		switch scope := whole["scope"].(type) {
		case string:
			route.Scope = []string{scope}
		case []any:
			for _, s := range scope {
				text, _ := s.(string)
				route.Scope = append(route.Scope, text)
			}
		default:
			return nil, errors.New("route " + name + " has no scope")
		}
		if route.Flags == nil {
			route.Flags = map[string]string{}
		}
		if route.AdminFlags == nil {
			route.AdminFlags = map[string]string{}
		}
		route.Name, route.Raw = name, whole
		table.Routes[name] = &route
	}
	return &table, nil
}

// table is the decoded catalog table; it is embedded in this binary, so a failure is a build fault and reads as no routes.
func table() *catalogTable {
	t, err := catalog()
	if err != nil {
		return &catalogTable{Routes: map[string]*Route{}, Pinned: map[string]pinnedOp{}}
	}
	return t
}

// Routes is code_mode.routes(): the broker's JSON-step routes by name. The routes are shared: do not change them.
func Routes() map[string]*Route { return table().Routes }

// RouteNamed is routes()[name].
func RouteNamed(name string) (*Route, bool) {
	r, ok := table().Routes[name]
	if !ok || r == nil {
		return nil, false
	}
	return r, true
}

// RouteNames are the routes' names, sorted.
func RouteNames() []string {
	names := make([]string, 0, len(table().Routes))
	for name := range table().Routes {
		names = append(names, name)
	}
	sort.Strings(names)
	return names
}

// AdminOnlyFlags are the options a member's token is refused (the routes' admin_flags in the manifest), sorted.
func AdminOnlyFlags() []string {
	var flags []string
	for _, route := range table().Routes {
		for flag := range route.AdminFlags {
			if !slices.Contains(flags, flag) {
				flags = append(flags, flag)
			}
		}
	}
	sort.Strings(flags)
	return flags
}

// SafeNext is a verb's `next` hint as a script may read it (frostline_run.safe_next), false for none: control, format (BiDi)
// and line-separator characters removed, runs of space folded, the length capped; a hint naming a host path, or (for a member)
// an admin-only option or sudo, is dropped whole: half a command is worse than none.
func SafeNext(value jsonValue, member bool) (string, bool) {
	return safeNext(value, member, AdminOnlyFlags())
}

// NamesAdminFlag reports text naming an admin-only option, however it is attached (frostline_run._names_admin_flag).
func NamesAdminFlag(text string) bool { return namesAdminFlag(text, AdminOnlyFlags()) }

// pinnedRefused are serve's serve_pinned refuse routes, but device-list: the broker cuts it to the token's devices.
func pinnedRefused() []string {
	t := table()
	var out []string
	for name := range t.Routes {
		if t.Pinned[t.Operations[name]].Rule.Refuse && name != "device-list" {
			out = append(out, name)
		}
	}
	sort.Strings(out)
	return out
}

func sortStrings(s []string) { sort.Strings(s) }

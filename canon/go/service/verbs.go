package service

import (
	"errors"

	"encoding/json"
	"fmt"
	"frostline/schema"
	"os"
	"path/filepath"
	"strings"
)

// Impl says which implementation serves a verb. Exactly one does at any time (design §6).
type Impl string

// The implementations.
const (
	ImplLegacy Impl = "legacy"
	ImplGo     Impl = "go"
)

// Guard is a verb's guard from its verbs/<verb>.json manifest.
type Guard struct {
	StdinWhen        schema.StdinWhen `json:"stdin_when"`
	DefaultDeadlineS *float64         `json:"default_deadline_s"`
	DeviceGate       string           `json:"device_gate"`
	// Screen says the verb reads or changes the device's screen or its app: a call of it waits for a settle still running on its
	// device. The manifest names it for every verb; a verb without it waits.
	Screen    *bool  `json:"screen"`
	SharedBox string `json:"shared_box"`
	Stdin     bool   `json:"stdin"`
}

// Verb is one top-level verb.
type Verb struct {
	Name  string
	Impl  Impl
	Guard Guard
	// Reaches are the verb's catalog arguments that name something besides the call's own device (custody.go).
	Reaches []ArgReach
}

// Manifest is the verb table, read once at start from the catalog compiled into the schema package
// (canon/stack/tools/verbs.json, `operations`, through schemagen). Sub-forms ("net probe") are rows of their top-level verb; a path verb
// ("state clear") is a verb of its own, with its own guard.
type Manifest struct {
	verbs map[string]Verb
}

type verbFile struct {
	Name     string `json:"name"`
	Impl     Impl   `json:"impl"`
	Manifest struct {
		Guard Guard `json:"guard"`
	} `json:"manifest"`
}

// LoadManifest reads every verbs/<verb>.json in dir.
func LoadManifest(dir string) (*Manifest, error) {
	paths, err := filepath.Glob(filepath.Join(dir, "*.json"))
	if err != nil {
		return nil, fmt.Errorf("verbs: %w", err)
	}
	m := &Manifest{verbs: map[string]Verb{}}
	for _, p := range paths {
		base := strings.TrimSuffix(filepath.Base(p), ".json")
		if base == "env_keep" || base == "root" || strings.Contains(base, " ") {
			continue
		}
		b, err := os.ReadFile(p) //nolint:gosec // the kit's own verb sources
		if err != nil {
			return nil, fmt.Errorf("verbs: %w", err)
		}
		var f verbFile
		if err := json.Unmarshal(b, &f); err != nil {
			return nil, fmt.Errorf("verbs: %s: %w", p, err)
		}
		if f.Name != base || (f.Impl != ImplLegacy && f.Impl != ImplGo) {
			return nil, fmt.Errorf("verbs: %s: name %q impl %q", p, f.Name, f.Impl)
		}
		m.verbs[f.Name] = Verb{Name: f.Name, Impl: f.Impl, Guard: f.Manifest.Guard}
	}
	if len(m.verbs) == 0 {
		return nil, fmt.Errorf("verbs: no verb sources in %s", dir)
	}
	return m, nil
}

// ManifestFromSchema builds the verb table from the compiled schema catalog (the same verbs/<verb>.json sources, generated
// into the binary): one source, nothing read at run time.
func ManifestFromSchema(cat *schema.Catalog) (*Manifest, error) {
	m := &Manifest{verbs: map[string]Verb{}}
	for name, v := range cat.Verbs {
		if !cat.Callable(name) {
			continue
		}
		var man struct {
			Guard Guard `json:"guard"`
		}
		if len(v.Manifest) > 0 {
			if err := json.Unmarshal(v.Manifest, &man); err != nil {
				return nil, fmt.Errorf("verbs: %s manifest: %w", name, err)
			}
		}
		impl := Impl(v.Impl)
		if impl != ImplLegacy && impl != ImplGo {
			return nil, fmt.Errorf("verbs: %s impl %q", name, v.Impl)
		}
		verb := Verb{Name: name, Impl: impl, Guard: man.Guard}
		if v.Grammar() != nil {
			for _, a := range v.Grammar().Arguments {
				if !a.Reach.Valid() {
					return nil, fmt.Errorf("verbs: %s argument %s declares no reach (%q)", name, a.Name, a.Reach)
				}
				if a.Reach != schema.ReachNone && (a.Action == "append" || a.Action == "extend" || a.Nargs.Pattern == "*" || a.Nargs.Pattern == "+" || a.Nargs.Count > 1) {
					return nil, fmt.Errorf("verbs: %s argument %s reaches %s with a list of values: the custody check reads one name", name, a.Name, a.Reach)
				}
				if a.Reach != schema.ReachNone {
					flag := strings.ToUpper(a.Name)
					if len(a.Flags) > 0 {
						flag = a.Flags[len(a.Flags)-1]
					}
					verb.Reaches = append(verb.Reaches, ArgReach{Arg: a.Name, Flag: flag, Reach: a.Reach})
				}
			}
		}
		m.verbs[name] = verb
	}
	if len(m.verbs) == 0 {
		return nil, errors.New("verbs: the schema catalog is empty")
	}
	return m, nil
}

// NewManifest builds a manifest from rows (tests and the budget harness).
func NewManifest(verbs []Verb) *Manifest {
	m := &Manifest{verbs: map[string]Verb{}}
	for _, v := range verbs {
		m.verbs[v.Name] = v
	}
	return m
}

// Lookup returns the verb.
func (m *Manifest) Lookup(name string) (Verb, bool) {
	v, ok := m.verbs[name]
	return v, ok
}

// Len is the number of top-level verbs.
func (m *Manifest) Len() int { return len(m.verbs) }

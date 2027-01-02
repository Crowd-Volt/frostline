package verbroles

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"slices"
	"strconv"
	"strings"
)

// Rows writes the catalog for the schema package: what belongs to no verb as JSON, and the verbs as a table of strings. The command reads one or
// two grammars of the 130 in a call, and decodes only those.
func (c *Catalog) Rows() (string, error) {
	front, err := json.Marshal(struct {
		Root         map[string]json.RawMessage
		Uncatalogued json.RawMessage
		EnvKeep      json.RawMessage
	}{c.Root, c.Uncatalogued, c.Env})
	if err != nil {
		return "", fmt.Errorf("verbs.json root: %w", err)
	}
	var out strings.Builder
	out.WriteString("\nconst catalogJSON = " + strconv.Quote(string(front)) + "\n\n// verbRows are the catalog's verbs by name.\nvar verbRows = [...]verbRow{\n")
	for _, name := range slices.Sorted(maps.Keys(c.Verbs)) {
		var row struct {
			Name     string          `json:"name"`
			Impl     string          `json:"impl"`
			Inherits string          `json:"inherits"`
			Manifest json.RawMessage `json:"manifest"`
			Grammar  json.RawMessage `json:"grammar"`
		}
		if err := json.Unmarshal(c.Verbs[name], &row); err != nil {
			return "", fmt.Errorf("verb %s: %w", name, err)
		}
		var manifest, grammar bytes.Buffer
		if err := errors.Join(json.Compact(&manifest, row.Manifest), json.Compact(&grammar, row.Grammar)); err != nil {
			return "", fmt.Errorf("verb %s: %w", name, err)
		}
		if grammar.String() == "null" {
			grammar.Reset()
		}
		fmt.Fprintf(&out, "\t{key: %q, name: %q, impl: %q, inherits: %q,\n\t\tmanifest: %q,\n\t\tgrammar: %q},\n", name, row.Name, row.Impl, row.Inherits,
			manifest.String(), grammar.String())
	}
	out.WriteString("}\n")
	return out.String(), nil
}

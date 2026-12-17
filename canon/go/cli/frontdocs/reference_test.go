package frontdocs

import (
	"encoding/json"
	"flag"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/cli/argparse"
	"frostline/schema"
)

var updateReference = flag.Bool("update", false, "rewrite docs/reference/cli.md from the catalog") //nolint:gochecknoglobals // a test flag

// docs/reference/cli.md is generated: a public command added, renamed or removed fails this test until the page is rewritten
// (go test ./cli/frontdocs -run ReferenceFile -update, in canon/go).
func TestReferenceFileIsCurrent(t *testing.T) {
	const file = "../../../../" + ReferenceFile
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	got := Reference(&catalog, shippedExtensions(t))
	if *updateReference {
		if writeErr := os.WriteFile(file, []byte(got), 0o644); writeErr != nil { //nolint:gosec // a source file
			t.Fatal(writeErr)
		}
	}
	want, err := os.ReadFile(file)
	if err != nil {
		t.Fatal(err)
	}
	if got != string(want) {
		t.Fatalf("Reference() differs from %s (go test ./cli/frontdocs -run ReferenceFile -update)", ReferenceFile)
	}
	for name := range NotInReference {
		if strings.Contains(got, "`frostline "+name+"`\n") {
			t.Errorf("%s is in %s, but NotInReference leaves it out", name, ReferenceFile)
		}
	}
	for name := range schema.HelpIndex().Summaries {
		top, _, _ := strings.Cut(name, " ")
		if NotInReference[top] != "" || NotInReference[name] != "" {
			continue
		}
		heading := "### `frostline " + name + "`"
		if strings.Contains(name, " ") && catalogPage(&catalog, name) != "" {
			heading = "#" + heading
		}
		if !strings.Contains(got, heading+"\n") && !strings.Contains(got, "### `frostline "+top+"`\n") {
			t.Errorf("%s has no page in %s", name, ReferenceFile)
		}
		if !strings.Contains(name, " ") && page(&catalog, name) == "" {
			t.Errorf("%s is listed in help_index.json but has no help page", name)
		}
	}
}

// shippedExtensions are the kit's extensions, read from their manifests in the source tree as the CLI reads the kit's.
func shippedExtensions(t *testing.T) []argparse.Row {
	t.Helper()
	manifests, err := filepath.Glob("../../../stack/tools/*.ext.json")
	if err != nil || len(manifests) == 0 {
		t.Fatalf("no extension manifests: %v", err)
	}
	rows := make([]argparse.Row, 0, len(manifests))
	for _, manifest := range manifests {
		data, readErr := os.ReadFile(manifest) //nolint:gosec // a file of the source tree
		if readErr != nil {
			t.Fatal(readErr)
		}
		var fields struct{ Description string }
		if json.Unmarshal(data, &fields) != nil {
			t.Fatalf("%s does not parse", manifest)
		}
		rows = append(rows, argparse.Row{Label: strings.TrimSuffix(filepath.Base(manifest), ".ext.json"), Text: fields.Description})
	}
	return rows
}

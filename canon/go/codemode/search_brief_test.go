package codemode

import (
	"encoding/json"
	"testing"
)

func briefPage(t *testing.T, args string, script bool) (SearchPage, int) {
	t.Helper()
	surface, err := Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	page, err := surface.Search([]byte(args))
	if err != nil {
		t.Fatal(err)
	}
	page = page.Brief(script)
	return page, len(page.PythonJSON(true, false))
}

// The answer of a search is what an agent reads next: the method it asked for whole, the others by name. "rn" gave 22,000 characters.
func TestASearchAnswersTheBestMatchWholeAndTheOthersByName(t *testing.T) {
	surface, err := Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	whole := map[string]Entry{}
	for _, query := range []string{"rn", "up", "wait", "tap", "logs", "deep link", "text field"} {
		args, _ := json.Marshal(query)
		full, err := surface.Search(args)
		if err != nil {
			t.Fatal(err)
		}
		for _, entry := range full.Items {
			whole[entry.Path] = entry
		}
		page, size := briefPage(t, string(args), false)
		if len(page.Items) != len(full.Items) || page.Items[0] != full.Items[0] || page.Items[0].Signature == "" {
			t.Errorf("%s: the best match is not whole, or a method is missing: %+v", query, page.Items[0])
		}
		if query == "rn" && (size >= 3000 || page.Items[0].Path != "rn") {
			t.Errorf("rn: %d characters, first %s", size, page.Items[0].Path)
		}
		if limit := len(full.Items[0].Description) + len(full.Items[0].Signature) + 5000; size > limit {
			t.Errorf("%s: %d characters", query, size)
		}
		for _, entry := range page.Items[1:] {
			if entry != whole[entry.Path] && (entry.Signature != "" || entry.Description == "" || len([]rune(entry.Description)) > briefRunes || page.Note == "") {
				t.Errorf("%s: %+v, note %q", query, entry, page.Note)
			}
		}
	}
}

// A script that reads the signature of any found method goes on doing so, and verbose: true is the page as it was.
func TestAScriptKeepsTheSignaturesAndVerboseTheWholePage(t *testing.T) {
	surface, err := Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	full, err := surface.Search([]byte(`"rn"`))
	if err != nil {
		t.Fatal(err)
	}
	page, _ := briefPage(t, `"rn"`, true)
	for i, entry := range page.Items {
		if entry.Signature != full.Items[i].Signature || entry.Path != full.Items[i].Path {
			t.Errorf("%s lost its signature", entry.Path)
		}
	}
	page, _ = briefPage(t, `{"query": "rn", "verbose": true}`, false)
	for i, entry := range page.Items {
		if entry != full.Items[i] {
			t.Errorf("verbose: %s is cut", entry.Path)
		}
	}
	if page.Note != "" {
		t.Errorf("note %q", page.Note)
	}
}

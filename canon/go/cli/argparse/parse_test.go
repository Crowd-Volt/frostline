package argparse

import (
	"encoding/json"
	"errors"
	"strings"
	"testing"

	"frostline/schema"
)

func TestParsedArgumentsUseGeneratedTypes(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	cases := []struct {
		verb  string
		key   string
		value string
		argv  []string
	}{
		{"look", "scale", `"native"`, []string{"look", "--scale", "native"}},
		{"look", "out", `"x.png"`, []string{"look", "--out", "x.png"}},
		{"app list", "json", "", []string{"app", "list", "--json"}},
		{"state clear", "keep_keychain", "true", []string{"state", "clear", "Demo", "--keep-keychain"}},
		{"device list", "all", "true", []string{"device", "list", "--all"}},
		{"net probe", "method", `"HEAD"`, []string{"net", "probe", "https://example.invalid", "--method", "HEAD"}},
		{"tap", "x", `"@e4~s12"`, []string{"tap", "e4~g12"}},
		{"up", "minutes", "20", []string{"up", "--minutes=20"}},
		{"test flow", "env_file", `["one.env","two.env"]`, []string{"test", "flow", "run.yaml", "--env-file", "one.env", "--env-file=two.env"}},
	}
	for _, test := range cases {
		t.Run(test.verb+" "+test.key, func(t *testing.T) {
			result, err := Parse(&catalog, test.argv, Options{})
			if err != nil {
				t.Fatal(err)
			}
			if result.Verb != test.verb || result.Help != "" || string(result.Args[test.key]) != test.value {
				t.Fatalf("unexpected parse: %+v", result)
			}
			wire, err := schema.EncodeArgs(result.Verb, result.Args)
			if err != nil {
				t.Fatal(err)
			}
			if !json.Valid(wire) {
				t.Fatalf("invalid argument object %q", wire)
			}
		})
	}
}

// A path after look is a file the verb used to write: the answer says where that went, and a flag typo keeps its own hint.
func TestLookWithAPathPointsToScreenshot(t *testing.T) {
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for _, argv := range [][]string{{"look", "out.png"}, {"look", "--labels", "5", "out.png"}} {
		_, perr := Parse(&catalog, argv, Options{})
		var usage *UsageError
		if !errors.As(perr, &usage) || usage.Verb != "look" || usage.Next != "frostline look --out PATH" || !strings.Contains(usage.Message, "look no longer saves a file") {
			t.Fatalf("%q: %+v (%v)", argv, usage, perr)
		}
	}
	_, err = Parse(&catalog, []string{"look", "--imagee"}, Options{})
	var usage *UsageError
	if !errors.As(err, &usage) || strings.Contains(usage.Message, "no longer saves") {
		t.Fatalf("a flag typo took the file hint: %+v", usage)
	}
}

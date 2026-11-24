package argparse

import (
	"encoding/json"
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
		{"screenshot", "scale", "2", []string{"screenshot", "--scale", "2"}},
		{"screenshot", "path", `"--help"`, []string{"screenshot", "--", "--help"}},
		{"apps", "json", "", []string{"ls", "--json"}},
		{"net probe", "method", `"HEAD"`, []string{"net", "probe", "https://example.invalid", "--method", "HEAD"}},
		{"tap", "x", `"@e4~s12"`, []string{"tap", "e4~g12"}},
		{"up", "minutes", "20", []string{"up", "--minutes=20"}},
		{"flow", "env_file", `["one.env","two.env"]`, []string{"flow", "run.yaml", "--env-file", "one.env", "--env-file=two.env"}},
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

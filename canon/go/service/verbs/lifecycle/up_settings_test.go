package lifecycleverbs

import (
	"encoding/json"
	"os"
	"reflect"
	"testing"

	"frostline/cli/argparse"
	"frostline/schema"
)

// A BootSpec field is set only when the caller said it: nil is "not said", which the runtime fills from the app's recipe, else its
// default. Main after #1799 broke it: the grammar's own `--minutes 23` and `--variant ""` set the fields of every `up`, so no
// recipe was replayed. Each case is a command line through the real parser and the typed arguments to the BootSpec.
// adapters/pyruntime takes the same specs to the runtime's words, and stack/tools/tests/test_up_launch_settings.py takes those
// words through the recipe and the defaults to the launch's settings.
func TestABootSpecHoldsOnlyWhatTheCallerSaid(t *testing.T) {
	t.Parallel()
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile("testdata/up_launch_settings.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []struct {
		Setting string          `json:"setting"`
		Level   string          `json:"level"`
		Spec    json.RawMessage `json:"spec"`
		Typed   []string        `json:"typed"`
	}
	if err := json.Unmarshal(raw, &cases); err != nil || len(cases) == 0 {
		t.Fatalf("%d cases, %v", len(cases), err)
	}
	for _, tc := range cases {
		parsed, err := argparse.Parse(&catalog, append([]string{"up"}, tc.Typed...), argparse.Options{})
		if err != nil {
			t.Fatalf("%v: %v", tc.Typed, err)
		}
		data, err := schema.EncodeArgs("up", parsed.Args)
		if err != nil {
			t.Fatalf("%v: %v", tc.Typed, err)
		}
		decoded, err := schema.DecodeArgs("up", data)
		if err != nil {
			t.Fatalf("%v: %v", tc.Typed, err)
		}
		args, ok := decoded.(*schema.UpArgs)
		if !ok {
			t.Fatalf("%v: decoded %T", tc.Typed, decoded)
		}
		typed := bootSpec(args)
		spec, err := json.Marshal(&typed)
		if err != nil {
			t.Fatalf("%v: %v", tc.Typed, err)
		}
		var got, want map[string]any
		if err := json.Unmarshal(spec, &got); err != nil {
			t.Fatalf("%v: %v", tc.Typed, err)
		}
		if err := json.Unmarshal(tc.Spec, &want); err != nil {
			t.Fatalf("%v: %v", tc.Typed, err)
		}
		// a switch that was not said is false, which is no word of the launch (adapters/pyruntime)
		for key, value := range got {
			if value == false {
				delete(got, key)
			}
		}
		if !reflect.DeepEqual(got, want) {
			t.Errorf("%s (%s): up %q is the spec %s, want %s", tc.Setting, tc.Level, tc.Typed, spec, tc.Spec)
		}
	}
}

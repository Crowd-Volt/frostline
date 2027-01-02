package atline

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/domain/linelook"
)

// testdata/cart.o is cart.swift beside it, compiled with -Onone -g.

func names(vars []linelook.Variable) []string {
	out := []string{}
	for _, v := range vars {
		out = append(out, v.Name+" "+v.Type)
	}
	slices.Sort(out)
	return out
}

func TestALineIsFoundWithItsVariables(t *testing.T) {
	o, err := open("Cart", "testdata/cart.o")
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		symbol string
		vars   []string
		asked  int
		line   int
	}{
		{"$s4Cart3addAAySdAA4ItemV_Si5timestF", []string{"item 4Cart4ItemV", "n Si", "price Sd", "self 4CartAAC", "sum Sd", "times Si"}, 9, 9},
		{"$s4CartAAC5laterySiSSYaFTY1_", []string{"length Si", "name SS", "self 4CartAAC"}, 17, 17},
		{"$s4Cart5plainyxxlF", []string{"copy x", "value x"}, 23, 23},
	} {
		line := o.lineNear("cart.swift", tc.asked)
		if line != tc.line {
			t.Errorf("line %d became %d", tc.asked, line)
		}
		got := o.places("cart.swift", line)
		if len(got) == 0 {
			t.Errorf("line %d has no place", line)
			continue
		}
		t.Log(line, got[0].Symbol, names(got[0].Vars), got[0].Generics)
		if !slices.Equal(names(got[0].Vars), tc.vars) {
			t.Errorf("line %d: %v", line, names(got[0].Vars))
		}
		if plan := (linelook.Plan{Places: got, Times: 1}); !plan.Good() {
			t.Errorf("line %d: the service would refuse its places", line)
		}
		if name, back := o.lineOf(strings.TrimPrefix(got[0].Symbol, "_"), got[0].Offset); back != line || filepath.Base(name) != "cart.swift" {
			t.Errorf("line %d, asked back: %s:%d", line, name, back)
		}
	}
	if o.lineNear("Cart/cart.swift", 9) != 0 || o.lineNear("art.swift", 9) != 0 {
		t.Error("a file of another name counts as this one")
	}
}

func TestWhatIsWrittenOfAValue(t *testing.T) {
	for dump, want := range map[string]string{
		"- 7\n":        "7",
		"- \"a\nb\"\n": "\"a\nb\"",
		"▿ Shop.Item\n  - name: \"milk\"\n  ▿ note: Optional(\"x\")\n    - some: \"x\"\n  - tags: 0 elements\n": "Shop.Item\n  name: \"milk\"\n  note: \"x\"\n  tags: empty",
		"▿ Shop.Cart #0\n  ▿ _items: Combine.Published<Swift.Array<Shop.Item>>\n    ▿ storage: Combine.Published<Swift.Array<Shop.Item>>.Storage.publisher\n      ▿ publisher: Combine.Published<Swift.Array<Shop.Item>>.Publisher #1\n        ▿ subject: Combine.PublishedSubject<Swift.Array<Shop.Item>> #2\n          - lock: 0x1\n          ▿ currentValue: 1 element\n            - \"tea\"\n": "Shop.Cart #0\n  items: 1 element\n    \"tea\"",
		"▿ Shop.Row\n  ▿ _count: SwiftUI.State<Swift.Int>\n    - _value: 3\n    - _location: nil\n": "Shop.Row\n  count: 3",
	} {
		if got := tidy(dump); got != want {
			t.Errorf("%q became\n%q, not\n%q", dump, got, want)
		}
	}
}

// device answers the three steps as the service does.
func device(t *testing.T, objects []linelook.Object, hits string, asked *[]string) Invoke {
	t.Helper()
	return func(_ context.Context, args []string) []byte {
		line := strings.Join(args, " ")
		*asked = append(*asked, line)
		switch {
		case strings.Contains(line, "--step files"):
			raw, err := json.Marshal(map[string]any{"ok": true, "objects": objects})
			if err != nil {
				t.Fatal(err)
			}
			return raw
		case strings.Contains(line, "--step take"):
			return []byte(`{"ok":true,"hits":` + hits + `}`)
		case args[0] == "tap" && args[1] == "Gone":
			return []byte(`{"ok":false,"error":"not-found","message":"no such control"}`)
		}
		return []byte(`{"ok":true}`)
	}
}

func TestACallFromTheLineToTheWords(t *testing.T) {
	asked := []string{}
	mine := []linelook.Object{{"Cart", "testdata/none.o", "x.swift"}, {"Cart", "testdata/cart.o", "cart.swift"}}
	hit := `[{"place":0,"main":true,"thread":"","vars":[{"name":"sum","value":"- 1.25\n"},{"name":"item"}],"callers":[["Cart.add(_:times:)",true,"s",0,"Cart"],["UIKit thing",false,"u",4,"UIKitCore"],["Shop.body",true,"none",4,"Cart"]]}]`
	o, problem := Parse([]string{"device", "at", "cart.swift:9", "--tap", "Add", "--times=2"})
	if problem != nil {
		t.Fatal(problem.Message)
	}
	got, problem := Run(t.Context(), &o, device(t, mine, hit, &asked))
	if problem != nil {
		t.Fatal(problem.Message)
	}
	want := "cart.swift:9 in Cart.add(_:times:)\n  sum = 1.25\n  item = (cannot be read)\n  called from Shop.body"
	if got.Words() != want {
		t.Errorf("%s", got.Words())
	}
	if len(asked) != 4 || !strings.Contains(asked[1], "--times 2 --timeout 30") || asked[2] != "tap Add" {
		t.Errorf("%q", asked)
	}
}

func TestWhatCannotBeLookedAtSaysWhy(t *testing.T) {
	dir := t.TempDir()
	plain := filepath.Join(dir, "plain.o")
	if err := os.WriteFile(plain, []byte("no object"), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		place   string
		kind    string
		words   string
		tap     string
		objects []linelook.Object
	}{
		{"cart.swift:9", "not-found", "does not say what it was built from", "", nil},
		{"cart.swift:9", "not-found", "not on this machine", "", []linelook.Object{{"Cart", filepath.Join(dir, "gone.o"), ""}}},
		{"cart.swift:9", "not-found", "no debug information", "", []linelook.Object{{"Cart", plain, ""}}},
		{"other.swift:9", "not-found", "was not built from a file other.swift", "", []linelook.Object{{"Cart", "testdata/cart.o", ""}}},
		{"cart.swift:900", "not-found", "no code at line 900", "", []linelook.Object{{"Cart", "testdata/cart.o", ""}}},
		{"cart.swift:9", "timeout", "did not come by cart.swift:9", "", []linelook.Object{{"Cart", "testdata/cart.o", ""}}},
		{"cart.swift:9", "not-found", "no such control", "Gone", []linelook.Object{{"Cart", "testdata/cart.o", ""}}},
	} {
		asked := []string{}
		o, problem := Parse([]string{"device", "at", tc.place, "--tap", tc.tap})
		if problem != nil {
			t.Fatal(problem.Message)
		}
		if _, problem = Run(t.Context(), &o, device(t, tc.objects, "[]", &asked)); problem == nil || problem.Kind != tc.kind || !strings.Contains(problem.Message, tc.words) {
			t.Errorf("%s: %+v", tc.place, problem)
		}
		if tc.tap != "" && !strings.Contains(asked[len(asked)-1], "--step take --timeout 0") {
			t.Errorf("the breakpoint stays: %q", asked)
		}
	}
	for _, words := range [][]string{{}, {"cart.swift"}, {"cart.swift:0"}, {"a.swift:1", "b.swift:2"}, {"a.swift:1", "--times", "21"}, {"a.swift:1", "--timeout"}, {"a.swift:1", "--what", "1"}} {
		if _, problem := Parse(append([]string{"device", "at"}, words...)); problem == nil || problem.Code != 2 {
			t.Errorf("%q is taken", words)
		}
	}
}

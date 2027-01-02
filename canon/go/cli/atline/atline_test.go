package atline

import (
	"bytes"
	"context"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"os"
	"path/filepath"
	"runtime"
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

func cart(t *testing.T) *object {
	t.Helper()
	b := &build{}
	defer b.close()
	got, err := b.open(linelook.Object{"Cart", "testdata/cart.o"}, "cart.swift")
	if err != nil || len(got) != 1 {
		t.Fatal(got, err)
	}
	return got[0]
}

func TestALineIsFoundWithItsVariables(t *testing.T) {
	o := cart(t)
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
		line, got := o.near(o.sources("cart.swift")[0], tc.asked, tc.asked+lineAfter)
		if line != tc.line {
			t.Errorf("line %d became %d", tc.asked, line)
		}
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
	if len(o.sources("Cart/cart.swift"))+len(o.sources("art.swift")) != 0 {
		t.Error("a file of another name counts as this one")
	}
}

// The line of a `func` has code only before the function's frame is there; the app comes by where its body begins.
func TestEveryLineUpToTheLastCodeHasAPlace(t *testing.T) {
	o := cart(t)
	for line := 1; line <= 23; line++ {
		at, places := o.near(o.sources("cart.swift")[0], line, line+lineAfter)
		if len(places) == 0 {
			t.Errorf("line %d has no place", line)
			continue
		}
		t.Log(line, at, places[0].Symbol, places[0].Offset, names(places[0].Vars))
		if line == 5 && (at != 5 || !slices.Equal(names(places[0].Vars), []string{"item 4Cart4ItemV", "self 4CartAAC", "times Si"})) {
			t.Errorf("line 5 became %d with %v", at, names(places[0].Vars))
		}
	}
}

// Before its own line a variable holds what was in the memory before it.
func TestAVariableIsThereAfterItsLine(t *testing.T) {
	o := cart(t)
	source := o.sources("cart.swift")[0]
	for line, want := range map[int]bool{8: false, 9: true} {
		_, places := o.near(source, line, line)
		if len(places) == 0 {
			t.Fatal(line)
		}
		if got := slices.ContainsFunc(places[0].Vars, func(v linelook.Variable) bool { return v.Name == "price" }); got != want {
			t.Errorf("line %d has the variable of line 8: %v", line, got)
		}
	}
}

// library writes an ar file with these members at PATH; the first is a hole of SIZE bytes that no disk has to hold.
func library(t *testing.T, path string, size int64, members map[string][]byte) {
	t.Helper()
	f, err := os.Create(path) //nolint:gosec // a folder of the test
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close() //nolint:errcheck // a test's file
	head := func(name string, size int64) string {
		return fmt.Sprintf("%-16s%-12d%-6d%-6d%-8d%-10d`\n", name, 0, 0, 0, 644, size)
	}
	if _, err = f.WriteString("!<arch>\n" + head("big.o/", size)); err != nil {
		t.Fatal(err)
	}
	if _, err = f.Seek(size, io.SeekCurrent); err != nil {
		t.Fatal(err)
	}
	for _, name := range slices.Sorted(maps.Keys(members)) {
		body := members[name]
		long := name + strings.Repeat("\x00", 20-len(name))
		if _, err = f.WriteString(head("#1/20", int64(len(body)+20)) + long + string(body) + strings.Repeat("\n", len(body)%2)); err != nil {
			t.Fatal(err)
		}
	}
}

// Forty members of 50 MB were forty copies of the whole library in memory.
func TestALibraryIsReadWhereItsMembersLie(t *testing.T) {
	body, err := os.ReadFile("testdata/cart.o")
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(t.TempDir(), "libCart.a")
	library(t, path, 3<<30, map[string][]byte{"cart.o": body, "other.o": []byte("no object")})
	var before, after runtime.MemStats
	runtime.ReadMemStats(&before)
	objects := []linelook.Object{{"Cart", path + "(big.o)"}, {"Cart", path + "(other.o)"}, {"Cart", path + "(cart.o)"}, {"Cart", path + "(none.o)"}}
	got, problem := find(objects, &Options{File: "cart.swift", Line: 9})
	runtime.ReadMemStats(&after)
	if problem != nil || got.line != 9 || got.places[0].Object != path+"(cart.o)" {
		t.Fatal(got, problem)
	}
	if took := after.TotalAlloc - before.TotalAlloc; took > 20<<20 {
		t.Errorf("%d MB were taken for a file of 23 KB", took>>20)
	}
	if _, problem = find(objects, &Options{File: "crat.swift", Line: 9}); problem == nil || !strings.Contains(problem.Message, "was not built from a file crat.swift") {
		t.Errorf("a file that is none: %+v", problem)
	}
}

// Swift writes the source's path into the object; here the same file lies in two folders of one length.
func TestTwoFilesOfOneNameAreAskedAbout(t *testing.T) {
	body, err := os.ReadFile("testdata/cart.o")
	if err != nil {
		t.Fatal(err)
	}
	from := cart(t).sources("cart.swift")[0]
	folder := filepath.Base(filepath.Dir(from))
	dir := t.TempDir()
	objects := []linelook.Object{}
	for _, name := range []string{"a", "b"} {
		path := filepath.Join(dir, name+".o")
		if err = os.WriteFile(path, bytes.ReplaceAll(body, []byte(folder), []byte(strings.Repeat(name, len(folder)))), 0o600); err != nil {
			t.Fatal(err)
		}
		objects = append(objects, linelook.Object{"Cart", path})
	}
	_, problem := find(objects, &Options{File: "cart.swift", Line: 9})
	one := strings.Repeat("a", len(folder)) + "/cart.swift"
	if problem == nil || problem.Code != 2 || !strings.Contains(problem.Message, one) || !strings.Contains(problem.Next.Said("").Next, one+":9") {
		t.Fatalf("%+v", problem)
	}
	got, problem := find(objects, &Options{File: one, Line: 9})
	if problem != nil || got.places[0].Object != filepath.Join(dir, "a.o") || len(got.places) != 1 {
		t.Errorf("%+v %+v", got, problem)
	}
}

// What the linker may write anew is not compared, and everything else is.
func TestAnotherBuildHasAnotherSum(t *testing.T) {
	o := cart(t)
	source := o.sources("cart.swift")[0]
	_, places := o.near(source, 9, 9)
	if len(places) == 0 {
		t.Fatal("line 9 has no place")
	}
	was := places[0].Code
	start := places[0]
	at := start.Offset / 4
	skip, err := hex.DecodeString(was.Skip)
	if err != nil {
		t.Fatal(err)
	}
	same, other := 0, 0
	begin := uint64(0)
	for _, s := range o.file.Symtab.Syms {
		if s.Name == start.Symbol {
			begin = s.Value - o.text[0].at
		}
	}
	for i := range was.Words {
		place := &o.text[0].body[begin+i*4]
		*place ^= 1
		_, again := o.near(source, 9, 9)
		*place ^= 1
		if len(again) == 0 {
			t.Fatal("line 9 has no place any more")
		}
		if marked := skip[i/8]>>(i%8)&1 == 1; marked != (again[0].Code.Sum == was.Sum) {
			t.Errorf("instruction %d, marked %v: %s and %s", i, marked, was.Sum, again[0].Code.Sum)
		}
		if again[0].Code.Sum == was.Sum {
			same++
		} else {
			other++
		}
	}
	if same == 0 || other < same || at >= was.Words {
		t.Errorf("%d instructions may differ, %d may not, of %d", same, other, was.Words)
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
		case strings.Contains(line, "--step set"):
			return []byte(`{"ok":true,"who":"ME"}`)
		case args[0] == "tap" && args[1] == "Gone":
			return []byte(`{"ok":false,"error":"not-found","message":"no such control"}`)
		}
		return []byte(`{"ok":true}`)
	}
}

func TestACallFromTheLineToTheWords(t *testing.T) {
	asked := []string{}
	mine := []linelook.Object{{"Cart", "testdata/none.o", "x.swift"}, {"Cart", "testdata/cart.o", "cart.swift"}}
	hit := `[{"place":0,"main":true,"thread":"","vars":[{"name":"sum","value":"1.25"},{"name":"item"}],"callers":[["Cart.add(_:times:)",true,"s",0,"Cart"],["UIKit thing",false,"u",4,"UIKitCore"],["Shop.body",true,"none",4,"Cart"]]}]`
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
		if tc.tap != "" && !strings.Contains(asked[len(asked)-1], "--step take --places ME --timeout 0") {
			t.Errorf("the app goes on looking: %q", asked)
		}
	}
	for _, words := range [][]string{{}, {"cart.swift"}, {"cart.swift:0"}, {"a.swift:1", "b.swift:2"}, {"a.swift:1", "--times", "21"}, {"a.swift:1", "--timeout"}, {"a.swift:1", "--what", "1"}} {
		if _, problem := Parse(append([]string{"device", "at"}, words...)); problem == nil || problem.Code != 2 {
			t.Errorf("%q is taken", words)
		}
	}
}

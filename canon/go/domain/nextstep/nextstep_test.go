package nextstep_test

import (
	"encoding/json"
	"reflect"
	"slices"
	"strings"
	"testing"

	"frostline/domain/nextstep"
)

func TestAStepIsWrittenForTheCallItAnswers(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		step   nextstep.Step
		device string
		want   nextstep.Said
	}{
		"none":                  {nextstep.Step{}, "d1", nextstep.Said{}},
		"no phone named":        {nextstep.Frostline("look"), "", nextstep.Said{Next: "frostline look"}},
		"the phone":             {nextstep.Frostline("look"), "d1", nextstep.Said{Next: "frostline --device d1 look"}},
		"the solo session":      {nextstep.Frostline("look"), "solo", nextstep.Said{Next: "frostline look"}},
		"each word":             {nextstep.Frostline("wait", "Don't `id`", "--contains"), "d1", nextstep.Said{Next: `frostline --device d1 wait 'Don'"'"'t ` + "`id`" + `' --contains`}},
		"another phone":         {nextstep.Frostline("--device", "d2", "down"), "d1", nextstep.Said{Next: "frostline --device d2 down"}},
		"a phone after":         {nextstep.Frostline("down", "--device", "d2"), "d1", nextstep.Said{Next: "frostline down --device d2"}},
		"a label like the flag": {nextstep.Frostline("tap", "--", "--device"), "d1", nextstep.Said{Next: "frostline --device d1 tap -- --device"}},
		"about no phone":        {nextstep.Frostline("app", "list"), "d1", nextstep.Said{Next: "frostline app list"}},
		"a verb of two words":   {nextstep.Frostline("device", "resume"), "d1", nextstep.Said{Next: "frostline --device d1 device resume"}},
		"the last run of it":    {nextstep.Frostline("run", "show"), "d1", nextstep.Said{Next: "frostline --device d1 run show"}},
		"every run":             {nextstep.Frostline("run", "list"), "d1", nextstep.Said{Next: "frostline run list"}},
		"the list of phones":    {nextstep.Frostline("device", "list"), "d1", nextstep.Said{Next: "frostline device list"}},
		"through a context":     {nextstep.Frostline("--context", "box", "app", "list"), "d1", nextstep.Said{Next: "frostline --context box app list"}},
		"help":                  {nextstep.Help("device pause"), "d1", nextstep.Said{Next: "frostline device pause --help"}},
		"auto starts a phone":   {nextstep.Frostline("up", "App"), "auto", nextstep.Said{Next: "frostline --device auto up App"}},
		"auto is no phone":      {nextstep.Frostline("look"), "auto", nextstep.Said{Next: "frostline look"}},
		"another program":       {nextstep.Program("chmod", "600", "/a b"), "d1", nextstep.Said{Next: "chmod 600 '/a b'"}},
		"words only":            {nextstep.Words("ask the administrator"), "d1", nextstep.Said{Hint: "ask the administrator"}},
		"other ways": {nextstep.Frostline("look").Hint("one").Or(nextstep.Frostline("tap", "--text", "A b").Hint("two"), nextstep.Frostline("look")), "d1",
			nextstep.Said{Next: "frostline --device d1 look", Hint: "one; two", Or: []string{"frostline --device d1 tap --text 'A b'"}}},
	} {
		if got := tc.step.Said(tc.device); !reflect.DeepEqual(got, tc.want) {
			t.Errorf("%s: %+v, want %+v", name, got, tc.want)
		}
	}
}

func TestAddingToAStepOfATableLeavesTheTableAsItIs(t *testing.T) {
	t.Parallel()
	table := nextstep.Frostline("look").Hint("a")
	_ = table.Hint("b").Or(nextstep.Frostline("status"))
	_ = table.Or(nextstep.Frostline("down"))
	if got := table.Said(""); !reflect.DeepEqual(got, nextstep.Said{Next: "frostline look", Hint: "a"}) {
		t.Fatalf("the table's step is %+v", got)
	}
}

// A step written as it is would have no phone in it: it cannot get into an answer.
func TestAStepIsNoJSONByItself(t *testing.T) {
	t.Parallel()
	if raw, err := json.Marshal(map[string]any{"next": nextstep.Frostline("look")}); err == nil || !strings.Contains(err.Error(), "frostline look") {
		t.Fatalf("%s %v", raw, err)
	}
}

func TestLinesInATerminal(t *testing.T) {
	t.Parallel()
	got := nextstep.Frostline("look").Or(nextstep.Frostline("status")).Hint("why").Said("").Lines()
	if want := []string{"  Next:  frostline look", "  Or:    frostline status", "  Hint:  why"}; !slices.Equal(got, want) {
		t.Fatalf("%q", got)
	}
}

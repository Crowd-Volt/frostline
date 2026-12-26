package lifecycleverbs

import (
	"reflect"
	"slices"
	"testing"

	"frostline/domain/nextstep"
)

func TestSettleWritesEachStepOfAnAnswer(t *testing.T) {
	t.Parallel()
	answer := map[string]any{"next": nextstep.Frostline("look").Or(nextstep.Frostline("status")), "one": map[string]any{"next": nextstep.Words("wait")},
		"rows": []map[string]any{{"next": "as it was"}, {"next": nextstep.Frostline("down")}}, "any": []any{map[string]any{"next": nextstep.Frostline("up", "A")}, 1}}
	settleNext(answer, "d1")
	want := map[string]any{"next": "frostline --device d1 look", "or": []string{"frostline --device d1 status"}, "one": map[string]any{"hint": "wait"},
		"rows": []map[string]any{{"next": "as it was"}, {"next": "frostline --device d1 down"}}, "any": []any{map[string]any{"next": "frostline --device d1 up A"}, 1}}
	if !reflect.DeepEqual(answer, want) {
		t.Fatalf("%#v", answer)
	}
	answer["or"] = []any{"frostline --device d1 status"} // as JSON gives it back
	if got := saidNext(answer); got.Next != "frostline --device d1 look" || !slices.Equal(got.Or, []string{"frostline --device d1 status"}) {
		t.Fatalf("read back: %+v", got)
	}
}

// The runtime's own answers come as text. What stands under next and is no command is words for a person, in every answer of a read verb.
func TestAnAnswersNextIsACommandOrAHint(t *testing.T) {
	t.Parallel()
	answer := map[string]any{"ok": true, "next": "frostline status, then try again", "hint": "it is late", "or": []any{"frostline look"}}
	checkNext(answer)
	if want := map[string]any{"ok": true, "next": "frostline look", "hint": "it is late; frostline status, then try again"}; !reflect.DeepEqual(answer, want) {
		t.Errorf("%#v", answer)
	}
	kept := map[string]any{"next": "frostline --device d1 look", "or": []any{"frostline status"}}
	if checkNext(kept); kept["next"] != "frostline --device d1 look" || kept["hint"] != nil {
		t.Errorf("%#v", kept)
	}
}

package lifecycleverbs

import (
	"encoding/json"
	"errors"
	"slices"
	"strings"
	"testing"

	"frostline/domain/appdata"
	"frostline/domain/lifecycle"
	"frostline/schema"
	"frostline/service"
)

// A device name is taken for a prepared fork only when no saved data of the app is lost by it: none is kept under the name, or what is
// there was left by an earlier prepared device (the core's own mark). Anyone else's data stays, and so does every other store.
func TestAPreparedForkNeverClearsDataItDidNotLeave(t *testing.T) {
	const name, bundle = "dev-p1", "dev.x"
	mine := appdata.Store{Key: dataKey(name), Bundle: bundle, Saved: true}
	otherApp := appdata.Store{Key: dataKey(name), Bundle: "dev.other", Saved: true}
	otherDevice := appdata.Store{Key: dataKey("dev-p2"), Bundle: bundle, Saved: true}
	for what, c := range map[string]struct {
		stores       []appdata.Store
		marked, want bool
	}{
		"no saved data at all":                  {nil, false, true},
		"another app's, and another device's":   {[]appdata.Store{otherApp, otherDevice}, false, true},
		"the app's own, that nobody marked":     {[]appdata.Store{mine, otherApp, otherDevice}, false, false},
		"the app's own, left by a prepared one": {[]appdata.Store{mine, otherApp, otherDevice}, true, true},
	} {
		w := newPrepWorld()
		w.stores = slices.Clone(c.stores)
		if c.marked {
			if err := w.Mark(name, bundle); err != nil {
				t.Fatal(err)
			}
		}
		if got := w.prepared().clearLeftover(t.Context(), name, bundle); got != c.want {
			t.Errorf("%s: takes the name %v, want %v", what, got, c.want)
		}
		same := func(a, b appdata.Store) bool { return a.Key == b.Key && a.Bundle == b.Bundle }
		left := slices.DeleteFunc(slices.Clone(c.stores), func(s appdata.Store) bool { return c.marked && same(s, mine) })
		if !slices.EqualFunc(w.stores, left, same) {
			t.Errorf("%s: stores left %v, want %v", what, w.stores, left)
		}
		if w.Marked(name, bundle) {
			t.Errorf("%s: the name is still marked", what)
		}
	}
}

// The human answer of `device keyboard list` names the keyboards to add, or says why there is none.
func TestKeyboardLinesNameWhatCanBeAdded(t *testing.T) {
	enabled := []string{systemKeyboard}
	if got := keyboardLines("list", "", enabled, []string{"a.kb", "b.kb"}); got[len(got)-1] != "Keyboards to add: a.kb, b.kb" {
		t.Errorf("two to add: %q", got)
	}
	if got := keyboardLines("list", "", enabled, nil); !strings.Contains(got[len(got)-1], "have no keyboard extension") {
		t.Errorf("none to add: %q", got)
	}
}

// A record refused before a device is asked says how its durations were read once one was read, and says nothing of time when none was.
func TestARefusedRecordSaysItsDurationsOnlyOnceOneWasRead(t *testing.T) {
	usage := func(call string) *service.Failure {
		t.Helper()
		catalog, err := schema.Commands()
		if err != nil {
			t.Fatal(err)
		}
		args, err := service.SchemaDecoder(&catalog, "record")([]byte(call))
		if err != nil {
			t.Fatalf("%s: %v", call, err)
		}
		return recordUsage(args)
	}
	if f := usage(`{"out":"/tmp/take","seconds":"2","scale":"9"}`); f == nil || !strings.Contains(string(f.Fields["time"]), `"seconds":{"given":"2"`) {
		t.Errorf("a refusal after the seconds were read: %+v", f)
	}
	if f := usage(`{"out":"/tmp/take","region":"1,2"}`); f == nil || f.Fields["time"] != nil {
		t.Errorf("a refusal before any duration was read: %+v", f)
	}
	if f := usage(`{"out":"/tmp/take","seconds":"2"}`); f != nil {
		t.Errorf("a record with nothing wrong: %+v", f)
	}
}

// `app add` answers the launch recipe kept beside the app at that path, and none when the registry cannot be read.
func TestAddAnswersTheLaunchRecipeOfTheAppAtItsPath(t *testing.T) {
	recipe := json.RawMessage(`{"args":["-demo"]}`)
	h := &Add{}
	h.Apps = func() ([]lifecycle.App, error) {
		return []lifecycle.App{{Path: "/apps/Other.app"}, {Path: "/apps/Demo.app", Launch: recipe}}, nil
	}
	if got := h.launch("/apps/Demo.app"); string(got) != string(recipe) {
		t.Errorf("launch %s, want %s", got, recipe)
	}
	if got := h.launch("/apps/None.app"); got != nil {
		t.Errorf("an app that is not there has a recipe: %s", got)
	}
	h.Apps = func() ([]lifecycle.App, error) {
		return []lifecycle.App{{Path: "/apps/Demo.app", Launch: recipe}}, errors.New("unreadable")
	}
	if got := h.launch("/apps/Demo.app"); got != nil {
		t.Errorf("a registry that could not be read has a recipe: %s", got)
	}
}

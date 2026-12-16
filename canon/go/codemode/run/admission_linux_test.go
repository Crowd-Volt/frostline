//go:build linux

package run

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/codemode/typecheck"
)

func TestLocksAreOnePerDeviceUnderTheCeiling(t *testing.T) {
	state := t.TempDir()
	one := func() int { return 1 }
	a, busy := Acquire(context.Background(), &Admission{State: state, Device: "a", RunID: "r-1", Session: "s", DevicesUp: one})
	if a == nil {
		t.Fatalf("the first run was refused: %+v", busy)
	}
	if again, busy := Acquire(context.Background(), &Admission{State: state, Device: "a", RunID: "r-2", Session: "s", DevicesUp: one}); again != nil || busy == nil || busy.Holder == nil || busy.Holder.RunID != "r-1" {
		t.Fatalf("a second run on a busy device: %v %+v", again, busy)
	}
	b, _ := Acquire(context.Background(), &Admission{State: state, Device: "b", RunID: "r-3", Session: "s", DevicesUp: one})
	if b == nil {
		t.Fatal("one device up allows two runs")
	}
	if c, busy := Acquire(context.Background(), &Admission{State: state, Device: "c", RunID: "r-4", Session: "s", DevicesUp: one}); c != nil || busy == nil || busy.Ceiling != 2 {
		t.Fatalf("a third run past the ceiling: %v %+v", c, busy)
	}
	a.Release()
	a.Release()
	if _, err := os.Stat(filepath.Join(state, "run-dev-"+DeviceKey("a")+".json")); !os.IsNotExist(err) {
		t.Fatalf("the holder record outlived its run: %v", err)
	}
	if again, _ := Acquire(context.Background(), &Admission{State: state, Device: "a", RunID: "r-5", Session: "s", DevicesUp: one}); again == nil {
		t.Fatal("a released device stayed busy")
	}
	if got := DeviceKey("my phone/1"); !strings.HasPrefix(got, "my_phone_1-") || len(got) != len("my_phone_1-")+8 {
		t.Fatal(got)
	}
}

func TestPolicy(t *testing.T) {
	if ok, why := Policy(filepath.Join(t.TempDir(), "run")); !ok || !strings.Contains(why, "default") {
		t.Fatalf("no policy file: %v %s", ok, why)
	}
	path := filepath.Join(t.TempDir(), "run")
	if err := os.WriteFile(path, []byte("off\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if ok, why := Policy(path); ok || !strings.Contains(why, "root-owned") { // a test's own file is not root's
		t.Fatalf("an account's own policy file: %v %s", ok, why)
	}
}

func TestCheckedAsksOncePerScript(t *testing.T) {
	asked := 0
	c := NewChecked(func(_ context.Context, r *typecheck.Request) ([]byte, error) {
		asked++
		return []byte(`{"reply":{}}`), nil
	})
	for _, script := range []string{"return 1", "return 1", "return 2"} {
		if _, err := c.Answer(context.Background(), &typecheck.Request{Script: script, Lang: "js"}); err != nil {
			t.Fatal(err)
		}
	}
	if asked != 2 {
		t.Fatalf("asked %d times for two scripts", asked)
	}
}

package devicecg

import (
	"os"
	"path/filepath"
	"testing"
)

func TestInText(t *testing.T) {
	yes := []string{
		"0::/user.slice/user-999.slice/user@999.service/app.slice/ios-linux-app-h85-I-x.service\n",
		"0::/system.slice/ios-linux-app-x.service/runner\n",
		"12:pids:/user.slice/ios-linux-app-a.service\n0::/user.slice\n",
	}
	no := []string{
		"0::/user.slice/user-999.slice/user@999.service/app.slice/frostline-gc.service\n",
		"0::/system.slice/frostline-core.service\n",
		"0::/user.slice/x-ios-linux-app-y.service\n",
		"",
	}
	for _, s := range yes {
		if !InText(s) {
			t.Errorf("not seen as a device unit: %q", s)
		}
	}
	for _, s := range no {
		if InText(s) {
			t.Errorf("seen as a device unit: %q", s)
		}
	}
}

func TestUnitDirPrefersTheSliceAndFallsBackToAppSlice(t *testing.T) {
	manager := ManagerDir(t.TempDir(), 1001)
	unit := Prefix + "x.service"
	if got, want := UnitDir(manager, unit), filepath.Join(manager, "app.slice", Slice, unit); got != want {
		t.Fatalf("no unit yet: %s, want the slice's %s", got, want)
	}
	legacy := filepath.Join(manager, "app.slice", unit)
	if err := os.MkdirAll(legacy, 0o700); err != nil {
		t.Fatal(err)
	}
	if got := UnitDir(manager, unit); got != legacy {
		t.Fatalf("a unit an older kit launched: %s, want %s", got, legacy)
	}
	in := filepath.Join(manager, "app.slice", Slice, unit)
	if err := os.MkdirAll(in, 0o700); err != nil {
		t.Fatal(err)
	}
	if got := UnitDir(manager, unit); got != in {
		t.Fatalf("a unit in the slice: %s, want %s", got, in)
	}
	if !InPath(in) {
		t.Fatalf("a unit in the slice is a device path: %s", in)
	}
	if InPath(filepath.Join(manager, "app.slice", Slice)) {
		t.Fatal("the slice itself is not a device")
	}
}

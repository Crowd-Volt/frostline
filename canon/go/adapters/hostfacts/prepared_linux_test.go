package hostfacts

import (
	"context"
	"encoding/json"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"testing"

	"frostline/domain/model"
	"frostline/internal/statelayout"
	"frostline/ports"
)

func write(t *testing.T, path, text string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

func symlink(t *testing.T, target, path string) {
	t.Helper()
	if err := os.Symlink(target, path); err != nil {
		t.Fatal(err)
	}
}

func preparedRig(t *testing.T) *Prepared {
	t.Helper()
	return &Prepared{Fork: &ForkSource{State: t.TempDir(), UID: uint32(os.Getuid())}} //nolint:gosec // a uid
}

func storeHome(t *testing.T, p *Prepared, key, bundle string) string {
	t.Helper()
	home := filepath.Join(p.Fork.State, "appdata", key, bundle, "home")
	if err := os.MkdirAll(home, 0o700); err != nil {
		t.Fatal(err)
	}
	return home
}

// The data check lists the app's data only (its containers, app groups, keychains, documents and media): the system daemons'
// own state in the home and what the runner makes are left out, and so is what a launch remakes inside the app's data. No link
// is followed.
func TestOnlyTheAppsDataIsListedAndNoLinkIsFollowed(t *testing.T) {
	p := preparedRig(t)
	home := storeHome(t, p, "dev-p1", "dev.x")
	app := filepath.Join(home, filepath.FromSlash("Containers/Data/Application/A1"))
	write(t, filepath.Join(app, filepath.FromSlash("Library/Preferences/dev.x.plist")), "hello")
	write(t, filepath.Join(app, launchMetadata), "meta")
	symlink(t, "/etc", filepath.Join(app, "out"))
	for _, purgeable := range []string{"Library/Caches", "Library/SplashBoard"} {
		write(t, filepath.Join(app, purgeable, "snap"), "x")
	}
	keychains := filepath.Join(home, filepath.FromSlash("Library/Keychains"))
	write(t, filepath.Join(keychains, filepath.FromSlash("Analytics/ckks_analytics.db")), "x")
	write(t, filepath.Join(keychains, "keychain-2-debug.db"), "kc")
	write(t, filepath.Join(keychains, "keychain-2-debug.db-shm"), "x")
	// the system's own state, rewritten around every launch, and what the runner makes
	write(t, filepath.Join(home, filepath.FromSlash("private/var/protected/trustd/valid-downgrade")), "1")
	write(t, filepath.Join(home, filepath.FromSlash("Library/Preferences/com.apple.DataDeliveryServices.plist")), "x")
	if err := os.Mkdir(filepath.Join(home, "tmp"), 0o700); err != nil {
		t.Fatal(err)
	}
	symlink(t, "../../shared-resources/var", filepath.Join(home, "var"))
	symlink(t, "/etc", filepath.Join(home, filepath.FromSlash("Library/Group Containers")))

	got, err := p.StoreHome(context.Background(), ports.StoreRef{Key: "dev-p1", Bundle: "dev.x"})
	if err != nil {
		t.Fatal(err)
	}
	want := []string{
		"Containers/Data/Application",
		"Containers/Data/Application/A1",
		"Containers/Data/Application/A1/Library",
		"Containers/Data/Application/A1/Library/Preferences",
		"Containers/Data/Application/A1/Library/Preferences/dev.x.plist",
		"Containers/Data/Application/A1/out",
		"Library/Group Containers",
		"Library/Keychains",
		"Library/Keychains/keychain-2-debug.db",
	}
	if paths := slices.Sorted(maps.Keys(got)); !slices.Equal(paths, want) {
		t.Fatalf("listed %q\nwant %q", paths, want)
	}
	if e := got["Containers/Data/Application/A1/out"]; e != (ports.HomeEntry{Kind: ports.HomeLink, Target: "/etc"}) {
		t.Errorf("link: %+v", e)
	}
	if e := got["Library/Group Containers"]; e != (ports.HomeEntry{Kind: ports.HomeLink, Target: "/etc"}) {
		t.Errorf("a scope folder that is a link is listed as the link, never followed: %+v", e)
	}
	if e := got["Containers/Data/Application/A1/Library/Preferences/dev.x.plist"]; e.Kind != ports.HomeFile || e.Size != 5 || e.MtimeNS == 0 {
		t.Errorf("file: %+v", e)
	}
}

// What an app stored in its scene comes back at its next start (kept_scene.h), so a device prepared before it was stored is no
// longer like the live one. UIKit's list of the scenes, written at any start, and the state in a container are not data.
func TestTheKeptSceneIsData(t *testing.T) {
	p := preparedRig(t)
	home := storeHome(t, p, "dev-p1", "dev.x")
	state := filepath.Join(home, filepath.FromSlash("Library/Saved Application State"))
	write(t, filepath.Join(state, "dev.x.savedState", "org.ios-linux-lab.host.scene", "data.data"), "kept")
	write(t, filepath.Join(state, "dev.x.savedState", "KnownSceneSessions", "data.data"), "list")
	write(t, filepath.Join(state, "a file"), "x")
	write(t, filepath.Join(home, filepath.FromSlash("Library/Saved Application State 2/dev.x.savedState/org.ios-linux-lab.host.scene/data.data")), "x")
	got, err := p.StoreHome(context.Background(), ports.StoreRef{Key: "dev-p1", Bundle: "dev.x"})
	if err != nil {
		t.Fatal(err)
	}
	scene := "Library/Saved Application State/dev.x.savedState/org.ios-linux-lab.host.scene"
	if paths := slices.Sorted(maps.Keys(got)); !slices.Equal(paths, []string{scene, scene + "/data.data"}) {
		t.Fatalf("listed %q", paths)
	}
}

func TestTheAppsDocumentsAreData(t *testing.T) {
	p := preparedRig(t)
	home := storeHome(t, p, "dev-p1", "dev.x")
	write(t, filepath.Join(home, filepath.FromSlash("Documents/note.txt")), "n")
	got, err := p.StoreHome(context.Background(), ports.StoreRef{Key: "dev-p1", Bundle: "dev.x"})
	if err != nil {
		t.Fatal(err)
	}
	if paths := slices.Sorted(maps.Keys(got)); !slices.Equal(paths, []string{"Documents", "Documents/note.txt"}) {
		t.Fatalf("listed %q", paths)
	}
}

// A store's home is reached beneath the state folder only: a store named outside it, or whose folder is a link, is refused.
func TestAStoreHomeIsNeverReachedThroughALink(t *testing.T) {
	p := preparedRig(t)
	elsewhere := t.TempDir()
	write(t, filepath.Join(elsewhere, filepath.FromSlash("home/Documents/x")), "x")
	if err := os.MkdirAll(filepath.Join(p.Fork.State, "appdata", "dev-p1"), 0o700); err != nil {
		t.Fatal(err)
	}
	symlink(t, elsewhere, filepath.Join(p.Fork.State, "appdata", "dev-p1", "dev.x"))
	if _, err := p.StoreHome(context.Background(), ports.StoreRef{Key: "dev-p1", Bundle: "dev.x"}); err == nil {
		t.Fatal("a store reached through a link was listed")
	}
	if _, err := p.StoreHome(context.Background(), ports.StoreRef{Key: "..", Bundle: "dev.x"}); err == nil {
		t.Fatal("a store outside appdata was listed")
	}
}

// The core's mark says it prepared a device for an app: only a private file of the account's, in the device's own folder,
// naming that app, counts; a link there never does.
func TestThePreparedMarkIsTheCoresOwnFileOnly(t *testing.T) {
	p := preparedRig(t)
	folder := statelayout.DeviceRoot(p.Fork.State, "dev-p1")
	if err := os.MkdirAll(folder, 0o700); err != nil {
		t.Fatal(err)
	}
	if p.Marked("dev-p1", "dev.x") {
		t.Fatal("marked before any mark")
	}
	if err := p.Mark("dev-p1", "dev.x"); err != nil {
		t.Fatal(err)
	}
	if !p.Marked("dev-p1", "dev.x") || p.Marked("dev-p1", "dev.y") {
		t.Fatal("the mark does not name its app alone")
	}
	p.Unmark("dev-p1")
	if p.Marked("dev-p1", "dev.x") {
		t.Fatal("unmarked device still marked")
	}
	write(t, filepath.Join(p.Fork.State, "elsewhere"), "dev.x")
	symlink(t, filepath.Join(p.Fork.State, "elsewhere"), filepath.Join(folder, preparedMark))
	if p.Marked("dev-p1", "dev.x") {
		t.Fatal("a link counted as the mark")
	}
	if err := p.Mark("dev-p1", "dev.x"); err == nil {
		t.Fatal("the mark was written through a link")
	}
	if p.Marked("../x", "dev.x") || p.Mark("../x", "dev.x") == nil {
		t.Fatal("a mark outside the devices folder")
	}
}

// After a swap each launch's control folder names its teardown save; a launch with no private control folder is refused.
func TestTheSwapNamesEachLaunchsTeardownSave(t *testing.T) {
	p := preparedRig(t)
	run := "20261215T101010Z-abcd"
	if err := os.MkdirAll(filepath.Join(p.Fork.State, "control", run), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := p.SaveAfterSwap(context.Background(), model.NewGuestPath("/anywhere/launch/r/"+run), "/s/appdata/dev/dev.x"); err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(filepath.Join(p.Fork.State, "control", run, swapAppData))
	if err != nil {
		t.Fatal(err)
	}
	var got struct {
		Store string  `json:"store"`
		T     float64 `json:"t"`
	}
	if err := json.Unmarshal(data, &got); err != nil || got.Store != "/s/appdata/dev/dev.x" || got.T == 0 {
		t.Fatalf("swap-appdata.json %s (%v)", data, err)
	}
	if err := p.SaveAfterSwap(context.Background(), model.NewGuestPath("/r/not-a-run"), ""); err == nil {
		t.Fatal("a run of another shape was written")
	}
}

func TestCPUUseIsReadFromTheUnitsCPUStat(t *testing.T) {
	unit := t.TempDir()
	write(t, filepath.Join(unit, "cpu.stat"), "usage_usec 1234\nuser_usec 1000\n")
	if n, err := cpuUsed(unit); err != nil || n != 1234 {
		t.Fatalf("cpuUsed = %d, %v", n, err)
	}
	write(t, filepath.Join(unit, "cpu.stat"), "user_usec 1000\n")
	if _, err := cpuUsed(unit); err == nil {
		t.Fatal("no usage_usec read as a number")
	}
}

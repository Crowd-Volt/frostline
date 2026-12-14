package hostfacts

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/domain/lifecycle"
)

func appLinkBox(t *testing.T, apps []lifecycle.App) (AppLinkRows, string) {
	t.Helper()
	state := t.TempDir()
	agent := filepath.Join(state, "frostline-agent")
	if err := os.Mkdir(agent, 0o700); err != nil {
		t.Fatal(err)
	}
	rows := AppLinkRows{State: state, UID: uint32(os.Getuid()), Apps: func() ([]lifecycle.App, error) { return apps, nil }} //nolint:gosec // a test's own uid
	return rows, filepath.Join(agent, appLinkRows)
}

func registryApp(name, bundle string, filed time.Time) lifecycle.App {
	return lifecycle.App{Name: name, BundleID: &bundle, Clock: &lifecycle.AppClock{Filed: filed}}
}

// A registry app's recorded claim counts only when it was reported after the app was filed (a row from before is an older
// build's), an app with two registry entries is the one filed last, and an app that never reported has no entries.
func TestInstalledClaimsAreTheRowsReportedSinceEachAppWasFiled(t *testing.T) {
	now := time.Now()
	rows, folder := appLinkBox(t, []lifecycle.App{
		registryApp("Toy", "org.example.toy", now.Add(-time.Hour)),
		registryApp("Rival", "org.example.rival", now.Add(-2*time.Hour)),
		registryApp("Rival2", "org.example.rival", now.Add(-time.Minute)),
		registryApp("Fresh", "org.example.fresh", now.Add(time.Hour)), // filed after its row was written: the row is stale
		registryApp("Silent", "org.example.silent", now.Add(-time.Hour)),
		{Name: "NoBundle"},
	})
	for bundle, entries := range map[string][]string{
		"org.example.toy": {"applinks:example.test", "applinks:*.example.test"}, "org.example.rival": {"applinks:rival.test"},
		"org.example.fresh": {"applinks:fresh.test"},
	} {
		if err := rows.Record(t.Context(), bundle, entries); err != nil {
			t.Fatal(err)
		}
	}
	got, err := rows.Installed(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	want := map[string][]string{"org.example.toy": {"applinks:example.test", "applinks:*.example.test"}, "org.example.rival": {"applinks:rival.test"},
		"org.example.fresh": nil, "org.example.silent": nil}
	if len(got) != len(want) {
		t.Fatalf("installed %+v", got)
	}
	for _, app := range got {
		if !slices.Equal(app.Entries, want[app.Bundle]) || (app.Entries == nil) != (want[app.Bundle] == nil) {
			t.Errorf("%s: entries %q, want %q", app.Bundle, app.Entries, want[app.Bundle])
		}
		if app.Bundle == "org.example.rival" && !app.Installed.Equal(now.Add(-time.Minute)) {
			t.Errorf("rival filed %v, want the entry filed last", app.Installed)
		}
	}
	if _, err := os.Stat(filepath.Join(folder, "org.example.toy")); err != nil {
		t.Fatal(err)
	}
}

// A bundle id that is no plain file name is never filed, a linked folder is never written through, and a row that is not a
// lone regular file of the host user's is no claim.
func TestAnAppLinkRowFollowsNoLinkAndTakesNoStrangeName(t *testing.T) {
	rows, folder := appLinkBox(t, []lifecycle.App{registryApp("Toy", "org.example.toy", time.Now().Add(-time.Hour))})
	for _, bad := range []string{"", ".", "..", "../x", "a/b", "-a"} {
		if err := rows.Record(t.Context(), bad, []string{"applinks:example.test"}); err == nil {
			t.Fatalf("%q was filed", bad)
		}
	}
	elsewhere := t.TempDir()
	if err := os.Symlink(elsewhere, folder); err != nil {
		t.Fatal(err)
	}
	if err := rows.Record(t.Context(), "org.example.toy", []string{"applinks:example.test"}); err == nil {
		t.Fatal("a linked folder was written into")
	}
	if err := os.Remove(folder); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(folder, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(elsewhere, "row"), []byte("applinks:example.test"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(elsewhere, "row"), filepath.Join(folder, "org.example.toy")); err != nil {
		t.Fatal(err)
	}
	got, err := rows.Installed(t.Context())
	if err != nil || len(got) != 1 || got[0].Entries != nil {
		t.Fatalf("a linked row was read: %+v %v", got, err)
	}
}

// SEC-3062 F7: a row that is not a lone regular file of the host user's that no one else may write, or that is over the bound, is
// no claim: a hard link, a group-writable file, an oversized file and a FIFO each read as none.
func TestAStrangeAppLinkRowIsNoClaim(t *testing.T) {
	plant := map[string]func(t *testing.T, row string){
		"hard-linked": func(t *testing.T, row string) {
			t.Helper()
			put(t, row, "applinks:example.test")
			if err := os.Link(row, row+".twin"); err != nil {
				t.Fatal(err)
			}
		},
		"group-writable": func(t *testing.T, row string) {
			t.Helper()
			put(t, row, "applinks:example.test")
			if err := os.Chmod(row, 0o664); err != nil { //nolint:gosec // the row under test
				t.Fatal(err)
			}
		},
		"oversized": func(t *testing.T, row string) {
			t.Helper()
			put(t, row, strings.Repeat("applinks:example.test\n", appLinkRowMax/22+1))
		},
		"fifo": func(t *testing.T, row string) {
			t.Helper()
			if err := syscall.Mkfifo(row, 0o600); err != nil {
				t.Fatal(err)
			}
		},
	}
	for name, plantRow := range plant {
		t.Run(name, func(t *testing.T) {
			rows, folder := appLinkBox(t, []lifecycle.App{registryApp("Toy", "org.example.toy", time.Now().Add(-time.Hour))})
			if err := os.Mkdir(folder, 0o755); err != nil { //nolint:gosec // the rows folder, as Record makes it
				t.Fatal(err)
			}
			plantRow(t, filepath.Join(folder, "org.example.toy"))
			got, err := rows.Installed(t.Context())
			if err != nil || len(got) != 1 || got[0].Entries != nil {
				t.Fatalf("a %s row was read: %+v %v", name, got, err)
			}
		})
	}
}

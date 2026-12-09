package hostfacts

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/ports"
)

// clockBook is a store whose only answer is its app records.
type clockBook struct {
	ports.AppBook
	records map[string]ports.AppRecord
	since   time.Time
	err     error
}

func (b clockBook) AppLaunchesSince(context.Context) (time.Time, error) { return b.since, b.err }

func (b clockBook) AppRecords(context.Context) (map[string]ports.AppRecord, error) {
	return b.records, nil
}

// An app row carries when it was filed (its folder's time) and the launch and warning times of its record: what decides
// whether it is unused (lifecycleverbs/unused.go).
func TestReadAppsCarriesEachAppsClock(t *testing.T) {
	state := t.TempDir()
	app := filepath.Join(state, "apps", "cv.app")
	if err := os.MkdirAll(app, 0o700); err != nil {
		t.Fatal(err)
	}
	plist := `<plist><dict><key>CFBundleIdentifier</key><string>com.example.cv</string></dict></plist>`
	if err := os.WriteFile(filepath.Join(app, "Info.plist"), []byte(plist), 0o600); err != nil {
		t.Fatal(err)
	}
	filed := time.Date(2026, 11, 1, 0, 0, 0, 0, time.UTC)
	if err := os.Chtimes(app, filed, filed); err != nil {
		t.Fatal(err)
	}
	launched, warned := filed.Add(48*time.Hour), filed.Add(400*time.Hour)
	since := filed.Add(-24 * time.Hour)
	book := clockBook{records: map[string]ports.AppRecord{"cv": {Entry: "cv", Launched: launched, Warned: warned}}, since: since}
	apps, err := ReadApps(t.Context(), book, state)
	if err != nil || len(apps) != 1 || apps[0].Clock == nil {
		t.Fatalf("%+v %v", apps, err)
	}
	if c := apps[0].Clock; !c.Filed.Equal(filed) || !c.Launched.Equal(launched) || !c.Warned.Equal(warned) || !c.Recorded.Equal(since) {
		t.Fatalf("%+v", c)
	}
	// a store that cannot say since when it keeps launches: the apps are still listed, with no start (never called unused)
	book.err = errors.New("locked")
	apps, err = ReadApps(t.Context(), book, state)
	if err != nil || len(apps) != 1 || !apps[0].Clock.Recorded.IsZero() {
		t.Fatalf("%+v %v", apps, err)
	}
}

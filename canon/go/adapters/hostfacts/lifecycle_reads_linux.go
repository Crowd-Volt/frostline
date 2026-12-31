package hostfacts

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"syscall"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/observe"
	"frostline/ports"
)

// appPlistBytes bounds one Info.plist (frostline_human.APP_PLIST_BYTES).
const appPlistBytes = 1 << 20

// ReadApps lists STATE/apps: the shared apps at the top and each account's own under apps/<account>/, in Python's order
// (sorted names), reading each bundle's Info.plist, and its adder and launch recipe from the store's records.
func ReadApps(ctx context.Context, book ports.AppBook, state string) ([]lifecycle.App, error) {
	records, err := book.AppRecords(ctx)
	if err != nil {
		return nil, fmt.Errorf("read the app records: %w", err)
	}
	kept, err := book.AppLaunchesSince(ctx)
	if err != nil {
		kept = time.Time{} // not known: no app is called unused (lifecycleverbs/unused.go)
	}
	root := filepath.Join(state, "apps")
	top, err := os.ReadDir(root)
	if errors.Is(err, os.ErrNotExist) {
		return []lifecycle.App{}, nil
	}
	if err != nil {
		return nil, fmt.Errorf("list the app registry: %w", err)
	}
	out := []lifecycle.App{}
	add := func(owner, dir string) {
		if app, ok := readApp(owner, dir, records, kept); ok {
			out = append(out, app)
		}
	}
	for _, e := range top {
		p := filepath.Join(root, e.Name())
		switch {
		case strings.HasSuffix(e.Name(), ".app") && isDir(p):
			add("", p)
		case isDir(p) && !strings.HasPrefix(e.Name(), ".") && !strings.HasSuffix(e.Name(), ".app"):
			inner, ierr := os.ReadDir(p)
			if ierr != nil {
				continue
			}
			for _, q := range inner {
				if strings.HasSuffix(q.Name(), ".app") && isDir(filepath.Join(p, q.Name())) {
					add(e.Name(), filepath.Join(p, q.Name()))
				}
			}
		}
	}
	return out, nil
}

func readApp(owner, dir string, records map[string]ports.AppRecord, kept time.Time) (lifecycle.App, bool) {
	info, ok := readRegistryPlist(dir)
	if !ok {
		return lifecycle.App{}, false
	}
	stem := strings.TrimSuffix(filepath.Base(dir), ".app")
	app := lifecycle.App{Name: stem, Path: dir, BundleID: info.BundleID, Version: info.Version, Executable: info.Executable,
		Platforms: info.Platforms, Display: stem}
	if info.DisplayName != nil && *info.DisplayName != "" {
		app.Display = *info.DisplayName
	} else if info.Name != nil && *info.Name != "" {
		app.Display = *info.Name
	}
	entry := stem
	if owner != "" {
		app.Name, app.Owner = owner+"/"+stem, &owner
		entry = owner + "/" + stem
	} else {
		app.Owner = records[entry].AddedBy
		app.Shared = true
	}
	app.Launch = launchSettings(records[entry].Launch)
	app.Clock = &lifecycle.AppClock{Launched: records[entry].Launched, Warned: records[entry].Warned, Recorded: kept}
	if st, err := os.Lstat(dir); err == nil {
		app.Clock.Filed = st.ModTime() // what an add's rename filed: nothing writes at the top of a registry app after that
	}
	return app, true
}

// launchSettings is frostline_human.launch_settings: the recipe the store keeps for the app, without the `_owner` key a team box's
// core wrote beside it (the adder it was filed for; every account has its own registry now) and without the diagnostic words
// an older kit kept in its variant (an up never replays them); nil when there is none.
func launchSettings(stored []byte) json.RawMessage {
	var doc struct {
		Recipe map[string]json.RawMessage `json:"recipe"`
	}
	if json.Unmarshal(stored, &doc) != nil || doc.Recipe == nil {
		return nil
	}
	rest := map[string]json.RawMessage{}
	for k, v := range doc.Recipe {
		if k != "_owner" {
			rest[k] = v
		}
	}
	var variant string
	if json.Unmarshal(rest["variant"], &variant) == nil {
		if kept := lifecycle.WithoutDiagnostics(variant); kept == "" {
			delete(rest, "variant")
		} else if kept != variant {
			rest["variant"], _ = json.Marshal(kept)
		}
	}
	out, err := json.Marshal(map[string]any{"recipe": rest})
	if err != nil {
		return nil
	}
	return out
}

// readAppPlist reads dir/Info.plist as frostline_human.read_app_plist does: a regular file of at most 1 MiB, no link,
// fields of the kinds the kit expects.
func readRegistryPlist(dir string) (observe.AppInfo, bool) {
	bundle, err := filepath.EvalSymlinks(dir)
	if err != nil {
		return observe.AppInfo{}, false
	}
	f, err := os.OpenFile(filepath.Join(bundle, "Info.plist"), os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0) //nolint:gosec // a registry bundle
	if err != nil {
		return observe.AppInfo{}, false
	}
	defer func() { _ = f.Close() }()
	st, err := f.Stat()
	if err != nil || !st.Mode().IsRegular() || st.Size() > appPlistBytes {
		return observe.AppInfo{}, false
	}
	raw, err := io.ReadAll(io.LimitReader(f, appPlistBytes+1))
	if err != nil || len(raw) > appPlistBytes {
		return observe.AppInfo{}, false
	}
	return observe.ParseAppInfo(raw)
}

// ReadDeviceTypes lists the kit's stack/devices/*.json profiles, valid ones only, ordered by width, height and id.
func ReadDeviceTypes(home string) ([]lifecycle.DeviceType, error) {
	paths, err := filepath.Glob(filepath.Join(home, "stack", "devices", "*.json"))
	if err != nil {
		return nil, fmt.Errorf("list the device profiles: %w", err)
	}
	sort.Strings(paths)
	out := []lifecycle.DeviceType{}
	for _, p := range paths {
		raw, err := os.ReadFile(p) //nolint:gosec // a profile file of the kit
		if err != nil {
			continue
		}
		if row, ok := deviceTypeRow(raw); ok {
			out = append(out, row)
		}
	}
	sort.SliceStable(out, func(i, j int) bool {
		a, b := out[i], out[j]
		if a.Points[0] != b.Points[0] {
			return a.Points[0] < b.Points[0]
		}
		if a.Points[1] != b.Points[1] {
			return a.Points[1] < b.Points[1]
		}
		return a.ID < b.ID
	})
	return out, nil
}

// panelOfProfile and postureOfProfile are a profile's panels[] and postures{}, the parts `device posture` needs.
type panelOfProfile struct {
	Chrome json.RawMessage `json:"chrome"`
	Points [2]int          `json:"points"`
	ID     int             `json:"id"`
}

type postureOfProfile struct {
	Regions string `json:"regions"`
	Hinge   struct {
		Angle  float64 `json:"angle"`
		Status int     `json:"status"`
	} `json:"hinge"`
	Panel int `json:"panel"`
}

// posturesOf are the postures of a phone with two screens, none for every other profile: the runner's rule (device_profile.py screens), two
// panels that each say their chrome.
func posturesOf(panels []panelOfProfile, said map[string]postureOfProfile) []lifecycle.Posture {
	if len(panels) != 2 || panels[0].Chrome == nil || panels[1].Chrome == nil {
		return nil
	}
	var out []lifecycle.Posture
	for _, name := range []string{"closed", "half", "open"} {
		p, ok := said[name]
		at := slices.IndexFunc(panels, func(panel panelOfProfile) bool { return panel.ID == p.Panel })
		if !ok || at < 0 {
			return nil
		}
		out = append(out, lifecycle.Posture{Name: name, Regions: p.Regions, Angle: p.Hinge.Angle, Hinge: p.Hinge.Status, Panel: p.Panel, Points: panels[at].Points})
	}
	return out
}

func deviceTypeRow(raw []byte) (lifecycle.DeviceType, bool) {
	var doc struct {
		ID     *string `json:"id"`
		Name   string  `json:"name"`
		Chrome struct {
			SafeAreaPortrait    json.RawMessage `json:"safe_area_portrait"`
			StatusBarHeight     json.RawMessage `json:"status_bar_height"`
			DisplayCornerRadius json.RawMessage `json:"display_corner_radius"`
		} `json:"chrome"`
		Default  json.RawMessage `json:"default"`
		Family   json.RawMessage `json:"family"`
		Identity struct {
			ModelIdentifier json.RawMessage `json:"model_identifier"`
		} `json:"identity"`
		Covers          []struct{ Model string } `json:"covers"`
		RequiresRuntime struct {
			MinVersion json.RawMessage `json:"min_version"`
		} `json:"requires_runtime"`
		Posture    json.RawMessage             `json:"posture"`
		Postures   map[string]postureOfProfile `json:"postures"`
		Panels     []panelOfProfile            `json:"panels"`
		Unmeasured json.RawMessage             `json:"unmeasured"`
		Screen     struct {
			Points     []json.Number   `json:"points"`
			Pixels     []int           `json:"pixels"`
			PPI        json.RawMessage `json:"ppi"`
			DiagonalIn json.RawMessage `json:"diagonal_in"`
			Scale      int             `json:"scale"`
		} `json:"screen"`
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	if dec.Decode(&doc) != nil || doc.ID == nil || len(doc.Screen.Points) != 2 {
		return lifecycle.DeviceType{}, false
	}
	pts := make([]int, 0, 2)
	for _, n := range doc.Screen.Points {
		v, err := n.Int64()
		if err != nil {
			return lifecycle.DeviceType{}, false
		}
		pts = append(pts, int(v))
	}
	if len(pts) != 2 || pts[0] < 200 || pts[0] > 2000 || pts[1] < 200 || pts[1] > 3000 {
		return lifecycle.DeviceType{}, false
	}
	row := lifecycle.DeviceType{ID: *doc.ID, Name: doc.Name, Family: doc.Family, Points: pts, Pixels: doc.Screen.Pixels, Scale: doc.Screen.Scale,
		PPI: doc.Screen.PPI, DiagonalIn: doc.Screen.DiagonalIn, ModelIdentifier: doc.Identity.ModelIdentifier,
		SafeAreaPortrait: doc.Chrome.SafeAreaPortrait, StatusBarHeight: doc.Chrome.StatusBarHeight,
		DisplayCornerRadius: doc.Chrome.DisplayCornerRadius, RequiresRuntime: doc.RequiresRuntime.MinVersion, Posture: doc.Posture,
		Unmeasured: doc.Unmeasured, Covers: []string{}, Postures: posturesOf(doc.Panels, doc.Postures)}
	if row.Name == "" {
		row.Name = row.ID
	}
	if string(doc.Default) == "true" {
		row.Default = true
	}
	if row.Scale == 0 {
		row.Scale = 3
	}
	if len(row.Pixels) == 0 {
		row.Pixels = []int{402 * 3, 874 * 3}
	}
	if len(row.Unmeasured) == 0 || string(row.Unmeasured) == "null" {
		row.Unmeasured = json.RawMessage("[]")
	}
	for _, c := range doc.Covers {
		if c.Model != "" {
			row.Covers = append(row.Covers, c.Model)
		}
	}
	sum := sha256Hex(raw)
	row.ProfileSHA256 = sum
	return row, true
}

func sha256Hex(b []byte) string {
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:])
}

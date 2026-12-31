package lifecycleverbs

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"log/slog"
	"maps"
	"path/filepath"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/internal/sampler"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Prepared keeps a device's prepared devices (bet2, zero relaunch). A flow's launchApp on a live named device restarts the app
// (lifecycle relaunch, about 5.6 s, of which a new app process takes 2-3 s however it is started: MEASURED). So the app is
// started before it is asked for: a prepared device is a fork of the device (Fork: the device's app, its launch options and its
// app data as of then, started again), frozen once its launch unit is still (systemd's freezer, Pauser). A
// launchApp that a prepared device matches thaws it and takes it over in place of a relaunch (`_session prepared-take`, which
// the Python flow step calls):
//
//	match  same app build (receipt), same launch options, and the device's live app data is the data the fork started from
//	       (every entry of the live home, by kind, size, modification time and link target, but what a launch remakes);
//	       else the step relaunches as before and says why
//	thaw   the prepared device is resumed
//	swap   one store transaction exchanges the two session records (Session.swap): the device now names the prepared
//	       session, the prepared name the used one; each supervisor follows its own session id
//	data   the taken session saves its app data to the device's store at its end, the used one saves none: its data is the
//	       seed the taken one started from (swap-appdata.json in each launch's control folder, which run.sh reads)
//	end    the used session goes down in the background, and a refill prepares the next device
//	over   a device whose session ends takes its prepared devices with it (retire): a down, its time limit, an app that quit,
//	       and a warm-pool standby that took its name since (servesNone); `down` waits for them. A device whose supervisor was killed is over once its record says so (the next down or core)
//
// A refill (`_session prepared-refill`, after a launch, and after each take) runs in the core, one at a time per device: it waits
// for the device to be ready, picks free names, forks them at once, waits for each fork to be still and freezes it. A name whose
// saved data an earlier prepared device left is cleared first, only when the core's mark in its folder says the core prepared it.
type Prepared struct {
	Host   ports.PreparedHost
	Pauser ports.DevicePauser
	Saved  ports.SavedData
	// Sessions is the session store as `_session` serves it: the records, their merges and the swap.
	Sessions *Session
	// Fork and Down are the verbs' own handlers, lent as Fork lends up and down.
	Fork, Down             service.Handler
	DecodeFork, DecodeDown service.ArgsDecoder
	// Forget drops the pause gate's cached answer for a device (nil: no gate).
	Forget func(device string)
	// Now is the clock (nil: time.Now).
	Now     func() time.Time
	refills map[string]bool // the devices a refill runs for: true asks it to look once more when it ends
	// held are the prepared sessions a take or a stop has in hand, by session id (hold).
	held map[string]preparedHold
	// making are the prepared names whose fork runs (prepareOne), by name: a retire stops one whose launch has begun.
	making  map[string]preparedMaking
	halts   int            // the `down --all` calls running (Halt): no refill starts, and none forks again
	work    sync.WaitGroup // the background work: downs and refills
	watches sync.WaitGroup // one per prepared device that is up (watch), and one per stop of retire
	mu      sync.Mutex     // guards refills, halts and held
}

// preparedMaking is one prepared device being made: whose it is, and when its fork began.
type preparedMaking struct {
	since  time.Time
	device string
}

// preparedHold is one hold of a prepared session: whose prepared device it is, and a channel closed once it is let go.
type preparedHold struct {
	done   chan struct{}
	device string
}

// preparedDepth is how many prepared devices a device keeps; Refill prepares as many as are missing at once.
const preparedDepth = 1

const (
	// preparedNames is how many names a device's prepared devices take turns with (NAME-p1..p9): a taken one's session runs on
	// under the device's name in the folder it started in, and the used one holds its name until its down ends.
	preparedNames = 9
	// preparedReadyWait bounds a refill's wait for its device to be ready (a native relaunch may still run).
	preparedReadyWait = 2 * time.Minute
	// preparedRefillMax bounds one refill, its forks, waits and freezes included.
	preparedRefillMax = 10 * time.Minute
	// preparedDiffNames is how many differing paths a stale prepared device's answer names.
	preparedDiffNames = 6
)

// preparedAsk is the flow step's `--doc`: whether its launchApp clears the app's data, and whether it is plain (no launch
// arguments, variant or status bar time of its own).
type preparedAsk struct {
	ClearState bool `json:"clear_state"`
	Plain      bool `json:"plain"`
	// ForgetScene: a test's first start of the app, which gets nothing back of the app's scene from before the test.
	ForgetScene bool `json:"forget_scene"`
}

// preparedTake is a take's answer, which the flow step puts in its detail.
type preparedTake struct {
	Why     string  `json:"why,omitempty"`
	From    string  `json:"from,omitempty"`
	Used    string  `json:"used,omitempty"`
	Stale   string  `json:"stale,omitempty"`
	CheckMS float64 `json:"check_ms,omitempty"`
	ThawMS  float64 `json:"thaw_ms,omitempty"`
	SwapMS  float64 `json:"swap_ms,omitempty"`
	TakeMS  float64 `json:"take_ms,omitempty"`
	Swapped bool    `json:"swapped"`
}

// preparedNote is a prepared device's `prepared` field in its session record.
type preparedNote struct {
	For      string  `json:"for"`
	Seed     string  `json:"seed"`
	ForkedAt float64 `json:"forked_at"`
	FrozenAt float64 `json:"frozen_at,omitempty"`
	PrepareS float64 `json:"prepare_s,omitempty"`
	ForkS    float64 `json:"fork_s,omitempty"`
	StillS   float64 `json:"still_s,omitempty"`
	PauseS   float64 `json:"pause_s,omitempty"`
	Still    bool    `json:"still,omitempty"`
}

// preparedRecord is what a take and a refill read of a session record.
type preparedRecord struct {
	Prepared *preparedNote   `json:"prepared"`
	AppRun   model.GuestPath `json:"app_run"`
	UpWords  struct {
		Words map[string]any `json:"words"`
	} `json:"up_words"`
	App struct {
		Receipt string `json:"receipt_sha256"`
		Bundle  string `json:"bundle_id"`
	} `json:"app"`
	DeviceType struct {
		Profile string `json:"profile_sha256"`
	} `json:"device_type"`
	AppData struct {
		Store string `json:"store"`
	} `json:"app_data"`
	ID      string `json:"id"`
	Phase   string `json:"state"`
	Variant string `json:"variant"`
	StopDir string `json:"stop_dir"`
	// AtState is up --state's note: a device brought to a flow run's state keeps no prepared devices (a copy of the state is a
	// device of its own, and a forked first screen is not the state).
	AtState json.RawMessage `json:"at_state"`
	// Standby is the warm pool's note: a standby no launch has claimed yet has none of its claimed_at.
	Standby json.RawMessage `json:"standby"`
	// TUp is when the session's launch began, in seconds since 1970.
	TUp float64 `json:"t_up"`
}

// servesNone says whether a device's record (nil: it has none) is no session its prepared devices serve: one that is over, or a
// warm-pool standby no launch has claimed. A `down` of the device asks the pool for one, which is up under the device's name about
// 3 s later: MEASURED kit-cut lab 14 12-17, kit 4.38.46, s46r0's down returned at 13:40:03.1 and its standby launched at 13:40:05.9;
// the prepared device that was still being forked then (it ended at 13:40:07) read a device that was up, froze, and stayed up until
// the `down --all` a minute later, which a frozen NAME-p1 left behind makes `update` and a warm `app add` refuse. A claimed
// standby is the launch that claimed it, which a refill after it prepares for.
func (r *preparedRecord) servesNone() bool {
	return r == nil || recordOver(r.Phase) || r.Phase == "standby" || given(r.Standby) && claimedAt(r.Standby) == 0
}

// folder is the device folder the session was started in (its supervisor's, which holds that name's locks): the key it was
// started under, which a swap does not move (the supervisor records it as stop_dir).
func (r *preparedRecord) folder(key string) string {
	if r.StopDir != "" {
		return filepath.Base(r.StopDir)
	}
	return key
}

// preparedFor is the record's prepared note when it is a prepared device of device.
func (r *preparedRecord) preparedFor(device string) *preparedNote {
	if r.Prepared != nil && r.Prepared.For == device {
		return r.Prepared
	}
	return nil
}

// launchKey is what a launch of the app must share with a prepared one: the build and every launch option it set (a fork's up
// names only its app, a plain one every flag, false; the app's name and the minutes are left aside).
type launchKey struct {
	words                     map[string]any
	receipt, variant, profile string
}

func (r *preparedRecord) launchKey() launchKey {
	words := map[string]any{}
	for k, v := range r.UpWords.Words {
		if k != "minutes" && k != "target" && k != "app" && k != "own_localhost" && k != "machine_localhost" && !unset(v) { // (whose localhost: the variant says it)
			words[k] = v
		}
	}
	return launchKey{words: words, receipt: r.App.Receipt, variant: r.Variant, profile: r.DeviceType.Profile}
}

func (k *launchKey) same(o *launchKey) bool {
	return k.receipt == o.receipt && k.variant == o.variant && k.profile == o.profile && reflect.DeepEqual(k.words, o.words)
}

// unset is a launch option's value that sets nothing: null, false, "", 0, [] or {}.
func unset(v any) bool {
	switch x := v.(type) {
	case nil:
		return true
	case bool:
		return !x
	case string:
		return x == ""
	case float64:
		return x == 0
	case []any:
		return len(x) == 0
	case map[string]any:
		return len(x) == 0
	}
	return false
}

// preparedNamesOf are the names a prepared device of device may take: DEVICE-p1..p9, cut to fit the device name limit. An agent
// session's own device gives its name without the a- (an a-ID-p1 would read as another session's own device).
func preparedNamesOf(device string) []string {
	base := strings.TrimPrefix(device, "a-")
	base = base[:min(len(base), forkNameMax-len("-p9"))]
	out := make([]string, 0, preparedNames)
	for n := 1; n <= preparedNames; n++ {
		out = append(out, base+"-p"+strconv.Itoa(n))
	}
	return out
}

// preparedOff says whether device has no prepared devices: the session started without --device and Frostline's own
// background devices.
func preparedOff(device string) bool {
	return device == "" || device == soloKey || device == ports.SoloDevice || device == bgDevice || device == lsDevice
}

func (p *Prepared) now() time.Time {
	if p.Now != nil {
		return p.Now()
	}
	return time.Now()
}

func sinceMS(from, to time.Time) float64 { return float64(to.Sub(from).Microseconds()) / 1000 }

func seconds(d time.Duration) float64 { return float64(d.Milliseconds()) / 1000 }

// records are every session record, by key; a record that cannot be read as one is kept as a session in an unknown state, so
// its name counts as taken.
func (p *Prepared) records(ctx context.Context) (map[string]*preparedRecord, error) {
	raw, err := p.Sessions.Store.Sessions(ctx)
	if err != nil {
		return nil, fmt.Errorf("read the session records: %w", err)
	}
	out := make(map[string]*preparedRecord, len(raw))
	for key, doc := range raw {
		rec := &preparedRecord{}
		if json.Unmarshal(doc, rec) != nil {
			rec = &preparedRecord{Phase: "unknown"}
		}
		out[key] = rec
	}
	return out, nil
}

// poolEntry is one prepared device: its name and its record.
type poolEntry struct {
	rec *preparedRecord
	key string
}

// pool are device's prepared devices that are not over (starting, ready or frozen), frozen first, oldest first. A used session
// swapped out to a prepared name was started in another folder, and is never one.
func preparedPool(all map[string]*preparedRecord, device string) []poolEntry {
	var out []poolEntry
	for _, key := range preparedNamesOf(device) {
		rec, ok := all[key]
		if !ok || rec.folder(key) != key || rec.preparedFor(device) == nil || recordOver(rec.Phase) {
			continue
		}
		out = append(out, poolEntry{key: key, rec: rec})
	}
	slices.SortStableFunc(out, func(a, b poolEntry) int {
		fa, fb := a.rec.Prepared.FrozenAt, b.rec.Prepared.FrozenAt
		switch {
		case fa == fb:
			return 0
		case fa == 0:
			return 1
		case fb == 0 || fa < fb:
			return -1
		}
		return 1
	})
	return out
}

// preparedBusy are the names a session that is not over holds: its key and the folder it was started in.
func preparedBusy(all map[string]*preparedRecord) map[string]bool {
	out := map[string]bool{}
	for key, rec := range all {
		if rec.Phase != "ended" && rec.Phase != "failed" {
			out[key], out[rec.folder(key)] = true, true
		}
	}
	return out
}

// homeDigest is a home listing's digest: every entry, sorted by path.
func homeDigest(listing ports.HomeListing) string {
	sum := sha256.New()
	for _, path := range slices.Sorted(maps.Keys(listing)) {
		e := listing[path]
		_, _ = fmt.Fprintf(sum, "%q %c %d %d %q\n", path, e.Kind, e.Size, e.MtimeNS, e.Target)
	}
	return hex.EncodeToString(sum.Sum(nil))
}

// homeDifferences are the paths (sorted) whose entry differs between two home listings.
func homeDifferences(a, b ports.HomeListing) []string {
	paths := maps.Keys(a)
	all := slices.Collect(paths)
	for path := range b {
		if _, ok := a[path]; !ok {
			all = append(all, path)
		}
	}
	slices.Sort(all)
	out := []string{}
	for _, path := range all {
		ea, inA := a[path]
		eb, inB := b[path]
		if inA != inB || ea != eb {
			out = append(out, path)
		}
	}
	return out
}

// keepsScene is whether a home holds what the app bundle stored in its scene (appdata.py, KEPT_SCENE).
func keepsScene(home ports.HomeListing, bundle string) bool {
	_, kept := home["Library/Saved Application State/"+bundle+".savedState/org.ios-linux-lab.host.scene/data.data"]
	return kept
}

// Take is a launchApp's prepared device: thawed and swapped in for device's session, which is then downed in the background
// with a refill after it. An answer that is not swapped changed nothing (the caller relaunches), and says why; a device with no
// prepared devices answers nothing.
func (p *Prepared) Take(ctx context.Context, c *service.Request, device string, ask preparedAsk) preparedTake {
	started := p.now()
	switch {
	case preparedOff(device):
		return preparedTake{}
	case ask.ClearState:
		return preparedTake{Why: "clearState: a prepared device starts from the device's data, not from none"}
	case !ask.Plain:
		return preparedTake{Why: "a launch with its own arguments, variant or status bar time is relaunched"}
	}
	all, err := p.records(ctx)
	if err != nil {
		return preparedTake{Why: err.Error()}
	}
	cur, ok := all[device]
	if !ok || cur.Phase != "ready" {
		return preparedTake{Why: "device " + device + " is not running an app"}
	}
	want := cur.launchKey()
	why := "no prepared device yet"
	for _, entry := range preparedPool(all, device) {
		key, rec := entry.key, entry.rec
		if rec.Phase != "ready" || rec.Prepared.FrozenAt == 0 {
			why = key + " is still being prepared"
			continue
		}
		if have := rec.launchKey(); !have.same(&want) {
			why = key + " has other launch options or another build"
			continue
		}
		release, ok := p.hold(device, rec.ID)
		if !ok {
			why = key + " is being stopped"
			continue
		}
		return p.takeOne(ctx, c, device, key, ask, cur, rec, started, release)
	}
	return preparedTake{Why: why}
}

// takeOne checks the app data, thaws the prepared device key and swaps it in for device's session cur. It lets the prepared
// session go (release) when it returns, a panic included, or, when it is stale, once its stop has ended: a `down` waits for that.
func (p *Prepared) takeOne(ctx context.Context, c *service.Request, device, key string, ask preparedAsk, cur, rec *preparedRecord, started time.Time,
	release func()) preparedTake {
	stopping := false
	defer func() {
		if !stopping {
			release()
		}
	}()
	live, err := p.Host.LiveHome(ctx, model.DeviceID(device))
	if err != nil {
		return preparedTake{Why: "the live app data could not be read (" + err.Error() + ")"}
	}
	if ask.ForgetScene && keepsScene(live, rec.App.Bundle) { // it was started with that state, as the app's data had it
		return preparedTake{Why: "a test's first start, and the app's kept scene is from before it"}
	}
	if homeDigest(live) != rec.Prepared.Seed {
		diff := "?"
		if seed, serr := p.Host.StoreHome(ctx, ports.StoreRef{Key: lifecycle.StoreKey(key, rec.Variant), Bundle: rec.App.Bundle}); serr == nil {
			diffs := homeDifferences(live, seed)
			diff = fmt.Sprintf("%d entries: %s", len(diffs), strings.Join(diffs[:min(len(diffs), preparedDiffNames)], ", "))
		}
		id := rec.ID
		stopping = true
		p.work.Go(func() { // the stale one goes, then the next is prepared from the data as it is now
			bg := context.WithoutCancel(ctx)
			func() {
				defer release()
				if _, rerr := p.Pauser.Resume(bg, model.DeviceID(key)); rerr == nil {
					p.forget(key)
				}
				p.down(bg, c, key, id)
			}()
			p.Refill(bg, c, device)
		})
		return preparedTake{Why: "the app data changed since " + key + " was prepared (" + diff + ")", Stale: key}
	}
	checked := p.now()
	if _, thawErr := p.Pauser.Resume(ctx, model.DeviceID(key)); thawErr != nil {
		return preparedTake{Why: key + " could not be thawed (" + thawErr.Error() + ")"}
	}
	p.forget(key)
	thawed := p.now()
	swapped, err := p.Sessions.swap(ctx, device, key, cur.ID, rec.ID)
	if err != nil || !swapped {
		_, _ = p.Pauser.Pause(ctx, model.DeviceID(key))
		p.forget(key)
		why := device + " or " + key + " changed while the swap was made"
		if err != nil {
			why = "the swap was refused (" + err.Error() + ")"
		}
		return preparedTake{Why: why}
	}
	p.forget(device)
	done := p.now()
	for _, save := range []struct {
		run   model.GuestPath
		store string
	}{{rec.AppRun, cur.AppData.Store}, {cur.AppRun, ""}} {
		if err := p.Host.SaveAfterSwap(ctx, save.run, save.store); err != nil {
			slog.Warn("prepared: the teardown save after a swap could not be named", "device", device, "store", save.store, "err", err)
		}
	}
	used := cur.ID
	p.work.Go(func() {
		bg := context.WithoutCancel(ctx)
		p.Refill(bg, c, device)
		p.down(bg, c, key, used)
	})
	return preparedTake{Swapped: true, From: key, Used: key, CheckMS: sinceMS(started, checked), ThawMS: sinceMS(checked, thawed),
		SwapMS: sinceMS(thawed, done), TakeMS: sinceMS(started, p.now())}
}

func (p *Prepared) forget(device string) {
	if p.Forget != nil {
		p.Forget(device)
	}
}

// down stops session id on device, with no warm-pool refill for it, as the caller's own call.
func (p *Prepared) down(ctx context.Context, c *service.Request, device, id string) {
	if p.DecodeDown == nil {
		return
	}
	raw, _ := json.Marshal(map[string]any{"session": id, "no_refill": true}) //nolint:errchkjson // plain values
	args, err := p.DecodeDown(raw)
	if err != nil {
		slog.Warn("prepared: down", "device", device, "err", err)
		return
	}
	if reply, derr := p.Down(ctx, lentCall(c, device, "down", args)); derr != nil || reply.Err != nil {
		slog.Warn("prepared: down", "device", device, "err", derr, "reply", reply.Err)
	}
}

// Refill prepares device's missing prepared devices in the background, as the caller's own calls. One refill runs per device:
// a refill asked for while one runs makes that one look once more when it ends.
func (p *Prepared) Refill(ctx context.Context, c *service.Request, device string) bool {
	if preparedOff(device) || p.DecodeFork == nil || p.DecodeDown == nil {
		return false
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.halts > 0 {
		return false
	}
	if _, running := p.refills[device]; running {
		p.refills[device] = true
		return true
	}
	if p.refills == nil {
		p.refills = map[string]bool{}
	}
	p.refills[device] = false
	bg, cancel := context.WithTimeout(context.WithoutCancel(ctx), preparedRefillMax)
	p.work.Go(func() {
		defer cancel()
		for {
			p.refill(bg, c, device)
			p.mu.Lock()
			again := p.refills[device]
			if again {
				p.refills[device] = false
			} else {
				delete(p.refills, device)
			}
			p.mu.Unlock()
			if !again {
				return
			}
		}
	})
	return true
}

// The outcomes of one prepared device's preparation.
const (
	prepOK     = "ok"
	prepBusy   = "busy" // the name is not free yet (an up or a down of it has not let go)
	prepFailed = "failed"
)

// refill forks device into free prepared names until preparedDepth are prepared; the missing ones are prepared at once (each
// fork holds the parent for its copy only).
func (p *Prepared) refill(ctx context.Context, c *service.Request, device string) {
	tried := map[string]bool{}
	for range preparedNames {
		if p.halted() {
			return
		}
		cur, ready := p.awaitReady(ctx, device)
		if !ready || len(cur.AtState) > 0 && string(cur.AtState) != "null" {
			return
		}
		all, err := p.records(ctx)
		if err != nil {
			slog.Warn("prepared: refill", "device", device, "err", err)
			return
		}
		need := preparedDepth - len(preparedPool(all, device))
		if need <= 0 {
			return
		}
		busy := preparedBusy(all)
		var picks []string
		for _, name := range preparedNamesOf(device) {
			if len(picks) < need && !busy[name] && !tried[name] && name != device && p.clearLeftover(ctx, name, cur.App.Bundle) {
				picks = append(picks, name)
			}
		}
		if len(picks) == 0 {
			slog.Warn("prepared: no free prepared name", "device", device)
			return
		}
		results := make([]string, len(picks))
		var wg sync.WaitGroup
		for i, name := range picks {
			wg.Go(func() { results[i] = p.prepareOne(ctx, c, device, name, cur.App.Bundle) })
		}
		wg.Wait()
		progress := false
		for i, r := range results {
			tried[picks[i]] = tried[picks[i]] || r == prepBusy
			progress = progress || r != prepFailed
		}
		if !progress {
			return
		}
	}
}

// awaitReady is device's record once it is ready, waiting for it (a relaunch may still run), at most preparedReadyWait.
func (p *Prepared) awaitReady(ctx context.Context, device string) (preparedRecord, bool) {
	ctx, cancel := context.WithTimeout(ctx, preparedReadyWait)
	defer cancel()
	for {
		changed := p.Sessions.Changed(storeKey(device)) // taken before the read: a write between the two is not missed
		raw, found, err := p.Sessions.Get(ctx, device)
		var rec preparedRecord
		if err != nil || !found || json.Unmarshal(raw, &rec) != nil || rec.servesNone() {
			return rec, false
		}
		if rec.Phase == "ready" {
			return rec, true
		}
		select {
		case <-changed:
		case <-ctx.Done():
			return rec, false
		}
	}
}

// clearLeftover says whether name can take a fork of bundle: it keeps no saved data of the app, or only what an earlier prepared
// device left there (the core's mark in its folder says so; a fork never replaces data), which is removed. Anyone else's data is
// never touched.
func (p *Prepared) clearLeftover(ctx context.Context, name, bundle string) bool {
	stores, err := p.Saved.Stores(ctx)
	if err != nil {
		return false
	}
	stores = slices.DeleteFunc(slices.Clone(stores), func(s appdata.Store) bool { return !ofDevice(s.Key, name) || s.Bundle != bundle })
	if len(stores) == 0 {
		return true
	}
	if !p.Host.Marked(name, bundle) {
		return false
	}
	for i := range stores {
		if _, err := p.Saved.Clear(ctx, ports.StoreRef{Key: stores[i].Key, Bundle: bundle}, false, false); err != nil {
			slog.Warn("prepared: an earlier prepared device's data could not be removed", "device", name, "err", err)
			return false
		}
	}
	p.Host.Unmark(name)
	return true
}

// prepareOne forks device as name, waits for its still first screen and freezes it.
func (p *Prepared) prepareOne(ctx context.Context, c *service.Request, device, name, bundle string) string {
	started := p.now()
	defer p.makes(name, device, started)()
	raw, _ := json.Marshal(map[string]any{"name": name}) //nolint:errchkjson // a string
	args, err := p.DecodeFork(raw)
	if err != nil {
		slog.Warn("prepared: fork", "device", name, "err", err)
		return prepFailed
	}
	reply, err := p.Fork(ctx, lentCall(c, device, "fork", args))
	forked := p.now()
	switch {
	case err == nil && reply.Err != nil && reply.Err.Code == wire.CodeBusy:
		return prepBusy
	case err != nil || reply.Err != nil:
		slog.Warn("prepared: fork", "device", name, "err", err, "reply", reply.Err)
		return prepFailed
	}
	doc, found, err := p.Sessions.Get(ctx, name)
	var rec preparedRecord
	if err != nil || !found || json.Unmarshal(doc, &rec) != nil || rec.ID == "" {
		slog.Warn("prepared: the fork's record cannot be read", "device", name, "err", err)
		return prepFailed
	}
	if markErr := p.Host.Mark(name, bundle); markErr != nil { // its data may be removed once it is over
		slog.Warn("prepared: mark", "device", name, "err", markErr)
	}
	fail := func(what string, err error) string {
		slog.Warn("prepared: "+what+"; ending it", "device", name, "err", err)
		p.down(context.WithoutCancel(ctx), c, name, rec.ID)
		return prepFailed
	}
	if why := p.unwanted(ctx, device); why != "" {
		return fail(why+" while it was forked", nil)
	}
	seed, err := p.Host.StoreHome(ctx, ports.StoreRef{Key: lifecycle.StoreKey(name, rec.Variant), Bundle: bundle})
	if err != nil {
		return fail("the seed cannot be read", err)
	}
	note := preparedNote{For: device, Seed: homeDigest(seed), ForkedAt: unixSeconds(started)}
	if err = p.note(ctx, name, rec.ID, &note); err != nil {
		return fail("the record cannot be written", err)
	}
	still, err := p.Host.Settle(ctx, model.DeviceID(name))
	if err != nil {
		return fail("its stillness cannot be read", err)
	}
	settled := p.now()
	if _, err = p.Pauser.Pause(ctx, model.DeviceID(name)); err != nil {
		return fail("it cannot be paused", err)
	}
	p.forget(name)
	if why := p.unwanted(ctx, device); why != "" {
		return fail(why+" while it was prepared", nil)
	}
	frozen := p.now()
	note.FrozenAt, note.Still = unixSeconds(frozen), still
	note.PrepareS, note.ForkS, note.StillS, note.PauseS = seconds(frozen.Sub(started)), seconds(forked.Sub(started)),
		seconds(settled.Sub(forked)), seconds(frozen.Sub(settled))
	if err = p.note(ctx, name, rec.ID, &note); err != nil {
		return fail("the record cannot be written", err)
	}
	slog.Info("prepared: a device is prepared", "device", name, "for", device, "prepare_s", note.PrepareS, "fork_s", note.ForkS,
		"still_s", note.StillS, "pause_s", note.PauseS, "still", still)
	p.watches.Go(func() { p.watch(context.WithoutCancel(ctx), c, device, name, rec.ID) })
	return prepOK
}

const (
	// preparedRetry is how long a watch waits after a read or a stop that failed; preparedRetires bounds its stops.
	preparedRetry   = 5 * time.Second
	preparedRetires = 3
	// preparedRetireWait bounds a `down`'s wait for its prepared devices, whose stops go on past it; preparedRetireSpare is what
	// it leaves of the call's deadline for the answer.
	preparedRetireWait  = 30 * time.Second
	preparedRetireSpare = 2 * time.Second
)

// AtStart watches the prepared devices a core that ended left, as the one that made them did.
func (p *Prepared) AtStart(ctx context.Context) {
	if p == nil {
		return
	}
	all, err := p.records(ctx)
	if err != nil {
		slog.Warn("prepared: the devices an earlier core prepared are not watched", "err", err)
		return
	}
	devices := map[string]bool{}
	for _, rec := range all {
		if rec.Prepared != nil {
			devices[rec.Prepared.For] = true
		}
	}
	for device := range devices {
		for _, entry := range preparedPool(all, device) {
			p.watches.Go(func() { p.watch(ctx, &service.Request{}, device, entry.key, entry.rec.ID) })
		}
	}
}

// watch retires device's prepared session id at name once device serves none (servesNone), however its session ended: a down,
// its time limit, an app that quit, a warm-pool standby in its place. It ends when name no longer holds id (a take swapped it in, or it was stopped). A read or a stop that
// failed is tried again.
func (p *Prepared) watch(ctx context.Context, c *service.Request, device, name, id string) {
	again := &sampler.Backoff{Steps: []time.Duration{preparedRetry}}
	for retires := 0; ; {
		deviceChanged, nameChanged := p.Sessions.Changed(storeKey(device)), p.Sessions.Changed(storeKey(name)) // before the reads
		held, err := p.holds(ctx, name, id)
		if err == nil && !held {
			return
		}
		var cur *preparedRecord
		if err == nil {
			cur, err = p.session(ctx, device)
		}
		switch {
		case err != nil:
			slog.Warn("prepared: a watched device's record cannot be read; trying again", "device", device, "prepared", name, "err", err)
		case cur.servesNone():
			p.retire(ctx, c, device)
			if held, err = p.holds(ctx, name, id); err == nil && !held {
				return
			}
			if retires++; retires == preparedRetires {
				slog.Warn("prepared: could not be stopped; it ends at its own time limit", "prepared", name, "for", device)
				return
			}
		default:
			retires = 0 // the device is up: its next end gets its own tries
			select {
			case <-deviceChanged:
				continue
			case <-nameChanged:
				continue
			case <-ctx.Done():
				return
			}
		}
		if again.Wait(ctx) != nil {
			return
		}
	}
}

// holds says whether the session at name is still the prepared one id, and not over.
func (p *Prepared) holds(ctx context.Context, name, id string) (bool, error) {
	cur, err := p.session(ctx, name)
	return err == nil && cur != nil && cur.ID == id && !recordOver(cur.Phase), err
}

// session is device's session record, nil when it has none.
func (p *Prepared) session(ctx context.Context, device string) (*preparedRecord, error) {
	raw, found, err := p.Sessions.Get(ctx, device)
	if err != nil || !found {
		return nil, err
	}
	rec := &preparedRecord{}
	if err := json.Unmarshal(raw, rec); err != nil {
		return nil, fmt.Errorf("the session record of %s: %w", device, err)
	}
	return rec, nil
}

// hold takes device's prepared session id for a take or a stop, until release; false while another has it. So no take swaps in a
// session that is being stopped, and no stop begins on one that is being swapped in.
func (p *Prepared) hold(device, id string) (release func(), ok bool) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if _, taken := p.held[id]; taken {
		return nil, false
	}
	if p.held == nil {
		p.held = map[string]preparedHold{}
	}
	done := make(chan struct{})
	p.held[id] = preparedHold{device: device, done: done}
	return func() {
		p.mu.Lock()
		delete(p.held, id)
		p.mu.Unlock()
		close(done)
	}, true
}

// makes notes name as a prepared device of device whose fork began at since, until the returned func.
func (p *Prepared) makes(name, device string, since time.Time) (done func()) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.making == nil {
		p.making = map[string]preparedMaking{}
	}
	p.making[name] = preparedMaking{device: device, since: since}
	return func() {
		p.mu.Lock()
		delete(p.making, name)
		p.mu.Unlock()
	}
}

// beingMade are device's prepared devices whose fork still runs and whose launch has begun: the session at the name was started
// in its own folder no sooner than the fork, and has no prepared note yet (one that has is in the pool). Its stop cancels the
// launch, so a `down` of the device does not leave it to come up and be seen only once its fork ends: MEASURED lab 14 12-17, a
// fork that read the warm pool's standby as its device went down only 4-6 s after the device's `down`.
func (p *Prepared) beingMade(all map[string]*preparedRecord, device string) []poolEntry {
	p.mu.Lock()
	defer p.mu.Unlock()
	var out []poolEntry
	for name, m := range p.making {
		rec, ok := all[name]
		if m.device != device || !ok || rec.ID == "" || rec.Prepared != nil || rec.folder(name) != name || recordOver(rec.Phase) ||
			rec.TUp < unixSeconds(m.since) {
			continue
		}
		out = append(out, poolEntry{key: name, rec: rec})
	}
	slices.SortFunc(out, func(a, b poolEntry) int { return strings.Compare(a.key, b.key) })
	return out
}

// heldOf are the holds of device's prepared sessions.
func (p *Prepared) heldOf(device string) []chan struct{} {
	p.mu.Lock()
	defer p.mu.Unlock()
	var out []chan struct{}
	for _, h := range p.held {
		if h.device == device {
			out = append(out, h.done)
		}
	}
	return out
}

// Retire stops device's prepared devices when device itself is over, and returns once they are stopped, at most within later; a
// device that is up keeps them. `down` calls it: a frozen NAME-p1 left behind its device served no one, held its memory until its
// own time limit and made every solo launch on the box refuse. MEASURED on CI runners, 12-16/17: 4 of them from the job before
// made `app add` skip its warm launch, so every launch of the new build took about 2 s longer. It answers the names of those that
// are still up: a stop that failed, or one that did not end in time and goes on.
func (p *Prepared) Retire(ctx context.Context, c *service.Request, device string, within time.Duration) []string {
	if p == nil || preparedOff(device) {
		return nil
	}
	within = min(within, preparedRetireWait)
	if end, bounded := ctx.Deadline(); bounded {
		within = min(within, time.Until(end)-preparedRetireSpare)
	}
	ctx, cancel := context.WithTimeout(ctx, max(within, 0))
	defer cancel()
	p.retire(ctx, c, device)
	return p.left(context.WithoutCancel(ctx), device)
}

// left are the names of device's prepared devices that are not down, while device itself is over; one whose stop has not ended
// is among them.
func (p *Prepared) left(ctx context.Context, device string) []string {
	all, err := p.records(ctx)
	if err != nil {
		return nil // retire has logged it
	}
	if cur, ok := all[device]; ok && !cur.servesNone() {
		return nil
	}
	var names []string
	for _, key := range preparedNamesOf(device) {
		rec, ok := all[key]
		if ok && rec.folder(key) == key && rec.preparedFor(device) != nil && (rec.Phase == "stopping" || !recordOver(rec.Phase)) {
			names = append(names, key)
		}
	}
	for _, entry := range p.beingMade(all, device) {
		names = append(names, entry.key)
	}
	return names
}

// retire stops each of device's prepared devices by its session, at once, while device serves none (servesNone), and waits for those stops until
// ctx ends; a stop begun goes on without its caller. One read of the records says both that device is over and which it has, so a
// prepared device of a session that came up since is never in it. One that a take or another stop has in hand (whose record may
// already say it is stopping) is waited for, and the records are read again: a take that did not swap leaves it here.
func (p *Prepared) retire(ctx context.Context, c *service.Request, device string) {
	for again := true; again; {
		all, err := p.records(context.WithoutCancel(ctx))
		if err != nil {
			slog.Warn("prepared: retire", "device", device, "err", err)
			return
		}
		if cur, ok := all[device]; ok && !cur.servesNone() {
			return
		}
		again = false
		waits := p.heldOf(device) // after the read: one taken in hand since shows here, or its hold below fails
		for _, entry := range append(preparedPool(all, device), p.beingMade(all, device)...) {
			release, ok := p.hold(device, entry.rec.ID)
			if !ok {
				again = true
				continue
			}
			done := make(chan struct{})
			waits = append(waits, done)
			p.watches.Go(func() {
				defer close(done)
				defer release()
				bg := context.WithoutCancel(ctx)
				if _, rerr := p.Pauser.Resume(bg, model.DeviceID(entry.key)); rerr == nil {
					p.forget(entry.key)
				}
				p.down(bg, c, entry.key, entry.rec.ID)
			})
		}
		for _, done := range waits {
			select {
			case <-done:
			case <-ctx.Done():
				slog.Warn("prepared: a prepared device is still being stopped", "for", device)
				return
			}
		}
	}
}

// unwanted says why a prepared device of device serves no one ("" when it does): a `down --all` runs, or device has no session
// it serves (servesNone). A fork admitted late (a busy box makes it wait for its turn) can end after a `down` of its device, or a
// `down --all`, has read the sessions: lab 6 12-16, 12 prepared devices of 16 downed FlowLab devices came up 1-2 min after
// `down --all --wait` returned, stayed frozen, and made the installer refuse. Such a prepared device goes down.
func (p *Prepared) unwanted(ctx context.Context, device string) string {
	if p.halted() {
		return "a down --all began"
	}
	raw, found, err := p.Sessions.Get(ctx, device)
	var rec preparedRecord
	if err != nil || !found || json.Unmarshal(raw, &rec) != nil || rec.servesNone() {
		return "its device went down"
	}
	if len(rec.AtState) > 0 && string(rec.AtState) != "null" {
		return "its device is at a flow run's state"
	}
	return ""
}

// Halt stops every refill until release: no refill starts, a running one forks no more, and a fork that ends meanwhile goes
// down. `down --all` holds it for its whole run: lab 6 12-16, its stops cancelled the NAME-p1 forks, the refills went on to fork
// NAME-p2 (each fork holds its device for the copy), and the call ran out its 290 s deadline with 16 of 24 devices still up.
func (p *Prepared) Halt() (release func()) {
	if p == nil {
		return func() {}
	}
	p.mu.Lock()
	p.halts++
	p.mu.Unlock()
	var once sync.Once
	return func() {
		once.Do(func() {
			p.mu.Lock()
			p.halts--
			p.mu.Unlock()
		})
	}
}

func (p *Prepared) halted() bool {
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.halts > 0
}

// note writes the prepared note of session id at name.
func (p *Prepared) note(ctx context.Context, name, id string, note *preparedNote) error {
	doc, err := json.Marshal(struct {
		Prepared *preparedNote `json:"prepared"`
		ID       string        `json:"id"`
	}{note, id})
	if err != nil {
		return fmt.Errorf("encode the prepared note: %w", err)
	}
	wrote, err := p.Sessions.Merge(ctx, name, doc, []string{"prepared"}, nil)
	if err == nil && !wrote {
		err = fmt.Errorf("session %s is no longer at %s", id, name)
	}
	return err
}

// handle serves `_session prepared-take DEVICE --doc ASK` and `_session prepared-refill DEVICE`.
func (p *Prepared) handle(ctx context.Context, c *service.Request, action, device, doc string) (any, error) {
	var ask preparedAsk
	if doc != "" && json.Unmarshal([]byte(doc), &ask) != nil {
		return nil, fmt.Errorf("%w: --doc is {\"clear_state\": BOOL, \"plain\": BOOL, \"forget_scene\": BOOL}", errSessionUsage)
	}
	if c.Private(device) { // a prepared device is a copy the runtime starts by itself, under a name nobody gave the key for
		if action == "prepared-take" {
			return map[string]any{"swapped": false, "why": "the device is private"}, nil
		}
		return map[string]any{"refill": false}, nil
	}
	if action == "prepared-take" {
		return p.Take(ctx, c, device, ask), nil
	}
	// Take never serves a launch from cleared data, and a suite that clears it does so at each launch. A plain launch that follows
	// one is relaunched, and finds a prepared device from the next one on.
	if ask.ClearState {
		return map[string]any{"refill": false}, nil
	}
	return map[string]any{"refill": p.Refill(ctx, c, device)}, nil
}

// newPrepared is the core's prepared devices: fork and down lent, their arguments decoded by the built-in catalog.
func newPrepared(host ports.PreparedHost, pauser ports.DevicePauser, saved ports.SavedData, sessions *Session, fork, down service.Handler,
	forget func(string)) *Prepared {
	p := &Prepared{Host: host, Pauser: pauser, Saved: saved, Sessions: sessions, Fork: fork, Down: down, Forget: forget}
	if cat, err := schema.Commands(); err == nil {
		p.DecodeFork, p.DecodeDown = service.SchemaDecoder(&cat, "fork"), service.SchemaDecoder(&cat, "down")
	}
	return p
}

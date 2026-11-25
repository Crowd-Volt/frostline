package hostfacts

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"frostline/adapters/guest"
	"frostline/adapters/guest/validated"
	"frostline/domain/model"
	"frostline/domain/observe"
)

type refFixture struct {
	state   string
	run     string
	session ControlSession
}

func newRefFixture(t *testing.T, id, runName string) *refFixture {
	t.Helper()
	state := t.TempDir()
	if err := os.Chmod(state, 0o700); err != nil { //nolint:gosec // a directory owner-only for the pinned-directory check
		t.Fatal(err)
	}
	for _, dir := range []string{"runs", filepath.Join("runs", runName), "frostline-agent"} {
		if err := os.Mkdir(filepath.Join(state, dir), 0o700); err != nil {
			t.Fatal(err)
		}
	}
	run := filepath.Join(state, "runs", runName)
	return &refFixture{state: state, run: run, session: ControlSession{ID: SessionID(id), Run: run,
		Endpoint: ControlEndpoint{Root: state, UID: uint32(os.Getuid())}}} //nolint:gosec // uid
}

func (f *refFixture) rows() string { return filepath.Join(f.run, "rows.json") }

func (f *refFixture) put(t *testing.T, doc string) {
	t.Helper()
	if err := os.WriteFile(f.rows(), []byte(doc), 0o600); err != nil {
		t.Fatal(err)
	}
}

func (f *refFixture) frame(t *testing.T, gen uint64, active bool) observe.RefFrame {
	t.Helper()
	label := "Go"
	return observe.RefFrame{Active: active, Scope: "buttons", Generation: gen, Time: 1,
		Rows: map[string]observe.RefRow{"@e1": {Label: &label, Role: "button", Base: "@e1", Ref: "@e1~s1",
			Frame: []float64{1, 2, 3, 4}, Center: [2]float64{2, 3}}}}
}

// pythonFrame is the compact document Python's _write_rows produces.
const pythonFrame = `{"t":1795538064.0,"gen":41,"active":true,"scope":"buttons","rows":{"@e1":{"label":"Tapped 0×","role":"button","c":[201.2,475.8],"f":[148.3,458.7,105.7,34.3],"base":"@e1","ref":"@e1~s41"}}}`

func TestRefFrameLocationFollowsTheHostRunRecord(t *testing.T) {
	// The run directory name differs from the session ID: the record wins.
	f := newRefFixture(t, "session-id", "run-name")
	f.put(t, pythonFrame)
	frame, err := ReadRefFrame(&f.session)
	if err != nil || frame.Generation != 41 || frame.Rows["@e1"].Label == nil {
		t.Fatalf("read by host run record: %+v, %v", frame, err)
	}
	dir, name, err := refFrameDir(&f.session)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = dir.Close() }()
	if name != "rows.json" {
		t.Fatalf("name %q", name)
	}
	outside := t.TempDir()
	linked := filepath.Join(f.state, "runs", "linked")
	if err = os.Symlink(outside, linked); err != nil {
		t.Fatal(err)
	}
	for name, run := range map[string]string{
		"relative":      "runs/run-name",
		"not clean":     f.run + "/../run-name",
		"nested":        filepath.Join(f.run, "inner"),
		"outside runs":  outside,
		"symlinked run": linked,
		"runs itself":   filepath.Join(f.state, "runs"),
		"state root":    f.state,
	} {
		session := f.session
		session.Run = run
		if _, readErr := ReadRefFrame(&session); readErr == nil {
			t.Errorf("%s run %q was accepted", name, run)
		}
	}
}

func TestRefFrameSoloLayoutUsesStateRowsFile(t *testing.T) {
	f := newRefFixture(t, "solo1", "unused")
	f.session.Run = ""
	path := filepath.Join(f.state, "rows-solo1.json")
	if err := os.WriteFile(path, []byte(pythonFrame), 0o600); err != nil {
		t.Fatal(err)
	}
	if frame, err := ReadRefFrame(&f.session); err != nil || frame.Generation != 41 {
		t.Fatalf("solo frame: %+v, %v", frame, err)
	}
	if frame, err := ExpireRefFrame(t.Context(), &f.session, "", 0); err != nil || frame.Generation != 0 {
		t.Fatalf("solo sessions have no run to expire: %+v, %v", frame, err)
	}
	if _, err := ExpireRefFrame(t.Context(), &f.session, "", 41); !errors.Is(err, ErrRefLocation) {
		t.Fatalf("exact-generation expiry needs a run: %v", err)
	}
	if err := os.Chmod(f.state, 0o777); err != nil { //nolint:gosec // makes the state root writable by anyone on purpose
		t.Fatal(err)
	}
	if _, err := ReadRefFrame(&f.session); !errors.Is(err, ErrRefLocation) {
		t.Fatalf("a world-writable state root held a frame: %v", err)
	}
	if err := os.Chmod(f.state, 0o700); err != nil { //nolint:gosec // restores the owner-only state root
		t.Fatal(err)
	}
	for _, id := range []string{"../x", "a/b", ".", ""} {
		f.session.ID = SessionID(id)
		if _, err := ReadRefFrame(&f.session); err == nil {
			t.Errorf("session ID %q selected a solo path", id)
		}
	}
}

func TestWriteRefDocPublishesWholeFramesAndLeavesNothingBehind(t *testing.T) {
	f := newRefFixture(t, "s", "r")
	dir, name, err := refFrameDir(&f.session)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = dir.Close() }()
	stop := make(chan struct{})
	var readers sync.WaitGroup
	readers.Add(1)
	bad := make(chan string, 1)
	go func() {
		defer readers.Done()
		for {
			select {
			case <-stop:
				return
			default:
			}
			body, readErr := os.ReadFile(f.rows())
			if errors.Is(readErr, os.ErrNotExist) {
				continue
			}
			if readErr != nil || json.Valid(body) == false {
				select {
				case bad <- string(body):
				default:
				}
				return
			}
		}
	}()
	for gen := uint64(1); gen <= 300; gen++ {
		frame := f.frame(t, gen, true)
		if writeErr := writeRefDoc(dir, name, &frame); writeErr != nil {
			t.Fatal(writeErr)
		}
	}
	close(stop)
	readers.Wait()
	select {
	case body := <-bad:
		t.Fatalf("a reader saw a partial frame: %q", body)
	default:
	}
	entries, err := os.ReadDir(f.run)
	if err != nil || len(entries) != 1 || entries[0].Name() != "rows.json" {
		t.Fatalf("staging left behind: %v, %v", entries, err)
	}
	var st syscall.Stat_t
	if err = syscall.Stat(f.rows(), &st); err != nil || st.Mode&0o777 != 0o600 || st.Nlink != 1 {
		t.Fatalf("mode %o links %d: %v", st.Mode&0o777, st.Nlink, err)
	}
}

func TestWriteRefDocRemovesStagingWhenThePublishFails(t *testing.T) {
	f := newRefFixture(t, "s", "r")
	if err := os.MkdirAll(filepath.Join(f.rows(), "occupied"), 0o700); err != nil {
		t.Fatal(err)
	}
	dir, name, err := refFrameDir(&f.session)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = dir.Close() }()
	frame := f.frame(t, 1, true)
	if err = writeRefDoc(dir, name, &frame); err == nil {
		t.Fatal("publishing over a directory succeeded")
	}
	entries, _ := os.ReadDir(f.run)
	for _, entry := range entries {
		if strings.HasPrefix(entry.Name(), ".rows-") {
			t.Fatalf("staging file %s left behind", entry.Name())
		}
	}
}

func TestNextRefGenerationContinuesPythonAndGoFrames(t *testing.T) {
	f := newRefFixture(t, "s", "r")
	dir, name, err := refFrameDir(&f.session)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = dir.Close() }()
	uid := f.session.Endpoint.UID
	f.put(t, pythonFrame)
	if gen, genErr := nextRefGeneration(dir, name, uid); genErr != nil || gen != 42 {
		t.Fatalf("after Python gen 41: %d, %v", gen, genErr)
	}
	frame := f.frame(t, 77, true)
	if err = writeRefDoc(dir, name, &frame); err != nil {
		t.Fatal(err)
	}
	if gen, genErr := nextRefGeneration(dir, name, uid); genErr != nil || gen != 78 {
		t.Fatalf("after Go gen 77: %d, %v", gen, genErr)
	}
	seen := map[uint64]bool{}
	for _, doc := range []string{"", "{", `{"gen":0}`, `{"gen":-3}`, `{"gen":"7"}`, `{"gen":9007199254740991}`,
		`{"gen":1,"gen":2}`, strings.Repeat(" ", MaxRefFrameBytes+1)} {
		f.put(t, doc)
		gen, genErr := nextRefGeneration(dir, name, uid)
		if genErr != nil || gen == 0 || seen[gen] || gen >= 1<<48+1 {
			t.Fatalf("unreadable frame %.20q gave %d, %v", doc, gen, genErr)
		}
		seen[gen] = true
	}
	if err = os.Remove(f.rows()); err != nil {
		t.Fatal(err)
	}
	if gen, genErr := nextRefGeneration(dir, name, uid); genErr != nil || gen == 0 || gen == 1 {
		t.Fatalf("missing frame must start a random counter: %d, %v", gen, genErr)
	}
}

func TestRefFrameRefusesUntrustedFiles(t *testing.T) {
	f := newRefFixture(t, "s", "r")
	f.put(t, pythonFrame)
	dir, name, err := refFrameDir(&f.session)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = dir.Close() }()
	uid := f.session.Endpoint.UID
	if _, err = nextRefGeneration(dir, name, uid+1); !errors.Is(err, errShotDirectory) {
		t.Errorf("foreign owner: %v", err)
	}
	if _, err = readRefDoc(dir, name, uid+1); !errors.Is(err, errShotDirectory) {
		t.Errorf("foreign owner read: %v", err)
	}
	if err = os.Chmod(f.rows(), 0o666); err != nil { //nolint:gosec // makes the frame world-writable on purpose
		t.Fatal(err)
	}
	if _, err = nextRefGeneration(dir, name, uid); !errors.Is(err, errShotDirectory) {
		t.Errorf("group or world writable: %v", err)
	}
	if err = os.Chmod(f.rows(), 0o600); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(f.run, "twin")
	if err = os.Link(f.rows(), link); err != nil {
		t.Fatal(err)
	}
	if _, err = ReadRefFrame(&f.session); !errors.Is(err, errShotDirectory) {
		t.Errorf("hard-linked frame: %v", err)
	}
	if err = os.Remove(link); err != nil {
		t.Fatal(err)
	}
	if err = os.Remove(f.rows()); err != nil {
		t.Fatal(err)
	}
	if err = os.Symlink(link, f.rows()); err != nil {
		t.Fatal(err)
	}
	if _, err = ReadRefFrame(&f.session); err == nil {
		t.Error("a symlinked frame was read")
	}
}

func TestReadRefFrameDecodesStrictly(t *testing.T) {
	f := newRefFixture(t, "s", "r")
	if _, err := ReadRefFrame(&f.session); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("missing frame: %v", err)
	}
	many := strings.Repeat(`"x":{"label":null,"role":"button","c":[1,1],"f":null,"base":"@e1","ref":"r"},`, observe.MaxRefRows+1)
	for name, doc := range map[string]string{
		"unknown field":     strings.Replace(pythonFrame, `"scope"`, `"extra":1,"scope"`, 1),
		"unknown row field": strings.Replace(pythonFrame, `"base"`, `"extra":1,"base"`, 1),
		"duplicate key":     strings.Replace(pythonFrame, `"gen":41`, `"gen":41,"gen":42`, 1),
		"zero generation":   strings.Replace(pythonFrame, `"gen":41`, `"gen":0`, 1),
		"trailing":          pythonFrame + `{}`,
		"too many rows":     `{"t":1,"gen":2,"active":true,"scope":"all","rows":{` + strings.TrimSuffix(many, ",") + `}}`,
		"too large": `{"t":1,"gen":2,"active":true,"scope":"all","rows":{"@e1":{"label":"` + strings.Repeat("a", MaxRefFrameBytes) +
			`","role":"button","c":[1,1],"f":null,"base":"@e1","ref":"@e1~s2"}}}`,
	} {
		f.put(t, doc)
		if _, err := ReadRefFrame(&f.session); !errors.Is(err, ErrInvalidRefFrame) {
			t.Errorf("%s: %v", name, err)
		}
	}
}

func TestExpireRefFrameKeepsTheGenerationAndOtherFields(t *testing.T) {
	f := newRefFixture(t, "s", "r")
	ctx := t.Context()
	if frame, err := ExpireRefFrame(ctx, &f.session, "", 0); err != nil || frame.Generation != 0 {
		t.Fatalf("missing frame is already expired: %+v, %v", frame, err)
	}
	if _, err := ExpireRefFrame(ctx, &f.session, "", 41); !errors.Is(err, ErrRefFrameStale) {
		t.Fatalf("exact generation needs a frame: %v", err)
	}
	f.put(t, pythonFrame)
	if _, err := ExpireRefFrame(ctx, &f.session, "", 40); !errors.Is(err, ErrRefFrameStale) {
		t.Fatalf("wrong generation: %v", err)
	}
	if frame, _ := ReadRefFrame(&f.session); !frame.Active {
		t.Fatal("a refused expiry changed the frame")
	}
	was, err := ExpireRefFrame(ctx, &f.session, "", 41)
	if err != nil || !was.Active || was.Generation != 41 {
		t.Fatalf("expire: %+v, %v", was, err)
	}
	after, err := ReadRefFrame(&f.session)
	if err != nil || after.Active || after.Generation != 41 || after.Rows["@e1"].Ref != "@e1~s41" || after.Scope != "buttons" {
		t.Fatalf("after expiry: %+v, %v", after, err)
	}
	if _, err = ExpireRefFrame(ctx, &f.session, "", 41); !errors.Is(err, ErrRefFrameStale) {
		t.Fatalf("an inactive frame cannot be consumed again: %v", err)
	}
	if again, expireErr := ExpireRefFrame(ctx, &f.session, "", 0); expireErr != nil || again.Active {
		t.Fatalf("expiring twice any generation: %+v, %v", again, expireErr)
	}
	entries, _ := os.ReadDir(f.run)
	if len(entries) != 1 {
		t.Fatalf("leftover files: %v", entries)
	}
}

func TestRefInputLockExcludesPublishersAndExpiry(t *testing.T) {
	f := newRefFixture(t, "s", "r")
	f.put(t, pythonFrame)
	held, err := LockRefInput(t.Context(), &f.session, "")
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 100*time.Millisecond)
	defer cancel()
	if lock, lockErr := LockRefInput(ctx, &f.session, ""); lockErr == nil {
		_ = lock.Close()
		t.Fatal("a second holder took the input lock")
	}
	ctx2, cancel2 := context.WithTimeout(t.Context(), 100*time.Millisecond)
	defer cancel2()
	if _, expireErr := ExpireRefFrame(ctx2, &f.session, "", 0); expireErr == nil {
		t.Fatal("expiry ran while another holder had the lock")
	}
	if frame, _ := ReadRefFrame(&f.session); !frame.Active {
		t.Fatal("expiry changed the frame without the lock")
	}
	if err = held.Close(); err != nil {
		t.Fatal(err)
	}
	if _, err = ExpireRefFrame(t.Context(), &f.session, "", 0); err != nil {
		t.Fatalf("expiry after release: %v", err)
	}
	if err = os.MkdirAll(filepath.Join(f.state, "frostline-agent", "devices", "phone"), 0o700); err != nil {
		t.Fatal(err)
	}
	device, err := LockRefInput(t.Context(), &f.session, "phone")
	if err != nil {
		t.Fatalf("named device lock: %v", err)
	}
	_ = device.Close()
	for _, name := range []string{"../x", "a/b", "."} {
		if lock, lockErr := LockRefInput(t.Context(), &f.session, model.DeviceID(name)); lockErr == nil {
			_ = lock.Close()
			t.Errorf("device %q selected a lock path", name)
		}
	}
}

func fakeRefSource(t *testing.T, calls *[]string, checkErr error) refSource {
	t.Helper()
	checked, err := guest.ValidateTree([]byte(`{"status":"ok","nodes":[
		{"i":0,"p":-1,"cls":"UIButton","button":true,"label":"Go","vis":true,"c":[100,100],"f":[50,80,100,40]}]}`))
	if err != nil {
		t.Fatal(err)
	}
	tree, _ := checked.Value()
	return refSource{
		tree: func(context.Context) (validated.Tree, model.Geometry, error) {
			*calls = append(*calls, "tree")
			return tree, model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}, nil
		},
		check: func(context.Context) error { *calls = append(*calls, "check"); return checkErr },
	}
}

func TestPublishRefRowsHoldsTheLockAndAdvancesTheGeneration(t *testing.T) {
	f := newRefFixture(t, "s", "r")
	f.put(t, pythonFrame)
	var calls []string
	authorize := func() error { calls = append(calls, "authorize"); return nil }

	held, err := LockRefInput(t.Context(), &f.session, "")
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(t.Context(), 100*time.Millisecond)
	defer cancel()
	if _, _, _, err = publishRefRows(ctx, &f.session, "", fakeRefSource(t, &calls, nil), "buttons", authorize); err == nil {
		t.Fatal("published while another holder had the input lock")
	}
	if len(calls) != 0 {
		t.Fatalf("evidence was read before the lock was held: %v", calls)
	}
	if err = held.Close(); err != nil {
		t.Fatal(err)
	}

	rows, gen, _, err := publishRefRows(t.Context(), &f.session, "", fakeRefSource(t, &calls, nil), "buttons", authorize)
	if err != nil || gen != 42 || len(rows) != 1 || rows[0].Ref != "@e1~s42" {
		t.Fatalf("publish after Python gen 41: gen %d rows %+v, %v", gen, rows, err)
	}
	if want := "tree check authorize"; strings.Join(calls, " ") != want {
		t.Fatalf("order %v, want %s", calls, want)
	}
	frame, err := ReadRefFrame(&f.session)
	if err != nil || !frame.Active || frame.Generation != 42 || frame.Rows["@e1"].Ref != "@e1~s42" {
		t.Fatalf("saved frame %+v, %v", frame, err)
	}
	if _, gen, _, err = publishRefRows(t.Context(), &f.session, "", fakeRefSource(t, &calls, nil), "buttons", authorize); err != nil || gen != 43 {
		t.Fatalf("next generation %d, %v", gen, err)
	}
	if _, err = ExpireRefFrame(t.Context(), &f.session, "", 43); err != nil {
		t.Fatal(err)
	}
	if _, gen, _, err = publishRefRows(t.Context(), &f.session, "", fakeRefSource(t, &calls, nil), "buttons", authorize); err != nil || gen != 44 {
		t.Fatalf("an expired frame still continues the counter: %d, %v", gen, err)
	}
}

func TestPublishRefRowsWritesNothingWhenEvidenceOrAuthorityFails(t *testing.T) {
	f := newRefFixture(t, "s", "r")
	f.put(t, pythonFrame)
	before, err := os.ReadFile(f.rows())
	if err != nil {
		t.Fatal(err)
	}
	var calls []string
	stale := errors.New("session changed")
	if _, _, _, err = publishRefRows(t.Context(), &f.session, "", fakeRefSource(t, &calls, stale), "buttons", func() error { return nil }); !errors.Is(err, stale) {
		t.Fatalf("recheck failure: %v", err)
	}
	denied := errors.New("not the owner")
	if _, _, _, err = publishRefRows(t.Context(), &f.session, "", fakeRefSource(t, &calls, nil), "buttons", func() error { return denied }); !errors.Is(err, denied) {
		t.Fatalf("authorization failure: %v", err)
	}
	if after, _ := os.ReadFile(f.rows()); !bytes.Equal(after, before) {
		t.Fatalf("a refused publication changed the frame:\n%s", after)
	}
	entries, _ := os.ReadDir(f.run)
	if len(entries) != 1 {
		t.Fatalf("leftover files: %v", entries)
	}
}

// The service's real agent directories are mode 0775 with the service group.
func TestPinnedDirectoriesAcceptTheServiceGroupLayout(t *testing.T) {
	f := newRefFixture(t, "s", "r")
	f.put(t, pythonFrame)
	for _, dir := range []string{filepath.Join(f.state, "frostline-agent"), f.run, filepath.Join(f.state, "runs")} {
		if err := os.Chmod(dir, 0o775); err != nil { //nolint:gosec // the service's real layout: group writable by its own group
			t.Fatal(err)
		}
	}
	lock, err := LockRefInput(t.Context(), &f.session, "")
	if err != nil {
		t.Fatalf("group-writable agent directory: %v", err)
	}
	_ = lock.Close()
	if frame, readErr := ReadRefFrame(&f.session); readErr != nil || frame.Generation != 41 {
		t.Fatalf("group-writable run directory: %+v, %v", frame, readErr)
	}
	if _, expireErr := ExpireRefFrame(t.Context(), &f.session, "", 41); expireErr != nil {
		t.Fatalf("expire in a group-writable layout: %v", expireErr)
	}
}

func TestPinnedDirectoriesRefuseWriteByOthersOrAForeignGroup(t *testing.T) {
	f := newRefFixture(t, "s", "r")
	f.put(t, pythonFrame)
	agent := filepath.Join(f.state, "frostline-agent")
	if err := os.Chmod(agent, 0o777); err != nil { //nolint:gosec // writable by anyone on purpose
		t.Fatal(err)
	}
	if _, err := LockRefInput(t.Context(), &f.session, ""); !errors.Is(err, errShotDirectory) {
		t.Fatalf("world-writable agent directory: %v", err)
	}
	if err := os.Chmod(agent, 0o770); err != nil { //nolint:gosec // group writable
		t.Fatal(err)
	}
	foreign := -1
	groups, _ := os.Getgroups()
	for _, group := range groups {
		if group != os.Getegid() {
			foreign = group
			break
		}
	}
	if foreign < 0 {
		t.Skip("the test user has no second group")
	}
	if err := os.Chown(agent, -1, foreign); err != nil {
		t.Skipf("cannot give the directory to another group: %v", err)
	}
	if _, err := LockRefInput(t.Context(), &f.session, ""); !errors.Is(err, errShotDirectory) {
		t.Fatalf("a directory writable by a foreign group: %v", err)
	}
}

func TestTrustedDirectoryRule(t *testing.T) {
	uid, gid := uint32(995), uint32(os.Getegid()) //nolint:gosec // gid of the test process
	for name, tc := range map[string]struct {
		st   syscall.Stat_t
		want bool
	}{
		"private":               {syscall.Stat_t{Uid: uid, Gid: gid, Mode: 0o700}, true},
		"readable by all":       {syscall.Stat_t{Uid: uid, Gid: gid, Mode: 0o755}, true},
		"service group layout":  {syscall.Stat_t{Uid: uid, Gid: gid, Mode: 0o775}, true},
		"another owner":         {syscall.Stat_t{Uid: uid + 1, Gid: gid, Mode: 0o700}, false},
		"root owner":            {syscall.Stat_t{Uid: 0, Gid: gid, Mode: 0o755}, false},
		"writable by others":    {syscall.Stat_t{Uid: uid, Gid: gid, Mode: 0o757}, false},
		"world writable":        {syscall.Stat_t{Uid: uid, Gid: gid, Mode: 0o777}, false},
		"foreign group writes":  {syscall.Stat_t{Uid: uid, Gid: gid + 1, Mode: 0o775}, false},
		"foreign group reads":   {syscall.Stat_t{Uid: uid, Gid: gid + 1, Mode: 0o755}, true},
		"foreign group private": {syscall.Stat_t{Uid: uid, Gid: gid + 1, Mode: 0o700}, true},
	} {
		if got := trustedDirectory(&tc.st, uid); got != tc.want {
			t.Errorf("%s: trusted = %v, want %v", name, got, tc.want)
		}
	}
}

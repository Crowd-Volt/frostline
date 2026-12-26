package autopsy

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	domain "frostline/domain/autopsy"
	"frostline/ports"
)

// Engine answers `frostline autopsy` (ports.AutopsyEngine): the analysis of domain/autopsy over the files of a retained run. The core
// has already resolved the run and checked the caller's right to read it; the engine adds what only the files can say: that the run is
// one of the box's own, which folders beside it are the session's evidence and which controller folder the runner wrote for it.
type Engine struct {
	Now      func() time.Time
	Forwards func(folder, session string, now time.Time) []string
	Seconds  float64
}

var _ ports.AutopsyEngine = (*Engine)(nil)

// Analyze reads the run and answers its autopsy. A run that is not a folder, or is a link, is a refusal in the answer; any other
// failure is an error.
func (e *Engine) Analyze(ctx context.Context, req *ports.AutopsyRequest) (ports.AutopsyAnswer, error) {
	if err := ctx.Err(); err != nil {
		return ports.AutopsyAnswer{}, fmt.Errorf("autopsy: %w", err)
	}
	now := e.Now
	if now == nil {
		now = time.Now
	}
	opt := domain.Options{Now: now, Seconds: e.Seconds}
	if opt.Seconds == 0 {
		opt.Seconds = domain.DefaultSeconds
	}
	if until, ok := ctx.Deadline(); ok {
		// the call's own deadline bounds the reading too
		opt.Seconds = min(opt.Seconds, max(0, until.Sub(now()).Seconds()))
	}

	abs, err := filepath.Abs(req.RunDir)
	if err != nil {
		return ports.AutopsyAnswer{}, err //nolint:wrapcheck // the path is not absolute and the working folder is gone
	}
	active, activeID := activeSession(req.Active)
	if info, err := os.Lstat(req.RunDir); err == nil && info.Mode()&os.ModeSymlink != 0 {
		return refusal("permission", "Refused a symlinked run directory."), nil
	}
	runReal := resolve(req.RunDir)
	inRuns := filepath.Dir(runReal) == resolve(req.Runs)
	var verified *domain.Obj
	if active != nil && inRuns && strFrom(active, "run") == domain.CleanPath(req.RunDir) {
		verified = active
	}

	run, rerr := OpenFolder("", req.RunDir)
	if rerr != nil {
		return refusalOf(rerr), nil
	}
	var session, recorded *domain.Obj // recorded: the core's own record of the session, never the run folder's copy
	switch {
	case verified != nil:
		session, recorded = verified, verified
	case inRuns && len(req.Saved) > 0:
		session, _ = activeSession(req.Saved) // the core's copy; a run an older kit left has the file
		recorded = session
	case inRuns:
		session = domain.ReadSession(run, opt)
	}

	state := resolve(req.State)
	src := &domain.Source{
		Run: run, Name: filepath.Base(abs), Path: abs, Session: session, Secrets: req.Secrets,
		OpenExtra: func(label, path string) (domain.Folder, *domain.RootError) {
			f, err := OpenFolder(label, path)
			if err != nil {
				return nil, err
			}
			return f, nil
		},
	}
	if req.Device != "" {
		src.Device, src.Phone = req.Device, req.Device
	}
	switch {
	case verified != nil:
		src.Extra = extraRoots(verified, state, req.State)
	case req.AppLog != nil:
		// an ended run: its app's log, which the core pinned through the guest door from the launch record (a run that relaunched its
		// app many times can have died in any launch, and only this log says which)
		src.Opened = []domain.Folder{appLog(req.AppLog)}
	}
	if ctl, ok := ownController(state, recorded); inRuns && ok {
		src.ControllerParent = state + "/controller-runs"
		src.OpenCtl = func(path string) (domain.Folder, domain.ControllerStep) {
			if path != ctl { // run/launch.stdout, which the device can write, may name another run's controller
				return nil, domain.ControllerSkip
			}
			return openController(path)
		}
	}
	if inRuns && session != nil {
		src.StageReaps = readStageReaps(state, strFrom(session, "app_run"))
	}
	result := domain.Analyze(src, opt)
	if req.ForwardDir != "" && e.Forwards != nil {
		if down := e.Forwards(req.ForwardDir, activeID, now()); len(down) > 0 {
			list := make([]any, len(down))
			for i, d := range down {
				list[i] = d
			}
			result.Set("forward_down", list)
		}
	}
	answer := ports.AutopsyAnswer{Result: domain.Marshal(result)}
	if req.Human {
		answer.Human = domain.RenderHuman(result)
	}
	return answer, nil
}

func refusal(kind, message string) ports.AutopsyAnswer {
	return ports.AutopsyAnswer{Error: kind, Message: message}
}

func refusalOf(err *domain.RootError) ports.AutopsyAnswer {
	if err.Class == "PermissionError" {
		return refusal("permission", err.Message)
	}
	return refusal("not-found", err.Message)
}

// activeSession reads the device's session record as the core stored it; a record that is not an object with a run is none.
func activeSession(raw []byte) (*domain.Obj, string) {
	if len(raw) == 0 {
		return nil, ""
	}
	o, err := domain.ParseObject(string(raw))
	if err != nil {
		return nil, ""
	}
	if _, ok := o.Get("run").(string); !ok {
		return nil, ""
	}
	id, _ := o.Get("id").(string)
	return o, id
}

func strFrom(o *domain.Obj, key string) string {
	s, _ := o.Get(key).(string)
	return s
}

// resolve is Path.resolve(): the real path, and the path itself when it cannot be resolved.
func resolve(path string) string {
	abs, err := filepath.Abs(path)
	if err != nil {
		return path
	}
	if resolved, err := filepath.EvalSymlinks(abs); err == nil {
		return resolved
	}
	return abs
}

// extraRoots are the folders a verified session names as evidence of its own run, the app's run folder and the frames: only ones that
// are real folders inside the box's state folder. A saved run's session record can name none.
func extraRoots(session *domain.Obj, state, stateDir string) []domain.ExtraRoot {
	var out []domain.ExtraRoot
	for _, key := range []string{"app_run", "frames"} {
		raw, ok := session.Get(key).(string)
		if !ok || raw == "" {
			continue
		}
		if root, ok := evidenceRoot(key, raw, state, stateDir); ok {
			out = append(out, root)
		}
	}
	return out
}

// evidenceRoot is a folder named as evidence of a run, when it is a real folder inside the state folder with no link in its place or
// in any folder between it and the state folder (the device can replace its own prefix folder with a link to another folder there).
// STATE is the state folder's real path, STATEDIR the path the request named it by; RAW may be below either. The folder is then read
// as every run folder is, a descriptor at a time without following a link (OpenFolder), which refuses it if it is replaced later.
func evidenceRoot(label, raw, state, stateDir string) (domain.ExtraRoot, bool) {
	clean := filepath.Clean(raw)
	rel, err := filepath.Rel(state, clean)
	if abs, aerr := filepath.Abs(stateDir); (err != nil || !filepath.IsLocal(rel)) && aerr == nil {
		rel, err = filepath.Rel(abs, clean)
	}
	if err != nil || !filepath.IsLocal(rel) || rel == "." {
		return domain.ExtraRoot{}, false
	}
	resolved, err := filepath.EvalSymlinks(clean)
	if err != nil || resolved != filepath.Join(state, rel) {
		return domain.ExtraRoot{}, false
	}
	if info, err := os.Lstat(resolved); err != nil || !info.IsDir() {
		return domain.ExtraRoot{}, false
	}
	return domain.ExtraRoot{Label: label, Path: resolved}, true
}

// ownController is the controller folder of the session's own launch, derived from the launch unit the core recorded for it (as
// frostline_launch.launch_controller derives it): STATE/controller-runs/app-h85-I-<the unit's suffix>. None without such a record.
func ownController(state string, recorded *domain.Obj) (string, bool) {
	if recorded == nil {
		return "", false
	}
	unit := strings.TrimSuffix(strFrom(recorded, "unit"), ".service")
	if !launchUnit.MatchString(unit) {
		return "", false
	}
	return state + "/controller-runs/app-h85-I-" + strings.TrimPrefix(unit, "ios-linux-app-h85-I-"), true
}

// openController opens a controller folder the launch record names: only if it is its own real path, a folder of this user's that
// nobody else can write, in a controller-runs folder of this user's that is 0700 (frostline_launch._open_controller's rule).
func openController(path string) (domain.Folder, domain.ControllerStep) {
	resolved, err := filepath.EvalSymlinks(path)
	if err != nil {
		return nil, domain.ControllerStop
	}
	if resolved != path {
		return nil, domain.ControllerSkip
	}
	if !ownFolder(filepath.Dir(path), 0o7777, 0o700) || !ownFolder(path, 0o022, 0) {
		return nil, domain.ControllerStop
	}
	f, rerr := OpenFolder("controller", path)
	if rerr != nil {
		return nil, domain.ControllerStop
	}
	return f, domain.ControllerFound
}

// ownFolder says whether path is a folder (no link) this user owns whose mode bits under mask are want.
func ownFolder(path string, mask, want uint32) bool {
	var st unix.Stat_t
	return unix.Lstat(path, &st) == nil && st.Mode&unix.S_IFMT == unix.S_IFDIR && int(st.Uid) == os.Getuid() && st.Mode&mask == want
}

var (
	appRunName = regexp.MustCompile(`^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{4}$`)
	launchUnit = regexp.MustCompile(`^ios-linux-app-h85-I-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$`)
	waitHex    = regexp.MustCompile(`^[0-9a-f]{1,8}$`)
)

// stageReapRow is a row as run.py stage_reap_save writes it; a running generation's row has no reap fields yet.
type stageReapRow struct {
	PID        *int64  `json:"pid"`
	Waited     *int64  `json:"waited"`
	Killed     *int64  `json:"killed"`
	Status     *string `json:"status"`
	Apps       []int64 `json:"apps"`
	Stages     []int64 `json:"stages"`
	Generation int64   `json:"generation"`
}

// readStageReaps reads the runner's host record for the app run APP, as Python's frostline_runs.stage_reap does:
// STATE/control/<its name>/stage-reaps.json, in a folder of this user's that is 0700 and no link, a regular file of at most 1 MiB.
// Anything else (a core that runs as another user cannot read it) is no record, and Go then names no render watchdog kill.
func readStageReaps(state, app string) []domain.StageReap {
	name := filepath.Base(app)
	if app == "" || !appRunName.MatchString(name) {
		return nil
	}
	dfd, err := unix.Open(filepath.Join(state, "control", name), unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil
	}
	defer unix.Close(dfd) //nolint:errcheck // read only
	var st unix.Stat_t
	if unix.Fstat(dfd, &st) != nil || int(st.Uid) != os.Getuid() || st.Mode&0o7777 != 0o700 {
		return nil
	}
	fd, err := unix.Openat(dfd, "stage-reaps.json", unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil
	}
	defer unix.Close(fd) //nolint:errcheck // read only
	if unix.Fstat(fd, &st) != nil || st.Mode&unix.S_IFMT != unix.S_IFREG || st.Size > 1<<20 {
		return nil
	}
	buf, n := make([]byte, st.Size+1), 0
	for n < len(buf) {
		k, err := unix.Read(fd, buf[n:])
		if err == unix.EINTR {
			continue
		}
		if err != nil {
			return nil
		}
		if k == 0 {
			break
		}
		n += k
	}
	var rec struct {
		Generations []stageReapRow `json:"generations"`
	}
	if n > 1<<20 || json.Unmarshal(buf[:n], &rec) != nil { // a float or a bool where a number belongs is no record
		return nil
	}
	out := make([]domain.StageReap, 0, len(rec.Generations))
	for _, r := range rec.Generations {
		row := domain.StageReap{Apps: r.Apps, Stages: r.Stages, Generation: r.Generation}
		if r.PID != nil && r.Waited != nil && r.Killed != nil && r.Status != nil && waitHex.MatchString(*r.Status) {
			row.PID, row.Waited, row.Killed, row.Status, row.Reaped = *r.PID, *r.Waited, *r.Killed, *r.Status, true
		}
		out = append(out, row)
	}
	return out
}

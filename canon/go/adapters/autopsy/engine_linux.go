package autopsy

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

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
	var session *domain.Obj
	switch {
	case verified != nil:
		session = verified
	case inRuns && len(req.Saved) > 0:
		session, _ = activeSession(req.Saved) // the core's copy; a run an older kit left has the file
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
		src.Device = req.Device
	}
	switch {
	case verified != nil:
		src.Extra = extraRoots(verified, state)
	case req.AppLog != nil:
		// an ended run: its app's log, which the core pinned through the guest door from the launch record (a run that relaunched its
		// app many times can have died in any launch, and only this log says which)
		src.Opened = []domain.Folder{appLog(req.AppLog)}
	}
	if inRuns {
		src.ControllerParent = state + "/controller-runs"
		src.OpenCtl = openController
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
func extraRoots(session *domain.Obj, state string) []domain.ExtraRoot {
	var out []domain.ExtraRoot
	for _, key := range []string{"app_run", "frames"} {
		raw, ok := session.Get(key).(string)
		if !ok || raw == "" {
			continue
		}
		if root, ok := evidenceRoot(key, raw, state); ok {
			out = append(out, root)
		}
	}
	return out
}

// evidenceRoot is a folder named as evidence of a run, when it is a real folder (no link in its place) inside the state folder. The
// folder is then read as every run folder is, a descriptor at a time without following a link (OpenFolder).
func evidenceRoot(label, raw, state string) (domain.ExtraRoot, bool) {
	clean := strings.TrimRight(raw, "/")
	if info, err := os.Lstat(clean); err != nil || info.Mode()&os.ModeSymlink != 0 || !info.IsDir() {
		return domain.ExtraRoot{}, false
	}
	resolved, err := filepath.EvalSymlinks(clean)
	if err != nil || !strings.HasPrefix(resolved, state+"/") {
		return domain.ExtraRoot{}, false
	}
	return domain.ExtraRoot{Label: label, Path: resolved}, true
}

// openController opens a controller folder the launch record names: only if it is its own real path.
func openController(path string) (domain.Folder, domain.ControllerStep) {
	resolved, err := filepath.EvalSymlinks(path)
	if err != nil {
		return nil, domain.ControllerStop
	}
	if resolved != path {
		return nil, domain.ControllerSkip
	}
	f, rerr := OpenFolder("controller", path)
	if rerr != nil {
		return nil, domain.ControllerStop
	}
	return f, domain.ControllerFound
}

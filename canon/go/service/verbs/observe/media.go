package observeverbs

import (
	"archive/tar"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path"
	"strings"
	"sync"
	"sync/atomic"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/service"
	"frostline/service/authz"
)

// The capture verbs: audio and motion. They read the device's audio capture and the app's per-frame layer export, and (motion
// start, stop and status) drive the app's own observer. A folder a caller names arrives as the tar of a snapshot of it, so what is
// read was copied by the caller's own client and holds nothing the caller could swap while it is read.

// mediaCall is one call of a capture verb: the read gate, the session and the device the call names.
type mediaCall struct {
	logs *logsCall
	r    *run
	c    *service.Request
}

func (v *Verbs) mediaBegin(c *service.Request, verb string) *mediaCall {
	r := v.begin(c, verb)
	l := &logsCall{Verbs: v, r: r, c: c, team: c.Team, started: v.Clock.Now()}
	if c.Principal.Role == principal.RoleAdmin || c.Principal.Role == principal.RoleMember {
		l.account = c.Principal.Account
	}
	l.device = string(c.Device)
	if l.device == "" {
		l.device = "solo"
		if l.team && l.account != "" {
			l.device = authz.DefaultDevice(l.account, v.Facts)
		}
	}
	return &mediaCall{logs: l, r: r, c: c}
}

// session is the device's stored session, read through the gate: nil when the device has none.
func (m *mediaCall) session(ctx context.Context) (rec *record, alive bool, f *failure) {
	rec, alive, f = m.logs.currentSession(ctx)
	if f != nil {
		return nil, false, f
	}
	if gated := m.logs.gate(ctx, m.logs.device, rec); gated != nil {
		return nil, false, gated
	}
	return rec, alive, nil
}

// orNoSession is the failure a helper gave, or the refusal for a helper that gave neither a result nor a failure.
func orNoSession(f *failure) *failure {
	if f != nil {
		return f
	}
	return fail("no-session", "no frostline session")
}

// live is live_session: the device's session, running and ready.
func (m *mediaCall) live(ctx context.Context) (*record, *failure) {
	rec, alive, f := m.session(ctx)
	if f != nil {
		return nil, f
	}
	if rec == nil || rec.State == "ended" || rec.State == "failed" || !alive {
		return nil, m.logs.noSession(rec, alive)
	}
	if rec.State != "ready" {
		return nil, fail("no-session", "session is "+rec.State+", not ready").with("state", rec.State)
	}
	return rec, nil
}

// device opens the live device's capture side.
func (v *Verbs) mediaDevice(ctx context.Context, m *mediaCall) (ports.Media, *failure) {
	if v.Media == nil {
		return nil, fail("device-failed", "this core cannot reach the device's observer")
	}
	if err := m.c.Commit(); err != nil {
		return nil, denial(&authz.Denial{Message: "authorization changed"})
	}
	dev, err := v.Media(ctx, model.DeviceID(m.c.Device))
	if err != nil || dev == nil {
		return nil, readFailure(err)
	}
	if m.c.RunOwnerOnly && !OwnsDevice(&m.c.Principal, dev.Owner()) {
		return nil, fail("permission", "the run is private to its owner")
	}
	return dev, nil
}

// tarFiles is what a folder's snapshot holds that a capture verb reads: wanted entries by their path in the folder, each in a
// private file that is already unlinked.
type tarFiles map[string]*os.File

func (t tarFiles) close() {
	for name, f := range t {
		untrack(f)
		_ = f.Close()
		delete(t, name)
	}
}

// tarOpen counts the files calls hold open from callers' folders, in all: a folder of many tiny entries is cheap to send and
// would otherwise hold every descriptor of the core. tarCounted marks the files that count.
var (
	tarOpen    atomic.Int64 //nolint:gochecknoglobals // one budget for the whole core, by design
	tarCounted sync.Map     //nolint:gochecknoglobals // the files that count against it
)

// tarOpenLimit is the most such files the core holds at once, over all calls.
var tarOpenLimit int64 = 60000 //nolint:gochecknoglobals // a variable only so a test can lower it

func track(f *os.File) {
	tarCounted.Store(f, struct{}{})
	tarOpen.Add(1)
}

func untrack(f *os.File) {
	if _, counted := tarCounted.LoadAndDelete(f); counted {
		tarOpen.Add(-1)
	}
}

// readTar takes the wanted regular entries of a tar into unlinked temp files, at most limit bytes in all. An entry of any other
// kind, a link, or a name that leaves the folder is ignored; a name seen twice keeps its last.
func readTar(input *os.File, want func(name string) bool, limit int64) (tarFiles, error) {
	out := tarFiles{}
	if _, err := input.Seek(0, io.SeekStart); err != nil {
		return nil, fmt.Errorf("rewind the folder: %w", err)
	}
	reader := tar.NewReader(input)
	var total int64
	entries := 0
	for {
		header, err := reader.Next()
		if errors.Is(err, io.EOF) {
			return out, nil
		}
		if err != nil {
			out.close()
			return nil, fmt.Errorf("read the folder: %w", err)
		}
		name := path.Clean(strings.TrimPrefix(header.Name, "./"))
		if header.Typeflag != tar.TypeReg || name == "." || strings.HasPrefix(name, "../") || path.IsAbs(name) || !want(name) {
			continue
		}
		if entries++; entries > maxTarEntries {
			out.close()
			return nil, errTarLimit
		}
		if tarOpen.Load() >= tarOpenLimit {
			out.close()
			return nil, errTarBusy
		}
		total += header.Size
		if total > limit {
			out.close()
			return nil, errTarLimit
		}
		file, err := os.CreateTemp("", "frostline-media-*")
		if err != nil {
			out.close()
			return nil, fmt.Errorf("make a private copy: %w", err)
		}
		_ = os.Remove(file.Name())
		if err := copyEntry(file, reader, header.Size); err != nil {
			_ = file.Close()
			out.close()
			return nil, fmt.Errorf("copy %s: %w", name, err)
		}
		if old := out[name]; old != nil {
			untrack(old)
			_ = old.Close()
		}
		track(file)
		out[name] = file
	}
}

var (
	errTarLimit = errors.New("the folder holds more than the capture verbs read")
	errTarBusy  = errors.New("too many folders are being read at once; repeat in a moment")
)

func copyEntry(file *os.File, reader io.Reader, size int64) error {
	if _, err := io.Copy(file, io.LimitReader(reader, size)); err != nil {
		return fmt.Errorf("copy: %w", err)
	}
	return nil
}

// mediaLimit is the most a named folder may hold of what a capture verb reads.
const mediaLimit = 1 << 30

// maxTarEntries is the most files a snapshot may hold of what a capture verb reads.
const maxTarEntries = 50000

func artifactFile(name string, size int64) wire.Artifact {
	return wire.Artifact{Name: wire.SlotName(name), Kind: wire.ArtifactFile, Size: size, Mode: 0o644}
}

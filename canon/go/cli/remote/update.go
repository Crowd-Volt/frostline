package remote

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"

	"frostline/api/https"
	"frostline/cli/frontdocs"
)

// ErrUpdate is a self-update that did not replace the running front. Nothing on disk changed when it is returned (a failure
// after the replacement puts the previous binary back first).
var ErrUpdate = errors.New("update")

// previousSuffix names the copy of the replaced front, kept for `frostline update --rollback`.
const previousSuffix = ".prev"

// Smoke runs the downloaded binary once before it replaces anything, so a build that cannot start never becomes the one on
// the PATH. The default runs `context ls` against an empty config directory: the real front, no box, no kit.
type Smoke func(ctx context.Context, binary string) error

// Updated says what Update did.
type Updated struct {
	Path    string
	Skills  frontdocs.SkillReport // what the new front's `mcp skill --refresh` did, after a change (UpdateOptions.Getenv)
	From    https.Digest
	To      https.Digest
	Seq     uint64 // the signed manifest's sequence number
	Changed bool
}

// ErrOrigin is an automatic update refused because the box is not the one this front came from, or self-update is pinned off
// after a rollback (REVIEW-1690 B1, S2).
var ErrOrigin = errors.New("update origin")

// UpdateOptions are the caller's terms for an update.
type UpdateOptions struct {
	Smoke Smoke
	// Origin is the box this front came from. With Auto it must be the box being updated from, and not pinned.
	Origin *Origin
	// Getenv is the caller's environment for the new front's `mcp skill --refresh` after a change; nil runs none.
	Getenv func(string) string
	// Want is the digest the 409 that started this named, zero when the user asked: the manifest must agree with it.
	Want https.Digest
	// MinSeq is the highest sequence number already installed from this box: an older signed manifest is a replay and is
	// refused (REVIEW-1690 S1). Zero accepts any.
	MinSeq uint64
	// Auto marks an update the front started itself on a refusal.
	Auto bool
}

// skillRefreshTimeout bounds the new front's `mcp skill --refresh`: a few small files.
const skillRefreshTimeout = 20 * time.Second

// refreshSkillsWith has the front an update just installed run `mcp skill --refresh` (mcpinstall.RefreshSkills, the one
// refresh `frostline mcp` also runs as it starts): the text is built into each front, so only the new one has the new text.
// It adds no copy and keeps one its owner edited. The caller's environment decides the folders and
// FROSTLINE_SKILL_REFRESH=0. A front older than --refresh refuses that flag as usage (exit 2, naming it): it carries no newer
// skill, so there is nothing to say; any other failure (sudo included) is reported with what to run.
func refreshSkillsWith(ctx context.Context, front string, getenv func(string) string) frontdocs.SkillReport {
	ctx, cancel := context.WithTimeout(ctx, skillRefreshTimeout)
	defer cancel()
	command := exec.CommandContext(ctx, front, "mcp", "skill", "--refresh", "--json") // #nosec G204 -- the front this update installed
	command.WaitDelay = time.Second                                                   // a grandchild holding stdout open does not hold the update
	env := os.Environ()
	for _, key := range []string{"HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "FROSTLINE_SKILL_REFRESH"} {
		env = slices.DeleteFunc(env, func(entry string) bool { return strings.HasPrefix(entry, key+"=") })
		env = append(env, key+"="+getenv(key))
	}
	command.Env = env
	out, err := command.Output()
	var reply struct {
		frontdocs.SkillReport
		OK bool `json:"ok"`
	}
	if err == nil {
		err = json.Unmarshal(out, &reply)
	}
	var exit *exec.ExitError
	switch {
	case errors.As(err, &exit) && exit.ExitCode() == 2 && bytes.Contains(out, []byte("not --refresh")):
		return frontdocs.SkillReport{}
	case err != nil || !reply.OK:
		return frontdocs.SkillReport{Note: "the new front did not refresh the agent skill; run frostline mcp skill --refresh"}
	}
	return reply.SkillReport
}

// checkInstallDir refuses to update a front that someone else could race: the directory and the file must be this user's and
// not writable by group or world (REVIEW-1690 S4), since the new build is started by path before it is renamed in.
func checkInstallDir(exe string) error {
	for _, path := range []string{filepath.Dir(exe), exe} {
		info, err := os.Lstat(path)
		if err != nil {
			return fmt.Errorf("%w: %w", ErrUpdate, err)
		}
		st, ok := info.Sys().(*syscall.Stat_t)
		if !ok || int(st.Uid) != os.Geteuid() {
			return fmt.Errorf("%w: %s is not yours (%w); frostline cannot replace it", ErrUpdate, path, fs.ErrPermission)
		}
		if info.Mode().Perm()&0o022 != 0 {
			return fmt.Errorf("%w: %s is writable by group or others, so another account could swap the new build before it starts; run chmod go-w on it, or reinstall frostline into a directory of your own", ErrUpdate, path)
		}
	}
	return nil
}

// Update makes the front at exe the build the box's kit pins for this target (install), then, after a change, has the new
// front refresh this machine's installed copies of the agent skill (opt.Getenv; refreshSkillsWith). An automatic update
// (Auto) refreshes too and prints nothing of it: the next `frostline mcp` start names any copy it keeps.
func Update(ctx context.Context, rc *Resolved, self https.Build, exe string, opt UpdateOptions) (Updated, error) {
	res, err := install(ctx, rc, self, exe, opt)
	if err == nil && res.Changed && opt.Getenv != nil {
		res.Skills = refreshSkillsWith(ctx, exe, opt.Getenv)
	}
	return res, err
}

// install is the update itself. The trust chain is the context's pinned TLS key (the invite's) for the connection, then the
// box core's signature on the manifest (the invite's core key fingerprint: a process that merely holds the member serve's
// TLS key cannot sign), then the sha256 of the bytes: a binary is installed only if its hash is the signed manifest's entry
// for self.Target, and, when the 409 named a digest, only if that is the same digest. The new file is written beside exe
// (same filesystem), checked, started once (smoke), then renamed over exe, which is atomic: exe is always a whole binary.
// The old one is kept as exe.prev; if the file now at exe does not hash to the manifest's value the old one is renamed
// back. Two updates at once are serialised by a lock beside exe.
func install(ctx context.Context, rc *Resolved, self https.Build, exe string, opt UpdateOptions) (Updated, error) {
	res := Updated{Path: exe, From: self.Digest}
	if opt.Auto {
		switch {
		case opt.Origin == nil || opt.Origin.Core == "" || opt.Origin.Core != rc.Core:
			return res, fmt.Errorf("%w: this front is not %s's build", ErrOrigin, rc.Name)
		case opt.Origin.Pinned:
			return res, fmt.Errorf("%w: self-update is off after a rollback", ErrOrigin)
		}
	}
	if err := checkInstallDir(exe); err != nil {
		return res, err
	}
	pin, err := https.ParsePin(rc.Pin)
	if err != nil {
		return res, fmt.Errorf("%w: %w", ErrContext, err)
	}
	if rc.Core == "" {
		return res, fmt.Errorf("%w: this context has no core key, so its box cannot update the front; log in again with a new invite (frostline team invite NAME)", ErrUpdate)
	}
	client, err := https.NewClient(rc.URL, pin, rc.Token, self, "")
	if err != nil {
		return res, fmt.Errorf("%w: %w", ErrContext, err)
	}
	m, err := client.ClientManifest(ctx)
	if err != nil {
		return res, fmt.Errorf("%w: %w", ErrUpdate, err)
	}
	if err = m.Verify(rc.Core); err != nil {
		return res, fmt.Errorf("%w: %w; nothing was installed", ErrUpdate, err)
	}
	res.Seq = m.Seq
	if m.Seq < opt.MinSeq {
		return res, fmt.Errorf("%w: the box offers build set %d but %d is installed; refusing to go back (frostline update --rollback is the deliberate way)", ErrUpdate, m.Seq, opt.MinSeq)
	}
	pinned, perr := https.ParseDigest(m.Targets[string(self.Target)])
	if perr != nil {
		return res, fmt.Errorf("%w: the box ships no build for %s", ErrUpdate, self.Target)
	}
	if opt.Want != (https.Digest{}) && subtle.ConstantTimeCompare(opt.Want[:], pinned[:]) != 1 {
		return res, fmt.Errorf("%w: the box named two different builds for %s; not installing either", ErrUpdate, self.Target)
	}
	res.To = pinned
	if pinned == self.Digest {
		return res, nil
	}
	unlock, err := lockBeside(exe)
	if err != nil {
		return res, err
	}
	defer unlock()
	// The lock may have waited for another update that already did this one: the file is current, the running process is not.
	if cur, herr := hashFile(exe); herr == nil && cur == pinned {
		res.Changed = true
		return res, nil
	}
	tmp, err := os.CreateTemp(filepath.Dir(exe), ".frostline-update-*")
	if err != nil {
		return res, fmt.Errorf("%w: cannot write beside %s (%w); install frostline where you can write, or reinstall with the box's install command", ErrUpdate, exe, err)
	}
	defer func() { _ = os.Remove(tmp.Name()) }() // gone after the rename; the whole story if anything failed first
	got, _, err := client.DownloadClient(ctx, self.Target, tmp)
	if err == nil {
		err = tmp.Chmod(0o755)
	}
	if err == nil {
		err = tmp.Sync()
	}
	if cerr := tmp.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		return res, fmt.Errorf("%w: %w", ErrUpdate, err)
	}
	if subtle.ConstantTimeCompare(got[:], pinned[:]) != 1 {
		return res, fmt.Errorf("%w: the download from the box does not match the build its manifest pins; nothing was installed", ErrUpdate)
	}
	smoke := opt.Smoke
	if smoke == nil {
		smoke = runSmoke
	}
	if err = smoke(ctx, tmp.Name()); err != nil {
		return res, fmt.Errorf("%w: the new build does not start (%w); nothing was installed", ErrUpdate, err)
	}
	prev := exe + previousSuffix
	_ = os.Remove(prev)
	if err = os.Link(exe, prev); err != nil {
		if err = copyFile(exe, prev); err != nil {
			return res, fmt.Errorf("%w: cannot keep the current build for rollback: %w", ErrUpdate, err)
		}
	}
	if err = os.Rename(tmp.Name(), exe); err != nil {
		return res, fmt.Errorf("%w: %w", ErrUpdate, err)
	}
	if now, herr := hashFile(exe); herr != nil || now != pinned {
		if rerr := os.Rename(prev, exe); rerr != nil {
			return res, fmt.Errorf("%w: the installed file is wrong and the previous build could not be restored (%w): reinstall frostline", ErrUpdate, rerr)
		}
		return res, fmt.Errorf("%w: the installed file did not match the pinned build; the previous build is back", ErrUpdate)
	}
	_ = os.Chmod(prev, 0o600) // the kept copy is not a command on the PATH; Rollback makes it one again
	res.Changed = true
	return res, nil
}

// Rollback puts the build `update` replaced back. The build it removes becomes the new previous one, so it can be undone.
func Rollback(exe string) (Updated, error) {
	res := Updated{Path: exe}
	if err := checkInstallDir(exe); err != nil {
		return res, err
	}
	unlock, err := lockBeside(exe)
	if err != nil {
		return res, err
	}
	defer unlock()
	prev := exe + previousSuffix
	if info, lerr := os.Lstat(prev); lerr != nil || !info.Mode().IsRegular() {
		return res, fmt.Errorf("%w: there is no previous build to go back to", ErrUpdate)
	}
	if res.To, err = hashFile(prev); err != nil {
		return res, fmt.Errorf("%w: there is no previous build to go back to (%w)", ErrUpdate, err)
	}
	res.From, _ = hashFile(exe)
	swap := exe + ".swap"
	_ = os.Remove(swap)
	if err = os.Link(exe, swap); err != nil {
		return res, fmt.Errorf("%w: %w", ErrUpdate, err)
	}
	_ = os.Chmod(prev, 0o755) //nolint:gosec // the front is a command again
	if err = os.Rename(prev, exe); err != nil {
		_ = os.Remove(swap)
		return res, fmt.Errorf("%w: %w", ErrUpdate, err)
	}
	if err = os.Rename(swap, prev); err != nil {
		return res, fmt.Errorf("%w: %w", ErrUpdate, err)
	}
	_ = os.Chmod(prev, 0o600)
	res.Changed = true
	return res, nil
}

func runSmoke(ctx context.Context, binary string) error {
	dir, err := os.MkdirTemp("", "frostline-smoke-")
	if err != nil {
		return err
	}
	defer func() { _ = os.RemoveAll(dir) }()
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, binary, "context", "ls", "--json") // #nosec G204 -- the build whose hash was just checked
	cmd.Env = []string{"HOME=" + dir, "XDG_CONFIG_HOME=" + dir, "FROSTLINE_CONFIG=" + dir, "FROSTLINE_UPDATED=1", "PATH=/usr/bin:/bin"}
	cmd.Dir = dir
	if out, rerr := cmd.CombinedOutput(); rerr != nil {
		if len(out) > 200 {
			out = out[:200]
		}
		return fmt.Errorf("%w: %s", rerr, out)
	}
	return nil
}

func lockBeside(exe string) (func(), error) {
	f, err := os.OpenFile(exe+".lock", os.O_CREATE|os.O_RDWR|syscall.O_NOFOLLOW, 0o600) // #nosec G304 -- beside the running front
	if err != nil {
		return nil, fmt.Errorf("%w: cannot lock beside %s: %w", ErrUpdate, exe, err)
	}
	if err = syscall.Flock(int(f.Fd()), syscall.LOCK_EX); err != nil { // #nosec G115 -- a descriptor
		_ = f.Close()
		return nil, fmt.Errorf("%w: %w", ErrUpdate, err)
	}
	return func() { _ = syscall.Flock(int(f.Fd()), syscall.LOCK_UN); _ = f.Close() }, nil // #nosec G115 -- a descriptor
}

func hashFile(path string) (https.Digest, error) {
	var d https.Digest
	f, err := os.Open(path) // #nosec G304 -- the front and its previous copy
	if err != nil {
		return d, err
	}
	defer func() { _ = f.Close() }()
	h := sha256.New()
	if _, err = io.Copy(h, f); err != nil {
		return d, err
	}
	h.Sum(d[:0])
	return d, nil
}

func copyFile(from, to string) error {
	in, err := os.Open(from) // #nosec G304 -- the front
	if err != nil {
		return err
	}
	defer func() { _ = in.Close() }()
	tmp, err := os.CreateTemp(filepath.Dir(to), ".frostline-prev-*")
	if err != nil {
		return err
	}
	defer func() { _ = os.Remove(tmp.Name()) }()
	if _, err = io.Copy(tmp, in); err == nil {
		err = tmp.Chmod(0o755)
	}
	if cerr := tmp.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		return err
	}
	return os.Rename(tmp.Name(), to)
}

// ShortDigest is the first 12 hex digits, for messages.
func ShortDigest(d https.Digest) string { return hex.EncodeToString(d[:6]) }

package https

import (
	"context"
	"errors"
	"go/parser"
	"go/token"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"frostline/api/wire"
)

func TestDigestAndPinSpellings(t *testing.T) {
	d, err := ParseDigest(strings.Repeat("ab", 32))
	if err != nil || d.String() != strings.Repeat("ab", 32) {
		t.Fatalf("digest round trip: %v", err)
	}
	for _, bad := range []string{"", strings.Repeat("AB", 32), strings.Repeat("a", 63), strings.Repeat("g", 64)} {
		if _, perr := ParseDigest(bad); !errors.Is(perr, ErrDigest) {
			t.Errorf("ParseDigest(%q) accepted", bad)
		}
	}
	var p Pin
	p[0], p[31] = 1, 2
	back, err := ParsePin(p.String())
	if err != nil || back != p {
		t.Fatalf("pin round trip: %v", err)
	}
	for _, bad := range []string{"", "sha1//AAAA", "sha256//not-base64", "sha256//AAAA"} {
		if _, err := ParsePin(bad); !errors.Is(err, ErrConfig) {
			t.Errorf("ParsePin(%q) accepted", bad)
		}
	}
}

func TestLoadIdentityCreatesOnceAndRefusesLooseModes(t *testing.T) {
	ctx := context.Background()
	dir := filepath.Join(t.TempDir(), "tls")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	first, err := LoadIdentity(ctx, dir, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	again, err := LoadIdentity(ctx, dir, time.Now())
	if err != nil || again.Pin != first.Pin {
		t.Fatalf("second load changed the key: %v", err)
	}
	if first.Pin != PinOf(first.Cert.Leaf) {
		t.Fatal("pin is not the leaf key's")
	}
	if info, err := os.Lstat(filepath.Join(dir, identityFile)); err != nil || info.Mode() != 0o600 {
		t.Fatalf("identity mode %v: %v", info, err)
	}

	// A readable key is refused, never repaired.
	if err := os.Chmod(filepath.Join(dir, identityFile), 0o640); err != nil { //nolint:gosec // G302: the refusal under test
		t.Fatal(err)
	}
	if _, err := LoadIdentity(ctx, dir, time.Now()); !errors.Is(err, ErrPrivate) {
		t.Fatalf("group-readable key accepted: %v", err)
	}
	// A group-traversable directory is refused.
	loose := filepath.Join(t.TempDir(), "loose")
	if err := os.Mkdir(loose, 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(loose, 0o750); err != nil { //nolint:gosec // G302: the refusal under test
		t.Fatal(err)
	}
	if _, err := LoadIdentity(ctx, loose, time.Now()); !errors.Is(err, ErrPrivate) {
		t.Fatalf("loose directory accepted: %v", err)
	}
	// A symlinked key is refused.
	linked := filepath.Join(t.TempDir(), "linked")
	if err := os.Mkdir(linked, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(dir, identityFile), filepath.Join(linked, identityFile)); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadIdentity(ctx, linked, time.Now()); err == nil {
		t.Fatal("symlinked key accepted")
	}
	// A corrupt identity is refused, never regenerated: the pin clients hold must not change silently.
	corrupt := privateDir(t)
	if err := os.WriteFile(filepath.Join(corrupt, identityFile), []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadIdentity(ctx, corrupt, time.Now()); err == nil {
		t.Fatal("a corrupt identity was accepted")
	}
	if b, err := os.ReadFile(filepath.Join(corrupt, identityFile)); err != nil || string(b) != "x" { //nolint:gosec // G304: test directory
		t.Fatalf("a corrupt identity was replaced: %q %v", b, err)
	}
}

func privateDir(t *testing.T) string {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "tls")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	return dir
}

// The directory actually opened is checked, not only the path: a swap after the path check is refused.
func TestLoadIdentityChecksTheOpenedDirectory(t *testing.T) {
	loose := filepath.Join(t.TempDir(), "loose")
	if err := os.Mkdir(loose, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(loose, 0o755); err != nil { //nolint:gosec // G302: the refusal under test
		t.Fatal(err)
	}
	openRoot = func(string) (*os.Root, error) { return os.OpenRoot(loose) }
	defer func() { openRoot = os.OpenRoot }()
	if _, err := LoadIdentity(context.Background(), privateDir(t), time.Now()); !errors.Is(err, ErrPrivate) {
		t.Fatalf("a directory swapped after the path check was accepted: %v", err)
	}
}

// A FIFO planted at the identity name is refused at once instead of blocking serve's start.
func TestLoadIdentityRefusesAFIFO(t *testing.T) {
	dir := privateDir(t)
	fifo := filepath.Join(dir, identityFile)
	if err := syscall.Mkfifo(fifo, 0o600); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() {
		_, err := LoadIdentity(context.Background(), dir, time.Now())
		done <- err
	}()
	select {
	case err := <-done:
		if !errors.Is(err, ErrPrivate) {
			t.Fatalf("want ErrPrivate for a FIFO, got %v", err)
		}
	case <-time.After(5 * time.Second):
		// Unblock the stuck open so the goroutine ends.
		if w, err := os.OpenFile(fifo, os.O_WRONLY, 0); err == nil { //nolint:gosec // G304: test directory
			_ = w.Close()
		}
		t.Fatal("LoadIdentity blocked opening a FIFO")
	}
}

// A relative symlink to a good identity inside the key directory is refused: os.Root would follow it despite O_NOFOLLOW.
func TestLoadIdentityRefusesASymlink(t *testing.T) {
	dir := privateDir(t)
	if _, err := LoadIdentity(context.Background(), dir, time.Now()); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(filepath.Join(dir, identityFile), filepath.Join(dir, "real.pem")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("real.pem", filepath.Join(dir, identityFile)); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadIdentity(context.Background(), dir, time.Now()); !errors.Is(err, ErrPrivate) {
		t.Fatalf("a symlinked identity was accepted: %v", err)
	}
}

// A first start that died after writing its temporary file does not stop the next start.
func TestLoadIdentityRecoversFromAFailedFirstWrite(t *testing.T) {
	dir := privateDir(t)
	if err := os.WriteFile(filepath.Join(dir, identityTemp), []byte("half a key"), 0o600); err != nil {
		t.Fatal(err)
	}
	id, err := LoadIdentity(context.Background(), dir, time.Now())
	if err != nil {
		t.Fatalf("a crashed first start blocks serve: %v", err)
	}
	if _, serr := os.Lstat(filepath.Join(dir, identityTemp)); !errors.Is(serr, fs.ErrNotExist) {
		t.Fatalf("the temporary file is left behind: %v", serr)
	}
	again, err := LoadIdentity(context.Background(), dir, time.Now())
	if err != nil || again.Pin != id.Pin {
		t.Fatalf("the identity changed on restart: %v", err)
	}
}

// Competing first starts agree on one key.
func TestLoadIdentityConcurrentFirstStarts(t *testing.T) {
	for range 5 {
		dir := privateDir(t)
		pins := make(chan Pin, 8)
		errs := make(chan error, 8)
		var wg sync.WaitGroup
		for range 8 {
			wg.Go(func() {
				id, err := LoadIdentity(context.Background(), dir, time.Now())
				if err != nil {
					errs <- err
					return
				}
				pins <- id.Pin
			})
		}
		wg.Wait()
		close(pins)
		close(errs)
		for err := range errs {
			t.Fatalf("a concurrent first start failed: %v", err)
		}
		first := <-pins
		for p := range pins {
			if p != first {
				t.Fatal("concurrent first starts returned different keys")
			}
		}
	}
}

// An identity owned by another account is refused. Only root can make one.
func TestLoadIdentityRefusesAnotherOwner(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("needs root to chown a file to another account")
	}
	dir := privateDir(t)
	if _, err := LoadIdentity(context.Background(), dir, time.Now()); err != nil {
		t.Fatal(err)
	}
	if err := os.Chown(filepath.Join(dir, identityFile), 65534, 65534); err != nil {
		t.Fatal(err)
	}
	if _, err := LoadIdentity(context.Background(), dir, time.Now()); !errors.Is(err, ErrPrivate) {
		t.Fatalf("an identity owned by another account was accepted: %v", err)
	}
}

func TestForceScope(t *testing.T) {
	one := Grant{Devices: []wire.DeviceID{"a"}}
	two := Grant{Devices: []wire.DeviceID{"a", "b"}}
	for _, tc := range []struct {
		device wire.DeviceID
		want   wire.DeviceID
		grant  Grant
		err    bool
	}{
		{"", "", Grant{}, false},
		{"z", "z", Grant{}, false},
		{"", "a", one, false},
		{"a", "a", one, false},
		{"b", "", one, true},
		{"", "", two, true},
		{"b", "b", two, false},
		{"c", "", two, true},
	} {
		for _, sent := range []bool{false, true} { // the pin is the token's, whatever the client sent
			call := &wire.Call{Device: tc.device, Pinned: sent}
			err := ForceScope(tc.grant, call)
			if tc.err != (err != nil) || (!tc.err && call.Device != tc.want) {
				t.Errorf("ForceScope(%v, %q) = %q, %v", tc.grant.Devices, tc.device, call.Device, err)
			}
			if !tc.err && call.Pinned != (len(tc.grant.Devices) > 0) {
				t.Errorf("ForceScope(%v, %q, pinned %v) left pinned %v", tc.grant.Devices, tc.device, sent, call.Pinned)
			}
			if tc.err && !errors.Is(err, ErrScope) {
				t.Errorf("refusal %v is not ErrScope", err)
			}
		}
	}
}

func TestContentRange(t *testing.T) {
	if s, e, n, err := contentRange("bytes 0-9/10"); err != nil || s != 0 || e != 9 || n != 10 {
		t.Fatalf("valid range: %d %d %d %v", s, e, n, err)
	}
	for _, bad := range []string{"", "bytes 5-4/10", "bytes 0-10/10", "bytes -1-3/10", "items 0-1/2", "bytes 0-1/" + strconv.FormatInt(MaxBlob+1, 10)} {
		if _, _, _, err := contentRange(bad); err == nil {
			t.Errorf("contentRange(%q) accepted", bad)
		}
	}
}

// Root's condition for merging this package before serve existed (Q1), kept for what is wired now: the front is the one
// command that imports the transport (a saved context, and serve's own process); no other
// installed binary reaches serve's personality (cli/serve). Tests are not built into a binary, so a command's tests may use
// both.
func TestOnlyTheFrontImportsTheTransportYet(t *testing.T) {
	root := filepath.Join("..", "..", "cmd")
	err := filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() || !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			return err
		}
		file, perr := parser.ParseFile(token.NewFileSet(), path, nil, parser.ImportsOnly)
		if perr != nil {
			return perr
		}
		for _, spec := range file.Imports {
			p, _ := strconv.Unquote(spec.Path.Value)
			front := strings.HasPrefix(filepath.ToSlash(path), "../../cmd/frostline/")
			if (p == "frostline/api/https" || p == "frostline/cli/serve") && !front {
				t.Errorf("%s imports %s: only the front dials the transport or runs serve", path, p)
			}
		}
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
}

// An identity that appears between the check and the install is never replaced.
func TestCommitNeverReplacesAnIdentity(t *testing.T) {
	dir := privateDir(t)
	if err := os.WriteFile(filepath.Join(dir, identityFile), []byte("existing"), 0o600); err != nil {
		t.Fatal(err)
	}
	root, err := os.OpenRoot(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = root.Close() }()
	lock, err := root.Open(".")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = lock.Close() }()
	if err := commitPrivate(context.Background(), root, lock, []byte("new")); err == nil {
		t.Fatal("an existing identity was replaced")
	}
	if b, _ := os.ReadFile(filepath.Join(dir, identityFile)); string(b) != "existing" { //nolint:gosec // G304: test directory
		t.Fatalf("identity now %q", b)
	}
}

// A start waiting on another start's lock gives up with its context.
func TestLoadIdentityLockHonoursContext(t *testing.T) {
	dir := privateDir(t)
	held, err := os.Open(dir) //nolint:gosec // G304: test directory
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = held.Close() }()
	if err := syscall.Flock(int(held.Fd()), syscall.LOCK_EX); err != nil { //nolint:gosec // G115
		t.Fatal(err)
	}
	ctx, stop := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer stop()
	start := time.Now()
	if _, err := LoadIdentity(ctx, dir, time.Now()); !errors.Is(err, context.DeadlineExceeded) || time.Since(start) > 2*time.Second {
		t.Fatalf("after %v: %v", time.Since(start), err)
	}
}

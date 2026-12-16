package main

// The compiled QuickJS cache. Compiling QuickJS to native code is most of a
// worker's start (about 430 ms of CPU on a lab, MEASURED 12-15). The installer,
// as root, compiles it once into frostline-goru.cache beside the worker
// (`frostline-goru cache DIR`, wazero's compilation cache), and each run loads
// that native code instead.
//
// A run only reads the cache, before containment and before it reads any input,
// and only when root holds it alone and every file matches the sha256 pin the
// installer wrote beside it. No account writes native code that
// a later run of its own or of another account loads. A missing, stale or
// untrusted cache compiles in memory instead.

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"

	"github.com/caffeineduck/goru/executor"
	"github.com/caffeineduck/goru/hostfunc"
	"github.com/caffeineduck/goru/language/javascript"
	"golang.org/x/sys/unix"
)

// cacheName is the cache folder's name, beside the worker executable.
const cacheName = "frostline-goru.cache"

// newEngine compiles QuickJS, from the read-only cache in cacheDir when it is
// given and holds an entry this worker can load ("" compiles in memory).
func newEngine(registry *hostfunc.Registry, cacheDir string) (*executor.Executor, error) {
	options := []executor.ExecutorOption{executor.WithEngine(executor.EngineCompiler), executor.WithPrecompile(javascript.New())}
	if cacheDir != "" {
		// A miss tries to add the entry, which a read-only cache refuses: then QuickJS is compiled in memory.
		if engine, err := executor.New(registry, append(options, executor.WithDiskCache(cacheDir))...); err == nil {
			return engine, nil
		}
	}
	return executor.New(registry, options...)
}

// readOnlyCache is the installer's cache beside this executable, or "" when there is none or it is not root's alone.
func readOnlyCache() string {
	exe, err := os.Executable()
	if err != nil {
		return ""
	}
	return trusted(filepath.Join(filepath.Dir(exe), cacheName), 0)
}

// trusted is dir when owner (root, in a kit) holds it alone and it is exactly what owner filled: its parent folder, every
// entry and the pin file are owner's and not group or world writable, nothing in it is writable by this process, every file
// matches the pin's sha256, and the pin lists no file that is missing. Else "".
func trusted(dir string, owner uint32) string {
	sealed := func(info fs.FileInfo) bool {
		st, ok := info.Sys().(*syscall.Stat_t)
		return ok && st.Uid == owner && info.Mode().Perm()&0o022 == 0
	}
	if parent, err := os.Lstat(filepath.Dir(dir)); err != nil || !parent.IsDir() || !sealed(parent) {
		return ""
	}
	pinned, err := readPin(dir+pinSuffix, sealed)
	if err != nil {
		return ""
	}
	seen := 0
	err = filepath.WalkDir(dir, func(path string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		info, err := entry.Info()
		switch {
		case err != nil:
			return err
		case !entry.IsDir() && !entry.Type().IsRegular(), !sealed(info), unix.Access(path, unix.W_OK) == nil:
			return errUntrusted
		case entry.IsDir():
			return nil
		}
		name, _ := filepath.Rel(dir, path)
		sum, err := fileSum(path)
		if err != nil || pinned[name] == "" || sum != pinned[name] {
			return errUntrusted
		}
		seen++
		return nil
	})
	if err != nil || seen != len(pinned) {
		return ""
	}
	return dir
}

var errUntrusted = errors.New("the cache is not the installer's")

// pinSuffix names the cache's pin file beside it: one "SHA256  PATH" line per file, PATH relative to the cache.
const pinSuffix = ".sha256"

func readPin(path string, sealed func(fs.FileInfo) bool) (map[string]string, error) {
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || !sealed(info) || info.Size() > 64<<10 {
		return nil, errUntrusted
	}
	raw, err := os.ReadFile(path) // #nosec G304 -- the installer's pin beside the worker
	if err != nil {
		return nil, err
	}
	pinned := map[string]string{}
	for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		sum, name, ok := strings.Cut(line, "  ")
		if !ok || len(sum) != 64 || name == "" || strings.Contains(name, "..") || filepath.IsAbs(name) {
			return nil, errUntrusted
		}
		pinned[name] = sum
	}
	return pinned, nil
}

func fileSum(path string) (string, error) {
	file, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW, 0) // #nosec G304 -- a file of the installer's cache
	if err != nil {
		return "", err
	}
	defer func() { _ = file.Close() }()
	sum := sha256.New()
	if _, err := io.Copy(sum, file); err != nil {
		return "", err
	}
	return hex.EncodeToString(sum.Sum(nil)), nil
}

// fillCache compiles QuickJS into dir, as the installer does as root. Its
// folders are made 0755 and its files 0644, so every account reads the cache
// and only its owner writes it.
func fillCache(dir string) error {
	engine, err := executor.New(hostfunc.NewRegistry(), executor.WithEngine(executor.EngineCompiler),
		executor.WithPrecompile(javascript.New()), executor.WithDiskCache(dir))
	if err != nil {
		return err
	}
	if err := engine.Close(); err != nil {
		return err
	}
	var pin strings.Builder
	err = filepath.WalkDir(dir, func(path string, entry fs.DirEntry, err error) error {
		switch {
		case err != nil:
			return err
		case entry.IsDir():
			return os.Chmod(path, 0o755) // #nosec G302 -- every account reads the cache; only its owner (root) writes it
		case !entry.Type().IsRegular():
			return fmt.Errorf("%s is not a file or folder", path)
		}
		err = os.Chmod(path, 0o644) // #nosec G302 -- every account reads the cache; only its owner writes it
		if err != nil {
			return err
		}
		sum, err := fileSum(path)
		name, _ := filepath.Rel(dir, path)
		_, _ = fmt.Fprintf(&pin, "%s  %s\n", sum, name)
		return err
	})
	if err != nil {
		return err
	}
	tmp := dir + pinSuffix + ".tmp"
	err = os.WriteFile(tmp, []byte(pin.String()), 0o644) // #nosec G306 -- the pin is read by every account
	if err != nil {
		return err
	}
	return os.Rename(tmp, dir+pinSuffix)
}

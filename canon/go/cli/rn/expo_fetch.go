package rn

import (
	"archive/tar"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"frostline/internal/lockwait"
)

// The one file `rn up` fetches: Expo Go's archive, unpacked while it comes, inside a folder of ours and within limits.

const (
	expoGoFetchWait  = 30 * time.Minute
	expoGoFiles      = 100_000
	expoGoMemoryByte = 1 << 20
)

// expoGoUnpacked bounds what the archive may become on this disk; Expo Go 58 is 0.4 GB (a variable so a test can lower it).
var expoGoUnpacked int64 = 4 << 30

var errNoArchive = errors.New("not a gzip archive")

// unpackExpoGo downloads the archive (the app's files, with no folder around them) into APP and notes its size and checksum.
func (e *Env) unpackExpoGo(ctx context.Context, got *expoGo, app string) error {
	ctx, cancel := context.WithTimeout(ctx, expoGoFetchWait)
	defer cancel()
	body, size, err := expoOpen(ctx, got.URL)
	if err != nil {
		return &nextError{msg: "could not fetch Expo Go: " + err.Error(), next: "frostline rn up"}
	}
	defer func() { _ = body.Close() }()
	e.say("rn up: fetching Expo Go %s from Expo, once: %d MB, %s", got.Version, (size+500_000)/1_000_000, got.URL)
	if err = os.Mkdir(app, 0o700); err != nil {
		return fmt.Errorf("rn: %w", err)
	}
	sum := sha256.New()
	count := &byteCount{}
	archive := io.TeeReader(io.LimitReader(body, expoGoMaxBytes), io.MultiWriter(sum, count))
	err = unpackInto(archive, app)
	if err == nil { // what follows the archive's end is part of the checksum
		_, err = io.Copy(io.Discard, archive)
	}
	if err == nil && size > 0 && count.n != size {
		err = io.ErrUnexpectedEOF
	}
	switch {
	case err == nil:
	case ctx.Err() != nil:
		return &nextError{msg: "stopped while Expo Go was coming", next: "frostline rn up"}
	case errors.Is(err, errNoArchive):
		return notExpos(got.URL, "Expo Go")
	case errors.Is(err, syscall.ENOSPC) || errors.Is(err, syscall.EDQUOT):
		return &nextError{msg: "the disk is full: Expo Go needs about 1 GB free in " + filepath.Dir(filepath.Dir(app)), next: "free some space, then frostline rn up"}
	case errors.Is(err, io.ErrUnexpectedEOF) || size > 0 && count.n < size:
		return &nextError{msg: fmt.Sprintf("the download of Expo Go broke off after %d MB", count.n/1_000_000), next: "frostline rn up"}
	default:
		return &nextError{msg: "Expo Go came, but could not be unpacked: " + err.Error(), next: "frostline rn up"}
	}
	got.Bytes, got.SHA256 = count.n, hex.EncodeToString(sum.Sum(nil))
	return nil
}

type byteCount struct{ n int64 }

func (c *byteCount) Write(p []byte) (int, error) { c.n += int64(len(p)); return len(p), nil }

// unpackInto writes a tar.gz's folders, files and inner links into DIR. Everything goes through an os.Root, so no name and no
// link in the archive leads out of it.
func unpackInto(archive io.Reader, dir string) error {
	zip, err := gzip.NewReader(archive)
	if err != nil {
		if errors.Is(err, gzip.ErrHeader) || errors.Is(err, io.EOF) {
			return errNoArchive
		}
		return err //nolint:wrapcheck // the caller names it
	}
	root, err := hostOpenRoot(dir)
	if err != nil {
		return err //nolint:wrapcheck // the caller names it
	}
	defer func() { _ = root.Close() }()
	pack, left := tar.NewReader(zip), expoGoUnpacked
	for files := 0; ; files++ {
		entry, err := pack.Next()
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return err //nolint:wrapcheck // the caller names it
		}
		if left -= entry.Size; left < 0 || files >= expoGoFiles {
			return fmt.Errorf("it is larger than %d MB or %d files", expoGoUnpacked>>20, expoGoFiles)
		}
		if err := unpackEntry(root, entry, pack); err != nil {
			return err
		}
	}
}

func unpackEntry(root *os.Root, entry *tar.Header, body io.Reader) error {
	name := path.Clean(entry.Name)
	if name == "." {
		return nil
	}
	if !filepath.IsLocal(name) {
		return fmt.Errorf("it holds a name that leads out of it: %q", entry.Name)
	}
	if err := root.MkdirAll(path.Dir(name), 0o755); err != nil {
		return err //nolint:wrapcheck // the caller names it
	}
	switch entry.Typeflag {
	case tar.TypeDir:
		return root.MkdirAll(name, 0o755) //nolint:wrapcheck // the caller names it
	case tar.TypeSymlink:
		if path.IsAbs(entry.Linkname) || !filepath.IsLocal(path.Join(path.Dir(name), entry.Linkname)) { //nolint:gosec // this is the check
			return fmt.Errorf("it holds a link that leads out of it: %q", entry.Name)
		}
		return root.Symlink(entry.Linkname, name) //nolint:wrapcheck // the caller names it
	case tar.TypeReg:
		mode := os.FileMode(0o644)
		if entry.Mode&0o111 != 0 {
			mode = 0o755
		}
		file, err := root.OpenFile(name, os.O_WRONLY|os.O_CREATE|os.O_EXCL, mode)
		if err != nil {
			return err //nolint:wrapcheck // the caller names it
		}
		_, err = io.Copy(file, body) //nolint:gosec // bounded: the entry's size was counted before
		return errors.Join(err, file.Close())
	}
	return nil // the archive's own notes (a comment, a date)
}

// rememberExpoGo keeps each version's checksum and refuses other bytes under a version this account fetched before. Two calls take
// turns, and the file is replaced whole.
func rememberExpoGo(ctx context.Context, file string, got *expoGo) error {
	turn, err := hostOpen(file+".lock", os.O_RDWR|os.O_CREATE|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return fmt.Errorf("rn: %w", err)
	}
	defer func() { _ = turn.Close() }()
	if err = lockwait.Within(ctx, turn, syscall.LOCK_EX, lockWait); err != nil {
		return fmt.Errorf("rn: %w", err)
	}
	known := map[string]expoGo{}
	kept, err := readPrivate(file, expoGoMemoryByte)
	if err == nil {
		err = json.Unmarshal([]byte(kept), &known)
	}
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return &nextError{msg: "the checksums of the Expo Go versions fetched before cannot be read: " + err.Error(), next: "look at " + file + ", then remove it and run frostline rn up"}
	}
	if before, found := known[got.Version]; found && before.SHA256 != got.SHA256 {
		return &nextError{msg: fmt.Sprintf("this Expo Go %s is not the file that was fetched before: sha256 %s, it was %s", got.Version, got.SHA256, before.SHA256),
			next: "compare it with the digest on Expo's release page; if the new one is right, remove " + file}
	}
	known[got.Version] = *got
	data, err := json.Marshal(known)
	if err != nil {
		return fmt.Errorf("rn: %w", err)
	}
	fresh := file + ".new"
	if err = os.Remove(fresh); err != nil && !errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("rn: %w", err)
	}
	if err := writePrivateText(fresh, string(data)); err != nil {
		return err
	}
	return os.Rename(fresh, file) //nolint:wrapcheck // names both files
}

// line is a frostline command as a person types it for this device.
func (e *Env) line(words ...string) string {
	if e.Device != "" {
		words = append([]string{"--device", e.Device}, words...)
	}
	return strings.Join(append([]string{"frostline"}, words...), " ")
}

// upLine is this `rn up` as a person types it, on another port.
func (e *Env) upLine(o *Options, port int) string {
	words := []string{"rn", "up"}
	if o.App != "" && !o.picked {
		words = append(words, o.App)
	}
	if port != 8081 {
		words = append(words, "--port", fmt.Sprint(port))
	}
	for _, forward := range o.Forward {
		words = append(words, "--forward", fmt.Sprint(forward))
	}
	if o.WaitFor != "" {
		words = append(words, "--wait-for", "'"+strings.ReplaceAll(o.WaitFor, "'", `'\''`)+"'")
	}
	if o.Minutes != 0 && o.Minutes != 60 {
		words = append(words, "--minutes", fmt.Sprint(o.Minutes))
	}
	return e.line(words...)
}

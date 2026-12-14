package hostfacts

import (
	"context"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"syscall"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/observe"
	"frostline/ports"
)

// appLinkRows is the folder of the rows, in the agent folder: one file per bundle id, the app's applinks: entries one per line.
const appLinkRows = "app-links"

// appLinkRowMax bounds one row: AppLinksMax entries of at most AppLinkEntryMax bytes and their line ends.
const appLinkRowMax = observe.AppLinksMax * (observe.AppLinkEntryMax + 1)

// AppLinkRows keeps the universal-link domains each app's observer reported (`device open-url`), under the box's state folder
// in frostline-agent/app-links, by WebGLApps' rules: every folder on the way pinned, no link followed, a row replaced in one
// rename. Apps is the registry that says which apps are installed and when each was filed.
type AppLinkRows struct {
	Apps  func() ([]lifecycle.App, error)
	State string
	UID   uint32
}

// Record keeps bundle's entries over its row. It always writes, even the same entries: the row's time says the claim was
// reported after the app was filed.
func (a AppLinkRows) Record(_ context.Context, bundle string, entries []string) error {
	if !bundleName.MatchString(bundle) {
		return fmt.Errorf("bundle id %q is no file name", bundle)
	}
	folder, err := a.rows(true)
	if err != nil {
		return err
	}
	defer func() { _ = folder.Close() }()
	body := strings.Join(entries, "\n")
	if len(body) > appLinkRowMax {
		return fmt.Errorf("the applinks of %s are over %d bytes", bundle, appLinkRowMax)
	}
	dir, stage := int(folder.Fd()), ".set-"+rand.Text() // a bundle id never starts with a dot
	fd, err := syscall.Openat(dir, stage, syscall.O_CREAT|syscall.O_EXCL|syscall.O_WRONLY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o644)
	if err != nil {
		return fmt.Errorf("record the applinks of %s: %w", bundle, err)
	}
	file := os.NewFile(uintptr(fd), stage)
	_, err = file.WriteString(body)
	if err = errors.Join(err, file.Close()); err == nil {
		err = syscall.Renameat(dir, stage, dir, bundle)
	}
	if err != nil {
		_ = syscall.Unlinkat(dir, stage)
		return fmt.Errorf("record the applinks of %s: %w", bundle, err)
	}
	return nil
}

// Installed is the registry's apps by bundle id (of two entries with one bundle id, the one filed last), each with the entries
// of its row when the row was written after the app was filed: a row from before is an older build's claim.
func (a AppLinkRows) Installed(_ context.Context) ([]ports.InstalledClaim, error) {
	if a.Apps == nil {
		return nil, errors.New("this core reads no app registry")
	}
	apps, err := a.Apps()
	if err != nil {
		return nil, fmt.Errorf("read the app registry: %w", err)
	}
	byBundle := map[string]int{}
	out := []ports.InstalledClaim{}
	for i := range apps {
		app := &apps[i]
		if app.BundleID == nil || !bundleName.MatchString(*app.BundleID) {
			continue
		}
		var filed time.Time
		if app.Clock != nil {
			filed = app.Clock.Filed
		}
		claim := ports.InstalledClaim{Bundle: *app.BundleID, Installed: filed}
		if at, seen := byBundle[claim.Bundle]; !seen {
			byBundle[claim.Bundle] = len(out)
			out = append(out, claim)
		} else if filed.After(out[at].Installed) {
			out[at] = claim
		}
	}
	folder, err := a.rows(false)
	if err != nil {
		return out, nil //nolint:nilerr // no folder yet: no app reported a claim
	}
	defer func() { _ = folder.Close() }()
	for i := range out {
		entries, written, rowErr := a.row(folder, out[i].Bundle)
		if rowErr == nil && !written.Before(out[i].Installed) {
			out[i].Entries = entries
		}
	}
	return out, nil
}

// rows pins the folder of the rows, making it first when made is true.
func (a AppLinkRows) rows(made bool) (*os.File, error) {
	agent, err := openDeviceState(a.State, a.UID, "")
	if err != nil {
		return nil, fmt.Errorf("pin the agent folder: %w", err)
	}
	defer func() { _ = agent.Close() }()
	if made {
		if err = syscall.Mkdirat(int(agent.Fd()), appLinkRows, 0o755); err != nil && !errors.Is(err, syscall.EEXIST) {
			return nil, fmt.Errorf("make the app links folder: %w", err)
		}
	}
	folder, err := openShotDirectory(agent, appLinkRows, a.UID)
	if err != nil {
		return nil, fmt.Errorf("pin the app links folder: %w", err)
	}
	return folder, nil
}

// row reads bundle's row, a lone regular file of the host user's of at most appLinkRowMax bytes, and when it was written. The
// entries are checked for shape again by the caller (observe.AppLinks).
func (a AppLinkRows) row(folder *os.File, bundle string) ([]string, time.Time, error) {
	fd, err := syscall.Openat(int(folder.Fd()), bundle, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, time.Time{}, fmt.Errorf("open the row: %w", err)
	}
	file := os.NewFile(uintptr(fd), bundle)
	defer func() { _ = file.Close() }()
	var st syscall.Stat_t
	if !ownedRegular(fd, a.UID) || syscall.Fstat(fd, &st) != nil {
		return nil, time.Time{}, errors.New("the row is not a lone file of the host user's")
	}
	raw, err := io.ReadAll(io.LimitReader(file, appLinkRowMax+1))
	if err != nil || len(raw) > appLinkRowMax {
		return nil, time.Time{}, errors.New("the row cannot be read whole")
	}
	entries := []string{}
	if len(raw) > 0 {
		entries = strings.Split(string(raw), "\n")
	}
	return entries, time.Unix(st.Mtim.Sec, st.Mtim.Nsec), nil
}

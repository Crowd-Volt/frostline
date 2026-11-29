package ports

import (
	"context"
	"errors"
	"io"

	"frostline/domain/lifecycle"
)

// AppError is a refusal of the app the caller gave. Class "usage" is the caller's to fix (What, Why and Next in the CLI's
// words), "permission" is the registry's ownership rule, "stage" is an input the service could not take in.
type AppError struct {
	Class, What, Why, Next string
}

func (e *AppError) Error() string { return e.What }

// ErrNoRoom is what AppStage.Grow answers when the box has no room for what an archive expands to: the caller's share of
// the archive space or the disk floor. Any other error is a failure of the service.
var ErrNoRoom = errors.New("no room to unpack the archive")

// AppStage says what the caller sent: a tar of the app folder (Tree, named Root by the caller) or one archive file (.zip,
// .tar, .tar.gz, .tgz). Shown is the name the caller gave it, for messages.
type AppStage struct {
	// Copy writes the caller's descriptor once into dst, at most limit bytes (wire.Quarantine): the only read of it.
	Copy func(dst io.Writer, limit int64) (int64, error)
	// Grow asks for room for bytes about to be unpacked from an archive file, on top of what the caller's input already holds:
	// the unpacked size counts against the caller's share, the box's and the disk floor, as the file's own size does (nil:
	// nothing is counted). It answers ErrNoRoom when they do not fit.
	Grow  func(bytes int64) error
	Root  string
	Shown string
	Tree  bool
}

// AppPlan is what `add` decided before installing: where the app is filed and who may replace what is there.
type AppPlan struct {
	// Check refuses a replacement of an app the caller does not own (nil: nobody is refused).
	Check func(lifecycle.InstalledApp) *lifecycle.AppRefusal
	// Alias is --name as the caller gave it, nil for the bundle's own name.
	Alias *string
	// Owner is the caller's account on a team box, "" otherwise: a new app is filed under it.
	Owner string
	// AddedBy is recorded beside a shared app.
	AddedBy string
	// Sig is the identity of the source build (the client's), "" when it could not be told.
	Sig           string
	Shared        bool
	ResourcesOnly bool
}

// AppAdded is what an install filed: Name is the name `up` takes (OWNER/NAME when filed under an owner).
type AppAdded struct {
	Info  *lifecycle.AppInfo
	Name  string
	Owner string
	Path  string
	Bytes int64
}

// StagedApp is one app unpacked in a private folder; it is installed once or closed.
type StagedApp interface {
	// Stem is the bundle's name without ".app".
	Stem() string
	// Close removes everything staged.
	Close() error
}

// AppInstaller is the host side of `add`: the registry and the private staging in front of it.
type AppInstaller interface {
	// Existing is the app filed as rel ("NAME" or "OWNER/NAME"), when there is one.
	Existing(rel string) (lifecycle.InstalledApp, bool)
	// Kept is the app filed as rel when it was added from a build with sig and its copy is untouched, else nil.
	Kept(rel, sig string) *lifecycle.AppInfo
	// MarkAdded drops the upload mark of the app filed as rel.
	MarkAdded(rel string)
	// Stage copies the caller's input once into a private folder, unpacks it and finds the app.
	Stage(ctx context.Context, in AppStage) (StagedApp, error)
	// Install files the staged app in the registry.
	Install(st StagedApp, plan *AppPlan) (*AppAdded, error)
}

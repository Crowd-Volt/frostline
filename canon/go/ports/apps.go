package ports

import (
	"context"
	"errors"
	"io"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/domain/room"
)

// AppError is a refusal of the app the caller gave. Class "usage" is the caller's to fix (What and Why in the CLI's words,
// Step the way on), "permission" is the registry's ownership rule, "stage" is an input the service could not take in, "busy"
// is an app a live session runs.
type AppError struct {
	Class, What, Why string
	Step             nextstep.Step
}

func (e *AppError) Error() string { return e.What }

// ErrNoRoom is what AppStage.Grow answers when the box has no room for what an archive expands to: the caller's share of
// the archive space or the disk floor. Any other error is a failure of the service.
var ErrNoRoom = room.ErrNoRoom

// RoomError is the archive budget's refusal, which is an ErrNoRoom: what is using the room and the command that frees it.
type RoomError = room.Refusal

// Starting is the next step that starts an app on the iOS it needs: app is its name or path, flag is `--runtime VERSION`, or nothing for the
// default iOS.
type Starting func(app string, flag ...string) nextstep.Step

// AppStage says what the caller sent: a tar of the app folder (Tree, named Root by the caller) or one archive file (.zip,
// .tar, .tar.gz, .tgz). Shown is the name the caller gave it, for messages.
type AppStage struct {
	// Copy writes the caller's descriptor once into dst, at most limit bytes (wire.Quarantine): the only read of it.
	Copy func(dst io.Writer, limit int64) (int64, error)
	// Grow asks for room for bytes about to be unpacked from an archive file, on top of what the caller's input already holds:
	// the unpacked size counts against the caller's share, the box's and the disk floor, as the file's own size does (nil:
	// nothing is counted). It answers ErrNoRoom when they do not fit.
	Grow func(bytes int64) error
	// Admit is told how many files, folders and links a folder's tar makes (the folders its paths only imply included) before any
	// of them is written: an error of its own refuses the folder and is what Stage answers (nil: nobody asks).
	Admit func(entries int) error
	Root  string
	Shown string
	Tree  bool
}

// AppPlan is what `add` decided before installing: where the app is filed.
type AppPlan struct {
	// Alias is --name as the caller gave it, nil for the bundle's own name.
	Alias *string
	// Start starts the app on the device of the launch.
	Start Starting
	// Owner is the caller's account on a team box, "" otherwise: a new app is filed under it.
	Owner string
	// AddedBy is recorded beside a shared app.
	AddedBy string
	// Sig is the identity of the source build (the client's), "" when it could not be told.
	Sig string
	// Via marks how the app arrived: "upload" for the folder a launch installed. A later `add` of the same bytes drops the mark.
	Via string
	// Runtime is the setup key of the iOS runtime the launch asked for (up --runtime), "" for the default one: the app must run there.
	Runtime string
	// Source is the path the caller gave, for the command a refusal advises.
	Source        string
	Shared        bool
	ResourcesOnly bool
}

// AppAdded is what an install filed: Name is the name `up` takes (OWNER/NAME when filed under an owner).
type AppAdded struct {
	// Release says that the launch has its copy, or will take none. Until then the store keeps the build, also when another is
	// filed at Path. Only a launch's own install has one (nil otherwise).
	Release func()
	Info    *lifecycle.AppInfo
	Name    string
	Owner   string
	Path    string
	// At is when it was filed (HoldFiled's answer).
	At time.Time
	// Build names the filed build itself. Another may be filed at Path at any moment, so a launch that copies the app later is
	// given Build too: it copies that one or refuses.
	Build string
	// Cleared names the old records that went first because the disk was too full for the app ("": none).
	Cleared string
	Bytes   int64
	// Shared is how many of Bytes are files another app of the account already held, the same bytes, now shared with it (hard links).
	Shared int64
}

// StagedApp is one app unpacked in a private folder; it is installed once or closed.
type StagedApp interface {
	// Stem is the bundle's name without ".app".
	Stem() string
	// Sig is the identity of the staged build (frostline_human.source_sig of its folder), "" when it cannot be told.
	Sig() string
	// Close removes everything staged.
	Close() error
}

// ErrAddedApp is what AppInstaller.Install answers a launch's upload when an `app add` filed other files under its name.
var ErrAddedApp = errors.New("an added app has this name")

// ErrNoApp is what AppRemover.Remove answers when the registry has no app of the name asked for (any more).
var ErrNoApp = errors.New("no such app in the registry")

// AppRemoval is what `remove` decided before taking an app out. Its functions run under the registry's install lock, one
// after the other, so an add of the same name cannot slip in between them and the rename that takes the app out.
type AppRemoval struct {
	// Pick names the app to remove as the registry holds it now ("NAME" or "OWNER/NAME"); ok is false when there is none.
	Pick func() (rel string, ok bool)
	// Busy refuses the removal of the app while a live session runs it (nil: nothing is running). isApp says whether a
	// session's app source is the app being removed, a link or not.
	Busy func(isApp func(source string) bool) *AppError
}

// AppRemoved is the app that went: where it was filed.
type AppRemoved struct {
	Path string
}

// AppRemover is the host side of `remove`: the registry's apps, taken out one at a time under the install lock.
type AppRemover interface {
	// Locate is the registry entry ("NAME" or "OWNER/NAME") that the folder at the absolute path is, links resolved; ok is
	// false when it is no entry of the registry.
	Locate(path string) (rel string, ok bool)
	// Remove takes the app plan picks out of the registry: it moves it, whole, to a name nothing lists, drops its records,
	// then deletes what it moved. ErrNoApp when plan.Pick finds none or the app is gone; an *AppError for a refusal by Busy,
	// in which case nothing has changed. A tree that cannot be deleted is left under that name for the next sweep, and
	// the app is gone all the same.
	Remove(plan *AppRemoval) (*AppRemoved, error)
}

// AppInstaller is the host side of `add`: the registry and the private staging in front of it.
type AppInstaller interface {
	// Existing is the app filed as rel ("NAME" or "OWNER/NAME"), when there is one.
	Existing(rel string) (lifecycle.InstalledApp, bool)
	// Kept is the app filed as rel when it was added from a build with sig and its copy is untouched, else nil.
	Kept(rel, sig string) *lifecycle.AppInfo
	// SameBuild is the app filed as rel when its files are the staged ones (times aside), else nil.
	SameBuild(rel string, st StagedApp) *AppAdded
	// CheckRuns is why the app filed as rel cannot run on the runtime with that setup key ("" the default one), else nil. start is what the
	// refusal advises when the iOS the app needs is set up here.
	CheckRuns(rel, runtime string, start Starting) *AppError
	// MarkAdded drops the upload mark of the app filed as rel.
	MarkAdded(rel string)
	// Stage copies the caller's input once into a private folder, unpacks it and finds the app.
	Stage(ctx context.Context, in AppStage) (StagedApp, error)
	// Install files the staged app in the registry. A launch's upload replaces only an earlier upload (ErrAddedApp).
	Install(st StagedApp, plan *AppPlan) (*AppAdded, error)
	// SharedRefusal is why this box takes no `add --shared`, nil where it takes one.
	SharedRefusal() *AppError
}

// AppStore is the whole registry: what `add` and `remove` both work on.
type AppStore interface {
	AppInstaller
	AppRemover
	AppCopies
}

// AppCopies are the copies that launches made of their apps. Each is one build for good, whatever is filed under its name since.
type AppCopies interface {
	// HoldCopy keeps a copy (its folder, and its receipt's sha256) until release, for one more launch of that very build when its
	// device is down. ok is false when it is not there any more.
	HoldCopy(ctx context.Context, dir, receipt string) (release func(), ok bool)
	// CopyRuns is why the copy in dir of the app that was filed at a path cannot run on the runtime with that setup key ("" the default
	// one), else nil. start is the command that starts it, to which the refusal adds the runtime it needs.
	CopyRuns(dir, filed, runtime string, start Starting) *AppError
	// HoldFiled is the app filed at a path of the registry now, kept until its Release; nil when there is none.
	HoldFiled(path string) *AppAdded
	// Signature is what a build that HoldFiled answered is by its files alone, as `app.signature` of a launch names its own; "" when it
	// cannot be read, or another is filed there since. It reads the whole app the first time.
	Signature(filed *AppAdded) string
}

// AppRecord is what the app registry (STATE/apps) knows about one entry besides its files: who added a shared app, the identity
// of the build it was copied from and its stored launch recipe. They are rows of the core's store (adapters/sqlite), never files
// beside the app, which a device or another account could swap.
type AppRecord struct {
	// Launched is when an `up` last started the app, Warned when its owner was last told it is unused (app list, doctor or an
	// add); zero when never. They decide which of an account's apps an add removes as unused (lifecycleverbs/unused.go).
	Launched, Warned time.Time
	AddedBy          *string // the account that added a shared app; nil when none is recorded
	Entry            string  // "NAME" for a shared app, "OWNER/NAME" for an account's own
	Source           []byte  // {"sig":..., "copy":..., "at":..., "via"?:...}; nil when the app was not added from a signed build
	Launch           []byte  // {"recipe": {...}}; nil when none is stored
}

// AppSeen keeps the two times of an app's record that expire unused apps: an `up` stamps Launched, a list that shows the app
// as unused stamps Warned. A row is made for an app that has none.
type AppSeen interface {
	PutAppLaunched(ctx context.Context, entry string, at time.Time) error
	// AppLaunched is the entry's Launched now (zero when never or no row): an add re-reads it under the install lock.
	AppLaunched(ctx context.Context, entry string) (time.Time, error)
	PutAppWarned(ctx context.Context, entries []string, at time.Time) error
}

// AppBook is the registry's records in the core's store.
type AppBook interface {
	AppSeen
	AppRecord(ctx context.Context, entry string) (rec AppRecord, found bool, err error)
	AppRecords(ctx context.Context) (map[string]AppRecord, error)
	PutAppAdded(ctx context.Context, entry string, addedBy *string, source []byte) error
	PutAppSource(ctx context.Context, entry string, source []byte) error
	PutAppLaunch(ctx context.Context, entry string, launch []byte) error
	DeleteApp(ctx context.Context, entry string) error
	// AppLaunchesSince is when the store began keeping launches (the first start of a core that keeps them): a launch before then
	// left no record. Zero when it does not say.
	AppLaunchesSince(ctx context.Context) (time.Time, error)
	// LegacyAppsImported says whether an older kit's sidecar files were already taken in: after that a file is never read again (a
	// device that can write the registry's folder could plant one).
	LegacyAppsImported(ctx context.Context) (bool, error)
	// ImportApps takes the records an older kit's files held (a field that is set replaces the row's, one that is not leaves it) and
	// marks the import done, in one transaction, even for no records.
	ImportApps(ctx context.Context, records []AppRecord) error
}

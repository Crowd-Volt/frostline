package ports

import (
	"context"

	"frostline/domain/appdata"
	"frostline/domain/nextstep"
)

// StoreRef names one app's saved data: the data key of a device ("default", "@account", "@account@device") and the bundle id.
type StoreRef struct{ Key, Bundle string }

// SavedError is a refusal of the saved data's own: Kind is the class of the CLI's error (usage, busy, not-found, full, internal),
// Bytes and Limit say what a clone found when it was too big for its limit.
type SavedError struct {
	Kind, Message string
	Step          nextstep.Step
	Bytes, Limit  int64
}

func (e *SavedError) Error() string { return e.Message }

// ClearResult is what an erase of one store did.
type ClearResult struct {
	Shared   *appdata.SharedNote `json:"shared,omitempty"`
	Store    string              `json:"store"`
	Keychain string              `json:"keychain,omitempty"`
	Why      string              `json:"why,omitempty"`
	Kept     []string            `json:"kept,omitempty"`
	Cleared  bool                `json:"cleared"`
}

// CloneReport is what a clone of a saved home did, as its receipt keeps it.
type CloneReport struct {
	Replaced      *bool   `json:"replaced,omitempty"`
	CloneMode     string  `json:"clone_mode"`
	Method        string  `json:"method"`
	Files         int64   `json:"files"`
	Bytes         int64   `json:"bytes"`
	Xattrs        int64   `json:"xattrs"`
	XattrsSkipped int64   `json:"xattrs_skipped"`
	XattrsDropped int64   `json:"xattrs_dropped"`
	MS            float64 `json:"ms"`
	Seconds       float64 `json:"seconds"`
}

// SnapshotSave is one snapshot save: the store it copies, the snapshot it makes, the room it may take, and the app the caller named
// (for the next step a refusal gives). Replace is the caller's --force.
type SnapshotSave struct {
	Member, Name, App string
	// Session is the agent session that saves it ("" for none): a Code Mode run of another session cannot list, restore or
	// remove it (service.Caller.Foreign).
	Session  string
	From     StoreRef
	LimitMiB int64
	Replace  bool
}

// SnapshotRestore is one restore of a snapshot into a store. InUse says whether a live session runs the store's data: it is asked once
// the device's launch lock is held, so no launch can start between the answer and the copy.
type SnapshotRestore struct {
	InUse func(ctx context.Context) (bool, error)
	// Device is the device whose launch lock is held ("" is the solo one).
	Device   string
	Member   string
	Name     string
	Into     StoreRef
	LimitMiB int64
}

// LiveClone is one copy of a running device's live app home into a new store (`fork`): Home is the home as the device sees it,
// read while its caller holds the device still; From names the device it came from, for the receipt. The store must hold no
// saved data.
type LiveClone struct {
	Home     string
	From     string
	Into     StoreRef
	LimitMiB int64
}

// SavedData is the box's saved app data (STATE/appdata/KEY/BUNDLE) and the named snapshots of it a caller keeps
// (STATE/appdata-snapshots/MEMBER/NAME): the file operations of `data` and `snapshot`, each under the store's own lock so a save in
// progress, a clear and a clone never interleave. Member is "local" on a box with no accounts and "@account" on a team box.
type SavedData interface {
	// Root is the folder the saved data is kept in.
	Root() string
	// Store is the folder of one store as the session records name it (their app_data.store), "" when the key or the bundle id
	// cannot name one.
	Store(ref StoreRef) string
	// Stores is every store of the box with what its record says.
	Stores(ctx context.Context) ([]appdata.Store, error)
	// Clear erases one store: moved aside whole first, so a launch never sees half a tree. The keychain goes too unless keepKeychain;
	// a group container another app of the device also uses is kept unless force.
	Clear(ctx context.Context, ref StoreRef, keepKeychain, force bool) (ClearResult, error)
	// Snapshots are the member's snapshots by name.
	Snapshots(ctx context.Context, member string) ([]appdata.Snapshot, error)
	// SnapshotBundle is the app a snapshot holds (its receipt); found is false when the member has no such snapshot.
	SnapshotBundle(ctx context.Context, member, name string) (bundle string, found bool, err error)
	// Save clones a store into a snapshot under the member's quota (the quota's lock is held for the decision and the copy).
	Save(ctx context.Context, req *SnapshotSave) (CloneReport, error)
	// Restore clones a snapshot into a store that holds no saved data.
	Restore(ctx context.Context, req *SnapshotRestore) (CloneReport, error)
	// CloneLive copies a running device's live home into a store that holds no saved data (see LiveClone). It never follows a link
	// out of the home, and a copy that ends with ctx is not published.
	CloneLive(ctx context.Context, req *LiveClone) (CloneReport, error)
	// DropStages removes the half-made clones (a store's .fork-new stage) that a clone which ended with its process left behind, each
	// under its store's lock, and says how many. It reads the notes the clones made of themselves, no device's folder, so a core
	// calls it as it starts, however much is saved.
	DropStages(ctx context.Context) (int, error)
	// DropLostStages removes the half-made clones nothing wrote down (an older frostline made them): it looks through every device's
	// folder, at its leisure, and does nothing for a week after a look that came to its end. A core calls it beside its devices.
	DropLostStages(ctx context.Context) (int, error)
	// Remove deletes one of the member's snapshots; not-found when there is none.
	Remove(ctx context.Context, member, name string) error
	// Quota is what one member may keep: the box's environment names it, else the default.
	Quota() appdata.Quota
}

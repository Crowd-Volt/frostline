// Package appdata decides what an app's saved data and a member's named snapshots of it allow: who sees which store, what an erase
// keeps, what a snapshot may take, and how a snapshot's record reads. It reads nothing: the adapter brings the facts and does the
// work.
package appdata

import (
	"encoding/json"
	"fmt"
	"path"
	"regexp"
	"slices"
	"sort"
	"strings"

	"frostline/domain/nextstep"
)

// Store is one app's saved data on one data key, as its record says. Key is "default" or a device's name on a box with no
// accounts, and "@account" or "@account@device" on a team box.
type Store struct {
	Key     string
	Bundle  string
	Path    string
	SavedAt json.RawMessage
	Files   json.RawMessage
	Bytes   json.RawMessage
	Saved   bool
}

// VisibleTo is the stores an account may list: a member of a team box their own (their default device's key and their other
// devices'), an admin and a box with no accounts every store. A key never matches another account whose name starts with it.
func VisibleTo(stores []Store, account string, everyone bool) []Store {
	if everyone || account == "" {
		return stores
	}
	var out []Store
	for i := range stores {
		if stores[i].Key == "@"+account || strings.HasPrefix(stores[i].Key, "@"+account+"@") {
			out = append(out, stores[i])
		}
	}
	return out
}

// SnapshotName is the shape of a snapshot's name: a folder of the caller's own, never a path with a separator, a dot or a leading
// hyphen in it.
var snapshotName = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,63}$`)

// ValidSnapshotName says name may name a snapshot.
func ValidSnapshotName(name string) bool { return snapshotName.MatchString(name) }

// NameProblem is what a name that may not name a snapshot is told.
const NameProblem = "snapshot names use 1 to 64 ASCII letters, digits or hyphens and start with a letter or digit"

var bundleID = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z._-]{0,254}$`)

// ValidBundleID says bundle may name a store (frostline_core.BUNDLE_ID_RE, and never a dot dot in it).
func ValidBundleID(bundle string) bool {
	return IsBundleIdentifier(bundle) && !strings.Contains(bundle, "..")
}

// IsBundleIdentifier says an app may carry bundle as its id (frostline_core.BUNDLE_ID_RE): no shell word, separator or leading
// period. A dot dot is allowed, because a real app carries one: Loop built without a team id is com..loopkit.Loop.
func IsBundleIdentifier(bundle string) bool { return bundleID.MatchString(bundle) }

// SystemGroupContainer is the system File Provider's group, recreated fresh at every launch: never app state.
const SystemGroupContainer = "group.com.apple.FileProvider.LocalStorage"

// The folders of an app's home an erase tells apart.
const (
	KeychainRel = "Library/Keychains"
	GroupsRel   = "Library/Group Containers"
)

// ClearFacts is what an erase finds in one store: whether the home has a keychain folder, and the application groups of its
// group containers that another app on the same device also stores (their ids are in Shared, and Present says whether the
// folder is there to keep).
type ClearFacts struct {
	Shared      []string
	Present     []string
	HasKeychain bool
}

// ClearPlan is what an erase keeps and says: the entries of the home that go back into a fresh one, and the note about shared
// group containers.
type ClearPlan struct {
	Shared *SharedNote
	Keep   []string
}

// SharedNote is the answer's word about a group container another installed app also uses.
type SharedNote struct {
	Kept    []string `json:"kept,omitempty"`
	Groups  []string `json:"groups,omitempty"`
	Why     string   `json:"why,omitempty"`
	Deleted []string `json:"deleted,omitempty"`
}

// SharedWhy is why a shared group container was kept.
const SharedWhy = "another installed app on this device also uses this group; pass --force to delete it"

// PlanClear is frostline_core.app_data_clear's decision (canon4.33 L4-0184, canon4.35): the keychain goes unless keepKeychain; a
// group container another app of the device also uses is kept unless force.
func PlanClear(f *ClearFacts, keepKeychain, force bool) ClearPlan {
	var plan ClearPlan
	if keepKeychain && f.HasKeychain {
		plan.Keep = append(plan.Keep, KeychainRel)
	}
	if len(f.Shared) == 0 {
		return plan
	}
	shared := slices.Clone(f.Shared)
	sort.Strings(shared)
	if force {
		plan.Shared = &SharedNote{Deleted: shared}
		return plan
	}
	var kept []string
	for _, id := range shared {
		if slices.Contains(f.Present, id) {
			kept = append(kept, GroupsRel+"/"+id)
		}
	}
	plan.Keep = append(plan.Keep, kept...)
	sort.Strings(kept)
	plan.Shared = &SharedNote{Kept: kept, Groups: shared, Why: SharedWhy}
	return plan
}

// Snapshot is one named snapshot as its receipt says; Problem is set when it has none.
type Snapshot struct {
	Bundle  *string `json:"bundle_id"`
	Problem string  `json:"problem,omitempty"`
	Name    string  `json:"name"`
	// Session is the agent session that saved it, "" for none (its receipt says). The custody check reads it; replies do not carry it.
	Session string `json:"-"`
	// Device is the data key of the device it was saved from (its receipt's forked_from), "" when the receipt names none. A call
	// through a device-pinned token reaches only its device's snapshots; replies do not carry it.
	Device    string          `json:"-"`
	SavedAt   json.RawMessage `json:"saved_at"`
	CloneMode json.RawMessage `json:"clone_mode"`
	Bytes     int64           `json:"bytes"`
	Files     int64           `json:"files"`
}

// Quota is a member's snapshot allowance: how many, and how many MiB of saved data in all. A snapshot is a full logical copy (a
// reflink shares blocks only until either side is written, and a copy takes every byte), so the quota counts bytes as saved.
type Quota struct{ Count, MiB int }

// DefaultQuota is the allowance when the box's environment names none.
var DefaultQuota = Quota{Count: 16, MiB: 8192} //nolint:gochecknoglobals // a constant pair

// Listing is the answer to `snapshot list` and the one `snapshot rm` ends with (which adds what it removed).
type Listing struct {
	Action  string `json:"action"`
	Removed string `json:"removed,omitempty"`
	nextstep.Said
	Snapshots []Snapshot  `json:"snapshots"`
	Quota     ListedQuota `json:"quota"`
	Bytes     int64       `json:"bytes"`
	Count     int         `json:"count"`
	OK        bool        `json:"ok"`
}

// ListedQuota is the allowance and what is used of it.
type ListedQuota struct {
	MaxCount  int     `json:"max_count"`
	MaxMiB    int     `json:"max_mib"`
	UsedCount int     `json:"used_count"`
	UsedMiB   float64 `json:"used_mib"`
}

// List is the listing of a member's snapshots under their quota.
func List(rows []Snapshot, q Quota) Listing {
	var used int64
	for i := range rows {
		used += rows[i].Bytes
	}
	next := nextstep.Help("state save").Hint("save keeps an app's data under a name, once its device is down")
	if len(rows) > 0 {
		next = nextstep.Words("`state rm` with a name removes that snapshot")
	}
	if rows == nil {
		rows = []Snapshot{}
	}
	return Listing{OK: true, Action: "list", Snapshots: rows, Count: len(rows), Bytes: used, Said: next.Said(""),
		Quota: ListedQuota{MaxCount: q.Count, MaxMiB: q.MiB, UsedCount: len(rows), UsedMiB: round1(float64(used) / (1 << 20))}}
}

func round1(x float64) float64 {
	v, _ := json.Number(fmt.Sprintf("%.1f", x)).Float64()
	return v
}

// Refusal is a refusal of a snapshot call: the class of the CLI's error, its words and the next step.
type Refusal struct {
	Class, Message string
	Step           nextstep.Step
}

// Held is the way on for a member whose snapshots leave no room for another one.
func Held() nextstep.Step {
	return nextstep.Frostline("state", "list").Hint("the list is what you hold; `state rm` removes a snapshot you no longer need")
}

// Decision is what a save is allowed: whether it replaces a snapshot, and how many bytes of the quota are left for the clone.
type Decision struct {
	Refusal *Refusal
	Left    int64
	Replace bool
}

// Save is a snapshot save's decision under the quota: an existing name needs force, and the others may not already hold the
// count or the bytes.
func Save(rows []Snapshot, name string, force bool, q Quota) Decision {
	exists := false
	var others []Snapshot
	for i := range rows {
		if rows[i].Name == name {
			exists = true
		} else {
			others = append(others, rows[i])
		}
	}
	if exists && !force {
		return Decision{Refusal: &Refusal{"usage", "snapshot " + name + " already exists",
			nextstep.Frostline("state", "list").Hint("save under a name that is not in the list, or add --replace to put this data in place of the old")}}
	}
	var held int64
	for i := range others {
		held += others[i].Bytes
	}
	left := int64(q.MiB)<<20 - held
	if len(others) >= q.Count || left <= 0 {
		return Decision{Refusal: &Refusal{"full", fmt.Sprintf("you hold %d snapshots (%.0f MiB): the quota is %d snapshots and %d MiB of saved data",
			len(others), float64(held)/(1<<20), q.Count, q.MiB), Held()}}
	}
	return Decision{Left: left, Replace: exists}
}

// StorePath is the folder of an app's saved data under the state folder (frostline_core.app_data_store): STATE/appdata/KEY/BUNDLE,
// or "" when the key or the bundle id cannot name one.
func StorePath(state, key, bundle string) string {
	if key == "" || key == "." || key == ".." || strings.ContainsAny(key, "/\x00") || !ValidBundleID(bundle) {
		return ""
	}
	return path.Join(state, "appdata", key, bundle)
}

// ValidMember says member names a snapshot folder: "local" on a box with no accounts, "@account" on a team box.
func ValidMember(member string) bool { return member == "local" || memberRE.MatchString(member) }

var memberRE = regexp.MustCompile(`^@[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$`)

package lifecycle

import (
	"encoding/json"
	"errors"
	"time"
)

// DefaultDeviceType is frostline_devices.DEFAULT_ID: the device type `devices types` marks as the default.
const DefaultDeviceType = "iphone-17"

// App is one registry app as `frostline app list` lists it (frostline_human.list_apps). The fields are the order Python
// wrote them in; Owner is "" for an app with no recorded adder.
type App struct {
	BundleID   *string       `json:"bundle_id"`
	Version    *string       `json:"version"`
	Executable *string       `json:"executable"`
	Owner      *string       `json:"owner"`
	Up         *string       `json:"up"`
	WebGL      *WebGLSetting `json:"webgl,omitempty"`
	// Unused is set on an account's app no `up` started for 14 days (lifecycleverbs/unused.go); nil otherwise.
	Unused *UnusedApp `json:"unused,omitempty"`
	// Clock is what decides Unused: when the app was filed, last launched and last shown as unused; nil when unknown. Not listed.
	Clock     *AppClock       `json:"-"`
	Name      string          `json:"name"`
	Path      string          `json:"path"`
	Display   string          `json:"display"`
	Note      string          `json:"note,omitempty"`
	Platforms []string        `json:"platforms"`
	Launch    json.RawMessage `json:"launch,omitempty"`
	Shared    bool            `json:"shared,omitempty"`
}

// AppClock is when a registry app was filed (its folder's time), last started by an `up` and last shown as unused; zero for never.
// Recorded is when the core's store began keeping launches (the first start of a core that keeps them, the upgrade from one that
// did not): a launch before then left no record, so the app's time without one counts from then. Zero: not known, and the app is
// then never called unused.
type AppClock struct {
	Filed, Launched, Warned, Recorded time.Time
}

// UnusedApp is the `unused` of an app row: days since it was filed or last launched, the time from which an `app add` removes it,
// and what keeps it.
type UnusedApp struct {
	Since     time.Time `json:"since"`
	ExpiresAt time.Time `json:"expires_at"`
	Next      string    `json:"next"`
	Days      int       `json:"days"`
}

// DeviceType is one row of `frostline device types` (frostline_devices.list_types).
type DeviceType struct {
	ID                  string          `json:"id"`
	Name                string          `json:"name"`
	ProfileSHA256       string          `json:"profile_sha256"`
	DiagonalIn          json.RawMessage `json:"diagonal_in"`
	ModelIdentifier     json.RawMessage `json:"model_identifier"`
	Pixels              []int           `json:"pixels"`
	Unmeasured          json.RawMessage `json:"unmeasured"`
	PPI                 json.RawMessage `json:"ppi"`
	Family              json.RawMessage `json:"family"`
	Covers              []string        `json:"covers"`
	Points              []int           `json:"points"`
	SafeAreaPortrait    json.RawMessage `json:"safe_area_portrait"`
	StatusBarHeight     json.RawMessage `json:"status_bar_height"`
	DisplayCornerRadius json.RawMessage `json:"display_corner_radius"`
	RequiresRuntime     json.RawMessage `json:"requires_runtime"`
	Posture             json.RawMessage `json:"posture"`
	Postures            []Posture       `json:"-"` // closed, half, open: a phone with two screens; none on every other device
	Scale               int             `json:"scale"`
	Default             bool            `json:"default"`
}

// Posture is one way to fold a phone with two screens, as its profile says it.
type Posture struct {
	Name string // closed, half or open
	// Regions are the scene regions an app reads with UIView reservedRegions(kind:), "" for none: "kind:X,Y,W,H[,margins][:name]" in the
	// screen's own points, ";" between; a name that begins with "-" is a region that is not active in this posture (host_scene.m).
	Regions string
	Angle   float64 // what the hinge says, in radians
	Panel   int     // the lit screen's id
	Points  [2]int  // the lit screen's size
	Hinge   int32   // UIHingeStatus
	Motion  bool    // the phone is seen to fold (the display host's fold_motion.h); else it shows the end at once
}

// DeviceProc is one process of a device: mldr, darlingserver or any process naming a device prefix (.../dn-XXXX/p).
// Prefix is "" for a bare mldr or darlingserver that no ancestor ties to a device; AgeS is nil when the boot time or the
// process start is unknown.
type DeviceProc struct {
	AgeS   *float64 `json:"age_s"`
	Comm   string   `json:"comm"`
	Folder string   `json:"-"`
	PID    int      `json:"pid"`
}

// Forward is a device's live forward as ps lists it: its id, the address it reaches and the host name a member mapped.
type Forward struct {
	ID         string
	Reach      string
	Name       *string
	NameMapped json.RawMessage
}

// ErrProcDeadline is a device-process query that did not finish within its deadline (`ps` reports a timeout).
var ErrProcDeadline = errors.New("process inspection deadline exceeded")

// BgPause is the background build's pause record (AGENT_ROOT/bgcache.frozen): it waits while the user works.
type BgPause struct {
	Launching bool
	HoldUntil float64
}

// ProcScope is which cgroups a ps looks in: the device units of UIDs, the served slices of ServedUIDs, and every served
// slice when AllServed.
type ProcScope struct {
	UIDs       []uint32
	ServedUIDs []uint32
	AllServed  bool
}

// TrustedRoot is one development root a device trusts on its later launches (`frostline device trust` adds one): what `status` lists
// as trusted_roots, where `trust list` listed them. A file that is no certificate is listed with its error.
type TrustedRoot struct {
	SubjectCN  *string `json:"subject_cn"`
	SelfIssued *bool   `json:"self_issued,omitempty"`
	SHA256     string  `json:"sha256,omitempty"`
	Path       string  `json:"path"`
	Error      string  `json:"error,omitempty"`
	Bytes      int     `json:"bytes,omitempty"`
}

// UsageOf names what a device's usage is read from (DESIGN-limits-usage C1, C2): its launch unit while it runs, its run record's
// stop counters once it has ended; Up and Ended are its record's t_up and ended (Unix seconds, 0 when unknown).
type UsageOf struct {
	Unit  string
	Run   string
	Up    float64
	Ended float64
	Live  bool
}

// DeviceUsage is what one device used of the host, as its `device list` row shows it. Source is "live" (read now from its
// cgroup) or "stopped" (the counters its unit's stop hook kept); a field the source cannot say is left out.
type DeviceUsage struct {
	UpS          *float64 `json:"up_s,omitempty"`
	CPUS         *float64 `json:"cpu_s,omitempty"`
	MemBytes     *int64   `json:"mem_bytes,omitempty"`
	MemPeakBytes *int64   `json:"mem_peak_bytes,omitempty"`
	CPUWaitS     *float64 `json:"cpu_wait_s,omitempty"`
	Source       string   `json:"source"`
}

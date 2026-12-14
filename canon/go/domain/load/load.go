// Package load is the box's load readout (DESIGN-density-6-admission, PR 1 of 3): what the devices on this box use now,
// measured, and where that sits against the knee the 8 / 12 / 16 A/B found. It decides nothing; admission (PR 3) will read
// the same figures. Pure: the host adapter samples, this package judges.
package load

import (
	"math"
	"strings"
)

// The knee and the memory floor. Their basis, root's ruling of 2026-12-14: step p95 stays within 1.25x the lightly loaded box's
// p95, so the knee can be derived again on other hardware.
//
// MEASURED (lab, 8 vCPUs / 31 GiB, 4.38.38 + the /frames bound + D360, fresh devices, half ParityLab and half Bluesky, all
// looping, ABCCBA, n=2 per arm, 300 s windows, 0 failures in every arm):
//
//	N   steps/h/vCPU  PL p95 ms  Bsky p95 ms  PSI cpu some avg10  box busy
//	8   ~6,560        ~1,130     ~1,510       47                  0.79
//	12  ~8,130        ~1,310     ~1,670-1,760 74                  0.94
//	16  ~8,310        ~1,520     ~1,900-1,940 86                  0.98
//
// 8 -> 12 gave +25 % throughput for p95 +11-16 %; 12 -> 16 gave +2 % for another +14-16 %. An active device asked ~0.79 core
// (0.58 in its unit, ~0.2 of host work), so 12 of them ask ~9.5 cores of 8: 1.2x. PSI cpu full stayed 0 at every N.
const (
	// KneeDemandPerVCPU is the active demand, in cores per vCPU, at the knee.
	KneeDemandPerVCPU = 1.2
	// KneePSISome is box PSI cpu some avg10 (percent) at the knee: over it, admission (PR 3) waits.
	KneePSISome = 75.0
	// KneeBusy is the box's busy CPU share at the knee: past it, a device added no work.
	KneeBusy = 0.94
	// MemReserveFrac is the share of RAM kept free. MEASURED (lab, 31 GiB): the box stalled ~15 s once MemAvailable fell
	// through ~7 GiB (0.22) while the shared cache built beside 8 uncached devices, and 3 flows failed.
	MemReserveFrac = 0.22
	// ActiveCores is the use, in cores over the sample window, from which a device reads as active. MEASURED: idle 0.02,
	// active 0.58-0.70.
	ActiveCores = 0.10
	// ActivePrior is what one active device asks, in cores, its host-side work included (MEASURED at N=8: 4.67 cores in 8
	// units plus ~1.65 outside them). A device's measured use cannot show demand past the box (device cores were 5.3 at both 12
	// and 16), so the demand is counted from this until PR 2's per-app cost model replaces it.
	ActivePrior = 0.79
)

// Background reserves: the anon peak each background kind held, kept free for it for as long as it is live (root's §5b
// ruling). MEASURED (lab, 8 vCPUs / 31 GiB): the shared-cache build's anon peaked at 5.03 GiB (its 9.5 GB "memory peak" is
// mostly page cache); prewarm 1.55 GiB, an order pass 1.22 GiB.
const (
	gib             = 1 << 30
	BuildReserve    = 5 * gib
	PassReserve     = 16 * gib / 10
	reserveRounding = 1 << 20
)

// Role is what a launch unit runs.
type Role string

// The roles: the account's own device, and the runtime's own background work.
const (
	RoleDevice Role = "device"
	RoleBuild  Role = "shared-cache build"
	RolePass   Role = "background pass"
)

// The runtime's own devices: the shared-cache build and its passes run on BackgroundDevice (the build's session is
// bgcache-*), LaunchServices prep on PrepDevice (lifecycleverbs bgDevice, lsDevice).
const (
	BackgroundDevice = "bgcache"
	PrepDevice       = "bgls"
)

// RoleOf is a launch's role from its device and session id: the background device's bgcache-* session is the shared-cache
// build and any other is a pass; LaunchServices prep is a pass; every other device is the account's.
func RoleOf(device, session string) Role {
	switch {
	case device == BackgroundDevice && strings.HasPrefix(session, "bgcache-"):
		return RoleBuild
	case device == BackgroundDevice || device == PrepDevice:
		return RolePass
	default:
		return RoleDevice
	}
}

// Activity is what a device is doing in the sample window.
type Activity string

// Active and idle by CPU use, paused by `device pause` (a paused device counts memory only).
const (
	Active Activity = "active"
	Idle   Activity = "idle"
	Paused Activity = "paused"
)

// Unit is one live launch unit to sample: its device, unit name, role and whether `device pause` stopped it.
type Unit struct {
	Device string `json:"device"`
	Name   string `json:"unit"`
	Role   Role   `json:"role"`
	Paused bool   `json:"-"`
}

// Minute is a device's last measured minute (the cost tracker's sample): the cores it asked (used plus waited), the cores it
// used, and whether it was active.
type Minute struct {
	Asked  float64 `json:"cores_asked"`
	Used   float64 `json:"cores_used"`
	Active bool    `json:"active"`
}

// UnitSample is one unit's use over the window, with what the cost model knows of it: its app key, the prediction for one
// active device of that key, and its last measured minute (each nil when not known yet).
type UnitSample struct {
	Key       *Key        `json:"app,omitempty"`
	Predicted *Prediction `json:"predicted,omitempty"`
	Minute    *Minute     `json:"last_minute,omitempty"`
	Unit
	Cores        float64 `json:"cores"`
	AnonBytes    int64   `json:"anon_bytes"`
	FileBytes    int64   `json:"file_bytes"`
	CurrentBytes int64   `json:"current_bytes"`
	WaitAvg10    float64 `json:"cpu_wait_some_avg10"`
}

// Host is the box over the window.
type Host struct {
	VCPUs         int     `json:"vcpus"`
	WindowS       float64 `json:"window_s"`
	Busy          float64 `json:"busy"`
	CPUSome       float64 `json:"psi_cpu_some_avg10"`
	CPUFull       float64 `json:"psi_cpu_full_avg10"`
	MemSome       float64 `json:"psi_memory_some_avg10"`
	MemFull       float64 `json:"psi_memory_full_avg10"`
	MemTotal      int64   `json:"mem_total_bytes"`
	MemAvailable  int64   `json:"mem_available_bytes"`
	PSIUnreadable bool    `json:"-"`
}

// Sample is one reading of the host and its units.
type Sample struct {
	Units []UnitSample
	Host  Host
}

// Guard is one live signal against its knee value.
type Guard struct {
	Name  string  `json:"name"`
	Value float64 `json:"value"`
	Limit float64 `json:"limit"`
	Over  bool    `json:"over"`
}

// Device is one unit's row in the readout.
type Device struct {
	Activity Activity `json:"activity"`
	UnitSample
}

// Readout is what doctor shows: counts, the measured demand against the knee, the live guards and the memory floor.
type Readout struct {
	Devices        []Device `json:"devices"`
	Guards         []Guard  `json:"guards"`
	Host           Host     `json:"host"`
	ActiveN        int      `json:"active"`
	IdleN          int      `json:"idle"`
	PausedN        int      `json:"paused"`
	BackgroundN    int      `json:"background"`
	ModelledN      int      `json:"modelled"`
	DemandCores    float64  `json:"demand_cores"`
	MeasuredCores  float64  `json:"measured_cores"`
	KneeCores      float64  `json:"knee_cores"`
	MemReserve     int64    `json:"mem_reserve_bytes"`
	BgReserve      int64    `json:"background_reserve_bytes"`
	MemHeadroom    int64    `json:"mem_headroom_bytes"`
	UnderKnee      bool     `json:"under_knee"`
	CacheBuilding  bool     `json:"shared_cache_building"`
	ReadoutOnly    bool     `json:"readout_only"`
	PressureUnread bool     `json:"psi_unreadable,omitempty"`
}

// Assess judges a sample. The demand is each active device's predicted cost (the per-app model, else ActivePrior); what
// they use now is MeasuredCores. A device's activity is its last measured minute when the tracker has one (a 1 s window reads
// a looping device as idle between its flow runs), else the window.
func Assess(s *Sample) Readout {
	r := Readout{Host: s.Host, ReadoutOnly: true, PressureUnread: s.Host.PSIUnreadable}
	for i := range s.Units {
		d := Device{UnitSample: s.Units[i], Activity: activity(&s.Units[i])}
		r.Devices = append(r.Devices, d)
		r.count(&d)
	}
	r.DemandCores = round2(r.DemandCores)
	r.MeasuredCores = round2(r.MeasuredCores)
	r.KneeCores = round2(KneeDemandPerVCPU * float64(s.Host.VCPUs))
	r.Guards = []Guard{
		guard("demand cores", r.DemandCores, r.KneeCores, false),
		guard("psi cpu some avg10", s.Host.CPUSome, KneePSISome, true),
		guard("busy", s.Host.Busy, KneeBusy, true),
	}
	r.UnderKnee = true
	for _, g := range r.Guards {
		r.UnderKnee = r.UnderKnee && !g.Over
	}
	r.MemReserve = roundMiB(MemReserveFrac * float64(s.Host.MemTotal))
	r.MemHeadroom = s.Host.MemAvailable - r.MemReserve - r.BgReserve
	return r
}

// count adds one device to the readout's tallies: background work counts its role's memory reserve beyond what its anon
// already holds, and never CPU (it runs at idle weight); a paused device counts memory only.
func (r *Readout) count(d *Device) {
	switch {
	case d.Role != RoleDevice:
		r.BackgroundN++
		r.CacheBuilding = r.CacheBuilding || d.Role == RoleBuild
		r.BgReserve += max(0, reserve(d.Role)-d.AnonBytes)
	case d.Activity == Paused:
		r.PausedN++
	case d.Activity == Active:
		r.ActiveN++
		r.MeasuredCores += d.Cores
		r.DemandCores += demand(&d.UnitSample)
		if d.Predicted != nil && d.Predicted.Source == FromApp {
			r.ModelledN++
		}
	default:
		r.IdleN++
	}
}

func activity(u *UnitSample) Activity {
	switch {
	case u.Paused:
		return Paused
	case u.Minute != nil:
		if u.Minute.Active {
			return Active
		}
		return Idle
	case u.Cores >= ActiveCores:
		return Active
	default:
		return Idle
	}
}

// demand is what one active device asks: its prediction, else the prior.
func demand(u *UnitSample) float64 {
	if u.Predicted != nil {
		return u.Predicted.DemandCores
	}
	return ActivePrior
}

func reserve(role Role) int64 {
	if role == RoleBuild {
		return BuildReserve
	}
	return PassReserve
}

// guard compares a value with its limit: strict says over at the limit itself (the live signals); the demand may reach it.
func guard(name string, value, limit float64, strict bool) Guard {
	over := value > limit
	if strict {
		over = value >= limit
	}
	return Guard{Name: name, Value: round2(value), Limit: limit, Over: over}
}

func round2(x float64) float64 { return math.Round(x*100) / 100 }

func roundMiB(x float64) int64 { return int64(math.Round(x/reserveRounding)) * reserveRounding }

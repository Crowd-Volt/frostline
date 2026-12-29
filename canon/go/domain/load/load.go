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
// looping, ABCCBA, n=2 per arm, 300 s windows, 0 failures in every arm), counting device CPU used:
//
//	N   steps/h/vCPU  PL p95 ms  Bsky p95 ms  PSI cpu some avg10  box busy
//	8   ~6,560        ~1,130     ~1,510       47                  0.79
//	12  ~8,130        ~1,310     ~1,670-1,760 74                  0.94
//	16  ~8,310        ~1,520     ~1,900-1,940 86                  0.98
//
// The knee is set in the model's own unit, cores asked (each active device's predicted demand, PR 2's per-app model), from
// a second A/B (lab, same box and apps, 4.38.38 + PR 1 + PR 2, N = 8 10 12 14 14 12 10 8, 300 s windows, 0 failures in all
// 8 arms; medians of the two arms per N; demand and PSI are the doctor readout every 20 s with all N active):
//
//	N   steps/h/vCPU  PL p95 ms     Bsky p95 ms   cores asked  PSI cpu some avg10  box busy (1 s)
//	8   6,170-6,235   1,257-1,264   1,617-1,622   7.52         56-58               0.67-0.92
//	10  6,752-6,944   1,384-1,409   1,730-1,734   9.0-9.35     71-73               0.80-0.99
//	12  7,177-7,411   1,493-1,523   1,823-1,855   10.26-10.5   80                  0.31-1.00
//	14  7,488-7,603   1,619-1,640   1,926-1,973   11.41-11.62  86                  0.97-0.99
//
// Throughput never fell (+3.5 % from 12 to 14), so the bend is p95's: ParityLab's crosses 1.25x N=8's (1,576 ms) between 12
// (1.20x) and 14 (1.29x), at N ~ 13.1 by linear interpolation, where cores asked read ~11.0 (1.37 x 8) and PSI ~83.5.
// Admission adds the new device's prediction (~0.85 core for these apps) to what the box asks: with 11 up (~9.8, INFERRED
// between 10 and 12) the 12th fits; with 12 up (~10.4) a 13th does not. PSI cpu full stayed 0 at every N. Busy is not a
// guard: in 1 s samples it read 0.99 at N=10 and its median 0.97-0.98 from 12 to 14 while throughput still rose.
const (
	// KneeDemandPerVCPU is the demand, in cores asked per vCPU, at the knee.
	KneeDemandPerVCPU = 1.37
	// KneePSISome is box PSI cpu some avg10 (percent) at the knee: over it, admission waits.
	KneePSISome = 83.0
	// BusyFull is the busy share of the box's CPUs from which its CPU pressure means that they are taken (Host.Pressure). Every
	// reading above with the pressure over its knee was 0.97 busy or more; a fifth of the CPUs idle is room for one device.
	BusyFull = 0.8
	// MemReserveFloor and MemReserveFrac set the memory kept free: MemReserveFloor plus MemReserveFrac of RAM (MemReserve).
	// MEASURED (lab, 31 GiB, the shared cache building beside 8 uncached devices, MemAvailable sampled every 2 s): the last
	// normal sample was at 7.07 GiB; the sampler then stalled 10 s after 5.82 GiB and 15 s after 4.60 GiB, and devices failed
	// at ~4.2 GiB. 2 GiB + 0.2 x 31 = 8.2 GiB keeps 1.1 GiB above the last normal sample (0.22 x RAM, 6.8 GiB, did not). The
	// floor keeps a small box's reserve from shrinking with its RAM: 5.2 GiB on 16 GiB (INFERRED until measured on one).
	MemReserveFloor = 2 * gib
	MemReserveFrac  = 0.2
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

// Unit is one live launch unit to sample: its device, unit name, role, whether `device pause` stopped it, whether it was asked to sleep
// between its calls (up --sleep-idle), and whether it did: Slept is a sleep now or within its last measured minute.
type Unit struct {
	Device string `json:"device"`
	Name   string `json:"unit"`
	Role   Role   `json:"role"`
	Paused bool   `json:"-"`
	Sleeps bool   `json:"sleeps_between_calls,omitempty"`
	Slept  bool   `json:"slept_lately,omitempty"`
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
	// Assumed counts the device as active without a measure of it (AssumeActive).
	Assumed      bool    `json:"assumed_active,omitempty"`
	Cores        float64 `json:"cores"`
	AnonBytes    int64   `json:"anon_bytes"`
	FileBytes    int64   `json:"file_bytes"`
	CurrentBytes int64   `json:"current_bytes"`
	WaitAvg10    float64 `json:"cpu_wait_some_avg10"`
}

// Host is the box over the window. VCPUs are the CPUs it shows; CPUs are those the devices may use, and CPUsWhy says in words why these
// are fewer: a container shows the CPUs of the machine below it, whatever it was given. Busy is the share in use: of the CPUs shown, of
// the set it may run on, or of a CPU limit above the devices, whichever is the largest. DevicesCPUSome is the CPU pressure of the
// account's devices alone, all of them together.
type Host struct {
	CPUsWhy        string  `json:"cpus_why,omitempty"`
	VCPUs          int     `json:"vcpus"`
	CPUs           float64 `json:"cpus"`
	WindowS        float64 `json:"window_s"`
	Busy           float64 `json:"busy"`
	CPUSome        float64 `json:"psi_cpu_some_avg10"`
	DevicesCPUSome float64 `json:"devices_psi_cpu_some_avg10"`
	CPUFull        float64 `json:"psi_cpu_full_avg10"`
	MemSome        float64 `json:"psi_memory_some_avg10"`
	MemFull        float64 `json:"psi_memory_full_avg10"`
	MemTotal       int64   `json:"mem_total_bytes"`
	MemAvailable   int64   `json:"mem_available_bytes"`
	PSIUnreadable  bool    `json:"-"`
	// DevicesUnread: the account's devices have a cgroup and its pressure could not be read, so nobody can tell whose wait it is.
	DevicesUnread bool `json:"-"`
}

// Usable is the number of CPUs the devices may use: a limit can give a part of one.
func (h *Host) Usable() float64 {
	if h.CPUs > 0 {
		return h.CPUs
	}
	return float64(h.VCPUs)
}

// Pressure is the CPU pressure a new device is judged by. The kernel counts a task that its own cgroup's CPU limit holds back as
// one that waits for a CPU, so a build under a CPUQuota puts the box's pressure over any knee while most CPUs are idle. With a part
// of them idle (BusyFull) only the devices' own pressure counts: that one is high when a limit holds the devices themselves (a
// CPUQuota on their slice), and then one more would wait like the others. With no window the busy share is not known, and the box's
// pressure counts, as it does when the devices' own could not be read.
func (h *Host) Pressure() float64 {
	if h.WindowS > 0 && h.Busy < BusyFull && !h.DevicesUnread {
		return min(h.CPUSome, h.DevicesCPUSome)
	}
	return h.CPUSome
}

// PressureOpen says that the box's pressure is over its knee and that only a window can tell whether it counts (Pressure).
func (h *Host) PressureOpen() bool {
	return h.WindowS == 0 && h.CPUSome >= KneePSISome && h.DevicesCPUSome < KneePSISome && !h.DevicesUnread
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
// Pausable is the part of the background reserve, and PausableAnon the memory, of the runtime's own background device (the
// shared-cache build or its pass): the work a foreground up pauses (Admit's preempt). CPUPressure is the pressure that counts
// (Host.Pressure).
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
	CPUPressure    float64  `json:"cpu_pressure"`
	MemReserve     int64    `json:"mem_reserve_bytes"`
	BgReserve      int64    `json:"background_reserve_bytes"`
	Pausable       int64    `json:"pausable_reserve_bytes,omitempty"`
	PausableAnon   int64    `json:"pausable_anon_bytes,omitempty"`
	MemHeadroom    int64    `json:"mem_headroom_bytes"`
	UnderKnee      bool     `json:"under_knee"`
	CacheBuilding  bool     `json:"shared_cache_building"`
	ReadoutOnly    bool     `json:"readout_only"`
	PressureUnread bool     `json:"psi_unreadable,omitempty"`
}

// Assess judges a sample. The demand is each active device's predicted cost (the per-app model, else ActivePrior; of one that sleeps
// between its calls, what its own last minute says: demand); what they use now is MeasuredCores. A device's activity is its last measured minute when the tracker has one (a 1 s window reads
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
	r.KneeCores = round2(KneeDemandPerVCPU * s.Host.Usable())
	r.CPUPressure = round2(s.Host.Pressure())
	r.Guards = []Guard{
		guard("demand cores", r.DemandCores, r.KneeCores, false),
		guard("psi cpu some avg10", s.Host.Pressure(), KneePSISome, true),
	}
	r.UnderKnee = true
	for _, g := range r.Guards {
		r.UnderKnee = r.UnderKnee && !g.Over
	}
	r.MemReserve = MemReserve(s.Host.MemTotal)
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
		if d.Device == BackgroundDevice {
			r.Pausable += max(0, reserve(d.Role)-d.AnonBytes)
			r.PausableAnon += d.AnonBytes
		}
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
	case u.Assumed || u.Cores >= ActiveCores:
		return Active
	default:
		return Idle
	}
}

// AssumeActive counts every device as active of which only a window could tell whether it is (one that runs and has no measured
// minute yet), and says whether there is one. A device that is active asks the most CPU it can.
func AssumeActive(s *Sample) bool {
	some := false
	for i := range s.Units {
		if u := &s.Units[i]; u.Role == RoleDevice && !u.Paused && u.Minute == nil {
			u.Assumed, some = true, true
		}
	}
	return some
}

// CountsCPU says whether the readout counts this unit's demand now: it reads active (its last measured minute, else this
// window). A device that started a moment ago may not yet, so admission adds its prediction itself.
func (u *UnitSample) CountsCPU() bool { return activity(u) == Active }

// demand is what one active device asks: its prediction, else the prior.
//
// A device that sleeps between its calls (up --sleep-idle) asks what it used in its last measured minute and a part of what it waited,
// with the host's share in proportion, and never more than the above. Whether it is asleep at the moment of the question says nothing:
// it can wake at any call, and its agent's next minute is most like the last one. So one that nobody called for a minute counts in
// memory alone, as an idle device does, one that an agent works with counts for the part of the time that it is awake, and when many
// agents wake theirs more often the next start waits as it does for devices that never sleep.
//
// The waiting is not charged in full. A device that never sleeps has always more to do, so each second it waited is one it would have
// used. The work of a sleeping one is its calls: a call that waits takes longer and is done all the same, its CPU is in what was used,
// and only the calls that this pushed out of the minute are missing. So the time it waited is charged at what the device used over the
// whole minute: used * (1 + waited), which is twice the use at most. When so many wait that this is too little, the box's CPU pressure
// is over KneePSISome, which holds the next start whatever this says.
//
// A device that was asked to sleep and did not (an idle time longer than its agent's pauses, a script that keeps it awake) is an awake
// one, and is judged as any other; so is one before its first measured minute.
func demand(u *UnitSample) float64 {
	full, unit := ActivePrior, UnitPrior
	if u.Predicted != nil {
		full, unit = u.Predicted.DemandCores, u.Predicted.UnitCores
	}
	if !u.Sleeps || !u.Slept || u.Minute == nil || unit <= 0 {
		return full
	}
	waited := min(1, max(0, u.Minute.Asked-u.Minute.Used))
	return min(full, u.Minute.Used*(1+waited)*full/unit)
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

// MemReserve is the memory a box of memTotal bytes keeps free: MemReserveFloor plus MemReserveFrac of it.
func MemReserve(memTotal int64) int64 {
	return roundMiB(MemReserveFloor + MemReserveFrac*float64(memTotal))
}

func round2(x float64) float64 { return math.Round(x*100) / 100 }

func roundMiB(x float64) int64 { return int64(math.Round(x/reserveRounding)) * reserveRounding }

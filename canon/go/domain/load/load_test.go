package load

import "testing"

const mib = 1 << 20

func host(busy, some, availGiB float64) Host {
	return Host{VCPUs: 8, WindowS: 1, Busy: busy, CPUSome: some, MemTotal: 31 * gib, MemAvailable: int64(availGiB * gib)}
}

func dev(name string, cores float64) UnitSample {
	return UnitSample{Unit: Unit{Device: name, Name: "u-" + name, Role: RoleDevice}, Cores: cores, AnonBytes: 500 * mib}
}

// The knee A/B's two sides, as the readout reads them: 12 active devices at PSI 80 (busy 0.97, no guard) are under it on 8
// vCPUs; 14 at PSI 86 are over it on both guards.
func TestTheABArmsSitEitherSideOfTheKnee(t *testing.T) {
	var twelve, fourteen []UnitSample
	for i := range 14 {
		d := dev(string(rune('a'+i)), 0.44)
		if i < 12 {
			twelve = append(twelve, d)
		}
		fourteen = append(fourteen, d)
	}
	under := Assess(&Sample{Host: host(0.97, 80, 19.4), Units: twelve})
	if !under.UnderKnee || under.ActiveN != 12 || under.KneeCores != 10.96 || under.DemandCores != 9.48 || under.MeasuredCores != 5.28 {
		t.Fatalf("12 active: %+v", under)
	}
	over := Assess(&Sample{Host: host(0.98, 86, 17.6), Units: fourteen})
	if over.UnderKnee || len(over.Guards) != 2 {
		t.Fatalf("14 active read as under the knee: %+v", over.Guards)
	}
	for _, g := range over.Guards { // 14 x 0.79 = 11.06 cores asked of 10.96, though the units used only 6.16
		if !g.Over {
			t.Errorf("guard %s not over at 14 active: %+v", g.Name, g)
		}
	}
}

// A live guard is over at its knee value itself; the demand may reach its own. Busy alone never holds a device.
func TestAGuardIsOverAtItsLimitTheDemandIsNot(t *testing.T) {
	at := Assess(&Sample{Host: host(BusyFull, KneePSISome, 20)})
	if at.UnderKnee || !at.Guards[1].Over {
		t.Fatalf("at the live limit: %+v", at.Guards)
	}
	if busy := Assess(&Sample{Host: host(1, KneePSISome-1, 20)}); !busy.UnderKnee {
		t.Fatalf("a busy box under the PSI knee: %+v", busy.Guards)
	}
	var full []UnitSample
	for i := range 13 { // 13 x 0.79 = 10.27 of 10.96: under; a 14th asks 11.06
		full = append(full, dev(string(rune('a'+i)), 0.3))
	}
	if edge := Assess(&Sample{Host: host(0.5, 10, 20), Units: full}); edge.Guards[0].Over || !edge.UnderKnee {
		t.Fatalf("13 active on 8 vCPUs: %+v", edge.Guards[0])
	}
	if past := Assess(&Sample{Host: host(0.5, 10, 20), Units: append(full, dev("n", 0.3))}); !past.Guards[0].Over {
		t.Fatalf("14 active on 8 vCPUs: %+v", past.Guards[0])
	}
}

// Idle is under ActiveCores, paused is whatever pause says, and neither adds demand; a paused device is never active.
func TestActivityByCoresAndPause(t *testing.T) {
	paused := dev("p", 0.9)
	paused.Paused = true
	r := Assess(&Sample{Host: host(0.2, 5, 25), Units: []UnitSample{dev("a", ActiveCores), dev("i", 0.02), paused}})
	if r.ActiveN != 1 || r.IdleN != 1 || r.PausedN != 1 || r.DemandCores != ActivePrior || r.MeasuredCores != ActiveCores {
		t.Fatalf("counts: %+v", r)
	}
	if r.Devices[2].Activity != Paused {
		t.Fatalf("a paused device read as %s", r.Devices[2].Activity)
	}
}

// Background work: no CPU against the knee whatever it uses (it runs at idle weight), its role's reserve kept beyond what its
// anon already holds, and the build marks the cache window. The headroom takes the reserve and the background's share.
func TestBackgroundCountsMemoryReserveNotCPU(t *testing.T) {
	build := UnitSample{Unit: Unit{Device: "bgcache", Name: "u-b", Role: RoleBuild}, Cores: 2.5, AnonBytes: 2 * gib, FileBytes: 7 * gib}
	pass := UnitSample{Unit: Unit{Device: "bgcache", Name: "u-p", Role: RolePass}, Cores: 1, AnonBytes: 2 * gib}
	r := Assess(&Sample{Host: host(0.4, 20, 28), Units: []UnitSample{build, pass}})
	if r.DemandCores != 0 || r.MeasuredCores != 0 || r.ActiveN != 0 || r.BackgroundN != 2 || !r.CacheBuilding {
		t.Fatalf("background read as demand: %+v", r)
	}
	if r.BgReserve != 3*gib { // the build holds 2 of its 5 GiB; the pass already holds more than its 1.6
		t.Fatalf("background reserve %d, want %d", r.BgReserve, int64(3*gib))
	}
	wantReserve := int64(8397) * mib // 2 GiB + 0.2 of 31 GiB, to the MiB
	if r.MemReserve != wantReserve || r.MemHeadroom != 28*gib-wantReserve-3*gib {
		t.Fatalf("reserve %d headroom %d", r.MemReserve, r.MemHeadroom)
	}
}

// The window measured on the lab: MemAvailable 4.0 GiB of 31 is under the floor, so the headroom is negative.
func TestTheCacheWindowStallReadsUnderTheFloor(t *testing.T) {
	r := Assess(&Sample{Host: host(0.78, 50, 4.0)})
	if r.MemHeadroom >= 0 {
		t.Fatalf("headroom %d at 4 GiB free of 31", r.MemHeadroom)
	}
	if !r.ReadoutOnly {
		t.Fatal("PR 1's readout must say it decides nothing")
	}
}

// The tracker's last minute decides activity over the 1 s window (a looping device can sit idle for a second between its
// runs), and an active device's demand is its prediction.
func TestTheLastMinuteDecidesActivityAndThePredictionTheDemand(t *testing.T) {
	quiet := dev("q", 0.01)
	quiet.Minute = &Minute{Asked: 0.6, Used: 0.5, Active: true}
	quiet.Predicted = &Prediction{Source: FromApp, DemandCores: 0.5}
	busy := dev("b", 0.9)
	busy.Minute = &Minute{Asked: 0.03, Used: 0.03}
	r := Assess(&Sample{Host: host(0.3, 10, 20), Units: []UnitSample{quiet, busy}})
	if r.ActiveN != 1 || r.IdleN != 1 || r.Devices[0].Activity != Active || r.DemandCores != 0.5 || r.ModelledN != 1 {
		t.Fatalf("%+v", r)
	}
}

// The kernel counts what a CPU limit holds back as waiting for a CPU. Read on a box of 16 with two builds held to 2 cores each: the
// box's pressure 85, its devices' own 0.04, 33 to 41 % of the CPUs in use. Such pressure holds no device. A box that is really taken,
// or devices that a limit of their own holds back, do; and it never holds one that the box's own pressure would have let in.
func TestThePressureOfAGroupUnderACPULimitHoldsNoDevice(t *testing.T) {
	for name, tc := range map[string]struct {
		busy, box, devices, counted float64
		over                        bool
	}{
		"two builds under a limit":             {busy: 0.41, box: 85, devices: 0.04, counted: 0.04},
		"the same builds without it":           {busy: 0.99, box: 85, devices: 0.04, counted: 85, over: true},
		"a fifth of the CPUs idle and no more": {busy: BusyFull, box: 85, devices: 0.04, counted: 85, over: true},
		"a limit on the devices themselves":    {busy: 0.41, box: 90, devices: 88, counted: 88, over: true},
		"their limit, the box's pressure low":  {busy: 0.41, box: 60, devices: 88, counted: 60},
		"nothing waits":                        {busy: 0.2, box: 3, devices: 1, counted: 1},
	} {
		h := host(tc.busy, tc.box, 20)
		h.DevicesCPUSome = tc.devices
		r := Assess(&Sample{Host: h})
		if r.CPUPressure != tc.counted || r.UnderKnee == tc.over || r.Guards[1].Over != tc.over || h.PressureOpen() {
			t.Errorf("%s: counted %v, under the knee %v, guard %+v", name, r.CPUPressure, r.UnderKnee, r.Guards[1])
		}
		h.WindowS, h.Busy = 0, 0 // read at one moment: nobody knows how busy the CPUs are, so the box's pressure counts
		open := tc.box >= KneePSISome && tc.devices < KneePSISome
		if r := Assess(&Sample{Host: h}); r.CPUPressure != tc.box || h.PressureOpen() != open {
			t.Errorf("%s, at one moment: counted %v, open %v, want %v and %v", name, r.CPUPressure, h.PressureOpen(), tc.box, open)
		}
	}
}

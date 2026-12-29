package load

import (
	"strings"
	"testing"
)

// box is an 8-vCPU, 31 GiB host with n active devices, each with an app prediction of perDevice cores asked.
func box(n int, perDevice float64) Sample {
	s := Sample{Host: Host{VCPUs: 8, MemTotal: 31 * gib, MemAvailable: 24 * gib, CPUSome: 40, Busy: 0.6}}
	for i := 0; i < n; i++ {
		s.Units = append(s.Units, UnitSample{
			Unit:      Unit{Device: "d", Name: "u", Role: RoleDevice},
			Minute:    &Minute{Active: true},
			Predicted: &Prediction{Source: FromApp, DemandCores: perDevice},
		})
	}
	return s
}

// want is one more device of cores asked and 1 GiB of anon.
func want(cores float64) *Want {
	return &Want{Predicted: Prediction{DemandCores: cores, AnonBytes: gib}}
}

func TestAdmitStartsUnderTheKnee(t *testing.T) {
	s := box(4, 0.8)
	d := Admit(&s, want(0.8))
	if !d.Admit || d.Reason != "" {
		t.Fatalf("4 devices of 0.8 on 8 vCPUs: want admit, got %+v", d)
	}
	if d.Readout.ReadoutOnly {
		t.Fatal("an admission readout is not readout-only")
	}
}

func TestAdmitWaitsForCPUPastTheKnee(t *testing.T) {
	knee := KneeDemandPerVCPU * 8
	n := int(knee / 0.8) // devices of 0.8 that fit under the knee
	s := box(n, 0.8)
	d := Admit(&s, want(0.8))
	if d.Admit || d.Reason != ReasonCPU {
		t.Fatalf("%d devices of 0.8 + one more over %.2f: want cpu, got %+v", n, knee, d)
	}
	if !strings.Contains(d.Why, "over the knee") {
		t.Fatalf("why names the knee: %q", d.Why)
	}
}

// The box's pressure over its knee while the account's own demand is under it is pressure, never cpu: any process on the
// box raises it, so it may only delay a start. Own demand over the knee stays cpu whatever the pressure.
func TestBoxPressureAloneIsPressureNotCPU(t *testing.T) {
	s := box(1, 0.8)
	s.Host.CPUSome, s.Host.WindowS, s.Host.Busy = KneePSISome, 1, 0.97
	d := Admit(&s, want(0.8))
	if d.Admit || d.Reason != ReasonPressure || !strings.Contains(d.Why, "psi cpu some avg10 83.00 (knee 83.00)") || !strings.Contains(d.Why, "97% of it in use") {
		t.Fatalf("PSI at the knee, own demand low: want pressure naming psi and the busy share, got %+v", d)
	}
	s.Host.Busy, s.Host.DevicesCPUSome = 0.4, 1.5 // a CPU limit on something else: the CPUs are there
	if d := Admit(&s, want(0.8)); !d.Admit {
		t.Fatalf("PSI at the knee beside idle CPUs: want admit, got %+v", d)
	}
	s.Host.CPUSome, s.Host.DevicesCPUSome = 95, 91 // a CPU limit on the devices: one more waits like the others
	if d := Admit(&s, want(0.8)); d.Reason != ReasonPressure || !strings.Contains(d.Why, "your devices wait for CPU, though only 40% of the box's is in use") ||
		!strings.Contains(d.Why, "91.00") {
		t.Fatalf("the devices' own PSI over the knee: want pressure that says so, got %+v", d)
	}
	s = box(13, 0.8) // 13 x 0.8 + 0.8 asked = 11.2 cores, over the knee of 10.96
	s.Host.CPUSome = KneePSISome
	if d := Admit(&s, want(0.8)); d.Reason != ReasonCPU {
		t.Fatalf("own demand over the knee under pressure: want cpu, got %+v", d)
	}
}

func TestAdmitMemoryFloorComesFirst(t *testing.T) {
	s := box(1, 0.8)
	s.Host.CPUSome = 99 // CPU is over too: memory is the reason, since no CPU wait frees memory
	s.Host.MemAvailable = MemReserve(s.Host.MemTotal) + gib/2
	d := Admit(&s, want(0.8))
	if d.Admit || d.Reason != ReasonMemory {
		t.Fatalf("half a GiB over the reserve for a 1 GiB device: want memory, got %+v", d)
	}
}

func TestAdmitCountsMemoryStillComing(t *testing.T) {
	s := box(1, 0.8)
	s.Host.MemAvailable = MemReserve(s.Host.MemTotal) + 3*gib
	w := want(0.8)
	if d := Admit(&s, w); !d.Admit {
		t.Fatalf("3 GiB over the reserve for 1 GiB: want admit, got %+v", d)
	}
	w.Coming = 5 * gib / 2 // a starting device will still take 2.5 GiB
	if d := Admit(&s, w); d.Admit || d.Reason != ReasonMemory {
		t.Fatalf("with 2.5 GiB still coming: want memory, got %+v", d)
	}
}

// A live build's reserve is kept free for it; a device that fits only inside that reserve starts and pauses the build (root
// 12-16), and one that does not fit even then waits for memory.
func TestAdmitReservesALiveBuildUnlessTheDevicePausesIt(t *testing.T) {
	s := box(1, 0.8)
	s.Host.MemAvailable = MemReserve(s.Host.MemTotal) + 4*gib
	s.Units = append(s.Units, UnitSample{Unit: Unit{Device: BackgroundDevice, Name: "b", Role: RoleBuild}, AnonBytes: gib})
	d := Admit(&s, want(0.8))
	if !d.Admit || d.Preempt != PreemptPause {
		t.Fatalf("a build holding 1 of its %d GiB reserve leaves 0 GiB: want admit that pauses it, got %+v", BuildReserve/gib, d)
	}
	s.Host.MemAvailable = MemReserve(s.Host.MemTotal) + gib/2
	if d = Admit(&s, want(0.8)); d.Admit || d.Preempt != "" || d.Reason != ReasonMemory {
		t.Fatalf("0.5 GiB over the reserve, the build paused or not: want memory, got %+v", d)
	}
}

func TestAdmitPacesStarts(t *testing.T) {
	s := box(0, 0.8)
	w := want(0.8)
	w.Starting = StartPace(8)
	if d := Admit(&s, w); d.Admit || d.Reason != ReasonStarting {
		t.Fatalf("%d starting on 8 vCPUs: want starting, got %+v", w.Starting, d)
	}
	w.Starting--
	if d := Admit(&s, w); !d.Admit {
		t.Fatalf("%d starting: want admit, got %+v", w.Starting, d)
	}
}

func TestStartPace(t *testing.T) {
	for cpus, want := range map[float64]int{0.5: 2, 1: 2, 1.5: 2, 4: 2, 7.9: 2, 8: 4, 12: 4, 16: 4, 19: 4, 20: 5, 64: 16} {
		if got := StartPace(cpus); got != want {
			t.Errorf("StartPace(%v) = %d, want %d", cpus, got, want)
		}
	}
}

// A box of 8 CPUs whose devices may use fewer: the knee and the pace follow the fewer, the refusal says why, and a limit below what
// one device asks still lets the first one start.
func TestAdmitCountsTheCPUsTheDevicesMayUse(t *testing.T) {
	const why = "a CPU limit: this container may use 2 of 8 CPUs"
	limited := func(n int, cpus float64) Sample {
		s := box(n, 0.8)
		s.Host.CPUs, s.Host.CPUsWhy = cpus, why
		return s
	}
	s := limited(2, 2) // the knee is 2.74 cores: two devices of 0.8 fit, three do not (2.4 fits, 3.2 does not)
	if r := Assess(&s); r.KneeCores != 2.74 {
		t.Fatalf("knee of 2 CPUs: %v", r.KneeCores)
	}
	if d := Admit(&s, want(0.8)); !d.Admit {
		t.Fatalf("a third device of 0.8 on 2 CPUs: want admit, got %+v", d)
	}
	s = limited(3, 2)
	if d := Admit(&s, want(0.8)); d.Admit || d.Reason != ReasonCPU || !strings.Contains(d.Why, why) {
		t.Fatalf("a fourth device of 0.8 on 2 CPUs: want cpu with the limit named, got %+v", d)
	}
	s = box(3, 0.8)
	if d := Admit(&s, want(0.8)); !d.Admit {
		t.Fatalf("the same on all 8 CPUs: want admit, got %+v", d)
	}
	s = limited(0, 1.5)
	w := want(0.8)
	w.Starting = 2
	if d := Admit(&s, w); d.Admit || d.Reason != ReasonStarting || !strings.Contains(d.Why, "2 at once on 1.5 CPUs; "+why+")") {
		t.Fatalf("a third start on 1.5 CPUs: want starting with the limit named, got %+v", d)
	}
	s = limited(1, 2)
	s.Host.CPUSome, s.Host.DevicesCPUSome, s.Host.WindowS, s.Host.Busy = 95, 95, 1, 1
	if d := Admit(&s, want(0.1)); d.Admit || d.Reason != ReasonPressure || !strings.Contains(d.Why, why+": ") {
		t.Fatalf("under pressure on 2 CPUs: want pressure with the limit named, got %+v", d)
	}
	s = limited(0, 0.5)
	if d := Admit(&s, want(0.8)); !d.Admit {
		t.Fatalf("the first device on half a CPU: want admit, got %+v", d)
	}
	s = limited(1, 0.5)
	if d := Admit(&s, want(0.8)); d.Admit || d.Reason != ReasonCPU {
		t.Fatalf("a second device on half a CPU: want cpu, got %+v", d)
	}
}

func TestAdmitOperatorCount(t *testing.T) {
	s := box(2, 0.1)
	w := want(0.1)
	w.Devices, w.Cap = 2, 2
	if d := Admit(&s, w); d.Admit || d.Reason != ReasonCount || !strings.Contains(d.Why, "FROSTLINE_MAX_DEVICES=2") {
		t.Fatalf("2 of a cap of 2 up: want devices, got %+v", d)
	}
	w.Cap = 0
	if d := Admit(&s, w); !d.Admit {
		t.Fatalf("no cap: want admit, got %+v", d)
	}
}

// Idle devices ask almost nothing: many more of them fit than active ones, up to the memory floor.
func TestAdmitIdleDevicesFitPastTheActiveKnee(t *testing.T) {
	s := box(0, 0)
	for i := 0; i < 30; i++ {
		s.Units = append(s.Units, UnitSample{Unit: Unit{Device: "i", Name: "u", Role: RoleDevice}, Minute: &Minute{}})
	}
	if d := Admit(&s, want(0.8)); !d.Admit {
		t.Fatalf("30 idle devices: want admit, got %+v", d)
	}
}

func TestMemReserveScalesWithRAM(t *testing.T) {
	if got := MemReserve(31 * gib); got < 8*gib || got > 9*gib/1 {
		t.Errorf("31 GiB box: reserve %.2f GiB, want 2 + 0.2 x 31 = 8.2", gibs(got))
	}
	if got := MemReserve(16 * gib); got < 5*gib || got > 11*gib/2 {
		t.Errorf("16 GiB box: reserve %.2f GiB, want 2 + 0.2 x 16 = 5.2", gibs(got))
	}
}

// Devices admitted but not written yet (Pending) count as starting, against the count, the memory and the knee.
func TestPendingDevicesCountAsStarting(t *testing.T) {
	s := box(0, 0)
	if w := want(0.8); func() bool { w.Pending = StartPace(8); return Admit(&s, w).Reason != ReasonStarting }() {
		t.Fatal("as many pending as the pace on 8 vCPUs: want the start pace")
	}
	if w := want(0.8); func() bool { w.Pending, w.Cap = 1, 1; return Admit(&s, w).Reason != ReasonCount }() {
		t.Fatal("1 pending under FROSTLINE_MAX_DEVICES=1: want the count")
	}
	free := Assess(&s).MemHeadroom
	if w := want(0.8); func() bool { w.Pending, w.PendingAnon = 1, free; return Admit(&s, w).Reason != ReasonMemory }() {
		t.Fatal("pending memory filling the headroom: want memory")
	}
	if w := want(0.8); func() bool { w.Pending, w.PendingCores = 1, 10.5; return Admit(&s, w).Reason != ReasonCPU }() {
		t.Fatal("pending demand 10.5 + 0.8 over the knee 10.96: want cpu")
	}
}

// smallBox is onboarding-2's 2-vCPU / 7.7 GiB runner with the shared-cache build running (anon 0.1 GiB of its 5 GiB reserve).
func smallBox(avail int64) Sample {
	return Sample{Host: Host{VCPUs: 2, MemTotal: 77 * gib / 10, MemAvailable: avail, CPUSome: 10, Busy: 0.5},
		Units: []UnitSample{{Unit: Unit{Device: "bgcache", Name: "b", Role: RoleBuild}, AnonBytes: gib / 10}}}
}

// root 12-16: no box refuses a first up because of our own background build. MEASURED onboarding-2: "the box is full: 0.0 GiB
// free over the reserve of 8.4 GiB" on every first up while the build ran.
func TestAFirstUpOnASmallBoxPausesTheBuildInsteadOfBeingRefused(t *testing.T) {
	s := smallBox(65 * gib / 10)
	w := &Want{Predicted: Prediction{DemandCores: 0.8, AnonBytes: 25 * gib / 10}}
	d := Admit(&s, w)
	if !d.Admit || d.Preempt != PreemptPause || d.Reason != "" || !strings.Contains(d.Why, "pauses while this device runs") {
		t.Fatalf("a device that fits once the build stops growing: want admit with preempt, got %+v", d)
	}
	// it fits beside the build's reserve: no pause
	s = Sample{Host: Host{VCPUs: 8, MemTotal: 31 * gib, MemAvailable: 24 * gib, CPUSome: 10}, Units: s.Units}
	if d = Admit(&s, w); !d.Admit || d.Preempt != "" {
		t.Fatalf("a big box: want admit without preempt, got %+v", d)
	}
	// it does not fit even with the build stopped: memory, as before
	s = smallBox(4 * gib)
	if d = Admit(&s, w); d.Admit || d.Preempt != "" || d.Reason != ReasonMemory || strings.Contains(d.Why, "take down the ones") ||
		!strings.HasSuffix(d.Why, "; the shared-cache build holds part of it: wait for it (frostline wait --for cache-ready)") {
		t.Fatalf("no room even stopped: want memory naming the wait for the build, not the stop-your-devices fix, got %+v", d)
	}
	// MEASURED onboarding-3 fl-onb3-s2 (.43, 2 vCPU): 5.47 GiB available, the build's anon 1.49 GiB; a named device was refused
	// "0.0 GiB is free over the reserve of 6.7 GiB and a device of this app takes about 2.6 GiB". Paused, the build's pages
	// would stay: a first device stops it; beside a device already up it still waits.
	s = Sample{Host: Host{VCPUs: 2, MemTotal: 8290013184, MemAvailable: 5870809088},
		Units: []UnitSample{{Unit: Unit{Device: "bgcache", Name: "b", Role: RoleBuild}, AnonBytes: 1603792896}}}
	w = &Want{Predicted: Prediction{DemandCores: 0.8, AnonBytes: 26 * gib / 10}}
	if d = Admit(&s, w); !d.Admit || d.Preempt != PreemptStop || !strings.Contains(d.Why, "stops and starts again") {
		t.Fatalf("the measured first up: want admit that stops the build, got %+v", d)
	}
	w.Devices = 1
	if d = Admit(&s, w); d.Admit || d.Reason != ReasonMemory || !strings.Contains(d.Why, "cache-ready), or take down the ones you no longer need") {
		t.Fatalf("a second device on that box: want memory naming the fix, got %+v", d)
	}
	// no background work: nothing to pause
	s = Sample{Host: Host{VCPUs: 2, MemTotal: 77 * gib / 10, MemAvailable: 5 * gib}}
	if d = Admit(&s, w); d.Admit || d.Preempt != "" || strings.Contains(d.Why, "shared-cache build") {
		t.Fatalf("no background work: want memory naming no build, got %+v", d)
	}
}

// A device that sleeps between its calls is charged what it used in its last minute and its waiting at that use, asleep or awake, and
// never more than one that never sleeps. One that did not sleep though it was asked to, and one without a measured minute, are charged as
// any other.
func TestASleeperIsChargedItsLastMinute(t *testing.T) {
	app := &Prediction{Source: FromApp, UnitCores: 0.6, DemandCores: 0.9}
	const never, asked, slept = 0, 1, 2
	for name, tc := range map[string]struct {
		minute    *Minute
		predicted *Prediction
		sleeps    int
		paused    bool
		cores     float64
		want      float64
	}{
		"never sleeps":                             {minute: &Minute{Asked: 0.3, Used: 0.2, Active: true}, predicted: app, want: 0.9},
		"asked to, and stayed awake":               {minute: &Minute{Asked: 0.3, Used: 0.2, Active: true}, predicted: app, sleeps: asked, want: 0.9},
		"sleeps, waits for nothing":                {minute: &Minute{Asked: 0.2, Used: 0.2, Active: true}, predicted: app, sleeps: slept, want: 0.3},
		"sleeps, waits half of the time":           {minute: &Minute{Asked: 0.7, Used: 0.2, Active: true}, predicted: app, sleeps: slept, want: 0.45},
		"sleeps, waits all the time":               {minute: &Minute{Asked: 1.2, Used: 0.2, Active: true}, predicted: app, sleeps: slept, want: 0.6},
		"sleeps, uses more than its app does":      {minute: &Minute{Asked: 2, Used: 1, Active: true}, predicted: app, sleeps: slept, want: 0.9},
		"sleeps, nobody called for a minute":       {minute: &Minute{}, predicted: app, sleeps: slept},
		"sleeps, an app nobody knows":              {minute: &Minute{Asked: 0.29, Used: 0.29, Active: true}, sleeps: slept, want: 0.4},
		"sleeps, just up and awake":                {predicted: app, sleeps: slept, cores: 0.5, want: 0.9},
		"sleeps, just up and asleep":               {predicted: app, sleeps: slept},
		"sleeps between calls, paused by a person": {minute: &Minute{Asked: 0.3, Used: 0.2, Active: true}, predicted: app, sleeps: slept, paused: true},
	} {
		s := box(0, 0)
		s.Units = []UnitSample{{Unit: Unit{Device: "d", Name: "u", Role: RoleDevice, Sleeps: tc.sleeps >= asked, Slept: tc.sleeps == slept, Paused: tc.paused},
			Minute: tc.minute, Predicted: tc.predicted, Cores: tc.cores}}
		if r := Assess(&s); r.DemandCores != tc.want {
			t.Errorf("%s: %v cores, want %v", name, r.DemandCores, tc.want)
		}
	}
}

// The aim: 8 CPUs, 64 GB, 40 devices that sleep between their calls, 20 of them with an agent. The minutes are made up: each of the 20
// uses a quarter of a CPU, and every wait is tried. The fortieth is let in by the CPU up to a wait of 0.49 of the minute, and held back
// above. The app has no figures of its own, as on a box where every device sleeps between its calls.
func TestFortySleepersWithTwentyAgents(t *testing.T) {
	const used, letsIn = 0.25, 49
	forty := func(asked, slept bool, worked, rest Minute) Sample {
		s := Sample{Host: Host{VCPUs: 8, MemTotal: 64 << 30, MemAvailable: MemReserve(64<<30) + 2*gib, CPUSome: 50, Busy: 0.8, WindowS: 1}}
		for i := range 39 {
			m := rest
			if i < 20 {
				m = worked
			}
			s.Units = append(s.Units, UnitSample{Unit: Unit{Device: "d", Name: "u", Role: RoleDevice, Sleeps: asked, Slept: slept}, Minute: &m})
		}
		return s
	}
	waits := func(percent int) Minute {
		return Minute{Asked: used + float64(percent)/100, Used: used, Active: true}
	}
	one := &Want{Predicted: Prediction{DemandCores: ActivePrior, AnonBytes: gib}}
	for percent := range 101 {
		s := forty(true, true, waits(percent), Minute{})
		d := Admit(&s, one)
		if d.Admit != (percent <= letsIn) || !d.Admit && d.Reason != ReasonCPU || d.Readout.ActiveN != 20 || d.Readout.IdleN != 19 {
			t.Errorf("each of the 20 waited %d %% of the minute: let in %v, %s %s, %.2f cores", percent, d.Admit, d.Reason, d.Why, d.Readout.DemandCores)
		}
		for name, asked := range map[string]bool{"never sleep": false, "were asked to and stayed awake": true} {
			s := forty(asked, false, waits(percent), Minute{Asked: 0.2, Used: 0.19, Active: true})
			if d := Admit(&s, one); d.Reason != ReasonCPU {
				t.Errorf("40 that %s, waiting %d %%: %+v", name, percent, d)
			}
		}
	}
	calm := forty(true, true, Minute{Asked: 0.3, Used: 0.3, Active: true}, Minute{})
	if d := Admit(&calm, one); !d.Admit {
		t.Errorf("20 agents that lose nothing to each other: %s %s", d.Reason, d.Why)
	}
	busy := forty(true, true, Minute{Asked: 0.6, Used: 0.5, Active: true}, Minute{Asked: 0.12, Used: 0.11, Active: true})
	if d := Admit(&busy, one); d.Reason != ReasonCPU {
		t.Errorf("40 whose agents hardly let them sleep: %s, %.2f cores", d.Reason, d.Readout.DemandCores)
	}
	pressed := forty(true, true, waits(40), Minute{})
	pressed.Host.CPUSome, pressed.Host.DevicesCPUSome, pressed.Host.Busy = KneePSISome+1, KneePSISome+1, 0.9
	if d := Admit(&pressed, one); d.Reason != ReasonPressure {
		t.Errorf("the box's CPU pressure is over its knee: %s, %.2f cores", d.Reason, d.Readout.DemandCores)
	}
	full := forty(true, true, waits(0), Minute{}) // memory is counted for a sleeping device as for any
	full.Host.MemAvailable = MemReserve(64<<30) + gib/2
	if d := Admit(&full, one); d.Reason != ReasonMemory {
		t.Errorf("no memory left for one more: %+v", d)
	}
}

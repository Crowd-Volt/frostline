package suite

import (
	"cmp"
	"context"
	"encoding/json"
	"fmt"
	"sync"
	"time"

	"frostline/internal/sampler"
)

// The suite starts its devices by the box's own measure of CPU room, not by a count (the founder's ruling 12-14: no fixed or derived
// device cap; the box measures its load, physical memory is the only hard floor, and a full box queues with a reason and an ETA).
// The devices take turns in device order. The first starts at once. Each later one gets its turn when the up before it was let in
// (it is still going roomAdmitted after it was asked) or has ended (joined, failed, or was not started), so a device the box refuses
// holds the ones after it too. Then it starts once the box's CPU pressure (PSI cpu some avg10: the share of the last 10 s in which
// some task waited for a CPU, from doctor's load readout) is under roomPSI on roomReads reads in a row, roomPoll apart, or under
// half of it once (room to spare: in the runs below, past the flows' first and last minute, no read was under half the line). While
// it is not, the device waits, and says the pressure and when the flows left should be done at their pace. Once no flow waits for a device
// it is not started at all. Its up asks the box with --queue roomQueue: the box's own CPU, start pace and memory checks still hold,
// and its line still paces starts (four at once on 8 vCPUs, each a few seconds), but an up it holds for CPU is answered within
// roomQueue instead of up to 600 s later, without a word (12-17, 4 vCPU: one such up answered 450 s later, when no flow was left);
// an up refused as full waits for room as before, in roomWait, saying why. With --queue 1 every start-pace refusal came back to
// the suite and waited its 15 s retry pause: the seventh device of 8 vCPU joined after 213 s (12-17, lab 8).
// A box whose doctor has no load readout (a core without a load reader) starts every device at once, as before: the suite asks once,
// beside the first up.
//
// roomPSI, MEASURED 12-17: DemoApp's 40-flow suite on 4.38.46, N devices up first and then the flows, PSI cpu some avg10 read
// every 5 s while they ran (p10/p50/p90), and the flows' seconds:
//
//	4 vCPU / 16 GiB: 3 devices 53/68/76, 610 s; 4: 71/80/85, 554 s; 5: 81/88/90, 549 s; 6 (12-17 earlier): 672 s, 4 of 120 failed
//	8 vCPU / 16 GiB: 5 devices 41/53/61, 313 s; 6: 50/61/72, 286 s; 7: 62/70/78, 282 s; 8 (another lab, earlier 12-17): 300-307 s
//
// Two reads in a row under 70% came on 54% of the reads with 3 devices on 4 vCPUs, 2% with 4 and none with 5; on 8 vCPUs on all
// of them with 5, 81% with 6 and 31% with 7. So a 4 vCPU box stops at about 4 devices and an 8 vCPU one at about 7, each past the
// count where more devices stop paying, and short of the one where flows start failing.
const (
	roomPSI      = 70.0
	roomPoll     = 5 * time.Second
	roomPollMax  = 6 // see below
	roomReads    = 2 // reads in a row under the line: one read under it is often a lull between flows
	roomAdmitted = 2 * time.Second
	roomQueue    = "30"        // seconds an up waits in the box's line
	roomTell     = time.Minute // a waiting device says so again after this long
)

// A device the box keeps busy reads again after twice as long each time, up to roomPollMax roomPolls (30 s): each read is a doctor,
// which took 0.9-1.5 s of the core's CPU on a busy box (12-17, lab 8, 8 vCPU: 4.3 and 7.3 s for 5 calls), so a held device that read
// every 5 s through a whole suite took about 0.2 cores from the flows (the suite ran 5-9% slower than all at once, INFERRED cause).

// gate hands the suite's ups their turns.
type gate struct {
	known    chan struct{}   // closed when blind is known
	turns    []chan struct{} // turns[i] is closed when device i may ask for room
	handOn   []func()        // closes turns[i+1], once
	psi      float64
	poll     time.Duration
	admitted time.Duration
	blind    bool // the box gave no load readout: every device starts at once
}

func newGate(n int, env Env) *gate {
	g := &gate{turns: make([]chan struct{}, n+1), handOn: make([]func(), n), known: make(chan struct{}), psi: roomPSI,
		poll: cmp.Or(env.RoomPoll, roomPoll), admitted: cmp.Or(env.RoomAdmitted, roomAdmitted)}
	for i := range g.turns {
		g.turns[i] = make(chan struct{})
	}
	for i := range g.handOn {
		next := g.turns[i+1]
		g.handOn[i] = sync.OnceFunc(func() { close(next) })
	}
	close(g.turns[0])
	return g
}

// learn asks the box once whether it has a load readout.
func (g *gate) learn(ctx context.Context, env Env) {
	_, ok := readLoad(ctx, env)
	g.blind = !ok
	close(g.known)
}

// done hands the turn on: device i's up was let in, or has ended, however it ended.
func (g *gate) done(i int) { g.handOn[i]() }

// boxLoad is what the gate reads of doctor's answer: the box's load readout (DESIGN-density-6-admission PR 1).
type boxLoad struct {
	Load *struct {
		Pressure *float64 `json:"cpu_pressure"` // the one that counts (load.Host.Pressure); nil: a core from before it
		Host     struct {
			CPUSome      float64 `json:"psi_cpu_some_avg10"` // the box's, as the kernel gives it
			MemAvailable float64 `json:"mem_available_bytes"`
		} `json:"host"`
		Headroom float64 `json:"mem_headroom_bytes"`
	} `json:"load"`
}

// pressure is the CPU pressure the devices wait by: what a CPU limit of its own holds back beside idle CPUs is left out by the core.
func (l boxLoad) pressure() float64 {
	if l.Load.Pressure != nil {
		return *l.Load.Pressure
	}
	return l.Load.Host.CPUSome
}

// wait is device i's turn and its room: nil when it may start now, else why it was not started (no flow was left waiting for a
// device, or the call ended). How long it waited is added to up.Waited. answered says the device is not about to come up: one that
// waits for its turn waits for the devices before it, so it is no peer for them to wait for (pool.somePeer).
func (g *gate) wait(ctx context.Context, env Env, p *pool, i int, up *Up, answered func()) error {
	if i == 0 {
		return nil
	}
	t0 := env.Now()
	defer func() { up.Waited += seconds(env.Now().Sub(t0)) }()
	wanted, stop := p.whileFlowsWait(ctx)
	defer stop()
	select { // not wanted: on a box with no load readout every device starts at once, as before the gate, even when the flows are taken
	case <-g.known:
	case <-ctx.Done():
		return g.gone(ctx, "")
	}
	if g.blind {
		return nil
	}
	answered()
	select {
	case <-g.turns[i]:
	case <-wanted.Done():
		return g.gone(ctx, "")
	}
	var why string
	var told time.Time
	under := 0 // reads in a row under the line
	busy, again := sampler.Doubling(sampler.CPURate, 2*g.poll, roomPollMax*g.poll), sampler.Steps(sampler.CPURate, g.poll)
	for {
		l, ok := readLoad(wanted, env)
		if wanted.Err() != nil {
			return g.gone(ctx, why)
		}
		if !ok { // doctor did not answer this time: the core's own admission still holds
			return nil
		}
		if l.pressure() >= g.psi {
			under = 0
			why = fmt.Sprintf("the box's CPU is busy: psi cpu some %.0f%% over the last 10 s, and a device starts under %.0f%% read %d times in a row%s",
				l.pressure(), g.psi, roomReads, memory(l))
			if told.IsZero() || env.Now().Sub(told) >= roomTell {
				told = env.Now()
				env.Say(fmt.Sprintf("up %s: waits for room: %s; %s", up.Device, why, p.eta()))
			}
		} else {
			busy.Reset()
			if under++; under >= roomReads || l.pressure() < g.psi/2 {
				if why != "" {
					env.Say(fmt.Sprintf("up %s: the box has CPU room now (psi cpu some %.0f%%); it starts", up.Device, l.pressure()))
				}
				return nil
			}
		}
		next := busy // over the line: twice as long each time, up to roomPollMax polls
		if under > 0 {
			next = again // under it once: read again after one poll
		}
		if next.Wait(wanted) != nil {
			return g.gone(ctx, why)
		}
	}
}

// gone is why a device that waited was not started.
func (g *gate) gone(ctx context.Context, why string) error {
	if ctx.Err() != nil {
		return ctx.Err()
	}
	if why == "" {
		return fmt.Errorf("not started: no flow was left for it")
	}
	return fmt.Errorf("not started: %s, until no flow was left for it", why)
}

// readLoad asks the box for its load readout; false when it has none (or doctor did not answer).
func readLoad(ctx context.Context, env Env) (boxLoad, bool) {
	var l boxLoad
	_, last := env.Call(ctx, "", []string{"doctor"}, nil)
	if json.Unmarshal(last, &l) != nil || l.Load == nil {
		return boxLoad{}, false
	}
	return l, true
}

// memory is the box's memory beside the pressure, for the reader: the core holds the memory floor itself.
func memory(l boxLoad) string {
	if l.Load.Host.MemAvailable == 0 {
		return ""
	}
	return fmt.Sprintf(" (%.1f GiB of memory available, %.1f GiB over the reserve)", l.Load.Host.MemAvailable/(1<<30), l.Load.Headroom/(1<<30))
}

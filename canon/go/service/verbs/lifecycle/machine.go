package lifecycleverbs

import (
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"math"
	"slices"
	"strings"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/load"
	"frostline/domain/observe"
	"frostline/internal/events"
	"frostline/internal/sampler"
	"frostline/ports"
	"frostline/service"
)

// A phone started without a name holds the whole machine: nobody else's starts beside it, and it starts beside nobody's. This is who holds
// the machine now (the refusal of an `up` and `status` say it), and the line in which an `up --queue` waits until they have ended. The line
// ends nobody's phone and reserves nothing: it asks the runtime again when the phones it was refused for are gone.

// keepOut are the live phones that keep a new one called device ("" for one without a name) out of the machine.
func (r *Reads) keepOut(ctx context.Context, device string) ([]*stored, error) {
	all, err := r.load(ctx)
	if err != nil {
		return nil, err
	}
	var out []*stored
	yields := true // a phone without a name takes a free slot of its own beside tools and an add's first launch (up_effects.reserve_launch)
	for _, s := range all {
		if !s.alive || terminal(str(s.doc, "state")) || s.key == bgDevice || s.key == lsDevice {
			continue
		}
		if s.key != soloKey && (device != "" || unclaimedStandby(s.doc, s.alive)) {
			continue // phones with names share the machine, and a spare one yields
		}
		_, tool := s.doc["exec_host"].(map[string]any)
		yields = yields && s.key != soloKey && (tool || str(s.doc, "xct") != "" || strings.HasPrefix(str(s.doc, "id"), addWarmUp))
		out = append(out, s)
	}
	if yields {
		return nil, nil
	}
	return out, nil
}

// holder is one of them as an answer shows it. mine is there when the call is an agent session's: whether the phone is that session's. A
// phone of `up --private` says until when it runs and nothing else.
func (r *Reads) holder(c *service.Request, s *stored) map[string]any {
	device := s.device()
	row := map[string]any{"device": nilIfEmpty(device), "state": nilIfEmpty(str(s.doc, "state"))}
	if up := num(s.doc, "t_up"); up > 0 {
		began := time.Unix(int64(up), 0)
		row["started"], row["minutes_up"] = clockOf(began, r.now()), math.Round(r.now().Sub(began).Minutes())
	}
	if end := endOf(s.doc); end > 0 {
		row["ends_by"], row["until"] = clockOf(time.Unix(int64(end), 0), r.now()), math.Round(end)
	}
	if !openSession(c, device, s.doc) {
		row["device"], row["app"], row["private"] = nil, "an app", true
		return row
	}
	if appExited(s.doc) {
		row["state"] = "app-exited" // as the list of devices says it
	}
	app, _ := s.doc["app"].(map[string]any)
	row["app"] = cmp.Or(strings.TrimSuffix(str(app, "app_name"), ".app"), "an app")
	if strings.HasPrefix(str(s.doc, "id"), ownRun) {
		row["app"], row["own_work"] = "Frostline's own first start of a new kit", true
		return row
	}
	if by := startedBy(c, device, s.doc); by != nil {
		row["started_by"] = by
	}
	if own, known := c.Owns(device); known {
		row["mine"] = own
	}
	return row
}

// ownRun begins the name of a run that the kit makes for itself after an install or an update (frostline_core.OWN_FIRST_START): nobody
// started it, and it ends by itself within minutes.
const ownRun = "prewarm-"

// endOf is when a session ends by itself, 0 when nobody knows.
func endOf(doc map[string]any) float64 {
	if end := num(doc, "bound_end"); end > 0 {
		return end
	}
	if up, runs := num(doc, "t_up"), num(doc, "app_seconds"); up > 0 && runs > 0 {
		return up + runs
	}
	return 0
}

// clockOf is t as a person reads it: the time, with the day when it is another one.
func clockOf(t, now time.Time) string {
	if t, now = t.Local(), now.Local(); t.YearDay() != now.YearDay() || t.Year() != now.Year() {
		return t.Format("Mon 15:04")
	}
	return t.Format("15:04")
}

// ownOrigins are the calls of this account on this machine, by hand or by its agent.
var ownOrigins = []wire.Origin{"", wire.OriginCLI, wire.OriginExtension, wire.OriginMCP, wire.OriginCodeMode} //nolint:gochecknoglobals // a fixed list

// startedBy is who started the session: the agent whose session owns the device, else what the launch wrote (ports.Starter). nil: nobody
// knows, as for a phone that runs since before the core kept it.
func startedBy(c *service.Request, device string, doc map[string]any) map[string]any {
	if c.AgentClient != nil {
		if client := c.AgentClient(device); client != nil && client.Name != "" {
			by := map[string]any{"agent": client.Name}
			if client.Project != "" {
				by["project"] = client.Project
			}
			return by
		}
	}
	kept, _ := doc["started_by"].(map[string]any)
	if len(kept) == 0 {
		return nil
	}
	by := maps.Clone(kept)
	if !slices.Contains(ownOrigins, c.Origin) { // a caller on another machine, who may be a guest: the folders of this one are not its to read
		delete(by, "folder")
	}
	if str(by, "agent") == "" {
		by["shell"] = true
	}
	return by
}

// keepFolders takes the folders out of the holders that the runtime's own refusal names, for a call that startedBy tells none.
func keepFolders(c *service.Request, f *service.Failure) {
	var rows []map[string]any
	if slices.Contains(ownOrigins, c.Origin) || json.Unmarshal(f.Fields["holders"], &rows) != nil {
		return
	}
	for _, row := range rows {
		if by, ok := row["started_by"].(map[string]any); ok {
			delete(by, "folder")
		}
	}
	f.Set("holders", mustRaw(rows))
}

// starter is what the record of a launch says of who asked for it.
func starter(c *service.Request, device string) *ports.Starter {
	by := &ports.Starter{Folder: c.Cwd}
	if c.AgentClient != nil && c.Session != "" {
		if client := c.AgentClient(device); client != nil && client.Name != "" {
			by.Agent, by.Project = client.Name, client.Project
		}
	}
	if *by == (ports.Starter{}) {
		return nil
	}
	return by
}

// sayStarter says who started a phone, for the middle of a sentence: "from a shell in /home/me/shop", "by claude-code in fern".
func sayStarter(by map[string]any) string {
	at := func(key, before string) string {
		if where := observe.TerminalText(str(by, key)); where != "" {
			return before + where
		}
		return ""
	}
	switch {
	case by == nil:
		return ""
	case str(by, "agent") != "":
		return "by " + observe.TerminalText(str(by, "agent")) + cmp.Or(at("project", " in "), at("folder", " in "))
	}
	return "from a shell" + at("folder", " in ")
}

// sayHolder says who holds the machine: "Settings on d1 (started 19:21 from a shell in /home/me/shop, ends by 19:44)".
func sayHolder(row map[string]any) string {
	text := str(row, "app")
	if row["private"] == true {
		text += " on a private phone"
	}
	if device := str(row, "device"); device != "" {
		text += " on " + device
	}
	var bits []string
	if at := str(row, "started"); at != "" {
		by, _ := row["started_by"].(map[string]any)
		bits = append(bits, strings.TrimSpace("started "+at+" "+sayStarter(by)))
	}
	if at := str(row, "ends_by"); at != "" {
		bits = append(bits, "ends by "+at)
	}
	if str(row, "state") == "app-exited" {
		bits = append(bits, "its app has exited")
	}
	if row["mine"] == true {
		bits = append(bits, "yours")
	}
	if len(bits) > 0 {
		text += " (" + strings.Join(bits, ", ") + ")"
	}
	return text
}

// sayHeld says why a phone cannot start: rows are the holders (never none), solo says that the first has the whole machine.
func sayHeld(rows []map[string]any, solo bool) string {
	if solo && rows[0]["own_work"] == true {
		return sayHolder(rows[0]) + " has the whole machine; it ends by itself within minutes, and others start then"
	}
	if solo {
		return sayHolder(rows[0]) + " runs without a device name, so it has the whole machine; others start when it ends"
	}
	said := make([]string, 0, len(rows))
	for _, row := range rows[:min(4, len(rows))] {
		said = append(said, sayHolder(row))
	}
	if more := len(rows) - len(said); more > 0 {
		said = append(said, fmt.Sprintf("and %d more", more))
	}
	return "a phone without a name needs the whole machine, and " + plural(len(rows), "phone runs", "phones run") + ": " + strings.Join(said, "; ")
}

// machineWait is the refusal's field that says what an `up` was refused for, and what a line waits for: the machine itself
// (frostline_core._machine_busy).
const machineWait = "waits_for"

// refusedForMachine is the runtime's refusal of a launch that phones keep out of the machine, nil for any other end.
func refusedForMachine(err error) *ports.StopFailure {
	var step *ports.StopFailure
	if errors.As(err, &step) && step != nil && rawText(step.Fields, machineWait) == "machine" {
		return step
	}
	return nil
}

// sayMachineBusy puts what this core knows into the refusal of an `up` of device that phones keep out: who they are and who started them.
// The next step stays the runtime's: this same `up`, waiting in line or beside them.
func (h *Up) sayMachineBusy(ctx context.Context, c *service.Request, f *service.Failure, device string, waited time.Duration) {
	keepFolders(c, f)
	if f.Text(machineWait) == "" {
		return
	}
	held, err := h.keepOut(ctx, device)
	if err != nil || len(held) == 0 {
		return
	}
	rows := make([]map[string]any, len(held))
	own := true
	for i, s := range held {
		rows[i] = h.holder(c, s)
		own = own && rows[i]["mine"] == true
	}
	f.Set("holders", mustRaw(rows))
	f.Message = sayHeld(rows, held[0].key == soloKey)
	step := f.Said().Step()
	first := step.Said("").Next
	hint := "this starts on a phone with a name, beside them"
	if held[0].key == soloKey {
		hint = "it waits in line and starts by itself"
	}
	if waited > 0 {
		f.Message += fmt.Sprintf(". It waited %d s in line", int(waited.Round(time.Second)/time.Second))
	}
	if first == "" { // words alone: the call gave the app arguments, which no answer repeats
		return
	}
	if strings.Contains(first, " --queue ") {
		hint += "; give the command that long, or run it in the background"
		if own { // the calling agent's own work is its own to end
			hint += ". That phone is yours: end it when you need it no more, and this one starts sooner"
		}
	}
	f.Step = step.Hint(hint)
}

// machineLine is the ups of this core that wait for the machine, the first come first. A phone without a name and any other one keep each
// other out, so the later of two such waits for the earlier one, and phones with names go together.
type machineLine struct {
	changed chan struct{} // closed, and replaced, when one leaves
	places  []*linePlace
	mu      sync.Mutex
}

// linePlace is one up's place: it goes with its call.
type linePlace struct{ device string }

func (l *machineLine) join(device string) *linePlace {
	p := &linePlace{device: device}
	l.mu.Lock()
	defer l.mu.Unlock()
	l.places = append(l.places, p)
	return p
}

func (l *machineLine) leave(p *linePlace) {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.places = slices.DeleteFunc(l.places, func(o *linePlace) bool { return o == p })
	if l.changed != nil {
		close(l.changed)
		l.changed = nil
	}
}

// before is the place that p waits for, nil when it is p's turn, and the channel that ends when somebody leaves.
func (l *machineLine) before(p *linePlace) (*linePlace, <-chan struct{}) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.changed == nil {
		l.changed = make(chan struct{})
	}
	for _, o := range l.places {
		if o == p {
			break
		}
		if o.device == "" || p.device == "" {
			return o, l.changed
		}
	}
	return nil, l.changed
}

// inLineLook is the longest a wait in line goes without looking: a record's change, a supervisor's end and a place that comes free wake it
// sooner. A variable so a test can lower it.
var inLineLook = 2 * time.Second //nolint:gochecknoglobals // see above

// awaitMachine waits until no phone keeps p out and it is p's turn, at most until end, and says so once for each phone it waits for. It
// reports false when the time was up, the call ended or a down called the launch off.
func (h *Up) awaitMachine(ctx context.Context, c *service.Request, p *linePlace, off <-chan struct{}, end time.Time, prog *launchProgress) bool {
	said := ""
	defer h.Line.leave(p.device)
	// The phone it waits for may be the one its own words mean: a look or a tap there is not kept waiting until that phone has ended.
	var back func() <-chan struct{}
	if c.StandAside != nil {
		back = c.StandAside()
	}
	for {
		first, left := h.room.before(p)
		held, err := h.keepOut(ctx, p.device)
		if err == nil && len(held) == 0 && first == nil {
			return back == nil || h.turnAgain(ctx, back(), off, end)
		}
		if remaining := end.Sub(h.now()); remaining <= 0 {
			return false
		}
		says := func(c *service.Request) string { return h.sayAhead(c, held) }
		why := says(c)
		if why != said && prog != nil {
			prog.waits(h.now(), fmt.Sprintf("frostline up: waits in line for the machine, at most until %s: %s", clockOf(end, h.now()), why))
		}
		said = why
		row := inLine{asked: h.now(), reason: load.ReasonMachine, says: says} // whoever lists the phones may read less of them than this call
		h.Line.wait(p.device, &row)
		if !h.awaitLeft(ctx, held, min(inLineLook, max(end.Sub(h.now()), time.Millisecond)), left, off) {
			return false
		}
		select {
		case <-off:
			return false
		default:
		}
	}
}

// turnAgain waits, at most until end, until the launch has its device's turn again. A relaunch ends the phone that has the machine and starts
// it anew: in between nothing keeps the line, and a launch let in there would run beside it. false: the time was up, the call ended or a down
// called the launch off (that down may itself be what has the turn, so it is never waited for then).
func (h *Up) turnAgain(ctx context.Context, resumed, off <-chan struct{}, end time.Time) bool {
	limit := time.NewTimer(max(end.Sub(h.now()), 0))
	defer limit.Stop()
	select {
	case <-resumed:
		return true
	case <-off:
	case <-ctx.Done():
	case <-limit.C:
	}
	return false
}

// sayAhead says what an up in line waits for, as far as the call c may read of it.
func (h *Up) sayAhead(c *service.Request, held []*stored) string {
	if len(held) == 0 {
		return "an up that came before this one goes first"
	}
	why := sayHolder(h.holder(c, held[0]))
	if len(held) > 1 {
		why += fmt.Sprintf(" and %d more", len(held)-1)
	}
	return why
}

// awaitLeft waits for a change of one of the held sessions, the end of its supervisor, one of wakes, or d. false: ctx has ended.
func (h *Up) awaitLeft(ctx context.Context, held []*stored, d time.Duration, wakes ...<-chan struct{}) bool {
	stops := make([]func(), 0, len(held))
	defer func() {
		for _, stop := range stops {
			stop()
		}
	}()
	for _, s := range held {
		wakes = append(wakes, h.Sessions.Changed(s.key))
		exited, stop := events.ExitChan(s.rec.SupervisorPID)
		stops = append(stops, stop)
		select {
		case <-exited: // gone since the look, which the next one sees after d: a closed channel would end every wait at once
		default:
			wakes = append(wakes, exited)
		}
	}
	return sampler.PauseOrWake(ctx, d, wakes...) == nil
}

// inLineAgain is the pause before the runtime is asked again when it refused a launch whose holders this core sees no more: they are on
// their way out, or not in its records. A variable so a test can lower it.
var inLineAgain = time.Second //nolint:gochecknoglobals // see above

const inLineLast = 4 * time.Second // what that pause grows to

// anySolo is the device of a waiting launch without a name while another such phone runs: a `down` without a name means that phone, not this
// launch, and `down --all` means both.
const anySolo = "\x00in-line"

// tryInLine is `up --queue S`: TRY asks the runtime to start the launch, and while phones keep it out of the machine the launch waits for
// their end and asks again, S seconds in all. LET gives back what a try holds of the device. Pending is the launch a down calls off.
func (h *Up) tryInLine(ctx context.Context, c *service.Request, spec *ports.BootSpec, device string, prog *launchProgress, pending **launch,
	try func() (*service.Failure, error), let func(),
) (waited time.Duration, refused *service.Failure, err error) {
	place := h.room.join(device)
	defer h.room.leave(place)
	end := h.now().Add(queueTime(spec.Queue))
	began, again := h.now(), sampler.Doubling(sampler.Retry, inLineAgain, inLineLast)
	for {
		if first, _ := h.room.before(place); first == nil {
			if refused, err = try(); refused != nil || err == nil || refusedForMachine(err) == nil {
				return waited, refused, err
			}
			let()
		}
		held, _ := h.keepOut(ctx, device) //nolint:errcheck // records that cannot be read: the next try says so
		mark := device
		if len(held) > 0 && held[0].key == soloKey && device == "" {
			mark = anySolo
		}
		h.ups.finish(*pending, false)
		*pending = h.ups.begin(mark, began)
		ready := h.awaitMachine(ctx, c, place, (*pending).off, end, prog)
		waited = h.now().Sub(began)
		if h.ups.wasCancelled(*pending) {
			return waited, stoppedBeforeLaunch(), nil
		}
		if !ready {
			if err == nil { // it never was its turn
				err = &ports.StopFailure{Class: "busy", Message: "another up waits in line for the whole machine before this one", Fields: map[string]json.RawMessage{machineWait: mustRaw("machine")}}
			}
			return waited, nil, err
		}
		h.ups.finish(*pending, false)
		*pending = h.ups.begin(device, h.now()) // from here a down means this launch again
		if len(held) > 0 {
			again.Reset()
			if prog != nil {
				prog.turn(h.now(), waited)
			}
		} else if err != nil && again.Wait(ctx) != nil {
			return waited, nil, err
		}
		left := max(1, int64(end.Sub(h.now())/time.Second))
		spec.Queue = &left
	}
}

// queueTime is how long an up waits in line, 0 for one that does not.
func queueTime(seconds *int64) time.Duration {
	if seconds == nil || *seconds <= 0 {
		return 0
	}
	return time.Duration(min(*seconds, queueMaxS)) * time.Second
}

// queueMaxS is the longest `up --queue S` (service.upQueueMax, frostline_core.QUEUE_MAX_S).
const queueMaxS = 1800

// starterFields are what a live phone's `status` says of who started it.
func (r *Reads) starterFields(c *service.Request, device string, raw []byte) map[string]any {
	var doc map[string]any
	if json.Unmarshal(raw, &doc) != nil || !openSession(c, device, doc) {
		return nil
	}
	out := map[string]any{}
	if by := startedBy(c, device, doc); by != nil {
		out["started_by"] = by
	}
	if own, known := c.Owns(device); known {
		out["mine"] = own
	}
	return out
}

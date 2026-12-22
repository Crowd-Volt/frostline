package observeverbs

import (
	"context"
	"encoding/json"
	"errors"
	"math"
	"net/netip"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/domain/conditions"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device conditions [PRESET|off|list|status] [--delay MS ...]`: a slower or broken network, a slower CPU, or both, for one running
// device, by a preset's name or by numbers (canon/docs/CONDITIONS.md). They are held by a process of their own and end with the device.

const (
	conditionsHelp = "frostline device conditions list   (every preset and its numbers)"
	// outsideShown bounds the connections an answer names.
	outsideShown = 20
	defaultSeed  = 1
)

// ConditionNatives is `device conditions` (nil Conditions: this core cannot hold any, and says so).
func (v *Verbs) ConditionNatives() []service.Native {
	return []service.Native{{Name: "device conditions", Handle: v.conditions, Repeat: service.Converges}}
}

// conditionsChange is the numbers a call gives on top of a preset.
func conditionsChange(a *schema.DeviceConditionsArgs) (conditions.Change, error) {
	c := conditions.Change{DelayMS: whole(a.Delay), JitterMS: whole(a.Jitter), DownKbps: whole(a.Down), UpKbps: whole(a.Up), LossPct: a.Loss, Slower: a.Slower}
	if a.Offline != nil && *a.Offline {
		c.Offline = a.Offline
	}
	if a.Drops != nil {
		every, last, ok := strings.Cut(*a.Drops, ",")
		e, err := strconv.Atoi(strings.TrimSpace(every))
		f, ferr := strconv.Atoi(strings.TrimSpace(last))
		if !ok || err != nil || ferr != nil {
			return c, errors.New("--drops is EVERY,FOR in whole seconds: 30,5")
		}
		c.DropEveryS, c.DropForS = &e, &f
	}
	return c, nil
}

func whole(v *int64) *int {
	if v == nil {
		return nil
	}
	n := int(max(math.MinInt32, min(math.MaxInt32, *v)))
	return &n
}

// presetOf is a preset as an answer shows it.
func presetOf(p *conditions.Preset) *object {
	if p == nil {
		return nil
	}
	out := newObject().set("name", p.Name).set("line", p.Line())
	if p.What != "" {
		out.set("what", p.What)
	}
	if p.Own {
		out.set("own", true)
	}
	if p.Network != nil {
		out.set("network", p.Network)
	}
	if len(p.Ports) > 0 {
		out.set("ports", p.Ports)
	}
	if p.CPU() {
		out.set("slower", p.Slower)
	}
	return out
}

func (v *Verbs) conditions(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device conditions")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceConditionsArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device conditions arguments")), nil
	}
	if v.Conditions == nil {
		return r.failed(conditionsFailure(ports.ErrNoConditions)), nil
	}
	usage := func(message string) (service.Reply, error) {
		return r.failed(fail("usage", message).With("next", encode(conditionsHelp))), nil
	}
	word := ""
	if args.Preset != nil {
		word = strings.TrimSpace(*args.Preset)
	}
	change, err := conditionsChange(args)
	if err != nil {
		return usage(err.Error())
	}
	ports := make([]int, len(args.Port))
	for i := range args.Port {
		ports[i] = *whole(&args.Port[i])
	}
	known := conditions.BuiltIn()
	command := strings.ToLower(word)
	// only for these: a file a person broke by hand must not stand in the way of `off`
	if _, builtIn := conditions.Find(known, word); args.Save != nil || command == "list" || word != "" && !conditions.Reserved(word) && !builtIn {
		own, err := v.Conditions.Own(ctx)
		if err != nil {
			return r.failed(fail("internal", "Your own presets could not be read: "+err.Error())), nil //nolint:nilerr // the refusal is the answer
		}
		known = append(known, own...)
	}
	if args.Remove != nil {
		if word != "" || !change.Empty() || args.Save != nil || len(ports) > 0 {
			return usage("--remove takes a preset's name and nothing else")
		}
		return v.removePreset(ctx, r, *args.Remove)
	}
	set := !conditions.Reserved(word) && word != "" || !change.Empty() || len(ports) > 0
	switch {
	case !set && args.Save != nil:
		return usage("--save keeps conditions you name in the same call: a preset, numbers, or both")
	case !set && command == "list":
		return v.listPresets(r, known), nil
	case !set && command != "off" && command != "status" && command != "":
		return usage(strconv.Quote(word) + " is no preset")
	case set && conditions.Reserved(word):
		return usage(command + " takes no numbers")
	case !set:
		return v.conditionsNow(ctx, c, r, command == "off")
	}
	preset, seed := conditions.Preset{}, uint64(defaultSeed)
	switch {
	case word != "":
		if preset, ok = conditions.Find(known, word); !ok {
			return usage(strconv.Quote(word) + " is no preset. There are: " + presetNames(known))
		}
	case change.Empty(): // a port alone: what is in force carries it too
		now, err := v.Conditions.Now(ctx, model.DeviceID(c.Device))
		if err != nil {
			return r.failed(conditionsFailure(err)), nil //nolint:nilerr // the refusal is the answer
		}
		if now.Preset == nil {
			return usage("The device runs as normal and reaches every port; --port goes with a preset, or with the one in force")
		}
		preset, seed = *now.Preset, now.Seed
	}
	preset = preset.With(change)
	preset.Carry(ports)
	if args.Save != nil {
		preset.Name, preset.What, preset.Also, preset.Own = strings.TrimSpace(*args.Save), "", nil, true
		if _, taken := conditions.Find(conditions.BuiltIn(), preset.Name); taken {
			return usage(strconv.Quote(preset.Name) + " is a preset every device has; save yours under another name")
		}
	}
	if err := preset.Check(); err != nil {
		return usage(strings.ToUpper(err.Error()[:1]) + err.Error()[1:])
	}
	if args.Seed != nil {
		if *args.Seed < 0 {
			return usage("--seed is a whole number from 0")
		}
		seed = uint64(*args.Seed)
	}
	return v.setConditions(ctx, c, r, &preset, seed, args.Save != nil)
}

func presetNames(presets []conditions.Preset) string {
	out := make([]string, len(presets))
	for i := range presets {
		out[i] = presets[i].Name
	}
	return strings.Join(out, ", ")
}

func (v *Verbs) removePreset(ctx context.Context, r *run, name string) (service.Reply, error) {
	there, err := v.Conditions.Remove(ctx, name)
	switch {
	case err != nil:
		return r.failed(conditionsFailure(err)), nil //nolint:nilerr // the refusal is the answer
	case !there:
		return r.failed(fail("usage", strconv.Quote(name)+" is not a preset of yours").With("next", encode(conditionsHelp))), nil
	}
	return r.finish(newObject().set("ok", true).set("removed", name)), nil
}

func (v *Verbs) listPresets(r *run, known []conditions.Preset) service.Reply {
	rows := make([]*object, len(known))
	for i := range known {
		rows[i] = presetOf(&known[i])
	}
	return r.finish(newObject().set("ok", true).set("presets", rows))
}

// setConditions puts preset in force, and with save keeps it once the device took it: a preset that cannot be met is not kept.
func (v *Verbs) setConditions(ctx context.Context, c *service.Request, r *run, preset *conditions.Preset, seed uint64, save bool) (service.Reply, error) {
	if err := c.Commit(); err != nil {
		return r.failed(fail("permission", "device conditions authorization changed")), nil //nolint:nilerr // the refusal is the answer
	}
	now, err := v.Conditions.Set(ctx, model.DeviceID(c.Device), preset, seed)
	if err != nil {
		return r.failed(conditionsFailure(err)), nil //nolint:nilerr // the refusal is the answer
	}
	out := conditionsAnswer(&now)
	if save {
		if err := v.Conditions.Save(ctx, preset); err != nil { // the device keeps the conditions: say so
			why := strconv.Quote(preset.Name) + " is in force on the device, but it was not saved: " + err.Error()
			return r.failed(fail("internal", why).With("next", encode(conditionsHelp))), nil //nolint:nilerr // the refusal is the answer
		}
		out.set("saved", preset.Name)
	}
	return r.finish(out), nil
}

func (v *Verbs) conditionsNow(ctx context.Context, c *service.Request, r *run, off bool) (service.Reply, error) {
	ask := v.Conditions.Now
	if off {
		if err := c.Commit(); err != nil {
			return r.failed(fail("permission", "device conditions authorization changed")), nil //nolint:nilerr // the refusal is the answer
		}
		ask = func(ctx context.Context, device model.DeviceID) (ports.ConditionsNow, error) {
			return v.Conditions.Set(ctx, device, nil, 0)
		}
	}
	now, err := ask(ctx, model.DeviceID(c.Device))
	if err != nil {
		return r.failed(conditionsFailure(err)), nil //nolint:nilerr // the refusal is the answer
	}
	return r.finish(conditionsAnswer(&now)), nil
}

// conditionsAnswer says what is in force and what is not under it.
func conditionsAnswer(now *ports.ConditionsNow) *object {
	outside := now.Outside
	if outside == nil {
		outside = []string{}
	}
	out := newObject().set("ok", true)
	if now.Preset == nil {
		out.set("conditions", nil).set("outside", []string{}).set("refused", []conditions.Refused{})
		if now.Ended != "" {
			out.set("ended", now.Ended)
		}
		return out
	}
	out.set("conditions", presetOf(now.Preset)).set("since", now.Since.UTC().Format(time.RFC3339)).set("seed", now.Seed)
	if now.CPUPercent > 0 {
		out.set("cpu_percent", math.Round(now.CPUPercent*10)/10)
	}
	out.set("outside", outside[:min(len(outside), outsideShown)]).set("refused", append([]conditions.Refused{}, now.Refused...))
	if now.Preset.Network != nil {
		n := now.Carried
		out.set("ports", now.Ports).set("carried", newObject().set("connections", n.Connections).set("open", n.Open).set("bytes_down", n.BytesDown).
			set("bytes_up", n.BytesUp).set("packets", n.Packets).set("lost", n.Lost).set("refused", n.Refused).set("lookups", n.Lookups))
	}
	switch next := carryNext(now); {
	case next != "":
		out.set("next", next)
	case slices.ContainsFunc(outside, away):
		out.set("next", "frostline relaunch   (the connections in outside were opened before or go past the conditions, and run at full speed)")
	}
	return out
}

// away says that a far end is another machine's: a relaunch opens its connection anew, by name, but localhost stays outside.
func away(far string) bool {
	at, err := netip.ParseAddrPort(strings.TrimSuffix(far, "/udp"))
	return err != nil || !at.Addr().IsLoopback()
}

// carryNext is the command that has the conditions in force carry the ports of the refused servers too ("": none is missing).
func carryNext(now *ports.ConditionsNow) string {
	room := conditions.MaxPorts - len(now.Preset.Ports)
	next, named := "frostline device conditions", now.Ports
	for _, r := range now.Refused {
		if slices.Contains(named, r.Port) {
			continue
		}
		if room == 0 {
			break
		}
		room, named, next = room-1, append(slices.Clone(named), r.Port), next+" --port "+strconv.Itoa(r.Port)
	}
	if len(named) == len(now.Ports) {
		return ""
	}
	return next + "   (then try the request again)"
}

// refusedLine says what a refused connection was, so that a person does not look for the fault in their app or their server.
func refusedLine(r *conditions.Refused) string {
	at := "a connection to port " + strconv.Itoa(r.Port)
	if r.Host != "" {
		at = r.Host + ":" + strconv.Itoa(r.Port)
	}
	return "  " + at + " was refused by these conditions, not by the server: " + r.Why
}

func conditionsFailure(err error) *service.Failure {
	var unmet *ports.ErrConditionsNotMet
	switch {
	case errors.As(err, &unmet):
		return fail("device-failed", "The device runs as normal: "+unmet.Why+".").With("next", encode("frostline net status"))
	case errors.Is(err, ports.ErrConditionsUnknown):
		return fail("timeout", "What the device runs under is not known yet: "+err.Error()+".").With("next", encode("frostline device conditions"))
	case errors.Is(err, ports.ErrNoConditions):
		return fail("unsupported", "This box cannot hold conditions: they need the account's systemd user manager ("+err.Error()+").").
			With("next", encode("frostline doctor"))
	}
	return readFailure(err)
}

// conditionsHuman is the answer for a person: what is in force and what is not under it, or the table of presets.
func conditionsHuman(reply *object) string {
	type shown struct {
		Name string `json:"name"`
		Line string `json:"line"`
		What string `json:"what"`
		Own  bool   `json:"own"`
	}
	var presets []shown
	var now *shown
	var outside []string
	var refused []conditions.Refused
	var ended, saved, removed, next string
	for key, into := range map[string]any{"presets": &presets, "conditions": &now, "outside": &outside, "refused": &refused, "next": &next, "ended": &ended, "saved": &saved, "removed": &removed} {
		_ = json.Unmarshal(reply.values[key], into)
	}
	switch {
	case removed != "":
		return "✓ Removed " + removed
	case presets != nil:
		wide := 0
		for _, p := range presets {
			wide = max(wide, len([]rune(p.Name)))
		}
		var lines []string
		for _, p := range presets {
			what := p.What
			if p.Own {
				what = "yours"
			}
			pad := strings.Repeat(" ", wide-len([]rune(p.Name))+2)
			lines = append(lines, p.Name+pad+p.Line, strings.Repeat(" ", wide+2)+what)
		}
		return strings.Join(lines, "\n")
	case now == nil && ended != "":
		return "✓ The device runs as normal: " + ended
	case now == nil:
		return "✓ The device runs as normal"
	}
	lines := []string{"✓ " + now.Name + ": " + now.Line}
	if saved != "" {
		lines = append(lines, "  Saved as "+saved)
	}
	for i := range refused {
		lines = append(lines, refusedLine(&refused[i]))
	}
	if len(refused) > 0 && next != "" {
		lines = append(lines, "  Next: "+next)
	}
	if len(outside) > 0 {
		lines = append(lines, "  At full speed all the same: "+strings.Join(outside, ", "))
		if slices.ContainsFunc(outside, away) {
			lines = append(lines, "  frostline relaunch ends the ones that were open before")
		}
	}
	return strings.Join(lines, "\n")
}

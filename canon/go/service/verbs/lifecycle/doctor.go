package lifecycleverbs

import (
	"context"
	"fmt"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/render"
	"frostline/schema"
	"frostline/service"
)

// Doctor serves `frostline doctor` (frostline_commands/host_reads.doctor): the check of this machine, the kit and the namespace
// service included (what `selftest` was). The device runtime makes it for the caller (ports.Reader.Doctor: the service account, with
// the caller named, as every request runs). A run is explained by autopsy. The check of the contained worker as the member is not part of it.
type Doctor struct {
	// Kit is the installed kit's files: a contributor's kit (KIT-VERSION.json not_a_release) gets a row that says so; nil reads none.
	Kit render.KitFiles
	Reads
}

// Native is doctor, ready to register: it reads, and changes nothing but the record that a person was shown an unused app
// (unused.go), which a repeat leaves as it is.
func (h *Doctor) Native() service.Native {
	return service.Native{Name: "doctor", Handle: h.Handle, Repeat: service.ReadOnly}
}

// Handle answers one doctor call.
func (h *Doctor) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.DoctorArgs](c.Args)
	if !ok {
		return h.refuseUsage(c, "doctor", started, "doctor takes no arguments of that kind", nextstep.Help("doctor")), nil
	}
	if args.Requires != nil {
		return h.requires(c, started, *args.Requires)
	}
	res, refused, err := h.answer(ctx, c, started, &ports.DoctorQuery{})
	if refused != nil || err != nil {
		return replyOr(refused), err
	}
	h.addLeftover(ctx, res)
	h.addUnused(ctx, res, c.Output != wire.OutputJSON)
	h.addBackground(ctx, res)
	h.addLoad(ctx, c, res)
	h.addPool(res, c.Env)
	h.addRelease(ctx, res)
	h.addCutInstall(res)
	h.addServe(res)
	return h.finish(c, "doctor", started, res, func(m status.Marks) []string { return hostLines(m, res) })
}

// addLeftover adds ps's leftover-process list to the report (SURFACE-V2 2b, 2d): the device processes that belong to no live session
// are a host check, a row of checks (warn, with ps's words for what to do) and the `leftover` and `clean` fields `ps` had. A
// core that cannot read the process table adds nothing; one that could not read it in time says so as a warning.
func (h *Doctor) addLeftover(ctx context.Context, res map[string]any) {
	if h.Procs == nil {
		return
	}
	row := map[string]any{"name": "leftover processes", "status": "ok", "saw": "none", "fix": nil}
	leftover, fix, err := (&Ps{Reads: h.Reads}).leftover(ctx)
	switch {
	case err != nil:
		row["status"], row["saw"], row["fix"] = "warn", "the process table could not be read", "retry frostline doctor"
	case len(leftover) > 0:
		var count int
		for _, l := range leftover {
			count += intField(l, "count")
		}
		row["status"], row["saw"], row["fix"] = "warn", fmt.Sprintf("%d process(es) of no live session", count), fix
		res["leftover"] = leftover
	}
	res["clean"] = row["status"] == "ok"
	checks, _ := res["checks"].([]any)
	res["checks"] = append(checks, row)
	if row["status"] == "warn" && res["status"] == "ok" {
		res["status"] = "warn"
	}
}

// addUnused adds the check of the caller's unused apps (unused.go): a warning that names them and when an add removes them, and
// their rows as `unused`. Shown to a person (human output), this is their owner's warning, as in app list.
func (h *Doctor) addUnused(ctx context.Context, res map[string]any, warn bool) {
	if h.Apps == nil {
		return
	}
	apps, err := h.Apps()
	if err != nil {
		return // the registry check is app list's; doctor adds no row it cannot fill
	}
	h.markUnused(ctx, apps, warn)
	row := map[string]any{"name": "unused apps", "status": "ok", "saw": "none", "fix": nil}
	var unused []map[string]any
	first := time.Time{}
	for i := range apps {
		if u := apps[i].Unused; u != nil {
			unused = append(unused, map[string]any{"name": apps[i].Name, "days": u.Days, "since": u.Since, "expires_at": u.ExpiresAt, "next": u.Next})
			if first.IsZero() || u.ExpiresAt.Before(first) {
				first = u.ExpiresAt
			}
		}
	}
	if len(unused) > 0 {
		row["status"] = "warn"
		row["saw"] = fmt.Sprintf("%d app(s) not launched for 14 days: %s", len(unused), listed(unusedNames(apps)))
		row["fix"] = "frostline up NAME keeps one. An app add removes each a week after it was first shown unused (the first after " +
			first.UTC().Format("2006-01-02 15:04Z") + ")"
		res["unused"] = unused
	}
	checks, _ := res["checks"].([]any)
	res["checks"] = append(checks, row)
	if row["status"] == "warn" && res["status"] == "ok" {
		res["status"] = "warn"
	}
}

// addBackground names the runtime's own work that is up (the shared-cache build after an install or a kit update): it takes
// CPU beside the caller's devices for minutes, and a measurement in that time is skewed (BUG-kit-swap-bgcache-core). It is
// no fault, so the row stays ok; `background` has what `device list` shows of it.
func (h *Doctor) addBackground(ctx context.Context, res map[string]any) {
	if h.Sessions == nil || h.Judge == nil { // a core with no session store has no device of its own either
		return
	}
	row := map[string]any{"name": "background work", "status": "ok", "saw": "none", "fix": nil}
	if all, err := h.load(ctx); err != nil {
		row["saw"] = "the session records could not be read"
	} else if bg := (&Devices{Reads: h.Reads}).background(ctx, all); len(bg) > 0 {
		lines := make([]string, 0, len(bg))
		for _, b := range bg {
			lines = append(lines, backgroundLine(b))
		}
		row["saw"] = strings.Join(lines, "; ") + " (measure after it ends: frostline device list shows it until then)"
		res["background"] = bg
	}
	checks, _ := res["checks"].([]any)
	res["checks"] = append(checks, row)
}

// addPool shows the warm pool's decision the caller's next down would make (the same Go poolConfig, with this call's
// FROSTLINE_WARM_POOL), and `from`, the source that won: root's /etc/frostline/pool/warm-pool, the caller's bound or the default. A
// policy that is there but cannot be used is a warning, with the reason; off is no fault.
func (h *Doctor) addPool(res map[string]any, env map[string]string) {
	if h.Pool == nil {
		return
	}
	d := h.Pool(env)
	row := map[string]any{"name": "warm pool", "status": "ok", "fix": nil}
	switch {
	case d.Error != "":
		row["status"], row["saw"], row["fix"] = "warn", "off: "+d.Error, "fix /etc/frostline/pool/warm-pool (N [IDLE_MIN], 0 = off)"
	case d.Size == 0:
		row["saw"] = "off (from " + d.From + ")"
	default:
		row["saw"] = fmt.Sprintf("%d standby(s), %g min idle (from %s)", d.Size, d.IdleMin, d.From)
	}
	res["warm_pool"] = d
	checks, _ := res["checks"].([]any)
	res["checks"] = append(checks, row)
	if row["status"] == "warn" && res["status"] == "ok" {
		res["status"] = "warn"
	}
}

// addRelease says what the installed kit is, as `frostline version` does: a contributor's kit (seal.py seal --not-a-release)
// gets a warning row "NOT A RELEASE: ..." and the mark as `not_a_release`; a kit whose metadata cannot be read gets a warning
// row (nothing says it is a release); a public core's release seal gets an ok row naming the release and its claim as a person
// reads it (render.ClaimShown), and `release_claim` with the seal's words. A lab release kit gets no row.
func (h *Doctor) addRelease(ctx context.Context, res map[string]any) {
	if h.Kit == nil {
		return
	}
	mark, err := render.KitRelease(ctx, h.Kit)
	var row map[string]any
	switch {
	case err != nil:
		row = map[string]any{"name": "release", "status": "warn", "saw": "kit metadata unreadable, so not known to be a release: " + err.Error(),
			"fix": "install the kit again (frostline update --from KIT.tar --sha256 HEX, or the install line)"}
	case mark.NotARelease != nil:
		res["not_a_release"] = *mark.NotARelease
		row = map[string]any{"name": "release", "status": "warn", "saw": "NOT A RELEASE: " + *mark.NotARelease,
			"fix": "a contributor's kit: install a release kit for release work"}
	case mark.Unmarked:
		row = map[string]any{"name": "release", "status": "warn", "saw": "the kit has no release mark in its content (stack/KIT-RELEASE.json): " +
			"made before it, so its release rests on KIT-VERSION.json alone", "fix": "update to a newer kit (frostline update; a person decides this)"}
	case mark.ReleaseClaim != "":
		res["release_claim"] = mark.ReleaseClaim
		row = map[string]any{"name": "release", "status": "ok", "saw": mark.Release + ": " + render.ClaimShown(mark.ReleaseClaim), "fix": nil}
	default:
		return
	}
	checks, _ := res["checks"].([]any)
	res["checks"] = append(checks, row)
	if row["status"] == "warn" && res["status"] == "ok" {
		res["status"] = "warn"
	}
}

// addCutInstall warns when the last install did not finish (an agent's time limit, a power cut, a step that failed): the kit may be in and its
// phones start all the same, while its self-test, its views or the removal of older caches never ran.
func (h *Doctor) addCutInstall(res map[string]any) {
	if h.CutInstall == nil {
		return
	}
	saw, fix := h.CutInstall()
	if saw == "" {
		return
	}
	checks, _ := res["checks"].([]any)
	res["checks"] = append(checks, map[string]any{"name": "last install", "status": "warn", "saw": saw, "fix": fix})
	if res["status"] == "ok" {
		res["status"] = "warn"
	}
}

// addServe warns when this account's serve listens where more than the private network may reach it (Reads.ServeWarning): a
// private address is a cloud VM's public address's 1:1 NAT target. Loopback and the tailnet add no row.
func (h *Doctor) addServe(res map[string]any) {
	if h.ServeWarning == nil {
		return
	}
	warning := h.ServeWarning()
	if warning == "" {
		return
	}
	row := map[string]any{"name": "serve address", "status": "warn", "saw": warning,
		"fix": "keep the serve's port closed in the cloud firewall (or security group), or serve on the tailnet or loopback"}
	checks, _ := res["checks"].([]any)
	res["checks"] = append(checks, row)
	if res["status"] == "ok" {
		res["status"] = "warn"
	}
}

func intField(m map[string]any, key string) int {
	n, _ := m[key].(int)
	return n
}

// finish answers a doctor result and exits as the check did: a failed machine check 1, a run report its own status.
func (h *Doctor) finish(c *service.Request, cmd string, started time.Time, res map[string]any, human func(status.Marks) []string) (service.Reply, error) {
	exit := 0
	if n, ok := res["_exit"].(float64); ok {
		exit = int(n)
	}
	delete(res, "_exit")
	if res["ok"] == false {
		exit = service.ExitFor(service.ClassFindings)
	}
	reply, err := h.reply(c, cmd, started, res, human)
	if exit != 0 && err == nil {
		reply.Code = exit
		reply.Err = service.FailCode(wire.CodeDeviceFailure, "the doctor report has findings").Wire()
	}
	return reply, err
}

// hostLines is frostline_hostcheck.render: one line per check, its fix under it when it is not ok, then the verdict.
func hostLines(m status.Marks, o map[string]any) []string {
	checks, _ := o["checks"].([]any)
	width := 0
	for _, ch := range checks {
		c, _ := ch.(map[string]any)
		width = max(width, len([]rune(strField(c, "name"))))
	}
	marks := map[string]string{"ok": m.OK, "warn": m.Warn, "fail": m.Fail}
	var lines []string
	for _, ch := range checks {
		c, _ := ch.(map[string]any)
		lines = append(lines, fmt.Sprintf("%s %-*s  %s", marks[strField(c, "status")], width, strField(c, "name"), strField(c, "saw")))
		if fix := strField(c, "fix"); fix != "" && strField(c, "status") != "ok" {
			lines = append(lines, fmt.Sprintf("  %s  %s", strings.Repeat(" ", width), fix))
		}
	}
	lines = append(lines, "")
	switch strField(o, "status") {
	case "ok":
		lines = append(lines, m.OK+" This machine is ready.")
	case "warn":
		lines = append(lines, m.Warn+" Ready, with the warnings above.")
	default:
		lines = append(lines, m.Fail+" Fix the items marked "+m.Fail+", then run frostline doctor again.")
	}
	return lines
}

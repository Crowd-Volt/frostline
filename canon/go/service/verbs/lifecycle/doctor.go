package lifecycleverbs

import (
	"context"
	"fmt"
	"path/filepath"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Doctor serves `frostline doctor` (frostline_commands/host_reads.doctor): check this machine when nothing ran, or explain the
// last launch or one run from its logs. The device runtime reads the run and the machine for the caller (ports.Reader.Doctor: the
// service account, with the caller named, as every request runs). The check of the contained worker as the member is not part of it.
type Doctor struct{ Reads }

// Native is doctor, ready to register: it reads and changes nothing (--bisect launches, and the runtime gates it as a launch).
func (h *Doctor) Native() service.Native {
	return service.Native{Name: "doctor", Handle: h.Handle, Repeat: service.ReadOnly, Gate: service.LateRead, Read: service.ReadOwn}
}

// Handle answers one doctor call.
func (h *Doctor) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.DoctorArgs](c.Args)
	if !ok {
		return h.refuseUsage(c, "doctor", started, "doctor takes no arguments of that kind", "frostline doctor --help"), nil
	}
	q := &ports.DoctorQuery{Run: deref0(args.Run), Host: isSet(args.Host), Last: isSet(args.Last), Stdout: isSet(args.Stdout), Bisect: isSet(args.Bisect)}
	if args.MaxLaunches != nil {
		q.MaxLaunches = *args.MaxLaunches
	}
	res, refused, err := h.answer(ctx, c, started, q)
	if refused != nil || err != nil {
		return replyOr(refused), err
	}
	if raw, ok := res["raw"].(string); ok { // the report was not JSON: print it as it was
		return h.finish(c, "doctor", started, res, func(status.Marks) []string { return []string{strings.TrimRight(raw, "\n")} })
	}
	return h.finish(c, "doctor", started, res, func(m status.Marks) []string { return doctorLines(m, res) })
}

// finish answers a doctor result and exits as the check did: a failed machine check 1, a run report its own status.
func (h *Doctor) finish(c *service.Request, cmd string, started time.Time, res map[string]any, human func(status.Marks) []string) (service.Reply, error) {
	exit := 0
	if n, ok := res["_exit"].(float64); ok {
		exit = int(n)
	}
	delete(res, "_exit")
	if res["mode"] == "host" && res["ok"] == false {
		exit = service.ExitFor(service.ClassFindings)
	}
	reply, err := h.reply(c, cmd, started, res, human)
	if exit != 0 && err == nil {
		reply.Code = exit
		reply.Err = service.FailCode(wire.CodeDeviceFailure, "the doctor report has findings").Wire()
	}
	return reply, err
}

// doctorLines is the human words of a doctor answer: the machine check (frostline_hostcheck.render), or the report of a run.
func doctorLines(m status.Marks, o map[string]any) []string {
	if o["mode"] == "host" {
		return hostLines(m, o)
	}
	var lines []string
	if ns, ok := o["launch_namespace"].(map[string]any); ok {
		lines = append(lines, fmt.Sprintf("%s %s\n  %s", m.Fail, strField(ns, "saw"), strField(ns, "fix")))
	}
	runs, _ := o["runs"].([]any)
	var r map[string]any
	if len(runs) > 0 {
		r, _ = runs[0].(map[string]any)
	}
	if sc, ok := o["shared_cache"].(map[string]any); ok {
		lines = append(lines, fmt.Sprintf("%s %s. Next: %s", m.Warn, strField(sc, "note"), strField(sc, "next")))
	}
	mark := m.Warn
	switch strField(r, "outcome") {
	case "ok", "ready", "pass":
		mark = m.OK
	}
	lines = append(lines, fmt.Sprintf("%s Launch %s: %s", mark, filepath.Base(strField(o, "run_dir")), pyS(r["outcome"])))
	if hits, ok := r["limits_hit"].([]any); ok {
		for _, h := range hits {
			lines = append(lines, fmt.Sprintf("  %s %s", m.Warn, pyS(h)))
		}
	}
	findings, _ := r["findings"].([]any)
	for _, f := range findings[:min(len(findings), 5)] {
		lines = append(lines, "  · "+clip(findingTitle(f), 140))
	}
	disks, _ := o["disk"].([]any)
	for _, d := range disks {
		row, _ := d.(map[string]any)
		inodes := ""
		if row["inodes_free_pct"] != nil {
			inodes = fmt.Sprintf(", %s%% of inodes", pyG(num(row, "inodes_free_pct")))
		}
		lines = append(lines, fmt.Sprintf("  Disk    %s %s: %.2f GB free%s", strField(row, "what"), strField(row, "path"), num(row, "free_gb"), inodes))
	}
	if report := strField(r, "report"); report != "" {
		lines = append(lines, "  Report  "+report)
	}
	return lines
}

func findingTitle(f any) string {
	m, ok := f.(map[string]any)
	if !ok {
		return pyS(f)
	}
	for _, k := range []string{"title", "summary", "id"} {
		if s := strField(m, k); s != "" {
			return s
		}
	}
	return "None"
}

func clip(s string, n int) string {
	r := []rune(s)
	return string(r[:min(len(r), n)])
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

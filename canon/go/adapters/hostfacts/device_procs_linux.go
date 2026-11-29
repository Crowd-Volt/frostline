package hostfacts

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"

	"frostline/domain/lifecycle"
)

// ProcRoots are the roots of the device-process query. Tests replace them.
type ProcRoots struct {
	Cgroup string // /sys/fs/cgroup
	Proc   string // /proc
}

// DefaultProcRoots are the host's own.
func DefaultProcRoots() ProcRoots { return ProcRoots{Cgroup: "/sys/fs/cgroup", Proc: "/proc"} }

var prefixRE = regexp.MustCompile(`(/[^\s\x00]*?/dn-[0-9a-f]{6,}/p)(?:/|\s|\x00|$)`) //nolint:gochecknoglobals // a compiled pattern

// maxCgroupDepth bounds how far below a queried cgroup the scan looks.
const maxCgroupDepth = 6

// ReadDeviceProcs lists the device processes a caller may see, found through the cgroup tree and not by walking /proc:
// the device units of each account in uids (user@UID.service, where `systemd-run --user` puts the runner) and, for
// servedUIDs (nil = every member), the served slices frostline-served-UID.slice (#1724, #1730). Only the pids those
// cgroups hold are looked at in /proc (cmdline, stat, cwd), so nothing outside them is read. A process counts when its
// command line or working directory names a device prefix, an ancestor inside the cgroups does, or it is mldr or
// darlingserver (frostline_ps.scan, with the uid filter replaced by the cgroup scope).
func ReadDeviceProcs(ctx context.Context, roots ProcRoots, uids []uint32, servedUIDs []uint32, allServed bool, now time.Time) ([]lifecycle.DeviceProc, error) {
	var dirs []string
	for _, uid := range uids {
		dirs = append(dirs, filepath.Join(roots.Cgroup, "user.slice", "user-"+strconv.FormatUint(uint64(uid), 10)+".slice",
			"user@"+strconv.FormatUint(uint64(uid), 10)+".service"))
	}
	if allServed {
		if m, err := filepath.Glob(filepath.Join(roots.Cgroup, "frostline-served-*.slice")); err == nil {
			dirs = append(dirs, m...)
		}
	}
	for _, uid := range servedUIDs {
		dirs = append(dirs, filepath.Join(roots.Cgroup, "frostline-served-"+strconv.FormatUint(uint64(uid), 10)+".slice"))
	}
	var pids []int
	seen := map[int]bool{}
	for _, d := range dirs {
		if err := cgroupPids(ctx, d, 0, seen, &pids); err != nil {
			return nil, err
		}
	}
	boot, hz := bootTime(roots.Proc), 100.0
	type row struct {
		age    *float64
		comm   string
		folder string
		ppid   int
	}
	rows := map[int]row{}
	for _, pid := range pids {
		if err := ctx.Err(); err != nil {
			return nil, lifecycle.ErrProcDeadline
		}
		dir := filepath.Join(roots.Proc, strconv.Itoa(pid))
		cmd, cerr := readCapped(filepath.Join(dir, "cmdline"), 8192)
		stat, serr := readCapped(filepath.Join(dir, "stat"), 4096)
		if cerr != nil || serr != nil {
			continue
		}
		open, closing := bytes.IndexByte(stat, '('), bytes.LastIndexByte(stat, ')')
		if open < 0 || closing < open {
			continue
		}
		r := row{comm: string(stat[open+1 : closing])}
		if m := prefixRE.FindSubmatch(cmd); m != nil {
			r.folder = string(m[1])
		} else if link, err := os.Readlink(filepath.Join(dir, "cwd")); err == nil {
			if m := prefixRE.FindStringSubmatch(link); m != nil {
				r.folder = m[1]
			}
		}
		if rest := strings.Fields(string(stat[closing+1:])); len(rest) > 19 {
			r.ppid, _ = strconv.Atoi(rest[1])
			if start, err := strconv.ParseFloat(rest[19], 64); err == nil && boot > 0 {
				age := math.Round((float64(now.UnixNano())/1e9-(boot+start/hz))*10) / 10
				r.age = &age
			}
		}
		rows[pid] = r
	}
	inherited := func(pid int) string {
		for range 32 {
			r, ok := rows[pid]
			if !ok {
				return ""
			}
			if r.folder != "" {
				return r.folder
			}
			pid = r.ppid
		}
		return ""
	}
	out := []lifecycle.DeviceProc{}
	for _, pid := range pids {
		r, ok := rows[pid]
		if !ok {
			continue
		}
		prefix := r.folder
		if prefix == "" {
			prefix = inherited(r.ppid)
		}
		if prefix != "" || r.comm == "mldr" || r.comm == "darlingserver" {
			out = append(out, lifecycle.DeviceProc{PID: pid, Comm: r.comm, Folder: prefix, AgeS: r.age})
		}
	}
	return out, nil
}

// cgroupPids appends the pids of dir and every cgroup below it (to maxCgroupDepth).
func cgroupPids(ctx context.Context, dir string, depth int, seen map[int]bool, out *[]int) error {
	if err := ctx.Err(); err != nil {
		return lifecycle.ErrProcDeadline
	}
	raw, _ := readCapped(filepath.Join(dir, "cgroup.procs"), 1<<20) // a cgroup that went away lists nothing
	for _, f := range strings.Fields(string(raw)) {
		if pid, perr := strconv.Atoi(f); perr == nil && !seen[pid] {
			seen[pid] = true
			*out = append(*out, pid)
		}
	}
	if depth >= maxCgroupDepth {
		return nil
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil //nolint:nilerr // a cgroup that went away has no processes
	}
	for _, e := range entries {
		if e.IsDir() {
			if err := cgroupPids(ctx, filepath.Join(dir, e.Name()), depth+1, seen, out); err != nil {
				return err
			}
		}
	}
	return nil
}

func readCapped(path string, limit int64) ([]byte, error) {
	f, err := os.Open(path) //nolint:gosec // a cgroup or /proc file of a pid the cgroup lists
	if err != nil {
		return nil, fmt.Errorf("open %s: %w", filepath.Base(path), err)
	}
	defer func() { _ = f.Close() }()
	body, err := io.ReadAll(io.LimitReader(f, limit))
	if err != nil {
		return nil, fmt.Errorf("read %s: %w", filepath.Base(path), err)
	}
	return body, nil
}

func bootTime(proc string) float64 {
	b, err := readCapped(filepath.Join(proc, "stat"), 1<<16)
	if err != nil {
		return 0
	}
	for _, line := range strings.Split(string(b), "\n") {
		if rest, ok := strings.CutPrefix(line, "btime "); ok {
			v, _ := strconv.ParseFloat(strings.TrimSpace(rest), 64)
			return v
		}
	}
	return 0
}

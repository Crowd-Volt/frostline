package simctl

import (
	"context"
	"crypto/sha1" //nolint:gosec // a name's UUID (RFC 9562, version 5), no secret
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"regexp"
	"slices"
	"strings"
)

// The states of a simulator, in Apple's words.
const (
	booted   = "Booted"
	booting  = "Booting"
	shutdown = "Shutdown"
)

type kind struct {
	Requires *string `json:"requires_runtime"` // the least iOS
	ID       string  `json:"id"`
	Name     string  `json:"name"`
	Model    string  `json:"model_identifier"`
}

func (k kind) identifier() string {
	return "com.apple.CoreSimulator.SimDeviceType." + strings.Trim(regexp.MustCompile(`[^0-9A-Za-z]+`).ReplaceAllString(k.Name, "-"), "-")
}

type runtime struct {
	version, build string
	chosen         bool // not the one that Frostline takes by itself
}

func (r runtime) identifier() string {
	return "com.apple.CoreSimulator.SimRuntime.iOS-" + strings.ReplaceAll(r.version, ".", "-")
}

// device is one simulator of the list. NAME is the device of Frostline that it is, or would be.
type device struct {
	name, udid, state string
	kind              kind
	runtime           runtime
	ours              bool // a simulator of the list, which these words start, and no phone of other work
}

// phoneName is the device of Frostline for a phone type with an iOS. A device's name has room for 16 characters, which "iphone-17-pro-max-26-5" has not.
func phoneName(k kind, r runtime) string {
	sum := sha256.Sum256([]byte(k.ID + " " + r.version))
	return fmt.Sprintf("sim-%x", sum[:6])
}

// udid is a UUID that a name has on every machine and every day, so that a script may keep it.
func udid(name string) string {
	h := sha1.New() //nolint:gosec // as above
	_, _ = h.Write([]byte("frostline simulator " + name))
	b := h.Sum(nil)[:16]
	b[6], b[8] = b[6]&0x0f|0x50, b[8]&0x3f|0x80
	return strings.ToUpper(fmt.Sprintf("%x-%x-%x-%x-%x", b[:4], b[4:6], b[6:8], b[8:10], b[10:]))
}

// ask is the answer of a command that reads; false after its error is told.
func (s *simctl) ask(ctx context.Context, into any, words ...string) (bool, int) {
	if len(words) == 0 {
		return false, s.fail(1, "simctl: empty query")
	}
	code, answer := s.Call(ctx, "", words...)
	if code != 0 {
		return false, s.failed("list", code, answer)
	}
	if err := json.Unmarshal(answer, into); err != nil {
		return false, s.fail(1, "simctl: what frostline says of its "+words[len(words)-1]+" cannot be read: "+err.Error())
	}
	return true, 0
}

// sets are the phone types and the iOS that are set up here, the one that Frostline takes by itself first.
func (s *simctl) sets(ctx context.Context) ([]kind, []runtime, int) {
	var types struct {
		Types []kind `json:"types"`
	}
	if ok, code := s.ask(ctx, &types, "device", "types"); !ok {
		return nil, nil, code
	}
	var found map[string]struct {
		Version   string `json:"version"`
		Build     string `json:"build"`
		Status    string `json:"status"`
		Available bool   `json:"available"`
	}
	if ok, code := s.ask(ctx, &found, "setup", "--list"); !ok {
		return nil, nil, code
	}
	var runtimes []runtime
	for _, r := range found {
		if r.Available && r.Status == "complete" {
			runtimes = append(runtimes, runtime{version: r.Version, build: r.Build})
		}
	}
	slices.SortFunc(runtimes, func(a, b runtime) int { return compareVersions(a.version, b.version) })
	for i := range runtimes {
		runtimes[i].chosen = i > 0
	}
	if len(runtimes) == 0 || len(types.Types) == 0 {
		return nil, nil, s.fail(1, "simctl: no iOS is set up on this machine: run frostline setup")
	}
	return types.Types, runtimes, 0
}

// devices are all simulators: each phone type with each iOS here, and the other phones that are up. Nil with the exit code when they cannot be read.
func (s *simctl) devices(ctx context.Context) ([]device, int) {
	kinds, runtimes, code := s.sets(ctx)
	if kinds == nil || len(runtimes) == 0 {
		return nil, code
	}
	var up struct {
		Devices []struct {
			Device   *string `json:"device"`
			Type     *kind   `json:"device_type"`
			State    string  `json:"state"`
			Internal bool    `json:"internal"`
			Spare    bool    `json:"standby"` // kept ready for the next start under this name, since the last one ended
		} `json:"devices"`
	}
	if ok, code := s.ask(ctx, &up, "device", "list"); !ok {
		return nil, code
	}
	all := []device{}
	for _, r := range runtimes {
		for _, k := range kinds {
			if k.Requires == nil || compareVersions(r.version, *k.Requires) >= 0 {
				name := phoneName(k, r)
				all = append(all, device{name: name, udid: udid(name), state: shutdown, kind: k, runtime: r, ours: true})
			}
		}
	}
	for _, u := range up.Devices {
		state := map[string]string{"ready": booted, "launching": booting, "starting": booting}[u.State]
		if u.Internal || u.Spare || state == "" {
			continue
		}
		name := ""
		if u.Device != nil {
			name = *u.Device
		}
		at := slices.IndexFunc(all, func(d device) bool { return d.name == name })
		if at < 0 {
			d := device{name: name, udid: udid(name), runtime: runtimes[0]}
			if u.Type != nil {
				d.kind = *u.Type
			}
			all, at = append(all, d), len(all)
		}
		all[at].state = state
	}
	return all, 0
}

func compareVersions(a, b string) int {
	var x, y [3]int
	_, _ = fmt.Sscanf(a+".0.0", "%d.%d.%d", &x[0], &x[1], &x[2])
	_, _ = fmt.Sscanf(b+".0.0", "%d.%d.%d", &y[0], &y[1], &y[2])
	return slices.Compare(x[:], y[:])
}

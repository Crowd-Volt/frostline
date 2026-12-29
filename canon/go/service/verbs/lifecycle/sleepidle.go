package lifecycleverbs

import (
	"cmp"
	"context"
	"encoding/json"
	"fmt"
	"strconv"
	"time"

	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// A device sleeps between calls when its `up` asked for it (--sleep-idle S, or FROSTLINE_SLEEP_IDLE for every up of a machine or an
// agent). The session record keeps the seconds; service.Sleeper does the rest.
const (
	sleepIdleField = "sleep_idle_s"
	sleepIdleEnv   = "FROSTLINE_SLEEP_IDLE"
	sleepIdleMax   = 3600
)

// sleptLately is how far back a sleep counts for admission: a device's last measured minute can be a minute old.
const sleptLately = 2 * time.Minute

// askedSleep settles what this up says of sleeping: its --sleep-idle, else the caller's FROSTLINE_SLEEP_IDLE, which is then the
// call's own word (a relaunch that starts the device again repeats it).
func askedSleep(args *schema.UpArgs, env map[string]string) *service.Failure {
	word := "--sleep-idle"
	if args.SleepIdle == nil && env[sleepIdleEnv] != "" {
		word = sleepIdleEnv
		n, err := strconv.ParseInt(env[sleepIdleEnv], 10, 32)
		if err != nil {
			n = -1
		}
		args.SleepIdle = &n
	}
	if args.SleepIdle == nil || *args.SleepIdle >= 0 && *args.SleepIdle <= sleepIdleMax {
		return nil
	}
	return cliFail("usage", fmt.Sprintf("%s takes whole seconds from 1 to %d, or 0 for a device that never sleeps", word, sleepIdleMax),
		map[string]any{"next": nextstep.Frostline("up", "--help")})
}

// keepSleep writes what the up asked on the record of the session it answers for, tells the core's sleeper, and says it in the answer.
func (h *Up) keepSleep(ctx context.Context, c *service.Request, res map[string]any) {
	args, ok := typedArgs[schema.UpArgs](c.Args)
	session := str(res, "session")
	if !ok || args.SleepIdle == nil || h.Sleep == nil || h.Sessions == nil || res["ok"] != true || session == "" {
		return
	}
	key := cmp.Or(str(res, "device"), string(c.Device), soloKey)
	device := key
	if key == ports.SoloDevice || key == soloKey {
		key, device = soloKey, ""
	}
	id, _ := json.Marshal(session) //nolint:errchkjson // a string
	doc := []byte(`{"` + sleepIdleField + `":` + strconv.FormatInt(*args.SleepIdle, 10) + `}`)
	wrote, err := h.Sessions.Merge(context.WithoutCancel(ctx), key, doc, []string{sleepIdleField}, map[string]json.RawMessage{"id": id})
	if err != nil || !wrote {
		res["sleep_idle_refused"] = "the device's record could not be written: it does not sleep between calls"
		return
	}
	h.Sleep(device, time.Duration(*args.SleepIdle)*time.Second)
	if _, _, err := h.sleeping(ctx, device); err != nil { // read back as the sleeper reads it: what it cannot read it does not put to sleep
		res["sleep_idle_refused"] = sleepUnread(err)
		return
	}
	res[sleepIdleField] = *args.SleepIdle
}

// sleepUnreadField is the reason, in a `status` answer and a `device list` row, why a device does not sleep though its up may have asked.
const sleepUnreadField = "sleep_idle_unread"

func sleepUnread(err error) string {
	return "whether it sleeps between calls cannot be read, so it stays awake: " + err.Error()
}

// sleeping is Reads.Sleeping, for a core that has none too.
func (r *Reads) sleeping(ctx context.Context, device string) (ports.SleepState, bool, error) {
	if r.Sleeping == nil {
		return ports.SleepState{}, false, nil
	}
	return r.Sleeping(ctx, device)
}

// sleepLine is what a person reads of it in up's answer.
func sleepLine(o map[string]any) string {
	if refused := str(o, "sleep_idle_refused"); refused != "" {
		return "  Sleep       " + refused
	}
	if s, ok := o[sleepIdleField].(int64); ok && s > 0 {
		return fmt.Sprintf("  Sleep       after %s without a call, %d s after its start at the earliest; the next call wakes it", status.HumanTime(float64(s)), int(ports.FirstSleep.Seconds()))
	}
	return ""
}

// asleepMark is the `asleep` field of a device that sleeps between calls and sleeps now, in its `status` answer and its `device
// list` row. It names no next step: the next call wakes the device by itself.
func asleepMark(state ports.SleepState) map[string]any {
	return map[string]any{"why": "no call for " + status.HumanTime(state.Idle.Seconds()) + " (up --sleep-idle): its app stands still, and the next call wakes it",
		"since": unixSeconds(state.Since)}
}

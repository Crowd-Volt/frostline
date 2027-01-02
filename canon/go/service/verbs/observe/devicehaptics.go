package observeverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"time"

	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/service"
)

// `device haptics`: what a person would have felt. The observer that the runtime loads into every app notes what the app gives Apple's
// feedback generators, from the first question on (runtime/linux-ui-observer/haptics.m). The answer comes from the app's process: what is
// passed on are words of ours and numbers.

const (
	feltWait = 10 * time.Second
	feltMost = 200
)

type feltOne struct {
	Intensity *float64 `json:"intensity,omitempty"`
	Kind      string   `json:"kind"`
	Style     string   `json:"style,omitempty"`
	AgoMS     int64    `json:"ago_ms"`
}

func (v *Verbs) haptics(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device haptics")
	device, refused, ok := v.openedURL(ctx, c, r, "device haptics")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	session := device.Session()
	if session.UnderTest {
		return r.failed(fail("unsupported", "A UI test runs on this device: its runner would answer. Start the app with frostline up for it.").WithStep(nextstep.Help("device haptics"))), nil
	}
	if exited, record := device.AppExited(ctx); exited {
		return r.failed(urlAppGone(&session, record)), nil
	}
	raw, err := device.Ask(ctx, "haptics-list", "", feltWait, true)
	if err != nil {
		return r.failed(readFailure(err)), nil
	}
	var got struct {
		Status string `json:"status"`
		Felt   []struct {
			Intensity *float64 `json:"intensity"`
			Kind      string   `json:"kind"`
			Style     string   `json:"style"`
			AgoMS     float64  `json:"ago_ms"`
		} `json:"felt"`
		Count int64 `json:"count"`
		Began bool  `json:"began"`
	}
	if json.Unmarshal(raw, &got) != nil {
		return r.failed(fail("device-failed", "The app's answer about its haptics cannot be read.")), nil
	}
	switch got.Status {
	case "ok":
	case "timeout":
		return r.failed(fail("timeout", "The app's main thread does not answer.").WithStep(nextstep.Frostline("status"))), nil
	default:
		return r.failed(fail("unsupported", "The app's observer does not hear haptics.").WithStep(oldKitNext)), nil
	}
	kinds := []string{"impact", "notification", "selection", "alignment", "path-complete", "vibration"}
	styles := []string{"", "light", "medium", "heavy", "soft", "rigid", "success", "warning", "error", "peek", "pop", "nope"}
	felt := []feltOne{}
	for _, one := range got.Felt[max(0, len(got.Felt)-feltMost):] {
		if slices.Contains(kinds, one.Kind) && slices.Contains(styles, one.Style) {
			felt = append(felt, feltOne{Kind: one.Kind, Style: one.Style, Intensity: one.Intensity, AgoMS: int64(min(max(one.AgoMS, 0), 1e12))})
		}
	}
	out := newObject().set("ok", true).set("began", got.Began).set("count", got.Count).set("felt", felt)
	if got.Began {
		out.set("hint", "they are kept from now on: do something, and ask again")
	}
	return r.finish(out), nil
}

// hapticsHuman is the answer in words.
func hapticsHuman(reply *object) string {
	var got struct {
		Hint  string    `json:"hint"`
		Felt  []feltOne `json:"felt"`
		Count int64     `json:"count"`
	}
	if json.Unmarshal(encode(reply), &got) != nil {
		return ""
	}
	out := []string{}
	if missing := got.Count - int64(len(got.Felt)); missing > 0 {
		out = append(out, fmt.Sprintf("(%d older ones are not kept)", missing))
	}
	for _, one := range got.Felt {
		line := one.Kind
		if one.Style != "" {
			line += " " + one.Style
		}
		if one.Intensity != nil && *one.Intensity < 1 {
			line += fmt.Sprintf(" at %.0f %%", 100**one.Intensity)
		}
		out = append(out, observe.TerminalText(line)+fmt.Sprintf(", %d ms ago", one.AgoMS))
	}
	switch {
	case got.Hint != "":
		out = append(out, got.Hint)
	case len(out) == 0:
		out = append(out, "nothing to feel since you first asked")
	}
	return strings.Join(out, "\n")
}

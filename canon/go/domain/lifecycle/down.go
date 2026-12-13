package lifecycle

import (
	"encoding/json"
	"fmt"
	"math"
	"slices"
	"strings"
	"time"
)

// The decisions of `down` that need no host: which session a stop means, which devices `down --all` stops for a caller, and
// the words of each refusal. They are the Python oracle (frostline_core.down_mismatch, lifecycle.down and _down_all) as pure
// code, so the verb that runs them and the table test that pins them share one source.

// DownAsk is what a `down` names besides the device: its session (--session), its time (--started-before) or the unclaimed
// standby (--only-unclaimed, the row `down --all` makes of a standby).
type DownAsk struct {
	StartedBefore *float64
	Session       string
	Unclaimed     bool
}

// DownSession is the part of a stored session record a stop is judged by.
type DownSession struct {
	ID            string
	ClaimBundleID string // the app a standby was claimed for ("" when none is named)
	// Lineage is continues_sessions: the ids of the launches this one took the place of (a relaunch's restart, open-url's
	// switch to Safari). A stop that names one of them means this launch.
	Lineage   []string
	TUp       float64
	ClaimedAt float64 // standby.claimed_at, 0 while the standby is unclaimed
	Continues float64 // continues_t_up: when the launch a restart replaced began (0: this launch continues none)
}

// ContinuesField is where the record of a launch a restart made says when the launch it replaced began, and
// ContinuesSessionsField the ids of the launches it takes the place of (service.Continued).
const (
	ContinuesField         = "continues_t_up"
	ContinuesSessionsField = "continues_sessions"
)

// DownSessionOf is the part of a stored session record (its JSON) a stop is judged by; nil for no record or one that is not an
// object.
func DownSessionOf(raw []byte) *DownSession {
	var doc map[string]any
	if json.Unmarshal(raw, &doc) != nil || doc == nil {
		return nil
	}
	s := &DownSession{}
	s.ID, _ = doc["id"].(string)
	s.TUp, _ = doc["t_up"].(float64)
	s.Continues, _ = doc[ContinuesField].(float64)
	lineage, _ := doc[ContinuesSessionsField].([]any)
	for _, id := range lineage {
		if id, ok := id.(string); ok && id != "" {
			s.Lineage = append(s.Lineage, id)
		}
	}
	if sb, ok := doc["standby"].(map[string]any); ok {
		s.ClaimedAt, _ = sb["claimed_at"].(float64)
		s.ClaimBundleID, _ = sb["claim_bundle_id"].(string)
	}
	return s
}

// Started is when the session's present occupant began: its `up`, or the warm claim that turned a standby into this
// app's session (frostline_core.session_started). A launch `relaunch` made by starting the device again is the old one
// continued, so a stop meant for that one (a session's end, --started-before) means it too. Only this `down` knows that: the Python half's
// frostline_core.session_started does not, and it only judges the warm pool's refill.
func (s *DownSession) Started() float64 {
	began := math.Max(s.TUp, s.ClaimedAt)
	if s.Continues > 0 {
		return math.Min(s.Continues, began)
	}
	return began
}

// epochText is frostline_core._epoch_text: the time of day in UTC.
func epochText(t float64) string {
	if math.IsNaN(t) || math.IsInf(t, 0) || t < -62135596800 || t > 253402300799 {
		return fmt.Sprint(t)
	}
	sec := math.Floor(t)
	return time.Unix(int64(sec), 0).UTC().Format("15:04:05")
}

// ValidStartedBefore is the range check of --started-before (REVIEW-1286 F9): a time in seconds since 1970.
func ValidStartedBefore(t float64) bool {
	return !math.IsNaN(t) && !math.IsInf(t, 0) && t >= 0 && t < 1e11
}

// DownMismatch says why a down that names its session, its time or an unclaimed standby must leave the device's present
// session alone, "" when it is the one meant (or the down names none of these: a person's `down` means whatever is there).
// device is the device's name ("" for the solo device, shown as "default").
func DownMismatch(ask DownAsk, device string, s *DownSession) string {
	if device == "" {
		device = "default"
	}
	if ask.Session != "" && (s == nil || s.ID != ask.Session && !slices.Contains(s.Lineage, ask.Session)) {
		now := "no session"
		if s != nil {
			now = "it runs session " + s.ID
		}
		return fmt.Sprintf("session %s is not on device %s now (%s)", ask.Session, device, now)
	}
	if ask.StartedBefore != nil && s != nil && s.Started() > *ask.StartedBefore {
		return fmt.Sprintf("session %s on device %s began at %s, after %s: a stop meant for an earlier session leaves it alone",
			s.ID, device, epochText(s.Started()), epochText(*ask.StartedBefore))
	}
	if ask.Unclaimed && s != nil && s.ClaimedAt != 0 {
		app := s.ClaimBundleID
		if app == "" {
			app = "an app"
		}
		return fmt.Sprintf("the standby %s on device %s was claimed for %s at %s: a stop meant for the unclaimed standby leaves it alone",
			s.ID, device, app, epochText(s.ClaimedAt))
	}
	return ""
}

// DownAllUsage is the refusal of `down --all` combined with a flag that names one session, "" when the flags agree.
func DownAllUsage(ask DownAsk) string {
	if ask.Session != "" || ask.StartedBefore != nil || ask.Unclaimed {
		return "down --all stops every device of yours; --session names one session (use --device DEV down --session SID)"
	}
	return ""
}

// DownRow is one live session as `down --all` lists it (frostline_sessions.live).
type DownRow struct {
	Device  string
	Session string
	Owner   string
	State   string
	Launch  string // the folder prefix of its launch
	App     string
}

// DownAllScope is the rows a `down --all` stops. The runtime's own devices are never listed (live, include_internal off).
// On a shared box a member stops only their own sessions (the row's owner is the caller), and the leftover scan names no
// process of anyone else's: the second result is false for such a caller.
func DownAllScope(rows []DownRow, caller string, member bool) (mine []DownRow, scanOthers bool) {
	for _, r := range rows {
		if member && r.Owner != caller {
			continue
		}
		mine = append(mine, r)
	}
	return mine, !member
}

// StopsOne is the narrowing each child down of a `down --all` carries: the session its listing saw (so one that began
// since is left alone) and, for a standby, that it must still be unclaimed (REVIEW-1286 F2).
func (r *DownRow) StopsOne() DownAsk {
	return DownAsk{Session: r.Session, Unclaimed: r.State == "standby"}
}

// DownWhy is --why as a stop record keeps it: one capped line (frostline_core._why_text before the secret scrub).
func DownWhy(why string) string {
	text := strings.Join(strings.Fields(why), " ")
	if r := []rune(text); len(r) > 160 {
		text = string(r[:160])
	}
	return text
}

// PoolDecision is the warm pool's decision for one caller (adapters/hostfacts poolConfig, the one decider): Size standbys per
// host of IdleMin idle minutes; From is the source that won (root's policy file, the caller's FROSTLINE_WARM_POOL, or the
// default) and Error why a policy that is there cannot be used ("" when it can).
type PoolDecision struct {
	From    string  `json:"from"`
	Error   string  `json:"error,omitempty"`
	IdleMin float64 `json:"idle_min"`
	Size    int     `json:"size"`
}

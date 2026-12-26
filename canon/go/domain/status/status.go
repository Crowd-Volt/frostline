// Package status builds the native `frostline status` answer from host-owned facts only: the selected session record,
// the supervisor's liveness, the kit's device profiles and the clock. It never reads a guest-writable path; fields that
// need guest evidence (app liveness, frame budget, progress, forwards, caches) are left to validated readers and are
// absent here rather than guessed.
//
// Each rule cites the frostline_commands/status.py or frostline_core.py behaviour it mirrors.
package status

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"math"
	"regexp"
	"slices"
	"strconv"
	"strings"

	"frostline/domain/model"
)

// The kit's constants (frostline_devices.DEFAULT_*, frostline_record.MAX_SECONDS, frostline_core.STATUS_RENDER_MS).
const (
	DefaultID     = "iphone-17"
	DefaultName   = "iPhone 17"
	DefaultScale  = 3
	MaxTakeHostS  = 1200
	abandonAfterS = 600
)

var defaultPoints = Points{402, 874}

// ErrSession means the session record does not have the shape the kit writes.
var ErrSession = errors.New("malformed session record")

// Points is a screen size in points.
type Points [2]int

func validPoints(p []int) (Points, bool) {
	if len(p) != 2 || p[0] < 200 || p[0] > 2000 || p[1] < 200 || p[1] > 3000 {
		return Points{}, false
	}
	return Points{p[0], p[1]}, true
}

// DeviceTypeRecord is session.json's device_type (frostline_devices.profile_summary).
type DeviceTypeRecord struct {
	ID            *string `json:"id"`
	Name          *string `json:"name"`
	Scale         *int    `json:"scale"`
	ProfileSHA256 *string `json:"profile_sha256"`
	Points        []int   `json:"points"`
}

// TimeScale is session.json's time_scale.
type TimeScale struct {
	N *int `json:"n"`
}

// Session is the part of a host session record status reads. Pass-through values stay raw JSON: status reports them as
// the record holds them.
type Session struct {
	SupervisorT *float64                   `json:"supervisor_t"`
	TUp         *float64                   `json:"t_up"`
	ReadyAt     *float64                   `json:"ready_at"`
	ControlDue  *bool                      `json:"control_due"` // a control server is to come (true) or never came (false); nil: an older kit's record
	BoundEnd    *float64                   `json:"bound_end"`
	Variant     *string                    `json:"variant"`
	Unit        *string                    `json:"unit"` // the launch unit the supervisor recorded: its controller's stop record
	DeviceType  *DeviceTypeRecord          `json:"device_type"`
	TimeScale   *TimeScale                 `json:"time_scale"`
	Secrets     map[string]json.RawMessage `json:"secrets"`
	App         map[string]json.RawMessage `json:"app"`
	ID          string                     `json:"id"`
	Run         string                     `json:"run"`
	Device      string                     `json:"device"`
	State       string                     `json:"state"`
	BootID      string                     `json:"boot_id"`
	Prefix      model.GuestPath            `json:"prefix"`
	AppRun      model.GuestPath            `json:"app_run"`
	Frames      model.GuestPath            `json:"frames"`
	Reason      json.RawMessage            `json:"reason"`
	Why         json.RawMessage            `json:"why"`
	FailureKind json.RawMessage            `json:"failure_kind"`
	FailureNext json.RawMessage            `json:"failure_next"`
	FailureHint json.RawMessage            `json:"failure_hint"`
	FailureOr   json.RawMessage            `json:"failure_or"`
	ReadyBy     json.RawMessage            `json:"ready_by"`
	ReadyHold   json.RawMessage            `json:"ready_hold"`
	ControlWhy  json.RawMessage            `json:"control_why"`
	ReadyReason json.RawMessage            `json:"ready_reason"`
	ReadyWaitMS json.RawMessage            `json:"ready_wait_ms"`
	Label       json.RawMessage            `json:"label"`
	DevOverlay  json.RawMessage            `json:"dev_overlay"`
	Boot        json.RawMessage            `json:"boot"`
	Context     json.RawMessage            `json:"context"`
	PID         int                        `json:"supervisor_pid"`
	Ino         uint64                     `json:"supervisor_ino"` // the supervisor's pidfs inode, written with its pid
}

// ParseSession decodes a session record. A field with a type the kit never writes refuses the whole record.
func ParseSession(raw []byte) (*Session, error) {
	var s Session
	if err := json.Unmarshal(raw, &s); err != nil {
		return nil, errors.Join(ErrSession, err)
	}
	if s.ID == "" || s.State == "" || s.PID < 0 {
		return nil, ErrSession
	}
	return &s, nil
}

// Profile is one kit device profile (stack/devices/<id>.json).
type Profile struct {
	ID          string
	Name        string
	SimName     string
	SHA256      string
	Covers      []string
	Pixels      []int
	Points      Points
	ScreenScale int
}

// SortProfiles orders profiles as frostline_devices.load_profiles does: width, height, then id.
func SortProfiles(p []Profile) {
	slices.SortStableFunc(p, func(a, b Profile) int {
		switch {
		case a.Points[0] != b.Points[0]:
			return a.Points[0] - b.Points[0]
		case a.Points[1] != b.Points[1]:
			return a.Points[1] - b.Points[1]
		default:
			return strings.Compare(a.ID, b.ID)
		}
	})
}

var (
	deviceTypeRE  = regexp.MustCompile(`(?:^|\+)devicetype\.([a-z0-9][a-z0-9-]{1,40})(?:$|\+)`)
	screenScaleRE = regexp.MustCompile(`(?:^|\+)screenscale\.([123])(?:$|\+)`)
	dimsRE        = regexp.MustCompile(`^\s*(\d{3,4})\s*[xX×,]\s*(\d{3,4})\s*$`)
	slugRE        = regexp.MustCompile(`[_\s]+`)
	normRE        = regexp.MustCompile(`[\s_-]+`)
)

func norm(s string) string {
	return normRE.ReplaceAllString(strings.ToLower(strings.TrimSpace(s)), " ")
}

// resolveType is frostline_devices.resolve_type: id, then model name, then WxH in points or pixels.
func resolveType(spec string, profiles []Profile) (Profile, bool) {
	raw := strings.TrimSpace(spec)
	if raw == "" {
		return Profile{}, false
	}
	slug := slugRE.ReplaceAllString(strings.ToLower(raw), "-")
	for i := range profiles {
		if strings.EqualFold(profiles[i].ID, slug) || strings.EqualFold(profiles[i].ID, raw) {
			return profiles[i], true
		}
	}
	n := norm(raw)
	for i := range profiles {
		p := &profiles[i]
		for _, name := range append([]string{p.Name, p.SimName}, p.Covers...) {
			if name != "" && norm(name) == n {
				return *p, true
			}
		}
	}
	if m := dimsRE.FindStringSubmatch(raw); m != nil {
		w, _ := strconv.Atoi(m[1])
		h, _ := strconv.Atoi(m[2])
		for i := range profiles {
			p := &profiles[i]
			if (Points{w, h}) == p.Points || len(p.Pixels) == 2 && p.Pixels[0] == w && p.Pixels[1] == h {
				return *p, true
			}
		}
	}
	return Profile{}, false
}

// DeviceType is status's device_type.
type DeviceType struct {
	ProfileSHA256 *string `json:"profile_sha256"`
	ID            string  `json:"id"`
	Name          string  `json:"name"`
	Points        Points  `json:"points"`
	Scale         int     `json:"scale"`
}

// Screen is status's screen.
type Screen struct {
	Points Points `json:"points"`
	Pixels Points `json:"pixels"`
	Scale  int    `json:"scale"`
}

func nonEmpty(p *string) string {
	if p == nil {
		return ""
	}
	return *p
}

// NamedDeviceType is the device type that a launch of this variant was given (--device-type), "" for one that named none.
func NamedDeviceType(variant string) string {
	if m := deviceTypeRE.FindStringSubmatch(variant); m != nil {
		return m[1]
	}
	return ""
}

// SessionDeviceType is frostline_devices.read_run_device on the host-owned record only ({variant, device_type}, as the
// resident status route passes it): no result.json and no display.present, which the guest can write.
func SessionDeviceType(s *Session, profiles []Profile) DeviceType {
	variant := nonEmpty(s.Variant)
	dt := s.DeviceType
	var pts Points
	found := false
	if dt != nil {
		pts, found = validPoints(dt.Points)
	}
	vID := NamedDeviceType(variant)
	var vProf *Profile
	if vID != "" {
		if p, ok := resolveType(vID, profiles); ok {
			vProf = &p
		}
	}
	if !found && vProf != nil {
		pts, found = vProf.Points, true
	}
	if !found {
		pts = defaultPoints
	}
	var prof *Profile
	var dtID string
	if dt != nil {
		dtID = nonEmpty(dt.ID)
	}
	for _, cand := range []string{dtID, vID} {
		if cand == "" {
			continue
		}
		if p, ok := resolveType(cand, profiles); ok {
			prof = &p
			break
		}
	}
	if prof == nil {
		for i := range profiles {
			if profiles[i].Points == pts {
				prof = &profiles[i]
				break
			}
		}
	}
	scale := 0
	if dt != nil && dt.Scale != nil {
		scale = *dt.Scale
	}
	if scale == 0 {
		if m := screenScaleRE.FindStringSubmatch(variant); m != nil {
			scale, _ = strconv.Atoi(m[1])
		}
	}
	if scale == 0 && prof != nil {
		scale = prof.ScreenScale
	}
	if scale == 0 {
		scale = DefaultScale
	}
	out := DeviceType{Points: pts, Scale: scale}
	switch {
	case dtID != "":
		out.ID = dtID
	case prof != nil:
		out.ID = prof.ID
	case vID != "":
		out.ID = vID
	default:
		out.ID = DefaultID
	}
	var dtName, dtSHA string
	if dt != nil {
		dtName, dtSHA = nonEmpty(dt.Name), nonEmpty(dt.ProfileSHA256)
	}
	switch {
	case dtName != "":
		out.Name = dtName
	case prof != nil && prof.Name != "":
		out.Name = prof.Name
	case prof != nil:
		out.Name = prof.ID
	default:
		out.Name = DefaultName
	}
	switch {
	case dtSHA != "":
		out.ProfileSHA256 = &dtSHA
	case prof != nil && prof.SHA256 != "":
		sha := prof.SHA256
		out.ProfileSHA256 = &sha
	}
	return out
}

// Round is Python's round(x, digits) for a float: the exact binary value, ties to even.
func Round(x float64, digits int) float64 {
	if math.IsNaN(x) || math.IsInf(x, 0) {
		return x
	}
	v, err := strconv.ParseFloat(strconv.FormatFloat(x, 'f', digits, 64), 64)
	if err != nil {
		return x
	}
	return v
}

func ended(state string) bool { return state == "ended" || state == "failed" }

// Liveness is what the host knows about the session's supervisor (hostfacts.SupervisorLiveness builds it, with no /proc read).
type Liveness struct {
	// Serving is closed while the supervisor's control server, which answers look and tap, serves; nil for a core that holds no
	// channel to that supervisor, which says nothing against a phone's being ready.
	Serving <-chan struct{}
	BootID  string // the running kernel's boot id ("" when unreadable)
	// Runs: the recorded pid is the task the recorded pidfs inode names, and it has not exited (events.Runs). A pidfs inode
	// stays the same through an execve, so a supervisor parking as the Go worker is alive (#1778), and a reused pid is not it.
	Runs bool
}

// serves says that the supervisor's control server serves now, as far as the core knows.
func (l Liveness) serves() bool {
	select {
	case <-l.Serving:
		return true
	default:
		return false
	}
}

// Supervisor is what a session record says of its supervisor: the fields the liveness rule reads.
type Supervisor struct {
	TUp    *float64 // t_up
	BootID string
	PID    int
}

// Supervisor is the record's supervisor fields.
func (s *Session) Supervisor() Supervisor {
	return Supervisor{TUp: s.TUp, BootID: s.BootID, PID: s.PID}
}

// Alive is frostline_core.supervisor_alive: the same boot, and the recorded supervisor runs (Liveness.Runs).
func (s Supervisor) Alive(l Liveness) bool {
	if s.BootID != "" && l.BootID != "" && s.BootID != l.BootID {
		return false
	}
	return s.PID > 0 && l.Runs
}

// Orphan is why a record that is not ended or failed has no live session behind it (read_session's orphan rule, the core's
// start reconcile): NotOrphaned, or the cause.
type Orphan int

// The orphan causes.
const (
	NotOrphaned Orphan = iota
	PreviousBoot
	SupervisorGone // a supervisor pid whose supervisor is not alive, or no supervisor pid 600 s after up
)

// Why is the text read_session and the core's reconcile give an orphaned record (its `why`).
func (o Orphan) Why() string {
	switch o {
	case NotOrphaned:
		return ""
	case PreviousBoot:
		return "previous boot"
	case SupervisorGone: // the text below
	}
	return "supervisor exited before cleanup"
}

// Orphan judges a record that is not ended or failed: another boot, a supervisor pid whose supervisor is not alive, or no
// supervisor pid 600 s after up.
func (s Supervisor) Orphan(l Liveness, alive bool, now float64) Orphan {
	switch {
	case s.BootID != "" && l.BootID != "" && s.BootID != l.BootID:
		return PreviousBoot
	case s.PID > 0 && !alive, s.PID <= 0 && (s.TUp == nil || now-*s.TUp >= abandonAfterS):
		return SupervisorGone
	}
	return NotOrphaned
}

// SupervisorAlive is frostline_core.supervisor_alive for a status session.
func SupervisorAlive(s *Session, l Liveness) bool { return s.Supervisor().Alive(l) }

// Failure is why a session is failed. Only this package makes one, and never an empty one, so a failed state always carries
// its reason (BUG-up-failed-no-reason: status said failed, reason null, while the app ran).
type Failure struct{ reason json.RawMessage }

// Reason is the failure's reason as status reports it: the record's own value, or a text.
func (f Failure) Reason() json.RawMessage { return f.reason }

// unrecordedFailure is the reason of a record stored as failed that names none.
const unrecordedFailure = "the session record says failed and names no reason"

// Meaningful is true for a reason a person can read: a text that is not blank, or a non-empty value of another kind.
func Meaningful(raw json.RawMessage) bool {
	var text string
	if json.Unmarshal(raw, &text) == nil {
		return strings.TrimSpace(text) != ""
	}
	return truthy(raw)
}

func textFailure(text string) Failure {
	b, _ := json.Marshal(text)
	return Failure{reason: b}
}

// failureOf is the reason a failed record carries: the record's own reason, else its `why` (the orphan verdict the core's
// reconcile wrote), else the orphan verdict just judged, else that the record names none.
func failureOf(s *Session, o Orphan) Failure {
	switch {
	case Meaningful(s.Reason):
		return Failure{reason: s.Reason}
	case Meaningful(s.Why):
		return Failure{reason: s.Why}
	case o != NotOrphaned:
		return textFailure(o.Why())
	}
	return textFailure(unrecordedFailure)
}

// Effective is a record's state as the host sees it: Recorded is read_session's view (an orphaned record reads failed),
// Shown is what status prints (a record whose supervisor is not alive is orphaned). Failure is set whenever either is failed.
type Effective struct {
	Failure  *Failure
	Recorded string
	Shown    string
}

// EffectiveState is read_session's orphan rewrite followed by status's own rule.
func EffectiveState(s *Session, l Liveness, alive bool, now float64) Effective {
	e := Effective{Recorded: s.State}
	orphan := NotOrphaned
	if !ended(e.Recorded) {
		if orphan = s.Supervisor().Orphan(l, alive, now); orphan != NotOrphaned {
			e.Recorded = "failed"
		}
	}
	if alive && e.Recorded == "ready" && s.AnswersSoon(l, now) {
		e.Recorded = "first-ui"
	}
	e.Shown = e.Recorded
	if !alive && !ended(e.Recorded) {
		e.Shown = "orphaned"
	}
	if e.Recorded == "failed" {
		f := failureOf(s, orphan)
		e.Failure = &f
	}
	return e
}

// ControlGraceS is how long after ready a control server may still be on its way. MEASURED on an arm64 Linux machine with 4
// processors: 0.30 to 0.93 s.
const ControlGraceS = 15.0

// Unanswered says that nothing answers look and tap on a phone whose record promises a server that does.
func (s *Session) Unanswered(l Liveness) bool {
	return s.ControlDue != nil && !l.serves() && (l.Serving != nil || !*s.ControlDue)
}

// AnswersSoon says that the app stands and the server that answers look and tap is still on its way: not ready yet.
func (s *Session) AnswersSoon(l Liveness, now float64) bool {
	return s.Unanswered(l) && *s.ControlDue && s.ReadyAt != nil && now-*s.ReadyAt < ControlGraceS
}

// truthy is Python truthiness for a JSON value.
func truthy(raw json.RawMessage) bool {
	t := bytes.TrimSpace(raw)
	if len(t) == 0 {
		return false
	}
	switch string(t) {
	case "null", "false", `""`, "[]", "{}":
		return false
	}
	if f, err := strconv.ParseFloat(string(t), 64); err == nil {
		return f != 0
	}
	if t[0] == '{' {
		var m map[string]json.RawMessage
		return json.Unmarshal(t, &m) != nil || len(m) > 0
	}
	if t[0] == '[' {
		var a []json.RawMessage
		return json.Unmarshal(t, &a) != nil || len(a) > 0
	}
	return true
}

func present(raw json.RawMessage) bool {
	t := bytes.TrimSpace(raw)
	return len(t) > 0 && string(t) != "null"
}

func orNull(raw json.RawMessage) json.RawMessage {
	if len(bytes.TrimSpace(raw)) == 0 {
		return json.RawMessage("null")
	}
	return raw
}

// TimeScaleN is frostline_core.session_time_scale.
func TimeScaleN(s *Session, recordedState string) int {
	if s == nil || s.TimeScale == nil || s.TimeScale.N == nil || ended(recordedState) {
		return 1
	}
	if n := *s.TimeScale.N; n > 1 {
		return n
	}
	return 1
}

// FrameMB is limits.take.frame_mb.
type FrameMB struct {
	Presented float64 `json:"presented"`
	Native2x  float64 `json:"native_2x"`
	Native3x  float64 `json:"native_3x"`
}

// RenderMS is limits.take.render_ms_typical (frostline_core.STATUS_RENDER_MS).
type RenderMS struct {
	Presented int `json:"presented"`
	Native2x  int `json:"native_2x"`
	Native3x  int `json:"native_3x"`
}

// Take is limits.take.
type Take struct {
	MaxMBDefault string   `json:"max_mb_default"`
	FrameMB      FrameMB  `json:"frame_mb"`
	RenderMS     RenderMS `json:"render_ms_typical"`
	MaxHostS     int      `json:"max_host_s"`
	MaxAppS      float64  `json:"max_app_s"`
}

// TimeLeft is limits.time_left.
type TimeLeft struct {
	HostS float64 `json:"host_s"`
	AppS  float64 `json:"app_s"`
}

// Limits is what a take and the session can still do (status limits), with the geometry status already resolved.
type Limits struct {
	Kit       *string   `json:"kit"`
	TimeLeft  *TimeLeft `json:"time_left,omitempty"`
	Take      Take      `json:"take"`
	TimeScale int       `json:"time_scale"`
}

// Limit computes Limits for a session and its screen points. A nil session is the no-session form.
func Limit(s *Session, recordedState string, pts Points, kit *string, now float64) Limits {
	n := TimeScaleN(s, recordedState)
	px := float64(pts[0] * pts[1] * 4)
	out := Limits{
		Take: Take{MaxHostS: MaxTakeHostS, MaxAppS: Round(MaxTakeHostS/float64(n), 1),
			MaxMBDefault: "duration × frame rate × frame size, with 2 GB free disk reserved",
			FrameMB:      FrameMB{Presented: Round(px/1e6, 2), Native2x: Round(px*4/1e6, 1), Native3x: Round(px*9/1e6, 1)},
			RenderMS:     RenderMS{Presented: 5, Native2x: 27, Native3x: 43}},
		TimeScale: n, Kit: kit,
	}
	if s != nil && s.BoundEnd != nil && *s.BoundEnd != 0 && !ended(recordedState) {
		left := math.Max(0, *s.BoundEnd-now)
		out.TimeLeft = &TimeLeft{HostS: Round(left, 1), AppS: Round(left/float64(n), 1)}
	}
	return out
}

// Shutdown is status's shutdown_resources when the host cannot inspect the runtime: it never claims cleanup.
type Shutdown struct {
	RuntimeStopped *bool    `json:"runtime_stopped"`
	PrivateMounts  string   `json:"private_mounts"`
	Retained       []string `json:"retained_shared_caches"`
	Errors         []string `json:"errors"`
	Verified       bool     `json:"cleanup_verified"`
}

func unobserved(reason string) Shutdown {
	return Shutdown{PrivateMounts: "unknown", Retained: []string{}, Errors: []string{reason}}
}

// App is status's app: the session's app record, reduced to the reported keys.
type App struct {
	Display       json.RawMessage `json:"display"`
	Source        json.RawMessage `json:"source"`
	Dir           json.RawMessage `json:"dir"`
	BundleID      json.RawMessage `json:"bundle_id"`
	ReceiptSHA256 json.RawMessage `json:"receipt_sha256"`
	Executable    json.RawMessage `json:"executable"`
}

// Result is the native status answer. Pointer and omitempty fields are the keys status.py adds only in some states.
type Result struct {
	RemainingApp *float64                   `json:"remaining_app_s,omitempty"`
	UptimeS      *float64                   `json:"uptime_s,omitempty"`
	Secrets      map[string]json.RawMessage `json:"secrets,omitempty"`
	Shutdown     *Shutdown                  `json:"shutdown_resources,omitempty"`
	Alive        *bool                      `json:"supervisor_alive,omitempty"`
	UpS          *float64                   `json:"up_s,omitempty"`
	Run          *string                    `json:"run,omitempty"`
	LimitsHit    *int                       `json:"limits_hit,omitempty"`
	DeviceType   *DeviceType                `json:"device_type,omitempty"`
	Screen       *Screen                    `json:"screen,omitempty"`
	Limits       *Limits                    `json:"limits,omitempty"`
	RemainNote   string                     `json:"remaining_note,omitempty"`
	State        string                     `json:"state"`
	Profile      string                     `json:"profile,omitempty"`
	Navigation   string                     `json:"navigation,omitempty"` // InstantNavigation, only on such a device
	Device       string                     `json:"device,omitempty"`
	Session      json.RawMessage            `json:"session,omitempty"`
	Variant      json.RawMessage            `json:"variant,omitempty"`
	RemainingS   json.RawMessage            `json:"remaining_s,omitempty"`
	ReadyBy      json.RawMessage            `json:"ready_by,omitempty"`
	DevOverlay   json.RawMessage            `json:"dev_overlay,omitempty"`
	Reason       json.RawMessage            `json:"reason,omitempty"`
	FailureKind  json.RawMessage            `json:"failure_kind,omitempty"`
	Next         json.RawMessage            `json:"next,omitempty"`
	Hint         json.RawMessage            `json:"hint,omitempty"`
	Or           json.RawMessage            `json:"or,omitempty"`
	ReadyWaitMS  json.RawMessage            `json:"ready_wait_ms,omitempty"`
	Boot         json.RawMessage            `json:"boot,omitempty"`
	Context      json.RawMessage            `json:"context,omitempty"`
	ReadyHold    json.RawMessage            `json:"ready_hold,omitempty"`
	App          json.RawMessage            `json:"app,omitempty"`
	Dev          json.RawMessage            `json:"dev,omitempty"`
	Label        json.RawMessage            `json:"label,omitempty"`
	LimitsNote   json.RawMessage            `json:"limits_note,omitempty"`
	ReadyReason  json.RawMessage            `json:"ready_reason,omitempty"`
	LimitsPart   bool                       `json:"limits_partial,omitempty"`
	LimitsGuest  bool                       `json:"limits_guest_partial,omitempty"`
	OK           bool                       `json:"ok"`
}

// InstantNavigation is what every answer about a device started with `up --instant-navigation` says under "navigation", so nobody
// takes its pushes for real motion; capture.py writes the same words into a take's summary.json (test_instant_navigation).
const InstantNavigation = "instant: pushes, pops and zooms land at once (up --instant-navigation), which is not the motion a phone shows"

// Navigation is InstantNavigation for such a device's variant, else "".
func Navigation(variant string) string {
	if slices.Contains(strings.Split(variant, "+"), "instantnav") {
		return InstantNavigation
	}
	return ""
}

// Unclaimed is the answer for a member's unclaimed, non-default device (status.py's early return).
func Unclaimed(kit *string, now float64) Result {
	l := Limit(nil, "", defaultPoints, kit, now)
	return Result{OK: true, State: "none", Limits: &l}
}

// NoSession is the answer when the device has no session record. Host caches, background jobs and raw-take orphans
// are reported by their own readers.
func NoSession(kit *string, now float64) Result {
	l := Limit(nil, "", defaultPoints, kit, now)
	sh := unobserved("no-session")
	return Result{OK: true, State: "none", Limits: &l, Shutdown: &sh, Session: json.RawMessage("null")}
}

// RunLimits is what status reports of the bounds the run hit (frostline_runs.run_limits through the limits package):
// the number of limits hit, and their lines when the run has any limit entry.
type RunLimits struct {
	Note         *string
	Hits         int
	Present      bool
	Partial      bool // the read stopped before the end of one of the run's own logs or its folder: limits_partial
	GuestPartial bool // the same for the guest's logs and folders: limits_guest_partial (REVIEW-1595 N11)
}

// Inputs are the host facts for one session.
type Inputs struct {
	Limits   *RunLimits // nil: the run's logs could not be read, and status reports neither key
	Session  *Session
	Kit      *string
	Device   string
	Profiles []Profile
	Liveness Liveness
	Now      float64
}

func f64(v float64) *float64 { return &v }

// Build is status.py's answer for a session, restricted to host-owned facts.
func Build(in *Inputs) Result {
	s := in.Session
	alive := SupervisorAlive(s, in.Liveness)
	eff := EffectiveState(s, in.Liveness, alive, in.Now)
	recorded, shown := eff.Recorded, eff.Shown
	run := s.Run
	id, _ := json.Marshal(s.ID)
	variant := json.RawMessage("null")
	if s.Variant != nil {
		variant, _ = json.Marshal(*s.Variant)
	}
	profile := "warm"
	if slices.Contains(strings.Split(nonEmpty(s.Variant), "+"), "lean") {
		profile = "lean"
	}
	out := Result{OK: true, Session: id, State: shown, Run: &run, Variant: variant, Profile: profile, Navigation: Navigation(nonEmpty(s.Variant)), Alive: &alive,
		Reason: orNull(s.Reason), ReadyBy: orNull(s.ReadyBy), Device: in.Device, Label: json.RawMessage("null")}
	if eff.Failure != nil { // a failed answer always says why
		out.Reason = eff.Failure.Reason()
	}
	if alive && !ended(recorded) && recorded != "orphaned" {
		var label string
		if json.Unmarshal(s.Label, &label) == nil && present(s.Label) {
			out.Label = s.Label
		}
	}
	if s.State == "failed" && truthy(s.FailureKind) { // what the launch's failure was and what to do (the lab 9 run of #2297: refused)
		out.FailureKind = s.FailureKind
		for from, to := range map[*json.RawMessage]*json.RawMessage{&s.FailureNext: &out.Next, &s.FailureHint: &out.Hint, &s.FailureOr: &out.Or} {
			if truthy(*from) {
				*to = *from
			}
		}
	}
	if truthy(s.ReadyHold) {
		out.ReadyHold = s.ReadyHold
	}
	if truthy(s.ReadyReason) && (truthy(s.ReadyHold) || present(s.ReadyWaitMS)) {
		out.ReadyReason = s.ReadyReason
	}
	if present(s.ReadyWaitMS) {
		out.ReadyWaitMS = s.ReadyWaitMS
	}
	dt := SessionDeviceType(s, in.Profiles)
	out.DeviceType = &dt
	out.Screen = &Screen{Points: dt.Points, Scale: dt.Scale, Pixels: Points{dt.Points[0] * dt.Scale, dt.Points[1] * dt.Scale}}
	if truthy(s.DevOverlay) {
		out.DevOverlay = s.DevOverlay
	}
	l := Limit(s, recorded, dt.Points, in.Kit, in.Now)
	out.Limits = &l
	if s.ReadyAt != nil && *s.ReadyAt != 0 {
		out.UptimeS = f64(Round(in.Now-*s.ReadyAt, 1))
		out.RemainingS = json.RawMessage("null")
		if s.BoundEnd != nil && *s.BoundEnd != 0 {
			left := Round(*s.BoundEnd-in.Now, 1)
			out.RemainingS, _ = json.Marshal(left)
			if n := TimeScaleN(s, recorded); n > 1 {
				out.RemainingApp = f64(Round(left/float64(n), 1))
				out.RemainNote = "remaining_s is host time; the app clock (time scale " + strconv.Itoa(n) + ") has remaining_app_s left"
			}
		}
		if s.TUp != nil {
			out.UpS = f64(Round(*s.ReadyAt-*s.TUp, 1))
		}
	}
	sh := unobserved("inspection-unavailable")
	out.Shutdown = &sh
	out.Boot, out.Context = orNull(s.Boot), orNull(s.Context)
	if len(s.Secrets) > 0 {
		out.Secrets = map[string]json.RawMessage{}
		for k, v := range s.Secrets {
			if k != "file" {
				out.Secrets[k] = v
			}
		}
	}
	out.App = json.RawMessage("null")
	if len(s.App) > 0 {
		out.App, _ = json.Marshal(App{Display: orNull(s.App["display"]), Source: orNull(s.App["source"]), Dir: orNull(s.App["dir"]),
			BundleID: orNull(s.App["bundle_id"]), ReceiptSHA256: orNull(s.App["receipt_sha256"]), Executable: orNull(s.App["executable"])})
	}
	if s.Prefix.IsZero() {
		out.Dev = json.RawMessage("null")
	}
	if l := in.Limits; l != nil { // status.py: limits_hit always; limits_note only when the run has a limit entry
		hits := l.Hits
		out.LimitsHit, out.LimitsPart, out.LimitsGuest = &hits, l.Partial, l.GuestPartial
		if l.Present {
			out.LimitsNote = json.RawMessage("null")
			if l.Note != nil {
				out.LimitsNote, _ = json.Marshal(*l.Note)
			}
		}
	}
	return out
}

type profileFile struct {
	ID       *string `json:"id"`
	Name     *string `json:"name"`
	Identity *struct {
		SimName *string `json:"simulator_device_name"`
	} `json:"identity"`
	Screen *struct {
		Scale  *float64 `json:"scale"`
		Points []int    `json:"points"`
		Pixels []int    `json:"pixels"`
	} `json:"screen"`
	Covers []json.RawMessage `json:"covers"`
}

// ParseProfile reads one kit device profile as frostline_devices.load_profiles does: a profile without an id or valid
// screen points is skipped (ok false).
func ParseProfile(raw []byte) (Profile, bool) {
	var f profileFile
	if json.Unmarshal(raw, &f) != nil || f.ID == nil || f.Screen == nil {
		return Profile{}, false
	}
	pts, ok := validPoints(f.Screen.Points)
	if !ok {
		return Profile{}, false
	}
	sum := sha256.Sum256(raw)
	p := Profile{ID: *f.ID, Name: nonEmpty(f.Name), Points: pts, Pixels: f.Screen.Pixels, SHA256: hex.EncodeToString(sum[:])}
	if f.Screen.Scale != nil {
		p.ScreenScale = int(*f.Screen.Scale)
	}
	if f.Identity != nil {
		p.SimName = nonEmpty(f.Identity.SimName)
	}
	for _, c := range f.Covers {
		var cover struct {
			Model string `json:"model"`
		}
		if json.Unmarshal(c, &cover) == nil && cover.Model != "" {
			p.Covers = append(p.Covers, cover.Model)
		}
	}
	return p, true
}

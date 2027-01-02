package hostfacts

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"frostline/adapters/ctrl"
	"frostline/adapters/frames"
	"frostline/domain/model"
	"frostline/internal/strictjson"
)

// SessionID identifies the host runner session, which may differ from the CLI device name.
type SessionID string

// ControlSession is the host-owned part of a running session record.
type ControlSession struct {
	Frames model.GuestPath // the device's frames folder: guest-writable, opened only by adapters/guest
	// AppDir and AppName locate the installed app bundle's Info.plist; FixtureRoutes is the raw JSON list the
	// session record advertises. All are comparable, so a ControlSession is (a GuestPath holds a unique handle).
	AppDir model.GuestPath // the installed bundle: member-authored bytes, read only through adapters/guest
	// AppExit is the supervisor's record of an app exit (the session's app_exit, as written), and RunShPID the runner's process:
	// both are what ReadAppExit needs to say the app is gone.
	AppExit string
	ID      SessionID
	Run     string
	AppName string
	// BundleID and Variant are what the session record says of the app: its bundle id and its variant ("webkit", "webkit+x").
	BundleID      string
	Variant       string
	FixtureRoutes string
	// UnderTest is the app under a UI test ("Target.app/Target"), from the host's record of the launch, or "" (undertest_linux.go).
	UnderTest string
	// DeviceType is the id of the device profile the session runs (iphone-17-pro-max), the session record's device_type.id.
	DeviceType string
	// Prefix is the device's prefix as the session record names it (a path in the device's own mount namespace): the live
	// app home is Prefix/Users/runner there. A fork reads it; nothing else does.
	Prefix model.GuestPath
	// Unit is the systemd unit the app's launch runs in, as the supervisor recorded it before it spawned the launch (the record's
	// unit, a name without .service): the core's own word, never a file of the run that the device can write.
	Unit  string
	Owner model.Owner
	// Launch is the name of the app's launch run, which names the launch's host-owned control folder.
	Launch LaunchName
	// Lineage is the record's continues_sessions, comma-joined (an id is [0-9A-Za-z.-]+): the launches this one took the place
	// of. open-url's switch to Safari carries it on, so a stop that names any of them stops Safari.
	Lineage  string
	Endpoint ControlEndpoint
	Geometry model.Geometry
	// Screens are the two screens (width, height in points) of a phone that folds; all 0 on every other device. Geometry is the lit one's.
	Screens   [2][2]int64
	RunShPID  int64
	TimeScale model.TimeScale
	AppScale  uint8
	// NoWindow: the app of this start had opened no window of its own when it was called ready (the record's ready_by).
	NoWindow bool
}

// ErrNoControlSession means the host does not have a ready session for the requested device.
var ErrNoControlSession = errors.New("no ready device control session")

// RelaunchError reports a session whose host record is in the relaunching phase. It matches ErrNoControlSession, so
// a caller that only needs "not ready" keeps working, and a caller that can say more asks for the type.
//
// The relaunch command marks the record relaunching and, when it ends without finishing the relaunch (its caller's
// deadline, a runner that never started the app), writes `relaunch_abandoned` into the record. Abandoned is true then:
// nothing will clear the state, the resident worker refuses control calls, and running `frostline relaunch` again (or
// `down`) is the way on. A record without that field is a relaunch that is still running.
type RelaunchError struct {
	// Started is when the relaunch began, or the zero time if the record does not say.
	Started   time.Time
	Abandoned bool
}

func (e *RelaunchError) Error() string {
	age := ""
	if !e.Started.IsZero() {
		age = fmt.Sprintf(" (started %s ago)", time.Since(e.Started).Round(time.Second))
	}
	if e.Abandoned {
		return "device relaunch was abandoned" + age
	}
	return "device is relaunching" + age
}

// Is lets a relaunching session match ErrNoControlSession.
func (e *RelaunchError) Is(target error) bool { return target == ErrNoControlSession }

// ReadControlSession resolves a named host record, or the solo record for an empty device. Its owner is the run's owner in
// owners (the ownership store), never a value in the record: device code can read the state tree.
func ReadControlSession(ctx context.Context, state string, uid uint32, device model.DeviceID, book StateBook) (ControlSession, error) {
	data, err := sessionRecord(ctx, book, device)
	if err != nil {
		return ControlSession{}, err
	}
	session, err := decodeControlSession(state, uid, data)
	if err != nil {
		return ControlSession{}, err
	}
	if err := withRunOwner(ctx, state, &session, book); err != nil {
		return ControlSession{}, err
	}
	withLitScreen(ctx, state, &session)
	return session, nil
}

// withLitScreen sets the size of the screen that is lit on a phone with two (`device posture` lights the other one while the app runs).
// The record names both, and the display says beside each picture which one it is of. The device can write that, so any other size is
// not believed; then, and before the first picture, it is the screen the phone was started with. A phone with one screen is not asked.
func withLitScreen(ctx context.Context, state string, session *ControlSession) {
	if session.Screens == ([2][2]int64{}) {
		return
	}
	dir, err := OpenFrames(ctx, state, session.Endpoint.UID, session)
	if err != nil {
		return
	}
	defer func() { _ = dir.Close() }()
	if width, height, err := frames.ReadScreen(ctx, dir); err == nil && slices.Contains(session.Screens[:], [2]int64{width, height}) {
		session.Geometry.Width, session.Geometry.Height = width, height
	}
}

// SameScreen says that two reads of a session's record found the same screen lit.
func (s *ControlSession) SameScreen(other *ControlSession) bool {
	return s.Geometry.Width == other.Geometry.Width && s.Geometry.Height == other.Geometry.Height
}

// SameHost says that a tap planned from the other read may be sent by this one: the same display host, run and lit screen.
func (s *ControlSession) SameHost(other *ControlSession) bool {
	return s.Endpoint == other.Endpoint && s.Owner == other.Owner && s.Frames == other.Frames && s.Run == other.Run && s.SameScreen(other)
}

// sessionRecord returns the bytes of the session store's record for device (the solo record when it is "" or "solo", as status
// reads it). The record is never read from a file in the state tree: device code can read that tree. ErrNoControlSession means
// there is none.
func sessionRecord(ctx context.Context, book SessionBook, device model.DeviceID) ([]byte, error) {
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("read session: %w", err)
	}
	if device != "" && !deviceRE.MatchString(string(device)) {
		return nil, &model.InvalidValue{Field: "control device name"}
	}
	key := storeKey(string(device))
	if book == nil {
		return nil, ErrNoSessionBook
	}
	data, found, err := book.SessionDoc(ctx, key)
	if err != nil {
		return nil, fmt.Errorf("read host session: %w", err)
	}
	if !found {
		return nil, ErrNoControlSession
	}
	return data, nil
}

// SessionFacts reads what the control server of session id goes by in its record, from the store and at the moment it is asked.
// Without it the server asks the core for the same record: a connection, a check of who asks and a log line for every request.
// The server gets none when the record cannot be read or is another session's (a swap moved this one's): it asks then, by its id.
func SessionFacts(book SessionBook, device model.DeviceID, id SessionID) ctrl.Facts {
	return func(ctx context.Context) json.RawMessage {
		data, err := sessionRecord(ctx, book, device)
		if err != nil {
			return nil
		}
		var record struct {
			ID         SessionID       `json:"id"`
			State      string          `json:"state"`
			Run        string          `json:"run,omitempty"`
			Up         json.RawMessage `json:"t_up,omitempty"`
			Generation json.RawMessage `json:"generation,omitempty"`
			Context    json.RawMessage `json:"context,omitempty"`
		}
		if json.Unmarshal(data, &record) != nil || record.ID != id {
			return nil
		}
		facts, err := json.Marshal(record)
		if err != nil {
			return nil
		}
		return facts
	}
}

// Client is the pool's connection to the session's control server, and what the store says of the session with each request.
func (s *ControlSession) Client(pool *ctrl.Pool[ControlEndpoint], book SessionBook, device model.DeviceID) ctrl.Client {
	client := pool.Client(device, s.Endpoint, s.Endpoint.Dial)
	client.Facts = SessionFacts(book, device, s.ID)
	return client
}

// withRunOwner sets the session's owner from the ownership store: the owner of the run the record names. A record with no
// run under STATE/runs (a single-user lab session) has none.
func withRunOwner(ctx context.Context, state string, session *ControlSession, owners OwnerBook) error {
	run := filepath.Base(session.Run)
	if session.Run == "" || session.Run != filepath.Join(state, "runs", run) {
		return nil
	}
	if owners == nil {
		return ErrNoOwnerBook
	}
	owner, found, err := owners.RunOwner(ctx, run)
	if err != nil {
		return fmt.Errorf("owner of run %s: %w", run, err)
	}
	if found {
		session.Owner = model.Owner(owner)
	}
	return nil
}

func decodeControlSession(state string, uid uint32, data []byte) (ControlSession, error) {
	var session struct { //nolint:govet // read order
		ID     string          `json:"id"`
		Boot   string          `json:"boot_id"`
		Phase  string          `json:"state"`
		Frames model.GuestPath `json:"frames"`
		Run    string          `json:"run"`
		Prefix model.GuestPath `json:"prefix"`
		Unit   string          `json:"unit"`
		Launch LaunchName      `json:"app_run"`
		App    struct {
			Dir      model.GuestPath `json:"dir"`
			Name     string          `json:"app_name"`
			BundleID string          `json:"bundle_id"`
			// UnderTest is the app a UI test tests; the session's own app is then the test's runner
			UnderTest struct {
				Name       string `json:"app_name"`
				Executable string `json:"executable"`
			} `json:"under_test"`
		} `json:"app"`
		Variant       string          `json:"variant"`
		Lineage       json.RawMessage `json:"continues_sessions"`
		FixtureRoutes json.RawMessage `json:"fixture_routes"`
		AppExit       json.RawMessage `json:"app_exit"`
		ReadyBy       string          `json:"ready_by"`
		RunShPID      json.RawMessage `json:"runsh_pid"`
		Abandoned     json.RawMessage `json:"relaunch_abandoned"`
		RelaunchStart json.RawMessage `json:"relaunch_t0"`
		Up            json.RawMessage `json:"t_up"`
		PID           SupervisorPID   `json:"supervisor_pid"`
		Ino           uint64          `json:"supervisor_ino"`
		Device        struct {
			ID      string      `json:"id"`
			Points  [2]int64    `json:"points"`
			Screens [2][2]int64 `json:"screens"`
			Scale   uint8       `json:"scale"`
		} `json:"device_type"`
		TimeScale struct {
			N model.TimeScale `json:"n"`
		} `json:"time_scale"`
	}
	if err := strictjson.Validate(data); err != nil {
		return ControlSession{}, fmt.Errorf("validate host session: %w", err)
	}
	if err := json.Unmarshal(data, &session); err != nil {
		return ControlSession{}, fmt.Errorf("decode host session: %w", err)
	}
	if session.Phase == "relaunching" {
		failure := &RelaunchError{Abandoned: bytes.HasPrefix(bytes.TrimSpace(session.Abandoned), []byte("{"))}
		// The start time is advice for the message: a value that is not a plausible Unix time in seconds (a string, a
		// negative number, anything after the year 2096) is left out and never fails the classification.
		var started float64
		if json.Unmarshal(session.RelaunchStart, &started) == nil && started > 0 && started < 4e9 {
			whole, fraction := math.Modf(started)
			failure.Started = time.Unix(int64(whole), int64(fraction*1e9))
		}
		return ControlSession{}, failure
	}
	if session.Phase != "ready" || session.ID == "" || session.PID <= 0 || session.Boot == "" {
		return ControlSession{}, ErrNoControlSession
	}
	var uptime float64
	if json.Unmarshal(session.Up, &uptime) != nil || uptime <= 0 {
		return ControlSession{}, ErrControlPeer
	}
	key, err := json.Marshal([]json.RawMessage{
		quoted(session.ID), quoted(session.Boot), bytes.TrimSpace(session.Up),
		json.RawMessage(fmt.Sprint(session.PID)),
	})
	if err != nil {
		return ControlSession{}, fmt.Errorf("encode control session key: %w", err)
	}
	geometry := model.Geometry{Width: session.Device.Points[0], Height: session.Device.Points[1], Orientation: model.Portrait}
	if geometry.Width == 0 && geometry.Height == 0 {
		geometry.Width, geometry.Height = 402, 874
	}
	if err := geometry.Validate(); err != nil {
		return ControlSession{}, fmt.Errorf("device dimensions: %w", err)
	}
	scale := max(1, session.TimeScale.N)
	if !scale.Valid() {
		return ControlSession{}, &model.InvalidValue{Field: "session time scale"}
	}
	appScale := session.Device.Scale
	if appScale < 1 || appScale > 3 {
		appScale = 3
	}
	var runSh int64
	if json.Unmarshal(session.RunShPID, &runSh) != nil {
		runSh = 0 // a record that is not a number names no runner
	}
	appExit := string(bytes.TrimSpace(session.AppExit))
	if !strings.HasPrefix(appExit, "{") {
		appExit = ""
	}
	return ControlSession{ID: SessionID(session.ID), AppScale: appScale, NoWindow: session.ReadyBy == "no-window", AppExit: appExit, RunShPID: runSh, Frames: session.Frames, Run: session.Run, Prefix: session.Prefix, Unit: session.Unit, Launch: session.Launch, Lineage: lineageOf(session.Lineage), AppDir: session.App.Dir, AppName: session.App.Name, BundleID: session.App.BundleID, UnderTest: underTest(session.App.UnderTest.Name, session.App.UnderTest.Executable), Variant: session.Variant,
		FixtureRoutes: string(bytes.TrimSpace(session.FixtureRoutes)), Geometry: geometry, Screens: session.Device.Screens, TimeScale: scale, DeviceType: session.Device.ID,
		Endpoint: ControlEndpoint{Root: state, Key: ctrl.SessionKey(key), UID: uid, PID: session.PID, Ino: session.Ino}}, nil
}

// lineageOf is a record's continues_sessions comma-joined: a value that is not a list of ids names nothing and never refuses
// the session (a tap on a live device must not depend on it).
func lineageOf(raw json.RawMessage) string {
	var ids []string
	if json.Unmarshal(raw, &ids) != nil || slices.ContainsFunc(ids, func(id string) bool { return id == "" || strings.Contains(id, ",") }) {
		return ""
	}
	return strings.Join(ids, ",")
}

func quoted(s string) json.RawMessage {
	out, _ := json.Marshal(s)
	return out
}

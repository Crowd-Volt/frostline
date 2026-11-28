package hostfacts

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"syscall"
	"time"

	"frostline/adapters/ctrl"
	"frostline/domain/model"
	"frostline/internal/strictjson"
)

// SessionID identifies the host runner session, which may differ from the CLI device name.
type SessionID string

// ControlSession is the host-owned part of a running session record.
type ControlSession struct {
	ID     SessionID
	Frames model.GuestPath // the device's frames folder: guest-writable, opened only by adapters/guest
	Run    string
	// Launch is the name of the app's launch run, which names the launch's host-owned control folder.
	Launch LaunchName
	// AppDir and AppName locate the installed app bundle's Info.plist; FixtureRoutes is the raw JSON list the
	// session record advertises. All are comparable, so a ControlSession is (a GuestPath holds a unique handle).
	AppDir        model.GuestPath // the installed bundle: member-authored bytes, read only through adapters/guest
	AppName       string
	FixtureRoutes string
	Owner         model.Owner
	Endpoint      ControlEndpoint
	Geometry      model.Geometry
	TimeScale     model.TimeScale
	AppScale      uint8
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
func ReadControlSession(ctx context.Context, state string, uid uint32, device model.DeviceID, owners OwnerBook) (ControlSession, error) {
	data, err := readSessionRecord(ctx, state, uid, device)
	if err != nil {
		return ControlSession{}, err
	}
	session, err := decodeControlSession(state, uid, data)
	if err != nil {
		return ControlSession{}, err
	}
	if err := withRunOwner(ctx, state, &session, owners); err != nil {
		return ControlSession{}, err
	}
	return session, nil
}

// readSessionRecord returns the bytes of the host's session record for device (the solo record when it is empty): a regular
// file of the service user that others cannot write, never a link. ErrNoControlSession means there is none.
func readSessionRecord(ctx context.Context, state string, uid uint32, device model.DeviceID) ([]byte, error) {
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("read session: %w", err)
	}
	name := "session.json"
	if device != "" {
		if !deviceRE.MatchString(string(device)) {
			return nil, &model.InvalidValue{Field: "control device name"}
		}
		name = filepath.Join("devices", string(device), "session.json")
	}
	root, err := os.OpenRoot(state)
	if err != nil {
		return nil, fmt.Errorf("open host state: %w", err)
	}
	defer func() { _ = root.Close() }()
	file, err := root.OpenFile(filepath.Join("frostline-agent", name), os.O_RDONLY|syscall.O_NONBLOCK|syscall.O_NOFOLLOW, 0)
	if errors.Is(err, os.ErrNotExist) {
		return nil, ErrNoControlSession
	}
	if err != nil {
		return nil, fmt.Errorf("open host session: %w", err)
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil {
		return nil, fmt.Errorf("inspect host session: %w", err)
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok || !info.Mode().IsRegular() || stat.Uid != uid || info.Mode().Perm()&0o002 != 0 ||
		(info.Mode().Perm()&0o020 != 0 && int64(stat.Gid) != int64(os.Getegid())) {
		return nil, ErrControlPeer
	}
	const maxSessionBytes = 1 << 20
	data, err := io.ReadAll(io.LimitReader(file, maxSessionBytes+1))
	if err != nil {
		return nil, fmt.Errorf("read host session: %w", err)
	}
	if len(data) > maxSessionBytes {
		return nil, ErrControlPeer
	}
	return data, nil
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
	var session struct {
		ID     string          `json:"id"`
		Boot   string          `json:"boot_id"`
		Phase  string          `json:"state"`
		Frames model.GuestPath `json:"frames"`
		Run    string          `json:"run"`
		Launch LaunchName      `json:"app_run"`
		App    struct {
			Dir  model.GuestPath `json:"dir"`
			Name string          `json:"app_name"`
		} `json:"app"`
		FixtureRoutes json.RawMessage `json:"fixture_routes"`
		Abandoned     json.RawMessage `json:"relaunch_abandoned"`
		RelaunchStart json.RawMessage `json:"relaunch_t0"`
		Up            json.RawMessage `json:"t_up"`
		PID           SupervisorPID   `json:"supervisor_pid"`
		Device        struct {
			Points [2]int64 `json:"points"`
			Scale  uint8    `json:"scale"`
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
	return ControlSession{ID: SessionID(session.ID), AppScale: appScale, Frames: session.Frames, Run: session.Run, Launch: session.Launch, AppDir: session.App.Dir, AppName: session.App.Name,
		FixtureRoutes: string(bytes.TrimSpace(session.FixtureRoutes)), Geometry: geometry, TimeScale: scale,
		Endpoint: ControlEndpoint{Root: state, Key: ctrl.SessionKey(key), UID: uid, PID: session.PID}}, nil
}

func quoted(s string) json.RawMessage {
	out, _ := json.Marshal(s)
	return out
}

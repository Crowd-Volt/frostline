package hostfacts

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"syscall"

	"frostline/adapters/ctrl"
	"frostline/domain/model"
	"frostline/internal/strictjson"
)

// SessionID identifies the host runner session, which may differ from the CLI device name.
type SessionID string

// ControlSession is the host-owned part of a running session record.
type ControlSession struct {
	ID     SessionID
	Frames string
	Run    string
	// AppDir and AppName locate the installed app bundle's Info.plist; FixtureRoutes is the raw JSON list the
	// session record advertises. They are text so that a ControlSession stays comparable.
	AppDir        string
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

// ReadControlSession resolves a named host record, or the solo record for an empty device.
func ReadControlSession(ctx context.Context, state string, uid uint32, device model.DeviceID) (ControlSession, error) {
	if err := ctx.Err(); err != nil {
		return ControlSession{}, fmt.Errorf("read session: %w", err)
	}
	name := "session.json"
	if device != "" {
		if !deviceRE.MatchString(string(device)) {
			return ControlSession{}, &model.InvalidValue{Field: "control device name"}
		}
		name = filepath.Join("devices", string(device), "session.json")
	}
	root, err := os.OpenRoot(state)
	if err != nil {
		return ControlSession{}, fmt.Errorf("open host state: %w", err)
	}
	defer func() { _ = root.Close() }()
	file, err := root.OpenFile(filepath.Join("frostline-agent", name), os.O_RDONLY|syscall.O_NONBLOCK|syscall.O_NOFOLLOW, 0)
	if errors.Is(err, os.ErrNotExist) {
		return ControlSession{}, ErrNoControlSession
	}
	if err != nil {
		return ControlSession{}, fmt.Errorf("open host session: %w", err)
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil {
		return ControlSession{}, fmt.Errorf("inspect host session: %w", err)
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok || !info.Mode().IsRegular() || stat.Uid != uid || info.Mode().Perm()&0o002 != 0 ||
		(info.Mode().Perm()&0o020 != 0 && int64(stat.Gid) != int64(os.Getegid())) {
		return ControlSession{}, ErrControlPeer
	}
	const maxSessionBytes = 1 << 20
	data, err := io.ReadAll(io.LimitReader(file, maxSessionBytes+1))
	if err != nil {
		return ControlSession{}, fmt.Errorf("read host session: %w", err)
	}
	if len(data) > maxSessionBytes {
		return ControlSession{}, ErrControlPeer
	}
	return decodeControlSession(state, uid, data)
}

func decodeControlSession(state string, uid uint32, data []byte) (ControlSession, error) {
	var session struct {
		ID     string `json:"id"`
		Boot   string `json:"boot_id"`
		Phase  string `json:"state"`
		Frames string `json:"frames"`
		Run    string `json:"run"`
		App    struct {
			Dir  string `json:"dir"`
			Name string `json:"app_name"`
		} `json:"app"`
		FixtureRoutes json.RawMessage `json:"fixture_routes"`
		Owner         model.Owner     `json:"owner"`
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
	return ControlSession{ID: SessionID(session.ID), AppScale: appScale, Frames: session.Frames, Run: session.Run, AppDir: session.App.Dir, AppName: session.App.Name,
		FixtureRoutes: string(bytes.TrimSpace(session.FixtureRoutes)), Owner: session.Owner, Geometry: geometry, TimeScale: scale,
		Endpoint: ControlEndpoint{Root: state, Key: ctrl.SessionKey(key), UID: uid, PID: session.PID}}, nil
}

func quoted(s string) json.RawMessage {
	out, _ := json.Marshal(s)
	return out
}

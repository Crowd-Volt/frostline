package hostfacts

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/model"
	"frostline/internal/netprobe"
	"frostline/ports"
)

// urlDevice is ports.URLDevice on one device's pinned observation session.
type urlDevice struct {
	observer
	logs *LogReads
}

// OpenURLDevice returns the opener of `open-url`'s and `net probe`'s view of a device: the session pinned, its observer's mailbox
// for the commands, the display for the frame that follows.
func OpenURLDevice(state string, uid uint32, owners StateBook) ports.URLOpener {
	return func(ctx context.Context, device model.DeviceID) (ports.URLDevice, error) {
		session, err := OpenObservation(ctx, state, uid, device, owners)
		if err != nil {
			return nil, ClassifyRead(err)
		}
		return &urlDevice{observer: observer{session: session, book: owners}, logs: &LogReads{Book: owners, State: state, UID: uid}}, nil
	}
}

func (d *urlDevice) Close() {}

func (d *urlDevice) Session() ports.URLSession {
	schemes, _ := d.session.URLRoutes(context.Background())
	return ports.URLSession{ID: string(d.session.session.ID), Name: strings.TrimSuffix(d.session.session.AppName, ".app"), Run: d.session.session.Run, BundleID: d.session.session.BundleID, Variant: d.session.session.Variant, WebPages: launchLoadsPages(&d.session.session, d.logs.UID), Schemes: schemes, Lineage: lineage(d.session.session.Lineage), UnderTest: d.session.session.UnderTest != "",
		DeviceType: sessionDeviceType(d.session.session.Variant, d.session.session.DeviceType),
		Posture: func(ctx context.Context) string {
			return folded(ctx, d.session.state, d.session.uid, d.session.session.Frames)
		}}
}

// webPagesLine is the launcher's word, on its stdout, that a launch has what WebKit needs to load a page (launch.py: by what the app
// links, or by the variant webkit).
const webPagesLine = "canon3 webkit bridge on"

// launchLoadsPages reads that word by LaunchWebGL's rules: a line forged in the device leaves a link with a Safari that cannot show it.
func launchLoadsPages(session *ControlSession, uid uint32) bool {
	said, err := readLaunchRecord(context.Background(), session, uid)
	return err == nil && (bytes.HasPrefix(said, []byte(webPagesLine)) || bytes.Contains(said, []byte("\n"+webPagesLine)))
}

// sessionDeviceType is the launch's device profile as the host's session record names it: the variant's devicetype.<id> token
// (a launch with --device-type), else the record's device_type.id.
func sessionDeviceType(variant, recorded string) string {
	for _, token := range strings.Split(variant, "+") {
		if id, ok := strings.CutPrefix(token, "devicetype."); ok && validDeviceTypeID(id) {
			return id
		}
	}
	return recorded
}

// validDeviceTypeID is a profile id: [a-z0-9][a-z0-9-]{1,40}.
func validDeviceTypeID(id string) bool {
	return len(id) >= 2 && len(id) <= 41 && id[0] != '-' && strings.Trim(id, "abcdefghijklmnopqrstuvwxyz0123456789-") == ""
}

// Ask is the observer's: the URL device and the input verbs send their commands through the same mailbox. Under a UI test the
// commands for what an app feels go to the app under test.
func (o observer) Ask(ctx context.Context, verb, argument string, wait time.Duration, forget bool) (json.RawMessage, error) {
	mailbox, closeMailbox, err := o.session.openMailbox(ctx)
	if err != nil {
		return nil, ClassifyRead(err)
	}
	defer closeMailbox()
	return askApp(ctx, mailbox, o.session.session.UnderTest, verb, argument, wait, forget)
}

func (d *urlDevice) Presented(ctx context.Context) (ports.Presented, bool) {
	activity, ok := d.activity(ctx)
	if !ok {
		return ports.Presented{}, false
	}
	return ports.Presented{Count: uint64(activity.Evidence.Count), AtNS: int64(activity.At)}, true //nolint:gosec // checked non-negative by activity
}

// consoleLog is the app's JS console log and its rotated copy, where the observer writes the origins the app reached.
var consoleLogs = []string{"frostline-js-console.log", "frostline-js-console.log.1"} //nolint:gochecknoglobals // a fixed pair

func (d *urlDevice) ObservedOrigin(ctx context.Context, origin string) bool {
	frames := d.session.session.Frames
	if frames.IsZero() {
		return false
	}
	for _, name := range consoleLogs {
		file, err := d.logs.Open(ctx, frames, name)
		if err != nil {
			continue
		}
		text, err := tail(file, netprobe.ObservedTailBytes)
		_ = file.Close()
		if err == nil && netprobe.Observed(text, origin) {
			return true
		}
	}
	return false
}

// tail is the last limit bytes of a log, a line cut at the front dropped.
func tail(file ports.LogFile, limit int64) ([]byte, error) {
	size := file.Size()
	from := max(0, size-limit)
	text := make([]byte, size-from)
	if n, err := file.ReadAt(text, from); err != nil && (!errors.Is(err, io.EOF) || int64(n) != int64(len(text))) {
		return nil, fmt.Errorf("read the console log: %w", err)
	}
	if from > 0 {
		cut := 0
		for cut < len(text) && text[cut] != '\n' {
			cut++
		}
		text = text[min(cut+1, len(text)):]
	}
	return text, nil
}

// ProbeFiles reads the two files a `net probe` is judged by.
type ProbeFiles struct {
	// AdminFile is the administrator's list of origins, /etc/frostline/probe-origins on a box.
	AdminFile string
	// Fib and Inet6 are /proc/net/fib_trie and /proc/net/if_inet6.
	Fib, Inet6 string
}

// NewProbeFiles are the files of a box.
func NewProbeFiles() *ProbeFiles {
	return &ProbeFiles{AdminFile: "/etc/frostline/probe-origins", Fib: "/proc/net/fib_trie", Inet6: "/proc/net/if_inet6"}
}

var _ ports.ProbeFacts = (*ProbeFiles)(nil)

// AdminOrigins reads the list from a root-owned folder and a regular root-owned file nobody else can write, never through a link.
func (p *ProbeFiles) AdminOrigins(ctx context.Context) map[string]struct{} {
	if ctx.Err() != nil {
		return nil
	}
	flags := syscall.O_RDONLY | syscall.O_NOFOLLOW | syscall.O_NONBLOCK | syscall.O_CLOEXEC
	folder, err := syscall.Open(filepath.Dir(p.AdminFile), flags|syscall.O_DIRECTORY, 0)
	if err != nil {
		return nil
	}
	defer syscall.Close(folder) //nolint:errcheck // read only
	var meta syscall.Stat_t
	if syscall.Fstat(folder, &meta) != nil || meta.Uid != 0 || meta.Mode&0o022 != 0 {
		return nil
	}
	fd, err := unix.Openat(folder, filepath.Base(p.AdminFile), flags, 0)
	if err != nil {
		return nil
	}
	file := os.NewFile(uintptr(fd), "probe-origins")
	defer file.Close() //nolint:errcheck // read only
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Uid != 0 || st.Mode&0o022 != 0 || st.Mode&syscall.S_IFMT != syscall.S_IFREG {
		return nil
	}
	raw, err := io.ReadAll(io.LimitReader(file, netprobe.MaxAdminBytes+1))
	if err != nil {
		return nil
	}
	return netprobe.AdminOrigins(raw)
}

// OwnTailnet reads the box's own tailnet addresses. A box with no IPv6 has no if_inet6; anything else that cannot be read is an
// error, because a list read in part would let a probe reach the box itself.
func (p *ProbeFiles) OwnTailnet(ctx context.Context) ([]string, error) {
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("read own addresses: %w", err)
	}
	fib, err := os.ReadFile(p.Fib)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", netprobe.ErrOwnAddresses, err)
	}
	inet6, err := os.ReadFile(p.Inet6)
	haveInet6 := true
	switch {
	case errors.Is(err, fs.ErrNotExist):
		haveInet6 = false
	case err != nil:
		return nil, fmt.Errorf("%w: %w", netprobe.ErrOwnAddresses, err)
	}
	own, err := netprobe.OwnTailnet(fib, inet6, haveInet6)
	if err != nil {
		return nil, fmt.Errorf("read own addresses: %w", err)
	}
	return own, nil
}

// SafariProvided says the runtime layer the box's machine.json names holds Safari (frostline_human.resolve_registry_app for the
// system app). known is false when the state has no machine.json to say: the start of Safari then says whether it is there.
func SafariProvided(state string) func(context.Context) (provided, known bool) {
	return func(context.Context) (bool, bool) {
		data, err := os.ReadFile(filepath.Join(state, "machine.json")) //nolint:gosec // host: the state folder's own record, named by the core's configuration
		if err != nil {
			return false, false
		}
		var machine struct {
			Base struct {
				Path string `json:"path"`
			} `json:"runtime_base"`
		}
		if json.Unmarshal(data, &machine) != nil || !filepath.IsAbs(machine.Base.Path) {
			return false, false
		}
		info, err := os.Stat(filepath.Join(machine.Base.Path, "RuntimeRoot", "Applications", "MobileSafari.app", "Info.plist"))
		return err == nil && info.Mode().IsRegular(), true
	}
}

// lineage is ControlSession.Lineage as a list: nil for a launch that took no other's place.
func lineage(joined string) []string {
	if joined == "" {
		return nil
	}
	return strings.Split(joined, ",")
}

package hostfacts

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"frostline/domain/status"
	"frostline/ports"
)

// forwardShown are the keys of a live forward, in the order `forward ls` and the forward agent's record show them.
var forwardShown = []string{"id", "address", "port", "name", "name_mapped", "name_why", "reach", "session", "since", "connections", //nolint:gochecknoglobals // a fixed list
	"open", "refused", "limited", "bytes_to_device", "bytes_from_device", "pid", "localhost_mapped", "localhost_why", "target_health", "target_checked_at"}

// forwardEndedShown are the keys of an ended forward's note.
var forwardEndedShown = []string{"id", "reach", "name", "why", "ended_at", "session"} //nolint:gochecknoglobals // a fixed list

// Forwards is ports.ForwardHost on the folders the forward agents write under the state folder.
type Forwards struct {
	Book  SessionBook
	Now   func() time.Time
	alive func(*status.Session) bool // tests only; nil reads /proc
	State string
}

var _ ports.ForwardHost = (*Forwards)(nil)

// NewForwards is the host's own view of the forward folders.
func NewForwards(state string, book SessionBook) *Forwards {
	return &Forwards{State: state, Book: book, Now: time.Now}
}

// namespaceRecord is where the namespace service tells an account its forward address range (`net`); a test points it elsewhere.
var namespaceRecord = "/etc/frostline/userns.json" //nolint:gochecknoglobals // a test points it elsewhere

// accountNet is this account's forward range: the `net` the namespace service wrote into the account's record, 0 when there is none
// (a box of one account) or the record cannot be read.
func accountNet() int {
	data, err := os.ReadFile(namespaceRecord)
	if err != nil {
		return 0
	}
	var rec struct {
		Net int `json:"net"`
	}
	if json.Unmarshal(data, &rec) != nil || rec.Net < 0 || rec.Net > 98 {
		return 0
	}
	return rec.Net
}

// Address is frostline_forward.device_address: 127.(100+net).x.(1-254) with net the account's own range and x and the last octet from
// the account's uid and the device's name, the same for every session of the device. The whole range carries the forward guard, so
// nothing but the namespace service's marked listener answers there, and two members' ranges never overlap.
func (f *Forwards) Address(device string) string {
	h := sha256.Sum256([]byte(fmt.Sprintf("%d\x00%s\x00%d", os.Getuid(), device, 0)))
	return fmt.Sprintf("127.%d.%d.%d", 100+accountNet(), h[1], 1+int(h[2])%254)
}

// liveSession is the id of the device's session when it is up (frostline_core._forward_session): its record is not over and its
// supervisor runs. An unreadable record is no session.
func (f *Forwards) liveSession(ctx context.Context, device string) string {
	key := device
	if key == "" {
		key = SoloSessionKey
	}
	if f.Book == nil {
		return ""
	}
	doc, found, err := f.Book.SessionDoc(ctx, key)
	if err != nil || !found {
		return ""
	}
	session, err := status.ParseSession(doc)
	if err != nil || session.State == "ended" || session.State == "failed" || !f.supervised(session) {
		return ""
	}
	return session.ID
}

func (f *Forwards) supervised(s *status.Session) bool {
	if f.alive != nil {
		return f.alive(s)
	}
	return status.SupervisorAlive(s, SupervisorLiveness(s.PID, s.ID), float64(f.Now().UnixNano())/1e9)
}

// List implements ports.ForwardHost: frostline_forward.listing with its sweep.
func (f *Forwards) List(ctx context.Context, device string) ports.ForwardList {
	folder := ForwardFolder(f.State, device)
	session := f.liveSession(ctx, device)
	out := ports.ForwardList{Live: []json.RawMessage{}, Ended: []json.RawMessage{}}
	entries, err := os.ReadDir(folder)
	if err != nil {
		return out
	}
	if len(entries) > forwardFileCount {
		entries = entries[:forwardFileCount]
	}
	for _, entry := range entries {
		name := entry.Name()
		if !strings.HasSuffix(name, ".json") {
			continue
		}
		path := filepath.Join(folder, name)
		fields, _ := readForwardFields(path)
		if strings.HasSuffix(name, forwardEndedSuffix) {
			at, numeric := forwardNumber(fields["ended_at"])
			var recorded string
			_ = json.Unmarshal(fields["session"], &recorded)
			if !numeric || (f.Now().Sub(time.Unix(0, int64(at*1e9))) > forwardEndedKeep && (session == "" || recorded != session)) {
				_ = os.Remove(path)
			} else {
				out.Ended = append(out.Ended, pick(fields, forwardEndedShown))
			}
			continue
		}
		record, ok := readForwardRecord(path)
		if !ok || !forwardAlive(&record) {
			_ = os.Remove(path)
			var id, reach string
			_ = json.Unmarshal(fields["id"], &id)
			_ = json.Unmarshal(fields["reach"], &reach)
			if id != "" && reach != "" {
				gone := map[string]json.RawMessage{"id": fields["id"], "reach": fields["reach"], "name": fields["name"],
					"why": json.RawMessage(`"the forward agent exited"`), "ended_at": json.RawMessage("null")}
				out.Ended = append(out.Ended, pick(gone, forwardEndedShown))
			}
			continue
		}
		out.Live = append(out.Live, pick(fields, forwardShown))
	}
	return out
}

// readForwardFields is the object of one record file: its members as written; none for a file that is not a regular small object.
func readForwardFields(path string) (map[string]json.RawMessage, bool) {
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Size() > forwardFileLimit {
		return nil, false
	}
	data, err := os.ReadFile(path) //nolint:gosec // a regular file of the host's own forward folder
	var fields map[string]json.RawMessage
	if err != nil || json.Unmarshal(data, &fields) != nil {
		return nil, false
	}
	return fields, true
}

// pick is the object of the keys, in order; a key the record lacks is null.
func pick(fields map[string]json.RawMessage, keys []string) json.RawMessage {
	var out strings.Builder
	out.WriteByte('{')
	for i, key := range keys {
		if i > 0 {
			out.WriteByte(',')
		}
		name, _ := json.Marshal(key)
		out.Write(name)
		out.WriteByte(':')
		if value, ok := fields[key]; ok && len(value) > 0 {
			out.Write(value)
		} else {
			out.WriteString("null")
		}
	}
	out.WriteByte('}')
	return json.RawMessage(out.String())
}

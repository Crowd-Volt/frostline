// Package arbiter is the client of the team arbiter: the operations of the root namespace service (frostline_nsd.py) that
// decide who may use a team box and how many devices each member may run (canon/docs/ARBITER.md). It speaks the service's
// wire, a 4-byte big-endian length and one JSON object, with descriptors riding (SCM_RIGHTS) on the first bytes of a message.
// The service learns who is asking from the kernel (SO_PEERCRED), never from a message, so nothing here names the caller.
package arbiter

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"slices"
	"syscall"
	"time"

	"frostline/internal/procfacts"
)

const (
	// DefaultSocket is where the namespace service listens (frostline-nsd.socket, mode 0666).
	DefaultSocket = "/run/frostline-nsd/nsd.sock"
	// DefaultRootSocket is the service's root socket (frostline-nsd-root.socket, mode 0600): the operations that change the team are
	// asked here, by root, and are refused on DefaultSocket.
	DefaultRootSocket = "/run/frostline-nsd/root.sock"
	// Protocol is the wire version every request carries.
	Protocol = 1
	// maxFrame is the largest message either side sends (frostline_nsproto.MAX_FRAME).
	maxFrame = 64 << 10
	// maxFDs is the most descriptors one message may carry (frostline_nsproto.MAX_FDS).
	maxFDs = 16
	// callTimeout bounds one request when the caller's context has no deadline of its own.
	callTimeout = 60 * time.Second
)

// ErrProtocol reports a reply the client cannot read as the service's wire.
var ErrProtocol = errors.New("arbiter: protocol error")

// ErrUnreachable reports that the namespace service did not answer at its socket.
var ErrUnreachable = errors.New("arbiter: the namespace service is not reachable")

// Reply is one successful reply: the fields of the JSON object (without "ok") and the descriptors that rode with it. The
// caller owns the files and closes them.
type Reply struct {
	Fields map[string]json.RawMessage
	FDs    []*os.File
}

// Close closes every descriptor of the reply.
func (r *Reply) Close() {
	for _, f := range r.FDs {
		_ = f.Close()
	}
	r.FDs = nil
}

// decode reads the reply's fields into out (a struct or map) as one JSON object.
func (r *Reply) decode(out any) error {
	raw, err := json.Marshal(r.Fields)
	if err != nil {
		return fmt.Errorf("%w: %w", ErrProtocol, err)
	}
	if err = json.Unmarshal(raw, out); err != nil {
		return fmt.Errorf("%w: %w", ErrProtocol, err)
	}
	return nil
}

// String is the text field key of the reply (false when it is absent or not text).
func (r *Reply) String(key string) (string, bool) {
	var value string
	raw, ok := r.Fields[key]
	return value, ok && json.Unmarshal(raw, &value) == nil
}

// Int is the whole-number field key of the reply (false when it is absent or not a whole number).
func (r *Reply) Int(key string) (int, bool) {
	var value int
	raw, ok := r.Fields[key]
	return value, ok && json.Unmarshal(raw, &value) == nil
}

// Fields are the members of a request besides "v" and "op", each already JSON (String, Int, Bool, or the bytes of any value).
type Fields map[string]json.RawMessage

// String is the JSON text s.
func String(s string) json.RawMessage { return mustMarshal(s) }

// Int is the JSON number n.
func Int(n int) json.RawMessage { return mustMarshal(n) }

// Bool is the JSON value b.
func Bool(b bool) json.RawMessage { return mustMarshal(b) }

func mustMarshal(v any) json.RawMessage {
	raw, err := json.Marshal(v)
	if err != nil { // a string, a number or a bool always encodes
		return json.RawMessage("null")
	}
	return raw
}

// Conn is one connection to the service. The service's workers answer one request per connection (frostline_nsproto.call), so
// use a Client for the operations; a Conn is for a caller that keeps the connection as a handle (a forward lease) or asks
// `facts` again on it (Facts).
type Conn struct {
	conn *net.UnixConn
}

// Dial connects to the service at path ("" is DefaultSocket).
func Dial(ctx context.Context, path string) (*Conn, error) {
	if path == "" {
		path = DefaultSocket
	}
	var dialer net.Dialer
	c, err := dialer.DialContext(ctx, "unix", path)
	if err != nil {
		return nil, fmt.Errorf("%w at %s: %w (systemctl status frostline-nsd.socket; the installer starts it)", ErrUnreachable, path, err)
	}
	uc, ok := c.(*net.UnixConn)
	if !ok {
		_ = c.Close()
		return nil, fmt.Errorf("%w: %s is not a unix stream socket", ErrProtocol, path)
	}
	return &Conn{conn: uc}, nil
}

// Close closes the connection.
func (c *Conn) Close() error { return c.conn.Close() } //nolint:wrapcheck // the connection's own error

// Call sends one request {"v":1,"op":op,...fields} and reads its reply. A refusal ({"ok":false}) is a *Refusal error; a reply
// that is not the wire's is an ErrProtocol. The deadline is ctx's, else callTimeout. fields must not set "v", "op" or "ok".
func (c *Conn) Call(ctx context.Context, op string, fields Fields) (Reply, error) {
	request := make(Fields, len(fields)+2)
	for k, v := range fields {
		request[k] = v
	}
	request["v"], request["op"] = Int(Protocol), String(op)
	body, err := json.Marshal(request)
	if err != nil {
		return Reply{}, fmt.Errorf("arbiter: encode %s: %w", op, err)
	}
	if len(body) > maxFrame {
		return Reply{}, fmt.Errorf("arbiter: %s: request too large", op)
	}
	deadline, ok := ctx.Deadline()
	if !ok {
		deadline = time.Now().Add(callTimeout)
	}
	_ = c.conn.SetDeadline(deadline)
	stop := context.AfterFunc(ctx, func() { _ = c.conn.SetDeadline(time.Unix(1, 0)) })
	defer stop()
	frame := make([]byte, 4, 4+len(body))
	binary.BigEndian.PutUint32(frame, uint32(len(body))) // #nosec G115 -- bounded by maxFrame above
	// A broken pipe: the service answered and closed before it read this (too many requests are open). Its answer waits to be read.
	if _, err = c.conn.Write(append(frame, body...)); err != nil && !errors.Is(err, syscall.EPIPE) {
		return Reply{}, c.failed(ctx, op, err)
	}
	reply, err := c.read()
	if err != nil {
		return Reply{}, c.failed(ctx, op, err)
	}
	return reply.result(op)
}

func (c *Conn) failed(ctx context.Context, op string, err error) error {
	if ctx.Err() != nil {
		return fmt.Errorf("arbiter: %s: %w", op, ctx.Err())
	}
	return fmt.Errorf("arbiter: %s: %w", op, err)
}

// raw is a message as read, before it is told apart as a reply or a refusal.
type raw struct {
	fields map[string]json.RawMessage
	fds    []*os.File
}

// read reads one message and the descriptors that rode on its first bytes.
func (c *Conn) read() (raw, error) {
	var out raw
	head := make([]byte, 4)
	oob := make([]byte, syscall.CmsgSpace(maxFDs*4))
	have := 0
	for have < len(head) {
		n, oobn, _, _, err := c.conn.ReadMsgUnix(head[have:], oob)
		if oobn > 0 {
			out.fds = append(out.fds, takeFDs(oob[:oobn])...)
		}
		have += n
		if err != nil && have < len(head) {
			closeAll(out.fds)
			if errors.Is(err, io.EOF) && have == 0 {
				return raw{}, fmt.Errorf("the service closed the connection without an answer: %w", io.ErrUnexpectedEOF)
			}
			return raw{}, fmt.Errorf("read: %w", err)
		}
	}
	size := binary.BigEndian.Uint32(head)
	if size > maxFrame {
		closeAll(out.fds)
		return raw{}, fmt.Errorf("%w: a message of %d bytes", ErrProtocol, size)
	}
	body := make([]byte, size)
	if _, err := io.ReadFull(c.conn, body); err != nil {
		closeAll(out.fds)
		return raw{}, fmt.Errorf("read: %w", err)
	}
	if err := json.Unmarshal(body, &out.fields); err != nil || out.fields == nil {
		closeAll(out.fds)
		return raw{}, fmt.Errorf("%w: a message is a JSON object", ErrProtocol)
	}
	return out, nil
}

// takeFDs reads the descriptors of one control message; each is close-on-exec.
func takeFDs(oob []byte) []*os.File {
	messages, err := syscall.ParseSocketControlMessage(oob)
	if err != nil {
		return nil
	}
	var files []*os.File
	for i := range messages {
		fds, perr := syscall.ParseUnixRights(&messages[i])
		if perr != nil {
			continue
		}
		for _, fd := range fds {
			syscall.CloseOnExec(fd)
			files = append(files, os.NewFile(uintptr(fd), "arbiter-fd")) //nolint:gosec // a descriptor the kernel just gave us
		}
	}
	return files
}

func closeAll(files []*os.File) {
	for _, f := range files {
		_ = f.Close()
	}
}

// result turns a message into a Reply or the service's refusal.
func (r raw) result(op string) (Reply, error) {
	var ok bool
	if err := json.Unmarshal(r.fields["ok"], &ok); err != nil {
		closeAll(r.fds)
		return Reply{}, fmt.Errorf("arbiter: %s: %w: the reply has no ok", op, ErrProtocol)
	}
	if !ok {
		closeAll(r.fds)
		refusal := &Refusal{Op: op}
		_ = json.Unmarshal(r.fields["err"], &refusal.Message)
		_ = json.Unmarshal(r.fields["code"], &refusal.Code)
		_ = json.Unmarshal(r.fields["kind"], &refusal.Kind)
		if refusal.Message == "" {
			refusal.Message = "refused"
		}
		return Reply{}, refusal
	}
	delete(r.fields, "ok")
	return Reply{Fields: r.fields, FDs: r.fds}, nil
}

// Facts asks for the facts of the caller's own task pid (a process or a thread), named by its pidfs inode (#2134 B'; any other
// task, of this account or another, is the same not-found refusal, and the connection stays). view asks for its View too. The
// service keeps serving `facts` on this connection, each request read afresh; any other refusal or error ends it: close it and
// dial again.
func (c *Conn) Facts(ctx context.Context, pid int32, ino uint64, view bool) (procfacts.Facts, error) {
	var out procfacts.Facts
	fields := Fields{"pid": Int(int(pid)), "ino": mustMarshal(ino)}
	if view {
		fields["view"] = Bool(true)
	}
	reply, err := c.Call(ctx, "facts", fields)
	if err != nil {
		return out, err
	}
	defer reply.Close()
	err = reply.decode(&out)
	return out, err
}

// MaxTasks is the most tasks one Views question names (frostline_nsd.FACTS_TASKS_MAX).
const MaxTasks = 64

// Views asks for what the check of device threads reads of each of tasks, in one question: of its mount table only the rows whose mount
// point is a folder in over or lies above one. The answer carries over again as the mark that its tables are such rows; one without
// that mark, or that does not name every task in the order asked, is an ErrProtocol. A service of an older kit does not know the
// question and refuses it ("protocol"); Facts with its view asks the same of one task and answers the whole table.
func (c *Conn) Views(ctx context.Context, tasks []procfacts.Task, over []string) ([]procfacts.Seen, error) {
	pairs := make([][2]uint64, len(tasks))
	for i, task := range tasks {
		pairs[i] = [2]uint64{uint64(task.Pid), task.Ino} //nolint:gosec // a thread id
	}
	reply, err := c.Call(ctx, "facts", Fields{"tasks": mustMarshal(pairs), "over": mustMarshal(over)})
	if err != nil {
		return nil, err
	}
	defer reply.Close()
	var got struct {
		Over  []string `json:"over"`
		Tasks []struct {
			Table *int `json:"table"`
			procfacts.Facts

			Ino  uint64 `json:"ino"`
			Pid  int32  `json:"pid"`
			Gone bool   `json:"gone"`
		} `json:"tasks"`
		Tables []string `json:"tables"`
	}
	if err := reply.decode(&got); err != nil {
		return nil, err
	}
	if !slices.Equal(got.Over, over) || len(got.Tasks) != len(tasks) {
		return nil, fmt.Errorf("%w: facts of %d tasks answered with %d, for the folders %q", ErrProtocol, len(tasks), len(got.Tasks), got.Over)
	}
	seen := make([]procfacts.Seen, len(tasks))
	for i := range got.Tasks {
		task := &got.Tasks[i]
		if task.Pid != tasks[i].Pid || task.Ino != tasks[i].Ino {
			return nil, fmt.Errorf("%w: facts of task %d answered for task %d", ErrProtocol, tasks[i].Pid, task.Pid)
		}
		if task.Gone {
			seen[i].Gone = true
			continue
		}
		if task.Table == nil || *task.Table < 0 || *task.Table >= len(got.Tables) || task.Tgid <= 0 || task.State == "" {
			return nil, fmt.Errorf("%w: facts of task %d are not whole", ErrProtocol, task.Pid)
		}
		seen[i].Facts = task.Facts
		seen[i].Mountinfo = got.Tables[*task.Table]
	}
	return seen, nil
}

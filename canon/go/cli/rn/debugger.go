package rn

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/domain/lazyre"
	"frostline/internal/metrolog"
)

// What the app itself says of its errors. Metro's log has an error of a promise that nothing waited for without a place, and rows of every
// phone that shows the project. The app's own debugger, which Metro carries, tells what this one app printed also when it is asked later, and
// as objects: an error with its stack, and behind "Uncaught (in promise)" the error that the promise was rejected with.

const (
	debuggerWait  = 1500 * time.Millisecond // a page of this machine answers within a tenth of it
	debuggerPages = 3
	debuggerCalls = 20       // the newest console errors that are looked at
	debuggerBytes = 16 << 20 // of one page
	inspectorPath = "/inspector/device"
)

// ownRow is one error that the app of this phone printed.
type ownRow struct {
	Message string    `json:"message"` // in short, as metrolog.Error has it
	Frames  []jsFrame `json:"frames"`  // where it was made
	Time    float64   `json:"time"`    // when it was printed, in milliseconds since 1970; 0: nobody knows
}

// when is Time as a time. A clock that began with the app says nothing.
func (r *ownRow) when() time.Time {
	if r.Time < 1e12 {
		return time.Time{}
	}
	return time.UnixMilli(int64(r.Time))
}

// printedCall is one call of console.error.
type printedCall struct {
	Type string   `json:"type"`
	Args []remote `json:"args"`
	Time float64  `json:"timestamp"`
}

// noteDebugger keeps the name that the app gives itself where Metro carries its debugger: /inspector/device?name=...&device=ID.
func (f *Front) noteDebugger(asked string) {
	path, query, _ := strings.Cut(asked, "?")
	if path != inspectorPath {
		return
	}
	if values, err := url.ParseQuery(query); err == nil {
		f.logMu.Lock()
		f.app.debugger = values.Get("device")
		f.logMu.Unlock()
	}
}

// debuggerPage is one page of Metro's /json/list.
type debuggerPage struct {
	ID     string `json:"id"`
	Socket string `json:"webSocketDebuggerUrl"`
	React  struct {
		Can struct {
			Several bool `json:"supportsMultipleDebuggers"`
		} `json:"capabilities"`
	} `json:"reactNative"`
}

// ownErrors are the errors that the app of this phone printed since it was loaded, the newest first. A page that takes one debugger alone is
// not asked: that would end the one somebody has open.
func (f *Front) ownErrors(ctx context.Context) ([]ownRow, error) {
	ctx, cancel := context.WithTimeout(ctx, debuggerWait)
	defer cancel()
	f.logMu.Lock()
	device := f.app.debugger
	f.logMu.Unlock()
	if device == "" {
		return nil, errors.New("rn: the app has no debugger with this Metro")
	}
	pages, err := f.debuggerPages(ctx)
	if err != nil {
		return nil, err
	}
	pages = slices.DeleteFunc(pages, func(page debuggerPage) bool {
		return !strings.HasPrefix(page.ID, device+"-") || !page.React.Can.Several
	})
	if len(pages) == 0 {
		return nil, errors.New("rn: the app's debugger takes no second caller")
	}
	var rows []ownRow
	for _, page := range slices.Backward(pages[max(0, len(pages)-debuggerPages):]) {
		said, aerr := f.askPage(ctx, page.Socket, f.public())
		if aerr != nil {
			return nil, aerr
		}
		rows = append(rows, said...)
	}
	return rows, nil
}

func (f *Front) debuggerPages(ctx context.Context) ([]debuggerPage, error) {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, "http://"+f.UpstreamName()+"/json/list", http.NoBody)
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	client := http.Client{Transport: &http.Transport{DisableKeepAlives: true, DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
		return f.upstreamConnect(ctx, debuggerWait)
	}}}
	answer, err := client.Do(request)
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	defer func() { _ = answer.Body.Close() }()
	var pages []debuggerPage
	if err = json.NewDecoder(io.LimitReader(answer.Body, symbolicateMost)).Decode(&pages); err != nil {
		return nil, fmt.Errorf("rn: Metro's list of debuggers: %w", err)
	}
	return pages, nil
}

// remote is a value as the debugger tells it; the description of an error is its stack.
type remote struct {
	Value       any    `json:"value"`
	Type        string `json:"type"`
	Subtype     string `json:"subtype"`
	Description string `json:"description"`
	ID          string `json:"objectId"`
}

// askPage asks one page for the errors that the app printed. It changes nothing in the app: the debugger is switched on for this one
// connection, which tells again what was printed, and ends with it.
func (f *Front) askPage(ctx context.Context, socket, public string) ([]ownRow, error) {
	named, err := url.Parse(socket)
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	door, err := f.dialDebugger(ctx, named.RequestURI())
	if err != nil {
		return nil, err
	}
	defer func() { _ = door.conn.Close() }()
	calls, _, err := door.ask("Runtime.enable", map[string]any{})
	if err != nil {
		return nil, err
	}
	var rows []ownRow
	for _, call := range slices.Backward(calls[max(0, len(calls)-debuggerCalls):]) {
		args := call.Args
		at := slices.IndexFunc(args, func(arg remote) bool { return arg.Subtype == "error" })
		if at < 0 {
			continue
		}
		stack := args[at].Description
		if len(args) == 1 && metrolog.Rejection(errorText(stack)) { // the error that the promise was rejected with, if it is one
			if stack, err = door.cause(args[at].ID); err != nil {
				return nil, err
			}
		}
		frames, ours := stackFrames(stack, public)
		if !ours {
			return nil, errors.New("rn: that page is of another phone")
		}
		rows = append(rows, ownRow{Message: metrolog.Told(printed(args)), Frames: frames, Time: call.Time})
	}
	return rows, nil
}

// printed is a console call as Metro's log has it: an error stands in brackets.
func printed(args []remote) string {
	words := make([]string, len(args))
	for i := range args {
		switch text, isText := args[i].Value.(string); {
		case args[i].Subtype == "error":
			words[i] = "[" + errorText(args[i].Description) + "]"
		case isText:
			words[i] = text
		default:
			words[i] = args[i].Description
		}
	}
	return strings.Join(words, " ")
}

// errorText is the text of an error's stack before its first frame.
func errorText(stack string) string {
	text, _, _ := strings.Cut(stack, "\n    at ")
	return text
}

// hermesFrameRx is a frame of a stack in Hermes' words: "    at waterPlant (http://HOST:PORT/index.bundle//&platform=ios:94852:23)".
var hermesFrameRx = lazyre.New(`^\s+at (.*?) ?\((.*):([0-9]{1,9}):([0-9]{1,9})\)$`)

// stackFrames are the frames of an error's stack. ours is false when one is of a bundle that came through another phone's front: each phone
// dials an address of its own.
func stackFrames(stack, public string) (frames []jsFrame, ours bool) {
	for line := range strings.Lines(stack) {
		m := hermesFrameRx.FindStringSubmatch(strings.TrimRight(line, "\n"))
		if m == nil {
			continue
		}
		if from, err := url.Parse(m[2]); err == nil && !slices.Contains([]string{"", loopbackHost, "localhost", public}, from.Hostname()) {
			return nil, false
		}
		row, _ := strconv.Atoi(m[3])
		column, _ := strconv.Atoi(m[4])
		frames = append(frames, jsFrame{Method: m[1], File: m[2], Line: row, Column: max(0, column-1)}) // a stack counts columns from 1, Metro from 0
	}
	return frames, true
}

// debugDoor is one connection to a page's debugger.
type debugDoor struct {
	conn *upConn
	buf  []byte
	read int
	last int
}

// dialDebugger opens the debugger at a path of Metro. Metro refuses a page of another site, so the caller says that it is none.
func (f *Front) dialDebugger(ctx context.Context, path string) (*debugDoor, error) {
	if !strings.HasPrefix(path, "/inspector/debug") {
		return nil, errors.New("rn: Metro names no debugger")
	}
	conn, err := f.upstreamConnect(ctx, debuggerWait)
	if err != nil {
		return nil, err
	}
	if until, bounded := ctx.Deadline(); bounded { // one read may take as long as the whole question: the app says nothing while it works
		conn.timeout = max(conn.timeout, time.Until(until))
	}
	nonce := make([]byte, 16)
	if _, err = io.ReadFull(f.random, nonce); err == nil {
		name := f.UpstreamName()
		_, err = conn.Write([]byte("GET " + path + " HTTP/1.1\r\nHost: " + name + "\r\nOrigin: http://" + name + "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n" +
			"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: " + base64.StdEncoding.EncodeToString(nonce) + "\r\n\r\n"))
	}
	var head, rest []byte
	whole := false
	if err == nil {
		head, rest, whole, err = readHead(conn)
	}
	if err != nil || !whole || httpStatus(head) != http.StatusSwitchingProtocols {
		_ = conn.Close()
		return nil, errors.Join(errors.New("rn: Metro did not open the app's debugger"), err)
	}
	return &debugDoor{conn: conn, buf: rest}, nil
}

// ask sends one command and waits for its answer; printed are the console.error calls that were told meanwhile.
func (d *debugDoor) ask(method string, params map[string]any) (printed []printedCall, result json.RawMessage, err error) {
	d.last++
	words, err := json.Marshal(map[string]any{"id": d.last, "method": method, "params": params})
	if err != nil {
		return nil, nil, fmt.Errorf("rn: %w", err)
	}
	if serr := d.send(0x1, words); serr != nil {
		return nil, nil, serr
	}
	printed = []printedCall{}
	for {
		message, rerr := d.message()
		if rerr != nil {
			return nil, nil, rerr
		}
		var said struct {
			Method string          `json:"method"`
			Result json.RawMessage `json:"result"`
			Params printedCall     `json:"params"`
			ID     int             `json:"id"`
		}
		if json.Unmarshal(message, &said) != nil {
			continue
		}
		if said.ID == d.last {
			return printed, said.Result, nil
		}
		if said.Method == "Runtime.consoleAPICalled" && said.Params.Type == "error" {
			printed = append(printed, said.Params)
		}
	}
}

// cause is the stack of the error that the error object id was made for, "" when that is no error.
func (d *debugDoor) cause(id string) (string, error) {
	if id == "" {
		return "", nil
	}
	_, result, err := d.ask("Runtime.getProperties", map[string]any{"objectId": id, "ownProperties": true})
	if err != nil {
		return "", err
	}
	var said struct {
		Result []struct {
			Name  string `json:"name"`
			Value remote `json:"value"`
		} `json:"result"`
	}
	if err = json.Unmarshal(result, &said); err != nil {
		return "", fmt.Errorf("rn: the app's debugger: %w", err)
	}
	for _, property := range said.Result {
		if property.Name == "cause" && property.Value.Subtype == "error" {
			return property.Value.Description, nil
		}
	}
	return "", nil
}

// send writes one frame of a client, which is masked.
func (d *debugDoor) send(op byte, payload []byte) error {
	head := []byte{0x80 | op}
	switch n := len(payload); {
	case n < 126:
		head = append(head, 0x80|byte(n))
	case n < 1<<16:
		head = binary.BigEndian.AppendUint16(append(head, 0x80|126), uint16(n)) // #nosec G115 -- n < 65536
	default:
		return errors.New("rn: too long for the app's debugger")
	}
	_, err := d.conn.Write(slices.Concat(head, []byte{0, 0, 0, 0}, payload)) // the mask 0: nobody but this machine's own Metro reads it
	if err != nil {
		return fmt.Errorf("rn: %w", err)
	}
	return nil
}

// message is the next text of the debugger, put together from its frames.
func (d *debugDoor) message() ([]byte, error) {
	var text []byte
	for {
		op, last, payload, err := d.frame()
		if err != nil {
			return nil, err
		}
		switch op {
		case 0x8:
			return nil, errors.New("rn: Metro closed the app's debugger")
		case 0x9:
			if serr := d.send(0xa, payload[:min(len(payload), 125)]); serr != nil {
				return nil, serr
			}
			continue
		case 0xa:
			continue
		}
		if text = append(text, payload...); last {
			return text, nil
		}
	}
}

func (d *debugDoor) frame() (op byte, last bool, payload []byte, err error) {
	head, err := d.take(2)
	if err != nil {
		return 0, false, nil, err
	}
	op, last = head[0]&0x0f, head[0]&0x80 != 0
	size := uint64(head[1] & 0x7f)
	if long := map[uint64]int{126: 2, 127: 8}[size]; long > 0 {
		words, terr := d.take(long)
		if terr != nil {
			return 0, false, nil, terr
		}
		size = binary.BigEndian.Uint64(append(make([]byte, 8-long), words...))
	}
	if size > debuggerBytes {
		return 0, false, nil, errors.New("rn: the app's debugger says too much")
	}
	payload, err = d.take(int(size)) // #nosec G115 -- bounded above
	return op, last, payload, err
}

// take is the next n bytes, at most debuggerBytes in all.
func (d *debugDoor) take(n int) ([]byte, error) {
	if d.read += n; d.read > debuggerBytes {
		return nil, errors.New("rn: the app's debugger says too much")
	}
	data, whole, err := recvExact(d.conn, n, d.buf)
	if err != nil || !whole {
		return nil, errors.Join(errors.New("rn: the app's debugger ended"), err)
	}
	d.buf = data[n:]
	return bytes.Clone(data[:n]), nil
}

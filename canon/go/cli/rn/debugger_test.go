package rn

import (
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strconv"
	"strings"
	"testing"
	"time"
)

// What the debugger of a plain Expo app said on 12-26 (Expo 58, React Native 0.88, Hermes) of a promise that nothing waited for: the error that
// React Native prints has the rejected one as its cause.
const (
	debugBundle = "http://127.112.11.57:8090/index.ts.bundle//&platform=ios&dev=true"
	debugWrap   = "Error: Uncaught (in promise, id: 0): \"TypeError: Cannot read property 'plants' of undefined\"\n    at onUnhandled (" + debugBundle + ":32325:58)\n" +
		"    at onUnhandled (address at InternalBytecode.js:1:37616)"
	debugCause = "TypeError: Cannot read property 'plants' of undefined\n    at ?anon_2_waterPlant (" + debugBundle + ":94852:23)\n    at next (native)\n" +
		"    at anonymous (address at InternalBytecode.js:1:42127)"
)

type told = map[string]any

func keepText(t *testing.T, name, text string) {
	t.Helper()
	if err := os.WriteFile(name, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

func consoleCall(kind string, args ...told) told {
	return told{"method": "Runtime.consoleAPICalled", "params": told{"type": kind, "args": args, "timestamp": 1798266108407.24}}
}

func anError(stack, id string) told {
	return told{"type": "object", "subtype": "error", "description": stack, "objectId": id}
}

// debuggedMetro is a Metro whose pages have a debugger: it answers Runtime.enable with calls before the answer, and names cause for the
// object "wrap". It returns the front of a phone whose app calls itself device.
func debuggedMetro(t *testing.T, device string, pages []told, calls []told, cause told) *Front {
	t.Helper()
	return debuggedMetroOf(t, device, pages, calls, cause, nil, http.NotFound)
}

// debuggedMetroOf is the same with an app that works out what Runtime.evaluate asks, and a Metro that names lines.
func debuggedMetroOf(t *testing.T, device string, pages []told, calls []told, cause told, worksOut func(string) string, symbolicate http.HandlerFunc) *Front {
	t.Helper()
	mux := http.NewServeMux()
	server := httptest.NewServer(mux)
	t.Cleanup(server.Close)
	mux.HandleFunc("/json/list", func(w http.ResponseWriter, _ *http.Request) { _ = json.NewEncoder(w).Encode(pages) })
	mux.HandleFunc("/symbolicate", symbolicate)
	mux.HandleFunc("/other", func(http.ResponseWriter, *http.Request) { t.Error("asked at a path that is no debugger") })
	upgraded := "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"
	carried := func(w http.ResponseWriter, _ *http.Request) { // the app's own end of its debugger, and Metro's messages
		if conn, _, err := http.NewResponseController(w).Hijack(); err == nil {
			_, _ = conn.Write([]byte(upgraded))
			_ = conn.Close()
		}
	}
	mux.HandleFunc("/inspector/device", carried)
	mux.HandleFunc("/message", carried)
	mux.HandleFunc("/inspector/debug", func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Origin") != server.URL || r.Header.Get("Sec-WebSocket-Version") != "13" {
			http.Error(w, "Unauthorized", http.StatusUnauthorized)
			return
		}
		conn, _, err := http.NewResponseController(w).Hijack()
		if err != nil {
			return
		}
		defer func() { _ = conn.Close() }()
		_, _ = conn.Write([]byte(upgraded))
		ponged := false
		for {
			head := make([]byte, 2)
			if _, err = io.ReadFull(conn, head); err != nil || head[1]&0x80 == 0 { // a client's frame is masked
				return
			}
			size := int(head[1] & 0x7f)
			if size == 126 {
				long := make([]byte, 2)
				if _, err = io.ReadFull(conn, long); err != nil {
					return
				}
				size = int(long[0])<<8 | int(long[1])
			}
			rest := make([]byte, 4+size)
			if _, err = io.ReadFull(conn, rest); err != nil {
				return
			}
			if head[0] == 0x8a { // the answer to the ping
				ponged = true
				continue
			}
			var ask struct {
				Params told   `json:"params"`
				Method string `json:"method"`
				ID     int    `json:"id"`
			}
			if json.Unmarshal(rest[4:], &ask) != nil {
				t.Errorf("asked %q", rest[4:])
				return
			}
			answer := told{"id": ask.ID, "result": told{}}
			if expression, _ := ask.Params["expression"].(string); ask.Method == "Runtime.evaluate" && ask.Params["returnByValue"] == true && worksOut != nil {
				answer["result"] = told{"result": told{"type": "string", "value": worksOut(expression)}}
			} else if ask.Method == "Runtime.enable" {
				_, _ = conn.Write([]byte{0x89, 0x00}) // a ping
				for _, call := range calls {
					raw, _ := json.Marshal(call)
					_, _ = conn.Write(append(append([]byte{0x01, 0x05}, raw[:5]...), withOp(wsTextFrame(raw[5:]), 0x80)...)) // in two frames
				}
			} else if ask.Params["objectId"] == "wrap" && ponged {
				answer["result"] = told{"result": []told{{"name": "message", "value": told{"value": "x"}}, {"name": "cause", "value": cause}}}
			}
			raw, _ := json.Marshal(answer)
			_, _ = conn.Write(wsTextFrame(raw))
		}
	})
	at, err := url.Parse(server.URL)
	if err != nil {
		t.Fatal(err)
	}
	_, port, _ := net.SplitHostPort(at.Host)
	number, _ := strconv.Atoi(port)
	front := NewFront(FrontConfig{UpstreamPort: number, PublicHost: "127.112.11.57"})
	t.Cleanup(front.Close)
	for _, path := range []string{"/inspector/device?name=iPhone%2017&app=host.exp.Exponent&device=" + device + "&profiling=false", "/message?device=other"} {
		client, end := pxPair(t) // as the app's own request goes through the front
		_, _ = client.Write([]byte("GET " + path + " HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"))
		closeWrite(client)
		front.Handle(end)
		_ = client.Close()
	}
	return front
}

// controlSays is what a session answers on its control socket.
func controlSays(t *testing.T, s *session, verb string) told {
	t.Helper()
	client, end := pxPair(t)
	defer func() { _ = client.Close() }()
	_, _ = client.Write([]byte(verb + "\n"))
	unix, _ := end.(*net.UnixConn)
	raw, _ := json.Marshal(s.control(t.Context(), unix, end))
	var answer told
	if err := json.Unmarshal(raw, &answer); err != nil {
		t.Fatal(err)
	}
	return answer
}

func withOp(frame []byte, op byte) []byte { frame[0] = op; return frame }

func debugPage(id string, several bool) told {
	return told{"id": id, "webSocketDebuggerUrl": "ws://127.0.0.1:1/inspector/debug?device=x&page=1", "reactNative": told{"capabilities": told{"supportsMultipleDebuggers": several}}}
}

// The app's own debugger tells what this one app printed, an error of a promise with the place where it was made.
func TestTheAppItselfSaysWhereItsErrorsWereMade(t *testing.T) {
	calls := []told{consoleCall("log", told{"type": "string", "value": "hello"}), consoleCall("error", told{"type": "string", "value": "Could not save"}), consoleCall("warning", anError(debugCause, "plain")),
		consoleCall("error", told{"type": "string", "value": "Could not save"}, anError(debugCause, "plain")), consoleCall("error", anError(debugWrap, "wrap"))}
	front := debuggedMetro(t, "aa", []told{debugPage("bb-1", true), debugPage("aa-1", true)}, calls, anError(debugCause, "cause"))
	rows, err := front.ownErrors(t.Context())
	if err != nil || len(rows) != 2 {
		t.Fatalf("%v, %v", rows, err)
	}
	const message = "TypeError: Cannot read property 'plants' of undefined"
	place := jsFrame{Method: "?anon_2_waterPlant", File: debugBundle, Line: 94852, Column: 22}
	if rows[0].Message != message || len(rows[0].Frames) < 1 || rows[0].Frames[0] != place || rows[0].when().UTC().Format(time.TimeOnly) != "06:21:48" {
		t.Errorf("the promise: %+v", rows[0])
	}
	if rows[1].Message != "Could not save ["+message+"]" || rows[1].Frames[0] != place {
		t.Errorf("behind words: %+v", rows[1])
	}
	s := &session{front: front}
	said, _ := json.Marshal(controlSays(t, s, "errors"))
	if !strings.HasPrefix(string(said), `{"errors":[{"frames":[{"column":22,"file":"http://127.112.11.57:8090/index.ts.bundle//`) || strings.Count(string(said), `"time":1798266108407.24}`) != 2 {
		t.Errorf("on the control socket: %s", said)
	}
	front = debuggedMetro(t, "aa", []told{debugPage("aa-1", true)}, calls[4:], told{"type": "string", "value": "no water"})
	if rows, err = front.ownErrors(t.Context()); err != nil || len(rows) != 1 || rows[0].Message != message || len(rows[0].Frames) != 0 {
		t.Errorf("a promise that was rejected with a text: %+v, %v", rows, err) // React Native's own frames are no place of it
	}
}

// What the reader of Metro's log hides of a message is hidden of the app's own words too: else the two were two errors.
func TestTheAppsWordsAreThoseOfTheLog(t *testing.T) {
	stack := "Error: no answer from https://api.shop.org/v1?token=abcabcabc123\n    at go (" + debugBundle + ":1:23)"
	front := debuggedMetro(t, "aa", []told{debugPage("aa-1", true)}, []told{consoleCall("error", anError(stack, "plain"))}, nil)
	rows, err := front.ownErrors(t.Context())
	if err != nil || len(rows) != 1 || rows[0].Message != "Error: no answer from https://api.shop.org/v1?token=<redacted>" || len(rows[0].Frames) != 1 {
		t.Errorf("%+v, %v", rows, err)
	}
}

// A time that did not begin in 1970 is none.
func TestAnAppsOwnClockIsNoTime(t *testing.T) {
	if row := (&ownRow{Time: 5123.5}); !row.when().IsZero() || !(&ownRow{}).when().IsZero() {
		t.Error(row.when())
	}
}

// Nobody's open debugger is closed for it, and no error of another phone is taken for this one's.
func TestTheAppIsAskedOnlyWhereItMayBe(t *testing.T) {
	calls := []told{consoleCall("error", anError(debugCause, "plain"))}
	for name, front := range map[string]*Front{
		"one debugger alone":     debuggedMetro(t, "aa", []told{debugPage("aa-1", false)}, calls, nil),
		"another phone's page":   debuggedMetro(t, "aa", []told{debugPage("aab-1", true)}, calls, nil),
		"no debugger":            debuggedMetro(t, "", []told{debugPage("-1", true)}, calls, nil),
		"a page of another door": debuggedMetro(t, "aa", []told{{"id": "aa-1", "webSocketDebuggerUrl": "ws://127.0.0.1:1/other", "reactNative": debugPage("", true)["reactNative"]}}, calls, nil),
		"another phone's bundle": debuggedMetro(t, "aa", []told{debugPage("aa-1", true)}, []told{consoleCall("error", anError(strings.ReplaceAll(debugCause, "127.112.11.57", "127.112.9.9"), "plain"))}, nil),
	} {
		if rows, err := front.ownErrors(t.Context()); err == nil || rows != nil {
			t.Errorf("%s: %v, %v", name, rows, err)
		}
	}
}

// The session's own control socket hands both on: the errors, and from which phones and since when Metro's log is.
func TestASessionTellsWhoSharesItsMetro(t *testing.T) {
	env := &Env{Home: t.TempDir(), Device: "ada", Getenv: func(string) string { return "" }}
	base := t.TempDir()
	seat, err := metroSeatAt(t.Context(), base, 8090, 0)
	if err != nil {
		t.Fatal(err)
	}
	if err = seat.setMark(metroMark{Project: "/work/fern", Group: 7}); err != nil {
		t.Fatal(err)
	}
	for _, phone := range []string{"ada", "", "ada"} {
		other := &metroSeat{door: seat.door, dir: seat.dir}
		leave, serr := other.share(t.Context(), phone)
		if serr != nil {
			t.Fatal(serr)
		}
		_ = leave // the Metro of this test is none
	}
	if mark := seat.mark(); mark.Project != "/work/fern" || mark.Group != 7 || strings.Join(mark.Phones, ",") != "ada," {
		t.Errorf("the mark %+v", mark)
	}
	keepText(t, seat.log(), "0123456789")
	s := &session{env: env, front: NewFront(FrontConfig{}), metroLog: seat.log()}
	t.Cleanup(s.front.Close)
	s.front.metroEnd = s.metroEnd
	s.front.newTrack("bundle", []byte("/index.ts.bundle?platform=ios"))
	keepText(t, seat.log(), "0123456789 and more")
	s.front.newTrack("bundle", []byte("/src/sent.bundle?platform=ios&modulesOnly=true&runModule=false")) // a page that the app loads later
	if from := s.source(); from.Path != seat.log() || from.Loaded != 10 || !from.Shared() {
		t.Errorf("the source %+v", from)
	}
	if from := sourceOf(controlSays(t, s, "status")); from.Path != seat.log() || from.Loaded != 10 || strings.Join(from.Phones, ",") != "ada," {
		t.Errorf("on the control socket: %+v", from)
	}
	if said := controlSays(t, s, "errors"); said["ok"] != false {
		t.Errorf("an app without a debugger: %v", said)
	}
	if none := (&session{front: s.front}).source(); none.Path != "" || none.Shared() {
		t.Errorf("a Metro of the caller's own: %+v", none)
	}
	for i := range phonesKept + 5 {
		if _, err = (&metroSeat{door: seat.door, dir: seat.dir}).share(t.Context(), "phone-with-a-long-name-of-its-own-"+strconv.Itoa(i)); err != nil {
			t.Fatal(err)
		}
	}
	if mark := seat.mark(); mark.Group != 7 || len(mark.Phones) != phonesKept {
		t.Errorf("many phones: %+v", mark)
	}
	if source := sourceOf(map[string]any{"metro_log": "/m", "metro_phones": []any{"ada", ""}, "metro_loaded": 12.0}); source.Loaded != 12 || !source.Shared() || source.Path != "/m" {
		t.Errorf("read back: %+v", source)
	}
	if old := sourceOf(map[string]any{"metro_log": "/m"}); old.Shared() {
		t.Errorf("a session of a kit before this one: %+v", old)
	}
}

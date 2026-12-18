package devicehub

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"regexp"
	"strings"
	"testing"
	"time"
)

func TestTheGuardsRefuseWhatNoClientOfTheHubSends(t *testing.T) {
	h := startHub(t, "")
	own := "http://" + h.host
	cases := []struct {
		headers map[string]string
		name    string
		method  string
		path    string
		status  int
	}{
		{map[string]string{"Authorization": ""}, "no token", "GET", "/api/devices", http.StatusUnauthorized},
		{map[string]string{"Authorization": "Bearer " + strings.Repeat("0", 64)}, "wrong token", "GET", "/api/devices", http.StatusUnauthorized},
		{map[string]string{"Authorization": "Bearer " + testToken[:63]}, "token prefix", "GET", "/api/devices", http.StatusUnauthorized},
		{map[string]string{"Authorization": "Bearer " + testToken + "0"}, "token with more", "GET", "/api/devices", http.StatusUnauthorized},
		{map[string]string{"Authorization": "Basic " + testToken}, "basic", "GET", "/api/devices", http.StatusUnauthorized},
		{map[string]string{"Authorization": testToken}, "no scheme", "GET", "/api/devices", http.StatusUnauthorized},
		{map[string]string{"Authorization": "bearer " + testToken}, "lower-case scheme", "GET", "/api/devices", http.StatusUnauthorized},
		{nil, "token in the query", "GET", "/api/devices?token=" + testToken, http.StatusBadRequest},
		{nil, "access_token in the query", "GET", "/api/devices?access_token=" + testToken, http.StatusBadRequest},
		{map[string]string{"Host": "localhost:" + strings.Split(h.host, ":")[1]}, "another host", "GET", "/api/devices", http.StatusMisdirectedRequest},
		{map[string]string{"Host": "evil.example:80"}, "a rebound name", "GET", "/readyz", http.StatusMisdirectedRequest},
		{map[string]string{"Origin": own}, "preflight", "OPTIONS", "/api/devices", http.StatusMethodNotAllowed},
		{map[string]string{"Origin": "https://evil.example"}, "foreign origin", "GET", "/api/devices", http.StatusForbidden},
		{map[string]string{"Origin": "null"}, "null origin", "GET", "/api/devices", http.StatusForbidden},
		{map[string]string{"Origin": own}, "own origin", "GET", "/api/devices", http.StatusOK},
		{map[string]string{"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"}, "fetch metadata is tolerated", "GET", "/api/devices", http.StatusOK},
		{map[string]string{"Authorization": ""}, "readyz needs no token", "GET", "/readyz", http.StatusOK},
		{nil, "devices ws is not served", "GET", "/api/devices/ws", http.StatusNotFound},
		{nil, "an unknown route", "GET", "/vendor/serve-sim/api/record", http.StatusNotFound},
		{nil, "list by POST", "POST", "/api/devices", http.StatusNotFound},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			resp, body := h.request(t, c.method, c.path, "", c.headers)
			if resp.StatusCode != c.status {
				t.Fatalf("status %d, want %d: %s", resp.StatusCode, c.status, body)
			}
			if resp.Header.Get("Access-Control-Allow-Origin") != "" {
				t.Fatal("the hub sent a CORS header")
			}
		})
	}
}

func TestTwoAuthorizationHeadersAreRefused(t *testing.T) {
	h := startHub(t, "")
	req := getRequest(context.Background(), t, "http://"+h.host+"/api/devices")
	req.Header.Add("Authorization", "Bearer "+testToken)
	req.Header.Add("Authorization", "Bearer "+testToken)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("status %d, want 401", resp.StatusCode)
	}
}

func TestAnAdmissionRefusalIsRefusedAndRecorded(t *testing.T) {
	h := startHub(t, "")
	var recorded []error
	h.srv.admit = func(net.Conn) error { return errors.New("refused a connection from uid 1002") }
	h.srv.refused = func(err error) { recorded = append(recorded, err) }
	resp, _ := h.request(t, "GET", "/readyz", "", nil)
	if resp.StatusCode != http.StatusForbidden || len(recorded) != 1 {
		t.Fatalf("status %d, %d refusals recorded", resp.StatusCode, len(recorded))
	}
}

func TestTheListIsTheCallersNamedRunningDevices(t *testing.T) {
	h := startHub(t, "")
	resp, body := h.request(t, "GET", "/api/devices", "", nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("status %d: %s", resp.StatusCode, body)
	}
	var list struct {
		Simulators []map[string]any `json:"simulators"`
		Emulators  []any            `json:"emulators"`
		Errors     []any            `json:"errors"`
	}
	if err := json.Unmarshal([]byte(body), &list); err != nil {
		t.Fatal(err)
	}
	if len(list.Simulators) != 2 || list.Emulators == nil || len(list.Emulators) != 0 || list.Errors == nil {
		t.Fatalf("list %s", body)
	}
	uuid := regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-8[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)
	first := list.Simulators[0]
	id, _ := first["id"].(string)
	if first["name"] != "alpha" || first["version"] != "iPhone 17" || first["platform"] != "ios" || first["booted"] != true ||
		first["physical"] != false || !uuid.MatchString(id) || first["id"] != deviceUUID("alpha") {
		t.Fatalf("row %v", first)
	}
	once, twice := deviceUUID("alpha"), deviceUUID("alpha")
	if once == deviceUUID("beta") || once != twice {
		t.Fatal("ids are not one per name")
	}
}

func TestDeviceLimitsTheListToOne(t *testing.T) {
	h := startHub(t, "beta")
	_, body := h.request(t, "GET", "/api/devices", "", nil)
	if !strings.Contains(body, `"beta"`) || strings.Contains(body, `"alpha"`) {
		t.Fatalf("list %s", body)
	}
	_, body = h.request(t, "POST", "/vendor/serve-sim/grid/api/start", `{"udid":"`+deviceUUID("alpha")+`"}`, nil)
	if !strings.Contains(body, `"ok":false`) {
		t.Fatalf("start of a device outside --device: %s", body)
	}
}

func TestAFailedListIsReportedInErrors(t *testing.T) {
	h := startHub(t, "")
	h.box.list = "not json"
	_, body := h.request(t, "GET", "/api/devices", "", nil)
	if !strings.Contains(body, `"simulators":[]`) || !strings.Contains(body, "frostline device list failed") {
		t.Fatalf("list %s", body)
	}
}

func TestStartAnswersForARunningDeviceOnly(t *testing.T) {
	h := startHub(t, "")
	for _, c := range []struct{ path, body, want string }{
		{"/vendor/serve-sim/grid/api/start", `{"udid":"` + deviceUUID("alpha") + `"}`, `{"id":"` + deviceUUID("alpha") + `","ok":true}`},
		{"/api/devices/boot", `{"platform":"ios","id":"` + deviceUUID("beta") + `","name":"beta"}`, `"ok":true`},
		{"/api/devices/boot", `{"platform":"ios","id":"beta"}`, `"ok":true`},
		{"/api/devices/boot", `{"platform":"android","id":"beta"}`, `iOS devices only`},
		{"/vendor/serve-sim/grid/api/start", `{"udid":"` + deviceUUID("gone") + `"}`, `"ok":false`},
		{"/vendor/serve-sim/grid/api/start", `{"udid":"../../etc/passwd"}`, `"ok":false`},
	} {
		resp, body := h.request(t, "POST", c.path, c.body, nil)
		if resp.StatusCode != http.StatusOK || !strings.Contains(body, c.want) {
			t.Fatalf("%s %s: %d %s", c.path, c.body, resp.StatusCode, body)
		}
	}
	for _, call := range h.box.called() {
		if !strings.Contains(call, "|device list|") {
			t.Fatalf("start ran %s", call)
		}
	}
}

func TestABodyOverTheLimitIsRefused(t *testing.T) {
	h := startHub(t, "")
	resp, _ := h.request(t, "POST", "/api/devices/boot", `{"id":"`+strings.Repeat("a", maxBody)+`"}`, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("status %d", resp.StatusCode)
	}
}

func TestShutdownIsDownOnTheDevice(t *testing.T) {
	h := startHub(t, "")
	_, body := h.request(t, "POST", "/vendor/serve-sim/grid/api/shutdown", `{"udid":"`+deviceUUID("beta")+`"}`, nil)
	if !strings.Contains(body, `"ok":true`) {
		t.Fatalf("shutdown %s", body)
	}
	calls := h.box.called()
	if last := calls[len(calls)-1]; last != "beta|down|{}" {
		t.Fatalf("last call %s", last)
	}
	h.box.downErr = true
	_, body = h.request(t, "POST", "/api/devices/shutdown", `{"platform":"ios","id":"`+deviceUUID("beta")+`"}`, nil)
	if !strings.Contains(body, `"ok":false`) || !strings.Contains(body, "the device is busy") {
		t.Fatalf("failed shutdown %s", body)
	}
}

func TestScreenshotIsLookAsAPNG(t *testing.T) {
	h := startHub(t, "")
	h.box.look = []byte("\x89PNG\r\n\x1a\nbody")
	resp, body := h.request(t, "POST", "/vendor/serve-sim/api/screenshot?device="+deviceUUID("alpha"), "", nil)
	if resp.StatusCode != http.StatusOK || resp.Header.Get("Content-Type") != "image/png" || body != string(h.box.look) {
		t.Fatalf("%d %q", resp.StatusCode, body)
	}
	calls := h.box.called()
	if last := calls[len(calls)-1]; last != `alpha|look|{"image":true,"labels":0}` {
		t.Fatalf("last call %s", last)
	}
	resp, _ = h.request(t, "POST", "/vendor/serve-sim/api/screenshot?device=nobody", "", nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("unknown device: %d", resp.StatusCode)
	}
}

// openStream opens a picture stream and returns its body.
func openStream(t *testing.T, h *testHub, name, kind string) io.ReadCloser {
	t.Helper()
	req := getRequest(context.Background(), t, "http://"+h.host+"/vendor/serve-sim/helper/"+deviceUUID(name)+"/stream."+kind)
	req.Header.Set("Authorization", "Bearer "+testToken)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("stream status %d", resp.StatusCode)
	}
	t.Cleanup(func() { _ = resp.Body.Close() })
	return resp.Body
}

func readAvcc(t *testing.T, r io.Reader) (byte, []byte) {
	t.Helper()
	var head [5]byte
	if _, err := io.ReadFull(r, head[:]); err != nil {
		t.Fatalf("read a message: %v", err)
	}
	payload := make([]byte, binary.BigEndian.Uint32(head[:4])-1)
	if _, err := io.ReadFull(r, payload); err != nil {
		t.Fatal(err)
	}
	return head[4], payload
}

func TestAvccCarriesEachFrameAsASeedAndEndsWithTheSession(t *testing.T) {
	h := startHub(t, "")
	body := openStream(t, h, "alpha", "avcc")
	live := h.box.nextLive(t)
	if live.name != "alpha" {
		t.Fatalf("live on %s", live.name)
	}
	live.frame(1, "JPEG-ONE", time.Now())
	if kind, payload := readAvcc(t, body); kind != kindSeed || string(payload) != "JPEG-ONE" {
		t.Fatalf("message %d %q", kind, payload)
	}
	if kind, payload := readAvcc(t, body); kind != kindSeed || string(payload) != "JPEG-ONE" { // the rest resend
		t.Fatalf("resend %d %q", kind, payload)
	}
	live.frame(2, "JPEG-TWO", time.Now())
	if _, payload := readAvcc(t, body); string(payload) != "JPEG-TWO" {
		t.Fatalf("second %q", payload)
	}
	// A call that ends on its own while someone watches is started again, and the same stream carries its frames.
	live.end()
	again := h.box.nextLive(t)
	again.frame(3, "JPEG-THREE", time.Now())
	for {
		kind, payload := readAvcc(t, body)
		if kind == kindEnd {
			t.Fatal("the stream ended although the call was started again")
		}
		if string(payload) == "JPEG-THREE" {
			break
		}
	}
	// It ends after maxBarren calls in a row that showed no frame: the one that showed a frame counts none.
	again.end()
	for i := 0; i < maxBarren; i++ {
		h.box.nextLive(t).end()
	}
	for {
		kind, _ := readAvcc(t, body)
		if kind == kindEnd {
			break
		}
	}
	if _, err := body.Read(make([]byte, 1)); err == nil {
		t.Fatal("the stream went on after its end message")
	}
	select {
	case extra := <-h.box.lives:
		t.Fatalf("a call on %s started after the session ended", extra.name)
	case <-time.After(50 * time.Millisecond):
	}
}

func TestMjpegCarriesEachFrameAsAPart(t *testing.T) {
	h := startHub(t, "")
	body := openStream(t, h, "beta", "mjpeg")
	live := h.box.nextLive(t)
	live.frame(7, "JPEG", time.Now())
	want := "--frame\r\nContent-Type: image/jpeg\r\nContent-Length: 4\r\n\r\nJPEG\r\n"
	got := make([]byte, len(want))
	if _, err := io.ReadFull(body, got); err != nil || string(got) != want {
		t.Fatalf("part %q %v", got, err)
	}
}

func TestViewersShareOneSessionAndAFifthStreamIsRefused(t *testing.T) {
	h := startHub(t, "")
	for range maxStreams {
		openStream(t, h, "alpha", "avcc")
	}
	h.box.nextLive(t)
	select {
	case <-h.box.lives:
		t.Fatal("a second live session started for one device")
	default:
	}
	resp, _ := h.request(t, "GET", "/vendor/serve-sim/helper/"+deviceUUID("alpha")+"/stream.mjpeg", "", nil)
	if resp.StatusCode != http.StatusTooManyRequests {
		t.Fatalf("fifth stream: %d", resp.StatusCode)
	}
}

func TestAStreamOfAnUnknownDeviceIsNotFound(t *testing.T) {
	h := startHub(t, "")
	resp, _ := h.request(t, "GET", "/vendor/serve-sim/helper/"+deviceUUID("gone")+"/stream.avcc", "", nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("status %d", resp.StatusCode)
	}
}

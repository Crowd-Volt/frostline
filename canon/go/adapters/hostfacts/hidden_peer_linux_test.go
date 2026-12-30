package hostfacts

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"

	"frostline/cli/arbiter"
)

// factsService is a stand-in for the namespace service's facts connection: it serves requests on a connection until answer
// says to end it, and counts connections and requests.
type factsService struct {
	listener net.Listener
	answer   func(n int64) (reply map[string]any, end bool)
	path     string
	accepts  atomic.Int64
	requests atomic.Int64
	views    atomic.Int64 // requests that asked for the view
}

func startFacts(t *testing.T, answer func(n int64) (map[string]any, bool)) *factsService {
	t.Helper()
	dir, err := os.MkdirTemp("/tmp", "fl-facts") //nolint:usetesting // t.TempDir may be longer than sun_path allows
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	s := &factsService{path: filepath.Join(dir, "nsd.sock"), answer: answer}
	var lc net.ListenConfig
	if s.listener, err = lc.Listen(t.Context(), "unix", s.path); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(s.stop)
	go func() {
		for {
			conn, aerr := s.listener.Accept()
			if aerr != nil {
				return
			}
			s.accepts.Add(1)
			go func() {
				s.serve(conn)
			}()
		}
	}()
	return s
}

func (s *factsService) serve(conn net.Conn) {
	defer func() { _ = conn.Close() }()
	for {
		head := make([]byte, 4)
		if _, err := io.ReadFull(conn, head); err != nil {
			return
		}
		body := make([]byte, binary.BigEndian.Uint32(head))
		if _, err := io.ReadFull(conn, body); err != nil {
			return
		}
		var request map[string]any
		if json.Unmarshal(body, &request) != nil || request["op"] != "facts" {
			return
		}
		if request["view"] == true {
			s.views.Add(1)
		}
		reply, end := s.answer(s.requests.Add(1))
		if reply != nil {
			out, _ := json.Marshal(reply)
			_, _ = conn.Write(append(binary.BigEndian.AppendUint32(nil, uint32(len(out))), out...)) //nolint:gosec // a test message
		}
		if end {
			return
		}
	}
}

func (s *factsService) stop() {
	_ = s.listener.Close()
}

func (s *factsService) link() *FactsLink {
	return &FactsLink{dial: func(ctx context.Context) (*arbiter.Conn, error) { return arbiter.Dial(ctx, s.path) }}
}

func factsReply(nnp bool) map[string]any {
	return map[string]any{"ok": true, "uids": []int{1000, 1000, 1000, 1000}, "gids": []int{1000, 1000, 1000, 1000}, "nnp": nnp, "cgroup": "/user.slice"}
}

// A caller that set NoNewPrivs after an earlier answer is seen with it on the next question: the link keeps no answer, and asks
// every question on the one connection it holds.
func TestFactsLinkAsksEveryQuestionAfreshOnOneConnection(t *testing.T) {
	svc := startFacts(t, func(n int64) (map[string]any, bool) { return factsReply(n >= 2), false })
	link := svc.link()
	defer link.Close()
	first, err := link.Facts(42, 7)
	if err != nil || first.NoNewPrivs {
		t.Fatalf("first: %+v %v", first, err)
	}
	second, err := link.Facts(42, 7)
	if err != nil || !second.NoNewPrivs {
		t.Fatalf("second answer must be the service's fresh one (NoNewPrivs set since): %+v %v", second, err)
	}
	if got := svc.accepts.Load(); got != 1 {
		t.Fatalf("%d connections for two questions, want 1", got)
	}
}

// The service restarted or ended the connection as idle: the next question dials again and is answered.
func TestFactsLinkDialsAgainWhenTheConnectionEnded(t *testing.T) {
	svc := startFacts(t, func(int64) (map[string]any, bool) { return factsReply(false), true })
	link := svc.link()
	defer link.Close()
	for i := range 3 {
		if _, err := link.Facts(42, 7); err != nil {
			t.Fatalf("question %d: %v", i, err)
		}
	}
	if got := svc.accepts.Load(); got != 3 {
		t.Fatalf("%d connections, want 3 (each ended after its answer)", got)
	}
}

// A connection that breaks mid-question is dialed once more; when the service breaks that one too, the caller is refused.
func TestFactsLinkFailsClosedWhenTheServiceBreaksTwice(t *testing.T) {
	svc := startFacts(t, func(int64) (map[string]any, bool) { return nil, true })
	link := svc.link()
	defer link.Close()
	if _, err := link.Facts(42, 7); err == nil || !strings.Contains(err.Error(), "lost twice") {
		t.Fatalf("want a refusal after two broken connections, got %v", err)
	}
	if got := svc.accepts.Load(); got != 2 {
		t.Fatalf("%d connections, want 2 (one reconnect, no more)", got)
	}
}

// No service: the caller is refused at once.
func TestFactsLinkFailsClosedWithoutTheService(t *testing.T) {
	svc := startFacts(t, func(int64) (map[string]any, bool) { return factsReply(false), false })
	link := svc.link()
	defer link.Close()
	if _, err := link.Facts(42, 7); err != nil {
		t.Fatal(err)
	}
	svc.stop()
	link.Close() // the held connection ends with the service's workers
	if _, err := link.Facts(42, 7); err == nil {
		t.Fatal("answered with no service")
	}
}

// A not-found refusal is an answer: the connection stays. Any other refusal ends it and is not asked again.
func TestFactsLinkRefusals(t *testing.T) {
	codes := []string{"not-found", "", "permission", ""}
	svc := startFacts(t, func(n int64) (map[string]any, bool) {
		code := codes[n-1]
		if code == "" {
			return factsReply(false), false
		}
		return map[string]any{"ok": false, "err": "no", "code": code}, code != "not-found"
	})
	link := svc.link()
	defer link.Close()
	if _, err := link.Facts(42, 7); !arbiter.IsCode(err, "not-found") {
		t.Fatalf("want not-found, got %v", err)
	}
	if _, err := link.Facts(42, 7); err != nil {
		t.Fatal(err)
	}
	if got := svc.accepts.Load(); got != 1 {
		t.Fatalf("not-found ended the connection (%d connections)", got)
	}
	if _, err := link.Facts(42, 7); !arbiter.IsCode(err, "permission") {
		t.Fatalf("want permission, got %v", err)
	}
	if got := svc.requests.Load(); got != 3 {
		t.Fatalf("a refusal was asked again (%d requests)", got)
	}
	if _, err := link.Facts(42, 7); err != nil {
		t.Fatal(err)
	}
	if got := svc.accepts.Load(); got != 2 {
		t.Fatalf("%d connections, want 2 (a new one after the refusal)", got)
	}
}

// "busy" says nothing about the caller: a service with too many open requests is asked again, and a caller was told that it may not use
// Frostline. A service that stays busy still refuses, once the question's time is up.
func TestFactsLinkAsksABusyServiceAgain(t *testing.T) {
	busy := map[string]any{"ok": false, "err": "too many requests are open", "code": "busy"}
	svc := startFacts(t, func(n int64) (map[string]any, bool) {
		if n <= 3 {
			return busy, true
		}
		return factsReply(true), false
	})
	link := svc.link()
	defer link.Close()
	if facts, err := link.Facts(42, 7); err != nil || !facts.NoNewPrivs || svc.requests.Load() != 4 {
		t.Fatalf("%+v %v after %d requests", facts, err, svc.requests.Load())
	}
	always := startFacts(t, func(int64) (map[string]any, bool) { return busy, true })
	stuck := always.link()
	defer stuck.Close()
	if _, err := stuck.Facts(42, 7); err == nil {
		t.Fatal("answered by a service that was busy all the time")
	}
}

// View asks with the view and reads a not-found answer as no task to hold, on the same connection.
func TestFactsLinkView(t *testing.T) {
	svc := startFacts(t, func(n int64) (map[string]any, bool) {
		if n == 1 {
			return map[string]any{"ok": false, "err": "no such process of yours", "code": "not-found"}, false
		}
		reply := factsReply(false)
		reply["tgid"], reply["state"], reply["start"], reply["mountinfo"] = 77, "S", "4242", "24 1 0:19 / / rw - overlay overlay rw\n"
		return reply, false
	})
	link := svc.link()
	defer link.Close()
	if _, found, err := link.View(9, 7); found || err != nil {
		t.Fatalf("not-found: found=%t err=%v", found, err)
	}
	view, found, err := link.View(9, 7)
	if !found || err != nil || view.Tgid != 77 || view.State != "S" || view.Start != "4242" || view.Mountinfo == "" {
		t.Fatalf("view: %+v %t %v", view, found, err)
	}
	if svc.views.Load() != 2 || svc.accepts.Load() != 1 {
		t.Fatalf("views=%d connections=%d, want 2 and 1", svc.views.Load(), svc.accepts.Load())
	}
	if _, err := link.Facts(9, 7); err != nil || svc.views.Load() != 2 {
		t.Fatalf("Facts asked for the view: %v", err)
	}
}

// A live thread the service could not read is no ended one: View answers an error (the check refuses) and the connection stays.
func TestFactsLinkViewOfAnUnreadableThreadRefuses(t *testing.T) {
	svc := startFacts(t, func(n int64) (map[string]any, bool) {
		if n == 1 {
			return map[string]any{"ok": false, "err": "that process could not be read", "code": "unreadable"}, false
		}
		return factsReply(false), false
	})
	link := svc.link()
	defer link.Close()
	if _, found, err := link.View(42, 7); found || !arbiter.IsCode(err, "unreadable") {
		t.Fatalf("found %v, err %v: want an unreadable error", found, err)
	}
	if _, err := link.Facts(42, 7); err != nil {
		t.Fatal(err)
	}
	if got := svc.accepts.Load(); got != 1 {
		t.Fatalf("unreadable ended the connection (%d connections)", got)
	}
}

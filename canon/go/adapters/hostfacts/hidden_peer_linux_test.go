package hostfacts

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"io"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"

	"frostline/cli/arbiter"
	"frostline/internal/procfacts"
)

// factsService is a stand-in for the namespace service's facts connection: it serves requests on a connection until answer
// says to end it, and counts connections and requests.
type factsService struct {
	listener net.Listener
	answer   func(n int64) (reply map[string]any, end bool)
	path     string
	accepts  atomic.Int64
	requests atomic.Int64
	old      bool         // a service of an older kit: it knows no question about several tasks
	alone    atomic.Bool  // it ends every connection after the first at once
	largest  int          // an answer about more tasks than this is too large (0: none is)
	views    atomic.Int64 // requests that asked for the view
	several  atomic.Int64 // requests that asked about several tasks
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
			if s.alone.Load() && s.accepts.Load() > 0 {
				_ = conn.Close()
				continue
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
		reply, end := s.reply(request)
		if reply != nil {
			out, _ := json.Marshal(reply)
			_, _ = conn.Write(append(binary.BigEndian.AppendUint32(nil, uint32(len(out))), out...)) //nolint:gosec // a test message
		}
		if end {
			return
		}
	}
}

// reply answers a question about several tasks as the service does, each from what answer says of one, and any other with answer.
func (s *factsService) reply(request map[string]any) (map[string]any, bool) {
	tasks, _ := request["tasks"].([]any)
	if tasks == nil {
		return s.answer(s.requests.Add(1))
	}
	s.several.Add(1)
	if s.old {
		return map[string]any{"ok": false, "err": "facts takes pid and ino (its pidfs inode), and view", "code": "protocol"}, true
	}
	if s.largest != 0 && len(tasks) > s.largest {
		return map[string]any{"ok": false, "err": "the answer is too large for one message", "code": "too-large"}, true
	}
	seen, tables := []any{}, []any{}
	for _, task := range tasks {
		pair, _ := task.([]any)
		pid, _ := pair[0].(float64)
		s.requests.Add(1)
		one, _ := s.answer(int64(pid) - 99) // by the task: questions come side by side
		if one["code"] == "not-found" {
			seen = append(seen, map[string]any{"pid": pair[0], "ino": pair[1], "gone": true})
			continue
		}
		if one["ok"] != true {
			return one, true
		}
		seen = append(seen, map[string]any{"pid": pair[0], "ino": pair[1], "tgid": pair[0], "state": "S", "start": "4242", "cgroup": one["cgroup"], "table": len(tables)})
		tables = append(tables, "row of "+strconv.Itoa(int(pid)))
	}
	return map[string]any{"ok": true, "over": request["over"], "tasks": seen, "tables": tables}, false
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

var viewOver = []string{"/a/core-io", "/b/core-io"} //nolint:gochecknoglobals // a test's question

func viewTasks(n int) []procfacts.Task {
	tasks := make([]procfacts.Task, n)
	for i := range tasks {
		tasks[i] = procfacts.Task{Pid: int32(100 + i), Ino: uint64(7000 + i)} //nolint:gosec // a test number
	}
	return tasks
}

// View asks about many tasks in few questions, more than one side by side, and has an answer for each, in the order asked; a
// not-found one is no task to hold. An answer too large for one message is asked for in halves. A connection beside the link's own
// that the service refuses, or that breaks, costs nothing: its question is asked on the link's own.
func TestFactsLinkView(t *testing.T) {
	for _, tc := range []struct {
		tasks, largest, questions, most, connections int
		alone                                        bool
	}{
		{tasks: 0},
		{tasks: 1, questions: 1, most: 1, connections: 1},
		{tasks: 64, questions: 1, most: 1, connections: 1},
		{tasks: 65, questions: 2, most: 2, connections: 2},
		{tasks: 150, questions: 3, most: 3, connections: 3},
		{tasks: 1000, questions: 16, most: 16, connections: 1 + viewHelpers},
		{tasks: 1000, questions: 16, most: 16, connections: 1, alone: true},
		{tasks: 150, largest: 20, questions: 7 + 7 + 3, most: 7 + 7 + 3 + 2, connections: 1 + 3 + 2 + 14},
	} {
		svc := startFacts(t, func(n int64) (map[string]any, bool) {
			if n%10 == 3 {
				return map[string]any{"ok": false, "err": "no such process of yours", "code": "not-found"}, false
			}
			return factsReply(false), false
		})
		svc.largest = tc.largest
		svc.alone.Store(tc.alone)
		link := svc.link()
		if tc.alone {
			_, _ = link.Facts(100, 7) // the link's own connection comes first
		}
		seen, err := link.View(viewTasks(tc.tasks), viewOver)
		if err != nil || len(seen) != tc.tasks {
			t.Fatalf("%+v: %d answers, %v", tc, len(seen), err)
		}
		for i := range seen {
			gone := i%10 == 2
			if seen[i].Gone != gone || !gone && (seen[i].Mountinfo != "row of "+strconv.Itoa(100+i) || seen[i].Tgid != int32(100+i) || seen[i].Start != "4242") { //nolint:gosec // a test number
				t.Fatalf("%+v: answer %d is %+v", tc, i, seen[i])
			}
		}
		if q, c := int(svc.several.Load()), int(svc.accepts.Load()); q < tc.questions || q > tc.most || c > tc.connections || svc.views.Load() != 0 {
			t.Fatalf("%+v: %d questions on %d connections", tc, q, c)
		}
		link.Close()
	}
}

// Questions are open side by side: the service answers none of them before every connection View may open has one.
func TestFactsLinkViewAsksSideBySide(t *testing.T) {
	var all sync.WaitGroup
	all.Add(1 + viewHelpers)
	svc := startFacts(t, func(n int64) (map[string]any, bool) {
		if n%int64(arbiter.MaxTasks) == 1 {
			all.Done()
			all.Wait()
		}
		return factsReply(false), false
	})
	link := svc.link()
	defer link.Close()
	if seen, err := link.View(viewTasks((1+viewHelpers)*arbiter.MaxTasks), viewOver); err != nil || len(seen) != (1+viewHelpers)*arbiter.MaxTasks {
		t.Fatalf("%d answers, %v", len(seen), err)
	}
}

// One task whose answer does not fit refuses: there is nothing left to halve, and no part of a table is an answer.
func TestFactsLinkViewOfATableTooLargeRefuses(t *testing.T) {
	svc := startFacts(t, func(int64) (map[string]any, bool) {
		return map[string]any{"ok": false, "err": "the mount table is too large to read", "code": "too-large"}, true
	})
	link := svc.link()
	defer link.Close()
	if seen, err := link.View(viewTasks(5), viewOver); seen != nil || !arbiter.IsCode(err, "too-large") {
		t.Fatalf("%v %v: want a too-large error", seen, err)
	}
}

// A service of an older kit refuses the question about several tasks. It is asked about each by itself, as an older core does, and
// answers whole tables; with many phones up it refuses one as too large, and so does the check.
func TestFactsLinkViewOfAnOlderService(t *testing.T) {
	const whole = "24 1 0:19 / / rw - overlay overlay rw\n"
	svc := startFacts(t, func(n int64) (map[string]any, bool) {
		if n == 1 {
			return map[string]any{"ok": false, "err": "no such process of yours", "code": "not-found"}, false
		}
		if n == 4 {
			return map[string]any{"ok": false, "err": "the mount table is too large to answer", "code": "too-large"}, true
		}
		reply := factsReply(false)
		reply["tgid"], reply["state"], reply["start"], reply["mountinfo"] = 77, "S", "4242", whole
		return reply, false
	})
	svc.old = true
	link := svc.link()
	defer link.Close()
	seen, err := link.View(viewTasks(3), viewOver)
	if err != nil || len(seen) != 3 || !seen[0].Gone || seen[1].Gone || seen[2].Mountinfo != whole || seen[2].Tgid != 77 || seen[2].State != "S" || seen[2].Start != "4242" {
		t.Fatalf("%+v %v", seen, err)
	}
	if svc.several.Load() != 1 || svc.views.Load() != 3 || svc.accepts.Load() != 2 {
		t.Fatalf("several=%d views=%d connections=%d, want 1, 3 and 2", svc.several.Load(), svc.views.Load(), svc.accepts.Load())
	}
	if seen, err = link.View(viewTasks(1), viewOver); seen != nil || !arbiter.IsCode(err, "too-large") {
		t.Fatalf("%v %v: want a too-large error", seen, err)
	}
	if _, err := link.Facts(9, 7); err != nil || svc.views.Load() != 4 {
		t.Fatalf("Facts asked for the view: %v", err)
	}
}

// A live thread the service could not read is no ended one: View answers an error for all of them, so the check refuses.
func TestFactsLinkViewWithAnUnreadableThreadRefuses(t *testing.T) {
	svc := startFacts(t, func(n int64) (map[string]any, bool) {
		if n == 2 {
			return map[string]any{"ok": false, "err": "that process could not be read", "code": "unreadable"}, false
		}
		return factsReply(false), false
	})
	link := svc.link()
	defer link.Close()
	if seen, err := link.View(viewTasks(3), viewOver); seen != nil || !arbiter.IsCode(err, "unreadable") {
		t.Fatalf("%v, err %v: want an unreadable error", seen, err)
	}
	if _, err := link.Facts(42, 7); err != nil {
		t.Fatal(err)
	}
}

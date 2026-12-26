package service

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net"
	"os"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/service/authz"
)

// said is the way on in the one JSON object of an answer.
func said(t *testing.T, answer string) nextstep.Said {
	t.Helper()
	var out nextstep.Said
	if err := json.Unmarshal([]byte(answer), &out); err != nil {
		t.Fatalf("%q: %v", answer, err)
	}
	return out
}

// Whatever a verb's handler gives back, the answer that the pipeline prints for it names the phone of the call: the handler may have built it from
// an error alone.
func TestAFailureThatThePipelinePrintsNamesThePhoneOfTheCall(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		handle func(*Request) (Reply, error)
		next   string
		or     string
	}{
		"a refusal it returned": {func(*Request) (Reply, error) {
			return Reply{}, Fail(ClassBusy, "held").WithStep(nextstep.Frostline("frame", "resume"))
		}, "frostline --device 'my phone' frame resume", ""},
		"a text that is a command": {func(*Request) (Reply, error) {
			f := Fail(ClassBusy, "held")
			f.Next = "frostline frame resume"
			return Reply{}, f
		}, "frostline --device 'my phone' frame resume", ""},
		"a file of the caller that was not written": {func(c *Request) (Reply, error) {
			return CallerIOFailure(io.Discard, true, errors.New("no space left")), nil
		}, "frostline --device 'my phone' status", ""},
		"a command that did not start": {func(*Request) (Reply, error) { return NotStarted(errors.New("no such file")), nil },
			"frostline --device 'my phone' status", "frostline doctor"},
		"a class with one step for every verb": {func(*Request) (Reply, error) { return FailCode(wire.CodeDeadline, "late").Outcome(), nil },
			"frostline --device 'my phone' status", ""},
		"another phone": {func(*Request) (Reply, error) {
			return Fail(ClassBusy, "theirs").WithStep(nextstep.Frostline("--device", "d2", "status")).Outcome(), nil
		}, "frostline --device d2 status", ""},
	} {
		var out strings.Builder
		native := Native{Name: "look", Handle: func(_ context.Context, c *Request) (Reply, error) { return tc.handle(c) }}
		server := &Server{cfg: Config{Log: slog.New(slog.NewTextHandler(io.Discard, nil)), Natives: &Natives{verbs: map[string]Native{"look": native}}}}
		req := &Request{Verb: "look", Device: "my phone", Stdout: &out, Stderr: io.Discard, Reply: wire.ReplyText, Output: wire.OutputJSON}
		reply, _, _ := server.dispatch(t.Context(), &Verb{Name: "look", Impl: ImplGo}, req, false, time.Now())
		got := said(t, out.String())
		if got.Next != tc.next || strings.Join(got.Or, ";") != tc.or {
			t.Errorf("%s: %s", name, out.String())
		}
		if tc.next != "frostline --device 'my phone' status" || len(reply.Err.Data) != 0 {
			if typed := said(t, string(reply.Err.Data)); typed.Next != tc.next {
				t.Errorf("%s: the typed error has %+v", name, typed)
			}
		}
	}
}

// refusedOn is what a caller of the phone d1 reads on stdout when the server refuses its call before any handler has it.
func refusedOn(t *testing.T, refuse func(*Server, *conn)) string {
	t.Helper()
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	end := func(fd int) *net.UnixConn {
		file := os.NewFile(uintptr(fd), "pair")
		defer func() { _ = file.Close() }()
		c, connErr := net.FileConn(file)
		if connErr != nil {
			t.Fatal(connErr)
		}
		return c.(*net.UnixConn) //nolint:forcetypeassert // a unix socket pair
	}
	server, err := wire.NewServerConn(end(fds[1]), time.Now().Add(5*time.Second))
	if err != nil {
		t.Fatal(err)
	}
	client := wire.NewClientConn(end(fds[0]))
	defer func() { _ = client.Close() }()
	refuse(&Server{cfg: Config{Log: slog.New(slog.NewTextHandler(io.Discard, nil))}}, &conn{w: server, device: "d1"})
	_ = server.Close()
	var out strings.Builder
	for {
		frame, _, err := client.Recv()
		if err != nil {
			t.Fatal(err)
		}
		switch f := frame.(type) {
		case wire.Out:
			out.Write(f.B64)
		case wire.Exit:
			return out.String()
		}
	}
}

func TestARefusalOfTheServerNamesThePhoneOfTheCall(t *testing.T) {
	t.Parallel()
	denied := &Denied{Denial: authz.Denial{Message: "not yours", Rule: "scope"}, Step: nextstep.Frostline("status")}
	for name, tc := range map[string]struct {
		refuse func(*Server, *conn)
		next   string
	}{
		"its own step": {func(s *Server, c *conn) {
			s.refuse(c, "tap", wire.OutputJSON, Fail(ClassUsage, "no").WithStep(nextstep.Frostline("look")))
		}, "frostline --device d1 look"},
		"the step of its class": {func(s *Server, c *conn) { s.refuse(c, "tap", wire.OutputJSON, Fail(ClassBusy, "busy")) }, "frostline --device d1 status"},
		"a call that is not theirs": {func(s *Server, c *conn) {
			s.deny(c, &wire.Call{Verb: "tap", Device: "d1", Output: wire.OutputJSON}, "ana", denied)
		}, "frostline --device d1 status"},
	} {
		if answer := refusedOn(t, tc.refuse); said(t, answer).Next != tc.next {
			t.Errorf("%s: %s", name, answer)
		}
	}
}

// What somebody wrote as text under next is a command or it goes to the words for a person: nobody pastes a sentence.
func TestATextThatIsNoCommandIsAHint(t *testing.T) {
	t.Parallel()
	f := Fail(ClassUsage, "no").WithStrings("or", []string{"frostline look", "press the button"})
	f.Next = "frostline status, then try again"
	f.SetText("hint", "it is late")
	got := f.For("d1").Said()
	if got.Next != "frostline --device d1 look" || got.Hint != "it is late; frostline status, then try again; press the button" || len(got.Or) != 0 {
		t.Fatalf("%+v", got)
	}
}

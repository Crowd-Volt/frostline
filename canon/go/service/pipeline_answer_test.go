package service

import (
	"bytes"
	"cmp"
	"context"
	"io"
	"log/slog"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
)

func answering(reply wire.ReplyMode, output wire.OutputMode) (*Server, *Request, *bytes.Buffer, *bytes.Buffer, *spoken) {
	var stdout, stderr bytes.Buffer
	req := &Request{Verb: "key", Stdout: &stdout, Stderr: &stderr, Reply: reply, Output: output}
	server := &Server{cfg: Config{Log: slog.New(slog.NewTextHandler(io.Discard, nil))}}
	said := req.listen()
	return server, req, &stdout, &stderr, said
}

func TestAFailureNobodyHeardIsAnsweredInTheCLIsWords(t *testing.T) {
	t.Parallel()
	server, req, stdout, stderr, said := answering(wire.ReplyText, wire.OutputJSON)
	out := Reply{Code: 3, Err: &wire.Error{Code: wire.CodeStaleSession, Message: "session is stale"}}
	server.answer(req, &out, said)
	want := `{"schema":"frostline.key/1","cmd":"key","error":"stale-session","message":"session is stale","next":"frostline status","hint":"the session changed: look at it, then repeat the call","ok":false}` + "\n"
	if stdout.String() != want || stderr.Len() != 0 || out.Code != 3 {
		t.Fatalf("stdout %q, stderr %q, exit %d", stdout.String(), stderr.String(), out.Code)
	}
}

func TestAnExitWithNoReplyAndAnErrorWithNoExitAreBothAnswered(t *testing.T) {
	t.Parallel()
	server, req, stdout, _, said := answering(wire.ReplyText, wire.OutputJSON)
	bare := Reply{Code: 125}
	server.answer(req, &bare, said)
	if !strings.Contains(stdout.String(), `"error":"device-failed","message":"key ended with exit 125 and no answer"`) || bare.Code != 125 {
		t.Fatalf("stdout %q, exit %d", stdout.String(), bare.Code)
	}
	server, req, stdout, _, said = answering(wire.ReplyText, wire.OutputJSON)
	silent := Reply{Err: &wire.Error{Code: wire.CodeBusy, Message: "the device is busy"}}
	server.answer(req, &silent, said)
	if !strings.Contains(stdout.String(), `"error":"busy"`) || silent.Code != 4 {
		t.Fatalf("stdout %q, exit %d", stdout.String(), silent.Code)
	}
}

// A tool's own exit with nothing on stdout is its whole answer: no JSON of the core's is added to what a caller parses.
func TestAProgramsOwnExitIsNotAnsweredForIt(t *testing.T) {
	t.Parallel()
	server, req, stdout, stderr, said := answering(wire.ReplyText, wire.OutputJSON)
	out := Reply{Code: 1, Own: true}
	server.answer(req, &out, said)
	if stdout.Len() != 0 || stderr.Len() != 0 || out.Code != 1 {
		t.Fatalf("stdout %q, stderr %q, exit %d", stdout.String(), stderr.String(), out.Code)
	}
}

func TestAnAnswerThatWasWrittenOrIsNotWantedIsLeftAlone(t *testing.T) {
	t.Parallel()
	failed := Reply{Code: 3, Err: &wire.Error{Code: wire.CodeNoSession, Message: "no app is running"}}
	for name, tc := range map[string]struct {
		stdout string
		reply  wire.ReplyMode
		output wire.OutputMode
		out    Reply
		speak  bool
	}{
		"the handler answered":  {out: failed, stdout: "its own\n", reply: wire.ReplyText, output: wire.OutputJSON, speak: true},
		"a typed reply":         {out: failed, reply: wire.ReplyTyped, output: wire.OutputJSON},
		"a call that succeeded": {out: Reply{Started: true}, reply: wire.ReplyText, output: wire.OutputJSON},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			server, req, stdout, _, said := answering(tc.reply, tc.output)
			if tc.speak {
				_, _ = req.Stdout.Write([]byte("its own\n"))
			}
			out := tc.out
			server.answer(req, &out, said)
			if stdout.String() != tc.stdout || out.Code != tc.out.Code {
				t.Fatalf("stdout %q, exit %d", stdout.String(), out.Code)
			}
		})
	}
}

func TestAHumanFailureThatSaidItsWordsOnStderrIsNotAnsweredTwice(t *testing.T) {
	t.Parallel()
	server, req, stdout, stderr, said := answering(wire.ReplyText, wire.OutputHuman)
	_, _ = req.Stderr.Write([]byte("x No such app\n"))
	out := Reply{Code: 7, Err: &wire.Error{Code: wire.CodeDeviceFailure, Message: "no such app"}}
	server.answer(req, &out, said)
	if stdout.Len() != 0 || stderr.String() != "x No such app\n" {
		t.Fatalf("stdout %q, stderr %q", stdout.String(), stderr.String())
	}
	// In JSON mode the answer is on stdout whatever stderr holds: a script reads only stdout.
	server, req, stdout, _, said = answering(wire.ReplyText, wire.OutputJSON)
	_, _ = req.Stderr.Write([]byte("a note\n"))
	server.answer(req, &out, said)
	if !strings.Contains(stdout.String(), `"message":"no such app"`) {
		t.Fatalf("stdout %q", stdout.String())
	}
}

func TestAHumanFailureIsAnsweredOnStderr(t *testing.T) {
	t.Parallel()
	server, req, stdout, stderr, said := answering(wire.ReplyText, wire.OutputHuman)
	out := Reply{Code: 3, Err: &wire.Error{Code: wire.CodeNoSession, Message: "no app is running"}}
	server.answer(req, &out, said)
	if stdout.Len() != 0 || stderr.String() != "frostline: no app is running\n" {
		t.Fatalf("stdout %q, stderr %q", stdout.String(), stderr.String())
	}
}

// How a call's time ended does not change an answer the caller already has: only a call without its whole, good answer is told so.
func TestTheDeadlineDoesNotChangeAWholeAnswer(t *testing.T) {
	t.Parallel()
	late, stop := context.WithDeadline(t.Context(), time.Now().Add(-time.Second))
	defer stop()
	<-late.Done()
	for name, tc := range map[string]struct {
		stdout string
		output wire.OutputMode
		reply  wire.ReplyMode
		verb   Verb
		native Native
		out    Reply
		whole  bool
	}{
		"ok, in one line":               {stdout: `{"cmd":"up","ok":true}` + "\n", output: wire.OutputJSON, whole: true},
		"ok, not yet flushed":           {stdout: `{"ok":true}`, output: wire.OutputJSON, whole: true},
		"a step, then ok":               {stdout: `{"step":1}` + "\n" + `{"ok":true}` + "\n", output: wire.OutputJSON, whole: true},
		"ok, then a step without it":    {stdout: `{"ok":true}` + "\n" + `{"step":2}` + "\n", output: wire.OutputJSON},
		"half a line":                   {stdout: `{"ok":true,"app":`, output: wire.OutputJSON},
		"nothing":                       {output: wire.OutputJSON},
		"an answer that is not ok":      {stdout: `{"ok":false}` + "\n", output: wire.OutputJSON},
		"ok, but the call failed after": {stdout: `{"ok":true}` + "\n", output: wire.OutputJSON, out: Reply{Code: 8}},
		"words for a person":            {stdout: "Settings is on screen\n", output: wire.OutputHuman, whole: true},
		"no words for a person":         {output: wire.OutputHuman},
		"records until the time ends":   {stdout: `{"ok":true}` + "\n", output: wire.OutputJSON, native: Native{Stream: true}},
		"a typed result":                {reply: wire.ReplyTyped, out: Reply{Result: []byte(`{}`)}, whole: true},
		"no typed result":               {reply: wire.ReplyTyped},
		"a program that ended well":     {verb: Verb{Impl: ImplLegacy}, reply: wire.ReplyTyped, whole: true},
		"a program that was stopped":    {verb: Verb{Impl: ImplLegacy}, reply: wire.ReplyTyped, out: Reply{Code: 143}},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			server, req, _, _, said := answering(cmp.Or(tc.reply, wire.ReplyText), tc.output)
			if said != nil {
				_, _ = req.Stdout.Write([]byte(tc.stdout))
			}
			out := tc.out
			out.Started = true
			if got := answered(&tc.verb, tc.native, &out, said); got != tc.whole {
				t.Fatalf("answered = %v, want %v", got, tc.whole)
			}
			if settled := server.settle(late, out, true); settled.Err == nil {
				t.Fatal("a call without its answer is not told that its time ended")
			}
		})
	}
}

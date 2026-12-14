package service

import (
	"bytes"
	"io"
	"log/slog"
	"strings"
	"testing"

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
	want := `{"schema":"frostline.key/1","cmd":"key","error":"stale-session","message":"session is stale","next":"frostline status   (the session changed), then repeat","ok":false}` + "\n"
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

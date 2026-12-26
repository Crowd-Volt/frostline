package rn

import (
	"bufio"
	"encoding/json"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"

	"frostline/internal/metrolog"
)

// serveControl answers every question to a session's control socket with answer.
func serveControl(t *testing.T, socket, answer string) {
	t.Helper()
	serveControlOf(t, socket, map[string]string{"": answer})
}

// serveControlOf answers each question by its first word, "" for any other.
func serveControlOf(t *testing.T, socket string, answers map[string]string) {
	t.Helper()
	listener, err := new(net.ListenConfig).Listen(t.Context(), "unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	go func() {
		for {
			conn, err := listener.Accept()
			if err != nil {
				return
			}
			line, _ := bufio.NewReader(conn).ReadString('\n')
			word, _, _ := strings.Cut(strings.TrimSpace(line), " ")
			answer, known := answers[word]
			if !known {
				answer = answers[""]
			}
			_, _ = conn.Write([]byte(answer + "\n"))
			_ = conn.Close()
		}
	}()
}

// The console of a device is Metro's log of its running session, and asking for it makes nothing.
func TestTheConsoleLogIsTheRunningSessions(t *testing.T) {
	home, err := os.MkdirTemp("", "rn") // a socket's path has a short limit
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(home) })
	env := &Env{Home: home, Device: "ada", Getenv: func(string) string { return "" }}
	if got := env.Console(t.Context()).Path; got != "" {
		t.Fatalf("no session: %q", got)
	}
	if left, _ := os.ReadDir(home); len(left) != 0 {
		t.Fatalf("a read made %v", left)
	}
	dir, err := env.stateDirectory()
	if err != nil {
		t.Fatal(err)
	}
	serveControl(t, filepath.Join(dir, "control"), `{"ok":true,"metro_log":"/work/metro.log"}`)
	if got := env.Console(t.Context()).Path; got != "/work/metro.log" {
		t.Fatalf("console %q", got)
	}
	if other := (&Env{Home: home, Device: "lin", Getenv: env.Getenv}).Console(t.Context()).Path; other != "" {
		t.Fatalf("another device has %q", other)
	}
}

// `frostline logs` of an app from Metro has what Metro wrote for it, and the last JavaScript error by name.
func TestTheScriptLogHasWhatMetroWrote(t *testing.T) {
	home, err := os.MkdirTemp("", "rn")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(home) })
	env := &Env{Home: home, Device: "ada", Getenv: func(string) string { return "" }}
	const answer = `{"ok":true,"source":"js","lines":[]}` + "\n"
	if got := string(env.Tell(t.Context(), []byte(answer), nil)); got != answer {
		t.Fatalf("no session: %s", got)
	}
	log := filepath.Join(home, "metro.log")
	if err = os.WriteFile(log, []byte("iOS Bundled 8ms index.ts (1 module)\n LOG  one\n LOG  two\n ERROR  [TypeError: x]\n\nCall Stack\n  go (src/a.ts:4:2)\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	dir, err := env.stateDirectory()
	if err != nil {
		t.Fatal(err)
	}
	serveControl(t, filepath.Join(dir, "control"), `{"ok":true,"metro_log":"`+log+`"}`)
	const told = `"js_error":{"message":"TypeError: x","at":"src/a.ts:4"},"console_log":"`
	const rows = `","console":[{"level":"log","message":"two"},{"level":"error","message":"TypeError: x","at":"src/a.ts:4","stack":["go (src/a.ts:4:2)"]}]}` + "\n"
	if got, want := string(env.Tell(t.Context(), []byte(answer), Words{"tail": []byte("2")})), answer[:len(answer)-2]+","+told+log+rows; got != want {
		t.Fatalf("got  %s\nwant %s", got, want)
	}
	if failed := `{"ok":false,"error":"no-session"}`; string(env.Tell(t.Context(), []byte(failed), nil)) != failed {
		t.Fatal("a failed answer was changed")
	}
}

func TestOfScript(t *testing.T) {
	for _, c := range []struct {
		args Words
		want bool
	}{
		{nil, true}, {Words{"js": []byte("true"), "native": []byte("false")}, true}, {Words{"source": []byte(`"js"`)}, true}, {Words{"source": []byte(`"native"`)}, false},
		{Words{"native": []byte("true")}, false}, {Words{"app_stdout": []byte("true")}, false}, {Words{"run": []byte(`"r1"`)}, false}, {Words{"launcher": []byte("true")}, false},
	} {
		if got := OfScript(c.args); got != c.want {
			t.Errorf("%s: %v", c.args, got)
		}
	}
}

func TestTheAnswerOfUpNamesTheErrorInMetrosLog(t *testing.T) {
	log := filepath.Join(t.TempDir(), "metro.log")
	for wrote, want := range map[string]string{
		"iOS Bundled 8ms index.ts (1 module)\n LOG  one\n":                                                        `{"metro_log":"LOG","ok":true}`,
		"iOS Bundled 8ms index.ts (1 module)\n ERROR  [TypeError: x] \n\nCall Stack\n  <global> (src/a.ts:4:2)\n": `{"js_error":{"message":"TypeError: x","at":"src/a.ts:4"},"metro_log":"LOG","ok":true}`,
	} {
		if err := os.WriteFile(log, []byte(wrote), 0o600); err != nil {
			t.Fatal(err)
		}
		result := map[string]any{"ok": true, "metro_log": log}
		(&Env{}).sayError(t.Context(), result, metrolog.Source{Path: log})
		if said, _ := json.Marshal(result); strings.Replace(string(said), log, "LOG", 1) != want {
			t.Errorf("got %s, want %s", said, want)
		}
	}
	bare := map[string]any{"ok": true}
	if (&Env{}).sayError(t.Context(), bare, metrolog.Source{}); len(bare) != 1 {
		t.Errorf("without a Metro of ours: %v", bare)
	}
}

// A run asks for the lines of an error by the name of its phone alone; without a session, or without a home, the log stays as it is.
func TestTheLinesOfAnErrorByTheNameOfThePhone(t *testing.T) {
	home, err := os.MkdirTemp("", "rn")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(home) })
	t.Setenv("XDG_STATE_HOME", "")
	dir, err := (&Env{Home: home, Device: "ada"}).stateDirectory()
	if err != nil {
		t.Fatal(err)
	}
	serveControl(t, filepath.Join(dir, "control"), `{"ok":true,"source":"go();","stack":["src/a.ts:21"],"rows":["go (src/a.ts:21:3)"]}`)
	const log = `{"lines":[{"message":"x","stack":["go (index.bundle:1:2)"]}]}`
	places := Places(func() (string, error) { return home, nil })
	if got := string(places(t.Context(), "ada", []byte(log))); !strings.Contains(got, `"at":"src/a.ts:21","code":"go();"`) {
		t.Errorf("named: %s", got)
	}
	if got := string(places(t.Context(), "lin", []byte(log))); got != log {
		t.Errorf("another phone: %s", got)
	}
	if got := string(Places(func() (string, error) { return "", os.ErrNotExist })(t.Context(), "ada", []byte(log))); got != log {
		t.Errorf("no home: %s", got)
	}
}

// The error of an app that died at its start stands in Metro's log without a place, and in the answer with it: js_error has it too. Of another
// error the answer knows none.
func TestTheErrorOfAStartHasThePlaceOfTheAnswer(t *testing.T) {
	log := filepath.Join(t.TempDir(), "metro.log")
	if err := os.WriteFile(log, []byte(" ERROR  [runtime not ready]: TypeError: x is undefined\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	for message, at := range map[string]string{"The app opened and stopped with an error: TypeError: x is undefined, src/a.ts:21.": "src/a.ts:21", "The app shows another error": ""} {
		result := map[string]any{"error": "js-error", "message": message, "at": "src/a.ts:21", "code": "x.y;", "metro_log": log}
		(&Env{}).sayError(t.Context(), result, metrolog.Source{Path: log})
		said, _ := result["js_error"].(*metrolog.Error)
		if said == nil || said.Message != "TypeError: x is undefined" || said.At != at || (said.Code != "") != (at != "") {
			t.Errorf("%s: %v", message, said)
		}
	}
}

// Two phones that show one project have one Metro log. `logs` and `rn up` of phone ada name an error as hers only when she has it too, from
// whichever side it is known, and else say of whom it may be.
func TestAnErrorOfTheOtherPhoneIsNotNamedAsThisOnes(t *testing.T) {
	const (
		wrote  = "iOS Bundled 8ms index.ts (1 module)\n ERROR  [TypeError: x is undefined]\n"
		mine   = `"js_error":{"message":"TypeError: x is undefined"`
		theirs = `"unsure_js_error":{"why_unsure":"the project's JavaScript log is shared by 2 phones (ada, b), and neither this phone's own log nor its screen has this error: it may be another phone's","message":"TypeError: x is undefined"}`
		calm   = `{"ok":true,"lines":[],"labels":[{"label":"Aloe"}]}`
		plain  = `{"ok":true,"source":"js","lines":[]}`
		frames = `{"methodName":"go","file":"http://h/index.bundle","lineNumber":1,"column":2}`
	)
	for name, c := range map[string]struct{ logs, look, errors, phones, want, up string }{
		"nobody has it":          {calm, calm, `{"ok":true,"errors":[{"message":"TypeError: another","frames":[]}]}`, `["ada","b"]`, theirs, theirs},
		"in her own log":         {`{"ok":true,"lines":[{"message":"[TypeError: x is undefined]"}]}`, calm, `{"ok":false}`, `["ada","b"]`, mine, mine},
		"on her screen":          {calm, `{"ok":true,"labels":[{"label":"!, x is undefined"}]}`, `{"ok":false}`, `["ada","b"]`, mine, mine},
		"her app says so itself": {calm, calm, `{"ok":true,"errors":[{"message":"TypeError: x is undefined","frames":[` + frames + `]}]}`, `["ada","b"]`, mine + `,"at":"src/a.ts:21","code":"go();"}`, mine + `,"at":"src/a.ts:21","code":"go();"}`},
		"she is alone":           {"", "", `{"ok":true,"errors":[{"message":"TypeError: x is undefined","frames":[` + frames + `]}]}`, `["ada"]`, mine + `,"at":"src/a.ts:21"`, mine + `,"at":"src/a.ts:21"`},
	} {
		home, err := os.MkdirTemp("", "rn")
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = os.RemoveAll(home) })
		keepText(t, filepath.Join(home, "logs"), c.logs)
		keepText(t, filepath.Join(home, "look"), c.look)
		log := filepath.Join(home, "metro.log")
		keepText(t, log, wrote)
		env := &Env{Home: home, Device: "ada", Getenv: func(string) string { return "" },
			CLI: CLI{Argv: []string{"/bin/sh", "-c", `test -s "$0/$1" || echo "$1" >> "$0/asked"; cat "$0/$1"`, home}}}
		dir, err := env.stateDirectory()
		if err != nil {
			t.Fatal(err)
		}
		status := `{"ok":true,"metro_log":"` + log + `","metro_phones":` + c.phones + `,"metro_loaded":0}`
		serveControlOf(t, filepath.Join(dir, "control"), map[string]string{"status": status, "errors": c.errors, "symbolicate": `{"ok":true,"source":"go();","stack":["src/a.ts:21"],"rows":[]}`})
		if got := string(env.Tell(t.Context(), []byte(plain), nil)); !strings.Contains(got, c.want) || strings.Contains(got, `"console_phones":["ada","b"]`) != strings.Contains(c.phones, "b") {
			t.Errorf("%s: logs %s", name, got)
		}
		result := map[string]any{"ok": true, "metro_log": log}
		env.sayError(t.Context(), result, metrolog.Source{Path: log, Phones: words(anyList(t, c.phones))})
		if got, _ := json.Marshal(result); !strings.Contains(string(got), c.up) {
			t.Errorf("%s: rn up %s", name, got)
		}
		if _, err = os.Stat(filepath.Join(home, "asked")); err == nil {
			t.Errorf("%s: a phone that is alone was asked", name)
		}
	}
	home, err := os.MkdirTemp("", "rn")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(home) })
	env := &Env{Home: home, Device: "ada", Getenv: func(string) string { return "" }}
	dir, err := env.stateDirectory()
	if err != nil {
		t.Fatal(err)
	}
	serveControl(t, filepath.Join(dir, "control"), `{"ok":true,"errors":[{"message":"TypeError: x","time":1798266108407.24},{"message":"TypeError: y"}]}`)
	if own := env.OwnErrors(t.Context()); len(own) != 2 || own[0].When.UnixMilli() != 1798266108407 || !own[1].When.IsZero() {
		t.Errorf("when they were printed: %+v", own)
	}
	// An app that died of the error and says so in the answer has it, whatever its log and its screen say by now.
	log := filepath.Join(t.TempDir(), "metro.log")
	keepText(t, log, wrote)
	died := map[string]any{"error": "js-error", "message": "The app opened and stopped with an error: TypeError: x is undefined, src/a.ts:4.", "at": "src/a.ts:4", "metro_log": log}
	(&Env{Home: t.TempDir(), CLI: CLI{Argv: []string{"/bin/false"}}}).sayError(t.Context(), died, metrolog.Source{Path: log, Phones: []string{"ada", "b"}})
	if said, _ := died["js_error"].(*metrolog.Error); said == nil || said.At != "src/a.ts:4" {
		t.Errorf("died: %v", died)
	}
	other := &metrolog.Unsure{Why: "it may be another phone's", Error: metrolog.Error{Message: "TypeError: x"}}
	var said strings.Builder
	(&Env{IO: IO{Stderr: &said}, Getenv: func(string) string { return "" }}).humanSummary(map[string]any{"ok": true, "forwards": []any{map[string]any{}}, "unsure_js_error": other})
	if text := said.String(); !strings.Contains(text, "Metro's log has a JavaScript error: TypeError: x (it may be another phone's)") {
		t.Errorf("for a person: %s", text)
	}
}

// Her own log still has an error from before her app was loaded, the other phone has the same one since, at another place. And where she has it
// herself, `logs` and `rn up` name her own place.
func TestTheSameErrorOnTheOtherPhoneSinceHerLoad(t *testing.T) {
	const (
		load  = "iOS Bundled 8ms index.ts (1 module)\n"
		older = load + " ERROR  [TypeError: x is undefined]\n" + load
		wrote = older + " ERROR  [TypeError: x is undefined]\n\nCall Stack\n  go (src/b.ts:4:2)\n"
		plain = `{"ok":true,"source":"js","lines":[]}`
	)
	for errors, want := range map[string]string{
		`{"ok":true,"errors":[]}`: `"unsure_js_error":{"why_unsure":"the project's JavaScript log is shared by 2 phones (ada, b), and this phone's own log has this error, but maybe only from before its app was loaded`,
		`{"ok":true,"errors":[{"message":"TypeError: x is undefined","frames":[{"methodName":"go","file":"http://h/index.bundle","lineNumber":1,"column":2}]}]}`: `"js_error":{"message":"TypeError: x is undefined","at":"src/a.ts:21","code":"go();"}`,
	} {
		home, err := os.MkdirTemp("", "rn")
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = os.RemoveAll(home) })
		keepText(t, filepath.Join(home, "logs"), `{"ok":true,"lines":[{"message":"[TypeError: x is undefined]"}]}`)
		keepText(t, filepath.Join(home, "look"), `{"ok":true,"labels":[{"label":"Aloe"}]}`)
		log := filepath.Join(home, "metro.log")
		keepText(t, log, wrote)
		env := &Env{Home: home, Device: "ada", Getenv: func(string) string { return "" }, CLI: CLI{Argv: []string{"/bin/sh", "-c", `cat "$0/$1"`, home}}}
		dir, err := env.stateDirectory()
		if err != nil {
			t.Fatal(err)
		}
		status := `{"ok":true,"metro_log":"` + log + `","metro_phones":["ada","b"],"metro_loaded":` + strconv.Itoa(len(older)) + `}`
		serveControlOf(t, filepath.Join(dir, "control"), map[string]string{"status": status, "errors": errors, "symbolicate": `{"ok":true,"source":"go();","stack":["src/a.ts:21"],"rows":[]}`})
		if got := string(env.Tell(t.Context(), []byte(plain), nil)); !strings.Contains(got, want) {
			t.Errorf("logs %s", got)
		}
		result := map[string]any{"ok": true, "metro_log": log}
		env.sayError(t.Context(), result, metrolog.Source{Path: log, Phones: []string{"ada", "b"}, Loaded: int64(len(older))})
		if got, _ := json.Marshal(result); !strings.Contains(string(got), want) {
			t.Errorf("rn up %s", got)
		}
	}
	// she died of it: her own place, though the other phone's row has one too
	log := filepath.Join(t.TempDir(), "metro.log")
	keepText(t, log, wrote)
	died := map[string]any{"error": "js-error", "message": "The app opened and stopped with an error: TypeError: x is undefined, src/a.ts:4.", "at": "src/a.ts:4", "code": "x.go();", "metro_log": log}
	(&Env{Home: t.TempDir(), CLI: CLI{Argv: []string{"/bin/false"}}}).sayError(t.Context(), died, metrolog.Source{Path: log, Phones: []string{"ada", "b"}, Loaded: int64(len(older))})
	if said, _ := died["js_error"].(*metrolog.Error); said == nil || said.At != "src/a.ts:4" || said.Code != "x.go();" {
		t.Errorf("died: %v", died)
	}
}

func anyList(t *testing.T, raw string) (list any) {
	t.Helper()
	if err := json.Unmarshal([]byte(raw), &list); err != nil {
		t.Fatal(err)
	}
	return list
}

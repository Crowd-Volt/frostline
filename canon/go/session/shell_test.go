package session

import (
	"strings"
	"testing"
)

const me = 1000

// table is a machine's processes: "pid parent comm argv..." a line; "@tty" marks a leader of a terminal of its own, "+tty" a process on
// its parent's terminal, "typed" a server whose standard input is a terminal, "uid=N" another account's.
func table(t *testing.T, lines string) processes {
	t.Helper()
	all := map[int]process{}
	for _, line := range strings.Split(strings.TrimSpace(lines), "\n") {
		words := strings.Fields(line)
		p := process{uid: me, piped: true}
		p.pid, p.parent = number(t, words[0]), number(t, words[1])
		p.started, p.comm, p.leader = int64(p.pid), strings.ReplaceAll(words[2], "_", " "), 1
		for _, word := range words[3:] {
			switch {
			case word == "@tty":
				p.tty, p.leader = 34816+p.pid, p.pid
			case word == "+tty":
				p.tty, p.leader = 34816, 1
			case word == "typed":
				p.piped = false
			case strings.HasPrefix(word, "uid="):
				p.uid = number(t, strings.TrimPrefix(word, "uid="))
			case strings.HasPrefix(word, "started="):
				p.started = int64(number(t, strings.TrimPrefix(word, "started=")))
			default:
				p.argv = append(p.argv, word)
			}
		}
		if len(p.argv) == 0 {
			p.argv = []string{p.comm}
		}
		all[p.pid] = p
	}
	return func(pid int) (process, bool) { p, ok := all[pid]; return p, ok }
}

func number(t *testing.T, word string) int {
	t.Helper()
	n := 0
	for _, r := range word {
		if r < '0' || r > '9' {
			t.Fatalf("not a number: %q", word)
		}
		n = n*10 + int(r-'0')
	}
	return n
}

// Who is told an agent session, and who never is. The call's process is always 900.
// among are the MCP servers of a case: session, process.
type among = map[string]int

func TestShellOf(t *testing.T) {
	for name, c := range map[string]struct {
		servers among
		lines   string
		want    ID
	}{
		"the agent's shell": {want: "a", servers: among{"a": 110}, lines: `
			100 50 claude @tty
			110 100 frostline
			120 100 bash bash -c TEXT
			900 120 frostline`},
		"a make and a script under the agent's shell": {want: "a", servers: among{"a": 110}, lines: `
			100 50 claude +tty
			110 100 frostline
			120 100 bash bash -lc TEXT +tty
			130 120 make +tty
			140 130 sh sh -e ./run.sh +tty
			900 140 frostline +tty`},
		"a command the agent runs on a terminal of its own": {want: "a", servers: among{"a": 110}, lines: `
			100 50 codex
			110 100 frostline
			120 100 bash bash -lc TEXT @tty
			900 120 frostline +tty`},
		"a server the agent started through a shell": {want: "a", servers: among{"a": 111}, lines: `
			100 50 claude
			110 100 sh sh -c TEXT
			111 110 frostline
			120 100 bash bash -c TEXT
			900 120 frostline`},
		"another agent that the agent's shell started": {want: "b", servers: among{"a": 110, "b": 210}, lines: `
			100 50 claude
			110 100 frostline
			120 100 bash bash -c TEXT
			200 120 claude
			210 200 frostline
			220 200 bash bash -c TEXT
			900 220 frostline`},
		"a second server that the agent's own shell pipes to": {want: "a", servers: among{"a": 110, "b": 121}, lines: `
			100 50 claude
			110 100 frostline
			120 100 bash bash -c TEXT
			121 120 frostline
			130 100 bash bash -c TEXT
			900 130 frostline`},

		"a person's shell beside the agent": {servers: among{"a": 110}, lines: `
			40 1 bash bash @tty
			100 40 claude +tty
			110 100 frostline
			900 40 frostline +tty`},
		"a person's terminal in the editor that runs the agent": {servers: among{"a": 110}, lines: `
			100 50 zed
			110 100 frostline
			120 100 zsh -zsh @tty
			900 120 frostline +tty`},
		"a make in a person's terminal in the editor that runs the agent": {servers: among{"a": 110}, lines: `
			100 50 idea
			110 100 frostline
			120 100 bash bash --rcfile FILE -i @tty
			130 120 make +tty
			140 130 sh sh -c TEXT +tty
			900 140 frostline +tty`},
		"a shell that a person started in that terminal": {servers: among{"a": 110}, lines: `
			100 50 idea
			110 100 frostline
			120 100 sh sh -c TEXT @tty
			130 120 zsh zsh -i +tty
			900 130 frostline +tty`},
		"any program that leads a terminal": {servers: among{"a": 110}, lines: `
			100 50 idea
			110 100 frostline
			120 100 newshell @tty
			900 120 frostline +tty`},
		"another agent's shell": {want: "b", servers: among{"a": 110, "b": 210}, lines: `
			100 50 claude
			110 100 frostline
			200 50 claude
			210 200 frostline
			220 200 bash bash -c TEXT
			900 220 frostline`},
		"an agent without a server of ours": {servers: among{"a": 110}, lines: `
			100 50 claude
			110 100 frostline
			200 50 claude
			220 200 bash bash -c TEXT
			900 220 frostline`},
		"one program that runs two agents": {servers: among{"a": 110, "b": 111}, lines: `
			100 50 codex
			110 100 frostline
			111 100 frostline
			120 100 bash bash -c TEXT
			900 120 frostline`},
		"one ssh connection": {servers: among{"a": 110}, lines: `
			100 50 sshd-session
			110 100 frostline
			120 100 bash bash -c TEXT
			900 120 frostline`},
		"one ssh connection of an older sshd": {servers: among{"a": 110}, lines: `
			100 50 sshd
			109 100 bash bash -c TEXT
			110 109 frostline
			120 100 bash bash -c TEXT
			900 120 frostline`},
		"one service manager": {servers: among{"a": 110}, lines: `
			100 1 systemd
			110 100 frostline
			900 100 frostline`},
		"one terminal multiplexer": {servers: among{"a": 110}, lines: `
			100 1 tmux:_server
			110 100 frostline
			120 100 bash bash -c TEXT @tty
			900 120 frostline +tty`},
		"serve, which calls for every laptop": {servers: among{"a": 110}, lines: `
			100 50 frostline
			110 100 frostline
			900 100 frostline`},
		"a server a person typed": {servers: among{"a": 110}, lines: `
			100 50 kitty
			110 100 frostline typed
			120 100 bash bash -c TEXT
			900 120 frostline`},
		"a server a person typed behind a pipe": {servers: among{"a": 110}, lines: `
			100 50 kitty
			105 100 bash bash @tty
			110 105 frostline +tty
			120 100 bash bash -c TEXT
			900 120 frostline`},
		"the MCP server's own call": {servers: among{"a": 110}, lines: `
			100 50 claude
			110 100 frostline
			900 110 frostline`},
		"the MCP server itself": {servers: among{"a": 900}, lines: `
			100 50 claude
			900 100 frostline`},
		"a command that outlived its shell": {servers: among{"a": 110}, lines: `
			100 50 claude
			110 100 frostline
			900 1 frostline`},
		"another account's agent": {servers: among{"a": 110}, lines: `
			100 50 claude uid=1001
			110 100 frostline uid=1001
			120 100 sudo
			900 120 frostline`},
		"a parent's number that was given again": {servers: among{"a": 110}, lines: `
			100 50 claude
			110 100 frostline
			120 100 bash bash -c TEXT started=2000
			900 120 frostline`},
	} {
		t.Run(name, func(t *testing.T) {
			at := table(t, c.lines)
			var records []*Record
			for id, pid := range c.servers {
				began := int64(pid)
				records = append(records, &Record{ID: ID(id), PID: pid, PIDStart: &began})
			}
			got, _ := shellOf(records, 900, at)
			switch {
			case got == nil && c.want != "":
				t.Errorf("no session, want %s", c.want)
			case got != nil && got.ID != c.want:
				t.Errorf("session %s, want %q", got.ID, c.want)
			}
		})
	}
}

// A command is typed when only shells with a line, or a limit, stand between it and the agent: the answer to a script stays whole.
func TestTypedByTheAgent(t *testing.T) {
	for between, want := range map[string]bool{
		"":                                      true, // the agent starts the program itself
		"120 100 bash bash -c TEXT":             true,
		"120 100 bash bash -lc TEXT":            true,
		"120 100 bash /bin/bash -c -l TEXT":     true,
		"120 100 zsh zsh":                       true, // a shell that reads its lines from the agent
		"120 100 bash bash -o pipefail -c TEXT": true,
		"120 100 bash bash --norc -c TEXT":      true,
		"120 100 bash bash --rcfile F -i":       true,
		"120 100 bash bash -c TEXT/130 120 timeout timeout 60 frostline":       true,
		"120 100 bash bash -c TEXT/130 120 bash bash -c TEXT":                  true,
		"120 100 bash bash e2e.sh":                                             false,
		"120 100 bash bash e2e.sh -c x":                                        false,
		"120 100 bash bash -e e2e.sh":                                          false,
		"120 100 bash bash --norc e2e.sh":                                      false,
		"120 100 bash bash -o pipefail e2e.sh":                                 false,
		"120 100 bash bash -c TEXT/130 120 bash /bin/bash ./e2e.sh":            false,
		"120 100 bash bash -c TEXT/130 120 npm npm test/140 130 sh sh -c TEXT": false,
		"120 100 python3 python3 -c TEXT":                                      false,
	} {
		lines, parent := "100 50 claude\n110 100 frostline\n", "100"
		if between != "" {
			lines += strings.ReplaceAll(between, "/1", "\n1") + "\n"
			last := between[strings.LastIndex(between, "/1")+1:]
			parent, _, _ = strings.Cut(last, " ")
		}
		began := int64(110)
		got, typed := shellOf([]*Record{{ID: "a", PID: 110, PIDStart: &began}}, 900, table(t, lines+"900 "+parent+" frostline"))
		if got == nil || typed != want {
			t.Errorf("%q: session %v, typed %v, want %v", between, got, typed, want)
		}
	}
	if (*Store)(nil).Typed(1) {
		t.Error("typed without a store")
	}
}

// A server that ended and whose process number another process has now is nobody's.
func TestShellOfAServerThatEnded(t *testing.T) {
	began := int64(1)
	at := table(t, `
		100 50 claude
		110 100 frostline
		120 100 bash bash -c TEXT
		900 120 frostline`)
	if got, _ := shellOf([]*Record{{ID: "a", PID: 110, PIDStart: &began}}, 900, at); got != nil {
		t.Errorf("session %s of a process that began at another time", got.ID)
	}
	if got, _ := shellOf([]*Record{{ID: "a", PID: 110}}, 900, at); got != nil {
		t.Errorf("session %s of a record without a start time", got.ID)
	}
}

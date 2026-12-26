package session

import (
	"slices"
	"strings"
)

// process is what the kernel says of one process: who started it, when, and whether a person's terminal is its own.
type process struct {
	comm    string
	argv    []string
	pid     int
	parent  int
	leader  int // the process that leads its POSIX session
	tty     int // its controlling terminal, 0 for none
	started int64
	uid     int
	// piped says its standard input is no terminal: an agent speaks to its MCP server through a pipe or a socket.
	piped bool
}

// processes reads one process now, false when it is gone or cannot be read.
type processes func(pid int) (process, bool)

// maxParents bounds the walk up a process's parents.
const maxParents = 64

// ShellOf is the agent session whose agent started process pid from a shell of its own, nil for none. An agent starts two things
// from one process of its own: its MCP server (`frostline mcp`, whose record names its process) and its shell commands. So a process
// is of the session whose server was started by the nearest of its parents that started one. The kernel says all of it (parents,
// start times, terminals), nothing a caller can put into its environment.
//
// Nobody is told a session when it is not certain: two servers of one parent (a program that runs several agents), a terminal
// between the process and that parent (a person's own shell in an editor that also runs an agent), a parent that starts everybody's
// processes (sshd, the init), a server a person typed into a terminal, a process of the MCP server itself, a record of another PID
// namespace, or a record or process that cannot be read.
func (s *Store) ShellOf(pid int) *Record {
	record, _ := s.shellOf(pid)
	return record
}

// Typed says that the agent itself typed the command that process pid is, into a shell of its own (ShellOf): between the two are only
// shells that run a line they were given, no script file and no other program. A script that reads an answer is not an agent that does.
func (s *Store) Typed(pid int) bool {
	_, typed := s.shellOf(pid)
	return typed
}

func (s *Store) shellOf(pid int) (*Record, bool) {
	if s == nil || s.unopened() || !canWatchProcesses {
		return nil, false
	}
	all, err := s.records()
	if err != nil {
		return nil, false
	}
	var served []*Record
	here := pidNamespace(pid)
	for _, f := range all {
		if r := f.record; r.PID > 0 && r.PIDNS == here && here != "" && r.LeftPID != r.PID {
			served = append(served, r)
		}
	}
	return shellOf(served, pid, readProcess)
}

// Served says that some agent session of the account is connected now: only then can a process be of one (ShellOf).
func (s *Store) Served() bool {
	if s == nil || s.unopened() {
		return false
	}
	all, err := s.records()
	return err == nil && slices.ContainsFunc(all, func(f filed) bool {
		connected, _ := Connected(f.record)
		return connected && f.record.LeftPID != f.record.PID
	})
}

// host is the process of an agent and how its MCP server hangs under it: by how many wrapping shells.
type host struct {
	record *Record
	pid    int
	steps  int
}

func shellOf(records []*Record, pid int, at processes) (found *Record, typed bool) {
	self, ok := at(pid)
	if !ok {
		return nil, false
	}
	servers := map[int]bool{}
	var hosts []host
	for _, r := range records {
		server, ok := at(r.PID)
		if !ok || r.PIDStart == nil || server.started != *r.PIDStart || !server.piped || server.uid != self.uid {
			continue // gone, another process of that number, or one a person typed
		}
		servers[server.pid] = true
		if h, steps, found := agentOf(&server, at); found {
			hosts = append(hosts, host{record: r, pid: h, steps: steps})
		}
	}
	if servers[self.pid] || len(hosts) == 0 {
		return nil, false
	}
	child := self
	typed = true
	for range maxParents {
		parent, ok := parentOf(&child, at)
		if !ok || parent.uid != self.uid || servers[parent.pid] {
			return nil, false
		}
		under := slices.DeleteFunc(slices.Clone(hosts), func(h host) bool { return h.pid != parent.pid })
		if len(under) > 0 {
			record := nearest(under)
			return record, typed && record != nil
		}
		if parent.terminal() {
			return nil, false
		}
		typed = typed && parent.runsALine()
		child = parent
	}
	return nil, false
}

// nearest is the one session among hosts whose server hangs directly under the agent (the fewest wrapping shells), nil when two do.
func nearest(hosts []host) *Record {
	slices.SortStableFunc(hosts, func(a, b host) int { return a.steps - b.steps })
	if len(hosts) > 1 && hosts[1].steps == hosts[0].steps {
		return nil
	}
	return hosts[0].record
}

// agentOf is the process that started an MCP server: its parent, past the shells that only run the command (`sh -c`).
func agentOf(server *process, at processes) (pid, steps int, found bool) {
	child := *server
	for steps = range maxParents {
		parent, ok := parentOf(&child, at)
		switch {
		case !ok || parent.uid != server.uid || everybodys(&parent) || parent.shell() && parent.terminal():
			return 0, 0, false
		case !parent.shell():
			return parent.pid, steps, true
		}
		child = parent
	}
	return 0, 0, false
}

// parentOf is child's parent, false for none that can be known: the init, or a process younger than its child (a number used again).
func parentOf(child *process, at processes) (process, bool) {
	if child.parent <= 1 {
		return process{}, false
	}
	parent, ok := at(child.parent)
	return parent, ok && parent.started <= child.started
}

// everybodys says p starts the processes of whoever comes: a login service, the account's service manager, a terminal's keeper, or
// Frostline itself (`serve` runs the MCP servers and the calls of every machine that reaches it).
func everybodys(p *process) bool {
	name, _, _ := strings.Cut(p.comm, ":")
	switch name {
	case "systemd", "init", "sshd", "sshd-session", "login", "su", "sudo", "cron", "crond", "tmux", "screen", "mosh-server":
		return true
	}
	return strings.HasPrefix(name, "frostline")
}

// shells are the programs that take commands from whoever types them.
var shells = map[string]bool{ //nolint:gochecknoglobals // a fixed table
	"sh": true, "bash": true, "dash": true, "ash": true, "zsh": true, "ksh": true, "mksh": true, "csh": true, "tcsh": true, "fish": true,
	"nu": true, "pwsh": true, "xonsh": true, "elvish": true,
}

// shell says p is a shell.
func (p *process) shell() bool { return shells[strings.TrimPrefix(p.comm, "-")] }

// command says p is a shell that was given what to run: `sh -c TEXT`, or a script (`sh -e FILE`). A long option may name a file of its
// own (`bash --rcfile FILE`), so after one only -c counts.
func (p *process) command() bool {
	if !p.shell() || len(p.argv) == 0 {
		return false
	}
	script := true
	for _, word := range p.argv[1:] {
		switch {
		case strings.HasPrefix(word, "--"):
			script = false
		case !strings.HasPrefix(word, "-"):
			if script {
				return true
			}
		case strings.Contains(word, "c"):
			return true
		case strings.ContainsAny(word, "oO"): // -o NAME, -O NAME
			script = false
		}
	}
	return false
}

// runsALine says p only passes on a command that was typed: a shell with a line (`bash -c TEXT`) or with none, not with a script file,
// or a program that waits for a command and adds a limit or a measurement.
func (p *process) runsALine() bool {
	if p.comm == "timeout" || p.comm == "time" {
		return true
	}
	if !p.shell() || len(p.argv) == 0 {
		return false
	}
	value := false // the word is the value of the option before it
	for _, word := range p.argv[1:] {
		switch {
		case value:
			value = false
		case word == "--rcfile" || word == "--init-file" || len(word) == 2 && strings.ContainsAny(word[:1], "-+") && strings.ContainsAny(word[1:], "oO"):
			value = true
		case !strings.HasPrefix(word, "-") && !strings.HasPrefix(word, "+"):
			return false // a script file
		case !strings.HasPrefix(word, "--") && strings.Contains(word, "c"):
			return true
		}
	}
	return true
}

// terminal says a person may sit at p: it leads a terminal, or it is a shell on one, and nobody gave it a command to run.
func (p *process) terminal() bool {
	return p.tty != 0 && !p.command() && (p.leader == p.pid || p.shell())
}

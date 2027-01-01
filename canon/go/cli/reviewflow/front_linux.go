//go:build linux

// Package reviewflow is `frostline review BEFORE AFTER --flow FILE`: it plays the same steps on the old and the new build on a phone of
// its own, has the review package sort what differs, and writes the answer with its pictures and recordings into one folder. The work is
// a job on the box: a call that ends before it leaves it running, and the same call again finds it.
package reviewflow

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/nextstep"
	"frostline/internal/sampler"
	"frostline/review"
)

// Command is the hidden front command that plays a job: `frostline _review FOLDER`.
const Command = "_review"

// Host is what a review needs of the machine it runs on.
type Host struct {
	Stdout, Stderr io.Writer
	Program        string // the front itself
	Cwd            string
	Environ        []string
	JSON           bool
	Root           bool
}

// Exit codes: an answer was written whatever it says, no answer, a wrong call, and a job that goes on after the wait ended.
const (
	exitAnswer  = 0
	exitNone    = 1
	exitUsage   = 2
	exitRunning = 5
)

type options struct {
	out  string
	wait time.Duration
}

type list []string

func (l *list) String() string { return strings.Join(*l, ",") }

// Set adds one value.
func (l *list) Set(v string) error {
	*l = append(*l, v)
	return nil
}

// parse reads the command's words: options may stand before, between and after the two builds.
func parse(words []string, cwd string) (*Request, *options, error) {
	r, o := &Request{Meant: []string{}, Rounds: []string{}}, &options{}
	flags := flag.NewFlagSet("review", flag.ContinueOnError)
	flags.SetOutput(io.Discard)
	var flow, wait string
	var meant, given list
	var dark, large, slow bool
	flags.StringVar(&flow, "flow", "", "")
	flags.Var(&meant, "meant", "")
	flags.Var(&given, "env", "")
	flags.Var(&given, "e", "")
	flags.BoolVar(&dark, "dark", false, "")
	flags.BoolVar(&large, "large-text", false, "")
	flags.BoolVar(&slow, "slow-network", false, "")
	flags.IntVar(&r.Times, "times", 0, "")
	flags.BoolVar(&r.Still, "no-motion", false, "")
	flags.StringVar(&r.Name, "name", "", "")
	flags.StringVar(&o.out, "out", "", "")
	flags.StringVar(&wait, "wait", "", "")
	var builds []string
	for rest := words; ; {
		if err := flags.Parse(rest); err != nil {
			return nil, nil, usage("review: %v", err)
		}
		rest = flags.Args()
		if len(rest) == 0 {
			break
		}
		builds, rest = append(builds, rest[0]), rest[1:]
	}
	if len(builds) != 2 {
		return nil, nil, usage("a review takes two builds, BEFORE and AFTER, and has %d", len(builds))
	}
	if flow == "" {
		return nil, nil, usage("a review needs the steps: --flow FILE, a Maestro flow (.yaml) or a script with d in it (.ts)")
	}
	r.Before, r.After, r.Meant = build(builds[0], cwd), build(builds[1], cwd), append(r.Meant, meant...)
	if dark {
		r.Rounds = append(r.Rounds, review.Dark)
	}
	if large {
		r.Rounds = append(r.Rounds, review.LargeText)
	}
	if slow {
		r.Rounds = append(r.Rounds, review.Slow)
	}
	if wait != "" {
		s, err := strconv.ParseFloat(wait, 64)
		if err != nil || s < 1 || s > jobLimit.Seconds() {
			return nil, nil, usage("--wait is a number of seconds, at most %.0f", jobLimit.Seconds())
		}
		o.wait = time.Duration(s * float64(time.Second))
	}
	env := map[string]string{}
	for _, v := range given {
		key, value, ok := strings.Cut(v, "=")
		if !ok || key == "" {
			return nil, nil, usage("--env takes NAME=VALUE")
		}
		env[key] = value
	}
	steps, data, err := ReadSteps(at(cwd, flow), env)
	if err != nil {
		return nil, nil, err
	}
	r.Steps, r.File, r.SHA256 = *steps, filepath.ToSlash(flow), string(review.SumOf(data)[len("sha256:"):])
	if filepath.IsAbs(flow) {
		r.File = filepath.Base(flow)
	}
	if r.Name == "" {
		r.Name = steps.Name
	}
	r.Name = review.Plain(r.Name, 80)
	if err := r.check(); err != nil {
		return nil, nil, err
	}
	return r, o, nil
}

func at(cwd, path string) string {
	if filepath.IsAbs(path) {
		return path
	}
	return filepath.Join(cwd, path)
}

// build is a build as the phone's commands take it: a path whole, a name as it is.
func build(word, cwd string) string {
	if strings.Contains(word, "/") || strings.HasSuffix(word, ".app") {
		return filepath.Clean(at(cwd, word))
	}
	return word
}

// Review is `frostline review`.
func Review(ctx context.Context, h *Host, words []string) int {
	if h.Root {
		return h.refuse(usage("run this workflow as your own account without sudo"))
	}
	if n := slices.Index(words, "--check"); n >= 0 {
		return h.check(slices.Delete(slices.Clone(words), n, n+1))
	}
	r, o, err := parse(words, h.Cwd)
	if err != nil {
		return h.refuse(err)
	}
	// Ctrl-C ends the job: whoever sits there wants it to end. A call that is only cut off (its shell or its agent went) leaves it.
	stopped, stop := signal.NotifyContext(ctx, os.Interrupt)
	defer stop()
	job, err := r.job(stopped, h)
	var folder string
	if err == nil {
		folder, err = job.Await(stopped, h, o.wait, func(line string) { _, _ = fmt.Fprintln(h.Stderr, line) })
	}
	if err != nil {
		if job != nil && errors.Is(err, context.Canceled) {
			job.stop(ctx)
			err = &failedError{doing: "The review", code: "interrupted", message: "it was stopped, and its phone with it"}
			if job.running() {
				err = &failedError{doing: "The review", code: "interrupted", message: fmt.Sprintf("it was asked to stop and still runs, with its phones, for %.0f minutes at most", jobLimit.Minutes())}
			}
		}
		return h.refuse(err)
	}
	if o.out != "" {
		to := at(h.Cwd, o.out)
		if err = copyAnswer(folder, to); err != nil {
			return h.refuse(&failedError{doing: "Writing " + o.out, message: err.Error(), next: nextstep.Words("the answer lies in " + folder)})
		}
		_ = os.RemoveAll(filepath.Dir(folder)) // whoever asked has it now
		folder = to
	}
	a, err := Read(folder)
	if err != nil {
		return h.refuse(err)
	}
	if h.JSON {
		data, _ := json.Marshal(Short(a, folder))
		_, _ = fmt.Fprintln(h.Stdout, string(data))
	} else {
		_, _ = fmt.Fprintln(h.Stdout, Text(a, folder))
	}
	return exitAnswer
}

// check is `frostline review --check FOLDER [BEFORE AFTER]`.
func (h *Host) check(words []string) int {
	if len(words) != 1 && len(words) != 3 || slices.ContainsFunc(words, func(w string) bool { return strings.HasPrefix(w, "-") }) {
		return h.refuse(usage("--check takes the folder of an answer, and the paths of the two builds when you have them"))
	}
	for i, w := range words {
		words[i] = at(h.Cwd, w)
	}
	found, err := check(words[0], words[1:])
	if err != nil {
		return h.refuse(err)
	}
	if h.JSON {
		data, _ := json.Marshal(found)
		_, _ = fmt.Fprintln(h.Stdout, string(data))
	} else {
		_, _ = fmt.Fprintln(h.Stdout, strings.Join(append([]string{found.Says}, found.Wrong...), "\n  "))
	}
	if !found.OK {
		return exitNone
	}
	return exitAnswer
}

// Hidden answers `frostline _review`: a job's own process when it names a folder, one call of a script on stdin when it does not.
func Hidden(ctx context.Context, argv []string, h *Host, stdin io.Reader) (int, bool) {
	switch {
	case len(argv) == 1 && argv[0] == Command:
		return Call(ctx, h, stdin), true
	case len(argv) == 2 && argv[0] == Command:
		return Play(ctx, h, argv[1]), true
	}
	return 0, false
}

// Play is the job's own process.
func Play(ctx context.Context, h *Host, folder string) int {
	base, err := jobsFolder()
	if err != nil || filepath.Dir(filepath.Clean(folder)) != base {
		return exitUsage
	}
	job := &Job{Dir: folder}
	lock, held := job.hold()
	if !held {
		return exitAnswer // another process plays it
	}
	defer func() { _ = unix.Close(lock) }()
	if _, done := job.state(); done {
		return exitAnswer
	}
	ctx, stop := signal.NotifyContext(ctx, os.Interrupt, syscall.SIGTERM, syscall.SIGHUP)
	defer stop()
	job.plays(lock)
	job.Play(ctx, Exec(h.Program, h.Environ))
	return exitAnswer
}

// hold takes the job's lock for this process's life; false when another has it.
func (j *Job) hold() (int, bool) {
	fd, err := unix.Open(j.file("lock"), unix.O_CREAT|unix.O_RDWR|unix.O_CLOEXEC|unix.O_NOFOLLOW, 0o600)
	if err != nil {
		return -1, false
	}
	if unix.Flock(fd, unix.LOCK_EX|unix.LOCK_NB) != nil {
		_ = unix.Close(fd)
		return -1, false
	}
	return fd, true
}

// plays notes who plays the job, in the file it holds: whoever stops a job that is no unit finds it there.
func (j *Job) plays(lock int) {
	_ = unix.Ftruncate(lock, 0)
	_, _ = unix.Pwrite(lock, []byte(strconv.Itoa(os.Getpid())), 0)
}

// running is whether a process plays the job now.
func (j *Job) running() bool {
	fd, free := j.hold()
	if free {
		_ = unix.Close(fd)
	}
	return !free
}

// runningError is a review that goes on after its caller stopped waiting.
type runningError struct{ said string }

func (e *runningError) Error() string {
	return "the review is not finished and goes on by itself. " + e.said
}

const (
	look = 250 * time.Millisecond
	// startSlack is how long a job's process may take until it holds its lock.
	startSlack = 15 * time.Second
	maxStarts  = 2
)

// Await starts the job when nobody plays it, and waits for its answer: the folder it lies in. wait 0 is until the job ends. A wait that
// ends leaves the job alone.
func (j *Job) Await(ctx context.Context, h *Host, wait time.Duration, say func(string)) (string, error) {
	bounded := ctx
	if wait > 0 {
		var cancel context.CancelFunc
		bounded, cancel = context.WithTimeout(ctx, wait)
		defer cancel()
	}
	told, starts := 0, 0
	var began time.Time
	tell := func() {
		data, _ := os.ReadFile(j.file("log"))
		lines := strings.Split(strings.TrimSpace(string(data)), "\n")
		for ; told < len(lines) && lines[told] != ""; told++ {
			say(lines[told])
		}
	}
	var ended state
	err := sampler.Until(bounded, sampler.Retry, look, func(context.Context) (bool, error) {
		tell()
		if s, done := j.state(); done {
			ended = s
			return true, nil
		}
		if j.running() || time.Since(began) < startSlack {
			return false, nil
		}
		if starts++; starts > maxStarts {
			return false, &failedError{doing: "The review", message: "its process ended without an answer"}
		}
		began = time.Now()
		return false, j.start(ctx, h)
	})
	tell()
	switch {
	case err == nil:
	case ctx.Err() != nil:
		return "", ctx.Err()
	case bounded.Err() != nil:
		return "", &runningError{said: lastLine(j)}
	default:
		return "", err
	}
	return j.collect(&ended)
}

func lastLine(j *Job) string {
	data, _ := os.ReadFile(j.file("log"))
	lines := strings.Split(strings.TrimSpace(string(data)), "\n")
	return lines[len(lines)-1]
}

// collect hands the finished job out once: it gets a name of its own, so the same request asked again is played again.
func (j *Job) collect(s *state) (string, error) {
	own := fmt.Sprintf("%s-%x", j.Dir, time.Now().UnixNano())
	if err := os.Rename(j.Dir, own); err != nil {
		return "", &failedError{doing: "The review", message: "another call took its answer just now"}
	}
	if !s.OK {
		if s.Code == "usage" {
			return "", &usageError{message: s.Message, next: s.Step()}
		}
		return "", &failedError{doing: "The review", code: s.Code, message: strings.TrimPrefix(s.Message, "The review: "), next: s.Step()}
	}
	return (&Job{Dir: own}).Out(), nil
}

func (j *Job) unit() string { return "frostline-review-" + filepath.Base(j.Dir) }

// passed are the variables a job is given of its caller's: who it is, where its things are and the switches of its phones, by name.
func passed(environ []string) []string {
	var names []string
	for _, entry := range environ {
		name, _, _ := strings.Cut(entry, "=")
		if strings.HasPrefix(name, "FROSTLINE_") || strings.HasPrefix(name, "DARLING") || strings.HasPrefix(name, "XDG_") || slices.Contains([]string{"HOME", "USER", "LOGNAME", "PATH", "LANG", "TZ", "DBUS_SESSION_BUS_ADDRESS"}, name) {
			names = append(names, name)
		}
	}
	return names
}

// start starts the job's own process, in a unit of the account's own user manager, so that it does not end with its caller. Without a
// user manager it is a process in a session of its own.
func (j *Job) start(ctx context.Context, h *Host) error {
	argv := []string{"--user", "--quiet", "--collect", "--unit=" + j.unit(), "--property=RuntimeMaxSec=" + strconv.Itoa(int(jobLimit.Seconds())+120),
		"--property=TimeoutStopSec=90", "--property=KillMode=mixed"}
	for _, name := range passed(h.Environ) {
		argv = append(argv, "--setenv="+name)
	}
	unit := exec.CommandContext(ctx, "/usr/bin/systemd-run", append(argv, "--", h.Program, Command, j.Dir)...) // #nosec G204 -- fixed words, the front itself and the job's folder
	unit.Env = h.Environ
	if unit.Run() == nil {
		return nil
	}
	alone := exec.CommandContext(context.WithoutCancel(ctx), h.Program, Command, j.Dir) // #nosec G204 -- the front itself and the job's folder
	alone.Env, alone.SysProcAttr = h.Environ, &syscall.SysProcAttr{Setsid: true}
	if err := alone.Start(); err != nil {
		return fmt.Errorf("start the review: %w", err)
	}
	go func() { _ = alone.Wait() }()
	return nil
}

// stop ends a job and waits until its phone is down.
func (j *Job) stop(ctx context.Context) {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 90*time.Second)
	defer cancel()
	_ = exec.CommandContext(ctx, "/usr/bin/systemctl", "--user", "--quiet", "stop", j.unit()+".service").Run() // #nosec G204 -- the job's own unit
	if j.running() {                                                                                           // a process of its own, without a user manager. It holds the file with its number, so the number is still its own
		if data, err := os.ReadFile(j.file("lock")); err == nil {
			if pid, err := strconv.Atoi(string(data)); err == nil && pid > 1 {
				_ = syscall.Kill(pid, syscall.SIGTERM)
			}
		}
		_ = sampler.Until(ctx, sampler.Retry, look, func(context.Context) (bool, error) { return !j.running(), nil })
	}
	if s, done := j.state(); done && !j.running() {
		_, _ = j.collect(&s)
	}
}

// Read reads an answer's folder.
func Read(folder string) (*review.Answer, error) {
	data, err := os.ReadFile(filepath.Join(folder, "review.json")) // #nosec G304 -- a review's own folder
	if err != nil {
		return nil, fmt.Errorf("read the answer: %w", err)
	}
	var a review.Answer
	if err := json.Unmarshal(data, &a); err != nil {
		return nil, fmt.Errorf("read the answer: %w", err)
	}
	return &a, nil
}

// copyAnswer copies an answer's folder to a new or empty one.
func copyAnswer(from, to string) error {
	if there, err := os.ReadDir(to); err == nil && len(there) > 0 {
		return errors.New("the folder is not empty")
	}
	if err := os.MkdirAll(to, 0o750); err != nil {
		return err
	}
	return os.CopyFS(to, os.DirFS(from))
}

func (h *Host) refuse(err error) int {
	out := struct {
		Cmd     string `json:"cmd"`
		Error   string `json:"error"`
		Message string `json:"message"`
		nextstep.Said
		OK      bool `json:"ok"`
		Running bool `json:"running,omitempty"`
	}{Cmd: "review", Error: "failed", Message: err.Error()}
	code, next := exitNone, nextstep.Step{}
	var wrong *usageError
	var failed *failedError
	var running *runningError
	switch {
	case errors.As(err, &wrong):
		out.Error, next, code = "usage", wrong.next, exitUsage
		if next.IsZero() {
			next = nextstep.Frostline("help", "review")
		}
	case errors.As(err, &running):
		out.Error, out.Running, next, code = "running", true, nextstep.Words("the same command again waits for the same review"), exitRunning
	case errors.As(err, &failed):
		out.Error, next = pick(failed.code, "failed"), failed.next
	}
	out.Said = next.Said("")
	if h.JSON {
		data, _ := json.Marshal(out)
		_, _ = fmt.Fprintln(h.Stdout, string(data))
		return code
	}
	_, _ = fmt.Fprintln(h.Stderr, "frostline: "+out.Message)
	for _, line := range out.Lines() {
		_, _ = fmt.Fprintln(h.Stderr, line)
	}
	return code
}

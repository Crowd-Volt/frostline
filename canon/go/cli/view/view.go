// Package view is `frostline view`: a browser page of this account's devices, each drivable, served by the kit's live.py
// (stack/review/live) as the account's own systemd user unit. The verb starts the server when none runs, and prints its link
// only once the server it started holds its port.
//
// Every account on a box has its own server, port, token and unit. The port is the one this account had last time when it is
// still free, else any free one the kernel gives (port 0), so a second account never meets a taken 7447. What separates
// accounts on loopback is the token (mode 0600, sent only in the URL fragment and then in Authorization) and the Host check.
package view

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"net"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"

	"frostline/domain/nextstep"
)

const keepLink = "The link holds your token: keep it like an ssh key. frostline view --stop ends it."

// said is what follows the link on the person's terminal. Over ssh their browser is on another machine, where the box's loopback
// address opens nothing: they get the line that carries the port there.
func said(listen string, overSSH bool, user string) string {
	host, port, err := net.SplitHostPort(listen)
	switch ip := net.ParseIP(host); {
	case !overSSH:
		return "Open it in a browser here. " + keepLink
	case err != nil || !ip.IsLoopback():
		return "Open it in a browser that can reach this address. " + keepLink
	}
	if user == "" {
		user = "you"
	}
	return "You are here over ssh. On your own machine, run this and leave it open, then open the link there (BOX: what you ssh to):\n" +
		"  ssh -N -L " + port + ":" + listen + " " + user + "@BOX\n" + keepLink
}

// opens is who can open a link that listens there, for whoever hands it to somebody: an agent does not know where its person sits.
func opens(listen, user string) (reach, words string) {
	host, port, err := net.SplitHostPort(listen)
	if err != nil || !net.ParseIP(host).IsLoopback() {
		return ReachTailnet, "a browser on any device of your tailnet, a phone too"
	}
	if user == "" {
		user = "you"
	}
	return ReachHere, "a browser on this machine only; on another computer, run this first and leave it open (BOX: what you ssh to): " +
		"ssh -N -L " + port + ":" + listen + " " + user + "@BOX"
}

// How far a link reaches.
const (
	ReachHere    = "this-machine"
	ReachTailnet = "tailnet"
)

// TailnetAddress is this machine's own address in a tailnet, "" when it has none. A tailnet comes in through a tunnel, which is a
// point-to-point interface: a provider's carrier-grade NAT uses the same range on an ordinary one, and nothing is encrypted there.
func TailnetAddress() string {
	cards, err := net.Interfaces()
	if err != nil {
		return ""
	}
	for i := range cards {
		if cards[i].Flags&(net.FlagUp|net.FlagPointToPoint) != net.FlagUp|net.FlagPointToPoint {
			continue
		}
		addresses, addrErr := cards[i].Addrs()
		if addrErr != nil {
			continue
		}
		for _, a := range addresses {
			if n, ok := a.(*net.IPNet); ok && tailnet.Contains(n.IP) {
				return n.IP.String()
			}
		}
	}
	return ""
}

// Unit is the systemd user unit the server runs as.
const Unit = "frostline-view.service"

// Options are the verb's words.
type Options struct {
	Listen   string // HOST:PORT; empty: loopback, on this account's port
	Device   string // the link opens on this device; empty: on the list
	NoScene  bool   // pictures only: no drawn renderer, no CanvasKit
	Drawn    bool   // the page draws every device from its layers, and shows pictures where it cannot (live.py --drawn)
	NewToken bool   // a new token: every open page and link ends
	Stop     bool   // stop the server
	Keep     bool   // the page as it runs, whatever it was started with; one is started only when none runs
}

// ParseArgs reads the words after `view`; problem is set for anything else.
func ParseArgs(words []string) (Options, string) {
	var o Options
	for i := 0; i < len(words); i++ {
		word := words[i]
		switch {
		case word == "--no-scene":
			o.NoScene = true
		case word == "--drawn":
			o.Drawn = true
		case word == "--new-token":
			o.NewToken = true
		case word == "--stop":
			o.Stop = true
		case word == "--keep":
			o.Keep = true
		case word == "--listen" && i+1 < len(words):
			i++
			o.Listen = words[i]
		case strings.HasPrefix(word, "--listen="):
			o.Listen = strings.TrimPrefix(word, "--listen=")
		default:
			return o, fmt.Sprintf("view takes --drawn, --keep, --listen HOST:PORT, --no-scene, --new-token and --stop, not %q", word)
		}
	}
	if o.Stop && (o.Listen != "" || o.NoScene || o.Drawn || o.NewToken || o.Keep) {
		return o, "--stop takes no other option"
	}
	if o.Keep && (o.Listen != "" || o.NoScene || o.Drawn || o.NewToken) {
		return o, "--keep leaves the page as it runs: it takes no option that would change it"
	}
	if o.Drawn && o.NoScene {
		return o, "--drawn draws the devices and --no-scene shows pictures only: give one of them"
	}
	if o.Listen != "" {
		host, port, err := net.SplitHostPort(o.Listen)
		if n, perr := strconv.Atoi(port); err != nil || net.ParseIP(host) == nil || perr != nil || n < 0 || n > 65535 {
			return o, "--listen takes an address and a port, as 127.0.0.1:7447 (port 0: any free one)"
		}
		if !Listenable(host) {
			return o, "--listen takes a loopback or tailnet (100.64.0.0/10) address: the page and its token travel in clear, " +
				"so a LAN or public address is refused"
		}
	}
	return o, ""
}

// tailnet is the CGNAT range tailnets use: their traffic is WireGuard-encrypted between the two machines.
var tailnet = &net.IPNet{IP: net.IPv4(100, 64, 0, 0).To4(), Mask: net.CIDRMask(10, 32)}

// Listenable is whether the server may listen on host, an address written as IPv4: loopback or the tailnet only. The page,
// its token and every screen go over plain HTTP, so an address on a LAN (RFC 1918) or the internet is never one; live.py
// refuses the same ones.
func Listenable(host string) bool {
	v4 := net.ParseIP(host).To4()
	return v4 != nil && !strings.Contains(host, ":") && (v4.IsLoopback() || tailnet.Contains(v4))
}

// Units is the account's user manager, as far as the server's unit goes.
type Units interface {
	// MainPID is the unit's main process, 0 when it is not running.
	MainPID(ctx context.Context) (int, error)
	// Start runs argv as the unit and returns once it said it is ready (it holds its port), or with why it did not.
	Start(ctx context.Context, argv []string) error
	// Stop stops the unit; one that is not running is no error.
	Stop(ctx context.Context) error
}

// Env is where the verb runs.
type Env struct {
	Units Units
	// Tailnet is this machine's address in a tailnet ("": none), which a link that opens on this machine alone could have instead
	Tailnet func() string
	Kit     string // the kit folder: stack/review/live/live.py and stack/canvaskit
	CLI     string // the frostline the server runs for each device call
	State   string // the account's state folder (local.StateDir): view/ holds the ready file and the remembered port
	Home    string // the account's home: ~/.config/frostline-canvas/token
}

// Link is what a running server answers on.
type Link struct {
	URL    string `json:"url"` // holds the token, in the fragment
	Listen string `json:"listen"`
	Said   string `json:"-"`               // what a person reads under the link: how to open it from where they are
	Reach  string `json:"reach"`           // ReachHere or ReachTailnet
	Opens  string `json:"opens"`           // the same in words
	Wider  string `json:"wider,omitempty"` // the command that makes it open in the tailnet, when it does not and this machine is in one
	Scene  bool   `json:"scene"`
	Drawn  bool   `json:"drawn,omitempty"`
}

// Answer is what `frostline view --json` prints.
type Answer struct {
	Cmd    string `json:"cmd"`
	Listen string `json:"listen"`
	Opens  string `json:"opens"`
	Reach  string `json:"reach"`
	Wider  string `json:"wider,omitempty"`
	URL    string `json:"url"`
	OK     bool   `json:"ok"`
	Scene  bool   `json:"scene"`
	Drawn  bool   `json:"drawn,omitempty"` // only when the page draws the devices
}

// Answer is the link as the verb's answer.
func (l *Link) Answer() Answer {
	return Answer{Cmd: "view", Listen: l.Listen, Opens: l.Opens, Reach: l.Reach, Wider: l.Wider, URL: l.URL, OK: true, Scene: l.Scene, Drawn: l.Drawn}
}

// Refusal is a reason the verb did nothing, with what to do instead.
type Refusal struct {
	Message string
	Next    nextstep.Step
}

func (r *Refusal) Error() string { return r.Message }

func (e *Env) live() string      { return filepath.Join(e.Kit, "stack", "review", "live", "live.py") }
func (e *Env) canvaskit() string { return filepath.Join(e.Kit, "stack", "canvaskit") }
func (e *Env) folder() string    { return filepath.Join(e.State, "view") }
func (e *Env) ready() string     { return filepath.Join(e.folder(), "ready.json") }
func (e *Env) portFile() string  { return filepath.Join(e.folder(), "port") }

// TokenFile is the account's host token, as live.py reads it (minted there, mode 0600, when missing).
func (e *Env) TokenFile() string {
	return filepath.Join(e.Home, ".config", "frostline-canvas", "token")
}

// ready is live.py's ready file: written by the process that holds listen, after it bound it.
type ready struct {
	Listen string `json:"listen"`
	PID    int    `json:"pid"`
	Scene  bool   `json:"scene"`
	Drawn  bool   `json:"drawn"`
}

// Stop ends the server.
func Stop(ctx context.Context, e *Env) error {
	if err := e.Units.Stop(ctx); err != nil {
		return err
	}
	if err := os.Remove(e.ready()); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	return nil
}

// Run answers the link of this account's server, starting one first when none runs or the one running was started with
// other options.
func Run(ctx context.Context, o *Options, e *Env) (Link, error) {
	if o.Keep { // the page that runs needs nothing of the kit as it is now
		if r, running, err := e.running(ctx); err != nil {
			return Link{}, err
		} else if running {
			return e.link(&r, o.Device)
		}
	}
	if _, err := os.Stat(e.live()); err != nil {
		return Link{}, &Refusal{Message: "this kit has no browser view (" + e.live() + ")", Next: nextstep.Update("")}
	}
	scene := !o.NoScene
	if scene {
		if _, err := os.Stat(filepath.Join(e.canvaskit(), "canvaskit.wasm")); err != nil {
			return Link{}, &Refusal{Message: "this kit has no CanvasKit for the drawn view (" + e.canvaskit() + ")",
				Next: nextstep.Frostline("view", "--no-scene").Hint("pictures only")}
		}
	}
	if o.NewToken {
		if err := Stop(ctx, e); err != nil {
			return Link{}, err
		}
		if err := removeToken(e.TokenFile()); err != nil {
			return Link{}, err
		}
	}
	r, running, err := e.running(ctx)
	if err != nil {
		return Link{}, err
	}
	if running && fits(o, scene, &r) {
		return e.link(&r, o.Device)
	}
	if running && o.Listen == "" && !strings.HasPrefix(r.Listen, "127.0.0.1:") { // restarted for another option: still where its links lead
		moved := *o
		moved.Listen, o = r.Listen, &moved
	}
	// started with other options, or a unit whose process wrote no ready file of its own: either way not the server asked for
	if pid, pidErr := e.Units.MainPID(ctx); pidErr != nil {
		return Link{}, pidErr
	} else if pid > 0 {
		if stopErr := Stop(ctx, e); stopErr != nil {
			return Link{}, stopErr
		}
	}
	if rmErr := os.Remove(e.ready()); rmErr != nil && !errors.Is(rmErr, fs.ErrNotExist) {
		return Link{}, rmErr
	}
	listen, remembered := e.listen(ctx, o)
	err = e.Units.Start(ctx, e.argv(listen, scene, o.Drawn))
	if err != nil && remembered { // the port it had last time was taken since: any free one
		listen = "127.0.0.1:0"
		err = e.Units.Start(ctx, e.argv(listen, scene, o.Drawn))
	}
	if err != nil {
		return Link{}, err
	}
	r, running, err = e.running(ctx)
	if err != nil {
		return Link{}, err
	}
	if !running {
		return Link{}, errors.New("the view server said it was ready, but its ready file does not name the unit's process")
	}
	if o.Listen == "" {
		if _, port, splitErr := net.SplitHostPort(r.Listen); splitErr == nil {
			_ = os.WriteFile(e.portFile(), []byte(port+"\n"), 0o600) // the next start asks for it again
		}
	}
	return e.link(&r, o.Device)
}

// running is the ready file of the unit's main process: a ready file another process wrote, or one left by a server that
// ended, is not this account's running server.
func (e *Env) running(ctx context.Context) (ready, bool, error) {
	pid, err := e.Units.MainPID(ctx)
	if err != nil || pid <= 0 {
		return ready{}, false, err
	}
	data, readErr := readPrivate(e.ready(), 4096)
	if readErr != nil { // no ready file of its own (none yet, or one that is not this account's): not running
		return ready{}, false, nil //nolint:nilerr // a missing or foreign ready file is an answer, not an error
	}
	var r ready
	if json.Unmarshal(data, &r) != nil || r.PID != pid {
		return ready{}, false, nil //nolint:nilerr // a ready file that does not parse, or names another process: not running
	}
	return r, true, nil
}

func fits(o *Options, scene bool, r *ready) bool {
	if r.Scene != scene || r.Drawn != o.Drawn {
		return false
	}
	if o.Listen == "" { // wherever it was asked to listen: a link that somebody was given goes on leading there
		return r.Listen != ""
	}
	if _, port, _ := net.SplitHostPort(o.Listen); port == "0" {
		host, _, _ := net.SplitHostPort(o.Listen)
		got, _, _ := net.SplitHostPort(r.Listen)
		return host == got
	}
	return r.Listen == o.Listen
}

// listen is the address to start on: the one asked, else loopback on the port this account had last time while it is
// free, else port 0 (any free one). remembered says the port came from last time, so a refusal tries port 0.
func (e *Env) listen(ctx context.Context, o *Options) (string, bool) {
	if o.Listen != "" {
		return o.Listen, false
	}
	data, err := readPrivate(e.portFile(), 16)
	if err != nil {
		return "127.0.0.1:0", false
	}
	port, err := strconv.Atoi(strings.TrimSpace(string(data)))
	if err != nil || port < 1024 || port > 65535 {
		return "127.0.0.1:0", false
	}
	address := net.JoinHostPort("127.0.0.1", strconv.Itoa(port))
	var lc net.ListenConfig
	probe, err := lc.Listen(ctx, "tcp", address)
	if err != nil {
		return "127.0.0.1:0", false
	}
	_ = probe.Close()
	return address, true
}

func (e *Env) argv(listen string, scene, drawn bool) []string {
	argv := []string{"/usr/bin/python3", "-I", "-B", e.live(), "--listen", listen, "--token-file", e.TokenFile(),
		"--cli", e.CLI, "--ready-file", e.ready()}
	if scene {
		argv = append(argv, "--scene", "--canvaskit", e.canvaskit())
	}
	if drawn {
		argv = append(argv, "--drawn")
	}
	return argv
}

func (e *Env) link(r *ready, device string) (Link, error) {
	// the link holds the token: it is shown only for a port the unit's own process holds, as this account. Another
	// account's process listening there (a member's server that took the port while this one was down) never gets it
	if err := heldBy(procRoot, r.Listen, r.PID, os.Getuid()); err != nil {
		return Link{}, &Refusal{Message: "no link: " + err.Error(),
			Next: nextstep.Frostline("view", "--stop").Hint("then open the view again: it starts on a port of its own")}
	}
	data, err := readPrivate(e.TokenFile(), 4096)
	if err != nil {
		return Link{}, fmt.Errorf("the view's token: %w", err)
	}
	token := strings.TrimSpace(string(data))
	if len(token) < 24 || strings.ContainsAny(token, " \t\r\n#/?&") {
		return Link{}, errors.New("the view's token file holds no token: frostline view --new-token makes one")
	}
	link := Link{URL: "http://" + r.Listen + "/#t=" + token, Listen: r.Listen, Scene: r.Scene, Drawn: r.Drawn,
		Said: said(r.Listen, os.Getenv("SSH_CONNECTION") != "", os.Getenv("USER"))}
	if device != "" {
		link.URL += "&d=" + url.QueryEscape(device)
	}
	link.Reach, link.Opens = opens(r.Listen, os.Getenv("USER"))
	if link.Reach == ReachHere && e.Tailnet != nil {
		if address := e.Tailnet(); address != "" {
			link.Wider = "frostline view --listen " + net.JoinHostPort(address, "0")
			link.Said += "\nTo open it on your phone or another device of your tailnet: " + link.Wider
		}
	}
	return link, nil
}

// readPrivate reads a regular file of this account that nobody else can read, at most limit bytes, through no link.
func readPrivate(path string, limit int) ([]byte, error) {
	fd, err := syscall.Open(path, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, &fs.PathError{Op: "open", Path: path, Err: err}
	}
	f := os.NewFile(uintptr(fd), path)
	defer func() { _ = f.Close() }()
	st, err := f.Stat()
	if err != nil {
		return nil, err
	}
	sys, ok := st.Sys().(*syscall.Stat_t)
	switch {
	case !st.Mode().IsRegular():
		return nil, fmt.Errorf("%s is not a regular file", path)
	case !ok || int(sys.Uid) != os.Getuid():
		return nil, fmt.Errorf("%s is not this account's", path)
	case st.Mode().Perm()&0o077 != 0:
		return nil, fmt.Errorf("%s is readable by others: chmod 600 it", path)
	}
	data := make([]byte, limit+1)
	n, err := f.Read(data)
	if err != nil && n == 0 {
		return nil, err
	}
	if n > limit {
		return nil, fmt.Errorf("%s is larger than %d bytes", path, limit)
	}
	return data[:n], nil
}

// removeToken removes the host token file (a regular file, or nothing), so the next start mints another.
func removeToken(path string) error {
	st, err := os.Lstat(path)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if !st.Mode().IsRegular() {
		return fmt.Errorf("%s is not a regular file", path)
	}
	return os.Remove(path)
}

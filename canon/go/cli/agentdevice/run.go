package agentdevice

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"frostline/domain/lazyre"
	"frostline/domain/observe"
)

// configTenant is the tenant a --remote-config file names: the adapter serves one account, so it has one tenant.
const configTenant = "frostline"

// Environment the child form hands the client; nothing else carries the secret.
const (
	EnvBaseURL = "AGENT_DEVICE_DAEMON_BASE_URL"
	EnvToken   = "AGENT_DEVICE_DAEMON_AUTH_TOKEN" // #nosec G101 -- the variable's name, not a credential
)

// Options is one launch.
type Options struct {
	Core       Core
	Front      Front // for what a call cannot carry: a recording
	Admit      Admitter
	Gone       func() bool // the launch's context was removed: the launch ends
	Stderr     io.Writer
	Device     string
	Version    string
	ConfigOut  string   // standalone: where the remote config goes (default under RuntimeDir)
	RuntimeDir string   // $XDG_RUNTIME_DIR
	StateDir   string   // Frostline's state folder: never a config location
	Env        []string // the child's environment, before the adapter's two variables
	Command    []string // the client to run (`-- CMD`); empty: standalone
	Remote     bool     // through a context
	Pinned     bool     // the context's token is known to be pinned to Device
}

// Run serves one launch and returns its exit code: the child's, in the `-- CMD` form.
func Run(ctx context.Context, o *Options) int {
	say := func(format string, args ...any) {
		_, _ = fmt.Fprintf(o.Stderr, "frostline agent-device: "+format+"\n", args...)
	}
	if o.Device == "" {
		say("--device is required: the adapter serves one named device")
		return 2
	}
	if o.Remote && !o.Pinned {
		say("warning: this context's token is not known to be pinned to device %q; a token that reaches other devices still only drives %q here", o.Device, o.Device)
	}
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	listener, err := (&net.ListenConfig{}).Listen(ctx, "tcp4", "127.0.0.1:0")
	if err != nil {
		say("listen on 127.0.0.1: %v", err)
		return 1
	}
	addr, ok := listener.Addr().(*net.TCPAddr)
	if !ok {
		_ = listener.Close()
		say("listen on 127.0.0.1: no TCP address")
		return 1
	}
	host := "127.0.0.1:" + strconv.Itoa(addr.Port)
	base := "http://" + host
	secret, instance := randomHex(32), randomHex(16)
	var once sync.Once
	fatal := func(cause error) { once.Do(func() { say("%v", cause); cancel(cause) }) }
	core := o.Core
	if o.Gone != nil {
		core = &boundCore{Core: core, gone: o.Gone}
	}
	adapter := NewAdapter(core, o.Device, time.Now, fatal)
	if adapter.front = o.Front; !o.Remote {
		adapter.owner = selfOwner()
	}
	defer adapter.endTake(context.WithoutCancel(ctx))
	log := &RefusalLog{say: say}
	refused := func(err error) {
		if errors.Is(err, ErrSecretLeaked) {
			fatal(err)
			return
		}
		log.Refused(time.Now(), err)
	}
	srv := &server{adapter: adapter, admit: o.Admit, refused: refused, secret: secret, host: host, instance: instance,
		version: daemonVersion(o.Version)}
	httpServer := srv.httpServer()
	served := make(chan error, 1)
	go func() {
		served <- httpServer.Serve(newAdmitListener(listener, o.Admit, secret, refused))
	}()
	defer func() {
		shutdown, done := context.WithTimeout(context.WithoutCancel(ctx), 2*time.Second)
		defer done()
		_ = httpServer.Shutdown(shutdown)
	}()
	if len(o.Command) > 0 {
		return runChild(ctx, o, base, secret, say)
	}
	return runStandalone(ctx, o, base, secret, served, say)
}

func randomHex(n int) string {
	raw := make([]byte, n)
	_, _ = rand.Read(raw)
	return hex.EncodeToString(raw)
}

var semverPattern = lazyre.New(`^\d+\.\d+\.\d+([-+][0-9A-Za-z.+-]+)?$`)

// daemonVersion is the /health version: clients require semver, so a kit release that is not one becomes a prerelease tag.
func daemonVersion(release string) string {
	tag := strings.Map(func(r rune) rune {
		if r >= '0' && r <= '9' || r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' || r == '.' {
			return r
		}
		return '-'
	}, release)
	if version := "0.1.0-frostline." + strings.Trim(tag, ".-"); tag != "" && semverPattern.MatchString(version) {
		return version
	}
	return "0.1.0-frostline"
}

// boundCore is a launch's Core bound to the context it resolved: once that context is removed, the next call ends the launch.
type boundCore struct {
	Core
	gone func() bool
}

func (c *boundCore) Call(ctx context.Context, verb string, args json.RawMessage, stdin []byte) (Reply, error) {
	if c.gone() {
		return Reply{}, fmt.Errorf("%w: the context this launch used was removed", ErrFatal)
	}
	return c.Core.Call(ctx, verb, args, stdin)
}

// childEnvironment is env without any agent-device daemon variable, plus the adapter's URL and secret.
func childEnvironment(env []string, base, secret string) []string {
	return append(withoutDaemonVars(env), EnvBaseURL+"="+base, EnvToken+"="+secret)
}

// withoutDaemonVars is env without any AGENT_DEVICE_DAEMON_* variable or a watcher's marker.
func withoutDaemonVars(env []string) []string {
	out := make([]string, 0, len(env)+2)
	for _, kv := range env {
		key, _, _ := strings.Cut(kv, "=")
		if strings.HasPrefix(key, "AGENT_DEVICE_DAEMON_") || key == reaperEnv {
			continue
		}
		out = append(out, kv)
	}
	return out
}

func runChild(ctx context.Context, o *Options, base, secret string, say func(string, ...any)) int {
	path, err := exec.LookPath(o.Command[0])
	if err != nil {
		say("%v", err)
		return 127
	}
	// The client and everything it starts share the watcher's process group, made before the client starts (group.go). Every
	// exit path signals that exact group, and the watcher does when this adapter dies without running any code.
	// The context ends the client: SIGTERM to the group first, SIGKILL to the client after a grace period.
	watch, err := startWatcher(ctx, o.Env)
	if err != nil {
		say("start the watcher that ends the client's processes with this adapter: %v", err)
		return 1
	}
	defer watch.close()
	cmd := exec.CommandContext(ctx, path, o.Command[1:]...) // #nosec G204 -- the person's own command, as they typed it after --
	pgid := watch.pgid
	cmd.Cancel = func() error { signalGroup(pgid, syscall.SIGTERM); return nil }
	cmd.WaitDelay = 5 * time.Second
	cmd.Env = childEnvironment(o.Env, base, secret)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = os.Stdin, os.Stdout, os.Stderr
	childAttributes(cmd)
	tty := childGroup(cmd, pgid)
	signals := make(chan os.Signal, 2)
	signal.Notify(signals, os.Interrupt, syscall.SIGTERM)
	defer signal.Stop(signals)
	if err := cmd.Start(); err != nil {
		// Go's child takes the terminal's foreground before its exec, so an exec that fails (ENOEXEC, EACCES) left it there
		restoreForeground(tty)
		say("start %s: %v", o.Command[0], err)
		return 127
	}
	defer signalGroup(pgid, syscall.SIGTERM) // anything the client left behind ends with the launch
	exited := make(chan error, 1)
	go func() { exited <- cmd.Wait() }()
	if err := watch.started(); err != nil {
		say("the watcher that ends the client's processes did not start: %v", err)
		signalGroup(pgid, syscall.SIGKILL)
		<-exited
		restoreForeground(tty)
		return 1
	}
	for {
		select {
		case err := <-exited:
			restoreForeground(tty)
			if ctx.Err() != nil {
				return 1 // the launch ended (a fatal refusal): the client was stopped
			}
			return exitCode(cmd, err)
		case sig := <-signals:
			if s, ok := sig.(syscall.Signal); ok {
				signalGroup(pgid, s)
			}
		}
	}
}

func exitCode(cmd *exec.Cmd, err error) int {
	if err == nil {
		return 0
	}
	if status, ok := cmd.ProcessState.Sys().(syscall.WaitStatus); ok && status.Signaled() {
		return 128 + int(status.Signal())
	}
	if code := cmd.ProcessState.ExitCode(); code > 0 {
		return code
	}
	return 1
}

// runStandalone writes the remote config, says how to use it, and serves until a signal, its parent's death, or a fatal
// refusal; the config is removed then. A SIGKILL leaves the file naming a dead URL, and the port can be taken by another
// process of this machine after the adapter is gone.
func runStandalone(ctx context.Context, o *Options, base, secret string, served <-chan error, say func(string, ...any)) int {
	dieWithParent()
	path, err := configPath(o)
	if err != nil {
		say("%v", err)
		return 2
	}
	if err := writeConfig(path, base, secret); err != nil {
		say("%v", err)
		return 1
	}
	defer func() { _ = os.Remove(path) }()
	say("serving device %q at %s", o.Device, base)
	say("use it with: agent-device open APP --platform ios --remote-config %s (then any command with --remote-config %s)",
		observe.ShellQuote(path), observe.ShellQuote(path))
	say("warning: standalone mode: once this adapter stops, another process can take port %s; prefer frostline agent-device -- CMD",
		strings.TrimPrefix(base, "http://127.0.0.1:"))
	signals := make(chan os.Signal, 2)
	signal.Notify(signals, os.Interrupt, syscall.SIGTERM, syscall.SIGHUP)
	defer signal.Stop(signals)
	select {
	case <-signals:
		return 0
	case <-ctx.Done():
		return 1
	case err := <-served:
		if errors.Is(err, http.ErrServerClosed) {
			return 0
		}
		say("%v", err)
		return 1
	}
}

// configPath is --config-out, or a new name under $XDG_RUNTIME_DIR/frostline/agent-device. Its folder must be this
// account's, mode 0700, and outside Frostline's state folder.
func configPath(o *Options) (string, error) {
	if o.ConfigOut != "" {
		path, err := filepath.Abs(o.ConfigOut)
		if err != nil {
			return "", err
		}
		if o.StateDir != "" && inside(path, o.StateDir) {
			return "", errors.New("--config-out may not be inside Frostline's state folder")
		}
		if err := privateDir(filepath.Dir(path)); err != nil {
			return "", fmt.Errorf("--config-out: %w", err)
		}
		return path, nil
	}
	if o.RuntimeDir == "" || !filepath.IsAbs(o.RuntimeDir) {
		return "", errors.New("XDG_RUNTIME_DIR is not set: pass --config-out PATH in a folder of yours with mode 0700, or use -- CMD")
	}
	dir := filepath.Join(o.RuntimeDir, "frostline", "agent-device")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return "", err
	}
	if err := privateDir(filepath.Join(o.RuntimeDir, "frostline")); err != nil {
		return "", err
	}
	if err := privateDir(dir); err != nil {
		return "", err
	}
	return filepath.Join(dir, randomHex(8)+".json"), nil
}

func inside(path, dir string) bool {
	rel, err := filepath.Rel(filepath.Clean(dir), path)
	return err == nil && rel != ".." && !strings.HasPrefix(rel, "../")
}

// privateDir checks dir is a real folder (not a link) of this account with mode 0700.
func privateDir(dir string) error {
	info, err := os.Lstat(dir)
	if err != nil {
		return err
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	switch {
	case !info.IsDir():
		return fmt.Errorf("%s is not a folder", dir)
	case !ok || int(st.Uid) != os.Getuid():
		return fmt.Errorf("%s is not this account's", dir)
	case info.Mode().Perm() != 0o700:
		return fmt.Errorf("%s must have mode 0700, not %o", dir, info.Mode().Perm())
	}
	return nil
}

// writeConfig writes the client's --remote-config file. A client reads that file as a remote connection, which it refuses
// without a tenant and a run id; the run id is this launch's, so leases from another launch never match it.
func writeConfig(path, base, secret string) error {
	data, err := json.Marshal(map[string]string{"daemonBaseUrl": base, "daemonAuthToken": secret, "tenant": configTenant,
		"runId": randomHex(16)})
	if err != nil {
		return err
	}
	file, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600) // #nosec G304 -- checked above
	if err != nil {
		return err
	}
	if _, err := file.Write(append(data, '\n')); err != nil {
		_ = file.Close()
		_ = os.Remove(path)
		return err
	}
	return file.Close()
}

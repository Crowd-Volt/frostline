package rn

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"time"

	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

// errPush is a push that stopped for a reason of the caller's: its text says what to do.
var errPush = errors.New("rn push")

func pushError(format string, args ...any) error {
	return fmt.Errorf("%w: "+format, append([]any{errPush}, args...)...)
}

// nativeChangedError refuses a shell whose native inputs are not the project's any more.
type nativeChangedError struct {
	shell   string
	changes []string
}

func (e *nativeChangedError) Error() string {
	return "the project's native code changed since this shell was built (" + strings.Join(firstFew(e.changes, 5), "; ") +
		"): build a new shell on a Mac (Release, arm64 simulator) and pass it with --shell"
}

func firstFew(list []string, n int) []string {
	if len(list) <= n {
		return list
	}
	return append(append([]string{}, list[:n]...), fmt.Sprintf("and %d more", len(list)-n))
}

// pushOptions is one `rn push`, its paths absolute.
type pushOptions struct {
	name     string // the app's registered name; with out, only the name its shell is kept under
	project  string
	shell    string // "" uses the one the last push kept
	out      string // write the finished app here and register nothing
	exporter string // expo, react-native, or "" for what the project installs
	entry    string
	hermesc  string
	stamped  map[string]string // the native inputs this push leaves in the app
	inputs   []string          // --native-input
	noWarm   bool
}

// LocalOnly reports rn words that need neither a device nor a box: stamp, and push --out.
func LocalOnly(args []string) bool {
	for len(args) > 0 && globalFlag(args[0]) {
		args = args[1:]
	}
	switch First(args) {
	case "stamp":
		return true
	case "push":
		for _, arg := range args[1:] {
			if arg == "--out" || strings.HasPrefix(arg, "--out=") {
				return true
			}
		}
	}
	return false
}

// absolute is path from the caller's folder, with a leading ~/ for the home folder.
func (e *Env) absolute(path string) string {
	if rest, found := strings.CutPrefix(path, "~/"); found {
		return filepath.Join(e.Home, rest)
	}
	if path == "" || filepath.IsAbs(path) {
		return path
	}
	return filepath.Join(e.Cwd, path)
}

// runPush is `rn push`: export the JavaScript here, put it into a release shell a Mac built once, and register the app or
// write it to --out.
func (e *Env) runPush(ctx context.Context, args []string) (int, error) {
	flags, err := parseWords(args, []string{"--project", "--shell", "--out", "--exporter", "--entry-file", "--hermesc", "--native-input"}, []string{"--no-warm"})
	if err != nil {
		return 0, err
	}
	path := func(name string) string {
		value, _ := flags.one(name)
		return e.absolute(value)
	}
	o := pushOptions{project: path("--project"), shell: path("--shell"), out: path("--out"), hermesc: path("--hermesc"),
		inputs: flags.values["--native-input"], noWarm: flags.on["--no-warm"]}
	if o.project == "" {
		o.project = e.Cwd
	}
	o.exporter, _ = flags.one("--exporter")
	o.entry, _ = flags.one("--entry-file")
	switch {
	case o.exporter != "" && o.exporter != exporterExpo && o.exporter != exporterRN:
		return 0, fmt.Errorf("%w: --exporter is expo or react-native", ErrUsage)
	case len(flags.words) > 1 || (len(flags.words) == 0 && o.out == ""):
		return 0, fmt.Errorf("%w: rn push takes one app name: frostline rn push MyApp --shell MyApp.app", ErrUsage)
	case len(flags.words) == 1:
		o.name = flags.words[0]
		if !configAppRx.MatchString(o.name) {
			return 0, fmt.Errorf("%w: %.80q is not an app name", ErrUsage, o.name)
		}
	case o.shell == "":
		return 0, fmt.Errorf("%w: rn push --out needs --shell, or the app name of an earlier push", ErrUsage)
	}
	if o.out != "" && filepath.Ext(o.out) != ".app" {
		return 0, fmt.Errorf("%w: --out names the app to write: a path that ends in .app", ErrUsage)
	}
	answer, err := e.push(ctx, &o)
	if err != nil {
		return e.pushFailure(ctx, err), nil
	}
	printJSON(e.IO.Stdout, answer)
	return exitFor(answer), nil
}

func (e *Env) pushFailure(ctx context.Context, err error) int {
	if ctx.Err() != nil {
		return 130
	}
	answer := map[string]any{"ok": false, "error": "rn", "message": strings.TrimPrefix(err.Error(), errPush.Error()+": ")}
	var changed *nativeChangedError
	if errors.As(err, &changed) {
		answer["error"], answer["changes"] = "native-changed", changed.changes
		e.withNext(answer, nil, nextstep.Words("build a new shell; or, if you know that this one still fits, record that with rn stamp "+observe.ShellQuote(changed.shell)))
	}
	printJSON(e.IO.Stdout, answer)
	return 1
}

// push keeps one folder per project and app name: the shell of the last push, and the app being made. Its lock serializes
// pushes of one app.
func (e *Env) push(ctx context.Context, o *pushOptions) (map[string]any, error) {
	store := e.shellStore(o.project, o.name, o.shell)
	unlock, err := store.lock()
	if err != nil {
		return nil, err
	}
	defer unlock()
	if o.out != "" { // before any work: nothing the caller made is replaced
		err = replaceable(o.out)
		if err != nil {
			return nil, err
		}
	}
	sh, native, err := store.open(ctx, o)
	if err != nil {
		return nil, err
	}
	b := &builder{env: e, o: o, shell: sh, work: store.work()}
	err = clearFolder(b.work)
	if err != nil {
		return nil, err
	}
	defer func() { _ = removeTree(b.work) }()
	err = b.build(ctx)
	if err != nil {
		return nil, err
	}
	answer := map[string]any{"ok": true, "native": native, "files": b.files, "bytes": b.bytes, "export_s": round(b.exported.Seconds(), 1),
		"compile_s": round(b.compiled.Seconds(), 1)}
	if o.out != "" {
		answer["app"] = o.out
		err = replaceTree(b.app, o.out)
	} else {
		answer["name"] = o.name
		var added bool
		if added, err = e.addPushed(ctx, o, b.app, answer); err == nil && !added {
			return answer, nil // the front's own refusal; the kept shell stays the one that worked
		}
	}
	if err != nil {
		return nil, err
	}
	if err := store.keep(b.app); err != nil {
		return nil, err
	}
	e.say("rn push: %d files replaced in %s (native code %s)", b.files, filepath.Base(sh.path), native)
	return answer, nil
}

// addPushed registers the finished app through the front and puts its answer into ours.
func (e *Env) addPushed(ctx context.Context, o *pushOptions, app string, answer map[string]any) (bool, error) {
	args := []string{"app", "add", app, "--name", o.name}
	if o.noWarm {
		args = append(args, "--no-warm")
	}
	added, err := e.CLI.stream(ctx, args, e.IO.Stderr, 30*time.Minute)
	if err != nil {
		return false, err
	}
	delete(added, "js_loop") // its hint is for an app whose JavaScript nothing here can replace
	answer["add"] = added
	if !ok(added) {
		answer["ok"], answer["error"], answer["message"] = false, added["error"], added["message"]
		return false, nil
	}
	return true, nil
}

func (e *Env) say(format string, args ...any) {
	if e.IO.Stderr != nil {
		_, _ = fmt.Fprintf(e.IO.Stderr, format+"\n", args...)
	}
}

// runStamp is `rn stamp APP`: record the project's native inputs in a build just made from it.
func (e *Env) runStamp(ctx context.Context, args []string) (int, error) {
	flags, err := parseWords(args, []string{"--project", "--native-input"}, nil)
	if err != nil {
		return 0, err
	}
	if len(flags.words) != 1 {
		return 0, fmt.Errorf("%w: rn stamp takes the app it records: frostline rn stamp MyApp.app", ErrUsage)
	}
	project, _ := flags.one("--project")
	if project = e.absolute(project); project == "" {
		project = e.Cwd
	}
	sh, err := openShell(e.absolute(flags.words[0]))
	if err != nil {
		return e.pushFailure(ctx, err), nil
	}
	inputs, err := nativeInputs(ctx, project, flags.values["--native-input"])
	if err == nil {
		err = writeStamp(sh.path, inputs, flags.values["--native-input"])
	}
	if err != nil {
		return e.pushFailure(ctx, err), nil
	}
	printJSON(e.IO.Stdout, map[string]any{"ok": true, "app": sh.path, "inputs": len(inputs)})
	return 0, nil
}

// replaceable refuses an --out that holds anything but an earlier push's app.
func replaceable(out string) error {
	_, err := os.Lstat(out)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("rn push: %w", err)
	}
	if stamp, serr := readStamp(out); serr != nil || stamp == nil {
		return pushError("%s exists and no push made it: name a new path, or remove it", out)
	}
	return nil
}

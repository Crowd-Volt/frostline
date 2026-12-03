package rn

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// PushOptions are the `rn push` options of the Python extension, already parsed.
type PushOptions struct {
	Name         string
	Project      string // default: the current directory
	Shell        string
	CacheDir     string // default: ~/.cache/frostline/rn-shells
	Exporter     string // "expo" (default) or "react-native"
	EntryFile    string
	Hermesc      string
	BundlePath   string // default: main.jsbundle
	AssetsPath   string // default: assets
	NativeInputs []string
	StageOnly    bool
	Shared       bool
}

// pushPlan is PushOptions after validation: paths made absolute and slash-normalised, defaults applied.
type pushPlan struct {
	*PushOptions
	project string
	bundle  string
	assets  string
}

// Push exports the project's JavaScript locally and splices it into a simulator release shell built from the same native
// inputs, then hands the result to the Frostline front (`push`, or `add` with StageOnly). It prints what the Python
// `rn push` printed and returns the exit code `frostline rn` would: the front's own, or 1 with a JSON error line for the
// refusals the Python reported (OSError, ValueError, SubprocessError).
func Push(ctx context.Context, cli CLI, o *PushOptions, stdout, stderr io.Writer) int {
	code, err := pushRunPush(ctx, cli, o, stdout, stderr)
	if err != nil {
		if ctx.Err() != nil {
			return 130
		}
		pushLog(stdout, "{\"ok\": false, \"error\": \"rn\", \"message\": %s}\n", pushPyQuote(err.Error()))
		return 1
	}
	return code
}

func newPushPlan(o *PushOptions) (*pushPlan, error) {
	opts := *o
	if opts.Exporter == "" {
		opts.Exporter = "expo"
	}
	if opts.Exporter != "expo" && opts.Exporter != "react-native" {
		return nil, pushValueErr("invalid choice: %s (choose from 'expo', 'react-native')", pushPyRepr(opts.Exporter))
	}
	if opts.CacheDir == "" {
		opts.CacheDir = "~/.cache/frostline/rn-shells"
	}
	if opts.BundlePath == "" {
		opts.BundlePath = "main.jsbundle"
	}
	if opts.AssetsPath == "" {
		opts.AssetsPath = "assets"
	}
	project := opts.Project
	if project == "" {
		project = "."
	}
	resolved, err := pushPyResolve(project)
	if err != nil {
		return nil, err
	}
	plan := &pushPlan{PushOptions: &opts, project: resolved}
	if opts.Shared && !opts.StageOnly {
		return nil, pushValueErr("--shared requires --stage-only")
	}
	if plan.bundle, err = pushRelativePath(opts.BundlePath); err != nil {
		return nil, err
	}
	if plan.assets, err = pushRelativePath(opts.AssetsPath); err != nil {
		return nil, err
	}
	return plan, nil
}

// pushRelativePath is `Path(p).as_posix()` for a path that must stay inside the shell: not absolute, no `..`, not empty.
func pushRelativePath(p string) (string, error) {
	var parts []string
	if !strings.HasPrefix(p, "/") {
		for _, part := range strings.Split(p, "/") {
			if part == ".." {
				parts = nil
				break
			}
			if part != "" && part != "." {
				parts = append(parts, part)
			}
		}
	}
	if len(parts) == 0 {
		return "", pushValueErr("bundle and asset paths must be relative to the shell")
	}
	return strings.Join(parts, "/"), nil
}

func pushRunPush(ctx context.Context, cli CLI, o *PushOptions, stdout, stderr io.Writer) (int, error) {
	plan, err := newPushPlan(o)
	if err != nil {
		return 0, err
	}
	toolchain, err := plan.toolchain(ctx, stderr)
	if err != nil {
		return 0, err
	}
	fingerprint, err := pushNativeFingerprint(plan.project, toolchain, o.NativeInputs)
	if err != nil {
		return 0, err
	}
	layout := map[string]any{"bundle": plan.bundle, "assets": plan.assets, "exporter": plan.Exporter, "entry": nil}
	if plan.EntryFile != "" {
		layout["entry"] = plan.EntryFile
	}
	keyText, err := pushPyJSON([]any{plan.project, plan.Name, fingerprint, layout}, false)
	if err != nil {
		return 0, err
	}
	keySum := sha256.Sum256([]byte(keyText))
	key := hex.EncodeToString(keySum[:])
	base, err := pushPyResolve(pushPyExpandUser(plan.CacheDir))
	if err != nil {
		return 0, err
	}
	cache := base + "/" + key
	pushLog(stderr, "Native fingerprint %s\n", fingerprint)
	if err = os.MkdirAll(base, 0o700); err != nil {
		return 0, pushOsErr(err)
	}
	lock, err := pushOpen(cache+".lock", os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
	if err != nil {
		return 0, pushOsErr(err)
	}
	defer pushCloseQuiet(lock)
	if err := pushLock(lock); err != nil {
		return 0, pushOsErr(err)
	}
	return plan.update(ctx, cli, cache, stdout, stderr)
}

// toolchain is the Xcode and simulator SDK the shell was built with: read from the supplied shell's Info.plist, or from
// the machine on macOS.
func (p *pushPlan) toolchain(ctx context.Context, stderr io.Writer) ([]any, error) {
	switch {
	case p.Shell != "":
		return pushShellToolchain(pushPyExpandUser(p.Shell))
	case runtime.GOOS == "darwin":
		return pushXcodeToolchain(ctx, stderr)
	default:
		return nil, pushValueErr("pass --shell from the existing native build cache to read its Xcode and SDK versions")
	}
}

func pushShellToolchain(shell string) ([]any, error) {
	data, err := pushReadFile(shell + "/Info.plist")
	if err != nil {
		return nil, pushOsErr(err)
	}
	info, err := pushParsePlist(data)
	if err != nil {
		return nil, err
	}
	if info == nil {
		return nil, pushValueErr("the supplied shell's Info.plist is not a dictionary")
	}
	out := make([]any, 0, 4)
	for _, key := range []string{"DTXcode", "DTXcodeBuild", "DTSDKName", "DTSDKBuild"} {
		if !pushPyTruthy(info[key]) {
			return nil, pushValueErr("the supplied shell must record its Xcode and simulator SDK versions in Info.plist")
		}
		out = append(out, info[key])
	}
	return out, nil
}

func pushXcodeToolchain(ctx context.Context, stderr io.Writer) ([]any, error) {
	const limit = 30 * time.Second
	text, err := pushOutput(ctx, []string{"xcodebuild", "-version"}, "", limit, stderr)
	if err != nil {
		return nil, err
	}
	lines := strings.Split(strings.ReplaceAll(strings.TrimRight(text, "\r\n"), "\r\n", "\n"), "\n")
	if len(lines) < 2 {
		return nil, pushValueErr("list index out of range")
	}
	version := strings.Split(strings.TrimPrefix(lines[0], "Xcode "), ".")
	for len(version) < 3 {
		version = append(version, "0")
	}
	var number [3]int
	for i := range number {
		if number[i], err = strconv.Atoi(strings.TrimSpace(version[i])); err != nil {
			return nil, pushValueErr("invalid literal for int() with base 10: %s", pushPyRepr(version[i]))
		}
	}
	probe := func(flag string) (string, error) {
		out, probeErr := pushOutput(ctx, []string{"xcrun", "--sdk", "iphonesimulator", flag}, "", limit, stderr)
		return strings.TrimSpace(out), probeErr
	}
	sdk, err := probe("--show-sdk-version")
	if err != nil {
		return nil, err
	}
	build, err := probe("--show-sdk-build-version")
	if err != nil {
		return nil, err
	}
	return []any{
		fmt.Sprintf("%02d%d%d", number[0], number[1], number[2]),
		strings.TrimPrefix(lines[1], "Build version "),
		"iphonesimulator" + sdk,
		build,
	}, nil
}

// pushCachedShells is cache.glob('*.app'), sorted.
func pushCachedShells(cache string) ([]string, error) {
	entries, err := pushReadDir(cache)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return nil, nil
		}
		return nil, pushOsErr(err)
	}
	var shells []string
	for _, e := range entries {
		if strings.HasSuffix(e.Name(), ".app") {
			shells = append(shells, cache+"/"+e.Name())
		}
	}
	return shells, nil
}

// update is the body of push once the cache entry is locked.
func (p *pushPlan) update(ctx context.Context, cli CLI, cache string, stdout, stderr io.Writer) (int, error) {
	shells, err := pushCachedShells(cache)
	if err != nil {
		return 0, err
	}
	shell, err := p.pickShell(shells)
	if err != nil {
		return 0, err
	}
	hermesc := ""
	if p.Hermesc != "" {
		if hermesc, err = pushPyResolve(pushPyExpandUser(p.Hermesc)); err != nil {
			return 0, err
		}
	}
	target := shell + "/" + p.bundle
	resolvedTarget, err := pushPyResolve(target)
	if err != nil {
		return 0, err
	}
	if !pushIsFile(target) || pushIsSymlink(target) || !pushIsRelativeTo(resolvedTarget, shell) {
		return 0, pushValueErr("cached shell has no embedded bundle at %s", p.bundle)
	}
	work, err := os.MkdirTemp("", "frostline-rn-")
	if err != nil {
		return 0, pushOsErr(err)
	}
	defer func() { _ = pushForceRemoveAll(work) }()
	app, size, err := p.spliceApp(ctx, work, shell, target, hermesc, stdout, stderr)
	if err != nil {
		return 0, err
	}
	pushLog(stderr, "native unchanged → JS-only (%d files, %.1f KB)\n", size.files, float64(size.bytes)/1024)
	args := []string{"push", app, "--name", p.Name}
	if p.StageOnly {
		args = []string{"app", "add", app, "--name", p.Name, "--no-warm"}
	} else {
		base := shell
		if len(shells) == 1 {
			base = shells[0]
		}
		args = append(args, "--base", base)
	}
	if p.Shared {
		args = append(args, "--shared")
	}
	code, err := pushRunFront(ctx, cli, args, stdout, stderr)
	if err != nil || code != 0 {
		return code, err
	}
	return 0, p.keep(app, cache)
}

func (p *pushPlan) pickShell(shells []string) (string, error) {
	if p.Shell == "" {
		if len(shells) != 1 {
			return "", pushValueErr("native changed → full build needed; build and add the simulator .app, then pass --shell APP")
		}
		return shells[0], nil
	}
	shell, err := pushPyResolve(pushPyExpandUser(p.Shell))
	if err != nil {
		return "", err
	}
	if pushPySuffix(shell) != ".app" || !pushIsFile(shell+"/Info.plist") {
		return "", pushValueErr("provide a locally built simulator .app as the shell")
	}
	return shell, nil
}

// pushRunFront runs the Frostline front with the caller's output and returns its exit status.
func pushRunFront(ctx context.Context, cli CLI, args []string, stdout, stderr io.Writer) (int, error) {
	cmd := cli.Command(ctx, args...)
	cmd.Stdout, cmd.Stderr = stdout, stderr
	cmd.WaitDelay = 5 * time.Second
	err := cmd.Run()
	if err == nil {
		return 0, nil
	}
	var exit *exec.ExitError
	if !errors.As(err, &exit) {
		return 0, pushOsErr(err)
	}
	if status, ok := exit.Sys().(syscall.WaitStatus); ok && status.Signaled() {
		return -int(status.Signal()) & 0xff, nil
	}
	return exit.ExitCode(), nil
}

// pushSize is what the splice changed: how many files and how many bytes.
type pushSize struct {
	files int
	bytes int64
}

// spliceApp exports the JavaScript, copies the shell into work and puts the new bundle and assets into the copy. It returns
// the copy, which is checked to differ from the shell in nothing the signature covers.
func (p *pushPlan) spliceApp(ctx context.Context, work, shell, target, hermesc string, stdout, stderr io.Writer) (string, pushSize, error) {
	exported, bundle := work+"/export", work+"/bundle"
	if err := os.Mkdir(exported, 0o700); err != nil {
		return "", pushSize{}, pushOsErr(err)
	}
	env := append(os.Environ(), "NODE_ENV=production")
	command := []string{"npx", "--no-install", "expo", "export:embed"}
	entry := p.EntryFile
	if p.Exporter == "react-native" {
		command = []string{"npx", "--no-install", "react-native", "bundle"}
		if entry == "" {
			entry = "index.js"
		}
	}
	if entry != "" {
		command = append(command, "--entry-file", entry)
	}
	command = append(command, "--platform", "ios", "--dev", "false", "--minify", "true", "--bundle-output", bundle, "--assets-dest", exported)
	if err := pushRun(ctx, command, p.project, env, stdout, stderr); err != nil {
		return "", pushSize{}, err
	}
	if info, err := os.Stat(bundle); err != nil || !info.Mode().IsRegular() || info.Size() == 0 {
		return "", pushSize{}, pushValueErr("the exporter produced no bundle")
	}
	assets, err := pushSpliceLayout(shell, exported, p.assets)
	if err != nil {
		return "", pushSize{}, err
	}
	app := work + "/" + filepath.Base(shell)
	if err = pushCopyTree(shell, app); err != nil {
		return "", pushSize{}, pushOsErr(err)
	}
	err = pushRestoreMachoModes(app)
	if err != nil {
		return "", pushSize{}, err
	}
	protected, err := pushProtectedShellFiles(app)
	if err != nil {
		return "", pushSize{}, err
	}
	compiled, err := pushEmbedBundle(ctx, bundle, target, hermesc, p.project, env, stdout, stderr)
	if err != nil {
		return "", pushSize{}, err
	}
	if err = pushReplaceFile(compiled, app+"/"+p.bundle); err != nil {
		return "", pushSize{}, pushOsErr(err)
	}
	if len(assets) > 0 {
		if err = os.RemoveAll(app + "/" + p.assets); err != nil {
			return "", pushSize{}, pushOsErr(err)
		}
		if err = pushCopyTree(exported+"/"+p.assets, app+"/"+p.assets); err != nil {
			return "", pushSize{}, pushOsErr(err)
		}
	}
	if p.Exporter == "expo" && pushIsDir(app+"/EXConstants.bundle") {
		err = pushUpdateExpoConstants(ctx, p.project, app+"/EXConstants.bundle", stdout, stderr)
		if err != nil {
			return "", pushSize{}, err
		}
	}
	after, err := pushProtectedShellFiles(app)
	if err != nil {
		return "", pushSize{}, err
	}
	if !pushProtectedEqual(protected, after) {
		return "", pushSize{}, pushValueErr("native files changed → build and add")
	}
	info, err := os.Stat(compiled)
	if err != nil {
		return "", pushSize{}, pushOsErr(err)
	}
	size := pushSize{files: 1 + len(assets), bytes: info.Size()}
	for _, rel := range assets {
		asset, err := os.Stat(exported + "/" + rel)
		if err != nil {
			return "", pushSize{}, pushOsErr(err)
		}
		size.bytes += asset.Size()
	}
	return app, size, nil
}

func pushProtectedEqual(a, b map[string]pushProtectedEntry) bool {
	if len(a) != len(b) {
		return false
	}
	for k, v := range a {
		if w, ok := b[k]; !ok || v != w {
			return false
		}
	}
	return true
}

// keep replaces the cached shell with the one just pushed, only after the front accepted it: the copy is staged beside the
// cache, the old entry moved aside, and the old entry put back if the swap fails.
func (p *pushPlan) keep(app, cache string) error {
	work, err := os.MkdirTemp(filepath.Dir(cache), ".new-")
	if err != nil {
		return pushOsErr(err)
	}
	defer func() { _ = pushForceRemoveAll(work) }()
	staged := work + "/entry"
	if err = os.Mkdir(staged, 0o700); err != nil {
		return pushOsErr(err)
	}
	if err = pushCopyTree(app, staged+"/"+filepath.Base(app)); err != nil {
		return pushOsErr(err)
	}
	backup := work + "/previous"
	if pushExists(cache) {
		if err = os.Rename(cache, backup); err != nil {
			return pushOsErr(err)
		}
	}
	if err = os.Rename(staged, cache); err != nil {
		if pushExists(backup) {
			_ = os.Rename(backup, cache)
		}
		return pushOsErr(err)
	}
	return nil
}

// pushUpdateExpoConstants regenerates the app config of the Expo constants bundle inside the copied shell, with the project's own
// expo-constants script.
func pushUpdateExpoConstants(ctx context.Context, project, destination string, stdout, stderr io.Writer) error {
	if pushIsSymlink(destination) {
		return pushValueErr("Expo constants bundle must be a physical directory")
	}
	const find = "require('path').join(require('path').dirname(require.resolve('expo-constants/package.json')), 'scripts/build/getAppConfig.js')"
	text, err := pushOutput(ctx, []string{"node", "-p", find}, project, 0, stderr)
	if err != nil {
		return err
	}
	env := append(os.Environ(), "NODE_ENV=production")
	return pushRun(ctx, []string{"node", strings.TrimSpace(text), project, destination}, project, env, stdout, stderr)
}

// pushLog writes a diagnostic line; a closed output is not worth failing the push for.
func pushLog(w io.Writer, format string, args ...any) {
	_, _ = fmt.Fprintf(w, format, args...)
}

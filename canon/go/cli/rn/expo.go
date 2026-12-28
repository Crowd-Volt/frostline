package rn

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"syscall"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/internal/lockwait"
)

// `rn up` in an Expo project that names no app: Expo Go, Expo's own client, opens the project with no build and no Mac. Expo
// Go is Expo's app. This fetches it from Expo's address on the machine that asks, once per SDK; no part of Frostline carries it.

// Where Expo says which Expo Go belongs to an SDK (the address its own command line asks), and the folder Expo builds that Expo
// Go from: its Podfile.lock and package.json name the native code inside. Variables so a test can answer for them.
var (
	expoVersionsURL = "https://api.expo.dev/v2/versions/latest"
	expoGoSourceURL = "https://raw.githubusercontent.com/expo/expo/sdk-%s/apps/expo-go/"
	expoClient      = http.DefaultClient
)

const (
	expoGoPrefix    = "ExpoGo-"
	devBuildDocs    = "https://github.com/crowd-volt/frostline/blob/main/docs/react-native.md#before-the-first-run"
	expoAnswerBytes = 8 << 20
)

var expoGoNameRx = regexp.MustCompile(`^` + expoGoPrefix + `([0-9]+)$`)

// expoProject is the Expo project a folder belongs to.
type expoProject struct {
	dir  string // the folder with its package.json
	expo string // the installed expo package
	sdk  string // its major version, "58"
	node string // the versions of Node it says it runs on
}

type packageFile struct {
	Dependencies map[string]string `json:"dependencies"`
	Version      string            `json:"version"`
	Engines      struct {
		Node string `json:"node"`
	} `json:"engines"`
}

func readPackage(dir string) (*packageFile, error) {
	data, err := hostReadFile(filepath.Join(dir, "package.json"))
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	var out packageFile
	if err = json.Unmarshal(data, &out); err != nil {
		return nil, fmt.Errorf("rn: %s: %w", filepath.Join(dir, "package.json"), err)
	}
	return &out, nil
}

// installedPackage is where node finds NAME from DIR: the nearest node_modules above it, links resolved.
func installedPackage(dir, name string) string {
	for {
		found := filepath.Join(dir, "node_modules", filepath.FromSlash(name))
		if _, err := os.Stat(filepath.Join(found, "package.json")); err == nil {
			if target, rerr := filepath.EvalSymlinks(found); rerr == nil {
				return target
			}
			return found
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return ""
		}
		dir = parent
	}
}

// findExpoProject is the nearest folder with a package.json, when that names expo: nil for any other folder.
func findExpoProject(dir string) (*expoProject, error) {
	for ; ; dir = filepath.Dir(dir) {
		if _, err := os.Stat(filepath.Join(dir, "package.json")); err == nil {
			break
		}
		if dir == filepath.Dir(dir) {
			return nil, nil //nolint:nilnil // no project is an answer
		}
	}
	own, err := readPackage(dir)
	if err != nil || own.Dependencies["expo"] == "" {
		return nil, err
	}
	p := &expoProject{dir: dir, expo: installedPackage(dir, "expo")}
	if p.expo == "" {
		return nil, &nextError{msg: "this Expo project's packages are not installed",
			next: nextstep.Program(installer(dir), "install").Hint("in the project, " + dir + "; then run this again")}
	}
	pkg, err := readPackage(p.expo)
	if err != nil {
		return nil, err
	}
	p.sdk, _, _ = strings.Cut(pkg.Version, ".")
	p.node = pkg.Engines.Node
	return p, nil
}

// installer is what installs this project's packages: the tool whose lock file lies in it, or above it in a workspace.
func installer(dir string) string {
	for {
		for _, tool := range [][2]string{{"pnpm-lock.yaml", "pnpm"}, {"yarn.lock", "yarn"}, {"bun.lock", "bun"},
			{"bun.lockb", "bun"}, {"package-lock.json", "npm"}} {
			if _, err := os.Stat(filepath.Join(dir, tool[0])); err == nil {
				return tool[1]
			}
		}
		if dir == filepath.Dir(dir) {
			return "npm"
		}
		dir = filepath.Dir(dir)
	}
}

// expoFor is the Expo project `rn up` opens in Expo Go: the caller named no app, or named that Expo Go itself.
func (e *Env) expoFor(app string) (*expoProject, error) {
	named := expoGoNameRx.FindStringSubmatch(app)
	if app != "" && named == nil {
		return nil, nil //nolint:nilnil // an app of the caller's own
	}
	p, err := findExpoProject(e.Cwd)
	if err != nil || p == nil {
		return nil, err
	}
	if len(named) == 2 && named[1] != p.sdk {
		return nil, &nextError{msg: fmt.Sprintf("%s opens projects of Expo SDK %s, and this one is SDK %s", app, named[1], p.sdk), next: nextstep.Frostline("rn", "up", expoGoPrefix+p.sdk)}
	}
	return p, nil
}

// tool runs one of the project's own Expo programs (a file under node_modules/expo/bin) and returns what it prints. It has a process
// group of its own, which ends with its answer: a helper that the project's files start in it neither stays nor holds the answer up.
func (p *expoProject) tool(ctx context.Context, name string, args ...string) ([]byte, error) {
	out, err := os.CreateTemp("", "frostline-rn-") // a file and not a pipe: a pipe would wait for every helper that holds it
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	defer func() { _ = out.Close(); _ = os.Remove(out.Name()) }()
	cmd := exec.CommandContext(ctx, "node", append([]string{filepath.Join(p.expo, "bin", name)}, args...)...) //nolint:gosec // the project's own Expo
	cmd.Dir, cmd.Stdout, cmd.SysProcAttr = p.dir, out, &syscall.SysProcAttr{Setpgid: true}
	endGroup := func() error { return syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL) }
	cmd.Cancel = endGroup
	err = cmd.Run()
	if cmd.Process != nil {
		_ = endGroup() // nothing left is no error
	}
	if errors.Is(err, exec.ErrNotFound) {
		return nil, errNoNode
	}
	if err != nil {
		return nil, err //nolint:wrapcheck // the caller says what it asked for
	}
	return io.ReadAll(io.NewSectionReader(out, 0, expoAnswerBytes)) //nolint:wrapcheck // the same
}

var errNoNode = &nextError{msg: "node is not installed here (or not on PATH), and an Expo project needs it", next: anew().Hint("install Node.js first")}

// nodeRx is one version in the range a package gives for Node ("^22.13.0 || >=24"); group 1 marks an upper end.
var nodeRx = regexp.MustCompile(`(<=?\s*)?v?(\d+(?:\.\d+){0,2})`)

// nodeFits refuses a Node older than this Expo runs on, before anything is fetched: Expo would warn, start, and end in its own code.
func (p *expoProject) nodeFits(ctx context.Context) error {
	needs := ""
	for _, m := range nodeRx.FindAllStringSubmatch(p.node, -1) {
		if m[1] == "" && (needs == "" || lifecycle.VersionBelow(m[2], needs)) {
			needs = m[2]
		}
	}
	if needs == "" {
		return nil
	}
	out, err := exec.CommandContext(ctx, "node", "--version").Output()
	if errors.Is(err, exec.ErrNotFound) {
		return errNoNode
	}
	have := strings.TrimPrefix(strings.TrimSpace(string(out)), "v")
	if !lifecycle.VersionBelow(have, needs) {
		return nil
	}
	return &nextError{msg: fmt.Sprintf("Expo SDK %s needs Node.js %s or newer, and node is %s here", p.sdk, needs, have),
		next: anew().Hint("install a newer Node.js first: https://nodejs.org/en/download")}
}

// version is the installed version of one of the project's packages, "" when it cannot be read.
func (p *expoProject) version(name string) string {
	if dir := installedPackage(p.dir, name); dir != "" {
		if pkg, err := readPackage(dir); err == nil {
			return pkg.Version
		}
	}
	return ""
}

// nativePackages are the project's packages with native iOS code and the pods each one is built as, as Expo's own linking tool
// finds them for a build. It knows Expo's modules and React Native's in two questions, each a node of its own; both run at once.
func (p *expoProject) nativePackages(ctx context.Context) (map[string][]string, error) {
	ctx, stop := context.WithCancel(ctx)
	defer stop()
	var expo struct {
		Modules []struct {
			Name string `json:"packageName"`
			Pods []struct {
				Name string `json:"podName"`
			} `json:"pods"`
		} `json:"modules"`
	}
	var native struct {
		Dependencies map[string]struct {
			Platforms struct {
				IOS struct {
					Podspec string `json:"podspecPath"`
				} `json:"ios"`
			} `json:"platforms"`
		} `json:"dependencies"`
	}
	second := make(chan error, 1)
	go func() { second <- p.toolJSON(ctx, &native, "react-native-config", "--platform", "ios", "--json") }()
	if err := p.toolJSON(ctx, &expo, "resolve", "--platform", "apple", "--json"); err != nil {
		stop()
		<-second // its node has ended before this returns
		return nil, err
	}
	if err := <-second; err != nil {
		return nil, err
	}
	pods := map[string][]string{}
	for _, m := range expo.Modules {
		for _, pod := range m.Pods {
			pods[m.Name] = append(pods[m.Name], pod.Name)
		}
	}
	for name, dep := range native.Dependencies {
		pods[name] = append(pods[name], strings.TrimSuffix(filepath.Base(dep.Platforms.IOS.Podspec), ".podspec"))
	}
	return pods, nil
}

// toolJSON is Expo's linking tool's answer to one question, read into answer.
func (p *expoProject) toolJSON(ctx context.Context, answer any, question ...string) error {
	out, err := p.tool(ctx, "autolinking", question...)
	if err != nil {
		return err
	}
	if err = json.Unmarshal(out, answer); err != nil {
		return fmt.Errorf("rn: %w", err)
	}
	return nil
}

// podRx is one built pod of a Podfile.lock ("  - ExpoFont (58.0.3):", "  - RNSVG/common (15.1):").
var podRx = regexp.MustCompile(`(?m)^  - "?([^ "/(:]+)`)

// insideExpoGo asks Expo what this SDK's Expo Go is built from: pod names and package names.
func (p *expoProject) insideExpoGo(ctx context.Context) (map[string]bool, error) {
	source, have := fmt.Sprintf(expoGoSourceURL, p.sdk), map[string]bool{}
	lock, err := expoFetch(ctx, source+"ios/Podfile.lock")
	if err != nil {
		return nil, err
	}
	built, _, _ := strings.Cut(string(lock), "\nDEPENDENCIES:")
	for _, m := range podRx.FindAllStringSubmatch(built, -1) {
		have[m[1]] = true
	}
	if len(have) == 0 {
		return nil, notExpos(source+"ios/Podfile.lock", "a list of pods")
	}
	list, err := expoFetch(ctx, source+"package.json") // a few are named only here: expo-splash-screen, which Expo Go answers for itself
	if err != nil {
		return nil, err
	}
	var pkg packageFile
	if err = json.Unmarshal(list, &pkg); err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	for name := range pkg.Dependencies {
		have[name] = true
	}
	return have, nil
}

// stepsAside is how a package behaves in an Expo Go that lacks its native part.
type stepsAside struct {
	needs string // the native module of Expo Go it uses instead; "" for none
	since string // the first version that does not stop there; "" when every one tried went on
	but   string // what a person must know all the same
	from  string // the first version that is true of
}

// runsWithout are packages whose JavaScript works, or steps aside, there. Each was run with no native module behind it, at the
// versions named.
var runsWithout = map[string]stepsAside{
	"react-native-get-random-values": {needs: "ExpoCrypto"}, // 1.11.0 and 2.1.0, index.js: global.expo.modules.ExpoCrypto comes first
	"@sentry/react-native":           {},                    // 5.24.3 to 8.40.2: no RNSentry, no native calls; errors still go out from JavaScript
	"react-native-purchases": {since: "8.11.0", from: "9.6.0", // 8.10.1 throws at import; 9.5.0 still took any key
		but: "RevenueCat takes only a Test Store key (test_...) in Expo Go: its configure throws with the App Store's (appl_...)"},
	"react-native-purchases-ui": {since: "8.11.0"},
	"expo-insights":             {}, // 58.0.11, src/index.ts: `export default {}`
}

// compareNative sorts the project's native packages that are not whole in Expo Go. missing: none of a package's native code is
// there and its JavaScript needs it. partly: it runs, or it may (a part of it is there), so a person hears of it and nothing
// stops: a wrong refusal costs more than a red screen that names the package. expo-dev-client and its parts are for development
// builds and do nothing in Expo Go, so they are neither. version says which one of a package is installed.
func compareNative(have map[string]bool, native map[string][]string, version func(string) string) (missing, partly []string) {
	for name, pods := range native {
		there := 0
		for _, pod := range pods {
			if have[pod] {
				there++
			}
		}
		without, runs := runsWithout[name]
		switch {
		case there == len(pods) || have[name] || strings.HasPrefix(name, "expo-dev-"):
		case there == 0 && runs && without.since != "" && lifecycle.VersionBelow(version(name), without.since):
			missing = append(missing, name+" "+version(name)+" ("+without.since+" and later run without it)")
		case runs && without.needs != "" && have[without.needs]: // as good as there
		case there > 0 || runs && without.needs == "":
			partly = append(partly, name)
		default:
			missing = append(missing, name)
		}
	}
	slices.Sort(missing)
	slices.Sort(partly)
	return missing, partly
}

// expoFetch gets a small answer of Expo's.
func expoFetch(ctx context.Context, url string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	body, _, err := expoOpen(ctx, url)
	if err != nil {
		return nil, err
	}
	defer func() { _ = body.Close() }()
	data, err := io.ReadAll(io.LimitReader(body, expoAnswerBytes))
	if err != nil {
		return nil, fmt.Errorf("%s: %w", url, err)
	}
	return data, nil
}

func expoOpen(ctx context.Context, url string) (io.ReadCloser, int64, error) {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, url, http.NoBody)
	if err != nil {
		return nil, 0, fmt.Errorf("rn: %w", err)
	}
	client := *expoClient
	client.CheckRedirect = httpsOnly
	answer, err := client.Do(request)
	if err != nil {
		return nil, 0, fmt.Errorf("rn: %w", err)
	}
	if answer.StatusCode != http.StatusOK {
		_ = answer.Body.Close()
		return nil, 0, &expoStatus{url: url, status: answer.Status, code: answer.StatusCode}
	}
	return answer.Body, answer.ContentLength, nil
}

// expoStatus is an answer of a server that is not the file.
type expoStatus struct {
	url, status string
	code        int
}

func (s *expoStatus) Error() string { return s.url + " answered " + s.status }

// unreached is a failed question to Expo with the next step its cause asks for.
func unreached(what string, err error) error {
	next := anew().Hint("check the network of this machine first")
	var status *expoStatus
	var certificate *tls.CertificateVerificationError
	switch {
	case errors.As(err, &status) && status.code >= http.StatusInternalServerError:
		next = anew().Hint("wait a little: the server has a problem")
	case errors.As(err, &status):
		next = signIn()
	case errors.As(err, &certificate):
		next = anew().Hint("this network answers in place of Expo, with a certificate this machine does not trust: use another network, or add " +
			"that certificate to the trusted ones of this machine first (update-ca-certificates on Debian and Ubuntu)")
	}
	return &nextError{msg: what + ": " + err.Error(), next: next}
}

// signIn is the next step when something answered that is not Expo.
func signIn() nextstep.Step {
	return anew().Hint("open that address in a browser on this network first")
}

// httpsOnly follows a redirect only to another https address: what comes is run on this machine.
func httpsOnly(next *http.Request, via []*http.Request) error {
	if next.URL.Scheme != "https" {
		return fmt.Errorf("it was sent on to %s, which is not https", next.URL.Redacted())
	}
	if len(via) >= 10 {
		return errors.New("it was sent on 10 times")
	}
	return nil
}

// fits refuses a project with native code that Expo Go does not have: the app would stop where it uses it. A check that
// cannot run (no network, an SDK whose list is not there) stops nothing and says so. warning is what a person must know though the
// project opens.
func (e *Env) fits(ctx context.Context, p *expoProject) (warning string, err error) {
	ctx, stop := context.WithCancel(ctx)
	defer stop()
	var have map[string]bool
	lists := make(chan error, 1)
	go func() { // Expo's lists come over the network while node looks at the project
		var lerr error
		have, lerr = p.insideExpoGo(ctx)
		lists <- lerr
	}()
	native, err := p.nativePackages(ctx)
	if errors.Is(err, errNoNode) {
		return "", err
	}
	if err == nil {
		err = <-lists
	}
	if ctx.Err() != nil {
		return "", ctx.Err()
	}
	if err != nil {
		e.say("rn up: could not check whether every native package of this project is in Expo Go (%v); going on", err)
		return "", nil
	}
	missing, partly := compareNative(have, native, p.version)
	if len(partly) > 0 {
		warning = "Expo Go has not all native code of " + strings.Join(partly, ", ") + ": the app runs, and what needs that code does nothing or says so"
	}
	for _, name := range partly {
		if without := runsWithout[name]; without.but != "" && !lifecycle.VersionBelow(p.version(name), without.from) {
			warning += ". " + without.but
		}
	}
	if len(missing) == 0 {
		return warning, nil
	}
	return "", &nextError{kind: "unsupported",
		msg: "Expo Go does not contain the native code of " + strings.Join(missing, ", ") + ", and the app stops where it uses it. This " +
			"project needs a development build, which a Mac or a macOS CI runner makes once; edits then work the same way",
		next: nextstep.Frostline("rn", "up", expoGoPrefix+p.sdk).Hint("it opens the project in Expo Go anyway, for an app that also runs without that " +
			"code; for any other make that build: " + devBuildDocs)}
}

// expoGo is what is known of a fetched Expo Go. It stays beside the RN state, so the same version cannot come back as other bytes.
type expoGo struct {
	Version string `json:"version"`
	URL     string `json:"url"`
	SHA256  string `json:"sha256"`
	Bytes   int64  `json:"bytes"`
}

// askExpoGo asks Expo which Expo Go opens projects of this SDK on a simulator.
func askExpoGo(ctx context.Context, sdk string) (*expoGo, error) {
	var versions struct {
		Data struct {
			SDKs map[string]struct {
				URL     string `json:"iosClientUrl"`
				Version string `json:"iosClientVersion"`
			} `json:"sdkVersions"`
		} `json:"data"`
	}
	answer, err := expoFetch(ctx, expoVersionsURL)
	if err == nil && json.Unmarshal(answer, &versions) != nil {
		return nil, notExpos(expoVersionsURL, "Expo's list of versions")
	}
	if err != nil {
		return nil, unreached("could not ask Expo which Expo Go belongs to SDK "+sdk, err)
	}
	found := versions.Data.SDKs[sdk+".0.0"]
	if !strings.HasPrefix(found.URL, "https://") {
		return nil, &nextError{kind: "unsupported", msg: "Expo publishes no Expo Go for simulators for SDK " + sdk, next: nextstep.Words("make a development build: " + devBuildDocs)}
	}
	return &expoGo{Version: found.Version, URL: found.URL}, nil
}

func notExpos(url, what string) error {
	return &nextError{msg: url + " did not answer with " + what + ": a proxy or the sign-in page of this network may have answered instead",
		next: signIn()}
}

// hasApp says whether an app of this name is among this account's apps.
func (e *Env) hasApp(ctx context.Context, name string) (bool, error) {
	listed, err := e.CLI.JSON(ctx, []string{"app", "list"}, time.Minute)
	if err != nil {
		return false, err
	}
	rows, _ := listed["apps"].([]any)
	return slices.ContainsFunc(rows, func(raw any) bool { row, _ := raw.(map[string]any); return text(row, "name") == name }), nil
}

// ensureExpoGo adds Expo Go for the project's SDK to this box's apps, unless it is there. The answer is nil when it was. One call
// of this account fetches at a time: a second one waits and finds the app, and what a killed one left is removed.
func (e *Env) ensureExpoGo(ctx context.Context, p *expoProject, dir string) (*expoGo, error) {
	name, base := expoGoPrefix+p.sdk, filepath.Dir(dir)
	if there, err := e.hasApp(ctx, name); err != nil || there {
		return nil, err
	}
	turn, err := hostOpen(filepath.Join(base, "expo-go.lock"), os.O_RDWR|os.O_CREATE|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	defer func() { _ = turn.Close() }()
	if !tryLock(turn, syscall.LOCK_EX) {
		e.say("rn up: another rn up is fetching Expo Go; waiting for it")
		if err = lockwait.Within(ctx, turn, syscall.LOCK_EX, expoGoFetchWait); err != nil {
			return nil, fmt.Errorf("another rn up is still fetching Expo Go: %w", err)
		}
	}
	if there, herr := e.hasApp(ctx, name); herr != nil || there { // the last one to fetch may have ended between the look and the lock
		return nil, herr
	}
	for _, folder := range hostGlob(filepath.Join(base, "expo-go-*")) {
		_ = os.RemoveAll(folder)
	}
	got, err := askExpoGo(ctx, p.sdk)
	if err != nil {
		return nil, err
	}
	work, err := os.MkdirTemp(base, "expo-go-")
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	defer func() { _ = os.RemoveAll(work) }()
	app := filepath.Join(work, name+".app")
	if uerr := e.unpackExpoGo(ctx, got, app); uerr != nil {
		return nil, uerr
	}
	if rerr := rememberExpoGo(ctx, filepath.Join(base, "expo-go.json"), got); rerr != nil {
		return nil, rerr
	}
	added, err := e.CLI.stream(ctx, []string{"app", "add", app, "--name", name, "--no-warm"}, e.IO.Stderr, 10*time.Minute)
	if err != nil {
		return nil, err
	}
	if !ok(added) {
		return nil, &nextError{kind: text(added, "error"), msg: "Expo Go could not be added: " + text(added, "message"), said: nextIn(added)}
	}
	return got, nil
}

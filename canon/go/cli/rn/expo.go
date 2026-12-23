package rn

import (
	"context"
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
	expoGoMaxBytes  = 2 << 30
)

var expoGoNameRx = regexp.MustCompile(`^` + expoGoPrefix + `([0-9]+)$`)

// expoProject is the Expo project a folder belongs to.
type expoProject struct {
	dir  string // the folder with its package.json
	expo string // the installed expo package
	sdk  string // its major version, "58"
}

type packageFile struct {
	Dependencies map[string]string `json:"dependencies"`
	Version      string            `json:"version"`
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
		return nil, &nextError{msg: "this Expo project's packages are not installed", next: installLine(dir) + "   (in " + dir + "), then frostline rn up"}
	}
	pkg, err := readPackage(p.expo)
	if err != nil {
		return nil, err
	}
	p.sdk, _, _ = strings.Cut(pkg.Version, ".")
	return p, nil
}

// installLine is how this project's packages are installed: by the tool whose lock file lies in it, or above it in a workspace.
func installLine(dir string) string {
	for {
		for _, tool := range [][2]string{{"pnpm-lock.yaml", "pnpm install"}, {"yarn.lock", "yarn install"}, {"bun.lock", "bun install"},
			{"bun.lockb", "bun install"}, {"package-lock.json", "npm install"}} {
			if _, err := os.Stat(filepath.Join(dir, tool[0])); err == nil {
				return tool[1]
			}
		}
		if dir == filepath.Dir(dir) {
			return "npm install"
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
		return nil, &nextError{msg: fmt.Sprintf("%s opens projects of Expo SDK %s, and this one is SDK %s", app, named[1], p.sdk), next: "frostline rn up"}
	}
	return p, nil
}

// tool runs one of the project's own Expo programs (a file under node_modules/expo/bin) and returns what it prints.
func (p *expoProject) tool(ctx context.Context, name string, args ...string) ([]byte, error) {
	cmd := exec.CommandContext(ctx, "node", append([]string{filepath.Join(p.expo, "bin", name)}, args...)...) //nolint:gosec // the project's own Expo
	cmd.Dir, cmd.WaitDelay = p.dir, 5*time.Second
	out, err := cmd.Output()
	if errors.Is(err, exec.ErrNotFound) {
		return nil, errNoNode
	}
	return out, err //nolint:wrapcheck // the caller says what it asked for
}

var errNoNode = &nextError{msg: "node is not installed here (or not on PATH), and an Expo project needs it", next: "install Node.js, then frostline rn up"}

// nativePackages are the project's packages with native iOS code and the pods each one is built as, as Expo's own linking tool
// finds them for a build.
func (p *expoProject) nativePackages(ctx context.Context) (map[string][]string, error) {
	pods := map[string][]string{}
	out, err := p.tool(ctx, "autolinking", "resolve", "--platform", "apple", "--json")
	if err != nil {
		return nil, err
	}
	var expo struct {
		Modules []struct {
			Name string `json:"packageName"`
			Pods []struct {
				Name string `json:"podName"`
			} `json:"pods"`
		} `json:"modules"`
	}
	if err = json.Unmarshal(out, &expo); err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	for _, m := range expo.Modules {
		for _, pod := range m.Pods {
			pods[m.Name] = append(pods[m.Name], pod.Name)
		}
	}
	if out, err = p.tool(ctx, "autolinking", "react-native-config", "--platform", "ios", "--json"); err != nil {
		return nil, err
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
	if err = json.Unmarshal(out, &native); err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	for name, dep := range native.Dependencies {
		pods[name] = append(pods[name], strings.TrimSuffix(filepath.Base(dep.Platforms.IOS.Podspec), ".podspec"))
	}
	return pods, nil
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

// runsWithout are packages whose JavaScript works, or steps aside, in an Expo Go that lacks their native part: the value names
// what they need there instead ("" for nothing). Each was read in the package's own source, at the version named.
var runsWithout = map[string]string{
	"react-native-get-random-values": "ExpoCrypto", // 1.11.0 and 2.1.0, index.js: global.expo.modules.ExpoCrypto comes first
	"@sentry/react-native":           "",           // 8.40.2, dist/js/wrapper.js: no RNSentry, no native calls; errors still go out from JavaScript
	"react-native-purchases":         "",           // 12.5.0, dist/utils/environment.js: "Expo Go app detected. Using RevenueCat in Browser Mode."
	"react-native-purchases-ui":      "",           // 12.5.0, src/utils/environment.ts: the same check, with a preview of its screens
	"expo-insights":                  "",           // 58.0.11, src/index.ts: `export default {}`
}

// compareNative sorts the project's native packages that are not whole in Expo Go. missing: none of a package's native code is
// there and its JavaScript needs it. partly: it runs, or it may (a part of it is there), so a person hears of it and nothing
// stops: a wrong refusal costs more than a red screen that names the package. expo-dev-client and its parts are for development
// builds and do nothing in Expo Go, so they are neither.
func compareNative(have map[string]bool, native map[string][]string) (missing, partly []string) {
	for name, pods := range native {
		there := 0
		for _, pod := range pods {
			if have[pod] {
				there++
			}
		}
		instead, runs := runsWithout[name]
		switch {
		case there == len(pods) || have[name] || strings.HasPrefix(name, "expo-dev-"):
		case runs && instead != "" && have[instead]: // as good as there
		case there > 0 || runs && instead == "":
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
		return nil, 0, fmt.Errorf("%s answered %s", url, answer.Status)
	}
	return answer.Body, answer.ContentLength, nil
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
// cannot run (no network, an SDK whose list is not there) stops nothing and says so.
func (e *Env) fits(ctx context.Context, p *expoProject) error {
	native, err := p.nativePackages(ctx)
	if errors.Is(err, errNoNode) {
		return err
	}
	var have map[string]bool
	if err == nil {
		have, err = p.insideExpoGo(ctx)
	}
	if err != nil {
		e.say("rn up: could not check whether every native package of this project is in Expo Go (%v); going on", err)
		return nil
	}
	missing, partly := compareNative(have, native)
	if len(partly) > 0 {
		e.say("rn up: Expo Go has not all native code of %s; the app runs, and what needs that code does nothing or says so", strings.Join(partly, ", "))
	}
	if len(missing) == 0 {
		return nil
	}
	return &nextError{kind: "unsupported",
		msg: "Expo Go does not contain the native code of " + strings.Join(missing, ", ") + ", and the app stops where it uses it. This " +
			"project needs a development build, which a Mac or a macOS CI runner makes once; edits then work the same way",
		next: "make that build (" + devBuildDocs + "), then frostline rn up MyApp. If the app also runs without that code, open it in " +
			"Expo Go anyway: frostline rn up " + expoGoPrefix + p.sdk}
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
		return nil, fmt.Errorf("could not ask Expo which Expo Go belongs to SDK %s: %w", sdk, err)
	}
	found := versions.Data.SDKs[sdk+".0.0"]
	if !strings.HasPrefix(found.URL, "https://") {
		return nil, &nextError{kind: "unsupported", msg: "Expo publishes no Expo Go for simulators for SDK " + sdk, next: "make a development build: " + devBuildDocs}
	}
	return &expoGo{Version: found.Version, URL: found.URL}, nil
}

func notExpos(url, what string) error {
	return &nextError{msg: url + " did not answer with " + what + ": a proxy or the sign-in page of this network may have answered instead",
		next: "open that address in a browser on this network, then frostline rn up"}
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
		if there, herr := e.hasApp(ctx, name); herr != nil || there {
			return nil, herr
		}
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
		return nil, &nextError{kind: text(added, "error"), msg: "Expo Go could not be added: " + text(added, "message"), next: text(added, "next")}
	}
	return got, nil
}

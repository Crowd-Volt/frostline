package rn

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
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
	"time"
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
		return nil, &nextError{msg: "this Expo project's packages are not installed", next: "npm install (in " + dir + "), then frostline rn up again"}
	}
	pkg, err := readPackage(p.expo)
	if err != nil {
		return nil, err
	}
	p.sdk, _, _ = strings.Cut(pkg.Version, ".")
	return p, nil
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

var errNoNode = &nextError{msg: "node is not installed here (or not on PATH), and an Expo project needs it", next: "install Node.js, then frostline rn up again"}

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

// missingFrom names the packages with a pod that Expo Go lacks. expo-dev-client and its parts are for development builds and
// do nothing in Expo Go, so they are never missing.
func missingFrom(have map[string]bool, native map[string][]string) []string {
	var missing []string
	for name, pods := range native {
		lacks := slices.ContainsFunc(pods, func(pod string) bool { return !have[pod] })
		if lacks && !have[name] && !strings.HasPrefix(name, "expo-dev-") {
			missing = append(missing, name)
		}
	}
	slices.Sort(missing)
	return missing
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
	answer, err := expoClient.Do(request)
	if err != nil {
		return nil, 0, fmt.Errorf("rn: %w", err)
	}
	if answer.StatusCode != http.StatusOK {
		_ = answer.Body.Close()
		return nil, 0, fmt.Errorf("%s answered %s", url, answer.Status)
	}
	return answer.Body, answer.ContentLength, nil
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
	missing := missingFrom(have, native)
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
	if err == nil {
		err = json.Unmarshal(answer, &versions)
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

// ensureExpoGo adds Expo Go for the project's SDK to this box's apps, unless it is there. The answer is nil when it was.
func (e *Env) ensureExpoGo(ctx context.Context, p *expoProject, dir string) (*expoGo, error) {
	name := expoGoPrefix + p.sdk
	listed, err := e.CLI.JSON(ctx, []string{"app", "list"}, time.Minute)
	if err != nil {
		return nil, err
	}
	rows, _ := listed["apps"].([]any)
	for _, raw := range rows {
		if row, _ := raw.(map[string]any); text(row, "name") == name {
			return nil, nil //nolint:nilnil // it is there: nothing was fetched
		}
	}
	got, err := askExpoGo(ctx, p.sdk)
	if err != nil {
		return nil, err
	}
	work, err := os.MkdirTemp(dir, "expo-go-")
	if err != nil {
		return nil, fmt.Errorf("rn: %w", err)
	}
	defer func() { _ = os.RemoveAll(work) }()
	app := filepath.Join(work, name+".app")
	err = e.unpackExpoGo(ctx, got, app)
	if err == nil {
		err = rememberExpoGo(filepath.Join(filepath.Dir(dir), "expo-go.json"), got)
	}
	if err != nil {
		return nil, err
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

// unpackExpoGo downloads the archive (the app's files, with no folder around them) into APP and notes its size and checksum.
func (e *Env) unpackExpoGo(ctx context.Context, got *expoGo, app string) error {
	ctx, cancel := context.WithTimeout(ctx, 30*time.Minute)
	defer cancel()
	body, size, err := expoOpen(ctx, got.URL)
	if err != nil {
		return fmt.Errorf("could not fetch Expo Go: %w", err)
	}
	defer func() { _ = body.Close() }()
	e.say("rn up: fetching Expo Go %s from Expo, once: %d MB, %s", got.Version, (size+500_000)/1_000_000, got.URL)
	if err = os.Mkdir(app, 0o700); err != nil {
		return fmt.Errorf("rn: %w", err)
	}
	sum := sha256.New()
	count := &byteCount{}
	archive := io.TeeReader(io.LimitReader(body, expoGoMaxBytes), io.MultiWriter(sum, count))
	cmd := exec.CommandContext(ctx, "tar", "-xzf", "-", "--no-same-owner", "-C", app) //nolint:gosec // a fixed program, into our own new folder
	cmd.Stdin, cmd.Stderr = archive, e.IO.Stderr
	err = cmd.Run()
	if _, rest := io.Copy(io.Discard, archive); err == nil { // what tar leaves unread is part of the checksum
		err = rest
	}
	if err == nil && size > 0 && count.n != size {
		err = fmt.Errorf("%d of %d bytes came", count.n, size)
	}
	if err != nil {
		return &nextError{msg: "could not fetch and unpack Expo Go: " + err.Error(), next: "frostline rn up again"}
	}
	got.Bytes, got.SHA256 = count.n, hex.EncodeToString(sum.Sum(nil))
	return nil
}

type byteCount struct{ n int64 }

func (c *byteCount) Write(p []byte) (int, error) { c.n += int64(len(p)); return len(p), nil }

// rememberExpoGo keeps each version's checksum and refuses other bytes under a version this account fetched before.
func rememberExpoGo(path string, got *expoGo) error {
	known := map[string]expoGo{}
	if kept, err := readPrivateText(path); err == nil {
		_ = json.Unmarshal([]byte(kept), &known)
	}
	if before, found := known[got.Version]; found && before.SHA256 != got.SHA256 {
		return &nextError{msg: fmt.Sprintf("this Expo Go %s is not the file that was fetched before: sha256 %s, it was %s", got.Version, got.SHA256, before.SHA256),
			next: "compare it with the digest on Expo's release page; if the new one is right, remove " + path}
	}
	known[got.Version] = *got
	data, err := json.Marshal(known)
	if err != nil {
		return fmt.Errorf("rn: %w", err)
	}
	return writePrivateText(path, string(data))
}

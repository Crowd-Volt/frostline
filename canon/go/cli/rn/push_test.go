package rn

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"testing"
)

const ptHermesHeader = "\xc6\x1f\xbc\x03\xc1\x03\x19\x1f`\x00\x00\x00"

// pushRig is a project, a Hermes release shell, a cache folder and fake exporter, compiler and front on PATH.
type pushRig struct {
	root    string
	project string
	shell   string
	cache   string
	rec     string
	hermesc string
	cli     CLI
}

func newPushRig(t *testing.T, frontCodes string) *pushRig {
	t.Helper()
	root, err := pushPyResolve(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	r := &pushRig{root: root, project: root + "/proj", shell: root + "/Demo.app", cache: root + "/cache", rec: root + "/rec"}
	ptFileMap(t, r.project, map[string]string{".git/HEAD": "x", "ios/Podfile.lock": "A", "node_modules/.keep": ""})
	ptWriteFile(t, r.shell+"/Info.plist", ptDemoInfo())
	ptWriteFile(t, r.shell+"/main.jsbundle", ptHermesHeader+"original")
	ptWriteFile(t, r.shell+"/native", "\xcf\xfa\xed\xfedata")
	ptWriteFile(t, r.rec+"/codes", frontCodes)
	bin := root + "/bin"
	ptWriteScript(t, bin, "npx", `printf '%s\n' "$PWD" "$NODE_ENV" "$@" > "$REC/npx$$"
mv "$REC/npx$$" "$REC/npx"
while [ $# -gt 0 ]; do
  [ "$1" = --bundle-output ] && out=$2
  [ "$1" = --assets-dest ] && dest=$2
  shift
done
printf edited > "$out"
if [ -n "$EXPORT_ASSET" ]; then mkdir -p "$dest/$(dirname "$EXPORT_ASSET")"; printf new > "$dest/$EXPORT_ASSET"; fi
`)
	ptWriteScript(t, bin, "node", `if [ "$1" = -p ]; then echo /fake/getAppConfig.js; exit 0; fi
printf '%s\n' "$PWD" "$NODE_ENV" "$@" > "$REC/node"
printf '{}' > "$3/app.config"
`)
	r.hermesc = ptWriteScript(t, bin, "hermesc", `while [ $# -gt 0 ]; do [ "$1" = -out ] && out=$2; shift; done
cp "$HBC_SOURCE" "$out"
`)
	front := ptWriteScript(t, bin, "frostline", `n=$(cat "$REC/count" 2>/dev/null || echo 0)
n=$((n+1))
echo $n > "$REC/count"
printf '%s\n' "$@" > "$REC/args$n"
cp "$2/main.jsbundle" "$REC/bundle$n"
[ -x "$2/native" ] && echo yes > "$REC/exec$n"
(cd "$2" && find assets EXConstants.bundle -type f 2>/dev/null | sort) > "$REC/files$n"
echo "front $n"
echo "front log $n" >&2
exit "$(sed -n "${n}p" "$REC/codes")"
`)
	t.Setenv("PATH", bin+":"+os.Getenv("PATH"))
	t.Setenv("REC", r.rec)
	t.Setenv("EXPORT_ASSET", "")
	r.cli = CLI{Argv: []string{front}, Env: os.Environ()}
	return r
}

func (r *pushRig) setCompiled(t *testing.T, content string) {
	t.Helper()
	ptWriteFile(t, r.root+"/compiled.hbc", content)
	t.Setenv("HBC_SOURCE", r.root+"/compiled.hbc")
}

func (r *pushRig) options() *PushOptions {
	return &PushOptions{Name: "Demo", Project: r.project, Shell: r.shell, CacheDir: r.cache, Hermesc: r.hermesc}
}

func (r *pushRig) push(t *testing.T, o *PushOptions) (code int, stdout, stderr string) {
	t.Helper()
	var out, errw bytes.Buffer
	code = Push(context.Background(), r.cli, o, &out, &errw)
	return code, out.String(), errw.String()
}

func (r *pushRig) front(t *testing.T, n string) []string {
	t.Helper()
	return strings.Split(strings.TrimSpace(ptReadScratch(t, r.rec+"/args"+n)), "\n")
}

func ptCachedApps(t *testing.T, cache string) []string {
	t.Helper()
	var apps []string
	for _, f := range ptListFiles(t, cache) {
		if strings.HasSuffix(f, ".app/Info.plist") {
			apps = append(apps, f)
		}
	}
	return apps
}

func TestPushUsesPathsAndOnlyCachesAfterSuccess(t *testing.T) {
	r := newPushRig(t, "1\n0\n0\n0\n0\n")
	t.Chdir(r.root + "/bin") // the compiler is given as a relative path
	bundle0 := ptHermesHeader + string(ptBlob(128<<10)) + strings.Repeat("a", 4096)
	r.setCompiled(t, bundle0)
	o := r.options()
	o.Hermesc = "hermesc"

	code, stdout, stderr := r.push(t, o)
	if code != 1 || len(ptCachedApps(t, r.cache)) != 0 {
		t.Fatalf("a failing front must not cache: code %d, cached %v", code, ptCachedApps(t, r.cache))
	}
	if !strings.Contains(stdout, "front 1") || !strings.Contains(stderr, "front log 1") || !strings.Contains(stderr, "Native fingerprint ") {
		t.Fatalf("the front's output and the fingerprint must reach the caller: %q %q", stdout, stderr)
	}
	if got := ptReadScratch(t, r.rec+"/bundle1"); got != bundle0 {
		t.Fatalf("the front saw a %d byte bundle, want the compiled one", len(got))
	}
	if _, err := os.Stat(r.rec + "/exec1"); err != nil {
		t.Fatal("the shell's Mach-O must keep its execute bit")
	}
	args := r.front(t, "1")
	if len(args) != 6 || args[0] != "push" || args[2] != "--name" || args[3] != "Demo" || args[4] != "--base" || args[5] != r.shell {
		t.Fatalf("front args %v", args)
	}
	if _, err := os.Stat(args[1]); !os.IsNotExist(err) {
		t.Fatalf("the working copy %s must be gone", args[1])
	}

	if code, _, _ = r.push(t, o); code != 0 || len(ptCachedApps(t, r.cache)) != 1 {
		t.Fatalf("code %d, cached %v", code, ptCachedApps(t, r.cache))
	}
	bundle1 := bundle0[:len(bundle0)-1] + "b"
	r.setCompiled(t, bundle1)
	if code, _, _ = r.push(t, o); code != 0 {
		t.Fatalf("code %d", code)
	}
	if got := ptReadScratch(t, r.rec+"/bundle3"); got != bundle1 {
		t.Fatal("the third push did not carry the new bundle")
	}
	cached := ptCachedApps(t, r.cache)
	if len(cached) != 1 || ptReadScratch(t, filepath.Join(r.cache, strings.TrimSuffix(cached[0], "Info.plist")+"main.jsbundle")) != bundle1 {
		t.Fatalf("the cache must hold the last pushed shell: %v", cached)
	}
	// with a cached shell the base is the cache's own copy, and --shell is no longer needed
	if args = r.front(t, "3"); args[5] == r.shell || !strings.HasPrefix(args[5], r.cache+"/") {
		t.Fatalf("base %q", args[5])
	}

	o.StageOnly = true
	if code, _, _ = r.push(t, o); code != 0 {
		t.Fatalf("stage-only code %d", code)
	}
	args = r.front(t, "4")
	if len(args) != 6 || args[0] != "app" || args[1] != "add" || args[3] != "--name" || args[4] != "Demo" || args[5] != "--no-warm" {
		t.Fatalf("stage-only args %v", args)
	}
	o.Shared = true
	if code, _, _ = r.push(t, o); code != 0 {
		t.Fatalf("shared code %d", code)
	}
	if args = r.front(t, "5"); args[len(args)-1] != "--shared" {
		t.Fatalf("shared args %v", args)
	}
}

func TestPushExporterArguments(t *testing.T) {
	for _, c := range []struct {
		name, exporter, entry string
		want                  []string
	}{
		{"expo", "expo", "", []string{"npx", "--no-install", "expo", "export:embed"}},
		{"expo entry", "expo", "app.js", []string{"npx", "--no-install", "expo", "export:embed", "--entry-file", "app.js"}},
		{"react-native", "react-native", "", []string{"npx", "--no-install", "react-native", "bundle", "--entry-file", "index.js"}},
		{"react-native entry", "react-native", "src/main.js", []string{"npx", "--no-install", "react-native", "bundle", "--entry-file", "src/main.js"}},
	} {
		t.Run(c.name, func(t *testing.T) {
			r := newPushRig(t, "0\n")
			r.setCompiled(t, ptHermesHeader+"compiled")
			o := r.options()
			o.Exporter, o.EntryFile = c.exporter, c.entry
			if code, _, stderr := r.push(t, o); code != 0 {
				t.Fatalf("code %d: %s", code, stderr)
			}
			got := strings.Split(strings.TrimSpace(ptReadScratch(t, r.rec+"/npx")), "\n")
			if got[0] != r.project || got[1] != "production" {
				t.Fatalf("exporter ran in %q with NODE_ENV=%q", got[0], got[1])
			}
			argv := got[2:]
			tail := argv[len(argv)-10:]
			work := tail[7][:strings.LastIndex(tail[7], "/")]
			wantTail := []string{"--platform", "ios", "--dev", "false", "--minify", "true", "--bundle-output", work + "/bundle", "--assets-dest", work + "/export"}
			if strings.Join(argv[:len(argv)-10], " ") != strings.Join(c.want[1:], " ") || strings.Join(tail, " ") != strings.Join(wantTail, " ") {
				t.Fatalf("exporter argv %v", argv)
			}
		})
	}
}

func TestPushSplicesAssetsAndRefreshesExpoConstants(t *testing.T) {
	r := newPushRig(t, "0\n")
	r.setCompiled(t, ptHermesHeader+"compiled")
	ptWriteFile(t, r.shell+"/assets/assets/merch/existing.png", "old")
	ptWriteFile(t, r.shell+"/EXConstants.bundle/app.config", "stale")
	t.Setenv("EXPORT_ASSET", "assets/assets/merch/new.png")
	code, _, stderr := r.push(t, r.options())
	if code != 0 {
		t.Fatalf("code %d: %s", code, stderr)
	}
	files := strings.Fields(ptReadScratch(t, r.rec+"/files1"))
	sort.Strings(files)
	want := []string{"EXConstants.bundle/app.config", "assets/assets/merch/new.png"}
	if strings.Join(files, " ") != strings.Join(want, " ") {
		t.Fatalf("the shell's own asset files are replaced by the export: %v", files)
	}
	node := strings.Split(strings.TrimSpace(ptReadScratch(t, r.rec+"/node")), "\n")
	if node[0] != r.project || node[1] != "production" || node[2] != "/fake/getAppConfig.js" || node[3] != r.project || !strings.HasSuffix(node[4], "/Demo.app/EXConstants.bundle") {
		t.Fatalf("expo constants call %v", node)
	}
	if !strings.Contains(stderr, "native unchanged → JS-only (2 files, ") {
		t.Fatalf("summary line missing: %q", stderr)
	}
}

func TestPushLeavesExpoConstantsToExpoOnly(t *testing.T) {
	r := newPushRig(t, "0\n")
	r.setCompiled(t, ptHermesHeader+"compiled")
	ptWriteFile(t, r.shell+"/EXConstants.bundle/app.config", "stale")
	o := r.options()
	o.Exporter = "react-native"
	if code, _, stderr := r.push(t, o); code != 0 {
		t.Fatalf("code %d: %s", code, stderr)
	}
	if _, err := os.Stat(r.rec + "/node"); !os.IsNotExist(err) {
		t.Fatal("react-native pushes must not run the Expo script")
	}
}

func ptLastError(t *testing.T, stdout string) string {
	t.Helper()
	lines := strings.Split(strings.TrimSpace(stdout), "\n")
	last := lines[len(lines)-1]
	const prefix = `{"ok": false, "error": "rn", "message": `
	if !strings.HasPrefix(last, prefix) || !strings.HasSuffix(last, "}") {
		t.Fatalf("not the error answer: %q", last)
	}
	return strings.TrimSuffix(strings.TrimPrefix(last, prefix), "}")
}

func TestPushRefusalsAnswerWithTheErrorLine(t *testing.T) {
	r := newPushRig(t, "0\n")
	r.setCompiled(t, ptHermesHeader+"compiled")
	for _, c := range []struct {
		name    string
		change  func(*PushOptions)
		message string
	}{
		{"shared", func(o *PushOptions) { o.Shared = true }, `"--shared requires --stage-only"`},
		{"absolute bundle", func(o *PushOptions) { o.BundlePath = "/x" }, `"bundle and asset paths must be relative to the shell"`},
		{"parent assets", func(o *PushOptions) { o.AssetsPath = "a/../b" }, `"bundle and asset paths must be relative to the shell"`},
		{"dot bundle", func(o *PushOptions) { o.BundlePath = "." }, `"bundle and asset paths must be relative to the shell"`},
		{"no shell here", func(o *PushOptions) { o.Shell = r.root + "/Missing.app" }, `"[Errno 2] No such file or directory: '` + r.root + `/Missing.app/Info.plist'"`},
		{"not an app", func(o *PushOptions) {
			ptWriteFile(t, r.root+"/NotApp/Info.plist", ptDemoInfo())
			o.Shell = r.root + "/NotApp"
		}, `"provide a locally built simulator .app as the shell"`},
		{"no toolchain keys", func(o *PushOptions) {
			ptWriteFile(t, r.root+"/Bare.app/Info.plist", ptInfoPlistXML("DTXcode", "2620"))
			o.Shell = r.root + "/Bare.app"
		}, `"the supplied shell must record its Xcode and simulator SDK versions in Info.plist"`},
		{"no bundle in the shell", func(o *PushOptions) { o.BundlePath = "other.jsbundle" }, `"cached shell has no embedded bundle at other.jsbundle"`},
		{"unknown exporter", func(o *PushOptions) { o.Exporter = "yarn" }, ``},
	} {
		t.Run(c.name, func(t *testing.T) {
			o := r.options()
			c.change(o)
			code, stdout, _ := r.push(t, o)
			if code != 1 {
				t.Fatalf("code %d", code)
			}
			if got := ptLastError(t, stdout); c.message != "" && got != c.message {
				t.Fatalf("message %s, want %s", got, c.message)
			}
		})
	}
	if _, err := os.Stat(r.rec + "/count"); !os.IsNotExist(err) {
		t.Fatal("a refused push must not reach the front")
	}
}

func TestPushNeedsAShellOnLinuxAndACachedOneOtherwise(t *testing.T) {
	r := newPushRig(t, "0\n")
	r.setCompiled(t, ptHermesHeader+"compiled")
	o := r.options()
	o.Shell = ""
	if runtime.GOOS != "darwin" {
		code, stdout, _ := r.push(t, o)
		if code != 1 || ptLastError(t, stdout) != `"pass --shell from the existing native build cache to read its Xcode and SDK versions"` {
			t.Fatalf("code %d: %s", code, stdout)
		}
	}
}

func TestPushRefusesAnExporterThatMakesNoBundleAndChangedNativeFiles(t *testing.T) {
	r := newPushRig(t, "0\n")
	r.setCompiled(t, ptHermesHeader+"compiled")
	ptWriteScript(t, r.root+"/bin", "npx", "exit 0\n")
	code, stdout, _ := r.push(t, r.options())
	if code != 1 || ptLastError(t, stdout) != `"the exporter produced no bundle"` {
		t.Fatalf("code %d: %s", code, stdout)
	}
	ptWriteScript(t, r.root+"/bin", "npx", "exit 7\n")
	code, stdout, _ = r.push(t, r.options())
	if code != 1 || !strings.Contains(ptLastError(t, stdout), "returned non-zero exit status 7.") {
		t.Fatalf("code %d: %s", code, stdout)
	}
	// the expo constants step rewrites a signed file
	ptWriteScript(t, r.root+"/bin", "npx", `while [ $# -gt 0 ]; do [ "$1" = --bundle-output ] && out=$2; shift; done
printf edited > "$out"
`)
	ptWriteFile(t, r.shell+"/EXConstants.bundle/_CodeSignature/CodeResources", "sig")
	ptWriteScript(t, r.root+"/bin", "node", `if [ "$1" = -p ]; then echo /x.js; exit 0; fi
printf tampered > "$3/_CodeSignature/CodeResources"
`)
	code, stdout, _ = r.push(t, r.options())
	if code != 1 || ptLastError(t, stdout) != `"native files changed \u2192 build and add"` {
		t.Fatalf("code %d: %s", code, stdout)
	}
	if _, err := os.Stat(r.rec + "/count"); !os.IsNotExist(err) {
		t.Fatal("none of these pushes may reach the front")
	}
}

func TestPushReturnsTheFrontsExitStatus(t *testing.T) {
	r := newPushRig(t, "3\n")
	r.setCompiled(t, ptHermesHeader+"compiled")
	if code, _, _ := r.push(t, r.options()); code != 3 {
		t.Fatalf("code %d, want the front's 3", code)
	}
	r.cli.Argv = []string{r.root + "/bin/missing"}
	code, stdout, _ := r.push(t, r.options())
	if code != 1 || ptLastError(t, stdout) != `"[Errno 2] No such file or directory: '`+r.root+`/bin/missing'"` {
		t.Fatalf("code %d: %s", code, stdout)
	}
}

func TestPushCacheKeyIsThePythons(t *testing.T) {
	// json.dumps([project, name, fingerprint, layout], sort_keys=True) from the Python extension, hashed.
	for _, c := range []struct{ entry, want string }{
		{"", "e1b2410bf8d6d7cc337fbe38821cdc1b6030b3a512c376fd15b2d3808e9aeead"},
		{"index.js", "7b1ca264facf688b8588f772bc30395419dfc67d54f86ee67a2190ab461d00c6"},
	} {
		layout := map[string]any{"bundle": "main.jsbundle", "assets": "assets", "exporter": "expo", "entry": nil}
		if c.entry != "" {
			layout["entry"] = c.entry
		}
		text, err := pushPyJSON([]any{"/p/Démo", "Naïve \U0001F600", "abc", layout}, false)
		if err != nil {
			t.Fatal(err)
		}
		if got := ptSha256Hex(text); got != c.want {
			t.Fatalf("entry %q: %s, want %s (%s)", c.entry, got, c.want, text)
		}
	}
}

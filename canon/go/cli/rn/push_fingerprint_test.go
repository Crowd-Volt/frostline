package rn

import (
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

// The golden hashes below were produced by running the Python extension's native_fingerprint (`python3 -I -B`, runpy) on
// the same fixture trees.
const ptRichAppJSON = "{\"expo\":{\"name\":\"Démo ☃ \U0001F600\",\"plugins\":[\"expo-router\"],\"extra\":{\"n\":1.5,\"big\":12345678901234567890," +
	"\"tiny\":1e-7,\"huge\":1e22,\"neg0\":-0.0,\"e\":1E3,\"z\":-0," + `"q":"a\"b\\c\n\u007f"` +
	",\"t\":true,\"nil\":null,\"list\":[1,[2.0,{\"b\":0,\"a\":1}]]},\"description\":\"x\"}}"

func ptCommonPackages() map[string]string {
	return map[string]string{
		"node_modules/native-package/package.json":                               `{"name":"native-package","version":"1.0"}`,
		"node_modules/native-package/Native.podspec":                             "",
		"node_modules/@scope/pkg/package.json":                                   "{\"name\":\"@scope/pkg\",\"version\":\"2.0.0-ünï\"}",
		"node_modules/@scope/pkg/expo-module.config.json":                        "{}",
		"node_modules/plain-js/package.json":                                     `{"name":"plain-js","version":"9"}`,
		"node_modules/plain-js/node_modules/nested-native/package.json":          `{"name":"nested-native","version":"3.1"}`,
		"node_modules/plain-js/node_modules/nested-native/ios/Nested.m":          "x",
		"node_modules/.pnpm/store-a/node_modules/pnpm-native/package.json":       `{"name":"pnpm-native","version":"0.5"}`,
		"node_modules/.pnpm/store-a/node_modules/pnpm-native/Thing.podspec.json": "{}",
		"node_modules/.hidden/package.json":                                      `{"name":"hidden","version":"1"}`,
		"node_modules/.hidden/ios/x":                                             "x",
		"node_modules/broken/package.json":                                       `{"name":"broken"}`,
		"node_modules/broken/ios/x":                                              "x",
		".git/HEAD":                                                              "ref: x",
	}
}

func ptMerge(a, b map[string]string) map[string]string {
	out := map[string]string{}
	for k, v := range a {
		out[k] = v
	}
	for k, v := range b {
		out[k] = v
	}
	return out
}

func TestFingerprintMatchesPython(t *testing.T) {
	cases := []struct {
		name      string
		want      string
		files     map[string]string
		toolchain []any
		extra     []string
	}{
		{
			name: "rich", want: "ff694a1ced94800e7378411fd131762cc5051b090f19212fc2edd48ab771e8a8",
			files: ptMerge(ptCommonPackages(), map[string]string{
				"ios/Podfile.lock":      "PODS:\n - A (1.0)\n",
				"ios/App/AppDelegate.m": "int main(){}",
				"ios/App/Info.plist":    "<plist/>",
				"ios/Pods/Skip.txt":     "skip", "ios/build/x": "skip", "ios/App/xcuserdata/u": "skip",
				"ios/.DS_Store": "skip", "ios/.xcode.env.local": "skip",
				"app.config.js":      "module.exports = {}",
				"custom/native.json": `{"k": 1}`,
				"app.json":           ptRichAppJSON,
			}),
			toolchain: []any{"2620", "Build É 17A", "iphonesimulator26.5", "23F"},
			extra:     []string{"custom/native.json"},
		},
		{
			name: "plain", want: "e4fcb70dde68f4123349d2ca28f595e28f3dd988439bf296774978b89245002d",
			files: map[string]string{
				"ios/Podfile.lock": "A 1.0",
				"app.json":         `{"expo":{"ios":{"bundleIdentifier":"example.app"},"extra":{"label":"Old"},"description":"d"}}`,
				"node_modules/native-package/package.json":   `{"name":"native-package","version":"1.0"}`,
				"node_modules/native-package/Native.podspec": "", ".git/HEAD": "x",
			},
			toolchain: []any{"Xcode 26", "26.5"},
		},
		{
			name: "bare-no-ios", want: "9d50b02dcffb554421784731b6ae92212283dd20ada64eb07aeb882dba1635ac",
			files: map[string]string{
				"app.json": `{"displayName":"Shown","name":"bare","icon":0.10}`,
				"eas.json": "{}", "Podfile.lock": "P",
				"node_modules/native-package/package.json":   `{"name":"native-package","version":"1.0"}`,
				"node_modules/native-package/Native.podspec": "", ".git/HEAD": "x",
			},
			toolchain: []any{"Xcode 26", "26.5"},
		},
		{
			name: "bare-with-ios", want: "f29a8d934fa0534ff3ba5c24c4d820fd8ddce1bb1da5a05af8555a9a9e7a34e4",
			files: map[string]string{
				"ios/Podfile.lock": "A", "app.json": `{"displayName":"Shown","name":"bare"}`,
				"node_modules/.pnpm/x/node_modules/y/package.json": `{"name":"y","version":"1"}`,
				"node_modules/.pnpm/x/node_modules/y/ios/a":        "a", ".git/HEAD": "x",
			},
			toolchain: []any{"a", "b", "c", "d"},
		},
	}
	for i := range cases {
		c := &cases[i]
		t.Run(c.name, func(t *testing.T) {
			root, err := pushPyResolve(t.TempDir())
			if err != nil {
				t.Fatal(err)
			}
			root += "/proj"
			ptFileMap(t, root, c.files)
			got, err := pushNativeFingerprint(root, c.toolchain, c.extra)
			if err != nil {
				t.Fatal(err)
			}
			if got != c.want {
				t.Fatalf("fingerprint %s, the Python computed %s", got, c.want)
			}
		})
	}
}

func TestNativePackageVersionsMatchPython(t *testing.T) {
	root, err := pushPyResolve(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	root += "/proj"
	ptFileMap(t, root, ptCommonPackages())
	got, err := pushNativePackageVersions(root)
	if err != nil {
		t.Fatal(err)
	}
	want := []pushPkgVersion{{"@scope/pkg", "2.0.0-ünï"}, {"native-package", "1.0"}, {"nested-native", "3.1"}, {"pnpm-native", "0.5"}}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("packages %v, want %v", got, want)
	}
}

func TestFingerprintTracksNativeInputsAndNotJavaScript(t *testing.T) {
	root, err := pushPyResolve(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	toolchain := []any{"Xcode 26", "26.5"}
	ptWriteFile(t, root+"/.git/HEAD", "x")
	pods := root + "/ios/Podfile.lock"
	ptWriteFile(t, pods, "A 1.0")
	pkg := root + "/node_modules/native-package/package.json"
	ptWriteFile(t, root+"/node_modules/native-package/Native.podspec", "")
	ptWriteFile(t, pkg, `{"name":"native-package","version":"1.0"}`)
	config := root + "/app.json"
	ptWriteFile(t, config, `{"expo":{"ios":{"bundleIdentifier":"example.app"},"extra":{"label":"Old"}}}`)
	fingerprint := func(tc []any) string {
		t.Helper()
		got, err := pushNativeFingerprint(root, tc, nil)
		if err != nil {
			t.Fatal(err)
		}
		return got
	}
	original := fingerprint(toolchain)
	ptWriteFile(t, root+"/index.js", "new JavaScript")
	ptWriteFile(t, config, `{"expo":{"ios":{"bundleIdentifier":"example.app"},"extra":{"label":"New"}}}`)
	if fingerprint(toolchain) != original {
		t.Fatal("JavaScript and extra changed the fingerprint")
	}
	if fingerprint([]any{"Xcode 26", "26.6"}) == original {
		t.Fatal("the toolchain did not change the fingerprint")
	}
	ptWriteFile(t, pkg, `{"name":"native-package","version":"2.0"}`)
	if fingerprint(toolchain) == original {
		t.Fatal("a native package version did not change the fingerprint")
	}
	ptWriteFile(t, pkg, `{"name":"native-package","version":"1.0"}`)
	ptWriteFile(t, pods, "A 2.0")
	if fingerprint(toolchain) == original {
		t.Fatal("Podfile.lock did not change the fingerprint")
	}
}

func TestFingerprintRefusals(t *testing.T) {
	root, err := pushPyResolve(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	ptWriteFile(t, root+"/.git/HEAD", "x")
	if _, err := pushNativeFingerprint(root, nil, nil); err == nil || err.Error() != "no ios sources or prebuild config found" {
		t.Fatalf("empty project: %v", err)
	}
	ptWriteFile(t, root+"/ios/Podfile.lock", "A")
	if _, err := pushNativeFingerprint(root, nil, nil); err == nil || err.Error() != "install project dependencies before fingerprinting" {
		t.Fatalf("no node_modules: %v", err)
	}
	ptMust(t, os.Mkdir(root+"/node_modules", 0o700))
	if _, err := pushNativeFingerprint(root, nil, []string{"missing/input.json"}); err == nil || err.Error() != "native input does not exist: missing/input.json" {
		t.Fatalf("missing input: %v", err)
	}
	if _, err := pushNativeFingerprint(root, nil, nil); err != nil {
		t.Fatal(err)
	}
}

func TestNativePackageScanIgnoresMalformedAndAncestorPackages(t *testing.T) {
	root, err := pushPyResolve(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	project := root + "/repo"
	ptWriteFile(t, project+"/.git/HEAD", "x")
	for _, c := range []struct{ dir, spec string }{
		{project + "/node_modules/local", `{"name": "local", "version": "1"}`},
		{project + "/node_modules/missing", `{"name": "missing"}`},
		{root + "/node_modules/unrelated", `{"name": "unrelated", "version": "1"}`},
	} {
		ptWriteFile(t, c.dir+"/module.podspec", "")
		ptWriteFile(t, c.dir+"/package.json", c.spec)
	}
	got, err := pushNativePackageVersions(project)
	if err != nil {
		t.Fatal(err)
	}
	if want := []pushPkgVersion{{"local", "1"}}; !reflect.DeepEqual(got, want) {
		t.Fatalf("packages %v, want %v", got, want)
	}
}

func TestNativePackageScanWalksUpToTheWorkspaceRoot(t *testing.T) {
	root, err := pushPyResolve(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	project := root + "/packages/app"
	ptWriteFile(t, root+"/package.json", `{"workspaces":["packages/*"]}`)
	ptWriteFile(t, project+"/package.json", `{}`)
	ptWriteFile(t, project+"/node_modules/.keep", "")
	ptWriteFile(t, root+"/node_modules/hoisted/ios/x", "")
	ptWriteFile(t, root+"/node_modules/hoisted/package.json", `{"name":"hoisted","version":"4"}`)
	got, err := pushNativePackageVersions(project)
	if err != nil {
		t.Fatal(err)
	}
	if want := []pushPkgVersion{{"hoisted", "4"}}; !reflect.DeepEqual(got, want) {
		t.Fatalf("packages %v, want %v", got, want)
	}
	ptMust(t, os.Remove(root+"/package.json"))
	if got, err = pushNativePackageVersions(project); err != nil || len(got) != 0 {
		t.Fatalf("without a workspace the ancestor must not count: %v %v", got, err)
	}
}

func TestNativePackageScanFollowsLinkedPackagesOnce(t *testing.T) {
	root, err := pushPyResolve(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	project := root + "/app"
	ptWriteFile(t, project+"/.git/HEAD", "x")
	linked := root + "/store/linked"
	ptWriteFile(t, linked+"/ios/x", "")
	ptWriteFile(t, linked+"/package.json", `{"name":"linked","version":"1"}`)
	ptMust(t, os.MkdirAll(project+"/node_modules", 0o700))
	ptMust(t, os.Symlink(linked, project+"/node_modules/linked"))
	// a cycle: the linked package's node_modules points back at the project's
	ptMust(t, os.Symlink(project+"/node_modules", linked+"/node_modules"))
	got, err := pushNativePackageVersions(project)
	if err != nil {
		t.Fatal(err)
	}
	if want := []pushPkgVersion{{"linked", "1"}}; !reflect.DeepEqual(got, want) {
		t.Fatalf("packages %v, want %v", got, want)
	}
}

func TestFingerprintReadsAbsoluteNativeInputAsPython(t *testing.T) {
	root, err := pushPyResolve(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	ptWriteFile(t, root+"/proj/.git/HEAD", "x")
	ptWriteFile(t, root+"/proj/node_modules/.keep", "")
	outside := filepath.Join(root, "outside.json")
	ptWriteFile(t, outside, "{}")
	a, err := pushNativeFingerprint(root+"/proj", nil, []string{outside})
	if err != nil {
		t.Fatal(err)
	}
	ptWriteFile(t, outside, `{"changed":1}`)
	b, err := pushNativeFingerprint(root+"/proj", nil, []string{outside})
	if err != nil || a == b || strings.Contains(a, "/") {
		t.Fatalf("an absolute input is hashed by its own path: %q %q %v", a, b, err)
	}
}

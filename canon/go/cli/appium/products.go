package appium

import (
	"archive/zip"
	"context"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"

	"frostline/internal/plist"
)

const (
	runnerApp = "WebDriverAgentRunner-Runner.app"
	xctestrun = "WebDriverAgentRunner.xctestrun"
	// maxEntries and maxBytes bound what one bundle or the zip may hold before anything is written.
	maxEntries = 100_000
	maxBytes   = 8 << 30
)

// runnerPlaces are where a folder holds the runner: the bundle itself, its parent, an Xcode build's products folder, or its
// derived data folder.
var runnerPlaces = []string{".", runnerApp, "Debug-iphonesimulator/" + runnerApp, "Build/Products/Debug-iphonesimulator/" + runnerApp}

// Stage fills stage with a products folder `frostline test` runs: the runner, the app under test, and an .xctestrun that names
// the app as the UI target and binds WebDriverAgent to 127.0.0.1:port (its MJPEG stream to port+1000). It is the app's bundle id.
func Stage(ctx context.Context, o *Options, stage string) (string, error) {
	app := filepath.Clean(o.App)
	if !strings.HasSuffix(app, ".app") {
		return "", fmt.Errorf("--app must be a .app bundle, not %s", o.App)
	}
	appID, err := bundleID(app)
	if err != nil {
		return "", fmt.Errorf("--app %s: %w", o.App, err)
	}
	if filepath.Base(app) == runnerApp {
		return "", errors.New("--app is the app under test, not WebDriverAgent's runner")
	}
	if strings.HasSuffix(o.WDA, ".zip") {
		err = unzipRunner(ctx, o.WDA, filepath.Join(stage, runnerApp))
	} else {
		err = copyRunner(ctx, o.WDA, filepath.Join(stage, runnerApp))
	}
	if err != nil {
		return "", fmt.Errorf("--wda %s: %w", o.WDA, err)
	}
	runnerID, err := bundleID(filepath.Join(stage, runnerApp))
	if err != nil {
		return "", fmt.Errorf("--wda %s: %w", o.WDA, err)
	}
	if _, statErr := os.Lstat(filepath.Join(stage, runnerApp, "PlugIns", "WebDriverAgentRunner.xctest")); statErr != nil {
		return "", fmt.Errorf("--wda %s: %s has no PlugIns/WebDriverAgentRunner.xctest", o.WDA, runnerApp)
	}
	if err = copyBundle(ctx, app, filepath.Join(stage, filepath.Base(app))); err != nil {
		return "", fmt.Errorf("--app %s: %w", o.App, err)
	}
	data, err := plist.EncodeXML(testRun(runnerID, filepath.Base(app), o.Port))
	if err != nil {
		return "", err
	}
	return appID, os.WriteFile(filepath.Join(stage, xctestrun), data, 0o644) // #nosec G306 -- the products folder is read by the test's transfer
}

// testRun is the .xctestrun Xcode writes for WebDriverAgentRunner (FormatVersion 1), cut to what a run reads.
func testRun(runnerID, app string, port int) *plist.Dict {
	root := "__TESTROOT__/"
	env := plist.NewDict()
	env.Set("USE_IP", plist.String("127.0.0.1")) // WebDriverAgent listens on every interface when this is empty
	env.Set("USE_PORT", plist.String(strconv.Itoa(port)))
	env.Set("MJPEG_SERVER_PORT", plist.String(strconv.Itoa(port+mjpegOffset)))
	testing := plist.NewDict()
	testing.Set("DYLD_FRAMEWORK_PATH", plist.String("__TESTROOT__:__PLATFORMS__/iPhoneSimulator.platform/Developer/Library/Frameworks"))
	testing.Set("DYLD_LIBRARY_PATH", plist.String("__TESTROOT__:__PLATFORMS__/iPhoneSimulator.platform/Developer/usr/lib"))
	target := plist.NewDict()
	target.Set("BlueprintName", plist.String("WebDriverAgentRunner"))
	target.Set("ProductModuleName", plist.String("WebDriverAgentRunner"))
	target.Set("IsUITestBundle", plist.Bool(true))
	target.Set("IsXCTRunnerHostedTestBundle", plist.Bool(true))
	target.Set("TestHostPath", plist.String(root+runnerApp))
	target.Set("TestHostBundleIdentifier", plist.String(runnerID))
	target.Set("TestBundlePath", plist.String("__TESTHOST__/PlugIns/WebDriverAgentRunner.xctest"))
	target.Set("UITargetAppPath", plist.String(root+app))
	target.Set("UseUITargetAppProvidedByTests", plist.Bool(true))
	target.Set("DependentProductPaths", plist.Array{plist.String(root + runnerApp), plist.String(root + app)})
	target.Set("EnvironmentVariables", env)
	target.Set("TestingEnvironmentVariables", testing)
	meta := plist.NewDict()
	meta.Set("FormatVersion", plist.Integer(1))
	run := plist.NewDict()
	run.Set("WebDriverAgentRunner", target)
	run.Set("__xctestrun_metadata__", meta)
	return run
}

// bundleID is CFBundleIdentifier from a bundle's Info.plist (XML or binary).
func bundleID(bundle string) (string, error) {
	// never through a link, and never blocked on a FIFO; what is read is what is checked
	f, err := os.OpenFile(filepath.Join(bundle, "Info.plist"), os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) // #nosec G304 -- the caller's own bundle
	if err != nil {
		return "", fmt.Errorf("no Info.plist: %w", errors.Unwrap(err))
	}
	defer func() { _ = f.Close() }()
	if st, statErr := f.Stat(); statErr != nil || !st.Mode().IsRegular() || st.Size() > plist.MaxBytes {
		return "", errors.New("its Info.plist is not a regular file of at most 1 MiB")
	}
	data, err := io.ReadAll(io.LimitReader(f, plist.MaxBytes+1))
	if err != nil {
		return "", err
	}
	value, err := plist.Decode(data)
	if err != nil {
		return "", fmt.Errorf("its Info.plist: %w", err)
	}
	dict, _ := value.(*plist.Dict)
	if dict == nil {
		return "", errors.New("its Info.plist is not a dictionary")
	}
	id, _ := dict.Values["CFBundleIdentifier"].(plist.String)
	if id == "" {
		return "", errors.New("its Info.plist has no CFBundleIdentifier")
	}
	return string(id), nil
}

// copyRunner copies the runner bundle from the first place under dir that has one.
func copyRunner(ctx context.Context, dir, dest string) error {
	for _, place := range runnerPlaces {
		source := filepath.Join(dir, place)
		if filepath.Base(source) != runnerApp {
			continue
		}
		if st, err := os.Stat(source); err == nil && st.IsDir() {
			return copyBundle(ctx, source, dest)
		}
	}
	return fmt.Errorf("no %s there (looked in the folder, Debug-iphonesimulator and Build/Products/Debug-iphonesimulator)", runnerApp)
}

// copyBundle copies a bundle's folders, regular files and the links that stay inside it; anything else is refused.
func copyBundle(ctx context.Context, source, dest string) error {
	root, err := os.OpenRoot(source)
	if err != nil {
		return err
	}
	defer func() { _ = root.Close() }()
	entries, size := 0, int64(0)
	return fs.WalkDir(root.FS(), ".", func(rel string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if err := ctx.Err(); err != nil { // Ctrl-C while a large bundle is copied
			return err
		}
		if entries++; entries > maxEntries {
			return fmt.Errorf("more than %d entries", maxEntries)
		}
		out := filepath.Join(dest, filepath.FromSlash(rel))
		// the walk's own type decides (it descends into what it read as a folder), never a second look
		switch kind := entry.Type(); {
		case kind.IsDir():
			return os.Mkdir(out, 0o755) // #nosec G301 -- the products folder is read by the test's transfer
		case kind&fs.ModeSymlink != 0:
			target, err := root.Readlink(rel)
			if err != nil {
				return err
			}
			// lexically inside, and inside as the kernel resolves it through other links (the root refuses an escape)
			if _, statErr := root.Stat(path.Dir(rel) + "/" + target); !inside(rel, target) || statErr != nil && !errors.Is(statErr, fs.ErrNotExist) {
				return fmt.Errorf("%s links outside the bundle", rel)
			}
			return os.Symlink(target, out)
		case kind.IsRegular():
			in, err := root.Open(rel)
			if err != nil {
				return err
			}
			defer func() { _ = in.Close() }()
			st, err := in.Stat()
			if err != nil || !st.Mode().IsRegular() {
				return fmt.Errorf("%s is not a regular file", rel)
			}
			if size += st.Size(); size > maxBytes {
				return fmt.Errorf("more than %d GiB", maxBytes>>30)
			}
			return writeFile(out, io.LimitReader(in, st.Size()), st.Mode()&0o111 != 0)
		default:
			return fmt.Errorf("%s is not a folder, file or link", rel)
		}
	})
}

// inside is a relative link target that stays within the bundle, read from the link at rel.
func inside(rel, target string) bool {
	if path.IsAbs(target) {
		return false
	}
	joined := path.Join(path.Dir(rel), target)
	return joined != ".." && !strings.HasPrefix(joined, "../")
}

// unzipRunner extracts the runner bundle from Appium's release zip: the entries under the first WebDriverAgentRunner-Runner.app/
// folder it holds. Folders and regular files only, every name checked before it is written.
func unzipRunner(ctx context.Context, archive, dest string) error {
	reader, err := zip.OpenReader(archive)
	if err != nil {
		return err
	}
	defer func() { _ = reader.Close() }()
	if len(reader.File) > maxEntries {
		return fmt.Errorf("more than %d entries", maxEntries)
	}
	prefix := ""
	for _, file := range reader.File {
		if at := strings.Index(file.Name, runnerApp+"/"); at >= 0 {
			prefix = file.Name[:at+len(runnerApp)+1]
			break
		}
	}
	if prefix == "" {
		return fmt.Errorf("the zip holds no %s", runnerApp)
	}
	var size uint64
	for _, file := range reader.File {
		if err := ctx.Err(); err != nil {
			return err
		}
		rel, found := strings.CutPrefix(file.Name, prefix)
		if !found || rel == "" {
			continue
		}
		clean := path.Clean(rel)
		if !fs.ValidPath(clean) || strings.Contains(rel, `\`) {
			return fmt.Errorf("unsafe name %q", file.Name)
		}
		out := filepath.Join(dest, filepath.FromSlash(clean))
		mode := file.Mode()
		switch {
		case mode.IsDir():
			err := os.MkdirAll(out, 0o755) // #nosec G301 -- the products folder is read by the test's transfer
			if err != nil {
				return err
			}
			continue
		case !mode.IsRegular():
			return fmt.Errorf("%s is not a folder or regular file", file.Name)
		}
		if size += file.UncompressedSize64; size > maxBytes {
			return fmt.Errorf("more than %d GiB unpacked", maxBytes>>30)
		}
		err := os.MkdirAll(filepath.Dir(out), 0o755) // #nosec G301 -- as above
		if err != nil {
			return err
		}
		if err := unzipFile(file, out); err != nil {
			return err
		}
	}
	return nil
}

func unzipFile(file *zip.File, out string) error {
	in, err := file.Open()
	if err != nil {
		return err
	}
	defer func() { _ = in.Close() }()
	limit := int64(file.UncompressedSize64) //nolint:gosec // G115: bounded by maxBytes above
	if err := writeFile(out, io.LimitReader(in, limit), file.Mode()&0o111 != 0); err != nil {
		return err
	}
	// the entry ends where it says it does: one more byte is a zip that lies about its size (archive/zip checks size and CRC
	// only when it reads to the end)
	if n, err := in.Read(make([]byte, 1)); n > 0 || err != nil && !errors.Is(err, io.EOF) {
		return fmt.Errorf("%s holds more than its declared %d bytes, or is damaged", file.Name, file.UncompressedSize64)
	}
	return nil
}

// writeFile creates out (never through a link, never over a file) with in's bytes.
func writeFile(out string, in io.Reader, executable bool) error {
	mode := os.FileMode(0o644)
	if executable {
		mode = 0o755
	}
	f, err := os.OpenFile(out, os.O_WRONLY|os.O_CREATE|os.O_EXCL, mode) // #nosec G304 G302 -- a new file in this run's own stage
	if err != nil {
		return err
	}
	if _, err := io.Copy(f, in); err != nil {
		_ = f.Close()
		return err
	}
	return f.Close()
}

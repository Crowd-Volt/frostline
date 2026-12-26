package rn

import (
	"bytes"
	"context"
	"debug/elf"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"frostline/cli/selfcall"
)

const (
	exporterExpo = "expo"
	exporterRN   = "react-native"
)

// rnImageBundlePlist is the Info.plist React Native's own build script writes into RNAssets.bundle.
const rnImageBundlePlist = `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>org.reactjs.RNAssets</string>
<key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
<key>CFBundleName</key><string>RNAssets</string>
<key>CFBundlePackageType</key><string>BNDL</string>
</dict></plist>
`

// builder makes one finished app from a shell and the project's JavaScript, in its own work folder.
type builder struct {
	env      *Env
	o        *pushOptions
	shell    *shell
	work     string
	app      string // the finished app
	files    int    // what the push replaced
	bytes    int64
	exported time.Duration
	compiled time.Duration
}

func (b *builder) build(ctx context.Context) error {
	var compiler hermesCompiler
	if b.shell.engine != nil { // found before the export, which takes the time
		var err error
		if compiler, err = b.compiler(ctx); err != nil {
			return err
		}
	}
	bundle, err := b.export(ctx)
	if err != nil {
		return err
	}
	if b.shell.engine != nil {
		if bundle, err = b.compile(ctx, compiler, bundle); err != nil {
			return err
		}
	}
	b.app = filepath.Join(b.work, filepath.Base(b.shell.path))
	err = copyTree(b.shell.path, b.app)
	if err != nil {
		return err
	}
	err = restoreModes(b.app)
	if err != nil {
		return err
	}
	if b.shell.catalog {
		err = b.imageBundle()
		if err != nil {
			return err
		}
	}
	before, err := protectedFiles(b.app)
	if err != nil {
		return err
	}
	err = b.splice(ctx, bundle)
	if err != nil {
		return err
	}
	after, err := protectedFiles(b.app)
	if err != nil {
		return err
	}
	if !sameProtected(before, after) {
		return pushError("the export would replace native or signed files of the shell: build a new shell")
	}
	return writeStamp(b.app, b.o.stamped, b.o.inputs)
}

// run starts one of the project's own tools. Its output goes to stderr: stdout holds this command's one answer.
func (b *builder) run(ctx context.Context, name string, args ...string) error {
	cmd := exec.CommandContext(ctx, name, args...) //nolint:gosec // the project's exporter and compiler
	cmd.Dir, cmd.Env = b.o.project, append(os.Environ(), "NODE_ENV=production")
	out := selfcall.Stream(b.env.IO.Stderr)
	cmd.Stdout, cmd.Stderr = out, out
	cmd.WaitDelay = 5 * time.Second
	if err := cmd.Run(); err != nil {
		if errors.Is(err, exec.ErrNotFound) {
			return pushError("%s is not installed here: install Node.js and the project's dependencies", name)
		}
		shown := []string{name}
		for _, arg := range args {
			if len(shown) == 4 {
				break
			}
			shown = append(shown, arg)
		}
		return pushError("%s failed (%w); its output is above", strings.Join(shown, " "), err)
	}
	return nil
}

// export runs the same exporter call React Native's Xcode build phase makes, with the same options.
func (b *builder) export(ctx context.Context) (string, error) {
	started := time.Now()
	assets, bundle, catalog := filepath.Join(b.work, "export"), filepath.Join(b.work, "bundle.js"), filepath.Join(b.work, "images")
	for _, dir := range []string{assets, filepath.Join(catalog, "RNAssets.xcassets")} {
		if err := os.MkdirAll(dir, 0o700); err != nil {
			return "", fmt.Errorf("rn push: %w", err)
		}
	}
	exporter, entry := b.o.exporter, b.o.entry
	if exporter == "" {
		exporter = exporterRN
		if b.packageDir(ctx, "expo", "") != "" {
			exporter = exporterExpo
		}
	}
	argv := []string{"--no-install", "expo", "export:embed"}
	if exporter == exporterRN {
		argv = []string{"--no-install", "react-native", "bundle"}
		if entry == "" {
			entry = "index.js"
		}
	}
	if entry != "" {
		argv = append(argv, "--entry-file", entry)
	}
	minify := "true"
	if b.shell.engine != nil {
		minify = "false" // Hermes needs no minified source
	}
	argv = append(argv, "--platform", "ios", "--dev", "false", "--minify", minify, "--bundle-output", bundle, "--assets-dest", assets)
	if b.shell.catalog {
		argv = append(argv, "--asset-catalog-dest", catalog)
	}
	if err := b.run(ctx, "npx", argv...); err != nil {
		return "", err
	}
	if info, err := os.Stat(bundle); err != nil || info.Size() == 0 {
		return "", pushError("the exporter made no bundle")
	}
	b.exported = time.Since(started)
	return bundle, nil
}

// packageDir is the installed folder of an npm package as Node finds it from the project or from via, a package that depends
// on it (pnpm links a package only beside the ones that name it). "" when it is not installed.
func (b *builder) packageDir(ctx context.Context, name, via string) string {
	const find = `const [,name,via]=process.argv,path=require('path'),from=[process.cwd()];
try{if(via)from.push(path.dirname(require.resolve(via+'/package.json',{paths:from})))}catch{}
try{console.log(path.dirname(require.resolve(name+'/package.json',{paths:from})))}catch{}`
	cmd := exec.CommandContext(ctx, "node", "-e", find, name, via) //nolint:gosec // fixed script and package names
	cmd.Dir = b.o.project
	out, err := cmd.Output()
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(out))
}

// compiler is the command line of the Hermes compiler that belongs to the project's React Native.
func (b *builder) compiler(ctx context.Context) (hermesCompiler, error) {
	path := b.o.hermesc
	if path == "" {
		host := "linux64-bin"
		if runtime.GOOS == "darwin" {
			host = "osx-bin"
		}
		for _, dir := range []string{b.packageDir(ctx, "hermes-compiler", exporterRN), filepath.Join(b.packageDir(ctx, exporterRN, ""), "sdks")} {
			candidate := filepath.Join(dir, "hermesc", host, "hermesc")
			if _, err := os.Stat(candidate); err == nil && filepath.IsAbs(candidate) {
				path = candidate
				break
			}
		}
	}
	if path == "" {
		return hermesCompiler{}, pushError("this shell runs Hermes bytecode and the project has no Hermes compiler: install its dependencies, or pass --hermesc PATH")
	}
	if _, err := os.Stat(path); err != nil {
		return hermesCompiler{}, pushError("no Hermes compiler at %s", path)
	}
	return hostCompiler(path, runtime.GOARCH, exec.LookPath)
}

// hermesCompiler is how to start the Hermes compiler at path: program, then lead, then the compiler's own arguments.
type hermesCompiler struct {
	program, path string
	lead          []string
}

// hostCompiler runs an x86-64 Linux compiler on arm64 Linux under qemu-user: npm's React Native ships no other Linux build.
func hostCompiler(path, arch string, look func(string) (string, error)) (hermesCompiler, error) {
	if arch != "arm64" || !x86Linux(path) {
		return hermesCompiler{program: path, path: path}, nil
	}
	for _, name := range []string{"qemu-x86_64-static", "qemu-x86_64"} {
		if emulator, err := look(name); err == nil {
			return hermesCompiler{program: emulator, path: path, lead: []string{path}}, nil
		}
	}
	return hermesCompiler{}, pushError("React Native ships its Hermes compiler for x86-64 Linux only, and this is an arm64 machine. " +
		"Install the emulator: sudo apt-get install -y qemu-user-static. Or build hermesc for arm64 and pass it with --hermesc PATH")
}

func x86Linux(path string) bool {
	f, err := elf.Open(path)
	if err != nil {
		return false
	}
	defer func() { _ = f.Close() }()
	return f.Machine == elf.EM_X86_64
}

// compile makes the bytecode the shell's engine runs. An engine refuses any bytecode version but its own.
func (b *builder) compile(ctx context.Context, compiler hermesCompiler, bundle string) (string, error) {
	started := time.Now()
	head, err := leading(bundle, hermesHeader)
	if err != nil {
		return "", err
	}
	if !bytes.HasPrefix(head, hermesMagic) {
		out := filepath.Join(b.work, "bundle.hbc")
		err = b.run(ctx, compiler.program, append(append([]string{}, compiler.lead...), "-emit-binary", "-O", "-w", "-out", out, bundle)...)
		if err != nil {
			return "", err
		}
		if head, err = leading(out, hermesHeader); err != nil {
			return "", err
		}
		bundle = out
	}
	if len(head) < hermesHeader || !bytes.HasPrefix(head, hermesMagic) {
		return "", pushError("%s wrote no Hermes bytecode", compiler.path)
	}
	if !bytes.Equal(head, b.shell.engine) {
		version := func(h []byte) uint32 { return binary.LittleEndian.Uint32(h[len(hermesMagic):]) }
		return "", pushError("the project compiles to Hermes bytecode %d and the shell runs %d: the shell was built with another React Native version. Build a new shell",
			version(head), version(b.shell.engine))
	}
	b.compiled = time.Since(started)
	return bundle, nil
}

// splice puts the bundle, the exported files and the Expo configuration into the copied shell.
func (b *builder) splice(ctx context.Context, bundle string) error {
	if err := b.count(bundle); err != nil {
		return err
	}
	if err := copyOver(bundle, filepath.Join(b.app, bundleName)); err != nil {
		return err
	}
	exported := filepath.Join(b.work, "export")
	entries, err := hostReadDir(exported)
	if err != nil {
		return fmt.Errorf("rn push: %w", err)
	}
	for _, entry := range entries { // assets, and www.bundle for Expo DOM components: each is the export's whole
		err = b.count(filepath.Join(exported, entry.Name()))
		if err != nil {
			return err
		}
		to := filepath.Join(b.app, entry.Name())
		err = removeTree(to)
		if err != nil {
			return err
		}
		if err = os.Rename(filepath.Join(exported, entry.Name()), to); err != nil {
			return fmt.Errorf("rn push: %w", err)
		}
	}
	if b.shell.catalog {
		if err := b.images(); err != nil {
			return err
		}
	}
	constants := filepath.Join(b.app, "EXConstants.bundle")
	if info, serr := os.Lstat(constants); serr == nil && info.IsDir() {
		return b.expoConfig(ctx, constants)
	}
	return nil
}

func (b *builder) count(path string) error {
	entries, err := walkTree(path)
	if err != nil {
		return err
	}
	info, err := os.Stat(path)
	if err != nil {
		return fmt.Errorf("rn push: %w", err)
	}
	if info.Mode().IsRegular() {
		b.files++
		b.bytes += info.Size()
	}
	for _, entry := range entries {
		if entry.info.Mode().IsRegular() {
			b.files++
			b.bytes += entry.info.Size()
		}
	}
	return nil
}

// expoConfig writes the app config expo-constants reads at run time, with its own script.
func (b *builder) expoConfig(ctx context.Context, constants string) error {
	dir := b.packageDir(ctx, "expo-constants", "expo")
	if dir == "" {
		return pushError("the shell holds Expo's configuration and the project has no expo-constants: install its dependencies")
	}
	return b.run(ctx, "node", filepath.Join(dir, "scripts", "getAppConfig.js"), b.o.project, constants, "ios", "false", "production")
}

// imageBundle readies RNAssets.bundle for loose images. React Native 0.89 compiles images into an asset catalog there, which
// only Apple's actool writes. UIKit's lookup by name finds a loose NAME@2x.png in the same bundle, once the catalog that
// would answer first is gone.
func (b *builder) imageBundle() error {
	dir := filepath.Join(b.app, imageBundle)
	if err := os.MkdirAll(dir, 0o755); err != nil { //nolint:gosec // app bundles are world-readable
		return fmt.Errorf("rn push: %w", err)
	}
	info := filepath.Join(dir, "Info.plist")
	if _, err := os.Stat(info); err != nil {
		if err = os.WriteFile(info, []byte(rnImageBundlePlist), 0o644); err != nil { //nolint:gosec // as above
			return fmt.Errorf("rn push: %w", err)
		}
	}
	entries, err := hostReadDir(dir)
	if err != nil {
		return fmt.Errorf("rn push: %w", err)
	}
	for _, entry := range entries {
		if entry.Name() != "Info.plist" {
			if err := removeTree(filepath.Join(dir, entry.Name())); err != nil {
				return err
			}
		}
	}
	return nil
}

// images copies every image of the exported catalog into RNAssets.bundle under its catalog name. The name always ends in .png,
// the one extension UIKit adds by itself; it reads the format from the data, so a JPEG shows too.
func (b *builder) images() error {
	for _, set := range hostGlob(filepath.Join(b.work, "images", "RNAssets.xcassets", "*.imageset")) {
		var contents struct {
			Images []struct {
				Filename string `json:"filename"`
				Scale    string `json:"scale"`
			} `json:"images"`
		}
		data, rerr := hostReadFile(filepath.Join(set, "Contents.json"))
		if rerr == nil {
			rerr = json.Unmarshal(data, &contents)
		}
		if rerr != nil {
			return fmt.Errorf("rn push: the exported image %s: %w", filepath.Base(set), rerr)
		}
		for _, image := range contents.Images {
			if image.Filename == "" {
				continue
			}
			name := strings.TrimSuffix(filepath.Base(set), ".imageset")
			if image.Scale != "" && image.Scale != "1x" {
				name += "@" + image.Scale
			}
			from := filepath.Join(set, filepath.Base(image.Filename))
			if err := b.count(from); err != nil {
				return err
			}
			if err := copyOver(from, filepath.Join(b.app, imageBundle, name+".png")); err != nil {
				return err
			}
		}
	}
	return nil
}

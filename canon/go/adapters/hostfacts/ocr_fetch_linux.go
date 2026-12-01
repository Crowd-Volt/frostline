package hostfacts

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"syscall"
	"time"

	"frostline/internal/sampler"
)

// The first OCR call fetches Tesseract into the state, as Python's frostline_ocr.fetch does (the same lock, folder and packages, so
// the Python verbs that still OCR and this one share one copy): `apt-get download` of the engine, its English and script data and
// the libraries the host lacks, unpacked with `dpkg -x`, no root, about 30 MB, once; when apt cannot resolve them, the pinned
// Ubuntu 24.04 arm64 set, sha256-checked.

const ocrPorts = "http://ports.ubuntu.com/ubuntu-ports/"

// ocrCore are the packages always fetched.
func ocrCore() []string {
	return []string{"tesseract-ocr", "libtesseract5", "liblept5", "libgif7", "tesseract-ocr-eng", "tesseract-ocr-osd"}
}

type ocrPin struct {
	path, sha256 string
	size         int
}

// ocrPinned is the pinned set: pool path, sha256 and size (frostline_ocr.PINNED).
func ocrPinned() []ocrPin {
	return []ocrPin{
		{"pool/universe/t/tesseract/tesseract-ocr_5.3.4-1build5_arm64.deb", "d6e51e837f5eb9038628e84d8539a4f1fe6643e26f8db4946a397a710601e536", 313888},
		{"pool/universe/t/tesseract-lang/tesseract-ocr-eng_4.1.0-2_all.deb", "b1996b3113c78663f4dd16cf18aa1f288b07e9624f8d4a0ddbd7d9b52a234ba7", 1818236},
		{"pool/universe/t/tesseract-lang/tesseract-ocr-osd_4.1.0-2_all.deb", "a266496b3268134493808c1595c9d16ac92c7e1c28e3e0bf46fdb322df95ca68", 3840642},
		{"pool/main/libd/libdeflate/libdeflate0_1.19-1build1.1_arm64.deb", "d44e59929098dd04ad94bbc8d581696847a2b4e0e5fae90c025c49ca8ed03cae", 43542},
		{"pool/main/g/giflib/libgif7_5.2.2-1ubuntu1.2_arm64.deb", "ef7849d9887be357725efc55c71456e1b6d4911e88314121471f715f0f0bc0c4", 36150},
		{"pool/main/g/gcc-14/libgomp1_14.2.0-4ubuntu2~24.04.1_arm64.deb", "cd49d2e8834d41a6618f097b678980defeebc47271bc7c5aa8ea2c2f1a53b7a6", 144962},
		{"pool/main/j/jbigkit/libjbig0_2.1-6.1ubuntu2_arm64.deb", "cf9e3ba2e2b6baae84f84a080c30e2eb97248bcc0212350f793d19a73e844e97", 29324},
		{"pool/main/libj/libjpeg-turbo/libjpeg-turbo8_2.1.5-2ubuntu2_arm64.deb", "119ddd97c19d970c5e21b97cff353afef138b05f1a3bd9e2c01b814dd193adce", 162812},
		{"pool/main/libj/libjpeg8-empty/libjpeg8_8c-2ubuntu11_arm64.deb", "6b4bc8f09e565284f72c99bb8f37365b6a49843f80b64bd2b0755ea0622523a4", 2148},
		{"pool/universe/l/leptonlib/liblept5_1.82.0-3build4_arm64.deb", "ade7e6886511ab34b36ce5207ce4f00f1b030a6939fcdac4a9c1d6eaf3d83284", 1111546},
		{"pool/main/l/lerc/liblerc4_4.0.0+ds-4ubuntu2_arm64.deb", "465b42ee07a203d3f2c009535fbe464233460d1b99f5059da33400cbe03ca896", 153630},
		{"pool/main/o/openjpeg2/libopenjp2-7_2.5.0-2ubuntu0.5_arm64.deb", "6953f6da9dcdb5b2a0905d55bf42c32e4fbfdb52f822d03dac67896f7f34e065", 171336},
		{"pool/main/libw/libwebp/libsharpyuv0_1.3.2-0.4build3_arm64.deb", "6c43a11b85602d88ab1886c9e703a9f1667e159f686ffd7ec510914771bce03f", 14536},
		{"pool/universe/t/tesseract/libtesseract5_5.3.4-1build5_arm64.deb", "e0c53e9b7f5b42f0250b288d5a4d3590ea5bf09ab5e937a8b05a0fbc56d63eea", 1230006},
		{"pool/main/t/tiff/libtiff6_4.5.1+git230720-4ubuntu2.5_arm64.deb", "ad5d903a4523806cb24e5c0895272b56940d4239618149c7ca6bc58f25c4f2aa", 192300},
		{"pool/main/libw/libwebp/libwebp7_1.3.2-0.4build3_arm64.deb", "528e8ceaeb592c368288a78255bb6eb257d94a4b0dec4187b594537cdfee96aa", 191236},
		{"pool/main/libw/libwebp/libwebpmux3_1.3.2-0.4build3_arm64.deb", "9bbb0b872fc59f84609b1a0cba524b13b401689c1ceaa93fb3edb47eb1d0439e", 24982},
	}
}

// tool runs a host tool found on the OCR's PATH.
func (o *OCR) tool(ctx context.Context, timeout time.Duration, dir string, env []string, name string, args ...string) (toolResult, error) {
	bin, ok := lookTool(o.path, name)
	if !ok {
		return toolResult{}, fmt.Errorf("%s: not on PATH", name)
	}
	toolCtx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	return o.run(toolCtx, &toolCmd{Bin: bin, Args: args, Env: env, Dir: dir})
}

// fetch unpacks Tesseract into the state's OCR folder under its lock, or returns the copy another call fetched meanwhile.
func (o *OCR) fetch(ctx context.Context, note io.Writer) (ocrEngine, error) {
	home := o.home
	lock, err := lockOCRHome(home)
	if err != nil {
		return ocrEngine{}, err
	}
	defer func() { _ = lock.Close() }()
	if e, ok := ocrHomeEngine(home); ok {
		return e, nil
	}
	_, apt := lookTool(o.path, "apt-get")
	_, dpkg := lookTool(o.path, "dpkg")
	if !apt || !dpkg {
		return ocrEngine{}, errors.New("no OCR engine and no apt-get/dpkg to fetch one: put tesseract on PATH")
	}
	if note != nil {
		_, _ = fmt.Fprintln(note, "Fetching the OCR engine (Tesseract, about 30 MB, once)")
	}
	t0 := time.Now()
	env := os.Environ()
	depends, err := o.tool(ctx, time.Minute, "", env, "apt-cache", "depends", "--recurse", "--no-recommends", "--no-suggests",
		"--no-conflicts", "--no-breaks", "--no-replaces", "--no-enhances", "--no-pre-depends", "libtesseract5", "liblept5",
		"tesseract-ocr-eng", "tesseract-ocr-osd")
	if err != nil {
		return ocrEngine{}, fmt.Errorf("ocr fetch: %w", err)
	}
	want, err := o.ocrPackages(ctx, depends.Stdout, env)
	if err != nil {
		return ocrEngine{}, err
	}
	stage, err := os.MkdirTemp(filepath.Dir(home), "ocr.")
	if err != nil {
		return ocrEngine{}, fmt.Errorf("ocr fetch: %w", err)
	}
	defer func() { _ = os.RemoveAll(stage) }()
	debs := filepath.Join(stage, "debs")
	err = os.Mkdir(debs, 0o750)
	if err != nil {
		return ocrEngine{}, fmt.Errorf("ocr fetch: %w", err)
	}
	err = o.download(ctx, debs, want, env)
	if err != nil {
		return ocrEngine{}, err
	}
	root := filepath.Join(stage, "root")
	err = o.unpack(ctx, debs, root, env)
	if err != nil {
		return ocrEngine{}, err
	}
	e, ok := ocrHomeEngine(root)
	if !ok {
		return ocrEngine{}, errors.New("the fetched packages hold no usr/bin/tesseract")
	}
	versionCtx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	v, err := o.run(versionCtx, &toolCmd{Bin: e.bin, Args: []string{"--version"}, Env: e.env})
	if err != nil {
		return ocrEngine{}, fmt.Errorf("the fetched tesseract does not run: %w", err)
	}
	if v.Code != 0 {
		return ocrEngine{}, fmt.Errorf("the fetched tesseract does not run: %s", strings.TrimSpace(v.Stderr+v.Stdout))
	}
	record := fmt.Sprintf("{\"packages\": %d, \"seconds\": %.1f}\n", len(want), time.Since(t0).Seconds())
	err = os.WriteFile(filepath.Join(root, "frostline-ocr.json"), []byte(record), 0o666) //nolint:gosec // as Python writes it
	if err != nil {
		return ocrEngine{}, fmt.Errorf("ocr fetch: %w", err)
	}
	err = os.Rename(root, home)
	if err != nil {
		return ocrEngine{}, fmt.Errorf("ocr fetch: %w", err)
	}
	if e, ok := ocrHomeEngine(home); ok {
		return e, nil
	}
	return ocrEngine{}, errors.New("the fetched packages hold no usr/bin/tesseract")
}

// lockOCRHome takes the state's OCR fetch lock (HOME.lock), as Python's fetch takes it.
func lockOCRHome(home string) (*os.File, error) {
	if err := os.MkdirAll(filepath.Dir(home), 0o750); err != nil {
		return nil, fmt.Errorf("ocr fetch: %w", err)
	}
	lock, err := os.OpenFile(home+".lock", os.O_WRONLY|os.O_CREATE|os.O_TRUNC|syscall.O_NOFOLLOW, 0o666) //nolint:gosec // the state's own lock
	if err != nil {
		return nil, fmt.Errorf("ocr fetch: %w", err)
	}
	if err = syscall.Flock(int(lock.Fd()), syscall.LOCK_EX); err != nil { //nolint:gosec // a descriptor fits an int
		_ = lock.Close()
		return nil, fmt.Errorf("ocr fetch: %w", err)
	}
	return lock, nil
}

// unpack is `dpkg -x` of each downloaded package into root.
func (o *OCR) unpack(ctx context.Context, debs, root string, env []string) error {
	files, err := ocrDebs(debs)
	if err != nil {
		return err
	}
	for _, deb := range files {
		res, err := o.tool(ctx, 5*time.Minute, "", env, "dpkg", "-x", deb, root)
		if err != nil {
			return fmt.Errorf("ocr fetch: %w", err)
		}
		if res.Code != 0 {
			return fmt.Errorf("ocr fetch: dpkg -x %s: exit %d", filepath.Base(deb), res.Code)
		}
	}
	return nil
}

// ocrPackages are the core packages and the libraries of apt's closure that dpkg does not have installed, sorted.
func (o *OCR) ocrPackages(ctx context.Context, closure string, env []string) ([]string, error) {
	want := map[string]bool{}
	for _, p := range ocrCore() {
		want[p] = true
	}
	closed := map[string]bool{}
	for _, line := range strings.Split(closure, "\n") {
		if line != "" && !strings.HasPrefix(line, " ") && !strings.Contains(line, "<") {
			if p := strings.TrimSpace(line); p != "" {
				closed[p] = true
			}
		}
	}
	libs := make([]string, 0, len(closed))
	for p := range closed {
		if strings.HasPrefix(p, "lib") {
			libs = append(libs, p)
		}
	}
	sort.Strings(libs)
	for _, p := range libs {
		res, err := o.tool(ctx, time.Minute, "", env, "dpkg-query", "-W", "-f=${Status}", p)
		if err != nil {
			return nil, fmt.Errorf("ocr fetch: %w", err)
		}
		if !strings.Contains(res.Stdout, "install ok installed") {
			want[p] = true
		}
	}
	out := make([]string, 0, len(want))
	for p := range want {
		out = append(out, p)
	}
	sort.Strings(out)
	return out, nil
}

// download is `apt-get download` of the packages into debs, three tries 10 s apart (a fresh machine's apt state can be briefly
// unusable), else the pinned set.
func (o *OCR) download(ctx context.Context, debs string, want, env []string) error {
	var res toolResult
	retry := sampler.Steps(sampler.Retry, 10*time.Second)
	for range 3 {
		var err error
		res, err = o.tool(ctx, 10*time.Minute, debs, env, "apt-get", append([]string{"download", "-q"}, want...)...)
		if err != nil { // a download that hangs past its time ends the fetch, as Python's TimeoutExpired does
			return fmt.Errorf("ocr fetch: %w", err)
		}
		if res.Code == 0 {
			return nil
		}
		if err := retry.Wait(ctx); err != nil { // a retry delay
			return fmt.Errorf("ocr fetch: %w", err)
		}
	}
	var errs []string
	for _, line := range strings.Split(res.Stderr, "\n") {
		if strings.HasPrefix(line, "E:") {
			errs = append(errs, line)
		}
	}
	if len(errs) == 0 {
		if lines := strings.Split(strings.TrimSpace(res.Stderr), "\n"); lines[len(lines)-1] != "" {
			errs = lines[len(lines)-1:]
		} else {
			errs = []string{"failed"}
		}
	}
	files, globErr := ocrDebs(debs)
	if globErr != nil {
		return globErr
	}
	for _, f := range files {
		_ = os.Remove(f)
	}
	if pinErr := fetchPinned(ctx, debs); pinErr != nil {
		apt := strings.Join(errs[:min(2, len(errs))], "; ")
		return fmt.Errorf("could not fetch the OCR engine (apt-get download: %s; %s: %w)", apt[:min(200, len(apt))], ocrPorts, pinErr)
	}
	return nil
}

// ocrDebs are the .deb files in debs, sorted.
func ocrDebs(debs string) ([]string, error) {
	entries, err := os.ReadDir(debs)
	if err != nil {
		return nil, fmt.Errorf("ocr fetch: %w", err)
	}
	var out []string
	for _, e := range entries {
		if strings.HasSuffix(e.Name(), ".deb") {
			out = append(out, filepath.Join(debs, e.Name()))
		}
	}
	sort.Strings(out)
	return out, nil
}

// fetchPinned downloads the pinned packages into dest, each checked against its size and sha256.
func fetchPinned(ctx context.Context, dest string) error {
	client := &http.Client{Timeout: time.Minute}
	for _, pin := range ocrPinned() {
		name := pin.path[strings.LastIndex(pin.path, "/")+1:]
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, ocrPorts+pin.path, http.NoBody)
		if err != nil {
			return fmt.Errorf("%s: %w", name, err)
		}
		resp, err := client.Do(req)
		if err != nil {
			return fmt.Errorf("%s: %w", name, err)
		}
		data, err := io.ReadAll(io.LimitReader(resp.Body, int64(pin.size)+1))
		_ = resp.Body.Close()
		if err != nil {
			return fmt.Errorf("%s: %w", name, err)
		}
		sum := sha256.Sum256(data)
		if len(data) != pin.size || hex.EncodeToString(sum[:]) != pin.sha256 {
			return fmt.Errorf("%s does not match its pin", name)
		}
		if err := os.WriteFile(filepath.Join(dest, name), data, 0o666); err != nil { //nolint:gosec // as Python writes it
			return fmt.Errorf("%s: %w", name, err)
		}
	}
	return nil
}

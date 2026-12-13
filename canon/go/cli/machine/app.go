package machine

import (
	"archive/tar"
	"archive/zip"
	"compress/gzip"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/user"
	"path"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"

	"frostline/cli/callerio"
	"frostline/codemode"
	"frostline/domain/lifecycle"
)

// The app tool adds a simulator build from the machine the agent runs on: app({action: "add", path, name?}) runs this front's
// own `frostline app add RESOLVED --json`, the upload a person runs. It reads files of the person's and sends them to a box, so
// before anything is read the call is held to the folders the person opened to it (BuildRoots), the build is one a simulator
// runs (a .app folder, a .zip or a .tar.gz), and the whole of it is walked or scanned so that nothing outside it can travel
// with it. The box then enforces the token's install scope and its own install checks.

const (
	maxAdds       = 4                // adds one session may run; more are the person's, from the terminal
	maxLinkHops   = 40               // links one link may go through (Linux's own limit)
	maxLinkTarget = 4096             // the longest zip link target read
	addTimeout    = 15 * time.Minute // a whole build travels, and the box warms it
	buildRootNext = "frostline mcp install --build-root DIR   (in your terminal; then restart the agent)"
	copyNext      = "copy the build (ditto MyApp.app Copy.app, or cp -R) and add the copy"
)

// treeLimits are callerio's limits of a tree handed over: a test makes them small.
var treeLimits = struct {
	entries, depth int
	bytes          int64
}{callerio.MaxTreeEntries, callerio.MaxTreeDepth, callerio.MaxTreeBytes}

// deniedName is a folder or file name no build path goes through.
type deniedName struct{ name, kind string }

// deniedNames are the credential and version-control names a build path may not go through, at any depth, compared without case
// (macOS folders are case-insensitive). Inside a build (a bundle's entries, an archive's names) only the folder names are
// refused: a build may ship a plain file such as .env (Flutter's flutter_assets/.env, from flutter_dotenv), but a .git or .ssh
// folder in it is a project or home folder handed over whole. A list of names cannot be complete, and it need not be: what
// keeps the person's other files home is that a build is only read inside the folders they named (BuildRoots), only as a .app
// folder or a .zip or .tar.gz file, walked whole with no link leading out and no hard link in, and that the box installs only a
// real app. The list only stops a build root that is too wide (a project folder that holds its .git, a root above ~/.config)
// from handing over the obvious secrets in it. Build dot-folders (.build of SwiftPM) and DerivedData are not on it.
var deniedNames = []deniedName{
	{".ssh", "credential folder"},
	{".gnupg", "credential folder"},
	{".aws", "credential folder"},
	{".azure", "credential folder"},
	{".config", "credential folder"},
	{".kube", "credential folder"},
	{".docker", "credential folder"},
	{".password-store", "credential folder"},
	{".local", "credential folder"},
	{".git", "version-control folder"},
	{".hg", "version-control folder"},
	{".svn", "version-control folder"},
	{".netrc", "credential file"},
	{".npmrc", "credential file"},
	{".pypirc", "credential file"},
	{".pgpass", "credential file"},
	{".git-credentials", "credential file"},
	{".env", "credential file"},
}

// deniedIn is the first component of p on the deny-list; inBuild (p is a name inside a build) counts only the folder names.
func deniedIn(p string, inBuild bool) (deniedName, bool) {
	for part := range strings.SplitSeq(filepath.ToSlash(p), "/") {
		for _, d := range deniedNames {
			if strings.EqualFold(part, d.name) && (!inBuild || strings.HasSuffix(d.kind, " folder")) {
				return d, true
			}
		}
	}
	return deniedName{}, false
}

// BuildRoots are the folders the app tool reads builds from: the front's working folder when it is fit to be one, and the
// folders the person named at install (`frostline mcp install --build-root DIR`). Each is resolved once, when the session
// starts, and kept resolved, so a link changed later moves no root; a tool call cannot add one.
type BuildRoots struct {
	workdir     string   // the front's working folder, resolved: a relative path is read from it
	workdirNote string   // why the working folder is not a root ("" when it is, or there is none)
	roots       []string // resolved
	unused      []string // the --build-root folders that are no root now, each with why (a wiped DerivedData, say)
}

// Home is the person's home folder: $HOME, else the account's own, so a server started with no HOME still keeps builds out of
// it. It is "" when neither is known, and then no folder is a build root.
func Home(getenv func(string) string) string {
	if home := getenv("HOME"); home != "" {
		return home
	}
	if account, err := user.Current(); err == nil {
		return account.HomeDir
	}
	return ""
}

// NewBuildRoots is the roots of a session started in workdir, with the folders the person named at install, home being Home.
// A folder that fails CheckBuildRoot is not a root: an agent started in the home folder or / gets no default root, and a
// --build-root that is no fit root now is left out and named in the app tool's refusals, while the rest of the server starts.
func NewBuildRoots(workdir string, extra []string, home string) *BuildRoots {
	b := &BuildRoots{}
	add := func(dir string) error {
		resolved, err := filepath.EvalSymlinks(dir)
		if err != nil {
			return errors.New("a build folder is an existing folder")
		}
		if !slices.Contains(b.roots, resolved) {
			b.roots = append(b.roots, resolved)
		}
		return nil
	}
	if workdir != "" {
		if abs, err := filepath.Abs(workdir); err == nil {
			b.workdir = abs
			if resolved, rerr := filepath.EvalSymlinks(abs); rerr == nil {
				b.workdir = resolved
			}
			problem := CheckBuildRoot(abs, home)
			if problem == nil {
				problem = add(abs)
			}
			if problem != nil {
				b.workdirNote = problem.Error()
			}
		}
	}
	for _, dir := range extra {
		problem := CheckBuildRoot(dir, home)
		if problem == nil {
			problem = add(dir)
		}
		if problem != nil {
			b.unused = append(b.unused, "--build-root "+dir+" ("+problem.Error()+")")
		}
	}
	return b
}

// CheckBuildRoot says whether dir may be a build root: an absolute path to an existing folder (after links are followed),
// not /, not the home folder (home, from Home) or a folder that holds it, and with no component on the deny-list, as named or
// as resolved. With no home known no folder may be one. Its error names the rule and never the folder, so the caller may add
// the folder to it.
func CheckBuildRoot(dir, home string) error {
	if !filepath.IsAbs(home) {
		return errors.New("your home folder is unknown (HOME is not set), so no folder can be checked to be outside it")
	}
	if !filepath.IsAbs(dir) {
		return errors.New("a build folder is named by its absolute path")
	}
	clean := filepath.Clean(dir)
	resolved, err := filepath.EvalSymlinks(clean)
	if err != nil {
		return errors.New("a build folder is an existing folder")
	}
	if info, statErr := os.Stat(resolved); statErr != nil || !info.IsDir() {
		return errors.New("a build folder is an existing folder")
	}
	if clean == "/" || resolved == "/" {
		return errors.New("a build folder cannot be / (the whole machine)")
	}
	homes := []string{filepath.Clean(home)}
	if resolvedHome, homeErr := filepath.EvalSymlinks(home); homeErr == nil {
		homes = append(homes, resolvedHome)
	}
	for _, h := range homes {
		if within(clean, h) || within(resolved, h) {
			return errors.New("a build folder cannot be your home folder or a folder that holds it")
		}
	}
	for _, p := range []string{clean, resolved} {
		if d, found := deniedIn(p, false); found {
			return fmt.Errorf("a build folder cannot go through a %s (%s)", d.kind, d.name)
		}
	}
	return nil
}

// within says whether p is root or inside it.
func within(root, p string) bool {
	return p == root || root == "/" || strings.HasPrefix(p, root+string(filepath.Separator))
}

// rootOf is the root a resolved path is inside.
func (b *BuildRoots) rootOf(resolved string) (string, bool) {
	for _, root := range b.roots {
		if within(root, resolved) {
			return root, true
		}
	}
	return "", false
}

// missingInside says, of an absolute path that does not resolve, whether the part of it that is there is inside a root. The path
// is followed one name at a time as the system follows it, links included, up to the first name that is not there. Only a
// walk that stays inside the roots from the moment it enters one answers yes, so a link in a root that leads out (a cloned
// repo's out -> /) makes a missing build and an existing one beyond it the same "outside": no answer tells what exists
// outside the roots. A walk through more than maxLinkHops links, or one that finds the whole path there after all, is outside.
func (b *BuildRoots) missingInside(clean string) bool {
	current, pending := "/", strings.Split(clean, "/")
	hops, entered := 0, false
	for len(pending) > 0 {
		part := pending[0]
		pending = pending[1:]
		switch part {
		case "", ".":
			continue
		case "..":
			current = filepath.Dir(current)
		default:
			next := filepath.Join(current, part)
			info, err := os.Lstat(next)
			if err != nil {
				return entered
			}
			if info.Mode()&fs.ModeSymlink != 0 {
				target, linkErr := os.Readlink(next)
				if hops++; linkErr != nil || hops > maxLinkHops {
					return false
				}
				if filepath.IsAbs(target) {
					current = "/"
				}
				pending = append(strings.Split(target, "/"), pending...)
				continue
			}
			current = next
		}
		if _, inside := b.rootOf(current); inside {
			entered = true
		} else if entered {
			return false
		}
	}
	return false
}

// where is the part of a path refusal that says where builds may be and how the person opens another folder. It names the
// roots only, never the working folder when it is not one.
func (b *BuildRoots) where() string {
	text := "No folder of this machine is open to app add."
	if len(b.roots) > 0 {
		text = "app add reads builds only inside: " + strings.Join(b.roots, ", ") + "."
	}
	if len(b.unused) > 0 {
		text += " Not used: " + strings.Join(b.unused, "; ") + "."
	}
	if b.workdirNote != "" {
		text += " The agent's working folder is not one: " + b.workdirNote + "."
	}
	return text + " To open a folder to it, run `frostline mcp install --build-root DIR` in your terminal, then restart the agent."
}

func (b *BuildRoots) refusePath(rule string) *Refusal {
	return &Refusal{Message: "app add refused: " + rule + ". " + b.where(), Next: buildRootNext}
}

// buildKind is what a build path names.
type buildKind int

const (
	bundleBuild buildKind = iota + 1
	zipBuild
	tarGzBuild
)

// resolve checks the build path of an add (rule 1) and answers it resolved, before any byte of the build is read. The refusal
// names the rule, never the resolved target, and never a path outside the roots.
func (b *BuildRoots) resolve(given string) (string, buildKind, *Refusal) {
	if given == "" || strings.ContainsRune(given, 0) || len(given) > 4096 {
		return "", 0, refuse("search", "path is the build to add: a .app folder, a .zip or a .tar.gz, relative to the agent's working folder or absolute")
	}
	if len(b.roots) == 0 {
		return "", 0, b.refusePath("there is no build folder to add from")
	}
	joined := given
	if !filepath.IsAbs(given) {
		if b.workdir == "" {
			return "", 0, b.refusePath("a relative path needs the agent's working folder, which is unknown; give an absolute path")
		}
		joined = filepath.Join(b.workdir, given)
	}
	clean := filepath.Clean(joined)
	for _, p := range []string{given, clean} {
		if d, found := deniedIn(p, false); found {
			return "", 0, b.refusePath(fmt.Sprintf("a build path cannot go through a %s (%s)", d.kind, d.name))
		}
	}
	resolved, err := filepath.EvalSymlinks(clean)
	if err != nil {
		if b.missingInside(clean) {
			return "", 0, b.refusePath("nothing is there: path names no file or folder")
		}
		return "", 0, b.refusePath("the build is outside the build folders")
	}
	root, inside := b.rootOf(resolved)
	if !inside {
		return "", 0, b.refusePath("the build is outside the build folders")
	}
	if rel, relErr := filepath.Rel(root, resolved); relErr == nil {
		if d, found := deniedIn(rel, false); found {
			return "", 0, b.refusePath(fmt.Sprintf("a build path cannot go through a %s (%s)", d.kind, d.name))
		}
	}
	info, err := os.Lstat(resolved)
	if err != nil {
		return "", 0, b.refusePath("nothing is there: path names no file or folder")
	}
	switch {
	case strings.HasSuffix(resolved, ".app") && info.IsDir():
		return resolved, bundleBuild, nil
	case strings.HasSuffix(resolved, ".zip") && info.Mode().IsRegular():
		return resolved, zipBuild, nil
	case strings.HasSuffix(resolved, ".tar.gz") && info.Mode().IsRegular():
		return resolved, tarGzBuild, nil
	}
	return "", 0, b.refusePath("a build is a .app folder, or a .zip or .tar.gz file")
}

// addArgv checks an app tool call and builds the front's command line for it (after the context word), with every rule run:
// the path, then the whole of the build.
func (b *BuildRoots) addArgv(ctx context.Context, args map[string]any) ([]string, *Refusal) {
	if action, _ := args["action"].(string); action != "add" {
		return nil, refuse("search", `app action is add`)
	}
	for key := range args {
		if key != "action" && key != "path" && key != "name" {
			return nil, refuse("search", "app add takes only path and name, not %q", clip(key, 64))
		}
	}
	given, present, r := text(args, "path")
	if r != nil {
		return nil, r
	}
	if !present {
		return nil, refuse("search", "path is the build to add: a .app folder, a .zip or a .tar.gz, relative to the agent's working folder or absolute")
	}
	name, named, r := text(args, "name")
	if r != nil {
		return nil, r
	}
	if named {
		if problem := lifecycle.AppNameError(name); problem != "" {
			return nil, refuse("frostline app add --help", "name: %s", problem)
		}
		if strings.HasPrefix(name, "-") {
			return nil, refuse("frostline app add --help", "name cannot start with -")
		}
	}
	resolved, kind, refusal := b.resolve(given)
	if refusal != nil {
		return nil, refusal
	}
	switch kind {
	case bundleBuild:
		refusal = checkBundle(ctx, resolved)
	case zipBuild, tarGzBuild:
		refusal = checkArchive(ctx, resolved, kind)
	}
	if refusal != nil {
		return nil, refusal
	}
	argv := []string{"app", "add", resolved}
	if named {
		argv = append(argv, "--name", name)
	}
	return append(argv, "--json"), nil
}

// callApp runs one app tool call. It needs no device: it runs before the box has named the session's one. Code Mode off is not
// gated here: the switch is read only on the box, by `frostline run`.
func (r *Runner) callApp(ctx context.Context, args map[string]any) *codemode.Record {
	capped := func() *codemode.Record {
		return failure("usage", fmt.Sprintf("this session has added %d builds, the most one agent session may; add more from your terminal", maxAdds),
			"frostline app add PATH   (in your terminal)")
	}
	r.mu.Lock()
	full := r.adds >= maxAdds
	r.mu.Unlock()
	if full {
		return capped()
	}
	roots := r.roots
	if roots == nil {
		roots = &BuildRoots{} // no roots: every path is refused
	}
	argv, refusal := roots.addArgv(ctx, args)
	if refusal != nil {
		return failure("usage", refusal.Message, refusal.Next)
	}
	r.mu.Lock()
	if r.ending {
		r.mu.Unlock()
		return failure("cli", "this session has ended; app ran nothing", "")
	}
	if r.adds >= maxAdds {
		r.mu.Unlock()
		return capped()
	}
	r.adds++
	r.calls.Add(1)
	life := r.lifeLocked()
	r.mu.Unlock()
	defer r.calls.Done()
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	defer context.AfterFunc(life, cancel)() //nolint:contextcheck // the session's own lifetime, as Call
	return addReply(r.run(ctx, "", argv))
}

// addReplyFields are what an add's answer keeps (service/verbs/lifecycle/add.go row and kept): the app, and whether the build
// was kept as it is (unchanged) or older copies replaced. The registry path and everything else stay out.
var addReplyFields = []string{"ok", "name", "display", "bundle_id", "version", "unchanged", "older_copies"}

// addReply is the agent's view of what the front answered: a small whitelist on success with the launch as next, and on failure
// the box's or the upload's own refusal.
func addReply(answer *codemode.Record) *codemode.Record {
	out := codemode.NewObject()
	if !answer.IsTrue("ok") {
		out.SetBool("ok", false)
		for _, key := range []string{"error", "message", "next"} {
			if answer.Has(key) {
				out.SetRecord(key, answer.Get(key))
			}
		}
		return out
	}
	for _, key := range addReplyFields {
		if answer.Has(key) {
			out.SetRecord(key, answer.Get(key))
		}
	}
	if name := answer.Text("name"); name != "" {
		quoted, _ := json.Marshal(name)
		out.SetString("next", "d.up("+string(quoted)+")")
	}
	return out
}

// entryKind is what a name in a build tree is.
type entryKind int

const (
	fileEntry entryKind = iota + 1
	dirEntry
	linkEntry
)

// buildTree is a build's entries by slash-separated name below its top, and its links' targets.
type buildTree struct {
	kinds map[string]entryKind
	links map[string]string
}

func newBuildTree() *buildTree {
	return &buildTree{kinds: map[string]entryKind{}, links: map[string]string{}}
}

var (
	errLinkEscapes = errors.New("leads outside the build")
	errLinkDangles = errors.New("points at nothing in the build")
	errLinkLoops   = fmt.Errorf("goes through more than %d links", maxLinkHops)
)

// resolveLink follows the link at name inside the tree, as the system would once the tree is unpacked, without touching any
// file: relative targets only, one component at a time, through the links of the tree, `..` past the top is an escape. A
// per-link check misses compositions (x/y/l2 -> ../l1/.. with x/l1 -> ..); this follows the whole path.
func (t *buildTree) resolveLink(name string) error {
	var current []string
	if dir := path.Dir(name); dir != "." {
		current = strings.Split(dir, "/")
	}
	target := t.links[name]
	if target == "" || path.IsAbs(target) {
		return errLinkEscapes
	}
	pending := strings.Split(target, "/")
	hops := 1
	for len(pending) > 0 {
		part := pending[0]
		pending = pending[1:]
		switch part {
		case "", ".":
			continue
		case "..":
			if len(current) == 0 {
				return errLinkEscapes
			}
			current = current[:len(current)-1]
			continue
		}
		at := strings.Join(append(slices.Clone(current), part), "/")
		switch t.kinds[at] {
		case linkEntry:
			hops++
			if hops > maxLinkHops {
				return errLinkLoops
			}
			next := t.links[at]
			if next == "" || path.IsAbs(next) {
				return errLinkEscapes
			}
			pending = append(strings.Split(next, "/"), pending...)
		case dirEntry:
			current = append(current, part)
		case fileEntry:
			if len(pending) > 0 {
				return errLinkDangles // a file is not a folder: file/x, file/. and file/ name nothing
			}
			current = append(current, part)
		default:
			return errLinkDangles
		}
	}
	return nil
}

// checkLinks follows every link of the tree; what refuses names the link, never its target.
func (t *buildTree) checkLinks(what string) *Refusal {
	names := make([]string, 0, len(t.links))
	for name := range t.links {
		names = append(names, name)
	}
	slices.Sort(names)
	for _, name := range names {
		if err := t.resolveLink(name); err != nil {
			return refuse(copyNext, "app add refused: the %s's link %q %v; every link of a build stays inside it and names an entry of it", what, clip(name, 200), err)
		}
	}
	return nil
}

// checkBundle walks a whole .app folder (rule 2) without following any link out of it: every entry a regular file with one
// link, a folder, or a link that stays inside and exists, none through a denied folder name, within callerio's caps.
func checkBundle(ctx context.Context, bundle string) *Refusal {
	root, err := os.OpenRoot(bundle)
	if err != nil {
		return refuse("search", "app add refused: the .app folder cannot be opened")
	}
	defer func() { _ = root.Close() }()
	tree := newBuildTree()
	count, total := 0, int64(0)
	var refusal *Refusal
	walkErr := fs.WalkDir(root.FS(), ".", func(name string, entry fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		if err := ctx.Err(); err != nil {
			return err
		}
		if name == "." {
			return nil
		}
		count++
		if count > treeLimits.entries {
			refusal = refuse("search", "app add refused: the bundle has more than %d entries", treeLimits.entries)
			return fs.SkipAll
		}
		if strings.Count(name, "/")+1 > treeLimits.depth {
			refusal = refuse("search", "app add refused: the bundle is deeper than %d folders", treeLimits.depth)
			return fs.SkipAll
		}
		shown := clip(name, 200)
		if d, found := deniedIn(name, true); found {
			refusal = refuse("search", "app add refused: the bundle holds a %s (%s at %q); a build holds no project or credential folders", d.kind, d.name, shown)
			return fs.SkipAll
		}
		switch kind := entry.Type(); {
		case kind&fs.ModeSymlink != 0:
			target, linkErr := root.Readlink(name)
			if linkErr != nil {
				return linkErr
			}
			tree.kinds[name], tree.links[name] = linkEntry, target
		case kind.IsDir():
			tree.kinds[name] = dirEntry
		case kind.IsRegular():
			info, infoErr := entry.Info()
			if infoErr != nil {
				return infoErr
			}
			if !info.Mode().IsRegular() {
				refusal = refuse("search", "app add refused: the bundle entry %q changed while it was read", shown)
				return fs.SkipAll
			}
			if st, ok := info.Sys().(*syscall.Stat_t); ok && uint64(st.Nlink) > 1 { //nolint:unconvert // Nlink is uint16 on darwin
				refusal = refuse(copyNext, "app add refused: the bundle file %q has other hard links, so another of your files would travel as part of the build; copy the build (ditto or cp -R) and add the copy", shown)
				return fs.SkipAll
			}
			total += info.Size()
			if total > treeLimits.bytes {
				refusal = refuse("search", "app add refused: the bundle holds more than %d bytes", treeLimits.bytes)
				return fs.SkipAll
			}
			tree.kinds[name] = fileEntry
		default:
			refusal = refuse("search", "app add refused: the bundle entry %q is a fifo, socket or device; a build holds only files, folders and links", shown)
			return fs.SkipAll
		}
		return nil
	})
	if refusal != nil {
		return refusal
	}
	if walkErr != nil {
		return refuse("search", "app add refused: the bundle could not be read whole (%s)", errText(walkErr))
	}
	return tree.checkLinks("bundle")
}

// errText is an error without the paths the system put in it.
func errText(err error) string {
	var pathErr *fs.PathError
	if errors.As(err, &pathErr) {
		return pathErr.Op + ": " + pathErr.Err.Error()
	}
	if errors.Is(err, context.Canceled) || errors.Is(err, context.DeadlineExceeded) {
		return "the call ended"
	}
	return "unreadable"
}

// archiveEntry is one entry of an archive as scanned.
type archiveEntry struct {
	name, target string
	kind         entryKind
}

// archiveName checks an entry name (rule 3) and answers it cleaned, without the slash that marks a folder.
func archiveName(raw string) (string, string) {
	switch {
	case strings.ContainsRune(raw, 0):
		return "", "a name with a NUL"
	case strings.Contains(raw, `\`):
		return "", "a name with a backslash"
	case strings.HasPrefix(raw, "/"):
		return "", "an absolute name"
	}
	trimmed := strings.TrimSuffix(raw, "/")
	if slices.Contains(strings.Split(trimmed, "/"), "..") {
		return "", "a name with a .. component"
	}
	if trimmed == "" || !filepath.IsLocal(trimmed) {
		return "", "a name that is not inside the archive"
	}
	clean := path.Clean(trimmed)
	if clean == "." {
		return "", "a name that is not inside the archive"
	}
	return clean, ""
}

// checkArchive scans a .zip or .tar.gz build (rule 3) before it is sent: every name inside it, no duplicate, nothing below a
// link, only files, folders and links that resolve inside the archive's own tree, within callerio's caps. The scan opens the
// file as the upload does (callerio.OpenFile: a regular file, no link followed) and refuses one with other hard links.
func checkArchive(ctx context.Context, archive string, kind buildKind) *Refusal {
	file, err := callerio.OpenFile(ctx, archive)
	if err != nil {
		return refuse("search", "app add refused: the archive cannot be opened as a regular file")
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil {
		return refuse("search", "app add refused: the archive cannot be read")
	}
	if st, ok := info.Sys().(*syscall.Stat_t); ok && uint64(st.Nlink) > 1 { //nolint:unconvert // Nlink is uint16 on darwin
		return refuse(copyNext, "app add refused: the archive has other hard links, so it may be another of your files; copy it (cp) and add the copy")
	}
	var entries []archiveEntry
	var refusal *Refusal
	if kind == zipBuild {
		entries, refusal = scanZip(ctx, file, info.Size())
	} else {
		entries, refusal = scanTarGz(ctx, file)
	}
	if refusal != nil {
		return refusal
	}
	return archiveTree(entries)
}

func archiveRefusal(index int, problem string) *Refusal {
	return refuse("search", "app add refused: entry %d of the archive is %s; pack the build again (ditto -c -k --keepParent MyApp.app MyApp.zip)", index, problem)
}

// countEntry applies the entry and byte caps to the entry at index.
func countEntry(index int, total *int64, size int64) *Refusal {
	if index > treeLimits.entries {
		return refuse("search", "app add refused: the archive has more than %d entries", treeLimits.entries)
	}
	if size < 0 || size > treeLimits.bytes-*total {
		return refuse("search", "app add refused: the archive unpacks to more than %d bytes", treeLimits.bytes)
	}
	*total += size
	return nil
}

func scanZip(ctx context.Context, file io.ReaderAt, size int64) ([]archiveEntry, *Refusal) {
	reader, err := zip.NewReader(file, size)
	if err != nil {
		return nil, refuse("search", "app add refused: the file cannot be read as a zip archive")
	}
	entries := make([]archiveEntry, 0, len(reader.File))
	total := int64(0)
	for i, f := range reader.File {
		if ctx.Err() != nil {
			return nil, refuse("", "app add refused: the call ended")
		}
		index := i + 1
		if treeLimits.bytes < 0 || f.UncompressedSize64 > uint64(treeLimits.bytes) {
			return nil, refuse("search", "app add refused: the archive unpacks to more than %d bytes", treeLimits.bytes)
		}
		if r := countEntry(index, &total, int64(f.UncompressedSize64)); r != nil { //nolint:gosec // bounded just above
			return nil, r
		}
		name, problem := archiveName(f.Name)
		if problem != "" {
			return nil, archiveRefusal(index, problem)
		}
		mode := f.Mode()
		entry := archiveEntry{name: name}
		switch {
		case mode&fs.ModeSymlink != 0:
			if strings.HasSuffix(f.Name, "/") || f.UncompressedSize64 > maxLinkTarget {
				return nil, archiveRefusal(index, "a link the build cannot hold")
			}
			target, readErr := zipLinkTarget(f)
			if readErr != nil {
				return nil, archiveRefusal(index, "a link that cannot be read")
			}
			entry.kind, entry.target = linkEntry, target
		case mode.IsDir():
			entry.kind = dirEntry
		case mode.IsRegular() && !strings.HasSuffix(f.Name, "/"):
			entry.kind = fileEntry
		default:
			return nil, archiveRefusal(index, "a fifo, socket, device or other entry that is not a file, folder or link")
		}
		entries = append(entries, entry)
	}
	return entries, nil
}

func zipLinkTarget(f *zip.File) (string, error) {
	opened, err := f.Open()
	if err != nil {
		return "", err
	}
	defer func() { _ = opened.Close() }()
	data, err := io.ReadAll(io.LimitReader(opened, maxLinkTarget+1))
	if err != nil {
		return "", err
	}
	if len(data) > maxLinkTarget {
		return "", errors.New("link target too long")
	}
	return string(data), nil
}

func scanTarGz(ctx context.Context, file io.Reader) ([]archiveEntry, *Refusal) {
	stream, err := gzip.NewReader(file)
	if err != nil {
		return nil, refuse("search", "app add refused: the file cannot be read as a .tar.gz archive")
	}
	defer func() { _ = stream.Close() }()
	reader := tar.NewReader(stream)
	var entries []archiveEntry
	total := int64(0)
	for index := 1; ; index++ {
		if ctx.Err() != nil {
			return nil, refuse("", "app add refused: the call ended")
		}
		header, nextErr := reader.Next()
		if errors.Is(nextErr, io.EOF) {
			return entries, nil
		}
		if nextErr != nil {
			return nil, refuse("search", "app add refused: the file cannot be read as a .tar.gz archive")
		}
		if r := countEntry(index, &total, header.Size); r != nil {
			return nil, r
		}
		name, problem := archiveName(header.Name)
		if problem != "" {
			return nil, archiveRefusal(index, problem)
		}
		entry := archiveEntry{name: name}
		switch header.Typeflag {
		case tar.TypeReg:
			if strings.HasSuffix(header.Name, "/") {
				return nil, archiveRefusal(index, "a file named as a folder")
			}
			entry.kind = fileEntry
		case tar.TypeDir:
			entry.kind = dirEntry
		case tar.TypeSymlink:
			if len(header.Linkname) > maxLinkTarget {
				return nil, archiveRefusal(index, "a link the build cannot hold")
			}
			entry.kind, entry.target = linkEntry, header.Linkname
		case tar.TypeLink:
			return nil, archiveRefusal(index, "a hard link")
		case tar.TypeXGlobalHeader:
			continue // the metadata `git archive` puts first, no entry of the build: the box skips it too
		default:
			return nil, archiveRefusal(index, "a fifo, device or other entry that is not a file, folder or link")
		}
		entries = append(entries, entry)
	}
}

// archiveTree builds the tree the entries make, refusing a duplicate name, a name through a denied folder, an entry below a
// link or a file, a tree deeper than the cap, and a link that does not resolve inside it. A folder only implied by the names
// below it is a folder.
func archiveTree(entries []archiveEntry) *Refusal {
	tree := newBuildTree()
	for i, e := range entries {
		if _, dup := tree.kinds[e.name]; dup {
			return archiveRefusal(i+1, "a duplicate name")
		}
		if d, found := deniedIn(e.name, true); found {
			return archiveRefusal(i+1, fmt.Sprintf("in a %s (%s); a build holds no project or credential folders", d.kind, d.name))
		}
		if strings.Count(e.name, "/")+1 > treeLimits.depth {
			return refuse("search", "app add refused: the archive is deeper than %d folders", treeLimits.depth)
		}
		tree.kinds[e.name] = e.kind
		if e.kind == linkEntry {
			tree.links[e.name] = e.target
		}
	}
	for i, e := range entries {
		for dir := path.Dir(e.name); dir != "."; dir = path.Dir(dir) {
			switch tree.kinds[dir] {
			case linkEntry:
				return archiveRefusal(i+1, "below a link")
			case fileEntry:
				return archiveRefusal(i+1, "below a file")
			case dirEntry:
			default:
				tree.kinds[dir] = dirEntry
			}
		}
	}
	return tree.checkLinks("archive")
}

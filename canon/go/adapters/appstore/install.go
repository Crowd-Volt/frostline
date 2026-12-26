//go:build linux

package appstore

import (
	"cmp"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/lifecycle"
	"frostline/internal/apptree"
	"frostline/internal/teambox"
	"frostline/ports"
)

// Store is STATE/apps, the registry of added apps: their trees are folders of State/apps, what is known about each besides its files
// (who added it, the build it came from, its launch recipe) is Book's. A file of an app tree is never written in place: an add files
// a whole new tree by rename, a remove renames the tree out and unlinks it. Copies of one build share files (hard links, shareFiles),
// so a write in place would change every copy.
type Store struct {
	Book ports.AppBook
	// holds are the builds launches wait to copy (NewStore); nil keeps none.
	holds *holds
	State string
	// TeamFile is the team box's membership record and NamespaceRecord the namespace service's record of this account,
	// "" for teamFile and namespaceRecord (a test names others).
	TeamFile, NamespaceRecord string
}

// SharedRefusal refuses `add --shared` on a team box: every account there has a registry of its own, so an app filed as shared
// would be seen by the account that added it and nobody else. A record that cannot be looked at refuses too.
func (s Store) SharedRefusal() *ports.AppError {
	if !s.teamBox() {
		return nil
	}
	return &ports.AppError{Class: "usage",
		What: "--shared is not available on a team box: every member has their own apps, so nobody else would see this one",
		Next: "each member adds the app themselves: frostline app add PATH"}
}

// teamBox is teambox.Is on the store's records (a test's), else the fixed ones.
func (s Store) teamBox() bool {
	record, team := s.NamespaceRecord, s.TeamFile
	if record == "" {
		record = teambox.NamespaceRecord
	}
	if team == "" {
		team = teambox.File
	}
	return teambox.Is(record, team)
}

// staleStaging is how long a staging folder may go untouched before the core, starting, takes it for a dead add's.
const staleStaging = time.Hour

// NewStore opens the registry at state and clears the staging folders a core killed in the middle of an add left behind. The
// sweep is a courtesy: a folder it cannot remove is tried again at the next start, and does not keep the core from starting.
func NewStore(ctx context.Context, state string, book ports.AppBook) Store {
	s := Store{State: state, Book: book, holds: &holds{wanted: map[string]int{}}}
	_ = s.Sweep(staleStaging)
	ctx, cancel := context.WithTimeout(ctx, importTimeout)
	defer cancel()
	logImport(s.ImportLegacy(ctx)) // the files of a kit from before the records
	return s
}

func (s Store) apps() string { return filepath.Join(s.State, "apps") }

// Staged is one caller's app, unpacked and link-checked in a private folder of the service's. It is installed once or
// closed; Close removes everything staged.
type Staged struct {
	work string
	app  string
	// other is the filed build SameBuild compared this one with and found different, "" for none.
	other string
}

// Stem is the staged bundle's name without ".app".
func (st *Staged) Stem() string { return strings.TrimSuffix(filepath.Base(st.app), ".app") }

// Sig is the build's identity as an `add` from its folder would sign it: "tree:" and the digest of the folder's name and rows.
func (st *Staged) Sig() string {
	rows, err := apptree.Rows(os.DirFS(st.app))
	if err != nil {
		return ""
	}
	return lifecycle.SourceTreeSig(filepath.Base(st.app), rows)
}

// Close removes the staging folder and whatever an exchange left in it.
func (st *Staged) Close() error {
	if err := os.RemoveAll(st.work); err != nil {
		return fmt.Errorf("remove the staging folder: %w", err)
	}
	return nil
}

// Stage copies the caller's descriptor once into a private folder (wire.Quarantine: never re-read the caller's file),
// expands it there and finds the app, then runs the link check (frostline_core's core-io staging, unpack_source and
// check_bundle_links) and makes a device build a simulator one (convertDevice). Nothing is installed.
func (s Store) Stage(ctx context.Context, in ports.AppStage) (ports.StagedApp, error) {
	if err := os.MkdirAll(filepath.Join(s.State, "tmp"), 0o755); err != nil { //nolint:gosec // the state's own scratch folder
		return nil, fmt.Errorf("make the staging root: %w", err)
	}
	work, err := os.MkdirTemp(filepath.Join(s.State, "tmp"), scratchPrefix)
	if err != nil {
		return nil, fmt.Errorf("make a staging folder: %w", err)
	}
	st := &Staged{work: work}
	space := &room{grow: in.Grow, shown: in.Shown}
	app, stageErr := s.unpack(ctx, in, work, space)
	if stageErr != nil {
		_ = st.Close()
		return nil, stageErr
	}
	st.app = app
	if linkErr := checkBundleLinks(app); linkErr != nil {
		_ = st.Close()
		return nil, linkErr
	}
	// A device build becomes a simulator build here, before anything compares the staged tree with an installed one
	// (SameBuild, Sig): the registry holds the converted tree, and the conversion gives the same bytes for the same build.
	// What it writes is charged to the same budget as the unpack.
	if deviceErr := convertDevice(app, space); deviceErr != nil {
		_ = st.Close()
		return nil, deviceErr
	}
	return st, nil
}

// Sweep removes the staging folders (STATE/tmp/add-*) that a core killed in the middle of an add left behind, and the apps a
// remove moved out and did not finish deleting (STATE/apps/.removed-*), those not changed for age: an add that is still
// unpacking changes its folder, so only a dead one is old (a removed app keeps its own time: see sweepRemoved). Only real folders are
// considered: a link named like one is left alone, never followed, and neither is anything inside a folder followed out of it.
func (s Store) Sweep(age time.Duration) error {
	return errors.Join(s.sweepStaging(age), s.sweepRemoved(age))
}

func (s Store) sweepStaging(age time.Duration) error {
	tmp := filepath.Join(s.State, "tmp")
	entries, err := os.ReadDir(tmp)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("list the staging folders: %w", err)
	}
	for _, e := range entries {
		if !e.IsDir() || !strings.HasPrefix(e.Name(), scratchPrefix) {
			continue
		}
		if info, infoErr := e.Info(); infoErr != nil || time.Since(info.ModTime()) < age {
			continue
		}
		if rmErr := os.RemoveAll(filepath.Join(tmp, e.Name())); rmErr != nil {
			return fmt.Errorf("remove a stale staging folder: %w", rmErr)
		}
	}
	return nil
}

func (s Store) unpack(ctx context.Context, in ports.AppStage, work string, space *room) (string, error) {
	quarantined, err := os.OpenFile(filepath.Join(work, "input"), os.O_RDWR|os.O_CREATE|os.O_EXCL, 0o600) //nolint:gosec // a fixed name in a private folder
	if err != nil {
		return "", fmt.Errorf("create the private input: %w", err)
	}
	defer func() { _ = quarantined.Close() }()
	size, err := in.Copy(ctxWriter{ctx, quarantined}, lifecycle.AppArchiveBytes+128<<20)
	if err != nil {
		return "", stageFailure()
	}
	dst := filepath.Join(work, "in")
	if mkErr := os.Mkdir(dst, dirMode); mkErr != nil {
		return "", fmt.Errorf("make the unpack folder: %w", mkErr)
	}
	if !in.Tree {
		return unpackFile(quarantined, size, dst, space)
	}
	root := in.Root
	if root == "" || root == "." || root == ".." || strings.ContainsRune(root, '/') || strings.ContainsRune(root, 0) {
		return "", stageFailure()
	}
	if in.Admit != nil {
		entries, countErr := countTree(quarantined, size)
		if countErr != nil {
			return "", stageFailure()
		}
		if admitErr := in.Admit(entries); admitErr != nil {
			return "", fmt.Errorf("make room for the folder: %w", admitErr)
		}
	}
	tree := filepath.Join(dst, root)
	if mkErr := os.Mkdir(tree, dirMode); mkErr != nil {
		return "", fmt.Errorf("make the unpack folder: %w", mkErr)
	}
	if exErr := extractTree(quarantined, size, tree); exErr != nil {
		return "", stageFailure()
	}
	if strings.HasSuffix(root, ".app") {
		if plist, statErr := os.Stat(filepath.Join(tree, "Info.plist")); statErr != nil || !plist.Mode().IsRegular() {
			return "", usage("No .app inside "+in.Shown+".", "It needs an iOS simulator build (a folder ending in .app).", "frostline app add path/to/MyApp.app")
		}
		return tree, nil
	}
	return innerApp(tree, in.Shown)
}

type ctxWriter struct {
	ctx context.Context
	w   io.Writer
}

func (c ctxWriter) Write(p []byte) (int, error) {
	if err := c.ctx.Err(); err != nil {
		return 0, fmt.Errorf("transfer cancelled: %w", err)
	}
	n, err := c.w.Write(p)
	if err != nil {
		return n, fmt.Errorf("write the private input: %w", err)
	}
	return n, nil
}

// Install files the staged app in the registry (frostline_human.add_app with a private staging folder): the name is
// checked, the bundle is checked, and under the install lock the old copy is exchanged out and the new one in with one
// rename, so a reader sees the old app or the new one. Before the lock, every staged file that another app of the folder already
// holds byte for byte becomes a link to it (shareFiles). The source record and the added-by record follow.
func (s Store) Install(staged ports.StagedApp, p *ports.AppPlan) (*ports.AppAdded, error) {
	st, ok := staged.(*Staged)
	if !ok {
		return nil, errors.New("not a staged app of this store")
	}
	alias := st.Stem()
	if p.Alias != nil {
		alias = *p.Alias
	}
	if problem := lifecycle.AppNameError(alias); problem != "" {
		return nil, usage(problem, "", "frostline app add PATH --name ALIAS")
	}
	info, err := checkBuild(st.app)
	if err != nil {
		return nil, err
	}
	start := cmp.Or(p.Start, "frostline up ")
	if p.Source != "" {
		start += lifecycle.ShellQuote(p.Source)
	} else {
		start += "PATH"
	}
	if targetErr := s.checkTarget(st.app, info, p.Runtime, start); targetErr != nil {
		return nil, targetErr
	}
	if sigErr := checkSignatures(st.app); sigErr != nil {
		return nil, sigErr
	}
	rel := lifecycle.NamespacedApp(alias, p.Owner, p.Shared)
	dest := filepath.Join(s.apps(), rel+".app")
	// Before the lock, so that the reads it compares with hold up no launch: what it links is checked by inode, and the registry
	// changes only by renames and unlinks, which leave a compared file what it was or take it away (the link then fails).
	shared := shareFiles(st.app, dest)
	// The lock makes the registry folder, with its final mode (0700), before anything else makes it. A member's folder follows.
	unlock, err := s.lock()
	for range 3 { // a build filed since this launch looked (SameBuild): its very own, filed by another launch, is shared and not filed again
		if err != nil || p.Via != "upload" || buildOf(dest) == st.other {
			break
		}
		unlock() // the comparison reads the whole app: nobody waits for it
		if same := s.SameBuild(rel, st); same != nil {
			return same, nil
		}
		unlock, err = s.lock()
	}
	if err != nil {
		return nil, err
	}
	defer unlock()
	if mkErr := os.MkdirAll(filepath.Dir(dest), dirMode); mkErr != nil {
		return nil, fmt.Errorf("make the registry folder: %w", mkErr)
	}
	if filepath.Dir(dest) != s.apps() { // the registry folder keeps the mode it has (0700 where the lock made it), as stock left it
		_ = os.Chmod(filepath.Dir(dest), dirMode) //nolint:gosec // the umask must not decide a member's folder
	}
	exists := isDir(dest)
	if exists && p.Via == "upload" && s.addedVia(rel) != "upload" {
		return nil, ports.ErrAddedApp // REVIEW-1562-1563-r2 N1: a launch's upload replaces only an earlier upload
	}
	if p.ResourcesOnly && nativeChanged(dest, st.app) {
		return nil, usage("native files changed → build and add", "", "frostline app add PATH")
	}
	if exists {
		replaced := buildOf(dest)
		if exErr := exchange(st.app, dest); exErr != nil {
			return nil, fmt.Errorf("replace the installed app: %w", exErr)
		}
		s.keepHeld(replaced, st.app, dest)
	} else if renErr := os.Rename(st.app, dest); renErr != nil {
		return nil, fmt.Errorf("install the app: %w", renErr)
	}
	if recErr := s.records(dest, p); recErr != nil {
		return nil, recErr
	}
	added := &ports.AppAdded{Info: readInfo(dest), Name: strings.TrimSuffix(filepath.Base(dest), ".app"), Path: dest}
	if added.Info == nil {
		added.Info = info
	}
	if filepath.Dir(dest) != s.apps() {
		added.Owner = filepath.Base(filepath.Dir(dest))
		added.Name = added.Owner + "/" + added.Name
	}
	added.Bytes, added.Shared = treeBytes(dest), shared
	added.Build = buildOf(dest)
	if p.Via == "upload" {
		added.Release = s.hold(added.Build, dest)
	}
	return added, nil
}

// buildOf names the build filed at dest, for a launch that copies it later: its folder's inode and change time, which the kernel
// sets and no archive can carry. A filed tree is never written, only replaced whole, so another build has another name, and one
// stat tells it, however large the app. The runtime works out the same name when it copies (frostline_appstage.filed_tree).
func buildOf(dest string) string {
	var st unix.Stat_t
	if unix.Stat(dest, &st) != nil {
		return ""
	}
	return buildName(&st)
}

func buildName(st *unix.Stat_t) string { return fmt.Sprintf("%x-%x", st.Ino, st.Ctim.Nano()) }

// importTimeout bounds the import of an older kit's files when the core starts.
const importTimeout = 30 * time.Second

// recordTimeout bounds one read or write of the registry's records (a busy database answers within its own busy timeout).
const recordTimeout = 10 * time.Second

func recordContext() (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.Background(), recordTimeout)
}

// entryOf is the registry entry of the app at dest ("NAME" or "OWNER/NAME"), as the records name it.
func (s Store) entryOf(dest string) string {
	rel, err := filepath.Rel(s.apps(), dest)
	if err != nil {
		return ""
	}
	return strings.TrimSuffix(filepath.ToSlash(rel), ".app")
}

// records files what `add` knows of the app just installed at dest: for a shared app who added it, and the build it was copied
// from. Nothing is kept beside the app's tree.
func (s Store) records(dest string, p *ports.AppPlan) error {
	var source []byte
	if p.Sig != "" {
		rows, err := apptree.Rows(os.DirFS(dest))
		if err != nil {
			return usage(err.Error(), "", "")
		}
		doc := map[string]any{"sig": p.Sig, "copy": lifecycle.TreeDigest(rows), "at": time.Now().Unix()}
		if p.Via != "" {
			doc["via"] = p.Via
		}
		if source, err = json.Marshal(doc); err != nil {
			return fmt.Errorf("encode a record: %w", err)
		}
	}
	var by *string
	if filepath.Dir(dest) == s.apps() && p.AddedBy != "" { // only a shared app has an adder: an account's own is under its folder
		by = &p.AddedBy
	}
	ctx, cancel := recordContext()
	defer cancel()
	if err := s.Book.PutAppAdded(ctx, s.entryOf(dest), by, source); err != nil {
		return fmt.Errorf("record the app: %w", err)
	}
	return nil
}

func isDir(p string) bool {
	st, err := os.Stat(p)
	if err != nil {
		return false
	}
	return st.IsDir()
}

// lock takes the registry's install lock exclusively (frostline_human.app_install_lock): one file under the registry, the
// service's own, never group- or world-writable.
func (s Store) lock() (func(), error) { return s.lockAs(unix.LOCK_EX) }

func (s Store) lockAs(how int) (func(), error) {
	if err := os.MkdirAll(s.apps(), 0o700); err != nil {
		return nil, fmt.Errorf("make the registry: %w", err)
	}
	fd, err := unix.Open(filepath.Join(s.apps(), ".app-install.lock"), unix.O_CREAT|unix.O_RDWR|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return nil, fmt.Errorf("open the install lock: %w", err)
	}
	var stat unix.Stat_t
	if err := unix.Fstat(fd, &stat); err != nil || stat.Mode&unix.S_IFMT != unix.S_IFREG || int(stat.Uid) != os.Geteuid() || stat.Mode&0o022 != 0 { //nolint:gosec // a uid
		_ = unix.Close(fd)
		return nil, errors.New("invalid app install lock")
	}
	if err := unix.Flock(fd, how); err != nil {
		_ = unix.Close(fd)
		return nil, fmt.Errorf("take the install lock: %w", err)
	}
	return func() { _ = unix.Close(fd) }, nil
}

// exchange swaps staged and installed in one step (renameat2 RENAME_EXCHANGE): staged then holds the old app, to be
// removed with the staging folder.
func exchange(staged, installed string) error {
	if err := unix.Renameat2(unix.AT_FDCWD, staged, unix.AT_FDCWD, installed, unix.RENAME_EXCHANGE); err != nil {
		return fmt.Errorf("exchange %s: %w", filepath.Base(installed), err)
	}
	return nil
}

// installed is the ownership view of the registry app at dest (frostline_users.app_owner): its namespace folder, else
// the account recorded as having added it.
func (s Store) installed(dest string) lifecycle.InstalledApp {
	app := lifecycle.InstalledApp{Stem: strings.TrimSuffix(filepath.Base(dest), ".app")}
	rel, err := filepath.Rel(s.apps(), dest)
	if err != nil {
		return app
	}
	if parts := strings.Split(rel, string(filepath.Separator)); len(parts) == 2 {
		app.Owner, app.Namespaced = parts[0], true
		return app
	}
	ctx, cancel := recordContext()
	defer cancel()
	if rec, found, err := s.Book.AppRecord(ctx, s.entryOf(dest)); err == nil && found && rec.AddedBy != nil {
		app.Owner = *rec.AddedBy
	}
	return app
}

// Existing is the app filed as rel ("NAME" or "OWNER/NAME"), when there is one.
func (s Store) Existing(rel string) (lifecycle.InstalledApp, bool) {
	dest := filepath.Join(s.apps(), rel+".app")
	if !isDir(dest) {
		return lifecycle.InstalledApp{}, false
	}
	return s.installed(dest), true
}

// Kept is frostline_human.added_unchanged: the app filed as rel when it was added from a build with this signature and
// its copy is untouched since, else nil. A kept app is not copied again.
func (s Store) Kept(rel, sig string) *lifecycle.AppInfo {
	if sig == "" || rel == "" {
		return nil
	}
	dest := filepath.Join(s.apps(), rel+".app")
	raw := s.source(rel)
	if raw == nil {
		return nil
	}
	var rec struct {
		Sig  string `json:"sig"`
		Copy string `json:"copy"`
	}
	if json.Unmarshal(raw, &rec) != nil || rec.Sig != sig {
		return nil
	}
	if !isDir(dest) {
		return nil
	}
	rows, err := apptree.Rows(os.DirFS(dest))
	if err != nil || lifecycle.TreeDigest(rows) != rec.Copy {
		return nil
	}
	return readInfo(dest)
}

// addedVia is frostline_human.added_via: how the app filed as rel arrived, from its source record.
func (s Store) addedVia(rel string) string {
	raw := s.source(rel)
	if raw == nil {
		return ""
	}
	var rec struct {
		Via string `json:"via"`
	}
	if json.Unmarshal(raw, &rec) != nil {
		return ""
	}
	return rec.Via
}

// source is the stored build identity of the app filed as rel, nil when it has none or the store cannot say.
func (s Store) source(rel string) []byte {
	ctx, cancel := recordContext()
	defer cancel()
	rec, found, err := s.Book.AppRecord(ctx, rel)
	if err != nil || !found {
		return nil
	}
	return rec.Source
}

// MarkAdded is frostline_human.mark_added: an `add` of the same bytes drops the upload mark of the app filed as rel.
func (s Store) MarkAdded(rel string) {
	raw := s.source(rel)
	if raw == nil {
		return
	}
	var rec map[string]any
	if json.Unmarshal(raw, &rec) != nil {
		return
	}
	if _, marked := rec["via"]; !marked {
		return
	}
	delete(rec, "via")
	doc, err := json.Marshal(rec)
	if err != nil {
		return
	}
	ctx, cancel := recordContext()
	defer cancel()
	_ = s.Book.PutAppSource(ctx, rel, doc)
}

// Path is where the app filed as rel lives.
func (s Store) Path(rel string) string { return filepath.Join(s.apps(), rel+".app") }

func treeBytes(root string) int64 {
	var total int64
	_ = filepath.WalkDir(root, func(_ string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() || d.Type()&fs.ModeSymlink != 0 {
			return nil //nolint:nilerr // an unreadable entry adds nothing
		}
		if info, infoErr := d.Info(); infoErr == nil && info.Mode().IsRegular() {
			total += info.Size()
		}
		return nil
	})
	return total
}

// nativeChanged reports whether a resources-only update changes a native file.
func nativeChanged(installed, staged string) bool {
	if !isDir(installed) {
		return true
	}
	a, b := nativeFiles(installed), nativeFiles(staged)
	if len(a) != len(b) {
		return true
	}
	for k, v := range a {
		if b[k] != v {
			return true
		}
	}
	return false
}

func machoMagic(prefix string) bool {
	switch prefix {
	case "feedface", "feedfacf", "cefaedfe", "cffaedfe", "cafebabe", "bebafeca", "cafebabf", "bfbafeca":
		return true
	}
	return false
}

// nativeFiles fingerprints native executables and signing metadata.
func nativeFiles(app string) map[string]string {
	files := map[string]string{}
	_ = filepath.WalkDir(app, func(p string, d fs.DirEntry, err error) error {
		if err != nil || p == app {
			return nil //nolint:nilerr // an unreadable entry is left out
		}
		rel, _ := filepath.Rel(app, p)
		protected := false
		for _, part := range strings.Split(rel, string(filepath.Separator)) {
			protected = protected || strings.EqualFold(part, "_codesignature")
		}
		base := strings.ToLower(d.Name())
		protected = protected || base == "info.plist" || base == "embedded.mobileprovision"
		switch {
		case d.Type()&fs.ModeSymlink != 0:
			target, _ := os.Readlink(p)
			files[rel] = "link:" + target
		case d.IsDir():
			if protected {
				files[rel] = "directory"
			}
		case d.Type().IsRegular():
			if sum, keep := fingerprint(p, protected); keep {
				files[rel] = sum
			}
		}
		return nil
	})
	return files
}

func fingerprint(p string, protected bool) (string, bool) {
	f, err := os.Open(p) //nolint:gosec // a staged or registry bundle file
	if err != nil {
		return "", false
	}
	defer func() { _ = f.Close() }()
	prefix := make([]byte, 4)
	n, _ := io.ReadFull(f, prefix)
	prefix = prefix[:n]
	if !protected && !machoMagic(hex.EncodeToString(prefix)) {
		return "", false
	}
	sum := sha256.New()
	sum.Write(prefix)
	_, _ = io.Copy(sum, f)
	st, _ := f.Stat()
	exec := uint32(0)
	if st != nil {
		exec = uint32(st.Mode().Perm()) & 0o111
	}
	return fmt.Sprintf("%d:%s", exec, hex.EncodeToString(sum.Sum(nil))), true
}

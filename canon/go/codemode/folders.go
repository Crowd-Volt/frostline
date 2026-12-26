package codemode

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/user"
	"path/filepath"
	"slices"
	"strings"
	"syscall"

	"frostline/domain/nextstep"
)

// An agent's tools read files of the machine it runs on in two places: execute({file}) reads a check file, and the app tool
// uploads a build. Folders is the one rule for both: a path is read only inside the folders the person opened to the agent
// (its working folder when that is fit to be one, and `frostline mcp install --folder DIR`), never through a credential or
// version-control name, and its refusals never tell what exists outside those folders. Each read opens its file below the
// folder's own os.Root, so a link swapped in after the check cannot lead the read out.

// FolderFlag is the `frostline mcp` and `frostline mcp install` flag that opens a folder to the agent.
const FolderFlag = "--folder"

// FoldersEnv carries a session's folders (FoldersOf) to the front's own `frostline app add`, so the upload applies the same rule
// on the files it sends, not only the session before it.
const FoldersEnv = "FROSTLINE_AGENT_FOLDERS"

const maxLinkHops = 40 // links one path may go through (Linux's own limit)

// personOpens is how another folder gets open. It is a person's step: no agent opens a folder to itself or restarts itself.
const personOpens = "only a person opens another folder: frostline mcp install " + FolderFlag + " DIR in a terminal, then a restart of the agent"

// next is the way on after a refused path: what the agent can do in the same session first, then what a person can.
func (f *Folders) next() nextstep.Step {
	if len(f.roots) == 0 {
		return nextstep.Words(personOpens)
	}
	return nextstep.Words("put it under " + f.roots[0] + " and give that path; " + personOpens)
}

// DeniedName is a folder or file name no path an agent's tool reads goes through.
type DeniedName struct{ Name, Kind string }

// Folder says whether the name is a folder kind: inside a build only those are refused.
func (d DeniedName) Folder() bool { return strings.HasSuffix(d.Kind, " folder") }

// deniedNames are the credential and version-control names a path may not go through, at any depth, compared without case
// (macOS folders are case-insensitive). Inside a build (a bundle's entries, an archive's names) only the folder names are
// refused: a build may ship a plain file such as .env (Flutter's flutter_assets/.env, from flutter_dotenv), but a .git or .ssh
// folder in it is a project or home folder handed over whole. A list of names cannot be complete, and it need not be: what
// keeps the person's other files home is that a file is only read inside the folders they named, opened below them, and (for
// a build) walked whole with no link leading out and no hard link in, and that the box installs only a real app. The list
// only stops a folder that is too wide (a project folder that holds its .git, a folder above ~/.config) from handing over the
// obvious secrets in it. Build dot-folders (.build of SwiftPM) and DerivedData are not on it.
var deniedNames = []DeniedName{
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

// DeniedIn is the first component of p on the deny-list; inBuild (p is a name inside a build) counts only the folder names.
func DeniedIn(p string, inBuild bool) (DeniedName, bool) {
	for part := range strings.SplitSeq(filepath.ToSlash(p), "/") {
		for _, d := range deniedNames {
			if strings.EqualFold(part, d.Name) && (!inBuild || d.Folder()) {
				return d, true
			}
		}
	}
	return DeniedName{}, false
}

// Folders are the folders an agent's tools read from. Each is resolved once, when the session starts, and kept resolved, so a
// link changed later moves none; a tool call cannot add one.
type Folders struct {
	workdir     string   // the session's working folder, resolved: a relative path is read from it
	workdirNote string   // why the working folder is not one ("" when it is, or there is none)
	roots       []string // resolved
	unused      []string // the --folder folders that are none now, each with why (a wiped DerivedData, say)
}

// FolderRefusal is a path refused: the rule, where the agent may read, and the way on. It never
// names the path, nor anything outside the folders.
type FolderRefusal struct {
	Message string
	Step    nextstep.Step
	Missing bool // nothing is there, inside a folder: the one refusal that may say so
	Denied  bool // a name in the path is one that no agent reads through (DeniedIn)
}

func (r *FolderRefusal) Error() string { return r.Message }

// Home is the person's home folder: $HOME, else the account's own, so a server started with no HOME still keeps reads out of
// it. It is "" when neither is known, and then no folder is open.
func Home(getenv func(string) string) string {
	if home := getenv("HOME"); home != "" {
		return home
	}
	if account, err := user.Current(); err == nil {
		return account.HomeDir
	}
	return ""
}

// NewFolders is the folders of a session started in workdir, with the folders the person named at install, home being Home.
// A folder that fails CheckFolder is not one: an agent started in the home folder or / gets no default folder, and a --folder
// that is none now is left out and named in the refusals, while the rest of the server starts.
func NewFolders(workdir string, extra []string, home string) *Folders {
	f := &Folders{}
	add := func(dir string) error {
		resolved, err := filepath.EvalSymlinks(dir)
		if err != nil {
			return errors.New("a folder for the agent is an existing folder")
		}
		if !slices.Contains(f.roots, resolved) {
			f.roots = append(f.roots, resolved)
		}
		return nil
	}
	if workdir != "" {
		if abs, err := filepath.Abs(workdir); err == nil {
			f.workdir = abs
			if resolved, rerr := filepath.EvalSymlinks(abs); rerr == nil {
				f.workdir = resolved
			}
			problem := CheckFolder(abs, home)
			if problem == nil {
				problem = add(abs)
			}
			if problem != nil {
				f.workdirNote = problem.Error()
			}
		}
	}
	for _, dir := range extra {
		problem := CheckFolder(dir, home)
		if problem == nil {
			problem = add(dir)
		}
		if problem != nil {
			f.unused = append(f.unused, FolderFlag+" "+dir+" ("+problem.Error()+")")
		}
	}
	return f
}

// CheckFolder says whether dir may be opened to an agent: an absolute path to an existing folder (after links are followed),
// not /, not the home folder (home, from Home) or a folder that holds it, and with no component on the deny-list, as named
// or as resolved. With no home known no folder may be one. Its error names the rule and never the folder, so the caller may
// add the folder to it.
func CheckFolder(dir, home string) error {
	if !filepath.IsAbs(home) {
		return errors.New("your home folder is unknown (HOME is not set), so no folder can be checked to be outside it")
	}
	if !filepath.IsAbs(dir) {
		return errors.New("a folder for the agent is named by its absolute path")
	}
	clean := filepath.Clean(dir)
	resolved, err := filepath.EvalSymlinks(clean)
	if err != nil {
		return errors.New("a folder for the agent is an existing folder")
	}
	if info, statErr := os.Stat(resolved); statErr != nil || !info.IsDir() {
		return errors.New("a folder for the agent is an existing folder")
	}
	if clean == "/" || resolved == "/" {
		return errors.New("a folder for the agent cannot be / (the whole machine)")
	}
	homes := []string{filepath.Clean(home)}
	if resolvedHome, homeErr := filepath.EvalSymlinks(home); homeErr == nil {
		homes = append(homes, resolvedHome)
	}
	for _, h := range homes {
		if within(clean, h) || within(resolved, h) {
			return errors.New("a folder for the agent cannot be your home folder or a folder that holds it")
		}
	}
	for _, p := range []string{clean, resolved} {
		if d, found := DeniedIn(p, false); found {
			return fmt.Errorf("a folder for the agent cannot go through a %s (%s)", d.Kind, d.Name)
		}
	}
	return nil
}

// within says whether p is root or inside it.
func within(root, p string) bool {
	return p == root || root == "/" || strings.HasPrefix(p, root+string(filepath.Separator))
}

// rootOf is the folder a resolved path is inside.
func (f *Folders) rootOf(resolved string) (string, bool) {
	for _, root := range f.roots {
		if within(root, resolved) {
			return root, true
		}
	}
	return "", false
}

// where is the part of a refusal that says where the agent reads. It names the folders only, never the working folder when it is not one.
func (f *Folders) where() string {
	text := "No folder of this machine is open to this agent."
	if len(f.roots) > 0 {
		text = "This agent reads files of this machine only inside: " + strings.Join(f.roots, ", ") + "."
	}
	if len(f.unused) > 0 {
		text += " Not used: " + strings.Join(f.unused, "; ") + "."
	}
	if f.workdirNote != "" {
		text += " The agent's working folder is not one: " + f.workdirNote + "."
	}
	return text
}

// Refuse is a refusal of rule, with where the agent may read.
func (f *Folders) Refuse(rule string) *FolderRefusal {
	return &FolderRefusal{Message: rule + ". " + f.where(), Step: f.next()}
}

// refuseName refuses a path for a name in it (DeniedIn). Such a file is not to be read from another place either, so no step moves it.
func (f *Folders) refuseName(d DeniedName) *FolderRefusal {
	return &FolderRefusal{Denied: true, Message: fmt.Sprintf("a path cannot go through a %s (%s)", d.Kind, d.Name) + ". " + f.where(),
		Step: nextstep.Words("name a file that lies in no such folder and has no such name: these are never read for an agent")}
}

// Resolve (of nil too: no folder open) checks a path a tool was given (relative to the working folder, or absolute; "" never) and answers it resolved, with
// the folder it is in, before any byte of it is read. The refusal names the rule, never the path or what it resolves to.
func (f *Folders) Resolve(given string) (resolved, root string, refusal *FolderRefusal) {
	if f == nil {
		f = &Folders{} // none open
	}
	if len(f.roots) == 0 {
		return "", "", f.Refuse("there is no folder to read from")
	}
	if !filepath.IsAbs(given) && f.workdir == "" {
		return "", "", f.Refuse("a relative path needs the agent's working folder, which is unknown; give an absolute path")
	}
	clean := f.Join(given)
	for _, p := range []string{given, clean} {
		if d, found := DeniedIn(p, false); found {
			return "", "", f.refuseName(d)
		}
	}
	resolved, err := filepath.EvalSymlinks(clean)
	if err != nil {
		if f.missingInside(clean) {
			refusal := f.Refuse("nothing is there: the path names no file or folder")
			refusal.Missing = true
			return "", "", refusal
		}
		return "", "", f.Refuse("the path is outside the folders open to this agent")
	}
	root, inside := f.rootOf(resolved)
	if !inside {
		return "", "", f.Refuse("the path is outside the folders open to this agent")
	}
	if rel, relErr := filepath.Rel(root, resolved); relErr == nil {
		if d, found := DeniedIn(rel, false); found {
			return "", "", f.refuseName(d)
		}
	}
	return resolved, root, nil
}

// Join is a path as a tool gave it, made absolute against the working folder and cleaned; no link is followed.
func (f *Folders) Join(given string) string {
	if !filepath.IsAbs(given) {
		given = filepath.Join(f.workdir, given)
	}
	return filepath.Clean(given)
}

// missingInside says, of an absolute path that does not resolve, whether the part of it that is there is inside a folder. The
// path is followed one name at a time as the system follows it, links included, up to the first name that is not there.
// Only a walk that stays inside the folders from the moment it enters one answers yes, so a link in a folder that leads out
// (a cloned repo's out -> /) makes a missing file and an existing one beyond it the same "outside": no answer tells what
// exists outside the folders. A walk through more than maxLinkHops links, or one that finds the whole path there after all,
// is outside.
func (f *Folders) missingInside(clean string) bool {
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
		if _, inside := f.rootOf(current); inside {
			entered = true
		} else if entered {
			return false
		}
	}
	return false
}

// OpenRoot opens the folder at resolved (Resolve's answer, inside root) below root's own os.Root: a link swapped into the path
// after Resolve that leads out of root makes the open fail, never read outside.
func OpenRoot(root, resolved string) (*os.Root, error) {
	top, err := os.OpenRoot(root)
	if err != nil {
		return nil, err //nolint:wrapcheck // the caller words the refusal
	}
	rel, err := filepath.Rel(root, resolved)
	if err != nil || rel == "." {
		if err != nil {
			_ = top.Close()
			return nil, err //nolint:wrapcheck // the caller words the refusal
		}
		return top, nil
	}
	defer func() { _ = top.Close() }()
	return top.OpenRoot(rel) //nolint:wrapcheck // the caller words the refusal
}

// OpenFile opens the file at resolved (Resolve's answer, inside root) for reading below root's own os.Root, without blocking
// on a fifo, and answers it only when it is a regular file with no other hard link (one that has them may be another of the
// person's files under a second name).
func OpenFile(root, resolved string, flag int) (*os.File, error) {
	top, err := os.OpenRoot(root)
	if err != nil {
		return nil, err //nolint:wrapcheck // the caller words the refusal
	}
	defer func() { _ = top.Close() }()
	rel, err := filepath.Rel(root, resolved)
	if err != nil {
		return nil, err //nolint:wrapcheck // the caller words the refusal
	}
	file, err := top.OpenFile(rel, os.O_RDONLY|flag, 0)
	if err != nil {
		return nil, err //nolint:wrapcheck // the caller words the refusal
	}
	if problem := SingleFile(file); problem != nil {
		_ = file.Close()
		return nil, problem
	}
	return file, nil
}

// ErrNotRegular is a file that is not a regular one (a fifo, a device, a folder).
var ErrNotRegular = errors.New("not a regular file")

// ErrHardLinked is a regular file with other hard links.
var ErrHardLinked = errors.New("the file has other hard links")

// SingleFile says whether an opened file is a regular file with one link.
func SingleFile(file *os.File) error {
	info, err := file.Stat()
	if err != nil {
		return err //nolint:wrapcheck // the caller words the refusal
	}
	if !info.Mode().IsRegular() {
		return ErrNotRegular
	}
	if links(info) > 1 {
		return ErrHardLinked
	}
	return nil
}

// FoldersOf is the folders as FoldersEnv carries them to the upload: the resolved folders only, which the upload takes as
// they are (the session checked them when it started).
func FoldersOf(f *Folders) string {
	if f == nil {
		return "[]"
	}
	encoded, _ := json.Marshal(f.roots)
	return string(encoded)
}

// FoldersFrom is the folders FoldersEnv carried: nil for "" (a person's own add, which reads what they name), and no folder
// at all for a value that is not the session's encoding. Each folder passes the folder rule again (CheckFolder, home from
// this process's HOME) and is its own resolved path, so a value that names the home folder or a denied folder opens nothing.
func FoldersFrom(value string) *Folders {
	if value == "" {
		return nil
	}
	f := &Folders{}
	var roots []string
	if json.Unmarshal([]byte(value), &roots) != nil {
		return f
	}
	home := Home(os.Getenv)
	for _, root := range roots {
		if !filepath.IsAbs(root) || filepath.Clean(root) != root || CheckFolder(root, home) != nil {
			continue
		}
		if resolved, err := filepath.EvalSymlinks(root); err == nil && resolved == root {
			f.roots = append(f.roots, root)
		}
	}
	return f
}

// links is the number of names a file has.
func links(info fs.FileInfo) uint64 {
	if st, ok := info.Sys().(*syscall.Stat_t); ok {
		return uint64(st.Nlink) //nolint:unconvert // Nlink is uint16 on darwin
	}
	return 1
}

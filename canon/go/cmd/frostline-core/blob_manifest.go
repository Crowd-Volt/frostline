package main

import (
	"archive/tar"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"unicode"

	"frostline/internal/strictjson"
)

// A bundle manifest (design W2-serve §2 Q4, rev 2.5) names a directory tree by content, so a client uploads only the
// files the member's store lacks. It is a committed blob holding strict JSON:
//
//	{"v":1,"entries":[{"path":"Foo","dir":true},
//	                  {"path":"Foo/main.jsbundle","mode":420,"size":1234,"sha256":"<hex>"},
//	                  {"path":"Foo/Current","link":"main.jsbundle"}]}
//
// Entries are in walk order (each directory's names in byte order, a directory before what it holds, as fs.WalkDir and
// callerio.Snapshot visit a tree), each path once, and every directory is listed before anything under it, so the
// manifest is a one-to-one image of the tar it assembles to. Nothing in it is trusted: the path rules are those the core's
// archive extractor applies (appstore bundlePaths and validateLink), a file is 0644 or 0755, a directory is
// 0755, a link is relative and resolves inside the tree, and it carries no devices, owners or times. (A field more
// needs a new v: parseEntry refuses what it does not know, and so does the box of an older release.)
const (
	manifestMaxBytes   = 16 << 20 // one manifest blob
	manifestMaxEntries = 50_000   // callerio maxTreeEntries, INPUT_TREE_CAP
	manifestMaxDepth   = 32       // callerio maxTreeDepth, BundlePaths depth
	manifestPathMax    = 4096
	manifestNameMax    = 255
	manifestLinkHops   = 40
	tarBlock           = 512
)

var errManifest = fmt.Errorf("%w: invalid bundle manifest", errBlobInput)

type manifestKind uint8

const (
	manifestDir manifestKind = iota
	manifestFile
	manifestLink
)

type manifestEntry struct {
	path   string
	link   string
	size   int64
	mode   int64
	digest blobDigest
	kind   manifestKind
}

// bundleManifest is a checked manifest: its entries in tar order and the exact size of the tar they assemble to.
// linkSteps is the work link resolution did, in target components walked.
type bundleManifest struct {
	entries   []manifestEntry
	tarSize   int64
	linkSteps int
}

func manifestError(format string, args ...any) error {
	return fmt.Errorf("%w: %s", errManifest, fmt.Sprintf(format, args...))
}

// parseManifest checks a manifest's bytes completely before any blob is read or any byte is charged.
func parseManifest(ctx context.Context, payload []byte) (bundleManifest, error) {
	var m bundleManifest
	if len(payload) > manifestMaxBytes {
		return m, manifestError("larger than 16 MiB")
	}
	if err := strictjson.Validate(payload); err != nil {
		return m, manifestError("%v", err)
	}
	top, err := members(payload, "v", "entries")
	if err != nil {
		return m, err
	}
	var version int
	if json.Unmarshal(top["v"], &version) != nil || version != 1 {
		return m, manifestError("v must be 1")
	}
	var raw []json.RawMessage
	if json.Unmarshal(top["entries"], &raw) != nil {
		return m, manifestError("entries must be an array")
	}
	if len(raw) == 0 || len(raw) > manifestMaxEntries {
		return m, manifestError("a manifest holds 1 to %d entries", manifestMaxEntries)
	}
	tree := newManifestTree()
	sizes := map[blobDigest]int64{}
	m.entries = make([]manifestEntry, 0, len(raw))
	m.tarSize = 2 * tarBlock // the end-of-archive marker
	for i, r := range raw {
		if i%1024 == 0 && ctx.Err() != nil {
			return bundleManifest{}, fmt.Errorf("check manifest: %w", ctx.Err())
		}
		e, entryErr := parseEntry(r)
		if entryErr != nil {
			return bundleManifest{}, fmt.Errorf("entry %d: %w", i, entryErr)
		}
		if i > 0 && !walkLess(m.entries[i-1].path, e.path) {
			return bundleManifest{}, manifestError("entry %d: %q is out of walk order or repeated", i, e.path)
		}
		if addErr := tree.add(&e); addErr != nil {
			return bundleManifest{}, fmt.Errorf("entry %d: %w", i, addErr)
		}
		if e.kind == manifestFile {
			if seen, ok := sizes[e.digest]; ok && seen != e.size {
				return bundleManifest{}, manifestError("entry %d: one sha256 with two sizes", i)
			}
			sizes[e.digest] = e.size
		}
		header, headerErr := headerSize(&e)
		if headerErr != nil {
			return bundleManifest{}, manifestError("entry %d: %v", i, headerErr)
		}
		m.tarSize += header + roundTar(e.size)
		if m.tarSize > blobMaxBytes {
			return bundleManifest{}, fmt.Errorf("%w: the assembled tree is larger than a blob", errBlobTooLarge)
		}
		m.entries = append(m.entries, e)
	}
	if err := tree.finish(ctx); err != nil {
		return bundleManifest{}, err
	}
	if len(tree.parents) != len(m.entries)+1 { // backstop (REVIEW-1552-r2 B3): resolution never adds a node
		return bundleManifest{}, fmt.Errorf("%w: link resolution grew the manifest tree", errManifest)
	}
	m.linkSteps = tree.steps
	return m, nil
}

// members decodes a JSON object whose member names are exactly want, none of them null. (A null object or array
// decodes to an empty one, which the member and entry counts refuse.)
func members(raw []byte, want ...string) (map[string]json.RawMessage, error) {
	var got map[string]json.RawMessage
	if json.Unmarshal(raw, &got) != nil {
		return nil, manifestError("expected an object")
	}
	if len(got) != len(want) {
		return nil, manifestError("unexpected members")
	}
	for _, k := range want {
		v, ok := got[k]
		if !ok || string(v) == "null" {
			return nil, manifestError("missing %q", k)
		}
	}
	return got, nil
}

func parseEntry(raw json.RawMessage) (manifestEntry, error) {
	var e manifestEntry
	var shape map[string]json.RawMessage
	if json.Unmarshal(raw, &shape) != nil {
		return e, manifestError("an entry is an object")
	}
	var fields map[string]json.RawMessage
	var err error
	switch {
	case shape["dir"] != nil:
		e.kind, e.mode = manifestDir, 0o755
		if fields, err = members(raw, "path", "dir"); err == nil && string(fields["dir"]) != "true" {
			err = manifestError("dir must be true")
		}
	case shape["link"] != nil:
		e.kind = manifestLink
		if fields, err = members(raw, "path", "link"); err == nil {
			err = jsonString(fields["link"], &e.link)
		}
	default:
		e.kind = manifestFile
		fields, err = members(raw, "path", "mode", "size", "sha256")
		if err == nil {
			err = fileFields(fields, &e)
		}
	}
	if err != nil {
		return e, err
	}
	if err := jsonString(fields["path"], &e.path); err != nil {
		return e, err
	}
	return e, nil
}

func fileFields(fields map[string]json.RawMessage, e *manifestEntry) error {
	var sum string
	if err := jsonString(fields["sha256"], &sum); err != nil {
		return err
	}
	d, err := parseBlobDigest(sum)
	if err != nil {
		return manifestError("invalid sha256")
	}
	e.digest = d
	if json.Unmarshal(fields["mode"], &e.mode) != nil || (e.mode != 0o644 && e.mode != 0o755) {
		return manifestError("a file's mode is 420 (0644) or 493 (0755)")
	}
	if json.Unmarshal(fields["size"], &e.size) != nil || e.size < 0 || e.size > blobMaxBytes {
		return manifestError("invalid size")
	}
	if e.size == 0 && d != emptyDigest {
		return manifestError("an empty file's sha256 is that of no bytes")
	}
	return nil
}

func jsonString(raw json.RawMessage, out *string) error {
	if json.Unmarshal(raw, out) != nil {
		return manifestError("expected a string")
	}
	return nil
}

// walkLess orders paths as a walk visits them: component by component, so "a/b" comes before "a.txt". No path holds a
// NUL (checkName refuses control characters), so mapping '/' below every other byte gives that order.
func walkLess(a, b string) bool {
	for i := 0; i < len(a) && i < len(b); i++ {
		x, y := a[i], b[i]
		if x == y {
			continue
		}
		if x == '/' {
			return true
		}
		if y == '/' {
			return false
		}
		return x < y
	}
	return len(a) < len(b)
}

// manifestTree checks the namespace as appstore bundlePaths does, and more strictly: every parent must be an
// explicit directory entry listed before its children. It also keeps a trie of case-folded path components (node 0 is
// the root) for link resolution.
type manifestTree struct {
	kinds    map[string]manifestKind
	folded   map[string]string
	ids      map[string]int    // an entry's exact path -> its node
	children map[treeEdge]int  // (node, folded name) -> child node
	links    map[int]linkEntry // link nodes
	parents  []int             // node -> parent node
	steps    int               // target components walked while resolving links
}

type treeEdge struct {
	name   string
	parent int
}

type linkEntry struct {
	path   string // as written, for messages
	target string // case-folded; its components are walked in place, never split into a kept slice
}

func newManifestTree() *manifestTree {
	return &manifestTree{kinds: map[string]manifestKind{}, folded: map[string]string{}, ids: map[string]int{},
		children: map[treeEdge]int{}, links: map[int]linkEntry{}, parents: []int{0}}
}

// child returns the node under parent named name (folded), creating it. Only entries create nodes: link resolution looks
// edges up without inserting (REVIEW-1552-r2 B3), so the trie holds exactly one node per entry.
func (t *manifestTree) child(parent int, name string) int {
	edge := treeEdge{parent: parent, name: name}
	if id, ok := t.children[edge]; ok {
		return id
	}
	id := len(t.parents)
	t.parents = append(t.parents, parent)
	t.children[edge] = id
	return id
}

func (t *manifestTree) add(e *manifestEntry) error {
	if err := checkName(e.path, "path"); err != nil {
		return err
	}
	parts := strings.Split(e.path, "/")
	if len(parts) > manifestMaxDepth {
		return manifestError("%q is deeper than %d", e.path, manifestMaxDepth)
	}
	for _, p := range parts {
		if p == "" || p == "." || p == ".." || len(p) > manifestNameMax {
			return manifestError("invalid path %q", e.path)
		}
	}
	if i := strings.LastIndexByte(e.path, '/'); i >= 0 {
		if kind, ok := t.kinds[e.path[:i]]; !ok || kind != manifestDir {
			return manifestError("the parent of %q is not a listed directory", e.path)
		}
	}
	key := foldPath(e.path)
	if other, clash := t.folded[key]; clash {
		return manifestError("%q and %q differ only in case", other, e.path)
	}
	t.folded[key] = e.path
	t.kinds[e.path] = e.kind
	parent := 0
	if i := strings.LastIndexByte(e.path, '/'); i >= 0 {
		parent = t.ids[e.path[:i]]
	}
	id := t.child(parent, foldPath(parts[len(parts)-1]))
	t.ids[e.path] = id
	if e.kind == manifestLink {
		if err := checkName(e.link, "link"); err != nil {
			return err
		}
		if e.link == "" || strings.HasPrefix(e.link, "/") {
			return manifestError("link %q must be relative", e.path)
		}
		t.links[id] = linkEntry{path: e.path, target: foldPath(e.link)}
	}
	return nil
}

// finish resolves every link through the others, as validate_link does: none may leave the tree, and none may take more
// than manifestLinkHops hops (a loop never ends, so it always does). It resolves case-folded only: names equal after
// folding are already refused, so every exact match is also a folded match and validate_link's exact pass can refuse
// nothing more. Each link's resolution is memoised, and a link nested in another is taken from the memo, so the work is
// linear in the manifest (every target is walked once) and the memory is one memo entry per link.
func (t *manifestTree) finish(ctx context.Context) error {
	r := linkResolver{tree: t, memo: map[int]resolved{}}
	for id := range t.links {
		if err := ctx.Err(); err != nil {
			return fmt.Errorf("check manifest links: %w", err)
		}
		if _, err := r.resolve(id, 0); err != nil {
			return err
		}
	}
	return nil
}

// resolved is where a link leads: a real node, then phantom more components below it that name no entry (a path that
// does not exist holds no link, so only its depth matters: a later ".." may climb back out of it).
type resolved struct {
	node    int
	phantom int
	hops    int
	busy    bool // being resolved: meeting it again is a loop
}

type linkResolver struct {
	tree *manifestTree
	memo map[int]resolved
}

// resolve walks a link's target from its parent directory (always a listed directory, so a real node). A component
// that is itself a link continues from where that link resolves, counting its hops. depth is the chain of links being
// resolved, which bounds the recursion.
func (r *linkResolver) resolve(id, depth int) (resolved, error) {
	link := r.tree.links[id]
	if got, ok := r.memo[id]; ok {
		if got.busy {
			return resolved{}, manifestError("link %q has more than %d hops", link.path, manifestLinkHops)
		}
		return got, nil
	}
	if depth >= manifestLinkHops {
		return resolved{}, manifestError("link %q has more than %d hops", link.path, manifestLinkHops)
	}
	r.memo[id] = resolved{busy: true}
	at := resolved{node: r.tree.parents[id], hops: 1}
	for rest, more := link.target, true; more; {
		var part string
		part, rest, more = strings.Cut(rest, "/")
		r.tree.steps++
		switch {
		case part == "" || part == ".":
		case part == "..":
			switch {
			case at.phantom > 0:
				at.phantom--
			case at.node == 0:
				return resolved{}, manifestError("link %q leaves the tree", link.path)
			default:
				at.node = r.tree.parents[at.node]
			}
		case at.phantom > 0:
			at.phantom++
		default:
			next, exists := r.tree.children[treeEdge{parent: at.node, name: part}]
			if !exists {
				at.phantom = 1
				continue
			}
			if _, isLink := r.tree.links[next]; !isLink {
				at.node = next
				continue
			}
			inner, err := r.resolve(next, depth+1)
			if err != nil {
				return resolved{}, err
			}
			at.hops += inner.hops
			if at.hops > manifestLinkHops {
				return resolved{}, manifestError("link %q has more than %d hops", link.path, manifestLinkHops)
			}
			at.node, at.phantom = inner.node, inner.phantom
		}
	}
	r.memo[id] = at
	return at, nil
}

// checkName applies BundlePaths' character rules: at most 4096 bytes, no backslash, no control character.
func checkName(s, what string) error {
	if len(s) > manifestPathMax || strings.ContainsRune(s, '\\') {
		return manifestError("invalid %s %q", what, s)
	}
	for _, r := range s {
		if r < 32 || r == 127 {
			return manifestError("invalid %s %q", what, s)
		}
	}
	return nil
}

// foldPath is the case-collision key. It applies Unicode simple case folding; the core's extractor, which every
// assembled tar still passes, also refuses names equal only after NFC normalisation or full folding.
func foldPath(s string) string {
	return strings.Map(func(r rune) rune {
		low := r
		for f := unicode.SimpleFold(r); f != r; f = unicode.SimpleFold(f) {
			low = min(low, f)
		}
		return low
	}, s)
}

// tarHeader is the header callerio.Snapshot writes for the same tree, without a file's date, which the manifest does not
// have: the files get the hour of the copy (appstore dateFile).
func tarHeader(e *manifestEntry) *tar.Header {
	switch e.kind {
	case manifestDir:
		return &tar.Header{Name: e.path + "/", Typeflag: tar.TypeDir, Mode: e.mode, Format: tar.FormatPAX}
	case manifestLink:
		return &tar.Header{Name: e.path, Linkname: e.link, Typeflag: tar.TypeSymlink, Format: tar.FormatPAX}
	case manifestFile:
	}
	return &tar.Header{Name: e.path, Typeflag: tar.TypeReg, Mode: e.mode, Size: e.size, Format: tar.FormatPAX}
}

// headerSize is the exact length of an entry's header records (with any PAX record). A size below 8 GiB fits the ustar
// field, so the header length does not depend on it.
func headerSize(e *manifestEntry) (int64, error) {
	h := tarHeader(e)
	h.Size = 0
	var n countWriter
	w := tar.NewWriter(&n)
	if err := w.WriteHeader(h); err != nil {
		return 0, err //nolint:wrapcheck // reported as a manifest error by the caller
	}
	if err := w.Flush(); err != nil {
		return 0, err //nolint:wrapcheck // as above
	}
	return n.n, nil
}

func roundTar(n int64) int64 { return (n + tarBlock - 1) / tarBlock * tarBlock }

type countWriter struct{ n int64 }

func (c *countWriter) Write(p []byte) (int, error) {
	c.n += int64(len(p))
	return len(p), nil
}

var (
	errAssembleSize = errors.New("the assembled tree's size differs from its manifest")
	emptyDigest     = blobDigest(sha256.Sum256(nil)) // an empty file needs no blob
)

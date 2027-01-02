package suite

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strings"
	"syscall"
	"unicode/utf8"
)

// Flow is one flow of the suite.
type Flow struct {
	Rel  string   `json:"file"` // its path in the suite folder, with /
	Name string   `json:"name"` // the header's name, else the file's stem (Maestro's test name)
	Tags []string `json:"tags,omitempty"`
	Est  float64  `json:"-"` // seconds it took last time (--timings), for the order
	Pin  bool     `json:"-"`
}

const (
	maxFlows      = 2000
	maxHeaderRead = 1 << 20
	defaultEst    = 60.0
)

// Config is the part of a Maestro workspace config a suite reads: which flows run.
type Config struct {
	Flows, IncludeTags, ExcludeTags []string
	Ordered                         bool // it has an executionOrder, which a suite does not keep
}

// Select is the suite's flows as Maestro picks them: the files matching the config's flows: globs (default `*`: the folder's
// top-level flows) and none of its `!` globs, with any of includeTags and none of excludeTags (the config's and the call's); the longest first by --timings, pinned flows last.
func Select(o *Options) ([]Flow, error) {
	cfg := Config{Flows: []string{"*"}}
	if o.Config != "" {
		read, err := readConfig(o.Config)
		if err != nil {
			return nil, err
		}
		if len(read.Flows) != 0 {
			cfg.Flows = read.Flows
		}
		cfg.IncludeTags, cfg.ExcludeTags = read.IncludeTags, read.ExcludeTags
		if read.Ordered {
			o.Notes = append(o.Notes, filepath.Base(o.Config)+": executionOrder is not kept. The flows run on every device at once, the longest first; "+
				"--pin GLOB runs the flows it names one after another on one device")
		}
	}
	cfg.IncludeTags, cfg.ExcludeTags = append(cfg.IncludeTags, o.IncludeTags...), append(cfg.ExcludeTags, o.ExcludeTags...)
	// A glob after `!` names flows the suite leaves out.
	var chosen, left []string
	for _, glob := range cfg.Flows {
		if out, ok := strings.CutPrefix(glob, "!"); ok {
			left = append(left, out)
		} else {
			chosen = append(chosen, glob)
		}
	}
	if len(left) != 0 && len(chosen) == 0 {
		return nil, fmt.Errorf("the flows: of %s only leave flows out (!%s), so none would run: add a glob that chooses them, for example \"*\"", filepath.Base(o.Config), left[0])
	}
	runs, err := compileGlobs(chosen)
	if err != nil {
		return nil, err
	}
	leftOut, err := compileGlobs(left)
	if err != nil {
		return nil, err
	}
	pins, err := compileGlobs(o.Pins)
	if err != nil {
		return nil, err
	}
	est := timings(o.Timings)
	var flows []Flow
	matched := 0 // files the globs choose, before their tags
	err = filepath.WalkDir(o.Dir, func(p string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if p == o.Dir {
			return nil
		}
		if entry.IsDir() {
			if strings.HasPrefix(entry.Name(), ".") {
				return fs.SkipDir
			}
			return nil
		}
		ext := strings.ToLower(filepath.Ext(p))
		if !entry.Type().IsRegular() || (ext != ".yaml" && ext != ".yml") || p == o.Config || filepath.Dir(p) == o.Dir && (entry.Name() == "config.yaml" || entry.Name() == "config.yml") {
			return nil
		}
		rel, _ := filepath.Rel(o.Dir, p)
		rel = filepath.ToSlash(rel)
		if !matchAny(runs, rel) || matchAny(leftOut, rel) {
			return nil
		}
		name, tags, err := header(p)
		if err != nil {
			return err
		}
		matched++
		if len(cfg.IncludeTags) != 0 && !overlaps(tags, cfg.IncludeTags) || overlaps(tags, cfg.ExcludeTags) {
			return nil
		}
		if len(flows) == maxFlows {
			return fmt.Errorf("the suite has more than %d flows", maxFlows)
		}
		f := Flow{Rel: rel, Name: name, Tags: tags, Est: defaultEst, Pin: matchAny(pins, rel)}
		if seconds, ok := est[rel]; ok {
			f.Est = seconds
		}
		flows = append(flows, f)
		return nil
	})
	if err != nil {
		return nil, fmt.Errorf("read the suite folder: %w", err)
	}
	if len(flows) == 0 && matched != 0 {
		return nil, fmt.Errorf("none of the %d flows in %s has the tags asked for (with one of: %s; with none of: %s)", matched, o.Dir, orNone(cfg.IncludeTags), orNone(cfg.ExcludeTags))
	}
	// A pin orders flows the config chose; it never adds one. A pin that matches none of them would be dropped without a word.
	for i, pin := range o.Pins {
		if !slices.ContainsFunc(flows, func(f Flow) bool { return pins[i].MatchString(f.Rel) }) {
			return nil, fmt.Errorf("--pin %q matches none of the %d flows the suite runs: a pin orders flows the config's flows: globs and tags choose, so add the files there or drop the pin", pin, len(flows))
		}
	}
	sort.SliceStable(flows, func(i, j int) bool {
		if flows[i].Pin != flows[j].Pin {
			return !flows[i].Pin
		}
		if flows[i].Est != flows[j].Est {
			return flows[i].Est > flows[j].Est
		}
		return flows[i].Rel < flows[j].Rel
	})
	return flows, nil
}

// matchAny is whether rel matches one of the globs.
func matchAny(globs []*regexp.Regexp, rel string) bool {
	return slices.ContainsFunc(globs, func(glob *regexp.Regexp) bool { return glob.MatchString(rel) })
}

func compileGlobs(globs []string) ([]*regexp.Regexp, error) {
	var out []*regexp.Regexp
	for _, glob := range globs {
		re, err := compileGlob(glob)
		if err != nil || strings.HasPrefix(glob, "/") || slices.Contains(strings.Split(glob, "/"), "..") {
			return nil, fmt.Errorf("%q is not a glob of paths in the suite folder", glob)
		}
		out = append(out, re)
	}
	return out, nil
}

// compileGlob reads a glob as Maestro does: `*` and `?` within a folder name, `**` across folders, `{a,b}` either one, `[a-z]` and
// `[!a-z]` a character. `**/` also matches no folder at all, which Maestro's does not.
func compileGlob(glob string) (*regexp.Regexp, error) {
	bad := errors.New("malformed glob")
	rest, group := strings.TrimSuffix(glob, "/"), false
	var re strings.Builder
	re.WriteString("^")
	for rest != "" {
		c, size := utf8.DecodeRuneInString(rest)
		took := size
		switch {
		case strings.HasPrefix(rest, "**/"):
			re.WriteString("(?:.*/)?")
			took = 3
		case strings.HasPrefix(rest, "**"):
			re.WriteString(".*")
			took = 2
		case c == '*':
			re.WriteString("[^/]*")
		case c == '?':
			re.WriteString("[^/]")
		case c == '[':
			end := strings.IndexByte(rest, ']')
			if end < 2 {
				return nil, bad
			}
			set, not := rest[1:end], ""
			if set[0] == '!' || set[0] == '^' {
				set, not = set[1:], "^/"
			}
			if set == "" || strings.Contains(set, "/") {
				return nil, bad
			}
			re.WriteString("[" + not + strings.NewReplacer(`\`, `\\`, `[`, `\[`, `^`, `\^`).Replace(set) + "]")
			took = end + 1
		case c == '{' && !group:
			re.WriteString("(?:")
			group = true
		case c == '{':
			return nil, bad
		case c == '}' && group:
			re.WriteString(")")
			group = false
		case c == ',' && group:
			re.WriteString("|")
		case c == '\\':
			if len(rest) == 1 {
				return nil, bad
			}
			c, size = utf8.DecodeRuneInString(rest[1:])
			re.WriteString(regexp.QuoteMeta(string(c)))
			took = 1 + size
		default:
			re.WriteString(regexp.QuoteMeta(rest[:size]))
		}
		rest = rest[took:]
	}
	if group {
		return nil, bad
	}
	return regexp.Compile(re.String() + "$")
}

func orNone(tags []string) string {
	if len(tags) == 0 {
		return "-"
	}
	return strings.Join(tags, ", ")
}

func overlaps(a, b []string) bool {
	for _, x := range a {
		if slices.Contains(b, x) {
			return true
		}
	}
	return false
}

// timings reads a previous run's summary.json: each flow's seconds by file. A missing or unreadable file orders by name.
func timings(file string) map[string]float64 {
	out := map[string]float64{}
	if file == "" {
		return out
	}
	data, err := os.ReadFile(file) // #nosec G304 -- the timings file the caller named
	if err != nil {
		return out
	}
	var summary struct {
		Flows []struct {
			File    string  `json:"file"`
			Seconds float64 `json:"seconds"`
		} `json:"flows"`
	}
	if json.Unmarshal(data, &summary) != nil {
		return out
	}
	for _, f := range summary.Flows {
		if f.Seconds > 0 {
			out[f.File] = f.Seconds
		}
	}
	return out
}

func readConfig(file string) (Config, error) {
	text, err := readHead(file)
	if err != nil {
		return Config{}, fmt.Errorf("read the suite config %s: %w", file, err)
	}
	keys := topLevel(text)
	_, ordered := keys["executionOrder"]
	return Config{Flows: keys["flows"], IncludeTags: keys["includeTags"], ExcludeTags: keys["excludeTags"], Ordered: ordered}, nil
}

// header is a flow's name and tags, from the YAML document before its `---` line.
func header(file string) (string, []string, error) {
	text, err := readHead(file)
	if err != nil {
		return "", nil, fmt.Errorf("read %s: %w", file, err)
	}
	stem := strings.TrimSuffix(filepath.Base(file), filepath.Ext(file))
	head, _, found := strings.Cut("\n"+text, "\n---")
	if !found {
		return stem, nil, nil
	}
	keys := topLevel(head)
	name := stem
	if n := keys["name"]; len(n) == 1 && n[0] != "" {
		name = n[0]
	}
	return name, keys["tags"], nil
}

func readHead(file string) (string, error) {
	f, err := os.OpenFile(file, os.O_RDONLY|syscall.O_NOFOLLOW, 0) // #nosec G304 -- the caller's own suite files; a link is not followed
	if err != nil {
		return "", err
	}
	defer func() { _ = f.Close() }()
	data, err := io.ReadAll(io.LimitReader(f, maxHeaderRead+1))
	if err != nil {
		return "", err
	}
	if len(data) > maxHeaderRead {
		return "", errors.New("over 1 MiB")
	}
	return string(data), nil
}

// topLevel reads the top-level keys of a small YAML map that a suite needs: a scalar (`name: Login`), a flow list
// (`tags: [smoke, login]`) or a block list (`flows:` then `  - "e2e/*"` lines). Other values read as nothing.
func topLevel(text string) map[string][]string {
	out := map[string][]string{}
	key := ""
	for _, line := range strings.Split(text, "\n") {
		line = strings.TrimRight(stripComment(line), " \t\r")
		if strings.TrimSpace(line) == "" {
			continue
		}
		if line[0] != ' ' && line[0] != '\t' && line[0] != '-' {
			k, v, ok := strings.Cut(line, ":")
			key = ""
			if !ok {
				continue
			}
			k, v = strings.TrimSpace(k), strings.TrimSpace(v)
			switch {
			case v == "":
				key = k
				out[k] = nil
			case strings.HasPrefix(v, "[") && strings.HasSuffix(v, "]"):
				for _, item := range strings.Split(v[1:len(v)-1], ",") {
					if item = unquote(item); item != "" {
						out[k] = append(out[k], item)
					}
				}
			default:
				out[k] = []string{unquote(v)}
			}
			continue
		}
		if item, ok := strings.CutPrefix(strings.TrimSpace(line), "- "); ok && key != "" {
			out[key] = append(out[key], unquote(item))
		}
	}
	return out
}

func stripComment(line string) string {
	quote := rune(0)
	for i, r := range line {
		switch {
		case quote != 0 && r == quote:
			quote = 0
		case quote == 0 && (r == '"' || r == '\''):
			quote = r
		case quote == 0 && r == '#' && (i == 0 || line[i-1] == ' ' || line[i-1] == '\t'):
			return line[:i]
		}
	}
	return line
}

func unquote(s string) string {
	s = strings.TrimSpace(s)
	if len(s) >= 2 && (s[0] == '"' && s[len(s)-1] == '"' || s[0] == '\'' && s[len(s)-1] == '\'') {
		return s[1 : len(s)-1]
	}
	return s
}

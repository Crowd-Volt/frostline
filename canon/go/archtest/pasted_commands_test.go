package archtest

import (
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"maps"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"testing"

	"frostline/cli/argparse"
	"frostline/cli/callerio"
	"frostline/domain/nextstep"
	"frostline/schema"
)

// pastedCall is a string that ends inside a command: what comes next is a word of it. A bracket, a backtick, a wide gap or a comma ends the command.
var pastedCall = regexp.MustCompile(`(?:^|[^\w-])(?:frostline (?:-|[a-z])|flb [a-z]|agent-device [a-z]+ [A-Z-]|(?:stat|ls) -|(?:sudo|chmod|chown|rm|kill|ssh|cd) )(?:[^;,(\n \x60]| [^ (\x60])* ?$`)

// notForAShell are the last names of the functions that write a text for Go, Python or JSON. Their quotes are not a shell's, and quotes put on
// by hand do not hold every text.
var notForAShell = map[string]bool{"Quote": true, "quote": true, "quoted": true, "PyRepr": true, "pyRepr": true, "Encode": true, "encode": true, "Marshal": true}

// joinedCall is a string that ends inside a call of ours: a list with a space between is its next words.
var joinedCall = regexp.MustCompile(`(?:^|[^\w-])(?:frostline|flb) (?:[\w-]+ )*$`)

var formatVerb = regexp.MustCompile(`%[-+# 0-9.]*([a-zA-Z%])`)

// notOurWords are the last names of values that an app, a project or a person words: bare, a space already breaks the command.
var notOurWords = regexp.MustCompile(`(?i)(?:label|text|app|target|source|path|rel|dir|folder|file|manifest|baseline|cache|shell|flow)$|^out$`)

// textPart is a piece of a string as the code builds it: words of our own, or a value and how it is written.
type textPart struct {
	words string
	how   string // "" for our own words, else what the code does to the value
	name  string // the last name of the value: Label of node.Label, out of r.out()
}

// lastOf is the name of the function that is called.
func lastOf(fun ast.Expr) string {
	if s, ok := fun.(*ast.SelectorExpr); ok {
		return s.Sel.Name
	}
	if id, ok := fun.(*ast.Ident); ok {
		return id.Name
	}
	return ""
}

// lastName is the last name of an expression, and of the one argument of a call that changes a text (deref(args.App), filepath.Dir(p)).
func lastName(e ast.Expr) string {
	switch x := e.(type) {
	case *ast.Ident:
		return x.Name
	case *ast.SelectorExpr:
		return x.Sel.Name
	case *ast.StarExpr:
		return lastName(x.X)
	case *ast.IndexExpr:
		return lastName(x.X)
	case *ast.CallExpr:
		if len(x.Args) == 1 {
			return lastName(x.Args[0])
		}
		return lastName(x.Fun)
	}
	return ""
}

// textParts takes a built string apart: `+`, and a call whose first string argument is a format (Sprintf and the packages' own helpers).
func textParts(e ast.Expr) []textPart {
	switch x := e.(type) {
	case *ast.ParenExpr:
		return textParts(x.X)
	case *ast.BasicLit:
		if text, err := strconv.Unquote(x.Value); err == nil && x.Kind == token.STRING {
			return []textPart{{words: text}}
		}
	case *ast.BinaryExpr:
		if x.Op == token.ADD {
			return append(textParts(x.X), textParts(x.Y)...)
		}
	case *ast.CallExpr:
		if parts := formatParts(x); parts != nil {
			return parts
		}
		switch name := lastOf(x.Fun); {
		case name == "string" && len(x.Args) == 1:
			return textParts(x.Args[0])
		case notForAShell[name]:
			return []textPart{{how: name}}
		case name == "ShellQuote" || name == "ShellWords" || name == "quoteName" || name == "installLine": // (installLine: npm install and the like)
			return []textPart{{how: "%s"}}
		case name == "Join" && len(x.Args) == 2 && isSpace(x.Args[1]):
			return []textPart{{how: "Join"}}
		case name == "Join" && isPath(x.Fun):
			return []textPart{{how: "%s", name: "path"}}
		}
	}
	return []textPart{{how: "%s", name: lastName(e)}}
}

func isSpace(e ast.Expr) bool {
	lit, ok := e.(*ast.BasicLit)
	return ok && lit.Value == `" "`
}

// isPath tells filepath.Join from strings.Join and errors.Join.
func isPath(fun ast.Expr) bool {
	s, ok := fun.(*ast.SelectorExpr)
	return ok && (lastOf(s.X) == "filepath" || lastOf(s.X) == "path")
}

func formatParts(call *ast.CallExpr) []textPart {
	for i, a := range call.Args {
		format := ""
		for _, p := range textParts(a) {
			format += p.words
		}
		verbs := formatVerb.FindAllStringSubmatchIndex(format, -1)
		if len(verbs) == 0 || len(call.Args) == i+1 {
			continue
		}
		var parts []textPart
		values, end := call.Args[i+1:], 0
		for _, m := range verbs {
			parts = append(parts, textPart{words: format[end:m[0]]})
			end = m[1]
			switch kind := format[m[2]:m[3]]; {
			case kind == "%":
				parts = append(parts, textPart{words: "%"})
				continue
			case kind == "q":
				parts = append(parts, textPart{how: "%q"})
			case len(values) > 0:
				parts = append(parts, textParts(values[0])...)
			}
			if len(values) > 0 {
				values = values[1:]
			}
		}
		return append(parts, textPart{words: format[end:]})
	}
	return nil
}

// aboutIt is a sentence about the program, not a call of it.
var aboutIt = regexp.MustCompile(`\b(this|another) frostline `)

// wrongWords are the values that stand in a command the string names and are not written for a shell.
func wrongWords(parts []textPart) []string {
	var wrong []string
	before := ""
	for i, p := range parts {
		if p.how == "" {
			before += p.words
			continue
		}
		if p.how == "Join" { // the words of a call; else a list of our own words
			if joinedCall.MatchString(aboutIt.ReplaceAllString(before, "$1 program ")) {
				wrong = append(wrong, p.how)
			}
		} else if pastedCall.MatchString(aboutIt.ReplaceAllString(before, "$1 program ")) {
			byHand := ""
			if i+1 < len(parts) && before != "" && parts[i+1].words != "" && before[len(before)-1] == parts[i+1].words[0] {
				byHand = strings.Trim(before[len(before)-1:], " /=:")
			}
			if p.how != "%s" || byHand == "'" || byHand == `"` {
				wrong = append(wrong, byHand+p.how+byHand)
			} else if notOurWords.MatchString(p.name) {
				wrong = append(wrong, "nothing around "+p.name)
			}
		}
		before += "x"
	}
	return wrong
}

// A call that a refusal, a next step or an answer names is pasted into a shell by a person or an agent, and a label, an app's name or a path
// in it is not our text. observe.ShellQuote is the one way to write such a word.
func TestNoPastedCommandQuotesAWordForGo(t *testing.T) {
	t.Parallel()
	files, parsed := productFiles(t)
	for _, file := range parsed {
		ast.Inspect(file, func(node ast.Node) bool {
			e, ok := node.(ast.Expr)
			if !ok {
				return true
			}
			switch e.(type) {
			case *ast.BinaryExpr, *ast.CallExpr:
				for _, how := range wrongWords(textParts(e)) {
					t.Errorf("%s: a command to paste holds a text written with %s; observe.ShellQuote writes it for a shell", files.Position(e.Pos()), how)
				}
			}
			return true
		})
	}
}

// productFiles are the Go files of the product by their path below canon/go, without the tests.
func productFiles(t *testing.T) (*token.FileSet, map[string]*ast.File) {
	t.Helper()
	files, parsed := token.NewFileSet(), map[string]*ast.File{}
	err := filepath.WalkDir("..", func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() && (d.Name() == "vendor" || d.Name() == "testdata") {
			return filepath.SkipDir
		}
		if d.IsDir() || !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			return nil
		}
		file, err := parser.ParseFile(files, path, nil, parser.SkipObjectResolution)
		if err != nil {
			return err //nolint:wrapcheck // the test's own walk
		}
		parsed[strings.TrimPrefix(filepath.ToSlash(path), "../")] = file
		return nil
	})
	if err != nil || len(parsed) < 1000 {
		t.Fatalf("read %d files: %v", len(parsed), err)
	}
	return files, parsed
}

func TestWrongWordsSeesEachWayToQuoteForAnotherReader(t *testing.T) {
	t.Parallel()
	for source, want := range map[string]int{
		"fmt.Sprintf(\"frostline wait %q --gone\", label)":                                     1,
		"fmt.Sprintf(\"give it as %q\", label)":                                                0,
		"\"frostline tap \" + strconv.Quote(label)":                                            1,
		"\"then frostline tap \" + quote(label) + \" to answer it\"":                           1,
		"\"frostline tap '\" + label + \"' --index 0\"":                                        1,
		"\"frostline tap \" + observe.ShellQuote(label)":                                       0,
		"\"frostline look   (\" + quote(label) + \")\"":                                        0,
		"\"frostline record analyze \" + dir + \" --element \" + string(runjson.Encode(name))": 2,
		"notTyped(kind, class, fmt.Sprintf(\"chmod 600 '%s'\", path), \"no\")":                 1,
		"\"frostline rn push \" + o.App + \" (again)\"":                                        1,
		"fmt.Sprintf(\"chmod a+rX %s\", filepath.Dir(look.Path))":                              1,
		"\"(compare sizes: stat -c %s \" + first.rel + \")\"":                                  1,
		"\"ls -la \" + path + \"   (who writes it?)\"":                                         1,
		"\"frostline \" + strings.Join(argv, \" \")":                                           1,
		"\"frostline app add \" + strings.Join(paths, \" \")":                                  1,
		"\"frostline --device \" + device + \" \" + strings.Join(argv, \" \")":                 1,
		"fmt.Sprintf(\"frostline update %s\", strings.Join(args, \" \"))":                      1,
		"\"flb \" + strings.Join(argv, \" \")":                                                 1,
		"\"rm \" + filepath.Join(dir, name)":                                                   1,
		"\"cd \" + dir + \" && frostline rn up\"":                                              1,
		"\"frostline \" + observe.ShellWords(argv)":                                            0,
		"\"frostline doctor --requires \" + strings.Join(names, \",\")":                        0,
		"fmt.Sprintf(\"agent-device open APP --remote-config %s\", path)":                      1,
		"\"the added apps; flb run \" + target":                                                1,
		"\"frostline down --device \" + device":                                                0,
		"fail(\"usage\", fmt.Sprintf(\"this frostline has no %s\", quote(name)))":              0,
	} {
		e, err := parser.ParseExpr(source)
		if err != nil {
			t.Fatal(err)
		}
		got := 0
		ast.Inspect(e, func(node ast.Node) bool {
			if inner, ok := node.(ast.Expr); ok && got == 0 {
				got = len(wrongWords(textParts(inner)))
			}
			return true
		})
		if got != want {
			t.Errorf("%s: %d wrong words, want %d", source, got, want)
		}
	}
}

// A next step is one command that runs as it stands, or it is absent; words for a person stand in its hint (domain/nextstep). The tests below hold
// that without a phone: each step they can reach is split by a shell and given to Frostline's own argument parser, and none is written as text.

// updateNextTable writes the table of the standing next steps again, for both languages to be held against.
var updateNextTable = flag.Bool("update-next-table", false, "rewrite testdata/next_by_kind.json") //nolint:gochecknoglobals // a test flag

// nextName is a value that is a next step by its name: next, hostNext, nextFor, or a list or a map of them.
var nextName = regexp.MustCompile(`^nexts?$|^next[A-Z]|[a-z]Nexts?$|^Next$`)

// textNext is a place that writes a next step as text.
type textNext struct {
	said string
	at   token.Pos
}

// asText is what an expression says that is built as text, also as JSON (encode("...")); "" for a value, and for a step of domain/nextstep.
func asText(e ast.Expr) string {
	if call, ok := e.(*ast.CallExpr); ok && len(call.Args) == 1 && (notForAShell[lastOf(call.Fun)] || lastOf(call.Fun) == "mustRaw") {
		return asText(call.Args[0])
	}
	said := ""
	for _, p := range textParts(e) {
		if p.how != "" {
			p.words = "\x00"
		}
		said += p.words
	}
	if strings.Trim(said, "\x00") == "" {
		return ""
	}
	return strings.ReplaceAll(said, "\x00", "...")
}

func stringOf(e ast.Expr) string {
	if lit, ok := e.(*ast.BasicLit); ok && lit.Kind == token.STRING {
		text, _ := strconv.Unquote(lit.Value)
		return text
	}
	return ""
}

// nextKey is a member of an answer that holds a next step, or a list of them.
var nextKey = regexp.MustCompile(`^(?:next|or|next_options|[a-z_]+_(?:next|or))$`)

func isNext(e ast.Expr) bool {
	if index, ok := e.(*ast.IndexExpr); ok {
		return nextKey.MatchString(stringOf(index.Index))
	}
	if s, ok := e.(*ast.SelectorExpr); ok && s.Sel.Name == "Or" {
		return true
	}
	return nextKey.MatchString(stringOf(e)) || nextName.MatchString(lastName(e))
}

// aValue is an expression, which of the results of a call it is, and the function that it stands in (nil outside of one).
type aValue struct {
	e      ast.Expr
	in     *ast.FuncDecl
	result int
}

// nextPackage is what the rule knows of a package: its functions, and which of their parameters are a next step, by callKey.
type nextPackage struct {
	params map[string][]int
	funcs  map[string][]*ast.FuncDecl
	given  map[*ast.FuncDecl]map[string][]aValue // what each function gives its variables
}

// nextPackages reads the packages, until no parameter is found any more that a function hands on to a next step.
func nextPackages(parsed map[string]*ast.File) map[string]*nextPackage {
	out, files := map[string]*nextPackage{}, map[string][]*ast.File{}
	for path, file := range parsed {
		dir := filepath.Dir(path)
		if out[dir] == nil {
			out[dir] = &nextPackage{params: map[string][]int{}, funcs: map[string][]*ast.FuncDecl{}, given: map[*ast.FuncDecl]map[string][]aValue{}}
		}
		files[dir] = append(files[dir], file)
		for _, decl := range file.Decls {
			if fun, ok := decl.(*ast.FuncDecl); ok {
				key := callKey(fun.Name.Name, len(paramNames(fun.Type)))
				out[dir].funcs[key] = append(out[dir].funcs[key], fun)
				out[dir].given[fun] = givenIn(fun)
				noteParams(out[dir].params, fun.Name.Name, fun.Type)
			}
		}
	}
	for dir, pkg := range out {
		for known := -1; known != pkg.size(); {
			known = pkg.size()
			for _, file := range files[dir] {
				textNexts(file, pkg)
			}
		}
	}
	return out
}

func (p *nextPackage) size() int {
	n := 0
	for _, at := range p.params {
		n += len(at)
	}
	return n
}

// givenIn are the values that a function gives each of its variables, by the variable's name.
func givenIn(fun *ast.FuncDecl) map[string][]aValue {
	given := map[string][]aValue{}
	note := func(to, value ast.Expr, result int) {
		if id, ok := to.(*ast.Ident); ok && id.Name != "_" {
			given[id.Name] = append(given[id.Name], aValue{value, fun, result})
		}
	}
	ast.Inspect(fun, func(node ast.Node) bool {
		switch n := node.(type) {
		case *ast.AssignStmt:
			for i, to := range n.Lhs {
				if len(n.Lhs) == len(n.Rhs) {
					note(to, n.Rhs[i], 0)
				} else {
					note(to, n.Rhs[0], i)
				}
			}
		case *ast.ValueSpec:
			for i, to := range n.Names {
				if len(n.Names) == len(n.Values) {
					note(to, n.Values[i], 0)
				} else if len(n.Values) == 1 {
					note(to, n.Values[0], i)
				}
			}
		}
		return true
	})
	return given
}

// textNexts are the places of a file that write a next step as text: a map's key, a field, a variable, a parameter or a result with that name, and
// what comes to one of those through a variable, a parameter or a function of the package.
func textNexts(file *ast.File, pkg *nextPackage) []textNext {
	var found []textNext
	seen := map[aValue]bool{}
	text := func(e ast.Expr, said string) { found = append(found, textNext{said, e.Pos()}) }
	var add func(v aValue)
	each := func(in *ast.FuncDecl, values ...ast.Expr) {
		for _, e := range values {
			add(aValue{e, in, 0})
		}
	}
	add = func(v aValue) {
		if seen[v] {
			return
		}
		seen[v] = true
		switch e := v.e.(type) {
		case *ast.CompositeLit:
			switch e.Type.(type) {
			case *ast.MapType, *ast.ArrayType: // a table or a list of next steps
				for _, elt := range e.Elts {
					if pair, ok := elt.(*ast.KeyValueExpr); ok {
						elt = pair.Value
					}
					each(v.in, elt)
				}
			}
			return
		case *ast.ParenExpr:
			each(v.in, e.X)
			return
		case *ast.Ident:
			for _, value := range pkg.given[v.in][e.Name] {
				add(value)
			}
			pkg.handsOn(v.in, e.Name)
			return
		case *ast.CallExpr:
			switch name := lastOf(e.Fun); {
			case holdsStep(e):
				return
			case name == "Join" && !isPath(e.Fun):
				text(e, "words put together by Join")
				return
			case name == "append" || name == "Or" && isOf(e.Fun, "cmp"):
				each(v.in, e.Args...)
				return
			}
		}
		if said := asText(v.e); said != "" {
			text(v.e, said)
			return
		}
		switch e := v.e.(type) {
		case *ast.BinaryExpr:
			if e.Op == token.ADD {
				each(v.in, e.X, e.Y)
			}
		case *ast.CallExpr:
			for _, fun := range pkg.funcs[callKey(lastOf(e.Fun), len(e.Args))] {
				for _, result := range resultsOf(fun, v.result) {
					each(fun, result)
				}
			}
		}
	}
	for _, decl := range file.Decls {
		here := maps.Clone(pkg.params)
		in, _ := decl.(*ast.FuncDecl)
		if in != nil {
			nextResults(in, func(e ast.Expr) { each(in, e) })
			ast.Inspect(in, func(node ast.Node) bool { // the closures of this function
				if set, ok := node.(*ast.AssignStmt); ok && len(set.Lhs) == len(set.Rhs) {
					for i, e := range set.Rhs {
						if lit, ok := e.(*ast.FuncLit); ok {
							noteParams(here, lastName(set.Lhs[i]), lit.Type)
						}
					}
				}
				return true
			})
		}
		ast.Inspect(decl, func(node ast.Node) bool {
			switch n := node.(type) {
			case *ast.KeyValueExpr:
				if isNext(n.Key) || lastName(n.Key) == "Or" {
					each(in, n.Value)
				}
			case *ast.AssignStmt:
				for i, to := range n.Lhs {
					switch {
					case !isNext(to):
					case len(n.Lhs) == len(n.Rhs):
						each(in, n.Rhs[i])
					default:
						add(aValue{n.Rhs[0], in, i})
					}
				}
			case *ast.ValueSpec:
				for i, name := range n.Names {
					if i < len(n.Values) && isNext(name) {
						each(in, n.Values[i])
					}
				}
			case *ast.CallExpr:
				if len(n.Args) == 2 && nextKey.MatchString(stringOf(n.Args[0])) { // With("next", ...), set("or", ...)
					each(in, n.Args[1])
				}
				for _, i := range here[callKey(lastOf(n.Fun), len(n.Args))] {
					each(in, n.Args[i])
				}
			}
			return true
		})
	}
	return found
}

// isOf says that a function is one of that package.
func isOf(fun ast.Expr, pkg string) bool {
	s, ok := fun.(*ast.SelectorExpr)
	return ok && lastOf(s.X) == pkg
}

// handsOn notes that a function hands its parameter of that name on to a next step.
func (p *nextPackage) handsOn(fun *ast.FuncDecl, name string) {
	if fun == nil {
		return
	}
	names := paramNames(fun.Type)
	key := callKey(fun.Name.Name, len(names))
	if i := slices.Index(names, name); i >= 0 && len(p.funcs[key]) == 1 && !slices.Contains(p.params[key], i) {
		p.params[key] = append(p.params[key], i)
	}
}

func paramNames(typ *ast.FuncType) []string {
	var names []string
	for _, field := range typ.Params.List {
		for _, param := range field.Names {
			names = append(names, param.Name)
		}
	}
	return names
}

// resultsOf are the expressions that a function returns as its result of that number.
func resultsOf(fun *ast.FuncDecl, at int) []ast.Expr {
	var out []ast.Expr
	if fun.Body == nil {
		return nil
	}
	ast.Inspect(fun.Body, func(node ast.Node) bool {
		if _, inner := node.(*ast.FuncLit); inner {
			return false
		}
		if ret, ok := node.(*ast.ReturnStmt); ok && at < len(ret.Results) {
			out = append(out, ret.Results[at])
		}
		return true
	})
	return out
}

// nextResults adds what a function returns as its next step: its one result when the function has that name, or the result that has.
func nextResults(fun *ast.FuncDecl, add func(ast.Expr)) {
	if fun.Body == nil || fun.Type.Results == nil {
		return
	}
	var at []int
	i := 0
	for _, field := range fun.Type.Results.List {
		for _, n := range field.Names {
			if isNext(n) {
				at = append(at, i)
			}
			i++
		}
	}
	if i == 0 && isNext(fun.Name) && !isAnswer(fun.Type.Results.List[0].Type) {
		at = []int{0}
	}
	for _, i := range at {
		for _, result := range resultsOf(fun, i) {
			add(result)
		}
	}
}

// isAnswer is the type of a whole answer, not of a next step: withNext gives back the map that it wrote the step into.
func isAnswer(typ ast.Expr) bool {
	table, ok := typ.(*ast.MapType)
	return ok && lastName(table.Value) == "any"
}

func callKey(name string, args int) string { return name + "/" + strconv.Itoa(args) }

// noteParams keeps the places of a function's parameters that are named for a next step.
func noteParams(params map[string][]int, name string, typ *ast.FuncType) {
	var at []int
	names := paramNames(typ)
	for i, param := range names {
		if isNext(ast.NewIdent(param)) {
			at = append(at, i)
		}
	}
	if len(at) != 0 {
		params[callKey(name, len(names))] = at
	}
}

// helpTexts are the packages whose texts are pages to read: `command   (what it does)` is their form.
var helpTexts = []string{"cli/frontdocs/"}

// nextReaders put together a text that is no next step of theirs.
var nextReaders = []string{
	"domain/nextstep/",                 // it writes the steps
	"codemode/runverbs/next.go",        // what a script may read of the step that a verb wrote
	"codemode/artifacts/",              // the next of a page is a cursor
	"cli/coderun/sandbox_row_linux.go", // a check's fix: one line for a person
}

func TestANextStepIsNoText(t *testing.T) {
	t.Parallel()
	files, parsed := productFiles(t)
	packages := nextPackages(parsed)
	for path, file := range parsed {
		if slices.ContainsFunc(helpTexts, func(dir string) bool { return strings.HasPrefix(path, dir) }) {
			continue
		}
		pkg := packages[filepath.Dir(path)]
		if pkg == nil {
			t.Fatalf("%s was read without its package", path)
		}
		for _, one := range textNexts(file, pkg) {
			at := strings.TrimPrefix(filepath.ToSlash(files.Position(one.at).Filename), "../")
			if slices.ContainsFunc(nextReaders, func(reader string) bool { return strings.HasPrefix(at, reader) }) {
				continue
			}
			t.Errorf("%s: a next step is written as text. It is a nextstep.Step: Frostline(words...) is the command, Hint the words for a person, "+
				"Or another command: %.120q", files.Position(one.at), one.said)
		}
	}
	shell := aShell(t)
	goldens, err := filepath.Glob("../service/verbs/*/testdata/failure_golden.json")
	if err != nil || len(goldens) == 0 {
		t.Fatalf("no goldens: %v", err)
	}
	for _, golden := range goldens {
		for _, next := range nextsOf(t, golden) {
			if err := shell.runs(next); err != nil {
				t.Errorf("%s: %v", golden, err)
			}
		}
	}
}

// nextsOf are the next steps in the answers a golden holds, each once.
func nextsOf(t *testing.T, golden string) []string {
	t.Helper()
	text, err := os.ReadFile(golden) //nolint:gosec // a file of the source tree
	if err != nil {
		t.Fatal(err)
	}
	var answers []struct {
		Data struct {
			Next string   `json:"next"`
			Or   []string `json:"or"`
		} `json:"wire_data"`
	}
	if err := json.Unmarshal(text, &answers); err != nil {
		t.Fatal(err)
	}
	said := map[string]bool{}
	for i := range answers {
		for _, next := range append(answers[i].Data.Or, answers[i].Data.Next) {
			said[next] = true
		}
	}
	delete(said, "")
	return slices.Sorted(maps.Keys(said))
}

func TestTheRuleSeesEachWayToWriteANextStep(t *testing.T) {
	t.Parallel()
	const helpers = "func refuse(class, next string) {}\n"
	for source, want := range map[string]int{
		`func f() any { return map[string]any{"next": "frostline look   (the labels)"} }`:                           1,
		`func f() { x.Next = "frostline down; frostline up" }`:                                                      1,
		`func f() { x["next"] = "frostline up " + name }`:                                                           1,
		`func f() { x.With("next", encode("a"), 1); x.With("next", "frostline look") }`:                             1,
		`func f() { x.With("next", encode("frostline look")); x.With("next", encode(said)) }`:                       1,
		`func f() any { return T{Next: fmt.Sprintf("frostline wait %s", label)} }`:                                  1,
		`const hostNext = "ask the administrator"`:                                                                  1,
		`func nextFor(code int) string { return "frostline status" }`:                                               1,
		`var waitNext = map[string]string{"a": "frostline look", "b": "frostline status"}`:                          2,
		`func hints() (near string, next string) { return "Save", "frostline tap Save" }`:                           1,
		`func f() { refuse("usage", "frostline look") }`:                                                            1,
		`func f() { say := func(next string) {}; say("frostline look") }`:                                           1,
		`func f() { way := "frostline look, then tap"; x.Next = way }`:                                              1,
		`func f() { way := "frostline look"; if late { way += ", then tap" }; x["next"] = way }`:                    2,
		`func way() (string, string) { return "why", "frostline gc" }; func f() { _, w := way(); x.Next = w }`:      1,
		`func way() string { return "frostline gc" }; func f() any { return map[string]any{"next": way()} }`:        1,
		`func f() any { return map[string]any{"next": said, "or": []string{"frostline look", "wait"}} }`:            2,
		`func f() { x.With("tree_next", "frostline look"); x.Or = []string{"frostline look"} }`:                     2,
		`func f() any { return T{Next: strings.Join(ways, ", or ")} }`:                                              1,
		`func say(kind, way string) { x.Next = way }; func f() { say("usage", "frostline look") }`:                  1,
		`func f() { x.Next = cmp.Or(said, "frostline look") }`:                                                      1,
		`func f() { why := "frostline look"; x.Message = why; x.Next = said }`:                                      0,
		`func f() any { return map[string]any{"next": nextstep.Frostline("look").Hint("the labels")} }`:             0,
		`func f() { x.Next = said; x.Step = nextstep.Words("ask the administrator"); refuse("frostline", next) }`:   0,
		`func f() string { next := ""; return next + "frostline look shows the labels" }`:                           0,
		`func f() any { return map[string]any{"message": "stopped by frostline down", "next": step.Said(device)} }`: 0,
	} {
		file, err := parser.ParseFile(token.NewFileSet(), "x.go", "package x\n"+helpers+source, parser.SkipObjectResolution)
		if err != nil {
			t.Fatal(err)
		}
		pkg := nextPackages(map[string]*ast.File{"x.go": file})["."]
		if pkg == nil {
			t.Fatal("the example was read without its package")
		}
		if got := textNexts(file, pkg); len(got) != want {
			t.Errorf("%s: %d places, want %d: %v", source, len(got), want, got)
		}
	}
}

// aForm is a word that stands for one the reader has to put there: such a call does not run.
var aForm = regexp.MustCompile(`^(?:<.*>|\.\.\.|[A-Z][A-Z_]{2,}(?:,[A-Z]+)*|N|S)$`)

// inWords is a call of Frostline in words for a person.
var inWords = regexp.MustCompile(`(?:^|[^\w-])frostline (?:-|[a-z])`)

// nextShell splits a line as a shell does and asks Frostline's own parser about the call in it.
type nextShell struct {
	*shell
	catalog    *schema.Catalog
	extensions []string
}

func aShell(t *testing.T) *nextShell {
	t.Helper()
	s, err := startShell(t.Context(), "bash", t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(s.stop)
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	manifests, err := filepath.Glob("../../stack/tools/*.ext.json")
	if err != nil || len(manifests) == 0 {
		t.Skipf("an installed kit carries no extension manifests beside the Go source: %v", err)
	}
	out := &nextShell{shell: s, catalog: &catalog, extensions: []string{"rn"}} // (rn parses its own words, as an extension does)
	for _, m := range manifests {
		out.extensions = append(out.extensions, strings.TrimSuffix(filepath.Base(m), ".ext.json"))
	}
	return out
}

// runs is why a next step is no command that runs as it stands, nil when it is one.
func (s *nextShell) runs(line string) error {
	if strings.ContainsAny(line, "\n\r") {
		return fmt.Errorf("%q is more than one line", line)
	}
	words, err := s.words(line)
	if err != nil {
		return fmt.Errorf("%q: %w", line, err)
	}
	if again := nextstep.ShellWords(words); again != line { // `;`, a bracket or a second command would be read as a word here
		return fmt.Errorf("%q is not one command: as words it is %s", line, again)
	}
	return s.parses(words)
}

// parses is why the words of a call are no call of Frostline, nil when they are. A call of another program is not looked into.
func (s *nextShell) parses(words []string) error {
	at := slices.Index(words, "frostline")
	if len(words) == 0 || at < 0 || at > 0 && words[0] != "sudo" {
		return nil
	}
	call, _ := argparse.TakeSolo(words[at+1:])
	if len(call) > 1 && call[0] == "--context" {
		call = call[2:]
	}
	call, _ = callerio.TakeDevice(call, "")
	if i := slices.IndexFunc(call, aForm.MatchString); i >= 0 {
		return fmt.Errorf("%q has a place to fill in: %s", words, call[i])
	}
	if len(call) != 0 && slices.Contains(s.extensions, call[0]) {
		return nil
	}
	if len(call) != 0 && s.catalog.Parser(call[0]) == nil && schema.IsOperationWord(call[0]) || len(call) > 1 && call[0] == "record" && call[1] == "analyze" {
		return nil // `team` and `record analyze` parse their own words
	}
	if _, err := argparse.Parse(s.catalog, call, argparse.Options{}); err != nil {
		return fmt.Errorf("%q is refused: %w", words, err)
	}
	return nil
}

// The table is in Python too, for the verbs that are still there. Both sides hold theirs against one file (stack/tools/tests/test_pasted_commands.py).
func TestTheTableOfTheNextStepsIsTheOneOfThePython(t *testing.T) {
	t.Parallel()
	const file = "testdata/next_by_kind.json"
	table := map[string]nextstep.Said{}
	for _, kind := range nextstep.Kinds() {
		table[kind] = nextstep.OfKind(kind, "").Said("d1")
	}
	got, err := json.MarshalIndent(table, "", " ")
	if err != nil {
		t.Fatal(err)
	}
	if *updateNextTable {
		if err := os.WriteFile(file, append(got, '\n'), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if want, err := os.ReadFile(file); err != nil || !bytes.Equal(bytes.TrimSpace(want), got) {
		t.Fatalf("%s holds another table (%v): go test ./archtest -run TheTableOfTheNextSteps -update-next-table, and change NEXT_BY_KIND in frostline_core.py with it", file, err)
	}
}

func TestEveryNextStepOfTheTableRunsAndNamesThePhone(t *testing.T) {
	t.Parallel()
	shell := aShell(t)
	for _, kind := range append(nextstep.Kinds(), "usage") {
		step := nextstep.OfKind(kind, "device pause")
		if step.IsZero() {
			t.Errorf("%s: no step", kind)
		}
		plain, named := step.Said(""), step.Said("d1")
		if inWords.MatchString(plain.Hint) {
			t.Errorf("%s: the hint names a call, and nothing puts the phone in it: %s", kind, plain.Hint)
		}
		for i, line := range commandsOf(plain) {
			if err := shell.runs(line); err != nil {
				t.Errorf("%s: %v", kind, err)
			}
			with := commandsOf(named)[i]
			if err := shell.runs(with); err != nil {
				t.Errorf("%s: %v", kind, err)
			}
			words := strings.Fields(line)
			if !nextstep.AboutNoPhone(words[1:]) && !strings.HasPrefix(with, "frostline --device d1 ") {
				t.Errorf("%s: the call named d1, and the step forgets it: %s", kind, with)
			}
			if harms(words) {
				t.Errorf("%s: the table cannot know who started the device: %s", kind, line)
			}
		}
	}
}

// harms says that a command ends or removes what the reader of an answer may not have made: a phone, whichever it is, as no answer knows who started
// it, the session on it, processes, files, an app's data, an app, a member, the records that gc takes without showing them first.
func harms(words []string) bool {
	if words[0] == "sudo" {
		words = words[1:]
	}
	if slices.Contains([]string{"rm", "kill", "pkill", "killall"}, words[0]) {
		return true
	}
	at := slices.IndexFunc(words, func(word string) bool {
		return slices.Contains([]string{"down", "gc", "state", "app", "team", "rn"}, word)
	})
	if at < 1 || slices.Contains(words, "--help") {
		return false
	}
	second := ""
	if at+1 < len(words) {
		second = words[at+1]
	}
	switch words[at] {
	case "down":
		return true
	case "gc":
		return slices.Contains(words, "--yes")
	case "state":
		return second == "clear" || second == "rm"
	case "app", "team":
		return second == "remove"
	}
	return second == "down"
}

// mayEnd are the functions whose steps may end a phone or a session: the call itself had to do with ending or starting that one.
var mayEnd = map[string]string{
	"service/verbs/lifecycle/down.go":                       "answers of `down`: the same one again",
	"adapters/hostfacts/stophost.go:busy":                   "the answer of a `down` that another call was ahead of",
	"adapters/hostfacts/stopfinish_linux.go":                "answers of a `down` whose cleanup is not finished",
	"service/verbs/lifecycle/up.go:wrongApp":                "this up started the phone, with another app on it",
	"service/verbs/lifecycle/privatedevice.go:openAfterAll": "this up started the phone, and it is not private",
	"service/verbs/lifecycle/privatedevice.go:endPrivate":   "only for a device whose session is over: what it left running",
	"cli/answer/answer.go:shorten":                          "only for a phone that this up started, or that `status` calls the caller's own",
	"cli/rn/line.go:refusal":                                "only for a phone that `status` calls the caller's own",
	"cli/rn/session.go:fail":                                "this rn up started the phone",
	"cli/rn/session.go:hold":                                "this rn up started the session",
	"cli/rn/expo_metro.go:trouble":                          "only for a session that this rn up started",
}

func endsItsOwn(path string, fun *ast.FuncDecl) bool {
	return mayEnd[path] != "" || fun != nil && mayEnd[path+":"+fun.Name.Name] != ""
}

func TestAStepThatHarmsIsSeen(t *testing.T) {
	t.Parallel()
	for line, want := range map[string]bool{
		"frostline down": true, "frostline down --all --wait": true, "frostline --device d1 down --wait": true, "frostline gc --yes": true, "kill 7": true,
		"rm -rf /tmp/x": true, "sudo rm /tmp/x": true, "frostline state clear App": true, "frostline state rm x": true, "frostline app remove App": true,
		"sudo frostline team remove ana --force": true, "frostline rn down": true,
		"frostline gc --free-to 9": false, "frostline down --help": false, "frostline device list": false, "frostline app list": false, "frostline rn status": false,
		"frostline relaunch": false, // it keeps the phone and the app's data
	} {
		if harms(strings.Fields(line)) != want {
			t.Errorf("%s: harms is %v", line, !want)
		}
	}
}

func commandsOf(said nextstep.Said) []string {
	if said.Next == "" {
		return said.Or
	}
	return append([]string{said.Next}, said.Or...)
}

func TestAStepThatDoesNotRunIsSeen(t *testing.T) {
	t.Parallel()
	shell := aShell(t)
	for line, want := range map[string]bool{
		"frostline look": true, "frostline --device d1 wait 'Sign in' --contains --timeout 10": true, "frostline down --device d1": true,
		"sudo frostline team add ana": true, "chmod 600 /tmp/x": true, "frostline rn up": true, "frostline limits": true, "frostline --context box app list": true,
		"frostline look   (the visible labels)": false, "frostline look, or wait": false, "frostline down; frostline up": false, "frostline up NAME": false,
		"frostline wait Save --contains --timeout 10, or tap --text Save (OCR)": false, "frostline lok": false, "frostline look --no-such-option": false,
		"frostline wait 'Sign in": false, "sudo frostline team add NAME": false, "look": true,
	} {
		if strings.Count(line, "'")%2 == 1 { // a shell with an open quote ends
			if err := aShell(t).runs(line); err == nil {
				t.Errorf("%s: runs", line)
			}
			continue
		}
		if err := shell.runs(line); (err == nil) != want {
			t.Errorf("%s: %v", line, err)
		}
	}
}

// Every Step that the code builds from words is a call the parser takes. A word that is a value there is tried as a text, a number and a name.
func TestEveryStepInTheCodeIsACallTheParserTakes(t *testing.T) {
	t.Parallel()
	files, parsed := productFiles(t)
	shell := aShell(t)
	steps := 0
	for path, file := range parsed {
		if strings.HasPrefix(path, "domain/nextstep/") && !strings.HasSuffix(path, "/kinds.go") {
			continue
		}
		inside := strings.HasPrefix(path, "domain/nextstep/")
		var fun *ast.FuncDecl
		ast.Inspect(file, func(node ast.Node) bool {
			if decl, ok := node.(*ast.FuncDecl); ok {
				fun = decl
			}
			call, ok := node.(*ast.CallExpr)
			if !ok {
				return true
			}
			at := files.Position(call.Pos())
			if fun := lastOf(call.Fun); (notForAShell[fun] || fun == "mustRaw") && len(call.Args) == 1 && holdsStep(call.Args[0]) {
				t.Errorf("%s: a Step is no JSON by itself, it has no phone yet: Failure.Step, Failure.WithStep or Step.Said takes it", at)
			}
			switch name := stepCall(call, inside); name {
			case "Hint", "Words":
				if said := asText(call.Args[0]); inWords.MatchString(said) {
					t.Errorf("%s: the hint names a call, and nothing puts the phone in it: %s", at, said)
				}
			case "Frostline", "Program":
				if call.Ellipsis.IsValid() {
					return true // a list of words that is made elsewhere
				}
				steps++
				words := make([]string, 0, len(call.Args)+1)
				if name == "Frostline" {
					words = append(words, "frostline")
				}
				var open []int
				for _, arg := range call.Args {
					if stringOf(arg) == "" {
						open = append(open, len(words))
					}
					words = append(words, stringOf(arg))
				}
				if harms(words) && !endsItsOwn(path, fun) {
					t.Errorf("%s: a next step ends or removes what its reader may not have made: %q. nextstep.StartAgain says it without the command", at, words)
				}
				verb := 1
				if len(words) > 1 && words[1] == "--device" {
					verb = 3
				}
				if slices.Contains(open, verb) || slices.Contains(open, 0) { // the verb itself is a value, or the program
					return true
				}
				if err := shell.some(words, open); err != nil {
					t.Errorf("%s: %v", at, err)
				}
			}
			return true
		})
	}
	if steps < 30 {
		t.Fatalf("only %d steps found", steps)
	}
}

// holdsStep says that an expression is a step built in place.
func holdsStep(e ast.Expr) bool {
	call, ok := e.(*ast.CallExpr)
	if !ok {
		return false
	}
	fun, ok := call.Fun.(*ast.SelectorExpr)
	return ok && fun.Sel.Name != "Said" && (lastName(fun.X) == "nextstep" || holdsStep(fun.X))
}

// some tries the words with values in the open places; nil when the parser takes one.
func (s *nextShell) some(words []string, open []int) error {
	if len(open) == 0 {
		return s.parses(words)
	}
	var first error
	for _, value := range []string{"Don't Gr\u00f6\u00dfe", "7", "d2", "up"} {
		words = slices.Clone(words)
		words[open[0]] = value
		err := s.some(words, open[1:])
		if err == nil {
			return nil
		}
		if first == nil {
			first = err
		}
	}
	return first
}

// stepCall is the name of a call that builds a step: nextstep.Frostline, and .Hint after one.
func stepCall(call *ast.CallExpr, inside bool) string {
	name := lastOf(call.Fun)
	fun, selected := call.Fun.(*ast.SelectorExpr)
	switch {
	case len(call.Args) == 0:
		return ""
	case name == "Hint" && selected && len(call.Args) == 1:
		return name
	case inside && !selected || selected && lastName(fun.X) == "nextstep":
		return name
	}
	return ""
}

// Which commands take a phone is said twice: in the catalog, by each verb's device gate, and in nextstep.AboutNoPhone.
func TestTheStepsWithoutAPhoneAreTheCatalogsVerbsWithoutOne(t *testing.T) {
	t.Parallel()
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	apart := map[string]string{
		"wait": "reads the screen of a phone, and has no gate because --for asks about the machine too",
		"on":   "Code Mode's own", "when": "Code Mode's own", "all": "Code Mode's own",
		"agent-device": "serves one named phone", "appium": "starts phones", "simctl": "its words name the phone",
		"doctor": "looks at the machine", "gc": "looks at the account's records", "app": "the account's apps, whatever the action",
		"run": "a script runs for the phone that the call names", "run -": "the same, from stdin",
		"run show": "without a run's name it shows the last run of the phone that the call names",
	}
	for name, verb := range catalog.Verbs {
		if strings.HasPrefix(name, "_") || apart[name] != "" {
			continue
		}
		var manifest struct {
			Guard struct {
				DeviceGate string `json:"device_gate"`
			} `json:"guard"`
		}
		if len(verb.Manifest) != 0 {
			if err := json.Unmarshal(verb.Manifest, &manifest); err != nil {
				t.Fatal(err)
			}
		}
		if free := nextstep.AboutNoPhone(strings.Fields(name)); free == (manifest.Guard.DeviceGate == "owner") {
			t.Errorf("%s: its device gate is %q, and nextstep says that it takes no phone: %v", name, manifest.Guard.DeviceGate, free)
		}
	}
}

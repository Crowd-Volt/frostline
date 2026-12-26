package archtest

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"
)

// pastedCall is a string that ends inside a command: what comes next is a word of it. A bracket, a backtick, a wide gap or a comma ends the command.
var pastedCall = regexp.MustCompile(`(?:^|[^\w-])(?:frostline (?:-|[a-z])|flb [a-z]|agent-device [a-z]+ [A-Z-]|(?:stat|ls) -|(?:sudo|chmod|chown|rm|kill|ssh) )(?:[^;,(\n \x60]| [^ (\x60])* ?$`)

// notForAShell are the last names of the functions that write a text for Go, Python or JSON. Their quotes are not a shell's, and quotes put on
// by hand do not hold every text.
var notForAShell = map[string]bool{"Quote": true, "quote": true, "quoted": true, "PyRepr": true, "pyRepr": true, "Encode": true, "encode": true, "Marshal": true}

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
		case name == "ShellQuote" || name == "ShellWords" || name == "quoteName":
			return []textPart{{how: "%s"}}
		case name == "Join":
			return []textPart{{how: "Join"}}
		}
	}
	return []textPart{{how: "%s", name: lastName(e)}}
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
		if p.how == "Join" { // a whole call, its words with a space between; else a list of our own words
			if strings.HasSuffix(before, "frostline ") {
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
	files := token.NewFileSet()
	read := 0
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
		read++
		ast.Inspect(file, func(node ast.Node) bool {
			e, ok := node.(ast.Expr)
			if !ok {
				return true
			}
			if call, ok := e.(*ast.CallExpr); ok && lastOf(call.Fun) == "SearchNext" { // TreeCut.SearchNext takes the label as a shell word
				if word, ok := call.Args[0].(*ast.CallExpr); !ok || lastOf(word.Fun) != "ShellQuote" {
					t.Errorf("%s: SearchNext takes observe.ShellQuote of the label", files.Position(e.Pos()))
				}
			}
			switch e.(type) {
			case *ast.BinaryExpr, *ast.CallExpr:
				for _, how := range wrongWords(textParts(e)) {
					t.Errorf("%s: a command to paste holds a text written with %s; observe.ShellQuote writes it for a shell", files.Position(e.Pos()), how)
				}
			}
			return true
		})
		return nil
	})
	if err != nil || read < 1000 {
		t.Fatalf("read %d files: %v", read, err)
	}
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

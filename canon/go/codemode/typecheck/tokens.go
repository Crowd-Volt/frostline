package typecheck

import (
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"
)

// The script's tokens, enough to say which call a diagnostic's argument belongs to and which devices the script names.
// It is not a parser: the compiler has already read the script, and a shape it does not follow ends in a warning, never in
// a refusal.

type tokenKind int

const (
	identifier tokenKind = iota
	text                 // a string literal or a part of a template, without its quotes
	number
	punct
	pattern // a regular expression literal
)

type token struct {
	text  string
	start int
	kind  tokenKind
}

func (t token) is(punctuation string) bool { return t.kind == punct && t.text == punctuation }

var longPunct = []string{">>>=", "...", "===", "!==", "**=", "<<=", ">>=", ">>>", "&&=", "||=", "??=", "=>", "==", "!=", "<=", ">=",
	"&&", "||", "??", "?.", "++", "--", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "**", "<<", ">>"}

// beforeRegex are the keywords after which a slash opens a regular expression.
var beforeRegex = []string{"return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void", "throw", "instanceof", "yield", "await"}

type lexer struct {
	source string
	found  []token
	// templates holds the brace depth at which each open ${ closes back into its template
	templates []int
	at, depth int
}

// tokenize splits JavaScript or TypeScript text into tokens, comments dropped. A template's ${ opens a bracket like { does.
func tokenize(source string) []token {
	l := &lexer{source: source}
	for l.at < len(l.source) {
		l.next()
	}
	return l.found
}

func (l *lexer) add(kind tokenKind, value string, start int) {
	l.found = append(l.found, token{kind: kind, text: value, start: start})
}

func (l *lexer) skipPast(end string) {
	if found := strings.Index(l.source[l.at:], end); found >= 0 {
		l.at += found + len(end)
		return
	}
	l.at = len(l.source)
}

func (l *lexer) next() {
	rest := l.source[l.at:]
	first, width := utf8.DecodeRuneInString(rest)
	switch {
	case unicode.IsSpace(first) || first == '\ufeff':
		l.at += width
	case strings.HasPrefix(rest, "//"):
		l.skipPast("\n")
	case strings.HasPrefix(rest, "/*"):
		l.at += 2
		l.skipPast("*/")
	case first == '"' || first == '\'':
		l.quoted(byte(first))
	case first == '`':
		l.at++
		l.template()
	case unicode.IsLetter(first) || first == '_' || first == '$':
		l.word(identifier, func(r rune) bool { return unicode.IsLetter(r) || unicode.IsDigit(r) || r == '_' || r == '$' })
	case unicode.IsDigit(first):
		l.word(number, func(r rune) bool { return unicode.IsLetter(r) || unicode.IsDigit(r) || r == '_' || r == '.' })
	case first == '/' && l.regexMayStart():
		l.regex()
	case first == '}' && len(l.templates) > 0 && l.templates[len(l.templates)-1] == l.depth:
		l.templates = l.templates[:len(l.templates)-1]
		l.add(punct, "}", l.at)
		l.at++
		l.template()
	default:
		value := rest[:width]
		if long := slices.IndexFunc(longPunct, func(p string) bool { return strings.HasPrefix(rest, p) }); long >= 0 {
			value = longPunct[long]
		}
		switch value {
		case "{":
			l.depth++
		case "}":
			l.depth--
		}
		l.add(punct, value, l.at)
		l.at += len(value)
	}
}

func (l *lexer) word(kind tokenKind, continues func(rune) bool) {
	end := l.at
	for end < len(l.source) {
		r, width := utf8.DecodeRuneInString(l.source[end:])
		if !continues(r) {
			break
		}
		end += width
	}
	l.add(kind, l.source[l.at:end], l.at)
	l.at = end
}

func (l *lexer) quoted(quote byte) {
	end := l.at + 1
	for end < len(l.source) && l.source[end] != quote && l.source[end] != '\n' {
		if l.source[end] == '\\' {
			end++
		}
		end++
	}
	end = min(end, len(l.source))
	l.add(text, l.source[l.at+1:end], l.at)
	l.at = end + 1
}

// template reads a template literal's text from here to its closing backtick or its next ${.
func (l *lexer) template() {
	start := l.at
	for l.at < len(l.source) {
		switch {
		case l.source[l.at] == '\\':
			l.at += 2
		case l.source[l.at] == '`':
			l.add(text, l.source[start:l.at], start)
			l.at++
			return
		case strings.HasPrefix(l.source[l.at:], "${"):
			l.add(text, l.source[start:l.at], start)
			l.add(punct, "${", l.at)
			l.templates = append(l.templates, l.depth)
			l.at += 2
			return
		default:
			l.at++
		}
	}
}

func (l *lexer) regexMayStart() bool {
	if len(l.found) == 0 {
		return true
	}
	last := l.found[len(l.found)-1]
	if last.kind == punct {
		return last.text != ")" && last.text != "]" && last.text != "}"
	}
	return last.kind == identifier && slices.Contains(beforeRegex, last.text)
}

func (l *lexer) regex() {
	end, class := l.at+1, false
	for end < len(l.source) && l.source[end] != '\n' && (class || l.source[end] != '/') {
		class = l.source[end] == '[' || class && l.source[end] != ']'
		if l.source[end] == '\\' {
			end++
		}
		end++
	}
	end = min(end+1, len(l.source))
	l.add(pattern, l.source[l.at:end], l.at)
	l.at = end
}

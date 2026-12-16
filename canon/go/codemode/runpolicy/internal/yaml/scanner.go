package yaml

import (
	"fmt"
	"strconv"
	"strings"
	"unicode/utf8"
)

// The character classes PyYAML's scanner tests with `ch in '...'`. NUL is the end of the text (the reader appends it).
const (
	breakz      = "\x00\r\n\u0085\u2028\u2029"
	blankz      = "\x00 \t\r\n\u0085\u2028\u2029"
	lineBreaks  = "\r\n\u0085\u2028\u2029"
	hexDigits   = "0123456789ABCDEFabcdef"
	plainBlocks = "\x00 \t\r\n\u0085\u2028\u2029-?:,[]{}#&*!|>'\"%@`"
)

func in(ch rune, set string) bool { return strings.ContainsRune(set, ch) }

func isWordChar(ch rune) bool {
	return '0' <= ch && ch <= '9' || 'A' <= ch && ch <= 'Z' || 'a' <= ch && ch <= 'z' || ch == '-' || ch == '_'
}

// syntaxError is a ReaderError, ScannerError or ParserError: the text is not YAML.
func syntaxError(line int, format string, args ...any) error {
	return fmt.Errorf("%w: %s (line %d)", ErrSyntax, fmt.Sprintf(format, args...), line+1)
}

type tokenKind int

const (
	tStreamStart tokenKind = iota
	tStreamEnd
	tDirective
	tDocumentStart
	tDocumentEnd
	tBlockSequenceStart
	tBlockMappingStart
	tBlockEnd
	tFlowSequenceStart
	tFlowMappingStart
	tFlowSequenceEnd
	tFlowMappingEnd
	tBlockEntry
	tFlowEntry
	tKey
	tValue
	tAlias
	tAnchor
	tTag
	tScalar
)

// token is one of yaml.tokens: a directive's name and value (YAML: major, minor; TAG: handle, prefix), an alias or anchor
// name, a tag's handle (hasHandle false for None) and suffix, or a scalar's text and whether it is plain.
type token struct {
	value, name, handle, suffix string
	major, line                 int
	kind                        tokenKind
	plain, hasHandle            bool
}

type simpleKey struct {
	tokenNumber, index, line, column int
	required                         bool
}

// scanner is yaml.reader.Reader over a str and yaml.scanner.Scanner, line for line.
type scanner struct {
	possible       map[int]*simpleKey
	buffer         []rune
	tokens         []token
	indents        []int
	pointer, index int
	line, column   int
	flowLevel      int
	tokensTaken    int
	indent         int
	done           bool
	allowSimpleKey bool
}

func newScanner(text string) (*scanner, error) {
	if !utf8.ValidString(text) {
		return nil, syntaxError(0, "the text is not UTF-8")
	}
	runes := []rune(text)
	for i, ch := range runes { // Reader.check_printable
		if !printable(ch) {
			return nil, syntaxError(0, "special characters are not allowed (#x%04x at %d)", ch, i)
		}
	}
	s := &scanner{buffer: append(runes, 0), possible: map[int]*simpleKey{}, indent: -1, allowSimpleKey: true}
	s.tokens = append(s.tokens, token{kind: tStreamStart})
	return s, nil
}

// ------------------------------------------------------------------------------------------------------------------ reader

func (s *scanner) peek(index int) rune {
	if s.pointer+index >= len(s.buffer) {
		return 0
	}
	return s.buffer[s.pointer+index]
}

func (s *scanner) prefix(length int) string {
	end := min(s.pointer+length, len(s.buffer))
	return string(s.buffer[s.pointer:end])
}

func (s *scanner) forward(length int) {
	for ; length > 0 && s.pointer < len(s.buffer); length-- {
		ch := s.buffer[s.pointer]
		s.pointer++
		s.index++
		if in(ch, "\n\u0085\u2028\u2029") || ch == '\r' && s.peek(0) != '\n' {
			s.line++
			s.column = 0
		} else if ch != '\uFEFF' {
			s.column++
		}
	}
}

// ---------------------------------------------------------------------------------------------------------- public methods

func (s *scanner) checkToken(kinds ...tokenKind) (bool, error) {
	if err := s.fill(); err != nil {
		return false, err
	}
	if len(s.tokens) == 0 {
		return false, nil
	}
	if len(kinds) == 0 {
		return true, nil
	}
	for _, k := range kinds {
		if s.tokens[0].kind == k {
			return true, nil
		}
	}
	return false, nil
}

func (s *scanner) peekToken() (*token, error) {
	if err := s.fill(); err != nil {
		return nil, err
	}
	if len(s.tokens) == 0 {
		return nil, nil //nolint:nilnil // Python's None: no token left
	}
	return &s.tokens[0], nil
}

func (s *scanner) getToken() (token, error) {
	if err := s.fill(); err != nil {
		return token{}, err
	}
	if len(s.tokens) == 0 {
		return token{kind: tStreamEnd}, nil
	}
	s.tokensTaken++
	t := s.tokens[0]
	s.tokens = s.tokens[1:]
	return t, nil
}

func (s *scanner) fill() error {
	for {
		more, err := s.needMoreTokens()
		if err != nil || !more {
			return err
		}
		if err := s.fetchMoreTokens(); err != nil {
			return err
		}
	}
}

func (s *scanner) needMoreTokens() (bool, error) {
	if s.done {
		return false, nil
	}
	if len(s.tokens) == 0 {
		return true, nil
	}
	if err := s.stalePossibleSimpleKeys(); err != nil {
		return false, err
	}
	next, ok := s.nextPossibleSimpleKey()
	return ok && next == s.tokensTaken, nil
}

func (s *scanner) fetchMoreTokens() error {
	if err := s.scanToNextToken(); err != nil {
		return err
	}
	if err := s.stalePossibleSimpleKeys(); err != nil {
		return err
	}
	s.unwindIndent(s.column)
	ch := s.peek(0)
	switch {
	case ch == 0:
		return s.fetchStreamEnd()
	case ch == '%' && s.column == 0:
		return s.fetchDirective()
	case ch == '-' && s.checkDocumentIndicator("---"):
		return s.fetchDocumentIndicator(tDocumentStart)
	case ch == '.' && s.checkDocumentIndicator("..."):
		return s.fetchDocumentIndicator(tDocumentEnd)
	case ch == '[':
		return s.fetchFlowCollectionStart(tFlowSequenceStart)
	case ch == '{':
		return s.fetchFlowCollectionStart(tFlowMappingStart)
	case ch == ']':
		return s.fetchFlowCollectionEnd(tFlowSequenceEnd)
	case ch == '}':
		return s.fetchFlowCollectionEnd(tFlowMappingEnd)
	case ch == ',':
		return s.fetchFlowEntry()
	case ch == '-' && in(s.peek(1), blankz):
		return s.fetchBlockEntry()
	case ch == '?' && (s.flowLevel > 0 || in(s.peek(1), blankz)):
		return s.fetchKey()
	case ch == ':' && (s.flowLevel > 0 || in(s.peek(1), blankz)):
		return s.fetchValue()
	case ch == '*':
		return s.fetchAnchor(tAlias)
	case ch == '&':
		return s.fetchAnchor(tAnchor)
	case ch == '!':
		return s.fetchTag()
	case (ch == '|' || ch == '>') && s.flowLevel == 0:
		return s.fetchBlockScalar(ch == '>')
	case ch == '\'' || ch == '"':
		return s.fetchFlowScalar(ch == '"')
	case s.checkPlain():
		return s.fetchPlain()
	}
	return syntaxError(s.line, "found character %q that cannot start any token", ch)
}

// --------------------------------------------------------------------------------------------------------------- simple keys

func (s *scanner) nextPossibleSimpleKey() (int, bool) {
	least, found := 0, false
	for _, key := range s.possible {
		if !found || key.tokenNumber < least {
			least, found = key.tokenNumber, true
		}
	}
	return least, found
}

func (s *scanner) stalePossibleSimpleKeys() error {
	for level, key := range s.possible {
		if key.line != s.line || s.index-key.index > 1024 {
			if key.required {
				return syntaxError(s.line, "could not find expected ':'")
			}
			delete(s.possible, level)
		}
	}
	return nil
}

func (s *scanner) savePossibleSimpleKey() error {
	required := s.flowLevel == 0 && s.indent == s.column
	if s.allowSimpleKey {
		if err := s.removePossibleSimpleKey(); err != nil {
			return err
		}
		s.possible[s.flowLevel] = &simpleKey{tokenNumber: s.tokensTaken + len(s.tokens), required: required,
			index: s.index, line: s.line, column: s.column}
	}
	return nil
}

func (s *scanner) removePossibleSimpleKey() error {
	if key, ok := s.possible[s.flowLevel]; ok {
		if key.required {
			return syntaxError(s.line, "could not find expected ':'")
		}
		delete(s.possible, s.flowLevel)
	}
	return nil
}

// --------------------------------------------------------------------------------------------------------------- indentation

func (s *scanner) unwindIndent(column int) {
	if s.flowLevel > 0 {
		return
	}
	for s.indent > column {
		s.indent = s.indents[len(s.indents)-1]
		s.indents = s.indents[:len(s.indents)-1]
		s.tokens = append(s.tokens, token{kind: tBlockEnd, line: s.line})
	}
}

func (s *scanner) addIndent(column int) bool {
	if s.indent < column {
		s.indents = append(s.indents, s.indent)
		s.indent = column
		return true
	}
	return false
}

func (s *scanner) insertToken(at int, t *token) {
	s.tokens = append(s.tokens, token{})
	copy(s.tokens[at+1:], s.tokens[at:])
	s.tokens[at] = *t
}

// ------------------------------------------------------------------------------------------------------------------ fetchers

func (s *scanner) fetchStreamEnd() error {
	s.unwindIndent(-1)
	if err := s.removePossibleSimpleKey(); err != nil {
		return err
	}
	s.allowSimpleKey = false
	s.possible = map[int]*simpleKey{}
	s.tokens = append(s.tokens, token{kind: tStreamEnd, line: s.line})
	s.done = true
	return nil
}

func (s *scanner) fetchDirective() error {
	s.unwindIndent(-1)
	if err := s.removePossibleSimpleKey(); err != nil {
		return err
	}
	s.allowSimpleKey = false
	t, err := s.scanDirective()
	if err != nil {
		return err
	}
	s.tokens = append(s.tokens, t)
	return nil
}

func (s *scanner) checkDocumentIndicator(indicator string) bool {
	return s.column == 0 && s.prefix(3) == indicator && in(s.peek(3), blankz)
}

func (s *scanner) fetchDocumentIndicator(kind tokenKind) error {
	s.unwindIndent(-1)
	if err := s.removePossibleSimpleKey(); err != nil {
		return err
	}
	s.allowSimpleKey = false
	line := s.line
	s.forward(3)
	s.tokens = append(s.tokens, token{kind: kind, line: line})
	return nil
}

func (s *scanner) fetchFlowCollectionStart(kind tokenKind) error {
	if err := s.savePossibleSimpleKey(); err != nil {
		return err
	}
	s.flowLevel++
	s.allowSimpleKey = true
	line := s.line
	s.forward(1)
	s.tokens = append(s.tokens, token{kind: kind, line: line})
	return nil
}

func (s *scanner) fetchFlowCollectionEnd(kind tokenKind) error {
	if err := s.removePossibleSimpleKey(); err != nil {
		return err
	}
	s.flowLevel--
	s.allowSimpleKey = false
	line := s.line
	s.forward(1)
	s.tokens = append(s.tokens, token{kind: kind, line: line})
	return nil
}

func (s *scanner) fetchFlowEntry() error {
	s.allowSimpleKey = true
	if err := s.removePossibleSimpleKey(); err != nil {
		return err
	}
	line := s.line
	s.forward(1)
	s.tokens = append(s.tokens, token{kind: tFlowEntry, line: line})
	return nil
}

func (s *scanner) fetchBlockEntry() error {
	if s.flowLevel == 0 {
		if !s.allowSimpleKey {
			return syntaxError(s.line, "sequence entries are not allowed here")
		}
		if s.addIndent(s.column) {
			s.tokens = append(s.tokens, token{kind: tBlockSequenceStart, line: s.line})
		}
	}
	s.allowSimpleKey = true
	if err := s.removePossibleSimpleKey(); err != nil {
		return err
	}
	line := s.line
	s.forward(1)
	s.tokens = append(s.tokens, token{kind: tBlockEntry, line: line})
	return nil
}

func (s *scanner) fetchKey() error {
	if s.flowLevel == 0 {
		if !s.allowSimpleKey {
			return syntaxError(s.line, "mapping keys are not allowed here")
		}
		if s.addIndent(s.column) {
			s.tokens = append(s.tokens, token{kind: tBlockMappingStart, line: s.line})
		}
	}
	s.allowSimpleKey = s.flowLevel == 0
	if err := s.removePossibleSimpleKey(); err != nil {
		return err
	}
	line := s.line
	s.forward(1)
	s.tokens = append(s.tokens, token{kind: tKey, line: line})
	return nil
}

func (s *scanner) fetchValue() error {
	if key, ok := s.possible[s.flowLevel]; ok {
		delete(s.possible, s.flowLevel)
		s.insertToken(key.tokenNumber-s.tokensTaken, &token{kind: tKey, line: key.line})
		if s.flowLevel == 0 && s.addIndent(key.column) {
			s.insertToken(key.tokenNumber-s.tokensTaken, &token{kind: tBlockMappingStart, line: key.line})
		}
		s.allowSimpleKey = false
	} else {
		if s.flowLevel == 0 {
			if !s.allowSimpleKey {
				return syntaxError(s.line, "mapping values are not allowed here")
			}
			if s.addIndent(s.column) {
				s.tokens = append(s.tokens, token{kind: tBlockMappingStart, line: s.line})
			}
		}
		s.allowSimpleKey = s.flowLevel == 0
		if err := s.removePossibleSimpleKey(); err != nil {
			return err
		}
	}
	line := s.line
	s.forward(1)
	s.tokens = append(s.tokens, token{kind: tValue, line: line})
	return nil
}

func (s *scanner) fetchAnchor(kind tokenKind) error {
	if err := s.savePossibleSimpleKey(); err != nil {
		return err
	}
	s.allowSimpleKey = false
	t, err := s.scanAnchor(kind)
	if err != nil {
		return err
	}
	s.tokens = append(s.tokens, t)
	return nil
}

func (s *scanner) fetchTag() error {
	if err := s.savePossibleSimpleKey(); err != nil {
		return err
	}
	s.allowSimpleKey = false
	t, err := s.scanTag()
	if err != nil {
		return err
	}
	s.tokens = append(s.tokens, t)
	return nil
}

func (s *scanner) fetchBlockScalar(folded bool) error {
	s.allowSimpleKey = true
	if err := s.removePossibleSimpleKey(); err != nil {
		return err
	}
	t, err := s.scanBlockScalar(folded)
	if err != nil {
		return err
	}
	s.tokens = append(s.tokens, t)
	return nil
}

func (s *scanner) fetchFlowScalar(double bool) error {
	if err := s.savePossibleSimpleKey(); err != nil {
		return err
	}
	s.allowSimpleKey = false
	t, err := s.scanFlowScalar(double)
	if err != nil {
		return err
	}
	s.tokens = append(s.tokens, t)
	return nil
}

func (s *scanner) fetchPlain() error {
	if err := s.savePossibleSimpleKey(); err != nil {
		return err
	}
	s.allowSimpleKey = false
	s.tokens = append(s.tokens, s.scanPlain())
	return nil
}

func (s *scanner) checkPlain() bool {
	ch := s.peek(0)
	return !in(ch, plainBlocks) || !in(s.peek(1), blankz) && (ch == '-' || s.flowLevel == 0 && in(ch, "?:"))
}

// ------------------------------------------------------------------------------------------------------------------ scanners

func (s *scanner) scanToNextToken() error {
	if s.index == 0 && s.peek(0) == '\uFEFF' {
		s.forward(1)
	}
	for {
		for s.peek(0) == ' ' {
			s.forward(1)
		}
		if s.peek(0) == '#' {
			for !in(s.peek(0), breakz) {
				s.forward(1)
			}
		}
		if s.scanLineBreak() == "" {
			return nil
		}
		if s.flowLevel == 0 {
			s.allowSimpleKey = true
		}
	}
}

func (s *scanner) scanDirective() (token, error) {
	line := s.line
	s.forward(1)
	name, err := s.scanDirectiveName()
	if err != nil {
		return token{}, err
	}
	t := token{kind: tDirective, name: name, line: line}
	switch name {
	case "YAML":
		for s.peek(0) == ' ' {
			s.forward(1)
		}
		if t.major, err = s.scanDirectiveNumber(); err != nil {
			return token{}, err
		}
		if s.peek(0) != '.' {
			return token{}, syntaxError(s.line, "expected a digit or '.', but found %q", s.peek(0))
		}
		s.forward(1)
		if _, err = s.scanDirectiveNumber(); err != nil {
			return token{}, err
		}
		if !in(s.peek(0), "\x00 \r\n\u0085\u2028\u2029") {
			return token{}, syntaxError(s.line, "expected a digit or ' ', but found %q", s.peek(0))
		}
	case "TAG":
		for s.peek(0) == ' ' {
			s.forward(1)
		}
		if t.handle, err = s.scanTagHandle(); err != nil {
			return token{}, err
		}
		if s.peek(0) != ' ' {
			return token{}, syntaxError(s.line, "expected ' ', but found %q", s.peek(0))
		}
		for s.peek(0) == ' ' {
			s.forward(1)
		}
		if t.suffix, err = s.scanTagURI(); err != nil {
			return token{}, err
		}
		if !in(s.peek(0), "\x00 \r\n\u0085\u2028\u2029") {
			return token{}, syntaxError(s.line, "expected ' ', but found %q", s.peek(0))
		}
	default:
		for !in(s.peek(0), breakz) {
			s.forward(1)
		}
	}
	for s.peek(0) == ' ' { // scan_directive_ignored_line
		s.forward(1)
	}
	if s.peek(0) == '#' {
		for !in(s.peek(0), breakz) {
			s.forward(1)
		}
	}
	if !in(s.peek(0), breakz) {
		return token{}, syntaxError(s.line, "expected a comment or a line break, but found %q", s.peek(0))
	}
	s.scanLineBreak()
	return t, nil
}

func (s *scanner) scanDirectiveName() (string, error) {
	length := 0
	for isWordChar(s.peek(length)) {
		length++
	}
	if length == 0 {
		return "", syntaxError(s.line, "expected alphabetic or numeric character, but found %q", s.peek(0))
	}
	value := s.prefix(length)
	s.forward(length)
	if !in(s.peek(0), "\x00 \r\n\u0085\u2028\u2029") {
		return "", syntaxError(s.line, "expected alphabetic or numeric character, but found %q", s.peek(0))
	}
	return value, nil
}

func (s *scanner) scanDirectiveNumber() (int, error) {
	if ch := s.peek(0); ch < '0' || ch > '9' {
		return 0, syntaxError(s.line, "expected a digit, but found %q", ch)
	}
	length := 0
	for ch := s.peek(length); '0' <= ch && ch <= '9'; ch = s.peek(length) {
		length++
	}
	digits := strings.TrimLeft(s.prefix(length), "0")
	s.forward(length)
	if len(digits) > 9 { // past an int, and so not 1 either
		return 1 << 30, nil
	}
	n, _ := strconv.Atoi("0" + digits)
	return n, nil
}

func (s *scanner) scanAnchor(kind tokenKind) (token, error) {
	line := s.line
	s.forward(1)
	length := 0
	for isWordChar(s.peek(length)) {
		length++
	}
	if length == 0 {
		return token{}, syntaxError(s.line, "expected alphabetic or numeric character, but found %q", s.peek(0))
	}
	value := s.prefix(length)
	s.forward(length)
	if !in(s.peek(0), "\x00 \t\r\n\u0085\u2028\u2029?:,]}%@`") {
		return token{}, syntaxError(s.line, "expected alphabetic or numeric character, but found %q", s.peek(0))
	}
	return token{kind: kind, value: value, line: line}, nil
}

func (s *scanner) scanTag() (token, error) {
	t := token{kind: tTag, line: s.line}
	var err error
	switch ch := s.peek(1); {
	case ch == '<':
		s.forward(2)
		if t.suffix, err = s.scanTagURI(); err != nil {
			return token{}, err
		}
		if s.peek(0) != '>' {
			return token{}, syntaxError(s.line, "expected '>', but found %q", s.peek(0))
		}
		s.forward(1)
	case in(ch, blankz):
		t.suffix = "!"
		s.forward(1)
	default:
		length, useHandle := 1, false
		for !in(ch, "\x00 \r\n\u0085\u2028\u2029") {
			if ch == '!' {
				useHandle = true
				break
			}
			length++
			ch = s.peek(length)
		}
		t.hasHandle, t.handle = true, "!"
		if useHandle {
			if t.handle, err = s.scanTagHandle(); err != nil {
				return token{}, err
			}
		} else {
			s.forward(1)
		}
		if t.suffix, err = s.scanTagURI(); err != nil {
			return token{}, err
		}
	}
	if !in(s.peek(0), "\x00 \r\n\u0085\u2028\u2029") {
		return token{}, syntaxError(s.line, "expected ' ', but found %q", s.peek(0))
	}
	return t, nil
}

func (s *scanner) scanBlockScalar(folded bool) (token, error) {
	line := s.line
	s.forward(1)
	chomping, increment, err := s.scanBlockScalarIndicators()
	if err != nil {
		return token{}, err
	}
	for s.peek(0) == ' ' { // scan_block_scalar_ignored_line
		s.forward(1)
	}
	if s.peek(0) == '#' {
		for !in(s.peek(0), breakz) {
			s.forward(1)
		}
	}
	if !in(s.peek(0), breakz) {
		return token{}, syntaxError(s.line, "expected a comment or a line break, but found %q", s.peek(0))
	}
	s.scanLineBreak()
	minIndent := max(s.indent+1, 1)
	var breaks []string
	var indent int
	if increment == 0 {
		var maxIndent int
		breaks, maxIndent = s.scanBlockScalarIndentation()
		indent = max(minIndent, maxIndent)
	} else {
		indent = minIndent + increment - 1
		breaks = s.scanBlockScalarBreaks(indent)
	}
	var chunks strings.Builder
	lineBreak := ""
	for s.column == indent && s.peek(0) != 0 {
		for _, b := range breaks {
			chunks.WriteString(b)
		}
		leadingNonSpace := !in(s.peek(0), " \t")
		length := 0
		for !in(s.peek(length), breakz) {
			length++
		}
		chunks.WriteString(s.prefix(length))
		s.forward(length)
		lineBreak = s.scanLineBreak()
		breaks = s.scanBlockScalarBreaks(indent)
		if s.column != indent || s.peek(0) == 0 {
			break
		}
		if folded && lineBreak == "\n" && leadingNonSpace && !in(s.peek(0), " \t") {
			if len(breaks) == 0 {
				chunks.WriteString(" ")
			}
		} else {
			chunks.WriteString(lineBreak)
		}
	}
	if chomping != "-" {
		chunks.WriteString(lineBreak)
	}
	if chomping == "+" {
		for _, b := range breaks {
			chunks.WriteString(b)
		}
	}
	return token{kind: tScalar, value: chunks.String(), line: line}, nil
}

// scanBlockScalarIndicators is the chomping ("+", "-" or "" for None) and the indentation increment (0 for None).
func (s *scanner) scanBlockScalarIndicators() (chomping string, increment int, err error) {
	digit := func() error {
		if ch := s.peek(0); '0' <= ch && ch <= '9' {
			if ch == '0' {
				return syntaxError(s.line, "expected indentation indicator in the range 1-9, but found 0")
			}
			increment = int(ch - '0')
			s.forward(1)
		}
		return nil
	}
	switch ch := s.peek(0); {
	case ch == '+' || ch == '-':
		chomping = string(ch)
		s.forward(1)
		if err := digit(); err != nil {
			return "", 0, err
		}
	case '0' <= ch && ch <= '9':
		if err := digit(); err != nil {
			return "", 0, err
		}
		if ch := s.peek(0); ch == '+' || ch == '-' {
			chomping = string(ch)
			s.forward(1)
		}
	}
	if !in(s.peek(0), "\x00 \r\n\u0085\u2028\u2029") {
		return "", 0, syntaxError(s.line, "expected chomping or indentation indicators, but found %q", s.peek(0))
	}
	return chomping, increment, nil
}

func (s *scanner) scanBlockScalarIndentation() (chunks []string, maxIndent int) {
	for in(s.peek(0), " \r\n\u0085\u2028\u2029") {
		if s.peek(0) != ' ' {
			chunks = append(chunks, s.scanLineBreak())
		} else {
			s.forward(1)
			maxIndent = max(maxIndent, s.column)
		}
	}
	return chunks, maxIndent
}

func (s *scanner) scanBlockScalarBreaks(indent int) (chunks []string) {
	for s.column < indent && s.peek(0) == ' ' {
		s.forward(1)
	}
	for in(s.peek(0), lineBreaks) {
		chunks = append(chunks, s.scanLineBreak())
		for s.column < indent && s.peek(0) == ' ' {
			s.forward(1)
		}
	}
	return chunks
}

func (s *scanner) scanFlowScalar(double bool) (token, error) {
	line := s.line
	var chunks strings.Builder
	quote := s.peek(0)
	s.forward(1)
	if err := s.scanFlowScalarNonSpaces(double, &chunks); err != nil {
		return token{}, err
	}
	for s.peek(0) != quote {
		if err := s.scanFlowScalarSpaces(&chunks); err != nil {
			return token{}, err
		}
		if err := s.scanFlowScalarNonSpaces(double, &chunks); err != nil {
			return token{}, err
		}
	}
	s.forward(1)
	return token{kind: tScalar, value: chunks.String(), line: line}, nil
}

// escapeReplacement is Scanner.ESCAPE_REPLACEMENTS.
func escapeReplacement(ch rune) (string, bool) {
	r, ok := map[rune]string{'0': "\x00", 'a': "\x07", 'b': "\x08", 't': "\x09", '\t': "\x09", 'n': "\x0A", 'v': "\x0B",
		'f': "\x0C", 'r': "\x0D", 'e': "\x1B", ' ': "\x20", '"': "\"", '\\': "\\", '/': "/", 'N': "\u0085", '_': "\u00A0",
		'L': "\u2028", 'P': "\u2029"}[ch]
	return r, ok
}

func (s *scanner) scanFlowScalarNonSpaces(double bool, chunks *strings.Builder) error {
	for {
		length := 0
		for !in(s.peek(length), "'\"\\\x00 \t\r\n\u0085\u2028\u2029") {
			length++
		}
		if length > 0 {
			chunks.WriteString(s.prefix(length))
			s.forward(length)
		}
		ch := s.peek(0)
		switch {
		case !double && ch == '\'' && s.peek(1) == '\'':
			chunks.WriteByte('\'')
			s.forward(2)
		case double && ch == '\'' || !double && in(ch, "\"\\"):
			chunks.WriteRune(ch)
			s.forward(1)
		case double && ch == '\\':
			s.forward(1)
			if err := s.scanEscape(chunks); err != nil {
				return err
			}
		default:
			return nil
		}
	}
}

func (s *scanner) scanEscape(chunks *strings.Builder) error {
	ch := s.peek(0)
	if r, ok := escapeReplacement(ch); ok {
		chunks.WriteString(r)
		s.forward(1)
		return nil
	}
	if length, ok := map[rune]int{'x': 2, 'u': 4, 'U': 8}[ch]; ok {
		s.forward(1)
		for k := range length {
			if !in(s.peek(k), hexDigits) || s.peek(k) == 0 {
				return syntaxError(s.line, "expected escape sequence of %d hexadecimal numbers, but found %q", length, s.peek(k))
			}
		}
		code, _ := strconv.ParseUint(s.prefix(length), 16, 32)
		if code > 0x10FFFF { // chr() refuses it: a ValueError
			return syntaxError(s.line, "chr() arg not in range(0x110000)")
		}
		writeCodePoint(chunks, rune(code))
		s.forward(length)
		return nil
	}
	if in(ch, lineBreaks) {
		s.scanLineBreak()
		breaks, err := s.scanFlowScalarBreaks()
		for _, b := range breaks {
			chunks.WriteString(b)
		}
		return err
	}
	return syntaxError(s.line, "found unknown escape character %q", ch)
}

// writeCodePoint writes a code point as Python holds it: a lone surrogate (which UTF-8 cannot carry) as its own three bytes
// (WTF-8), so two different ones stay two different strings.
func writeCodePoint(chunks *strings.Builder, code rune) {
	if code >= 0xD800 && code <= 0xDFFF {
		chunks.Write([]byte{byte(0xE0 | code>>12), byte(0x80 | code>>6&0x3F), byte(0x80 | code&0x3F)})
		return
	}
	chunks.WriteRune(code)
}

func (s *scanner) scanFlowScalarSpaces(chunks *strings.Builder) error {
	length := 0
	for in(s.peek(length), " \t") {
		length++
	}
	whitespaces := s.prefix(length)
	s.forward(length)
	switch ch := s.peek(0); {
	case ch == 0:
		return syntaxError(s.line, "found unexpected end of stream")
	case in(ch, lineBreaks):
		lineBreak := s.scanLineBreak()
		breaks, err := s.scanFlowScalarBreaks()
		if err != nil {
			return err
		}
		if lineBreak != "\n" {
			chunks.WriteString(lineBreak)
		} else if len(breaks) == 0 {
			chunks.WriteByte(' ')
		}
		for _, b := range breaks {
			chunks.WriteString(b)
		}
	default:
		chunks.WriteString(whitespaces)
	}
	return nil
}

func (s *scanner) scanFlowScalarBreaks() (chunks []string, err error) {
	for {
		if p := s.prefix(3); (p == "---" || p == "...") && in(s.peek(3), blankz) {
			return chunks, syntaxError(s.line, "found unexpected document separator")
		}
		for in(s.peek(0), " \t") {
			s.forward(1)
		}
		if !in(s.peek(0), lineBreaks) {
			return chunks, nil
		}
		chunks = append(chunks, s.scanLineBreak())
	}
}

func (s *scanner) scanPlain() token {
	var chunks strings.Builder
	line := s.line
	indent := s.indent + 1
	var spaces []string
	for s.peek(0) != '#' {
		length := 0
		for {
			ch := s.peek(length)
			stops := blankz
			if s.flowLevel > 0 {
				stops += ",[]{}"
			}
			if in(ch, blankz) || ch == ':' && in(s.peek(length+1), stops) || s.flowLevel > 0 && in(ch, ",?[]{}") {
				break
			}
			length++
		}
		if length == 0 {
			break
		}
		s.allowSimpleKey = false
		for _, sp := range spaces {
			chunks.WriteString(sp)
		}
		chunks.WriteString(s.prefix(length))
		s.forward(length)
		spaces = s.scanPlainSpaces()
		if len(spaces) == 0 || s.peek(0) == '#' || s.flowLevel == 0 && s.column < indent {
			break
		}
	}
	return token{kind: tScalar, value: chunks.String(), plain: true, line: line}
}

func (s *scanner) scanPlainSpaces() []string {
	var chunks []string
	length := 0
	for s.peek(length) == ' ' {
		length++
	}
	whitespaces := s.prefix(length)
	s.forward(length)
	separator := func() bool {
		p := s.prefix(3)
		return (p == "---" || p == "...") && in(s.peek(3), blankz)
	}
	if in(s.peek(0), lineBreaks) {
		lineBreak := s.scanLineBreak()
		s.allowSimpleKey = true
		if separator() {
			return nil
		}
		var breaks []string
		for in(s.peek(0), " \r\n\u0085\u2028\u2029") {
			if s.peek(0) == ' ' {
				s.forward(1)
				continue
			}
			breaks = append(breaks, s.scanLineBreak())
			if separator() {
				return nil
			}
		}
		if lineBreak != "\n" {
			chunks = append(chunks, lineBreak)
		} else if len(breaks) == 0 {
			chunks = append(chunks, " ")
		}
		chunks = append(chunks, breaks...)
	} else if whitespaces != "" {
		chunks = append(chunks, whitespaces)
	}
	return chunks
}

func (s *scanner) scanTagHandle() (string, error) {
	if ch := s.peek(0); ch != '!' {
		return "", syntaxError(s.line, "expected '!', but found %q", ch)
	}
	length := 1
	if ch := s.peek(length); ch != ' ' {
		for isWordChar(ch) {
			length++
			ch = s.peek(length)
		}
		if ch != '!' {
			s.forward(length)
			return "", syntaxError(s.line, "expected '!', but found %q", ch)
		}
		length++
	}
	value := s.prefix(length)
	s.forward(length)
	return value, nil
}

func (s *scanner) scanTagURI() (string, error) {
	var chunks strings.Builder
	found := false
	length := 0
	ch := s.peek(length)
	for isWordChar(ch) || in(ch, ";/?:@&=+$,.!~*'()[]%") && ch != 0 {
		if ch == '%' {
			chunks.WriteString(s.prefix(length))
			s.forward(length)
			length = 0
			escaped, err := s.scanURIEscapes()
			if err != nil {
				return "", err
			}
			chunks.WriteString(escaped)
			found = true
		} else {
			length++
		}
		ch = s.peek(length)
	}
	if length > 0 {
		chunks.WriteString(s.prefix(length))
		s.forward(length)
		found = true
	}
	if !found {
		return "", syntaxError(s.line, "expected URI, but found %q", ch)
	}
	return chunks.String(), nil
}

func (s *scanner) scanURIEscapes() (string, error) {
	var codes []byte
	for s.peek(0) == '%' {
		s.forward(1)
		for k := range 2 {
			if !in(s.peek(k), hexDigits) || s.peek(k) == 0 {
				return "", syntaxError(s.line, "expected URI escape sequence of 2 hexadecimal numbers, but found %q", s.peek(k))
			}
		}
		code, _ := strconv.ParseUint(s.prefix(2), 16, 8)
		codes = append(codes, byte(code))
		s.forward(2)
	}
	if !utf8.Valid(codes) {
		return "", syntaxError(s.line, "the URI escapes are not UTF-8")
	}
	return string(codes), nil
}

func (s *scanner) scanLineBreak() string {
	ch := s.peek(0)
	if in(ch, "\r\n\u0085") && ch != 0 {
		if s.prefix(2) == "\r\n" {
			s.forward(2)
		} else {
			s.forward(1)
		}
		return "\n"
	}
	if ch == '\u2028' || ch == '\u2029' {
		s.forward(1)
		return string(ch)
	}
	return ""
}

// printable is Reader.check_printable's allowed set.
func printable(ch rune) bool {
	switch {
	case ch == 0x09, ch == 0x0A, ch == 0x0D, ch == 0x85:
		return true
	case 0x20 <= ch && ch <= 0x7E, 0xA0 <= ch && ch <= 0xD7FF, 0xE000 <= ch && ch <= 0xFFFD, 0x10000 <= ch && ch <= 0x10FFFF:
		return true
	}
	return false
}

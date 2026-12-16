package yaml

// parser is yaml.parser.Parser, state for state: each state returns the next event and sets the one after it.
type parser struct {
	s          *scanner
	tagHandles map[string]string
	state      func() (Event, error)
	states     []func() (Event, error)
}

// defaultTags is Parser.DEFAULT_TAGS.
func defaultTags() map[string]string { return map[string]string{"!": "!", "!!": "tag:yaml.org,2002:"} }

func (p *parser) push(state func() (Event, error)) { p.states = append(p.states, state) }

func (p *parser) pop() func() (Event, error) {
	state := p.states[len(p.states)-1]
	p.states = p.states[:len(p.states)-1]
	return state
}

func (p *parser) check(kinds ...tokenKind) (bool, error) { return p.s.checkToken(kinds...) }

func (p *parser) peekLine() (int, error) {
	t, err := p.s.peekToken()
	if err != nil || t == nil {
		return 0, err
	}
	return t.line, nil
}

func (p *parser) parseStreamStart() (Event, error) {
	if _, err := p.s.getToken(); err != nil {
		return Event{}, err
	}
	p.state = p.parseImplicitDocumentStart
	return Event{Kind: StreamStart}, nil
}

func (p *parser) parseImplicitDocumentStart() (Event, error) {
	explicit, err := p.check(tDirective, tDocumentStart, tStreamEnd)
	if err != nil {
		return Event{}, err
	}
	if explicit {
		return p.parseDocumentStart()
	}
	p.tagHandles = defaultTags()
	p.push(p.parseDocumentEnd)
	p.state = p.parseBlockNode
	return Event{Kind: DocumentStart}, nil
}

func (p *parser) parseDocumentStart() (Event, error) {
	for {
		end, err := p.check(tDocumentEnd)
		if err != nil {
			return Event{}, err
		}
		if !end {
			break
		}
		if _, err := p.s.getToken(); err != nil {
			return Event{}, err
		}
	}
	streamEnd, err := p.check(tStreamEnd)
	if err != nil {
		return Event{}, err
	}
	if streamEnd {
		if _, err = p.s.getToken(); err != nil {
			return Event{}, err
		}
		p.state = nil
		return Event{Kind: StreamEnd}, nil
	}
	if dirErr := p.processDirectives(); dirErr != nil {
		return Event{}, dirErr
	}
	start, err := p.check(tDocumentStart)
	if err != nil {
		return Event{}, err
	}
	if !start {
		line, _ := p.peekLine()
		return Event{}, syntaxError(line, "expected '<document start>'")
	}
	if _, err := p.s.getToken(); err != nil {
		return Event{}, err
	}
	p.push(p.parseDocumentEnd)
	p.state = p.parseDocumentContent
	return Event{Kind: DocumentStart}, nil
}

func (p *parser) parseDocumentEnd() (Event, error) {
	end, err := p.check(tDocumentEnd)
	if err != nil {
		return Event{}, err
	}
	if end {
		if _, err := p.s.getToken(); err != nil {
			return Event{}, err
		}
	}
	p.state = p.parseDocumentStart
	return Event{Kind: DocumentEnd}, nil
}

func (p *parser) parseDocumentContent() (Event, error) {
	empty, err := p.check(tDirective, tDocumentStart, tDocumentEnd, tStreamEnd)
	if err != nil {
		return Event{}, err
	}
	if empty {
		p.state = p.pop()
		return emptyScalar(), nil
	}
	return p.parseBlockNode()
}

func (p *parser) processDirectives() error {
	version := false
	p.tagHandles = map[string]string{}
	for {
		directive, err := p.check(tDirective)
		if err != nil {
			return err
		}
		if !directive {
			break
		}
		t, err := p.s.getToken()
		if err != nil {
			return err
		}
		switch t.name {
		case "YAML":
			if version {
				return syntaxError(t.line, "found duplicate YAML directive")
			}
			if t.major != 1 {
				return syntaxError(t.line, "found incompatible YAML document (version 1.* is required)")
			}
			version = true
		case "TAG":
			if _, ok := p.tagHandles[t.handle]; ok {
				return syntaxError(t.line, "duplicate tag handle %q", t.handle)
			}
			p.tagHandles[t.handle] = t.suffix
		}
	}
	for handle, prefix := range defaultTags() {
		if _, ok := p.tagHandles[handle]; !ok {
			p.tagHandles[handle] = prefix
		}
	}
	return nil
}

func (p *parser) parseBlockNode() (Event, error)                     { return p.parseNode(true, false) }
func (p *parser) parseFlowNode() (Event, error)                      { return p.parseNode(false, false) }
func (p *parser) parseBlockNodeOrIndentlessSequence() (Event, error) { return p.parseNode(true, true) }

// properties reads a node's anchor and tag, either order; hasTag false for a node with no tag.
func (p *parser) properties() (anchor, tag string, hasTag bool, err error) {
	read := func(kind tokenKind) (token, bool, error) {
		ok, checkErr := p.check(kind)
		if checkErr != nil || !ok {
			return token{}, false, checkErr
		}
		t, getErr := p.s.getToken()
		return t, getErr == nil, getErr
	}
	var tagToken token
	first, ok, err := read(tAnchor)
	if err != nil {
		return "", "", false, err
	}
	if ok {
		anchor = first.value
		if tagToken, hasTag, err = read(tTag); err != nil {
			return "", "", false, err
		}
	} else {
		if tagToken, hasTag, err = read(tTag); err != nil {
			return "", "", false, err
		}
		if hasTag {
			second, found, err := read(tAnchor)
			if err != nil {
				return "", "", false, err
			}
			if found {
				anchor = second.value
			}
		}
	}
	if !hasTag {
		return anchor, "", false, nil
	}
	if !tagToken.hasHandle {
		return anchor, tagToken.suffix, true, nil
	}
	prefix, known := p.tagHandles[tagToken.handle]
	if !known {
		return "", "", false, syntaxError(tagToken.line, "found undefined tag handle %q", tagToken.handle)
	}
	return anchor, prefix + tagToken.suffix, true, nil
}

func (p *parser) parseNode(block, indentlessSequence bool) (Event, error) {
	alias, err := p.check(tAlias)
	if err != nil {
		return Event{}, err
	}
	if alias {
		t, getErr := p.s.getToken()
		if getErr != nil {
			return Event{}, getErr
		}
		p.state = p.pop()
		return Event{Kind: Alias, Anchor: t.value}, nil
	}
	anchor, tag, hasTag, err := p.properties()
	if err != nil {
		return Event{}, err
	}
	implicit := !hasTag || tag == "!"
	start := Event{Anchor: anchor, Tag: tag, Implicit: implicit}
	if indentlessSequence {
		entry, checkErr := p.check(tBlockEntry)
		if checkErr != nil {
			return Event{}, checkErr
		}
		if entry {
			start.Kind = SequenceStart
			p.state = p.parseIndentlessSequenceEntry
			return start, nil
		}
	}
	t, err := p.s.peekToken()
	if err != nil {
		return Event{}, err
	}
	if t == nil { // no token left (peek_token gives None): the stream ended where a node was expected
		return Event{}, syntaxError(p.s.line, "expected the node content")
	}
	switch {
	case t.kind == tScalar:
		scalar, err := p.s.getToken()
		if err != nil {
			return Event{}, err
		}
		event := Event{Kind: Scalar, Anchor: anchor, Tag: tag, Value: scalar.value}
		switch {
		case scalar.plain && !hasTag || tag == "!":
			event.PlainImplicit = true
		case !hasTag:
			event.QuotedImplicit = true
		}
		p.state = p.pop()
		return event, nil
	case t.kind == tFlowSequenceStart:
		start.Kind = SequenceStart
		p.state = p.parseFlowSequenceFirstEntry
	case t.kind == tFlowMappingStart:
		start.Kind = MappingStart
		p.state = p.parseFlowMappingFirstKey
	case block && t.kind == tBlockSequenceStart:
		start.Kind = SequenceStart
		p.state = p.parseBlockSequenceFirstEntry
	case block && t.kind == tBlockMappingStart:
		start.Kind = MappingStart
		p.state = p.parseBlockMappingFirstKey
	case anchor != "" || hasTag: // an empty scalar may carry a tag or an anchor
		p.state = p.pop()
		return Event{Kind: Scalar, Anchor: anchor, Tag: tag, PlainImplicit: implicit}, nil
	default:
		return Event{}, syntaxError(t.line, "expected the node content")
	}
	return start, nil
}

func (p *parser) parseBlockSequenceFirstEntry() (Event, error) {
	if _, err := p.s.getToken(); err != nil {
		return Event{}, err
	}
	return p.parseBlockSequenceEntry()
}

// entry reads the indicator of an entry (BLOCK-ENTRY, KEY, VALUE) when it is next: then the node after it, or an empty scalar
// when one of empties follows, with next as the state after the node.
func (p *parser) entry(indicator tokenKind, next func() (Event, error), node func() (Event, error),
	empties ...tokenKind) (Event, bool, error) {
	found, err := p.check(indicator)
	if err != nil || !found {
		return Event{}, false, err
	}
	if _, err = p.s.getToken(); err != nil {
		return Event{}, false, err
	}
	empty, err := p.check(empties...)
	if err != nil {
		return Event{}, false, err
	}
	if empty {
		p.state = next
		return emptyScalar(), true, nil
	}
	p.push(next)
	event, err := node()
	return event, true, err
}

func (p *parser) parseBlockSequenceEntry() (Event, error) {
	if event, ok, err := p.entry(tBlockEntry, p.parseBlockSequenceEntry, p.parseBlockNode, tBlockEntry, tBlockEnd); ok || err != nil {
		return event, err
	}
	return p.blockEnd(SequenceEnd)
}

// blockEnd reads the BLOCK-END a block collection ends with.
func (p *parser) blockEnd(kind Kind) (Event, error) {
	end, err := p.check(tBlockEnd)
	if err != nil {
		return Event{}, err
	}
	if !end {
		line, _ := p.peekLine()
		return Event{}, syntaxError(line, "expected <block end>")
	}
	if _, err := p.s.getToken(); err != nil {
		return Event{}, err
	}
	p.state = p.pop()
	return Event{Kind: kind}, nil
}

func (p *parser) parseIndentlessSequenceEntry() (Event, error) {
	if event, ok, err := p.entry(tBlockEntry, p.parseIndentlessSequenceEntry, p.parseBlockNode,
		tBlockEntry, tKey, tValue, tBlockEnd); ok || err != nil {
		return event, err
	}
	p.state = p.pop()
	return Event{Kind: SequenceEnd}, nil
}

func (p *parser) parseBlockMappingFirstKey() (Event, error) {
	if _, err := p.s.getToken(); err != nil {
		return Event{}, err
	}
	return p.parseBlockMappingKey()
}

func (p *parser) parseBlockMappingKey() (Event, error) {
	if event, ok, err := p.entry(tKey, p.parseBlockMappingValue, p.parseBlockNodeOrIndentlessSequence,
		tKey, tValue, tBlockEnd); ok || err != nil {
		return event, err
	}
	return p.blockEnd(MappingEnd)
}

func (p *parser) parseBlockMappingValue() (Event, error) {
	if event, ok, err := p.entry(tValue, p.parseBlockMappingKey, p.parseBlockNodeOrIndentlessSequence,
		tKey, tValue, tBlockEnd); ok || err != nil {
		return event, err
	}
	p.state = p.parseBlockMappingKey
	return emptyScalar(), nil
}

func (p *parser) parseFlowSequenceFirstEntry() (Event, error) {
	if _, err := p.s.getToken(); err != nil {
		return Event{}, err
	}
	return p.parseFlowSequenceEntry(true)
}

func (p *parser) parseFlowSequenceNext() (Event, error) { return p.parseFlowSequenceEntry(false) }

// flowSeparator reads the ',' between flow entries; an error when it is missing.
func (p *parser) flowSeparator() error {
	entry, err := p.check(tFlowEntry)
	if err != nil {
		return err
	}
	if !entry {
		line, _ := p.peekLine()
		return syntaxError(line, "expected ',' or the end of the flow collection")
	}
	_, err = p.s.getToken()
	return err
}

func (p *parser) parseFlowSequenceEntry(first bool) (Event, error) {
	end, err := p.check(tFlowSequenceEnd)
	if err != nil {
		return Event{}, err
	}
	if !end {
		if !first {
			if err := p.flowSeparator(); err != nil {
				return Event{}, err
			}
		}
		key, err := p.check(tKey)
		if err != nil {
			return Event{}, err
		}
		if key {
			p.state = p.parseFlowSequenceEntryMappingKey
			return Event{Kind: MappingStart, Implicit: true}, nil
		}
		if end, err = p.check(tFlowSequenceEnd); err != nil {
			return Event{}, err
		}
		if !end {
			p.push(p.parseFlowSequenceNext)
			return p.parseFlowNode()
		}
	}
	if _, err := p.s.getToken(); err != nil {
		return Event{}, err
	}
	p.state = p.pop()
	return Event{Kind: SequenceEnd}, nil
}

func (p *parser) parseFlowSequenceEntryMappingKey() (Event, error) {
	if _, err := p.s.getToken(); err != nil {
		return Event{}, err
	}
	empty, err := p.check(tValue, tFlowEntry, tFlowSequenceEnd)
	if err != nil {
		return Event{}, err
	}
	if empty {
		p.state = p.parseFlowSequenceEntryMappingValue
		return emptyScalar(), nil
	}
	p.push(p.parseFlowSequenceEntryMappingValue)
	return p.parseFlowNode()
}

func (p *parser) parseFlowSequenceEntryMappingValue() (Event, error) {
	if event, ok, err := p.entry(tValue, p.parseFlowSequenceEntryMappingEnd, p.parseFlowNode,
		tFlowEntry, tFlowSequenceEnd); ok || err != nil {
		return event, err
	}
	p.state = p.parseFlowSequenceEntryMappingEnd
	return emptyScalar(), nil
}

func (p *parser) parseFlowSequenceEntryMappingEnd() (Event, error) {
	p.state = p.parseFlowSequenceNext
	return Event{Kind: MappingEnd}, nil
}

func (p *parser) parseFlowMappingFirstKey() (Event, error) {
	if _, err := p.s.getToken(); err != nil {
		return Event{}, err
	}
	return p.parseFlowMappingKey(true)
}

func (p *parser) parseFlowMappingNext() (Event, error) { return p.parseFlowMappingKey(false) }

func (p *parser) parseFlowMappingKey(first bool) (Event, error) {
	end, err := p.check(tFlowMappingEnd)
	if err != nil {
		return Event{}, err
	}
	if !end {
		if !first {
			if sepErr := p.flowSeparator(); sepErr != nil {
				return Event{}, sepErr
			}
		}
		if event, ok, entryErr := p.entry(tKey, p.parseFlowMappingValue, p.parseFlowNode,
			tValue, tFlowEntry, tFlowMappingEnd); ok || entryErr != nil {
			return event, entryErr
		}
		if end, err = p.check(tFlowMappingEnd); err != nil {
			return Event{}, err
		}
		if !end {
			p.push(p.parseFlowMappingEmptyValue)
			return p.parseFlowNode()
		}
	}
	if _, err := p.s.getToken(); err != nil {
		return Event{}, err
	}
	p.state = p.pop()
	return Event{Kind: MappingEnd}, nil
}

func (p *parser) parseFlowMappingValue() (Event, error) {
	if event, ok, err := p.entry(tValue, p.parseFlowMappingNext, p.parseFlowNode,
		tFlowEntry, tFlowMappingEnd); ok || err != nil {
		return event, err
	}
	p.state = p.parseFlowMappingNext
	return emptyScalar(), nil
}

func (p *parser) parseFlowMappingEmptyValue() (Event, error) {
	p.state = p.parseFlowMappingNext
	return emptyScalar(), nil
}

// emptyScalar is Parser.process_empty_scalar: a plain, untagged, empty scalar (null).
func emptyScalar() Event { return Event{Kind: Scalar, PlainImplicit: true} }

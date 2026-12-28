"""The newer ways to write a Metal entry point, said in the older one that the compiler reads: `kernel void a(...) {`.

Apple's Metal Shading Language Specification 4.1, sections 5.1 (`[[kernel]]`, `[[vertex]]`, `[[fragment]]`), 5.1.10 (`[[host_name("...")]]`) and
5.1.11 (a template and its instances). Only text is moved here, and no type is guessed:

- `[[kernel]] void a(...) {` gets the word `kernel` before its return type; `[[host_name("b")]] kernel void a(...) {` gets the name b.
- An instance, `template [[host_name("b")]] [[kernel]] decltype(a<float>) a<float>;`, becomes `kernel void b(...) { return a<float>(...); }`. The parameters
  are the template's with its arguments put in, and the template stays an ordinary one: the compiler makes it as it makes every other template.
- A function that is only declared loses the word: the one with a body is the entry point.

What does not fit stays as it is written, and front.py names it as missing. Every line stays on its line."""
import re

STAGE = re.compile(r'\b(kernel|vertex|fragment)\b')
ATTRIBUTE = re.compile(r'\[\[(.*?)\]\]|\b__attribute__\s*\(\(.*?\)\)', re.S)
# half, short and ushort are computed in 32 bits, so that a template cannot tell them from float, int and uint: an instance over one of them is left out
NARROW = r'(?:packed_)?(?:half|bfloat|u?short)[234]?|(?:half|bfloat)[234]x[234]|(?:vector|simd|matrix)_(?:half|bfloat|u?short)\w*|u?int16_t|float16_t'
SCALAR = r'bool|u?char|u?int|u?long|float'


# A template may take a function, `void (*get)(...)`. The compiler takes it as `void (&get)(...)`, when it is asked to; front.py looks that no call through a pointer comes of it.
POINTERS = '_Pragma("OPENCL EXTENSION __cl_clang_function_pointers : enable") '


class Left(Exception):
    """This function is not said in the older form; the message says why."""


class Narrow(Exception):
    """An instance (its name) over a type of 16 bits (the type), or one that the compiler did not make (None)"""


def blank(match): return re.sub(r'[^\n]', ' ', match[0])


def match(text, at, step=1):
    """Where the bracket at AT closes, or, with STEP -1, where it opens"""
    one = text[at]; other = dict(zip('(<{)>}', ')>}(<{'))[one]; depth = 0
    while 0 <= at < len(text):
        depth += (text[at] == one) - (text[at] == other)
        if not depth: return at
        at += step
    raise Left('unbalanced ' + one)


def split(text):
    """[(start, end)] of the parts of TEXT between the commas that stand in no bracket"""
    out, depth, start = [], 0, 0
    for i, c in enumerate(text + ','):
        depth += (c in '(<[{') - (c in ')>]}')
        if c == ',' and depth == 0 or i == len(text): out.append((start, i)); start = i + 1
    return [(a, b) for a, b in out if text[a:b].strip()]


class Head:
    """What stands before a `{` or a `;`. PLAIN is it without attributes and comments, every place kept; STAGES and HOST come from its attributes"""
    def __init__(self, text, masked, start, end):
        self.start, self.text, masked = start, text[start:end], masked[start:end]
        self.plain, self.stages, self.host = ATTRIBUTE.sub(blank, masked), set(), None
        own = re.match(r'\s*template\s*(?=<)', self.plain); begin = match(self.plain, own.end()) if own else 0
        self.paren = re.sub(r'\bdecltype\s*\([^()]*\)', blank, self.plain).find('(', begin)         # where the parameters begin
        for found in ATTRIBUTE.finditer(masked):
            if found[1] is None or 0 <= self.paren < found.start(): continue
            for a, b in split(found[1]):
                item = found[1][a:b].strip()
                if STAGE.fullmatch(item): self.stages.add(item)
                if re.match(r'host_name\s*\(', item): self.host = ''.join(re.findall(r'"([^"]*)"', self.text[found.start(1) + a:found.start(1) + b]))
        self.word = STAGE.search(self.plain, 0, self.paren if self.paren >= 0 else len(self.plain))
        if self.word: self.stages.add(self.word[1])

    def stage(self):
        if len(self.stages) != 1: raise Left('no stage of its own')
        return next(iter(self.stages))

    def name(self, own):
        name = own if self.host is None else self.host
        if not re.fullmatch(r'[A-Za-z_]\w*', name): raise Left('its name is no word: ' + name)
        return name

    def parameters(self, paren):
        """[(what it is, its name or None, its attributes)] of the list that opens at PAREN"""
        out, end = [], match(self.plain, paren)
        for a, b in split(self.plain[paren + 1:end]):
            a, b = a + paren + 1, b + paren + 1; plain = ' '.join(self.plain[a:b].split())
            if plain == 'void': continue
            if '=' in plain or '...' in plain: raise Left('a parameter with a default or a pack')
            named = re.fullmatch(r'(.*[\w>*&]\s*[\s*&])(\w+)((?:\s*\[[^\]]*\])*)', plain)
            if named and not re.sub(r'\b(?:const|volatile|device|constant|thread|threadgroup|typename|struct)\b', '', named[1]).strip(): named = None        # `device Uniforms`
            attributes = ' '.join(' '.join(m[0].split()) for m in ATTRIBUTE.finditer(self.text[a:b]) if m[1] is not None)
            out.append((named[1].strip() if named else plain, named[2] if named else None, named[3] if named else '', attributes))
        return out


def template(head):
    """A template of an entry point; OWN are its own parameters, [(name or None, whether a type, default or None)], and FUNCTIONS the places where one of them is a function"""
    plain = head.plain; begin = plain.index('<'); end = match(plain, begin); own = []
    for a, b in split(plain[begin + 1:end]):
        part = ' '.join(plain[begin + 1:end][a:b].split())
        m = re.fullmatch(r'(typename|class)\b\s*(\w+)?\s*(?:=\s*(.*))?', part) or re.fullmatch(r'()[\w:\s]+\(\s*[*&]\s*(\w+)\s*\)\s*\([^=]*\)\s*(?:=\s*(.*))?', part) or re.fullmatch(r'()[\w:]+(?:\s*<.*>)?(?:\s+(\w+))?\s*(?:=\s*(.*))?', part)
        if '...' in part or part.startswith('template') or not m: raise Left('template parameters of this kind')
        own.append((m[2], bool(m[1]), m[3]))
    paren = head.paren
    m = re.fullmatch(r'(.*?)(\w+)\s*', STAGE.sub(blank, plain[end + 1:paren]), re.S) if paren > 0 else None
    if not m: raise Left('no function')
    functions = [begin + m.start(1) for m in re.finditer(r'\(\s*([*&])\s*\w+\s*\)\s*\(', plain[begin:end])]
    return dict(functions=functions, name=m[2], own=own, back=' '.join(m[1].split()), parameters=head.parameters(paren), stage=head.stage())


def put_in(text, values):
    """TEXT with the arguments of a template in the places of its parameters"""
    text = re.sub(r'(?<![\w.])(?<!::)(?:%s)\b' % '|'.join(map(re.escape, values)), lambda m: values[m[0]], text) if values else text
    text = re.sub(r'\b(?:metal\s*::\s*)?vec\s*<\s*(%s)\s*,\s*([234])\s*>' % SCALAR, r'\1\2', text)
    return re.sub(r'\b(?:metal\s*::\s*)?matrix\s*<\s*float\s*,\s*([234])\s*,\s*([234])\s*>', r'float\1x\2', text)


def instance(head, templates, narrow, without=()):
    """`template ... a<float>;` or `template ... void a(device float *);` as an entry point of its own"""
    plain = re.sub(r'^(\s*)template\b', blank, head.plain); end = len(plain.rstrip()); given = arguments = None
    if plain[:end].endswith(')'):
        paren = match(plain, end - 1, -1)
        if re.search(r'\bdecltype\s*$', plain[:paren]): raise Left('no function')
        given = head.parameters(paren); end = len(plain[:paren].rstrip())
    if plain[:end].endswith('>'):
        begin = match(plain, end - 1, -1); arguments = [' '.join(plain[begin + 1:end - 1][a:b].split()) for a, b in split(plain[begin + 1:end - 1])]; end = len(plain[:begin].rstrip())
    called = re.search(r'(?:\w+\s*::\s*)*(\w+)$', plain[:end])
    if not called or given is None and arguments is None: raise Left('no function')
    found = [t for t in templates.get(called[1], []) if given is None or len(t['parameters']) == len(given)]
    if len(found) != 1: raise Left('%d templates of this name' % len(found))
    found, = found
    if head.stages and head.stage() != found['stage']: raise Left('another stage than its template')
    name = head.name(called[1]); values, complete = {}, True
    if len(arguments or []) > len(found['own']): raise Left('too many arguments')
    for (own, is_type, default), value in zip(found['own'], [*(arguments or []), *[None] * len(found['own'])]):
        if value is None and default is not None: value = put_in(default, values)
        if value is None: complete = False; continue
        if own: values[own] = value if is_type or re.fullmatch(r'[\w:]+', value) else '(%s)' % value
    if given is None and not complete: raise Left('arguments are missing')
    if name in without: raise Narrow(name, None)
    small = next((value for value in values.values() if narrow(value)), None) or next((one[0] for one, its in zip(given or [], found['parameters']) if narrow(one[0]) and not narrow(its[0])), None)
    if small: raise Narrow(name, small)
    declared, passed = [], []
    for i, (what, own, extent, attributes) in enumerate(found['parameters']):
        own = own or 'fl_%d' % i; passed.append(own)
        if given and (given[i][2] or extent): raise Left('an array as a parameter')
        declared.append(' '.join(filter(None, [given[i][0] if given else put_in(what, values), own + put_in(extent, values), given and given[i][3] or put_in(attributes, values)])))
    call = plain[called.start():end] + '<%s>' % ', '.join(arguments or [])        # with `<>` an ordinary function of this name is not taken
    if not complete and not given: raise Left('arguments are missing')
    return name, '%s %s %s(%s) { return %s(%s); }' % (found['stage'], put_in(found['back'], values) if arguments is not None or not values else found['back'], name, ', '.join(declared), ' '.join(call.split()), ', '.join(passed))


def place(text, at):
    """The line of the preprocessor that says where AT lies: `# 7 "a.metal"`"""
    marks = list(re.finditer(r'^[ \t]*#[ \t]*(?:line[ \t]+)?(\d+)([ \t]+"[^"\n]*")?[^\n]*\n', text[:at], re.M))
    return '# %d%s' % (int(marks[-1][1]) + text.count('\n', marks[-1].end(), at), marks[-1][2] or '') if marks else '# %d' % (text.count('\n', 0, at) + 1)


def lines(text, first, last):
    """(file, line, line) of what lies between two places of a text after the preprocessor"""
    a, b = (re.fullmatch(r'# (\d+)(?:\s+"(.*)")?', place(text, at)) for at in (first, last))
    return a[2] or '', int(a[1]), int(b[1])


def older(text, masked, narrow, make=True, without=None, seen=None):
    """(TEXT with its entry points in the older form, [(name, type)] of the instances that are left out because this type of theirs has 16 bits). MASKED is TEXT without comments,
    strings and lines of the preprocessor, every place kept; NARROW says whether a type has 16 bits. Without MAKE nothing becomes an entry point by this:
    the ones in the older form stay, and the rest is what a compiler reads as ordinary functions. WITHOUT are the names of instances that the compiler did not make; every other one then gets
    a line of its own, in which what the compiler says names it (macros write hundreds of them into one). A function in the older form whose name is in it is taken out too. SEEN gets
    (name, start, end) of each function that is an entry point by itself."""
    edits, templates, left, scopes, at, pointers = [], {}, [], [], 0, False
    for stop in iter(lambda: re.compile(r'[;{}]').search(masked, at), None):
        start, at = at, stop.end()
        if stop[0] == '}': scopes[-1:] = []; continue
        inside = re.search(r'(?:^|\s)namespace\b\s*([\w:]*)\s*$|\bextern\s*"C"\s*$', ATTRIBUTE.sub(blank, masked[start:stop.start()])) if stop[0] == '{' else None
        if inside: scopes.append(inside[1] or ''); continue
        try:
            if stop[0] == '{': at = match(masked, stop.start()) + 1
            head = Head(text, masked, start, stop.start())
            if not head.stages and head.host is None: continue
            no_word = [(start + head.word.start(), start + head.word.end(), ' ' * len(head.word[0]))] if head.word else []
            if re.match(r'\s*template\s*<', head.plain):
                if re.match(r'\s*template\s*<\s*>', head.plain): continue
                edits += no_word
                if stop[0] == '{':
                    made = template(head); templates.setdefault(made['name'], []).append(made)
                    if made['functions'] and not pointers: pointers = True; edits.append((start + len(head.plain) - len(head.plain.lstrip()),) * 2 + (POINTERS,))
                    edits += [(start + star, start + star + 1, '&') for star in made['functions']]
            elif re.match(r'\s*template\b', head.plain):
                if stop[0] != ';': continue
                first = start + len(head.plain) - len(head.plain.lstrip()); lines = '\n' * masked.count('\n', first, stop.start()); new = None
                try:
                    if any(scopes) and head.host is None: raise Left('its name has its namespace in it')
                    if make: _, new = instance(head, templates, narrow, without or ())
                    if new and without is not None: new = '\n%s\n%s\n' % (new, place(text, first))
                except Narrow as one: left.append(one.args)
                finally: edits.append((first, stop.start(), (new or '') + lines))       # what is not made is named by front.py
            elif head.paren > 0 and '=' not in head.plain[:head.paren]:
                own = re.search(r'(\w+)\s*$', head.plain[:head.paren])
                if not own or own[1] in head.stages: continue
                if stop[0] == ';': edits += no_word; continue
                called = own[1] if head.host is None else head.name(own[1])
                if seen is not None: seen.append((called, start + len(head.plain) - len(head.plain.lstrip()), at))
                if without and called in without:
                    left.append((called, None)); edits.append((start, at, blank([text[start:at]]))); continue
                if head.word and head.host is None or not make: continue
                stage, name = head.stage(), head.name(own[1])
                if any(scopes) and head.host is None: continue
                if name != own[1]: edits.append((start + own.start(1), start + own.end(1), name))
                if not head.word:
                    before = re.match(r'\s*(?:extern\s*"C"\s*)?', head.plain).end(); edits.append((start + before, start + before, stage + ' '))
        except Left: pass
    for a, b, new in sorted(edits, reverse=True): text = text[:a] + new + text[b:]
    return text, left

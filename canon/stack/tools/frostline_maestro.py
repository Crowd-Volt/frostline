"""frostline_maestro.py (lab 4 t77, L4-0220): the parts of Maestro's flow semantics that need no device, for `frostline test flow`.

- Variables: `${NAME}` and `${expression}`. Lookup order, Maestro's (its test "Case 162"): what is set later wins. That is the header of a flow that
  another one runs, then the `env` of the runFlow that runs it, outward, then the flow's own header, then the call's -e and --env-file. An unset
  name fails the step (it never becomes the text "undefined"), but is undefined where an expression asks for it (`X || "y"`).
- Expressions: a JavaScript subset, evaluated here without a JS engine: literals (strings, numbers, regex, true / false /
  null / undefined), names, `maestro.copiedText` / `maestro.platform` / `output.X`, member access, calls of String, Number,
  Boolean, parseInt, parseFloat, and the string methods replace (string or regex, flags g/i), toLowerCase, toUpperCase,
  trim, includes, startsWith, endsWith, slice, substring, indexOf, split; `.length`; unary ! and -; * / %; + (concatenation
  as in JS); comparisons; === !== == !=; && || (JS short-circuit values); ?: ; parentheses. Anything else fails with a clear
  message, so a flow never runs on a guess.
  From a flow's first runScript or evalScript on, its expressions are JavaScript, worked out where its scripts keep `output`:
  the contained worker of frostline_flow_script.py.
- Relative selectors (Maestro's below / above / leftOf / rightOf / childOf): filter view-tree nodes by their frames.
"""
import hashlib
import json
import unicodedata
import re
from pathlib import Path


class ExprError(Exception):
    pass


class NotSet(ExprError):
    """a name that nothing gives a value"""

    def __init__(self, name: str) -> None:
        super().__init__(f'variable {name} is not set (-e {name}=..., --env-file, a runFlow env, or the flow header env)')


class Undefined:
    def __repr__(self):
        return 'undefined'

    def __bool__(self):
        return False


UNDEFINED = Undefined()
LITERALS = {'true': True, 'false': False, 'null': None, 'undefined': UNDEFINED}   # lab 4 L4-0253


# ------------------------------------------------------------------------------------------------ environment

NO_SECRET = re.compile(r'(?!.*(KEY|TOKEN|SECRET|PASSWORD))MAESTRO_(CLI_|DRIVER_|DEVICE_|DISABLE_|SHARD_|XCODEBUILD_|FILENAME$|OPTS$|VERSION$)')   # what sets Maestro up, and run_names


def run_names(flow: Path, device: str | None, given: dict[str, str]) -> dict[str, str]:
    """what Maestro tells every flow about its run. The device's identifier is the one that `frostline simctl list` prints. The shard is the number of
    the device among those of `test flow DIR --devices N`, which GIVEN has from the suite; else it is the first"""
    raw = bytearray(hashlib.sha1(b'frostline simulator ' + (device or '').encode(), usedforsecurity=False).digest()[:16])
    raw[6], raw[8] = raw[6] & 0x0f | 0x50, raw[8] & 0x3f | 0x80
    return {'MAESTRO_FILENAME': flow.stem, 'MAESTRO_DEVICE_UDID': re.sub(r'^(.{8})(.{4})(.{4})(.{4})', r'\1-\2-\3-\4-', raw.hex().upper()),
            'MAESTRO_SHARD_ID': given.get('MAESTRO_SHARD_ID', '1'), 'MAESTRO_SHARD_INDEX': given.get('MAESTRO_SHARD_INDEX', '0')}


class Env:
    """scoped variables, the innermost first: a subflow's header > its runFlow's env > the flow's header > the call's (-e) > what PROCESS says. This process belongs to Frostline's service, so its
    own environment (USER, HOME) is nothing a flow may read: PROCESS is empty unless given"""

    def __init__(self, cli=None, process=None):
        self.cli = dict(cli or {})
        self.process = process or {}
        self.scopes = []   # innermost last

    def child(self, env):
        e = Env(self.cli, self.process)
        e.scopes = self.scopes + [dict(env or {})]
        return e

    def values(self, env: dict[str, object] | None, scope: dict[str, object]) -> dict[str, object]:
        """the values of an `env:` map, each ${...} of them read by what stands outside of the map, as Maestro does (`USER: ${USER || "ada"}`). One
        that needs a name which is not set is no fault until a step reads it"""
        out: dict[str, object] = {}
        for name, value in (env or {}).items():
            try:
                out[name] = substitute(value, self, scope)
            except NotSet as e:
                out[name] = e
            except ExprError as e:
                raise ExprError(f'env {name}: {e}') from None
        return out

    def get(self, name):
        for scope in reversed(self.scopes):
            if name in scope:
                if isinstance(scope[name], NotSet):
                    raise scope[name]
                return scope[name]
        if name in self.cli:
            return self.cli[name]
        if name in self.process:
            return self.process[name]
        raise KeyError(name)

    def visible(self) -> dict[str, object]:
        """what a script of the flow sees as names: the flow's own values and the call's, never the environment of this process"""
        out: dict[str, object] = {k: v for k, v in self.cli.items() if not k.startswith('FROSTLINE_')}
        for scope in self.scopes:
            out.update(scope)
        return {k: v for k, v in out.items() if not isinstance(v, NotSet)}

    def overruled(self, header: dict[str, object]) -> set[str]:
        """the names that the call or the runFlow gives a value and a flow's HEADER, as `values` read it here, another one"""
        given = {name for name, value in {**self.cli, **(self.scopes[-1] if self.scopes else {})}.items() if not isinstance(value, NotSet)}
        return {name for name, value in header.items() if name in given and not isinstance(value, NotSet) and to_text(value) != to_text(self.get(name))}

    def secret_values(self):
        """values from -e, --env-file and the shell's MAESTRO_ names: redacted wherever a report could show them; FROSTLINE_* are Frostline's own
        flow options, and NO_SECRET are Maestro's: a `true` or a `1` of theirs says nothing, and hiding it would hide every other"""
        return [str(v) for k, v in self.cli.items() if v not in (None, '') and not k.startswith('FROSTLINE_') and not NO_SECRET.match(k)]


IDENT = re.compile(r'\s*([A-Za-z_$][A-Za-z0-9_$]*)\s*')


def substitute(value, env, scope_extra=None):
    """${...} in a string (deep for dict / list values). A string that is exactly one ${...} keeps the expression's value
    type (a boolean for assertTrue); otherwise every ${...} becomes text."""
    if isinstance(value, dict):
        return {k: substitute(v, env, scope_extra) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, env, scope_extra) for v in value]
    if not isinstance(value, str) or '${' not in value:
        return value
    parts, i, out_parts, whole = [], 0, [], None
    for m in _expr_spans(value):
        out_parts.append(value[i:m[0]])
        v = evaluate(value[m[0] + 2:m[1] - 1], env, scope_extra)
        if m[0] == 0 and m[1] == len(value):
            whole = v
        out_parts.append(to_text(v))
        i = m[1]
    out_parts.append(value[i:])
    return whole if whole is not None and not isinstance(whole, str) else ''.join(out_parts)


def _expr_spans(s):
    """(start, end) of each ${...}, braces balanced and string literals respected"""
    spans, i = [], 0
    while True:
        j = s.find('${', i)
        if j < 0:
            return spans
        depth, k, quote = 1, j + 2, None
        while k < len(s) and depth:
            c = s[k]
            if quote:
                if c == '\\':
                    k += 1
                elif c == quote:
                    quote = None
            elif c in '\'"`':
                quote = c
            elif c == '{':
                depth += 1
            elif c == '}':
                depth -= 1
            k += 1
        if depth:
            raise ExprError(f'unclosed ${{ at character {j + 1:d}')
        spans.append((j, k))
        i = k


def expressions(value: str) -> list[str]:
    """the JavaScript in each ${...} of VALUE"""
    return [value[start + 2:end - 1] for start, end in _expr_spans(value)]


def names_used(value: object, lenient: bool = False) -> set[str]:
    """Variable names a flow value reads for the dry-run inventory. LENIENT: the flow has scripts, so a ${...} may be JavaScript that is not read here."""
    out, seen = set(), set()
    nodes = 0

    def visit(item: object, depth: int) -> None:
        nonlocal nodes
        nodes += 1
        if nodes > 50_000 or depth > 64:
            raise ExprError('flow variable inventory exceeds traversal limit')
        if isinstance(item, (dict, list)):
            identity = id(item)
            if identity in seen:
                return
            seen.add(identity)
            for child in [v for k, v in item.items() if k != 'evalScript'] if isinstance(item, dict) else item:
                visit(child, depth + 1)
        elif isinstance(item, str) and '${' in item:
            for start, end in _expr_spans(item):
                try:
                    out.update(token[1] for token in _tokens(item[start + 2:end - 1]) if token[0] == 'name')
                except ExprError:
                    if not lenient:
                        raise
    visit(value, 0)
    return out


def is_plain(expr):
    return IDENT.fullmatch(expr) is not None


def to_text(v):
    if v is True:
        return 'true'
    if v is False:
        return 'false'
    if v is None:
        return 'null'
    if v is UNDEFINED:
        return 'undefined'
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, list):
        return ','.join(to_text(x) for x in v)
    return str(v)


# ------------------------------------------------------------------------------------------------ JS subset

TOKEN = re.compile(r'''\s*(?:
    (?P<num>\d+(?:\.\d+)?)|
    (?P<str>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\$])*`)|
    (?P<name>[A-Za-z_$][A-Za-z0-9_$]*)|
    (?P<op>===|!==|==|!=|<=|>=|&&|\|\||[-+*/%!<>?:.,()\[\]])
)''', re.X)


def _tokens(src):
    out, i, prev = [], 0, None
    while i < len(src):
        if src[i].isspace():
            i += 1
            continue
        if src[i] == '/' and (prev is None or (prev[0] == 'op' and prev[1] not in (')', ']'))):   # a regex literal
            m = re.compile(r'/((?:\\.|\[(?:\\.|[^\]])*\]|[^/\\\n\[])+)/([gimsuy]*)').match(src, i)
            if not m:
                raise ExprError('bad regex at %d' % i)
            prev = ('re', (m.group(1), m.group(2)))
            out.append(prev)
            i = m.end()
            continue
        m = TOKEN.match(src, i)
        if not m or m.end() == i:
            raise ExprError(f'unexpected token at character {i + 1:d}')
        kind = m.lastgroup
        prev = (kind, m.group(kind))
        out.append(prev)
        i = m.end()
    return out


def _unquote(s):
    body = s[1:-1]
    return re.sub(r'\\(.)', lambda m: {'n': '\n', 't': '\t', 'r': '\r'}.get(m.group(1), m.group(1)), body)


BINARY = {'||': 1, '&&': 2, '===': 3, '!==': 3, '==': 3, '!=': 3, '<': 4, '>': 4, '<=': 4, '>=': 4, '+': 5, '-': 5, '*': 6, '/': 6, '%': 6}


class _Parser:
    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self, v=None):
        if self.i >= len(self.t):
            return None
        tok = self.t[self.i]
        return tok if v is None or tok[1] == v else None

    def take(self, v=None):
        tok = self.peek()
        if tok is None or (v is not None and tok[1] != v):
            raise ExprError('expected %r' % v if v else 'unexpected end')
        self.i += 1
        return tok

    def parse(self):
        node = self.ternary()
        if self.peek() is not None:
            raise ExprError('unexpected %r' % (self.peek()[1],))
        return node

    def ternary(self):
        cond = self.binary(1)
        if self.peek('?'):
            self.take('?')
            a = self.ternary()
            self.take(':')
            return ('?', cond, a, self.ternary())
        return cond

    def binary(self, level):
        left = self.unary()
        while True:
            tok = self.peek()
            if not tok or tok[0] != 'op' or BINARY.get(tok[1], 0) < level:
                return left
            op = self.take()[1]
            left = ('bin', op, left, self.binary(BINARY[op] + 1))

    def unary(self):
        if self.peek('!'):
            self.take()
            return ('not', self.unary())
        if self.peek('-'):
            self.take()
            return ('neg', self.unary())
        return self.postfix(self.primary())

    def primary(self):
        tok = self.take()
        kind, v = tok
        if kind == 'num':
            return ('lit', float(v) if '.' in v else int(v))
        if kind == 'str':
            return ('lit', _unquote(v))
        if kind == 're':
            return ('re', v)
        if kind == 'name':
            return {'true': ('lit', True), 'false': ('lit', False), 'null': ('lit', None),
                    'undefined': ('lit', UNDEFINED)}.get(v, ('name', v))
        if v == '(':
            node = self.ternary()
            self.take(')')
            return node
        raise ExprError('unexpected %r' % v)

    def postfix(self, node):
        while True:
            if self.peek('.'):
                self.take()
                node = ('get', node, self.take()[1])
            elif self.peek('['):
                self.take()
                key = self.ternary()
                self.take(']')
                node = ('index', node, key)
            elif self.peek('('):
                self.take()
                args = []
                while not self.peek(')'):
                    args.append(self.ternary())
                    if not self.peek(')'):
                        self.take(',')
                self.take(')')
                node = ('call', node, args)
            else:
                return node


def _num(v):
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, (int, float)):
        return v
    if v is None:
        return 0
    try:
        s = str(v).strip()
        return float(s) if s else 0
    except ValueError:
        return float('nan')


def _js_str(v):
    return to_text(v)


def _loose_eq(a, b):
    nothing = (None, UNDEFINED)
    if any(a is x for x in nothing) or any(b is x for x in nothing):   # these two equal each other and nothing else
        return any(a is x for x in nothing) and any(b is x for x in nothing)
    if type(a) is type(b):
        return a == b
    if isinstance(a, (int, float, bool)) or isinstance(b, (int, float, bool)):
        return _num(a) == _num(b)
    return a == b


def _strict_eq(a, b):
    num = (int, float)
    if isinstance(a, num) and isinstance(b, num) and not isinstance(a, bool) and not isinstance(b, bool):
        return a == b
    return type(a) is type(b) and a == b


def _regex(spec):
    pat, flags = spec
    f = re.I if 'i' in flags else 0
    if 'm' in flags:
        f |= re.M
    if 's' in flags:
        f |= re.S
    pat = re.sub(r'\\d', '[0-9]', pat) if 'u' not in flags else pat   # JS \d is ASCII digits only
    return re.compile(pat, f), 'g' in flags


METHOD_ARITY = {'includes': 1, 'startsWith': 1, 'endsWith': 1, 'indexOf': 1, 'replace': 1, 'replaceAll': 1, 'join': 0,
                'toLowerCase': 0, 'toUpperCase': 0, 'trim': 0, 'slice': 0, 'substring': 0, 'split': 0}


def _method(obj, name, args):
    if len(args) < METHOD_ARITY.get(name, 0):   # lab 4 L4-0253: "x".includes() raised IndexError
        raise ExprError('%s() needs %d argument%s' % (name, METHOD_ARITY[name], '' if METHOD_ARITY[name] == 1 else 's'))
    s = obj if isinstance(obj, str) else None
    if s is None:
        if isinstance(obj, list) and name == 'join':
            return (_js_str(args[0]) if args else ',').join(_js_str(x) for x in obj)
        if isinstance(obj, list) and name == 'includes':
            return any(_strict_eq(x, args[0]) for x in obj)
        raise ExprError('%s() on a %s is not in the supported JS subset' % (name, type(obj).__name__))
    if name == 'replace' or name == 'replaceAll':
        pat, rep = args[0], _js_str(args[1]) if len(args) > 1 else 'undefined'
        rep_py = re.sub(r'\$(\d)', r'\\\1', rep.replace('\\', '\\\\')).replace('$&', r'\g<0>')
        if isinstance(pat, tuple):
            rx, glob = _regex(pat)
            return rx.sub(rep_py, s, count=0 if (glob or name == 'replaceAll') else 1)
        return s.replace(_js_str(pat), rep, -1 if name == 'replaceAll' else 1)
    if name == 'toLowerCase':
        return s.lower()
    if name == 'toUpperCase':
        return s.upper()
    if name == 'trim':
        return s.strip()
    if name == 'includes':
        return _js_str(args[0]) in s
    if name == 'startsWith':
        return s.startswith(_js_str(args[0]))
    if name == 'endsWith':
        return s.endswith(_js_str(args[0]))
    if name == 'indexOf':
        return s.find(_js_str(args[0]))
    if name in ('slice', 'substring'):
        a = int(_num(args[0])) if args else 0
        b = int(_num(args[1])) if len(args) > 1 else len(s)
        if name == 'substring':
            a, b = sorted((max(0, a), max(0, b)))
        return s[a:b]
    if name == 'split':
        sep = args[0] if args else UNDEFINED
        if sep is UNDEFINED:
            return [s]
        if isinstance(sep, tuple):
            return _regex(sep)[0].split(s)
        return list(s) if _js_str(sep) == '' else s.split(_js_str(sep))
    if name == 'test' and False:
        pass
    raise ExprError('string method %s() is not in the supported JS subset' % name)


GLOBALS = {
    'String': lambda *a: _js_str(a[0]) if a else '',
    'Number': lambda *a: _num(a[0]) if a else 0,
    'Boolean': lambda *a: _truthy(a[0]) if a else False,
    'parseInt': lambda *a: int(re.match(r'\s*[-+]?\d*', _js_str(a[0])).group(0) or 'nan') if a and re.match(r'\s*[-+]?\d', _js_str(a[0])) else float('nan'),
    'parseFloat': lambda *a: _num(re.match(r'\s*[-+]?\d*\.?\d*', _js_str(a[0])).group(0)) if a else float('nan'),
}


def _truthy(v):
    if v is UNDEFINED or v is None or v is False:
        return False
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v != 0 and v == v
    if isinstance(v, str):
        return v != ''
    return True


def _asked(node: tuple, scope: dict) -> object:
    """the value of NODE where an expression asks whether there is one: a name that is not set is undefined, as in Maestro"""
    try:
        return _eval(node, scope)
    except NotSet:
        if node[0] == 'name':
            return UNDEFINED
        raise


def _eval(node, scope):
    kind = node[0]
    if kind == 'lit':
        return node[1]
    if kind == 're':
        return node[1]
    if kind == 'name':
        name = node[1]
        if name in scope:
            return scope[name]
        if name in GLOBALS:
            return GLOBALS[name]
        try:
            return scope['__env__'].get(name)
        except KeyError:
            raise NotSet(name) from None
    if kind == 'get':
        obj, key = _eval(node[1], scope), node[2]
        if key == 'length' and isinstance(obj, (str, list)):
            return len(obj)
        if isinstance(obj, dict):
            return obj.get(key, UNDEFINED)
        return ('method', obj, key)
    if kind == 'index':
        obj, key = _eval(node[1], scope), _eval(node[2], scope)
        if isinstance(obj, (list, str)):
            k = int(_num(key))
            return obj[k] if 0 <= k < len(obj) else UNDEFINED
        if isinstance(obj, dict):
            return obj.get(_js_str(key), UNDEFINED)
        raise ExprError('index into a %s' % type(obj).__name__)
    if kind == 'call':
        fn = _eval(node[1], scope)
        args = [_eval(a, scope) for a in node[2]]
        if isinstance(fn, tuple) and len(fn) == 3 and fn[0] == 'method':
            return _method(fn[1], fn[2], args)
        if callable(fn):
            return fn(*args)
        raise ExprError('not a supported function')
    if kind == 'not':
        return not _truthy(_asked(node[1], scope))
    if kind == 'neg':
        return -_num(_eval(node[1], scope))
    if kind == '?':
        return _eval(node[2] if _truthy(_asked(node[1], scope)) else node[3], scope)
    if kind == 'bin':
        op = node[1]
        if op == '&&':
            a = _asked(node[2], scope)
            return _eval(node[3], scope) if _truthy(a) else a
        if op == '||':
            a = _asked(node[2], scope)
            return a if _truthy(a) else _eval(node[3], scope)
        read = _asked if op in ('==', '!=', '===', '!==') else _eval
        a, b = read(node[2], scope), read(node[3], scope)
        if op == '+':
            if isinstance(a, str) or isinstance(b, str):
                return _js_str(a) + _js_str(b)
            return _num(a) + _num(b)
        if op in ('-', '*', '/', '%'):
            x, y = _num(a), _num(b)
            if op == '-':
                return x - y
            if op == '*':
                return x * y
            if y == 0:
                return float('nan') if op == '%' or x == 0 else float('inf') * (1 if x > 0 else -1)
            return x / y if op == '/' else x % y
        if op == '===':
            return _strict_eq(a, b)
        if op == '!==':
            return not _strict_eq(a, b)
        if op == '==':
            return _loose_eq(a, b)
        if op == '!=':
            return not _loose_eq(a, b)
        if isinstance(a, str) and isinstance(b, str):
            x, y = a, b
        else:
            x, y = _num(a), _num(b)
        return {'<': x < y, '>': x > y, '<=': x <= y, '>=': x >= y}[op]
    raise ExprError('internal: %s' % kind)


def evaluate(expr, env, scope_extra=None):
    """one ${...} body: a plain name is an env lookup; anything else is the JS subset"""
    if is_plain(expr):
        name = expr.strip()
        if name in LITERALS:   # lab 4 L4-0253: JS keywords, never variable names (${true} looked up an env var "true")
            return LITERALS[name]
        if scope_extra and name in scope_extra:
            return scope_extra[name]
        try:
            return env.get(name)
        except KeyError:
            raise NotSet(name) from None
    if scope_extra and '__js__' in scope_extra:
        return scope_extra['__js__'](expr, env)
    scope = dict(scope_extra or {})
    scope['__env__'] = env
    try:
        return _eval(_Parser(_tokens(expr)).parse(), scope)
    except ExprError:
        raise
    except (IndexError, TypeError, ValueError, KeyError, AttributeError, OverflowError, ZeroDivisionError, re.error,
            RecursionError) as e:   # L4-0253: a bad expression fails its step; it never aborts the report
        raise ExprError('cannot evaluate ${%s}: %s' % (expr.strip()[:60], type(e).__name__)) from None


def truthy(v):
    """Whether a condition holds (`when: true:`, assertTrue). A text is read as Maestro reads it: -e X=false is the text "false", and that is no yes"""
    if isinstance(v, str):
        word = v.strip()
        if word.lower() in ('', 'false') or word in ('undefined', 'null'):
            return False
        try:
            return float(word) != 0
        except ValueError:
            return True
    return _truthy(v)


# ------------------------------------------------------------------------------------------------ relative selectors

RELATIONS = ('below', 'above', 'leftOf', 'rightOf', 'childOf')


def related(node, anchor, relation):
    """Directional relations compare strict frame origins, as in Maestro Filters.kt.

    Frames may overlap. childOf retains the adapter's frame-containment behavior.
    """
    x, y, w, h = node['f']
    ax, ay, aw, ah = anchor['f']
    if relation == 'below':
        return y > ay
    if relation == 'above':
        return y < ay
    if relation == 'leftOf':
        return x < ax
    if relation == 'rightOf':
        return x > ax
    if relation == 'childOf':
        return x >= ax - 1 and y >= ay - 1 and x + w <= ax + aw + 1 and y + h <= ay + ah + 1 and node is not anchor
    raise ValueError(relation)


def _secret_forms(secrets):
    forms = set()
    for secret in secrets:
        if not str(secret):
            continue
        for form in ('NFC', 'NFD', 'NFKC', 'NFKD'):
            value = unicodedata.normalize(form, str(secret))
            forms.update((value, json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1], repr(value)[1:-1]))
            escaped = value.replace('\\', '\\\\')
            forms.update((escaped.replace("'", "\\'"), escaped.replace('"', '\\"')))
    return {value for value in forms if value}


def secret_spans(text, secrets):
    """Union every literal match, including overlaps within and between secret forms."""
    return _secret_spans(str(text), _secret_forms(secrets))


def _secret_spans(text: str, forms: set[str]) -> list[tuple[int, int]]:
    spans = []
    for form in sorted(forms, key=len, reverse=True):
        start = text.find(form)
        while start >= 0:
            spans.append((start, start + len(form)))
            start = text.find(form, start + 1)
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def redact(text, secrets):
    return _redact(str(text), _secret_forms(secrets))


def _redact(text: str, forms: set[str]) -> str:
    pieces, previous = [], 0
    for start, end in _secret_spans(text, forms):
        pieces.extend((text[previous:start], '<redacted>'))
        previous = end
    pieces.append(text[previous:])
    return ''.join(pieces)


def redact_values(value, secrets):
    """Redact keys, strings and exact numeric values, including escaped/Unicode forms."""
    forms = _secret_forms(secrets)
    def visit(value):
        if isinstance(value, bytes):
            value = value.decode('utf-8', 'replace')
        if isinstance(value, str):
            return _redact(value, forms)
        if isinstance(value, dict):
            out = {}
            for key, item in value.items():
                safe = visit(key)
                if safe in out:
                    safe = '<redacted:%d>' % len(out)
                out[safe] = visit(item)
            return out
        if isinstance(value, list):
            return [visit(item) for item in value]
        if isinstance(value, tuple):
            return tuple(visit(item) for item in value)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if str(value) in forms or to_text(value) in forms:
                return '<redacted>'
        return value
    return visit(value)


# Maestro's words for `launchApp: permissions` -> the services of `device privacy`. Those that a phone here has no answer to keep are told, not refused:
# Maestro too sets what the system has and passes over the rest.
PERMISSION_SERVICES = {
    **{name: name for name in ('calendar', 'camera', 'contacts', 'microphone', 'motion', 'photos', 'reminders', 'siri', 'speech')},
    'medialibrary': 'media-library', 'usertracking': 'tracking'}   # with the location, what `all` sets before the app starts (and faceid, homekit)
PERMISSION_CHANGES = {'allow': 'grant', 'yes': 'grant', 'deny': 'revoke', 'no': 'revoke', 'unset': 'reset'}
LOCATION_CHANGES = {'always': ('grant', 'location-always'), 'inuse': ('grant', 'location'), 'never': ('revoke', 'location'),
                    'allow': ('grant', 'location-always'), 'yes': ('grant', 'location-always'), 'deny': ('revoke', 'location'), 'no': ('revoke', 'location'),
                    'unset': ('reset', 'location')}


def _permission_words(asked: object) -> dict[str, tuple[str, str]]:
    """{name in small letters: (the name as written, its word)} of `permissions`, `all` first: what has a name of its own wins over it"""
    if not isinstance(asked, dict):
        raise ValueError('permissions is a map, for example {camera: deny}')
    words = {}
    for name, value in sorted(asked.items(), key=lambda row: str(row[0]).lower() != 'all'):
        key, word = str(name).lower(), ('allow' if value is True else 'deny' if value is False else str(value).lower())
        if word not in (LOCATION_CHANGES if key == 'location' else PERMISSION_CHANGES):
            raise ValueError(f"permissions: {name} takes allow, deny or unset{' (or always, inuse, never)' if key == 'location' else ''}, not {value!r}")
        words[key] = (str(name), word)
    return words


def permission_changes(asked: object, cleared: bool = False) -> tuple[list[tuple[str, str]], list[str]]:
    """`launchApp: permissions` ASKED as (the changes of `device privacy` in their order, the names a phone here keeps no answer for).
    CLEARED: the app starts with no data, and what is not named is asked again. Raises ValueError with the reason.
    Notifications are in no change: Maestro answers the system's question for them when the app asks (notifications_answer)."""
    words, first, changes, left = _permission_words(asked), [], {}, []
    for key, (name, word) in words.items():
        if key == 'all' and cleared:   # no answer is there to keep: one change for all, and back what Maestro's `all` leaves alone
            change = PERMISSION_CHANGES[word]
            first = [(change, 'all')] + [('reset', service) for service in ('notifications', 'photos-add') if change != 'reset']
            if change == 'grant':
                changes['location'] = LOCATION_CHANGES[word]
        elif key == 'all':
            changes = {service: (PERMISSION_CHANGES[word], service) for service in PERMISSION_SERVICES.values()}
            changes['location'] = LOCATION_CHANGES[word]
        elif key == 'location':
            changes[key] = LOCATION_CHANGES[word]
        elif key in PERMISSION_SERVICES:
            changes[PERMISSION_SERVICES[key]] = (PERMISSION_CHANGES[word], PERMISSION_SERVICES[key])
        elif key != 'notifications':
            left.append(name)
    if cleared and not first and len(words) > len(left):
        first = [('reset', 'all')]
    return [*first, *changes.values()], left


def notifications_answer(asked: object) -> str | None:
    """what `permissions` ASKED answers when the app asks to send notifications: 'allow', 'deny', or None (the question stays on the screen)"""
    words = _permission_words(asked)
    _, word = words.get('notifications') or words.get('all') or ('', 'unset')
    return {'grant': 'allow', 'revoke': 'deny'}.get(PERMISSION_CHANGES[word])


def launch_arguments(asked: object) -> list[str]:
    """`launchApp: arguments` as Maestro gives them to an app on iOS: the key with a dash before it, then the value; a true or false keeps its
    key as written. Raises ValueError with the reason."""
    if not isinstance(asked, dict):
        raise ValueError('arguments is a map, for example {isTest: "1"}')
    words = []
    for key, value in asked.items():
        truth = isinstance(value, bool)
        words += [str(key) if truth or str(key).startswith('-') else f'-{key}', str(value).lower() if truth else str(value)]
    if any(set(word) & set('\0\t\r\n') for word in words):
        raise ValueError('arguments cannot hold a line break or a tab')
    return words

#!/usr/bin/env python3
"""D373 census of the kqchan's two request catches, read from code, not text.

Comments and string and character literals are blanked first (offsets kept), so a brace, a 0xdead or a throw in them
counts for nothing. Then each catch marked `// Darling D373: answered` is read to its matching brace. There must be two.
Each catches std::exception exactly, throws nothing (throw, std::rethrow_exception, std::rethrow_if_nested), and its last
statement at its own level that sets reply->header.code sets 0xdead: one under an if, or overwritten after, does not count.
The helper they call, d373RequestThrew, is noexcept and throws nothing. Prints PASS/FAIL lines; exit 1 on a FAIL."""
import re
import sys

MARK = '// Darling D373: answered'
THROWS = re.compile(r'\bthrow\b|\brethrow_exception\b|\brethrow_if_nested\b')


def blank(src):
    out, i, n = [], 0, len(src)
    while i < n:
        if src.startswith('//', i):
            j = src.find('\n', i)
            j = n if j < 0 else j
        elif src.startswith('/*', i):
            j = src.find('*/', i + 2)
            j = n if j < 0 else j + 2
        elif src[i] in '"\'':
            j = i + 1
            while j < n and src[j] != src[i] and src[j] != '\n':
                j += 2 if src[j] == '\\' else 1
            j = min(j + 1, n)
        else:
            out.append(src[i])
            i += 1
            continue
        out.append(re.sub(r'[^\n]', ' ', src[i:j]))
        i = j
    return ''.join(out)


def block(code, open_at):
    """the text inside the brace at open_at, to its match"""
    depth = 0
    for k in range(open_at, len(code)):
        depth += {'{': 1, '}': -1}.get(code[k], 0)
        if depth == 0:
            return code[open_at + 1:k]
    return None


def own_level(body):
    """body with every nested block blanked"""
    out, depth = [], 0
    for ch in body:
        if ch == '}':
            depth -= 1
        out.append(ch if depth == 0 or ch == '\n' else ' ')
        if ch == '{':
            depth += 1
    return ''.join(out)


def main(path):
    src = open(path, encoding='utf-8').read()
    code = blank(src)
    results = []

    def check(name, ok):
        results.append(ok)
        print(('PASS ' if ok else 'FAIL ') + name)

    marks = [m.start() for m in re.finditer(re.escape(MARK), src)]
    check(f'kqchan-has-two-request-catches ({len(marks)})', len(marks) == 2)
    for b, at in enumerate(marks, 1):
        line_start = src.rfind('\n', 0, at) + 1
        head = code[line_start:at]
        m = re.search(r'\}\s*catch\s*\(\s*const\s+std::exception\s*&\s*e\s*\)\s*\{\s*$', head)
        check(f'kqchan-catch-{b}-is-std-exception', bool(m))
        body = block(code, line_start + head.rfind('{')) if m else None
        if body is None:
            check(f'kqchan-catch-{b}-reads-whole', False)
            continue
        check(f'kqchan-catch-{b}-throws-nothing', not THROWS.search(body))
        sets = re.findall(r'(?:^|[;{}])\s*reply->header\.code\s*=\s*([^;]*);', own_level(body), re.M)
        check(f'kqchan-catch-{b}-answers-0xdead ({sets})', bool(sets) and sets[-1].strip() == '0xdead')
    m = re.search(r'static void d373RequestThrew\([^)]*\)\s*(noexcept\s*)?\{', code)
    check('kqchan-request-threw-helper-is-noexcept', bool(m and m.group(1)))
    helper = block(code, m.end() - 1) if m else None
    check('kqchan-request-threw-helper-throws-nothing', helper is not None and not THROWS.search(helper))
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))

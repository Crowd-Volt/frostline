#!/usr/bin/env python3
"""D373 census of the kqchan's two request catches, read from code.

Comments (a // comment runs on past a backslash-newline, as the compiler's does), string literals (raw ones too) and
character literals (u'x', U'x', L'x', u8'x' too; a ' is a digit separator only inside a number) are blanked first, offsets
kept, so a brace, a 0xdead or a throw in them counts for nothing. Then each catch marked `// Darling D373: answered` is read to its matching brace. There
must be two, and each:
- catches std::exception exactly;
- has no backslash-newline line splice, from its marked line to its end (one can join tokens, or end a // comment on the
  next line, past what a text census reads: SEC-3512-fu F2);
- throws nothing: no token holding "throw" (throw, rethrow_exception, rethrow_if_nested, throw_with_nested, rethrow_nested);
- leaves only by its end: no return, goto, break, continue or co_return;
- has no preprocessor line and no macro (an all-capitals name), which could hide either;
- writes the reply only as `reply->header.number = ...;` or `reply->header.code = ...;` (no alias of reply or its header),
  sets header.code exactly once, and that is `reply->header.code = 0xdead;`, its last statement.
The helper they call, d373RequestThrew, is noexcept and throws nothing. Prints PASS/FAIL lines; exit 1 on a FAIL."""
import re
import sys

MARK = '// Darling D373: answered'
THROWS = re.compile(r'throw')
LEAVES = re.compile(r'\b(?:return|goto|break|continue|co_return)\b')
MACRO = re.compile(r'\b[A-Z_][A-Z0-9_]{2,}\b')
RAW = re.compile(r'(?:u8|u|U|L)?R"([^()\\\s"]{0,16})\(')


def blank(src):
    out, i, n = [], 0, len(src)
    while i < n:
        raw = RAW.match(src, i) if src[i] in 'uULR' and (i == 0 or not (src[i - 1].isalnum() or src[i - 1] == '_')) else None
        if raw:
            end = src.find(')' + raw.group(1) + '"', raw.end())
            j = n if end < 0 else end + len(raw.group(1)) + 2
        elif src.startswith('//', i):
            j = i
            while True:   # a backslash-newline continues the comment on the next line
                j = src.find('\n', j)
                if j < 0:
                    j = n
                    break
                if src[j - 1] != '\\':
                    break
                j += 1
        elif src.startswith('/*', i):
            j = src.find('*/', i + 2)
            j = n if j < 0 else j + 2
        elif src[i] == '\'' and number_before(src, i) and i + 1 < n and src[i + 1].isalnum():
            j = i + 1   # a digit separator (1'000), not a character literal (u'x' is one)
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


def number_before(src, i):
    """the token just before src[i] is a number (1'000, 0x1'00): a ' there separates digits"""
    k = i - 1
    while k >= 0 and (src[k].isalnum() or src[k] in "_'."):
        k -= 1
    return k + 1 < i and src[k + 1].isdigit()


def block(code, open_at):
    """the text inside the brace at open_at, to its match"""
    depth = 0
    for k in range(open_at, len(code)):
        depth += {'{': 1, '}': -1}.get(code[k], 0)
        if depth == 0:
            return code[open_at + 1:k]
    return None


def main(path):
    src = open(path, encoding='utf-8').read()
    code = blank(src)
    results = []

    def check(name, ok):
        results.append(bool(ok))
        print(('PASS ' if ok else 'FAIL ') + name)

    marks = [m.start() for m in re.finditer(re.escape(MARK), src)]
    check(f'kqchan-has-two-request-catches ({len(marks)})', len(marks) == 2)
    for b, at in enumerate(marks, 1):
        line_start = src.rfind('\n', 0, at) + 1
        head = code[line_start:at]
        m = re.search(r'\}\s*catch\s*\(\s*const\s+std::exception\s*&\s*e\s*\)\s*\{\s*$', head)
        check(f'kqchan-catch-{b}-is-std-exception', m)
        body = block(code, line_start + head.rfind('{')) if m else None
        if body is None:
            check(f'kqchan-catch-{b}-reads-whole', False)
            continue
        open_at = line_start + head.rfind('{')
        check(f'kqchan-catch-{b}-has-no-line-splice', not re.search(r'\\\r?\n', src[line_start:open_at + 1 + len(body) + 1]))
        check(f'kqchan-catch-{b}-throws-nothing', not THROWS.search(body))
        check(f'kqchan-catch-{b}-leaves-only-at-its-end', not LEAVES.search(body))
        check(f'kqchan-catch-{b}-has-no-preprocessor-line-or-macro',
              not re.search(r'^\s*#', body, re.M) and not MACRO.search(body))
        writes = re.findall(r'\breply\b', body)
        plain = re.findall(r'(?:^|[;{}])\s*reply->header\.(?:number|code) = [^;]*;', body, re.M)
        check(f'kqchan-catch-{b}-writes-the-reply-plainly ({len(writes)} uses, {len(plain)} plain)',
              len(writes) == len(plain) and len(re.findall(r'\bheader\b', body)) == len(plain))
        check(f'kqchan-catch-{b}-sets-the-code-once', len(re.findall(r'\bcode\b', body)) == 1)
        check(f'kqchan-catch-{b}-ends-answering-0xdead', re.search(r'(?:^|[;{}])\s*reply->header\.code = 0xdead;\s*$', body))
    m = re.search(r'static void d373RequestThrew\([^)]*\)\s*(noexcept\s*)?\{', code)
    check('kqchan-request-threw-helper-is-noexcept', m and m.group(1))
    helper = block(code, m.end() - 1) if m else None
    check('kqchan-request-threw-helper-throws-nothing', helper is not None and not THROWS.search(helper) and
          not re.search(r'\\\r?\n', src[m.start():m.end() + len(helper) + 1]))
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))

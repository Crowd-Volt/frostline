#!/usr/bin/env python3
"""Every MIG server routine darlingserver compiles tests its task, thread, map, space and host objects before using them.

XNU's routines start with `if (map == VM_MAP_NULL) return KERN_INVALID_ARGUMENT;` (TASK_NULL, THREAD_NULL ...): the MIG
conversion of a port of another kind, or of MACH_PORT_NULL, gives NULL, and the routine refuses it. This test derives the
routines from the tree itself: the server subsystems duct-tape/CMakeLists.txt compiles, their .defs preprocessed as the
kernel server sees them (serverprefix and KERNEL_SERVER renames included), and the C types the defs convert ports to
(every `intran: T convert_port...`). For each routine defined in a compiled C file, every parameter of such a type, and every
local assigned from a convert_port call, must be compared with NULL before its first other use. Passing the object on
unchanged to another compiled function counts as a use only if that function does not test it first. The MIG stub releases
the converted object with the type's destructor after the routine returns, so each destructor must take NULL too.

A test guards the uses after it only when its branch leaves the function (`if (map == VM_MAP_NULL) return ...;`), and a
`map != NULL` test guards only the statement it controls. Preprocessor conditionals on names the build defines (or that
nothing in the server defines) are resolved first; any compiled routine or function the scan still cannot parse fails it.
"""

import os
from pathlib import Path
import re
import subprocess
import sys

# Routines that must be found, so a parser that silently finds nothing fails instead of passing.
EXPECTED = ("mach_vm_region", "mach_vm_protect", "task_info_from_user", "thread_info", "thread_terminate")
NULL_NAME = r"(?:[A-Z_]*NULL|0)"
# The object kinds a wrong-kind or null port converts to NULL for: tasks (and their suspension tokens), threads, maps,
# IPC spaces and hosts.
OBJECT_FAMILIES = r"^(?:task|thread|vm_map|ipc_space|host)_"
# Routines the subsystems declare that no compiled file defines: KUNCUserNotifications.c is not built and its UNDReply
# subsystem sits behind CONFIG_USER_NOTIFICATION in ipc_kobject.c, so the server never dispatches to them.
NOT_COMPILED = ("UNDAlertCompletedWithResult_rpc", "UNDNotificationCreated_rpc")
# Floors on what the scan covers, as measured on the D352 tree (283 routines, 238 of them take an object, in 22
# subsystems): a tree or parser change that loses one fails instead of passing on less. Raise them when coverage grows.
MIN_OBJECT_ROUTINES = 238
MIN_SUBSYSTEMS = 22
# Routines whose object is refused by a callee before any use, with the callee's result checked: the scan follows
# arguments into callees but not the control flow after them.
REFUSED_BY_CALLEE = {
    "task_suspend2": "task_suspend_internal refuses TASK_NULL and its result is returned before the task is used",
    "task_resume2": "task_resume_internal refuses TASK_NULL; task_suspension_token_deallocate ignores TASK_NULL",
}


def strip_comments(code):
    code = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), code, flags=re.S)
    code = re.sub(r"//[^\n]*", "", code)
    return re.sub(r'"(?:\\.|[^"\\\n])*"', '""', code)


def compiled_sources(duct):
    cmake = (duct / "CMakeLists.txt").read_text()
    block = cmake[cmake.index("add_library(darlingserver_duct_tape"):]
    block = block[: block.index(")")]
    sources = [duct / s for s in re.findall(r"^\s*((?:src|xnu|pthread)/\S+\.c)\s*$", block, re.M)]
    defs = []
    for folder, name in re.findall(r"\$\{CMAKE_CURRENT_BINARY_DIR\}/(xnu/\S+)/(\w+?)(?:_server|Server)\.c", block):
        defs.append(duct / folder / f"{name}.defs")
    return sources, defs


def compile_definitions(duct):
    """The -D flags of the duct-tape build (KERNEL, KERNEL_SERVER, __arm64__ ...), as its CMakeLists.txt sets them."""
    cmake = re.sub(r"#[^\n]*", "", (duct / "CMakeLists.txt").read_text())
    flags = []
    for block in re.findall(r"add_compile_definitions\s*\(([^)]*)\)", cmake):
        flags += [f"-D{word}" for word in block.split() if re.match(r"^[A-Za-z_]\w*(=\S*)?$", word)]
    return flags


def preprocess(duct, path, flags):
    return subprocess.run(
        [os.getenv("CPP", "cpp"), "-P", "-undef", "-nostdinc", *flags, "-D__LP64__", f"-I{duct / 'xnu/osfmk'}", f"-I{duct / 'xnu/bsd'}",
         str(path)],
        check=True, capture_output=True, text=True,
    ).stdout


def routines(text):
    """(server function name) for every routine and simpleroutine, in order, with the serverprefix in force."""
    names = []
    prefix = ""
    for match in re.finditer(r"\bserverprefix\s+(\w+)\s*;|\b(?:simple)?routine\s+(\w+)\s*\(", text, re.I):
        if match.group(1) is not None:
            prefix = match.group(1)
        else:
            names.append(prefix + match.group(2))
    return names


def object_types(duct, flags):
    """(C types a port converts to, the MIG destructors that release them) for the object kinds checked here."""
    text = preprocess(duct, duct / "xnu/osfmk/mach/mach_types.defs", flags)
    types, destructors = set(), set()
    for block in re.findall(r"\btype\s+\w+\s*=(.*?);", text, re.S):
        intran = re.search(r"\bintran\s*:\s*(\w+)\s+convert_port\w*\s*\(", block)
        if intran and re.match(OBJECT_FAMILIES, intran.group(1)):
            types.add(intran.group(1))
            destructor = re.search(r"\bdestructor\s*:\s*(\w+)\s*\(", block)
            if destructor:
                destructors.add(destructor.group(1))
    return types, destructors


def balanced(code, start, opening, closing):
    depth = 0
    for index in range(start, len(code)):
        if code[index] == opening:
            depth += 1
        elif code[index] == closing:
            depth -= 1
            if depth == 0:
                return index
    raise ValueError("unbalanced")


def split_top(text):
    parts, depth, current = [], 0, ""
    for char in text:
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        if char == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += char
    if current.strip():
        parts.append(current)
    return [part.strip() for part in parts]


def defined_names(darling):
    """Every macro name some file of the server #defines: a conditional on any other name (not a compiler built-in) is
    false in the build."""
    names = set()
    for path in (darling / "src/external/darlingserver").rglob("*"):
        if path.suffix in (".h", ".c", ".in", ".defs", ".hpp", ".cpp") and path.is_file():
            names.update(re.findall(r"^[ \t]*#[ \t]*define[ \t]+(\w+)", path.read_text(errors="replace"), re.M))
    return names


def condition_value(text, flags, maybe):
    """True or False for a #if expression over names whose definition is known, None for anything else."""
    known = {}
    for flag in flags:
        name, _, value = flag[2:].partition("=")
        known[name] = value or "1"

    def name_value(name, as_defined):
        if name in known:
            return "1" if as_defined else (known[name] if re.fullmatch(r"\d+", known[name]) else None)
        if name in maybe or name.startswith("__"):
            return None
        return "0"

    unknown = False

    def substitute(match):
        nonlocal unknown
        if match.group(1) or match.group(2):
            value = name_value(match.group(1) or match.group(2), True)
        elif match.group(3).isdigit():
            return match.group(3).rstrip("uUlL")
        else:
            value = name_value(match.group(3), False)
        if value is None:
            unknown = True
            return "0"
        return value

    expression = re.sub(r"\bdefined\s*\(\s*(\w+)\s*\)|\bdefined\s+(\w+)|\b(\w+)\b", substitute, text)
    expression = expression.replace("&&", " and ").replace("||", " or ")
    expression = re.sub(r"!(?!=)", " not ", expression)
    if unknown or not re.fullmatch(r"[\d\s()<>=!]*(?:(?:and|or|not)[\d\s()<>=!]*)*", expression):
        return None
    try:
        return bool(eval(expression, {"__builtins__": {}}))  # digits, comparisons and and/or/not only
    except SyntaxError:
        return None


def resolve_conditionals(code, flags, maybe):
    """The code with the branches the build does not take blanked, line count kept. A conditional on a name whose
    definition is not known here keeps every branch."""
    lines = code.split("\n")
    stack = []  # [mode, branch active, a branch taken]; mode "known" or "unknown"
    for number, line in enumerate(lines):
        directive = re.match(r"\s*#\s*(ifdef|ifndef|if|elif|else|endif)\b(.*)", line)
        active = all(frame[1] for frame in stack)
        if directive:
            word, rest = directive.group(1), directive.group(2).strip()
            if word in ("ifdef", "ifndef", "if"):
                if word != "if":
                    rest = ("" if word == "ifdef" else "!") + f"defined({rest.split()[0] if rest else 'x'})"
                value = condition_value(rest, flags, maybe)
                stack.append(["unknown", True, False] if value is None else ["known", value, value])
            elif stack and word == "elif":
                frame = stack[-1]
                if frame[0] == "known" and not frame[2]:
                    value = condition_value(rest, flags, maybe)
                    if value is None:
                        frame[0], frame[1] = "unknown", True
                    else:
                        frame[1] = frame[2] = value
                elif frame[0] == "known":
                    frame[1] = False
            elif stack and word == "else":
                frame = stack[-1]
                if frame[0] == "known":
                    frame[1] = not frame[2]
                    frame[2] = True
            elif stack and word == "endif":
                stack.pop()
            lines[number] = ""
        elif not active:
            lines[number] = ""
    return "\n".join(lines)


def definitions(sources, flags=(), maybe=frozenset()):
    """(name -> (parameters as [(type words, name)], body, path) for every function defined at file scope,
    {name: path} for every function whose parentheses or braces do not balance)."""
    found, unparsed = {}, {}
    for path in sources:
        code = re.sub(r"\\\n", " ", strip_comments(path.read_text(errors="replace")))
        code = resolve_conditionals(code, flags, maybe)
        for match in re.finditer(r"^(?:[A-Za-z_][\w \t\*]*[\s\*])?([A-Za-z_]\w*)\s*\(", code, re.M):
            name = match.group(1)
            if name in ("if", "while", "for", "switch", "return", "sizeof"):
                continue
            try:
                close = balanced(code, match.end() - 1, "(", ")")
            except ValueError:
                unparsed.setdefault(name, path)
                continue
            after = re.match(r"\s*\{", code[close + 1:])
            if not after:
                continue
            body_start = close + 1 + after.end() - 1
            try:
                body_end = balanced(code, body_start, "{", "}")
            except ValueError:
                unparsed.setdefault(name, path)
                continue
            params = []
            for part in split_top(code[match.end():close]):
                words = re.findall(r"[A-Za-z_]\w*", part)
                if len(words) >= 2:
                    params.append((words[:-1], words[-1]))
            found.setdefault(name, (params, code[body_start + 1:body_end], path))
    return found, {name: path for name, path in unparsed.items() if name not in found}


def enclosing_if(body, position):
    """(open, close) of the parentheses of the `if` whose condition holds position, or None."""
    depth = 0
    index = position - 1
    while index >= 0:
        char = body[index]
        if char in ")]":
            depth += 1
        elif char in "([":
            if depth:
                depth -= 1
            elif char == "(":
                word = re.search(r"([A-Za-z_]\w*)\s*$", body[:index])
                if word and word.group(1) == "if":
                    return index, balanced(body, index, "(", ")")
                if word and word.group(1) in ("while", "for", "switch"):
                    return None
        elif char in ";{}" and depth == 0:
            return None
        index -= 1
    return None


def statement_end(body, start):
    """The end of the statement or block that starts at start."""
    index = start + len(body[start:]) - len(body[start:].lstrip())
    if body[index:index + 1] == "{":
        return balanced(body, index, "{", "}") + 1
    depth = 0
    for index in range(index, len(body)):
        if body[index] in "([{":
            depth += 1
        elif body[index] in ")]}":
            depth -= 1
        elif body[index] == ";" and depth == 0:
            return index + 1
    return len(body)


def expression_end(body, start):
    """The end of the expression or statement holding start: the next `;`, or the bracket that closes around it."""
    depth = 0
    for index in range(start, len(body)):
        if body[index] in "([{":
            depth += 1
        elif body[index] in ")]}":
            depth -= 1
            if depth < 0:
                return index
        elif body[index] == ";" and depth == 0:
            return index
    return len(body)


def leaves(statement):
    """Whether a statement (or the last statement of a block) is a return or a goto."""
    statement = statement.strip()
    if statement.startswith("{"):
        statement = statement[1:-1].strip()
        return bool(re.search(r"(?:^|[;{}])\s*(?:return\b[^;{}]*|goto\s+\w+\s*);$", statement))
    return bool(re.match(r"(?:return\b[^;{}]*|goto\s+\w+\s*);$", statement))


def top_level(condition, operator):
    depth = 0
    for index, char in enumerate(condition):
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
        elif depth == 0 and condition.startswith(operator, index):
            return True
    return False


def guarded_span(body, match, negative):
    """(start, end) of the text a NULL test of the variable at match guards, or None when it guards nothing.

    In an `if` condition, a test for NULL (`!x`, `x == NULL`) guards the rest of the function when its branch returns or
    jumps away and no `&&` can skip it; a test for non-NULL (`x`, `x != NULL`) guards its own statement when no `||` lets
    NULL into that statement. Outside an `if` (`x ? x->a : 0`, `x && x->a`) a test guards the rest of its expression.
    """
    condition = enclosing_if(body, match.start())
    if condition is None:
        end = expression_end(body, match.end())
        while re.match(r"\)\s*\?", body[end:]):  # `(x && x->a) ? x->b : 0`
            end = expression_end(body, end + 1)
        return match.end(), end
    open_, close = condition
    text = body[open_ + 1:close]
    end = statement_end(body, close + 1)
    if negative:
        if top_level(text, "&&") or not leaves(body[close + 1:end]):
            return None
        return match.end(), len(body)
    if top_level(text, "||"):
        return None
    return match.end(), end


def null_test(body, match):
    """None when the variable at match is not tested for NULL there, else True for a test that holds when it is NULL
    (`!x`, `x == NULL`, `x != current_task()`) and False for one that holds when it is not (`x`, `x != NULL`)."""
    before = body[max(0, match.start() - 40):match.start()]
    after = body[match.end():match.end() + 80]
    if re.match(r"\s*==\s*%s\b" % NULL_NAME, after) or re.search(r"\b%s\s*==\s*$" % NULL_NAME, before):
        return True
    if re.match(r"\s*!=\s*%s\b" % NULL_NAME, after) or re.search(r"\b%s\s*!=\s*$" % NULL_NAME, before):
        return False
    own = re.match(r"\s*([=!])=\s*current_\w+\s*\(\s*\)", after)
    if own:
        return own.group(1) == "!"  # compared with the caller's own object, which is never NULL
    assigned = re.search(r"\(\s*$", before) and re.match(r"\s*=[^=][^;]*?\)\s*([=!])=\s*%s\b" % NULL_NAME, after)
    if assigned:
        return assigned.group(1) == "="  # `(x = convert_port_to_x(port)) == NULL`
    if re.search(r"!\s*$", before) and not re.search(r"!=\s*$", before) and not re.match(r"\s*(->|\[|\.)", after):
        return True
    if re.match(r"\s*(?:&&|\|\||\?)", after) \
            or re.search(r"(?:&&|\|\|)\s*$", before) and re.match(r"\s*(?:&&|\|\||\?|\))", after) \
            or re.search(r"\b(?:if|while)\s*\(\s*$", before) and re.match(r"\s*\)", after) \
            or re.search(r"\(\s*$", before) and re.match(r"\s*\)\s*(?:\?|&&|\|\|)", after):
        return False  # truth test: `x && ...`, `(x) ? ...`, `a && x ? ...`, `if (x)`
    return None


def first_unchecked_use(body, var, defs, types, seen):
    """The text of the first use of var that no NULL test guards, or None."""
    spans = []
    for match in re.finditer(r"\b%s\b" % re.escape(var), body):
        before = body[max(0, match.start() - 40):match.start()]
        after = body[match.end():match.end() + 80]
        negative = null_test(body, match)
        if negative is not None:
            span = guarded_span(body, match, negative)
            if span is not None:
                spans.append(span)
            continue
        if any(start <= match.start() < end for start, end in spans):
            continue
        if re.search(r"\(\s*void\s*\)\s*$", before) or re.search(r"(?:^|[;{}])\s*\w+[\s\*]+$", before) \
                and re.match(r"\s*[;,]", after):
            continue  # `(void)x;` or a declaration
        if re.match(r"\s*[=!]=", after) or re.search(r"[=!]=\s*$", before):
            continue  # compared with another object: no dereference
        if re.match(r"\s*=[^=]", after):
            continue  # assigned
        call = forwarded_to(body, match)
        if call is not None:
            name, position = call
            if name in defs and position < len(defs[name][0]):
                if (name, position) not in seen:
                    seen[(name, position)] = None  # a recursive call adds no use of its own
                    callee_params, callee_body, _ = defs[name]
                    seen[(name, position)] = first_unchecked_use(callee_body, callee_params[position][1], defs, types,
                                                                 seen)
                inner = seen[(name, position)]
                if inner is None:
                    continue
                return f"{body[max(0, match.start() - 30):match.end() + 10].strip()} -> {name}: {inner}"
        return body[max(0, match.start() - 30):match.end() + 20].strip()
    return None


def forwarded_to(body, match):
    """(function, argument index) when the variable is passed whole as an argument of a plain call."""
    depth = 0
    index = match.start() - 1
    while index >= 0:
        char = body[index]
        if char in ")]}":
            depth += 1
        elif char in "([{":
            if depth == 0:
                break
            depth -= 1
        elif char == ";" and depth == 0:
            return None
        index -= 1
    if index < 0 or body[index] != "(":
        return None
    name = re.search(r"([A-Za-z_]\w*)\s*$", body[:index])
    if not name:
        return None
    close = balanced(body, index, "(", ")")
    arguments = split_top(body[index + 1:close])
    position = len(split_top(body[index + 1:match.start()] + "x")) - 1
    if position >= len(arguments) or re.sub(r"^\(\s*\w+\s*\)\s*", "", arguments[position]) != match.group(0):
        return None  # only the variable itself, or the variable under a plain cast
    return name.group(1), position


SELF_CHECK = {
    # example body using `map` -> whether the scan must report it
    "deref": ("return map->dtape_task;", True),
    "tested": ("if (map == VM_MAP_NULL) { return 4; } return map->dtape_task;", False),
    "not tested": ("if (!map) { return 4; } return map->dtape_task;", False),
    "void cast": ("(void)map; return map->dtape_task;", True),
    "checked callee": ("return guarded(map, 1);", False),
    "unchecked callee": ("return unguarded(map, 1);", True),
    "cast to checked callee": ("return guarded((vm_map_t)map, 1);", False),
    "compared with own": ("if (map != current_map()) { return 4; } return map->dtape_task;", False),
    "assigned and tested": ("if ((map = convert_port_to_map(port)) == VM_MAP_NULL) { return 4; } return map->x;", False),
    "other comparison": ("if (map == kernel_map) { return 0; } return map->dtape_task;", True),
    "test with another condition": ("if (map && size == 0) { return 0; } return map->dtape_task;", True),
    "test that does not leave": ("if (map == VM_MAP_NULL) { log_it(); } return map->dtape_task;", True),
    "test that jumps away": ("if (map == VM_MAP_NULL) { kr = 4; goto out; } kr = map->x; out: return kr;", False),
    "test or another condition": ("if (map == VM_MAP_NULL || size == 0) return 4; return map->dtape_task;", False),
    "use inside a non-NULL test": ("if (map != VM_MAP_NULL) { release(map->x); } return 0;", False),
    "use after a non-NULL test": ("if (map != VM_MAP_NULL) { release(map->x); } return map->y;", True),
    "short circuit": ("return map && map->x;", False),
    "ternary": ("return (map && map->x) ? map->y : 0;", False),
}


def self_check():
    callees = {
        "guarded": ([(["vm_map_t"], "m"), (["int"], "n")], "if (m == VM_MAP_NULL) return 4; return m->x;", None),
        "unguarded": ([(["vm_map_t"], "m"), (["int"], "n")], "return m->x;", None),
    }
    wrong = [name for name, (body, flagged) in SELF_CHECK.items()
             if (first_unchecked_use(body, "map", callees, set(), {}) is not None) != flagged]
    return wrong


def main():
    wrong = self_check()
    if wrong:
        print(f"FAIL: the scan misreads its own examples: {wrong}")
        return 2
    darling = Path(sys.argv[1])
    duct = darling / "src/external/darlingserver/duct-tape"
    sources, defs_files = compiled_sources(duct)
    flags = compile_definitions(duct)
    if "-DKERNEL_SERVER=1" not in flags:
        print("FAIL: KERNEL_SERVER not found in the duct-tape compile definitions")
        return 2
    types, destructors = object_types(duct, flags)
    if not {"vm_map_t", "task_t", "thread_t", "ipc_space_t", "host_t"} <= types:
        print(f"FAIL: object types not derived from mach_types.defs: {sorted(types)}")
        return 2
    names = []
    for path in defs_files:
        names += routines(preprocess(duct, path, flags))
    defs, unparsed = definitions(sources, flags, defined_names(darling))
    if unparsed:
        for name, path in sorted(unparsed.items()):
            print(f"FAIL: {name} ({path.relative_to(darling)}): cannot parse its definition (braces or parentheses do not "
                  "balance after the build's conditionals)")
        return 2
    absent = sorted(set(names) - set(defs) - set(NOT_COMPILED))
    if absent:
        print(f"FAIL: routines no compiled file defines: {absent}")
        return 2
    checked, failures = 0, []
    for name in sorted(set(names)):
        if name not in defs:
            continue
        params, body, path = defs[name]
        objects = [var for words, var in params if types & set(words)]
        objects += re.findall(r"\b([A-Za-z_]\w*)\s*=\s*convert_port\w*\s*\(", body)
        if not objects:
            continue
        checked += 1
        if name in REFUSED_BY_CALLEE:
            continue
        for var in dict.fromkeys(objects):
            use = first_unchecked_use(body, var, defs, types, {})
            if use is not None:
                failures.append(f"{name} ({path.relative_to(darling)}): {var} used before a NULL test: {' '.join(use.split())}")
    # A routine that refuses the null object still returns into the MIG stub, which releases the converted object with
    # the type's destructor: each must take NULL as XNU's does.
    unused = [name for name in destructors if name not in defs]  # the server links: no compiled routine releases these
    for name in sorted(set(destructors) - set(unused)):
        params, body, path = defs[name]
        use = first_unchecked_use(body, params[0][1], defs, types, {}) if params else "no parameter"
        if use is not None:
            failures.append(f"{name} ({path.relative_to(darling)}): destructor uses {params[0][1]} before a NULL test: "
                            f"{' '.join(use.split())}")
    missing = [name for name in EXPECTED if name not in defs or name not in names]
    if missing:
        print(f"FAIL: routines not found, the scan is broken: {missing}")
        return 2
    if checked < MIN_OBJECT_ROUTINES or len(defs_files) < MIN_SUBSYSTEMS:
        print(f"FAIL: the scan covers {checked} routines taking an object in {len(defs_files)} subsystems, below "
              f"{MIN_OBJECT_ROUTINES} in {MIN_SUBSYSTEMS}")
        return 2
    for failure in failures:
        print(f"FAIL: {failure}")
    print(f"mig object guard: {len(set(names))} routines in {len(defs_files)} subsystems, {checked} take an object, "
          f"{len(destructors) - len(unused)} destructors, {len(failures)} unchecked")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

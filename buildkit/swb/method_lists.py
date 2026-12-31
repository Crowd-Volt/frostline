"""Whether a link has to keep Objective-C's method lists as the compiler wrote them, because ld64.lld would spoil them.

For iOS 14 and later lld writes each method list anew in a shorter form, as Apple's linker does. It takes a section that begins with a method list for that list alone
and reads names from it to the section's end. That is right when the object says that its sections may be divided at its symbols (MH_SUBSECTIONS_VIA_SYMBOLS), as clang's
objects do. In an object without that word, as `ld -r` makes them for some closed libraries (Google's MLKitBarcodeScanning), one section holds the lists of all classes, their
variables and their properties. lld then takes these for methods too: the link ends with "rebase target address ... does not fit into chained fixup", or the program has wrong
selectors and classes without their methods. The long form is right on every iOS, so such a link gets -no_objc_relative_method_lists. LLVM's main of December 2026 still has the
fault: only an assertion, which a release leaves out, looks for it."""
import re
import struct

from selector_names import CPU, Libraries, content, inputs, objects

DIVIDED = 0x2000
LIST = re.compile(rb'__OBJC_\$_(?:CATEGORY_)?(?:CLASS|INSTANCE)_METHODS_')           # the names by which lld knows a method list
LONG = '-no_objc_relative_method_lists'


def undivided(data, cpu):
    """Whether an object file in DATA has method lists and may not be divided. A file that is cut off or wrong is the linker's to tell about."""
    try:
        for start in objects(data, cpu):
            commands, _, flags = struct.unpack_from('<III', data, start + 16)
            at = start + 32
            for _ in range(0 if flags & DIVIDED else commands):
                command, size = struct.unpack_from('<II', data, at)
                if size < 8:
                    break
                if command == 2:
                    names, length = struct.unpack_from('<II', data, at + 16)
                    if LIST.search(data, start + names, start + names + length):
                        return True
                at += size
    except (struct.error, ValueError):
        pass
    return False


def options(args):
    """What this final link needs besides ARGS. A library that only an object file asks for counts too, and one that nobody asks for does no harm."""
    cpu = CPU.get(next((args[k + 1] for k, a in enumerate(args[:-1]) if a == '-arch'), None))
    if not cpu:
        return []
    libraries, (named, files) = Libraries(args), inputs(args)
    paths = {*files, *filter(None, (libraries.find(*library) for library in named)), *libraries.static(cpu, named)}
    return [LONG] if any(undivided(content(path), cpu) for path in paths) else []

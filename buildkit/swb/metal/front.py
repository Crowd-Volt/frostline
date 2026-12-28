#!/usr/bin/env -S python3 -I -B
"""metal and metallib: Xcode's shader compiler and its linker, for libraries that Frostline's phones run.

  metal -c A.metal -o A.air [the flags that swift-build and people give]        one source file
  metallib A.air B.air -o default.metallib                                      a library
  metal A.metal B.metal -o default.metallib                                     both at once

The compiler is the phone's own, runtime/indium-metal/msl of this repository, with the changes that lie in metal/ (metal/build.sh puts it into the kit). A
library that it makes is for Frostline alone: neither an iPhone nor Apple's simulator reads it. What the language has and this compiler has not is left out by
name: the source still builds, the library lists what it lacks (library.py), and build.py says it at the end of each build."""
import contextlib
import importlib.util
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import forms  # noqa: E402
import left_out  # noqa: E402
import library  # noqa: E402

PART = Path(os.environ.get('FL_METAL') or HERE.parents[1] / 'metal')            # what metal/build.sh made
TOOLS = ('clang-19', 'llvm-link-19', 'llvm-as-19', 'llvm-nm-19', 'opt-19')

SHARED_MEMORY = 'threadgroup memory of a kind or a size that this compiler does not take'
STITCHABLE = 'a function for SwiftUI effects and other stitching ([[stitchable]]) in a form that is not made yet'
CORE_IMAGE = 'kernels for Core Image (-fcikernel) are not made yet'
BFLOAT = 'bfloat (Metal 3.1) is not made yet, and no half or float stands in for it'
NARROW = 'half, short or ushort in a form that is not made yet, and 32 bits would be read where the app keeps 16'
LACKED = 'it uses %s, which this compiler does not have yet (%s)'
WHOLE = 'short or ushort beside a function that asks how wide a number is (rotate, mulhi, addsat, clz, popcount and their like): 16 bits are computed in 32 here, and the value would be another'
NOT_MADE = 'this compiler does not make it: '
UNREAD = 'an entry point in a form that is not made yet: [[visible]], [[mesh]], one inside a namespace, a rarer template or one that this compiler could not make'


class Stop(Exception):
    pass


# ---------------------------------------------------------------- the words of a source
def without_words(source):
    """SOURCE with its comments and strings blanked, every place kept"""
    return re.sub(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\\n])*"', lambda m: m[0] if m[0] == '"C"' else re.sub(r'[^\n]', ' ', m[0]), source, flags=re.S)


def without_lines(text):
    """Preprocessed TEXT without strings and the preprocessor's own lines, every place kept"""
    return re.sub(r'^[ \t]*#[^\n]*', lambda m: ' ' * len(m[0]), without_words(text), flags=re.M)


def functions_not_made(source, core_image):
    """{name: reason} of the functions of SOURCE that have no place among vertex, fragment and kernel. Without a word an app would start and only the effect would be missing,
    or the code that loads the kernel would fail."""
    text = without_words(source)
    found = {name: STITCHABLE for name in re.findall(r'\[\[\s*stitchable\s*\]\][^;{}()]*?(\w+)\s*\(', text)}
    if not core_image:
        return found
    # a kernel for Core Image is a function with C linkage: `extern "C" float4 f(...) {`, or one inside `extern "C" { namespace coreimage {`
    around = []
    for part in re.finditer(r'([^;{}]*)([;{}])', text):
        before, mark = part.groups()
        if mark == '}':
            around = around[:-1]
        elif mark == '{':
            head = before.split('\n#')[-1]
            named = re.search(r'(\w+)\s*\([^()]*(?:\([^()]*\)[^()]*)*\)\s*(?:const\s*)?$', head)
            own = 'extern' in head and '"C"' in head
            if named and all(one in ('C', 'namespace') for one in around) and (own or 'C' in around):
                found[named[1]] = CORE_IMAGE
            around = [*around, 'C' if own and not named else 'namespace' if re.search(r'\bnamespace\b', head) and not named else 'other']
    return found


def entry_points(text):
    """The names of the functions that preprocessed TEXT puts into a library, as an app asks for them: the name in `host_name("...")` where a function has one, else its own when it
    is no template. It reads what stands between `;`, `{` and `}`, and does not look at parameters. A function that is only declared is none; an instance of a template that has no
    `host_name` has the name of its template."""
    names, masked = set(), without_lines(text)
    for part in re.finditer(r'[^;{}]+', masked):
        attributes = ' '.join(re.findall(r'\[\[(.*?)\]\]', part[0], flags=re.S))
        plain = re.sub(r'\[\[.*?\]\]|__attribute__\s*\(\(.*?\)\)|\bdecltype\s*\([^()]*\)', ' ', part[0], flags=re.S)
        if not re.search(r'\b(?:kernel|vertex|fragment|visible|intersection|object|mesh|host_name)\b', re.sub(r'\([^()]*\)', '', attributes)) \
                and not re.search(r'\b(?:kernel|vertex|fragment)\b', plain.split('(')[0]):
            continue
        host = re.search(r'\bhost_name\s*\(([^()]*)\)', part[0])
        if host:
            names.add(''.join(re.findall(r'"([^"]*)"', text[part.start() + host.start(1):part.start() + host.end(1)]))[:512])
            continue
        if re.match(r'\s*template\s*<', plain) or masked[part.end():part.end() + 1] == ';' and not re.match(r'\s*template\b', plain):
            continue
        own = re.match(r'\s*template\b.*?\b(\w+)\s*<.*>\s*(?:\(|$)', plain, flags=re.S) or re.match(r'[^(]*?(\w+)\s*\(', plain)
        names.add(own[1][:512] if own else ' '.join(part[0].split())[:80])
    return sorted(names - {''})


# ---------------------------------------------------------------- the command line
LANGUAGES = {'1.0', '1.1', '1.2', '2.0', '2.1', '2.2', '2.3', '2.4', '3.0', '3.1', '3.2', '4.0', '4.1'}
# the language that each iOS has: Apple's Metal Shading Language specification 4.1, section 1.6.10
FIRST = ((27, '410'), (26, '400'), (18, '320'), (17, '310'), (16, '300'), (15, '240'), (14, '230'), (13, '220'), (12, '210'), (11, '200'), (10, '120'), (9, '110'), (8, '100'))
WARNINGS = {'-Werror', '-w', '-Wall', '-Wextra', '-Wno-unused-variable', '-Wno-unused-function', '-Wno-deprecated-declarations', '-Wno-error'}
# these change how fast Apple's compiler is, what a debugger or an editor gets, or name a step that is not needed here; the code that comes out does the same
WITHOUT_EFFECT = {'-gline-tables-only', '-frecord-sources', '-index-ignore-system-symbols', '-index-ignore-pcms', '-split-module', '-O0', '-O1', '-O2', '-O3', '-Os', '-fmodules=all', '-fmodules=none',
                  '-fuse-ld=', '-fuse-ld=default', '-fuse-ld=metallib', '-ffast-math'}


def language(target):
    major = int(re.search(r'ios(\d+)', target)[1])
    for first, version in FIRST:
        if major >= first:
            return version
    raise Stop('Metal needs iOS 8 or newer, and %s is older' % target)


def written_out(words, above=()):
    """WORDS with the files in it (@FILE) read"""
    out = []
    for word in words:
        if not word.startswith('@'):
            out.append(word)
            continue
        path = Path(word[1:]).resolve()
        if path in above or len(above) > 32:
            raise Stop('a file of arguments that reads itself: %s' % path)
        out += written_out(shlex.split(path.read_text()), (*above, path))
    return out


class Command:
    def __init__(self, tool, words):
        self.inputs, self.preprocessor, self.warnings, self.dependencies = [], [], [], []
        self.compile, self.core_image, self.output, self.diagnostics = False, False, None, None
        self.version, self.target, self.sdk, self.math, self.precise = None, None, None, 'fast', 'fast'
        words, unknown = written_out(words), []
        while words:
            word = words.pop(0)

            def value():
                if not words:
                    raise Stop('%s needs a value behind it' % word)
                return words.pop(0)
            if word == '-c':
                self.compile = True
            elif word in ('-fcikernel', '-cikernel'):
                self.core_image = True
            elif word == '-o':
                self.output = Path(value())
            elif word == '-target':
                self.target = value()
                if not re.fullmatch(r'air64-apple-ios\d+(?:\.\d+){0,2}-simulator', self.target):
                    raise Stop('shaders are made for the iOS simulator only, not for %s' % self.target)
            elif word in ('-I', '-D', '-U', '-F', '-include', '-isystem', '-iquote'):
                self.preprocessor += [word, value()]
            elif word[:2] in ('-I', '-D', '-U', '-F'):
                self.preprocessor.append(word)
            elif word == '-isysroot':
                self.sdk = value()
            elif word == '-index-store-path':
                value()
            elif word in WITHOUT_EFFECT or word.startswith('-fmodules-cache-path='):
                self.math = 'fast' if word == '-ffast-math' else self.math
            elif word in ('-MMD', '-MD', '-MP'):
                self.dependencies.append(word)
            elif word in ('-MF', '-MT', '-MQ'):
                self.dependencies += [word, value()]
            elif word in ('-serialize-diagnostics', '--serialize-diagnostics'):
                self.diagnostics = value()
            elif word.startswith('-std='):
                said = re.fullmatch(r'-std=(?:ios-|macos-)?metal(\d\.\d)', word)
                if not said or said[1] not in LANGUAGES or word.startswith('-std=macos-'):
                    raise Stop('this compiler does not know the language of %s' % word)
                self.version = said[1].replace('.', '') + '0'
            elif word in ('-fmetal-math-mode=fast', '-fmetal-math-mode=safe', '-fmetal-math-mode=relaxed', '-fno-fast-math'):
                self.math = 'fast' if word.endswith('=fast') else 'safe'        # relaxed lets the compiler take more freedom than safe, and does not ask it to
            elif word in ('-fmetal-math-fp32-functions=fast', '-fmetal-math-fp32-functions=precise'):
                self.precise = word.split('=')[1]
            elif word in WARNINGS:
                self.warnings.append(word)
            elif word.startswith('-W'):
                unknown.append(word)
            elif word.startswith('-'):
                raise Stop('this compiler does not know %s' % word)
            else:
                self.inputs.append(word)
        for word in unknown:
            if not word.startswith('-Wno-') and ('-Werror' in self.warnings or word.startswith('-Werror=')):
                raise Stop('this compiler does not know the warning %s, and a warning is an error here' % word)
        if not self.inputs or not self.output:
            raise Stop('give files and -o FILE')
        self.sources = [one for one in self.inputs if one.endswith('.metal')]
        if self.sources and tool == 'metallib':
            raise Stop('metallib takes what `metal -c` made, not a source file: %s' % self.sources[0])
        if self.compile and (len(self.inputs) != 1 or tool == 'metallib'):
            raise Stop('`metal -c` takes one source file')
        if any(one.endswith('.metallib') for one in self.inputs):
            raise Stop('a finished library cannot be linked into another one: give what `metal -c` made of its sources')
        self.target = self.target or 'air64-apple-ios15.0-simulator'
        self.version = self.version or language(self.target)


# ---------------------------------------------------------------- compiling
class NewerForms(Stop):
    """The compiler stopped at a source with entry points in the newer forms"""


# What the language has and this compiler does not, by the names that Apple's Metal Shading Language specification 4.1 gives. A source that uses one is right, and only the function that does is left out.
LACKS = re.compile(r'''atomic_(?:compare_exchange_weak_explicit|thread_fence|bool|float|long|ulong) | quad_(?:sum|product|min|max|and|or|xor|any|all|vote|ballot|broadcast(?:_first)?|shuffle\w*|prefix_\w+|is_\w+|active_threads_mask)
  | simd_(?:is_first|is_helper_thread|active_threads_mask|vote|ballot|shuffle_(?:rotate|and_fill)_(?:up|down)) | simdgroup_\w+ | make_filled_simdgroup_matrix | (?:un)?pack_\w*(?:norm|srgb)\w* | [iu]?mul24 | [iu]?mad24 | nextafter
  | ilogb | os_log\w* | is_function_constant_defined | visible_function_table | ray | ray_data | ray_flags | raytracing | intersect(?:or|ion_\w+) | (?:instance|primitive)?_?acceleration_structure | texture_buffer | texture1d_array | texture2d_ms_array
  | depth2d_ms(?:_array)? | (?:r|rg|rgb|rgba|rgb10a2|rg11b10f|rgb9e5|srgba|bgra)\d*[a-z]*norm\w* | imageblock\w* | mesh | mesh_grid_properties | object_data | interpolant | interpolation | patch_control_point | (?:render|compute)_(?:command|pipeline_state)
  | command_buffer | primitive_type | uniform | tensor | cooperative_\w+ | get_(?:num_samples|sample_position) | (?:U?(?:CHAR|SHRT|INT|LONG)|SCHAR)_(?:MAX|MIN|BIT)''', re.X)
MEMBERS = re.compile(r'(?:sample|gather)(?:_compare)?|read|write|fence|(?:atomic|get|calculate)_\w+|begin|end|size|data')
ATOMIC = re.compile(r'atomic_(?:load|store|exchange|fetch_\w+)_explicit')
ATTRIBUTES = re.compile(r'primitive_id|barycentric_coord|amplification_(?:id|count)|thread_execution_width|threads_per_simdgroup|(?:quadgroup|dispatch|simdgroups|quadgroups|thread|threads|threadgroup)_\w+|patch_id|position_in_patch|patch_control_points|base_(?:instance|vertex)'
                        r'|(?:sample|viewport_array|render_target_array)_\w+|payload|\w*tile\w*|\w*intersection\w*|\w*tensor\w*|imageblock_data|raster_order_group|origin|direction|(?:min|max)_distance|distance|instance_id|instance_intersection_\w+|geometry_id')


def compiler():
    """The phone's shader compiler as a module of its own: compiling changes functions in it"""
    spec = importlib.util.spec_from_file_location('flmslc', PART / 'compiler/flmslc.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def compile_source(source, command):
    """SOURCE as an object. Its entry points in the newer forms are put into the older one first (forms.py). An instance of a template that the compiler cannot make takes no other with
    it: it is named with what the compiler said, and the file is made without it. When that is not all, the file is made without any of the newer forms, and they are named; if the compiler
    cannot do that either, the file is read as it is written. A function that uses something of Metal which is not here is left out alone too. Any other mistake stops as ever."""
    seen, without = {}, {}
    try:
        return compile_text(source, command, True, seen=seen)
    except Stop as error:
        why = last = error
    for _ in range(ROUNDS):
        found = lacking(str(last), seen)
        if '' in found or found and set(found) <= set(without):  # in a function that others call, or before the first one
            return compile_text(source, command, True, told=found.get('') or next(iter(found.values())), none=True)
        if last is not why and isinstance(why, NewerForms):     # by now every instance has a line of its own
            found = {**{name: said for name, said in not_made(str(last)).items() if name not in {one[0] for one in seen['entries']}}, **found}
        if set(found) <= set(without) and (last is not why or not isinstance(why, NewerForms)):
            break
        without.update(found)
        try:
            return compile_text(source, command, True, without, seen=seen)
        except Stop as error:
            last = error
    if not isinstance(why, NewerForms):
        raise Stop(str(last)) from None
    told = None
    for make in (False, None):
        try:
            return compile_text(source, command, make, told=told)
        except Stop as error:
            told = first_mistake(str(error))
    raise Stop(str(why)) from None


ROUNDS = 40                     # the compiler tells each mistake once, though many instances can have it


def lacking(said, seen):
    """{name of a function: why it is not made} for each mistake that the compiler SAID and that is none of the source: it uses a name which Metal has. The key is '' when it lies in no entry point.
    SEEN has the text after the preprocessor and where each entry point lies in it."""
    found = {}
    for name, attribute in re.findall(r"(?m)^(\w+): parameter \w+ has no supported attribute \[\('(\w+)'", said):
        if ATTRIBUTES.fullmatch(attribute):
            found[name] = LACKED % ('[[%s]]' % attribute, 'a parameter of %s' % name)
    for form in re.findall(r'(?m)^(?:\w+: )?cannot parse declaration: (.*\(&\s*\w+\)\s*\[.*)$', said):
        found[''] = LACKED % ('a reference to an array as a parameter', form[:100])
    for path, line, words in re.findall(r'(?m)^([^\n:]+):(\d+):\d+: (?:fatal )?error: (.*)$', said):
        name = re.match(r"(?:use of undeclared identifier|unknown type name|no template named|no type named) '(\w+)'", words)
        call = re.match(r"no matching function for call to '(\w+)'", words)
        member = re.match(r"no member named '(\w+)' in '(?:const )?(metal::(?:texture|depth|sampler|array|atomic).*)'$", words)
        if name and LACKS.fullmatch(name[1]) or call and ATOMIC.fullmatch(call[1]):
            what = '%s of Metal' % name[1] if name else '%s of Metal with such arguments' % call[1]
        elif member and MEMBERS.fullmatch(member[1]):
            what = '%s of %s' % member.groups()
        elif re.match(r"cannot initialize object parameter of type 'const __generic metal::(?:texture|depth|sampler)", words):
            what = 'a texture inside of an argument buffer'
        else:
            continue
        inside = [name for name, first, last in seen.get('entries', ()) if (at := forms.lines(seen['text'], first, last))[0] in ('', path) and at[1] <= int(line) <= at[2]]
        found.update(dict.fromkeys(inside or [''], LACKED % (what, '%s, line %s' % (os.path.basename(path), line))))
    return found


def first_mistake(said):
    one = re.search(r'(?m)^(.*?):(\d+):\d+: (?:fatal )?error: (.*)$', said)
    return one and '%s%s, line %s: %s' % (NOT_MADE, os.path.basename(one[1]), one[2], one[3][:200])


def not_made(said):
    """{name of an instance: the mistake} out of what the compiler SAID about a source in which every instance has a line of its own"""
    found = {}
    for one in re.split(r'(?m)^(?=[^\n]*: (?:fatal )?error: )', said)[1:]:
        names = re.findall(r'(?m)^ *(?:\d+ )?\|? *extern "C" .*?\b__flmsl_(\w+)\(', one)
        if names:                                               # the last line is where the instance is asked for
            found[names[-1]] = NOT_MADE + re.sub(r'\s+', ' ', one.split('error: ', 1)[1].split('\n', 1)[0])[:200]
    return found


def compile_text(source, command, make, without=None, told=None, seen=None, none=False):
    flmslc = compiler()
    if without is not None and '-ferror-limit=0' not in flmslc.CODEGEN:
        flmslc.CODEGEN = [*flmslc.CODEGEN, '-ferror-limit=0']   # every mistake at once, and not twenty in a round
    text = Path(source).read_text()
    missing = functions_not_made(text, command.core_image)
    flags = list(command.preprocessor)
    sdk = command.sdk or os.environ.get('SDKROOT', '')          # `xcrun metal` in a script of the project names no SDK; the build has it in SDKROOT
    if os.path.isdir(sdk):
        # Only the preprocessor reads the SDK's headers. The code is made with the compiler's own library.
        flags += ['-target', command.target.replace('air64-', 'arm64-', 1), '-isysroot', sdk, '-isystem', sdk + '/usr/include', '-iframework', sdk + '/System/Library/Frameworks']
    whole, newer, pointers = [], [], []
    bfloat, narrow, literals = flmslc.refuse_unimplemented_bfloat, flmslc.refuse_unsupported_narrow, flmslc.float_literals

    def keep_text(preprocessed):                                # the names of what is left out come from the text after the preprocessor
        whole.append(preprocessed)
        if none and len(whole) == 1:
            raise flmslc.UnsupportedLanguageFeature(told)

    def layouts(*what):
        try:
            narrow(*what)
        except flmslc.CompileError as error:
            if not str(error).startswith('unsupported '):       # `unbalanced (`: a mistake in the source
                raise
            raise flmslc.UnsupportedLanguageFeature(str(error)) from error

    def older(preprocessed):
        preprocessed = literals(preprocessed)
        if make is None:
            bfloat(preprocessed)
            return preprocessed
        masked = without_lines(preprocessed)
        sixteen = re.compile(r'\b(?:%s)\b' % '|'.join([forms.NARROW, *map(re.escape, flmslc.narrow_alias_names(masked))]))
        entries = []
        said, left = forms.older(preprocessed, masked, lambda what: bool(sixteen.search(what)), make, without, entries)
        if seen is not None:
            seen.update(text=preprocessed, entries=entries)
        newer.append(said != preprocessed)
        pointers.append(forms.POINTERS in said)
        missing.update({name: without[name] if what is None else BFLOAT if 'bfloat' in what else NARROW for name, what in left})
        bfloat(said)                                            # what is left of it is not only in instances
        return said
    flmslc.refuse_unimplemented_bfloat, flmslc.refuse_unsupported_narrow, flmslc.float_literals = keep_text, layouts, older
    with tempfile.TemporaryDirectory(prefix='fl-metal-') as work:
        work = Path(work)
        alone = work / 'alone.metallib'
        options = flmslc.CompileOptions(source_path=str(Path(source).resolve()), preprocessor_flags=flags, warnings=command.warnings, dependencies=command.dependencies,
                                        diagnostics=command.diagnostics, language_version=command.version, line_markers=True, math_mode=command.math, fp32_functions=command.precise,
                                        source_warning_errors=False)
        nothing = {}
        try:
            code, _, entries = flmslc.compile_msl(text, keep=str(work), object_only=True, standalone=str(alone), options=options)
            if any(pointers) and re.search(r'^(?!declare).*\bcall\b[^@"]*%[\w.]+\(', (work / 'object.ll').read_text(), re.M):
                raise flmslc.CompileError('a call through a pointer to a function')
            missing = {**dict.fromkeys(entry_points(whole[0]), UNREAD), **missing}      # what reads as an entry point and is not in the library
        except flmslc.UnsupportedThreadgroupMemory as error:
            nothing = {**dict.fromkeys(entry_points(whole[0]), SHARED_MEMORY), **dict.fromkeys(error.functions, SHARED_MEMORY)}
        except flmslc.UnsupportedLanguageFeature as error:
            why = next(words for start, words in (('bfloat', BFLOAT), ('16-bit', WHOLE), ('', NARROW)) if str(error).startswith(start))
            nothing = dict.fromkeys(entry_points(whole[0]), told or why)     # TOLD is a mistake that stood in the way before, and it can be the source's
        except flmslc.CompileError as error:
            raise (NewerForms if make and any(newer) else Stop)(str(error)) from error
        if nothing:                                             # nothing of this file is made and nothing of it is guessed: all its functions are named
            missing.update(nothing)
            code, _, entries = flmslc.compile_msl('', keep=str(work), object_only=True)
        missing = {**functions_not_made(whole[0], False), **missing}                    # those of an included file too
        missing = {name: reason for name, reason in missing.items() if name not in {one for _, one in entries}}
        alone = alone.read_bytes() if alone.exists() else b''
        said = subprocess.run(['llvm-nm-19', '--undefined-only', str(work / 'object.air')], capture_output=True, text=True, check=True).stdout
        undefined = [line.split()[-1] for line in said.splitlines() if line.split() and not line.split()[-1].startswith(('air.', 'llvm.'))]
        lowered = (work / 'air.ll').read_text() if alone else ''
        return library.make_object(entries, code, alone, undefined, bool(lowered) and flmslc._inline_resource_wrappers(lowered) != lowered, missing)


# ---------------------------------------------------------------- linking
def link(objects, names):
    """One library of OBJECTS, which come from the files NAMES"""
    made, missing, where = [library.read_object(one) for one in objects], {}, {}
    for one, name in zip(made, names):
        for _, entry in one['entries']:
            if entry in where:
                raise Stop('%s and %s both have a function %s' % (where[entry], name, entry))
            where[entry] = name
    for one, name in zip(made, names):
        for entry, reason in one['missing'].items():
            if entry in where and reason != UNREAD:             # one that only reads like an entry point and has the name of another file's stops nothing
                raise Stop('%s and %s both have a function %s' % (where[entry], name, entry))
            if entry not in where:
                missing[entry] = reason
    if not where:
        return library.with_missing(library.container([]), missing)
    if len(made) == 1 and made[0]['alone'] and not made[0]['undefined'] and not made[0]['wrappers']:
        data = made[0]['alone']
    else:
        flmslc = compiler()
        try:
            data = flmslc.link_msl_objects([one['code'] for one in made], [tuple(entry) for one in made for entry in one['entries']])
        except flmslc.CompileError as error:
            raise Stop(str(error)) from error
    return library.with_missing(data, {**missing, **not_for_the_phone(data)})


def not_for_the_phone(data):
    """{name: reason} of the functions that the phone's own translator leaves out, asked before the app is on a phone (metal/build.sh makes `translate` of the same source)"""
    names = {name for name, _, _ in library.functions(data)}
    with tempfile.TemporaryDirectory(prefix='fl-metal-') as work:
        (Path(work) / 'a.metallib').write_bytes(data)
        try:
            done = subprocess.run([str(PART / 'translate'), 'a.metallib'], cwd=work, capture_output=True, text=True, errors='replace', timeout=300)
        except (OSError, subprocess.TimeoutExpired) as error:
            print('metal: note: whether the phone can run these functions was not looked at: %s' % error, file=sys.stderr)
            return {}
    return {name: why for name, why in re.findall(r'Iridium: leaving out ([^:\n]+): ([^\n]+)', done.stderr) if name in names}


@contextlib.contextmanager
def whole(output):
    """A file beside OUTPUT that takes its place when all went well, so that nobody reads half of one"""
    output.parent.mkdir(parents=True, exist_ok=True)
    part = output.with_name('.%s.%s' % (output.name, uuid.uuid4().hex))
    try:
        yield part
        part.replace(output)
    finally:
        part.unlink(missing_ok=True)


def main(tool, words):
    if words in (['--version'], ['-v'], ['-version']):
        print('Frostline metal 1.0 (flmslc)')
        return 0
    if not (PART / 'compiler/flmslc.py').is_file() or any(shutil.which(one) is None for one in TOOLS):
        raise Stop('Metal shaders need a part that this kit does not have: run buildkit/toolchain/setup.sh again')
    command = Command(tool, words)
    if command.compile:
        data = compile_source(command.inputs[0], command)
    else:
        data = link([compile_source(one, command) if one in command.sources else Path(one).read_bytes() for one in command.inputs], command.inputs)
    with whole(command.output) as part:
        part.write_bytes(data)
    if not command.compile:
        left_out.say(command.output, ['Metal: ' + one for one in library.in_words(library.missing(data), {name for name, _, _ in library.functions(data)}, left_out.short(command.output))])
    return 0


if __name__ == '__main__':
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda got, frame: sys.exit(128 + got))
    try:
        sys.exit(main(os.path.basename(sys.argv[0]), sys.argv[1:]))
    except KeyboardInterrupt:                                   # the engine stops a step so; it ends by the signal and says nothing
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGINT)
    except (Stop, ValueError, OSError, subprocess.SubprocessError) as error:
        source = next((word for word in sys.argv[1:] if word.endswith('.metal')), None)
        said = re.sub(r'^clang-19 \S* ?failed:\n', '', str(error)).replace('__flmsl_', '')         # what the compiler puts before an entry point's name
        # clang's own words name the place; a sentence of this file gets the source's name
        print(said if re.search(r'^\S+:\d+:\d+: (?:fatal )?error: ', said, re.M) else '%serror: %s' % (source + ':1:1: ' if source else '', said), file=sys.stderr)
        sys.exit(1)

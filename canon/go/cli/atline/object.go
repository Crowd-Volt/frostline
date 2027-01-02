// Package atline answers `frostline device at FILE:LINE`: what the app's variables hold when it comes by a line of its source.
//
// The debug information stays where the build left it, in the object files that the program names, and is read here, as the caller: the
// service need not see anybody's source or build folder. The app's observer gets places and expressions, and gives words
// (runtime/linux-ui-observer/line_look.m).
package atline

import (
	"bytes"
	"cmp"
	"debug/dwarf"
	"debug/macho"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"hash/fnv"
	"io"
	"io/fs"
	"os"
	"path"
	"slices"
	"strconv"
	"strings"

	"frostline/domain/linelook"
)

const objectMost = 512 << 20 // bytes of the debug information of one object file that are read

var (
	errNoDebug = errors.New("no debug information")
	errOther   = errors.New("made of other sources")
)

// object is one compiled file with its debug information.
type object struct {
	file  *macho.File
	data  *dwarf.Data
	image string
	path  string // as the program names it: a file, or "library.a(member.o)"
	loc   []byte // __debug_loc
	hints []byte // what the linker may make shorter
	text  []text
	units []unit
}

// text is a section of instructions.
type text struct {
	body   []byte
	relocs []macho.Reloc
	at     uint64
}

type unit struct {
	entry *dwarf.Entry
	rows  []row
	low   uint64
}

// row is one address of a line.
type row struct {
	file string
	at   uint64
	line int
	stmt bool
	body bool // the prologue of a function ends here
	end  bool
}

// build is what was opened of what the app was made from.
type build struct {
	files map[string]*archive // by the library's path
}

// archive is a library: its members are read where they lie, for it may be larger than this machine's memory.
type archive struct {
	file    *os.File
	members map[string][]span
}

type span struct{ at, size int64 }

func (b *build) close() {
	for _, one := range b.files {
		_ = one.file.Close()
	}
	b.files = nil
}

// open gives what an object file says of SOURCE, or "library.a(member.o)": errOther when it was not made of it. A library may hold several of one name.
func (b *build) open(one linelook.Object, source string) ([]*object, error) {
	name, member, inside := strings.Cut(one[1], ".a(")
	if !inside {
		f, size, err := regular(name)
		if err != nil {
			return nil, err
		}
		defer f.Close() //nolint:errcheck // read only
		o, err := read(one, io.NewSectionReader(f, 0, size), source)
		if err != nil {
			return nil, err
		}
		return []*object{o}, nil
	}
	library, err := b.archive(name + ".a")
	if err != nil {
		return nil, err
	}
	out := []*object{}
	err = fmt.Errorf("%w: no %s in the library", errNoDebug, member)
	for _, m := range library.members[strings.TrimSuffix(member, ")")] {
		o, wrong := read(one, io.NewSectionReader(library.file, m.at, m.size), source)
		if err = wrong; wrong == nil {
			out = append(out, o)
		}
	}
	if len(out) != 0 {
		err = nil
	}
	return out, err
}

func regular(name string) (*os.File, int64, error) {
	if info, err := os.Stat(name); err != nil || !info.Mode().IsRegular() {
		return nil, 0, cmp.Or(err, fs.ErrNotExist) // a pipe of this name would never end
	}
	f, err := os.Open(name) //nolint:gosec // the caller's own build, as the program itself names it
	if err != nil {
		return nil, 0, err //nolint:wrapcheck // it names the file
	}
	info, err := f.Stat()
	if err != nil {
		_ = f.Close()
		return nil, 0, err //nolint:wrapcheck // it names the file
	}
	return f, info.Size(), nil
}

// archive reads the table of a library once: where each member lies.
func (b *build) archive(name string) (*archive, error) {
	if one := b.files[name]; one != nil {
		return one, nil
	}
	f, size, err := regular(name)
	if err != nil {
		return nil, err
	}
	out := &archive{file: f, members: map[string][]span{}}
	const head = 60
	entry := make([]byte, head)
	for at := int64(8); at+head <= size; {
		if _, err = f.ReadAt(entry, at); err != nil {
			break
		}
		member := strings.TrimSpace(string(entry[:16]))
		length, err := strconv.ParseInt(strings.TrimSpace(string(entry[48:58])), 10, 64)
		if err != nil || length < 0 || length > size-at-head {
			break
		}
		body := span{at + head, length}
		if long, ok := strings.CutPrefix(member, "#1/"); ok {
			n, convErr := strconv.ParseInt(long, 10, 64)
			if convErr != nil || n < 0 || n > min(length, 4096) {
				break
			}
			letters := make([]byte, n)
			if _, err = f.ReadAt(letters, body.at); err != nil {
				break
			}
			member, body = strings.TrimRight(string(letters), "\x00"), span{body.at + n, length - n}
		}
		member = strings.TrimSuffix(member, "/")
		out.members[member] = append(out.members[member], body)
		at += head + length + length%2
	}
	if b.files == nil {
		b.files = map[string]*archive{}
	}
	b.files[name] = out
	return out, nil
}

// read takes the debug sections, with the addresses that are another section's put in, and the line tables. It gives errOther when no line table names
// the source: a program is made of thousands of files, and one is asked for.
func read(one linelook.Object, from *io.SectionReader, source string) (*object, error) {
	f, err := macho.NewFile(from)
	if err != nil {
		return nil, fmt.Errorf("%s: %w", one[1], err)
	}
	o := &object{file: f, image: one[0], path: one[1]}
	debug, whole := map[string]*macho.Section{}, uint64(0)
	for _, s := range f.Sections {
		if name, ok := strings.CutPrefix(s.Name, "__debug_"); ok && uint64(s.Offset)+s.Size <= uint64(from.Size()) { //nolint:gosec // a size is not below 0
			debug[name] = s
			whole += s.Size
		}
	}
	if debug["info"] == nil || debug["line"] == nil {
		return nil, errNoDebug
	}
	if whole > objectMost {
		return nil, fmt.Errorf("%s has more than %d MB of debug information", one[1], objectMost>>20)
	}
	sections, named := map[string][]byte{}, false
	for _, name := range []string{"line", "line_str"} {
		if debug[name] == nil {
			continue
		}
		if sections[name], err = o.section(debug[name]); err != nil {
			return nil, err
		}
		named = named || bytes.Contains(sections[name], []byte(path.Base(source)))
	}
	if !named {
		return nil, errOther
	}
	for name, s := range debug {
		if sections[name] == nil {
			if sections[name], err = o.section(s); err != nil {
				return nil, err
			}
		}
	}
	for _, s := range f.Sections {
		if s.Flags&0x80000000 == 0 || uint64(s.Offset)+s.Size > uint64(from.Size()) { //nolint:gosec // a size is not below 0
			continue // it has no instructions only
		}
		body, wrong := s.Data()
		if wrong != nil {
			return nil, fmt.Errorf("%s: %w", one[1], wrong)
		}
		o.text = append(o.text, text{body: body, relocs: s.Relocs, at: s.Addr})
	}
	o.hints = hints(f, from)
	if err := o.tables(sections); err != nil {
		return nil, err
	}
	return o, nil
}

func (o *object) section(s *macho.Section) ([]byte, error) {
	body, err := s.Data()
	if err != nil {
		return nil, fmt.Errorf("%s: %w", o.path, err)
	}
	for _, r := range s.Relocs {
		if !r.Extern || r.Len != 3 || o.file.Symtab == nil || int(r.Value) >= len(o.file.Symtab.Syms) || uint64(r.Addr)+8 > uint64(len(body)) {
			continue // one against a section has its address in place
		}
		place := body[r.Addr : r.Addr+8]
		binary.LittleEndian.PutUint64(place, binary.LittleEndian.Uint64(place)+o.file.Symtab.Syms[r.Value].Value)
	}
	return body, nil
}

// hints is the table of LC_LINKER_OPTIMIZATION_HINT.
func hints(f *macho.File, from *io.SectionReader) []byte {
	for _, l := range f.Loads {
		if raw := l.Raw(); len(raw) >= 16 && binary.LittleEndian.Uint32(raw) == 0x2e {
			at, size := int64(binary.LittleEndian.Uint32(raw[8:])), int64(binary.LittleEndian.Uint32(raw[12:]))
			if at+size > from.Size() {
				return nil
			}
			out := make([]byte, size)
			if _, err := from.ReadAt(out, at); err != nil {
				return nil
			}
			return out
		}
	}
	return nil
}

func (o *object) tables(sections map[string][]byte) error {
	data, err := dwarf.New(sections["abbrev"], nil, nil, sections["info"], sections["line"], nil, sections["ranges"], sections["str"])
	if err != nil {
		return fmt.Errorf("%s: %w", o.path, err)
	}
	for name, as := range map[string]string{"addr": "addr", "line_str": "line_str", "str_offs": "str_offsets", "rnglists": "rnglists"} {
		if body := sections[name]; body != nil {
			if err = data.AddSection(".debug_"+as, body); err != nil {
				return fmt.Errorf("%s: %w", o.path, err)
			}
		}
	}
	o.data, o.loc = data, sections["loc"]
	reader := data.Reader()
	for {
		e, err := reader.Next()
		if err != nil {
			return fmt.Errorf("%s: %w", o.path, err)
		}
		if e == nil {
			return nil
		}
		reader.SkipChildren()
		if e.Tag != dwarf.TagCompileUnit {
			continue
		}
		u := unit{entry: e}
		u.low, _ = e.Val(dwarf.AttrLowpc).(uint64)
		lines, err := data.LineReader(e)
		if err != nil {
			return fmt.Errorf("%s: %w", o.path, err)
		}
		var one dwarf.LineEntry
		for lines != nil && lines.Next(&one) == nil {
			r := row{at: one.Address, line: one.Line, stmt: one.IsStmt, body: one.PrologueEnd, end: one.EndSequence}
			if one.File != nil {
				r.file = one.File.Name
			}
			u.rows = append(u.rows, r)
		}
		if len(u.rows) != 0 {
			slices.SortStableFunc(u.rows, func(a, b row) int { return cmp.Compare(a.at, b.at) })
			o.units = append(o.units, u)
		}
	}
}

// codeMost is how many instructions of a function are compared with the program's.
const codeMost = 16000

// code is what the instructions from START on are, up to END and past AT. Those that the linker writes anew are marked and not counted: what a relocation
// is for, and what it may make shorter once it knows the addresses.
func (o *object) code(start, end, at uint64) (linelook.Code, bool) {
	out := linelook.Code{}
	i := slices.IndexFunc(o.text, func(t text) bool { return start >= t.at && start < t.at+uint64(len(t.body)) })
	if i < 0 || start&3 != 0 {
		return out, false
	}
	t := o.text[i]
	words := min((min(end, t.at+uint64(len(t.body)))-start)/4, max(codeMost, (at-start)/4+1))
	if words == 0 || words > linelook.WordsMost {
		return out, false
	}
	body := t.body[start-t.at:]
	skip := make([]byte, (words+7)/8)
	mark := func(at uint64) {
		if at >= start && at < start+words*4 {
			skip[(at-start)/32] |= 1 << ((at - start) / 4 % 8)
		}
	}
	for _, r := range t.relocs {
		mark(t.at + uint64(r.Addr))
	}
	for rest := o.hints; len(rest) != 0; { // the kind, how many, and their addresses
		kind, n := binary.Uvarint(rest)
		if n <= 0 || kind == 0 {
			break
		}
		rest = rest[n:]
		many, n := binary.Uvarint(rest)
		if n <= 0 || many > uint64(len(rest)) {
			break
		}
		rest = rest[n:]
		for range many {
			address, n := binary.Uvarint(rest)
			if n <= 0 {
				return out, false
			}
			rest = rest[n:]
			mark(address)
		}
	}
	sum := fnv.New64a()
	for i := uint64(0); i < words; i++ {
		if skip[i/8]>>(i%8)&1 == 0 {
			_, _ = sum.Write(body[i*4 : i*4+4])
		}
	}
	return linelook.Code{Words: words, Skip: hex.EncodeToString(skip), Sum: fmt.Sprintf("%016x", sum.Sum64())}, true
}

// same says that a source file is the one that was named: by its last parts.
func same(file, want string) bool {
	file, want = path.Clean("/"+file), path.Clean("/"+want)
	return strings.HasSuffix(file, want)
}

// symbol is the function that holds an address, as the program names it: the nearest before it.
func (o *object) symbol(at uint64) (string, uint64) {
	name, start := "", uint64(0)
	if o.file.Symtab == nil {
		return "", 0
	}
	for _, s := range o.file.Symtab.Syms {
		if s.Type&0xe0 != 0 || s.Type&0x0e != 0x0e || s.Value > at || s.Value < start || strings.HasPrefix(s.Name, "l") || strings.HasPrefix(s.Name, "L") {
			continue
		}
		if name == "" || s.Value > start {
			name, start = s.Name, s.Value
		}
	}
	return name, start
}

// lineOf is the source line of a place in a function, 0 when it is not of this object.
func (o *object) lineOf(symbol string, offset uint64) (string, int) {
	if o.file.Symtab == nil || symbol == "" {
		return "", 0
	}
	i := slices.IndexFunc(o.file.Symtab.Syms, func(s macho.Symbol) bool { return s.Name == "_"+symbol && s.Type&0x0e == 0x0e })
	if i < 0 {
		return "", 0
	}
	at := o.file.Symtab.Syms[i].Value + offset
	for _, u := range o.units {
		k, _ := slices.BinarySearchFunc(u.rows, at+1, func(r row, at uint64) int { return cmp.Compare(r.at, at) })
		for k--; k >= 0 && !u.rows[k].end; k-- {
			if u.rows[k].line != 0 {
				return u.rows[k].file, u.rows[k].line
			}
		}
	}
	return "", 0
}

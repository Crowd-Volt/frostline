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
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path"
	"slices"
	"strconv"
	"strings"
)

const objectMost = 512 << 20 // bytes of one object file or library that are read

var errNoDebug = errors.New("no debug information")

// object is one compiled file with its debug information.
type object struct {
	file  *macho.File
	data  *dwarf.Data
	image string
	path  string
	loc   []byte // __debug_loc
	units []unit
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

// open reads PATH, or "library.a(member.o)".
func open(image, name string) (*object, error) {
	file, member, inside := strings.Cut(name, ".a(")
	if inside {
		file += ".a"
	}
	raw, err := readSome(file)
	if err != nil {
		return nil, err
	}
	if inside {
		if raw, err = memberOf(raw, strings.TrimSuffix(member, ")")); err != nil {
			return nil, err
		}
	}
	f, err := macho.NewFile(bytes.NewReader(raw))
	if err != nil {
		return nil, fmt.Errorf("%s: %w", name, err)
	}
	o := &object{file: f, image: image, path: name}
	err = o.read(raw)
	return o, err
}

func readSome(name string) ([]byte, error) {
	if info, err := os.Stat(name); err != nil || !info.Mode().IsRegular() {
		return nil, cmp.Or(err, fs.ErrNotExist) // a pipe of this name would never end
	}
	f, err := os.Open(name) //nolint:gosec // the caller's own build, as the program itself names it
	if err != nil {
		return nil, err //nolint:wrapcheck // it names the file
	}
	defer f.Close() //nolint:errcheck // read only
	raw, err := io.ReadAll(io.LimitReader(f, objectMost+1))
	if err != nil {
		return nil, err //nolint:wrapcheck // it names the file
	}
	if len(raw) > objectMost {
		return nil, fmt.Errorf("%s is larger than %d MB", name, objectMost>>20)
	}
	return raw, nil
}

// memberOf is one file of an ar library.
func memberOf(raw []byte, want string) ([]byte, error) {
	const head = 60
	for at := 8; at+head <= len(raw); {
		name := strings.TrimSpace(string(raw[at : at+16]))
		size, err := strconv.Atoi(strings.TrimSpace(string(raw[at+48 : at+58])))
		if err != nil || size < 0 || at+head+size > len(raw) {
			break
		}
		body := raw[at+head : at+head+size]
		if long, ok := strings.CutPrefix(name, "#1/"); ok {
			n, convErr := strconv.Atoi(long)
			if convErr != nil || n < 0 || n > len(body) {
				break
			}
			name, body = strings.TrimRight(string(body[:n]), "\x00"), body[n:]
		}
		if strings.TrimSuffix(name, "/") == want {
			return body, nil
		}
		at += head + size + size%2
	}
	return nil, fmt.Errorf("%w: no %s in the library", errNoDebug, want)
}

// read takes the debug sections, with the addresses that are another section's put in, and the line tables.
func (o *object) read(raw []byte) error {
	sections := map[string][]byte{}
	for _, s := range o.file.Sections {
		name, ok := strings.CutPrefix(s.Name, "__debug_")
		if !ok || uint64(s.Offset)+s.Size > uint64(len(raw)) {
			continue
		}
		body := bytes.Clone(raw[s.Offset : uint64(s.Offset)+s.Size])
		for _, r := range s.Relocs {
			if !r.Extern || r.Len != 3 || o.file.Symtab == nil || int(r.Value) >= len(o.file.Symtab.Syms) || uint64(r.Addr)+8 > uint64(len(body)) {
				continue // one against a section has its address in place
			}
			place := body[r.Addr : r.Addr+8]
			binary.LittleEndian.PutUint64(place, binary.LittleEndian.Uint64(place)+o.file.Symtab.Syms[r.Value].Value)
		}
		sections[name] = body
	}
	if len(sections["info"]) == 0 {
		return errNoDebug
	}
	data, err := dwarf.New(sections["abbrev"], nil, nil, sections["info"], sections["line"], nil, sections["ranges"], sections["str"])
	if err != nil {
		return fmt.Errorf("%s: %w", o.path, err)
	}
	for name, body := range sections {
		if name == "addr" || name == "line_str" || name == "str_offs" || name == "rnglists" {
			if name == "str_offs" {
				name = "str_offsets"
			}
			if err = data.AddSection(".debug_"+name, body); err != nil {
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

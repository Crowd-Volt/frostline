package atline

import (
	"debug/dwarf"
	"encoding/binary"
	"encoding/hex"
	"math"
	"slices"
	"strconv"
	"strings"

	"frostline/domain/linelook"
)

// lineAfter is how far a line without code may stand for the next one with some.
const lineAfter = 30

// sources are the files that end in the name that was asked for.
func (o *object) sources(file string) []string {
	out := []string{}
	for _, u := range o.units {
		for i, r := range u.rows {
			if (i == 0 || r.file != u.rows[i-1].file) && !slices.Contains(out, r.file) && same(r.file, file) {
				out = append(out, r.file)
			}
		}
	}
	return out
}

// near is the first line from WANT to MOST that the app comes by in FILE, and where: one place for each function that was made of it.
func (o *object) near(file string, want, most int) (int, []linelook.Place) {
	lines := []int{}
	for _, u := range o.units {
		for _, r := range u.rows {
			if r.stmt && !r.end && r.line >= want && r.line <= most && r.file == file {
				lines = append(lines, r.line)
			}
		}
	}
	slices.Sort(lines)
	for _, line := range slices.Compact(lines) {
		if places := o.places(file, line); len(places) != 0 {
			return line, places
		}
	}
	return 0, nil
}

// places are where LINE of FILE begins.
func (o *object) places(file string, line int) []linelook.Place {
	out := []linelook.Place{}
	for i := range o.units {
		u := &o.units[i]
		if !slices.ContainsFunc(u.rows, func(r row) bool { return r.line == line && r.file == file }) {
			continue
		}
		reader := o.data.Reader()
		reader.Seek(u.entry.Offset)
		if _, err := reader.Next(); err != nil {
			continue
		}
		for depth := 1; depth > 0; {
			e, err := reader.Next()
			if e == nil || err != nil {
				break
			}
			if e.Tag == 0 {
				depth--
				continue
			}
			ranges := o.ranges(e)
			if e.Tag != dwarf.TagSubprogram || len(ranges) == 0 {
				if e.Children {
					depth++
				}
				continue
			}
			if at, ok := u.first(ranges, file, line); ok {
				if p, good := o.placeIn(u, e, ranges, at, line); good {
					out = append(out, p)
				}
			}
			reader.SkipChildren()
		}
	}
	return out
}

func (o *object) ranges(e *dwarf.Entry) [][2]uint64 {
	if e.Val(dwarf.AttrLowpc) == nil && e.Val(dwarf.AttrRanges) == nil {
		return nil
	}
	r, err := o.data.Ranges(e)
	if err != nil {
		return nil
	}
	return r
}

func within(ranges [][2]uint64, at uint64) bool {
	return slices.ContainsFunc(ranges, func(r [2]uint64) bool { return at >= r[0] && at < r[1] })
}

// first is the first address of the line in a function, behind its prologue: before that neither its frame nor its arguments are there. The line of the
// `func` itself is all prologue, and stands for where its body begins.
func (u *unit) first(ranges [][2]uint64, file string, line int) (uint64, bool) {
	start := uint64(math.MaxUint64)
	for _, r := range u.rows {
		if r.body && within(ranges, r.at) {
			start = min(start, r.at)
		}
	}
	head := start != math.MaxUint64
	if !head {
		start = ranges[0][0]
	}
	before := false
	for _, r := range u.rows {
		if r.end || r.line != line || r.file != file || !within(ranges, r.at) {
			continue
		}
		if r.stmt && r.at >= start {
			return r.at, true
		}
		before = before || r.at < start
	}
	return start, head && before
}

func (o *object) placeIn(u *unit, function *dwarf.Entry, ranges [][2]uint64, at uint64, line int) (linelook.Place, bool) {
	symbol, start := o.symbol(at)
	p := linelook.Place{Image: o.image, Object: o.path, Symbol: symbol, Offset: at - start, Frame: 29, Vars: []linelook.Variable{}}
	i := slices.IndexFunc(ranges, func(r [2]uint64) bool { return at >= r[0] && at < r[1] })
	if symbol == "" || i < 0 {
		return p, false
	}
	code, ok := o.code(start, ranges[i][1], at)
	if !ok {
		return p, false
	}
	p.Code = code
	if base, ok := function.Val(dwarf.AttrFrameBase).([]byte); ok && len(base) == 1 && base[0] >= 0x50 && base[0] < 0x70 {
		p.Frame = int(base[0] - 0x50)
	}
	reader := o.data.Reader()
	reader.Seek(function.Offset)
	if _, err := reader.Next(); err != nil {
		return p, true
	}
	generics := map[int]string{}
	for depth := 1; depth > 0; {
		e, err := reader.Next()
		if e == nil || err != nil {
			break
		}
		switch {
		case e.Tag == 0:
			depth--
			continue
		case e.Tag == dwarf.TagLexDwarfBlock && within(o.ranges(e), at):
			depth++
			continue
		case e.Tag != dwarf.TagFormalParameter && e.Tag != dwarf.TagVariable:
			reader.SkipChildren()
			continue
		}
		reader.SkipChildren()
		name, _ := e.Val(dwarf.AttrName).(string)
		where := o.location(u, e, at)
		if name == "" || where == nil {
			continue
		}
		if index, ok := strings.CutPrefix(name, "$τ_0_"); ok {
			if n, convErr := strconv.Atoi(index); convErr == nil && n < 2 {
				generics[n] = hex.EncodeToString(where)
			}
			continue
		}
		if strings.HasPrefix(name, "$") || e.Tag == dwarf.TagVariable && declared(e) >= line {
			continue // the line comes before its first value, and what lies there is anything
		}
		one := linelook.Variable{Name: name, Expr: hex.EncodeToString(where), Type: o.typeOf(e)}
		if i := slices.IndexFunc(p.Vars, func(v linelook.Variable) bool { return v.Name == name }); i >= 0 {
			p.Vars = slices.Delete(p.Vars, i, i+1) // an inner one of the same name stands before it
		}
		if len(p.Vars) < linelook.VarsMost {
			p.Vars = append(p.Vars, one)
		}
	}
	for n := range 2 {
		if g, ok := generics[n]; ok && n == len(p.Generics) {
			p.Generics = append(p.Generics, g)
		}
	}
	return p, true
}

func declared(e *dwarf.Entry) int {
	line, _ := e.Val(dwarf.AttrDeclLine).(int64)
	return int(line)
}

// location is the expression that finds a variable at an address, nil when it is nowhere there.
func (o *object) location(u *unit, e *dwarf.Entry, at uint64) []byte {
	switch v := e.Val(dwarf.AttrLocation).(type) {
	case []byte:
		return v
	case int64: // a list: from, to, size and expression, with addresses from the unit's first on
		base := u.low
		for i := v; i >= 0 && i+16 <= int64(len(o.loc)); {
			from, to := binary.LittleEndian.Uint64(o.loc[i:]), binary.LittleEndian.Uint64(o.loc[i+8:])
			i += 16
			if from == 0 && to == 0 {
				return nil
			}
			if from == math.MaxUint64 {
				base = to
				continue
			}
			if i+2 > int64(len(o.loc)) {
				return nil
			}
			size := int64(binary.LittleEndian.Uint16(o.loc[i:]))
			i += 2
			if i+size > int64(len(o.loc)) {
				return nil
			}
			if at >= base+from && at < base+to {
				return o.loc[i : i+size]
			}
			i += size
		}
	}
	return nil
}

// typeOf is what a variable is: a type of Swift's as its mangled name, or one of C's as "c", its kind and its size. "" when it is neither.
func (o *object) typeOf(e *dwarf.Entry) string {
	reader := o.data.Reader()
	pointers := 0
	for range 12 {
		at, ok := e.Val(dwarf.AttrType).(dwarf.Offset)
		if !ok {
			return ""
		}
		reader.Seek(at)
		next, err := reader.Next()
		if next == nil || err != nil {
			return ""
		}
		e = next
		name, _ := e.Val(dwarf.AttrLinkageName).(string)
		if short, _ := e.Val(dwarf.AttrName).(string); name == "" && strings.HasPrefix(short, "$s") {
			name = short
		}
		if swift, ok := strings.CutPrefix(name, "$s"); ok && pointers == 0 {
			return strings.TrimSuffix(strings.TrimSuffix(swift, "D"), "z")
		}
		size, _ := e.Val(dwarf.AttrByteSize).(int64)
		switch e.Tag { //nolint:exhaustive // every other kind has no value to write
		case dwarf.TagConstType, dwarf.TagTypedef, dwarf.TagVolatileType:
		case dwarf.TagPointerType:
			pointers++
			if e.Val(dwarf.AttrType) == nil {
				return "cp8"
			}
		case dwarf.TagStructType:
			if pointers == 1 && e.Val(appleRuntimeClass) != nil {
				return "co8"
			}
			fallthrough
		default:
			if pointers > 0 {
				return "cp8"
			}
			return cNumber(e, size)
		}
	}
	return ""
}

const appleRuntimeClass dwarf.Attr = 0x3fe6

func cNumber(e *dwarf.Entry, size int64) string {
	kind := ""
	encoding, _ := e.Val(dwarf.AttrEncoding).(int64)
	switch {
	case e.Tag == dwarf.TagEnumerationType:
		kind = "i"
	case e.Tag != dwarf.TagBaseType:
	case encoding == 2:
		kind = "b"
	case encoding == 4:
		kind = "f"
	case encoding == 5 || encoding == 6:
		kind = "i"
	case encoding == 7 || encoding == 8:
		kind = "u"
	}
	if kind == "" || size != 1 && size != 2 && size != 4 && size != 8 {
		return ""
	}
	return "c" + kind + strconv.FormatInt(size, 10)
}

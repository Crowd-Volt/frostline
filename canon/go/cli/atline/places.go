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

// lineNear is the first line from WANT on that has code in FILE, 0 for none.
func (o *object) lineNear(file string, want int) int {
	best := 0
	for _, u := range o.units {
		for _, r := range u.rows {
			if r.stmt && !r.end && r.line >= want && r.line <= want+lineAfter && (best == 0 || r.line < best) && same(r.file, file) {
				best = r.line
			}
		}
	}
	return best
}

// places are where LINE of FILE begins, one for each function that was made of it.
func (o *object) places(file string, line int) []linelook.Place {
	out := []linelook.Place{}
	for i := range o.units {
		u := &o.units[i]
		if !slices.ContainsFunc(u.rows, func(r row) bool { return r.line == line && same(r.file, file) }) {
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
				if p, good := o.placeIn(u, e, at); good {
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

// first is the first address of the line in a function, behind its prologue: before that neither its frame nor its arguments are there.
func (u *unit) first(ranges [][2]uint64, file string, line int) (uint64, bool) {
	start := uint64(math.MaxUint64)
	for _, r := range u.rows {
		if r.body && within(ranges, r.at) {
			start = min(start, r.at)
		}
	}
	if start == math.MaxUint64 {
		start = ranges[0][0]
	}
	for _, r := range u.rows {
		if r.stmt && !r.end && r.line == line && r.at >= start && within(ranges, r.at) && same(r.file, file) {
			return r.at, true
		}
	}
	return 0, false
}

func (o *object) placeIn(u *unit, function *dwarf.Entry, at uint64) (linelook.Place, bool) {
	symbol, start := o.symbol(at)
	p := linelook.Place{Image: o.image, Symbol: strings.TrimPrefix(symbol, "_"), Offset: at - start, Frame: 29, Vars: []linelook.Variable{}}
	if symbol == "" {
		return p, false
	}
	p.Symbol = symbol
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
		if strings.HasPrefix(name, "$") {
			continue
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

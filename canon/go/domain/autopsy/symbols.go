package autopsy

import (
	"fmt"
	"sort"
	"strconv"
	"strings"
)

// symbolTable is the run-local symbolizer: the /proc maps snapshots, the symbol map files and the sites the runtime is known to die at.
type symbolTable struct {
	byImageOff map[imageOffset]string
	byAddr     map[uint64]string
	sorted     map[string]*sortedSyms
	maps       []mapRegion
}

type imageOffset struct {
	image  string
	hasImg bool
	offset int64
}

type sortedSyms struct {
	offs []int64
	syms []string
}

type mapRegion struct {
	image    string
	lo       uint64
	hi       uint64
	base     uint64
	hasImage bool
}

func newSymbolTable() *symbolTable {
	return &symbolTable{byImageOff: map[imageOffset]string{}, byAddr: map[uint64]string{}, sorted: map[string]*sortedSyms{}}
}

// basenameImage is _basename_image: the last part of an image path; ok is false for an empty one.
func basenameImage(p string) (string, bool) {
	s := pyStrip(p)
	if s == "" {
		return "", false
	}
	s = strings.TrimRight(s, "/")
	return s[strings.LastIndexByte(s, '/')+1:], true
}

// parseInt is _parse_int for a string: a decimal, or a hex with its 0x; ok is false for anything else or a value beyond 64 bits.
func parseInt(s string) (int64, bool) {
	s = pyStrip(s)
	if chars(s) > 32 {
		return 0, false
	}
	if strings.HasPrefix(strings.ToLower(s), "0x") {
		return pyIntBase(s[2:], 16, true)
	}
	return pyIntBase(s, 10, false)
}

// parseIntValue is _parse_int for a JSON value: an integer as it is, a string as parseInt reads it.
func parseIntValue(v value) (int64, bool) {
	switch v := v.(type) {
	case int:
		return int64(v), true
	case int64:
		return v, true
	case bool:
		if v {
			return 1, true
		}
		return 0, true
	case string:
		return parseInt(v)
	}
	return 0, false
}

// pyIntBase is int(s, base) for a token already stripped: a sign, digits with single underscores between them.
func pyIntBase(s string, base int, afterPrefix bool) (int64, bool) {
	neg := false
	if !afterPrefix && len(s) > 0 && (s[0] == '+' || s[0] == '-') {
		neg = s[0] == '-'
		s = s[1:]
	}
	if afterPrefix && len(s) > 0 && s[0] == '_' {
		s = s[1:] // int("0x_1", 16) reads the underscore after the prefix
	}
	if s == "" || s[0] == '_' || s[0] == '+' || s[0] == '-' || s[len(s)-1] == '_' || strings.Contains(s, "__") {
		return 0, false
	}
	n, err := strconv.ParseInt(strings.ReplaceAll(s, "_", ""), base, 64)
	if err != nil {
		return 0, false
	}
	if neg {
		n = -n
	}
	return n, true
}

func (t *symbolTable) loadMaps(r *Root, rel string, b *Budget) {
	type region struct {
		path string
		lo   uint64
		hi   uint64
	}
	var regions []region
	bases := map[string]uint64{}
	for _, l := range r.ReadLines(rel) {
		if !b.TimeLeft() {
			break
		}
		m := rxMapsLine.FindStringSubmatch(l.Text)
		if len(m) < 6 || !strings.HasPrefix(m[5], "/") {
			continue
		}
		lo, _ := strconv.ParseUint(m[1], 16, 64)
		hi, _ := strconv.ParseUint(m[2], 16, 64)
		p := pyStrip(m[5])
		regions = append(regions, region{lo: lo, hi: hi, path: p})
		if cur, ok := bases[p]; !ok || lo < cur {
			bases[p] = lo
		}
	}
	for _, g := range regions {
		img, ok := basenameImage(g.path)
		t.maps = append(t.maps, mapRegion{lo: g.lo, hi: g.hi, image: img, hasImage: ok, base: bases[g.path]})
	}
	sort.SliceStable(t.maps, func(i, j int) bool { return t.maps[i].lo < t.maps[j].lo })
}

func (t *symbolTable) loadSymbolMap(r *Root, rel string, b *Budget) {
	name := strings.ToLower(baseName(rel))
	if strings.HasSuffix(name, ".json") {
		doc, ok := r.ReadJSON(rel, maxMapsBytes)
		obj, isObj := doc.(*Obj)
		if !ok || !isObj {
			return
		}
		container := obj
		if images, ok := obj.Get("images").(*Obj); ok {
			container = images
		}
		for _, key := range container.Keys() {
			if !b.TimeLeft() {
				break
			}
			switch val := container.Get(key).(type) {
			case *Obj:
				if val == nil {
					continue
				}
				img, hasImg := basenameImage(key)
				for _, offS := range val.Keys() {
					if !b.TimeLeft() {
						break
					}
					off, ok := parseInt(offS)
					if sym, isStr := val.Get(offS).(string); ok && isStr && sym != "" {
						t.byImageOff[imageOffset{img, hasImg, off}] = sym
					}
				}
			case string:
				if val != "" {
					if addr, ok := parseInt(key); ok {
						t.byAddr[uint64(addr)] = val //nolint:gosec // a negative key never matches an address of 48 bits
					}
				}
			}
		}
		t.rebuild()
		return
	}
	curImage, haveImage := "", false
	for _, l := range r.ReadLines(rel) {
		if !b.TimeLeft() {
			break
		}
		s := pyStrip(l.Text)
		if s == "" || strings.HasPrefix(s, "#") {
			continue
		}
		if strings.HasSuffix(s, ":") && !strings.Contains(s, " ") {
			curImage, haveImage = basenameImage(s[:len(s)-1])
			continue
		}
		if m := rxImgOffSym.FindStringSubmatch(s); m != nil {
			img, hasImg := basenameImage(m[1])
			off, _ := strconv.ParseInt(m[2], 16, 64)
			t.byImageOff[imageOffset{img, hasImg, off}] = pyStrip(m[3])
			continue
		}
		if m := rxNmLine.FindStringSubmatch(s); m != nil {
			addr, _ := strconv.ParseUint(m[1], 16, 64)
			sym := pyStrip(m[2])
			if haveImage && curImage != "" {
				t.byImageOff[imageOffset{curImage, true, int64(addr)}] = sym //nolint:gosec // an offset of at most 16 hex digits is read as the Python read it
			} else {
				t.byAddr[addr] = sym
			}
		}
	}
	t.rebuild()
}

func (t *symbolTable) rebuild() {
	grouped := map[string][]struct {
		sym string
		off int64
	}{}
	for k, sym := range t.byImageOff {
		key := k.image
		if !k.hasImg {
			key = "\x00none"
		}
		grouped[key] = append(grouped[key], struct {
			sym string
			off int64
		}{off: k.offset, sym: sym})
	}
	t.sorted = map[string]*sortedSyms{}
	for img, items := range grouped {
		sort.Slice(items, func(i, j int) bool {
			if items[i].off != items[j].off {
				return items[i].off < items[j].off
			}
			return items[i].sym < items[j].sym
		})
		s := &sortedSyms{}
		for _, it := range items {
			s.offs = append(s.offs, it.off)
			s.syms = append(s.syms, it.sym)
		}
		t.sorted[img] = s
	}
}

// lookup is lookup_image_offset: the symbol at an offset of an image and how it was found; ok is false when it is not known.
func (t *symbolTable) lookup(image string, hasImage bool, offset int64) (sym, how string, ok bool) {
	if !hasImage || image == "" {
		return "", "", false
	}
	img, hasImg := basenameImage(image)
	if s, found := t.byImageOff[imageOffset{img, hasImg, offset}]; found {
		return s, "shared-cache-map", true
	}
	if s := t.sorted[img]; s != nil && hasImg {
		i := sort.Search(len(s.offs), func(i int) bool { return s.offs[i] > offset }) - 1
		if i >= 0 && offset-s.offs[i] <= 0x40000 {
			delta := offset - s.offs[i]
			if delta == 0 {
				return s.syms[i], "shared-cache-map", true
			}
			return fmt.Sprintf("%s+0x%x", s.syms[i], delta), "shared-cache-map", true
		}
	}
	if hasImg {
		if k, found := knownSites[knownSite{img, offset}]; found {
			return k.symbol, "known-site", true
		}
	}
	return "", "", false
}

// symbolize is symbolize_addr: a frame object for an address (key order as the engine wrote it).
func (t *symbolTable) symbolize(addr uint64) *Obj {
	a := addr & 0xFFFFFFFFFFFF
	if sym, ok := t.byAddr[a]; ok {
		return NewObj("address", fmt.Sprintf("0x%x", a), "image", nil, "offset", nil, "symbol", sym, "symbolized_by", "shared-cache-map")
	}
	if len(t.maps) > 0 {
		// the last region that starts at or below a, then back up to 64 regions
		i := sort.Search(len(t.maps), func(i int) bool { return t.maps[i].lo > a }) - 1
		for j := i; j > i-64 && j >= 0; j-- {
			m := t.maps[j]
			if m.lo <= a && a < m.hi {
				off := int64(a - m.base) //nolint:gosec // an address of 48 bits less a base
				var image value
				if m.hasImage {
					image = m.image
				}
				sym, how, ok := t.lookup(m.image, m.hasImage, off)
				var symV value
				if ok {
					symV = sym
				} else {
					how = ""
				}
				if how == "" {
					how = "maps"
				}
				return NewObj("address", fmt.Sprintf("0x%x", a), "image", image, "offset", fmt.Sprintf("0x%x", off), "symbol", symV, "symbolized_by", how)
			}
			if a > 1<<32 && m.hi < a-1<<32 {
				break
			}
		}
	}
	return NewObj("address", fmt.Sprintf("0x%x", a), "image", nil, "offset", nil, "symbol", nil, "symbolized_by", "raw")
}

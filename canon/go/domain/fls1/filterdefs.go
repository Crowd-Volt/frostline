package fls1

// The filters a tap ships (FLS1.md 5.3, SEC-3271 F4/F5). These are wire rules with one guest twin: the scene tap's reader
// (runtime/arm-genuine-ca/scene_tap_qc.h: stq_fdefs_23F77, stq_filter, stq_filters, stq_blends_23F77, stq_compositing,
// stq_backdrop) ships only what they allow and tiles the rest, so the host never refuses what an honest guest sends, and a
// guest-written frame that bypasses the reader (/frames is guest-writable) is refused whole. The viewer's decoder holds the
// same rules (review/live/scene/fls1.js: FILTER_TABLE, BLEND_TABLE, FILTER_RULES): the three accept and refuse the same
// frames, and a change to one changes the others in the same PR.
const (
	maxShippedFilters = 8         // stq_filters: n <= 8
	maxShippedParams  = 12        // stq_filter: STQ_FSHIP, the parameters one filter ships
	filterValueMax    = 1e4       // stq_filter: every value within ±1e4
	blurRadiusMax     = 500       // stq_filter: inputRadius (key 0x190, gaussianBlur's only) within 0..500
	backdropScaleMin  = 1.0 / 256 // stq_backdrop: sc >= 1.0f / 256 (no tiny or denormal scale, SEC-3271 F6)
	backdropScaleMax  = 4         // stq_backdrop: sc <= 4
	fullFilterParams  = 64        // stq_filters_full: STQ_FPARAMS, the parameters of one filter
	fullFilterNumbers = 20        // stq_filters_full: the numbers of one value
	fullFilterMax     = 1e6       // stq_filters_full: every number within ±1e6
	meshLines         = 8         // stq_mesh: STQ_MESH_LINES, the lines of a mesh each way
)

// filterParam is one parameter a shipped filter may carry and its value count: 1 travels as a float (vtype 0), more as a
// float list of exactly that length (vtype 1).
type filterParam struct {
	name string
	n    int
}

// shippedFilter is stq_fdefs_23F77: a filter type the reader ships and the parameters it may carry; ok false for any other.
func shippedFilter(typ string) (params []filterParam, ok bool) {
	switch typ {
	case "gaussianBlur":
		return []filterParam{{"inputRadius", 1}, {"inputNormalizeEdges", 1}, {"inputDither", 1}}, true
	case "colorSaturate", "colorBrightness":
		return []filterParam{{"inputAmount", 1}}, true
	case "colorMatrix":
		return []filterParam{{"inputColorMatrix", 20}}, true
	case "vibrantColorMatrix":
		return []filterParam{{"inputColorMatrix", 20}, {"inputClamp", 1}, {"inputClampPreserveHue", 1}, {"inputBackdropAware", 1}}, true
	case "glassBackground":
		// stq_fp_glass's shipped rows (ship 1); the reader checks and leaves out the rest
		return []filterParam{{"inputBlurRadius", 1}, {"inputFaceColorMatrixBlack", 1}, {"inputFaceColorMatrixWhite", 1},
			{"inputFaceColorMatrixSaturation", 1}, {"inputFaceColorMatrixFillColor", 5}, {"inputRefractionOpacity", 1},
			{"inputInnerRefractionAmount", 1}, {"inputInnerRefractionHeight", 1}, {"inputSDRShadowOpacity", 1},
			{"inputShadowRadius", 1}, {"inputSDRHoldingToneWhite", 1}, {"inputClamp", 1}}, true
	}
	return nil, false
}

// shippedBlend is stq_blends_23F77: the compositing filters (group 17) the reader ships, Porter-Duff operators and the
// separable blend modes. Each ships with no parameters (stq_compositing).
func shippedBlend(name string) bool {
	switch name {
	case "normalBlendMode", "sourceOver", "sourceIn", "sourceOut", "sourceAtop", "destOver", "destIn", "destOut", "destAtop",
		"xor", "copy", "clear", "plusD", "plusL", "multiplyBlendMode", "screenBlendMode", "overlayBlendMode", "darkenBlendMode",
		"lightenBlendMode", "colorDodgeBlendMode", "colorBurnBlendMode", "softLightBlendMode", "hardLightBlendMode",
		"differenceBlendMode", "exclusionBlendMode":
		return true
	}
	return false
}

// shippedBlend holds a compositingFilter list (group 17; at most one, checked by the caller) to the reader's rules: a name
// in stq_blends_23F77 other than its first two (normalBlendMode and sourceOver are source-over, the default: stq_compositing
// ships them as no filter), with no parameters.
func (r *reader) shippedBlend(fs []Filter) {
	for _, f := range fs {
		if r.err != nil {
			return
		}
		switch {
		case !shippedBlend(f.Type):
			r.fail(ErrShape, "compositing filter %q is not one a tap ships", f.Type)
		case f.Type == "normalBlendMode" || f.Type == "sourceOver":
			r.fail(ErrShape, "compositing filter %s is source-over, which a tap ships as no filter", f.Type)
		case len(f.Params) > 0:
			r.fail(ErrShape, "compositing filter %s carries %d parameters; a tap ships none", f.Type, len(f.Params))
		}
	}
}

// shippedFilters holds a filters, backgroundFilters or transition filter list (groups 15, 16, a transition's filter) to
// the reader's rules. The reader tiles backgroundFilters and ships no transition filter; the viewer checks both against
// this table, and so does the host.
func (r *reader) shippedFilters(fs []Filter) {
	if r.err != nil {
		return
	}
	if len(fs) > maxShippedFilters {
		r.fail(ErrCap, "%d filters, over the %d a tap ships", len(fs), maxShippedFilters)
		return
	}
	for i := range fs {
		if !r.shippedFilter(&fs[i]) {
			return
		}
	}
}

// fullFilters holds form 2's list (group 31) to the reader's rules (stq_filters_full): any type and parameter by a plain name, each
// parameter one to fullFilterNumbers numbers, or an empty string where the device has the name of a layer.
func (r *reader) fullFilters(fs []Filter) {
	if r.err == nil && len(fs) > maxShippedFilters {
		r.fail(ErrCap, "%d filters, over the %d a tap ships", len(fs), maxShippedFilters)
	}
	for _, f := range fs {
		if r.err == nil && (!plainName(f.Type) || len(f.Params) > fullFilterParams) {
			r.fail(ErrShape, "filter %q with %d parameters", f.Type, len(f.Params))
		}
		for _, p := range f.Params {
			if r.err == nil && (!plainName(p.Name) || !fullValue(p.Value)) {
				r.fail(ErrShape, "%s.%s is not a value a tap ships", f.Type, p.Name)
			}
		}
	}
}

func fullValue(v Value) bool {
	var vs []float32
	switch v := v.(type) {
	case VFloat:
		vs = []float32{float32(v)}
	case VFloats:
		vs = v
	case VString:
		return v == ""
	default:
		return false
	}
	for _, x := range vs {
		if !(x >= -fullFilterMax && x <= fullFilterMax) {
			return false
		}
	}
	return len(vs) > 0 && len(vs) <= fullFilterNumbers
}

// plainName is a name as Core Animation spells its own: letters, digits and underscores, under 64 of them.
func plainName(s string) bool {
	for i := range len(s) {
		c := s[i]
		if (c < 'a' || c > 'z') && (c < 'A' || c > 'Z') && (c < '0' || c > '9') && c != '_' {
			return false
		}
	}
	return s != "" && len(s) < 64
}

func (r *reader) shippedFilter(f *Filter) bool {
	allowed, ok := shippedFilter(f.Type)
	if !ok {
		r.fail(ErrShape, "filter %q is not one a tap ships", f.Type)
		return false
	}
	if len(f.Params) > maxShippedParams {
		r.fail(ErrCap, "%d parameters on %s, over the %d a tap ships", len(f.Params), f.Type, maxShippedParams)
		return false
	}
	seen := 0 // bit k: allowed[k] given
	for _, p := range f.Params {
		k := -1
		for j := range allowed {
			if allowed[j].name == p.Name {
				k = j
			}
		}
		if k < 0 {
			r.fail(ErrShape, "%s has no parameter %q", f.Type, p.Name)
			return false
		}
		if seen&(1<<k) != 0 {
			r.fail(ErrShape, "%s names %s twice", f.Type, p.Name)
			return false
		}
		seen |= 1 << k
		if !r.shippedValue(f.Type, p, allowed[k].n) {
			return false
		}
	}
	return true
}

// shippedValue: exactly n floats (a float for 1, a list of n otherwise), each within ±1e4, a blur radius within 0..500.
func (r *reader) shippedValue(typ string, p Param, n int) bool {
	var vs []float32
	if v, ok := p.Value.(VFloat); ok && n == 1 {
		vs = []float32{float32(v)}
	}
	if v, ok := p.Value.(VFloats); ok && n > 1 && len(v) == n {
		vs = v
	}
	if vs == nil {
		r.fail(ErrShape, "%s.%s is not %d float(s)", typ, p.Name, n)
		return false
	}
	for _, x := range vs {
		if !(x >= -filterValueMax && x <= filterValueMax) || p.Name == "inputRadius" && !(x >= 0 && x <= blurRadiusMax) {
			r.fail(ErrShape, "%s.%s value %g is out of range", typ, p.Name, x)
			return false
		}
	}
	return true
}

// BackdropOff is form 2's flag of a backdrop that is switched off: it takes nothing of what lies below.
const BackdropOff = 2

// shippedBackdrop holds a backdrop to the reader's rules (stq_backdrop): scale in [1/256, 4] (no tiny or denormal scale, SEC-3271
// F6), flags 0 or 1 (captureOnly) or BackdropOff alone, and a group that is "" (none) or "g" and 16 lowercase hex digits (a keyed hash, SEC-3271
// F7); or the exact marker the reader writes for a backdrop it does not ship (group "", scale 0, flags 0, beside unsupported
// "backdrop"; -0 too, as the viewer's `scale === 0`).
func (r *reader) shippedBackdrop(b *Backdrop) {
	switch {
	case r.err != nil, b.Group == "" && b.Scale == 0 && b.Flags == 0:
	case !(b.Scale >= backdropScaleMin && b.Scale <= backdropScaleMax):
		r.fail(ErrShape, "backdrop scale %g is not in [1/256, %d]", b.Scale, backdropScaleMax)
	case b.Flags > 1 && (b.Flags != BackdropOff || b.Group != ""):
		r.fail(ErrShape, "backdrop flags %d: a tap ships 0, 1 (captureOnly) or 2 (off, in no group)", b.Flags)
	case b.Group != "" && !backdropGroup(b.Group):
		r.fail(ErrShape, "a backdrop group of %d bytes is not \"g\" and 16 lowercase hex digits", len(b.Group))
	}
}

// backdropGroup is the form stq_backdrop writes a group name in: "g" and 16 lowercase hex digits.
func backdropGroup(g string) bool {
	if len(g) != 17 || g[0] != 'g' {
		return false
	}
	for i := 1; i < len(g); i++ {
		if c := g[i]; (c < '0' || c > '9') && (c < 'a' || c > 'f') {
			return false
		}
	}
	return true
}

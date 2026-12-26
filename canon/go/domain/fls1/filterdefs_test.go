package fls1

import (
	"bytes"
	"errors"
	"math"
	"testing"
)

// SEC-3271 F4/F5: the filters and backdrops a tap ships, as wire rules, each with its twin in the guest's reader
// (scene_tap_qc.h at 6dbb1369d6: stq_fdefs_23F77, stq_filter, stq_filters, stq_blends_23F77, stq_compositing, stq_backdrop)
// and the viewer's decoder (review/live/scene/fls1.js). Each rule is refused one past its limit and accepted at it; every
// accepted message round-trips exactly.
func TestFiltersAndBackdropsHoldTheTapsRules(t *testing.T) {
	t.Parallel()
	up := func(x float32) float32 { return math.Nextafter32(x, float32(math.Inf(1))) }
	down := func(x float32) float32 { return math.Nextafter32(x, float32(math.Inf(-1))) }
	matrix := func(n int, v float32) Value {
		m := make(VFloats, n)
		for i := range m {
			m[i] = v
		}
		return m
	}
	f := func(typ string, ps ...Param) Filter { return Filter{Type: typ, Params: ps} }
	p := func(name string, v Value) Param { return Param{Name: name, Value: v} }
	filters := func(fs ...Filter) Message {
		return commit(props(GFilters, func(o *PropsOp) { o.Filters = fs }))
	}
	background := func(fs ...Filter) Message {
		return commit(props(GBackgroundFilters, func(o *PropsOp) { o.BackgroundFilters = fs }))
	}
	blend := func(fs ...Filter) Message {
		return commit(props(GCompositingFilter, func(o *PropsOp) { o.CompositingFilter = fs }))
	}
	transition := func(fs ...Filter) Message {
		return commit(AnimOp{ID: 1, Key: "t", Anim: anim(Transition{Type: "fade", Subtype: "fromLeft", EndProgress: 1, Filter: fs})})
	}
	backdrop := func(b Backdrop) Message { return commit(props(GBackdrop, func(o *PropsOp) { o.Backdrop = b })) }
	blurs := func(n int) []Filter {
		out := make([]Filter, n)
		for i := range out {
			out[i] = f("gaussianBlur", p("inputRadius", VFloat(10)))
		}
		return out
	}
	glass := func(extra ...Param) Filter { // stq_fp_glass's shipped inputs, as the probe's Bluesky capsule sets them
		return f("glassBackground", append([]Param{p("inputBlurRadius", VFloat(1.333)), p("inputFaceColorMatrixBlack", VFloat(0.85)),
			p("inputFaceColorMatrixWhite", VFloat(1.03)), p("inputFaceColorMatrixSaturation", VFloat(1)),
			p("inputFaceColorMatrixFillColor", VFloats{0.25, 0.25, 0.25, 0.25, 0}), p("inputRefractionOpacity", VFloat(0.3)),
			p("inputInnerRefractionAmount", VFloat(-28)), p("inputInnerRefractionHeight", VFloat(8.75)),
			p("inputSDRShadowOpacity", VFloat(0.08)), p("inputShadowRadius", VFloat(24)),
			p("inputSDRHoldingToneWhite", VFloat(0.97)), p("inputClamp", VFloat(1.07))}, extra...)...)
	}
	radii := func(n int) []Param {
		out := make([]Param, n)
		for i := range out {
			out[i] = p("inputRadius", VFloat(1))
		}
		return out
	}
	for _, c := range []struct {
		msg  Message
		want error // nil: accepted
		name string
	}{
		// the whitelist: stq_fdefs_23F77's types, each with its own parameters
		{name: "every type with every parameter", msg: filters(
			f("gaussianBlur", p("inputRadius", VFloat(20)), p("inputNormalizeEdges", VFloat(1)), p("inputDither", VFloat(0))),
			f("colorSaturate", p("inputAmount", VFloat(1.8))), f("colorBrightness", p("inputAmount", VFloat(-0.2))),
			f("colorMatrix", p("inputColorMatrix", matrix(20, 1))),
			f("vibrantColorMatrix", p("inputColorMatrix", matrix(20, -1)), p("inputClamp", VFloat(1)),
				p("inputClampPreserveHue", VFloat(0)), p("inputBackdropAware", VFloat(1))))},
		{name: "a filter with no parameters (Core Animation's defaults)", msg: filters(f("colorSaturate"))},
		{name: "a type the reader lacks", want: ErrShape, msg: filters(f("variableBlur"))},
		{name: "glass with every shipped input", msg: filters(glass())},
		{name: "glass with its defaults", msg: filters(f("glassBackground"))},
		{name: "glass with 13 inputs", want: ErrCap, msg: filters(glass(p("inputFaceOpacity", VFloat(1))))},
		{name: "glass with an input the reader leaves out", want: ErrShape,
			msg: filters(f("glassBackground", p("inputFaceOpacity", VFloat(1))))},
		{name: "glass fill with 4 values", want: ErrShape,
			msg: filters(f("glassBackground", p("inputFaceColorMatrixFillColor", matrix(4, 1))))},
		{name: "glass fill as one float", want: ErrShape,
			msg: filters(f("glassBackground", p("inputFaceColorMatrixFillColor", VFloat(1))))},
		{name: "glass past 1e4", want: ErrShape, msg: filters(f("glassBackground", p("inputShadowRadius", VFloat(up(1e4)))))},
		{name: "a blend mode in the filters group", want: ErrShape, msg: filters(f("multiplyBlendMode"))},
		{name: "a parameter the type lacks", want: ErrShape, msg: filters(f("gaussianBlur", p("inputQuality", VFloat(1))))},
		{name: "another filter's parameter (radius on a matrix)", want: ErrShape,
			msg: filters(f("colorMatrix", p("inputRadius", VFloat(1))))},
		{name: "another filter's parameter (matrix on a blur)", want: ErrShape,
			msg: filters(f("gaussianBlur", p("inputColorMatrix", matrix(20, 0))))},
		// the exact Vector length: 1 travels as a float, 20 as a list of 20
		{name: "a matrix of 19", want: ErrShape, msg: filters(f("colorMatrix", p("inputColorMatrix", matrix(19, 0))))},
		{name: "a matrix of 21", want: ErrShape, msg: filters(f("colorMatrix", p("inputColorMatrix", matrix(21, 0))))},
		{name: "a matrix as one float", want: ErrShape, msg: filters(f("colorMatrix", p("inputColorMatrix", VFloat(1))))},
		{name: "an amount as a list of one", want: ErrShape, msg: filters(f("colorSaturate", p("inputAmount", matrix(1, 1))))},
		{name: "an amount as a colour", want: ErrShape, msg: filters(f("colorSaturate", p("inputAmount", VColor{})))},
		// values within ±1e4
		{name: "values at ±1e4", msg: filters(f("colorMatrix", p("inputColorMatrix", matrix(20, 1e4))),
			f("colorBrightness", p("inputAmount", VFloat(-1e4))))},
		{name: "a value past 1e4", want: ErrShape, msg: filters(f("colorBrightness", p("inputAmount", VFloat(up(1e4)))))},
		{name: "a value past -1e4", want: ErrShape, msg: filters(f("colorSaturate", p("inputAmount", VFloat(down(-1e4)))))},
		{name: "a matrix entry past 1e4", want: ErrShape,
			msg: filters(f("vibrantColorMatrix", p("inputColorMatrix", matrix(20, up(1e4)))))},
		// the blur radius within 0..500 (inputRadius: gaussianBlur's only)
		{name: "radius 0, -0 and 500", msg: filters(f("gaussianBlur", p("inputRadius", VFloat(0))),
			f("gaussianBlur", p("inputRadius", VFloat(float32(math.Copysign(0, -1))))), f("gaussianBlur", p("inputRadius", VFloat(500))))},
		{name: "radius past 500", want: ErrShape, msg: filters(f("gaussianBlur", p("inputRadius", VFloat(up(500)))))},
		{name: "a negative radius", want: ErrShape, msg: filters(f("gaussianBlur", p("inputRadius", VFloat(-1e-3))))},
		{name: "normalizeEdges is not a radius", msg: filters(f("gaussianBlur", p("inputNormalizeEdges", VFloat(1e4))))},
		// at most 8 filters and 8 parameters; a key at most once
		{name: "8 filters", msg: filters(blurs(8)...)},
		{name: "9 filters", want: ErrCap, msg: filters(blurs(9)...)},
		{name: "13 parameters", want: ErrCap, msg: filters(f("gaussianBlur", radii(13)...))},
		{name: "a parameter twice", want: ErrShape, msg: filters(f("gaussianBlur", radii(2)...))},
		// backgroundFilters (group 16; the reader tiles them, so it never sends one): the same rules
		{name: "background filters", msg: background(f("gaussianBlur", p("inputRadius", VFloat(3))))},
		{name: "a background filter the reader lacks", want: ErrShape, msg: background(f("variableBlur"))},
		{name: "9 background filters", want: ErrCap, msg: background(blurs(9)...)},
		// a transition's filter (the reader ships none): the same rules, as the viewer checks it
		{name: "a transition filter", msg: transition(f("gaussianBlur", p("inputRadius", VFloat(500))))},
		{name: "a transition without a filter", msg: transition()},
		{name: "a transition filter the reader lacks", want: ErrShape, msg: transition(f("variableBlur"))},
		{name: "a transition filter's radius past 500", want: ErrShape,
			msg: transition(f("gaussianBlur", p("inputRadius", VFloat(up(500)))))},
		{name: "a transition filter's parameter twice", want: ErrShape, msg: transition(f("gaussianBlur", radii(2)...))},
		{name: "9 transition filters", want: ErrCap, msg: transition(blurs(9)...)},
		// compositing filters (group 17): one name from stq_blends_23F77, with no parameters (stq_compositing)
		{name: "a compositing blend mode", msg: blend(f("multiplyBlendMode"))},
		{name: "no compositing filter", msg: blend()},
		{name: "a compositing filter the reader lacks", want: ErrShape, msg: blend(f("luminosityBlendMode"))},
		{name: "a filter type as a compositing filter", want: ErrShape, msg: blend(f("gaussianBlur"))},
		{name: "a compositing filter with a parameter", want: ErrShape,
			msg: blend(f("sourceOver", p("inputAmount", VFloat(1))))},
		{name: "2 compositing filters", want: ErrCap, msg: blend(f("sourceOver"), f("xor"))},
		// backdrop scale in [1/256, 4], or the reader's own "not shipped" marker
		{name: "scale 4", msg: backdrop(Backdrop{Group: "g0123456789abcdef", Scale: 4, Flags: 1})},
		{name: "scale 1/256", msg: backdrop(Backdrop{Scale: 1.0 / 256})},
		{name: "a denormal scale (SEC-3271 F6: the guest refuses it)", want: ErrShape,
			msg: backdrop(Backdrop{Scale: math.SmallestNonzeroFloat32})},
		{name: "a scale just under 1/256", want: ErrShape, msg: backdrop(Backdrop{Scale: math.Nextafter32(1.0/256, 0)})},
		{name: "the not-shipped marker", msg: backdrop(Backdrop{})},
		{name: "the marker with scale -0 (the viewer's scale === 0)", msg: backdrop(Backdrop{Scale: float32(math.Copysign(0, -1))})},
		{name: "scale past 4", want: ErrShape, msg: backdrop(Backdrop{Scale: up(4)})},
		{name: "a negative scale", want: ErrShape, msg: backdrop(Backdrop{Scale: -1})},
		{name: "scale 0 with a group", want: ErrShape, msg: backdrop(Backdrop{Group: "g0123456789abcdef"})},
		{name: "a backdrop that is off (form 2)", msg: backdrop(Backdrop{Scale: 1, Flags: 2})},
		{name: "off and captureOnly", want: ErrShape, msg: backdrop(Backdrop{Scale: 1, Flags: 3})},
		{name: "off in a group", want: ErrShape, msg: backdrop(Backdrop{Group: "g0123456789abcdef", Scale: 1, Flags: 2})},
		{name: "flags 255", want: ErrShape, msg: backdrop(Backdrop{Scale: 1, Flags: 255})},
		{name: "a group the reader did not hash (SEC-3271 F7)", want: ErrShape, msg: backdrop(Backdrop{Group: "blurGroup", Scale: 1})},
		{name: "a group with upper-case hex", want: ErrShape, msg: backdrop(Backdrop{Group: "g0123456789ABCDEF", Scale: 1})},
		{name: "a group one digit short", want: ErrShape, msg: backdrop(Backdrop{Group: "g0123456789abcde", Scale: 1})},
		{name: "a group carrying a line", want: ErrShape, msg: backdrop(Backdrop{Group: "\n{\"device\":\"beta\"}\n", Scale: 1})},
		{name: "no group, flags 1", msg: backdrop(Backdrop{Scale: 1, Flags: 1})},
		{name: "scale 0 with flags", want: ErrShape, msg: backdrop(Backdrop{Flags: 1})},
		{name: "scale -0 with a group", want: ErrShape,
			msg: backdrop(Backdrop{Group: "g0123456789abcdef", Scale: float32(math.Copysign(0, -1))})},
	} {
		b, err := AppendMessage(nil, c.msg)
		if err != nil {
			t.Fatalf("%s: encode: %v", c.name, err)
		}
		m, err := Decode(b, &DefaultLimits)
		switch {
		case c.want == nil && err != nil:
			t.Errorf("%s: refused: %v", c.name, err)
		case c.want != nil && !errors.Is(err, c.want):
			t.Errorf("%s: want %v, got %v", c.name, c.want, err)
		case c.want == nil && m != nil:
			if again, encErr := AppendMessage(nil, m); encErr != nil || !bytes.Equal(again, b) {
				t.Errorf("%s: does not round-trip exactly (%v)", c.name, encErr)
			}
		}
	}
}

// Every name in stq_blends_23F77 (and so fls1.js's BLEND_TABLE) ships as a compositing filter.
// TestEveryBlendTheReaderShipsIsAccepted: stq_blends_23F77's 25 names; its first two (source-over, the default) ship as no
// filter, so a frame that names one did not come from the reader.
func TestEveryBlendTheReaderShipsIsAccepted(t *testing.T) {
	t.Parallel()
	names := []string{"normalBlendMode", "sourceOver", "sourceIn", "sourceOut", "sourceAtop", "destOver", "destIn", "destOut",
		"destAtop", "xor", "copy", "clear", "plusD", "plusL", "multiplyBlendMode", "screenBlendMode", "overlayBlendMode",
		"darkenBlendMode", "lightenBlendMode", "colorDodgeBlendMode", "colorBurnBlendMode", "softLightBlendMode",
		"hardLightBlendMode", "differenceBlendMode", "exclusionBlendMode"}
	if len(names) != 25 {
		t.Fatalf("%d names, want the guest's 25", len(names))
	}
	for _, name := range names {
		b, err := AppendMessage(nil, commit(props(GCompositingFilter, func(o *PropsOp) {
			o.CompositingFilter = []Filter{{Type: name}}
		})))
		if err != nil {
			t.Fatalf("%s: encode: %v", name, err)
		}
		_, err = Decode(b, &DefaultLimits)
		switch sourceOver := name == "normalBlendMode" || name == "sourceOver"; {
		case sourceOver && !errors.Is(err, ErrShape):
			t.Errorf("%s: want ErrShape (the reader ships source-over as no filter), got %v", name, err)
		case !sourceOver && err != nil:
			t.Errorf("%s: refused: %v", name, err)
		}
	}
}

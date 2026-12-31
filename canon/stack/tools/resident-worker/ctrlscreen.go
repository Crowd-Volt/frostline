package main

import (
	"encoding/binary"
	"slices"
	"syscall"
)

// A phone with two screens (the iPhone Duo) draws the one that is lit, and `device posture` changes which while this server runs.
// The control record names both sizes (screens, in points); the present record beside the picture says which of them the picture has.

// twoScreens reads a control record's screens: two different sizes in points, nil for a phone with one screen.
func twoScreens(rec map[string]any) [][2]float64 {
	rows, _ := rec["screens"].([]any)
	var out [][2]float64
	for _, row := range rows {
		pair, _ := row.([]any)
		if len(pair) != 2 {
			return nil
		}
		w, okW := strictDim(pair[0])
		h, okH := strictDim(pair[1])
		if !okW || !okH {
			return nil
		}
		out = append(out, [2]float64{float64(w), float64(h)})
	}
	if len(out) != 2 || out[0] == out[1] {
		return nil
	}
	return out
}

// screen is the size in points of the screen that is lit: the device's own, or of two screens the one the present record names. The
// device writes that record, so it only chooses between the two sizes the host knows; with no record yet it is the first picture's.
func (d *ctrlDevice) screen(fr string) (w, h float64) {
	if d.screens != nil {
		if lit, ok := presentSize(fr); ok && slices.Contains(d.screens, lit) {
			return lit[0], lit[1]
		}
	}
	return d.screenW, d.screenH
}

// presentSize is width and height of display.present, at byte 48 (genuine_ca_output.m struct cvpres).
func presentSize(fr string) ([2]float64, bool) {
	fd, err := openRegular(fr+"/display.present", syscall.O_RDONLY)
	if err != nil {
		return [2]float64{}, false
	}
	defer func() { _ = syscall.Close(fd) }()
	raw := make([]byte, 56)
	if n, err := preadFull(fd, raw, 0); err != nil || n != len(raw) || binary.LittleEndian.Uint32(raw[0:4]) != presentMagic {
		return [2]float64{}, false
	}
	return [2]float64{float64(binary.LittleEndian.Uint32(raw[48:52])), float64(binary.LittleEndian.Uint32(raw[52:56]))}, true
}

// fitsAScreen says whether a picture of w x h pixels at scale pixels a point is no larger than a screen of this device, either way round.
func (d *ctrlDevice) fitsAScreen(w, h int64, scale int) bool {
	sizes := d.screens
	if sizes == nil {
		sizes = [][2]float64{{d.screenW, d.screenH}}
	}
	return slices.ContainsFunc(sizes, func(s [2]float64) bool {
		pw, ph := int64(s[0])*int64(scale), int64(s[1])*int64(scale)
		return (w <= pw && h <= ph) || (w <= ph && h <= pw)
	})
}

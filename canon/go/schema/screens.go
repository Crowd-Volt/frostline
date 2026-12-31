package schema

// Screen is the screen of a device type: its size in points held upright, how many pixels a point has at --scale native, and the heights
// of the status bar and of the home indicator's strip (HomeIndicatorSide: on its side). Pad: an iPad.
type Screen struct {
	ID                string
	Width, Height     int
	Scale             int
	StatusBar         int
	HomeIndicator     int
	HomeIndicatorSide int
	Pad, Default      bool
	// Clock is set for a phone with no bar across the top: the size of its clock's box in the top right corner, upright and on its side.
	// Each has two shapes: the column of an app built with an SDK of iOS 27, and the row of an app built with an older one. On its side
	// it has no size where the clock stays at the panel's own corner, which is another one for each way the phone is turned.
	Clock, ClockSide [2][2]int
}

// ClockBoxes are the places of the clock, as x, y, width and height, on a screen of w x h points whose clock stands in the top right corner.
// None for a screen with a status bar across the top, and for one whose clock has no one place.
func ClockBoxes(w, h int) (boxes [][4]int) {
	device, scale, ok := ScreenOf(w, h)
	if !ok || scale != 1 {
		return nil
	}
	sizes := device.Clock
	if w > h {
		sizes = device.ClockSide
	}
	for _, size := range sizes {
		if size[0] > 0 {
			boxes = append(boxes, [4]int{w - size[0], 0, size[0], size[1]})
		}
	}
	return boxes
}

// ScreenOf finds the device type whose screen a picture of w x h pixels is, upright or on its side, and how many pixels a point has in
// it: 1 or the device's own. ok is false for a size no device has.
func ScreenOf(w, h int) (screen Screen, scale int, ok bool) {
	if w > h {
		w, h = h, w
	}
	for i := range Screens {
		s := &Screens[i]
		for _, k := range [2]int{1, s.Scale} {
			if w == s.Width*k && h == s.Height*k {
				return *s, k, true
			}
		}
	}
	return Screen{}, 0, false
}

// DefaultScreen is the screen of the device type a device has when nobody names one.
func DefaultScreen() Screen {
	for i := range Screens {
		if Screens[i].Default {
			return Screens[i]
		}
	}
	return Screens[0]
}

// ScaleOf is how many pixels a point has in a full picture (--scale native) of a screen of w x h points: the device's own number, else the
// default device's.
func ScaleOf(w, h int) int {
	if device, scale, ok := ScreenOf(w, h); ok && scale == 1 {
		return device.Scale
	}
	return DefaultScreen().Scale
}

// belowStatusBar is how far under the status bar its strip goes.
const belowStatusBar = 5

// SystemBars are the heights in points of the two strips the system draws on a screen of w x h points: the status bar at the top, and the
// home indicator at the bottom. They are those of the device type with that screen, else the default's. A phone on its side shows no
// status bar, an iPad does, and a phone with a clock in the corner (ClockBoxes) never has one.
func SystemBars(w, h int) (status, home int) {
	device, scale, ok := ScreenOf(w, h)
	if !ok || scale != 1 {
		device = DefaultScreen()
	}
	status, home = device.StatusBar+belowStatusBar, device.HomeIndicator
	if w > h {
		home = device.HomeIndicatorSide
		if !device.Pad {
			status = 0
		}
	}
	if device.Clock[0][0] > 0 {
		status = 0
	}
	return status, home
}

// MostPoints is the area of the largest screen in points.
func MostPoints() int { return largest(func(s *Screen) int { return s.Width * s.Height }) }

// MostPixels is the area of the largest native picture in pixels.
func MostPixels() int {
	return largest(func(s *Screen) int { return s.Width * s.Height * s.Scale * s.Scale })
}

// MostPNGBytes is more than the file of any screen's picture weighs: four bytes a pixel, as a frame of pure noise with alpha has, and what
// PNG and deflate add to bytes that do not get smaller (some bytes for each block of 16 KB, one for each row, and the chunks).
func MostPNGBytes() int {
	raw := 4 * MostPixels()
	return raw + raw>>10 + 64<<10
}

func largest(area func(*Screen) int) int {
	most := 0
	for i := range Screens {
		most = max(most, area(&Screens[i]))
	}
	return most
}

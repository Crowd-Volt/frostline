package schema

// Screen is the screen of a device type: its size in points held upright, how many pixels a point has at --scale native, and the heights
// of the status bar and of the home indicator's strip (HomeIndicatorSide: on its side).
type Screen struct {
	ID                string
	Width, Height     int
	Scale             int
	StatusBar         int
	HomeIndicator     int
	HomeIndicatorSide int
	Default           bool
}

// ScreenOf finds the device type whose screen a picture of w x h pixels is, upright or on its side, and how many pixels a point has in
// it: 1 or the device's own. ok is false for a size no device has.
func ScreenOf(w, h int) (screen Screen, scale int, ok bool) {
	if w > h {
		w, h = h, w
	}
	for _, s := range Screens {
		for _, k := range [2]int{1, s.Scale} {
			if w == s.Width*k && h == s.Height*k {
				return s, k, true
			}
		}
	}
	return Screen{}, 0, false
}

// DefaultScreen is the screen of the device type a device has when nobody names one.
func DefaultScreen() Screen {
	for _, s := range Screens {
		if s.Default {
			return s
		}
	}
	return Screens[0]
}

// belowStatusBar is how far under the status bar its strip goes.
const belowStatusBar = 5

// SystemBars are the heights in points of the two strips the system draws on a screen of w x h points: the status bar at the top, and the
// home indicator at the bottom. They are those of the device type with that screen, else the default's. A phone on its side shows no
// status bar.
func SystemBars(w, h int) (status, home int) {
	device, scale, ok := ScreenOf(w, h)
	if !ok || scale != 1 {
		device = DefaultScreen()
	}
	if w > h {
		return 0, device.HomeIndicatorSide
	}
	return device.StatusBar + belowStatusBar, device.HomeIndicator
}

// MostPoints is the area of the largest screen in points.
func MostPoints() int { return largest(func(s Screen) int { return s.Width * s.Height }) }

// MostPixels is the area of the largest native picture in pixels.
func MostPixels() int {
	return largest(func(s Screen) int { return s.Width * s.Height * s.Scale * s.Scale })
}

// MostPNGBytes is more than the file of any screen's picture weighs: four bytes a pixel, as a frame of pure noise with alpha has, and what
// PNG and deflate add to bytes that do not get smaller (some bytes for each block of 16 KB, one for each row, and the chunks).
func MostPNGBytes() int {
	raw := 4 * MostPixels()
	return raw + raw>>10 + 64<<10
}

func largest(area func(Screen) int) int {
	most := 0
	for _, s := range Screens {
		most = max(most, area(s))
	}
	return most
}

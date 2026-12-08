// Two-finger gestures on a map: zoom in, turn it 45 degrees clockwise, pan with two fingers, then an inline plan of your own.
const center = {x: 200, y: 400};
d.gesture({kind: "pinch", center, scale: 2});
d.gesture({kind: "rotate", center, degrees: 45});
d.swipe({x1: 200, y1: 500, x2: 200, y2: 300, fingers: 2});
// samples are {t, x, y} (t in ms) or [t, x, y]; up to 5 fingers and 32 KiB inline (a larger plan: planFile)
const finger = (x0, x1) => [{t: 0, x: x0, y: 400}, {t: 300, x: x1, y: 400}];
d.gesture({kind: "multitouch", plan: {fingers: [finger(150, 100), finger(250, 300)]}});
console.log("done");

// d.watch tracks a label or a rect while the synchronous callback acts. frames is 2 to 12 tiles; a larger count is
// clamped to 12 and reported as frames_requested. Without an image channel (a plain `frostline run`) it still returns the
// measurements and says image_reason: "no-image-channel".
const watched = d.watch({target: "Card", during: () => { d.tap("Go"); }, frames: 30});
return {frames: watched.frames, requested: watched.frames_requested, moves: watched.motion.moves.length};

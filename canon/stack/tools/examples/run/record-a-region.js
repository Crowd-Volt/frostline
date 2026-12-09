// d.record takes the screen while the synchronous callback acts. With a target (a label or a rect) it tracks that region and
// returns a contact strip under `region`: frames is 2 to 12 tiles; a larger count is clamped to 12 and reported as
// frames_requested. Without an image channel (a plain `frostline run`) it still returns the measurements and says
// image_reason: "no-image-channel". Every reply has presented and missed (the take's frame timing); keep: true also keeps
// the take as an artifact.
const take = d.record({target: "Card", during: () => { d.tap("Go"); }, frames: 30});
return {frames: take.region.frames, requested: take.frames_requested, moves: take.region.motion.moves.length,
        missed: take.missed};

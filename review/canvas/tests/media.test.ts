// node --test review/canvas/tests/media.test.ts
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { FrameMedia, MEDIA_MOST, mediaRecord, pictureMedia } from '../src/lib/media.ts'
// @ts-expect-error plain JS, the drawn renderer
import { sceneRenderer } from '../../live/scene/renderer.js'

/** what the scene tile is handed with each picture, as SceneLayer hands it */
function hand(fm: FrameMedia): (number | undefined)[] {
  const got: (number | undefined)[] = []
  const r = { picture: (_bm: unknown, media?: number) => got.push(media) }
  r.picture({}, fm.shown)
  return got
}

test('a render time is taken only as a finite number of seconds above 0 and under a century', () => {
  for (const v of [undefined, null, '716', true, {}, [716], -1, 0, -0, NaN, Infinity, -Infinity, MEDIA_MOST, 1e300]) {
    assert.equal(pictureMedia(v), undefined, String(v))
  }
  assert.equal(pictureMedia(716.25), 716.25)
  assert.equal(pictureMedia(MEDIA_MOST - 1), MEDIA_MOST - 1)
})

test("the edge's media record is read only whole and sane", () => {
  assert.deepEqual(mediaRecord({ source: 'media', index: 3, seq: 12, media: 716.25 }), { index: 3, seq: 12, media: 716.25 })
  for (const rec of [
    null, 'media', 7, {},
    { source: 'tiles', index: 3, seq: 12, media: 716.25 },
    { source: 'media', index: 0, seq: 12, media: 716.25 },
    { source: 'media', index: 256, seq: 12, media: 716.25 },
    { source: 'media', index: 1.5, seq: 12, media: 716.25 },
    { source: 'media', index: 3, seq: 0, media: 716.25 },
    { source: 'media', index: 3, seq: 2 ** 32, media: 716.25 },
    { source: 'media', index: 3, seq: '12', media: 716.25 },
    { source: 'media', index: 3, seq: 12 },
    { source: 'media', index: 3, seq: 12, media: '716.25' },
    { source: 'media', index: 3, seq: 12, media: -1 },
    { source: 'media', index: 3, seq: 12, media: 1e300 },
  ]) {
    assert.equal(mediaRecord(rec), null, JSON.stringify(rec))
  }
})

test('a frame the edge said nothing of goes to the scene tile with no time, and nothing throws', () => {
  const fm = new FrameMedia()
  assert.deepEqual(hand(fm), [undefined]) // nothing shown yet
  fm.showing(1)
  assert.deepEqual(hand(fm), [undefined])
  fm.heard(1, 10)
  fm.showing(2) // frame 2 was not said of: frame 1's time is not frame 2's
  assert.deepEqual(hand(fm), [undefined])
  const r = sceneRenderer('phone', { ownPictures: true }) // the renderer takes it as before: not mounted, it closes the picture
  for (const media of [undefined, 716.25]) {
    let closed = 0
    assert.doesNotThrow(() => r.picture({ close: () => closed++ }, media))
    assert.equal(closed, 1)
  }
})

test('a frame the edge said the render time of passes it on, whether it was said before or after the frame showed', () => {
  const fm = new FrameMedia()
  fm.heard(3, 30.5) // over the connection for talk, ahead of the frame's packets
  fm.heard(4, 40.5)
  fm.showing(3)
  assert.deepEqual(hand(fm), [30.5])
  fm.showing(5) // 4 never showed whole: 5 took its place, and was not said of yet
  assert.equal(fm.shown, undefined)
  fm.heard(5, 50.5) // said after it showed
  assert.deepEqual(hand(fm), [50.5])
  fm.heard(4, 40.5) // an older frame's: it changes nothing
  fm.heard(2, 20.5)
  assert.equal(fm.shown, 50.5)
  fm.showing(6)
  assert.equal(fm.shown, undefined) // 4 was dropped when 5 showed
})

test('the render times of frames that never show are held within a bound', () => {
  const fm = new FrameMedia()
  for (let seq = 2; seq < 10_000; seq++) fm.heard(seq, seq)
  fm.showing(9_999)
  assert.equal(fm.shown, 9_999)
  fm.showing(2) // long dropped, the oldest first
  assert.equal(fm.shown, undefined)
  assert.ok((fm as unknown as { waiting: Map<number, number> }).waiting.size <= 64)
})

test('the page reads the time with the picture and hands both to the scene tile; a frame takes its time as it shows', () => {
  const layer = readFileSync(new URL('../src/components/SceneLayer.tsx', import.meta.url), 'utf8')
  // with every picture on; a picture that comes once in a while (slow) gives none, and the scene runs on its own clock
  assert.match(layer, /const media = host\.picturesOf\(device\) === 'all' \? host\.pictureMedia\(device\) : undefined\n\s+try \{\n\s+r\.picture\(await createImageBitmap\(p\), media\)/)
  const tiles = readFileSync(new URL('../src/lib/tiles.ts', import.meta.url), 'utf8')
  assert.match(tiles, /s\.shown = seq\n\s+s\.media\.showing\(seq\)/)
  assert.match(tiles, /bytes\[0\] === MEDIA\) this\.mediaSaid\(bytes\.subarray\(1\)\)/)
  const host = readFileSync(new URL('../src/lib/host.ts', import.meta.url), 'utf8')
  assert.match(host, /case 'media':[^\n]*\n\s+this\.tiles\?\.media\(rec\)/)
})

// Where a list ends (ends.js), on the forms that real devices showed: node --test tools/ends.test.mjs
import test from 'node:test'
import assert from 'node:assert/strict'
import { ends } from '../ends.js'

const bare = (top, h) => ({ top, end: top + h, bare: true }), row = (top, h) => ({ top, end: top + h, bare: false })
const say = (...a) => { const r = ends(...a); return r && [r.top, r.end] }

test('one section: its background hangs over at both ends (Ice Cubes, half way down)', () => {
  const kids = [row(1913, 874), bare(-1748, 11445), row(1439, 664), row(2103, 623), row(2726, 432), bare(2102, 1)]
  assert.deepEqual(say(kids, 1913, 874), [0, 7949])
  assert.deepEqual(ends(kids, 1913, 874).rows, [1439, 3158], 'the rows that are there; the bars\' edge is none')
  assert.deepEqual(say([...kids.slice(0, 1), bare(-1748, 12981), ...kids.slice(2)], 1913, 874), [0, 9485], 'more was loaded')
})

test('several sections: the first hangs over the beginning, the last over the end (Settings)', () => {
  const middle = [bare(108, 451), bare(559, 87), bare(646, 139), bare(785, 139), bare(924, 87)], rows = [row(576, 52), row(1011, 90)]
  assert.deepEqual(say([bare(-1748, 1856), ...middle, bare(1011, 1838), ...rows], 200, 874), [0, 1101])
  const far = [...middle, bare(1011, 1838), ...rows, row(1084, 52)]
  assert.deepEqual(say(far, 396, 874, 1748), [108, 1136], 'the first is no longer there, but an earlier look saw it; what follows the last section counts')
  assert.deepEqual(say(far, 396, 874), [108, 2849], 'never seen: as the layers say, no shorter')
  assert.deepEqual(say([bare(-1748, 1856), ...middle.slice(0, 3), row(0, 90), row(715, 52)], -116, 874), [0, 785], 'the last is not there yet')
})

test('the last row that is there is not the end: that is known only when one layer says it', () => {
  const sure = (...a) => ends(...a).sure
  assert.equal(sure([row(0, 21), row(21, 329), row(350, 420), row(770, 372)], 0, 874), false, 'Wikipedia: rows and nothing else, made as they are needed')
  assert.equal(sure([row(1913, 874), bare(-1748, 11445), row(1439, 664), row(2726, 432)], 1913, 874), true, 'Ice Cubes: the background of the whole list')
  assert.equal(sure([row(0, 19300 + 874)], 0, 874), true, 'one layer holds all of it')
  assert.equal(sure([bare(0, 5000), row(100, 300)], 0, 874), true)
  assert.equal(sure([row(0, 700), row(700, 60)], 0, 874), false); assert.equal(sure([row(0, 700)], 0, 874), false, 'one tall row')
  const middle = [bare(108, 451), bare(559, 87), bare(646, 139)]
  assert.equal(sure([bare(-1748, 1856), ...middle, row(0, 90)], -116, 874), false, 'Settings when it opens: the last section, that would hang over, is not there')
  assert.equal(sure([...middle, bare(1011, 1838), row(1011, 90), row(1084, 52)], 396, 874, 1748), true, 'and here it is')
  assert.equal(sure([...middle, bare(1011, 1838), row(1011, 90)], 396, 874), false, 'never seen that they hang over: it is not the end that this says')
})

test('nor is the first row that is there the beginning', () => {
  const first = (...a) => ends(...a).first
  assert.equal(first([row(607, 300), row(907, 700)], 749, 874), 0); assert.equal(first([row(-20, 41), row(21, 329)], 0, 874), -20)
  assert.equal(first([bare(108, 451), bare(1011, 1838), row(1011, 90)], 396, 874, 1748), 0, 'Settings, the first section gone')
  assert.equal(first([bare(-62, 874), row(62, 60)], -62, 874), -62); assert.equal(first([bare(200, 5000), row(250, 40)], 200, 874), 200, 'one layer says it')
})

test('another height, and what lies behind a sheet', () => {
  assert.deepEqual(say([bare(-1522, 1892), bare(370, 1634), row(400, 62)], 0, 761), [0, 482])
  assert.deepEqual(say([bare(-874, 2622), row(0, 90), row(100, 1244)], 0, 874), [0, 1344])
  assert.deepEqual(say([bare(-874, 2622)], 0, 874), [-874, 1748], 'nothing else there')
})

test('a long section that is not the last is no end: once a row lies past it, it goes on', () => {
  const at = (y) => say([bare(-1748, 1748 + 5000), row(y - 100, 500), row(y + 400, 560)], y, 874)
  assert.deepEqual(at(3000), [-1748, 5000]); assert.deepEqual(at(1000), [0, 3252])
  assert.deepEqual(say([bare(108, 451), bare(1011, 90), row(1011, 90)], 366, 874, 1748), [108, 1101], 'nothing of this list hangs over now')
})

test('what does not hang over is as long as it is', () => {
  assert.deepEqual(say([row(0, 19300 + 874)], 0, 874), [0, 20174])                     // ParityLab
  assert.deepEqual(say([bare(0, 5000), row(100, 300)], 0, 874), [0, 5000])              // a plain background
  assert.deepEqual(say([bare(-62, 874), row(62, 60)], -62, 874), [-62, 812])            // one that stays on the glass
  assert.deepEqual(say([bare(-874, 500), row(0, 300)], 0, 874), [-874, 300])            // shorter than it would have to be
  assert.equal(ends([], 0, 874), null); assert.equal(ends([row(0, 10)], 0, 0), null)
})

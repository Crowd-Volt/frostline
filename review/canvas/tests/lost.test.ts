import assert from 'node:assert/strict'
import { test } from 'node:test'
import { another, comeBack, needed } from '../src/lib/lost.ts'

const script = { tagName: 'SCRIPT', src: '/canvas/assets/index.js' }
const styles = { tagName: 'LINK', rel: 'stylesheet', href: '/canvas/assets/index.css' }

test('a page comes back when its code or its styles were lost, and for nothing else', () => {
  assert.equal(needed(script), script.src)
  assert.equal(needed(styles), styles.href)
  assert.equal(needed({ tagName: 'LINK', rel: 'modulepreload', href: '/canvas/assets/react.js' }), null)
  assert.equal(needed({ tagName: 'LINK', rel: 'icon', href: '/canvas/favicon.svg' }), null)
  assert.equal(needed({ tagName: 'IMG', src: '/v1/d/a/still' }), null)
  assert.equal(needed(null), null)
})

test('it opens again once, when the network answers', async () => {
  let heard: (e: Event) => void = () => {}
  const asked: string[] = []
  let opened = 0
  const done = new Promise<void>((resolve) => {
    comeBack({ addEventListener: (_: string, f: unknown) => void (heard = f as typeof heard) },
      async (file) => { asked.push(file); if (asked.length < 3) throw new TypeError('no network') },
      () => { opened++; resolve() }, 1)
  })
  heard({ target: styles } as unknown as Event)
  heard({ target: script } as unknown as Event)
  await done
  await new Promise((r) => setTimeout(r, 20))
  assert.deepEqual(asked, [styles.href, styles.href, styles.href])
  assert.equal(opened, 1)
})

test('a file that is gone for good does not open the page for ever', () => {
  let kept: string | null = null
  const row = [0, 2000, 4000, 6000].map((t) => { const k = another(kept, 1e12 + t); if (k) kept = k; return !!k })
  assert.deepEqual(row, [true, true, true, false])
  assert.equal(another(kept, 1e12 + 60_000), `1 ${1e12 + 60_000}`, 'a minute later it is another loss')
})

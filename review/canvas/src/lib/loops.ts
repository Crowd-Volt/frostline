// An agent that retries a plan makes the rail one block of calls over and over. The block is read once: the same calls
// back to back (the same words, the same ok or failed) fold into one loop, shown as its latest pass with ×N.

export type Folded<T> = { kind: 'one'; row: T } | { kind: 'loop'; passes: T[][] }

/** the longest body a loop may have, in rows */
export const MAX_BODY = 16

/** ROWS with every run of a block of 2 to MAX_BODY rows that comes again at once, at least twice in all, folded into one
 * loop. SAME(row) says what makes two rows the same call; null marks a row that never folds (a call still running). From
 * the oldest row on, the loop that covers the most rows wins, the shorter body on a tie; rows outside a loop stay as they are. */
export function foldLoops<T>(rows: T[], same: (row: T) => string | null): Folded<T>[] {
  const keys = rows.map(same)
  const equal = (a: number, b: number, n: number) => {
    for (let j = 0; j < n; j++) if (keys[a + j] === null || keys[a + j] !== keys[b + j]) return false
    return true
  }
  const out: Folded<T>[] = []
  let i = 0
  while (i < rows.length) {
    let body = 0
    let times = 1
    for (let n = 2; n <= MAX_BODY && i + 2 * n <= rows.length; n++) {
      let k = 1
      while (i + (k + 1) * n <= rows.length && equal(i, i + k * n, n)) k++
      if (k > 1 && k * n > times * body) [body, times] = [n, k]
    }
    if (body) {
      out.push({ kind: 'loop', passes: Array.from({ length: times }, (_, j) => rows.slice(i + j * body, i + (j + 1) * body)) })
      i += body * times
    } else out.push({ kind: 'one', row: rows[i++] })
  }
  return out
}

// The pixel penguin (docs/assets/brand.json). A brand moment only: the empty state, loading and the favicon. Never in the
// working UI.
import { useReducedMotion } from 'motion/react'
import { useEffect, useState } from 'react'
import brand from '../../../../docs/assets/brand.json'

type Frame = string[]
const frames = brand.penguin.frames as Record<string, Frame>
const colors = brand.penguin.colors as Record<string, string>

export function Penguin({ scale = 6, walk = false }: { scale?: number; walk?: boolean }) {
  const reduce = useReducedMotion()
  const [frame, setFrame] = useState<string>('idle')
  useEffect(() => {
    if (reduce) return
    if (walk) {
      const cycle = brand.penguin.walkCycle as string[]
      let i = 0
      const t = setInterval(() => setFrame(cycle[i++ % cycle.length]), 180)
      return () => clearInterval(t)
    }
    let alive = true
    const blink = () => {
      if (!alive) return
      setFrame('blink')
      setTimeout(() => alive && setFrame('idle'), 140)
      setTimeout(blink, 2600 + Math.random() * 2400)
    }
    const t = setTimeout(blink, 1800)
    return () => {
      alive = false
      clearTimeout(t)
    }
  }, [reduce, walk])
  const rows = frames[frame] || frames.idle
  const [w, h] = brand.penguin.size as [number, number]
  return (
    <svg width={w * scale} height={h * scale} viewBox={`0 0 ${w} ${h}`} shapeRendering="crispEdges" aria-hidden="true">
      {rows.flatMap((row, y) =>
        [...row].map((ch, x) => (ch === '.' ? null : <rect key={`${x}-${y}`} x={x} y={y} width={1.02} height={1.02} fill={colors[ch]} />)),
      )}
    </svg>
  )
}

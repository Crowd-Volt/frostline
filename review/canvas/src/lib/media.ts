// When the device rendered the picture a screen shows: the edge says it per frame (review/edge/media.go), as
// {source: 'media', index, seq, media}, media in seconds of the host's monotonic clock, the scene's media clock too. The page
// hands it to the scene tile with the picture, which draws the rest of its scene at that moment while it cuts parts from the
// picture. A frame it was not said of, or said so that it is no time, has none: the tile keeps its own clock.

/** a century of uptime: live.py, the edge and the scene tile take only render times under it */
export const MEDIA_MOST = 3.2e9
const WAITING = 64 // frames not shown yet whose time is kept

/** a render time, or undefined: a finite number of seconds above 0 and under MEDIA_MOST */
export function pictureMedia(v: unknown): number | undefined {
  return typeof v === 'number' && Number.isFinite(v) && v > 0 && v < MEDIA_MOST ? v : undefined
}

export interface MediaSaid {
  index: number
  seq: number
  media: number
}

/** the edge's media record, or null when it is none */
export function mediaRecord(rec: unknown): MediaSaid | null {
  if (!rec || typeof rec !== 'object') return null
  const { source, index, seq, media } = rec as Record<string, unknown>
  const m = pictureMedia(media)
  if (source !== 'media' || !Number.isInteger(index) || (index as number) < 1 || (index as number) > 255) return null
  if (!Number.isInteger(seq) || (seq as number) < 1 || (seq as number) > 0xffffffff || m === undefined) return null
  return { index: index as number, seq: seq as number, media: m }
}

/** one screen's render times: of the frame it shows, and of frames on their way, which may be said before or after they show */
export class FrameMedia {
  private waiting = new Map<number, number>()
  private seq = 0
  /** of the frame on the screen; undefined: it was not said */
  shown: number | undefined

  /** the edge said frame seq was rendered at media */
  heard(seq: number, media: number) {
    if (seq === this.seq) this.shown = media
    else if (seq > this.seq) {
      this.waiting.set(seq, media)
      if (this.waiting.size > WAITING) this.waiting.delete(this.waiting.keys().next().value!)
    }
  }

  /** the screen shows frame seq now */
  showing(seq: number) {
    this.seq = seq
    this.shown = this.waiting.get(seq)
    for (const n of this.waiting.keys()) if (n <= seq) this.waiting.delete(n)
  }
}

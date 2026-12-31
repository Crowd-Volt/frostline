// A small, consistent icon set: 16 px grid, 1.5 px strokes, round caps.
import type { SVGProps } from 'react'

type P = SVGProps<SVGSVGElement> & { size?: number }

function Svg({ size = 16, children, ...rest }: P) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...rest}
    >
      {children}
    </svg>
  )
}

export const ArrowLeft = (p: P) => (
  <Svg {...p}>
    <path d="M13 8H3.5M7.5 4 3.5 8l4 4" />
  </Svg>
)
export const Home = (p: P) => (
  <Svg {...p}>
    <rect x="3.5" y="1.75" width="9" height="12.5" rx="2.25" />
    <path d="M6.75 11.75h2.5" />
  </Svg>
)
export const Rotate = (p: P) => (
  <Svg {...p}>
    <path d="M2.75 8a5.25 5.25 0 0 1 9.1-3.57M13.25 8a5.25 5.25 0 0 1-9.1 3.57" />
    <path d="M12.25 1.75v2.9h-2.9M3.75 14.25v-2.9h2.9" />
  </Svg>
)
export const Fold = (p: P) => (
  <Svg {...p}>
    <path d="M8 3 2.25 1.75v11L8 14.25l5.75-1.5v-11L8 3Z" />
    <path d="M8 3v11.25" />
  </Svg>
)
export const More = (p: P) => (
  <Svg {...p}>
    <circle cx="3.5" cy="8" r=".9" fill="currentColor" stroke="none" />
    <circle cx="8" cy="8" r=".9" fill="currentColor" stroke="none" />
    <circle cx="12.5" cy="8" r=".9" fill="currentColor" stroke="none" />
  </Svg>
)
export const Plus = (p: P) => (
  <Svg {...p}>
    <path d="M8 3v10M3 8h10" />
  </Svg>
)
export const Copy = (p: P) => (
  <Svg {...p}>
    <rect x="5.25" y="5.25" width="8" height="8" rx="1.75" />
    <path d="M10.75 5.25V4.5A1.75 1.75 0 0 0 9 2.75H4.5A1.75 1.75 0 0 0 2.75 4.5V9a1.75 1.75 0 0 0 1.75 1.75h.75" />
  </Svg>
)
export const Check = (p: P) => (
  <Svg {...p}>
    <path d="m3.25 8.5 3 3 6.5-7" />
  </Svg>
)
export const ChevronLeft = (p: P) => (
  <Svg {...p}>
    <path d="M10 3.5 5.5 8l4.5 4.5" />
  </Svg>
)
export const ChevronRight = (p: P) => (
  <Svg {...p}>
    <path d="M6 3.5 10.5 8 6 12.5" />
  </Svg>
)
export const ChevronDown = (p: P) => (
  <Svg {...p}>
    <path d="M4 6l4 4 4-4" />
  </Svg>
)
export const Stop = (p: P) => (
  <Svg {...p}>
    <rect x="3.5" y="3.5" width="9" height="9" rx="2" />
  </Svg>
)
export const Link = (p: P) => (
  <Svg {...p}>
    <path d="M6.5 9.5 9.5 6.5" />
    <path d="M7.25 4.25 8.5 3a2.83 2.83 0 0 1 4 4l-1.25 1.25M8.75 11.75 7.5 13a2.83 2.83 0 0 1-4-4l1.25-1.25" />
  </Svg>
)
export const Download = (p: P) => (
  <Svg {...p}>
    <path d="M8 2.75v7.5M4.75 7 8 10.25 11.25 7M3 13.25h10" />
  </Svg>
)
export const External = (p: P) => (
  <Svg {...p}>
    <path d="M9.5 2.75h3.75V6.5M13.25 2.75 7.5 8.5M11.25 9.5v2.25a1.5 1.5 0 0 1-1.5 1.5h-5.5a1.5 1.5 0 0 1-1.5-1.5v-5.5a1.5 1.5 0 0 1 1.5-1.5H6.5" />
  </Svg>
)

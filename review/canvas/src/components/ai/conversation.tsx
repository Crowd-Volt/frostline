// AI Elements' Conversation (copy-in pattern, shadcn/ui AI), restyled to our tokens: a scroller that stays at the newest
// row while you are there, and lets you read back without being pulled down.
import type { ComponentProps, CSSProperties } from 'react'
import { StickToBottom, useStickToBottomContext } from 'use-stick-to-bottom'
import { ChevronDown } from '../ui/icons'
import { cx } from '../ui/primitives'

export function Conversation({ className, ...props }: ComponentProps<typeof StickToBottom>) {
  return (
    <StickToBottom
      className={cx('relative flex-1 overflow-y-hidden', className)}
      initial="instant"
      resize="instant"
      role="log"
      {...props}
    />
  )
}

export function ConversationContent({ className, ...props }: ComponentProps<typeof StickToBottom.Content>) {
  return <StickToBottom.Content className={cx('flex flex-col', className)} {...props} />
}

export function ConversationScrollButton({ style }: { style?: CSSProperties }) {
  const { isAtBottom, scrollToBottom } = useStickToBottomContext()
  if (isAtBottom) return null
  return (
    <button
      style={style}
      className="press absolute bottom-3 left-1/2 inline-flex h-7 -translate-x-1/2 items-center gap-1 rounded-full border border-line bg-[#1a1a1a] px-2.5 text-meta text-fg-2 shadow-[0_6px_18px_rgba(0,0,0,0.45)] hover:text-fg"
      onClick={() => scrollToBottom()}
    >
      <ChevronDown size={14} /> Newest
    </button>
  )
}

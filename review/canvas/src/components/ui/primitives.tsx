// The few primitives the page uses, on Radix (shadcn/ui's base) and our tokens.
import * as Dropdown from '@radix-ui/react-dropdown-menu'
import * as RTooltip from '@radix-ui/react-tooltip'
import type { ButtonHTMLAttributes, ReactNode } from 'react'
import { forwardRef } from 'react'

export function cx(...c: (string | false | null | undefined)[]) {
  return c.filter(Boolean).join(' ')
}

type Variant = 'primary' | 'quiet' | 'ghost' | 'needs'
type Size = 'sm' | 'md'

const VARIANT: Record<Variant, string> = {
  primary: 'bg-blue text-blue-ink hover:brightness-110 disabled:bg-raised-2 disabled:text-fg-3',
  quiet: 'bg-raised-2 text-fg hover:bg-[#1f1f1f] border border-line disabled:text-fg-3',
  ghost: 'text-fg-2 hover:text-fg hover:bg-white/[0.06] disabled:text-fg-3 disabled:hover:bg-transparent',
  needs: 'bg-orange text-black hover:brightness-105',
}
const SIZE: Record<Size, string> = {
  sm: 'h-7 px-2.5 text-ui rounded-[8px] gap-1.5 pointer-coarse:h-11 pointer-coarse:rounded-[12px] pointer-coarse:px-4',
  md: 'h-8 px-3 text-ui rounded-[9px] gap-2 pointer-coarse:h-11 pointer-coarse:rounded-[12px]',
}

export const Button = forwardRef<HTMLButtonElement, ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: Size }>(
  function Button({ variant = 'quiet', size = 'md', className, ...rest }, ref) {
    return (
      <button
        ref={ref}
        className={cx(
          'press inline-flex items-center justify-center font-medium whitespace-nowrap select-none outline-none disabled:cursor-default',
          VARIANT[variant],
          SIZE[size],
          className,
        )}
        {...rest}
      />
    )
  },
)

export const IconButton = forwardRef<HTMLButtonElement, ButtonHTMLAttributes<HTMLButtonElement> & { label: string }>(
  function IconButton({ label, className, children, ...rest }, ref) {
    return (
      <Tip text={label}>
        <button
          ref={ref}
          aria-label={label}
          className={cx(
            'press grid size-8 place-items-center rounded-[9px] text-fg-2 outline-none hover:bg-tint hover:text-fg disabled:text-fg-3 disabled:hover:bg-transparent',
            className,
          )}
          {...rest}
        >
          {children}
        </button>
      </Tip>
    )
  },
)

export function TipProvider({ children }: { children: ReactNode }) {
  // a short first delay; once one tip is open, the next opens at once (Emil)
  return (
    <RTooltip.Provider delayDuration={450} skipDelayDuration={600}>
      {children}
    </RTooltip.Provider>
  )
}

export function Tip({ text, children, side = 'bottom' }: { text: ReactNode; children: ReactNode; side?: 'top' | 'bottom' | 'left' | 'right' }) {
  return (
    <RTooltip.Root>
      <RTooltip.Trigger asChild>{children}</RTooltip.Trigger>
      <RTooltip.Portal>
        <RTooltip.Content
          side={side}
          sideOffset={6}
          className="tip z-50 max-w-72 rounded-[7px] border border-line bg-tip px-2 py-1 text-meta text-fg shadow-[0_6px_20px_rgba(0,0,0,0.45)]"
        >
          {text}
        </RTooltip.Content>
      </RTooltip.Portal>
    </RTooltip.Root>
  )
}

export const Menu = Dropdown.Root
export const MenuTrigger = Dropdown.Trigger

export function MenuContent({ children, align = 'end' }: { children: ReactNode; align?: 'start' | 'center' | 'end' }) {
  return (
    <Dropdown.Portal>
      <Dropdown.Content
        align={align}
        sideOffset={6}
        className="menu z-50 min-w-52 rounded-[10px] border border-line bg-pop p-1 shadow-[0_12px_36px_rgba(0,0,0,0.55)]"
      >
        {children}
      </Dropdown.Content>
    </Dropdown.Portal>
  )
}

export function MenuItem({ children, onSelect, disabled, hint, danger }: { children: ReactNode; onSelect?: (e: Event) => void; disabled?: boolean; hint?: ReactNode; danger?: boolean }) {
  return (
    <Dropdown.Item
      disabled={disabled}
      onSelect={onSelect}
      className={cx(
        'flex h-8 cursor-default items-center pointer-coarse:h-11 gap-2 rounded-[7px] px-2 text-ui outline-none select-none data-[disabled]:text-fg-3',
        danger ? 'text-red data-[highlighted]:bg-red/[0.12]' : 'text-fg data-[highlighted]:bg-tint',
      )}
    >
      {children}
      {hint ? <span className="ml-auto pl-4 text-meta text-fg-3">{hint}</span> : null}
    </Dropdown.Item>
  )
}

export function MenuLabel({ children }: { children: ReactNode }) {
  return <Dropdown.Label className="px-2 pt-1.5 pb-1 text-meta text-fg-3">{children}</Dropdown.Label>
}

export function MenuSeparator() {
  return <Dropdown.Separator className="my-1 h-px bg-line" />
}

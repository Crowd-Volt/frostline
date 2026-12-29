/** text to the clipboard, and whether it is there. The clipboard API is missing on a page over plain http that is not this
 *  machine's own (a phone on the tailnet), where a selected field still copies */
export async function copyText(text: string): Promise<boolean> {
  if (navigator.clipboard) {
    const ok = await navigator.clipboard.writeText(text).then(() => true, () => false)
    if (ok) return true
  }
  const field = document.createElement('textarea')
  field.value = text
  field.readOnly = true // no keyboard comes up for it
  field.style.cssText = 'position:fixed;top:0;opacity:0;font-size:16px'
  document.body.append(field)
  field.select()
  field.setSelectionRange(0, text.length)
  try {
    return document.execCommand('copy')
  } catch {
    return false
  } finally {
    field.remove()
  }
}

// The opening. This is the one script inside the page's own HTML (vite.config.ts puts it there, and the server names its hash
// in the page's policy): it runs with the first bytes, while the page's code is still on its way. It puts the phone where it
// will stand, with the last picture this browser has of it, and asks the server for everything the page is about to need. The
// page then takes over both the phone and the answers (lib/opening.ts), and nothing is asked twice.
import { another, comeBack, sayLost } from './lib/lost'
import { begin } from './lib/opening'

comeBack(window, (file) => fetch(file), () => {
  const again = another(sessionStorage.getItem('frostline.again'), Date.now())
  if (!again) return sayLost()
  sessionStorage.setItem('frostline.again', again)
  location.reload()
})
begin()

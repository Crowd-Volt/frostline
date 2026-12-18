import '@fontsource-variable/inter'
import './styles.css'
import { MotionConfig } from 'motion/react'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { Toaster } from './components/Toast'
import { TipProvider } from './components/ui/primitives'
import { Host } from './lib/host'
import { ChangePage } from './pages/Change'
import { DevicesPage } from './pages/Devices'

// One build, two places: /r/<id>/ is a Change (served by the review server); anything else is Devices (the live host).
function App() {
  const m = location.pathname.match(/^(\/r\/[0-9a-f]{16}\/)/)
  if (m) return <ChangePage basePath={m[1]} />
  return <DevicesPage host={host} />
}
const host = Host.fromPage()
// in `vite dev` only: the host on window, to poke at it from the console
if (import.meta.env.DEV) (window as unknown as { __frostline: Host }).__frostline = host

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <MotionConfig reducedMotion="user">
      <TipProvider>
        <App />
        <Toaster />
      </TipProvider>
    </MotionConfig>
  </StrictMode>,
)

# Watch and drive your devices in a browser

One page shows every device on your Frostline machine, live. It draws each screen in your browser, so text stays sharp at any
zoom. Beside each device are the calls your agent made on it. Click a device to take it over from the agent, then give it
back with a note.

`frostline view` is newer than release 0.2.0 and is not in it.

## Open it

On the Frostline machine:

```sh
frostline view
```

It starts the page's server if it is not running and prints a link with a token in it, like
`http://127.0.0.1:41733/#t=...`. Open the link in Chrome, Edge, Safari or Firefox. Anyone with the link can see and drive
every device of your account, so keep it as you would an ssh key.

**The link is a key.** The token is 32 random bytes, after the `#`, so the browser never sends it in a request line, and
the page takes it out of the address bar as it opens. Your browser's history may still have kept the whole link, and so
may anything you pasted it into. Treat both like a key: `frostline view --new-token` ends every copy.

- The server runs as your own systemd user unit, `frostline-view`, and keeps running after you close the terminal.
  `frostline view` again prints the same link. `frostline view --stop` stops it.
- Each account on a shared machine has its own server, port and token. Your port stays the same from one start to the
  next while it is free.
- On a shared machine every account's server listens on 127.0.0.1, so while yours is stopped another account could take
  its port. Two checks keep your token from it:
  - `frostline view` prints the link only after it has checked that the port is held by your own server's process, as
    your account. Otherwise it refuses and prints no link.
  - The page sends the token only to a server that first proves it holds it. Before its first request, and again after
    a connection fails or its stream restarts, the page asks the server for a keyed hash of a fresh random value and the
    address it asked. Only a server holding your token can answer that, and the question does not carry the token. If the
    answer is wrong, the page sends nothing and says **This server is not yours**. Run `frostline view` again for a link
    to your own server.
- `frostline view --new-token` makes a new token: every open page and every link you gave out stops working.
- `frostline view --json` prints `{url, listen, scene}` for a script.
- `frostline view --no-scene` shows pictures only (see "When the page shows pictures").

**From another machine,** forward the port over ssh, then open the same link on your own machine:

```sh
ssh -N -L 41733:127.0.0.1:41733 you@BOX
```

Use the port your link names. The page never needs a public address: the server listens on loopback unless you ask for a
tailnet address (100.64.0.0/10) with `--listen ADDR:PORT`. It refuses every other address, including a LAN's (10/8,
172.16/12, 192.168/16): the page, its token and every screen travel over plain HTTP, which a tailnet encrypts and a LAN
does not.

## What you see

- **All devices**: one tile per device, with its app and what drives it (*Agent*, *Agent session*, a flow run, or you).
- **A device, open**: its screen at full size. On the right is the **session**: every call made on the device, newest at the
  bottom, in plain words (*Tap "General"*, *Swipe up*, *Typed 6 characters*). Each row opens to show the call and its
  result as JSON, and can be copied. Calls that repeat are folded into one row with a count ("Read the screen ×3").
- **Needs you**: shown in orange when the agent asked for a person (`d.device.ask(why)`), with its reason.
- The corner of a drawn screen says how much of it is drawn and how much is still filled in from the device's picture.

## Take over and give back

1. Click the screen of a device the agent is using. The page says **You're driving**. From then on the agent's calls on that
   device are held ("Held: a person has the controls") until you give it back.
2. Click to tap, drag to swipe, and type to enter text. Keys such as Return and arrows go through as well.
3. To hand it back, write a **note for the agent** if you want (one line, at most 500 characters), then press
   **Give back** or ⌘↩. The agent's pending `ask` is answered with your note, as facts it can read, not as orders.

A device you started yourself is yours while you are on it, and leaving it lets it go. **Share access for an hour** copies a
link that reaches only that device, for one hour. `frostline view --new-token` ends every shared link too.

A shared link reaches the device as it is now. If the device stops, or another device starts under the same name, the
link stops driving it at once and ends soon after. Someone holding a shared link sees plain reasons when something ends
("the live session ended"), never your machine's own error text, which can name your paths.

## When the page shows pictures

The page draws each screen from the device's own layers. Where it can't yet draw something (Liquid Glass, blur, some
shadows, maps, video, Metal), it fills that part from the device's picture, which is softer. Pictures are a fallback, not
a mode you're stuck in:

- The device's picture shows from the first moment, before anything is drawn.
- If drawing stops (the drawing stopped answering, or CanvasKit did not load), the device shows pictures, and the page asks for
  the drawing again after 3, 10, 30, then every 60 seconds.
- Add `&scene=0` to the link, or start the server with `--no-scene`, to see pictures only.
- When the page draws the whole screen (nothing filled in from a picture) for a second, it asks the server to stop sending
  that device's pictures. When all but a sliver is drawn (5 % of the screen or less), it asks for one picture every 2 s
  for that sliver. The moment more can't be drawn, it asks for every picture again, and the newest comes at once.

## Not supported yet

- Sound, the camera, the microphone and location are not shown or simulated from the page.
- Multi-touch: pinch, rotate and two-finger gestures. One finger only.
- Pasting from your clipboard into the device, and copying out of it.
- Rotate asks for landscape left only; other orientations are not offered from the page.
- Keys with ⌘, Ctrl or Alt held are not sent to the device, so an app's keyboard shortcuts don't reach it (⌘↩ is Give back).
- Drawing, for the parts listed under "When the page shows pictures". The share that's drawn differs per app: about 55 to 72 %
  for UIKit and SwiftUI apps today, and above 99 % for some React Native apps.
- A link that works over the public internet. Use ssh or a tailnet.
- A slow or lossy link (another country, a phone hotspot) is slower to show the first screen: CanvasKit, about 3 MB, comes
  first, and is cached after that.

# Watch and drive your devices in a browser

One page shows every device on your Frostline machine, live. Beside each device are the calls your agent made on it. Click a
device to take it over from the agent, then give it back with a note. With `frostline view --drawn` the page draws each screen
in your browser instead of showing pictures of it, so a list moves under your finger before the device has answered.

`frostline view` is new in release 0.3.0.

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
- `frostline view --json` prints `{url, listen, scene, reach, opens}` for a script, and `drawn` when `--drawn` is on. `reach` is
  `this-machine` or `tailnet`, and `opens` says in words who can open the link. When only this machine can and it is in a
  tailnet, `wider` is the command that makes a link for your other devices.
- `frostline --device NAME view` prints a link that opens on that device.
- `frostline view --keep` prints the link of the page as it runs now and changes nothing of it. A page is started only when
  none runs. An agent that built or started something ends with this link.
- `frostline view --drawn` draws the devices in the browser (see "Draw the devices in the browser").
- `frostline view --no-scene` shows pictures only, whatever a link asks for.

**On your phone,** with Tailscale on both: `frostline view --listen ADDRESS:0`, with this machine's tailnet address
(`frostline view` prints the whole command when it finds one). The page stays there until `--stop` or another `--listen`, so
the link on your phone goes on working.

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
- With `--drawn`, the corner of a screen says how much of it is drawn and how much is still filled in from the device's
  picture.

**On a phone or a small tablet** the open device has the screen to itself. The arrow under it leads back to the list, and the
button on the other side opens everything else: the session, rotate, the links and stop. What an agent asks you stands between
the two. Turn your phone on its side and the buttons move beside the device. The page follows your phone's light or dark
setting. Text goes in with the device's own keyboard, on its screen.

## Take over and give back

1. Click the screen of a device the agent is using. The page says **You're driving**. From then on the agent's calls on that
   device are held ("Held: a person has the controls") until you give it back.
2. Click to tap, hold for a long press, drag to swipe, and type to enter text. The device gets a press once you let go. Keys
   such as Return and arrows go through as well.
3. To hand it back, write a **note for the agent** if you want (one line, at most 500 characters), then press
   **Give back** or ⌘↩. The agent's pending `ask` is answered with your note, as facts it can read, not as orders.

A device you started yourself is yours while you are on it, and leaving it lets it go. **Share access for an hour** copies a
link that reaches only that device, for one hour. `frostline view --new-token` ends every shared link too.

A shared link reaches the device as it is now. If the device stops, or another device starts under the same name, the
link stops driving it at once and ends soon after. Someone holding a shared link sees plain reasons when something ends
("the live session ended"), never your machine's own error text, which can name your paths.

## Draw the devices in the browser

By default the page shows each device as a stream of pictures. With

```sh
frostline view --drawn
```

the device sends its layers instead, and the page draws them itself. Run it again without `--drawn` to go back. What changes:

- **A touch answers at once.** A list under your finger moves on the next frame of your own screen. The page draws the rows
  the device has already sent, up to one screen above and below. The device then scrolls the same way, and the page
  settles on the place where it stopped.
  Making those rows early is work for the app, so a link that only watches doesn't ask for it.
- **Text is sharp at any zoom,** because it is drawn at your screen's own size.
- **Less is sent** while little changes, which helps on a slow link.

What it costs: the first drawn device loads 71 KB of page code and CanvasKit, about 3 MB, once; the browser keeps both. Your
machine draws, so on a computer without a graphics card the pictures may be smoother.

The page never leaves out in silence what it can't draw. Where a device's screen holds something it can't draw yet (video, Metal,
some blur and shadows), that part comes from the device's picture, which is softer, and the corner says how much. Pictures are
always there to fall back to:

- They show from the first moment, before anything is drawn.
- While a new screen comes in and its layers aren't all here, the picture shows until the drawing is whole.
- Without WebGL or without CanvasKit the device shows pictures.
- When the drawing stops answering, the device shows pictures, and the page asks for the drawing again after 3 seconds and
  once more after 10. After that it stays with pictures until you open the device again.
- A device whose release is older and sends only the first form of its layers is drawn from that form, and more of its
  screen comes from pictures.
- Add `&scene=0` to the link to see pictures only on one page, and `&scene=1` to draw on one page while `--drawn` is off.

When the page draws the whole screen for a second, it asks the server to stop sending that device's pictures. When all but a
sliver is drawn (5 % of the screen or less), it asks for one picture every 2 s for that sliver. The moment more can't be
drawn, and for a second and a half after each touch, it asks for every picture again, and the newest comes at once.

## Not supported yet

- Sound, the camera, the microphone and location are not shown or simulated from the page.
- Multi-touch: pinch, rotate and two-finger gestures. One finger only.
- Pasting from your clipboard into the device, and copying out of it.
- Rotate asks for landscape left only; other orientations are not offered from the page.
- Keys with ⌘, Ctrl or Alt held are not sent to the device, so an app's keyboard shortcuts don't reach it (⌘↩ is Give back).
- A link that works over the public internet. Use ssh or a tailnet.
- `--drawn` over a slow or lossy link (another country, a phone hotspot). CanvasKit, about 3 MB, and the screen's own images
  come over the same link as the pictures, so the first drawn screen can take a minute or more. Pictures show in the
  meantime. When the page is more than a second behind the device, it says so on the screen.

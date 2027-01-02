# Watch and drive your devices in a browser

Your device stands in the middle of the page, live, with one line under it. The line says whose screen it is and what is true
of it now; click it for everything you can do. Click an agent's device to take it over, then give it back with a note. With
`frostline view --drawn` the page draws each screen in your browser instead of showing pictures of it, so a list moves under
your finger before the device has answered.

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

**One device, and one line under it.** The line starts with the app's name. While there is nothing to say, that is all it says.
Otherwise it says what is going on:

| The line | What it means |
| --- | --- |
| *Connecting*, *Starting the phone*, *Opening the app* | The picture is on its way, and what it waits for. After 4 seconds it also says for how long. |
| *Tap "Week"* | An agent is using the device, and this is its newest call. |
| A question, with an orange dot | The agent asked for a person (`frostline device ask`). |
| *You have control* | You took the device from an agent. Give it back from here, with a note if you like. |
| *Reconnecting* | Nothing comes from your machine. The page keeps trying. |
| *Slow connection, 3 s behind* | The picture is older than what the device shows. It says so from 2 seconds on, until the picture has caught up. |
| *Ended* | The device stopped. **Start again** starts the same app under the same name. |
| *Your machine is full* | There is no room for the app you started. **Make room** lets you choose which device to stop, and the app then starts by itself. Click the words to read what is short. |
| *Couldn’t start* | The app did not start. Click the words to read why, or **Try again**. |

A bright screen is live. A dimmed one shows the last picture, from before the device was live or after it was.

**Click the line** and it opens into what you can do: **Rotate**, **Screenshot** (saved as a PNG in the device's own pixels),
**Type**, **Activity**, **Devices**, and behind the three dots **Copy link**, **Share for an hour** and **Stop**. What can't be done
says why, in place: an app that is locked upright answers Rotate with *This app only works upright*.

- **Activity** shows every call made on the device beside it, the newest at the bottom, in plain words (*Tap "General"*, *Swipe up*,
  *Typed 6 characters*). Each row opens to show the call and its result, and can be copied as JSON. The same call again is one row
  with a count. The browser remembers whether you keep it open.
- **Devices** shows all of them, each with its app and what its agent does. Start another app from there. With one device
  running, the page opens on it.
- With the keyboard: Tab reaches the line, Enter opens it, the arrows move in it, Esc closes it.

**On a phone or a small tablet** the device's screen has the page to itself, and the line opens into a list for your thumb.
**Type** brings up your phone's own keyboard. The page follows the light or dark setting of the machine you look from.

**The last picture of a device stays in your browser,** so that it stands there at once when you open the page again. At most six are
kept, in the browser's local storage, encrypted with the link's token: without the link nobody can read them, and after
`--new-token` nobody can. Nothing is kept of a device that runs a test, or from a link that was shared with you.

## Take over and give back

1. Click the screen of a device the agent is using. The line says **You have control**. From then on the agent's calls on that
   device are held ("Held: a person has the controls") until you give it back.
2. Click to tap, hold for a long press, drag to swipe, and type to enter text. The device gets a press once you let go. Keys
   such as Return and arrows go through as well.
3. To hand it back, press **Give back** or ⌘↩. **Add a note** first if you want to tell the agent what you did (one line, at most
   500 characters). The agent's pending `ask` is answered with your note, as facts it can read, not as orders.

A device you started yourself is yours while you are on it, and leaving it lets it go. **Share for an hour** copies a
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
  meantime. When the page is two seconds or more behind the device, the line says so.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="assets/handstream-light.png">
    <img src="assets/handstream.png" width="150" alt="Handstream icon">
  </picture>
</p>

<h1 align="center">Handstream</h1>

<p align="center">Your iPhone on your Windows PC: over USB, over Wi-Fi, or with AirPlay.<br>See it, control it, copy from it. Free and open source.</p>

<p align="center">
  <a href="https://github.com/Emmanuel-grams/handstream/releases/latest"><b>Download the installer</b></a> ·
  <a href="#three-ways-to-connect">Three ways to connect</a> ·
  <a href="#in-the-notification-area">In the notification area</a> ·
  <a href="#copying-from-the-phone">Copying from the phone</a> ·
  <a href="#extras">Extras</a> ·
  <a href="#safety">Safety</a>
</p>

<p align="center">
  <img src="docs/overview.png" width="900" alt="Three pictures of Handstream: an iPhone's screen in its window with the controls beside it, the page that waits for AirPlay with its password, and the settings">
  <br><sub>The phone in its window, AirPlay waiting for the phone, and the settings. The phone in these pictures is Handstream's simulated one.</sub>
</p>

## Start

Run `Handstream-Setup-<version>.exe`. It installs Handstream for you only, with no admin rights, into
`%LOCALAPPDATA%\Programs\Handstream`. You choose its shortcuts: **Handstream** and **Handstream demo**
(a simulated iPhone, no phone needed) in the Start menu, and Handstream on the desktop. Uninstall it
from Settings › Apps.

Needs Windows 10/11, the Apple Devices app or iTunes, and a USB cable that carries data. AirPlay mode
also needs Apple's Bonjour service, which comes with iTunes (or Apple's *Bonjour Print Services for
Windows*); without it, Handstream says so and starts AirPlay by itself once it is installed.

| iPhone | What works |
|---|---|
| iOS 27 or later | Live video, exact captures, touch, keyboard, buttons, clipboard, sound |
| iOS 17.4 to 26 | Exact captures at a low frame rate, buttons, clipboard. No touch or typing |
| Older | Not supported |

The first time, the app walks you through three steps on the phone: Trust, Developer Mode, and
Apple's developer image. It explains each one and does nothing until you agree.

## Three ways to connect

<p align="center">
  <img src="docs/cable.png" width="400" alt="The first step over the cable: connect your iPhone, over orange waves">
  <img src="docs/airplay.png" width="400" alt="Waiting for AirPlay, with the password to enter on the phone">
</p>

| | Cable | Wi-Fi | AirPlay |
|---|---|---|---|
| Needs Developer Mode | Yes | Yes | **No** |
| Picture, sound | Yes | Yes | Yes |
| Control, clipboard, exact captures | Yes | Yes (captures slower) | **No** (view and sound only) |
| Setup | Plug in | Switch on Wi-Fi (rail button), once with the cable in | Switch to AirPlay (rail button or setup page); on the phone choose Handstream in Screen Mirroring and enter the password shown |

**Wi-Fi** reuses the cable mode over your network after pairing once over USB; the phone must be on
the same network as the PC (not on its own Personal Hotspot). Handstream moves back to the cable when
you plug it in.

**AirPlay** uses UxPlay 1.74 (GPL-3, commit `dcbeb07`). The installed app carries it, with the part of
GStreamer it needs, in its `uxplay` folder. It runs hidden and hands Handstream the picture and sound
over this PC's loopback only. The first time, Windows Firewall asks to allow uxplay.exe: allow it on
private networks, or the phone will not see Handstream. A phone that falls asleep while mirroring can
mirror again straight away: Handstream starts a fresh receiver as soon as the phone is gone.

A phone's Wi-Fi delivers in fits and starts, so Handstream's UxPlay carries one small change
(`tools/uxplay-forward-timestamps.patch`, applied to the source before building): it sends picture
and sound out evenly, a set time after the phone made them, on one clock, so pauses in the phone's
Wi-Fi shorter than that never show. The stopwatch button on the rail (AirPlay only) chooses it: no
delay (the default: each packet goes on the moment it arrives, so pauses show as brief freezes),
0.1 s, 0.2 s or 0.35 s (smoothest). Changing it restarts AirPlay, so choose Handstream in Screen
Mirroring again. With a delay, the sound is sent slightly earlier than the picture, by exactly the
time Handstream's sound player holds it, so you hear it as you see it.

## In the notification area

<p align="center">
  <img src="docs/tray.png" width="172" alt="Handstream's menu in the notification area: open, the state, the AirPlay password, a new password, settings, quit">
</p>

Close the window and Handstream keeps running in the notification area, ready for the phone:

- **The phone starts mirroring: the window opens**, in front.
- **The phone stops mirroring: the window goes back** to the notification area. Over the cable, it waits
  a moment first, so a short interruption doesn't count.
- **Close the window while the phone is mirroring** and the phone stops sending: over AirPlay the phone's
  mirroring ends, and over the cable the connection rests until you open the window again. Nothing
  runs in the background that nobody sees.
- **Click the icon** to open the window; **right-click it** for the AirPlay password, a new password,
  the settings, and **Quit Handstream**.
- Only one Handstream runs at a time: starting it again opens the one that is running.

## Settings

<p align="center">
  <img src="docs/settings.png" width="480" alt="The settings, in groups on dark cards with orange switches: the window, the AirPlay password, starting, the waves with their colour sets and speed, and the extras">
</p>

The gear at the top of the connect page, the gear at the bottom of the rail, or **Settings…** in the
notification area. Every choice takes effect at once, with a switch, in groups on cards.

**Search settings** at the top (Ctrl+F) shows only the settings whose words match, with their groups'
headings. Everyday words work too, like "startup", "dark mode" or "color". Esc empties it, and Enter
goes to the first match.

- **Keep running when the window is closed** (on): in the notification area. When it's off, closing
  the window quits.
- **Go to the notification area when mirroring stops** (on). When it's off, the window stays open.
- **AirPlay password:** six digits, made at random on this PC for this PC. **New password** makes
  another: never one this PC has had before, never one of the easy ones (123456, 111111, 121212), and
  never the same as another PC's, even when settings are copied from one PC to another. Phones that
  knew the old one ask for the new one.
- **Play the intro when it starts**, and **Play it now**. It takes two seconds, a click or a key ends it,
  and it steps aside the moment the phone's picture arrives. With Windows' animation effects off, it
  doesn't play.
- **Start with Windows, in the notification area** (off by default).
- **Waves on the connect page** (on). Soft ribbons of light drift slowly behind the connect page, in the
  EG family's near-black and orange. Choose Orange, Blue, Green, Purple or Graphite, or your own
  background and waves colours, and Slow, Normal or Fast. Details [below](#waves).
- **Extras:** seven more things Handstream can do, each off until you turn it on, except telling you
  about a new version. They are described [below](#extras).

<p align="center">
  <img src="docs/intro.png" width="320" alt="The intro: Handstream's icon and name">
</p>

### Waves

<p align="center">
  <img src="docs/waves.png" width="760" alt="The connect page three times: with orange waves on near-black, with blue waves, and in the light theme with pale orange waves">
  <br><sub>Orange, the colours Handstream comes with; Blue; and the light theme.</sub>
</p>

- They are drawn pixel for pixel at your screen's own resolution, up to 2K (2560 x 1440); on a larger
  screen, a large window's waves are drawn at 2K and enlarged smoothly.
- They move only while the connect page is open: not while the phone is mirrored, and not while the
  window is minimised or in the notification area. Moving, they took 6 to 7% of one processor core at
  the window's usual size and 11 to 15% maximised on a 1080p screen, on the PC they were measured on;
  at other times, nothing.
- With Windows' animation effects off they stand still, and with Windows' high contrast the page is plain.
- The words stay readable: the waves fade out behind them, and a background colour you choose is
  darkened as far as it takes for every word to keep at least 4.5:1 contrast. With the light theme
  (**Follow Windows**, an extra), the page is a pale shade of the background colour.

## Extras

<p align="center">
  <img src="docs/extras.png" width="620" alt="Two windows. On the left, dark: a recording under way, its time at the top left, a circle where the phone is being touched, the red record button on the rail, and the phone's battery at 76% below. On the right, the same window in the light theme">
  <br><sub>Recording, a tap shown and the battery, in the dark; and the light theme, following Windows.</sub>
</p>

In the settings, under **Extras**. Each one is off until you turn it on, except the last.

- **Record the screen.** A record button joins the controls, with Alt+V to start and stop. The
  recording is the phone's own video, saved as it arrives without being compressed again, with its
  sound, as an MP4 in `Videos\Handstream`. It takes almost no processor time. While it records, the time
  shows at the top left of the picture and the button is red. When the phone turns, the recording
  goes on in a new file ("name (2).mp4"), so each file plays the right way up. It records the live video,
  so the pixel-exact stills Handstream shows while the screen is still are not in it, and neither is
  anything drawn on this PC. It needs live video, so it is not offered on iOS 17.4 to 26. Over the
  cable the video is HEVC: Windows' Media Player and most players play it; QuickTime on a Mac may not.
- **Copy screenshots to the clipboard as well.** Alt+S still saves them to `Pictures\Handstream`, and a
  click on the message that says so opens the folder.
- **Show where you click on the phone's screen.** A circle follows each click, drag, swipe and pinch,
  for anyone watching your screen or a recording of it. It is drawn on this PC only.
- **Show the phone's battery**, below the phone and in the notification area's tip, with one warning
  when it falls to 20% (and again if it runs low after charging). Over the cable and Wi-Fi, checked
  once a minute; AirPlay doesn't tell.
- **Show or hide Handstream with Ctrl+Alt+H from any app.** If another app already has those keys, the
  settings say so.
- **Follow Windows:** light or dark as Windows' app mode is, and Windows' contrast themes. When it's
  off, Handstream stays dark.
- **Tell me when there is a new version** (on). Once a day the installed app asks GitHub for the newest
  version's number (see [Safety](#safety)). A new version is announced once, in a message, and stays
  on the connect page, in the settings and in the notification area's menu. **Check now** asks at
  once. **Update now** downloads the new installer from GitHub, checks that it is signed with
  Handstream's key, closes Handstream, installs over it and opens it again as it was, keeping your
  settings and shortcuts. While the phone is
  mirroring, it waits for you to click **Install now**. Nothing is downloaded or installed until you
  click: that stays your choice.

## What "lossless" means here

Apple's live screen stream is compressed video, and the phone limits it to about 6 Mbps. No app on a
PC can change that. The phone will also give an exact copy of its screen, but only a few times a second.

**Auto** combines the two. The screen is divided into small tiles. A tile that is still shows the exact
capture; a tile that is moving shows the live video. Shortly after things stop, the whole screen is
exact. The label at the bottom left says how much is exact right now.

- **Smooth**: live video only.
- **Exact**: exact captures only, at a low frame rate.
- **Actual pixels** (Alt+1): one phone pixel per PC pixel, with no scaling. A phone has more pixels
  than fit in a window, so in the normal view the picture is scaled down.

Screenshots (Alt+S) are the phone's own PNG file, saved untouched in `Pictures\Handstream`.

On screen, colors are converted from the phone's wide-color space to your monitor's standard one.

## Controls

<p align="center">
  <img src="docs/mirror.png" width="300" alt="The phone in its window with the controls on the right and the quality switch below">
  <img src="docs/phone-only.png" width="267" alt="Controls hidden: only the phone's screen, with no frame">
</p>

| On the PC | On the phone |
|---|---|
| Click, drag | Tap, swipe, select text |
| Right click | Long press |
| Wheel, Shift+wheel | Scroll, scroll sideways |
| Ctrl+wheel | Pinch to zoom |
| Keyboard | Types. Ctrl acts as Command, so Ctrl+C, X, A, Z work |
| Ctrl+V | Sends this PC's clipboard to the phone and pastes it |
| Middle click, Alt+H | Home |
| Alt+A / Alt+L / Alt+R | App switcher / lock or wake / rotate |
| Alt+S / Alt+V | Save a screenshot / start or stop recording (an [extra](#extras)) |
| Ctrl+Alt+H, from any app | Show or hide Handstream (an [extra](#extras)) |
| F11, Esc; double click over AirPlay | Full screen, leave full screen |
| Esc (in a window); H too over AirPlay | Hide or show Handstream's controls (H types on the phone in the cable modes) |

The buttons on the right are in two parts. At the top is what acts on the phone: Home, app switcher,
lock; volume and rotate; highlight text, paste, screenshot, and record when that extra is on. At the
bottom is how the window and Handstream behave: actual pixels (1:1), full screen, hide the controls,
keep on top; then sound on this PC, copy from the phone, Wi-Fi, the AirPlay delay, cable or AirPlay,
About, and the settings. A button that is on turns orange; the record button turns red while it
records. Over AirPlay, only the buttons that work there are shown.

There is no separate title bar: "Handstream" and the minimize, maximize and close buttons sit on the
window's own background, across the top of the connect page's waves or above the phone. It is still
Windows' frame: drag the top to move the window, double-click it to maximize, drag any edge to resize,
right-click it or press Alt+Space for the window menu, and on Windows 11 point at maximize for the snap
layouts.

With the controls hidden the window has no frame or title bar: just the phone's screen. Drag it to
move it (Ctrl+drag in the cable modes, where a drag is a swipe on the phone) and drag its edges to
resize it (over AirPlay). Alt+F4 closes it. Resizing always keeps the phone's exact shape, so there
are no bars around the picture. A pin appears at the top right while the mouse is over it: it keeps
the window on top of other windows (the same as the pin on the rail). When the phone stops
mirroring, the window comes back with its title row, out of full screen, at the size it had before.

## Copying from the phone

<p align="center">
  <img src="docs/text.png" width="300" alt="Words on the phone's screen highlighted to copy: an order number and an address">
</p>

1. **Highlight anything: Alt+drag, or Alt+T.** Drag across text in the picture and it is on the PC's
   clipboard. Works on text iOS will not let you select, such as text inside photos. Windows reads the
   text on this PC; it can misread characters, so check things like codes.
2. **Copy on the phone as usual.** Long press, Copy (or Ctrl+C). It appears on the PC's clipboard. This
   is exact. The button with two squares turns it off.

While you type from the PC, iOS hides the on-screen keyboard. It returns 12 seconds after the last key.

## Sound

The phone's sound plays on the PC (the button with a screen and a speaker turns it off). The phone keeps
playing too: iOS has no "PC only" setting. But the phone sends full sound at every volume except zero,
so turn it down to its lowest step on the phone and you will hear it only here. At zero, nothing comes
through.

## Safety

- **Cable mode uses USB only**, with no admin rights, no driver and no open ports.
- **Wi-Fi mode (off by default)** listens for the phone's network announcements (mDNS, UDP 5353) and
  only contacts phones paired with this PC.
- **AirPlay mode** runs a receiver that listens on your network (TCP 7000/7001/7100, UDP
  6000/6001/7011, mDNS). Only someone with the password can mirror to it. The password is made on each
  PC with Python's `secrets`; earlier ones are kept only as fingerprints, to tell a repeat, and the
  PC's own ID is never stored.
- **Nothing is sent anywhere, with two exceptions.** Installing Apple's developer image, which you
  approve first, downloads it from GitHub and asks Apple to approve it for your phone. And unless you
  turn it off, the installed app asks GitHub once a day for the newest version's number: one request
  for headers only (`HEAD`) to `github.com/Emmanuel-grams/handstream/releases/latest`, whose answer
  points to the newest release. It says only `Handstream/<version>` about itself, sends nothing about
  the PC or the phone, follows nothing and downloads nothing. GitHub sees the PC's internet address, as
  any website does. A copy run from its source code never asks by itself.
- **Update now installs only what Handstream's key signed.** It asks GitHub's API about that version's
  release and fetches the installer's signature, `Handstream-Setup-<version>.exe.sig`, from it. The
  signature must be by Handstream's release key (Ed25519; its public half is in
  `handstream/core/updates.py`) and name exactly that version's installer with its size and SHA-256
  fingerprint, and GitHub's own size and fingerprint for the installer must be the same. Only then is
  the installer downloaded, over HTTPS and following only GitHub's own file servers, into
  `%LOCALAPPDATA%\Handstream\updates`, and it is started only if it has exactly that size and
  fingerprint; otherwise it is thrown away. A release without the signature isn't offered at all, so
  someone who got into the GitHub account still couldn't update anyone's Handstream. The installer
  runs as your user, as when you install by hand, and earlier downloads are removed. Versions before
  0.2.5 don't check signatures, so their installers are no longer on GitHub.
- **Checking an installer by hand:** compare `Get-FileHash Handstream-Setup-<version>.exe` with the
  SHA-256 in the release's notes, and, from source,
  `.venv\Scripts\python.exe tools\sign_release.py check Handstream-Setup-<version>.exe` with the `.sig`
  beside it. Handstream's release key is `45f92cb1eb4353f1`,
  `9wxe7ijTzG6+gyDgRv/IOQETNS2gJ7gyyXdBQTX6en8=`.
- **Recordings and screenshots stay on this PC**, in `Videos\Handstream` and `Pictures\Handstream`.
- **Ctrl+Alt+H (an extra) is Windows' own shortcut service:** Windows tells Handstream when those keys
  are pressed. Nothing watches the keyboard.
- **The PC's clipboard goes to the phone only when you paste.** Copies on the phone do come to the PC
  automatically while that switch is on, including anything sensitive you copy.
- **Not logged:** screen contents, keystrokes, clipboard, the password. The log is
  `%LOCALAPPDATA%\Handstream\handstream.log`; the settings are `%APPDATA%\Handstream\Handstream.ini`.
  The log notes each start and end, why it ended, and any error Handstream didn't handle, so a start
  with Windows that went wrong shows there.
- **Starting with Windows** is one value under your own `HKCU\…\Run` key, only when you turn it on; the
  uninstaller removes it.
- **The packages are pinned.** `requirements.lock` lists 44 packages with the SHA-256 of each file. All
  were at least 14 days old when chosen, and only ready-built wheels are installed, so no package runs
  code while installing. The installer is built from the same files, with PyInstaller and its helpers
  pinned the same way in `requirements-build.lock`.
- **The installer needs no admin rights** and installs no driver or service.
- **Developer Mode** lowers some of iOS's protections. Turn it off when you are not mirroring.
- **The phone stays awake while mirroring**, so lock it (Alt+L) before walking away.

## Limits

- iOS stops screen sharing while an app uses the camera or microphone, and hides protected video and
  the passcode keypad.
- Android is planned: it needs one new file beside `handstream/backends/iphone.py`.

## For developers

From source, in this folder:

| File | What it does |
|---|---|
| `setup.cmd` | Builds the Python environment and the two shortcuts below |
| `Handstream` (shortcut) | Starts the app |
| `Handstream demo` (shortcut) | Tries it with a simulated iPhone, no phone needed |

```
.venv\Scripts\python.exe -m unittest discover -t . -s tests
```

From source, AirPlay mode uses the UxPlay build under `D:\phoneshare-tools` (MSYS2 and GStreamer, about
2.4 GB; delete that folder to remove it). `D:\phoneshare-tools\uxplay-1.74-unpatched.exe` is the build
without the change above.

To build the installer, install the build tools once (hash-checked, like everything else), then run
`build.ps1`. It makes `dist\Handstream` and `releases\Handstream-Setup-<version>.exe` (with Inno Setup 7),
and signs the installer with Handstream's release key when this PC has it
(`%USERPROFILE%\Handstream signing key`, or the file `HANDSTREAM_SIGNING_KEY` names; see
`tools\sign_release.py`). The key is never in this repository; installed copies take an update only
with its signature.

```
.venv\Scripts\python.exe -m pip install --no-deps --only-binary :all: --require-hashes -r requirements-build.lock
powershell -ExecutionPolicy Bypass -File build.ps1
```

The installed app leaves out `pytun_pmd3`, whose Wintun DLL carries a network driver: Handstream only
uses pymobiledevice3's userspace tunnel, so it never needs one.

The window's typeface, EG Tessel, comes from the EG font family beside the project
(`..\EG font family\fonts\EG-Tessel`; `build.ps1 -Fonts <folder>` names another). Its files aren't in this
repository. Without them, Handstream is built, and runs from source, with Segoe UI.

The pictures: `tools\draw_concepts.py` draws the icon (with the other candidates it was chosen from, in
`brand\`), `tools\draw_intro.py` makes the app's icon file and the intro's pictures from it, and
`tools\screenshots.py` takes the pictures in this README with the simulated iPhone.

Handstream was called PhoneShare while it was being made. The first time it starts, it takes over
PhoneShare's settings.

## Licence

Handstream is free software under the GNU General Public License, version 3 or later (`LICENSE`), as
`pymobiledevice3`, which talks to the phone, and UxPlay are GPL-3.0. The installed app carries the
licence of every package inside it in its `licenses` and `uxplay\licenses` folders.

The window's typeface, EG Tessel, is the EG family's own, under the SIL Open Font License 1.1 with
"EG Tessel" as its Reserved Font Name. The installed app carries it in its `fonts` folder, with its
licence as `licenses\OFL-1.1.txt`.

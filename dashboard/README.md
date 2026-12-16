# Signage dashboard

The central dashboard for the signage players: devices check in, you change
their settings, assign OGraf graphics to layers, schedule how they rotate,
take screenshots, open a root terminal in the browser, manage OGraf package
versions, and download pre-configured install images.

It runs entirely on AWS serverless pieces, so there is no server to look
after:

```
 browser ──HTTPS──▶ API Gateway (HTTP API) ──▶ Lambda  app.py ──▶ DynamoDB (one table)
 player  ──HTTPS──▶        same URL          ─┘          │      └▶ S3 (packages, screenshots, images)
 browser ◀──WSS──▶ API Gateway (WebSocket) ──▶ Lambda  ws.py      (terminal relay,
 player  ◀──WSS──▶        same URL          ─┘                     control sockets)
                                               Lambda  mirror.py  (copies a GitHub release's image to S3)
 browser ◀═════ WebRTC (live view video, mouse and keyboard) ═════▶ player
```

Each player also holds a *control socket* open on the WebSocket API. It
carries no commands: when you queue a command, save a device's settings,
assign or edit its program, or roll out a package version, the dashboard
sends the device a one-line "wake" down it and the device checks in at
once, so things land in well under a second instead of at the next poll.
If the socket is down (old OS, network trouble, the dashboard's 2-hour
connection limit), polling delivers everything as before.

Live view's video doesn't go through AWS: the WebSocket relay only carries
its handshake, then the browser and the player talk directly (or through an
optional TURN server).

The web UI is plain HTML/JS served by the same Lambda, so there is one URL
and no build step.

## Deploy

You need an AWS account and, on your Mac:

```bash
brew install awscli aws-sam-cli
aws configure          # or aws sso login; any credentials that can create stacks
```

Then, from this directory:

```bash
cd dashboard
sam deploy --guided
```

Answer the prompts:

| Prompt | Answer |
|---|---|
| Stack Name | `signage-dashboard` |
| AWS Region | the one closest to the venue, e.g. `us-east-1` |
| Parameter AdminPassword | the dashboard password (12+ characters) |
| Parameter EnrollToken | a long random string, e.g. the output of `openssl rand -hex 24`. It goes onto install sticks; anyone with it can enroll a device. |
| Parameter GitHubRepo | `bitbyt3r/signage-player` (enables the Install images page) |
| Parameter GitHubToken | leave blank (the repo is public). Optional: a [fine-grained token](https://github.com/settings/personal-access-tokens/new) with public read access lifts GitHub's 60 requests/hour limit for anonymous API calls, if the Install images page ever reports a 403. |
| Confirm changes before deploy | `y` |
| Allow SAM CLI IAM role creation | `y` |
| ApiFunction has no authentication. Is this okay? | `y` (the app checks the password and device tokens itself) |
| Parameter IceServers | leave blank (public STUN servers). See *Live view through strict networks* below. |
| Parameter TurnKeyId / TurnKeyToken | leave blank, or a Cloudflare TURN key (same section) |
| Parameter DomainName / HostedZoneId | leave blank, or your own hostname and its Route 53 zone (see *Custom domain* below) |
| Save arguments to configuration file | `y` |

It takes about two minutes. The last lines print the outputs:

```
Key     DashboardUrl
Value   https://abc123.execute-api.us-east-1.amazonaws.com
```

Open `DashboardUrl` and log in with the AdminPassword.

**Later deploys** (after pulling changes): `sam deploy` in this directory. It
reuses the answers saved in `samconfig.toml`. That file holds your secrets,
so it is git-ignored; keep a copy somewhere safe or pass them again with
`sam deploy --parameter-overrides AdminPassword=... EnrollToken=... GitHubToken=...`.

**Changing the password or tokens:** `sam deploy --guided` again and type new
values. Changing EnrollToken doesn't affect enrolled players (they hold
their own device token), only new sticks.

**Removing it:** `sam delete`. The DynamoDB table and S3 bucket are kept on
purpose (`DeletionPolicy: Retain`); delete them in the console if you really
want the data gone.

### Getting players onto it

Either:

- **Install images page** (easiest): pick a release, click *Copy to
  dashboard* once per release (it streams the image from GitHub into S3,
  about a minute), fill in WiFi and display settings, and click *Download
  pre-configured image*. The `.img` has `config.toml` (with this dashboard's
  URL and the enroll token) already in its FAT32 partition. The default is
  a compressed `.img.gz`, which is roughly the size of the release's `.xz`
  instead of the full ~2.3 GB disk image. balenaEtcher and Raspberry Pi
  Imager flash it as is; with `dd`, use
  `gunzip -c signage_….img.gz | sudo dd of=/dev/rdiskN bs=4m`. The plain
  `.img` is still offered. Either way the download is built in your browser
  chunk by chunk and written straight to disk, so it never sits in memory.
  Chrome and Edge ask where to save it; Firefox and Safari save it as a
  normal download. (How: when copying a release, the dashboard also stores
  gzip copies of everything before and after the config partition; the
  browser compresses only the new config partition and joins the three
  pieces, which is a valid multi-member gzip file.)
  Stick settings are remembered: *Save as defaults* keeps the time zone,
  display, NTP, install options, dashboard address (set it if you use a
  custom domain) and which WiFi networks are ticked, so the next stick only
  needs a release picked. WiFi networks are saved once and ticked per stick.
  A saved network's password stays on the dashboard: it is written into a
  stick's `config.toml` or a device's settings, but the browser is never sent
  it back, and editing a network with the password left blank keeps it. The
  device page can also *Add a saved network*. Devices keep a copy of the
  network as it was when you saved their settings, so changing a saved
  network later doesn't change players already set up with it. The enroll
  token always comes from the deployment.
- **By hand**: flash a release image, open the `SIGNCFG` drive on any
  computer, and set in `config.toml`:

  ```toml
  [dashboard]
  url = "https://abc123.execute-api.us-east-1.amazonaws.com"
  enroll_token = "the EnrollToken you deployed with"
  ```

Players enroll on first boot after install and show up on the Devices page.

### Custom domain (optional)

The template can serve the dashboard at your own hostname. Deploy with:

```
sam deploy --parameter-overrides DomainName=signage.example.com HostedZoneId=Z0123456789ABC  # plus your other parameters
```

`HostedZoneId` is the Route 53 hosted zone that holds the name (Route 53 →
Hosted zones → the zone's *Hosted zone ID*). With it, the deploy creates the
ACM certificate, writes its DNS validation record, creates the API Gateway
custom domain mapped to the HTTP API, and adds the `A` alias record pointing
the name at it. It takes a few minutes longer than a normal deploy while ACM
validates the certificate.

- If the zone already has a record for that exact name (for example an alias
  you made by hand pointing at the `execute-api` address), delete it first;
  CloudFormation won't take over an existing record and the deploy fails
  with "already exists".
- If the domain's DNS isn't in Route 53, leave `HostedZoneId` blank. The
  deploy then waits for the certificate: open ACM in the same region, add
  the validation CNAME it shows at your DNS provider, and once the stack
  finishes, point the name (CNAME) at the `DomainTarget` output.

`DashboardUrl` then shows the new address, and stick images built from the
dashboard opened at that address use it (unless *Save as defaults* stored a
different dashboard address on the Install images page; clear or change it
there). The `execute-api` address (`ExecuteApiUrl` output) keeps working, so
players already set up with it stay connected and need no change. The terminal and live view WebSocket keeps its own `execute-api`
URL; that's fine.

### Live view through strict networks (optional)

Live view connects the browser straight to the player, finding a path with
public STUN servers. That works on the same network and through most home,
office and mobile connections. Some networks (symmetric NAT, or hotel and
venue WiFi that blocks UDP between clients) need a TURN relay; without one,
live view says "No network path to the device". Either:

- **Cloudflare TURN**: in the Cloudflare dashboard, *Realtime → TURN Server*,
  create a key, then `sam deploy --parameter-overrides TurnKeyId=<key id>
  TurnKeyToken=<API token>` (plus your other parameters). The dashboard asks
  Cloudflare for credentials valid 24 hours each time a live view opens.
  Cloudflare bills TURN by the GB relayed, with a free monthly allowance;
  only streams that can't connect directly use it. A 1080p stream is about
  2.7 GB an hour.
- **Any TURN server** (coturn on a small VM, or another provider): set
  `IceServers` to a JSON list in the browser's RTCIceServer form, such as
  `[{"urls":"stun:stun.l.google.com:19302"},{"urls":"turn:turn.example.com:3478","username":"u","credential":"p"}]`.

### Cost

Pay-per-use only. Each player checks in every 15 seconds (every 3 while
someone has its page open). At that rate a player costs roughly $0.50 a
month in API Gateway, Lambda and DynamoDB while powered on, and nothing while
off. Install images take S3 storage (a few cents per release per month) and
data transfer when downloaded. The interval is `POLL` in `src/app.py`.

The control socket adds about 3 cents per player per month at list prices:
$0.25 per million connection-minutes for the open connection (about 1.1
cents), $1 per million messages for a ping and its pong every 5 minutes
(about 1.7 cents), and a few hundredths of a cent of Lambda and DynamoDB
for the pings. Wakes themselves are a message each.

## Using it

- **Devices**: everything that has checked in. Green dot = checked in within
  a minute. *Clock* is the device clock minus the dashboard's, measured at
  check-in (so it includes network latency); the device page also shows
  chrony's own offset and source; *instant* next to its status means it
  holds a control socket, so commands reach it immediately. Select several to assign a program or
  reboot them together.
- **Device page**: screenshot, terminal, restart player, re-sync content, OS
  update, reboot; settings; status; command history. Settings left blank
  keep the stick's `config.toml` value. Saved settings are checked with the
  same rules as the device's `signage-config`, and the device checks them
  again before applying. If a network change means the device can't reach
  the dashboard for 5 minutes, it restores the previous settings and says so
  on its page. *Span monitors* (`[display] span`, screen layout only) shows
  one page across 2 to 4 of the device's connected outputs, picked and
  ordered left to right; the program preview, shown as that device, is
  sized to match.
- **Programs**: a program is a stack of layers. Each layer plays its
  graphics in order for their duration (0 = stay until replaced), animating
  the current one out before the next one in. Graphics can be limited to
  days of the week, a time of day window, and a date range. *Graphic data* is
  passed to the OGraf graphic; *Fill defaults from schema* uses the defaults
  in the graphic's manifest. *Between graphics* picks how a layer goes from
  one graphic to the next: the graphics' own animations (out, then in; or
  both at once), a crossfade (length in ms, and whether the new graphic
  plays its entry animation during it), or a transition package (one whose
  manifest has `"v_signage": {"kind": "transition"}`, such as the cube menu)
  that covers the swap, with its own settings form. Each graphic can
  override it with *Transition into this graphic*, so every pair in the
  rotation can have its own. See "Transitions" in
  [docs/player.md](../docs/player.md#transitions).
- **Graphic parameters**: the Programs page shows each graphic's parameters
  as a form built from its manifest schema (*Edit as JSON* is still there).
  A parameter marked in the schema with
  `"x-signage-options": {"source": "schedule", "list": "locations" | "tracks", "baseParam": "apiBase"}`
  gets a searchable multi-select filled from that schedule server (fetched
  through the dashboard, so CORS doesn't matter), which also takes free
  text. `"format": "color"` gets a colour picker. On a device page,
  *Graphic parameters* sets values for that device only, such as its room;
  they replace the program's values in every item of that graphic.
- **Live preview**: the program editor plays the unsaved program beside the
  form (above it on narrow screens) in the real player, the same files as
  `mkosi.extra/usr/share/signage/player/` (`src/static/player` is a symlink
  to them, so the preview always matches what the signs run). Edits show
  within a couple of seconds; a newly activated package version shows within
  20 seconds. *Show as* picks a 1920×1080 screen, the LED arch (its canvas
  as people see it, door opening hatched), or a device
  (its room and other parameters, and its layout). *Pop out* opens it in its
  own window, which keeps following the editor. Nothing is saved and no
  device is created: `POST /api/preview` resolves the draft the way a
  check-in would, and the browser's service worker (`sw.js`) answers the
  player's `/content.json`, `/status/...` and `/packages/...` requests,
  unzipping packages from S3 in the browser.
- **Packages**: upload an OGraf graphic as a zip (its `*.ograf.json` manifest
  plus files), several zips at once, or a bundle (a zip of package zips; the
  browser opens it and uploads each package on its own). Re-uploading the
  same files under the same version is a no-op, however they were zipped. Versions are immutable. Programs use the package's *active*
  version unless an item pins one, so *Make active* rolls a version out to
  every device, and switching back rolls it back. Versions that are active
  or pinned can't be deleted.
- **Performance**: each device page graphs its last hour: frame time
  (median and 95th percentile) and frame rate from the player, CPU and GPU
  load, memory (and Firefox's share), and CPU and GPU temperature. Hover a
  time to see every value then and which graphics were on screen. The agent
  samples every 10 s and keeps 2 h if the dashboard is unreachable; the
  dashboard keeps samples for 3 h.
- **GPU profile**: on a device page, records a Firefox Profiler trace for
  the given seconds (the image's `signage-profile`) and uploads it; click
  *Download* in the command history and open it at profiler.firefox.com.
  Profiles already on the device (`/var/lib/signage/profiles/`) are listed
  under Status with *Fetch*. Files are kept 14 days. *Renderer* in Status
  shows the GL renderer, flagged when Firefox is rendering in software.
- **Live view**: the device's screen in the browser at its own resolution
  and 30 fps, with your mouse and keyboard sent to the sign while *Control*
  is ticked and the picture has focus (click it). It runs only while the
  panel is open. The device grabs the screen's scanout buffer with ffmpeg
  (`kmsgrab`) and encodes H.264 on the GPU (VAAPI), so it costs almost no
  CPU; if the GPU can't encode, it falls back to software at up to 720p
  (the stats line says which). *Up to 1080p* / *Up to 720p* lower the
  resolution for slow links. On a device with several screens, pick which
  one to show; the pointer still moves over all of them. Rotated screens are
  turned upright using the device's rotation setting; *Rotate* corrects it
  if one comes out sideways. Mouse and keyboard arrive as a virtual USB
  tablet and keyboard, which disappear when the view closes. If the
  connection drops or the picture freezes, the viewer reconnects by itself
  (up to five tries). Once the video is up, the relay WebSocket can drop
  without ending it: the browser sends the device a heartbeat over the video
  connection, and the device stops about 20 seconds after the heartbeats
  stop (that needs OS 0.3.7). Needs OS 0.3.5 or later (0.3.4 has it too, but on players updated to it rather
  than installed with it, ffmpeg can't start); see *Live view through
  strict networks* if it can't connect.
- **BIOS settings**: on a device page, the firmware settings the device's
  BIOS exposes to Linux, read by the agent through the kernel's
  firmware-attributes class (`/sys/class/firmware-attributes/`): think-lmi
  on Lenovo ThinkCentres such as the M715q, and also Dell and HP business
  machines. Boot order, power on after AC loss, Wake on LAN, wake-up alarms,
  boot mode, Secure Boot and the like are listed first; *More settings* has
  the rest with a filter. Boot order is a list you reorder, with devices it
  shouldn't boot from set aside. *Apply* sends only what you changed; the
  agent checks every name and value against the device's own list before
  writing anything, and changes take effect at the next reboot (tick
  *Reboot after applying*, or reboot later). If a BIOS supervisor password
  is set, the panel asks for it: it goes to the device with that one
  command, is handed to the kernel for the write and cleared, and is
  removed from the command history once the device has it (it is never
  shown back in the browser). After a wrong password the agent stops
  rather than trying the remaining settings, since Lenovo BIOSes lock
  changes until a reboot after a few wrong tries. *Also apply to other …
  devices* sends the same changes to other devices of the same model. The
  device re-reads its settings every 30 minutes, after a change, and on
  *Read again*. A machine whose BIOS doesn't offer this (or whose think-lmi
  driver doesn't load, usually a BIOS too old for Lenovo's WMI interface)
  says so on the panel.
- **Terminal**: a root shell on the device, in the browser. The device opens
  the connection when asked (straight away with a control socket, otherwise
  within a few seconds while you have its page
  open), so it works behind NAT. Close it with *Close* or `exit`.

### Uploading packages from a script

`scripts/signage-upload` (Python standard library only) uploads package
folders, package zips or bundles and makes them active, for publishing a
graphic straight from where it's being built. Create a token under *Upload
tokens* on the Packages page (it can list, upload and activate packages, and
nothing else; revoke it there), then in the repository root:

```sh
echo '{"url": "https://<dashboard>", "token": "sgu_..."}' > .signage-upload   # git-ignored
dashboard/scripts/signage-upload path/to/graphic-folder      # zipped for you
dashboard/scripts/signage-upload bundle.zip a.zip b.zip      # zips and bundles
dashboard/scripts/signage-upload --no-activate graphic/      # upload, don't roll out
dashboard/scripts/signage-upload --list
```

`SIGNAGE_URL` / `SIGNAGE_TOKEN` or `--url` / `--token` work too. The version
comes from the manifest: bump it with every change, because changed files
under an existing version are refused (identical files are a no-op).

## Software players

A *software device* is the player in an ordinary web browser (a smart TV,
a kiosk PC, a laptop on a projector), with no install stick. It runs the
same player files as the signs, so programs, transitions, layers, the arch
layout and per-device graphic parameters all behave the same.

- **Adding them**: *Devices → Software*. Type an ID (letters, digits,
  `.` `-` `_`), optionally a name and a program; or *Import CSV…* with
  columns `id, name, program, notes` (a header row may name them in any
  order; program by name or ID). Rows whose ID exists update that device.
  Nothing is saved if any row has a problem; the errors list the rows.
- **The player URL** is `https://<dashboard>/play?id=<id>` (*Copy link*). The
  page stores the ID in a cookie (and localStorage), so after a browser
  restart `/play` alone opens the same device. An `?id=` in the URL always
  wins and becomes the remembered one.
- **Enrolling by QR code**: open `/play` with no ID on the screen. It shows a
  QR code and an 8-letter code (valid 30 minutes). Scan it with a phone
  logged in to the dashboard (or type the code under *Enroll a screen*, or
  click it in the list of screens showing a code), then pick an existing
  device or create one. The screen moves itself to `/play?id=<id>` within
  3 seconds. A `/play?id=` the dashboard doesn't know shows the same code,
  with that ID offered when creating the device.
- **A software device's page**: program, graphic parameters, name (separate
  from the ID), notes and *Layout*: Screen or LED arch (with the arch
  editor), a fixed *Resolution* rendered and scaled to fit the window
  (letterboxed; blank = the window's size), *Rotation* (counter-clockwise,
  like a sign's) and *Scale* (CSS zoom). *Refresh page* reloads the browser
  page at its next check-in (every 15 s, every 3 s while its page is open
  here). *Browser* shows what the page reports: browser and OS, physical
  and CSS screen size, pixel ratio, orientation, colour depth, gamut and
  HDR, window size and whether it's full screen, the size the player renders
  at, the GPU (flagged when it's software rendering), cores and memory,
  network type and speed, clock offset, whether it holds a screen wake
  lock, storage, and a *Media codecs* table (`canPlayType`, Media Source
  support, and whether 1080p30 and 2160p60 decode smoothly and
  power-efficiently). *Performance* graphs frame time and frame rate (the
  player's own timings), main-thread time lost to long tasks, and the JS
  heap (the last two in Chromium-based browsers only).
- **Several browsers on one ID** (a video wall, the same program in every
  room): each page checks in as its own *session*, so the Software list
  shows the device with a row per browser under it, and the device's page
  has *Browsers showing it*: pick one to see its browser details, codecs and
  performance graphs (kept per browser, never mixed). Each row can be named,
  refreshed on its own (*Refresh page* at the top still reloads them all) or
  forgotten. The session ID is kept in the browser's localStorage; a second
  tab of the same browser gets `-2`. Add `&session=<name>` to a screen's
  link to name it there and keep it stable on players that wipe their
  storage. Sessions unseen for 7 days are dropped (up to 50 per device).
  Pages loaded before this change report as one session per address and
  browser until they reload.
- **Host page**: when the page runs inside a signage app's web view (Four
  Winds/Poppulo Content Player, BrightSign, Tizen, webOS, a Windows or
  Android app) or a browser with extensions, that host may add objects or
  scripts to it. Poppulo doesn't document an API for hosted pages, so
  `static/host-probe.mjs` looks for anything a plain page wouldn't have:
  known bridges (CefSharp, WebView2 `chrome.webview`, WKWebView, Electron,
  Tizen, webOS, BrightSign…), globals that aren't built-ins (compared with a
  fresh blank frame, and any script function or classless object at global
  scope, listed with their methods), extra members on `navigator`,
  `document`, `window.external` and `chrome`, built-ins that have been
  wrapped (`fetch`, `XMLHttpRequest`, `console`…), elements added to the
  page or scripts from other sites, and extra user agent tokens. It checks
  the player's frame as well, and the device page shows the result under
  *Host page*, flagging names that mention FWI, Poppulo or signage. It
  only reads, so it can't see what a host injects into an isolated world
  (as extensions' content scripts are) or does from outside the page.
  - In a WebView2 app (`chrome.webview` present), *WebView2 app* lists the
    bridge's members, its host object options, the first messages the app
    sends the page, and which host objects the app shares. WebView2 can't
    list those, so the page asks for about 90 likely names (FWI, Poppulo,
    player, bridge, host, app…) plus any in `?host_objects=a,b` on the
    player URL, each with a 3-second timeout and only through the async
    proxies, and reads a few identity properties (`Name`, `Version`,
    `DeviceId`…) from the ones that answer. It never calls their methods or
    posts to the app. It asks once a page load and every 30 minutes.
  - *Address* is the page's full URL (and the one it was loaded with, if
    it changed), the referrer, and when it's inside another page's frame,
    the parent and top pages' URLs (or just their origins when they're on
    another site).
- **Offline**: the page hands content to the dashboard's service worker
  (`sw.js`), which keeps it and the package zips in the browser's cache, so
  playback continues through network loss, and the page starts again from
  the cache if the browser restarts without a network. Unused package
  versions are dropped from the cache when content changes.
- **Kiosk tips**: start the browser full screen (`chromium --kiosk
  https://<dashboard>/play`); otherwise a click or key press on the screen
  makes the page full screen. The page asks for a screen wake lock so the
  display doesn't sleep.

The device ID is a software player's only credential: anyone with it can
show that device's program and report as it. Software players take no
commands, so that is all it gives away. Use IDs you'd be happy to put in a
URL.

## Pearls

Epiphan Pearls (the panel rooms' projector boxes) have their own page,
**Pearls**. The dashboard can't reach a Pearl on a venue network and a Pearl
can't run our agent, so a small **gateway** does it: `agent/pearl-gateway`,
one Python 3 file with no dependencies, running on any machine on the
Pearls' network (a signage player, a Pi, a laptop).

```
 browser ──▶ dashboard (Lambda) ◀──HTTPS check-in every 2–10 s── pearl-gateway ──HTTP──▶ Pearls
```

1. *Pearls → Add gateway*, name it, and copy the command it shows (the
   token is shown once). Run it on the machine:

   ```bash
   PEARL_GATEWAY_TOKEN=pgw_... python3 pearl-gateway --dashboard https://dash.example --id 1a2b3c4d5e6f
   ```

   To keep it running across reboots on a Linux machine, use
   [`agent/pearl-gateway.service`](agent/pearl-gateway.service) (also a
   download on the page); the install steps are at the top of the file and
   the page shows the `/etc/pearl-gateway.env` to go with it.

2. *Add Pearl*: its address (an IP, or its mDNS name such as
   `gsaa798666.local`, which follows it through DHCP), the admin password,
   its room as on the schedule, and the gateway.

The gateway reads each Pearl through the Pearl REST API: every 5 s a quick
pass (signals, layouts in use, recording and streaming state, temperature)
and every minute everything else (every input, layout, stream and output
setting); every 2 s and 15 s while someone has the Pearl open. It reports
only what changed, and runs the API calls you make in the dashboard
("ops"), usually within 2 to 3 seconds.

- **The list** shows each Pearl's inputs (with or without video), the
  layout in use per channel, recording, streams, what the HDMI output
  shows, firmware and temperature. Select several for fleet operations:
  *Copy settings from…* another Pearl (by section: input settings, Graphics
  URLs, layout contents, which layout is in use, channel names, HDMI output,
  stream settings, where each target keeps its own stream URL and key; it
  shows what would change first, and skips anything the target doesn't
  have, since the API can't create layouts or channels),
  *Switch layout…* by name, *Set Graphics URL…* from a template (`{room}`,
  `{name}`, `{id}`), start or stop recording and streams, an API call on all
  of them, and reboot.
- **A Pearl's page**: every input with its signal and a live preview
  frame, its settings (including the Graphics URL and no-signal image);
  each channel's layouts (switch, preview, edit, with templates such as
  "HDMI-A with Graphics 1 on top" for the panel room page), recording
  (start, stop, list files), streams (start, stop, edit, add, delete),
  renaming; the HDMI output's source; system status, storage, presets; reboot
  and shut down. An **API console** reaches anything else the Pearl's API
  does, including the older `/admin/get_params.cgi` and `set_params.cgi`.
  *Pearl admin page* links to the Pearl itself, for what the API can't do
  (creating layouts, uploading images, network settings); it only works from
  a computer on the Pearl's network.
- **The multiviewer** (*Pearls → Multiviewer*) shows a live thumbnail of
  every Pearl's inputs, its HDMI output and channels, or both, refreshed
  every 2, 5, 10 or 30 s at a choice of sizes; click one for a full-size
  frame. While it's open each gateway fetches the previews and uploads them
  straight to S3 (`pearl-mv/`, one object per tile, overwritten each time),
  and it stops by itself within a minute of the page closing. Several
  people can have it open with different settings: the gateway fetches
  every tile any of them shows, at the fastest refresh any of them picked. Each tile
  costs the Pearl one preview encode per refresh, so use *Small* and a
  slower refresh for a big fleet.

The panel room page the Graphics input shows is in [`../pearl/`](../pearl/).

## Development

```bash
pip install boto3 "moto[server,dynamodb,s3]" pytest websockets
pytest tests/                                  # API, agent end to end, release mirror, live view
python3 scripts/dev_server.py                  # http://127.0.0.1:8000, password dev-password-123
python3 scripts/dev_server.py --fake-release some-disk.raw   # also offer it on Install images
```

The dev server runs the real Lambda code against moto (fake DynamoDB and
S3). The terminal relay and control sockets aren't emulated locally, so
the agent falls back to polling there. `tests/test_agent_e2e.py`
runs the real device agent against it and checks its overrides with the
image's own `signage-config --check`. `tests/test_stream_e2e.py` runs live
view end to end: `live.js` in Playwright's Chromium, a stand-in relay, and
the real `signage-stream` streaming ffmpeg's test pattern
(`SIGNAGE_STREAM_SOURCE=test`) instead of the screen. It needs GStreamer's
WebRTC with Python GI (`python3-gst-1.0 gir1.2-gst-plugins-bad-1.0
gstreamer1.0-nice gstreamer1.0-plugins-bad`), ffmpeg and Playwright for node,
and is skipped without them.

## The device side

`agent/signage-agent` (Python, standard library only) and
`agent/signage-agent.service` are built into the OS image. The agent runs as
root and:

1. Reads `[dashboard] url` and `enroll_token` from
   `/var/lib/signage/config.toml`, enrolls (`POST /device/enroll`, keyed by
   the wired MAC, so a reinstalled player keeps its settings), and keeps its
   device token in `/var/lib/signage/agent/identity.json`.
2. Checks in (`POST /device/checkin`) with its status and the results of
   commands it ran, and gets back settings, content and commands. It
   also opens the control socket (`?role=control` on the WebSocket URL the
   check-in returns, with the same `Authorization: Device` header), checks
   in at once on every `{"t":"wake"}`, pings every 5 minutes, treats 5½
   minutes without a reply as a dead connection, and reconnects on its own
   (straight away after the 2-hour limit, backing off to 2 minutes while
   the dashboard is unreachable). Each reconnect also checks in, which
   catches anything rung while it was away.
3. Writes dashboard settings to `/var/lib/signage/overrides.toml` (after
   `signage-config --check` on the merged config), runs
   `signage-config --reload`, and restarts the player when display settings
   changed.
4. Downloads OGraf packages (checking SHA-256), unpacks them to
   `/var/lib/signage/packages/<id>/<version>/`, then atomically writes
   `/var/lib/signage/content.json`. Unused versions are removed. Everything
   the player needs is local, so playback continues through network loss.
5. Runs commands: `reboot`, `restart-player`, `screenshot` (grim, uploaded
   straight to S3), `terminal` (a PTY over the WebSocket relay), `os-update`
   (`systemd-sysupdate update [version]`, then reboot), `resync`, `stream`
   (live view: runs `agent/signage-stream`, which captures, encodes and
   sends the screen over WebRTC and injects input through `/dev/uinput`;
   the agent relays its offer and the browser's answer over the WebSocket).

### content.json (what the player reads)

```jsonc
{
  "rev": "2ef57421b35e1421",        // changes whenever anything below changes
  "generation": 4,                  // increments on every write
  "written": 1795409430.8,
  "program": {"id": "b1961037e6", "name": "Main Stage"},   // null if none assigned
  "layers": [
    {
      "name": "Lower thirds",
      "layer": 20,                  // higher is in front
      "transition": {               // optional: how the layer goes between graphics
        "kind": "package",          // or sequence, overlap, crossfade ({duration_ms, entry})
        "package": "magfest-cube-menu", "version": "1.0.0",
        "path": "...", "url": "/packages/magfest-cube-menu/1.0.0/",
        "manifest": "magfest-cube-menu.ograf.json", "main": "cube-menu.mjs",
        "data": {"title": "Up Next"}
      },
      "items": [                    // play in order, then loop
        {
          "package": "magfest-lower-third",
          "version": "1.1.0",
          "path": "/var/lib/signage/packages/magfest-lower-third/1.1.0",
          "url": "/packages/magfest-lower-third/1.1.0/",   // as served by signage-web
          "manifest": "lower-third.ograf.json",            // relative to path/url
          "main": "lower-third.mjs",                       // the graphic's module, relative
          "duration": 15,           // seconds; 0 = stay until replaced
          "data": {"name": "Welcome"},                     // for the graphic's load/updateAction
          "label": "Welcome",       // optional
          "transition": {"kind": "crossfade", "duration_ms": 800},  // optional: into this graphic, over the layer's
          "days": [4, 5, 6],        // optional, 0 = Monday
          "start": "10:00",         // optional, local time of day
          "end": "22:00",           // optional
          "from": "2027-01-08T00:00",  // optional, local date and time
          "until": "2027-01-11T18:00"  // optional
        }
      ]
    }
  ],
  "packages": [{"id": "...", "version": "...", "sha256": "...", "size": 1234, "root": "lt/"}],
  "warnings": []                    // e.g. a program item whose package was deleted
}
```

An item is eligible when today is in `days` (or `days` is empty), the time
of day is within `start`–`end` (an `end` before `start` wraps past
midnight), and now is within `from`–`until`. A layer with no eligible items
shows nothing.

## Security notes

- One shared admin password; sessions are signed tokens valid for 12 hours.
  Anyone with it gets a root shell on every player, so make it long.
- Device tokens are random per device and stored hashed. Removing a device
  invalidates its token; it re-enrolls with the enroll token if it is still
  running.
- Saved WiFi passwords are kept in DynamoDB (encrypted at rest by AWS) and
  are only ever sent out inside a generated config.toml or a device's
  settings, never back to the dashboard's lists.
- Live view gives the same control as the terminal (anyone with the
  password can already get a root shell). Its video and input are encrypted
  end to end by WebRTC (DTLS-SRTP), and the device only accepts a session
  the dashboard created for it. TURN credentials are short-lived and are
  removed from the command history once the device has them.
- A BIOS supervisor password typed on a device page is stored only with
  its pending command (at most an hour, until the device fetches it) and
  then removed from the command record.
- Screenshots, packages and images are in a private bucket and reached
  through short-lived presigned URLs.
- Pearl passwords are kept like saved WiFi passwords: in DynamoDB, sent only
  to the Pearl's gateway, never back to the browser. Gateway tokens are
  random and stored hashed. A gateway only calls `/api/` and `/admin/` paths
  on the Pearls assigned to it (the dashboard and the gateway both check). Anyone with the admin password can make any
  Pearl API call through the API console, including factory reset.

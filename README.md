# nwn-director

Scripted camera capture for Neverwinter Nights: Enhanced Edition modules.

Give it a module and what to film. It runs the module on a local server, logs your game client
in as an invisible cameraman, and films each shot: one video per shot, 1080p at a steady 30 frames a second, with
the game's sound.

- **Walkthroughs** of whole areas, to cut into a trailer or a montage.
- **Spots**: a slow circle around one place (a point, or an object by tag), to see what is
  really there when triaging a bug report. Give it the area tag, position and facing from the
  report, and the circle starts looking where the player looked.
- **Events**: a spot where something happens a few seconds in: a script of the module, or a
  line of NWScript you give it (open a door, cast a spell, spawn a creature), so the clip shows
  what the engine really does.
- **Actors**: a character standing, walking and running up and down a small flat area, mounted or on foot, with
  the cloak, robe or armour parts you give it, filmed from a circling or side camera: to see how a part moves in
  the game. See [Actors](#actors).
- **Flights**: long camera moves from keyframes you give (where, how high, which way, how steep), flown smoothly
  over a minute or more: a crane rising over a ridge, a low glide over water, a dolly along a canyon. See
  [Flights](#flights).

Any shot can be filmed in a **look** (`--look`): golden hour, misty dawn, moonlit or storm. See [Looks](#looks).

Spots can also be taken as **stills** (`--stills N`): N pictures around the place and a contact
sheet, from a game client drawing on the CPU in a virtual display of its own. That needs no GPU
and leaves your desktop alone, so it can run on a server.

**GUI shots** (`director.py gui`) are pictures of the game's own interface (the old, non-NUI windows) in each
of their states, so a hak that replaces interface textures or fonts can be checked by comparing pictures instead
of by playing. See [GUI shots](#gui-shots).

## What it does

1. **Copies the module** (your `.mod` is never changed) with nwn-director's script `dir_load` as
   its OnModuleLoad (the module's own load script still runs) and as the spawn script of an
   invisible anchor creature in the first area to film. The anchor starts the director while the
   module loads, so it works even when a framework (like the Core Framework) takes over the
   module's events, or when the module's own load script stops partway.
2. **Plans a route through each area** from the module's own area files: every exit, every
   placed creature and every encounter spawn point, nearest first, starting from an exit.
3. **Runs the copy on a plain server** in Docker (no NWNX, no database), on `127.0.0.1` only.
4. **Starts your game client** from its own settings folder (made from yours, so your settings
   are never touched) and logs in with the character you give it. With VirtualGL installed, the
   client runs off screen, drawing on the GPU in a virtual display of its own, and your desktop is
   left alone ([Filming off screen](#filming-off-screen)); without it, on your desktop.
5. **Films each shot:** the camera follows an invisible walker (appearance 298,
   `Invisible_Human_Male`, base game). For a walkthrough it walks the route and the camera
   follows from behind at eye level; for a spot it stands at the place and the camera circles it
   once. The cameraman is
   invisible and ethereal (Greater Sanctuary), so nothing notices or attacks it. Before rolling,
   it steps into every encounter so the area's monsters and wildlife spawn. The time is
   set to 10:00 with clear weather, or to the shot's [look](#looks).
6. **Records** each shot with ffmpeg (`<area>.mp4` for a walkthrough, `<area>-<x>-<y>.mp4` or
   `<area>-<tag>.mp4` for a spot, with `-event` added for an event), then closes everything.

   With `--stills N`, the client runs in a virtual display of its own (Xvfb) at 960x540 and draws
   on the CPU, with no sound and with the settings that cost most on a CPU turned down or off
   (anti-aliasing, high-quality shaders and lighting, grass, shadows, screen effects). For each
   spot the camera turns through N angles; the server holds each one until the picture has
   turned and been saved (`<name>-00.png` ...), then turns to the next. Last comes a contact
   sheet of them all (`<name>-sheet.png`). On 48 cores, 12 stills take about 30 seconds after
   the area loads; on 4 busy cores, 8 stills of a town take about 3 minutes.
   A spot's camera is 9 m from a point 1 m over the spot, 68 degrees from straight down: its eye is about 4.4 m over
   the spot's ground and 8.3 m out. `--eye` and `--distance` put it elsewhere ([Camera height](#camera-height)).
   A flight's stills are taken along it, from its first key to its last ([Stills along a flight](#stills-along-a-flight)).
   Beside each still, `<name>-NN.camera.json` says where the client really had the camera
   ([The camera log](#the-camera-log)).

## Requirements

- **Linux.** To film off screen on the GPU: **[VirtualGL](https://virtualgl.org)** 3.x and
  **Xvfb** ([Filming off screen](#filming-off-screen)). Without VirtualGL (or with `--desktop`), an
  X11 desktop (recording uses `x11grab`), unlocked while it films; it keeps the desktop from idling
  into the lock screen while it runs (GNOME). For `--stills`, no desktop and no GPU: **Xvfb** and
  Mesa's software renderer (llvmpipe). For `--slow`: **libfaketime** (the `faketime` package).
- **NWN:EE** (Steam, GOG or Beamdog), and the module's haks and TLK in your user folder (or
  give their folders).
- **Docker**, to run the server (`ghcr.io/urothis/nwserver`, the community server image). The
  server checks your client's CD key online, so it needs internet access.
- **[neverwinter.nim](https://github.com/niv/neverwinter.nim)** tools on your `PATH`:
  `nwn_erf`, `nwn_gff`, `nwn_script_comp`.
- **ffmpeg**, **xdotool**, **xrandr** (on the desktop), and **pactl** (PipeWire or PulseAudio) for the sound on the
  GPU or the desktop (`--cpu --sound` needs no sound server).
  With an NVIDIA card, ffmpeg's `h264_nvenc` encoder is used; otherwise `libx264`.
- **Python 3.8+**.

The server image must match your client's version (`--image`).

## Quick start

```sh
# Which areas does the module have?
./director.py areas ~/modules/mymodule.mod

# Walkthroughs of three of them, 45 seconds each.
./director.py film ~/modules/mymodule.mod \
    --areas townsquare,forestroad,lakeshore \
    --character ~/.local/share/Neverwinter\ Nights/localvault/somechar.bic

# 20 seconds around a door (by tag) and around a point in another area.
./director.py film ~/modules/mymodule.mod \
    --spot townsquare@inn_door --spot lakeshore@120,87 --seconds 20 \
    --character ~/.local/share/Neverwinter\ Nights/localvault/somechar.bic

# A bug report's spot: area tag, position, and the way the player faced (degrees).
./director.py film ~/modules/mymodule.mod \
    --spot FortHope_FrH@213.99,60.32/150 --seconds 30 \
    --character ~/.local/share/Neverwinter\ Nights/localvault/somechar.bic

# The same spot as 8 stills (every 45 degrees) and a contact sheet, without the desktop or a GPU.
./director.py film ~/modules/mymodule.mod \
    --spot FortHope_FrH@213.99,60.32/150 --stills 8 \
    --character ~/.local/share/Neverwinter\ Nights/localvault/somechar.bic

# The inn door opening, and a fireball at a point, 3 seconds into each shot.
./director.py film ~/modules/mymodule.mod \
    --event 'townsquare@inn_door=AssignCommand(OBJECT_SELF, ActionOpenDoor(OBJECT_SELF));' \
    --event 'lakeshore@100,80=ApplyEffectAtLocation(DURATION_TYPE_INSTANT, EffectVisualEffect(VFX_FNF_FIREBALL), GetLocation(OBJECT_SELF));' \
    --seconds 15 --character ~/.local/share/Neverwinter\ Nights/localvault/somechar.bic
```

An event's code is NWScript statements (run as `void main() { ... }`, base game functions only)
or the name of a script the module has. `OBJECT_SELF` is the tagged object, or for a point the
invisible walker standing there. The code is compiled before anything starts, so a mistake stops
at once with the compiler's message.

An AREA is an area's resref or its tag (`director.py areas` lists both). The videos land in
`out/<date-time>/`. Any character works as the cameraman: it is never seen.

Options (`./director.py film --help` for all of them):

| Option | |
|---|---|
| `--character FILE` | the cameraman's character (`.bic`), required |
| `--areas A,B` | walkthroughs of these areas, in this order |
| `--spot AREA@X,Y` / `--spot AREA@TAG` | circle a point, or an object by tag (repeatable); add `/FACING` (degrees, 0 east, 90 north) to start the circle looking that way |
| `--event AREA@X,Y=CODE` / `--event AREA@TAG=CODE` | a spot where CODE runs 3 seconds in; with `--stills`, CODE runs first and the stills follow 3 seconds later (set the time or the weather, then take the still) (repeatable) |
| `--scene AREA@X,Y=CODE` / `--scene AREA@TAG=CODE` | a module's own cutscene as a player sees it: the cameraman, visible and with its interface and camera back, stands at the place and CODE runs on it at the roll; the module's scripts move the camera, for `--seconds` (repeatable) |
| `--flight FILE` | a [flight](#flights) from the keyframes in FILE (repeatable) |
| `--actor FILE` | an [actor](#actors): a character from the spec in FILE, standing, walking and running in a loop (repeatable) |
| `--cpu` | film in a virtual display of its own, drawing on the CPU at 960x540: no GPU or desktop, a few frames a second |
| `--lighting` | with `--cpu` or `--stills`: keep shaders, enhanced lighting and shadows on, to judge light and shadows (slower frames) |
| `--sound` | with `--cpu`: record the game's sound too, in step with the picture, with `--slow` as well ([Sound](#sound)) |
| `--fps N` | frames a second the videos are recorded at, constant (default 30) |
| `--master` | record losslessly (4:4:4, uncompressed sound), then make each video a ProRes 422 HQ `.mov`, to edit, and a high-quality `.mp4`, to watch, once every shot is recorded |
| `--stills N` | spots as N stills and a contact sheet instead of a video, drawn on the CPU in a virtual display; flights as N stills along the flight ([Stills along a flight](#stills-along-a-flight)) |
| `--objects [METRES]` | with `--stills`: beside each still, the placeables, creatures and doors in it (tag, resref, position, box in the picture) and a copy of the still with them numbered; those within METRES of the shot (default 60) ([Objects in a still](#objects-in-a-still)) |
| `--eye M[,M...]`, `--distance M[,M...]` | a spot's camera M metres over the spot's ground and M metres from it ([Camera height](#camera-height)); a list films each spot once per pair |
| `--pitch DEGREES` | a spot's camera tilt: 1 looks straight down, 89 is level and the most the game allows, so nothing higher than about 22° over the horizon shows; 9 m from the point it looks at, or `--distance` across the ground. Not with `--eye` ([Camera height](#camera-height)) |
| `--fov DEGREES` | the camera's view angle, top to bottom, for every shot: less zooms in (the game's is 45) ([Zoom](#zoom)) |
| `--clearance M` | how high over the ground a flight's camera keeps all the way, not only at its keys (default 1 m) ([Ground clearance](#ground-clearance)) |
| `--no-fog` | no fog in any shot (a look's too), and the far clip out to 1000 m |
| `--slow FACTOR` | run the game on a slowed clock (0.1: ten times slower) for a video whose every frame is drawn, played at game speed ([A slowed clock](#a-slowed-clock)) |
| `--time TIME,TIME` | film every shot at each of these times of day: `dawn`, `day`, `dusk`, `night` or an hour 0 to 23, in the area's own light ([Time of day](#time-of-day)) |
| `--look LOOK,LOOK` | film every shot once in each of these [looks](#looks) (`none`: as without one) |
| `--looks FILE` | another looks file instead of [looks.json](looks.json) |
| `--sky LOOK=ROW` | film LOOK under `skyboxes.2da` row ROW instead of its own sky (repeatable) |
| `--seconds N` | film each shot for at most N seconds (default 45) |
| `--desktop` | film on your desktop even when VirtualGL is there |
| `--vglrun PATH` | VirtualGL's `vglrun`, if it isn't found by itself ([Filming off screen](#filming-off-screen)) |
| `--run` | the walker runs instead of walking |
| `--out DIR` | where the videos go: a new or empty folder (one holding files, an earlier run's, is refused, so nothing is written over or mixed in) |
| `--game DIR` | your NWN:EE install, if it isn't found by itself |
| `--user-dir DIR` | your NWN user folder, if it isn't `~/.local/share/Neverwinter Nights` |
| `--hak-dir DIR`, `--tlk-dir DIR` | the module's haks and TLK, if they aren't in your user folder |
| `--client-dir DIR` | the cameraman client's own user folder, kept between runs (default: a fresh one each run, removed after) |
| `--local` | run the module on the client's own server instead of Docker: no Docker, CD key or character ([On a shared machine](#on-a-shared-machine)) |
| `--windows` | the game's Windows client under Wine instead of the Linux one ([The Windows client](#the-windows-client)) |
| `--cd-key FILE` | a CD key file for the client instead of your user folder's, removed from the client's folder after |
| `--lock-wait N` | seconds to wait for another game client on the machine to finish (default 3600; 0: fail at once) |
| `--time-limit N` | stop the run after N seconds, killing its client and display (default 7200; 0: none) |
| `--frozen-after N` | a client whose main thread has stood still for N seconds is frozen: it is stopped and the run started again, once (default 180; 0: never) ([A client that freezes](#a-client-that-freezes)) |
| `--port N` | the server's port on `127.0.0.1` (default 5121; change it if a server of yours already uses it) |
| `--image IMAGE` | the server image, to match your client's version |
| `--keep-server` | leave the server running afterwards (`docker logs nwn-director`) |
| `--script-log` | log every script the server runs, to find what a module's scripts are doing |

## The camera log

Each still has a `<name>-NN.camera.json` beside it: where the game client really had the camera when the still was
taken, for tools that place cameras to check themselves against. NWScript can set the camera but never read it, and the
client works out the eye itself (the pivot's height above the creature it follows, collision), so the numbers come from
two places: the **server** (the `STILL` line dir_load writes) and the **client's own memory**, read through
`/proc/PID/mem` while the still is grabbed (the client is nwn-director's child, so no extra rights are needed).

| Field | From | What |
|---|---|---|
| `still`, `shot`, `angle` | director.py | the still's file, its shot's name, and which of the N angles |
| `server.area`, `server.area_tag` | server | the area's resref and tag |
| `server.walker.position`, `.facing` | server | the invisible walker (`GetPosition`, `GetFacing`). The server puts a creature where its body fits, up to a metre from where it was asked to |
| `server.pivot` | server | a spot's pivot, the invisible placeable its camera follows: the spot, or, off the walkmesh (a cliff, a wall), the first walkable point on rings 1 to 5 m round it, every 30 degrees from east (dir_load's `Dir_Ground`), on the ground |
| `server.cameraman.position`, `.facing`, `.area` | server | the hidden cameraman, the player the client draws from. It stands at the shot, so anything the client draws round the player (keyholing was a hole cut in the ground beside the pivot) shows there |
| `server.asked` | server | the camera dir_load asked for: `direction` (degrees, 0 east, 90 north), `distance` (m), `pitch` (degrees from straight down) |
| `client.eye` | client | the eye, x y z in area metres, as drawn |
| `client.orientation` | client | the camera's rotation, a quaternion w x y z; the camera looks down its own −z |
| `client.fov`, `client.clip` | client | the view angle (degrees) and the near and far clip (m) |
| `client.follow.target` | client | the client's copy of what the camera follows (a spot's pivot, else the walker) |
| `client.follow.offset` | client | the pivot's offset from it (x y z, m): the camera height, 1.0 m up but in flights |
| `client.follow.distance`, `.yaw`, `.pitch` | client | the distance and angles the client is asked to keep; its yaw is the SetCameraFacing direction − 90 |
| `client.unread` | client | why the camera couldn't be read (instead of the rest): a Windows client, another client build, no area yet |
| `derived.looking`, `.looking_direction`, `.looking_pitch` | worked out | the way the camera looks, from `orientation` alone |
| `derived.pivot`, `.distance`, `.direction`, `.pitch` | worked out | the pivot (`target` + `offset`), and the eye's distance and angles to it |
| `derived.pulled_in` | worked out | `follow.distance` − `distance`: how far the client pulled the eye in (0 when nothing did) |
| `cameraman_distance` | worked out | how far the cameraman stands from the pivot (or, with none, the walker), in m; also in the run's log |
| `moved` | worked out | how far the eye moved while the still was grabbed (m; read before and after) |

The client's fields are read at offsets found in the Linux client's disassembly (8193.37, `CAMERA_LAYOUT` in
director.py, which says where each comes from). The camera's and its behaviour's types are checked first, so a client
build that keeps them elsewhere gives `client.unread`, never wrong numbers. The Windows client (`--windows`) isn't read.

## Objects in a still

With `--objects`, each still also gets `<name>-NN.objects.json`, the placeables, creatures and doors it shows, and
`<name>-NN.objects.png`, the still with a numbered box round each, so you can tell which placed object is which before
moving one:

```sh
./director.py film mymodule.mod --local --stills 4 --spot myarea@40,60 --objects
```

Before each still the server lists every placeable, creature and door within 60 m of the shot's pivot (`--objects
30`: 30 m), the nearest 300 in a dense area, leaving out nwn-director's own. director.py reads each one's model (from its appearance
row in `placeables.2da`, `appearance.2da` or `doortypes.2da`/`genericdoors.2da`, out of the game, the module's haks
and the module), turns and scales its points as the object is placed, and projects them through the client's camera
from [the camera log](#the-camera-log). The run's log says how many of those near it are in each still.

| Field | What |
|---|---|
| `n` | its number in the labelled picture: 1 is the nearest the eye |
| `type`, `tag`, `resref`, `name` | what it is |
| `position`, `facing` | where it stands (x y z, m) and the way it faces (degrees, 0 east) |
| `model`, `distance` | the model it is drawn with, and how far it is from the eye (m) |
| `box` | the picture's pixels round it: x0 y0 x1 y1, from the top left, cut at the picture's edges |
| `base`, `middle` | the pixels of its position (a tree's foot) and of half its height over it (`null` out of the picture) |
| `label` | where its number is drawn: at its base, else its middle, else at its box's edge toward where it stands off the picture |
| `partly` | it reaches past the picture's edge (or behind the eye) |
| `size` | `model`: the box is round the model's own vertices; `guessed`: a standard size, for a part-based creature (which has no single model) or a model that couldn't be read |

In a dense area (a forest of placeable trees) the far ones crowd the top of the picture: a smaller radius (`--objects
25`) keeps the labels readable.

The boxes don't know what hides what: an object behind another, a wall or a waterfall still gets its box, and boxes
overlap where objects do. The nearest is drawn last, on top. It needs the Linux client, whose camera is read
(`client.unread` in the camera log: no objects).

Checked on an area with five boulders placed round a spot: the four in front of the camera were numbered nearest
first, each box round its rock as drawn, the one hidden behind another boxed where it stood, and the one behind the
camera left out. In a forest of 615 placeable trees, `--objects 1000` logged exactly the 300 nearest; each near tree's
number sat at its foot (on a slope a little below, where the tree is placed in the ground).

## Camera height

`--eye` puts a spot's camera that many metres over the spot's ground, and `--distance` that many metres from the spot
across the ground, for stills and videos alike (events too). The camera looks at a point 1 m over the spot, as it
always does; from an eye lower than that, it looks level. Either alone keeps the other's default (4.4 and 8.3 m).
Each takes a list, paired in order (a single value goes with each of the other's), and each spot is filmed once per
pair, its name ending in the pair (`-eye1p7-d6`):

```sh
# Each spot from standing eye level and from 30 m up, in one run.
./director.py film mymodule.mod --local --stills 4 --spot myarea@40,60 --eye 1.7,30 --distance 6,20
```

The camera is at most 40 m from the point it looks at (the game's limit as nwn-director sets it), so `--eye 30
--distance 20` (35 m) is about as high as it goes. Its collision with the ground and walls stays on: on rough
ground, a camera near the ground may be pulled in a little (`derived.pulled_in` in [the camera log](#the-camera-log)).
Checked with the camera log: `--eye 1.7 --distance 6` put the eye 1.70 m over the spot's ground and 6.0 m out, and
`--eye 30 --distance 20` 30.0 m up and 20.0 m out.

`--pitch` sets the camera's tilt instead of its height: 1 looks straight down, 89 is level. The game's camera goes no
higher than level, so with its 45° view nothing more than about 22° over the horizon is in the picture (a low sun, not
a high one); values outside 1 to 89 are refused. The camera is 9 m from the point 1 m over the spot, or, with
`--distance`, that far from the spot across the ground (a list films each spot once per distance, its name ending in
`-p85-d6`). With `/FACING` on the spot and `--stills 1`, the still looks exactly that way, and with `--event` its
code runs first (the time, the weather), 3 seconds before the still:

```sh
# Rain at night first, then one still looking north-east, nearly level.
./director.py film mymodule.mod --local --stills 1 --pitch 85 \
    --event 'myarea@50,80/45=SetWeather(GetArea(OBJECT_SELF), WEATHER_RAIN); SetTime(22, 0, 0, 0);'
```

Checked with the camera log: that still's client camera looked at 45° and a pitch of 85.0, with the event logged
5 seconds before it.

## Zoom

`--fov DEGREES` sets the camera's view angle, top to bottom, for every shot, stills and videos alike: the game's is
45, so `--fov 20` shows a little under half as much each way, things far off drawn about 2.3 times as big, and `--fov
70` a wider view. NWScript can't set it, so nwn-director writes it into the game client's camera in its memory, as
[the camera log](#the-camera-log) reads it, and writes it again whenever the client sets its own back (each area
gets a new camera). The camera log's `client.fov` is the angle the still was drawn with. Only the Linux client:
`--windows` can't take it. It is one angle for the whole run, flights too: a flight's own zoom is its keys' `distance`.

```sh
# The far side of a lake, drawn large behind a camp at the near shore.
./director.py film mymodule.mod --local --stills 2 --flight camp.json --time night --fov 20
```

Checked with stills of the same flight key at the default and at `--fov 20`: the camera log read 45 and 20 with the
eye in the same place, and a tent 16 m away was drawn about 2.4 times as wide (2.35 expected).

## No fog

`--no-fog` films every shot with the area's fog off (its sun and moon fog amounts 0, and 0 again after a look sets
its own) and its far clip (the area's fog clip distance, 45 m unless the area sets it) out to 1000 m, so distant
ground is drawn as ground rather than fading into the fog colour, which can look like water. Checked in a forest
under the `misty-dawn` look: the white fog and the far clip were gone, and from 30 m up the ground reached the edges
of the picture where it had stopped at the sky.

## A slowed clock

A client drawing on the CPU (`--cpu`) draws about 5 frames a second, too few to judge moving textures, water or
particles. `--slow FACTOR` runs the game on a clock slowed to FACTOR of real time (`--slow 0.1`: ten times slower)
and records it so that the video plays at game speed: with every frame the client draws a new step of the game, 10
times as many frames to a game second.

```sh
./director.py film mymodule.mod --local --cpu --slow 0.1 --spot myarea@40,60 --seconds 10
```

- **How:** the game client has no setting for its clock's speed, so its process runs under
  [libfaketime](https://github.com/wolfcw/libfaketime), whose clocks run at FACTOR of real time. With `--local` the
  module's server is in the same process, on the same clock, so scripts, the camera's moves, creatures, emitters
  and shaders' time (`worldtimerTimeOfDay`) all slow together. Without `--local` the server, on real time, would run
  ahead of the client: `--slow` needs `--local`.
- **The recording** grabs the screen `--fps × FACTOR` times a real second and gives each grab 1/`--fps` of a second
  in the video: a 10 s shot at `--slow 0.1` takes about 100 s to film and gives a 10 s video. With `--sound` the
  video has the game's sound in game time, at its own pitch ([Sound](#sound)); without it, none.
- **The client's frame limiter is off** (it counts in game time: `--cpu`'s 10 frames a second were one a real second
  at `--slow 0.1`), and texture animations are on (`--cpu` turns them off).
- **Measured** at `--slow 0.1` with `--cpu`, an 8 s circle round a spot: 211 of 248 frames new, against 55 of 259
  without; filming took about 10 times as long, and the client used all the cores it could.
- **A heavier scene** draws fewer frames: a waterfall flown past at `--slow 0.1` had a new frame every 2 or 3 in
  the video (without `--slow`, `--cpu` showed it still: no texture animations). A smaller FACTOR gives more.
- libfaketime is found as `$NWN_DIRECTOR_FAKETIME`, else the `faketime` package's `libfaketimeMT.so.1` (or
  `libfaketime.so.1`) in the usual library folders.

## Sound

Films on the GPU ([Filming off screen](#filming-off-screen)) and on the desktop always have the game's sound. A film
drawn on the CPU (`--cpu`) has none unless `--sound` is given:

```sh
./director.py film mymodule.mod --local --cpu --sound --spot myarea@40,60 --seconds 20
```

- **How:** the client's sound library (OpenAL Soft) has a writer that, instead of playing, writes what it mixes to a
  wave file at the pace of the client's clock. nwn-director points the client at that writer (`ALSOFT_DRIVERS=wave`
  and a config file of its own: 48 kHz, stereo, 16-bit), so no sound server is needed and nothing plays out loud.
  The file lives in the run's work folder and is removed with it (about 11 MB a minute).
- **In step:** when a shot's first frame is grabbed (ffmpeg's `showinfo` reports it as it happens), nwn-director
  notes how much sound the file holds; after the shot, the sound from there on is put into the video, as long as the
  video. Measured with a lightning strike every 3 s (flash against crack, `--cpu`, 48 cores): the crack within
  0.15 s of the first frame showing the bolt, early or late, never steadily one way; at that frame rate the client
  draws a new frame every 0.15 to 0.2 s.
- **With `--slow`:** the writer runs on the client's slowed clock, so the file holds game-time sound at its own pitch:
  a 16 s shot at `--slow 0.25` filmed in about 64 s gives 16 s of sound, the strikes 3 s apart, nothing stretched or
  pitched down. It lines up with the video as above (within 0.17 s of game time, measured the same way).
- **Loudness** is the game's, at full volume: about -21 dB on average, peaks about -5 dB, in a dungeon with torches,
  small waterfalls and music.
- `--sound` takes the Linux client (the sound file is the Linux OpenAL Soft's), and is for videos: stills have no sound.
  On the GPU or the desktop it changes nothing.

## Time of day

`--time dawn,dusk` films every shot once at each time, in the area's own light and sky: a cover at sunrise, or the
same place by day and by night. Shots are named with their time (`<name>-dawn`) when there are several.

- **The hours are the module's own**: dawn and dusk are its dawn and dusk hours, day is 10:00 (if that is day there),
  night the middle of the night. An hour (`--time 7`) is that hour, on the hour.
- **The area must cycle day and night** (its "day/night cycle" set). One that is always day or always night keeps its
  light; the run says so. A [look](#looks) keeps its own time, as does a flight with a `nightfall`.
- **Dawn**: the client shows the dawn sky only as the clock runs into dawn, so the cameraman enters at dawn and the
  clock goes back two seconds as the camera rolls (as the `misty-dawn` look does). Dawn's light is dim, close to
  night's; dusk's sky is pink.
- Only the clock changes (`SetTime`): no light, fog or sky of nwn-director's own. For those, use a look.

## Looks

A look is a time of day, a sky, light and weather for a shot, set before the camera rolls and undone after the cut.
[looks.json](looks.json) has four:

| Look | Time | Sky (`skyboxes.2da`) | What else |
|---|---|---|---|
| `golden-hour` | dusk | 1, Grass_Clear (its dusk) | warm light, orange fog fading in over 8 s, every tile's two main lights pale orange |
| `misty-dawn` | dawn | 3, Desert_Clear (its dawn) | pale grey fog, thick; stock mist placeables over water and fog in hollows near the shot |
| `moonlit` | night | 3, Desert_Clear (its starry night) | dark blue light and fog, tile lights pale dark blue, a blue light 16 m over the spot (on the walker for a walk) as the moon |
| `storm` | day | 2, Grass_Storm | rain, wind, grey fog that darkens over the take, lightning behind the camera every 4 to 9 seconds |

```sh
# A spot as stills in each look, and once as it is.
./director.py film ~/modules/mymodule.mod --spot lakeshore@120,87 --stills 4 \
    --look none,golden-hour,misty-dawn,moonlit,storm \
    --character ~/.local/share/Neverwinter\ Nights/localvault/somechar.bic
```

How it works:

- **A copy of the area per look.** No script can set an area's sun and moon colours, so the module's copy gets one
  more copy of each area for each look it is filmed in (`dir_lk0`, `dir_lk1`, ...), with the look's light in both the
  sun's and the moon's colours, cycling day and night. The time then picks the sky's dawn, day, dusk or night
  picture, and the light stays the look's. The shot is filmed there; its name ends in the look (`<name>-storm`).
- **Script calls** (all in the base game's `nwscript.nss`): `SetTime`, `SetSkyBox`, `SetFogColor`, `SetFogAmount`,
  `SetTileMainLightColor` with `RecomputeStaticLighting`, `SetWeather`, `SetAreaWind`, and effects. Dawn and dusk are
  the module's own hours.
- **Temporary placeables** (mist, fog, the moon's light) are made as the walker is: the stock invisible object
  (`plc_invisobj`) with a `placeables.2da` appearance, tagged `DIR_TMP`. They, the lightning and the weather go after
  the cut.
- **The time is set first**, before anything of the shot is scheduled: `SetTime` runs every delayed command at once.
  It only goes forward, so an earlier hour is the next day's.
- **The cameraman enters the area after the time is set:** a jump of the clock doesn't switch the day and night of the
  area a player is in, nor its sky. Dusk and night show on entering; the dawn sky shows only as the clock runs into
  dawn, so a dawn look sets the clock back to two seconds before dawn as the camera rolls.
- **Fog amount has no fade** in the game: a look sets it before the roll, and fades only the colour.

The looks are data: a look in another file (`--looks FILE`) has these keys, all but `light` optional. Constants are
numbers or their names in `nwscript.nss`.

| Key | |
|---|---|
| `name` | what it is called |
| `light` | the area copy's light: `ambient`, `diffuse` and `fog` colours (`#rrggbb`), `fogAmount`, `shadows`, `fogClip` (the view distance) |
| `time` | `dawn`, `day`, `dusk`, `night`, or an hour |
| `sky` | a `skyboxes.2da` row (`--sky` changes it for a run) |
| `fog` | `color`, `amount` and `fade` (seconds) set by script before the roll |
| `takeFog` | a fog colour to fade to over the take |
| `tileLight` | a `lightcolor.2da` row for every tile's two main lights |
| `weather` | `WEATHER_RAIN`, `WEATHER_SNOW` or `WEATHER_CLEAR` (the default) |
| `wind` | `direction` `[x, y, z]`, `magnitude`, `yaw`, `pitch` (`SetAreaWind`) |
| `mist` | `placeables.2da` rows to place over `water` and in `hollow`s, at most `max`, within `range` m of the spot (a walk: its start); one `hollow` at the spot if there are neither |
| `moon` | a light effect (`VFX_DUR_LIGHT_*`), `height` m over the spot |
| `lightning` | an `effect`, `every` `[min, max]` seconds, `distance` `[min, max]` m behind the camera |

**Skies for now:** the stock rows that come nearest. A module with skies of its own (more rows in its
`skyboxes.2da`) names them with `--sky LOOK=ROW` or in its own looks file.

**Limits:** the looks are made for outdoor areas; in one underground there is no sky to see. Lightning strikes behind
the camera, so its flash and thunder are seen and heard but not its bolt. Mist goes where the area's walkmesh says
water or a hollow is, so water that isn't walkmesh (a picture of water on the ground) gets none.

## Flights

A flight is a camera move planned as keyframes, in a JSON file given with `--flight` (one file a flight):

```json
{
  "area": "lakevale",
  "name": "vale-at-dusk",
  "pivot": 3,
  "ease": 4,
  "nightfall": 46,
  "keys": [
    {"t": 0,  "at": [84, 34], "height": 4,  "pitch": 80, "lookAt": [86, 80]},
    {"t": 22, "at": [80, 44], "height": 22, "pitch": 46, "lookAt": [88, 78]},
    {"t": 48, "at": [69, 48], "height": 14, "pitch": 58, "lookAt": [58, 64]},
    {"t": 80, "at": [64, 55], "height": 5,  "pitch": 78, "lookAt": [53, 63]}
  ]
}
```

| Key | |
|---|---|
| `area` | the area's resref or tag |
| `name` | the clip's name (`<area>-flight`) |
| `keys` | at least two keyframes, `t` seconds from the start (the first at 0), rising |
| a key's `at` | `[x, y]`, metres: where the camera's carrier is (it walks there, so it must be walkable ground) |
| a key's `height` or `distance` | how high the camera is over the ground under the carrier, or how far it is from the point it looks at (1 to 40 m) |
| a key's `pitch` | 1 looks straight down, 89 is level |
| a key's `heading` or `lookAt` | the way the camera looks (degrees, 0 east, 90 north), or a point `[x, y]` to look at; neither: the way the carrier goes |
| a key's `pivot` | the pivot (below) from this key on; a key whose pivot differs from the one before makes a crane between them |
| `pivot` | how high over the carrier the point the camera turns about is, metres (2): a raised pivot makes an aerial |
| `ease` | seconds over which the move starts from rest and comes to rest (3) |
| `step` | seconds a leg of the carrier's path lasts (1) |
| `ramp` | seconds over which each camera move starts, in rising speeds (2; 0: at full speed) |
| `nightfall` | seconds into the flight when night falls (the clock is set so; only without a look) |
| `looks` | looks to film this flight in, in place of `--look` |

The camera's height is `pivot + distance × cos(pitch)`. The clip lasts the last key's `t`, whatever `--seconds` says.

How it flies, and why (measured off screen on a GTX 1050 with 4 cores, by the image's motion frame to frame):

- **The camera follows an invisible carrier**, a creature that walks the keys' points on a smooth curve through them,
  in legs of `step` seconds, each at its own pace: the creature's movement is drawn smoothly by the client. Its speed
  in each stretch between keys is steady, changes of speed at the keys are blended over 4 seconds, and the start and
  end are eased. It runs at `creaturespeed.2da`'s fastest row (11 m/s) and is slowed or sped up by movement speed
  effects, so a flight can go from about 0.11 to 21 m/s (slower stretches wait). The game caps those effects at 0.125
  and 1.5 times (`ruleset.2da`), so the module copy carries its own `ruleset.2da` with the caps lifted. It is immortal rather than plot: a
  plot creature ignores movement speed decreases (a 50% and an 80% decrease changed nothing).
- **Every leg runs** (11 m/s, -99 to +99%): a carrier late for a leg is still on the one before, and with walking and
  running legs a pace worked out for one mode was applied to a move in the other.
- **Each leg's pace is worked out when the leg is due**, from where the carrier really is to where it should be at
  the leg's end, so a carrier that lost time (a detour round a placeable, a slope) catches up. Paced in advance
  instead, a 91 s flight's carrier ended 28 s behind, 19 m short of its last key; paced as it goes, it ended on it. A
  carrier already past the leg's end is early and is paced to reach the next leg's end on time: paced by its distance back to that end, a 56 s flight
  at about 1 m/s ran on faster and faster and reached its last key at 15 s.
- **The camera turns, tilts and zooms by itself between keys**: one `SetCameraFacing` per key, at the transition speed
  that gets it to the next key's direction, distance and pitch on time. A transition turns at a steady
  0.23 × n<sup>1.5</sup> degrees a second (n 2: 0.65, n 5: 2.6, n 20: about 16), tilts at about 0.2 × n degrees a second
  and moves in or out at about 2 × (n / 20)<sup>0.63</sup> metres a second (roughly measured); the fastest need sets n,
  and the rest arrive early. A shot that set the camera again every second, as walkthroughs and spots do, moved in
  pulses, one a second.
- **A move starts in steps, and stops at once.** A transition starts at its full speed, which showed as a small lurch
  at each key. So each move starts with three transitions to the same target at rising speeds over its first `ramp`
  seconds (the motion charts show the start spread over about 2 s instead of a step), and its full speed makes up the
  time. The speeds are whole numbers, so a slow move (n 2 or less) can't ramp, and each step is still a small change.
  A move that arrives before the next key stops there at once: plan keys so that turns, tilts and zooms run until the
  next key (similar changes key to key, no sudden big turns), and keep the heading steady where nothing needs to turn.
- **The pivot is set before the camera rolls**: `SetCameraHeight` doesn't ease, it jumps.
- **A crane is set every frame.** Between two keys whose pivots differ, the camera's direction, distance, pitch and
  pivot are all set 60 times a second, eased in and out, with no engine transition, as Gestalt's cutscene library
  does (`GestaltCameraCraneSmooth`). Every frame is scheduled as the flight starts (scheduled a second at a time,
  each second's frames came late by however late that second's batch ran, a step at each), and a flight can have at
  most 120 s of crane, which a script run's instructions allow with room to spare (a 120 s crane was filmed to the
  end). Set every 0.1 s, the pivot's jumps showed as a judder (1.2 to 1.6 pixels of
  vertical jitter a frame at 640x360, against 0.1 standing still); left to engine transitions, the tilt and zoom
  arrived seconds before the pivot and stopped dead, a visible jump. Set every frame, the worst frame-to-frame jump
  over a 12 s crane to a close-up was 0.6 pixels.
- **Not used:** a visual transform (`SetObjectVisualTransform`) moves what is drawn, not the creature, and the camera
  stays where the creature is: a glide or a rise of the carrier by visual transform left the picture still.
- **The camera passes through what is in its way** (collision is off for flights, so it doesn't jump when ground comes
  between it and the carrier): plan the keys clear of trees, rocks and walls, with the carrier on walkable ground. A
  carrier that meets a placeable walks round it.

### Ground clearance

Between keys a flight's camera goes where the carrier and the engine's camera moves take it, and with collision off
(so it doesn't jump) a low pass could go through a crest between two keys. So nwn-director reads the area's ground
from its tiles' walkmeshes (the module's haks and the game's, every face: water and cliffs too) and follows the eye
along the whole flight, every 0.025 s, both as the engine's transitions move it (the video) and as the keys' cameras
eased (the stills). Where the eye would come within `--clearance` metres (default 1) of the ground under it, the
pivot is raised frame by frame, so the picture rises without tilting: the lift rises over 2 s before the crest and
settles over 2 s after it, and crests within 4 s of each other make one lift rather than a bob between them. Each
lift is in the run's log (when, how much, how far the eye was too low and where), in `<shot>.lifts.json` beside the
video or stills, and in each still's [camera log](#the-camera-log) (`lifted`, and `server.asked.lift`, the still's
own). Lifts and cranes are set frame by frame and share the 120 s limit. Only the ground is checked, not placeables
(rocks, trees): plan keys clear of those.

The walkmesh heights were checked against a Landscaper area's own height grid (half of 400 points within 0.002 m,
nine in ten within 0.15 m), and the tiles' turns against two of the game's modules (heights either side of a tile
edge matched to 0.03 m, against 0.7 m turned the other way).

Checked on a 78 s low pass over a dune desert, its keys 0.6 to 2 m over the pivot: the planner lifted it three
times (0.45, 1.99 and 1.40 m; at 38.7 s the eye would have been about 1 m under a crest), and a frame of every second
of the video showed the camera over the sand throughout, with no step where a lift began or ended.

### Stills along a flight

`--stills N` with `--flight` takes N stills along each flight, evenly in time from its first key to its last, and a
contact sheet, instead of flying it: the carrier jumps to where the flight has it at each still, and the camera to
the keys' camera there (between two keys, eased from one's direction, distance, pitch and pivot to the other's, as
a crane is: close to where the flown camera is then). The stills are as other stills (drawn on the CPU, with
[the camera log](#the-camera-log)); `server.asked` is the camera at that still.

## Actors

An actor is a character filmed while it stands, walks and runs, to see how a part of it moves in the game: a cloak
or a pack on a rider, a robe's panel over the saddle. Its spec is a JSON file given with `--actor` (one file an actor):

```json
{"name": "rider", "appearance": 6, "phenotype": 3, "tail": 16, "cloak": 200,
 "moves": ["stand", "walk", "stand", "run"], "camera": "side", "seconds": 40}
```

| Key | |
|---|---|
| `name` | the clip's name (`<area>-<name>`; the spec file's name) |
| `creature` | a character (`.bic`) or creature blueprint (`.utc`, or nwn_gff's `.utc.json`) to start from, relative to the spec; none: the base game's commoner (`nw_commale`) |
| `appearance`, `gender`, `phenotype`, `head` | `appearance.2da`, `gender.2da` and `phenotype.2da` rows and the head's number (3 and 5 are mounted phenotypes) |
| `body` | body parts by name, as the toolset names them or as the models do: `{"torso": 2, "shinl": 3}` |
| `armour` | an armour's parts by the same names, `robe` among them: `{"torso": 5, "lshoul": 3}`; the armour the creature wears, or one made for it |
| `robe`, `cloak` | a `parts_robe.2da` row worn over the armour; a cloak of `cloakmodel.2da` row N (0: none) |
| `tail`, `wings` | `tailmodel.2da` and `wingmodel.2da` rows: a horse is a tail under a mounted phenotype |
| `moves` | what it does, in a loop: `stand` (3 s), `walk` and `run` (up and down its path), `mount` and `dismount` (`stand`, `walk`, `stand`, `run`) |
| `mounted` | the phenotype and tail `mount` sets: `{"phenotype": 3, "tail": 16}`; `dismount` sets phenotype 0 and no tail |
| `camera` | `circle` round the actor once over the clip, `side`: follows it from the side of its path, `fixed`: watches the middle of its path from the side (`circle`) |
| `distance`, `pitch` | the camera's distance (6 m) and pitch (75: 1 looks straight down, 89 is level) |
| `length` | its path, metres (12) |
| `seconds` | the clip's length (`--seconds`) |
| `area` | `AREA@X,Y/FACING`: where its path starts in an area of the module, and the way it runs (degrees, 0 east, 90 north); none: a flat area of its own |

Without `area`, nwn-director adds an area of its own to the module's copy, `dir_flat`: 4 by 4 tiles of plain grass of
the base game's Rural tileset, lit by day, with nothing in it; the path runs west to east across its middle. The
module's haks are loaded, so the actor wears what they have. The armour proficiencies are given to the actor, so the
game takes no armour off it, and the items are worn whole, as a creature placed in an area wears them.

The client draws the actor as players see it, the engine posing every part: compare its clip with a renderer's
picture of the same character. With `--cpu` (and `--local`), a run needs neither a GPU nor a desktop nor a CD key,
at the few frames a second the CPU manages: enough to see where a part goes, not how smooth it is.

```sh
./director.py film mymodule.mod --local --cpu --actor rider.json --out out/rider
```

## GUI shots

The old interface is drawn by the client alone, from the interface textures and fonts it finds (the base game's,
or a hak's that replaces them), so only a real client can show it. `director.py gui` makes a small module of its
own (two rooms of base game interior tiles, no scripts but nwn-director's `dir_gui`) that loads the haks you give
it, starts it on a local server, and logs your client in, drawing on the CPU in a virtual display (Xvfb and
llvmpipe, as for `--stills`). Then it works through a shot list, [gui_shots.json](gui_shots.json):

- **Staging from the server.** Each shot can run NWScript on the player first (`dir_gui` reads it from a small
  campaign database and runs it with `ExecuteScriptChunk`): open a store, a chest, a conversation, the death
  panel, rest, give gold and items, add henchmen to the party bar, jump to the other room for a loading screen.
- **Opening windows from the client** with the game's default keys (`i`, `c`, `b`, `j`, `m`, `p`, Escape) and
  mouse clicks, moves (hover), presses (held down, released elsewhere) and scrolls, through xdotool.
- **Capturing** once the picture has held still (it polls the screen; no fixed waits), or a series while a bar
  fills (resting), or the loading screen while it lasts.

```sh
# The base game's interface, at UI scale 1 and 1.5.
./director.py gui --character ~/.local/share/Neverwinter\ Nights/localvault/somechar.bic --out out/base

# The same with a hak that replaces interface textures (in your hak folder), then what changed.
./director.py gui mytheme --character ~/.local/share/Neverwinter\ Nights/localvault/somechar.bic --out out/theme
./director.py gui-compare out/base out/theme

# A module's haks and TLK (the module itself isn't run).
./director.py gui ~/modules/mymodule.mod --character ~/.local/share/Neverwinter\ Nights/localvault/somechar.bic
```

Out come, per UI scale (`scale-1/`, `scale-1.5/`): `<window>-<state>.png` for each picture, `sheet.png` (all
of them, named), `manifest.json` (each shot: its pictures, what was staged, and anything that failed: a window
that didn't open, a picture that never held still), and `client.log`; and a `manifest.json` over both.
`gui-compare A B` writes, for every picture the two runs share, a score (the share of pixels that changed and the
mean difference) into `report.json`, most changed first, and for each changed one a side-by-side
(`A | B | difference`), so a reviewer only looks at what changed. Pictures only one run has are listed too.

| Option | |
|---|---|
| `SOURCE` | a module (`.mod`) whose haks and TLK to load, or haks (names in the hak folder), comma-separated, first wins |
| `--character FILE` | the character to log in with (`.bic`), required: a spellcaster fills the spellbook |
| `--scale 1,1.5` | UI scales to run at; the screen is 1280x720 at 1, and as much bigger at other scales |
| `--shots FILE` | another shot list |
| `--only A,B` | only these windows of the shot list |
| `--haks`, `--module`, `--tlk` | the same as SOURCE, as options; `--tlk` a custom TLK |
| `--out DIR`, `--game DIR`, `--user-dir DIR`, `--hak-dir DIR`, `--tlk-dir DIR`, `--port N`, `--image IMAGE` | as for `film` |
| `--client-dir DIR` | the GUI client's own user folder, kept between runs (default: a fresh one each run) |
| `--cd-key FILE`, `--lock-wait N`, `--time-limit N`, `--frozen-after N` | as for `film` |

**Deterministic:** the client's settings are written afresh before every run (no key bindings or window layout
of yours: its folder is its own, and `nwnplayer.ini` and `settings.tml` are deleted first), so every window opens
where the game puts it by default. The room the windows are photographed in has no light (no ambient, sun or
tile lights, black fog), so they are drawn over a dark, still floor: the world moves a fraction of a pixel between
runs (the conversation camera, a camera easing in), which would otherwise show up as change all over the picture.
The time is noon, the camera is fixed looking down, the interface's mouse-over and floating feedback is off, and
each in-game shot starts from the same place with the shot's objects (tagged `DIR_TMP`, their own scripts
cleared, so a chest holds only what the shot put in it) and henchmen removed. Two runs of the same haks differ in
under 0.1% of the pixels of any in-game picture. Positions in the shot list are logical pixels at UI scale 1
from an anchor (centre, an edge or a corner), which is how the game lays out its windows, so the same list works
at every scale.

**What it captures** (the shipped list: 23 windows, about 80 pictures per scale): the main menu (normal, hover,
pressed), the module list, saved games, the multiplayer menu, the options screen; the character list (hover, its
server and player tabs, a record tab, the pregenerated characters); every page of character creation (gender,
race, portrait, class with a hover and a scrolled list, alignment, abilities, packages, skills, feats, appearance
and its colour palette, name and voice); in game the HUD (chat, quickbar and mode buttons hovered, a party of
three, typing in the chat bar, a level-up waiting), inventory (hovered item, second bag tab), an item's examine window, character
record (hover, scroll, skills, feats), spellbook (hover, select, collapse), journal, map, player list, options
(hover, pressed, game options, resolution, keys), radial menu (hover), store, container, conversation (hovered
reply), the rest bar at four fills, the death panel and the loading screen.

**Limits:**

- **Fixed pixel positions.** Clicks follow the game's default layout; a hak that moves or resizes windows (a
  different `.gui` layout, not just textures) can make a click miss. The manifest then says which step didn't
  change the screen.
- **Not reachable without a person or another server:** the server browser's lists (they come from the master
  server), the level-up wizard (`GUI_PANEL_LEVELUP` can't be opened from a script, and the level-up button sits
  in a layout that changes with the character), barter (needs a second player), dungeon master windows, and
  anything that needs a keyboard binding the player changed.
- **The loading screen** is caught at whatever fills the load allows (two or three, with the big second room), and the
  tip under it is chosen at random by the game, so it differs between runs.
- **Pre-game screens** with an animated background (the module list, saved games) are saved once they hold
  still to a looser measure; the background is caught at a different moment each run, so `gui-compare` scores
  them as changed even when the window isn't. Their side-by-side shows which it is.
- **Comparing is slowish:** about a minute for two runs of both scales (the scoring is plain Python).
- **A connected client can't be restarted at once:** the server holds a killed client's CD key for minutes. So
  the character-list shots run in one client that then goes into the game, and it leaves the server (booted by
  the server) before it is stopped.
- **Your CD key is busy while it runs**, as for filming.

**How long:** on a busy 4-core desktop, about 5 minutes per UI scale (79 pictures; 11 minutes for 1 and 1.5),
most of it the client drawing on the CPU and each picture holding still for a second before it is saved.

## A client you drive

`director.py client` logs a real client in to a local server and leaves it running, for you (or a script) to work:
run NWScript on the player, look at the screen, click, type, and read the NUI events the server got. It draws on the
CPU in a virtual display of its own, as stills do.

```sh
# A plain room on the client's own server: no Docker, CD key or character. Returns once the player is in.
./director.py client start --local --scale 1.5

./director.py client run --file window.nss        # open a window (or give the NWScript itself)
./director.py client shot /tmp/a.png              # look where its button is
./director.py client click 960 540                # that pixel
./director.py client events --wait 5              # {"window": "demo", "type": "click", "element": "ok", ...}
./director.py client stop                         # the client, its server and what they left
```

What `start` runs:

| | |
|---|---|
| `client start` | a plain room |
| `client start MODULE.mod` | a copy of that module (haks and TLK from `--hak-dir`, `--tlk-dir`) |
| `client start --checkout DIR` | an nwn-module checkout's film server: the module's own scripts with NWNX and a test database, built and started by its `film/run.sh` (`--build` after script changes). It takes that script's settings from the environment (`LAYONARA_HAK_DIR`, `LAYONARA_TLK`, `NWN_GFF_DIR`, `NWN_AREAS_DIR`, `FILM_AREAS`...); use a checkout of your own, as it has one film server |

Except with `--local`, the server is in Docker and the client needs a CD key (`--cd-key`) and, for a module, a
`--character`. One client at a time can use a key.

| Command | |
|---|---|
| `run 'CODE'`, `run --file F` | run NWScript on the player (`OBJECT_SELF`) and print what the server logged meanwhile (`WriteTimestampedLogEntry`, `PrintString`). Statements, with `nw_inc_nui` included, or a whole script with its own `void main()`. Only the base game's includes are there: run a module's own code with `ExecuteScript`. Code that doesn't compile fails with the compiler's message |
| `shot FILE.png [--crop WxH+X+Y]` | save the screen. Its pixels are the ones `click` takes, at any UI scale |
| `click X Y [--button right] [--double] [--hold S]`, `move X Y`, `scroll X Y NOTCHES` | the mouse |
| `type TEXT`, `key KEY...` | the keyboard: click a text box first. Keys by their X names (`Return`, `Escape`, `ctrl+a`) |
| `events [--wait S] [--all]` | the NUI events since the last look, a JSON line each: `window`, `token`, `type`, `element`, `index`, `payload`, and for a watched bind its new `value`. `--wait` fails if none comes |
| `status`, `stop` | the sessions; stop one |

`start` also takes `--size WxH` (1280x720 times the scale), `--set SECTION/KEY=VALUE` for any other setting of the
client's `settings.tml`, and `film`'s `--game`, `--port`, `--image`, `--lock-wait`, `--time-limit` and `--frozen-after`.

- **A keeper process** holds the machine's client slot, the server, the display and the client, and removes them all when
  stopped, at `--time-limit` (2 hours) or when the client dies. A session left behind blocks other runs until then:
  `client stop` when done. With several sessions (`NWN_DIRECTOR_SLOTS`), every command takes `--slot`.
- **`--foreground`** keeps `start` running until the session ends, for a job queue that counts a job as over when its
  command returns: `queue ./director.py client start --foreground ... &`. The other commands wait until the player is in.
- **The out folder** (`out/client-<date-time>`) has `session.log`, the server's log (`server.log`), and the client's.
- **A click can get lost** when the client draws no frame while the button is down (a busy machine; seen in 1 of 3
  double clicks at a load of 10). Read the event back with `events --wait`, and click again if none came, or give a
  longer `--hold`.
- **The module's own NUI handler** still runs: nwn-director's sets itself in front of it and passes every event on.
- **A client that freezes** before the player is in is started again, once. Later, the session ends and the next command
  says why: what you had done in it can't be done again for you.

## Filming off screen

When VirtualGL is there, `film` runs the client in a virtual display of its own (Xvfb, 1920x1080) under VirtualGL's
`vglrun`, which sends its OpenGL to the GPU through EGL (no X server on the card) and copies each frame back into the
virtual display, where ffmpeg records it. Nothing appears on your screen, and your desktop can be locked or in use.
Unlike `--stills`, nothing is turned down: the film settings (high-quality shaders and lighting, grass, shadows,
anti-aliasing) and your screen effects stay on, capped at 60 frames a second. The game's sound goes into a sink of
nwn-director's own (a PipeWire or PulseAudio null sink, removed afterwards, your default output untouched), so it is
recorded but never plays out of your speakers.

VirtualGL needs no root. Either install its package, or unpack its `.deb` into your home, where nwn-director looks
for it:

```sh
# The .deb from https://github.com/VirtualGL/virtualgl/releases (3.1.5 here).
dpkg -x virtualgl_3.1.5_amd64.deb ~/.local/opt/virtualgl
```

It is found as `--vglrun PATH`, else `$NWN_DIRECTOR_VGLRUN`, else `vglrun` on your `PATH`, in `/opt/VirtualGL/bin`
or in `~/.local/opt/virtualgl/opt/VirtualGL/bin`. From an unpacked package, nwn-director tells `vglrun` where its
libraries are. It draws on the first GPU EGL finds; `VGL_DISPLAY=/dev/dri/card1` picks another. Your user needs
access to the card (`/dev/dri/card*`): the logged-in desktop user has it, otherwise the `video` group.

Checked on a GTX 1050 (2 GB, driver 580) with 4 CPU cores, at 1920x1080 with the film settings: a walk over a keep's
torch-lit rooftop drew 40 to 60 frames a second, and a foggy swamp 30 to 45 while the server and another build shared
the CPU. The GPU was about a quarter busy, so the CPU sets the pace. Nothing appeared on the desktop.

The clip is recorded at a steady 30 frames a second (`--fps`), the client still allowed 60: a frame that came late is
shown twice. Recorded at 60 from a client drawing 28 to 50, 54% of a moving shot's frames were repeats, unevenly, and it
juddered; at 30 with the client capped at 30 too, 28%; at 30 with the client allowed 60, under 2% (a frame-to-frame
speed variation of 0.1 of the motion, against 0.9). Turning grass, shadows and anti-aliasing off didn't make it
smoother.

## Your CD key

The cameraman logs in with your CD key, so the server checks it online like any other login.

- **Don't play on the same key while it films.** Beamdog's master server allows one game per key,
  so the cameraman can't join (nwn-director says so). A second CD key avoids that.
- **Its user folder holds copies of your key files** (`cdkey.ini`, `nwncdkey.ini`,
  `cryptographic_secret`) and settings, in `~/.cache/nwn-director/client` (or `--client-dir`).
  Your haks, TLK and other content folders are linked, not copied. Its logs, saves, temp files and
  caches stay in it, never in your user folder. Delete that folder whenever you like; it is made
  again on the next run.
- **The key is read from `cdkey.ini`** in your user folder, as `YourKey=` under `[NWN1]` (a Steam or GOG
  client can do without it). Without it the client stops at "Could not translate address", which is about the key,
  not the address; nwn-director warns before it starts.
- **Now and then the master server can't check the key** and the server refuses the login ("unable
  to verify your password"). If the cameraman hasn't joined after 2 minutes, nwn-director starts
  the client once more, which usually gets in.

## On a shared machine

nwn-director can run on a server that several people or agents share, with no desktop, GPU or CD key:

```sh
NWN_ROOT=/path/to/game ./director.py film mymodule.mod --local --stills 4 \
    --spot myarea@40,60/90 --hak-dir haks/ --tlk-dir tlk/ --out out/a --time-limit 1200
./director.py compare out/a out/b      # the same spots from another module: A | B | difference
```

- **`--local`** plays the module on the client's own server (`+TestNewModule`) instead of the server in Docker: no
  Docker, no CD key (nothing is checked online) and no `--character` (a pregenerated one is the cameraman, unless you
  give one). Its server's log is the client's (`logs/nwclientLog1.txt`, copied into the out folder). A client that
  hasn't joined its own server within 2 minutes is started again once, as one that the server in Docker refuses is:
  on a busy machine, one of two clients started together once stalled before its server was up. The stalled client's
  log is kept as `logs/nwclientLog1-first-try.txt`, and the run's log says what it last wrote.
- **One game client at a time**, unless `NWN_DIRECTOR_SLOTS` says more. A run holds a slot's lock while its client
  runs: slot 1's is `/tmp/nwn-director-client.lock` (shared by every user, and by copies of nwn-director from before
  slots), slot n's `/tmp/nwn-director-client.<n>.lock`. It takes the first free slot, and waits for one to come free,
  and then for any game client not started by nwn-director, to finish (`--lock-wait`, 0 to fail at once, saying whose
  they are). A client that has died but whose parent hasn't reaped it (a zombie) isn't waited for.
- **More than one client at once** (`NWN_DIRECTOR_SLOTS=2` or more, on a machine with the cores for it): each run
  has its slot's own work folder name (`work-`, `work2-`, ...), server container (`nwn-director`, `nwn-director-2`),
  port (5121, 5122, ... unless `--port`), sound sink and Wine folder, so runs never remove or stop each other's. What
  a killed run left is removed by the next run in its slot, or by any run while that slot is free. A
  film on your desktop (not off screen) only takes slot 1: there is one desktop. Each client checks its CD key online
  unless `--local`, so give runs without `--local` keys of their own.
- **A time limit** (`--time-limit`, 2 hours by default): the run stops, as it does on Ctrl-C or SIGTERM, killing its
  client (outright: it ignores SIGTERM) and its virtual display. Its cleanup runs to the end whatever fails in it (the
  CD key copy goes first), and a second Ctrl-C doesn't cut it short. If nwn-director itself is killed, the client and
  display go with it (`setpriv --pdeathsig`, util-linux). What it can't take with it, the next run removes: its work
  folder (`~/.cache/nwn-director`, with the server's files and any key copy in it), the server's container and its
  sound sink. A key copy in a `--client-dir` stays until the next run in that folder replaces or removes it.
- **A client that freezes** is stopped and its run started again, once ([below](#a-client-that-freezes)).
- **A client that crashes** leaves its crash report (`*.nwcrash.txt`) in the out folder's `crashreport`, with its
  logs in `logs`.
- **A client folder of its own each run**, made afresh and removed after: no settings, module, logs or key of an
  earlier run, or of another person's. `--client-dir` keeps one between runs, still without an earlier run's module
  and logs; it can't be your own user folder (a run deletes the client folder's logs, vault and key copy).
- **Shots of the same name** (two spots that round to the same point, two unnamed flights in one area) get `-2`,
  `-3` added, so each keeps its own video.
- **`--cd-key FILE`**: a key file (`cdkey.ini` with `YourKey=`, or `nwncdkey.ini`) given to the client for the run
  (also as `BDX_KEY_GAME_KEY`), never printed, and removed from the client's folder at the end.
- **The game** is found from `--game`, else `$NWN_ROOT`, else the usual places.
- **Comparing two modules** (an area before and after a change): the same `--spot`s with `--stills` on each, then
  `compare A B` writes, for each still the two have, a score and a side-by-side `A | B | difference` (as for
  [GUI shots](#gui-shots)), most changed first in `report.json`.

## A client that freezes

Now and then a client stops for good, and a run used to wait for it until its time limit. `film` and `gui` watch for
that: a client whose main thread stands still for `--frozen-after` seconds (180) is stopped and the run started again
from the beginning, once. What the first try left (stills, logs, `frozen.png`: the screen as it was) is kept in the out
folder's `first-try`. If the second try freezes too, the run ends with exit code 1 and an error naming the area, how it
stood still and the last lines of the server's log and the client's.

- **The signal** is the main thread's count of sleeps and reads (`/proc/<pid>/task/<pid>`). That thread draws the
  frames and loads the areas, and waits for something many times a second in both, so a still camera, a loading screen
  and a slow frame all move the count, which the picture doesn't show. Stopped, deadlocked or in a loop, it stands still.
- **Measured** on 8 slow cores with no GPU under a load of 10 to 20, looking every 2 seconds: the count moved between
  almost any two looks while loading, taking stills and in play, and never stood still for two in a row; a client stopped
  with SIGSTOP moved it not once. 180 seconds leaves room for a much slower machine.
- **What it doesn't see:** a client that still draws but never gets any further (a loading screen that never ends)
  isn't frozen by this measure. The waits for the server's log and `--time-limit` end those.
- Only the client this run started is ever killed. One whose process can't be read isn't judged.

## The Windows client

`--windows` films with the game's Windows client (`bin/win32/nwmain.exe` of the same install) under
[Wine](https://www.winehq.org) instead of the Linux one: for a bug that only players on Windows see, such as a crash
in the Windows build.

```sh
./director.py film mymodule.mod --local --windows --spot myarea@40,60/90
```

- **Needs** Wine 9 or later (`wine`, `wineboot`, `winepath`, `wineserver`). A Steam install of the game has both
  clients; with GOG or Beamdog, give the install that has `bin/win32` with `--game`.
- **The Wine folder** is `~/.cache/nwn-director/wine`, made on the first run (about 10 seconds) and kept for the next.
  Delete it to start clean.
- **Everything else is the same:** `--local`, stills, videos off screen with VirtualGL, the lock (it counts Windows
  clients too), and the client's logs in the out folder.

## Known limits

- **The camera passes through trees and other placeables.** Its collision only covers the
  ground and walls, so in a dense forest it sometimes clips through a trunk or a bush.
- **Modules built for NWNX or a database** load, but their scripts that need those stop where
  they need them (the server log says so), and the director doesn't depend on any of it. Some
  of those stopped scripts can crash the plain server outright, though (seen with a script
  aborted inside a delayed command). For such a module, run a server image with the plugins it
  needs (`--image`).
- **The client crashes when it closes** (a game bug, when it tears down the cameraman's
  invisibility effect). nwn-director kills it instead of quitting it, so no crash dialog is left
  on your screen.
- **Character screen:** the Play button is clicked at its position on the default interface
  scale. If you changed the interface scale, the click may miss.

## Tests

```sh
python3 -m unittest discover -v tests
```

They check the plain parts (routes, area lookup, shot options, looks and their area copies, settings, the
contact sheet, how stills are timed; for GUI shots the shot list, positions at each UI scale, waiting for a window to settle, the
generated module, staging and input steps, and comparing two runs) on made-up data, with no game, server or
client; the picture tests need ffmpeg. They run on every push and pull request. Filming itself is tested by hand on a real module.

## Licence

MIT, see [LICENSE](LICENSE).

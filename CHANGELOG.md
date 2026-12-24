# Changelog

Versions follow [Semantic Versioning](https://semver.org/). Before 1.0, a minor version may change options or output names.

## Unreleased

- **Stills and `--cpu` films show the whole view**: with a player's resolution over 960x540 in their settings, the
  client drew at that size and only the picture's bottom left corner was saved. The client's window is now its virtual
  display's size.
- **`client`: a game client you drive.** `client start` logs a real client in to a local server (a module, an nwn-module
  checkout's build, or a plain room) and leaves it running; `client run`, `shot`, `click`, `type`, `events` and `stop`
  work it ([README: A client you drive](README.md#a-client-you-drive)).
- **A frozen client no longer blocks a run until its time limit** (`film`, `gui`): one whose main thread stands still for
  `--frozen-after` seconds (180) is stopped and the run started again once; the second time, the run fails naming the
  area and the last thing the client did ([README: A client that freezes](README.md#a-client-that-freezes)).
- **A spot's or actor's circling camera turns smoothly**: it was set once a second and arrived early, so a long
  shot (`--seconds 540`) jumped once a second. It is now set every frame, as a crane's is.
- **`--pitch DEGREES`: a spot's camera tilt**, 1 (straight down) to 89 (level, the game's most), 9 m from the point
  it looks at or `--distance` across the ground ([README: Camera height](README.md#camera-height)). With
  `/FACING` and `--stills 1`, a still at a set direction and tilt.
- **Stills take `--event`**: its code runs first (set the time or the weather), and the stills follow 3 seconds later.
- **`--fov` no longer logs an I/O error as the client starts**: it read the client's memory at address 0 before the
  client had made its app manager. It is waited for, as a client not yet in an area is.
- **Modules whose files have capitals in their names film**: the base game's Neverwinter Chess keeps `Module.ifo`,
  and `film` stopped on it. A module's files are named in lower case when it is unpacked, as the game reads them.
- **`--lighting`: CPU films and stills keep their light and shadows.** `--cpu` and `--stills` turn shaders, enhanced
  lighting and shadows off to draw faster, which made sun-height and shadow checks meaningless; with `--lighting` they
  stay at full quality.
- **A flight's carrier can go as slow and as fast as its pacing asks** (0.11 to 21.9 m/s): the module copy carries
  a ruleset.2da that lifts the game's movement speed caps (0.125 and 1.5 times). Under the game's floor of 1.4 m/s, a
  slow flight's carrier ran ahead whatever its pace and reached its last key at 17 s of 56.
- **A slow flight's carrier no longer races ahead and waits at its last key**: a carrier already past a leg's end is paced to
  reach the next leg's end on time, so it eases off without stopping. Paced by its distance back to that end, it ran on faster the further ahead it
  got: a 56 s flight at about 1 m/s reached its last key at 15 s, and the camera stood still for the rest.
- **A flight's camera keeps clear of the ground between its keys** (`--clearance`, 1 m by default): a low pass went
  through dune crests between keys. The ground is read from the area's walkmeshes, and where the eye would dip too
  low the camera is lifted smoothly; each lift is logged ([README: Ground clearance](README.md#ground-clearance)).
- **`--fov DEGREES`: a zoom.** Sets the camera's view angle (the game's is 45) for every shot, written into the
  Linux client's camera and held there; the camera log's `client.fov` says what each still was drawn with
  ([README: Zoom](README.md#zoom)).
- **`--out` that already holds files is refused** (film and gui), before anything starts: a run into an earlier
  run's folder wrote over its stills and mixed its own in with the rest. Give a new or empty folder.
- **`--objects [METRES]`: which placed object is which in a still.** Beside each still, the placeables, creatures
  and doors in it, with tag, resref, position and their box in the picture (`<name>-NN.objects.json`), and the still
  with them numbered (`<name>-NN.objects.png`) ([README: Objects in a still](README.md#objects-in-a-still)).
- **A `--local` client that doesn't join its own server within 2 minutes is started again once**, as one the Docker
  server refuses already was: on a busy machine one of two clients started together stalled before its server was up,
  and the run failed. The run's log, and the error if the second try stalls too, say what the client's log last said;
  the first try's log is kept (`logs/nwclientLog1-first-try.txt`). The error no longer suggests a CD key in use, which
  `--local` doesn't check.
- **The camera log says where the cameraman stood** (`server.cameraman`, `cameraman_distance`, and in the run's log),
  as it does the walker and the pivot ([README: The camera log](README.md#the-camera-log)).
- **No more ragged hole in the ground beside a shot's pivot**: the client's keyholing cut the ground between the camera
  and the hidden cameraman, which stood there, and showed what was under it (white, or dark). It is off for the
  cameraman's client.
- **`NWN_DIRECTOR_SLOTS`: more than one game client at once** on a machine with the cores for it, each run in the
  first free slot with its own work folder, server container and port, sound sink and Wine folder
  ([README: On a shared machine](README.md#on-a-shared-machine)). 1 by default, as before.
- **Two runs starting at once each get a virtual display of their own**: the second could take the first's.
- **Two runs starting in the same second each get an out folder of their own** (`out/<date-time>-2`): they wrote into
  the same one.
- **`--time TIME[,TIME...]`: films at a time of day** (dawn, day, dusk, night or an hour), in the area's own light
  ([README: Time of day](README.md#time-of-day)).
- **Options must be given in full**: a short form (`--time` for `--time-limit`, `--loo` for `--look`) is refused
  rather than guessed, so a new option can't quietly change what an old short form meant. `--time` is now its own
  option: for the time limit, write `--time-limit`.
- **A run no longer waits on a dead game client**: a client another tool killed but never reaped stays in the process
  list (a zombie) under its name, and a run waited on it for as long as that tool lived, up to `--lock-wait`. The wait
  now names who started each client it waits for, and ends within 2 seconds of the last one going.
- **`--sound`: the game's sound in `--cpu` films**, in step with the picture, with no sound server: the client's
  OpenAL Soft writes its sound to a file at the pace of its clock, and each shot's sound starts where the file was at
  the shot's first frame ([README: Sound](README.md#sound)). With `--slow` the sound is in game time, at its own pitch.
- **`--cpu` films no longer record your desktop's sound**: with a sound server running, a `--cpu` film recorded your
  default output's sound, which isn't the game's.
- **`--eye` and `--distance`: a spot's camera height and distance**, over the spot's ground and from it across the
  ground, for stills and videos; lists film each spot once per pair, so standing eye level and aerial come from one run
  ([README: Camera height](README.md#camera-height)). Without them, the camera is where it was: about 4.4 m up and
  8.3 m out.
- **`--stills` with `--flight`**: N stills along the flight, first key to last
  ([README: Stills along a flight](README.md#stills-along-a-flight)).
- **`--no-fog`**: fog off and the far clip out to 1000 m in every shot ([README: No fog](README.md#no-fog)).
- **`--slow FACTOR`**: the game on a slowed clock (libfaketime, with `--local`), recorded to play at game speed, so a
  client drawing a few frames a second gives a video with every frame new ([README: A slowed clock](README.md#a-slowed-clock)).
- **The camera log reads the client where the game is installed in a folder with a space** (Steam's
  "Neverwinter Nights"): it said the client "is not mapped" and logged no camera.
- **A spot's camera turns round exactly the point asked for** (or, off the walkmesh, the walkable point dir_load
  picks): it follows an invisible placeable there instead of the walker, which the server moved up to a metre to where
  a creature fits. The camera log gives it as `server.pivot`.
- **The pivot is 1.0 m up in every shot but flights**: a run's first shot, or a shot whose height was set before its
  camera was attached, had it 1.25 m.
- **The camera log**: beside each still, `<name>-NN.camera.json` says where the client really had the camera (the eye,
  its orientation and view angle, read from the client's memory) and where the walker it follows stands, for tools that
  place cameras to check themselves ([README: The camera log](README.md#the-camera-log)). The `STILL` line in the
  server log carries the server's side as JSON.
- **`film --actor FILE`: a character standing, walking and running** in a small flat area of its own (or at a place in
  the module), mounted or on foot, with the cloak, robe, armour parts, tail or wings its spec gives, filmed from a
  circling, side or fixed camera ([README: Actors](README.md#actors)). `mount` and `dismount` moves switch its
  phenotype and horse.
- **`film --cpu`**: videos from a client drawing on the CPU in a virtual display of its own, as stills are, for a
  machine with no GPU or desktop.
- **The client's log file is closed** when a run ends; a client started again (a refused login) left its first one open.
- **Tests:** `film` and `gui` run end to end with the client, server, display and sound swapped for stand-ins, failing
  partway, to check their cleanup: the CD key copy removed, everything started stopped, the work folder gone.

- **`film --master`**: each shot recorded losslessly (on the GPU when there is one: 4:4:4, uncompressed sound), then
  made into a ProRes 422 HQ `.mov` to edit and a high-quality `.mp4` to watch, after the last shot so the encoding
  doesn't take the CPU from a shot being recorded. The usual recording is H.264 at about 15 Mbit/s, 4:2:0.
- **Cranes in flights**: a key's own `pivot` ([README: Flights](README.md#flights)). Between two keys whose pivots
  differ, the camera is set every frame (direction, distance, pitch and pivot, eased), so it can come down from an
  aerial into a close-up without the judder of stepped pivots or the jump of engine transitions that finish early.
- **A flight's carrier keeps to time**: each leg's pace is worked out when it is due, from where the carrier is, so
  time lost on one leg is made up on the next instead of adding up (a 91 s flight ended 19 m short of its last key).
- **The log says where a shot's walker ended** (`CUT at x,y,z`).
- **The machine's lock works for every user**: a second user's run no longer fails opening another user's
  `/tmp/nwn-director-client.lock` (refused by `fs.protected_regular`, systemd's default).
- **Cleanup runs to the end**: each step runs whatever failed before it, the CD key copy is removed first, and a second
  Ctrl-C or the time limit no longer cuts it short.
- **What a killed run left is removed by the next one**: its server's root-owned files (the work folder piled up),
  its server container and its sound sink.
- **`--client-dir` can't be your own user folder**, whose logs, vault and key a run would delete.
- **Shots of the same name** get `-2`, `-3` added instead of replacing each other's video.
- **Removed**: `log_in`'s `vault_key`, which nothing passed.

- **`film --windows`: the Windows client under Wine** ([README](README.md#the-windows-client)), for bugs only players
  on Windows see. Its Wine folder is made on first use and kept (`~/.cache/nwn-director/wine`).
- **A client's crash reports** are copied into the out folder (`crashreport/`), as its logs are.
- **Tests:** the lock tests no longer fail while a game client runs on the machine.

## 0.2.0

- **On a shared machine** ([README](README.md#on-a-shared-machine)): `film --local` plays the module on the client's
  own server, so stills need no Docker, CD key or character; one game client at a time per machine (a lock, and a
  wait for other clients, `--lock-wait`); `--time-limit` (2 hours by default) and SIGTERM stop a run through its
  cleanup, and a killed run takes its client and virtual display with it; `--cd-key FILE`; the game from `$NWN_ROOT`.
- **A fresh client folder each run** (`film`, `gui`), removed after: an earlier run's settings, module and logs no
  longer carry over. `--client-dir` keeps one. The client's logs are copied into the out folder (`logs/`).
- **The client gets the haks and TLK the server gets** (`--hak-dir`, `--tlk-dir`), not always your user folder's.
- **`compare A B`**: `gui-compare` under a name that fits stills too; contact sheets are left out of the comparison.
- **A virtual display already taken** between the look and Xvfb's start is passed over for the next number.

- **`film --flight FILE`: flights.** Long camera moves from keyframes (where, how high, which way or what to look at,
  how steep), flown smoothly in their own time, with looks per flight and an optional nightfall during the flight
  ([README: Flights](README.md#flights)). An invisible carrier walks the keys' points on a smooth curve at eased,
  blended speeds; the camera's moves between keys are one engine transition each, timed to arrive.
- **A shot's clock no longer wraps a whole day at once.** A second golden-hour shot in a run (the clock already at
  dusk) jumped to the next day's dusk, through the night, and the client kept the night sky over dusk light: the
  starry sky of the Golden haze pack sky's night picture. The clock now steps forward a phase at a time.
- **Flight camera moves start in rising steps** (`ramp`), not at full speed.
- **`film`: videos are recorded at a steady 30 frames a second** (`--fps` to change it), the client still allowed 60. At
  60, a client drawing 30 to 50 frames a second showed half the frames twice, unevenly, and moves juddered.

- **`film`: films off screen on the GPU.** With VirtualGL there (installed, or its `.deb` unpacked under
  `~/.local/opt/virtualgl`; `--vglrun` or `$NWN_DIRECTOR_VGLRUN` to point at it), the client draws on the GPU in a
  virtual display of its own, with the film settings, and its sound goes into a sink of nwn-director's own: your
  screen, desktop and speakers are left alone, and the desktop may be locked. Without VirtualGL, or with `--desktop`,
  it films on the desktop as before.
- **`film --look`: looks.** Golden hour, misty dawn, moonlit and storm ([looks.json](looks.json)): each shot is filmed
  once per look, with the look's time, sky, fog, tile lights, weather and temporary mist, lights and lightning, in a
  copy of its area with the look's sun and moon colours. `--sky LOOK=ROW` films a look under another sky, `--looks`
  takes another looks file.
- **`--stills` in a scene that keeps moving** (a look's mist or rain): after 20 seconds an angle is saved once its
  picture changes little, instead of waiting out the 9 minutes for one that never holds still.
- **The invisible walker casts no shadow** in an area that cycles day and night: it is cutscene-invisible now, as the
  cameraman is.
- **`film`: clips keep real time.** On a busy machine the recorder missed frames and the clip came out shorter than
  the shot, playing fast (an 18 s clip of a 20 s circle), so clips of the same shot length fell out of step. A missed
  frame is now shown twice instead.
- **`film`: the cameraman stays out of your user folder.** Its `nwn.ini` was a copy of yours, whose folder aliases sent
  its logs, saves, temp files, caches and databases into your user folder. They now point at its own.
- **Any character works, a pregenerated one too.** The client leaves a local vault character out of its list when one
  of the game's pregenerated characters has the same file name (`barbarian.bic`), so the list stayed empty and Play did
  nothing. The cameraman's copy is now always `nwndirector.bic`.
- **A missing `cdkey.ini` is named.** The client reads its key only from `cdkey.ini` (`[NWN1]`, `YourKey=`); without
  one it stops at "Could not translate address", which says nothing about the key. nwn-director now says so first.

## 0.1.0

The first release.

- **`film`**: copies a module (the original is never changed), runs it on a local plain server in Docker and films each
  shot with your game client as an invisible cameraman, 1080p60 with the game's sound:
  - walkthroughs of whole areas (`--areas`), along a route planned from the module's own area files;
  - spots (`--spot`): a slow circle around a point or an object by tag, starting from a bug report's facing;
  - events (`--event`): a spot where a module script or a line of NWScript runs a few seconds in;
  - stills (`--stills N`): N pictures and a contact sheet per spot, from a client drawing on the CPU in its own
    virtual display, so no GPU is needed.
- **`areas`**: lists a module's areas (resref, tag, size, exits).
- **`gui`**: pictures of the game's old (non-NUI) interface windows in each of their states, to check a hak that
  replaces interface textures or fonts.
- `--version` prints the version.

#!/usr/bin/env python3
"""nwn-director: film the areas of a Neverwinter Nights: Enhanced Edition module.

    director.py film MODULE.mod [--areas AREA[,AREA...]] [--spot AREA@X,Y[/FACING]|AREA@TAG ...]
                                [--event AREA@X,Y=CODE|AREA@TAG=CODE ...] [--scene AREA@X,Y=CODE|AREA@TAG=CODE ...]
                                [--flight FILE ...] [--stills N]
                                [--look LOOK[,LOOK...]] [--time TIME[,TIME...]]
                                --character CHAR.bic [options]
    director.py areas MODULE.mod
    director.py client start|run|shot|click|type|events|stop ...   (a client you drive: session.py)

`film` copies the module with nwn-director's script in it, runs the copy on a local server
(Docker), logs your game client in as the cameraman and records every shot to OUT/<name>.mp4:
a walkthrough of each area in --areas (<area>.mp4), a slow circle around each --spot
(<area>-<x>-<y>.mp4 or <area>-<tag>.mp4), and the same for each --event, with its CODE run a
few seconds in (<area>-<x>-<y>-event.mp4 or <area>-<tag>-event.mp4), and each --flight, a camera move from the
keyframes in its file (<name>.mp4). An AREA is a resref or an
area's tag (as bug reports give it). With --stills N, spots are N stills instead of a video
(<name>-00.png ... and a contact sheet <name>.png), from a client drawing on the CPU in its own
virtual display: no GPU, and your desktop is left alone. Videos are filmed off screen on the GPU when VirtualGL is
installed (vglrun), else on your desktop.
With --look, each shot is filmed in a look (looks.json: golden hour, misty dawn, moonlit, storm), in a copy of
its area with the look's light.
`areas` lists the module's areas (resref, tag, size, exits) to choose from.

See README.md for requirements and how it works.
"""
import argparse
import concurrent.futures
import datetime
import fcntl
import glob
import json
import math
import os
import queue
import re
import shlex
import shutil
import signal
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time

__version__ = '0.2.0'

HERE = os.path.dirname(os.path.abspath(__file__))
CONTAINER = 'nwn-director'
SERVER_IMAGE = 'ghcr.io/urothis/nwserver:8193.37.17'
GAME_DIRS = [
    '~/.local/share/Steam/steamapps/common/Neverwinter Nights',
    '~/.steam/steam/steamapps/common/Neverwinter Nights',
    '~/GOG Games/Neverwinter Nights Enhanced Edition/game',
    '~/Beamdog Library/00829',
]
USER_DIR = '~/.local/share/Neverwinter Nights'

# The cameraman client's settings.tml: the player's own, with these changed. (section, key) -> value
CLIENT_SETTINGS = {
    ('debug.panel', 'visible'): 'false',
    ('game.character-generation', 'show-pregenerated'): 'false',
    ('graphics.window', 'mode'): '"borderless"',
    ('graphics.intro.splash', 'enabled'): 'false',
    ('graphics.movies.intro', 'enabled'): 'false',
    ('graphics.hilite', 'enabled'): 'false',
    # Keyholing cuts a hole in the ground and walls between the camera and the player, so you can see your character:
    # here the player is the hidden cameraman, and the hole showed as a ragged patch beside the shot's pivot.
    ('graphics.keyholing', 'enabled'): 'false',
    ('graphics.general', 'shader-quality'): '"High Quality"',
    ('graphics.effects', 'high-quality'): 'true',
    ('graphics.lighting', 'enhanced'): 'true',
    ('graphics.grass', 'mode'): '2',
    ('graphics.shadows.creatures', 'mode'): '2',
    ('graphics.shadows.environment', 'enabled'): 'true',
    ('graphics.skyboxes', 'enabled'): 'true',
    ('graphics.texture-animations', 'enabled'): 'true',
    ('graphics.water', 'shiny'): 'true',
    ('graphics.video.anti-aliasing', 'mode'): '4',
    ('graphics.video.anisotropic-filtering', 'mode'): '8',
    ('sound.effects', 'volume'): '1.0',
    ('sound.music', 'volume'): '1.0',
    ('sound.streams', 'volume'): '1.0',
    ('sound.voices', 'volume'): '1.0',
}

# Stills: the client draws on the CPU, where every pixel costs (on a busy machine a frame of a big town took so long
# that the server dropped the client). Anti-aliasing is the dearest setting there and changes little in a still; then
# the shaders, lighting, grass, shadows and screen effects. A frame limit leaves the CPU between frames to the network
# and loading. With STILLS_SIZE, a still takes seconds instead of minutes.
STILLS_SETTINGS = {
    ('graphics.video.anti-aliasing', 'mode'): '0',
    ('graphics.video.anisotropic-filtering', 'mode'): '0',
    ('graphics.general', 'shader-quality'): '"Performance"',
    ('graphics.effects', 'high-quality'): 'false',
    ('graphics.lighting', 'enhanced'): 'false',
    ('graphics.texture-animations', 'enabled'): 'false',
    ('graphics.grass', 'mode'): '0',
    ('graphics.shadows.creatures', 'mode'): '0',
    ('graphics.shadows.environment', 'enabled'): 'false',
    ('graphics.fbo.ssao', 'enabled'): 'false',
    ('graphics.fbo.dof', 'enabled'): 'false',
    ('graphics.fbo.hdr-bloom', 'enabled'): 'false',
    ('graphics.water', 'shiny'): 'false',
    ('graphics.lod', 'enabled'): 'true',
    ('graphics.framelimiter', 'enabled'): 'true',
    ('graphics.framelimiter.foreground', 'target-fps'): '10',
    ('graphics.framelimiter.background', 'target-fps'): '10',
}

# --lighting: the light and shadows a CPU still would otherwise lose, for checks of the light itself (sun height,
# shadow direction, dawn and dusk); each frame costs more.
LIGHTING_KEYS = (('graphics.general', 'shader-quality'), ('graphics.effects', 'high-quality'),
                 ('graphics.lighting', 'enhanced'), ('graphics.shadows.creatures', 'mode'),
                 ('graphics.shadows.environment', 'enabled'))

# --slow: the frame limiter counts in game time, so on a clock slowed ten times its 10 frames a second were one a real
# second: off, the client draws as fast as it can, every frame a new one. Texture animations on: they are what a
# slowed clock is for.
SLOW_SETTINGS = {
    ('graphics.framelimiter', 'enabled'): 'false',
    ('graphics.texture-animations', 'enabled'): 'true',
}

# Films off screen (VirtualGL): the film settings, at most 60 frames a second, which is what is recorded. Xvfb has no
# window manager, so the client may count itself in the background or not interactive (48 by default): 60 there too.
OFFSCREEN_SETTINGS = {
    ('graphics.framelimiter', 'enabled'): 'true',
    ('graphics.framelimiter.foreground', 'target-fps'): '60',
    ('graphics.framelimiter.background', 'target-fps'): '60',
    ('graphics.framelimiter.non-interactive', 'target-fps'): '60',
}

# Only in a settings.tml made from nothing (no player's file: a server or CI runner where nobody has played). A
# player's client has a name (from Steam, or asked once and kept); without one it stops at "Please Enter a Player
# Name" before joining.
NEW_SETTINGS = {
    ('client.identity', 'name'): '"director"',
}

# --local: the module's copy as the client's own server plays it (its modules folder), and that server's settings.
LOCAL_MODULE = 'director'
LOCAL_SETTINGS = {
    ('server.autosave', 'enabled'): 'false',
    ('server', 'reload-when-empty'): 'false',
}


def log(msg):
    print(f'director: {msg}', flush=True)


def die(msg):
    sys.exit(f'director: {msg}')


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, **kw)


# ---------------------------------------------------------------- sharing a machine

# One game client at a time on a machine unless NWN_DIRECTOR_SLOTS says more: on a server several people or agents
# share, two clients fought over the CPU, the CD key and each other's folders. A run holds a slot's lock (flock: let go
# however the run ends) while its client runs; everything it shares with other runs (the work folder's name, the
# server's container and port, the sound sink, the Wine folder) is its slot's own. Slot 1 keeps the old lock's name,
# so a copy of nwn-director from before slots still waits for it.
CLIENT_LOCK = '/tmp/nwn-director-client.lock'
SLOTS_VAR = 'NWN_DIRECTOR_SLOTS'
# The slot this run holds (machine_lock sets it).
SLOT = 1
# In the client's environment: other_clients knows another run's client by it.
CLIENT_MARK = 'NWN_DIRECTOR_CLIENT'
CLIENT_NAME = 'nwmain-linux'
# The Windows client under Wine (--windows) shows up under this name.
WINDOWS_CLIENT_NAME = 'nwmain.exe'


def dies_with_us(cmd):
    """cmd started so that it is killed when nwn-director ends, however it ends (killed itself included): a client
    left running keeps the machine's lock, display and CD key, and ignores SIGTERM. setpriv (util-linux) sets it."""
    setpriv = shutil.which('setpriv')
    return [setpriv, '--pdeathsig', 'KILL', '--'] + cmd if setpriv else cmd


def process_state(pid):
    """Process pid's state letter (/proc/<pid>/stat: R, S, D, Z...), or None if it has gone."""
    try:
        with open(f'/proc/{pid}/stat', encoding='utf-8', errors='replace') as f:
            return f.read().rsplit(')', 1)[1].split()[0]
    except (OSError, IndexError):
        return None


def client_parent(pid):
    """Who started client pid, for the wait's message: its parent's PID and command line."""
    try:
        with open(f'/proc/{pid}/stat', encoding='utf-8', errors='replace') as f:
            ppid = f.read().rsplit(')', 1)[1].split()[1]
        with open(f'/proc/{ppid}/cmdline', 'rb') as f:
            cmd = f.read().replace(b'\0', b' ').decode(errors='replace').strip()
        return f'{pid}, started by {ppid}: {cmd[:80]}'
    except (OSError, IndexError):
        return str(pid)


def slot_lock(n):
    """Slot n's lock file."""
    return CLIENT_LOCK if n == 1 else f'/tmp/nwn-director-client.{n}.lock'


def client_slots():
    """How many game clients may run at once on this machine: NWN_DIRECTOR_SLOTS, 1 by default."""
    text = os.environ.get(SLOTS_VAR, '').strip() or '1'
    if not text.isdigit() or int(text) < 1:
        die(f'{SLOTS_VAR}={text}: a whole number of game clients, 1 or more')
    return int(text)


def slotted(name, sep='-'):
    """name as this run's slot has it: as it is in slot 1, name<sep><slot> in the others."""
    return name if SLOT == 1 else f'{name}{sep}{SLOT}'


def container_name():
    return slotted(CONTAINER)


def directors_client(pid):
    """Whether process pid is another nwn-director run's client: marked in its environment (CLIENT_MARK; readable
    only for our own user's processes), or its parent is a director.py or gui.py (another user's run)."""
    try:
        with open(f'/proc/{pid}/environ', 'rb') as f:
            if any(e.startswith(CLIENT_MARK.encode() + b'=') for e in f.read().split(b'\0')):
                return True
    except OSError:
        pass
    try:
        with open(f'/proc/{pid}/stat', encoding='utf-8', errors='replace') as f:
            ppid = f.read().rsplit(')', 1)[1].split()[1]
        with open(f'/proc/{ppid}/cmdline', 'rb') as f:
            cmd = f.read().split(b'\0')
    except (OSError, IndexError):
        return False
    return any(os.path.basename(c) in (b'director.py', b'gui.py') for c in cmd[:3])


def other_clients(ours=()):
    """PIDs of game clients running on this machine (by process name), but ours and other nwn-director runs' (each
    holds a slot of its own). A dead client whose parent hasn't reaped it (a zombie: a tool that killed its client and
    never waited) keeps its name but isn't running, and could keep a run waiting for as long as that parent lives."""
    pids = []
    for p in os.listdir('/proc'):
        if p.isdigit() and int(p) not in ours:
            try:
                with open(f'/proc/{p}/comm', encoding='utf-8', errors='replace') as f:
                    name = f.read().strip()
                if name in (CLIENT_NAME, WINDOWS_CLIENT_NAME) and process_state(p) not in ('Z', 'X', None) \
                        and not directors_client(p):
                    pids.append(int(p))
            except OSError:
                pass
    return pids


def open_lock_file(path):
    """The lock file, opened for reading and writing, made (world-writable) if there is none. An existing one is opened
    without O_CREAT: in a sticky folder like /tmp, fs.protected_regular (systemd's default) refuses O_CREAT on a file
    another user owns, even one that already exists."""
    while True:
        try:
            return os.open(path, os.O_RDWR)
        except FileNotFoundError:
            pass
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o666)
        except FileExistsError:
            continue   # another run made it just now
        try:
            os.fchmod(fd, 0o666)   # another user's runs take it too
        except OSError:
            pass
        return fd


def machine_lock(wait, path=None, desktop=False):
    """Take a free slot's lock (NWN_DIRECTOR_SLOTS of them, the first free one; path: that one lock only; desktop:
    slot 1 only, as there is one desktop), waiting up to wait seconds (0: not at all) for a run to let one go and then
    for any client not started by nwn-director. Sets SLOT. Dies if they don't finish in time. Returns the lock's file,
    which must stay open for the run."""
    global SLOT
    end = time.time() + wait
    slots = [(1, path)] if path else [(n, slot_lock(n)) for n in range(1, 1 + (1 if desktop else client_slots()))]
    files = [(n, os.fdopen(open_lock_file(p), 'r+')) for n, p in slots]
    told = False
    held = None
    while not held:
        for n, f in files:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = n, f
                break
            except BlockingIOError:
                pass
        if held:
            break
        holders = []
        for _, f in files:
            f.seek(0)
            holders.append(f.read().strip() or 'another run')
        holder = '; '.join(holders)
        where = slots[0][1] if len(slots) == 1 else f'all {len(slots)} slots ({SLOTS_VAR})'
        if time.time() >= end:
            for _, f in files:
                f.close()
            die(f'another game client run holds {where} ({holder}); --lock-wait to wait longer')
        if not told:
            log(f'waiting for another game client run to finish ({holder})')
            told = True
        time.sleep(min(5.0, max(0.1, end - time.time())))
    SLOT, f = held
    for _, other in files:
        if other is not f:
            other.close()
    f.seek(0)
    f.truncate()
    f.write(f'PID {os.getpid()}, user {os.environ.get("USER", os.getuid())}, since '
            f'{datetime.datetime.now():%H:%M:%S}: {" ".join(sys.argv[:2])}\n')
    f.flush()
    if len(slots) > 1:
        log(f'game client slot {SLOT} of {len(slots)}')
    told = []
    while others := other_clients():
        if time.time() >= end:
            die(f'a game client not started by nwn-director is running (PID {", ".join(map(str, others))})')
        if told != others:
            log('waiting for a game client not started by nwn-director to end (PID '
                f'{"; ".join(map(client_parent, others))})')
            told = others
        time.sleep(2)
    return f


def work_prefix(kind='work'):
    """A run's work folder's name before its random part: work- (gui-) in slot 1, work<n>- in slot n, so that a run
    only ever removes its own slot's folders (and a copy of nwn-director from before slots, holding slot 1's lock,
    leaves other slots' alone)."""
    return f'{slotted(kind, "")}-'


def remove_dead_runs(cache, image=None, container=True):
    """What runs killed outright left (they had no cleanup): their work folders (with the client folder and any CD key
    copy) and the server container. A Docker run's work folder holds the server's files, owned by root, which only a
    container can remove. This run's slot's, and any other slot's whose lock is free (taken for the cleanup, then let
    go): a slot no run is using, above NWN_DIRECTOR_SLOTS too, so nothing waits for that slot to be used again."""
    global SLOT
    slots = {}
    for path in glob.glob(os.path.join(cache, '*-*')):
        m = re.fullmatch(r'(?:work|gui)(\d*)-.*', os.path.basename(path))
        if m and os.path.isdir(path):
            slots.setdefault(int(m.group(1) or 1), []).append(path)
    ours = SLOT
    for n, dead in sorted(slots.items()):
        lock = None
        if n != ours:
            lock = os.fdopen(open_lock_file(slot_lock(n)), 'r+')
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                lock.close()
                continue   # a run is using that slot
        try:
            SLOT = n   # the slot's own container name
            if container and image and shutil.which('docker'):
                subprocess.run(['docker', 'rm', '-f', container_name()], capture_output=True)
            for work in dead:
                log(f'removing {work}, left by a run that was killed')
                if image and shutil.which('docker'):
                    remove_server_files(image, work)
                shutil.rmtree(work, ignore_errors=True)
        finally:
            SLOT = ours
            if lock:
                lock.close()


def fresh_out(prefix=''):
    """A new out folder, out/<prefix><date-time>, with -2, -3 added if a run started in the same second has it."""
    base = os.path.abspath(os.path.join('out', prefix + datetime.datetime.now().strftime('%Y%m%d-%H%M%S')))
    os.makedirs(os.path.dirname(base), exist_ok=True)
    for n in range(1, 1000):
        path = base if n == 1 else f'{base}-{n}'
        try:
            os.mkdir(path)
            return path
        except FileExistsError:
            continue
    die(f'no free out folder like {base}')


def given_out(path):
    """--out as asked: made if missing, refused if it already holds anything (an earlier run's files would be mixed
    with or replaced by this run's, and read as this run's)."""
    out = os.path.abspath(path)
    if os.path.isdir(out) and os.listdir(out):
        die(f'--out {path} already holds files (an earlier run\'s?); give a new or empty folder')
    if os.path.exists(out) and not os.path.isdir(out):
        die(f'--out {path} is a file, not a folder')
    os.makedirs(out, exist_ok=True)
    return out


def stop_on_signals(limit):
    """SIGTERM, SIGHUP and the time limit (seconds, 0 none) end the run as Ctrl-C does: through its cleanup, which
    kills the client and its display. (A run killed outright takes them with it: dies_with_us.)"""
    def stop(signum, frame):
        signal.alarm(0)
        for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGALRM):
            signal.signal(s, signal.SIG_IGN)   # one stop: let the cleanup finish
        why = f'the time limit ({limit:g} s)' if signum == signal.SIGALRM else signal.Signals(signum).name
        sys.exit(f'director: stopped by {why}')
    for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGALRM):
        signal.signal(s, stop)
    if limit:
        signal.alarm(int(limit))


def cleanup(*steps):
    """A run's cleanup: each step (a callable) runs whatever the ones before it did, and no signal (a second Ctrl-C,
    the time limit) cuts it short, so a failure early on (a full disk saving the logs) can't leave the CD key copy or
    the work folder behind. Put the key copy's removal first after the client is stopped."""
    sigs = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGALRM, signal.SIGUSR1)
    old = {s: signal.signal(s, signal.SIG_IGN) for s in sigs}
    signal.alarm(0)
    try:
        for step in steps:
            try:
                step()
            except Exception as e:     # one step failing mustn't stop the rest
                log(f'cleanup: {getattr(step, "__name__", "a step")} failed: {e}')
    finally:
        for s, h in old.items():
            signal.signal(s, h)


def remove_key_copy(args):
    if getattr(args, 'key_copy', None) and os.path.exists(args.key_copy):
        os.remove(args.key_copy)


def key_file(path):
    """The CD key in a key file (cdkey.ini's YourKey=, or a Key= line), or None. Never printed."""
    with open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            m = re.match(r'\s*(?:YourKey|Key\d*)\s*=\s*(\S+)', line, re.I)
            if m:
                return m.group(1)
    return None


def put_key(args, cdir):
    """--cd-key FILE into the client's folder (as cdkey.ini unless it is an nwncdkey.ini), readable only by us; the
    key goes to the client as BDX_KEY_GAME_KEY too (start_client). Returns the copy's path, or None."""
    if not getattr(args, 'cd_key', None):
        return None
    name = os.path.basename(args.cd_key) if os.path.basename(args.cd_key) in ('cdkey.ini', 'nwncdkey.ini') \
        else 'cdkey.ini'
    dst = os.path.join(cdir, name)
    shutil.copyfile(args.cd_key, dst)
    os.chmod(dst, 0o600)
    return dst


def client_env(args, env):
    """The client's environment: no crash dialog to hang on, and the --cd-key's key."""
    env = dict(env, NWN_SILENT_CRASH_HANDLER='1', **{CLIENT_MARK: str(SLOT)})
    if getattr(args, 'game_key', None):
        env['BDX_KEY_GAME_KEY'] = args.game_key
    return env


def stop_process(proc):
    """Kill a process outright (the client ignores SIGTERM) and wait until it has gone."""
    if proc and proc.poll() is None:
        proc.kill()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            log(f'process {proc.pid} did not end after SIGKILL')


# ---------------------------------------------------------------- a client that freezes

# Seconds the client's main thread may stand still before the client counts as frozen (--frozen-after).
FROZEN_AFTER = 180.0
FROZEN_POLL = 2.0


class ClientFrozen(Exception):
    """The game client stopped making progress; its text says how it was found."""


def client_process(proc):
    """The PID of the game client proc started: proc itself, or below it (vglrun's and Wine's), or None."""
    children, names = {}, {}
    for p in os.listdir('/proc'):
        if p.isdigit():
            try:
                with open(f'/proc/{p}/stat', encoding='utf-8', errors='replace') as f:
                    head, tail = f.read().rsplit(')', 1)
                names[int(p)] = head.partition('(')[2]
                children.setdefault(int(tail.split()[1]), []).append(int(p))
            except (OSError, IndexError, ValueError):
                pass
    todo = [proc.pid]
    while todo:
        pid = todo.pop(0)
        if names.get(pid) in (CLIENT_NAME, WINDOWS_CLIENT_NAME):
            return pid
        todo += children.get(pid, [])
    return None


def client_pulse(pid):
    """(steps, ticks): how often the client's main thread has gone to sleep or read anything, and the CPU time (clock
    ticks) of the whole client; None if it can't be read. The main thread draws the frames and loads the areas: it
    waits for something many times a second in both (README: A client that freezes), and never does stopped,
    deadlocked or caught in a loop."""
    try:
        with open(f'/proc/{pid}/task/{pid}/status', encoding='ascii', errors='replace') as f:
            waits = int(re.search(r'^voluntary_ctxt_switches:\s*(\d+)', f.read(), re.M).group(1))
        with open(f'/proc/{pid}/task/{pid}/io', encoding='ascii') as f:
            reads = int(re.search(r'^syscr:\s*(\d+)', f.read(), re.M).group(1))
        with open(f'/proc/{pid}/stat', encoding='utf-8', errors='replace') as f:
            fields = f.read().rsplit(')', 1)[1].split()
        return waits + reads, int(fields[11]) + int(fields[12])
    except (OSError, AttributeError, IndexError, ValueError):
        return None


class FreezeWatch(threading.Thread):
    """Watches the game client (client: gives its Popen, or None) and calls frozen(why) once if its main thread stands
    still for limit seconds. A client it can't read is left alone."""

    def __init__(self, client, limit, frozen):
        super().__init__(daemon=True)
        self.client, self.limit, self.frozen = client, limit, frozen
        self.done = threading.Event()
        self.proc = self.pid = self.pulse = None
        self.still = 0.0

    def look(self, seconds):
        """One look, seconds after the last: why the client counts as frozen, or None."""
        proc = self.client()
        if proc is None or proc.poll() is not None:
            self.proc = self.pulse = None
            return None
        if proc is not self.proc:
            self.proc, self.pid, self.pulse = proc, None, None
        self.pid = self.pid or client_process(proc)
        pulse = client_pulse(self.pid) if self.pid else None
        if pulse is None:
            self.pid = self.pulse = None
            return None
        if self.pulse is None or pulse[0] != self.pulse[0]:
            self.pulse, self.still = pulse, 0.0
            return None
        # A long gap is this process's (the machine or the run was suspended), not the client's.
        self.still += min(seconds, 2 * FROZEN_POLL)
        if self.still < self.limit:
            return None
        cpu = (pulse[1] - self.pulse[1]) / os.sysconf('SC_CLK_TCK') / self.still
        return (f'its main thread has not moved for {self.still:.0f} s, ' +
                (f'using {cpu:.0%} of a core: caught in a loop, or a frame that never ends' if cpu > 0.05 else
                 'using no CPU: stopped, or waiting for something that never comes'))

    def run(self):
        last = time.monotonic()
        while not self.done.wait(FROZEN_POLL):
            now = time.monotonic()
            why = self.look(now - last)
            last = now
            if why and not self.done.is_set():
                self.frozen(why)
                return

    def stop(self):
        self.done.set()
        if self.is_alive():
            self.join(10)


def freeze_watch(client, limit):
    """A started FreezeWatch that raises ClientFrozen in the main thread, whatever it is waiting for; None with no
    limit. Signals, because a wait for the server's log, a still or a recorder ends early for nothing else."""
    if not limit:
        return None
    why = []

    def raise_it(signum, frame):
        raise ClientFrozen(why[0] if why else 'frozen')

    def frozen(text):
        why.append(text)
        signal.pthread_kill(threading.main_thread().ident, signal.SIGUSR1)
    signal.signal(signal.SIGUSR1, raise_it)
    watch = FreezeWatch(client, limit, frozen)
    watch.start()
    return watch


def last_line(path):
    """The last line with anything in it of a log file, any CD key masked; '' if there is none."""
    try:
        with open(path, 'rb') as f:
            f.seek(max(0, os.path.getsize(path) - 8192))
            lines = [ln.strip() for ln in f.read().decode(errors='replace').splitlines() if ln.strip()]
    except OSError:
        return ''
    return re.sub(r'[A-Z0-9]{5}(?:-[A-Z0-9]{5}){2,}', '<key>', lines[-1])[:200] if lines else ''


def frozen_report(why, slog, cdir):
    """What a frozen client was doing: the shot and area, and the last lines of the server's log and its own."""
    where = getattr(slog, 'shot', '')
    said = [f'the server log last said: {slog.last[:160]}'] if slog and slog.last else []
    own = last_line(os.path.join(cdir, 'logs', 'nwengineLog.txt')) if cdir else ''
    said += [f"the client's own log last said: {own}"] if own else []
    return f'the game client froze {"in " + where if where else "before it was in an area"}: {why}' + \
        ''.join('; ' + s for s in said)


def keep_first_try(out):
    """Everything a frozen try left in out, moved to out/first-try."""
    names = os.listdir(out)
    os.makedirs(os.path.join(out, 'first-try'))
    for name in names:
        shutil.move(os.path.join(out, name), os.path.join(out, 'first-try', name))


def twice_if_frozen(once, args, out):
    """once(args), and once more from the start if the client froze, the first try's files kept in out/first-try. Dies
    if it froze again."""
    given = dict(vars(args))   # a try fills in some of its own (its client folder)
    try:
        once(args)
    except ClientFrozen as e:
        log(f'{e}. Starting the run again, once (this try: {os.path.join(out, "first-try")})')
        keep_first_try(out)
        if not os.path.isdir(os.environ.get('NWN_HOME', '/')):
            del os.environ['NWN_HOME']   # the first try's work folder, gone with it
        try:
            once(argparse.Namespace(**given))
        except ClientFrozen as again:
            die(f'{again}. It froze the first time too; what both tries left is in {out}')


def save_client_logs(cdir, out):
    """The client's own logs (with --local, the server's too) into out/logs, and its crash reports, if it crashed,
    into out/crashreport."""
    for sub, pattern in (('logs', '*.txt'), ('crashreport', '*.nwcrash.txt')):
        found = glob.glob(os.path.join(cdir, sub, pattern))
        if found and out:
            os.makedirs(os.path.join(out, sub), exist_ok=True)
            for f in found:
                shutil.copy2(f, os.path.join(out, sub))


# ---------------------------------------------------------------- reading the module

def unpack(mod, into):
    os.makedirs(into, exist_ok=True)
    run(['nwn_erf', '--quiet', '-x', '-f', os.path.abspath(mod)], cwd=into)
    # Resrefs are case-blind to the game, but not to the files here: Neverwinter Chess keeps "Module.ifo".
    for name in os.listdir(into):
        if name != name.lower() and not os.path.exists(os.path.join(into, name.lower())):
            os.rename(os.path.join(into, name), os.path.join(into, name.lower()))


def gff(path):
    """A GFF file as nwn_gff's JSON."""
    out = subprocess.run(['nwn_gff', '--quiet', '-i', path, '-k', 'json'], check=True,
                         capture_output=True).stdout
    return json.loads(out)


def area_files(unpacked):
    """{resref: path without extension} for every area (.are with its .git) in an unpacked module."""
    areas = {}
    for are in sorted(glob.glob(os.path.join(unpacked, '*.are'))):
        if os.path.exists(are[:-4] + '.git'):
            areas[os.path.basename(are)[:-4].lower()] = are[:-4]
    return areas


def area_by_name(name, areas, tags):
    """The resref of the area called name: a resref, or else an area's tag (tags maps resref to
    tag, read on first use). Dies if there is none, or if the tag is on more than one area."""
    if name.lower() in areas:
        return name.lower()
    if not tags:
        log('looking areas up by tag')
        with concurrent.futures.ThreadPoolExecutor(os.cpu_count() or 4) as pool:
            found = pool.map(lambda base: gff(base + '.are').get('Tag', {}).get('value', ''), areas.values())
            tags.update(zip(areas.keys(), found))
    found = [r for r, t in tags.items() if t == name] or [r for r, t in tags.items() if t.lower() == name.lower()]
    if not found:
        die(f'no area {name} in the module, by resref or tag (director.py areas MODULE lists them)')
    if len(found) > 1:
        die(f'more than one area has the tag {name}: {", ".join(found)}; give the resref')
    return found[0]


def exits(git):
    """Every transition in an area: doors and triggers with a destination. A trigger's point is
    the middle of its shape. A door's is 2.5 m in front of it, with the spot 2.5 m behind it as
    the second choice (x2, y2): nothing can walk to or from the door itself, and only one side of
    it is in this area (dir_load takes the walkable one)."""
    pts = []
    for d in git.get('Door List', {}).get('value', []):
        if d.get('LinkedTo', {}).get('value'):
            x, y, b = d['X']['value'], d['Y']['value'], d['Bearing']['value']
            dx, dy = 2.5 * math.cos(b), 2.5 * math.sin(b)
            pts.append((x + dx, y + dy, x - dx, y - dy))
    for t in git.get('TriggerList', {}).get('value', []):
        if not t.get('LinkedTo', {}).get('value'):
            continue
        geo = t.get('Geometry', {}).get('value', [])
        x, y = t['XPosition']['value'], t['YPosition']['value']
        if geo:
            x += sum(p['PointX']['value'] for p in geo) / len(geo)
            y += sum(p['PointY']['value'] for p in geo) / len(geo)
        pts.append((x, y))
    return pts


def where(p):
    return p[:2]


# A spot sets off only the encounters this close (m): farther ones can't be in its shot, and the cameraman
# stepping into each takes a second (more on a slow client, which draws every place it goes).
SPOT_ENCOUNTER_RANGE = 40.0


def encounters(git, near=None):
    """The middle of every encounter trigger (within SPOT_ENCOUNTER_RANGE of near, if given): the
    cameraman steps into each before filming, so the area's monsters and wildlife spawn."""
    out = []
    for e in git.get('Encounter List', {}).get('value', []):
        geo = e.get('Geometry', {}).get('value', [])
        if geo:
            pt = [round(e['XPosition']['value'] + sum(p['X']['value'] for p in geo) / len(geo), 2),
                  round(e['YPosition']['value'] + sum(p['Y']['value'] for p in geo) / len(geo), 2)]
            if near is None or math.dist(pt, near) <= SPOT_ENCOUNTER_RANGE:
                out.append(pt)
    return out


def tagged_position(git, tag):
    """(x, y) of the first object tagged tag in an area's .git, or None (placed by a script, say)."""
    lists = {'Creature List': ('XPosition', 'YPosition'), 'Placeable List': ('X', 'Y'), 'Door List': ('X', 'Y'),
             'WaypointList': ('XPosition', 'YPosition'), 'StoreList': ('XPosition', 'YPosition'),
             'TriggerList': ('XPosition', 'YPosition'), 'SoundList': ('XPosition', 'YPosition'),
             'Encounter List': ('XPosition', 'YPosition')}
    for name, (kx, ky) in lists.items():
        for o in git.get(name, {}).get('value', []):
            if o.get('Tag', {}).get('value') == tag and kx in o:
                return (o[kx]['value'], o[ky]['value'])
    return None


def route(git):
    """The walker's stops in an area, nearest first from its first exit: every exit, placed
    creature and encounter spawn point. Empty if the area has no exits."""
    pts = exits(git)
    if not pts:
        return []
    for c in git.get('Creature List', {}).get('value', []):
        pts.append((c['XPosition']['value'], c['YPosition']['value']))
    for e in git.get('Encounter List', {}).get('value', []):
        for sp in e.get('SpawnPointList', {}).get('value', []):
            pts.append((sp['X']['value'], sp['Y']['value']))
    # Stops within 5 m of one already kept add nothing (a herd, a pair of doors).
    kept = []
    for p in pts:
        if all(math.dist(where(p), where(k)) >= 5.0 for k in kept):
            kept.append(p)
    stops, rest = [kept[0]], kept[1:]
    while rest:
        nxt = min(rest, key=lambda p: math.dist(where(p), where(stops[-1])))
        rest.remove(nxt)
        stops.append(nxt)
    return [[round(v, 2) for v in p] for p in stops]


def unique_name(name, taken):
    """name, or name-2, name-3 ... if a shot before it has it: each shot's video is named after it, and a second one
    of the same name (two spots that round to the same point, two unnamed flights in one area) would replace the
    first."""
    out, n = name, 2
    while out in taken:
        out, n = f'{name}-{n}', n + 1
    return out


def walk_shot(area, git):
    """A walkthrough of an area (DIRECTOR_SHOTS entry)."""
    return {'name': area, 'area': area, 'kind': 'walk', 'stops': route(git), 'encounters': encounters(git)}


# A spot's camera (dir_load's DIRECTOR_SPOT_DIST and _PITCH): 9 m from a pivot 1 m over the spot, 68 degrees from
# straight down, so the eye is about 4.4 m over the spot's ground and 8.3 m out.
SPOT_DIST = 9.0
SPOT_PITCH = 68.0
SPOT_PIVOT = 1.0
SPOT_EYE = SPOT_PIVOT + SPOT_DIST * math.cos(math.radians(SPOT_PITCH))
SPOT_OUT = SPOT_DIST * math.sin(math.radians(SPOT_PITCH))
# --no-fog: the far clip (an area's FogClipDist, 45 m unless the area says) it is drawn out to.
NO_FOG_CLIP = 1000.0
# SetCameraLimits (dir_load): the camera is 1 to 40 m from its pivot, 1 to 89 degrees from straight down.
CAMERA_MAX_DIST = 40.0
PITCH_RANGE = (1.0, 89.0)


def spot_camera(eye=None, out=None):
    """A spot's camera with its eye `eye` metres over the spot's ground and `out` metres from it across the ground
    (either left out: as without), looking at the pivot SPOT_PIVOT over the spot, or level from an eye lower than
    that. As dir_load takes it: {"dist", "pitch", "pivot"}. Dies if the camera can't be put there."""
    eye = SPOT_EYE if eye is None else eye
    out = SPOT_OUT if out is None else out
    if eye <= 0 or out < 0:
        die('--eye is metres over the ground, more than 0; --distance metres from the spot, 0 or more')
    pivot = min(SPOT_PIVOT, eye)
    pitch = min(89.0, max(1.0, math.degrees(math.atan2(out, eye - pivot))))
    # At the limits the eye keeps its height, and its distance across the ground gives a little.
    dist = (eye - pivot) / math.cos(math.radians(pitch)) if pitch < 89.0 else out / math.sin(math.radians(pitch))
    if not 1.0 <= dist <= CAMERA_MAX_DIST:
        die(f'--eye {eye:g} --distance {out:g} puts the camera {dist:.1f} m from its pivot, {pivot:g} m over the '
            f'spot; the game allows 1 to {CAMERA_MAX_DIST:.0f}')
    return {'dist': round(dist, 3), 'pitch': round(pitch, 3), 'pivot': round(pivot, 3)}


def pitched_camera(pitch, out=None):
    """--pitch: a spot's camera tilted pitch degrees from straight down (89: level), looking at the pivot SPOT_PIVOT
    over the spot from `out` metres across the ground (None: SPOT_DIST from the pivot). Dies if it can't be put there."""
    dist = round(SPOT_DIST if out is None else out / math.sin(math.radians(pitch)), 3)
    if not 1.0 <= dist <= CAMERA_MAX_DIST:
        die(f'--pitch {pitch:g} --distance {out:g} puts the camera {dist:.1f} m from its pivot; the game allows 1 to '
            f'{CAMERA_MAX_DIST:.0f}')
    return {'dist': dist, 'pitch': round(pitch, 3), 'pivot': SPOT_PIVOT}


def spot_cameras(eyes, outs, pitch=None):
    """--eye and --distance (each a comma-separated list, or None) as spot cameras, pairwise (a single value goes
    with each of the other's), or --pitch with each --distance: [(label, camera)], or None when none is given."""
    def numbers(text, option):
        if text is None:
            return [None]
        try:
            return [float(v) for v in text.split(',')]
        except ValueError:
            die(f'{option} is metres, or a comma-separated list of them')
    e, o = numbers(eyes, '--eye'), numbers(outs, '--distance')
    if pitch is not None:
        if eyes is not None:
            die('--pitch and --eye both set how high the camera is: give one')
        if not PITCH_RANGE[0] <= pitch <= PITCH_RANGE[1]:
            die(f'--pitch is degrees from {PITCH_RANGE[0]:g} (straight down) to {PITCH_RANGE[1]:g} (level): the game '
                'camera looks no higher')
        return [((f'p{pitch:g}' + ('' if b is None else f'-d{b:g}')).replace('.', 'p'), pitched_camera(pitch, b))
                for b in o]
    if eyes is None and outs is None:
        return None
    if len(e) != len(o) and 1 not in (len(e), len(o)):
        die('--eye and --distance give one value, or as many as each other (paired in order)')
    n = max(len(e), len(o))
    e, o = e * n if len(e) == 1 else e, o * n if len(o) == 1 else o
    return [(f'eye{SPOT_EYE if a is None else a:g}-d{SPOT_OUT if b is None else b:g}'.replace('.', 'p'),
             spot_camera(a, b)) for a, b in zip(e, o)]


def with_camera(shot, cam, named):
    """shot with a spot camera from spot_cameras (None: as it is), its label added to its name when named."""
    if not cam:
        return shot
    label, camera = cam
    return {**shot, 'camera': camera, **({'name': f"{shot['name']}-{label}"} if named else {})}


def spot_shot(area, git, where_, event=None, scene=False):
    """A shot circling one place in an area: where_ is "X,Y" or an object's tag, with "/FACING"
    after it to start the circle looking that way (degrees, 0 east, 90 north). An event (a script
    name, or NWScript statements) runs a few seconds in."""
    shot = {'area': area, 'kind': 'spot'}
    m = re.fullmatch(r'(.*?)\s*/\s*(-?[0-9.]+)\s*', where_)
    if m:
        where_ = m.group(1)
        shot['facing'] = round(float(m.group(2)) % 360.0, 1)
    m = re.fullmatch(r'\s*(-?[0-9.]+)\s*,\s*(-?[0-9.]+)\s*', where_)
    if m:
        shot['at'] = [float(m.group(1)), float(m.group(2))]
        shot['name'] = f'{area}-{round(float(m.group(1)))}-{round(float(m.group(2)))}'
    else:
        shot['tag'] = where_
        shot['name'] = f'{area}-{re.sub(r"[^A-Za-z0-9_-]", "", where_).lower()}'
    near = shot['at'] if 'at' in shot else tagged_position(git, shot['tag'])
    shot['encounters'] = encounters(git, near)
    if event:
        shot['event'] = event
        shot['name'] += '-scene' if scene else '-event'
    if scene:
        shot['kind'] = 'scene'
    return shot


# ---------------------------------------------------------------- actors

# An actor shot: a character (a .bic, a creature blueprint, or the base game's commoner) with its looks changed as the
# spec says, put in a small flat area (or at a place in an area of the module), standing, walking and running there in a
# loop while the camera circles it, follows it from the side or watches from one place.
ACTOR_KEYS = {'name', 'creature', 'area', 'appearance', 'gender', 'phenotype', 'head', 'body', 'armour', 'robe',
              'cloak', 'tail', 'wings', 'moves', 'mounted', 'camera', 'distance', 'pitch', 'length', 'seconds'}
ACTOR_MOVES = {'stand', 'walk', 'run', 'mount', 'dismount'}
ACTOR_CAMERAS = ('circle', 'side', 'fixed')
ACTOR_DEFAULT_MOVES = ['stand', 'walk', 'stand', 'run']
# How long a "stand" holds (seconds), and the path an actor walks and runs up and down (metres).
ACTOR_STAND = 3.0
ACTOR_LENGTH = 12.0
# The area nwn-director makes for actors: FLAT_SIZE by FLAT_SIZE tiles of FLAT_TILESET's tile FLAT_TILE, plain grass
# with its four corners at height 0 (base game, tileset Rural), the actor's path across its middle from west to east.
FLAT_AREA = 'dir_flat'
FLAT_TILESET = 'ttr01'
FLAT_TILE = 114
FLAT_SIZE = 4
# Body parts by the toolset's names and by their names in the models (as nwn-bake's scene characters name them): the
# creature's field and the armour's. The creature's right foot really is ArmorPart_RFoot (the game's own field name).
BODY_PARTS = {
    ('rfoot', 'footr'): ('ArmorPart_RFoot', 'ArmorPart_RFoot'), ('lfoot', 'footl'): ('BodyPart_LFoot', 'ArmorPart_LFoot'),
    ('rshin', 'shinr'): ('BodyPart_RShin', 'ArmorPart_RShin'), ('lshin', 'shinl'): ('BodyPart_LShin', 'ArmorPart_LShin'),
    ('lthigh', 'legl'): ('BodyPart_LThigh', 'ArmorPart_LThigh'), ('rthigh', 'legr'): ('BodyPart_RThigh', 'ArmorPart_RThigh'),
    ('pelvis',): ('BodyPart_Pelvis', 'ArmorPart_Pelvis'), ('torso', 'chest'): ('BodyPart_Torso', 'ArmorPart_Torso'),
    ('belt',): ('BodyPart_Belt', 'ArmorPart_Belt'), ('neck',): ('BodyPart_Neck', 'ArmorPart_Neck'),
    ('rfarm', 'forer'): ('BodyPart_RFArm', 'ArmorPart_RFArm'), ('lfarm', 'forel'): ('BodyPart_LFArm', 'ArmorPart_LFArm'),
    ('rbicep', 'bicepr'): ('BodyPart_RBicep', 'ArmorPart_RBicep'),
    ('lbicep', 'bicepl'): ('BodyPart_LBicep', 'ArmorPart_LBicep'),
    ('rshoul', 'shor'): ('BodyPart_RShoul', 'ArmorPart_RShoul'), ('lshoul', 'shol'): ('BodyPart_LShoul', 'ArmorPart_LShoul'),
    ('rhand', 'handr'): ('BodyPart_RHand', 'ArmorPart_RHand'), ('lhand', 'handl'): ('BodyPart_LHand', 'ArmorPart_LHand'),
}
# Equip_ItemList struct ids, and the base items made for an armour or a cloak the spec asks for.
SLOT_CHEST, SLOT_CLOAK = 0x2, 0x40
BASE_ARMOR, BASE_CLOAK = 16, 80
# Armour proficiencies (feat.2da: heavy, light, medium): a creature lacking one may have its armour taken off.
ARMOR_FEATS = (2, 3, 4)


def body_part(name):
    """(creature field, armour field) of a body part named as the toolset or the models name it; None if unknown."""
    key = name.strip().lower()
    return next((v for k, v in BODY_PARTS.items() if key in k), None)


def load_actor(path):
    """An actor shot's spec (README: Actors), checked. Dies on anything malformed."""
    try:
        with open(path) as f:
            spec = json.load(f)
    except (OSError, ValueError) as e:
        die(f'--actor {path}: {e}')
    if not isinstance(spec, dict):
        die(f'--actor {path}: expected a JSON object')
    unknown = sorted(set(spec) - ACTOR_KEYS)
    if unknown:
        die(f'--actor {path}: unknown keys {", ".join(unknown)} (README: Actors)')
    ints = ('appearance', 'gender', 'phenotype', 'head', 'robe', 'cloak', 'tail', 'wings')
    for k in ints:
        if k in spec and (not isinstance(spec[k], int) or isinstance(spec[k], bool) or spec[k] < 0):
            die(f'--actor {path}: {k} must be a whole number, 0 or more')
    for k in ('body', 'armour'):
        for part, n in spec.get(k, {}).items():
            if not (part == 'robe' and k == 'armour') and not body_part(part):
                die(f'--actor {path}: {k}: no body part named {part}')
            if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= 255:
                die(f'--actor {path}: {k}: {part} must be a part number, 0 to 255')
    moves = spec.get('moves', ACTOR_DEFAULT_MOVES)
    if not isinstance(moves, list) or not moves or any(m not in ACTOR_MOVES for m in moves):
        die(f'--actor {path}: moves must be a list of {", ".join(sorted(ACTOR_MOVES))}')
    if ('mount' in moves or 'dismount' in moves) and 'mounted' not in spec:
        die(f'--actor {path}: mount and dismount need "mounted": {{"phenotype": 3, "tail": HORSE}}')
    mounted = spec.get('mounted', {})
    if not isinstance(mounted, dict) or set(mounted) - {'phenotype', 'tail'} or \
            any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in mounted.values()):
        die(f'--actor {path}: mounted is {{"phenotype": N, "tail": N}}')
    if spec.get('camera', 'circle') not in ACTOR_CAMERAS:
        die(f'--actor {path}: camera is one of {", ".join(ACTOR_CAMERAS)}')
    for k in ('distance', 'pitch', 'length', 'seconds'):
        if k in spec and (not isinstance(spec[k], (int, float)) or isinstance(spec[k], bool) or spec[k] <= 0):
            die(f'--actor {path}: {k} must be a number above 0')
    if 'pitch' in spec and not 1 <= spec['pitch'] <= 89:
        die(f'--actor {path}: pitch is 1 (straight down) to 89 (level)')
    if 'creature' in spec:
        spec['creature'] = os.path.join(os.path.dirname(os.path.abspath(path)), os.path.expanduser(spec['creature']))
        if not os.path.isfile(spec['creature']):
            die(f'--actor {path}: no file {spec["creature"]}')
    spec.setdefault('name', os.path.splitext(os.path.basename(path))[0])
    return spec


def gff_field(data, field, kind, value):
    """Set a top-level field of nwn_gff JSON, of the given type."""
    data[field] = {'type': kind, 'value': value}


def actor_item(slot, base, fields):
    """An item struct worn in an Equip_ItemList slot: base item row base, with fields {name: (type, value)}."""
    item = {'__struct_id': slot, 'BaseItem': {'type': 'int', 'value': base},
            'Tag': {'type': 'cexostring', 'value': 'DIRECTOR_ITEM'},
            'LocalizedName': {'type': 'cexolocstring', 'value': {'0': 'nwn-director'}},
            'StackSize': {'type': 'word', 'value': 1}, 'Identified': {'type': 'byte', 'value': 1},
            'PropertiesList': {'type': 'list', 'value': []}}
    for name in ('Cloth1Color', 'Cloth2Color', 'Leather1Color', 'Leather2Color', 'Metal1Color', 'Metal2Color'):
        item[name] = {'type': 'byte', 'value': 0}
    for name, (kind, value) in fields.items():
        item[name] = {'type': kind, 'value': value}
    return item


def actor_base(game, work, spec):
    """The creature an actor starts from, as nwn_gff JSON: the spec's creature (a .bic, a .utc or nwn_gff's
    .utc.json / .bic.json), else the base game's commoner (nw_commale)."""
    path = spec.get('creature')
    if not path:
        run(['nwn_resman_extract', '--quiet', '--root', game, '--no-ovr', '-d', work, 'nw_commale.utc'])
        path = os.path.join(work, 'nw_commale.utc')
    if path.lower().endswith('.json'):
        with open(path) as f:
            return json.load(f)
    return gff(path)


def actor_creature(base, spec):
    """The actor as nwn_gff JSON: base (a creature as nwn_gff JSON: a .bic, a blueprint, or the base game's
    commoner) with the spec's looks over it, scriptless, its items whole in Equip_ItemList (JsonToObject loads them
    as an area's creature carries them), and every armour proficiency, so no armour is taken off."""
    c = json.loads(json.dumps(base))
    c['__data_type'] = 'UTC '
    for key in list(c):
        if key.startswith('Script'):
            c[key]['value'] = ''
    gff_field(c, 'Tag', 'cexostring', 'DIRECTOR_ACTOR')
    gff_field(c, 'Conversation', 'resref', '')
    gff_field(c, 'IsPC', 'byte', 0)
    gff_field(c, 'FactionID', 'word', 2)     # Commoner: nothing in the actor's own area minds it
    for k, field, kind in (('appearance', 'Appearance_Type', 'word'), ('gender', 'Gender', 'byte'),
                           ('phenotype', 'Phenotype', 'int'), ('head', 'Appearance_Head', 'byte'),
                           ('tail', 'Tail_New', 'dword'), ('wings', 'Wings_New', 'dword')):
        if k in spec:
            gff_field(c, field, kind, spec[k])
    # A body part left out of the creature is drawn as nothing wherever the armour shows bare skin (part 0-2), so the
    # actor gets the 1 real characters carry unless the base or the spec says otherwise.
    for creature_field, _ in BODY_PARTS.values():
        if creature_field not in c:
            gff_field(c, creature_field, 'byte', 1)
    for part, n in spec.get('body', {}).items():
        gff_field(c, body_part(part)[0], 'byte', n)
    feats = c.setdefault('FeatList', {'type': 'list', 'value': []})['value']
    have = {f.get('Feat', {}).get('value') for f in feats}
    feats.extend({'__struct_id': 1, 'Feat': {'type': 'word', 'value': f}} for f in ARMOR_FEATS if f not in have)
    worn = c.setdefault('Equip_ItemList', {'type': 'list', 'value': []})['value']
    armour = dict(spec.get('armour', {}))
    if 'robe' in spec:
        armour['robe'] = spec['robe']
    if armour:
        chest = next((i for i in worn if i.get('__struct_id') == SLOT_CHEST and 'BaseItem' in i), None)
        if not chest:
            worn[:] = [i for i in worn if i.get('__struct_id') != SLOT_CHEST]
            # Every part bare skin (1) but the robe: the body shows where the spec names no part.
            chest = actor_item(SLOT_CHEST, BASE_ARMOR, {f[1]: ('byte', 1) for f in BODY_PARTS.values()})
            chest['ArmorPart_Robe'] = {'type': 'byte', 'value': 0}
            worn.append(chest)
        for part, n in armour.items():
            field = 'ArmorPart_Robe' if part == 'robe' else body_part(part)[1]
            chest[field] = {'type': 'byte', 'value': n}
    if 'cloak' in spec:
        worn[:] = [i for i in worn if i.get('__struct_id') != SLOT_CLOAK]
        if spec['cloak']:
            worn.append(actor_item(SLOT_CLOAK, BASE_CLOAK, {'ModelPart1': ('byte', spec['cloak'])}))
    return c


def flat_area(unpacked, resref=FLAT_AREA):
    """Write a small flat area into an unpacked module: FLAT_SIZE by FLAT_SIZE tiles of plain grass, daylight, no
    objects. Returns its path without extension."""
    base = os.path.join(unpacked, resref)
    tile = {'Tile_ID': ('int', FLAT_TILE), 'Tile_Orientation': ('int', 0), 'Tile_Height': ('int', 0),
            'Tile_MainLight1': ('byte', 0), 'Tile_MainLight2': ('byte', 0), 'Tile_SrcLight1': ('byte', 0),
            'Tile_SrcLight2': ('byte', 0), 'Tile_AnimLoop1': ('byte', 0), 'Tile_AnimLoop2': ('byte', 0),
            'Tile_AnimLoop3': ('byte', 0)}
    are = {'__data_type': 'ARE '}
    for field, kind, value in (
            ('ResRef', 'resref', resref), ('Tag', 'cexostring', resref.upper()), ('Tileset', 'resref', FLAT_TILESET),
            ('Name', 'cexolocstring', {'0': 'nwn-director'}), ('Width', 'int', FLAT_SIZE), ('Height', 'int', FLAT_SIZE),
            ('Flags', 'dword', 4), ('Version', 'dword', 18), ('ID', 'int', -1), ('Creator_ID', 'int', -1),
            ('DayNightCycle', 'byte', 0), ('IsNight', 'byte', 0), ('LightingScheme', 'byte', 0),
            ('SunAmbientColor', 'dword', 0x505050), ('SunDiffuseColor', 'dword', 0xc8c8c8), ('SunShadows', 'byte', 1),
            ('SunFogAmount', 'byte', 0), ('SunFogColor', 'dword', 0), ('MoonAmbientColor', 'dword', 0x303030),
            ('MoonDiffuseColor', 'dword', 0x505050), ('MoonShadows', 'byte', 0), ('MoonFogAmount', 'byte', 0),
            ('MoonFogColor', 'dword', 0), ('ShadowOpacity', 'byte', 60), ('ChanceLightning', 'int', 0),
            ('ChanceRain', 'int', 0), ('ChanceSnow', 'int', 0), ('WindPower', 'int', 0), ('SkyBox', 'byte', 0),
            ('NoRest', 'byte', 1), ('PlayerVsPlayer', 'byte', 0), ('ModListenCheck', 'int', 0),
            ('ModSpotCheck', 'int', 0), ('LoadScreenID', 'word', 0), ('OnEnter', 'resref', ''),
            ('OnExit', 'resref', ''), ('OnHeartbeat', 'resref', ''), ('OnUserDefined', 'resref', '')):
        gff_field(are, field, kind, value)
    are['Tile_List'] = {'type': 'list', 'value': [
        {'__struct_id': 1, **{k: {'type': t, 'value': v} for k, (t, v) in tile.items()}}
        for _ in range(FLAT_SIZE * FLAT_SIZE)]}
    props = {'__struct_id': 100, **{k: {'type': 'int', 'value': 0} for k in (
        'AmbientSndDay', 'AmbientSndNight', 'AmbientSndDayVol', 'AmbientSndNitVol', 'EnvAudio', 'MusicBattle',
        'MusicDay', 'MusicNight', 'MusicDelay')}}
    git = {'__data_type': 'GIT ', 'AreaProperties': {'__struct_id': 100, 'type': 'struct', 'value': props}}
    gic = {'__data_type': 'GIC '}
    for name in ('Creature List', 'Door List', 'Encounter List', 'List', 'Placeable List', 'SoundList', 'StoreList',
                 'TriggerList', 'WaypointList'):
        git[name] = {'type': 'list', 'value': []}
        gic[name] = {'type': 'list', 'value': []}
    write_gff(are, base + '.are')
    write_gff(git, base + '.git')
    write_gff(gic, base + '.gic')
    return base


def actor_shot(area, git, spec, where_, template):
    """An actor shot (DIRECTOR_SHOTS entry): template is the actor's creature resource in the module, where_ the
    place it starts ("X,Y[/FACING]") with its path ahead of it, the way it faces (0 east, 90 north)."""
    m = re.fullmatch(r'\s*(-?[0-9.]+)\s*,\s*(-?[0-9.]+)\s*(?:/\s*(-?[0-9.]+)\s*)?', where_)
    if not m:
        die(f'--actor {spec["name"]}: area must be AREA@X,Y or AREA@X,Y/FACING')
    x, y = float(m.group(1)), float(m.group(2))
    facing = float(m.group(3) or 0.0) % 360.0
    length = float(spec.get('length', ACTOR_LENGTH))
    end = [round(x + length * math.cos(math.radians(facing)), 2), round(y + length * math.sin(math.radians(facing)), 2)]
    steps, at_end = [], False
    for move in spec.get('moves', ACTOR_DEFAULT_MOVES):
        if move in ('walk', 'run'):
            at_end = not at_end
            steps.append([move, end if at_end else [x, y]])
        elif move == 'stand':
            steps.append([move, ACTOR_STAND])
        else:
            looks = spec['mounted'] if move == 'mount' else {'phenotype': 0, 'tail': 0}
            steps.append([move, looks.get('phenotype', 0), looks.get('tail', 0)])
    # Back to the start before the moves repeat.
    if at_end:
        steps.append(['walk', [x, y]])
    shot = {'name': unique_name(f'{area}-{spec["name"]}', ()), 'area': area, 'kind': 'actor', 'at': [x, y],
            'facing': facing, 'template': template, 'steps': steps, 'camera': spec.get('camera', 'circle'),
            'distance': float(spec.get('distance', 6.0)), 'pitch': float(spec.get('pitch', 75.0)),
            'middle': [round((x + end[0]) / 2, 2), round((y + end[1]) / 2, 2)],
            'encounters': encounters(git, [x, y])}
    if 'seconds' in spec:
        shot['seconds'] = float(spec['seconds'])
    return shot


# ---------------------------------------------------------------- ground

# A tile is 10 m square; its walkmesh (.wok, ASCII in the game and in haks alike) is in the tile's own frame, centred,
# turned a quarter counterclockwise per Tile_Orientation and raised Tile_Height times the tileset's Transition.
TILE = 10.0


def parse_wok(text):
    """A walkmesh's triangles, each three (x, y, z) in the tile's frame (every node's verts and faces, positions
    added)."""
    tris, lines, i = [], text.splitlines(), 0
    offset, verts = (0.0, 0.0, 0.0), []
    while i < len(lines):
        words = lines[i].split()
        i += 1
        if not words:
            continue
        key = words[0].lower()
        if key == 'node':
            offset, verts = (0.0, 0.0, 0.0), []
        elif key == 'position' and len(words) >= 4:
            offset = tuple(float(w) for w in words[1:4])
        elif key == 'verts' and len(words) >= 2:
            verts = []
            for line in lines[i:i + int(words[1])]:
                x, y, z = (float(w) for w in line.split()[:3])
                verts.append((x + offset[0], y + offset[1], z + offset[2]))
            i += int(words[1])
        elif key == 'faces' and len(words) >= 2:
            for line in lines[i:i + int(words[1])]:
                a, b, c = (int(w) for w in line.split()[:3])
                tris.append((verts[a], verts[b], verts[c]))
            i += int(words[1])
    return tris


def parse_set(text):
    """A tileset's (.set) Transition height and its tiles' models: (transition, {tile id: model})."""
    section, transition, models = '', 5.0, {}
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('['):
            section = line.strip('[]').upper()
        elif '=' in line:
            key, _, value = line.partition('=')
            key = key.strip().lower()
            if section == 'GENERAL' and key == 'transition':
                transition = float(value)
            elif section.startswith('TILE') and section[4:].isdigit() and key == 'model':
                models[int(section[4:])] = value.strip().lower()
    return transition, models


class Ground:
    """An area's ground height at a point, from its tiles' walkmeshes: tiles is [(model, orientation, height level)]
    row by row from the south-west corner, woks {model: parse_wok's triangles}. Every walkmesh face counts, walkable
    or not (water, cliffs), as the camera clears them all."""

    def __init__(self, width, tiles, transition, woks):
        self.width, self.tiles, self.transition, self.woks = width, tiles, transition, woks

    def height(self, x, y):
        i, j = math.floor(x / TILE), math.floor(y / TILE)
        n = j * self.width + i
        if not (0 <= i < self.width and 0 <= n < len(self.tiles)):
            return None
        model, turn, level = self.tiles[n]
        # Into the tile's own frame: centred, turned back.
        u, v = x - (i + 0.5) * TILE, y - (j + 0.5) * TILE
        for _ in range(turn % 4):
            u, v = v, -u
        best = None
        for (ax, ay, az), (bx, by, bz), (cx, cy, cz) in self.woks.get(model, ()):
            den = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            if abs(den) < 1e-12:
                continue
            l1 = ((by - cy) * (u - cx) + (cx - bx) * (v - cy)) / den
            l2 = ((cy - ay) * (u - cx) + (ax - cx) * (v - cy)) / den
            l3 = 1 - l1 - l2
            if min(l1, l2, l3) >= -1e-6:
                z = l1 * az + l2 * bz + l3 * cz
                best = z if best is None else max(best, z)
        return None if best is None else best + level * self.transition


def area_ground(game, erfs, dirs, are, work):
    """The area's Ground from its tileset and walkmeshes (the game's, the module's haks', the module's), or a string
    saying why there is none."""
    tileset = are.get('Tileset', {}).get('value', '')
    width = are.get('Width', {}).get('value', 0)
    tiles = are.get('Tile_List', {}).get('value', [])
    folder = os.path.join(work, 'ground')
    os.makedirs(folder, exist_ok=True)

    def extract(names):
        subprocess.run(['nwn_resman_extract', '--quiet', '--root', game] +
                       (['--erfs', ','.join(erfs)] if erfs else []) + (['--dirs', ','.join(dirs)] if dirs else []) +
                       ['-d', folder] + names, capture_output=True)

    def read(name):
        try:
            with open(os.path.join(folder, name), encoding='latin-1') as f:
                return f.read()
        except OSError:
            return None

    extract([tileset + '.set'])
    text = read(tileset + '.set')
    if text is None:
        return f'its tileset {tileset} was not found'
    transition, models = parse_set(text)
    placed = [(models.get(t['Tile_ID']['value'], ''), t['Tile_Orientation']['value'], t['Tile_Height']['value'])
              for t in tiles]
    wanted = sorted({m for m, _, _ in placed if m})
    extract([m + '.wok' for m in wanted])
    woks = {m: parse_wok(read(m + '.wok') or '') for m in wanted}
    if not any(woks.values()):
        return 'no walkmesh of its tiles was found'
    return Ground(width, placed, transition, woks)


# ---------------------------------------------------------------- flights

# The flight's carrier runs at creaturespeed.2da row 8 (DM_Fast: 11 m/s running), slowed or sped up by up to 99% with
# movement speed effects: from about 0.11 to 21.9 m/s (a slower leg waits instead). The game caps those effects at 0.125
# and 1.5 times (ruleset.2da), so the module copy carries its own ruleset.2da with FLIGHT_CAPS: under the game's floor
# of 1.4 m/s, a slow flight's carrier ran ahead and reached its last key with half the flight to go.
FLIGHT_RATE = 8
FLIGHT_RUN = 11.0
FLIGHT_MAX_SPEED = FLIGHT_RUN * 1.99
FLIGHT_CAPS = {'MOVEMENT_SPEED_PENALTY_CAP': '0.01f', 'MOVEMENT_SPEED_BONUS_DEFAULT_CAP': '2.0f'}
# A camera transition (SetCameraFacing's nTransitionType n) moves the camera at speeds measured off screen on a GTX 1050
# (from the picture's motion): it turns at a steady TURN_RATE * n ** 1.5 degrees a second (n 2: 0.65, n 5: 2.6, n 20:
# about 16), tilts at about PITCH_RATE * n degrees a second (n 20: 4, n 60: 12) and moves in or out at about
# DIST_RATE * (n / 20) ** 0.63 metres a second (n 20: 2, n 60: 4). The tilt and distance measures are rough.
TURN_RATE = 0.23
PITCH_RATE = 0.2
DIST_RATE = 2.0
# SetCameraLimits: the farthest the camera may be from what it follows.
FLIGHT_MAX_DIST = 40.0
# A crane's camera is set this often (seconds): twice a frame of the 30 a second recorded, so every frame has one.
CRANE_STEP = 1 / 60
# At most this many seconds of crane in a flight: dir_load schedules every frame as the flight starts, in one script
# run, which has a limited number of instructions.
CRANE_MAX = 120
FLIGHT_KEY_KEYS = {'t', 'at', 'height', 'distance', 'pitch', 'heading', 'lookAt', 'pivot'}
FLIGHT_KEYS = {'area', 'name', 'keys', 'pivot', 'ease', 'step', 'nightfall', 'looks', 'ramp'}
# How many rising speeds a camera move starts with (plan_flight).
RAMP_STEPS = 3
# A flight's eye keeps at least this many metres over the ground under it (--clearance); where its path would dip
# lower it is lifted (the pivot raised, so the picture rises without tilting), the lift rising and settling over
# LIFT_EASE seconds, set every LIFT_STEP as a crane is. The ground is sampled every LIFT_SAMPLE seconds of the flight.
FLIGHT_CLEARANCE = 1.0
LIFT_EASE = 2.0
LIFT_STEP = 1 / 60
LIFT_SAMPLE = 0.025


def _point(v):
    return isinstance(v, list) and len(v) == 2 and all(isinstance(c, (int, float)) and not isinstance(c, bool)
                                                       for c in v)


def _number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def load_flight(path):
    """A flight file (README.md "Flights"), checked: dies naming what is wrong."""
    try:
        with open(path, encoding='utf-8') as fh:
            spec = json.load(fh)
    except (OSError, ValueError) as e:
        die(f'--flight {path}: {e}')
    if not isinstance(spec, dict):
        die(f'--flight {path}: expected an object with "area" and "keys"')
    unknown = set(spec) - FLIGHT_KEYS
    if unknown:
        die(f'--flight {path}: keys nwn-director doesn\'t know: {", ".join(sorted(unknown))}')
    if not isinstance(spec.get('area'), str) or not spec['area'].strip():
        die(f'--flight {path}: "area" is the area\'s resref or tag')
    keys = spec.get('keys')
    if not isinstance(keys, list) or len(keys) < 2:
        die(f'--flight {path}: "keys" needs at least two keyframes')
    last = None
    for i, k in enumerate(keys):
        where_ = f'--flight {path}: key {i}'
        if not isinstance(k, dict):
            die(f'{where_}: expected an object')
        bad = set(k) - FLIGHT_KEY_KEYS
        if bad:
            die(f'{where_}: keys nwn-director doesn\'t know: {", ".join(sorted(bad))}')
        if not _number(k.get('t')) or (last is not None and k['t'] <= last) or k['t'] < 0:
            die(f'{where_}: "t" is seconds from the start, rising from key to key')
        last = k['t']
        if not _point(k.get('at')):
            die(f'{where_}: "at" is [x, y] in metres')
        if not _number(k.get('pitch')) or not 1 <= k['pitch'] <= 89:
            die(f'{where_}: "pitch" is 1 (looking straight down) to 89 (level)')
        if ('height' in k) == ('distance' in k):
            die(f'{where_}: give the camera\'s "height" over the ground or its "distance", one of them')
        if not _number(k.get('height', k.get('distance'))):
            die(f'{where_}: "height" and "distance" are metres')
        if 'heading' in k and 'lookAt' in k:
            die(f'{where_}: give "heading" or "lookAt", not both')
        if 'heading' in k and not _number(k['heading']):
            die(f'{where_}: "heading" is degrees, 0 east, 90 north')
        if 'lookAt' in k and not _point(k['lookAt']):
            die(f'{where_}: "lookAt" is [x, y] in metres')
        if 'pivot' in k and (not _number(k['pivot']) or not 0 <= k['pivot'] <= 30):
            die(f'{where_}: "pivot" is metres over the carrier, 0 to 30')
    if keys[0]['t'] != 0:
        die(f'--flight {path}: the first key is at "t": 0')
    for name, lo, hi in (('pivot', 0.0, 30.0), ('ease', 0.0, None), ('step', 0.5, 30.0), ('ramp', 0.0, 10.0)):
        if name in spec and (not _number(spec[name]) or spec[name] < lo or (hi is not None and spec[name] > hi)):
            die(f'--flight {path}: "{name}" is a number from {lo}' + (f' to {hi}' if hi else ''))
    if 'nightfall' in spec and (not _number(spec['nightfall']) or not 0 < spec['nightfall'] < keys[-1]['t']):
        die(f'--flight {path}: "nightfall" is seconds into the flight, before its last key')
    if spec.get('ease', 0) * 2 > keys[-1]['t']:
        die(f'--flight {path}: "ease" is at most half the flight')
    if 'looks' in spec and (not isinstance(spec['looks'], list) or not spec['looks'] or
                            not all(isinstance(x, str) for x in spec['looks'])):
        die(f'--flight {path}: "looks" is a list of looks\' ids (or "none"), filmed once each')
    if 'name' in spec and not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', str(spec['name'])):
        die(f'--flight {path}: "name" is letters, digits, - and _')
    return spec


def _eased_time(t, total, ease):
    """The flight's clock with its start and end eased: speed rises evenly from 0 over the first `ease` seconds and
    falls to 0 over the last, and the eased clock still runs from 0 to total."""
    if ease <= 0:
        return t
    if t < ease:
        w = t * t / (2 * ease)
    elif t > total - ease:
        w = total - ease - (total - t) ** 2 / (2 * ease)
    else:
        w = t - ease / 2
    return w * total / (total - ease)


def _catmull(p0, p1, p2, p3, u):
    """A point of the Catmull-Rom curve through p1 (u 0) and p2 (u 1)."""
    return tuple(0.5 * (2 * b + (-a + c) * u + (2 * a - 5 * b + 4 * c - d) * u * u + (-a + 3 * b - 3 * c + d) * u ** 3)
                 for a, b, c, d in zip(p0, p1, p2, p3))


def flight_position(keys, t):
    """Where the carrier is at flight time t (not eased): on a smooth curve through the keys' points, reaching each at
    its time."""
    pts = [tuple(k['at']) for k in keys]
    times = [k['t'] for k in keys]
    if t >= times[-1]:
        return pts[-1]
    i = max(j for j in range(len(times)) if times[j] <= t)
    u = (t - times[i]) / (times[i + 1] - times[i])
    p0 = pts[i - 1] if i > 0 else tuple(2 * a - b for a, b in zip(pts[0], pts[1]))
    p3 = pts[i + 2] if i + 2 < len(pts) else tuple(2 * a - b for a, b in zip(pts[-1], pts[-2]))
    return _catmull(p0, pts[i], pts[i + 1], p3, u)


def flight_curve(keys, per=60):
    """The carrier's path as a dense polyline along the curve through the keys' points: (points, arc lengths, the arc
    length at each key)."""
    pts, at_keys = [], [0.0]
    for i in range(len(keys) - 1):
        a, b = keys[i]['t'], keys[i + 1]['t']
        for j in range(per):
            pts.append(flight_position(keys, a + (b - a) * j / per))
    pts.append(tuple(keys[-1]['at']))
    arc = [0.0]
    for p, q in zip(pts, pts[1:]):
        arc.append(arc[-1] + math.dist(p, q))
    at_keys = [arc[i * per] for i in range(len(keys))]
    return pts, arc, at_keys


def _along(pts, arc, s):
    """The point arc length s along the polyline."""
    if s <= 0:
        return pts[0]
    if s >= arc[-1]:
        return pts[-1]
    lo, hi = 0, len(arc) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        lo, hi = (mid, hi) if arc[mid] <= s else (lo, mid)
    u = (s - arc[lo]) / max(arc[hi] - arc[lo], 1e-9)
    return tuple(a + (b - a) * u for a, b in zip(pts[lo], pts[hi]))


def flight_distance(keys, ease, blend=4.0, dt=0.05):
    """How far along its path the carrier is at each dt of the flight: each stretch between keys at its own steady
    speed, the changes of speed at the keys blended over `blend` seconds, and the start and end eased (_eased_time).
    Returns (times, distances, the path's length)."""
    pts, arc, at_keys = flight_curve(keys)
    total = keys[-1]['t']
    n = int(round(total / dt))
    times = [i * dt for i in range(n + 1)]
    speeds = []
    for t in times[:-1]:
        i = max(j for j in range(len(keys) - 1) if keys[j]['t'] <= t + 1e-9) if t < total else len(keys) - 2
        speeds.append((at_keys[i + 1] - at_keys[i]) / (keys[i + 1]['t'] - keys[i]['t']))
    w = max(1, int(round(blend / dt)))
    for _ in range(2):   # twice: a triangular blend
        sm = []
        for i in range(len(speeds)):
            lo, hi = max(0, i - w // 2), min(len(speeds), i + w // 2 + 1)
            sm.append(sum(speeds[lo:hi]) / (hi - lo))
        speeds = sm
    dist = [0.0]
    for v in speeds:
        dist.append(dist[-1] + v * dt)
    scale = arc[-1] / dist[-1] if dist[-1] > 0 else 0.0
    dist = [x * scale for x in dist]
    # The eased clock: distance at eased time.
    eased = []
    for t in times:
        te = _eased_time(t, total, ease)
        k = min(int(te / dt), n - 1)
        u = (te - k * dt) / dt
        eased.append(dist[k] + (dist[k + 1] - dist[k]) * u)
    return times, eased, (pts, arc)


def _turns(a, b):
    """The smaller turn from heading a to heading b, degrees (-180 to 180)."""
    return (b - a + 180) % 360 - 180


def camera_speed(turn, seconds, tilt=0.0, move=0.0):
    """The SetCameraFacing transition (nTransitionType, 1 to 100) that turns `turn` degrees, tilts `tilt` degrees and
    moves the camera `move` metres nearer or farther in about `seconds`: the fastest any of them needs (the others
    then arrive early and hold)."""
    if seconds <= 0:
        return 0
    n = max((abs(turn) / seconds / TURN_RATE) ** (2 / 3), abs(tilt) / seconds / PITCH_RATE,
            20 * (abs(move) / seconds / DIST_RATE) ** (1 / 0.63))
    return max(1, min(100, round(n)))


def flight_eye(at, base, heading, dist, pitch):
    """The eye of a camera following a point `base` metres high over `at` (x, y): behind it, away from where it
    looks, and above it."""
    out = dist * math.sin(math.radians(pitch))
    return (at[0] - out * math.cos(math.radians(heading)), at[1] - out * math.sin(math.radians(heading)),
            base + dist * math.cos(math.radians(pitch)))


def simulate_cams(cams, cranes, times):
    """(heading, distance, pitch) the camera has at each of times (rising) as the engine moves it: each move from
    where the camera is towards its target at its transition's speed (camera_speed's rates), holding once there; a
    crane's frames set it outright."""
    state = [cams[0]['dir'], cams[0]['dist'], cams[0]['pitch']]
    target, speed, nxt, out, last = list(state), 0, 1, [], times[0] if times else 0.0
    for t in times:
        crane = next((c for c in cranes if c['t0'] <= t <= c['t1']), None)
        if crane:
            u = (t - crane['t0']) / max(crane['t1'] - crane['t0'], 1e-9)
            e = u * u * (3 - 2 * u)
            state = [(crane['dir0'] + crane['turn'] * e) % 360, crane['dist0'] + (crane['dist1'] - crane['dist0']) * e,
                     crane['pitch0'] + (crane['pitch1'] - crane['pitch0']) * e]
            target, speed = list(state), 0
        else:
            dt = t - last
            while nxt < len(cams) and cams[nxt]['t'] <= t + 1e-9:
                target, speed = [cams[nxt]['dir'], cams[nxt]['dist'], cams[nxt]['pitch']], cams[nxt]['speed']
                nxt += 1
            if speed:
                turn = _turns(state[0], target[0])
                step = TURN_RATE * speed ** 1.5 * dt
                state[0] = (state[0] + max(-step, min(step, turn))) % 360
                for k, rate in ((1, DIST_RATE * (speed / 20) ** 0.63), (2, PITCH_RATE * speed)):
                    d = target[k] - state[k]
                    state[k] += max(-rate * dt, min(rate * dt, d))
        last = t
        out.append(tuple(state))
    return out


def lift_profile(need, per_second, ease=LIFT_EASE):
    """A smooth lift at least `need` everywhere (samples, per_second of them a second): each need held for `ease`
    seconds either side, then smoothed over the same span with a raised cosine, so a lift rises and settles over
    `ease` seconds and two crests close together make one lift, not a bob between them."""
    n, w = len(need), max(1, int(round(ease * per_second)))
    held = [max(need[max(0, i - w):i + w + 1]) for i in range(n)]
    kernel = [0.5 + 0.5 * math.cos(math.pi * k / (w + 1)) for k in range(-w, w + 1)]
    total = sum(kernel)
    return [max(0.0, sum(kernel[k + w] * held[min(n - 1, max(0, i + k))] for k in range(-w, w + 1)) / total)
            for i in range(n)]


def _sampled(times, values, t):
    """values (at rising, evenly spaced times) at t, straight between samples."""
    if not times or t <= times[0]:
        return values[0] if values else 0.0
    if t >= times[-1]:
        return values[-1]
    gap = times[1] - times[0]
    i = min(len(times) - 2, int((t - times[0]) / gap))
    u = (t - times[i]) / gap
    return values[i] + (values[i + 1] - values[i]) * u


def flight_clock(nightfall, hours):
    """The hour the cameraman enters a flight's area at (dusk), and the clock to set as it rolls so that night falls
    `nightfall` seconds in: the client turns an area to night only as the clock runs into it (as for a dawn look)."""
    secs = hours.get('minutes', 2) * 60
    if nightfall >= secs:
        die(f'"nightfall" is less than a game hour here ({secs} s)')
    night = (hours['dusk'] + 1) % 24
    back = int(math.ceil(nightfall))
    minute, second = divmod(secs - back, 60)
    return hours['dusk'], {'hour': (night - 1) % 24, 'minute': minute, 'second': second}


def plan_flight(spec, git=None, stills=0, ground=None, clearance=FLIGHT_CLEARANCE):
    """A flight as dir_load films it (a shot of kind flight): the carrier's legs, a step of seconds each, at the
    speeds its eased path asks for, and the camera's moves, one per key, each timed to arrive at the next key. With
    stills, also its "poses": that many stills' carrier and camera, evenly in time from the first key to the last.
    With ground (a Ground), the eye is kept `clearance` metres over it the whole way: "lifts" (the pivot, frame by
    frame, where it is raised), "lifted" (each lift, for the logs)."""
    keys = spec['keys']
    total = float(keys[-1]['t'])
    ease = float(spec.get('ease', 3.0))
    step = float(spec.get('step', 1.0))
    pivot = float(spec.get('pivot', 2.0))
    ramp = float(spec.get('ramp', 2.0))
    name = spec.get('name') or f'{spec["area"]}-flight'
    start = flight_position(keys, 0.0)
    times, dist, (pts, arc) = flight_distance(keys, ease)
    gap = times[1] - times[0]
    along = dist    # (dist is a camera's distance further down)
    legs, here, t = [], start, 0.0
    while t < total - 1e-6:
        dt = min(step, total - t)
        there = _along(pts, arc, dist[min(len(dist) - 1, int(round((t + dt) / gap)))])
        v = math.dist(here, there) / dt
        if v > FLIGHT_MAX_SPEED:
            die(f'flight {name}: the carrier would have to move {v:.1f} m/s around {t:.0f} s '
                f'(at most {FLIGHT_MAX_SPEED:.1f}): give its keys more time')
        if v < 0.06:
            legs.append({'wait': round(dt, 2)})
        else:
            # Its pace is worked out in the game when the leg is due (Dir_PaceFor), from where the carrier really is.
            legs.append({'to': [round(c, 2) for c in there], 'secs': round(dt, 2)})
        here, t = there, t + dt

    def pivot_at(t):
        # A key's own pivot, else the one before it (else the flight's); between two that differ it eases (smoothstep).
        pv = [(float(k['t']), float(k.get('pivot', pivot))) for k in keys]
        for i in range(1, len(pv)):
            if 'pivot' not in keys[i]:
                pv[i] = (pv[i][0], pv[i - 1][1])
        for (ta, ha), (tb, hb) in zip(pv, pv[1:]):
            if ta <= t <= tb:
                u = (t - ta) / (tb - ta)
                return ha + (hb - ha) * u * u * (3 - 2 * u)
        return pv[-1][1]

    def camera(k):
        p = flight_position(keys, k['t'])
        if 'lookAt' in k:
            heading = math.degrees(math.atan2(k['lookAt'][1] - p[1], k['lookAt'][0] - p[0])) % 360
        elif 'heading' in k:
            heading = k['heading'] % 360
        else:   # along the way the carrier goes
            q = flight_position(keys, min(total, k['t'] + 0.5)) if k['t'] < total else \
                flight_position(keys, total - 0.5)
            heading = math.degrees(math.atan2(q[1] - p[1], q[0] - p[0])) % 360 if k['t'] < total else \
                math.degrees(math.atan2(p[1] - q[1], p[0] - q[0])) % 360
        dist = k['distance'] if 'distance' in k else \
            (k['height'] - pivot_at(k['t'])) / math.cos(math.radians(k['pitch']))
        if not 1.0 <= dist <= FLIGHT_MAX_DIST:
            die(f'flight {name}: key at {k["t"]} s puts the camera {dist:.1f} m from the carrier (1 to '
                f'{FLIGHT_MAX_DIST:.0f}): lower its height, raise its pitch or the pivot')
        return float(round(heading, 1)), float(round(dist, 2)), float(k['pitch'])

    cams = [dict(zip(('dir', 'dist', 'pitch'), camera(keys[0])), t=0.0, speed=0)]
    prev = cams[0]
    cranes = []
    for a, b in zip(keys, keys[1:]):
        heading, dist, pitch = camera(b)
        if abs(pivot_at(a['t']) - pivot_at(b['t'])) > 1e-6:
            # A crane (the pivot changes): the engine's transitions would each arrive on their own time and stop dead,
            # so dir_load sets the camera every CRANE_STEP instead, direction, distance, pitch and pivot together, all
            # eased by the pivot's own smoothstep (as Gestalt's GestaltCameraCraneSmooth does).
            cranes.append({'t0': float(a['t']), 't1': float(b['t']), 'step': round(CRANE_STEP, 5),
                           'dir0': prev['dir'], 'turn': round(_turns(prev['dir'], heading), 2),
                           'dist0': prev['dist'], 'dist1': dist, 'pitch0': prev['pitch'], 'pitch1': pitch,
                           'h0': round(pivot_at(a['t']), 3), 'h1': round(pivot_at(b['t']), 3)})
            prev = {'dir': heading, 'dist': dist, 'pitch': pitch}
            continue
        span = b['t'] - a['t']
        # A transition starts at full speed, which showed as a lurch at each key: the move starts in RAMP_STEPS steps
        # of rising speed over its first `ramp` seconds (each a new SetCameraFacing to the same target), and its full
        # speed makes up the time the slow start lost.
        lead = min(ramp, span / 4)
        speed = camera_speed(_turns(prev['dir'], heading), span - lead / 2, pitch - prev['pitch'], dist - prev['dist'])
        target = {'dir': heading, 'dist': dist, 'pitch': pitch}
        if lead > 0 and speed > 2:
            for j in range(RAMP_STEPS):
                cams.append({'t': round(a['t'] + lead * j / RAMP_STEPS, 2), **target,
                             'speed': max(1, round(speed * (j + 1) / (RAMP_STEPS + 1)))})
            cams.append({'t': round(a['t'] + lead, 2), **target, 'speed': speed})
        else:
            cams.append({'t': float(a['t']), **target, 'speed': speed})
        prev = cams[-1]
    if sum(c['t1'] - c['t0'] for c in cranes) > CRANE_MAX:
        die(f'flight {name}: more than {CRANE_MAX} s of crane (keys whose pivots differ from the key before): '
            'give fewer keys their own pivot')
    keycams = [camera(k) for k in keys]

    def carrier_at(t):
        return _along(pts, arc, along[min(len(along) - 1, int(round(t / gap)))])

    def eased_cam(t):
        # The camera between the keys' cameras either side, eased (smoothstep) as a crane's is.
        i = max(j for j in range(len(keys) - 1) if keys[j]['t'] <= t + 1e-9) if t < total else len(keys) - 2
        u = min(1.0, max(0.0, (t - keys[i]['t']) / (keys[i + 1]['t'] - keys[i]['t'])))
        e = u * u * (3 - 2 * u)
        (h0, d0, p0), (h1, d1, p1) = keycams[i], keycams[i + 1]
        return (h0 + _turns(h0, h1) * e) % 360, d0 + (d1 - d0) * e, p0 + (p1 - p0) * e

    # Clearance: the eye along the flight, both as the engine's transitions move it (the video) and as the keys'
    # cameras eased (the stills), checked against the ground under it; the lift is the most either needs.
    ts, lift, lifts, lifted = [0.0], [0.0], [], []
    if ground:
        n = int(total / LIFT_SAMPLE)
        ts = [i * LIFT_SAMPLE for i in range(n + 1)] + ([total] if total - n * LIFT_SAMPLE > 1e-6 else [])
        ts = [i * total / (len(ts) - 1) for i in range(len(ts))]
        need, low = [], []
        for t, sim in zip(ts, simulate_cams(cams, cranes, ts)):
            p = carrier_at(t)
            gz = ground.height(*p)
            worst, where = 0.0, None
            if gz is not None:
                for cam in (sim, eased_cam(t)):
                    eye = flight_eye(p, gz + pivot_at(t), *cam)
                    ez = ground.height(eye[0], eye[1])
                    if ez is not None and ez + clearance - eye[2] > worst:
                        worst, where = ez + clearance - eye[2], eye
            need.append(worst)
            low.append(where)
        lift = lift_profile(need, (len(ts) - 1) / total if total else 1.0)
        i = 0
        while i < len(ts):
            if lift[i] < 0.005:
                i += 1
                continue
            j = i
            while j + 1 < len(ts) and lift[j + 1] >= 0.005:
                j += 1
            k = max(range(i, j + 1), key=lambda m: need[m])
            lifted.append({'from': round(ts[i], 2), 'to': round(ts[j], 2), 'most': round(max(lift[i:j + 1]), 2),
                           'at': round(ts[k], 2), 'short': round(need[k], 2),
                           'eye': [round(c, 2) for c in low[k]] if low[k] else None})
            # Frame by frame over the lift; a crane's frames carry it themselves (its own "lift").
            frames = [ts[i] + f * LIFT_STEP for f in range(int((ts[j] - ts[i]) / LIFT_STEP) + 1)]
            run = []
            for t in frames + [None]:
                if t is not None and not any(c['t0'] <= t <= c['t1'] for c in cranes):
                    run.append(t)
                elif run:
                    lifts.append({'t0': round(run[0], 4), 'step': round(LIFT_STEP, 5),
                                  'h': [round(pivot_at(u) + _sampled(ts, lift, u), 3) for u in run]})
                    run = []
            i = j + 1
        for c in cranes:
            frames = int(round((c['t1'] - c['t0']) / c['step']))
            extra = [round(_sampled(ts, lift, c['t0'] + (c['t1'] - c['t0']) * f / max(frames, 1)), 3)
                     for f in range(1, frames + 1)]
            if any(extra):
                c['lift'] = extra
    if sum(c['t1'] - c['t0'] for c in cranes) + sum(len(x['h']) * x['step'] for x in lifts) > CRANE_MAX:
        die(f'flight {name}: more than {CRANE_MAX} s of crane and lift together (keys whose pivots differ, and '
            'stretches lifted over the ground): give fewer keys their own pivot, or keep the camera higher')
    if stills:
        def pose(t):
            # The carrier where the eased path has it at t; the camera as eased_cam: the transitions the video uses
            # arrive at about the same place.
            p = carrier_at(t)
            heading, dist, pitch = eased_cam(t)
            return {'t': round(t, 2), 'at': [round(c, 2) for c in p], 'dir': round(heading, 1),
                    'dist': round(dist, 2), 'pitch': round(pitch, 2),
                    'pivot': round(pivot_at(t) + _sampled(ts, lift, t), 3), 'lift': round(_sampled(ts, lift, t), 3)}

        poses = [pose(total * n / (stills - 1) if stills > 1 else 0.0) for n in range(stills)]
    shot = {'name': name, 'area': spec['area'], 'kind': 'flight', 'at': [round(c, 2) for c in start],
            'seconds': total, 'pivot': round(pivot_at(0.0) + lift[0], 2), 'run': FLIGHT_RUN, 'legs': legs,
            'cams': cams, 'cranes': cranes,
            'encounters': encounters(git, start) if git else []}
    if lifts:
        shot['lifts'] = lifts
    if ground:
        shot['lifted'] = lifted
    if stills:
        shot['poses'] = poses
    if 'nightfall' in spec:
        shot['nightfall'] = float(spec['nightfall'])
    return shot


# ---------------------------------------------------------------- looks

LOOKS_FILE = os.path.join(HERE, 'looks.json')
LOOK_KEYS = {'name', 'light', 'time', 'sky', 'fog', 'tileLight', 'weather', 'wind', 'mist', 'moon', 'takeFog',
             'lightning'}
LIGHT_KEYS = {'ambient', 'diffuse', 'fog', 'fogAmount', 'shadows', 'fogClip'}


def load_looks(path, skies=()):
    """The looks in path ({id: look}, README.md "Looks"), with skies (["LOOK=ROW", ...], from --sky) changing a look's
    skyboxes.2da row. Dies on a look or key it doesn't know, so a typing slip doesn't film the wrong light."""
    try:
        with open(path, encoding='utf-8') as fh:
            looks = json.load(fh)
    except (OSError, ValueError) as e:
        die(f'--looks {path}: {e}')
    for lid, look in looks.items():
        if not re.fullmatch(r'[a-z0-9-]+', lid):
            die(f'{path}: a look\'s id is lower case letters, digits and -, not {lid!r}')
        unknown = set(look) - LOOK_KEYS | set(look.get('light', {})) - LIGHT_KEYS
        if unknown:
            die(f'{path}: look {lid} has keys nwn-director doesn\'t know: {", ".join(sorted(unknown))}')
        if set(look.get('light', {})) != LIGHT_KEYS:
            die(f'{path}: look {lid} needs a light with {", ".join(sorted(LIGHT_KEYS))}')
    for sky in skies:
        lid, sep, row = sky.partition('=')
        if not sep or lid.strip() not in looks or not row.strip().isdigit() or int(row) > 255:
            die(f'--sky {sky}: expected LOOK=ROW, a look of {path} and a skyboxes.2da row (0 to 255)')
        looks[lid.strip()]['sky'] = int(row)
    return looks


def look_names(arg, looks):
    """The looks --look asks for, in order: ids of looks, or none (as filmed without a look: 10:00, clear)."""
    names = [n.strip() for n in (arg or '').split(',') if n.strip()]
    for n in names:
        if n != 'none' and n not in looks:
            die(f'--look {n}: no such look (there are {", ".join(sorted(looks))}, and none)')
    return [None if n == 'none' else n for n in dict.fromkeys(names)]


def nwscript_constants(text):
    """{name: value} of the integer constants in nwscript.nss's text."""
    return {m.group(1): int(m.group(2))
            for m in re.finditer(r'^\s*int\s+([A-Z][A-Z0-9_]*)\s*=\s*(-?\d+)\s*;', text, re.M)}


def look_hours(ifo):
    """{dawn, dusk, day, night}: the hour a look's time means in this module (its dawn and dusk hours), and minutes:
    its minutes per hour. Day is 10:00, as shots without a look, if that is day here; night is the middle of the
    night."""
    dawn = ifo.get('Mod_DawnHour', {}).get('value', 6)
    dusk = ifo.get('Mod_DuskHour', {}).get('value', 18)
    day = 10 if (10 - dawn) % 24 < (dusk - dawn) % 24 and 10 not in (dawn, dusk) else \
        (dawn + (dusk - dawn) % 24 // 2) % 24
    return {'dawn': dawn, 'dusk': dusk, 'day': day, 'night': (dusk + (dawn - dusk) % 24 // 2) % 24,
            'minutes': ifo.get('Mod_MinPerHour', {}).get('value', 2)}


def rgb(colour):
    """#rrggbb as a number, 0xRRGGBB (as SetFogColor takes it)."""
    if not isinstance(colour, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', colour):
        die(f'a look\'s colour is #rrggbb, not {colour!r}')
    return int(colour[1:], 16)


def bgr(colour):
    """#rrggbb as an .are stores colours: 0xBBGGRR."""
    n = rgb(colour)
    return ((n & 0xff) << 16) | (n & 0xff00) | (n >> 16)


TIMES = ('dawn', 'day', 'dusk', 'night')


def clock(time_, hours, what='--time'):
    """A time (dawn, day, dusk, night, or an hour 0 to 23) as a shot's clock: {"hour"}, and for dawn "runInto". Dies
    on anything else, saying what it was."""
    hour = hours[time_] if time_ in TIMES else time_
    if not isinstance(hour, int) or isinstance(hour, bool) or not 0 <= hour <= 23:
        die(f'{what} is dawn, day, dusk, night or an hour (0 to 23), not {time_!r}')
    out = {'hour': hour}
    if time_ == 'dawn':
        # The client shows the dawn sky only as the clock runs into dawn: entering at dawn shows the day's. So the
        # cameraman enters at dawn (the tiles' day and night follow the hour the area is entered in), and as the camera
        # rolls the clock goes back to two seconds before it (dir_load).
        out['runInto'] = {'hour': (hour - 1) % 24, 'minute': hours.get('minutes', 2) - 1, 'second': 58}
    return out


def parse_times(text):
    """--time's list: names as they are, hours as numbers. Dies on anything else."""
    times = []
    for t in text.split(','):
        t = t.strip().lower()
        if t in TIMES:
            pass
        elif t.isascii() and t.isdigit() and 0 <= int(t) <= 23:
            t = int(t)
        else:
            die(f'--time {text}: dawn, day, dusk, night or an hour (0 to 23), comma-separated')
        if t not in times:
            times.append(t)
    return times


def shots_at_times(shot, times, hours):
    """The shot once at each --time (none: as it is), its time added to its name when there are several. A shot in a
    look, or a flight with its own nightfall, keeps its own time."""
    if not times or 'look' in shot or 'runInto' in shot:
        return [shot]
    return [{**shot, **clock(t, hours), **({'name': f'{shot["name"]}-{t}'} if len(times) > 1 else {})}
            for t in times]


def look_script(lid, look, hours, consts):
    """A look as dir_load reads it (a shot's "look"): the time as an hour, colours as numbers, nwscript.nss constants'
    names as their values. Only what the look has: dir_load leaves the rest as it is."""
    def const(v, what):
        if isinstance(v, int) and not isinstance(v, bool):
            return v
        if isinstance(v, str) and v in consts:
            return consts[v]
        die(f'look {lid}: {what} is a number or an nwscript.nss constant, not {v!r}')

    out = {'id': lid, **clock(look.get('time', 'day'), hours, f'look {lid}: time')}
    if 'sky' in look:
        out['sky'] = const(look['sky'], 'sky')
    if 'fog' in look:
        fog = look['fog']
        out['fog'] = {'color': rgb(fog['color']), 'amount': int(fog.get('amount', -1)),
                      'fade': float(fog.get('fade', 0.0))}
    if 'takeFog' in look:
        out['takeFog'] = rgb(look['takeFog'])
    if 'tileLight' in look:
        out['tileLight'] = const(look['tileLight'], 'tileLight')
    if 'weather' in look:
        out['weather'] = const(look['weather'], 'weather')
    if 'wind' in look:
        w = look['wind']
        x, y, z = (float(v) for v in w['direction'])
        out['wind'] = {'x': x, 'y': y, 'z': z, 'magnitude': float(w['magnitude']), 'yaw': float(w['yaw']),
                       'pitch': float(w['pitch'])}
    if 'mist' in look:
        m = look['mist']
        out['mist'] = {'water': const(m.get('water', -1), 'mist water'),
                       'hollow': const(m.get('hollow', -1), 'mist hollow'),
                       'max': int(m.get('max', 12)), 'range': float(m.get('range', 40))}
    if 'moon' in look:
        out['moon'] = {'light': const(look['moon']['light'], 'moon light'),
                       'height': float(look['moon'].get('height', 12))}
    if 'lightning' in look:
        lt = look['lightning']
        (e0, e1), (d0, d1) = lt.get('every', (4, 9)), lt.get('distance', (15, 30))
        out['lightning'] = {'effect': const(lt['effect'], 'lightning effect'), 'everyMin': float(e0),
                            'everyMax': float(max(e0, e1)), 'distMin': float(d0), 'distMax': float(max(d0, d1))}
    return out


def gff_set(data, field, kind, value):
    """Set a GFF field (nwn_gff JSON), keeping its type if it has one."""
    data[field] = {'type': data.get(field, {}).get('type', kind), 'value': value}


def look_are(are, look, resref):
    """An area's .are (nwn_gff JSON) as the copy a look is filmed in. No script sets an area's sun or moon colours,
    so the copy has the look's light, in both the sun's and the moon's: the time of day then changes only the sky. It
    cycles day and night, so the time picks the sky's dawn, day, dusk or night picture."""
    light = look['light']
    for p in ('Sun', 'Moon'):
        gff_set(are, f'{p}AmbientColor', 'dword', bgr(light['ambient']))
        gff_set(are, f'{p}DiffuseColor', 'dword', bgr(light['diffuse']))
        gff_set(are, f'{p}FogColor', 'dword', bgr(light['fog']))
        gff_set(are, f'{p}FogAmount', 'byte', int(light['fogAmount']))
        gff_set(are, f'{p}Shadows', 'byte', 1 if light['shadows'] else 0)
    gff_set(are, 'FogClipDist', 'float', float(light['fogClip']))
    gff_set(are, 'DayNightCycle', 'byte', 1)
    gff_set(are, 'IsNight', 'byte', 0)
    if isinstance(look.get('sky'), int):
        gff_set(are, 'SkyBox', 'byte', look['sky'])
    gff_set(are, 'ResRef', 'resref', resref)
    gff_set(are, 'Tag', 'cexostring', resref)
    return are


def copy_area(base, look, resref, unpacked):
    """A copy of the area at base (path without extension) for a look, as unpacked/resref.are, .git and .gic."""
    write_gff(look_are(gff(base + '.are'), look, resref), os.path.join(unpacked, resref + '.are'))
    for ext in ('.git', '.gic'):
        if os.path.exists(base + ext):
            shutil.copy(base + ext, os.path.join(unpacked, resref + ext))
    return os.path.join(unpacked, resref)


def shots_in_looks(shot, looks, table, hours, consts, copies):
    """The shot once in each look of looks (None: as it is), in filming order. A shot in a look is filmed in a copy of
    its area, one per area and look: copies ({(area, look): resref}) gets any new one, named dir_lk<n>."""
    out = []
    for lid in looks:
        if not lid:
            out.append(dict(shot))
            continue
        key = (shot['area'], lid)
        copies.setdefault(key, f'dir_lk{len(copies)}')
        out.append({**shot, 'area': copies[key], 'name': f'{shot["name"]}-{lid}',
                    'look': look_script(lid, table[lid], hours, consts)})
    return out


def game_constants(game, work):
    """nwscript.nss's integer constants, from the game."""
    run(['nwn_resman_extract', '--quiet', '--root', game, '--no-ovr', '-d', work, 'nwscript.nss'])
    with open(os.path.join(work, 'nwscript.nss'), encoding='utf-8', errors='replace') as fh:
        return nwscript_constants(fh.read())


# ---------------------------------------------------------------- the module copy

def set_var(ifo, name, kind, value):
    """Set a module variable in module.ifo's VarTable. kind: 1 int, 2 float, 3 string."""
    table = ifo.setdefault('VarTable', {'type': 'list', 'value': []})['value']
    table[:] = [v for v in table if v['Name']['value'] != name]
    vtype = {1: 'int', 2: 'float', 3: 'cexostring'}[kind]
    table.append({'__struct_id': 0,
                  'Name': {'type': 'cexostring', 'value': name},
                  'Type': {'type': 'dword', 'value': kind},
                  'Value': {'type': vtype, 'value': value}})


def add_anchor(game, work, git_path, x, y):
    """Place the anchor in an area: an invisible, scriptless creature (the base game's nw_commale)
    whose spawn script is dir_load, so the director starts while the module loads even if a
    framework takes over the module's own events first."""
    run(['nwn_resman_extract', '--quiet', '--root', game, '--no-ovr', '-d', work, 'nw_commale.utc'])
    anchor = gff(os.path.join(work, 'nw_commale.utc'))
    anchor.pop('__data_type', None)
    for key in list(anchor):
        if key.startswith('Script'):
            anchor[key]['value'] = ''
    anchor['ScriptSpawn']['value'] = 'dir_load'
    anchor['Appearance_Type']['value'] = 298
    anchor['Tag']['value'] = 'DIRECTOR_ANCHOR'
    anchor['Conversation']['value'] = ''
    anchor['__struct_id'] = 4
    for key, value in (('XPosition', x), ('YPosition', y), ('ZPosition', 0.0),
                       ('XOrientation', 1.0), ('YOrientation', 0.0)):
        anchor[key] = {'type': 'float', 'value': float(value)}
    git = gff(git_path)
    git.setdefault('Creature List', {'type': 'list', 'value': []})['value'].append(anchor)
    write_gff(git, git_path)


def flight_ruleset(game, work, unpacked):
    """ruleset.2da with the movement speed caps a flight's carrier needs (FLIGHT_CAPS): the module's own, else the
    game's (a hak's own ruleset.2da still wins over it)."""
    path = os.path.join(unpacked, 'ruleset.2da')
    if not os.path.exists(path):
        run(['nwn_resman_extract', '--quiet', '--root', game, '--no-ovr', '-d', work, 'ruleset.2da'])
        path = os.path.join(work, 'ruleset.2da')
    with open(path, encoding='latin-1') as fh:
        text = fh.read()
    with open(os.path.join(unpacked, 'ruleset.2da'), 'w', encoding='latin-1') as fh:
        fh.write(set_rules(text, FLIGHT_CAPS))


def set_rules(text, rules):
    """A ruleset.2da's text with the rows labelled in rules set to their values."""
    out = []
    for line in text.splitlines(keepends=True):
        cols = line.split()
        if len(cols) >= 3 and cols[1] in rules:
            line = line[:line.rindex(cols[2])] + rules[cols[1]] + line[line.rindex(cols[2]) + len(cols[2]):]
        out.append(line)
    return ''.join(out)


def write_gff(data, path):
    with open(path + '.json', 'w') as f:
        json.dump(data, f)
    run(['nwn_gff', '--quiet', '-i', path + '.json', '-l', 'json', '-o', path, '-k', 'gff'])
    os.remove(path + '.json')


def compile_event(game, unpacked, event, n):
    """An event's script: a script the module already has, by name, or the event's NWScript
    statements compiled now (against the base game, as void main() { ... }) into dir_ev<n>, so a
    mistake stops here with the compiler's message rather than in the middle of filming."""
    if re.fullmatch(r'[A-Za-z0-9_]{1,16}', event):
        if not os.path.exists(os.path.join(unpacked, event.lower() + '.ncs')):
            die(f'--event: the module has no compiled script named {event}')
        return event.lower()
    name = f'dir_ev{n}'
    src = os.path.join(unpacked, name + '.nss')
    with open(src, 'w') as f:
        f.write('void main()\n{\n' + event + '\n}\n')
    result = subprocess.run(['nwn_script_comp', '--quiet', '--root', game, '-o',
                             os.path.join(unpacked, name + '.ncs'), src], capture_output=True, text=True)
    os.remove(src)
    if result.returncode != 0 or not os.path.exists(os.path.join(unpacked, name + '.ncs')):
        die(f'--event code does not compile:\n  {event}\n' + (result.stdout + result.stderr).strip())
    return name


def stills_db(db_dir):
    """A fresh count of stills saved, db_dir/director.sqlite3, which dir_load reads (SqlPrepareQueryCampaign
    "director") to know when to turn to the next angle and take_stills adds to. Writable by the server's user too
    (another user in its container). Returns its path."""
    os.makedirs(db_dir, exist_ok=True)
    os.chmod(db_dir, 0o777)
    path = os.path.join(db_dir, 'director.sqlite3')
    if os.path.exists(path):
        os.remove(path)
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE stills (n INTEGER)')
        db.execute('INSERT INTO stills VALUES (0)')
    os.chmod(path, 0o666)
    return path


def prepare(args, game, work):
    """Copy the module with dir_load as its OnModuleLoad, the shots in module variables, and a copy of an area for
    each look it is filmed in. Returns the copy's path."""
    unpacked = os.path.join(work, 'module')
    log(f'unpacking {args.module}')
    unpack(args.module, unpacked)
    ours = [os.path.basename(f) for f in glob.glob(os.path.join(unpacked, 'dir_*.*'))
            if re.fullmatch(r'dir_(load|ev\d+)\.ncs|dir_lk\d+\.are|dir_act\d+\.utc|dir_flat\.are',
                            os.path.basename(f))]
    if ours:
        die(f'the module already has files named like nwn-director\'s: {", ".join(ours)}')

    ifo_path = os.path.join(unpacked, 'module.ifo')
    ifo = gff(ifo_path)
    areas = area_files(unpacked)
    tags = {}
    shots = []
    looks = getattr(args, 'looks', None) or [None]
    # A flight may name its own looks (its file's "looks"), in place of --look.
    own = {id(spec): look_names(','.join(spec['looks']), args.look_table)
           for kind, _, spec, _ in args.shot_specs if kind == 'flight' and 'looks' in spec}
    consts = game_constants(game, work) if any(looks) or any(any(v) for v in own.values()) else {}
    copies = {}   # (area, look) -> the copy's resref
    actors = 0
    grounds = {}  # area -> its Ground (or why there is none), for flights
    for spec in args.shot_specs:
        kind, area, where_, event = spec
        if kind == 'actor' and area is None:
            if FLAT_AREA not in areas:
                areas[FLAT_AREA] = flat_area(unpacked)
                ifo.setdefault('Mod_Area_list', {'type': 'list', 'value': []})['value'].append(
                    {'__struct_id': 6, 'Area_Name': {'type': 'resref', 'value': FLAT_AREA}})
            area = FLAT_AREA
            where_ = {**where_, 'area': f'{FLAT_AREA}@{FLAT_SIZE * 5 - ACTOR_LENGTH / 2},{FLAT_SIZE * 5}/0'}
        area = area_by_name(area, areas, tags)
        git = gff(areas[area] + '.git')
        if event:
            event = compile_event(game, unpacked, event, len(shots))
        if kind == 'actor':
            template = f'dir_act{actors}'
            actors += 1
            write_gff(actor_creature(actor_base(game, work, where_), where_), os.path.join(unpacked, template + '.utc'))
            shot = actor_shot(area, git, where_, where_['area'].partition('@')[2], template)
        elif kind == 'flight':
            clearance = getattr(args, 'clearance', FLIGHT_CLEARANCE)
            if area not in grounds:
                haks = [os.path.join(args.hak_dir, h['Mod_Hak']['value'] + '.hak')
                        for h in ifo.get('Mod_HakList', {}).get('value', [])]
                grounds[area] = area_ground(game, [h for h in reversed(haks) if os.path.exists(h)], [unpacked],
                                            gff(areas[area] + '.are'), work)
                if isinstance(grounds[area], str):
                    log(f'{area}: the ground could not be read ({grounds[area]}): flights there are not kept '
                        'clear of it')
            ground = grounds[area] if not isinstance(grounds[area], str) else None
            shot = plan_flight({**where_, 'area': area}, git, getattr(args, 'stills', 0), ground, clearance)
            for lf in shot.get('lifted', []):
                log(f"flight {shot['name']}: the camera lifted up to {lf['most']:.2f} m from {lf['from']:.1f} to "
                    f"{lf['to']:.1f} s ({lf['short']:.2f} m too low at {lf['at']:.1f} s" +
                    (f", the eye at {lf['eye'][0]:.1f},{lf['eye'][1]:.1f})" if lf['eye'] else ')'))
            if 'nightfall' in shot:
                shot['hour'], shot['runInto'] = flight_clock(shot.pop('nightfall'), look_hours(ifo))
        else:
            shot = walk_shot(area, git) if kind == 'walk' else spot_shot(area, git, where_, event, kind == 'scene')
        if kind == 'walk' and len(shot['stops']) < 2:
            log(f'{area} has no exits to walk between; it will be skipped')
        cams = getattr(args, 'spot_cameras', None) if kind == 'spot' else None
        for s in (s for c in (cams or [None]) for s in shots_in_looks(
                with_camera(shot, c, len(cams or ()) > 1), own.get(id(where_), looks), args.look_table,
                look_hours(ifo), consts, copies)):
            if s['area'] not in areas:
                areas[s['area']] = copy_area(areas[area], args.look_table[s['look']['id']], s['area'], unpacked)
            if 'look' in s:     # a look sets the time: a flight's nightfall is for flights without one
                s.pop('hour', None)
                s.pop('runInto', None)
            for t in shots_at_times(s, getattr(args, 'times', None), look_hours(ifo)):
                t['name'] = unique_name(t['name'], {x['name'] for x in shots})
                shots.append(t)
    if getattr(args, 'times', None):
        for area in sorted({s['area'] for s in shots if 'look' not in s}):
            are = gff(areas[area] + '.are')
            if not are.get('DayNightCycle', {}).get('value', 0):
                always = 'night' if are.get('IsNight', {}).get('value') else 'day'
                log(f'{area} has no day and night cycle (always {always}): --time sets its clock, but its light '
                    'stays as it is')
    if copies:
        log(f'{len(copies)} area copies for looks')
        ifo.setdefault('Mod_Area_list', {'type': 'list', 'value': []})['value'].extend(
            {'__struct_id': 6, 'Area_Name': {'type': 'resref', 'value': r}} for r in copies.values())

    if getattr(args, 'no_fog', False):
        # No fog, and the far clip (the area's fog clip distance) out to NO_FOG_CLIP: every area a shot is filmed in,
        # look copies too. dir_load also sets the amount to 0 after a look's own fog.
        for resref in {s['area'] for s in shots}:
            are = gff(areas[resref] + '.are')
            for p in ('Sun', 'Moon'):
                gff_set(are, f'{p}FogAmount', 'byte', 0)
            gff_set(are, 'FogClipDist', 'float', NO_FOG_CLIP)
            write_gff(are, areas[resref] + '.are')
        set_var(ifo, 'DIRECTOR_NO_FOG', 1, 1)
    # The camera log's lifts (README: Ground clearance): each flight's, by its final name.
    args.lifts = {s['name']: s['lifted'] for s in shots if 'lifted' in s}
    haks = [h['Mod_Hak']['value'] for h in ifo.get('Mod_HakList', {}).get('value', [])]
    args.module_haks = haks
    missing = [h for h in haks if not os.path.exists(os.path.join(args.hak_dir, h + '.hak'))]
    if missing:
        die(f'haks the module needs are not in {args.hak_dir}: {", ".join(missing)} (--hak-dir)')
    set_var(ifo, 'DIRECTOR_ONLOAD', 3, ifo.get('Mod_OnModLoad', {}).get('value', ''))
    set_var(ifo, 'DIRECTOR_SHOTS', 3, json.dumps(shots, separators=(',', ':')))
    # The module's dawn and dusk hours, for dir_load to step the clock a phase at a time (Dir_SetClock).
    set_var(ifo, 'DIRECTOR_HOURS', 3, json.dumps({k: v for k, v in look_hours(ifo).items() if k in ('dawn', 'dusk')}))
    set_var(ifo, 'DIRECTOR_SECONDS', 2, float(args.seconds))
    set_var(ifo, 'DIRECTOR_RUN', 1, 1 if args.run else 0)
    set_var(ifo, 'DIRECTOR_STILLS', 1, args.stills)
    set_var(ifo, 'DIRECTOR_OBJECTS', 1, math.ceil(getattr(args, 'objects', None) or 0))
    ifo['Mod_OnModLoad'] = {'type': 'resref', 'value': 'dir_load'}
    write_gff(ifo, ifo_path)
    # The anchor only has to spawn: the middle of the first shot's area will do.
    are = gff(areas[shots[0]['area']] + '.are')
    add_anchor(game, work, areas[shots[0]['area']] + '.git',
               are['Width']['value'] * 5.0, are['Height']['value'] * 5.0)

    if any(s['kind'] == 'flight' for s in shots):
        flight_ruleset(game, work, unpacked)
    run(['nwn_script_comp', '--quiet', '--root', game, '-o', os.path.join(unpacked, 'dir_load.ncs'),
         os.path.join(HERE, 'nss', 'dir_load.nss')])

    home = os.path.join(work, 'server')
    os.makedirs(os.path.join(home, 'modules'))
    if args.stills:
        stills_db(os.path.join(home, 'database'))
    if args.script_log:
        # Every script run goes to the server log (docker logs nwn-director), for finding what a
        # module's own scripts do to the walker.
        with open(os.path.join(home, 'settings.tml'), 'w') as f:
            f.write('[nwscript]\n\t[nwscript.log]\n\t\t[nwscript.log.script-execution]\n\t\t\tenabled = true\n')
    mod = os.path.join(home, 'modules', 'director.mod')
    log(f'packing the copy ({len(shots)} shots)')
    # The folder, not its files: a big module's file list can pass the kernel's limit on a command line (15,800
    # files and 1.8 MB for one of 164 MB), and packing a folder is twice as fast.
    run(['nwn_erf', '--quiet', '-c', '-e', 'MOD', '-f', mod, unpacked])
    return home


# ---------------------------------------------------------------- server

def start_server(args, home):
    subprocess.run(['docker', 'rm', '-f', container_name()], capture_output=True)
    cmd = ['docker', 'run', '-d', '--name', container_name(),
           '-p', f'127.0.0.1:{args.port}:{args.port}/udp',
           '-v', f'{home}:/nwn/home',
           '-v', f'{os.path.realpath(args.hak_dir)}:/nwn/home/hak:ro',
           '-v', f'{os.path.realpath(args.tlk_dir)}:/nwn/home/tlk:ro',
           '-e', 'NWN_MODULE=director', '-e', f'NWN_PORT={args.port}',
           '-e', 'NWN_SERVERNAME=nwn-director', '-e', 'NWN_PUBLICSERVER=0',
           '-e', 'NWN_SERVERVAULT=0', '-e', 'NWN_ELC=0', '-e', 'NWN_ILR=0',
           '-e', 'NWN_PAUSEANDPLAY=0', '-e', 'NWN_MAXLEVEL=40',
           args.image]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        die(f'the server did not start: {result.stderr.strip()} (is something else on port {args.port}? --port)')


class ServerLog:
    """The server's log, line by line, as the image mirrors it to stdout. Read on a thread, so
    waiting for a line can time out."""

    # last: the last line read, shot: the shot begun last, to say where a stalled client stopped
    where, client, last, shot = 'docker logs', None, '', ''

    def __init__(self, path=None, client=None):
        """Docker's log of the server; or with path, the client's log file (--local: the server runs in the client,
        and its log ends when the client does)."""
        self.queue = queue.Queue()
        self.proc, self.path, self.client, self.closed = None, path, client, False
        self.where = f"the client's log, {path}" if path else f'docker logs {container_name()}'
        if path:
            threading.Thread(target=self._tail, daemon=True).start()
        else:
            self.proc = subprocess.Popen(['docker', 'logs', '-f', container_name()], stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, text=True, errors='replace')
            threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            self.queue.put(line.strip())
        self.queue.put(None)

    def _tail(self):
        f, part = None, ''
        while not self.closed:
            if f is None:
                try:
                    f = open(self.path, encoding='utf-8', errors='replace')
                except FileNotFoundError:
                    pass
            chunk = f.readline() if f else ''
            if chunk:
                part += chunk
                if part.endswith('\n'):
                    self.queue.put(part.strip())
                    part = ''
                continue
            if self.client and self.client.poll() is not None:
                break
            time.sleep(0.2)
        if f:
            f.close()
        self.queue.put(None)

    def next(self, timeout):
        """The next line (maybe blank), or None if none came within timeout seconds."""
        try:
            line = self.queue.get(timeout=timeout)
        except queue.Empty:
            return None
        if line is None:
            if self.client and self.client.poll() is not None:
                die(f'the game client stopped (exit {self.client.returncode}); see client.log and logs/ in the out '
                    'folder')
            die(f'the server stopped; see {self.where}')
        self.last = line or self.last
        m = re.search(r'DIRECTOR: SHOT (\S+) in (\S+)', line)
        if m:
            self.shot = f'area {m.group(2)} (shot {m.group(1)})'
        return line

    def wait_for(self, pattern, timeout, fatal=True):
        end = time.time() + timeout
        while time.time() < end:
            line = self.next(end - time.time())
            if line is not None and re.search(pattern, line):
                return line
        if not fatal:
            return None
        die(f'timed out waiting for "{pattern}" in the server log ({self.where})')

    def lines(self, quiet_timeout):
        """Lines until none comes for quiet_timeout seconds."""
        while True:
            line = self.next(quiet_timeout)
            if line is None:
                die(f'the server log went quiet for {quiet_timeout} s ({self.where})')
            yield line

    def close(self):
        self.closed = True
        if self.proc:
            self.proc.kill()


# ---------------------------------------------------------------- client

def window_settings(size):
    """The client's window at size ('960x540'), its virtual display's: on a display smaller than the player's own
    resolution the client still draws the view at that resolution, and only its bottom left corner is on the screen."""
    width, height = size.split('x')
    return {(f'graphics.window.{mode}', side): n for mode in ('fullscreen', 'windowed')
            for side, n in (('width', width), ('height', height))}


def client_settings(src, dst, settings):
    """Write the cameraman client's settings.tml: the player's own (src) with settings ((section, key) -> TOML value)
    changed line by line, so the rest of the file stays as the client wrote it. A key the file lacks goes under its
    section's header, or in a new section at the end. With no src (nobody has played here), a file of settings and
    NEW_SETTINGS: the client takes defaults for the rest and fills them in."""
    if not src or not os.path.exists(src):
        settings = {**NEW_SETTINGS, **settings}
        with open(dst, 'w', encoding='utf-8') as f:
            for section in dict.fromkeys(s for s, _ in settings):
                f.write(f'[{section}]\n')
                f.writelines(f'{k} = {v}\n' for (s, k), v in settings.items() if s == section)
        return
    with open(src, encoding='utf-8') as fh:
        lines = fh.readlines()
    section, headers, done = '', {}, set()
    for i, line in enumerate(lines):
        m = re.match(r'\s*\[([^\]]+)\]\s*$', line)
        if m:
            section = m.group(1).strip()
            headers[section] = i
            continue
        m = re.match(r'(\s*)([A-Za-z0-9_-]+)(\s*=\s*)(.*)$', line)
        if m and (section, m.group(2)) in settings:
            lines[i] = m.group(1) + m.group(2) + m.group(3) + settings[(section, m.group(2))] + '\n'
            done.add((section, m.group(2)))
    missing = [k for k in settings if k not in done]
    after = {}
    for section, key in missing:
        if section in headers:
            after.setdefault(headers[section], []).append(f'{key} = {settings[(section, key)]}\n')
    out = []
    for i, line in enumerate(lines):
        out.append(line)
        out += after.get(i, [])
    if out and not out[-1].endswith('\n'):
        out[-1] += '\n'
    for section in dict.fromkeys(s for s, _ in missing if s not in headers):
        out.append(f'[{section}]\n')
        out += [f'{k} = {settings[(s, k)]}\n' for s, k in missing if s == section]
    with open(dst, 'w', encoding='utf-8') as f:
        f.writelines(out)


def client_aliases(ini, user, cdir):
    """The player's nwn.ini names every folder (saves, logs, temp, vaults, databases, caches) by its full path in
    their user folder, under [Alias]; left so, the cameraman would write into those. Point the ones inside the
    user folder at the same place in the client's; others (a hak folder elsewhere) stay."""
    if not os.path.exists(ini):
        return
    user = os.path.normpath(user)
    with open(ini, encoding='utf-8', errors='replace') as fh:
        lines = fh.readlines()
    section = ''
    for i, line in enumerate(lines):
        m = re.match(r'\s*\[([^\]]+)\]\s*$', line)
        if m:
            section = m.group(1).strip().lower()
            continue
        m = re.match(r'(\s*[A-Za-z0-9_]+\s*=\s*)(.*?)\s*$', line)
        if section == 'alias' and m:
            path = os.path.normpath(m.group(2))
            if path == user or path.startswith(user + os.sep):
                slash = os.sep if m.group(2).endswith(os.sep) else ''
                lines[i] = m.group(1) + cdir + path[len(user):] + slash + '\n'
    with open(ini, 'w', encoding='utf-8') as f:
        f.writelines(lines)


# Left in a client folder by an earlier run: the module it played (a client given the same name plays its old copy),
# its logs and temporary files.
STALE_CLIENT_DIRS = ('currentgame', 'logs', 'temp', 'tempclient')


def refuse_player_folder(cdir, user):
    """Dies if the client folder is the player's own user folder or holds it: the client folder's logs, temporary
    files, vault, settings and key copy are deleted as a run's own."""
    c, u = os.path.realpath(cdir), os.path.realpath(user)
    if c == u or u.startswith(c.rstrip(os.sep) + os.sep):
        die(f'--client-dir {cdir} is (or holds) your user folder {user}: give the cameraman a folder of its own')


def prepare_client(args):
    """The cameraman's own user folder (args.client_dir: by default one made for this run), made from the player's:
    their keys and settings (or --cd-key), the module's haks and TLK, film settings, and a local vault holding only
    the cameraman's character. With --local, the server's port too."""
    cdir = os.path.expanduser(args.client_dir)
    user = os.path.expanduser(args.user_dir)
    refuse_player_folder(cdir, user)
    os.makedirs(cdir, exist_ok=True)
    for d in STALE_CLIENT_DIRS:
        shutil.rmtree(os.path.join(cdir, d), ignore_errors=True)
    for f in ('cdkey.ini', 'nwncdkey.ini', 'cryptographic_secret', 'nwn.ini', 'nwnplayer.ini', 'userpatch.ini'):
        if os.path.exists(os.path.join(user, f)):
            shutil.copy2(os.path.join(user, f), os.path.join(cdir, f))
    args.key_copy = put_key(args, cdir)
    client_aliases(os.path.join(cdir, 'nwn.ini'), user, cdir)
    # The haks and TLK the server is given (--hak-dir, --tlk-dir), so client and server load the same.
    links = {'hak': args.hak_dir, 'tlk': args.tlk_dir}
    for d in ['hak', 'tlk', 'patch', 'override', 'portraits', 'music', 'ambient', 'movies'] + \
            [os.path.basename(h) for h in glob.glob(os.path.join(user, '*.hak'))]:
        src, dst = links.get(d) or os.path.join(user, d), os.path.join(cdir, d)
        if os.path.islink(dst) and d in links:
            os.remove(dst)
        elif d in links and os.path.isdir(dst):
            log(f'{dst} is a folder of its own, not a link to {src}: the client loads what is in it')
        if os.path.exists(src) and not os.path.lexists(dst):
            os.symlink(os.path.realpath(src), dst)
    cpu = args.stills or getattr(args, 'cpu', False)
    settings = {**CLIENT_SETTINGS, **(STILLS_SETTINGS if cpu else OFFSCREEN_SETTINGS if args.vglrun else {})}
    if cpu or args.vglrun:
        settings.update(window_settings(STILLS_SIZE if cpu else FILM_SIZE))
    if cpu and getattr(args, 'lighting', False):
        settings.update({k: CLIENT_SETTINGS[k] for k in LIGHTING_KEYS})
    if getattr(args, 'slow', None):
        settings.update(SLOW_SETTINGS)
    if args.local:
        settings.update(LOCAL_SETTINGS)
        settings[('server.net', 'port')] = str(args.port)
        if not args.character:
            # The client's own server starts at the character list: with no character of ours, a pregenerated one
            # (the first is selected) is the cameraman.
            settings[('game.character-generation', 'show-pregenerated')] = 'true'
    client_settings(os.path.join(user, 'settings.tml'), os.path.join(cdir, 'settings.tml'), settings)
    if not args.local and not args.cd_key and not os.path.exists(os.path.join(user, 'cdkey.ini')):
        log(f'no cdkey.ini in {user}: the client reads its CD key only from there ([NWN1] YourKey=...); without it '
            'and without Steam or GOG, it stops at "Could not translate address" (--cd-key FILE, or --local)')
    if args.character:
        vault_character(cdir, args.character)
    return cdir


# The cameraman's file name in the client's local vault. The client leaves a local vault character out of the list
# when a pregenerated character has its name (barbarian.bic, fighter.bic: the game's own data/lcv), so Play did nothing.
VAULT_NAME = 'nwndirector.bic'


def vault_character(cdir, character):
    """A fresh local vault in cdir holding only the character, as VAULT_NAME."""
    vault = os.path.join(cdir, 'localvault')
    shutil.rmtree(vault, ignore_errors=True)
    os.makedirs(vault)
    shutil.copy2(character, os.path.join(vault, VAULT_NAME))


# --windows: the Wine folder the Windows client runs in, made on first use and kept between runs; one per slot, as
# stop_wine ends every process in it.
WINE_PREFIX = os.path.expanduser('~/.cache/nwn-director/wine')


def wine_prefix(make=True):
    """This slot's Wine folder (WINE_PREFIX, -<n> in slot n), made with wineboot when it isn't there yet (about 10
    seconds)."""
    prefix = slotted(WINE_PREFIX)
    if make and not os.path.exists(os.path.join(prefix, 'system.reg')):
        log(f'making the Wine folder for the Windows client: {prefix}')
        os.makedirs(prefix, exist_ok=True)
        run(['wineboot', '-i'], env=dict(os.environ, WINEPREFIX=prefix, WINEDEBUG='-all'), capture_output=True)
    return prefix


def stop_wine():
    """End the Wine folder's processes once the client has gone (wineserver lingers a few seconds otherwise)."""
    subprocess.run(['wineserver', '-k'], env=dict(os.environ, WINEPREFIX=wine_prefix(False)), capture_output=True)


def client_binary(game, windows=False):
    return os.path.join(game, 'bin', 'win32', 'nwmain.exe') if windows else \
        os.path.join(game, 'bin', 'linux-x86', 'nwmain-linux')


def start_client(args, game, cdir, logfile):
    windows = getattr(args, 'windows', False)
    binary = client_binary(game, windows)
    env = client_env(args, os.environ)
    userdir = cdir
    if windows:
        # The Windows client, as players on Windows run it, under Wine; it takes Windows paths.
        env.update(WINEPREFIX=wine_prefix(), WINEDEBUG='-all')
        userdir = subprocess.run(['winepath', '-w', cdir], env=env, capture_output=True, text=True,
                                 check=True).stdout.strip()
    # --local: the client's own server plays the module (it is in the client's modules folder), and the client
    # joins it by itself: no Docker, no CD key check, no character to pick.
    cmd = ([shutil.which('wine') or 'wine'] if windows else []) + [binary, '-userdirectory', userdir] + (
        ['+TestNewModule', LOCAL_MODULE] if args.local else ['+connect', f'127.0.0.1:{args.port}'])
    # --sound with --cpu: the game's sound (OpenAL Soft) into a file at the pace of the game's clock (README: Sound).
    sound = getattr(args, 'game_sound', None)
    sound_env = {'ALSOFT_DRIVERS': 'wave', 'ALSOFT_CONF': sound.conf} if sound else {'ALSOFT_DRIVERS': 'null'}
    if args.stills or getattr(args, 'cpu', False):
        # Drawn on the CPU (Mesa's llvmpipe), with no sound device (--sound: a file).
        env.update(LIBGL_ALWAYS_SOFTWARE='1', GALLIUM_DRIVER='llvmpipe', __GLX_VENDOR_LIBRARY_NAME='mesa',
                   SDL_AUDIODRIVER='dummy', **sound_env)
    elif args.vglrun:
        cmd = vgl_command(args.vglrun) + cmd
        # The game's sound (OpenAL) into the director's own sink, or nowhere: never out of your speakers.
        env.update({'ALSOFT_DRIVERS': 'pulse', 'PULSE_SINK': args.sink} if args.sink else {'ALSOFT_DRIVERS': 'null'})
    if getattr(args, 'slow', None):
        # The whole game (client and, with --local, its server) on a slowed clock: libfaketime's clocks run at
        # `slow` of real time (README: A slowed clock). Sound only into --sound's file, which is written in game time:
        # played out loud it would be slowed too.
        env.update(LD_PRELOAD=':'.join(filter(None, [args.faketime, env.get('LD_PRELOAD')])),
                   FAKETIME=f'+0 x{args.slow:g}', SDL_AUDIODRIVER='dummy', **sound_env)
    return subprocess.Popen(dies_with_us(cmd), cwd=os.path.dirname(binary), stdout=logfile, stderr=subprocess.STDOUT,
                            env=env)


# libfaketime, for --slow: $NWN_DIRECTOR_FAKETIME, else where distributions' faketime packages put it. The thread-safe
# build (MT) first: the client's threads read the clock too.
FAKETIME_PATHS = [f'{d}/faketime/libfaketime{mt}.so.1' for mt in ('MT', '')
                  for d in ('/usr/lib/x86_64-linux-gnu', '/usr/lib64', '/usr/lib', '/usr/local/lib')]


def find_faketime():
    given = os.environ.get('NWN_DIRECTOR_FAKETIME')
    if given:
        if not os.path.isfile(given):
            die(f'no libfaketime at {given} ($NWN_DIRECTOR_FAKETIME)')
        return os.path.abspath(given)
    for path in FAKETIME_PATHS:
        if os.path.isfile(path):
            return path
    die('--slow needs libfaketime (the faketime package; or give its libfaketimeMT.so.1 in $NWN_DIRECTOR_FAKETIME)')


# VirtualGL's vglrun where its package puts it, or its .deb unpacked in your home (README: Filming off screen).
VGLRUN_PATHS = ['/opt/VirtualGL/bin/vglrun', '~/.local/opt/virtualgl/opt/VirtualGL/bin/vglrun']


def find_vglrun(arg):
    """vglrun: --vglrun, else $NWN_DIRECTOR_VGLRUN, else on PATH or in VGLRUN_PATHS. Dies if the one given isn't
    there; None if none is found."""
    given = arg or os.environ.get('NWN_DIRECTOR_VGLRUN')
    if given:
        path = os.path.expanduser(given)
        if not (os.path.isfile(path) and os.access(path, os.X_OK)):
            die(f'no vglrun at {given}')
        return path
    for path in [shutil.which('vglrun')] + [os.path.expanduser(p) for p in VGLRUN_PATHS]:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def vgl_command(vglrun):
    """vglrun drawing on the GPU through EGL (no X server on the card; $VGL_DISPLAY picks another device, such as
    /dev/dri/card1). vglrun preloads its fakers by name: from a package unpacked outside the system's library folders
    (a .deb's usr/lib, an .rpm's usr/lib64, or a build's lib64 next to bin), it is told where they are (-ld)."""
    cmd = [vglrun, '-d', os.environ.get('VGL_DISPLAY', 'egl')]
    bin_dir = os.path.dirname(os.path.realpath(vglrun))
    root = os.path.dirname(os.path.dirname(os.path.dirname(bin_dir)))
    for lib in [os.path.join(bin_dir, '..', d) for d in ('lib64', 'lib')] + \
               [os.path.join(root, 'usr', d) for d in ('lib', 'lib64')]:
        lib = os.path.normpath(lib)
        if os.path.exists(os.path.join(lib, 'libvglfaker.so')):
            return cmd + ([] if lib.startswith('/usr/') else ['-ld', lib])
    return cmd


# The director's own sound sink (off screen): the client plays into it and the recorder records its monitor.
SINK = 'nwn-director'


def start_sink():
    """A null sink for the off-screen client's sound (PipeWire or PulseAudio), so it is recorded without playing out
    of your speakers or mixing in other sound. Your default sink stays as it is. Returns the module to unload after,
    or None (no pactl, or it failed): then the client has no sound."""
    if not shutil.which('pactl'):
        return None
    # A run killed outright left its sink loaded: unload it (and any other of ours) before making this run's.
    mods = subprocess.run(['pactl', 'list', 'short', 'modules'], capture_output=True, text=True).stdout
    for line in mods.splitlines():
        if f'sink_name={slotted(SINK)}' in line.split('\t', 2)[-1].split():
            subprocess.run(['pactl', 'unload-module', line.split('\t', 1)[0]], capture_output=True)
    done = subprocess.run(['pactl', 'load-module', 'module-null-sink', f'sink_name={slotted(SINK)}',
                           f'sink_properties=device.description={slotted(SINK)}'], capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 and done.stdout.strip() else None


def stop_sink(module):
    if module:
        subprocess.run(['pactl', 'unload-module', module], capture_output=True)


class GameSound:
    """--sound in a virtual display (--cpu): OpenAL Soft's wave writer, which the client plays into, writes the game's
    sound to a file at the pace of the client's clock (with --slow, the slowed one: in game time). Where the file has
    got to when a shot's first frame is grabbed is where that shot's sound starts. No sound server needed."""
    RATE = 48000

    def __init__(self, folder):
        self.wav = os.path.join(folder, 'game-sound.wav')
        self.conf = os.path.join(folder, 'alsoft.conf')
        with open(self.conf, 'w') as f:
            f.write(f'[general]\ndrivers=wave\nchannels=stereo\nsample-type=int16\nfrequency={self.RATE}\n'
                    f'[wave]\nfile={self.wav}\n')
        self.data = None   # (offset of the samples, bytes a second, channels, sample format), once the header is there

    def header(self):
        """The wave file's layout, read from its header (the writer fills in the lengths only when it closes)."""
        if self.data is None:
            try:
                with open(self.wav, 'rb') as f:
                    head = f.read(4096)
            except OSError:
                return None
            at, fmt = 12, None
            while head[:4] == b'RIFF' and at + 8 <= len(head):
                kind, size = head[at:at + 4], int.from_bytes(head[at + 4:at + 8], 'little')
                if kind == b'fmt ':
                    tag, channels, rate = (int.from_bytes(head[at + 8 + a:at + 8 + b], 'little')
                                           for a, b in ((0, 2), (2, 4), (4, 8)))
                    bits = int.from_bytes(head[at + 22:at + 24], 'little')
                    fmt = (channels, rate, bits, tag)
                elif kind == b'data' and fmt:
                    channels, rate, bits, tag = fmt
                    kind = {16: 's16le', 32: 'f32le' if tag == 3 or bits == 32 and tag != 1 else 's32le', 8: 'u8'}
                    self.data = (at + 8, rate * channels * bits // 8, channels, rate, kind.get(bits, 's16le'))
                    break
                at += 8 + size
        return self.data

    def now(self):
        """Seconds of sound written so far (the client's clock), or None before the client has opened its sound."""
        layout = self.header()
        if not layout:
            return None
        try:
            return max(0.0, (os.path.getsize(self.wav) - layout[0]) / layout[1])
        except OSError:
            return None

    def add_to(self, video, start):
        """The sound from start (seconds into the file) for as long as video runs, put into video in place."""
        layout = self.header()
        if start is None or not layout:
            log(f'no sound for {os.path.basename(video)}: the client wrote none')
            return False
        offset, per_second, channels, rate, kind = layout
        # Whole sample frames only, or left and right swap.
        skip = offset + int(start * rate) * (per_second // rate)
        tmp = video + '.sound' + os.path.splitext(video)[1]
        audio = ['-c:a', 'pcm_s16le'] if video.endswith('.mkv') else ['-c:a', 'aac', '-b:a', '192k']
        done = subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', video,
                               '-f', kind, '-ar', str(rate), '-ac', str(channels), '-skip_initial_bytes', str(skip),
                               '-i', self.wav, '-map', '0:v', '-map', '1:a', '-c:v', 'copy'] + audio +
                              ['-shortest', tmp])
        if done.returncode != 0:
            log(f'adding the sound to {os.path.basename(video)} failed; the video is kept without it')
            if os.path.exists(tmp):
                os.remove(tmp)
            return False
        os.replace(tmp, video)
        return True


# The stills' screen (STILLS_SETTINGS): small enough to draw on a CPU, big enough to see what a bug report is about.
STILLS_SIZE = '960x540'
# Films off screen: 1080p, as films of the desktop usually are.
FILM_SIZE = '1920x1080'


def display_owner(n):
    """The PID in display n's lock file (/tmp/.X<n>-lock), or None."""
    try:
        with open(f'/tmp/.X{n}-lock', encoding='ascii', errors='replace') as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def start_display(size):
    """A virtual X display of its own for the client (stills, films off screen): sets DISPLAY, returns the server.
    Numbers from 99 up, past any in use or left behind; one taken between the look and the start is passed over."""
    n = 99
    for _ in range(20):
        while os.path.exists(f'/tmp/.X11-unix/X{n}') or os.path.exists(f'/tmp/.X{n}-lock'):
            n += 1
        xvfb = subprocess.Popen(dies_with_us(['Xvfb', f':{n}', '-screen', '0', size + 'x24', '-nolisten', 'tcp']),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            if xvfb.poll() is not None:
                break
            # Ours only if its lock names our Xvfb: two runs starting at once both try the same number, and the
            # loser saw the winner's socket.
            if os.path.exists(f'/tmp/.X11-unix/X{n}') and display_owner(n) == xvfb.pid:
                os.environ['DISPLAY'] = f':{n}'
                return xvfb
            time.sleep(0.1)
        stop_process(xvfb)
        n += 1
    die('the virtual display (Xvfb) did not start')


THUMB = ['-frames:v', '1', '-vf', 'scale=64:36:flags=area', '-f', 'rawvideo', '-pix_fmt', 'gray', '-']


def grab(path=None, size=STILLS_SIZE):
    """The screen as a 64x36 grey thumbnail (bytes) to compare frames by; with path, also saved there, from the same
    frame (one capture: on a CPU-drawn client every ffmpeg started takes from the game)."""
    cmd = ['ffmpeg', '-v', 'error', '-y', '-f', 'x11grab', '-video_size', size, '-i', os.environ['DISPLAY']]
    if path:
        cmd += ['-map', '0:v', '-frames:v', '1', path, '-map', '0:v']
    return subprocess.run(cmd + THUMB, capture_output=True).stdout


def loading(thumb):
    """The area loading screen: a picture and text in the middle, with black all round: the left and right 6 columns
    of the 64x36 thumbnail, and the corners (the outer 12 columns of the top and bottom 4 rows). The loading screen is
    drawn at a fixed size, so it fills more of a small screen: a tip under the picture reaches the bottom sixth at
    1280x720, and at 960x540 the area's name and the tip reach the top and bottom rows, but not their corners."""
    if len(thumb) != 64 * 36:
        return False
    rows = [thumb[r * 64:(r + 1) * 64] for r in range(36)]
    edges = [row[:12] + row[-12:] for row in rows[:4] + rows[-4:]] + [row[:6] + row[-6:] for row in rows]
    return max(max(e) for e in edges) < 8


# Seconds to wait for a still's angle to be drawn (the server holds an angle for 600).
STILL_WAIT = 540


def black(thumb):
    """A black screen (dir_load's BlackScreen while it sets the camera for a spot's stills): no picture anywhere,
    unlike a loading screen."""
    return len(thumb) == 64 * 36 and max(thumb) < 8


def differ(a, b, limit=1.5):
    """Two thumbnails differ: a mean difference over limit in 0 to 255. A turn of the camera makes 15 to 25 at 45
    degrees; animation in the scene 0.1 to 0.2, and a look's mist or rain 4 to 6 a second."""
    return len(a) != len(b) or sum(abs(x - y) for x, y in zip(a, b)) / len(a) > limit


# Seconds into the first angle after which a picture that holds will do without the black screen first: a client
# drawing a frame slower than the black stays up (2 s; seen on a busy CI lane, in a dark interior) never shows it.
# By then the server has set the camera again 40 times.
FIRST_STILL_GRACE = 20.0

# Seconds a still's picture must hold before it is saved: a camera easing into place on a slow client changes the
# picture little from one frame to the next, but a lot over a second.
STILL_STEADY = 1.0

# A scene that keeps moving (a look's mist, rain) never holds to differ's 1.5: after STILL_MOVING_AFTER seconds of an
# angle, a picture holds if it changes less than STILL_MOVING over STILL_STEADY, still well under a turn.
STILL_MOVING_AFTER = 20.0
STILL_MOVING = 8.0


def wait_for_angle(limit, previous=None):
    """Wait until the client has drawn the camera's new angle, and it holds (no change over STILL_STEADY). A later
    angle: once the picture differs from the previous angle's (previous: its thumbnail). The first angle: once the
    screen has been black (dir_load blacks it out while it sets the camera, and the client does what the server says
    in order, so the picture after the black has the camera in place) and isn't any more, nor a loading screen; or,
    if no black has shown after FIRST_STILL_GRACE, any picture that holds. A moving scene holds to STILL_MOVING after
    STILL_MOVING_AFTER. False if that doesn't happen within limit seconds."""
    start = time.time()
    seen_black = previous is not None
    held = []   # (time, thumbnail) since the new angle appeared
    while time.time() - start < limit:
        thumb = grab()
        now = time.time()
        tolerance = STILL_MOVING if now - start >= STILL_MOVING_AFTER else 1.5
        if black(thumb):
            seen_black, held = True, []
        elif loading(thumb) or not (seen_black or now - start >= FIRST_STILL_GRACE):
            held = []
        elif previous is not None and tolerance > 1.5 and not differ(thumb, previous, tolerance):
            held = []   # a moving scene the camera hasn't turned from
        elif held or previous is None or differ(thumb, previous, tolerance):
            held.append((now, thumb))
            before = [t for t in held if t[0] <= now - STILL_STEADY]
            if before and not differ(thumb, before[-1][1], tolerance):
                return True
            if before:
                held = [(now, thumb)]   # still moving: hold from here
        time.sleep(0.5)
    return False


def contact_sheet(stills, path):
    """The stills side by side, four to a row."""
    cols = min(4, len(stills))
    rows = -(-len(stills) // cols)
    inputs = sum((['-i', s] for s in stills), [])
    pad = ''.join(f'[{i}:v]scale=640:-1[s{i}];' for i in range(len(stills)))
    blank = cols * rows - len(stills)
    if blank:
        pad += ''.join(f'color=black:s=640x360:d=1[b{i}];' for i in range(blank))
    labels = ''.join(f'[s{i}]' for i in range(len(stills))) + ''.join(f'[b{i}]' for i in range(blank))
    layout = '|'.join(f'{(i % cols) * 640}_{(i // cols) * 360}' for i in range(cols * rows))
    graph = pad + labels + f'xstack=inputs={cols * rows}:layout={layout}'
    if cols * rows == 1:
        graph = '[0:v]scale=640:-1'
    subprocess.run(['ffmpeg', '-v', 'error', '-y'] + inputs + ['-filter_complex', graph, '-frames:v', '1', path],
                   check=False)


def raise_client():
    """Bring the game's window to the front: whatever is on top of it is what gets recorded (and
    what the Play click lands on). Done when it starts and again before every shot, in case
    another window came up meanwhile."""
    found = subprocess.run(['xdotool', 'search', '--onlyvisible', '--class', 'nwmain'],
                           capture_output=True, text=True).stdout.split()
    for win in found:
        subprocess.run(['xdotool', 'windowactivate', '--sync', win], capture_output=True, timeout=10)


def park_pointer(size):
    """The pointer to the top middle of the screen: left at an edge (where the Play click or the desktop put it), it
    turns the camera round and round as soon as a scene hands the player their camera back; in the middle, it hovers
    whoever stands there and the client labels them."""
    w, h = (int(n) for n in size.split('x'))
    subprocess.run(['xdotool', 'mousemove', str(w // 2), str(h // 10)], capture_output=True, timeout=10)


def screen_size():
    out = subprocess.run(['xrandr', '--current'], capture_output=True, text=True).stdout
    m = re.search(r'current (\d+) x (\d+)', out)
    return f'{m.group(1)}x{m.group(2)}' if m else '1920x1080'


def encoder(master=False):
    """The recorder's video encoder: on the GPU when there is one. A master (--master) is lossless, in full colour
    (4:4:4), to be encoded afterwards (finish_master), when nothing is being recorded."""
    encoders = subprocess.run(['ffmpeg', '-hide_banner', '-encoders'], capture_output=True, text=True).stdout
    nvenc = 'h264_nvenc' in encoders and shutil.which('nvidia-smi')
    if master:
        return (['-c:v', 'h264_nvenc', '-preset', 'p7', '-tune', 'lossless'] if nvenc else
                ['-c:v', 'libx264', '-preset', 'ultrafast', '-qp', '0']) + ['-pix_fmt', 'yuv444p']
    if nvenc:
        return ['-c:v', 'h264_nvenc', '-preset', 'p5', '-rc', 'vbr', '-cq', '19', '-b:v', '0', '-pix_fmt', 'yuv420p']
    return ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20', '-pix_fmt', 'yuv420p']


def finish_master(raw, mov, mp4):
    """A master recording (lossless, raw) made into mov, ProRes 422 HQ (10-bit, uncompressed sound) for editing,
    and mp4, H.264 at a high quality, to watch; raw is removed once both are made."""
    log(f'encoding {os.path.basename(mov)} and {os.path.basename(mp4)}')
    done = subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', raw,
                           '-map', '0', '-c:v', 'prores_ks', '-profile:v', '3', '-pix_fmt', 'yuv422p10le',
                           '-vendor', 'apl0', '-c:a', 'pcm_s16le', mov,
                           '-map', '0', '-c:v', 'libx264', '-preset', 'slow', '-crf', '16', '-pix_fmt', 'yuv420p',
                           '-c:a', 'aac', '-b:a', '256k', '-movflags', '+faststart', mp4])
    if done.returncode == 0:
        os.remove(raw)
    else:
        log(f'encoding failed; the lossless recording is kept: {raw}')


def record(path, size, sink=None, fps=30, master=False, slow=None, first_frame=None):
    """Record the screen at fps frames a second, and the game's sound from the monitor of sink (off screen: the
    director's own; 'default': your default output's) or none, to path (a master: lossless, with uncompressed sound).
    slow: the game's clock runs at that much of real time (--slow), so the screen is grabbed fps * slow times a second,
    and the video, with no sound of its own, is timed in game time: fps frames to a game second. first_frame: called
    as the first frame is grabbed (the time the video starts at), from another thread."""
    filters = ['showinfo'] if first_frame else []
    if slow:
        cmd = ['ffmpeg', '-v', 'error', '-y', '-f', 'x11grab', '-framerate', f'{fps * slow:g}', '-video_size', size,
               '-draw_mouse', '0', '-i', os.environ['DISPLAY'], '-vf', ','.join(filters + [f'setpts=N/({fps}*TB)'])] + \
            encoder(master) + ['-fps_mode', 'cfr', '-r', str(fps), '-an']
        return start_recorder(cmd + [path], first_frame)
    if sink == 'default':
        sink = shutil.which('pactl') and subprocess.run(['pactl', 'get-default-sink'], capture_output=True,
                                                        text=True).stdout.strip()
    # Wall-clock timestamps and a constant frame rate out: on a busy machine x11grab misses frames, and without these
    # the clip came out shorter than the shot and played fast (an 18 s clip of a 20 s circle); now a missed frame
    # is shown twice and the clip keeps real time, so clips of the same shot length stay in step.
    # 30 by default: a client drawing 30 to 50 frames a second (CPU-bound) recorded at 60 showed half its frames twice,
    # unevenly, and judders; at 30, with the client still allowed 60, almost every frame recorded is a new one.
    cmd = ['ffmpeg', '-v', 'error', '-y', '-use_wallclock_as_timestamps', '1', '-f', 'x11grab', '-framerate', str(fps),
           '-video_size', size, '-draw_mouse', '0', '-i', os.environ['DISPLAY']]
    if sink:
        cmd += ['-use_wallclock_as_timestamps', '1', '-f', 'pulse', '-i', sink + '.monitor']
    cmd += (['-vf', ','.join(filters)] if filters else []) + encoder(master) + ['-fps_mode', 'cfr', '-r', str(fps)]
    if sink:
        cmd += ['-c:a', 'pcm_s16le'] if master else ['-c:a', 'aac', '-b:a', '192k']
    else:
        cmd += ['-an']
    return start_recorder(cmd + [path], first_frame)


def start_recorder(cmd, first_frame=None):
    """ffmpeg, and with first_frame, a thread reading its log: showinfo's first line is the first frame grabbed (it is
    printed as the frame is filtered, before the encoder holds it back); its errors are passed on."""
    if not first_frame:
        return subprocess.Popen(dies_with_us(cmd), stdin=subprocess.DEVNULL)
    cmd = list(cmd)
    cmd[cmd.index('-v') + 1] = 'level+info'
    cmd.insert(1, '-nostats')
    proc = subprocess.Popen(dies_with_us(cmd), stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                            errors='replace')

    def read():
        seen = False
        for line in proc.stderr:
            if not seen and 'Parsed_showinfo' in line and ' n:' in line:
                seen = True
                first_frame()
            elif '[error]' in line or '[fatal]' in line:
                sys.stderr.write(line)
    proc.reader = threading.Thread(target=read, daemon=True)
    proc.reader.start()
    return proc


def screen_locked():
    try:
        sessions = subprocess.run(['loginctl', 'list-sessions', '--no-legend'], capture_output=True,
                                  text=True).stdout.splitlines()
        seat = next((s.split()[0] for s in sessions if 'seat0' in s.split()), None)
        if not seat:
            return False
        out = subprocess.run(['loginctl', 'show-session', seat, '-p', 'LockedHint'], capture_output=True,
                             text=True).stdout
        return 'yes' in out
    except FileNotFoundError:
        return False


# ---------------------------------------------------------------- commands

def find_game(arg, windows=False):
    for d in ([arg] if arg else ([os.environ['NWN_ROOT']] if os.environ.get('NWN_ROOT') else []) + GAME_DIRS):
        d = os.path.expanduser(d)
        if os.path.exists(client_binary(d, windows)):
            return d
    die('no NWN:EE install found; give it with --game (or $NWN_ROOT)')


def cmd_areas(args):
    cache = os.path.expanduser('~/.cache/nwn-director')
    os.makedirs(cache, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='areas-', dir=cache) as work:
        unpack(args.module, work)
        def row(item):
            resref, base = item
            are, git = gff(base + '.are'), gff(base + '.git')
            return (f"{resref:16}  {are.get('Tag', {}).get('value', ''):24}  "
                    f"{are['Width']['value']}x{are['Height']['value']}  {len(exits(git))} exits")
        with concurrent.futures.ThreadPoolExecutor(os.cpu_count() or 4) as pool:
            for line in pool.map(row, area_files(work).items()):
                print(line)


# Seconds for the client to join the server after it starts (it takes 5 to 30; a slow CI lane included).
JOIN_WAIT = 120


def log_in(slog, size, screenshot=None, raise_window=True, restart=None, slow=None, local=False):
    """Get the cameraman into the game: once the client has joined the server, click Play on the character list (its
    only character is selected; the panel is a fixed size, centred, at the default interface scale), again every few
    seconds until the cameraman is in (a slow client may not have listed it yet). Dies saying why if it doesn't get
    in, with the screen saved to screenshot if given. restart: starts the client again (stopping the one running),
    tried once if it doesn't join, and returns the log to read from then on (None: the same): now and then the server
    can't check the client's CD key with Beamdog's master server ("unable to verify your password") and refuses it,
    and a --local client can stall before its own server is up (README: On a shared machine); a second try gets in.
    Returns the log read."""
    def fail(why):
        if screenshot:
            grab(screenshot, size)
        die(why + (f'; the screen: {os.path.basename(screenshot)}' if screenshot else ''))

    # A slowed clock (--slow) slows the game's own waits: the cameraman's arrival is polled once a game second.
    stretch = 1 / (slow or 1)
    joined = slog.wait_for(r'Joined as Player', JOIN_WAIT * stretch, fatal=False)
    if not joined and restart:
        log(f'the client has not joined the server in {JOIN_WAIT} s (its log last said: {slog.last or "nothing"}); '
            'starting it again')
        slog = restart() or slog
        joined = slog.wait_for(r'Joined as Player', JOIN_WAIT * stretch, fatal=False)
    if not joined:
        fail('the cameraman never got into the game: it never logged in (the client\'s log last said: '
             f'{slog.last or "nothing"}' + (')' if local else '; is the CD key in a game elsewhere? "still in use")'))
    w, h = (int(n) for n in size.split('x'))
    for attempt in range(20):
        time.sleep(4 if attempt == 0 else 6)
        if raise_window:
            raise_client()
        subprocess.run(['xdotool', 'mousemove', str(w // 2 + 102), str(h // 2 + 231), 'click', '1'])
        time.sleep(0.5)
        subprocess.run(['xdotool', 'mousemove', str(w - 1), str(h - 1)])
        if slog.wait_for(r'DIRECTOR: cameraman in', 10 * stretch, fatal=False):
            return slog
    fail('the cameraman never got into the game: it logged in but Play did nothing (the click missed?)')


def markers(slog, quiet):
    """The director's markers in the server log, as (what, rest): ROLL, OBJECT, STILL, CUT, END, skip or event. Stops
    after END; dies if the log goes quiet for quiet seconds."""
    for line in slog.lines(quiet):
        m = re.search(r'DIRECTOR: (ROLL|OBJECT|STILL|CUT|END|skip|event)(.*)', line)
        if not m:
            continue
        what, rest = m.group(1), m.group(2).strip()
        if what in ('skip', 'event'):
            log(f'{what} {rest}')
        yield what, rest
        if what == 'END':
            return


# The client's camera, read from its memory while a still is taken (README: The camera log). NWScript can only set the
# camera, never read it, and the client works out where the eye goes (the pivot's height, collision) by itself. The
# client is nwn-director's own child, so its memory can be read (/proc/PID/mem). Where things are, from nwmain-linux's
# disassembly (8193.37): g_pAppManager -> CClientExoApp (+0) -> CClientExoAppInternal (+0x8) -> CNWCModule (+0x30,
# GetModule) -> its camera (+0xe8, GetModuleCamera), a Camera (NewCAurCamera makes one): eye +0xb0 (GetPosition),
# orientation +0xbc (GetOrientation: w x y z, checked against the eye and pivot), view angle +0x4c4 (GetViewAngle),
# near and far clip +0x4cc (GetClipDist); its behaviour +0x458 (Gob::GetBehavior, on its Gob at +0x8), a
# CAurBehaviorCameraFollow while it follows a creature: the creature +0x20 (its position +0xa8), the pivot's offset
# from it +0x3c, and the distance, yaw and pitch it keeps +0x48, +0x54, +0x5c (Message's "dist", "yaw", "pitch"). The
# vtables are checked, so another build's layout gives no camera rather than wrong numbers.
CAMERA_LAYOUT = {
    'module': (0x8, 0x30, 0xe8), 'eye': 0xb0, 'orientation': 0xbc, 'fov': 0x4c4, 'clip': 0x4cc, 'behaviour': 0x458,
    'target': 0x20, 'target_position': 0xa8, 'offset': 0x3c, 'distance': 0x48, 'yaw': 0x54, 'pitch': 0x5c,
}
CAMERA_SYMBOLS = {'app': 'g_pAppManager', 'camera_vtable': '_ZTV6Camera',
                  'follow_vtable': '_ZTV24CAurBehaviorCameraFollow'}


def elf_symbols(path, names):
    """{name: address} of the named symbols in an ELF64 file's symbol table (nwmain-linux isn't stripped)."""
    want, found = set(names), {}
    with open(path, 'rb') as f:
        data = f.read()
    if data[:5] != b'\x7fELF\x02':
        return found
    shoff, = struct.unpack_from('<Q', data, 0x28)
    shentsize, shnum = struct.unpack_from('<HH', data, 0x3a)
    sections = [struct.unpack_from('<IIQQQQIIQQ', data, shoff + i * shentsize) for i in range(shnum)]
    for _, kind, _, _, off, size, link, _, _, entsize in sections:
        if kind != 2:   # SHT_SYMTAB
            continue
        stroff = sections[link][4]
        for i in range(0, size, entsize or 24):
            name, _, _, _, value, _ = struct.unpack_from('<IBBHQQ', data, off + i)
            end = data.index(b'\0', stroff + name)
            sym = data[stroff + name:end].decode('ascii', 'replace')
            if sym in want:
                found[sym] = value
    return found


def mapped_base(maps, real):
    """Where the file at the real path `real` starts in a process, from its /proc/<pid>/maps lines, or None. The path
    is the line's rest, spaces and all (Steam installs the game in "Neverwinter Nights")."""
    for line in maps:
        parts = line.rstrip('\n').split(None, 5)
        if len(parts) == 6 and parts[2] == '00000000' and os.path.realpath(parts[5]) == real:
            return int(parts[0].split('-')[0], 16)
    return None


class ClientMemory:
    """Reads a running Linux client's memory: its symbols' run-time addresses (the binary is position independent)."""

    def __init__(self, pid, binary, writable=False):
        self.pid = pid
        with open(f'/proc/{pid}/maps') as maps:
            self.base = mapped_base(maps, os.path.realpath(binary))
        if self.base is None:
            raise OSError(f'{binary} is not mapped in process {pid}')
        self.symbols = {k: self.base + v for k, v in elf_symbols(binary, CAMERA_SYMBOLS.values()).items()}
        self.mem = open(f'/proc/{pid}/mem', 'r+b' if writable else 'rb', buffering=0)

    def read(self, address, size):
        self.mem.seek(address)
        return self.mem.read(size)

    def pointer(self, address):
        return struct.unpack('<Q', self.read(address, 8))[0]

    def floats(self, address, n):
        return list(struct.unpack(f'<{n}f', self.read(address, 4 * n)))

    def write_floats(self, address, values):
        self.mem.seek(address)
        self.mem.write(struct.pack(f'<{len(values)}f', *values))

    def close(self):
        self.mem.close()


def camera_address(memory, layout=CAMERA_LAYOUT):
    """Where the client's module camera is in its memory, or raises OSError saying why it can't be found."""
    sym = memory.symbols
    missing = [n for n in CAMERA_SYMBOLS.values() if n not in sym]
    if missing:
        raise OSError('the client has no symbol ' + ', '.join(missing))
    # Every link is null until the client has made it (the app manager too, just after it starts): reading address 0
    # through /proc/PID/mem is an I/O error (EIO), not a zero.
    p = sym[CAMERA_SYMBOLS['app']]
    for step in (0,) + tuple(layout['module']):
        p = memory.pointer(p)
        if not p:
            raise OSError('the client has no module camera (not in an area)')
        p += step
    cam = memory.pointer(p)
    vtable = memory.pointer(cam) if cam else 0
    if vtable != sym[CAMERA_SYMBOLS['camera_vtable']] + 0x10:
        raise OSError(f'the module camera is not where this client build keeps it (vtable {vtable - memory.base:#x})')
    return cam


def read_camera(memory, layout=CAMERA_LAYOUT):
    """The client's camera as it is now (a camera log's 'client'), or raises OSError saying why it can't be read."""
    sym = memory.symbols
    cam = camera_address(memory, layout)
    camera = {
        'eye': memory.floats(cam + layout['eye'], 3),
        'orientation': memory.floats(cam + layout['orientation'], 4),
        'fov': memory.floats(cam + layout['fov'], 1)[0],
        'clip': memory.floats(cam + layout['clip'], 2),
    }
    beh = memory.pointer(cam + layout['behaviour'])
    if beh and memory.pointer(beh) == sym[CAMERA_SYMBOLS['follow_vtable']] + 0x10:
        target = memory.pointer(beh + layout['target'])
        camera['follow'] = {
            'target': memory.floats(target + layout['target_position'], 3) if target else None,
            'offset': memory.floats(beh + layout['offset'], 3),
            'distance': memory.floats(beh + layout['distance'], 1)[0],
            'yaw': memory.floats(beh + layout['yaw'], 1)[0],
            'pitch': memory.floats(beh + layout['pitch'], 1)[0],
        }
    else:
        camera['follow'] = None
    return camera


def open_client_memory(client, binary):
    """A ClientMemory on the client's process, or a string saying why there is none."""
    if client is None or binary is None:
        return 'no Linux client of this run to read'
    try:
        return ClientMemory(client.pid, binary)
    except OSError as e:
        return f'the client could not be read: {e}'


def client_camera(memory):
    """read_camera, or {'unread': why}."""
    if isinstance(memory, str):
        return {'unread': memory}
    try:
        return read_camera(memory)
    except (OSError, struct.error) as e:
        return {'unread': str(e) or type(e).__name__}


FOV_RANGE = (5.0, 120.0)   # --fov, degrees top to bottom


class FovHolder(threading.Thread):
    """--fov: holds the client camera's view angle (degrees, vertical) at fov for the whole run, by writing it into
    the client's memory (CAMERA_LAYOUT 'fov') whenever it differs: NWScript has no way to set it, and the client
    sets it back on its own (loading an area, a cutscene's camera). Each area's camera is a new one, so it is found
    again every time."""

    INTERVAL = 0.05   # seconds between checks: a frame or two at the few frames a second the CPU draws

    def __init__(self, client, binary, fov):
        """client: a function giving the client process now (a stalled client is started again, as another)."""
        super().__init__(daemon=True)
        self.client, self.binary, self.fov = client, binary, fov
        self.stop_event = threading.Event()
        self.memory, self.pid, self.writes, self.why = None, None, 0, None

    def hold(self):
        """One check: writes the view angle if the client's camera is there and has another. True if it wrote."""
        pid = self.client().pid
        if self.memory is None or self.pid != pid:
            if self.memory:
                self.memory.close()
            self.memory, self.pid = ClientMemory(pid, self.binary, writable=True), pid
        cam = camera_address(self.memory)
        address = cam + CAMERA_LAYOUT['fov']
        if abs(self.memory.floats(address, 1)[0] - self.fov) < 1e-4:
            return False
        self.memory.write_floats(address, [self.fov])
        self.writes += 1
        return True

    def run(self):
        while not self.stop_event.wait(self.INTERVAL):
            if self.client().poll() is not None:
                continue
            try:
                self.hold()
                self.why = None
            except (OSError, struct.error) as e:
                # No camera yet (logging in, between areas); a client that can't be written is said once.
                why = str(e) or type(e).__name__
                if why != self.why and not why.startswith(('the client has no module camera', 'the module camera')):
                    log(f'--fov: {why}')
                self.why = why

    def stop(self):
        self.stop_event.set()
        if self.is_alive():
            self.join(2)
        log(f'--fov {self.fov:g}: written {self.writes} time' + ('' if self.writes == 1 else 's') +
            (f' ({self.why})' if not self.writes and self.why else ''))
        if self.memory:
            self.memory.close()


def parse_json(text):
    try:
        return json.loads(text) if text.strip() else None
    except ValueError:
        return None


def camera_looking(orientation):
    """The way the camera looks, a unit vector, from its orientation as the client keeps it (w, x, y, z): the camera
    looks down its own -z, with its x to the right of the picture."""
    w, x, y, z = orientation
    return [-2 * (x * z + w * y), -2 * (y * z - w * x), -(1 - 2 * (x * x + y * y))]


def camera_angles(v):
    """(direction, pitch) of a vector as SetCameraFacing counts them: direction 0 east, 90 north (None straight up or
    down); pitch from straight down."""
    flat = math.hypot(v[0], v[1])
    return (math.degrees(math.atan2(v[1], v[0])) % 360.0 if flat > 1e-6 else None,
            math.degrees(math.atan2(flat, -v[2])))


def camera_derived(camera):
    """What follows from the client's camera (read_camera): the way it looks (from its orientation alone), and, while
    it follows a creature, its pivot (the creature plus the offset), how far the eye is from it, the eye-to-pivot
    direction and pitch, and how far the eye was pulled in from the distance asked for."""
    if not camera.get('eye'):
        return None
    looking = camera_looking(camera['orientation'])
    direction, pitch = camera_angles(looking)
    derived = {'looking': looking, 'looking_direction': direction, 'looking_pitch': pitch}
    follow = camera.get('follow')
    if follow and follow.get('target'):
        pivot = [t + o for t, o in zip(follow['target'], follow['offset'])]
        to_pivot = [p - e for p, e in zip(pivot, camera['eye'])]
        distance = math.sqrt(sum(c * c for c in to_pivot))
        direction, pitch = camera_angles(to_pivot)
        derived.update(pivot=pivot, distance=distance, direction=direction, pitch=pitch,
                       pulled_in=follow['distance'] - distance)
    return derived


def camera_summary(record):
    """A still's camera in a few words for the run's log: where the eye is, how far from the pivot, and how far the
    cameraman stands from the shot."""
    eye, derived = (record.get('client') or {}).get('eye'), record.get('derived')
    if not eye:
        return ': camera not read (' + (record.get('client') or {}).get('unread', '?') + ')'
    text = ': eye at ' + ','.join(f'{v:.2f}' for v in eye)
    if derived:
        text += f", {derived['distance']:.2f} m from the pivot"
    if 'cameraman_distance' in record:
        text += f"; the cameraman {record['cameraman_distance']:.2f} m from the " + \
            ('pivot' if (record.get('server') or {}).get('pivot') else 'walker')
    return text


def camera_record(still, shot, angle, server, camera, before=None):
    """A still's camera log (<still>.camera.json; README: The camera log): the server's facts (the STILL line's JSON),
    the client's camera as read just after the still was grabbed, and what follows from it. moved: how far the eye
    moved while the still was grabbed (from before, read just before it)."""
    record = {'still': still, 'shot': shot, 'angle': angle, 'server': server, 'client': camera,
              'derived': camera_derived(camera) if 'unread' not in camera else None}
    if before and before.get('eye') and camera.get('eye'):
        record['moved'] = math.dist(before['eye'], camera['eye'])
    server = server or {}
    shot_at = server.get('pivot') or (server.get('walker') or {}).get('position')
    cameraman = (server.get('cameraman') or {}).get('position')
    if shot_at and cameraman:
        record['cameraman_distance'] = math.dist(shot_at, cameraman)
    return record


# --objects (README: Objects in a still): what the server logs of the objects near a still, projected through the
# client's camera into the picture.
OBJECTS_WITHIN = 60.0        # metres from the shot's pivot (or walker) the server lists objects within
# Boxes (lowest, highest corner, metres) for an object whose model can't be read: a part-based creature's has none.
GUESSED_BOX = {'placeable': ((-0.5, -0.5, 0.0), (0.5, 0.5, 1.5)), 'creature': ((-0.4, -0.4, 0.0), (0.4, 0.4, 1.9)),
               'door': ((-1.0, -0.2, 0.0), (1.0, 0.2, 3.0))}
MESH_NODES = ('trimesh', 'skin', 'danglymesh', 'animmesh')


def read_2da(text):
    """A 2da's rows as {row: {column: value}} (**** as None)."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines or not lines[0].startswith('2DA'):
        return {}
    body = lines[1:]
    if body and body[0].split()[0].upper() == 'DEFAULT:':
        body = body[1:]
    if not body:
        return {}
    columns, rows = body[0].split(), {}
    for line in body[1:]:
        try:
            cells = shlex.split(line, posix=True)
        except ValueError:
            cells = line.split()
        if cells and cells[0].isdigit():
            rows[int(cells[0])] = {c: (None if v == '****' else v) for c, v in zip(columns, cells[1:])}
    return rows


def quat_rotate(q, v):
    """v rotated by the unit quaternion q (w, x, y, z)."""
    w, x, y, z = q
    return [(1 - 2 * (y * y + z * z)) * v[0] + 2 * (x * y - w * z) * v[1] + 2 * (x * z + w * y) * v[2],
            2 * (x * y + w * z) * v[0] + (1 - 2 * (x * x + z * z)) * v[1] + 2 * (y * z - w * x) * v[2],
            2 * (x * z - w * y) * v[0] + 2 * (y * z + w * x) * v[1] + (1 - 2 * (x * x + y * y)) * v[2]]


def quat_mul(a, b):
    w1, x1, y1, z1 = a
    w2, x2, y2, z2 = b
    return [w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2, w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
            w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2, w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2]


def box_corners(lo, hi):
    return [[(lo, hi)[i & 1][0], (lo, hi)[i >> 1 & 1][1], (lo, hi)[i >> 2 & 1][2]] for i in range(8)]


MODEL_POINTS = 600   # at most this many of a model's points are projected (an ASCII model's vertices, evenly picked)


def extent_of(nodes):
    """The points of the meshes of nodes, in the model's frame (at most MODEL_POINTS): nodes is {name: (parent,
    position, orientation (w, x, y, z), points or None)}, each node's points in its own frame, placed by its
    parents'."""
    placed = {}

    def place(name, depth=0):
        if name not in placed:
            parent, pos, rot, _ = nodes[name]
            if parent in nodes and depth < 64:
                ppos, prot = place(parent, depth + 1)
                placed[name] = ([a + b for a, b in zip(ppos, quat_rotate(prot, pos))], quat_mul(prot, rot))
            else:
                placed[name] = (list(pos), list(rot))
        return placed[name]

    points = []
    for name, (_, _, _, pts) in nodes.items():
        if pts:
            pos, rot = place(name)
            points += [[a + b for a, b in zip(pos, quat_rotate(rot, p))] for p in pts]
    if not points:
        return None
    if len(points) > MODEL_POINTS:
        # the outermost first along each axis, so the picked ones still reach the model's edges
        ends = {id(max(points, key=lambda p: k * p[i])): None for i in range(3) for k in (-1, 1)}
        keep = [p for p in points if id(p) in ends]
        step = len(points) / (MODEL_POINTS - len(keep))
        points = keep + [points[int(i * step)] for i in range(MODEL_POINTS - len(keep))]
    return points


def ascii_points(text):
    """An ASCII model's drawn meshes' vertices (its geometry, not its animations), in the model's frame."""
    nodes, node, verts, in_geom = {}, None, 0, False
    for line in text.splitlines():
        words = line.split()
        if not words:
            continue
        key = words[0].lower()
        if verts:
            verts -= 1
            if node and node[3] is not None and len(words) >= 3:
                node[3].append([float(w) for w in words[:3]])
            continue
        if key == 'beginmodelgeom':
            in_geom = True
        elif key == 'endmodelgeom':
            in_geom = False
        elif not in_geom:
            continue
        elif key == 'node' and len(words) >= 3:
            node = [None, [0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0], [] if words[1].lower() in MESH_NODES else None]
            nodes[words[2].lower()] = node
        elif key == 'endnode':
            node = None
        elif node is None:
            continue
        elif key == 'parent' and len(words) >= 2:
            node[0] = words[1].lower()
        elif key == 'position' and len(words) >= 4:
            node[1] = [float(w) for w in words[1:4]]
        elif key == 'orientation' and len(words) >= 5:
            x, y, z, a = (float(w) for w in words[1:5])
            n = math.sqrt(x * x + y * y + z * z) or 1.0
            node[2] = [math.cos(a / 2)] + [c / n * math.sin(a / 2) for c in (x, y, z)]
        elif key == 'render' and len(words) >= 2 and words[1] == '0':
            node[3] = None   # drawn by nothing (a shadow or a helper)
        elif key == 'verts' and len(words) >= 2:
            verts = int(words[1])
    return extent_of({k: tuple(v) for k, v in nodes.items()})


def binary_points(data):
    """A compiled model's drawn meshes' vertices (or a mesh's box's corners, if they can't be read), in the model's
    frame: placed by its node's and parents' position and orientation controllers. Offsets: plenarius/nwn-mdl-spec
    spec/binary.md (MDL-BIN-002 file header, -020 node, -043 mesh) and ksy/nwn_mdl.ksy."""
    base = 12
    u32 = lambda o: struct.unpack_from('<I', data, base + o)[0]
    raw = struct.unpack_from('<I', data, 4)[0]
    nodes = {}

    def node(off, parent, depth):
        if depth > 64 or off + base + 112 > len(data):
            return
        name = data[base + off + 32:base + off + 64].split(b'\0')[0].decode('latin-1').lower() or f'@{off}'
        children, nchildren = u32(off + 72), u32(off + 76)
        keys, nkeys, values = u32(off + 84), u32(off + 88), u32(off + 96)
        flags = u32(off + 108)
        pos, rot = [0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0]
        for k in range(nkeys):
            ctype, _, _, vi, cols = struct.unpack_from('<IHHHB', data, base + keys + 12 * k)
            if ctype == 8:
                pos = list(struct.unpack_from('<3f', data, base + values + 4 * vi))
            elif ctype == 20:
                x, y, z, w = struct.unpack_from('<4f', data, base + values + 4 * vi)
                rot = [w, x, y, z]
        pts = None
        mesh = base + off + 112   # (the mesh header, after the node's)
        if flags & 0x20 and not flags & 0x200 and struct.unpack_from('<I', data, mesh + 108)[0]:
            lo = struct.unpack_from('<3f', data, mesh + 20)
            hi = struct.unpack_from('<3f', data, mesh + 32)
            if all(math.isfinite(c) and abs(c) < 1e4 for c in lo + hi) and all(a <= b for a, b in zip(lo, hi)):
                # its vertices (in the raw data), else the corners of its box
                verts, count = struct.unpack_from('<IH', data, mesh + 444)
                at = base + raw + verts
                if 0 < count and at + 12 * count <= len(data):
                    pts = [list(struct.unpack_from('<3f', data, at + 12 * i)) for i in range(count)]
                    if not all(lo[i] - 0.01 <= p[i] <= hi[i] + 0.01 for p in pts for i in range(3)):
                        pts = None
                pts = pts or box_corners(lo, hi)
        nodes[name] = (parent, pos, rot, pts)
        for c in range(nchildren):
            node(u32(children + 4 * c), name, depth + 1)

    try:
        node(u32(72), None, 0)
    except struct.error:
        return None
    return extent_of(nodes)


def model_points(data):
    """Points round a model's meshes (compiled or ASCII) in its frame, or None."""
    if data[:4] == b'\0\0\0\0':
        return binary_points(data)
    return ascii_points(data.decode('latin-1'))


class ObjectModels:
    """Objects' models' boxes, by their appearance rows, from the game, the module's haks and the module."""
    TWODAS = {'placeable': ('placeables.2da', 'ModelName'), 'creature': ('appearance.2da', 'RACE'),
              'door': ('doortypes.2da', 'Model'), 'generic': ('genericdoors.2da', 'ModelName')}

    def __init__(self, game, erfs, dirs, work):
        self.game, self.erfs, self.dirs = game, erfs, dirs
        self.dir = os.path.join(work, 'objects')
        os.makedirs(self.dir, exist_ok=True)
        self.twodas, self.extents = {}, {}

    def extract(self, names):
        names = [n for n in names if not os.path.exists(os.path.join(self.dir, n))]
        if names:
            subprocess.run(['nwn_resman_extract', '--quiet', '--root', self.game] +
                           (['--erfs', ','.join(self.erfs)] if self.erfs else []) +
                           (['--dirs', ','.join(self.dirs)] if self.dirs else []) + ['-d', self.dir] + names,
                           capture_output=True)

    def twoda(self, kind):
        name = self.TWODAS[kind][0]
        if name not in self.twodas:
            self.extract([name])
            path = os.path.join(self.dir, name)
            self.twodas[name] = read_2da(open(path, encoding='latin-1').read()) if os.path.exists(path) else {}
        return self.twodas[name]

    def model(self, obj):
        """The model an object (an OBJECT line's) is drawn with, or None (a part-based creature: many)."""
        kind, row = obj.get('type'), obj.get('appearance', 0)
        if kind == 'door' and not row:
            kind, row = 'generic', obj.get('generic', 0)
        if kind not in self.TWODAS:
            return None
        cells = self.twoda(kind).get(row) or {}
        if kind == 'creature' and (cells.get('MODELTYPE') or '').upper().startswith('P'):
            return None
        name = cells.get(self.TWODAS[kind][1])
        return name.lower() if name else None

    def boxes(self, objects):
        """{model: its points (model_points) or None} for objects' models, read in one go."""
        models = {self.model(o) for o in objects} - {None}
        self.extract(sorted(m + '.mdl' for m in models if m not in self.extents))
        for m in models:
            if m not in self.extents:
                path = os.path.join(self.dir, m + '.mdl')
                try:
                    with open(path, 'rb') as f:
                        self.extents[m] = model_points(f.read())
                except (OSError, ValueError, IndexError, struct.error):
                    self.extents[m] = None
        return {m: self.extents[m] for m in models}


def project(camera, point, size):
    """A world point's pixel (x, y) in the still and its depth in front of the eye (metres), through the client's
    camera (read_camera's: the eye, its orientation, its vertical view angle); None behind the near clip."""
    w, h = (int(n) for n in size.split('x'))
    q = camera['orientation']
    rel = [p - e for p, e in zip(point, camera['eye'])]
    inv = [q[0], -q[1], -q[2], -q[3]]
    cx, cy, cz = quat_rotate(inv, rel)   # the camera's own frame: x right, y up, looking down -z
    near = (camera.get('clip') or [0.1])[0]
    if -cz < near:
        return None
    f = 1 / math.tan(math.radians(camera['fov']) / 2)
    return ((1 + f * cx / -cz * h / w) * w / 2, (1 - f * cy / -cz) * h / 2, -cz)


def objects_in_view(objects, camera, size, boxes, models):
    """The objects (OBJECT lines') whose model is in the still, nearest the eye first, each with the box round its
    model's points' pixels (x0, y0, x1, y1, cut to the still), the pixels of its base (its position) and its middle
    (half its height over its position; None out of the picture), whether it reaches past the still's edge (partly) and whether its box is its
    model's or a guess (a part-based creature, or a model that couldn't be read)."""
    w, h = (int(n) for n in size.split('x'))
    far = (camera.get('clip') or [0, 1e9])[1]
    seen = []
    for obj in objects:
        model = models.model(obj)
        box = boxes.get(model)
        points = box or box_corners(*GUESSED_BOX.get(obj.get('type'), GUESSED_BOX['placeable']))
        scale = obj.get('scale') or 1.0
        turn = math.radians(obj.get('facing', 90.0) - 90.0)   # a model faces north (+y) at facing 90
        c, sn = math.cos(turn), math.sin(turn)
        pos = obj['position']
        pixels = []
        for x, y, z in points:
            x, y, z = x * scale, y * scale, z * scale
            p = project(camera, [pos[0] + c * x - sn * y, pos[1] + sn * x + c * y, pos[2] + z], size)
            if p:
                pixels.append(p)
        base = project(camera, pos, size)
        middle = project(camera, [pos[0], pos[1], pos[2] + scale * (min(p[2] for p in points) +
                                                                     max(p[2] for p in points)) / 2], size)
        if not pixels or min(p[2] for p in pixels) > far:
            continue
        x0, y0 = min(p[0] for p in pixels), min(p[1] for p in pixels)
        x1, y1 = max(p[0] for p in pixels), max(p[1] for p in pixels)
        if x1 < 0 or y1 < 0 or x0 >= w or y0 >= h:
            continue
        cut = [max(0, round(x0)), max(0, round(y0)), min(w - 1, round(x1)), min(h - 1, round(y1))]
        inside = lambda p: [int(p[0]), int(p[1])] if p and 0 <= p[0] < w and 0 <= p[1] < h else None
        # Its number: at its base, else its middle, else toward its base (or middle) off the picture, at its box's edge.
        toward = inside(base) or inside(middle) or base or middle
        label = ([min(max(round(toward[0]), cut[0]), cut[2]), min(max(round(toward[1]), cut[1]), cut[3])] if toward
                 else cut[:2])
        seen.append({**{k: obj.get(k) for k in ('type', 'tag', 'resref', 'name', 'position', 'facing')},
                     'model': model, 'distance': round(math.dist(camera['eye'], pos), 2), 'box': cut,
                     'base': inside(base), 'middle': inside(middle), 'label': label,
                     'partly': len(pixels) < len(points) or cut != [round(x0), round(y0), round(x1), round(y1)],
                     'size': 'model' if box else 'guessed'})
    seen.sort(key=lambda o: o['distance'])
    for n, o in enumerate(seen, 1):
        o['n'] = n
    return seen


def label_still(still, seen, path, size=STILLS_SIZE):
    """A copy of the still with each object's box and its number (at its label: objects_in_view); the nearest drawn
    last, on top."""
    colours = ['yellow', 'cyan', 'magenta', 'lime', 'orange', 'white']
    w, h = (int(n) for n in size.split('x'))
    filters = []
    for o in reversed(seen):
        x0, y0, x1, y1 = o['box']
        colour = colours[(o['n'] - 1) % len(colours)]
        filters.append(f'drawbox=x={x0}:y={y0}:w={max(1, x1 - x0)}:h={max(1, y1 - y0)}:color={colour}@0.9:t=2')
        tx, ty = min(max(0, o['label'][0] - 6), w - 30), min(max(0, o['label'][1] - 10), h - 24)
        filters.append(f"drawtext=text='{o['n']}':x={tx}:y={ty}:fontsize=20:fontcolor={colour}"
                       ':box=1:boxcolor=black@0.6:boxborderw=4')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', still] + (['-vf', ','.join(filters)] if filters else [])
                   + ['-frames:v', '1', path], check=False)


def write_objects(path, record, objects, models, size):
    """--objects: <still>.objects.json, the objects in the still, and <still>.objects.png, the still labelled.
    Returns how many are in it, or None if the camera wasn't read."""
    camera = record.get('client') or {}
    if not camera.get('eye'):
        return None
    seen = objects_in_view(objects, camera, size, models.boxes(objects), models)
    base = os.path.splitext(path)[0]
    with open(base + '.objects.json', 'w') as f:
        json.dump({'still': os.path.basename(path), 'near': len(objects), 'objects': seen}, f, indent=1)
    label_still(path, seen, base + '.objects.png', size)
    return len(seen)


def take_stills(slog, out, db, client=None, binary=None, models=None, lifts=None):
    """Save every still the server asks for (STILL n) as out/<shot>-NN.png, counting each in db so the server turns
    to the next angle, with the client's camera beside it (<shot>-NN.camera.json; binary: the Linux client's, to read
    it by), and a contact sheet per shot (<shot>-sheet.png). models (--objects, an ObjectModels): the objects in each
    still too (<shot>-NN.objects.json and .objects.png). Returns the sheets."""
    name, stills, previous, sheets, memory, near = '', [], None, [], None, []
    # The longest wait between markers is a slow client loading an area.
    for what, rest in markers(slog, 600):
        if what == 'ROLL':
            name, stills = re.sub(r'[^A-Za-z0-9_-]', '', rest), []
            log(f'stills of {name}')
        elif what == 'OBJECT':
            obj = parse_json(rest.partition(' ')[2])
            if obj and obj.get('position'):
                near.append(obj)
        elif what == 'STILL':
            if client and client.poll() is not None:
                die(f'the game client stopped (exit {client.returncode}); see {out}/client.log')
            angle, _, server = rest.partition(' ')
            # The first still waits for the client to load the area. The server holds each angle for up to 600 s:
            # a slow client gets most of that, rather than saving the last angle again.
            if not wait_for_angle(STILL_WAIT, previous if stills else None):
                log(f'  angle {angle}: the picture did not settle; saved as it was')
            path = os.path.join(out, f'{name}-{int(angle):02d}.png')
            if memory is None:
                memory = open_client_memory(client, binary)
            before = client_camera(memory)
            previous = grab(path)   # the server holds this angle until the count below goes up
            after = client_camera(memory)
            stills.append(path)
            record = camera_record(os.path.basename(path), name, int(angle), parse_json(server), after, before)
            if lifts and name in lifts:
                record['lifted'] = lifts[name]
            with open(os.path.splitext(path)[0] + '.camera.json', 'w') as f:
                json.dump(record, f, indent=1)
            with sqlite3.connect(db, timeout=30) as conn:
                conn.execute('UPDATE stills SET n = n + 1')
            log(f'  still {angle}' + camera_summary(record))
            if models:
                seen = write_objects(path, record, near, models, STILLS_SIZE)
                log(f'  {seen} of {len(near)} objects near it in the still' if seen is not None
                    else '  objects not placed: the camera was not read')
            near = []
        elif what == 'CUT' and stills:
            # -sheet: a spot's name can end in two digits (its y), as the stills do (-NN).
            sheets.append(os.path.join(out, name + '-sheet.png'))
            contact_sheet(stills, sheets[-1])
    if isinstance(memory, ClientMemory):
        memory.close()
    return sheets


def film_video(slog, out, size, seconds, desktop=True, sink=None, fps=30, master=False, slow=None, sound=None):
    """Record every shot from its ROLL to its CUT as out/<shot>.mp4 (a master: also <shot>.mov, made once every shot
    is recorded). On the desktop, the game's window is brought to the front first, and your default output's sound is
    recorded unless sink is given. sound: a GameSound, whose sound from the shot's first frame on is put into it."""
    recorder = None
    masters = []
    starts = {}
    try:
        # The longest wait between markers is a shot (--seconds) plus loading the next area.
        for what, rest in markers(slog, (seconds + 120) / (slow or 1)):
            if what == 'ROLL':
                name = re.sub(r'[^A-Za-z0-9_-]', '', rest)
                log(f'recording {name}')
                if desktop:
                    raise_client()
                park_pointer(size)
                path = os.path.join(out, name + ('.master.mkv' if master else '.mp4'))
                starts.pop(path, None)
                cue = (lambda p=path: starts.setdefault(p, sound.now())) if sound else None
                recorder = record(path, size, sink or ('default' if desktop else None), fps, master, slow, cue)
                if master:
                    masters.append(name)
            elif what == 'CUT' and recorder:
                recorder.send_signal(signal.SIGINT)
                recorder.wait()
                if sound:
                    recorder.reader.join(10)
                    sound.add_to(path, starts.get(path))
                recorder = None
    finally:
        if recorder:
            recorder.send_signal(signal.SIGINT)
            recorder.wait()
    # Encoded after the last shot, so the encoder doesn't take the CPU from a shot being recorded.
    for name in masters:
        base = os.path.join(out, name)
        finish_master(base + '.master.mkv', base + '.mov', base + '.mp4')


def remove_server_files(image, work):
    """The server writes into its home (work/server: nwsync, the database) as the container's user, root: remove
    them from a container of the same image, or the work folder is left behind each run."""
    if os.path.isdir(os.path.join(work, 'server')):
        subprocess.run(['docker', 'run', '--rm', '-v', f'{work}:/work', '--entrypoint', 'rm', image, '-rf',
                        '/work/server'], capture_output=True)


def check_tools(args):
    tools = ([] if args.local else ['docker']) + ['nwn_erf', 'nwn_gff', 'nwn_script_comp', 'ffmpeg', 'xdotool'] + (
        ['wine', 'wineboot', 'winepath', 'wineserver'] if args.windows else [])
    tools += ['Xvfb'] if args.stills or getattr(args, 'cpu', False) or args.vglrun else ['xrandr']
    for tool in tools:
        if not shutil.which(tool):
            die(f'{tool} not found (README.md lists what is needed)')


def cmd_film(args):
    # Films off screen on the GPU when VirtualGL is there (README: Filming off screen), else on the desktop.
    args.vglrun = None if args.stills or args.cpu or args.desktop else find_vglrun(args.vglrun)
    args.sink = args.game_sound = None
    if not args.stills and not args.cpu and not args.vglrun:
        # A locked or sleeping screen is what would be recorded: keep the desktop awake while filming.
        if not os.environ.get('NWN_DIRECTOR_INHIBITED') and shutil.which('gnome-session-inhibit'):
            os.environ['NWN_DIRECTOR_INHIBITED'] = '1'
            os.execvp('gnome-session-inhibit', ['gnome-session-inhibit', '--inhibit', 'idle', '--reason',
                                                'nwn-director filming', sys.executable] + sys.argv)
        os.environ.setdefault('DISPLAY', ':0')
        if screen_locked():
            die('the screen is locked; unlock it and run again')
    check_tools(args)
    game = find_game(args.game, args.windows)
    out = given_out(args.out) if args.out else fresh_out()
    offscreen = bool(args.stills or args.cpu or args.vglrun)
    args.lock = machine_lock(args.lock_wait, desktop=not offscreen)   # held until the run ends
    # Each slot's server (Docker's, or with --local the client's own) on a port of its own.
    args.port = args.port or 5121 + SLOT - 1
    stop_on_signals(args.time_limit)
    twice_if_frozen(lambda a: film_once(a, game, out), args, out)
    log(f'done: {out}')


def film_once(args, game, out):
    """One try of cmd_film, from the module's copy to the cleanup. Raises ClientFrozen if the client froze."""
    offscreen = bool(args.stills or args.cpu or args.vglrun)
    # The module's copy (unpacked and packed: twice its size) on disk, not in /tmp, which is in memory on some systems.
    cache = os.path.expanduser('~/.cache/nwn-director')
    os.makedirs(cache, exist_ok=True)
    # A --local run removes an earlier Docker run's files too (with a container), but leaves any server running.
    remove_dead_runs(cache, args.image, container=not args.local)
    work = tempfile.mkdtemp(prefix=work_prefix(), dir=cache)
    # A client folder of this run's own unless one is given: nothing of an earlier run's (its settings, the module it
    # played, its logs) or of another run's.
    args.client_dir = args.client_dir or os.path.join(work, 'client')
    # The neverwinter.nim tools look for an NWN user folder; on a server or CI runner there may be
    # none where they look.
    user = os.path.expanduser(args.user_dir)
    os.environ.setdefault('NWN_HOME', user if os.path.isdir(user) else work)
    clients, logs, slog, xvfb, sink_module, cdir, holder, watch = [], [], None, None, None, None, None, None
    size = STILLS_SIZE if args.stills or args.cpu else FILM_SIZE if args.vglrun else None
    try:
        home = prepare(args, game, work)
        for shot, lifted in getattr(args, 'lifts', {}).items():
            with open(os.path.join(out, shot + '.lifts.json'), 'w') as f:
                json.dump({'shot': shot, 'clearance': args.clearance, 'lifted': lifted}, f, indent=1)
        if not args.local:
            log('starting the server')
            start_server(args, home)
            slog = ServerLog()
            slog.wait_for(r'DIRECTOR: module loaded', 600)

        if args.stills or args.cpu:
            xvfb = start_display(STILLS_SIZE)
            how = ' (drawing on the CPU, in a virtual display' + (', its sound into a file' if args.sound else '') + ')'
            args.game_sound = GameSound(work) if args.sound else None
        elif args.vglrun:
            xvfb = start_display(FILM_SIZE)
            sink_module = start_sink()
            args.sink = slotted(SINK) if sink_module else None
            how = ' (drawing on the GPU through VirtualGL, in a virtual display' + \
                  ('' if args.sink else '; no sound: no sink of its own') + ')'
        else:
            how = ' (on your desktop: VirtualGL not found)'
        log('starting the game client' + (', with its own server' if args.local else '') + how)
        cdir = prepare_client(args)
        db = os.path.join(home, 'database', 'director.sqlite3')
        if args.local:
            os.makedirs(os.path.join(cdir, 'modules'), exist_ok=True)
            shutil.move(os.path.join(home, 'modules', 'director.mod'),
                        os.path.join(cdir, 'modules', LOCAL_MODULE + '.mod'))
            if args.stills:
                db = stills_db(os.path.join(cdir, 'database'))

        def launch():
            for client in clients:
                stop_process(client)
            logs.append(open(os.path.join(out, 'client.log'), 'a'))
            clients.append(start_client(args, game, cdir, logs[-1]))

        launch()
        size = size or screen_size()
        watch = freeze_watch(lambda: clients[-1], getattr(args, 'frozen_after', 0))
        client_log = os.path.join(cdir, 'logs', 'nwclientLog1.txt')
        if args.local:
            slog = ServerLog(client_log, clients[-1])

        def relaunch():
            # --local: the server is the client's own, so its log starts again with the new client; the stalled
            # client's log is kept beside it (out/logs).
            nonlocal slog
            if not args.local:
                return launch()
            for client in clients:
                stop_process(client)
            slog.close()
            if os.path.exists(client_log):
                os.replace(client_log, os.path.join(cdir, 'logs', 'nwclientLog1-first-try.txt'))
            launch()
            slog = ServerLog(client_log, clients[-1])
            return slog

        if getattr(args, 'fov', None):
            holder = FovHolder(lambda: clients[-1], client_binary(game), args.fov)
            holder.start()
        slog = log_in(slog, size, screenshot=os.path.join(out, 'no-cameraman.png') if offscreen else None,
                      raise_window=not offscreen, restart=relaunch, slow=getattr(args, 'slow', None),
                      local=args.local)
        if args.stills:
            models = ObjectModels(game, [os.path.join(args.hak_dir, h + '.hak') for h in reversed(args.module_haks)],
                                  [os.path.join(work, 'module')], work) if args.objects else None
            take_stills(slog, out, db, clients[-1], None if args.windows else client_binary(game), models,
                        getattr(args, 'lifts', None))
        else:
            # The longest shot: --seconds, or a flight's own length.
            longest = max([args.seconds] + [spec['keys'][-1]['t'] for kind, _, spec, _ in args.shot_specs
                                             if kind == 'flight'] +
                          [spec['seconds'] for kind, _, spec, _ in args.shot_specs
                           if kind == 'actor' and 'seconds' in spec])
            film_video(slog, out, size, longest, desktop=not offscreen, sink=args.sink, fps=args.fps,
                       master=args.master, slow=getattr(args, 'slow', None), sound=args.game_sound)
    except ClientFrozen as e:
        if offscreen:
            grab(os.path.join(out, 'frozen.png'), size)
        raise ClientFrozen(frozen_report(e, slog, cdir)) from None
    finally:
        def stop_clients():
            for client in clients:
                # SIGKILL: on a normal quit the client crashes tearing down the cameraman's cutscene
                # invisibility effect and leaves a crash dialog on the desktop.
                stop_process(client)
            for f in logs:
                f.close()

        def stop_server():
            if not args.keep_server and not args.local:
                subprocess.run(['docker', 'rm', '-f', container_name()], capture_output=True)
                remove_server_files(args.image, work)

        cleanup(lambda: watch.stop() if watch else None,
                lambda: holder.stop() if holder else None,
                stop_clients,
                lambda: remove_key_copy(args),
                lambda: stop_wine() if args.windows else None,
                lambda: stop_process(xvfb),
                lambda: slog.close() if slog else None,
                lambda: stop_sink(sink_module),
                lambda: save_client_logs(cdir, out) if cdir else None,
                stop_server,
                lambda: shutil.rmtree(work, ignore_errors=True))


def shot_specs(args):
    """The shots asked for, as (kind, area, where, event) in filming order; dies on anything malformed."""
    specs = [('walk', a.strip(), None, None) for a in (args.areas or '').split(',') if a.strip()]
    for spot in args.spot:
        area, sep, where_ = spot.partition('@')
        if not sep or not area or not where_:
            die(f'--spot {spot}: expected AREA@X,Y or AREA@TAG')
        specs.append(('spot', area.strip(), where_.strip(), None))
    for event in args.event:
        place, sep, code = event.partition('=')
        area, sep2, where_ = place.partition('@')
        if not sep or not sep2 or not area or not where_ or not code.strip():
            die(f'--event {event}: expected AREA@X,Y=CODE or AREA@TAG=CODE')
        specs.append(('spot', area.strip(), where_.strip(), code.strip()))
    for scene in args.scene:
        place, sep, code = scene.partition('=')
        area, sep2, where_ = place.partition('@')
        if not sep or not sep2 or not area or not where_ or not code.strip():
            die(f'--scene {scene}: expected AREA@X,Y=CODE or AREA@TAG=CODE')
        specs.append(('scene', area.strip(), where_.strip(), code.strip()))
    for path in args.flight:
        spec = load_flight(path)
        specs.append(('flight', spec['area'].strip(), spec, None))
    for path in args.actor:
        spec = load_actor(path)
        area = spec['area'].partition('@')[0].strip() if 'area' in spec else None
        if 'area' in spec and not area:
            die(f'--actor {path}: area must be AREA@X,Y or AREA@X,Y/FACING')
        specs.append(('actor', area, spec, None))
    if not specs:
        die('nothing to film: give --areas, --spot, --event, --scene, --flight or --actor')
    if args.stills < 0:
        die('--stills needs a number of stills')
    if args.stills and (args.areas or args.scene or args.actor):
        die('--stills takes spots (--spot, --event) and flights (--flight), not --areas, --scene or --actor')
    if args.stills == 1 and args.flight:
        die('--stills along a flight needs at least 2 (its first key and its last)')
    return specs


def add_machine_options(parser):
    """Options for running a client on a machine others share (README: On a shared machine)."""
    parser.add_argument('--cd-key', metavar='FILE',
                        help='a CD key file (cdkey.ini or nwncdkey.ini) for the client, instead of your user '
                             "folder's; copied into the client's folder for the run and removed after")
    parser.add_argument('--lock-wait', type=float, default=3600, metavar='SECONDS',
                        help='how long to wait for another game client on this machine to finish (3600; 0: fail '
                             'at once)')
    parser.add_argument('--time-limit', type=float, default=7200, metavar='SECONDS',
                        help='stop the run after this long, killing its client and display (7200; 0: no limit)')
    parser.add_argument('--frozen-after', type=float, default=FROZEN_AFTER, metavar='SECONDS',
                        help="a game client whose main thread has stood still this long is frozen: it is stopped and "
                             f'the run started again once ({FROZEN_AFTER:g}; 0: never; README: A client that freezes)')


def check_machine_options(args):
    if 0 < getattr(args, 'frozen_after', 0) < 10:
        die('--frozen-after is at least 10 seconds (0: never)')
    if args.cd_key:
        if not os.path.isfile(args.cd_key):
            die(f'no CD key file at {args.cd_key}')
        args.game_key = key_file(args.cd_key)
        if not args.game_key:
            die(f'{args.cd_key} has no YourKey= or Key= line')


def main():
    # No abbreviations: a new option (--time) would quietly take over a short form of another (--time-limit).
    p = argparse.ArgumentParser(allow_abbrev=False,
                                description='Film NWN:EE module areas: walkthroughs, spots, events and stills.')
    p.add_argument('--version', action='version', version='%(prog)s ' + __version__)
    sub = p.add_subparsers(dest='command', required=True)

    a = sub.add_parser('areas', allow_abbrev=False, help="list a module's areas")
    a.add_argument('module')
    a.set_defaults(func=cmd_areas)

    f = sub.add_parser('film', allow_abbrev=False, help='film walkthroughs, spots, events or stills')
    f.add_argument('module', help='the .mod to film (it is copied, never changed)')
    f.add_argument('--areas', help='walkthroughs: areas (resrefs or tags), comma-separated, in filming order')
    f.add_argument('--spot', action='append', default=[], metavar='AREA@X,Y[/FACING]|AREA@TAG',
                   help='circle one place: a point in an area, or an object by tag; /FACING starts the '
                        'circle looking that way, as a bug report\'s location gives it (repeatable)')
    f.add_argument('--event', action='append', default=[], metavar='AREA@X,Y=CODE|AREA@TAG=CODE',
                   help='a spot where CODE runs a few seconds in (with --stills: first, then the stills): a script '
                        'of the module, or NWScript statements (checked before filming), with OBJECT_SELF the tagged '
                        'object (or the invisible walker at the point) (repeatable)')
    f.add_argument('--scene', action='append', default=[], metavar='AREA@X,Y=CODE|AREA@TAG=CODE',
                   help='film a cutscene as a player sees it: the cameraman, visible and with its own camera, '
                        'stands at the place and CODE (a script of the module, or NWScript statements) runs on it '
                        'at the roll; the module moves the camera, for --seconds (repeatable)')
    f.add_argument('--flight', action='append', default=[], metavar='FILE',
                   help='a camera flight: keyframes (where, how high, which way, pitch) in a JSON file, flown smoothly '
                        'in its own time (README: Flights) (repeatable)')
    f.add_argument('--actor', action='append', default=[], metavar='FILE',
                   help='a character standing, walking and running (mounted or not) in a small flat area, from the '
                        'spec in FILE: README, Actors (repeatable)')
    f.add_argument('--cpu', action='store_true',
                   help='film in a virtual display of its own, drawing on the CPU: no GPU or desktop needed, at the '
                        'few frames a second the CPU manages, at 960x540')
    f.add_argument('--lighting', action='store_true',
                   help='with --cpu or --stills: keep shaders, enhanced lighting and shadows at full quality '
                        'instead of turning them off, to judge light and shadows; frames take longer')
    f.add_argument('--sound', action='store_true',
                   help="with --cpu: record the game's sound too, from a file the client writes at the pace of its "
                        "clock, so it stays in step (with --slow too: game-time sound at its own pitch). Films on the "
                        'GPU or the desktop always have sound (README: Sound)')
    f.add_argument('--fps', type=int, default=30,
                   help='frames a second the videos are recorded at, constant (30: smoother than 60 on a client that '
                        'draws 30 to 50)')
    f.add_argument('--master', action='store_true',
                   help='record losslessly, then make each video a ProRes 422 HQ .mov (to edit) and a high-quality '
                        '.mp4 (to watch), once every shot is recorded')
    f.add_argument('--character', help="the cameraman's character (.bic); not needed with --local")
    f.add_argument('--local', action='store_true',
                   help="run the module on the client's own server (+TestNewModule) instead of Docker: no Docker, "
                        'no CD key and no character needed (README: On a shared machine)')
    f.add_argument('--stills', type=int, default=0, metavar='N',
                   help='spots as N stills (one every 360/N degrees), and flights as N stills evenly along the flight '
                        '(the first key to the last), with a contact sheet, instead of a video, drawn on the CPU in a '
                        'virtual display: no GPU, and your desktop is left alone')
    f.add_argument('--eye', metavar='METRES[,METRES...]',
                   help=f"spots' (and events') camera this high over the spot's ground (default {SPOT_EYE:.1f}; 1.7: "
                        'standing eye level), looking at a point 1 m over the spot (level, from lower); stills and '
                        'videos. A list films each spot once per height, paired in order with --distance')
    f.add_argument('--distance', metavar='METRES[,METRES...]',
                   help=f"spots' camera this far from the spot across the ground (default {SPOT_OUT:.1f}); the camera "
                        'is at most 40 m from the point it looks at')
    f.add_argument('--pitch', type=float, metavar='DEGREES',
                   help="spots' (and events') camera tilt: 1 looks straight down, 89 level, the most the game "
                        "allows (with its 45 degree view, nothing more than about 22 degrees over the horizon shows); "
                        f'{SPOT_DIST:g} m from a point 1 m over the spot, or --distance across the ground. Not with '
                        '--eye')
    f.add_argument('--fov', type=float, metavar='DEGREES',
                   help="the camera's view angle, top to bottom, held for every shot: less zooms in (the game's is "
                        '45; README: Zoom)')
    f.add_argument('--clearance', type=float, default=FLIGHT_CLEARANCE, metavar='METRES',
                   help=f"how high over the ground a flight's camera keeps, all the way (default {FLIGHT_CLEARANCE:g}; "
                        'README: Ground clearance)')
    f.add_argument('--no-fog', action='store_true',
                   help="film with the areas' fog off and drawn out to 1000 m (default: the area's fog and far clip, "
                        'or the look\'s)')
    f.add_argument('--objects', type=float, nargs='?', const=OBJECTS_WITHIN, metavar='METRES',
                   help='stills: beside each still, the placeables, creatures and doors in it, with their tag, '
                        'resref, position and box in the picture (<still>.objects.json), and the still with their '
                        f'boxes numbered (<still>.objects.png); those within METRES of the shot ({OBJECTS_WITHIN:g})')
    f.add_argument('--slow', type=float, metavar='FACTOR',
                   help='videos: run the game on a clock slowed to FACTOR of real time (0.1: ten times slower), '
                        'recorded so the video plays at game speed, with every frame drawn; for a client drawing a '
                        'few frames a second (--cpu). Needs --local and libfaketime; sound only with --sound '
                        '(README: A slowed clock)')
    f.add_argument('--windows', action='store_true',
                   help="the game's Windows client under Wine instead of the Linux one (README: The Windows client)")
    f.add_argument('--desktop', action='store_true',
                   help='film on your desktop even when VirtualGL is there (videos only)')
    f.add_argument('--vglrun', metavar='PATH',
                   help="VirtualGL's vglrun, to film off screen on the GPU ($NWN_DIRECTOR_VGLRUN; else found on "
                        'PATH, in /opt/VirtualGL/bin or ~/.local/opt/virtualgl/opt/VirtualGL/bin)')
    f.add_argument('--look', metavar='LOOK[,LOOK...]',
                   help='film every shot in each of these looks (looks.json: golden-hour, misty-dawn, moonlit, storm; '
                        'none: as without), in a copy of its area with the look\'s light')
    f.add_argument('--time', metavar='TIME[,TIME...]',
                   help='film every shot at each of these times of day: dawn, day, dusk, night (the module\'s own '
                        'hours) or an hour 0 to 23, in the area\'s own light (10:00 without; a look keeps its own)')
    f.add_argument('--looks', dest='looks_file', default=LOOKS_FILE, metavar='FILE',
                   help='another looks file (looks.json)')
    f.add_argument('--sky', action='append', default=[], metavar='LOOK=ROW',
                   help='film LOOK under skyboxes.2da row ROW instead of its own sky (repeatable)')
    f.add_argument('--seconds', type=float, default=45, help='seconds to film each shot at most (45)')
    f.add_argument('--run', action='store_true', help='the walker runs instead of walking')
    f.add_argument('--out', help='folder for the videos (out/<date-time>)')
    f.add_argument('--game', help='NWN:EE install folder (found by itself in the usual places)')
    f.add_argument('--user-dir', default=USER_DIR, help=f'your NWN user folder ({USER_DIR})')
    f.add_argument('--hak-dir', help='the haks the module needs (your user folder\'s hak)')
    f.add_argument('--tlk-dir', help='the custom TLK the module needs (your user folder\'s tlk)')
    f.add_argument('--client-dir',
                   help="the cameraman client's own user folder, kept between runs (default: a fresh one each run, "
                        'removed after)')
    f.add_argument('--port', type=int, help='server port on 127.0.0.1 (5121; 5122 in slot 2 and so on)')
    f.add_argument('--image', default=SERVER_IMAGE, help=f'server Docker image ({SERVER_IMAGE})')
    f.add_argument('--keep-server', action='store_true', help='leave the server running afterwards')
    f.add_argument('--script-log', action='store_true',
                   help='log every script the server runs (with --keep-server: docker logs nwn-director)')
    add_machine_options(f)
    f.set_defaults(func=cmd_film)

    import gui
    gui.add_commands(sub, USER_DIR, SERVER_IMAGE)
    import session
    session.add_commands(sub, USER_DIR, SERVER_IMAGE)

    args = p.parse_args()
    if args.command in ('film', 'gui') or getattr(args, 'client_command', '') == 'start':
        check_machine_options(args)
    if args.command == 'gui':
        user = os.path.expanduser(args.user_dir)
        args.hak_dir = os.path.expanduser(args.hak_dir or os.path.join(user, 'hak'))
        args.tlk_dir = os.path.expanduser(args.tlk_dir or os.path.join(user, 'tlk'))
        if not os.path.exists(args.character):
            die(f'no character at {args.character}')
    if args.command == 'film':
        user = os.path.expanduser(args.user_dir)
        args.hak_dir = os.path.expanduser(args.hak_dir or os.path.join(user, 'hak'))
        args.tlk_dir = os.path.expanduser(args.tlk_dir or os.path.join(user, 'tlk'))
        if not args.character and not args.local:
            die('--character is needed (or --local)')
        if args.character and not os.path.exists(args.character):
            die(f'no character at {args.character}')
        if not 1 <= args.fps <= 60:
            die('--fps is 1 to 60')
        args.spot_cameras = spot_cameras(args.eye, args.distance, args.pitch)
        if args.sound:
            if args.stills:
                die('--sound is for videos; stills have none')
            if args.cpu and args.windows:
                die("--sound with --cpu takes the Linux client only (its sound file is OpenAL Soft's)")
        if args.objects is not None:
            if not args.stills:
                die('--objects is for stills (--stills N)')
            if args.windows:
                die("--objects takes the Linux client only: it places objects by the client's camera, read from it")
            if not 0 < args.objects <= 1000:
                die('--objects: METRES is more than 0 and at most 1000')
        if not 0 <= args.clearance <= 20:
            die('--clearance is metres from 0 to 20')
        if args.fov is not None:
            if not FOV_RANGE[0] <= args.fov <= FOV_RANGE[1]:
                die(f'--fov is degrees from {FOV_RANGE[0]:g} to {FOV_RANGE[1]:g}')
            if args.windows:
                die("--fov takes the Linux client only: it is written into the client's memory")
        if args.slow is not None:
            if not 0.01 <= args.slow < 1:
                die('--slow is a factor from 0.01 to just under 1 (0.1: ten times slower)')
            if args.stills:
                die('--slow is for videos; stills already wait for every picture')
            if not args.local:
                die("--slow needs --local: the client's clock is slowed, and with --local its server runs on it too")
            if args.windows:
                die('--slow takes the Linux client only')
            args.faketime = find_faketime()
        args.shot_specs = shot_specs(args)
        args.look_table = load_looks(args.looks_file, args.sky)
        args.looks = look_names(args.look, args.look_table)
        args.times = parse_times(args.time) if args.time is not None else None
    args.func(args)


if __name__ == '__main__':
    main()

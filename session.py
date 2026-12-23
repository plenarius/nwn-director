"""A game client you drive: a server, a real client logged in to it, and commands to work it.

    director.py client start [MODULE.mod | --checkout NWN-MODULE] [--character CHAR.bic] [--scale 1.5] [options]
    director.py client run 'NWScript'      run it on the player, print what it logged
    director.py client shot FILE.png       the screen (its pixels are what click takes)
    director.py client click X Y | move X Y | scroll X Y NOTCHES | type TEXT | key KEYS
    director.py client events [--wait S]   the NUI events the server got since the last look, a JSON line each
    director.py client status | stop

`start` leaves a keeper process running, which holds the machine's client slot, the server, the virtual display and the
client, and cleans up after them however it ends. The other commands find it by its state file. See README.md, "A
client you drive".
"""
import glob
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

import director as d
import gui

CACHE = '~/.cache/nwn-director'
SCRIPT = 'dir_live'

# On top of the stills' settings: frames often enough that a click's press and release are both seen, and any UI scale
# on any screen size (the game otherwise caps the scale on a small screen).
LIVE_SETTINGS = {
    ('ui', 'unconstrain-scale'): 'true',
    ('graphics.framelimiter.foreground', 'target-fps'): '30',
    ('graphics.framelimiter.background', 'target-fps'): '30',
    ('graphics.framelimiter.non-interactive', 'target-fps'): '30',
}

# Seconds for the server to notice that a killed client has gone (60 measured).
LEAVE_WAIT = 120

# The nwn-module film server's log, in its container.
CHECKOUT_LOG = '/nwn/run/logs.0/nwserverLog1.txt'


# ---------------------------------------------------------------- the running session


def state_files():
    return sorted(glob.glob(os.path.join(os.path.expanduser(CACHE), 'client-*.json')))


def read_state(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_state(path, state):
    """Whole or not at all: other commands read it meanwhile."""
    with open(path + '.new', 'w', encoding='utf-8') as f:
        json.dump(state, f, indent=1)
    os.replace(path + '.new', path)


def started_at(pid):
    """When process pid started (clock ticks since boot), so that a PID used again isn't taken for the keeper."""
    try:
        with open(f'/proc/{pid}/stat', encoding='utf-8', errors='replace') as f:
            return int(f.read().rsplit(')', 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return None


def alive(state):
    return started_at(state['pid']) == state['started'] and d.process_state(state['pid']) != 'Z'


def find_session(slot=None, limit=1800):
    """The running session's state (slot: that slot's), once its player is in. Dies if there is none, more than one,
    or it ended."""
    told = False
    end = time.time() + limit
    while True:
        states = [(p, s) for p, s in ((p, read_state(p)) for p in state_files()) if s and slot in (None, s['slot'])]
        live = [s for _, s in states if alive(s) and not s.get('ended')]
        if len(live) > 1:
            d.die('more than one client session is running: give --slot ' +
                  ' or '.join(str(s['slot']) for s in live))
        if not live:
            ended = [s for _, s in states]
            why = f': the last one ended: {ended[-1].get("ended") or "it was killed"} (see {ended[-1]["out"]})' \
                if ended else ' (director.py client start)'
            d.die('no client session is running' + why)
        if live[0]['status'] == 'in':
            return live[0]
        if time.time() > end:
            d.die(f'the session has not got its player in ({live[0]["status"]}); see {live[0]["out"]}')
        if not told:
            print(f'director: waiting for the session ({live[0]["status"]})', file=sys.stderr, flush=True)
            told = True
        time.sleep(1)


def log_from(state, offset):
    """The server log's whole lines from a byte offset, and the offset after them."""
    with open(state['log'], 'rb') as f:
        f.seek(offset)
        data = f.read()
    data = data[:data.rfind(b'\n') + 1]
    return data.decode(errors='replace').splitlines(), offset + len(data)


def log_size(state):
    return os.path.getsize(state['log'])


def check_alive(state):
    if not alive(state):
        find_session(state['slot'])   # dies saying why it ended


# ---------------------------------------------------------------- NWScript and events


def step_code(code):
    """What dir_live runs for code: a whole script as it is, else statements as the body of main(), NUI included."""
    if re.search(r'\bvoid\s+main\s*\(', code):
        return code
    return f'#include "nw_inc_nui"\nvoid main()\n{{\n{code}\n}}\n'


def run_step(state, code, limit=30):
    """Run NWScript on the player. Returns (what the server logged meanwhile, the compiler's error or '')."""
    offset = log_size(state)
    with sqlite3.connect(state['db'], timeout=30) as db:
        n = db.execute('INSERT INTO steps (code) VALUES (?)', (step_code(code),)).lastrowid
    db.close()
    end = time.time() + limit
    lines = []
    while time.time() < end:
        new, offset = log_from(state, offset)
        lines += new
        for i, line in enumerate(lines):
            m = re.search(rf'DIRECTOR: (DONE|FAIL) {n}\b\s*(.*)', line)
            if m:
                first = next((j for j, ln in enumerate(lines) if re.search(rf'DIRECTOR: STEP {n}\b', ln)), -1)
                said = [ln for ln in lines[first + 1:i] if 'DIRECTOR: ' not in ln]
                return said, (m.group(2) or 'it did not compile') if m.group(1) == 'FAIL' else ''
        check_alive(state)
        time.sleep(0.1)
    d.die(f'the server did not run it in {limit:g} s (is the player still in? {state["log"]})')


def nui_events(lines):
    found = []
    for line in lines:
        m = re.search(r'DIRECTOR: NUI (\{.*\})', line)
        event = d.parse_json(m.group(1)) if m else None
        if event:
            found.append(event)
    return found


def new_events(state, wait=0.0, everything=False):
    """The NUI events since the last look (everything: since the start), waiting up to wait seconds for the first."""
    mark = os.path.join(state['out'], 'events.pos')
    offset = 0
    if not everything and os.path.exists(mark):
        with open(mark, encoding='ascii') as f:
            offset = int(f.read() or 0)
    found, end = [], time.time() + wait
    while True:
        lines, offset = log_from(state, offset)
        found += nui_events(lines)
        if found or time.time() >= end:
            break
        check_alive(state)
        time.sleep(0.1)
    with open(mark, 'w', encoding='ascii') as f:
        f.write(str(offset))
    return found


# ---------------------------------------------------------------- the screen, mouse and keyboard


def xdo(state, *args):
    result = subprocess.run(['xdotool', *map(str, args)], env=dict(os.environ, DISPLAY=state['display']),
                            capture_output=True, text=True, timeout=60)
    if result.returncode:
        d.die(f'xdotool {args[0]} failed: {result.stderr.strip()}')


def focus(state):
    """Xvfb has no window manager to give the game the keyboard."""
    xdo(state, 'search', '--name', 'Neverwinter Nights', 'windowfocus')


def point(state, x, y):
    w, h = map(int, state['size'].split('x'))
    if not (0 <= x < w and 0 <= y < h):
        d.die(f'{x:g},{y:g} is off the {state["size"]} screen')
    return round(x), round(y)


def click(state, x, y, button=1, count=1, hold=0.15):
    """Move there, and press only after the client has drawn a frame with the pointer there, holding for one more
    (and as long between two clicks): a client drawing on a busy CPU misses what comes and goes within one frame."""
    focus(state)
    xdo(state, 'mousemove', *point(state, x, y))
    time.sleep(max(0.15, hold))
    for _ in range(count):
        xdo(state, 'mousedown', button)
        time.sleep(hold)
        xdo(state, 'mouseup', button)
        time.sleep(hold)


def screenshot(state, path, crop=None):
    vf = []
    if crop:
        m = re.fullmatch(r'(\d+)x(\d+)\+(\d+)\+(\d+)', crop)
        if not m:
            d.die(f'--crop {crop}: WxH+X+Y, in the screen\'s pixels')
        vf = ['-vf', 'crop=' + ':'.join(m.groups())]
    result = subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'x11grab', '-draw_mouse', '0', '-video_size',
                             state['size'], '-i', state['display'], *vf, '-frames:v', '1', path],
                            capture_output=True, text=True)
    if result.returncode or not os.path.exists(path):
        d.die(f'no picture: {result.stderr.strip()}')


# ---------------------------------------------------------------- the servers


def live_module(args, game, work):
    """The module to play: args.module's copy, or a plain room, with dir_live as its load script. Returns the server's
    home folder."""
    unpacked = os.path.join(work, 'module')
    if args.module:
        d.log(f'unpacking {args.module}')
        d.unpack(args.module, unpacked)
        ifo = d.gff(os.path.join(unpacked, 'module.ifo'))
    else:
        os.makedirs(unpacked)
        are, git = gui.room('dir_room', 'Room')
        d.write_gff(are, os.path.join(unpacked, 'dir_room.are'))
        d.write_gff(git, os.path.join(unpacked, 'dir_room.git'))
        ifo = gui.module_ifo([], '', ['dir_room'])
        ifo['Mod_OnModLoad'] = ifo['Mod_OnClientEntr'] = gui.field('resref', '')
    haks = [h['Mod_Hak']['value'] for h in ifo.get('Mod_HakList', {}).get('value', [])]
    missing = [h for h in haks if not os.path.exists(os.path.join(args.hak_dir, h + '.hak'))]
    if missing:
        d.die(f'haks the module needs are not in {args.hak_dir}: {", ".join(missing)} (--hak-dir)')
    d.set_var(ifo, 'DIRECTOR_ONLOAD', 3, ifo.get('Mod_OnModLoad', {}).get('value', ''))
    ifo['Mod_OnModLoad'] = {'type': 'resref', 'value': SCRIPT}
    d.write_gff(ifo, os.path.join(unpacked, 'module.ifo'))
    d.run(['nwn_script_comp', '--quiet', '--root', game, '-o', os.path.join(unpacked, SCRIPT + '.ncs'),
           os.path.join(d.HERE, 'nss', SCRIPT + '.nss')])
    home = os.path.join(work, 'server')
    os.makedirs(os.path.join(home, 'modules'))
    d.run(['nwn_erf', '--quiet', '-c', '-e', 'MOD', '-f', os.path.join(home, 'modules', 'director.mod'), unpacked])
    return home


def checkout_env(args, work):
    """The environment film/run.sh of an nwn-module checkout builds and starts its film server with, dir_live in
    dir_load's place: it takes its script and shot builder from the folder NWN_DIRECTOR names."""
    stand_in = os.path.join(work, 'director')
    os.makedirs(os.path.join(stand_in, 'nss'))
    for name in ('director.py', 'looks.json'):
        os.symlink(os.path.join(d.HERE, name), os.path.join(stand_in, name))
    shutil.copy(os.path.join(d.HERE, 'nss', SCRIPT + '.nss'), os.path.join(stand_in, 'nss', 'dir_load.nss'))
    env = dict(os.environ, NWN_DIRECTOR=stand_in, FILM_PORT=str(args.port))
    if not env.get('FILM_AREAS') and not env.get('FILM_SPOTS'):
        # It films something or refuses; the entry area is always packed.
        with open(os.path.join(args.checkout, 'module.ifo.json'), encoding='utf-8') as f:
            env['FILM_SPOTS'] = json.load(f)['Mod_Entry_Area']['value'] + '@10,10'
    if args.hak_dir_given:
        env['LAYONARA_HAK_DIR'] = args.hak_dir
    if args.tlk_dir_given:
        env['LAYONARA_TLK'] = os.path.join(args.tlk_dir, 'layonara.tlk')
    return env


def start_checkout(args, work):
    """Build (unless the last build will do) and start the checkout's film server. Returns its container, and the file
    of its campaign database."""
    d.log(f'building and starting the server of {args.checkout} (film/run.sh)')
    result = subprocess.run(['bash', os.path.join(args.checkout, 'film', 'run.sh')] +
                            (['--build'] if args.build else []), env=checkout_env(args, work), cwd=args.checkout)
    if result.returncode:
        d.die(f'film/run.sh failed (exit {result.returncode})')
    run_dir = os.path.join(args.checkout, 'film', '.run')
    with open(os.path.join(run_dir, 'server.env'), encoding='utf-8') as f:
        server = re.search(r'^FILM_SERVER=(\S+)', f.read(), re.M).group(1)
    args.hak_dir, args.tlk_dir = os.path.join(run_dir, 'client-hak'), os.path.join(run_dir, 'client-tlk')
    return server, os.path.join(run_dir, 'database', 'director.sqlite3')


def stop_checkout(args):
    subprocess.run(['bash', os.path.join(args.checkout, 'film', 'run.sh'), '--down'], cwd=args.checkout,
                   env=dict(os.environ, FILM_PORT=str(args.port)), capture_output=True)


def make_steps(path):
    with sqlite3.connect(path, timeout=30) as db:
        db.execute('CREATE TABLE IF NOT EXISTS steps (n INTEGER PRIMARY KEY, code TEXT)')
    db.close()


class SessionLog(d.ServerLog):
    """The server's log, each line also written to a file the other commands read. container: the log is a file in it,
    not its output."""

    def __init__(self, copy, path=None, client=None, container=None):
        self.copy = open(copy, 'a', encoding='utf-8')
        if not container:
            super().__init__(path, client)
            return
        self.queue, self.path, self.client, self.closed = d.queue.Queue(), None, None, False
        self.where = f'{CHECKOUT_LOG} in {container}'
        self.proc = subprocess.Popen(d.dies_with_us(['docker', 'exec', container, 'tail', '-n', '+1', '-F',
                                                     CHECKOUT_LOG]),
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors='replace')
        threading.Thread(target=self._read, daemon=True).start()

    def next(self, timeout):
        line = super().next(timeout)
        if line:
            self.copy.write(line + '\n')
            self.copy.flush()
            m = re.search(r'DIRECTOR: IN (\S+)', line)
            if m:
                self.shot = f'area {m.group(1)}'
        return line


# ---------------------------------------------------------------- the keeper


def parse_settings(texts):
    """--set SECTION/KEY=VALUE, as client_settings takes them (VALUE as TOML)."""
    settings = {}
    for text in texts:
        m = re.fullmatch(r'([^/=\s]+)/([^/=\s]+)=(.+)', text)
        if not m:
            d.die(f'--set {text}: SECTION/KEY=VALUE, as in settings.tml (graphics.gui/theme="x")')
        settings[(m.group(1), m.group(2))] = m.group(3)
    return settings


def live_client_folder(args):
    """The client's user folder: film's, with settings and keys of its own instead of the player's."""
    cdir = d.prepare_client(args)
    for name in ('settings.tml', 'nwn.ini', 'nwnplayer.ini'):
        if os.path.exists(os.path.join(cdir, name)):
            os.remove(os.path.join(cdir, name))
    settings = {**d.CLIENT_SETTINGS, **d.STILLS_SETTINGS, **LIVE_SETTINGS, ('ui', 'scale'): f'{args.scale:g}'
                if args.scale % 1 else f'{args.scale:.1f}'}
    if args.local:
        settings.update(d.LOCAL_SETTINGS)
        settings[('server.net', 'port')] = str(args.port)
        if not args.character:
            settings[('game.character-generation', 'show-pregenerated')] = 'true'
    settings.update(parse_settings(args.set))
    d.client_settings(None, os.path.join(cdir, 'settings.tml'), settings)
    return cdir


def into_vault(container, joined, character):
    """The character into the server vault (its folder is the key's public part, which only the log tells). False if
    it was there already."""
    m = re.search(r'\(([A-Z0-9]{8})\) Joined as Player', joined)
    if not m:
        return False
    vault = f'/nwn/run/servervault/{m.group(1)}'
    if subprocess.run(['docker', 'exec', container, 'sh', '-c', f'ls {vault}/*.bic'], capture_output=True).returncode == 0:
        return False
    d.run(['docker', 'exec', container, 'mkdir', '-p', vault])
    d.run(['docker', 'cp', '-q', character, f'{container}:{vault}/'])
    return True


def get_in(screen, slog, relaunch, vault=None):
    """From a client just started to a player in an area. relaunch: starts the client again and returns the log to read.
    vault: for a server that keeps the characters, puts ours there; true if the client must start again to list it.
    Returns the log."""
    joined = slog.wait_for(r'Joined as Player', d.JOIN_WAIT, fatal=False)
    if not joined:
        d.log(f'the client has not joined the server in {d.JOIN_WAIT} s (the log last said: {slog.last or "nothing"}); '
              'starting it again')
        slog = relaunch()
        joined = slog.wait_for(r'Joined as Player', d.JOIN_WAIT, fatal=False)
    if joined and vault and vault(joined):
        slog = relaunch()
        joined = slog.wait_for(r'Joined as Player', d.JOIN_WAIT, fatal=False)
    if not joined:
        d.die(f'the client never joined the server (the log last said: {slog.last or "nothing"}); is the CD key in a '
              'game elsewhere?')
    w, h = screen.w, screen.h
    for attempt in range(25):
        time.sleep(4 if attempt == 0 else 1)
        subprocess.run(['xdotool', 'mousemove', *map(str, screen.at(*gui.PLAY_BUTTON))], capture_output=True)
        time.sleep(0.3)
        subprocess.run(['xdotool', 'mousedown', '1', 'sleep', '0.15', 'mouseup', '1'], capture_output=True)
        # Off the edges, which turn the camera.
        subprocess.run(['xdotool', 'mousemove', str(w // 2), str(h // 10)], capture_output=True)
        if slog.wait_for(r'DIRECTOR: player in', 8, fatal=False):
            return slog
    d.die('the client joined, but Play did nothing')


def keep(args, game, out):
    """The keeper: start everything, then hold it until stopped."""
    lock = d.machine_lock(args.lock_wait)   # held, by staying open, until this process ends
    args.port = args.port or 5121 + d.SLOT - 1
    cache = os.path.expanduser(CACHE)
    path = os.path.join(cache, f'client-{d.SLOT}.json')
    screen = gui.Screen(args.scale)
    if args.size:
        screen.w, screen.h = map(int, args.size.split('x'))
    state = {'pid': os.getpid(), 'started': started_at(os.getpid()), 'slot': d.SLOT, 'status': 'starting the server',
             'out': out, 'log': os.path.join(out, 'server.log'), 'size': screen.size, 'scale': args.scale,
             'module': args.checkout or args.module or 'a plain room'}
    d.stop_on_signals(args.time_limit)

    def status(text, **more):
        state.update(status=text, **more)
        write_state(path, state)

    status('starting the server')
    d.remove_dead_runs(cache, args.image, container=not args.local)
    work = tempfile.mkdtemp(prefix=d.work_prefix(), dir=cache)
    args.client_dir = args.client_dir or os.path.join(work, 'client')
    user = os.path.expanduser(args.user_dir)
    os.environ.setdefault('NWN_HOME', user if os.path.isdir(user) else work)
    clients, logs, slogs, xvfb, cdir, watch, server = [], [], [], None, None, None, None
    ended = 'it failed'
    try:
        if args.checkout:
            server, db = start_checkout(args, work)
            make_steps(db)
            slogs.append(SessionLog(state['log'], container=server))
        else:
            home = live_module(args, game, work)
            if not args.local:
                db = gui.steps_db(os.path.join(home, 'database'))
                d.log('starting the server')
                server = d.container_name()
                d.start_server(args, home)
                slogs.append(SessionLog(state['log']))
        if not args.local:
            slogs[-1].wait_for(r'DIRECTOR: module loaded', 600)
        status('starting the client')
        xvfb = d.start_display(screen.size)
        cdir = live_client_folder(args)
        if args.local:
            os.makedirs(os.path.join(cdir, 'modules'), exist_ok=True)
            shutil.move(os.path.join(home, 'modules', 'director.mod'),
                        os.path.join(cdir, 'modules', d.LOCAL_MODULE + '.mod'))
            db = gui.steps_db(os.path.join(cdir, 'database'))
        client_log = os.path.join(cdir, 'logs', 'nwclientLog1.txt')

        def launch():
            for client in clients:
                d.stop_process(client)
            if args.local and slogs:
                slogs[-1].close()
                if os.path.exists(client_log):
                    os.remove(client_log)   # its lines are in server.log already
            logs.append(open(os.path.join(out, 'client.log'), 'a'))
            clients.append(d.start_client(args, game, cdir, logs[-1]))
            if args.local:
                slogs.append(SessionLog(state['log'], client_log, clients[-1]))
            return slogs[-1]

        d.log(f'starting the game client ({screen.size}, UI scale {args.scale:g})')
        slog = launch()
        watch = d.freeze_watch(lambda: clients[-1], args.frozen_after)

        def leave():
            """Stop the client and wait until the server has let it go: it holds a killed client's login, and its CD
            key, for a minute, and refuses the next."""
            d.stop_process(clients[-1])
            if not args.local:
                slogs[-1].wait_for(r'Left as a Player', LEAVE_WAIT, fatal=False)

        def into_ours(joined):
            if not into_vault(server, joined, args.character):
                return False
            d.log('the character is in the server vault; starting the client again to list it (a minute)')
            leave()
            return True

        vault = into_ours if args.checkout else None
        try:
            get_in(screen, slog, launch, vault)
        except d.ClientFrozen as e:
            # Nothing has been done with this client yet, so another can take its place.
            d.log(f'{d.frozen_report(e, slogs[-1], cdir)}. Starting the client again, once')
            watch.stop()
            leave()
            slog = launch()
            watch = d.freeze_watch(lambda: clients[-1], args.frozen_after)
            get_in(screen, slog, launch, vault)
        status('in', display=os.environ['DISPLAY'], db=db, client=clients[-1].pid)
        d.log(f'the player is in; the session is ready ({out})')
        while clients[-1].poll() is None:
            slogs[-1].next(1.0)
        d.die(f'the game client stopped (exit {clients[-1].returncode}); see client.log and logs/ in {out}')
    except d.ClientFrozen as e:
        ended = d.frozen_report(e, slogs[-1] if slogs else None, cdir)
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'x11grab', '-video_size', screen.size, '-i',
                        os.environ['DISPLAY'], '-frames:v', '1', os.path.join(out, 'frozen.png')], check=False)
        d.die(ended)
    except SystemExit as e:
        ended = re.sub('^director: ', '', str(e.code))
        raise
    except KeyboardInterrupt:
        ended = 'stopped'
        raise
    finally:
        def stop_clients():
            for client in clients:
                d.stop_process(client)
            for f in logs:
                f.close()

        def stop_server():
            if args.checkout:
                stop_checkout(args)
            elif not args.local:
                subprocess.run(['docker', 'rm', '-f', d.container_name()], capture_output=True)
                d.remove_server_files(args.image, work)

        d.cleanup(lambda: watch.stop() if watch else None,
                  stop_clients,
                  lambda: d.remove_key_copy(args),
                  lambda: d.stop_process(xvfb),
                  lambda: [s.close() for s in slogs],
                  lambda: d.save_client_logs(cdir, out) if cdir else None,
                  stop_server,
                  lambda: shutil.rmtree(work, ignore_errors=True),
                  lambda: write_state(path, {**state, 'ended': ended}),
                  lock.close)


# ---------------------------------------------------------------- commands


def cmd_start(args):
    user = os.path.expanduser(args.user_dir)
    args.hak_dir_given, args.tlk_dir_given = bool(args.hak_dir), bool(args.tlk_dir)
    args.hak_dir = os.path.abspath(os.path.expanduser(args.hak_dir or os.path.join(user, 'hak')))
    args.tlk_dir = os.path.abspath(os.path.expanduser(args.tlk_dir or os.path.join(user, 'tlk')))
    if args.module and args.checkout:
        d.die('give a module or --checkout, not both')
    if args.checkout:
        args.checkout = os.path.abspath(os.path.expanduser(args.checkout))
        if not os.path.exists(os.path.join(args.checkout, 'film', 'run.sh')):
            d.die(f'{args.checkout} has no film/run.sh: not an nwn-module checkout')
        if args.local:
            d.die('--checkout runs its own server (NWNX and a database): not with --local')
        args.character = args.character or os.path.join(args.checkout, 'film', 'cameraman.bic')
    if not args.character and not args.local:
        d.die('--character is needed (or --local)')
    if args.character and not os.path.exists(args.character):
        d.die(f'no character at {args.character}')
    if not 1 <= args.scale <= 4:
        d.die('--scale is a UI scale from 1 to 4')
    if args.size and not re.fullmatch(r'\d+x\d+', args.size):
        d.die(f'--size {args.size}: WxH')
    parse_settings(args.set)
    for tool in ['nwn_erf', 'nwn_gff', 'nwn_script_comp', 'ffmpeg', 'xdotool', 'Xvfb'] + \
            ([] if args.local else ['docker']):
        if not shutil.which(tool):
            d.die(f'{tool} not found (README.md lists what is needed)')
    game = d.find_game(args.game)
    # What film's functions read, as for its stills: a client drawing on the CPU, no sound.
    args.stills, args.vglrun, args.sink = 1, None, None
    out = d.given_out(args.out) if args.out else d.fresh_out('client-')
    os.makedirs(os.path.expanduser(CACHE), exist_ok=True)
    if args.foreground:
        return keep(args, game, out)
    text = os.path.join(out, 'session.log')
    pid = os.fork()
    if pid == 0:
        os.setsid()
        with open(text, 'a') as f, open(os.devnull) as null:
            os.dup2(null.fileno(), 0)
            os.dup2(f.fileno(), 1)
            os.dup2(f.fileno(), 2)
        keep(args, game, out)
        return None
    shown = 0
    while True:
        gone = os.waitpid(pid, os.WNOHANG)[0]
        ready = any(s and s['pid'] == pid and s['status'] == 'in' for s in map(read_state, state_files()))
        with open(text, encoding='utf-8', errors='replace') as f:
            f.seek(shown)
            sys.stdout.write(f.read())
            shown = f.tell()
        sys.stdout.flush()
        if gone:
            sys.exit(1)
        if ready:
            return None
        time.sleep(0.5)


def cmd_run(args):
    code = args.code
    if args.file:
        with open(args.file, encoding='utf-8') as f:
            code = f.read()
    if not code:
        d.die('nothing to run: give NWScript, or --file')
    said, error = run_step(find_session(args.slot), code, args.limit)
    for line in said:
        print(line)
    if error:
        d.die(f'it did not compile: {error}')


def cmd_shot(args):
    screenshot(find_session(args.slot), args.file, args.crop)


def cmd_click(args):
    click(find_session(args.slot), args.x, args.y, {'left': 1, 'middle': 2, 'right': 3}[args.button],
          2 if args.double else 1, args.hold)


def cmd_move(args):
    state = find_session(args.slot)
    xdo(state, 'mousemove', *point(state, args.x, args.y))


def cmd_scroll(args):
    state = find_session(args.slot)
    xdo(state, 'mousemove', *point(state, args.x, args.y))
    time.sleep(0.25)
    for _ in range(abs(args.notches)):
        xdo(state, 'click', 5 if args.notches > 0 else 4)
        time.sleep(0.15)


def cmd_type(args):
    state = find_session(args.slot)
    focus(state)
    xdo(state, 'type', '--delay', args.delay, '--', args.text)


def cmd_key(args):
    state = find_session(args.slot)
    focus(state)
    for key in args.keys:
        xdo(state, 'key', '--delay', 100, key)
        time.sleep(0.1)


def cmd_events(args):
    found = new_events(find_session(args.slot), args.wait, args.all)
    for event in found:
        print(json.dumps(event))
    if args.wait and not found:
        d.die(f'no NUI event in {args.wait:g} s')


def cmd_status(args):
    states = [s for s in map(read_state, state_files()) if s and args.slot in (None, s['slot'])]
    for s in states:
        now = s['status'] if alive(s) and not s.get('ended') else f'ended: {s.get("ended") or "it was killed"}'
        print(f'slot {s["slot"]}: {now}; {s["module"]}, {s["size"]}, UI scale {s["scale"]:g}; {s["out"]}')
    if not states:
        print('no client session')


def cmd_stop(args):
    live = [s for s in map(read_state, state_files()) if s and args.slot in (None, s['slot']) and alive(s)]
    if len(live) > 1:
        d.die('more than one client session is running: give --slot ' + ' or '.join(str(s['slot']) for s in live))
    if not live:
        d.log('no client session is running')
        return
    os.kill(live[0]['pid'], signal.SIGTERM)
    end = time.time() + 120
    while alive(live[0]):
        if time.time() > end:
            d.die(f'the session (PID {live[0]["pid"]}) has not ended in 2 minutes; see {live[0]["out"]}')
        time.sleep(0.2)
    d.log(f'stopped: {live[0]["out"]}')


def add_commands(sub, user_dir, image):
    """The client command and its own commands, on director.py's subparsers."""
    top = sub.add_parser('client', allow_abbrev=False,
                         help='a server and a logged-in client you drive: run scripts, click, type, read NUI events')
    subs = top.add_subparsers(dest='client_command', required=True)

    def command(name, func, text):
        p = subs.add_parser(name, allow_abbrev=False, help=text, description=text)
        p.set_defaults(func=func)
        if name != 'start':
            p.add_argument('--slot', type=int, help='the session in this client slot, if there are several')
        return p

    s = command('start', cmd_start, 'start a server and a client logged in to it, and return once the player is in')
    s.add_argument('module', nargs='?', help='the .mod to run (it is copied); none: a plain room')
    s.add_argument('--checkout', metavar='DIR',
                   help="an nwn-module checkout: its film server (film/run.sh: the module's scripts, NWNX and a test "
                        'database), built if needed')
    s.add_argument('--build', action='store_true', help='with --checkout: always build (after script changes)')
    s.add_argument('--character', help="the player's character (.bic); not needed with --local or --checkout")
    s.add_argument('--local', action='store_true', help="the client's own server: no Docker, CD key or character")
    s.add_argument('--scale', type=float, default=1.0, help='UI scale (1)')
    s.add_argument('--size', metavar='WxH', help='screen size (1280x720, times the scale)')
    s.add_argument('--set', action='append', default=[], metavar='SECTION/KEY=VALUE',
                   help='another setting for the client\'s settings.tml, VALUE as TOML (repeatable)')
    s.add_argument('--foreground', action='store_true',
                   help='stay until stopped instead of returning (to run it under another command)')
    s.add_argument('--out', help='folder for the logs (out/client-<date-time>)')
    s.add_argument('--game', help='NWN:EE install folder (found by itself in the usual places)')
    s.add_argument('--user-dir', default=user_dir, help=f'your NWN user folder ({user_dir})')
    s.add_argument('--hak-dir', help="where the haks are (your user folder's hak)")
    s.add_argument('--tlk-dir', help="where the TLK is (your user folder's tlk)")
    s.add_argument('--client-dir', help="the client's own user folder, kept (default: a fresh one, removed after)")
    s.add_argument('--port', type=int, help='server port on 127.0.0.1 (5121; 5122 in slot 2 and so on)')
    s.add_argument('--image', default=image, help=f'server Docker image ({image})')
    d.add_machine_options(s)

    r = command('run', cmd_run, 'run NWScript on the player (OBJECT_SELF) and print what the server logged meanwhile')
    r.add_argument('code', nargs='?', help='statements (nw_inc_nui is included), or a whole script with void main()')
    r.add_argument('--file', help='read it from this file')
    r.add_argument('--limit', type=float, default=30, metavar='SECONDS', help='how long to wait for it (30)')

    p = command('shot', cmd_shot, 'save the screen as a picture')
    p.add_argument('file', help='the .png to write')
    p.add_argument('--crop', metavar='WxH+X+Y', help='only this part of the screen')

    c = command('click', cmd_click, 'click at a pixel of the screen (as in the picture shot saves)')
    c.add_argument('x', type=float)
    c.add_argument('y', type=float)
    c.add_argument('--button', choices=('left', 'middle', 'right'), default='left')
    c.add_argument('--double', action='store_true', help='a double click')
    c.add_argument('--hold', type=float, default=0.15, metavar='SECONDS',
                   help='how long the button is down (0.15; longer for a client drawing under 7 frames a second)')

    m = command('move', cmd_move, 'move the pointer there')
    m.add_argument('x', type=float)
    m.add_argument('y', type=float)

    w = command('scroll', cmd_scroll, 'turn the mouse wheel there')
    w.add_argument('x', type=float)
    w.add_argument('y', type=float)
    w.add_argument('notches', type=int, help='down; up if negative')

    t = command('type', cmd_type, 'type text into whatever has the keyboard (click it first)')
    t.add_argument('text')
    t.add_argument('--delay', type=int, default=90, metavar='MS', help='between characters (90)')

    k = command('key', cmd_key, 'press keys, by their X names (Return, Escape, ctrl+a, i)')
    k.add_argument('keys', nargs='+')

    e = command('events', cmd_events, 'print the NUI events since the last look, a JSON line each')
    e.add_argument('--wait', type=float, default=0, metavar='SECONDS',
                   help='wait up to this long for one, and fail if none comes')
    e.add_argument('--all', action='store_true', help="since the session's start")

    command('status', cmd_status, 'the sessions, running or ended')
    command('stop', cmd_stop, 'stop the client and its server, and remove what they left')

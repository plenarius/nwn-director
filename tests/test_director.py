"""Tests for director.py's plain functions, on made-up area data (no game, server or client needed).

    python3 -m unittest discover tests
"""
import glob
import json
import math
import os
import queue
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import director as d  # noqa: E402


def f(v):
    return {'type': 'float', 'value': v}


def door(x, y, bearing, linked='elsewhere'):
    return {'X': f(x), 'Y': f(y), 'Bearing': f(bearing), 'LinkedTo': {'value': linked}}


def trigger(x, y, points, linked='elsewhere'):
    return {'XPosition': f(x), 'YPosition': f(y), 'LinkedTo': {'value': linked},
            'Geometry': {'value': [{'PointX': f(px), 'PointY': f(py)} for px, py in points]}}


def encounter(x, y, points, spawns=()):
    return {'XPosition': f(x), 'YPosition': f(y),
            'Geometry': {'value': [{'X': f(px), 'Y': f(py)} for px, py in points]},
            'SpawnPointList': {'value': [{'X': f(sx), 'Y': f(sy)} for sx, sy in spawns]}}


def creature(x, y, tag='c'):
    return {'XPosition': f(x), 'YPosition': f(y), 'Tag': {'value': tag}}


class Exits(unittest.TestCase):
    def test_door_points_in_front_and_behind(self):
        (p,) = d.exits({'Door List': {'value': [door(10, 20, 0.0)]}})
        self.assertAlmostEqual(p[0], 12.5)
        self.assertAlmostEqual(p[1], 20)
        self.assertAlmostEqual(p[2], 7.5)
        self.assertAlmostEqual(p[3], 20)

    def test_unlinked_door_is_no_exit(self):
        self.assertEqual(d.exits({'Door List': {'value': [door(1, 1, 0.0, linked='')]}}), [])

    def test_trigger_is_its_shapes_middle(self):
        (p,) = d.exits({'TriggerList': {'value': [trigger(100, 50, [(0, 0), (4, 0), (4, 2), (0, 2)])]}})
        self.assertEqual(p, (102, 51))


class Route(unittest.TestCase):
    def test_no_exits_no_route(self):
        self.assertEqual(d.route({'Creature List': {'value': [creature(5, 5)]}}), [])

    def test_nearest_first_from_the_first_exit_and_close_stops_merged(self):
        git = {'TriggerList': {'value': [trigger(0, 0, [(0, 0)])]},
               'Creature List': {'value': [creature(50, 0), creature(10, 0), creature(12, 0), creature(30, 0)]}}
        self.assertEqual([p[:2] for p in d.route(git)], [[0, 0], [10, 0], [30, 0], [50, 0]])

    def test_encounter_spawn_points_are_stops(self):
        git = {'TriggerList': {'value': [trigger(0, 0, [(0, 0)])]},
               'Encounter List': {'value': [encounter(0, 0, [(0, 0)], spawns=[(20, 0)])]}}
        self.assertEqual([p[:2] for p in d.route(git)], [[0, 0], [20, 0]])


class Encounters(unittest.TestCase):
    git = {'Encounter List': {'value': [encounter(0, 0, [(0, 0), (2, 0), (2, 2), (0, 2)]),
                                        encounter(100, 100, [(0, 0), (2, 2)])]},
           'Placeable List': {'value': [{'X': f(99), 'Y': f(99), 'Tag': {'value': 'chest'}}]}}

    def test_middles(self):
        self.assertEqual(d.encounters(self.git), [[1, 1], [101, 101]])

    def test_only_near_a_spot(self):
        self.assertEqual(d.encounters(self.git, near=(5, 5)), [[1, 1]])

    def test_spot_by_tag_finds_the_tagged_objects_encounters(self):
        shot = d.spot_shot('a', self.git, 'chest')
        self.assertEqual(shot['encounters'], [[101, 101]])

    def test_spot_by_unknown_tag_keeps_them_all(self):
        self.assertEqual(len(d.spot_shot('a', self.git, 'nobody')['encounters']), 2)


class SpotShot(unittest.TestCase):
    def test_point_facing_and_name(self):
        shot = d.spot_shot('fort', {}, '213.99,60.32/510')
        self.assertEqual(shot['at'], [213.99, 60.32])
        self.assertEqual(shot['facing'], 150.0)
        self.assertEqual(shot['name'], 'fort-214-60')

    def test_tag_and_event(self):
        shot = d.spot_shot('fort', {}, 'Inn_Door', event='dir_ev0')
        self.assertEqual(shot['tag'], 'Inn_Door')
        self.assertEqual(shot['name'], 'fort-inn_door-event')
        self.assertEqual(shot['event'], 'dir_ev0')
        self.assertNotIn('facing', shot)

    def test_scene(self):
        shot = d.spot_shot('fort', {}, 'Inn_Door', event='intro', scene=True)
        self.assertEqual((shot['kind'], shot['name'], shot['event']), ('scene', 'fort-inn_door-scene', 'intro'))


class AreaByName(unittest.TestCase):
    areas = {'fort': '/x/fort', 'lake': '/x/lake'}

    def test_resref_any_case(self):
        self.assertEqual(d.area_by_name('FORT', self.areas, {}), 'fort')

    def test_tag_exact_then_any_case(self):
        tags = {'fort': 'FortHope_FrH', 'lake': 'Lake'}
        self.assertEqual(d.area_by_name('FortHope_FrH', self.areas, tags), 'fort')
        self.assertEqual(d.area_by_name('forthope_frh', self.areas, tags), 'fort')

    def test_unknown_or_shared_tag_dies(self):
        with self.assertRaises(SystemExit):
            d.area_by_name('nowhere', self.areas, {'fort': 'A', 'lake': 'B'})
        with self.assertRaises(SystemExit):
            d.area_by_name('Same', self.areas, {'fort': 'Same', 'lake': 'Same'})


class Loading(unittest.TestCase):
    def thumb(self, middle=0, edge=0, top_text=False):
        """A picture in the middle (rows 4-31, columns 12-51) on edge, maybe an area's name across the top."""
        rows = []
        for r in range(36):
            inner = middle if 4 <= r < 32 else edge
            row = [edge] * 12 + [inner] * 40 + [edge] * 12
            if top_text and r < 4:
                row[20:44] = [200] * 24   # clear of the corners
            rows += row
        return bytes(rows)

    def test_loading_screen(self):
        self.assertTrue(d.loading(self.thumb(middle=120)))
        self.assertTrue(d.loading(self.thumb(middle=120, top_text=True)))

    def test_game_view(self):
        self.assertFalse(d.loading(self.thumb(middle=120, edge=60)))

    def test_wrong_size(self):
        self.assertFalse(d.loading(b''))


class WaitForAngle(unittest.TestCase):
    """wait_for_angle against a made-up screen: grab() hands out frames in turn, and time moves 0.5 s a poll."""

    def run_frames(self, frames, previous=None, limit=30):
        clock = [0.0]
        seen = []

        def grab(path=None):
            seen.append(frames[min(len(seen), len(frames) - 1)])
            return seen[-1]

        fake_time = types.SimpleNamespace(time=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + s))
        with mock.patch.object(d, 'grab', grab), mock.patch.object(d, 'time', fake_time):
            return d.wait_for_angle(limit, previous), len(seen)

    def view(self, level):
        return bytes([level] * (64 * 36))

    def test_first_angle_waits_for_the_black_then_a_steady_picture(self):
        pre, blk, shot = self.view(90), self.view(0), self.view(140)
        ok, polls = self.run_frames([pre] * 6 + [blk] * 3 + [shot] * 10)
        self.assertTrue(ok)
        self.assertEqual(polls, 9 + 3)   # the shot, held for a second: three polls

    def test_first_angle_never_black_saved_after_the_grace(self):
        # A slow client that never drew the black: a picture that holds will do after FIRST_STILL_GRACE.
        ok, polls = self.run_frames([self.view(90)] * 100, limit=60)
        self.assertTrue(ok)
        self.assertEqual(polls, int(d.FIRST_STILL_GRACE / 0.5) + 3)

    def test_first_angle_never_black_within_the_grace(self):
        self.assertEqual(self.run_frames([self.view(90)] * 100, limit=d.FIRST_STILL_GRACE - 1)[0], False)

    def test_a_camera_easing_in_is_waited_out(self):
        # 1.0 a poll: under 1.5 from one frame to the next, 2.0 over a second.
        easing = [self.view(100 + i) for i in range(8)]
        ok, polls = self.run_frames([self.view(0)] + easing + [self.view(108)] * 10)
        self.assertTrue(ok)
        self.assertGreater(polls, 1 + 8)

    def test_later_angle_once_turned_and_held(self):
        last, turned = self.view(90), self.view(130)
        ok, polls = self.run_frames([last] * 4 + [turned] * 10, previous=last)
        self.assertTrue(ok)
        self.assertEqual(polls, 4 + 3)

    def test_later_angle_never_turned(self):
        last = self.view(90)
        self.assertEqual(self.run_frames([last] * 5, previous=last)[0], False)

    def test_moving_scene_holds_to_the_looser_limit_later(self):
        # Mist: 3 or 6 from frame to frame, after the camera has turned from 90 to 130.
        last = self.view(90)
        mist = [self.view(130 + 3 * (i % 3)) for i in range(200)]
        ok, polls = self.run_frames([last] * 4 + mist, previous=last, limit=60)
        self.assertTrue(ok)
        self.assertEqual(polls, int(d.STILL_MOVING_AFTER / 0.5) + 1)   # the first poll at the looser limit

    def test_moving_scene_never_turned(self):
        last = [self.view(90 + 3 * (i % 3)) for i in range(200)]
        self.assertEqual(self.run_frames(last, previous=self.view(90), limit=60)[0], False)


class LogIn(unittest.TestCase):
    """log_in against a made-up server log: each wait for "Joined" gives the next of joins (None: not joined)."""

    def run_log_in(self, joins, new_log=False, **kw):
        """The restarts log_in made, and the waits for "Joined" (log, timeout); new_log: a restart gives a new log, as
        --local's does (the client's own server's log starts again)."""
        joins = list(joins)
        restarts, waits = [], []

        class FakeLog:
            last = 'Resolving masterserver address.'

            def wait_for(self, pattern, timeout, fatal=True):
                if 'Joined' in pattern:
                    waits.append((self, timeout))
                    return joins.pop(0) if joins else None
                return 'DIRECTOR: cameraman in: Bardo'

        def restart():
            restarts.append(1)
            return FakeLog() if new_log else None

        first = FakeLog()
        with mock.patch.object(d, 'subprocess', mock.Mock()), mock.patch.object(d, 'grab', mock.Mock()), \
                mock.patch.object(d.time, 'sleep', lambda s: None), mock.patch.object(d, 'log', lambda m: None):
            got = d.log_in(first, '960x540', raise_window=False, restart=restart, **kw)
        self.assertIs(got, waits[-1][0])   # the log read from then on
        self.waits, self.first = waits, first
        return len(restarts)

    def test_joins_first_time(self):
        self.assertEqual(self.run_log_in(['director (KEY1) Joined as Player 1']), 0)

    def test_refused_once_then_restarted_and_in(self):
        self.assertEqual(self.run_log_in([None, 'director (KEY1) Joined as Player 1']), 1)
        self.assertIs(self.waits[1][0], self.first)

    def test_local_stalled_once_then_restarted_on_its_new_log(self):
        # --local: the client's own server's log starts again with the new client, and is the one read after.
        self.assertEqual(self.run_log_in([None, 'director () Joined as Player 1'], new_log=True, local=True), 1)
        self.assertIsNot(self.waits[1][0], self.first)

    def test_slow_stretches_both_waits(self):
        self.run_log_in([None, 'director () Joined as Player 1'], new_log=True, local=True, slow=0.5)
        self.assertEqual([t for _, t in self.waits], [2 * d.JOIN_WAIT] * 2)

    def test_never_joins(self):
        with self.assertRaises(SystemExit) as e:
            self.run_log_in([None, None])
        self.assertIn('never logged in', str(e.exception))
        self.assertIn('last said: Resolving masterserver address.', str(e.exception))
        self.assertIn('CD key', str(e.exception))

    def test_local_never_joins_no_key_hint(self):
        # --local checks no CD key: the error says where the client stopped, not that its key may be in use.
        with self.assertRaises(SystemExit) as e:
            self.run_log_in([None, None], new_log=True, local=True)
        self.assertIn('last said: Resolving masterserver address.', str(e.exception))
        self.assertNotIn('CD key', str(e.exception))


class StillsDb(unittest.TestCase):
    def test_fresh_count_and_writable(self):
        tmp = tempfile.mkdtemp()
        try:
            path = d.stills_db(os.path.join(tmp, 'database'))
            with sqlite3.connect(path) as db:
                db.execute('UPDATE stills SET n = n + 1')
            path = d.stills_db(os.path.join(tmp, 'database'))   # made fresh again
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute('SELECT n FROM stills').fetchall(), [(0,)])
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o666)
        finally:
            shutil.rmtree(tmp)


class VirtualGL(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def make(self, *paths):
        """Files under the temporary folder (executable); returns the first's path."""
        for p in paths:
            path = os.path.join(self.dir, p)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, 'w').close()
            os.chmod(path, 0o755)
        return os.path.join(self.dir, paths[0])

    def test_unpacked_deb_gets_its_fakers_folder(self):
        vglrun = self.make('opt/VirtualGL/bin/vglrun', 'usr/lib/libvglfaker.so')
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('VGL_DISPLAY', None)
            self.assertEqual(d.vgl_command(vglrun),
                             [vglrun, '-d', 'egl', '-ld', os.path.join(self.dir, 'usr', 'lib')])

    def test_build_with_lib64_next_to_bin(self):
        vglrun = self.make('vgl/bin/vglrun', 'vgl/lib64/libvglfaker.so')
        self.assertEqual(d.vgl_command(vglrun)[3:], ['-ld', os.path.join(self.dir, 'vgl', 'lib64')])

    def test_no_fakers_found_and_another_device(self):
        vglrun = self.make('bin/vglrun')
        with mock.patch.dict(os.environ, {'VGL_DISPLAY': '/dev/dri/card1'}):
            self.assertEqual(d.vgl_command(vglrun), [vglrun, '-d', '/dev/dri/card1'])

    def test_found_by_option_then_variable_then_known_places(self):
        mine, theirs, known = (self.make(p) for p in ('a/vglrun', 'b/vglrun', 'c/vglrun'))
        with mock.patch.dict(os.environ, {'NWN_DIRECTOR_VGLRUN': theirs, 'PATH': self.dir}), \
                mock.patch.object(d, 'VGLRUN_PATHS', [known]):
            self.assertEqual(d.find_vglrun(mine), mine)
            self.assertEqual(d.find_vglrun(None), theirs)
            del os.environ['NWN_DIRECTOR_VGLRUN']
            self.assertEqual(d.find_vglrun(None), known)
        with mock.patch.dict(os.environ, {'PATH': self.dir}), mock.patch.object(d, 'VGLRUN_PATHS', []):
            os.environ.pop('NWN_DIRECTOR_VGLRUN', None)
            self.assertIsNone(d.find_vglrun(None))

    def test_one_given_that_isnt_there_dies(self):
        with self.assertRaises(SystemExit) as e:
            d.find_vglrun(os.path.join(self.dir, 'nothing'))
        self.assertIn('no vglrun', str(e.exception))


class ClientSettings(unittest.TestCase):
    settings ={('graphics.grass', 'mode'): '0', ('graphics.fbo.ssao', 'enabled'): 'false',
                ('graphics.new', 'thing'): '"x"'}

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_player_file_changed_and_missing_keys_added(self):
        src = os.path.join(self.dir, 'src.tml')
        with open(src, 'w') as fh:
            fh.write('[graphics]\n\tgamma = 1.6\n\t[graphics.grass]\n\t\tmode = 2\n\t[graphics.fbo.ssao]\n'
                     '\t\tradius = 3\n["~~schema"]\n\tx = 1')
        dst = os.path.join(self.dir, 'dst.tml')
        d.client_settings(src, dst, self.settings)
        with open(dst, 'rb') as fh:
            t = tomllib.load(fh)
        self.assertEqual(t['graphics']['gamma'], 1.6)
        self.assertEqual(t['graphics']['grass']['mode'], 0)
        self.assertEqual(t['graphics']['fbo']['ssao'], {'radius': 3, 'enabled': False})
        self.assertEqual(t['graphics']['new']['thing'], 'x')
        self.assertEqual(t['~~schema']['x'], 1)

    def test_no_player_file(self):
        dst = os.path.join(self.dir, 'dst.tml')
        d.client_settings(os.path.join(self.dir, 'none.tml'), dst, self.settings)
        with open(dst, 'rb') as fh:
            t = tomllib.load(fh)
        self.assertEqual(t['client']['identity']['name'], 'director')
        self.assertEqual(t['graphics']['grass']['mode'], 0)

    def test_window_is_the_displays_size_not_the_players(self):
        src, dst = os.path.join(self.dir, 'src.tml'), os.path.join(self.dir, 'dst.tml')
        with open(src, 'w') as fh:
            fh.write('[graphics.window.fullscreen]\nheight = 1080\nwidth = 1920\n'
                     '[graphics.window.windowed]\nborderless = false\nheight = 900\n')
        d.client_settings(src, dst, d.window_settings('960x540'))
        with open(dst, 'rb') as fh:
            window = tomllib.load(fh)['graphics']['window']
        self.assertEqual(window['fullscreen'], {'width': 960, 'height': 540})
        self.assertEqual(window['windowed'], {'borderless': False, 'width': 960, 'height': 540})


class ClientAliases(unittest.TestCase):
    def test_player_folders_moved_to_client(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        ini = os.path.join(tmp, 'nwn.ini')
        with open(ini, 'w') as fh:
            fh.write('[Alias]\nSAVES=/home/p/NWN/saves\nHD0=/home/p/NWN/\nHAK=/srv/haks\n'
                     'LOGS=/home/p/NWN2/logs\n[Display Options]\nSAVES=/home/p/NWN/saves\n')
        d.client_aliases(ini, '/home/p/NWN', '/c')
        with open(ini) as fh:
            self.assertEqual(fh.read(), '[Alias]\nSAVES=/c/saves\nHD0=/c/\nHAK=/srv/haks\nLOGS=/home/p/NWN2/logs\n'
                                        '[Display Options]\nSAVES=/home/p/NWN/saves\n')


class VaultCharacter(unittest.TestCase):
    def test_only_the_character_under_our_name(self):
        tmp = tempfile.mkdtemp()
        try:
            char = os.path.join(tmp, 'barbarian.bic')   # a pregenerated character's name
            with open(char, 'wb') as f:
                f.write(b'BIC V3.2')
            vault = os.path.join(tmp, 'client', 'localvault')
            os.makedirs(vault)
            open(os.path.join(vault, 'old.bic'), 'wb').close()
            d.vault_character(os.path.join(tmp, 'client'), char)
            self.assertEqual(os.listdir(vault), [d.VAULT_NAME])
            with open(os.path.join(vault, d.VAULT_NAME), 'rb') as f:
                self.assertEqual(f.read(), b'BIC V3.2')
            self.assertLessEqual(len(os.path.splitext(d.VAULT_NAME)[0]), 16)
        finally:
            shutil.rmtree(tmp)


class ServerLogLines(unittest.TestCase):
    def log(self, *lines):
        slog = d.ServerLog.__new__(d.ServerLog)
        slog.queue = queue.Queue()
        for line in lines:
            slog.queue.put(line)
        return slog

    def test_blank_line_is_not_a_timeout(self):
        slog = self.log('', 'DIRECTOR: END')
        self.assertEqual(list(d.markers(slog, 1)), [('END', '')])

    def test_quiet_log_dies(self):
        with self.assertRaises(SystemExit):
            list(self.log('DIRECTOR: ROLL x').lines(0.1))

    def test_server_gone_dies(self):
        with self.assertRaises(SystemExit):
            self.log(None).next(1)

    def test_wait_for(self):
        line = 'b (KEY1) Joined as Player 1'
        self.assertEqual(self.log('a', line).wait_for('Joined', 1), line)
        self.assertIsNone(self.log('a').wait_for('Joined', 0.1, fatal=False))


class Unpack(unittest.TestCase):
    def test_names_are_lower_case(self):
        with tempfile.TemporaryDirectory() as t:
            def extract(cmd, cwd):
                for n in ('Module.ifo', 'CHESS.are', 'chess.git'):
                    open(os.path.join(cwd, n), 'w').close()
            with mock.patch.object(d, 'run', extract):
                d.unpack('x.mod', t)
            self.assertEqual(sorted(os.listdir(t)), ['chess.are', 'chess.git', 'module.ifo'])


class ShotSpecs(unittest.TestCase):
    def args(self, **kw):
        base = dict(areas=None, spot=[], event=[], scene=[], flight=[], actor=[], stills=0)
        return types.SimpleNamespace(**{**base, **kw})

    def test_order_and_parts(self):
        specs = d.shot_specs(self.args(areas='a, b', spot=['c@1,2/90'], event=['e@door=SpeakString("hi");']))
        self.assertEqual(specs, [('walk', 'a', None, None), ('walk', 'b', None, None), ('spot', 'c', '1,2/90', None),
                                 ('spot', 'e', 'door', 'SpeakString("hi");')])

    def test_scenes(self):
        self.assertEqual(d.shot_specs(self.args(scene=['meadow@sa_wake=sao_film'])),
                         [('scene', 'meadow', 'sa_wake', 'sao_film')])

    def test_stills_take_events(self):
        # A script first (the weather, the time), then the stills.
        self.assertEqual(d.shot_specs(self.args(event=['a@1,2/90=SetWeather(GetArea(OBJECT_SELF), 1);'], stills=1)),
                         [('spot', 'a', '1,2/90', 'SetWeather(GetArea(OBJECT_SELF), 1);')])

    def test_bad_input_dies(self):
        for kw in (dict(), dict(spot=['nowhere']), dict(event=['a@b']), dict(scene=['a@b']),
                   dict(spot=['a@b'], stills=-1), dict(areas='a', stills=4), dict(scene=['a@b=x'], stills=4)):
            with self.subTest(kw=kw), self.assertRaises(SystemExit):
                d.shot_specs(self.args(**kw))


class Actors(unittest.TestCase):
    def write(self, spec):
        fd, path = tempfile.mkstemp(suffix='.json')
        with os.fdopen(fd, 'w') as fh:
            json.dump(spec, fh)
        self.addCleanup(os.remove, path)
        return path

    def test_spec_defaults_and_name(self):
        path = self.write({'phenotype': 3, 'tail': 16, 'cloak': 200})
        spec = d.load_actor(path)
        self.assertEqual(spec['name'], os.path.splitext(os.path.basename(path))[0])
        self.assertNotIn('area', spec)

    def test_bad_specs_die(self):
        for spec in ({'horse': 16}, {'phenotype': -1}, {'cloak': 'big'}, {'body': {'tail': 2}},
                     {'armour': {'torso': 300}}, {'moves': ['fly']}, {'moves': ['mount']},
                     {'mounted': {'horse': 1}}, {'camera': 'drone'}, {'pitch': 95}, {'seconds': 0},
                     {'creature': 'nowhere.bic'}, [1]):
            with self.subTest(spec=spec), self.assertRaises(SystemExit):
                d.load_actor(self.write(spec))

    def test_shot_specs_take_actors_in_the_flat_area_or_a_given_one(self):
        flat, given = self.write({}), self.write({'area': 'meadow@10,20/90'})
        args = ShotSpecs.args(None, actor=[flat, given])
        specs = d.shot_specs(args)
        self.assertEqual([(k, a) for k, a, _, _ in specs], [('actor', None), ('actor', 'meadow')])
        args.stills = 4
        with self.assertRaises(SystemExit):
            d.shot_specs(args)

    def test_looks_and_items_over_the_base(self):
        base = {'__data_type': 'BIC ', 'ScriptSpawn': {'type': 'resref', 'value': 'x'}, 'IsPC': {'type': 'byte', 'value': 1},
                'BodyPart_Torso': {'type': 'byte', 'value': 1},
                'Equip_ItemList': {'type': 'list', 'value': [
                    {'__struct_id': 0x40, 'BaseItem': {'type': 'int', 'value': 80}},
                    {'__struct_id': 0x10, 'BaseItem': {'type': 'int', 'value': 1}}]}}
        c = d.actor_creature(base, {'appearance': 3, 'phenotype': 3, 'tail': 16, 'cloak': 200, 'robe': 8,
                                    'body': {'chest': 2}, 'armour': {'lshoul': 199}})
        self.assertEqual(c['__data_type'], 'UTC ')
        self.assertEqual(c['ScriptSpawn']['value'], '')
        self.assertEqual(c['IsPC']['value'], 0)
        self.assertEqual((c['Appearance_Type']['value'], c['Phenotype']['value'], c['Tail_New']['value']), (3, 3, 16))
        self.assertEqual(c['BodyPart_Torso']['value'], 2)
        self.assertEqual((c['BodyPart_LBicep']['value'], c['ArmorPart_RFoot']['value']), (1, 1),
                         'body parts the base lacks are bare skin, not nothing')
        worn = {i['__struct_id']: i for i in c['Equip_ItemList']['value']}
        self.assertEqual(sorted(worn), [0x2, 0x10, 0x40], 'the weapon kept, the cloak replaced, an armour added')
        self.assertEqual(worn[0x40]['ModelPart1']['value'], 200)
        self.assertEqual((worn[0x2]['ArmorPart_LShoul']['value'], worn[0x2]['ArmorPart_Robe']['value'],
                          worn[0x2]['ArmorPart_Torso']['value']), (199, 8, 1))
        self.assertEqual({f['Feat']['value'] for f in c['FeatList']['value']}, set(d.ARMOR_FEATS))
        self.assertEqual(base['ScriptSpawn']['value'], 'x', 'the base is not changed')

    def test_steps_go_out_and_back_and_loop_from_the_start(self):
        spec = {'name': 'a', 'moves': ['stand', 'walk', 'mount', 'run'], 'mounted': {'phenotype': 3, 'tail': 16},
                'camera': 'side', 'length': 10}
        shot = d.actor_shot('meadow', {}, spec, '10,20/90', 'dir_act0')
        self.assertEqual(shot['steps'], [['stand', d.ACTOR_STAND], ['walk', [10.0, 30.0]], ['mount', 3, 16],
                                         ['run', [10.0, 20.0]]])
        self.assertEqual((shot['kind'], shot['facing'], shot['middle'], shot['camera']), ('actor', 90.0, [10.0, 25.0], 'side'))
        one_way = d.actor_shot('meadow', {}, {'name': 'b', 'moves': ['walk']}, '0,0', 'dir_act1')
        self.assertEqual(one_way['steps'], [['walk', [d.ACTOR_LENGTH, 0.0]], ['walk', [0.0, 0.0]]], 'back before it loops')
        with self.assertRaises(SystemExit):
            d.actor_shot('meadow', {}, {'name': 'c'}, 'door', 'dir_act2')

    def test_flat_area_is_plain_grass_tiles(self):
        written = {}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(d, 'write_gff', lambda data, path: written.update({path: data})):
            base = d.flat_area(tmp)
        are = written[base + '.are']
        self.assertEqual((are['Width']['value'], are['Tileset']['value']), (d.FLAT_SIZE, d.FLAT_TILESET))
        self.assertEqual({t['Tile_ID']['value'] for t in are['Tile_List']['value']}, {d.FLAT_TILE})
        self.assertEqual(len(are['Tile_List']['value']), d.FLAT_SIZE ** 2)
        self.assertEqual(written[base + '.git']['Creature List']['value'], [])


class Looks(unittest.TestCase):
    consts = {'TILE_MAIN_LIGHT_COLOR_PALE_ORANGE': 30, 'TILE_MAIN_LIGHT_COLOR_PALE_DARK_BLUE': 16,
              'VFX_DUR_LIGHT_BLUE_20': 156, 'VFX_IMP_LIGHTNING_M': 74, 'WEATHER_RAIN': 1}
    hours = {'dawn': 6, 'dusk': 18, 'day': 10, 'night': 0, 'minutes': 2}

    def write(self, looks):
        fd, path = tempfile.mkstemp(suffix='.json')
        with os.fdopen(fd, 'w') as fh:
            json.dump(looks, fh)
        self.addCleanup(os.remove, path)
        return path

    def test_shipped_looks_resolve(self):
        looks = d.load_looks(d.LOOKS_FILE)
        self.assertEqual(set(looks), {'golden-hour', 'misty-dawn', 'moonlit', 'storm'})
        for lid, look in looks.items():
            with self.subTest(look=lid):
                json.dumps(d.look_script(lid, look, self.hours, self.consts))

    def test_golden_hour(self):
        s = d.look_script('golden-hour', d.load_looks(d.LOOKS_FILE)['golden-hour'], self.hours, self.consts)
        self.assertEqual(s['hour'], 18)
        self.assertEqual(s['fog'], {'color': 0xE0A050, 'amount': 12, 'fade': 8.0})
        self.assertEqual(s['tileLight'], 30)
        self.assertNotIn('lightning', s)
        self.assertNotIn('runInto', s)

    def test_dawn_runs_into_the_hour(self):
        s = d.look_script('misty-dawn', d.load_looks(d.LOOKS_FILE)['misty-dawn'], self.hours, self.consts)
        self.assertEqual(s['hour'], 6)
        self.assertEqual(s['runInto'], {'hour': 5, 'minute': 1, 'second': 58})

    def test_storm(self):
        s = d.look_script('storm', d.load_looks(d.LOOKS_FILE)['storm'], self.hours, self.consts)
        self.assertEqual((s['hour'], s['weather'], s['sky']), (10, 1, 2))
        self.assertEqual(s['lightning'], {'effect': 74, 'everyMin': 4.0, 'everyMax': 9.0, 'distMin': 15.0,
                                          'distMax': 30.0})
        self.assertEqual(s['wind']['magnitude'], 2.0)

    def test_sky_names_a_row(self):
        looks = d.load_looks(d.LOOKS_FILE, ['moonlit=37'])
        self.assertEqual(looks['moonlit']['sky'], 37)
        for bad in ('moonlit', 'moonlit=sky', 'nolook=3', 'moonlit=256'):
            with self.subTest(sky=bad), self.assertRaises(SystemExit):
                d.load_looks(d.LOOKS_FILE, [bad])

    def test_unknown_key_or_no_light_dies(self):
        light = {'ambient': '#000000', 'diffuse': '#ffffff', 'fog': '#808080', 'fogAmount': 5, 'shadows': True,
                 'fogClip': 100}
        self.assertIn('a', d.load_looks(self.write({'a': {'light': light}})))
        for looks in ({'a': {'light': light, 'skye': 3}}, {'a': {'light': {**light, 'sun': 1}}}, {'a': {}},
                      {'A b': {'light': light}}):
            with self.subTest(looks=looks), self.assertRaises(SystemExit):
                d.load_looks(self.write(looks))

    def test_unknown_constant_or_time_dies(self):
        for look in ({'tileLight': 'TILE_MAIN_LIGHT_COLOR_PLAID'}, {'time': 'teatime'}, {'time': 24},
                     {'time': 'minutes'}, {'fog': {'color': 'orange'}}):
            with self.subTest(look=look), self.assertRaises(SystemExit):
                d.look_script('x', look, self.hours, self.consts)

    def test_time_of_day(self):
        self.assertEqual(d.parse_times('Dawn, 7,dusk,dawn,07'), ['dawn', 7, 'dusk'])
        for bad in ('teatime', '24', '-1', 'dawn,', '7.5', '', '\u00b2', '\u0663'):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                d.parse_times(bad)
        shot = {'name': 'a-1-2', 'area': 'a', 'kind': 'spot'}
        dawn, seven = d.shots_at_times(shot, ['dawn', 7], self.hours)
        self.assertEqual((dawn['name'], dawn['hour'], dawn['runInto']), ('a-1-2-dawn', 6, {'hour': 5, 'minute': 1,
                                                                                         'second': 58}))
        self.assertEqual((seven['name'], seven['hour']), ('a-1-2-7', 7))
        self.assertNotIn('runInto', seven)
        self.assertEqual(d.shots_at_times(shot, ['night'], self.hours), [{**shot, 'hour': 0}])
        self.assertEqual(d.shots_at_times(shot, None, self.hours), [shot])
        # A look or a flight's nightfall keeps its own time.
        for own in ({**shot, 'look': {'hour': 18}}, {**shot, 'hour': 17, 'runInto': {'hour': 18}}):
            self.assertEqual(d.shots_at_times(own, ['dawn'], self.hours), [own])

    def test_no_abbreviated_options(self):
        # --time is not --time-limit cut short, nor the other way round.
        with mock.patch('sys.argv', ['director.py', 'film', 'm.mod', '--time-l', '12']), \
                mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            d.main()

    def test_names(self):
        looks = d.load_looks(d.LOOKS_FILE)
        self.assertEqual(d.look_names('none, storm,storm', looks), [None, 'storm'])
        self.assertEqual(d.look_names(None, looks), [])
        with self.assertRaises(SystemExit):
            d.look_names('sunset', looks)

    def test_hours_follow_the_module(self):
        self.assertEqual(d.look_hours({}), self.hours)
        ifo = {'Mod_DawnHour': {'value': 8}, 'Mod_DuskHour': {'value': 20}, 'Mod_MinPerHour': {'value': 5}}
        self.assertEqual(d.look_hours(ifo), {'dawn': 8, 'dusk': 20, 'day': 10, 'night': 2, 'minutes': 5})
        ifo = {'Mod_DawnHour': {'value': 11}, 'Mod_DuskHour': {'value': 21}}
        self.assertEqual(d.look_hours(ifo)['day'], 16)

    def test_constants(self):
        text = 'int FOO = 3;\n  int BAR_2   = -1 ;\nfloat PI = 3.14;\n// int NOT = 4;\nint lower = 5;\n'
        self.assertEqual(d.nwscript_constants(text), {'FOO': 3, 'BAR_2': -1})

    def test_colours(self):
        self.assertEqual(d.rgb('#E0A050'), 0xE0A050)
        self.assertEqual(d.bgr('#e0a050'), 0x50A0E0)

    def test_area_copy_has_the_looks_light_in_sun_and_moon(self):
        are = {'SunAmbientColor': {'type': 'dword', 'value': 1}, 'DayNightCycle': {'type': 'byte', 'value': 0},
               'IsNight': {'type': 'byte', 'value': 1}, 'SkyBox': {'type': 'byte', 'value': 0},
               'ResRef': {'type': 'resref', 'value': 'town'}, 'Tag': {'type': 'cexostring', 'value': 'Town'}}
        look = d.load_looks(d.LOOKS_FILE)['golden-hour']
        out = d.look_are(are, look, 'dir_lk0')
        for p in ('Sun', 'Moon'):
            self.assertEqual(out[f'{p}AmbientColor'], {'type': 'dword', 'value': 0x3C4F5B})
            self.assertEqual(out[f'{p}DiffuseColor']['value'], 0x6FC8E1)
            self.assertEqual(out[f'{p}FogAmount'], {'type': 'byte', 'value': 10})
            self.assertEqual(out[f'{p}Shadows']['value'], 1)
        self.assertEqual((out['DayNightCycle']['value'], out['IsNight']['value'], out['SkyBox']['value']), (1, 0, 1))
        self.assertEqual((out['ResRef']['value'], out['Tag']['value']), ('dir_lk0', 'dir_lk0'))
        self.assertEqual(out['FogClipDist'], {'type': 'float', 'value': 150.0})

    def test_shots_in_looks_one_copy_per_area_and_look(self):
        table = d.load_looks(d.LOOKS_FILE)
        copies = {}
        spot = {'name': 'town-10-20', 'area': 'town', 'kind': 'spot', 'at': [10.0, 20.0], 'encounters': []}
        shots = d.shots_in_looks(spot, [None, 'storm', 'moonlit'], table, self.hours, self.consts, copies)
        shots += d.shots_in_looks({**spot, 'name': 'town-1-2'}, ['storm'], table, self.hours, self.consts, copies)
        self.assertEqual([(s['name'], s['area']) for s in shots],
                         [('town-10-20', 'town'), ('town-10-20-storm', 'dir_lk0'), ('town-10-20-moonlit', 'dir_lk1'),
                          ('town-1-2-storm', 'dir_lk0')])
        self.assertNotIn('look', shots[0])
        self.assertEqual(shots[1]['look']['id'], 'storm')
        self.assertEqual(copies, {('town', 'storm'): 'dir_lk0', ('town', 'moonlit'): 'dir_lk1'})


@unittest.skipUnless(shutil.which('ffmpeg'), 'needs ffmpeg')
class ContactSheet(unittest.TestCase):
    def test_rows_of_four_padded(self):
        tmp = tempfile.mkdtemp()
        try:
            stills = []
            for i in range(5):
                stills.append(os.path.join(tmp, f's-{i:02d}.png'))
                subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=96x54', '-frames:v', '1',
                                stills[-1]], check=True)
            sheet = os.path.join(tmp, 's-sheet.png')
            d.contact_sheet(stills, sheet)
            size = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'stream=width,height', '-of', 'csv=p=0',
                                   sheet], capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(size, '2560,720')
        finally:
            shutil.rmtree(tmp)


def flight_file(spec):
    fd, path = tempfile.mkstemp(suffix='.json')
    with os.fdopen(fd, 'w') as fh:
        json.dump(spec, fh)
    return path


FLIGHT = {'area': 'vale', 'pivot': 3, 'ease': 3, 'keys': [
    {'t': 0, 'at': [40, 40], 'height': 6, 'pitch': 75, 'heading': 90},
    {'t': 15, 'at': [70, 42], 'height': 12, 'pitch': 65, 'lookAt': [89, 72]},
    {'t': 30, 'at': [56, 58], 'distance': 8, 'pitch': 76}]}


WOK = """#MAXWALKMESH  ASCII
beginwalkmeshgeom slope
node aabb slope_wg
  parent slope
  position 0 0 1
  orientation 0 0 0 0
  verts 4
    -5 -5 0
    5 -5 2
    5 5 2
    -5 5 0
  faces 2
    0 1 2 1 0 0 0 1
    0 2 3 1 0 0 0 1
endnode
endwalkmeshgeom slope
"""


class FakeGround:
    def __init__(self, f):
        self.height = f


# A flight east along y 50, the eye 1 m over the pivot (2 m over the carrier) and 5.7 m behind it: 3 m over flat
# ground.
LOW_PASS = {'area': 'dunes', 'pivot': 2, 'ease': 1, 'keys': [
    {'t': 0, 'at': [20, 50], 'height': 3, 'pitch': 80, 'heading': 0},
    {'t': 12, 'at': [80, 50], 'height': 3, 'pitch': 80, 'heading': 0}]}


def crest(x, y, at=50.0, high=4.0, half=3.0):
    return high * max(0.0, 1 - abs(x - at) / half)


class Clearance(unittest.TestCase):
    """A flight's eye kept over the ground between its keys (README: Ground clearance)."""

    def test_walkmesh_heights(self):
        tris = d.parse_wok(WOK)
        self.assertEqual(len(tris), 2)
        self.assertEqual(tris[0][0], (-5.0, -5.0, 1.0))          # the node's position added
        # Two tiles, level 0 and level 1 (Transition 5); the second turned a quarter counterclockwise, so its slope
        # rises northwards.
        g = d.Ground(2, [('slope', 0, 0), ('slope', 1, 1)], 5.0, {'slope': tris})
        self.assertAlmostEqual(g.height(0.0, 5.0), 1.0)          # west edge of the first: 0 + 1
        self.assertAlmostEqual(g.height(10.0 - 1e-9, 5.0), 3.0)  # its east edge
        self.assertAlmostEqual(g.height(15.0, 0.0), 6.0)         # the second's south edge: 5 + 1
        self.assertAlmostEqual(g.height(15.0, 10.0 - 1e-9), 8.0)  # its north edge
        self.assertIsNone(g.height(25.0, 5.0))                   # off the area

    def test_parse_set(self):
        text = '[GENERAL]\nName=X\nTransition=2.5\n\n[TILE0]\nModel=TDE01_A01\n[TILE1]\nModel=tde01_b02\n'
        self.assertEqual(d.parse_set(text), (2.5, {0: 'tde01_a01', 1: 'tde01_b02'}))

    def test_flat_ground_lifts_nothing(self):
        shot = d.plan_flight(dict(LOW_PASS), ground=FakeGround(lambda x, y: 0.0))
        self.assertEqual(shot['lifted'], [])
        self.assertNotIn('lifts', shot)
        self.assertNotIn('lifted', d.plan_flight(dict(LOW_PASS)))   # no ground: not checked

    def test_a_crest_between_keys_is_cleared(self):
        ground = FakeGround(crest)
        shot = d.plan_flight(dict(LOW_PASS), stills=121, ground=ground)
        self.assertEqual(len(shot['lifted']), 1)
        lift = shot['lifted'][0]
        self.assertGreaterEqual(lift['most'], 2.0 - 0.1)           # 4 m crest + 1 m clearance - 3 m eye
        self.assertAlmostEqual(lift['eye'][0], 50, delta=1.0)
        # Every pose's eye (the stills follow the same lift) is clear of the ground.
        for pose in shot['poses']:
            base = ground.height(*pose['at']) + pose['pivot']
            eye = d.flight_eye(pose['at'], base, pose['dir'], pose['dist'], pose['pitch'])
            self.assertGreaterEqual(eye[2], ground.height(eye[0], eye[1]) + d.FLIGHT_CLEARANCE - 0.1, pose)
        # The video's frames: the pivot rises and settles smoothly, no step between frames, back to the flight's own.
        frames = [h for seg in shot['lifts'] for h in seg['h']]
        self.assertLess(max(abs(b - a) for a, b in zip(frames, frames[1:])), 0.02)
        self.assertAlmostEqual(frames[0], 2.0, delta=0.01)
        self.assertAlmostEqual(frames[-1], 2.0, delta=0.01)
        self.assertGreaterEqual(max(frames), 2.0 + 2.0 - 0.1)

    def test_two_crests_close_together_are_one_lift(self):
        ground = FakeGround(lambda x, y: max(crest(x, y, 46), crest(x, y, 54)))
        shot = d.plan_flight(dict(LOW_PASS), ground=ground)
        self.assertEqual(len(shot['lifted']), 1)
        frames = [h for seg in shot['lifts'] for h in seg['h']]
        top = frames.index(max(frames))
        # No bob between them: the lift rises to its top, holds and settles, never dipping on the way.
        rising, falling = frames[:top + 1], frames[top:]
        self.assertTrue(all(b >= a - 1e-3 for a, b in zip(rising, rising[1:])))
        self.assertTrue(all(b <= a + 1e-3 for a, b in zip(falling, falling[1:])))

    def test_a_crane_carries_its_own_lift(self):
        spec = {**LOW_PASS, 'keys': [dict(LOW_PASS['keys'][0]), {**LOW_PASS['keys'][1], 'pivot': 2.5}]}
        shot = d.plan_flight(spec, ground=FakeGround(crest))
        self.assertEqual(len(shot['cranes']), 1)
        self.assertNotIn('lifts', shot)                           # the whole flight is a crane
        self.assertGreater(max(shot['cranes'][0]['lift']), 1.5)

    def test_lift_profile_covers_every_need(self):
        need = [0.0] * 50 + [1.0] + [0.0] * 10 + [0.5] + [0.0] * 50
        lift = d.lift_profile(need, 10, ease=1.0)
        self.assertTrue(all(l >= n - 1e-9 for l, n in zip(lift, need)))
        self.assertEqual(lift[0], 0.0)
        self.assertEqual(lift[-1], 0.0)

    def test_simulated_moves_arrive_and_hold(self):
        cams = [{'t': 0.0, 'dir': 0.0, 'dist': 5.0, 'pitch': 70.0, 'speed': 0},
                {'t': 0.0, 'dir': 90.0, 'dist': 5.0, 'pitch': 70.0, 'speed': 20}]
        ts = [i * 0.1 for i in range(200)]
        got = d.simulate_cams(cams, [], ts)
        rate = d.TURN_RATE * 20 ** 1.5
        self.assertAlmostEqual(got[10][0], rate * 1.0, delta=0.5)   # turning at the transition's rate
        self.assertAlmostEqual(got[-1][0], 90.0)                    # arrived, holding


class Flights(unittest.TestCase):
    def load(self, spec):
        path = flight_file(spec)
        try:
            return d.load_flight(path)
        finally:
            os.remove(path)

    def test_loads_a_good_flight(self):
        self.assertEqual(self.load(FLIGHT)['area'], 'vale')

    def test_bad_flights_die(self):
        def key(i, **kw):
            keys = [dict(k) for k in FLIGHT['keys']]
            keys[i].update(kw)
            return {**FLIGHT, 'keys': keys}
        bad = [
            {'keys': FLIGHT['keys']},                               # no area
            {**FLIGHT, 'keys': FLIGHT['keys'][:1]},                # one key
            {**FLIGHT, 'speed': 3},                                # a key it doesn't know
            key(1, t=0),                                           # time not rising
            key(0, t=2),                                           # not starting at 0
            key(1, at=[1]),                                        # not a point
            key(1, pitch=95),                                      # pitch out of range
            key(1, distance=10),                                   # height and distance both
            key(0, lookAt=[1, 1]),                                 # heading and lookAt both
            {**FLIGHT, 'ease': 20},                                # easing more than half the flight
            {**FLIGHT, 'nightfall': 40},                           # after the last key
            {**FLIGHT, 'name': 'no spaces'},
            key(1, pivot=40),                                      # a key's pivot out of range
        ]
        for spec in bad:
            with self.subTest(spec=spec), self.assertRaises(SystemExit):
                self.load(spec)

    def test_path_passes_through_every_key_at_its_time(self):
        for k in FLIGHT['keys']:
            x, y = d.flight_position(FLIGHT['keys'], k['t'])
            self.assertAlmostEqual(x, k['at'][0])
            self.assertAlmostEqual(y, k['at'][1])

    def test_eased_clock_runs_from_start_to_end_and_starts_slow(self):
        self.assertAlmostEqual(d._eased_time(0, 30, 3), 0)
        self.assertAlmostEqual(d._eased_time(30, 30, 3), 30)
        self.assertLess(d._eased_time(1, 30, 3), 1)
        self.assertLess(d._eased_time(1, 30, 3) - d._eased_time(0.5, 30, 3),
                        d._eased_time(15.5, 30, 3) - d._eased_time(15, 30, 3))

    def test_plan_legs_cover_the_flight(self):
        shot = d.plan_flight(self.load(FLIGHT))
        self.assertEqual(shot['kind'], 'flight')
        self.assertEqual(shot['at'], [40, 40])
        self.assertAlmostEqual(sum(leg.get('secs', leg.get('wait', 0)) for leg in shot['legs']), 30)
        self.assertEqual(shot['legs'][-1]['to'], [56, 58])
        # Eased: the first leg covers less ground than one in the middle.
        moves = [leg for leg in shot['legs'] if 'to' in leg]
        step = lambda i: math.dist(moves[i - 1]['to'], moves[i]['to'])
        self.assertLess(math.dist(shot['at'], moves[0]['to']), step(len(moves) // 2))

    def test_plan_camera_one_move_per_key(self):
        shot = d.plan_flight(self.load({**FLIGHT, 'ramp': 0}))
        cams = shot['cams']
        self.assertEqual(len(cams), 3)
        self.assertEqual(cams[0]['speed'], 0)                       # snapped before the roll
        self.assertEqual([c['t'] for c in cams[1:]], [0, 15])      # each move starts at the key before its own
        self.assertAlmostEqual(cams[0]['dist'], (6 - 3) / math.cos(math.radians(75)), places=1)
        self.assertEqual(cams[2]['dist'], 8)
        self.assertTrue(all(1 <= c['speed'] <= 100 for c in cams[1:]))

    def test_plan_camera_moves_start_with_rising_speeds(self):
        shot = d.plan_flight(self.load(FLIGHT))
        cams = shot['cams'][1:]
        moves = {}
        for c in cams:
            moves.setdefault((c['dir'], c['dist'], c['pitch']), []).append(c)
        for steps in moves.values():
            speeds = [c['speed'] for c in steps]
            if len(steps) > 1:
                self.assertEqual(len(steps), d.RAMP_STEPS + 1)
                self.assertEqual(speeds, sorted(speeds))           # rising
                self.assertLess(speeds[0], speeds[-1])
                self.assertLessEqual(steps[-1]['t'] - steps[0]['t'], 2.0)
        # the ramp's start costs time: its full speed is at least what the move needs without one
        flat = d.plan_flight(self.load({**FLIGHT, 'ramp': 0}))['cams']
        self.assertGreaterEqual(max(c['speed'] for c in cams), max(c['speed'] for c in flat[1:]))

    def crane(self, i, pivot=1):
        keys = [dict(k) for k in FLIGHT['keys']]
        keys[i]['pivot'] = pivot
        return d.plan_flight(self.load({**FLIGHT, 'keys': keys}))

    def test_crane_is_one_record_eased_in_the_game(self):
        # The pivot falls from 3 to 1 m between the second and third keys: a crane.
        shot = self.crane(2)
        self.assertEqual(len(shot['cranes']), 1)
        c = shot['cranes'][0]
        self.assertEqual((c['t0'], c['t1']), (15.0, 30.0))
        self.assertEqual((c['h0'], c['h1']), (3.0, 1.0))
        self.assertEqual((c['dist1'], c['pitch1']), (8, 76))
        self.assertAlmostEqual(c['step'], d.CRANE_STEP, places=4)
        # it starts from the camera the move before it ends on, and the engine makes no move of its own during it
        before = [m for m in shot['cams'] if m['t'] < 15][-1]
        self.assertEqual((c['dir0'], c['dist0'], c['pitch0']), (before['dir'], before['dist'], before['pitch']))
        self.assertFalse([m for m in shot['cams'] if m['t'] >= 15])
        self.assertEqual(shot['pivot'], 3)

    def test_crane_on_the_first_leg_and_a_move_after_it(self):
        shot = self.crane(1, pivot=6)
        c = shot['cranes'][0]
        self.assertEqual((c['t0'], c['t1'], c['h0'], c['h1']), (0.0, 15.0, 3.0, 6.0))
        self.assertEqual((c['dir0'], c['dist0'], c['pitch0']),
                         (shot['cams'][0]['dir'], shot['cams'][0]['dist'], shot['cams'][0]['pitch']))
        # the next leg (pivot steady at 6) is an engine move again, from where the crane ended
        after = [m for m in shot['cams'] if m['t'] >= 15]
        self.assertTrue(after)
        self.assertTrue(all(1 <= m['speed'] <= 100 for m in after))
        self.assertEqual(after[-1]['dist'], 8)

    def test_too_much_crane_dies(self):
        keys = [{'t': i * 70, 'at': [40 + i * 10, 40], 'height': 10, 'pitch': 70, 'heading': 0, 'pivot': 3 + i % 2}
                for i in range(3)]
        with self.assertRaises(SystemExit):
            d.plan_flight(self.load({**FLIGHT, 'keys': keys}))

    def test_no_crane_no_records(self):
        shot = d.plan_flight(self.load(FLIGHT))
        self.assertEqual(shot['cranes'], [])
        self.assertEqual(shot['run'], d.FLIGHT_RUN)

    def test_too_fast_or_too_far_dies(self):
        fast = {**FLIGHT, 'keys': [FLIGHT['keys'][0], {**FLIGHT['keys'][1], 't': 1}]}
        far = {**FLIGHT, 'keys': [FLIGHT['keys'][0], {**FLIGHT['keys'][1], 'height': 80}]}
        for spec in (fast, far):
            with self.subTest(spec=spec), self.assertRaises(SystemExit):
                d.plan_flight(self.load(spec))

    def test_camera_speed_matches_the_measured_turn_rate(self):
        self.assertEqual(d.camera_speed(45, 2.2), 20)               # about 20 degrees a second
        self.assertEqual(d.camera_speed(6.5, 10), 2)
        self.assertEqual(d.camera_speed(0, 10), 1)
        self.assertEqual(d.camera_speed(0, 10, tilt=40), 20)          # 4 degrees a second
        self.assertEqual(d.camera_speed(0, 10, move=20), 20)          # 2 metres a second
        self.assertEqual(d.camera_speed(45, 2.2, tilt=1), 20)          # the fastest need wins
        self.assertEqual(d._turns(350, 10), 20)
        self.assertEqual(d._turns(10, 350), -20)

    def test_nightfall_clock(self):
        hour, into = d.flight_clock(20, {'dawn': 6, 'dusk': 18, 'minutes': 2})
        self.assertEqual(hour, 18)
        self.assertEqual(into, {'hour': 18, 'minute': 1, 'second': 40})
        with self.assertRaises(SystemExit):
            d.flight_clock(200, {'dawn': 6, 'dusk': 18, 'minutes': 2})

    def test_shot_specs_take_flights(self):
        path = flight_file(FLIGHT)
        try:
            args = types.SimpleNamespace(areas=None, spot=[], event=[], scene=[], flight=[path], actor=[], stills=0)
            (spec,) = d.shot_specs(args)
            self.assertEqual(spec[:2], ('flight', 'vale'))
            self.assertEqual(len(d.shot_specs(types.SimpleNamespace(**{**vars(args), 'stills': 4}))), 1)
            with self.assertRaises(SystemExit):
                d.shot_specs(types.SimpleNamespace(**{**vars(args), 'stills': 1}))
            with self.assertRaises(SystemExit):
                d.shot_specs(types.SimpleNamespace(**{**vars(args), 'stills': 4, 'areas': 'vale'}))
        finally:
            os.remove(path)


class Recording(unittest.TestCase):
    def test_constant_rate_given(self):
        with mock.patch.object(d.subprocess, 'Popen') as popen, mock.patch.dict(os.environ, {'DISPLAY': ':99'}), \
                mock.patch.object(d, 'encoder', return_value=['-c:v', 'libx264']):
            d.record('/tmp/x.mp4', '1920x1080', sink='s', fps=30)
        cmd = popen.call_args[0][0]
        self.assertEqual(cmd[cmd.index('-framerate') + 1], '30')
        self.assertEqual(cmd[cmd.index('-r') + 1], '30')

    def test_master_is_lossless_full_colour_with_plain_sound(self):
        listing = mock.Mock(stdout=' V....D h264_nvenc  NVIDIA NVENC H.264 encoder')
        with mock.patch.object(d.subprocess, 'run', return_value=listing), \
                mock.patch.object(d.shutil, 'which', return_value='/usr/bin/nvidia-smi'):
            master, plain = d.encoder(master=True), d.encoder()
        self.assertEqual(master[master.index('-tune') + 1], 'lossless')
        self.assertEqual(master[master.index('-pix_fmt') + 1], 'yuv444p')
        self.assertEqual(plain[plain.index('-pix_fmt') + 1], 'yuv420p')
        with mock.patch.object(d.subprocess, 'run', return_value=mock.Mock(stdout='')), \
                mock.patch.object(d.shutil, 'which', return_value=None):
            cpu = d.encoder(master=True)
        self.assertEqual(cpu[cpu.index('-qp') + 1], '0')
        with mock.patch.object(d.subprocess, 'Popen') as popen, mock.patch.dict(os.environ, {'DISPLAY': ':99'}), \
                mock.patch.object(d, 'encoder', return_value=['-c:v', 'h264_nvenc']):
            d.record('/tmp/x.master.mkv', '1920x1080', sink='s', fps=30, master=True)
        cmd = popen.call_args[0][0]
        self.assertEqual(cmd[cmd.index('-c:a') + 1], 'pcm_s16le')

    def test_finish_master_makes_prores_and_mp4_and_keeps_raw_on_failure(self):
        with tempfile.TemporaryDirectory() as t:
            raw = os.path.join(t, 'a.master.mkv')
            open(raw, 'w').close()
            with mock.patch.object(d.subprocess, 'run', return_value=mock.Mock(returncode=1)), \
                    mock.patch.object(d, 'log', lambda m: None):
                d.finish_master(raw, os.path.join(t, 'a.mov'), os.path.join(t, 'a.mp4'))
            self.assertTrue(os.path.exists(raw))
            with mock.patch.object(d.subprocess, 'run', return_value=mock.Mock(returncode=0)) as run, \
                    mock.patch.object(d, 'log', lambda m: None):
                d.finish_master(raw, os.path.join(t, 'a.mov'), os.path.join(t, 'a.mp4'))
            self.assertFalse(os.path.exists(raw))
            cmd = run.call_args[0][0]
            self.assertEqual(cmd[cmd.index('-profile:v') + 1], '3')      # ProRes 422 HQ
            self.assertIn(os.path.join(t, 'a.mov'), cmd)
            self.assertIn(os.path.join(t, 'a.mp4'), cmd)



class CpuLighting(unittest.TestCase):
    def test_every_lighting_key_is_one_cpu_mode_turns_down(self):
        # --lighting puts these back to CLIENT_SETTINGS; a key CPU mode no longer sets would make it a no-op
        for k in d.LIGHTING_KEYS:
            self.assertIn(k, d.STILLS_SETTINGS)
            self.assertNotEqual(d.STILLS_SETTINGS[k], d.CLIENT_SETTINGS[k])

if __name__ == '__main__':
    unittest.main()


class SharedMachine(unittest.TestCase):
    """The one-client lock, CD key files and the client folder a shared machine needs."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        # The lock also waits for game clients already running on the machine; none in these tests.
        clients = mock.patch.object(d, 'other_clients', return_value=[])
        clients.start()
        self.addCleanup(clients.stop)

    def test_lock_busy_fails_without_waiting(self):
        path = os.path.join(self.dir, 'lock')
        held = d.machine_lock(0, path)
        self.addCleanup(held.close)
        with mock.patch('sys.argv', ['director.py', 'film']):
            with self.assertRaises(SystemExit) as e:
                d.machine_lock(0, path)
        self.assertIn('holds', str(e.exception.code))
        self.assertIn(f'PID {os.getpid()}', str(e.exception.code))

    def test_lock_free_again_once_closed(self):
        path = os.path.join(self.dir, 'lock')
        d.machine_lock(0, path).close()
        d.machine_lock(0, path).close()

    def test_lock_waits_for_other_clients(self):
        with mock.patch.object(d, 'other_clients', return_value=[4242]):
            with self.assertRaises(SystemExit) as e:
                d.machine_lock(0, os.path.join(self.dir, 'lock'))
        self.assertIn('4242', str(e.exception.code))

    def test_dead_client_is_not_waited_for(self):
        # A client killed by a tool that never reaps it stays in /proc as a zombie, under its name, until that tool ends.
        fake = [sys.executable, '-c', f'open("/proc/self/comm", "w").write("{d.CLIENT_NAME}"); print(flush=True); '
                'import time; time.sleep(30)']
        live, dead = (subprocess.Popen(fake, stdout=subprocess.PIPE) for _ in range(2))
        for p in (live, dead):
            p.stdout.readline()   # named
            self.addCleanup(p.stdout.close)
            self.addCleanup(p.wait)
        self.addCleanup(live.kill)
        os.kill(dead.pid, signal.SIGKILL)
        for _ in range(100):
            if d.process_state(dead.pid) == 'Z':
                break
            time.sleep(0.05)
        self.assertEqual(d.process_state(dead.pid), 'Z')
        mock.patch.stopall()   # the real other_clients
        found = d.other_clients()
        self.assertIn(live.pid, found)
        self.assertNotIn(dead.pid, found)
        self.assertIsNone(d.process_state(999999999))
        self.assertIn(f'{live.pid}, started by {os.getpid()}: ', d.client_parent(live.pid))

    def test_key_file(self):
        for text, key in (('[NWN1]\nYourKey=ABCDE-FGHIJ\n', 'ABCDE-FGHIJ'), ('[CDKEY]\nKey1 = KLMNO\n', 'KLMNO'),
                          ('[NWN1]\n', None)):
            path = os.path.join(self.dir, 'k.ini')
            with open(path, 'w') as fh:
                fh.write(text)
            self.assertEqual(d.key_file(path), key)

    def test_put_key_keeps_name_and_is_private(self):
        src = os.path.join(self.dir, 'nwncdkey.ini')
        with open(src, 'w') as fh:
            fh.write('Key1=X\n')
        cdir = os.path.join(self.dir, 'client')
        os.makedirs(cdir)
        copy = d.put_key(types.SimpleNamespace(cd_key=src), cdir)
        self.assertEqual(copy, os.path.join(cdir, 'nwncdkey.ini'))
        self.assertEqual(os.stat(copy).st_mode & 0o777, 0o600)
        other = os.path.join(self.dir, 'test.key')
        shutil.copy(src, other)
        self.assertEqual(d.put_key(types.SimpleNamespace(cd_key=other), cdir), os.path.join(cdir, 'cdkey.ini'))
        self.assertIsNone(d.put_key(types.SimpleNamespace(cd_key=None), cdir))

    def test_windows_client_runs_under_wine_with_windows_paths(self):
        game = os.path.join(self.dir, 'game')
        for b in (d.client_binary(game), d.client_binary(game, True)):
            os.makedirs(os.path.dirname(b))
            open(b, 'w').close()
        self.assertEqual(d.find_game(game, True), game)
        args = types.SimpleNamespace(windows=True, local=True, stills=0, vglrun=None, port=5121)
        winepath = subprocess.CompletedProcess([], 0, stdout='Z:\\c\\client\n')
        with mock.patch.object(d.subprocess, 'Popen') as popen, \
                mock.patch.object(d.subprocess, 'run', return_value=winepath), \
                mock.patch.object(d, 'wine_prefix', return_value='/w'):
            d.start_client(args, game, '/c/client', None)
        cmd, env = popen.call_args[0][0], popen.call_args[1]['env']
        self.assertTrue(cmd[cmd.index(d.client_binary(game, True)) - 1].endswith('wine'))
        self.assertEqual(cmd[cmd.index('-userdirectory') + 1], 'Z:\\c\\client')
        self.assertEqual(env['WINEPREFIX'], '/w')

    def test_linux_client_unchanged(self):
        args = types.SimpleNamespace(local=True, stills=0, vglrun=None, port=5121)
        with mock.patch.object(d.subprocess, 'Popen') as popen:
            d.start_client(args, '/g', '/c', None)
        cmd = popen.call_args[0][0]
        self.assertIn(d.client_binary('/g'), cmd)
        self.assertEqual(cmd[cmd.index('-userdirectory') + 1], '/c')
        self.assertNotIn('WINEPREFIX', popen.call_args[1]['env'])

    def test_crash_reports_saved_with_logs(self):
        cdir, out = os.path.join(self.dir, 'c'), os.path.join(self.dir, 'o')
        for sub, name in (('logs', 'nwclientLog1.txt'), ('crashreport', 'nwmain-crash-1.nwcrash.txt')):
            os.makedirs(os.path.join(cdir, sub))
            open(os.path.join(cdir, sub, name), 'w').close()
        d.save_client_logs(cdir, out)
        self.assertTrue(os.path.exists(os.path.join(out, 'logs', 'nwclientLog1.txt')))
        self.assertTrue(os.path.exists(os.path.join(out, 'crashreport', 'nwmain-crash-1.nwcrash.txt')))

    def test_client_env_key(self):
        env = d.client_env(types.SimpleNamespace(game_key='K'), {'A': '1'})
        self.assertEqual((env['A'], env['BDX_KEY_GAME_KEY']), ('1', 'K'))
        self.assertNotIn('BDX_KEY_GAME_KEY', d.client_env(types.SimpleNamespace(), {}))

    def test_dies_with_us(self):
        with mock.patch('shutil.which', return_value='/usr/bin/setpriv'):
            self.assertEqual(d.dies_with_us(['x']), ['/usr/bin/setpriv', '--pdeathsig', 'KILL', '--', 'x'])
        with mock.patch('shutil.which', return_value=None):
            self.assertEqual(d.dies_with_us(['x']), ['x'])

    def client_args(self, **kw):
        user = os.path.join(self.dir, 'user')
        os.makedirs(os.path.join(self.dir, 'client', 'currentgame'), exist_ok=True)
        for sub in ('haks', 'oldhaks'):
            os.makedirs(os.path.join(self.dir, sub), exist_ok=True)
        if not os.path.lexists(os.path.join(self.dir, 'client', 'hak')):
            os.symlink(os.path.join(self.dir, 'oldhaks'), os.path.join(self.dir, 'client', 'hak'))
        args = dict(client_dir=os.path.join(self.dir, 'client'), user_dir=user, hak_dir=os.path.join(self.dir, 'haks'),
                    tlk_dir=os.path.join(self.dir, 'tlks'), stills=4, vglrun=None, local=True, port=5130,
                    character=None, cd_key=None)
        args.update(kw)
        return types.SimpleNamespace(**args)

    def test_local_client_folder(self):
        args = self.client_args()
        cdir = d.prepare_client(args)
        # A stale module is gone; the haks given are linked in place of an old folder.
        self.assertFalse(os.path.exists(os.path.join(cdir, 'currentgame')))
        self.assertEqual(os.path.realpath(os.path.join(cdir, 'hak')), os.path.realpath(args.hak_dir))
        with open(os.path.join(cdir, 'settings.tml'), 'rb') as fh:
            settings = tomllib.load(fh)
        self.assertEqual(settings['server']['net']['port'], 5130)
        self.assertIs(settings['game']['character-generation']['show-pregenerated'], True)
        self.assertIs(settings['server']['autosave']['enabled'], False)

    def test_no_keyholing(self):
        # The hidden cameraman's keyhole showed as a hole in the ground beside the pivot, in stills and films alike.
        for kw in ({}, {'stills': 0, 'vglrun': '/v'}, {'stills': 0}):
            with self.subTest(**kw):
                cdir = d.prepare_client(self.client_args(**kw))
                with open(os.path.join(cdir, 'settings.tml'), 'rb') as fh:
                    self.assertIs(tomllib.load(fh)['graphics']['keyholing']['enabled'], False)

    def test_local_with_character_hides_pregenerated(self):
        char = os.path.join(self.dir, 'c.bic')
        open(char, 'w').close()
        cdir = d.prepare_client(self.client_args(character=char))
        with open(os.path.join(cdir, 'settings.tml'), 'rb') as fh:
            self.assertIs(tomllib.load(fh)['game']['character-generation']['show-pregenerated'], False)
        self.assertTrue(os.path.exists(os.path.join(cdir, 'localvault', d.VAULT_NAME)))

    def test_file_log_ends_with_client(self):
        path = os.path.join(self.dir, 'log.txt')
        with open(path, 'w') as fh:
            fh.write('[x] DIRECTOR: module loaded\n')
        client = types.SimpleNamespace(poll=lambda: 1, returncode=1)
        slog = d.ServerLog(path, client)
        self.assertIn('module loaded', slog.wait_for('module loaded', 5))
        with self.assertRaises(SystemExit) as e:
            slog.next(5)
        self.assertIn('client stopped (exit 1)', str(e.exception.code))
        self.assertEqual(slog.last, '[x] DIRECTOR: module loaded')   # what a stalled client last said
        slog.close()

    def slots(self, n):
        """NWN_DIRECTOR_SLOTS=n, with the slots' locks in the test's folder; SLOT back to 1 after."""
        env = mock.patch.dict(os.environ, {d.SLOTS_VAR: str(n)})
        lock = mock.patch.object(d, 'slot_lock', lambda k: os.path.join(self.dir, f'slot{k}.lock'))
        for p in (env, lock):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(setattr, d, 'SLOT', 1)

    def test_slots_first_free_then_full(self):
        self.slots(2)
        with mock.patch('sys.argv', ['director.py', 'film']):
            a = d.machine_lock(0)
            self.addCleanup(a.close)
            self.assertEqual(d.SLOT, 1)
            b = d.machine_lock(0)
            self.addCleanup(b.close)
            self.assertEqual(d.SLOT, 2)
            with self.assertRaises(SystemExit) as e:
                d.machine_lock(0)
        self.assertIn('all 2 slots', str(e.exception.code))
        a.close()
        d.machine_lock(0).close()
        self.assertEqual(d.SLOT, 1)

    def test_desktop_run_takes_slot_one_only(self):
        self.slots(2)
        a = d.machine_lock(0)
        self.addCleanup(a.close)
        with self.assertRaises(SystemExit):
            d.machine_lock(0, desktop=True)

    def test_one_slot_is_the_old_lock(self):
        self.assertEqual(d.slot_lock(1), d.CLIENT_LOCK)
        self.assertEqual(d.slot_lock(3), '/tmp/nwn-director-client.3.lock')
        with mock.patch.dict(os.environ, {d.SLOTS_VAR: ''}):
            self.assertEqual(d.client_slots(), 1)
        for bad in ('0', 'two', '-1'):
            with mock.patch.dict(os.environ, {d.SLOTS_VAR: bad}), self.assertRaises(SystemExit):
                d.client_slots()

    def test_slot_names(self):
        self.addCleanup(setattr, d, 'SLOT', 1)
        names = lambda: (d.container_name(), d.work_prefix(), d.work_prefix('gui'), d.wine_prefix(False),  # noqa: E731
                         d.slotted(d.SINK))
        self.assertEqual(names(), ('nwn-director', 'work-', 'gui-', d.WINE_PREFIX, 'nwn-director'))
        d.SLOT = 2
        self.assertEqual(names(), ('nwn-director-2', 'work2-', 'gui2-', d.WINE_PREFIX + '-2', 'nwn-director-2'))
        self.assertEqual(d.client_env(types.SimpleNamespace(), {})[d.CLIENT_MARK], '2')

    def test_remove_dead_runs_of_free_slots_only(self):
        # Slot 2's run cleans its own slot and any slot no run holds (4 is above NWN_DIRECTOR_SLOTS); slot 3 is busy.
        self.slots(2)
        held = open(d.slot_lock(3), 'w')
        self.addCleanup(held.close)
        d.fcntl.flock(held, d.fcntl.LOCK_EX | d.fcntl.LOCK_NB)
        for name in ('work-abc', 'work2-def', 'gui2-ghi', 'work3-jkl', 'work4-mno', 'areas-x'):
            os.makedirs(os.path.join(self.dir, name, 'client'))
        d.SLOT = 2
        docker = []
        with mock.patch.object(d.subprocess, 'run', lambda cmd, **k: docker.append(cmd)), \
                mock.patch.object(d.shutil, 'which', return_value='/usr/bin/docker'), \
                mock.patch.object(d, 'remove_server_files', lambda image, work: None):
            d.remove_dead_runs(self.dir, 'img')
        self.assertEqual(sorted(x for x in os.listdir(self.dir) if not x.endswith('.lock')), ['areas-x', 'work3-jkl'])
        self.assertEqual([c[-1] for c in docker], ['nwn-director', 'nwn-director-2', 'nwn-director-4'])
        self.assertEqual(d.SLOT, 2)
        # The free slots' locks were let go.
        for n in (1, 4):
            with open(d.slot_lock(n)) as f:
                d.fcntl.flock(f, d.fcntl.LOCK_EX | d.fcntl.LOCK_NB)

    def test_default_out_folders_differ(self):
        cwd = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, cwd)
        with mock.patch.object(d.datetime, 'datetime', mock.Mock(**{'now.return_value.strftime.return_value': 'T'})):
            got = [d.fresh_out(), d.fresh_out(), d.fresh_out('gui-')]
        self.assertEqual([os.path.relpath(p, self.dir) for p in got], ['out/T', 'out/T-2', 'out/gui-T'])

    def test_an_out_folder_with_files_is_refused(self):
        new = os.path.join(self.dir, 'new')
        self.assertEqual(d.given_out(new), new)          # made
        self.assertEqual(d.given_out(new), new)          # empty: fine
        with open(os.path.join(new, 'spot-00.png'), 'w') as f:
            f.write('an earlier run')
        with self.assertRaises(SystemExit):
            d.given_out(new)
        with open(os.path.join(new, 'spot-00.png')) as f:
            self.assertEqual(f.read(), 'an earlier run')   # untouched
        with self.assertRaises(SystemExit):
            d.given_out(os.path.join(new, 'spot-00.png'))

    def test_other_runs_clients_are_not_waited_for(self):
        marked = subprocess.Popen(['sleep', '30'], env=dict(os.environ, **{d.CLIENT_MARK: '2'}))
        plain = subprocess.Popen(['sleep', '30'], env={k: v for k, v in os.environ.items() if k != d.CLIENT_MARK})
        for p in (marked, plain):
            self.addCleanup(p.wait)
            self.addCleanup(p.kill)
        self.assertTrue(d.directors_client(marked.pid))
        self.assertFalse(d.directors_client(plain.pid))
        self.assertFalse(d.directors_client(999999999))

    def test_display_owner(self):
        with mock.patch('builtins.open', mock.mock_open(read_data='      4242\n')):
            self.assertEqual(d.display_owner(99), 4242)
        with mock.patch('builtins.open', side_effect=FileNotFoundError):
            self.assertIsNone(d.display_owner(99))

    def test_remove_dead_runs(self):
        for name in ('work-abc', 'gui-def', 'areas-ghi'):
            os.makedirs(os.path.join(self.dir, name, 'client'))
        d.remove_dead_runs(self.dir)
        self.assertEqual(os.listdir(self.dir), ['areas-ghi'])


class ReviewFixes(unittest.TestCase):
    def test_unique_names(self):
        self.assertEqual(d.unique_name('vale-40-40', set()), 'vale-40-40')
        self.assertEqual(d.unique_name('vale-40-40', {'vale-40-40'}), 'vale-40-40-2')
        self.assertEqual(d.unique_name('vale-40-40', {'vale-40-40', 'vale-40-40-2'}), 'vale-40-40-3')

    def test_client_dir_is_not_the_players_folder(self):
        with tempfile.TemporaryDirectory() as t:
            user = os.path.join(t, 'Neverwinter Nights')
            os.makedirs(user)
            for bad in (user, t, user + os.sep):
                with self.subTest(bad=bad), self.assertRaises(SystemExit):
                    d.refuse_player_folder(bad, user)
            d.refuse_player_folder(os.path.join(t, 'camera'), user)            # its own folder
            d.refuse_player_folder(os.path.join(user, 'camera'), user)         # inside it is no harm

    def test_lock_file_opened_without_create_when_it_exists(self):
        with tempfile.TemporaryDirectory() as t:
            path = os.path.join(t, 'lock')
            fd = d.open_lock_file(path)                                         # made
            os.close(fd)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o666)
            calls = []
            real = os.open
            with mock.patch.object(d.os, 'open', lambda p, flags, *a: calls.append(flags) or real(p, flags, *a)):
                os.close(d.open_lock_file(path))
            self.assertFalse(calls[0] & os.O_CREAT)

    def test_cleanup_runs_every_step_and_restores_signals(self):
        done = []
        def boom():
            raise OSError('disk full')
        before = signal.getsignal(signal.SIGINT)
        with mock.patch.object(d, 'log', lambda m: done.append('logged')):
            d.cleanup(lambda: done.append(1), boom, lambda: done.append(2))
        self.assertEqual(done, [1, 'logged', 2])
        self.assertEqual(signal.getsignal(signal.SIGINT), before)


class FilmCleanup(unittest.TestCase):
    """cmd_film's cleanup, with the client, server, display and sound swapped for stand-ins: whatever fails, the key
    copy goes, everything started is stopped and the work folder is removed."""

    def run_film(self, fail_in='film', local=False, logs_fail=False):
        t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, t, True)
        calls = {'stopped': [], 'sink': [], 'docker': []}
        args = types.SimpleNamespace(
            stills=0, cpu=False, desktop=False, vglrun=None, game=None, windows=False, out=os.path.join(t, 'out'),
            lock_wait=0, time_limit=0, image='img', local=local, client_dir=None, user_dir=os.path.join(t, 'user'),
            keep_server=False, seconds=5, shot_specs=[], fps=30, master=False, cd_key=None, port=None)

        def prepare(a, game, work):
            os.makedirs(os.path.join(work, 'home', 'modules'))
            open(os.path.join(work, 'home', 'modules', 'director.mod'), 'w').close()
            return os.path.join(work, 'home')

        def prepare_client(a):
            os.makedirs(a.client_dir)
            a.key_copy = os.path.join(a.client_dir, 'cdkey.ini')
            open(a.key_copy, 'w').close()
            return a.client_dir

        def film(*a, **k):
            if fail_in == 'film':
                raise OSError('the recorder died')

        def run(cmd, **k):
            if cmd[:2] == ['docker', 'rm']:
                calls['docker'].append(cmd)
            return mock.Mock(returncode=0, stdout='')

        def save_logs(cdir, out):
            if logs_fail:
                raise OSError('disk full')

        client, xvfb = object(), object()
        patches = {
            'find_vglrun': lambda v: 'vglrun', 'check_tools': lambda a: None, 'find_game': lambda g, w=False: t,
            'machine_lock': lambda w, **k: None, 'stop_on_signals': lambda l: None, 'prepare': prepare,
            'start_server': lambda a, h: None, 'ServerLog': lambda *a: mock.Mock(),
            'start_display': lambda size: xvfb, 'start_sink': lambda: 'module-7',
            'stop_sink': lambda m: calls['sink'].append(m), 'prepare_client': prepare_client,
            'start_client': lambda *a: client, 'log_in': lambda *a, **k: None, 'film_video': film,
            'stop_process': lambda p: calls['stopped'].append(p), 'save_client_logs': save_logs,
            'remove_server_files': lambda image, work: None, 'log': lambda m: None,
        }
        with mock.patch.dict(os.environ, {'HOME': t}), mock.patch.object(d.subprocess, 'run', run), \
                mock.patch.multiple(d, **patches):
            try:
                d.cmd_film(args)
                failed = None
            except Exception as e:
                failed = e
        work = glob.glob(os.path.join(t, '.cache', 'nwn-director', 'work-*'))
        return args, calls, failed, work, (client, xvfb)

    def test_a_failure_mid_shot_still_cleans_up(self):
        args, calls, failed, work, (client, xvfb) = self.run_film()
        self.assertIsInstance(failed, OSError)                       # the failure still reaches the user
        self.assertFalse(os.path.exists(args.key_copy))
        self.assertIn(client, calls['stopped'])
        self.assertIn(xvfb, calls['stopped'])
        self.assertEqual(calls['sink'], ['module-7'])
        self.assertTrue(calls['docker'])
        self.assertEqual(work, [])

    def test_a_failing_step_doesnt_stop_the_rest(self):
        args, calls, failed, work, _ = self.run_film(fail_in=None, logs_fail=True)
        self.assertIsNone(failed)
        self.assertFalse(os.path.exists(args.key_copy))
        self.assertTrue(calls['docker'])                               # after the logs, in the order
        self.assertEqual(work, [])

    def test_a_local_run_leaves_docker_alone(self):
        _, calls, failed, work, _ = self.run_film(local=True)
        self.assertIsInstance(failed, OSError)
        self.assertEqual(calls['docker'], [])
        self.assertEqual(work, [])


def tiny_elf(symbols):
    """An ELF64 file with only a symbol table (null, .symtab, .strtab sections), as elf_symbols reads it."""
    import struct
    strtab, syms = b'\0', [b'\0' * 24]
    for name, value in symbols.items():
        syms.append(struct.pack('<IBBHQQ', len(strtab), 0x11, 0, 1, value, 8))
        strtab += name.encode() + b'\0'
    symtab = b''.join(syms)
    header = bytearray(64)
    header[:5] = b'\x7fELF\x02'
    sym_off, str_off = 64, 64 + len(symtab)
    shoff = str_off + len(strtab)
    struct.pack_into('<Q', header, 0x28, shoff)
    struct.pack_into('<HH', header, 0x3a, 64, 3)
    sections = [bytes(64),
                struct.pack('<IIQQQQIIQQ', 0, 2, 0, 0, sym_off, len(symtab), 2, 0, 8, 24),
                struct.pack('<IIQQQQIIQQ', 0, 3, 0, 0, str_off, len(strtab), 0, 0, 1, 0)]
    return bytes(header) + symtab + strtab + b''.join(sections)


class FakeMemory:
    """A client's memory as read_camera sees it: pointers and floats at made-up addresses."""

    def __init__(self, base=0x10000000):
        import struct
        self.struct, self.base, self.bytes = struct, base, {}
        self.symbols = {'g_pAppManager': base + 0x100, '_ZTV6Camera': base + 0x200,
                        '_ZTV24CAurBehaviorCameraFollow': base + 0x300}

    def put_pointer(self, address, value):
        self.bytes[address] = self.struct.pack('<Q', value)

    def put_floats(self, address, values):
        for i, v in enumerate(values):
            self.bytes[address + 4 * i] = self.struct.pack('<f', v)

    def pointer(self, address):
        if address < 0x10000:   # as /proc/PID/mem answers a read of the null page
            raise OSError(5, 'Input/output error')
        return self.struct.unpack('<Q', self.bytes.get(address, bytes(8)))[0]

    def floats(self, address, n):
        return [self.struct.unpack('<f', self.bytes.get(address + 4 * i, bytes(4)))[0] for i in range(n)]

    def write_floats(self, address, values):
        self.put_floats(address, values)

    def close(self):
        pass


def client_with_camera(follow=True):
    m, L = FakeMemory(), d.CAMERA_LAYOUT
    app, exo, internal, module, cam, beh, walker = 0x20000000, 0x21000000, 0x22000000, 0x23000000, 0x24000000, \
        0x25000000, 0x26000000
    m.put_pointer(m.symbols['g_pAppManager'], app)
    m.put_pointer(app, exo)
    m.put_pointer(exo + L['module'][0], internal)
    m.put_pointer(internal + L['module'][1], module)
    m.put_pointer(module + L['module'][2], cam)
    m.put_pointer(cam, m.symbols['_ZTV6Camera'] + 0x10)
    m.put_floats(cam + L['eye'], [10.0, 20.0, 9.0])
    m.put_floats(cam + L['orientation'], [1.0, 0.0, 0.0, 0.0])   # no turn: looking straight down
    m.put_floats(cam + L['fov'], [50.0])
    m.put_floats(cam + L['clip'], [0.25, 100.0])
    m.put_pointer(cam + L['behaviour'], beh)
    m.put_pointer(beh, m.symbols['_ZTV24CAurBehaviorCameraFollow'] + (0x10 if follow else 0x40))
    m.put_pointer(beh + L['target'], walker)
    m.put_floats(walker + L['target_position'], [14.0, 20.0, 5.0])
    m.put_floats(beh + L['offset'], [0.0, 0.0, 1.0])
    m.put_floats(beh + L['distance'], [9.0])
    m.put_floats(beh + L['yaw'], [180.0])
    m.put_floats(beh + L['pitch'], [45.0])
    return m


class Fov(unittest.TestCase):
    """--fov: the view angle written into the client's camera, and written again when the client sets it back."""
    CAM = 0x24000000

    def holder(self, memory, fov=20.0):
        h = d.FovHolder(lambda: types.SimpleNamespace(pid=1), 'nwmain-linux', fov)
        h.memory, h.pid = memory, 1
        return h

    def test_written_when_it_differs(self):
        m = client_with_camera()
        h = self.holder(m)
        self.assertTrue(h.hold())
        self.assertEqual(d.read_camera(m)['fov'], 20.0)
        self.assertFalse(h.hold())   # already held: nothing written
        m.put_floats(self.CAM + d.CAMERA_LAYOUT['fov'], [45.0])   # the client set it back
        self.assertTrue(h.hold())
        self.assertEqual(d.read_camera(m)['fov'], 20.0)
        self.assertEqual(h.writes, 2)

    def test_a_new_areas_camera_is_found(self):
        m, L = client_with_camera(), d.CAMERA_LAYOUT
        h = self.holder(m)
        h.hold()
        cam = 0x27000000
        m.put_pointer(0x23000000 + L['module'][2], cam)
        m.put_pointer(cam, m.symbols['_ZTV6Camera'] + 0x10)
        m.put_floats(cam + L['fov'], [45.0])
        self.assertTrue(h.hold())
        self.assertAlmostEqual(m.floats(cam + L['fov'], 1)[0], 20.0)

    def test_no_camera_writes_nothing(self):
        m = client_with_camera()
        m.put_pointer(0x22000000 + d.CAMERA_LAYOUT['module'][1], 0)
        with self.assertRaisesRegex(OSError, 'not in an area'):
            self.holder(m).hold()

    def test_a_client_just_started_is_quietly_waited_for(self):
        # Just after it starts, the client has no app manager yet: g_pAppManager (or what it points at) is null.
        for link in (FakeMemory().symbols['g_pAppManager'], 0x20000000):
            m = client_with_camera()
            m.put_pointer(link, 0)
            with self.assertRaisesRegex(OSError, 'not in an area'):
                self.holder(m).hold()
            h, said = self.holder(m), []
            h.client = lambda: types.SimpleNamespace(pid=1, poll=lambda: None)
            h.stop_event.wait = lambda _: len(said) > 0 or h.why is not None
            with mock.patch.object(d, 'log', said.append):
                h.run()
            self.assertEqual(said, [])

    def test_a_started_again_client_is_opened_again(self):
        opened = []
        h = d.FovHolder(lambda: types.SimpleNamespace(pid=2), 'nwmain-linux', 20.0)
        h.memory, h.pid = client_with_camera(), 1
        with mock.patch.object(d, 'ClientMemory', lambda pid, binary, writable: opened.append(pid) or
                               client_with_camera()):
            h.hold()
        self.assertEqual((opened, h.pid), ([2], 2))


class CameraLog(unittest.TestCase):
    """The camera log (<still>.camera.json): the client's camera read from its memory, and the record written."""

    def test_elf_symbols(self):
        with tempfile.TemporaryDirectory() as t:
            path = os.path.join(t, 'nwmain-linux')
            with open(path, 'wb') as f:
                f.write(tiny_elf({'g_pAppManager': 0x18b9698, '_ZTV6Camera': 0x186d740, 'other': 1}))
            self.assertEqual(d.elf_symbols(path, ['g_pAppManager', '_ZTV6Camera', 'missing']),
                             {'g_pAppManager': 0x18b9698, '_ZTV6Camera': 0x186d740})
            with open(path, 'wb') as f:
                f.write(b'MZ not an elf')
            self.assertEqual(d.elf_symbols(path, ['g_pAppManager']), {})

    def test_mapped_base(self):
        with tempfile.TemporaryDirectory() as t:
            game = os.path.join(t, 'Neverwinter Nights', 'bin')
            os.makedirs(game)
            path = os.path.join(game, 'nwmain-linux')
            open(path, 'wb').close()
            other = os.path.join(t, 'libc.so.6')
            maps = [f'7f0000000000-7f0000001000 r--p 00000000 103:03 9 {other}\n',
                    f'5cb617800000-5cb618e37000 r-xp 00000000 103:03 5268001                   {path}\n',
                    f'5cb619037000-5cb6190aa000 r--p 01637000 103:03 5268001                   {path}\n',
                    '7ffd00000000-7ffd00021000 rw-p 00000000 00:00 0                          [stack]\n']
            self.assertEqual(d.mapped_base(maps, os.path.realpath(path)), 0x5cb617800000)
            link = os.path.join(t, 'steam')
            os.symlink(t, link)
            self.assertEqual(d.mapped_base(maps, os.path.realpath(os.path.join(link, 'Neverwinter Nights', 'bin',
                                                                               'nwmain-linux'))), 0x5cb617800000)
            self.assertIsNone(d.mapped_base(maps[2:], os.path.realpath(path)))

    def test_read_camera(self):
        cam = d.read_camera(client_with_camera())
        self.assertEqual(cam['eye'], [10.0, 20.0, 9.0])
        self.assertEqual(cam['orientation'], [1.0, 0.0, 0.0, 0.0])
        self.assertEqual(cam['fov'], 50.0)
        self.assertAlmostEqual(cam['clip'][0], 0.25)
        self.assertEqual(cam['follow'], {'target': [14.0, 20.0, 5.0], 'offset': [0.0, 0.0, 1.0], 'distance': 9.0,
                                         'yaw': 180.0, 'pitch': 45.0})

    def test_another_behaviour_is_no_follow(self):
        self.assertIsNone(d.read_camera(client_with_camera(follow=False))['follow'])

    def test_another_build_is_not_read(self):
        m = client_with_camera()
        m.symbols['_ZTV6Camera'] += 8   # the camera's vtable isn't this build's
        with self.assertRaises(OSError):
            d.read_camera(m)
        del m.symbols['g_pAppManager']
        with self.assertRaisesRegex(OSError, 'no symbol g_pAppManager'):
            d.read_camera(m)
        self.assertIn('unread', d.client_camera(m))
        self.assertEqual(d.client_camera('a Windows client'), {'unread': 'a Windows client'})

    def test_no_module_yet(self):
        m = client_with_camera()
        m.put_pointer(0x22000000 + d.CAMERA_LAYOUT['module'][1], 0)
        with self.assertRaisesRegex(OSError, 'not in an area'):
            d.read_camera(m)

    def test_derived(self):
        # The eye 4 m west of and 3 m above the pivot (the walker at 14,20,5 plus 1 m up): 5 m from it, looking east,
        # pitched 53.13 degrees from straight down; asked for 9 m, so pulled in 4.
        der = d.camera_derived(d.read_camera(client_with_camera()))
        self.assertEqual(der['pivot'], [14.0, 20.0, 6.0])
        self.assertAlmostEqual(der['distance'], 5.0)
        self.assertAlmostEqual(der['direction'], 0.0)
        self.assertAlmostEqual(der['pitch'], math.degrees(math.atan2(4, 3)))
        self.assertAlmostEqual(der['pulled_in'], 4.0)
        self.assertEqual(der['looking'], [0.0, 0.0, -1.0])
        self.assertIsNone(der['looking_direction'])
        self.assertAlmostEqual(der['looking_pitch'], 0.0)
        alone = d.camera_derived({'eye': [0, 0, 0], 'orientation': [1, 0, 0, 0], 'follow': None})
        self.assertEqual(set(alone), {'looking', 'looking_direction', 'looking_pitch'})
        self.assertIsNone(d.camera_derived({'unread': 'why'}))

    def test_looking_from_a_real_client(self):
        # Orientations read from the client (8193.37) at stills asked for direction 45, 135 and 225 at pitch 68 (its
        # eye looked straight at the pivot each time).
        for q, direction in (([0.765931, 0.516627, -0.213994, -0.317259], 45.0),
                             ([0.765931, 0.516627, 0.213994, 0.317259], 135.0),
                             ([0.317259, 0.213994, 0.516627, 0.765931], 225.0)):
            looking = d.camera_looking(q)
            self.assertAlmostEqual(math.hypot(*looking), 1.0, places=4)
            got, pitch = d.camera_angles(looking)
            self.assertAlmostEqual(got, direction, places=1)
            self.assertAlmostEqual(pitch, 68.0, places=1)

    def test_cameraman_in_record(self):
        # Where the hidden cameraman stood: the client draws things round the player (its keyhole cut the ground).
        man = {'position': [14.0, 24.0, 5.0], 'facing': 90.0, 'area': 'cliffs3'}
        server = {'walker': {'position': [14.0, 20.0, 5.0], 'facing': 0.0}, 'cameraman': man}
        cam = d.read_camera(client_with_camera())
        rec = json.loads(json.dumps(d.camera_record('a-00.png', 'a', 0, server, cam)))
        self.assertEqual(rec['server']['cameraman'], man)
        self.assertAlmostEqual(rec['cameraman_distance'], 4.0)
        self.assertIn('the cameraman 4.00 m from the walker', d.camera_summary(rec))
        rec = d.camera_record('a-00.png', 'a', 0, {**server, 'pivot': [14.0, 21.0, 5.0]}, cam)
        self.assertAlmostEqual(rec['cameraman_distance'], 3.0)
        self.assertIn('the cameraman 3.00 m from the pivot', d.camera_summary(rec))

    def test_record_is_json(self):
        server = {'area': 'cliffs3', 'walker': {'position': [14.0, 20.0, 5.0], 'facing': 0.0},
                  'asked': {'direction': 0.0, 'distance': 9.0, 'pitch': 68.0}}
        cam = d.read_camera(client_with_camera())
        before = dict(cam, eye=[10.0, 20.0, 8.0])
        rec = json.loads(json.dumps(d.camera_record('a-00.png', 'a', 0, server, cam, before)))
        self.assertEqual(set(rec), {'still', 'shot', 'angle', 'server', 'client', 'derived', 'moved'})
        self.assertEqual(rec['server'], server)
        self.assertAlmostEqual(rec['moved'], 1.0)
        self.assertIn('5.00 m from the pivot', d.camera_summary(rec))
        self.assertNotIn('cameraman', d.camera_summary(rec))
        unread = d.camera_record('a-00.png', 'a', 0, None, {'unread': 'why'})
        self.assertIsNone(unread['derived'])
        self.assertIn('not read (why)', d.camera_summary(unread))

    def test_still_line(self):
        self.assertEqual(d.parse_json(''), None)
        self.assertEqual(d.parse_json('{"area":"x"}'), {'area': 'x'})
        self.assertEqual(d.parse_json('{broken'), None)

    def test_take_stills_writes_a_log_per_still(self):
        line = 'DIRECTOR: STILL 0 {"area":"cliffs3","walker":{"position":[14.0,20.0,5.0],"facing":0.0}}'
        slog = ServerLogLines.log(None, 'DIRECTOR: ROLL cliffs3-45-57', line, 'DIRECTOR: CUT', 'DIRECTOR: END')
        with tempfile.TemporaryDirectory() as t:
            db = d.stills_db(t)
            with mock.patch.object(d, 'wait_for_angle', return_value=True), \
                    mock.patch.object(d, 'grab', return_value=b''), \
                    mock.patch.object(d, 'contact_sheet'), mock.patch.object(d, 'log'), \
                    mock.patch.object(d, 'open_client_memory', return_value=client_with_camera()):
                d.take_stills(slog, t, db)
            with open(os.path.join(t, 'cliffs3-45-57-00.camera.json')) as f:
                rec = json.load(f)
        self.assertEqual(rec['still'], 'cliffs3-45-57-00.png')
        self.assertEqual(rec['server']['area'], 'cliffs3')
        self.assertEqual(rec['client']['eye'], [10.0, 20.0, 9.0])
        self.assertAlmostEqual(rec['derived']['distance'], 5.0)
        self.assertEqual(rec['moved'], 0.0)


class FilmingOptions(unittest.TestCase):
    def eye(self, cam):
        """The eye's height over the spot's ground and its distance across the ground, from dir_load's camera."""
        p = math.radians(cam['pitch'])
        return cam['pivot'] + cam['dist'] * math.cos(p), cam['dist'] * math.sin(p)

    def test_spot_camera_puts_the_eye_where_asked(self):
        for eye, out in ((1.7, 6), (30, 20), (4.4, 0)):
            h, o = self.eye(d.spot_camera(eye, out))
            self.assertAlmostEqual(h, eye, places=2)
            self.assertAlmostEqual(o, out, delta=0.1)   # straight down is 1 degree off
        # Neither given: today's camera.
        self.assertEqual(d.spot_camera(), {'dist': 9.0, 'pitch': 68.0, 'pivot': 1.0})

    def test_spot_camera_lower_than_the_pivot_looks_level(self):
        cam = d.spot_camera(0.6, 5)
        self.assertEqual((cam['pivot'], cam['pitch']), (0.6, 89.0))
        self.assertAlmostEqual(self.eye(cam)[1], 5, places=2)

    def test_spot_camera_out_of_reach_dies(self):
        for eye, out in ((60, 10), (1.0, 0.5), (-1, 5)):
            with self.assertRaises(SystemExit):
                d.spot_camera(eye, out)

    def test_flight_stills_are_poses_from_first_key_to_last(self):
        shot = d.plan_flight(FLIGHT, stills=5)
        poses = shot['poses']
        self.assertEqual([p['t'] for p in poses], [0, 7.5, 15, 22.5, 30])
        self.assertEqual(poses[0]['at'], [40, 40])
        self.assertEqual(poses[-1]['at'], [56, 58])
        # At a key, the key's own camera.
        self.assertEqual((poses[0]['dir'], poses[0]['pitch']), (shot['cams'][0]['dir'], 75))
        self.assertEqual(poses[-1]['dist'], 8)
        self.assertNotIn('poses', d.plan_flight(FLIGHT))

    def test_slow_records_in_game_time_without_sound(self):
        with mock.patch.object(d.subprocess, 'Popen') as popen, mock.patch.dict(os.environ, {'DISPLAY': ':99'}), \
                mock.patch.object(d, 'encoder', return_value=['-c:v', 'libx264']):
            d.record('/tmp/x.mp4', '960x540', sink='s', fps=30, slow=0.1)
        cmd = popen.call_args[0][0]
        self.assertEqual(cmd[cmd.index('-framerate') + 1], '3')
        self.assertEqual(cmd[cmd.index('-vf') + 1], 'setpts=N/(30*TB)')
        self.assertIn('-an', cmd)
        self.assertNotIn('pulse', cmd)

    def test_slow_client_runs_on_libfaketime(self):
        args = types.SimpleNamespace(local=True, port=5121, stills=0, cpu=True, vglrun=None, windows=False,
                                     slow=0.25, faketime='/x/libfaketimeMT.so.1')
        with mock.patch.object(d.subprocess, 'Popen') as popen, mock.patch.object(d, 'client_env',
                                                                                lambda a, e: {}):
            d.start_client(args, '/game', '/c', None)
        env = popen.call_args[1]['env']
        self.assertEqual((env['LD_PRELOAD'], env['FAKETIME']), ('/x/libfaketimeMT.so.1', '+0 x0.25'))

    def test_spot_cameras_pair_eyes_and_distances(self):
        self.assertIsNone(d.spot_cameras(None, None))
        cams = d.spot_cameras('1.7,30', '6,20')
        self.assertEqual([c[0] for c in cams], ['eye1p7-d6', 'eye30-d20'])
        self.assertEqual(len(d.spot_cameras('1.7,10,30', '6')), 3)
        with self.assertRaises(SystemExit):
            d.spot_cameras('1.7,30', '6,8,10')
        shot = {'name': 'a-1-2', 'kind': 'spot'}
        self.assertEqual(d.with_camera(shot, cams[1], True)['name'], 'a-1-2-eye30-d20')
        self.assertEqual(d.with_camera(shot, cams[1], False)['name'], 'a-1-2')
        self.assertIs(d.with_camera(shot, None, True), shot)

    def test_spot_cameras_pitch(self):
        (label, cam), = d.spot_cameras(None, None, 89)
        self.assertEqual((label, cam), ('p89', {'dist': d.SPOT_DIST, 'pitch': 89.0, 'pivot': d.SPOT_PIVOT}))
        cams = d.spot_cameras(None, '5,20', 30)   # 20 m: 40 m from the pivot, the most
        self.assertEqual([c[0] for c in cams], ['p30-d5', 'p30-d20'])
        self.assertAlmostEqual(cams[0][1]['dist'], 10.0)   # 5 m across the ground at 30 degrees from straight down
        for eyes, outs, pitch in ((None, None, 90), (None, None, 0.5), ('2', None, 45), (None, '7', 10)):
            with self.subTest(pitch=pitch), self.assertRaises(SystemExit):
                d.spot_cameras(eyes, outs, pitch)


class Sound(unittest.TestCase):
    """--sound with --cpu: OpenAL Soft's wave writer, and each shot's sound cut from where it had got to."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def write_wav(self, seconds, rate=48000, channels=2):
        """A wave file as the writer leaves it while it runs: WAVE_FORMAT_EXTENSIBLE, lengths not filled in."""
        fmt = (0xFFFE).to_bytes(2, 'little') + channels.to_bytes(2, 'little') + rate.to_bytes(4, 'little') + \
            (rate * channels * 2).to_bytes(4, 'little') + (channels * 2).to_bytes(2, 'little') + \
            (16).to_bytes(2, 'little') + bytes(24)
        with open(os.path.join(self.dir, 'game-sound.wav'), 'wb') as f:
            f.write(b'RIFF' + bytes(4) + b'WAVE' + b'fmt ' + len(fmt).to_bytes(4, 'little') + fmt +
                    b'data' + bytes(4) + bytes(int(seconds * rate) * channels * 2))
        return 12 + 8 + len(fmt) + 8

    def test_conf_sends_openal_to_a_wave_file(self):
        sound = d.GameSound(self.dir)
        with open(sound.conf) as f:
            conf = f.read()
        self.assertIn('drivers=wave', conf)
        self.assertIn(f'file={sound.wav}', conf)
        self.assertIn('sample-type=int16', conf)

    def test_seconds_written_from_the_header_and_size(self):
        sound = d.GameSound(self.dir)
        self.assertIsNone(sound.now())   # the client hasn't opened its sound yet
        start = self.write_wav(2.5)
        self.assertEqual(sound.header()[0], start)
        self.assertAlmostEqual(sound.now(), 2.5)

    def test_shot_sound_starts_where_the_file_was_at_its_first_frame(self):
        sound = d.GameSound(self.dir)
        start = self.write_wav(3)
        video = os.path.join(self.dir, 'a.mp4')
        open(video, 'w').close()
        with mock.patch.object(d.subprocess, 'run', return_value=mock.Mock(returncode=0)) as run, \
                mock.patch.object(d.os, 'replace') as replace:
            self.assertTrue(sound.add_to(video, 1.25))
        cmd = run.call_args[0][0]
        # Whole stereo 16-bit frames: 1.25 s at 48 kHz.
        self.assertEqual(int(cmd[cmd.index('-skip_initial_bytes') + 1]), start + 60000 * 4)
        self.assertEqual(cmd[cmd.index('-f') + 1], 's16le')
        self.assertEqual(cmd[cmd.index('-c:v') + 1], 'copy')
        self.assertEqual(cmd[cmd.index('-c:a') + 1], 'aac')
        self.assertIn('-shortest', cmd)
        replace.assert_called_once()
        # A master keeps its sound uncompressed.
        with mock.patch.object(d.subprocess, 'run', return_value=mock.Mock(returncode=0)) as run, \
                mock.patch.object(d.os, 'replace'):
            sound.add_to(os.path.join(self.dir, 'a.master.mkv'), 0)
        cmd = run.call_args[0][0]
        self.assertEqual(cmd[cmd.index('-c:a') + 1], 'pcm_s16le')

    def test_no_sound_written_leaves_the_video_alone(self):
        sound = d.GameSound(self.dir)
        with mock.patch.object(d.subprocess, 'run') as run:
            self.assertFalse(sound.add_to(os.path.join(self.dir, 'a.mp4'), None))
        run.assert_not_called()

    def test_cpu_client_plays_into_the_wave_writer_only_with_sound(self):
        sound = d.GameSound(self.dir)
        for slow in (None, 0.25):
            for given, driver in ((sound, 'wave'), (None, 'null')):
                args = types.SimpleNamespace(local=True, port=5121, stills=0, cpu=True, vglrun=None, windows=False,
                                             slow=slow, faketime='/x/libfaketimeMT.so.1', game_sound=given)
                with mock.patch.object(d.subprocess, 'Popen') as popen, \
                        mock.patch.object(d, 'client_env', lambda a, e: {}):
                    d.start_client(args, '/game', '/c', None)
                env = popen.call_args[1]['env']
                self.assertEqual(env['ALSOFT_DRIVERS'], driver)
                self.assertEqual(env.get('ALSOFT_CONF'), sound.conf if given else None)
                self.assertEqual(env['SDL_AUDIODRIVER'], 'dummy')

    def test_first_frame_reported_from_showinfo(self):
        lines = ['[x11grab @ 0x1] [info] stream 0\n',
                 '[Parsed_showinfo_0 @ 0x2] [info] config in time_base: 1/1000000\n',
                 '[Parsed_showinfo_0 @ 0x2] [info] n:   0 pts:      0 pts_time:0\n',
                 '[Parsed_showinfo_0 @ 0x2] [info] n:   1 pts:  33333 pts_time:0.033\n',
                 '[out#0 @ 0x3] [error] something broke\n']
        proc = mock.Mock(stderr=iter(lines))
        seen = []
        with mock.patch.object(d.subprocess, 'Popen', return_value=proc) as popen, \
                mock.patch.dict(os.environ, {'DISPLAY': ':99'}), \
                mock.patch.object(d, 'encoder', return_value=['-c:v', 'libx264']), \
                mock.patch.object(d.sys, 'stderr') as err:
            d.record('/tmp/x.mp4', '960x540', fps=30, first_frame=lambda: seen.append(1)).reader.join(5)
        cmd = popen.call_args[0][0]
        self.assertEqual(cmd[cmd.index('-vf') + 1], 'showinfo')
        self.assertIn('-an', cmd)
        self.assertNotIn('pulse', cmd)
        self.assertEqual(seen, [1])
        err.write.assert_called_once_with(lines[-1])
        # --slow: showinfo before the retiming.
        with mock.patch.object(d.subprocess, 'Popen', return_value=mock.Mock(stderr=iter([]))) as popen, \
                mock.patch.dict(os.environ, {'DISPLAY': ':99'}), \
                mock.patch.object(d, 'encoder', return_value=['-c:v', 'libx264']):
            d.record('/tmp/x.mp4', '960x540', fps=30, slow=0.1, first_frame=lambda: None)
        cmd = popen.call_args[0][0]
        self.assertEqual(cmd[cmd.index('-vf') + 1], 'showinfo,setpts=N/(30*TB)')

    def test_desktop_records_the_default_output_off_screen_records_none(self):
        default = mock.Mock(stdout='speakers\n')
        with mock.patch.object(d.subprocess, 'Popen') as popen, mock.patch.dict(os.environ, {'DISPLAY': ':0'}), \
                mock.patch.object(d.subprocess, 'run', return_value=default), \
                mock.patch.object(d.shutil, 'which', return_value='/usr/bin/pactl'), \
                mock.patch.object(d, 'encoder', return_value=['-c:v', 'libx264']):
            d.record('/tmp/x.mp4', '1920x1080', sink='default')
            self.assertIn('speakers.monitor', popen.call_args[0][0])
            d.record('/tmp/x.mp4', '960x540', sink=None)
            self.assertNotIn('pulse', popen.call_args[0][0])

    def test_sound_refused_with_stills_and_with_windows_on_the_cpu(self):
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'director.py')
        for extra, why in ((['--stills', '4'], 'stills have none'), (['--cpu', '--windows'], 'Linux client')):
            done = subprocess.run([sys.executable, script, 'film', 'x.mod', '--local', '--spot', 'a@1,2', '--sound']
                                  + extra, capture_output=True, text=True)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn(why, done.stderr)


class Objects(unittest.TestCase):
    """--objects: the server's objects near a still, placed in the picture by the client's camera."""
    # A real still's camera: 22 degrees down, looking north.
    CAMERA = {'eye': [13.2, 17.155, 6.371], 'orientation': [0.829037606716156, 0.5591928958892822, 0, 0],
              'fov': 45, 'clip': [0.1, 100]}

    def ahead(self, t, side=0.0, up=0.0):
        """The point t metres along the camera's view, side metres to its right and up metres above it."""
        w, x = self.CAMERA['orientation'][:2]
        a = 2 * math.acos(w)
        look, right = [0, math.sin(a), -math.cos(a)], [1, 0, 0]
        upv = [0, math.cos(a), math.sin(a)]
        return [e + t * l + side * r + up * u for e, l, r, u in zip(self.CAMERA['eye'], look, right, upv)]

    def test_project(self):
        x, y, depth = d.project(self.CAMERA, self.ahead(10), '960x540')
        self.assertAlmostEqual(x, 480, places=3)
        self.assertAlmostEqual(y, 270, places=3)
        self.assertAlmostEqual(depth, 10, places=3)
        # Right of the view is right in the picture, above it higher; the top edge is half the view angle up.
        self.assertGreater(d.project(self.CAMERA, self.ahead(10, side=1), '960x540')[0], 480)
        self.assertAlmostEqual(d.project(self.CAMERA, self.ahead(10, up=10 * math.tan(math.radians(22.5))),
                                         '960x540')[1], 0, places=3)
        # The same angle sideways reaches 960 * 540 / 960 = 270 pixels across (square pixels).
        self.assertAlmostEqual(d.project(self.CAMERA, self.ahead(10, side=10 * math.tan(math.radians(22.5))),
                                         '960x540')[0], 480 + 270, places=3)
        self.assertIsNone(d.project(self.CAMERA, self.ahead(-5), '960x540'))
        self.assertIsNone(d.project(self.CAMERA, self.ahead(0.05), '960x540'))

    class Models:
        def model(self, obj):
            return obj.get('m')

    def obj(self, tag, at, m=None, facing=90.0, kind='placeable', scale=1.0):
        return {'type': kind, 'tag': tag, 'resref': tag.lower(), 'name': tag, 'position': at, 'facing': facing,
                'm': m, 'scale': scale}

    def test_objects_in_view(self):
        cube = d.box_corners((-0.5, -0.5, 0), (0.5, 0.5, 1))
        objects = [self.obj('FAR', self.ahead(20), 'cube'), self.obj('NEAR', self.ahead(8, side=-1), 'cube'),
                   self.obj('BEHIND', self.ahead(-3), 'cube'), self.obj('ASIDE', self.ahead(8, side=30), 'cube'),
                   self.obj('PAST', self.ahead(150), 'cube'),
                   self.obj('MAN', self.ahead(12, side=2), None, kind='creature')]
        seen = d.objects_in_view(objects, self.CAMERA, '960x540', {'cube': cube}, self.Models())
        self.assertEqual([(o['n'], o['tag']) for o in seen], [(1, 'NEAR'), (2, 'MAN'), (3, 'FAR')])
        near, man, far = seen
        self.assertEqual((near['size'], man['size']), ('model', 'guessed'))
        self.assertLess(near['box'][0], 480)
        self.assertGreater(man['box'][0], 480)
        # Nearer is bigger, and the number goes in its middle.
        self.assertGreater(near['box'][2] - near['box'][0], far['box'][2] - far['box'][0])
        self.assertTrue(near['box'][0] <= near['middle'][0] <= near['box'][2])
        self.assertTrue(near['box'][1] <= near['middle'][1] <= near['box'][3])
        self.assertFalse(near['partly'])
        # Its number at its base (a tree's foot).
        self.assertEqual(near['label'], near['base'])
        self.assertEqual(near['base'], [int(c) for c in d.project(self.CAMERA, near['position'], '960x540')[:2]])
        # Half out of the picture: its box is cut at the edge.
        edge_side = 8 * math.tan(math.radians(22.5)) * 960 / 540
        edge = self.ahead(8, side=edge_side)
        cut, = d.objects_in_view([self.obj('EDGE', edge, 'cube')], self.CAMERA, '960x540', {'cube': cube},
                                 self.Models())
        self.assertEqual(cut['box'][2], 959)
        self.assertTrue(cut['partly'])
        # Its base just past the edge: its number at its box's edge, toward it.
        past, = d.objects_in_view([self.obj('PAST', self.ahead(8, side=1.05 * edge_side), 'cube')], self.CAMERA,
                                  '960x540', {'cube': cube}, self.Models())
        self.assertIsNone(past['base'])
        self.assertEqual(past['label'][0], 959)
        self.assertEqual(cut['base'][0], 959)   # on the edge's last pixel

    def test_facing_turns_the_model(self):
        # A plank 4 m long along the model's x: across the view at facing 90, along it (narrow) at facing 0.
        plank = d.box_corners((-2, -0.1, 0), (2, 0.1, 0.2))
        width = {}
        for facing in (90, 0):
            o, = d.objects_in_view([self.obj('P', self.ahead(10), 'plank', facing=facing)], self.CAMERA, '960x540',
                                   {'plank': plank}, self.Models())
            width[facing] = o['box'][2] - o['box'][0]
        self.assertGreater(width[90], 4 * width[0])
        # And scale makes it bigger.
        big, = d.objects_in_view([self.obj('P', self.ahead(10), 'plank', scale=2)], self.CAMERA, '960x540',
                                 {'plank': plank}, self.Models())
        self.assertAlmostEqual((big['box'][2] - big['box'][0]) / width[90], 2, delta=0.05)

    def test_read_2da(self):
        text = ('2DA V2.0\n\nDEFAULT: ****\n   Label  ModelName   MODELTYPE\n0  Rock   plc_rock01  ****\n'
                '1  "Big rock"  plc_x0_bld  F\n\n')
        rows = d.read_2da(text)
        self.assertEqual(rows[0], {'Label': 'Rock', 'ModelName': 'plc_rock01', 'MODELTYPE': None})
        self.assertEqual(rows[1]['Label'], 'Big rock')
        self.assertEqual(rows[1]['ModelName'], 'plc_x0_bld')
        self.assertEqual(d.read_2da('not a 2da'), {})

    def test_ascii_points(self):
        text = '\n'.join([
            'node trimesh outside', 'verts 1', '  99 99 99', 'endnode',
            'beginmodelgeom rock',
            'node dummy rock', 'parent NULL', 'endnode',
            'node dummy turned', 'parent rock', 'position 1 0 0', 'orientation 0 0 1 1.5707963', 'endnode',
            'node trimesh body', 'parent turned', 'position 0 0 0', 'verts 2', '  1 0 0', '  0 0 2', 'endnode',
            'node trimesh shadow', 'parent rock', 'render 0', 'verts 1', '  50 50 50', 'endnode',
            'endmodelgeom rock',
            'newanim idle rock', 'node trimesh body', 'verts 1', '  70 70 70', 'endnode', 'doneanim idle rock'])
        pts = d.ascii_points(text)
        self.assertEqual(len(pts), 2)
        for got, want in zip(pts, ([1, 1, 0], [1, 0, 2])):
            for g, w in zip(got, want):
                self.assertAlmostEqual(g, w, places=5)

    @staticmethod
    def binary_model(verts, lo, hi, position=(5.0, 0.0, 0.0)):
        """A compiled model of one mesh node, moved by a position controller."""
        import struct
        data = bytearray(800)
        node = 100
        struct.pack_into('<I', data, 72, node)
        data[node + 32:node + 36] = b'rock'
        struct.pack_into('<II', data, node + 84, 700, 1)
        struct.pack_into('<I', data, node + 96, 720)
        struct.pack_into('<I', data, node + 108, 0x21)
        struct.pack_into('<IHHHB', data, 700, 8, 1, 0, 1, 3)
        struct.pack_into('<4f', data, 720, 0.0, *position)
        mesh = node + 112
        struct.pack_into('<3f3f', data, mesh + 20, *lo, *hi)
        struct.pack_into('<I', data, mesh + 108, 1)
        struct.pack_into('<IH', data, mesh + 444, 0, len(verts))
        raw = b''.join(struct.pack('<3f', *v) for v in verts)
        return struct.pack('<III', 0, len(data), len(raw)) + bytes(data) + raw

    def test_binary_points(self):
        verts = [(-1, -1, 0), (1, 1, 2), (0, 0, 1)]
        pts = d.model_points(self.binary_model(verts, (-1, -1, 0), (1, 1, 2)))
        self.assertEqual(sorted(map(tuple, pts)), sorted((x + 5, y, z) for x, y, z in verts))
        # Vertices outside the mesh's own box are misread: its box's corners instead.
        pts = d.model_points(self.binary_model([(9, 9, 9)], (-1, -1, 0), (1, 1, 2)))
        self.assertEqual(len(pts), 8)
        self.assertEqual((min(p[0] for p in pts), max(p[0] for p in pts)), (4, 6))

    def test_many_points_keep_the_edges(self):
        nodes = {'m': (None, [0, 0, 0], [1, 0, 0, 0], [[i / 1000, 0, 0] for i in range(2001)] + [[0, 0, -3]])}
        pts = d.extent_of(nodes)
        self.assertEqual(len(pts), d.MODEL_POINTS)
        self.assertEqual((min(p[0] for p in pts), max(p[0] for p in pts), min(p[2] for p in pts)), (0, 2, -3))

    def test_no_camera_no_objects(self):
        self.assertIsNone(d.write_objects('/nowhere/a-00.png', {'client': None}, [], None, '960x540'))

    def test_option_checks(self):
        for extra, said in ((['--objects'], 'for stills'),
                            (['--stills', '2', '--objects', '0'], 'more than 0'),
                            (['--stills', '2', '--objects', '2000'], 'more than 0'),
                            (['--stills', '2', '--objects', '--windows'], 'Linux client')):
            with self.subTest(extra=extra), \
                    mock.patch('sys.argv', ['director.py', 'film', 'm.mod', '--local'] + extra), \
                    mock.patch.object(d, 'die', side_effect=SystemExit) as die, self.assertRaises(SystemExit):
                d.main()
            self.assertIn(said, die.call_args[0][0])


class Rules(unittest.TestCase):
    def test_set_rules_changes_only_the_named_rows(self):
        text = ('2DA V2.0\n\n     Label                        Value\n'
                '319  MOVEMENT_SPEED_BONUS_DEFAULT_CAP 1.5f\n'
                '320  MOVEMENT_SPEED_BONUS_MONK_CAP    3.0f\n'
                '321  MOVEMENT_SPEED_PENALTY_CAP       0.125f\n')
        out = d.set_rules(text, d.FLIGHT_CAPS)
        self.assertIn('MOVEMENT_SPEED_PENALTY_CAP       0.01f\n', out)
        self.assertIn('MOVEMENT_SPEED_BONUS_DEFAULT_CAP 2.0f\n', out)
        self.assertIn('MOVEMENT_SPEED_BONUS_MONK_CAP    3.0f\n', out)

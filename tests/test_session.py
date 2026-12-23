"""Tests for session.py (no game, server or client needed).

    python3 -m unittest discover tests
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import director as d  # noqa: E402
import session  # noqa: E402


class Session(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.t, True)
        patch = mock.patch.object(session, 'CACHE', self.t)
        patch.start()
        self.addCleanup(patch.stop)

    def state(self, slot=1, **more):
        s = {'pid': os.getpid(), 'started': session.started_at(os.getpid()), 'slot': slot, 'status': 'in',
             'out': self.t, 'log': os.path.join(self.t, 'server.log'), 'size': '1280x720', 'scale': 1.0,
             'module': 'm', 'display': ':1', 'db': os.path.join(self.t, 'steps.sqlite3'), **more}
        session.write_state(os.path.join(self.t, f'client-{slot}.json'), s)
        open(s['log'], 'a').close()
        return s

    def dies(self, *a, **k):
        with self.assertRaises(SystemExit) as e:
            session.find_session(*a, **k)
        return e.exception.code

    def test_find_session(self):
        self.assertIn('client start', self.dies())
        self.state()
        self.assertEqual(session.find_session()['slot'], 1)
        self.state(slot=2)
        self.assertIn('--slot 1 or 2', self.dies())
        self.assertEqual(session.find_session(2)['slot'], 2)

    def test_an_ended_or_killed_session_says_why(self):
        self.state(ended='the game client froze')
        self.assertIn('froze', self.dies())
        self.state(started=1)       # its PID is another process's now
        self.assertIn('was killed', self.dies())

    def test_run_step_gives_what_was_logged_between(self):
        s = self.state()
        session.make_steps(s['db'])
        with open(s['log'], 'a') as f:
            f.write('before\n')

        def server():
            for _ in range(100):
                time.sleep(0.05)
                with d.sqlite3.connect(s['db']) as db:
                    row = db.execute('SELECT n, code FROM steps').fetchone()
                db.close()
                if row:
                    break
            with open(s['log'], 'a') as f:
                f.write(f'other\nDIRECTOR: STEP {row[0]}\nhello\nDIRECTOR: DONE {row[0]}\n')
        thread = threading.Thread(target=server)
        thread.start()
        self.assertEqual(session.run_step(s, 'PrintString("hello");', 10), (['hello'], ''))
        thread.join()

    def test_get_in_starts_again_for_the_vault_and_after_no_join(self):
        def tried(joins, vault=None):
            starts = []
            slog = mock.Mock(last='x')
            slog.wait_for = lambda pattern, limit, fatal=True: joins.pop(0) if 'Joined' in pattern else 'in'
            with mock.patch.object(session.time, 'sleep'), mock.patch.object(session.subprocess, 'run'), \
                    mock.patch.object(d, 'log'):
                session.get_in(session.gui.Screen(1), slog, lambda: starts.append(1) or slog, vault)
            return len(starts)
        self.assertEqual(tried(['Joined']), 0)
        self.assertEqual(tried([None, 'Joined']), 1)
        self.assertEqual(tried(['Joined', 'Joined'], vault=lambda joined: True), 1)
        with self.assertRaises(SystemExit):
            tried([None, None])

    def test_step_code(self):
        self.assertIn('void main()', session.step_code('int i;'))
        whole = '#include "x"\nvoid main() { }'
        self.assertEqual(session.step_code(whole), whole)

    def test_events_once_each(self):
        s = self.state()
        event = {'window': 'w', 'type': 'click', 'element': 'ok', 'index': -1}
        with open(s['log'], 'a') as f:
            f.write(f'[x] DIRECTOR: NUI {json.dumps(event)}\n[x] DIRECTOR: NUI {{"half')
        self.assertEqual(session.new_events(s), [event])
        self.assertEqual(session.new_events(s), [])
        with open(s['log'], 'a') as f:      # the half line's end
            f.write('": 1}\n')
        self.assertEqual(session.new_events(s, wait=1), [{'half': 1}])
        self.assertEqual(len(session.new_events(s, everything=True)), 2)

    def test_point_off_the_screen(self):
        self.assertEqual(session.point(self.state(), 10.4, 20.6), (10, 21))
        with self.assertRaises(SystemExit):
            session.point(self.state(), 1280, 5)

    def test_parse_settings(self):
        self.assertEqual(session.parse_settings(['a.b/c-d=1.5']), {('a.b', 'c-d'): '1.5'})
        with self.assertRaises(SystemExit):
            session.parse_settings(['nope'])


if __name__ == '__main__':
    unittest.main()

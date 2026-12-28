"""Tests for The Kennel (stdlib unittest; `python3 -m unittest discover tests` or pytest).

Unit tests always run. The server tests start kennel.py on a free port in a
temporary directory (a copy of the three modules and its own data.json, so the
real data.json is never touched) and listen for its syslog events on a local UDP
socket. The sign-in tests need the family database and only run when
KENNEL_TEST_DATABASE_URL is set, e.g.

    KENNEL_TEST_DATABASE_URL=postgresql://app:app@localhost:5432/family \
        python3 -m unittest discover tests -v

with users alice/alice-pw (app admin), bob/bob-pw (app user), ro/ro-pw
(read-only app user) and nope/nope-pw (no access) in schema `shared`
(KENNEL_TEST_AUTH_SCHEMA). Those tests only add and remove app_sessions rows
(and Kennel puts itself in app_registry).

The tests of 321Theater's answer (AccessTest) also need a 321Theater 3.110+
schema, Kennel's role with the grants on app_registry and app_access_check, and
KENNEL_TEST_ADMIN_DATABASE_URL: a role that may write users and app_access.
Use a throw-away database: they add and delete users.
"""
import http.client
import json
import os
import pathlib
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import urlencode

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import kennel  # noqa: E402

TEST_DB = os.environ.get('KENNEL_TEST_DATABASE_URL', '')
TEST_ADMIN_DB = os.environ.get('KENNEL_TEST_ADMIN_DATABASE_URL', '')
TEST_SCHEMA = os.environ.get('KENNEL_TEST_AUTH_SCHEMA', 'shared')

TOOLS = [
    {"name": "Open Gate", "url": "http://10.9.9.1:1111", "desc": "Visible to everyone.", "section": "Public Run",
     "public": True},
    {"name": "Secret Kennel", "url": "http://10.9.9.2:2222", "desc": "Staff only.", "section": "Staff Run",
     "public": False},
    {"name": "Old Entry", "url": "http://10.9.9.3:3333", "desc": "No public flag at all.", "section": "Staff Run"},
]
PRIVATE_MARKERS = ('Secret Kennel', '10.9.9.2', 'Old Entry', '10.9.9.3', 'Staff Run', 'Staff only')


def free_port(kind=socket.SOCK_STREAM):
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


# ═══════════════════════════════════════════════════════════════
#  Unit tests
# ═══════════════════════════════════════════════════════════════

class PasswordHashTest(unittest.TestCase):
    def test_matches_werkzeug(self):
        try:
            from werkzeug.security import generate_password_hash
        except ImportError:
            self.skipTest('werkzeug not installed')
        for method in ('scrypt', 'scrypt:16384:8:1', 'pbkdf2', 'pbkdf2:sha256:1000', 'pbkdf2:sha512:2000'):
            for pw in ('alice-pw', '', 'päss wörd ✓', 'x' * 200):
                hashed = generate_password_hash(pw, method=method)
                self.assertTrue(kennel.check_password_hash(hashed, pw), (method, pw))
                self.assertFalse(kennel.check_password_hash(hashed, pw + 'x'), (method, pw))

    def test_rejects_garbage(self):
        for bad in ('', 'plain', 'md5$salt$abc', 'scrypt:1:2$salt$00', 'pbkdf2:nohash:10$s$00',
                    'scrypt:16384:8:1$salt$zz', None, 'pbkdf2:sha256:1000$salt$ünïcode'):
            self.assertFalse(kennel.check_password_hash(bad, 'pw'), bad)
        self.assertFalse(kennel.check_password_hash(kennel.DUMMY_HASH, 'pw'))

    def test_pbkdf2_known_vector(self):
        import hashlib
        expected = hashlib.pbkdf2_hmac('sha256', b'pw', b'salt', 1000).hex()
        self.assertTrue(kennel.check_password_hash(f'pbkdf2:sha256:1000$salt${expected}', 'pw'))


class EnvFileTest(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp())
        self.path = self.dir / '.env'

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_created_with_every_key_mode_600_and_idempotent(self):
        kennel.ensure_env_file(self.path)
        text = self.path.read_text()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        values = kennel.read_env_file(self.path)
        self.assertEqual(values['AUTH_DB_SCHEMA'], 'shared')
        self.assertEqual(values['DATABASE_URL'], '')
        self.assertEqual(values['SYSLOG_HOST'], '')
        self.assertEqual(values['SYSLOG_PORT'], '514')
        self.assertEqual(values['APP_ACCESS_ENFORCE'], '0')     # an update never switches the rule
        self.assertEqual(values['APP_URL'], '')
        self.assertNotIn('SESSION_COOKIE_SECURE', values)       # written commented out
        self.assertIn('# SESSION_COOKIE_DOMAIN=', text)
        kennel.ensure_env_file(self.path)
        self.assertEqual(self.path.read_text(), text)

    def test_only_appends_missing_keys(self):
        self.path.write_text('DATABASE_URL="postgresql://u:p@h/db"\n#SYSLOG_HOST=10.0.0.1\nexport AUTH_DB_SCHEMA=\'fam\'')
        os.chmod(self.path, 0o644)
        kennel.ensure_env_file(self.path)
        text = self.path.read_text()
        self.assertTrue(text.startswith('DATABASE_URL="postgresql://u:p@h/db"\n#SYSLOG_HOST=10.0.0.1\n'
                                        'export AUTH_DB_SCHEMA=\'fam\'\n'))
        values = kennel.read_env_file(self.path)
        self.assertEqual(values['DATABASE_URL'], 'postgresql://u:p@h/db')
        self.assertEqual(values['AUTH_DB_SCHEMA'], 'fam')
        self.assertNotIn('SYSLOG_HOST', values)                  # left commented, as the operator chose
        self.assertEqual(values['SYSLOG_PORT'], '514')
        self.assertEqual(text.count('DATABASE_URL='), 1)        # already set: not appended again
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)


class HelpersTest(unittest.TestCase):
    def test_public_tools(self):
        self.assertEqual([t['name'] for t in kennel.public_tools(TOOLS + [{"public": "true"}, "junk"])],
                         ['Open Gate'])

    def test_safe_next(self):
        for good in ('/', '/kennel-admin', '/kennel-admin?x=1'):
            self.assertEqual(kennel.safe_next(good), good)
        for bad in ('', '//evil.com', '/\\evil.com', 'http://evil.com', '/a\r\nSet-Cookie: x=1', '/a b', None):
            self.assertEqual(kennel.safe_next(bad), '/')

    def test_event_format_and_frame(self):
        msg = kennel.format_event('login_failed', {'user': 'a b"c', 'ip': '10.0.0.1', 'skip': None, 'n': 3})
        self.assertEqual(msg, 'event=login_failed user="a b\\"c" ip=10.0.0.1 n=3')
        frame = kennel.syslog_frame('login_failed', msg + '\nforged', 'warning').decode()
        self.assertRegex(frame, r'^<132>1 \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z \S+ kennel \d+ login_failed - ')
        self.assertNotIn('\n', frame)


# ═══════════════════════════════════════════════════════════════
#  Server tests
# ═══════════════════════════════════════════════════════════════

class Server:
    """kennel.py running in its own temp directory, with a UDP syslog listener."""

    def __init__(self, auth_schema='', database_url='', extra_env=None, args=('kennel.py',)):
        self.dir = pathlib.Path(tempfile.mkdtemp())
        for module in ('kennel.py', 'app_access.py', 'theater_access.py'):
            shutil.copy(ROOT / module, self.dir / module)
        (self.dir / 'data.json').write_text(json.dumps({'tools': TOOLS}))
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(('127.0.0.1', 0))
        self.udp.settimeout(0.2)
        self.port = free_port()
        env = dict(os.environ, KENNEL_PORT=str(self.port), KENNEL_HOST='127.0.0.1',
                   AUTH_DB_SCHEMA=auth_schema, DATABASE_URL=database_url,
                   SYSLOG_HOST='127.0.0.1', SYSLOG_PORT=str(self.udp.getsockname()[1]), **(extra_env or {}))
        self.proc = subprocess.Popen([sys.executable, '-u', *args], cwd=self.dir, env=env,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.events = []
        deadline = time.time() + 15
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError('kennel.py exited:\n' + self.proc.stdout.read())
            try:
                socket.create_connection(('127.0.0.1', self.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)
        else:
            raise RuntimeError('kennel.py did not start')

    def request(self, method, path, body=None, headers=None, cookie=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        hdrs = dict(headers or {})
        if cookie:
            hdrs['Cookie'] = f'session={cookie}'
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        result = (resp.status, resp, data.decode('utf-8', 'replace'))
        conn.close()
        assert resp.getheader('Content-Length') == str(len(data)), (method, path)
        return result

    def get(self, path, cookie=None, headers=None):
        return self.request('GET', path, headers=headers, cookie=cookie)

    def login(self, username, password, next_url='/', cookie=None, headers=None):
        hdrs = {'Content-Type': 'application/x-www-form-urlencoded', 'Origin': f'http://127.0.0.1:{self.port}'}
        hdrs.update(headers or {})
        body = urlencode({'username': username, 'password': password, 'next': next_url})
        return self.request('POST', '/login', body=body, headers=hdrs, cookie=cookie)

    def save(self, tools, cookie=None, origin=True, headers=None):
        hdrs = {'Content-Type': 'application/json'}
        if origin is True:
            hdrs['Origin'] = f'http://127.0.0.1:{self.port}'
        elif origin:
            hdrs['Origin'] = origin
        hdrs.update(headers or {})
        return self.request('POST', '/api/save', body=json.dumps({'tools': tools}), headers=hdrs, cookie=cookie)

    def collect_events(self, wait=0.5):
        deadline = time.time() + wait
        while time.time() < deadline:
            try:
                self.events.append(self.udp.recv(4096).decode())
            except socket.timeout:
                pass
        return self.events

    def event(self, name, *must_contain, wait=2.0):
        deadline = time.time() + wait
        while True:
            for e in self.events:
                if ' kennel ' in e and f' {name} - event={name}' in e and all(m in e for m in must_contain):
                    return e
            if time.time() > deadline:
                raise AssertionError(f'no {name} event with {must_contain}; got {self.events}')
            self.collect_events(0.2)

    def stop(self):
        self.proc.terminate()
        try:
            out = self.proc.communicate(timeout=10)[0]
        except subprocess.TimeoutExpired:
            self.proc.kill()
            out = self.proc.communicate()[0]
        self.collect_events(0.3)
        self.udp.close()
        self.tools_after = json.loads((self.dir / 'data.json').read_text())['tools']
        shutil.rmtree(self.dir)
        return out


def session_cookie(resp):
    for header in resp.headers.get_all('Set-Cookie') or []:
        if header.startswith('session='):
            return header
    return None


def sid_of(set_cookie):
    return set_cookie.split(';', 1)[0].split('=', 1)[1]


class AuthOffTest(unittest.TestCase):
    """AUTH_DB_SCHEMA empty: The Kennel behaves as before 1.2.0 (plus syslog)."""

    @classmethod
    def setUpClass(cls):
        cls.srv = Server()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def test_everything_visible_and_editable_without_sign_in(self):
        srv = self.srv
        status, resp, body = srv.get('/')
        self.assertEqual(status, 200)
        for marker in PRIVATE_MARKERS + ('Open Gate', kennel.STREAM_URL):
            self.assertIn(marker, body)
        self.assertNotIn('user-bar"', body)
        self.assertIsNone(resp.getheader('Set-Cookie'))
        self.assertEqual(srv.get('/kennel-admin')[0], 200)
        self.assertEqual(srv.get('/login')[0], 404)
        self.assertEqual(srv.get('/nope')[0], 404)
        status, _, body = srv.save(TOOLS[:2], origin=False)
        self.assertEqual((status, body), (200, '{"ok":true}'))
        self.assertNotIn('Old Entry', srv.get('/')[2])
        srv.event('admin_save', 'tools=2', 'public=1')

    def test_syslog_startup(self):
        e = self.srv.event('startup', f'version={kennel.VERSION}', 'signin=off')
        self.assertRegex(e, r'^<134>1 ')


class SyslogShutdownTest(unittest.TestCase):
    def test_shutdown_event_sent(self):
        srv = Server()
        srv.event('startup')
        srv.stop()
        srv.event('shutdown', f'version={kennel.VERSION}', wait=0)


class DatabaseDownTest(unittest.TestCase):
    """Sign-in configured but the database can't be reached: fail closed."""
    enforce, severity = '0', '132'                             # local0 warning

    @classmethod
    def setUpClass(cls):
        try:
            import psycopg2  # noqa: F401
        except ImportError:
            raise unittest.SkipTest('psycopg2 not installed')
        cls.srv = Server('shared', f'postgresql://app:app@127.0.0.1:{free_port()}/family',
                         {'APP_ACCESS_ENFORCE': cls.enforce})

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def test_fails_closed(self):
        srv = self.srv
        cookie = secrets.token_urlsafe(32)
        status, _, body = srv.get('/', cookie=cookie)          # public view still works
        self.assertEqual(status, 200)
        self.assertIn('Open Gate', body)
        self.assertIn('database cannot be reached', body)
        for marker in PRIVATE_MARKERS:
            self.assertNotIn(marker, body)
        self.assertEqual(srv.get('/kennel-admin', cookie=cookie)[0], 503)
        self.assertEqual(srv.save(TOOLS, cookie=cookie)[0], 503)
        self.assertEqual(srv.login('alice', 'alice-pw')[0], 503)
        srv.event('signin_unavailable', 'reason=database')
        self.assertTrue(srv.event('access_not_registered', '3.110.0', 'app_registry').startswith(f'<{self.severity}>'))


class DatabaseDownEnforceTest(DatabaseDownTest):
    enforce, severity = '1', '131'                             # local0 error


@unittest.skipUnless(TEST_DB, 'set KENNEL_TEST_DATABASE_URL to run the sign-in tests')
class SignInTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg2
        cls.db = psycopg2.connect(TEST_DB, connect_timeout=5)
        cls.db.autocommit = True
        cls.srv = Server(TEST_SCHEMA, TEST_DB)
        cls.sids = []

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()
        with cls.db.cursor() as cur:
            cur.execute(f'DELETE FROM "{TEST_SCHEMA}".app_sessions WHERE sid = ANY(%s)', (cls.sids,))
        cls.db.close()

    def row(self, sid):
        with self.db.cursor() as cur:
            cur.execute(f'SELECT user_id, data, expires_at FROM "{TEST_SCHEMA}".app_sessions WHERE sid = %s',
                        (sid,))
            r = cur.fetchone()
        return (r[0], json.loads(r[1]), r[2]) if r else None

    def make_row(self, user_id, data, expires_in_s=3600):
        sid = secrets.token_urlsafe(32)
        self.sids.append(sid)
        with self.db.cursor() as cur:
            cur.execute(f"""INSERT INTO "{TEST_SCHEMA}".app_sessions (sid, user_id, data, expires_at)
                            VALUES (%s, %s, %s, (now() AT TIME ZONE 'utc') + %s * interval '1 second')""",
                        (sid, user_id, json.dumps(data), expires_in_s))
        return sid

    def sign_in(self, username):
        status, resp, _ = self.srv.login(username, f'{username}-pw')
        self.assertEqual(status, 302, username)
        sid = sid_of(session_cookie(resp))
        self.sids.append(sid)
        return sid

    # ── signed out ──────────────────────────────────────────────
    def test_signed_out_sees_public_tools_only(self):
        status, resp, body = self.srv.get('/')
        self.assertEqual(status, 200)
        self.assertIn('Open Gate', body)
        self.assertIn('Public Run', body)
        self.assertIn('href="/login">Sign in<', body)
        self.assertNotIn('/kennel-admin', body)
        for marker in PRIVATE_MARKERS + (kennel.STREAM_URL,):   # nor the player (not marked public)
            self.assertNotIn(marker, body)
        self.assertIn('const showPlayer = false', body)
        self.assertIsNone(resp.getheader('Set-Cookie'))       # no session row for anonymous visitors
        self.assertEqual(resp.getheader('Cache-Control'), 'no-store')

    def test_signed_out_admin_and_api(self):
        status, resp, _ = self.srv.get('/kennel-admin')
        self.assertEqual((status, resp.getheader('Location')), (302, '/login?next=%2Fkennel-admin'))
        status, _, body = self.srv.save(TOOLS)
        self.assertEqual((status, json.loads(body)), (401, {'error': 'sign in required'}))
        status, _, body = self.srv.get('/login?next=/kennel-admin')
        self.assertEqual(status, 200)
        self.assertIn('Same account as 321Theater and the other apps.', body)
        self.assertIn('name="next" value="/kennel-admin"', body)

    def test_unknown_sid_is_not_adopted(self):
        sid = secrets.token_urlsafe(32)
        status, resp, body = self.srv.get('/', cookie=sid)
        self.assertEqual(status, 200)
        self.assertNotIn('Secret Kennel', body)
        self.assertIsNone(self.row(sid))
        status, resp, _ = self.srv.login('bob', 'bob-pw', cookie=sid)
        new = sid_of(session_cookie(resp))
        self.sids.append(new)
        self.assertNotEqual(new, sid)
        self.assertIsNone(self.row(sid))

    # ── login ───────────────────────────────────────────────────
    def test_login_sets_shared_session(self):
        status, resp, _ = self.srv.login('alice', 'alice-pw', next_url='/kennel-admin')
        self.assertEqual((status, resp.getheader('Location')), (302, '/kennel-admin'))
        cookie = session_cookie(resp)
        self.assertRegex(cookie, r'^session=[A-Za-z0-9_-]{43}; Expires=[^;]+ GMT; Path=/; HttpOnly; SameSite=Lax$')
        sid = sid_of(cookie)
        self.sids.append(sid)
        user_id, data, expires = self.row(sid)
        self.assertEqual(user_id, 1)
        for key, value in (('user_id', 1), ('username', 'alice'), ('display_name', 'Alice Admin'),
                           ('role', 'admin'), ('user_role', 'admin'), ('is_app_admin', True),
                           ('is_app_user', True), ('is_readonly', False)):
            self.assertEqual(data[key], value, key)
        self.assertIsInstance(data['_role_checked_at'], float)
        self.assertEqual(data['kennel']['uid'], 1)
        self.assertTrue(data['kennel']['admin'])
        utc_now = self.db.cursor()
        utc_now.execute("SELECT (now() AT TIME ZONE 'utc')")
        hours = (expires - utc_now.fetchone()[0]).total_seconds() / 3600
        self.assertTrue(11.9 < hours <= 12.01, hours)          # naive UTC, 12 h
        self.srv.event('login_ok', 'user=alice')
        status, resp, _ = self.srv.get('/login', cookie=sid)    # already signed in
        self.assertEqual((status, resp.getheader('Location')), (302, '/'))

    def test_bad_password_and_unknown_user(self):
        for user, pw in (('alice', 'wrong-pw'), ('ghost', 'whatever-pw')):
            status, resp, body = self.srv.login(user, pw)
            self.assertEqual(status, 401)
            self.assertIn('Invalid username or password.', body)
            self.assertIsNone(session_cookie(resp))
            e = self.srv.event('login_failed', f'user={user}', 'ip=127.0.0.1')
            self.assertNotIn(pw, e)
        self.assertNotIn('wrong-pw', ''.join(self.srv.collect_events(0.1)))

    def test_no_access_user(self):
        status, resp, body = self.srv.login('nope', 'nope-pw')
        self.assertEqual(status, 403)
        self.assertIn('does not have access to The Kennel', body)
        self.assertIsNone(session_cookie(resp))
        self.srv.event('login_refused', 'user=nope', 'reason=no_access')
        # signed in through a sister app: public view + note, admin refused
        sid = self.make_row(4, {'user_id': 4, 'username': 'nope'})
        status, _, body = self.srv.get('/', cookie=sid)
        self.assertEqual(status, 200)
        self.assertIn('does not have access to The Kennel', body)
        self.assertIn('Open Gate', body)
        for marker in PRIVATE_MARKERS:
            self.assertNotIn(marker, body)
        self.assertEqual(self.srv.get('/kennel-admin', cookie=sid)[0], 403)
        self.assertEqual(self.srv.save(TOOLS, cookie=sid)[0], 403)
        self.assertIsNotNone(self.row(sid))                     # still signed in to the other apps
        self.srv.event('request_refused', 'reason=no_access', 'user=nope')

    def test_login_redirect_and_csrf(self):
        status, resp, _ = self.srv.login('bob', 'bob-pw', next_url='//evil.example/x')
        self.assertEqual(resp.getheader('Location'), '/')
        self.sids.append(sid_of(session_cookie(resp)))
        status, resp, _ = self.srv.login('bob', 'bob-pw', headers={'Origin': 'http://evil.example'})
        self.assertEqual(status, 403)
        self.assertIsNone(session_cookie(resp))
        self.srv.event('request_refused', 'reason=cross_origin', 'path=/login')

    # ── permissions ─────────────────────────────────────────────
    def test_bob_sees_everything_but_not_admin(self):
        sid = self.sign_in('bob')
        status, _, body = self.srv.get('/', cookie=sid)
        self.assertEqual(status, 200)
        for marker in PRIVATE_MARKERS + ('Open Gate', kennel.STREAM_URL, 'Bob User', '/logout'):
            self.assertIn(marker, body)
        self.assertNotIn('href="/kennel-admin"', body)          # no Admin button
        self.assertEqual(self.srv.get('/kennel-admin', cookie=sid)[0], 403)
        self.assertEqual(self.srv.save(TOOLS, cookie=sid)[0], 403)
        self.srv.event('request_refused', 'reason=admin_only', 'user=bob')

    def test_readonly_cannot_save(self):
        sid = self.sign_in('ro')
        self.assertIn('Secret Kennel', self.srv.get('/', cookie=sid)[2])
        status, _, body = self.srv.save(TOOLS, cookie=sid)
        self.assertEqual(status, 403)
        self.assertIn('error', json.loads(body))

    def test_alice_admin_and_save(self):
        sid = self.sign_in('alice')
        status, _, body = self.srv.get('/', cookie=sid)
        self.assertIn('href="/kennel-admin">Admin<', body)
        status, _, body = self.srv.get('/kennel-admin', cookie=sid)
        self.assertEqual(status, 200)
        self.assertIn('Alice Admin', body)
        self.assertIn('public-input', body)
        # cross-site and header-less POSTs are refused
        self.assertEqual(self.srv.save(TOOLS, cookie=sid, origin='http://evil.example')[0], 403)
        self.srv.event('request_refused', 'reason=cross_origin', 'user=alice')
        self.assertEqual(self.srv.save(TOOLS, cookie=sid, origin=False)[0], 403)
        status, _, _ = self.srv.save(TOOLS, cookie=sid, origin=False, headers={'X-Requested-With': 'Kennel'})
        self.assertEqual(status, 200)
        # make "Old Entry" public: signed-out visitors now see it, but still not the secret one
        tools = [dict(t) for t in TOOLS]
        tools[2]['public'] = True
        status, _, body = self.srv.save(tools, cookie=sid)
        self.assertEqual((status, body), (200, '{"ok":true}'))
        self.srv.event('admin_save', 'user=alice', 'tools=3', 'public=2')
        anon = self.srv.get('/')[2]
        self.assertIn('Old Entry', anon)
        self.assertNotIn('Secret Kennel', anon)
        self.assertEqual(self.srv.save(TOOLS, cookie=sid)[0], 200)   # put it back

    # ── shared sessions ─────────────────────────────────────────
    def test_cross_app_session_is_adopted_and_logout_deletes_it(self):
        sid = self.make_row(2, {'user_id': 2, 'username': 'bob', 'role': 'user', 'is_app_admin': True,
                                'other_app': {'keep': 'me'}})
        status, resp, body = self.srv.get('/', cookie=sid)
        self.assertEqual(status, 200)
        self.assertIn('Secret Kennel', body)
        self.assertIn('Bob User', body)
        self.assertNotIn('href="/kennel-admin"', body)        # the sister app's is_app_admin isn't trusted
        self.assertEqual(sid_of(session_cookie(resp)), sid)    # verdict saved: same sid, slid expiry
        _, data, _ = self.row(sid)
        self.assertEqual(data['other_app'], {'keep': 'me'})
        self.assertEqual(data['kennel']['uid'], 2)
        self.assertFalse(data['kennel']['admin'])
        status, resp, _ = self.srv.get('/', cookie=sid)        # verdict cached: nothing to save
        self.assertIsNone(session_cookie(resp))
        status, resp, _ = self.srv.get('/logout', cookie=sid)
        self.assertEqual((status, resp.getheader('Location')), (302, '/login'))
        self.assertIn('Max-Age=0', session_cookie(resp))
        self.assertIsNone(self.row(sid))
        self.srv.event('logout', 'user=bob')
        self.assertNotIn('Secret Kennel', self.srv.get('/', cookie=sid)[2])

    def test_expired_row_is_deleted(self):
        sid = self.make_row(2, {'user_id': 2, 'username': 'bob'}, expires_in_s=-60)
        status, _, body = self.srv.get('/', cookie=sid)
        self.assertNotIn('Secret Kennel', body)
        self.assertIsNone(self.row(sid))

    def test_rate_limit(self):
        srv = Server(TEST_SCHEMA, TEST_DB)
        try:
            statuses = [srv.login('ghost', 'x')[0] for _ in range(kennel.LOGIN_LIMIT + 1)]
            self.assertEqual(statuses[:-1], [401] * kennel.LOGIN_LIMIT)
            self.assertEqual(statuses[-1], 429)
            self.assertEqual(srv.login('alice', 'alice-pw')[0], 429)
            srv.event('rate_limited', 'ip=127.0.0.1')
        finally:
            srv.stop()

    def test_missing_schema_answers_503(self):
        srv = Server('no_such_schema', TEST_DB)
        try:
            status, _, body = srv.login('alice', 'alice-pw')
            self.assertEqual(status, 503)
            self.assertIn('Sign-in is not available', body)
            srv.event('signin_unavailable', 'reason=grants', 'no_such_schema')
        finally:
            srv.stop()


# kennel.py with answers kept for 0.3 s instead of 30, and "the access check gets no answer"
# while a file `down` exists in its directory (the sessions stay readable).
FAST = """
import os, kennel
configure = kennel.configure
def fast():
    configure()
    access = kennel.access_gate.access
    access._ttl, connect = 0.3, access._connect
    def maybe():
        if os.path.exists('down'):
            raise OSError('down')
        return connect()
    access._connect = maybe
kennel.configure = fast
kennel.main()
"""


@unittest.skipUnless(TEST_DB and TEST_ADMIN_DB, 'set KENNEL_TEST_DATABASE_URL and '
                     'KENNEL_TEST_ADMIN_DATABASE_URL to run the 321Theater access tests')
class AccessTest(unittest.TestCase):
    """APP_ACCESS_ENFORCE=1: 321Theater's answer decides; 0: it is only logged."""

    @classmethod
    def setUpClass(cls):
        import psycopg2
        cls.db = psycopg2.connect(TEST_ADMIN_DB, connect_timeout=5)
        cls.db.autocommit = True
        cls.srv = Server(TEST_SCHEMA, TEST_DB, {'APP_ACCESS_ENFORCE': '1', 'APP_URL': 'http://kennel.example.org'},
                         args=('-c', FAST))
        cls.observe = Server(TEST_SCHEMA, TEST_DB, {'APP_ACCESS_ENFORCE': '0'})

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()
        cls.observe.stop()
        cls.db.close()

    def setUp(self):
        self.uids = []

    def tearDown(self):
        self.sql(f'DELETE FROM "{TEST_SCHEMA}".app_sessions WHERE user_id = ANY(%s)', self.uids)
        self.sql(f'DELETE FROM "{TEST_SCHEMA}".app_access WHERE user_id = ANY(%s)', self.uids)
        self.sql(f'DELETE FROM "{TEST_SCHEMA}".users WHERE id = ANY(%s)', self.uids)

    def sql(self, query, *args):
        with self.db.cursor() as cur:
            cur.execute(query, args)
            return cur.fetchone() if cur.description else None

    def user(self, access=True, **flags):
        """A new user (name = password); returns (id, name)."""
        import hashlib
        name = 'acc_' + secrets.token_hex(4)
        hashed = 'pbkdf2:sha256:1000$salt$' + hashlib.pbkdf2_hmac('sha256', name.encode(), b'salt', 1000).hex()
        cols = {'username': name, 'password_hash': hashed, 'display_name': name, 'role': 'user', **flags}
        uid = self.sql(f'INSERT INTO "{TEST_SCHEMA}".users ({", ".join(cols)}) '
                       f'VALUES ({", ".join(["%s"] * len(cols))}) RETURNING id', *cols.values())[0]
        self.uids.append(uid)
        if access:
            self.select(uid)
        return uid, name

    def select(self, uid):
        self.sql(f'INSERT INTO "{TEST_SCHEMA}".app_access (app_key, user_id) VALUES (%s, %s)', kennel.APP_KEY, uid)

    def set(self, uid, **cols):
        self.sql(f'UPDATE "{TEST_SCHEMA}".users SET {", ".join(c + " = %s" for c in cols)} WHERE id = %s',
                 *cols.values(), uid)

    def session(self, uid, name, **data):
        """A session row made by a sister app."""
        sid = secrets.token_urlsafe(32)
        self.sql(f"""INSERT INTO "{TEST_SCHEMA}".app_sessions (sid, user_id, data, expires_at)
                     VALUES (%s, %s, %s, (now() AT TIME ZONE 'utc') + interval '1 hour')""",
                 sid, uid, json.dumps({'user_id': uid, 'username': name, **data}))
        return sid

    def session_data(self, sid):
        row = self.sql(f'SELECT data FROM "{TEST_SCHEMA}".app_sessions WHERE sid = %s', sid)
        return row and json.loads(row[0])

    def assert_in(self, sid, admin=False, srv=None):
        srv = srv or self.srv
        status, _, body = srv.get('/', cookie=sid)
        self.assertEqual(status, 200)
        self.assertIn('Secret Kennel', body)
        self.assertEqual('href="/kennel-admin"' in body, admin)
        self.assertEqual(srv.get('/kennel-admin', cookie=sid)[0], 200 if admin else 403)
        self.assertEqual(srv.save(TOOLS, cookie=sid)[0], 200 if admin else 403)

    def assert_refused(self, sid, note='does not have access to The Kennel'):
        status, resp, body = self.srv.get('/', cookie=sid)
        self.assertEqual(status, 200)                           # the public tools, with a note
        self.assertIn('Open Gate', body)
        self.assertIn(note, body)
        for marker in PRIVATE_MARKERS + (kennel.STREAM_URL, 'href="/kennel-admin"'):
            self.assertNotIn(marker, body)
        status, resp, body = self.srv.get('/kennel-admin', cookie=sid)
        self.assertEqual((status, resp.getheader('Location')), (403, None))
        self.assertIn(note, body)
        self.assertEqual(self.srv.save(TOOLS, cookie=sid)[0], 403)
        self.assertEqual(self.srv.get('/login', cookie=sid)[0], 200)     # no redirect loop
        self.assertIsNotNone(self.session_data(sid))            # still signed in to the other apps

    def test_registered(self):
        row = self.sql(f'SELECT name, description, version FROM "{TEST_SCHEMA}".app_registry WHERE app_key = %s',
                       'the-kennel')
        self.assertEqual(row, ('The Kennel', kennel.APP_DESCRIPTION, kennel.VERSION))
        self.srv.event('access_mode', 'mode=enforce')
        self.observe.event('access_mode', 'mode=observe')

    def test_who_gets_in(self):
        for flags, access, admin in (({'is_app_user': 1}, True, False), ({'is_app_admin': 1}, True, True),
                                     ({'is_app_user': 1, 'role': 'admin'}, True, False),
                                     ({'is_app_user': 1}, False, None), ({'is_app_admin': 1}, False, None),
                                     ({}, True, None), ({'role': 'admin'}, True, None),
                                     ({'is_app_user': 1, 'is_locked': 1}, True, None),
                                     ({'is_app_user': 1, 'is_pending': 1}, True, None)):
            with self.subTest(flags=flags, access=access):
                uid, name = self.user(access, **flags)
                status, resp, body = self.srv.login(name, name)
                sister = self.session(uid, name)
                if admin is None:
                    self.assertEqual(status, 403)
                    self.assertIsNone(session_cookie(resp))
                    self.assertIn('does not have access to The Kennel', body)
                    self.assert_refused(sister)
                    self.srv.event('access_refused', f'user={name}', f'uid={uid}')
                    self.srv.event('login_refused', f'user={name}', 'reason=no_access')
                else:
                    self.assertEqual(status, 302)
                    self.assert_in(sid_of(session_cookie(resp)), admin)
                    self.assert_in(sister, admin)

    def test_wrong_password_says_nothing_about_access(self):
        _, name = self.user(False, is_app_user=1)
        status, _, body = self.srv.login(name, 'wrong')
        self.assertEqual(status, 401)
        self.assertNotIn('does not have access', body)

    def test_old_verdict_in_the_session_does_not_count(self):
        now = time.time()
        uid, name = self.user(is_app_user=1)
        self.assert_in(self.session(uid, name, kennel={'uid': uid, 'at': now, 'deny': 'old', 'name': name,
                                                       'operate': True, 'admin': True}))
        uid, name = self.user(False, is_app_user=1)
        self.assert_refused(self.session(uid, name, is_app_admin=True, role='admin', kennel={
            'uid': uid, 'at': now, 'deny': None, 'name': name, 'operate': True, 'admin': True}))

    def test_changes_while_signed_in(self):
        uid, name = self.user(is_app_admin=1)
        sid = sid_of(session_cookie(self.srv.login(name, name)[1]))
        self.assert_in(sid, admin=True)
        self.sql(f'DELETE FROM "{TEST_SCHEMA}".app_access WHERE user_id = %s', uid)
        time.sleep(0.4)
        self.assert_refused(sid)
        self.srv.event('access_refused', f'user={name}', 'reason=no_access')
        self.select(uid)
        time.sleep(0.4)
        self.assert_in(sid, admin=True)
        self.set(uid, is_locked=1)
        time.sleep(0.4)
        self.assert_refused(sid)
        self.srv.event('access_refused', f'user={name}', 'reason=locked')
        self.assertNotIn('reason', json.dumps(self.session_data(sid)))   # the answer is not kept there

    def test_temporary_password(self):
        uid, name = self.user(is_app_user=1, must_change_password=1)
        status, _, body = self.srv.login(name, name)
        self.assertEqual(status, 403)
        self.assertIn('change your password in 321Theater', body)
        self.srv.event('login_refused', f'user={name}', 'reason=must_change_password')
        sid = self.session(uid, name)
        self.assert_refused(sid, 'change your password in 321Theater')
        self.set(uid, must_change_password=0)
        self.assert_in(sid)                                     # at once, although the old verdict said no

    def test_readonly_admin_cannot_save(self):
        uid, name = self.user(is_app_admin=1, is_readonly=1)
        sid = self.session(uid, name)
        self.assertEqual(self.srv.get('/kennel-admin', cookie=sid)[0], 200)
        self.assertEqual(self.srv.save(TOOLS, cookie=sid)[0], 403)
        self.srv.event('request_refused', 'reason=read_only', f'user={name}')

    def test_no_answer_lets_nobody_in(self):
        uid, name = self.user(is_app_admin=1)
        sid = self.session(uid, name)
        self.assert_in(sid, admin=True)
        (self.srv.dir / 'down').touch()
        try:
            time.sleep(0.4)
            status, _, body = self.srv.get('/', cookie=sid)
            self.assertEqual(status, 200)
            self.assertIn('database cannot be reached', body)
            for marker in PRIVATE_MARKERS + (kennel.STREAM_URL,):
                self.assertNotIn(marker, body)
            self.assertEqual(self.srv.get('/kennel-admin', cookie=sid)[0], 503)
            self.assertEqual(self.srv.save(TOOLS, cookie=sid)[0], 503)
            status, resp, _ = self.srv.login(name, name)
            self.assertEqual((status, session_cookie(resp)), (503, None))
            self.assertTrue(self.srv.event('access_unavailable').startswith('<131>'))
        finally:
            (self.srv.dir / 'down').unlink()
        self.assert_in(sid, admin=True)                         # still signed in afterwards

    def test_observe_keeps_the_old_rule_and_logs(self):
        uid, name = self.user(False, role='admin')
        status, resp, _ = self.observe.login(name, name)
        self.assertEqual(status, 302)
        self.assert_in(sid_of(session_cookie(resp)), admin=True, srv=self.observe)
        self.assertTrue(self.observe.event('access_would_refuse', f'user={name}', 'reason=not_app_user')
                        .startswith('<132>'))
        uid, name = self.user(is_app_user=1, role='admin')
        self.assert_in(self.session(uid, name), admin=True, srv=self.observe)
        self.observe.event('access_would_lose_admin', f'user={name}')
        uid, name = self.user()                                 # selected, but the old rule says no
        self.assertEqual(self.observe.login(name, name)[0], 403)


if __name__ == '__main__':
    unittest.main()

#!/usr/bin/env python3
"""
The Kennel — Python server (sign-in also needs app_access.py and theater_access.py next to it)
Run with:  sudo python3 kennel.py
(port 80 requires root on Linux/macOS; on Windows run as Administrator)
"""

VERSION = "1.3.0"

# ═══════════════════════════════════════════════════════════════
#  SERVER CONFIG
# ───────────────────────────────────────────────────────────────
PORT = 80
HOST = ""           # "" = all interfaces; "127.0.0.1" = localhost only
# Both can be overridden with KENNEL_PORT / KENNEL_HOST (environment or .env).
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
#  SIGN-IN CONFIG  (shared family sign-in, see README "Authentication")
# ───────────────────────────────────────────────────────────────
# These are read from the process environment first, then from the file
# `.env` next to kennel.py. Kennel creates that file on startup and appends
# any key it is missing (it never changes a value you set), so normally you
# only fill in DATABASE_URL there. The values below are only the fallbacks.
#
#   AUTH_DB_SCHEMA         schema holding `users` + `app_sessions` ("" = no sign-in)
#   DATABASE_URL           postgresql://user:pass@host:5432/db ("" = no sign-in yet)
#   SESSION_COOKIE_SECURE  1 = send the sign-in cookie over HTTPS only
#   SESSION_COOKIE_DOMAIN  e.g. .example.org to share sign-in with sibling hosts
#   APP_ACCESS_ENFORCE     1 = 321Theater decides who may use The Kennel, 0 = the old rule does
#   APP_URL                The Kennel's address, shown in 321Theater -> Connected Apps
AUTH_DB_SCHEMA        = ""
DATABASE_URL          = ""
SESSION_COOKIE_SECURE = False
SESSION_COOKIE_DOMAIN = ""
APP_ACCESS_ENFORCE    = "0"
APP_URL               = ""
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
#  STREAM PLAYER CONFIG
# ───────────────────────────────────────────────────────────────
STREAM_URL   = "http://10.201.2.102:5500/stream"
STREAM_NAME  = "DPC Radio"
SHOW_PLAYER  = True
PLAYER_PUBLIC = False   # with sign-in on: also show the player to signed-out visitors
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
#  TOOLS  — default data (seeds data.json on first run)
# ───────────────────────────────────────────────────────────────
TOOLS_DEFAULT = [
    {"name": "Uptime Kuma",           "url": "http://10.201.2.102:5400",                                                      "desc": "Production Network uptime monitor.",                            "section": "Monitoring"},
    {"name": "Uptime Kuma Dashboard", "url": "http://10.201.2.102:5400/status/dpcpn",                                          "desc": "Production Network uptime monitor dashboard.",                  "section": "Monitoring"},
    {"name": "FetchLog",              "url": "http://10.201.2.102:5200",                                                      "desc": "SysLog Server for Production Equipment",                        "section": "Monitoring"},
    {"name": "QSYS Status",           "url": "http://10.201.111.10/api-uci/v0/ucis/89b8c863-bbab-423d-9d85-72539864e4ab",     "desc": "WebUI for Qsys Status UCI",                                     "section": "Monitoring"},
    {"name": "WebRetriever",          "url": "http://10.1.248.193:7212",                                                      "desc": "Retrieves HTML & image content for display on the NDI network.", "section": "Media"},
    {"name": "Multiview 1",           "url": "http://10.1.248.191:8901",                                                      "desc": "Tractus Multiview for NDI.",                                    "section": "Media"},
    {"name": "Multiview 2",           "url": "http://10.1.248.192:8901",                                                      "desc": "Tractus Multiview for NDI.",                                    "section": "Media"},
    {"name": "Icecast",               "url": "http://10.201.2.102:5500/admin/",                                               "desc": "Radio Station Service",                                         "section": "Media"},
    {"name": "Bark Extractor",        "url": "http://10.201.2.102:5100",                                                      "desc": "Youtube audio downloader",                                      "section": "Media"},
    {"name": "Doggie Door",           "url": "http://10.201.2.101:5500",                                                      "desc": "Production WireGuard VPN.",                                     "section": "Network"},
    {"name": "LabVision",             "url": "http://10.201.2.102:5000",                                                      "desc": "ArtsVision API Manager",                                        "section": "Network"},
    {"name": "PawPad",                "url": "http://10.201.2.102:5300",                                                      "desc": "Basic task manager",                                            "section": "Management"},
    {"name": "Master Control",        "url": "http://10.201.111.10/api-uci/v0/ucis/88708d61-8956-4383-85a3-6ac35307b9db",     "desc": "WebUI for Master Control UCI",                                  "section": "Management"},
]
# ═══════════════════════════════════════════════════════════════


# ─── Nothing below this line normally needs editing ─────────────

import hashlib
import hmac
from html import escape as h
import importlib
import json
import os
import pathlib
import queue
import re
import secrets
import signal
import site
import socket
import subprocess
import sys
import threading
import time
import http.server
from datetime import datetime, timedelta, timezone
from email.utils import formatdate
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

DATA_FILE = pathlib.Path(__file__).with_name('data.json')
ENV_FILE = pathlib.Path(__file__).with_name('.env')


def load_tools():
    """Load tools from data.json; create it from defaults if missing."""
    if DATA_FILE.exists():
        try:
            return json.loads(DATA_FILE.read_text(encoding='utf-8'))['tools']
        except Exception:
            pass
    save_tools(TOOLS_DEFAULT)
    return list(TOOLS_DEFAULT)


def save_tools(tools_list):
    DATA_FILE.write_text(
        json.dumps({"tools": tools_list}, indent=2, ensure_ascii=False),
        encoding='utf-8'
    )


def public_tools(tools):
    """The tools a signed-out visitor may see (only those marked "public": true)."""
    return [t for t in tools if isinstance(t, dict) and t.get('public') is True]


# ═══════════════════════════════════════════════════════════════
#  .env — per-machine settings, completed automatically on startup
# ───────────────────────────────────────────────────────────────
# (key, line written when missing, comment above it). Commented lines count as
# present, so an operator's choice to leave a key commented out is kept.
ENV_KEYS = [
    ('AUTH_DB_SCHEMA', 'AUTH_DB_SCHEMA=shared',
     "Schema holding the family's users + app_sessions tables (321Theater owns it).\n"
     "# Empty = no sign-in (everyone sees every tool, anyone can edit)."),
    ('DATABASE_URL', 'DATABASE_URL=',
     'PostgreSQL database holding that schema. Sign-in turns on once this is filled in.\n'
     '# Example: DATABASE_URL=postgresql://kennel:secret@10.0.0.5:5432/family'),
    ('SESSION_COOKIE_SECURE', '# SESSION_COOKIE_SECURE=1',
     'Uncomment when The Kennel is only reached over HTTPS (the sign-in cookie gets the Secure flag).'),
    ('SESSION_COOKIE_DOMAIN', '# SESSION_COOKIE_DOMAIN=.example.org',
     'Uncomment to share the sign-in with apps on other host names under this domain\n'
     '# (default: this host only; cookies ignore ports, so apps on other ports of this host share it anyway).'),
    ('SYSLOG_HOST', 'SYSLOG_HOST=',
     'Syslog server for Kennel events (RFC 5424 over UDP, app-name kennel), e.g. FetchLog. Empty = off.'),
    ('SYSLOG_PORT', 'SYSLOG_PORT=514', 'UDP port of that syslog server.'),
    ('APP_ACCESS_ENFORCE', 'APP_ACCESS_ENFORCE=0',
     '1 = only the users selected in 321Theater (Settings -> Connected Apps) may use The Kennel.\n'
     '# 0 = the old rule decides and the log says who 321Theater would refuse. Select the users first.'),
    ('APP_URL', 'APP_URL=',
     "The Kennel's address, shown in 321Theater -> Connected Apps, e.g. http://kennel.example.org. Optional."),
]


def ensure_env_file(path=ENV_FILE):
    """Create .env / append any missing key (never changes existing lines). Mode 600."""
    try:
        text = path.read_text(encoding='utf-8') if path.exists() else ''
    except OSError as e:
        print(f"WARNING: cannot read {path}: {e}", flush=True)
        return
    missing = [k for k in ENV_KEYS
               if not re.search(r'^[ \t]*#?[ \t]*(export[ \t]+)?' + k[0] + r'[ \t]*=', text, re.M)]
    try:
        if missing:
            add = '\n' if text and not text.endswith('\n') else ''
            if not text.strip():
                add += ('# The Kennel: per-machine settings (KEY=VALUE). The process environment wins.\n'
                        '# Kennel appends new keys here on startup; it never changes values you set.\n')
            for key, line, comment in missing:
                add += f'\n# {comment}\n{line}\n'
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, 'a', encoding='utf-8') as f:
                f.write(add)
            print(f"  .env: added {', '.join(k[0] for k in missing)} ({path})", flush=True)
        if path.exists():
            os.chmod(path, 0o600)
    except OSError as e:
        print(f"WARNING: cannot update {path}: {e}", flush=True)


def read_env_file(path=ENV_FILE):
    """KEY=VALUE lines; '#' comments, blank lines, 'export ' and quotes allowed."""
    values = {}
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except OSError:
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, _, value = line.partition('=')
        key = key.strip()
        if key.startswith('export '):
            key = key[7:].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
            value = value[1:-1]
        values[key] = value
    return values


# ═══════════════════════════════════════════════════════════════
#  Passwords — Werkzeug-compatible check (no Werkzeug needed)
# ───────────────────────────────────────────────────────────────
# Werkzeug stores "method$salt$hash": "scrypt:n:r:p" or "pbkdf2:sha256:iterations"
# (salt used as UTF-8 text, hash in hex).
WERKZEUG_PBKDF2_DEFAULT_ITERATIONS = 1_000_000   # only for old hashes without the count


def _werkzeug_hash(method, salt, password):
    name, *args = method.split(':')
    pw, salt_b = password.encode('utf-8'), salt.encode('utf-8')
    if name == 'scrypt':
        n, r, p = map(int, args) if args else (2 ** 15, 8, 1)   # ValueError unless 0 or 3 args
        return hashlib.scrypt(pw, salt=salt_b, n=n, r=r, p=p, maxmem=132 * n * r * p).hex()
    if name == 'pbkdf2':
        if len(args) > 2:
            raise ValueError('pbkdf2 takes 2 arguments')
        hash_name = args[0] if args else 'sha256'
        iterations = int(args[1]) if len(args) == 2 else WERKZEUG_PBKDF2_DEFAULT_ITERATIONS
        return hashlib.pbkdf2_hmac(hash_name, pw, salt_b, iterations).hex()
    raise ValueError(f'unsupported hash method {name!r}')


def check_password_hash(pwhash, password):
    """True if `password` matches a hash made by werkzeug.security.generate_password_hash."""
    if not isinstance(pwhash, str) or not isinstance(password, str) or pwhash.count('$') < 2:
        return False
    method, salt, expected = pwhash.split('$', 2)
    try:
        actual = _werkzeug_hash(method, salt, password)
    except (ValueError, TypeError, OverflowError, MemoryError):
        return False
    return hmac.compare_digest(actual.encode('ascii'), expected.encode('utf-8', 'replace'))


# ═══════════════════════════════════════════════════════════════
#  Events -> console and, when SYSLOG_HOST is set, syslog (RFC 5424 over UDP)
# ───────────────────────────────────────────────────────────────
#   emit('login_ok', user='alice', ip='10.0.0.5')
# prints `event=login_ok user=alice ip=10.0.0.5` and sends it with app-name
# `kennel` and MSGID `login_ok`. The event list is in the README; keep it in
# step. Sending never blocks the caller: events go through a small capped
# queue to one daemon thread; a full queue drops the event, errors are swallowed.
SYSLOG_APP = 'kennel'
SYSLOG_FACILITY = 16                     # local0
SYSLOG_SEVERITY = {'info': 6, 'warning': 4, 'error': 3}
SYSLOG_QUEUE_MAX = 256
SYSLOG_MAX_MESSAGE = 1500                # well under the 2048 bytes receivers must accept
_CONTROL = re.compile(r'[\x00-\x1f\x7f]')
_NEEDS_QUOTES = re.compile(r'[\s"=\\]')
_HOSTNAME = re.sub(r'[^!-~]', '', socket.gethostname())[:255] or '-'
_syslog_queue = None                     # queue.Queue while syslog is on
_syslog_dropped = 0


def _event_value(v, limit=200):
    if isinstance(v, bool):
        v = int(v)
    s = _CONTROL.sub(' ', str(v))[:limit]   # one event = one line
    if not s or _NEEDS_QUOTES.search(s):
        s = '"' + s.replace('\\', '\\\\').replace('"', '\\"') + '"'
    return s


def format_event(name, fields):
    return ' '.join([f'event={name}'] + [f'{k}={_event_value(v, 400 if k == "detail" else 200)}'
                                         for k, v in fields.items() if v is not None])


def syslog_frame(name, msg, level='info', when=None):
    ts = datetime.fromtimestamp(time.time() if when is None else when, timezone.utc)
    pri = SYSLOG_FACILITY * 8 + SYSLOG_SEVERITY.get(level, 6)
    stamp = f"{ts:%Y-%m-%dT%H:%M:%S}.{ts.microsecond // 1000:03d}Z"
    msg = _CONTROL.sub(' ', msg)[:SYSLOG_MAX_MESSAGE]
    return f"<{pri}>1 {stamp} {_HOSTNAME} {SYSLOG_APP} {os.getpid()} {name} - {msg}".encode('utf-8', 'replace')


def emit(name, level='info', **fields):
    """Log an operational event locally and (if configured) to syslog. Never raises, never blocks."""
    global _syslog_dropped
    try:
        msg = format_event(name, fields)
        print(f"  {msg}", flush=True)
        q = _syslog_queue
        if q is not None:
            try:
                q.put_nowait(syslog_frame(name, msg, level))
            except queue.Full:
                _syslog_dropped += 1
    except Exception:
        pass


def _syslog_worker(q, host, port):
    sock, addr, failures = None, None, 0
    while True:
        frame = q.get()
        try:
            if frame is None:
                return
            if addr is None:              # resolve here, never in a request thread
                addr = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)[0]
                sock = socket.socket(addr[0], socket.SOCK_DGRAM)
                sock.settimeout(1)
            sock.sendto(frame, addr[4])
        except Exception as e:
            failures += 1
            addr = None if sock is None else addr
            if failures in (1, 10, 100) or failures % 1000 == 0:
                print(f"  syslog: send to {host}:{port} failed ({failures} so far): {e}", flush=True)
        finally:
            q.task_done()


def configure_syslog(host, port):
    """Start the sender thread when host is set (empty host = syslog off)."""
    global _syslog_queue
    if not host:
        print("Syslog: off (SYSLOG_HOST is empty)", flush=True)
        return
    q = queue.Queue(maxsize=SYSLOG_QUEUE_MAX)
    threading.Thread(target=_syslog_worker, args=(q, host, int(port)), name='syslog', daemon=True).start()
    _syslog_queue = q
    print(f"Syslog: -> {host}:{port} (UDP, RFC 5424, app-name {SYSLOG_APP})", flush=True)


def syslog_flush(timeout=2.0):
    """Give queued events (e.g. shutdown) a moment to leave before the process exits."""
    q = _syslog_queue
    deadline = time.monotonic() + timeout
    while q is not None and q.unfinished_tasks and time.monotonic() < deadline:
        time.sleep(0.02)


# ═══════════════════════════════════════════════════════════════
#  Sign-in — the family's shared sessions (same contract as 321Theater,
#  QSYSRadio, Leash, ...): cookie `session` = opaque id of a row in
#  <schema>.app_sessions; users are READ from <schema>.users. Kennel never
#  creates or alters anything in that schema. Who may use The Kennel is decided
#  by verdict() (the old rule) or, with APP_ACCESS_ENFORCE=1, by 321Theater
#  (app_access.py): see KennelHandler._access().
# ───────────────────────────────────────────────────────────────
APP_NAME = 'The Kennel'
APP_KEY = 'the-kennel'          # its permanent id in 321Theater: a new key is a new app with no users
APP_DESCRIPTION = 'Dashboard that gathers all of our production tools into one place.'
AUTH_ON = False                 # set by configure_auth() at startup
pg = None                       # psycopg2, imported only when sign-in is on
app_access = None               # app_access.py, the same
access_gate = None              # app_access.AppAccess, set by configure() when sign-in is on
SCHEMA_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,62}$')
SID_RE = re.compile(r'^[A-Za-z0-9_-]{20,128}$')
NEXT_RE = re.compile(r'^/(?![/\\])[!-~]*$')
DOMAIN_RE = re.compile(r'^\.?[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*$')
SESSION_LIFETIME_S = 12 * 3600
RECHECK_S = 300                 # re-read the user for Kennel's own verdict after this
LOGIN_LIMIT, LOGIN_WINDOW_S = 15, 60
DUMMY_HASH = 'scrypt:32768:8:1$dummy$' + '0' * 64    # same work as a real check
USER_COLS = ('id, username, password_hash, display_name, role, must_change_password, '
             'is_readonly, is_app_user, is_app_admin')
SHARED_NEEDS = (('users', ('SELECT',)), ('app_sessions', ('SELECT', 'INSERT', 'UPDATE', 'DELETE')))
SIGNIN_UNAVAILABLE = ('Sign-in is not available: The Kennel cannot use the shared user tables. '
                      'An administrator should check the server log.')
NO_ACCESS = f'Your account does not have access to {APP_NAME}. Ask an administrator to enable it.'
CHANGE_PASSWORD = f'You must change your password in 321Theater before using {APP_NAME}.'
DB_UNAVAILABLE = 'Sign-in is not available right now: the database cannot be reached. Try again shortly.'
PSYCOPG2_MISSING = ('Sign-in is configured (AUTH_DB_SCHEMA and DATABASE_URL are set) but the PostgreSQL '
                    'driver psycopg2 is not installed and could not be installed automatically.\n'
                    'Install it, then restart The Kennel:\n'
                    '    sudo apt install python3-psycopg2        (Debian / Ubuntu / Raspberry Pi OS)\n'
                    '    or: python3 -m pip install psycopg2-binary\n'
                    'Refusing to start without sign-in. To run without sign-in on purpose, set '
                    'AUTH_DB_SCHEMA= (empty) in .env.')
_SHARED_ERRORS = ()
_shared_check = {'at': -1e9, 'problems': []}
_attempts, _attempts_lock = {}, threading.Lock()


class AuthUnavailable(Exception):
    """Sign-in can't be checked (database down, shared tables missing): fail closed."""


def log(msg):
    print(f"  [auth] {msg}", flush=True)


def _clean(s, n=100):
    return re.sub(r'[\x00-\x1f\x7f]', '?', str(s))[:n]


def _first_line(e):
    text = str(e).strip()
    return _clean(text.splitlines()[0] if text else type(e).__name__, 200)


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)    # app_sessions stores naive UTC


def _load_psycopg2():
    """Import psycopg2; after a plain `git pull` it may be missing, so try pip once."""
    global pg
    try:
        import psycopg2
    except ImportError:
        print("psycopg2 is missing; trying: python3 -m pip install psycopg2-binary ...", flush=True)
        try:
            r = subprocess.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check',
                                'psycopg2-binary'], capture_output=True, text=True, timeout=300)
            if r.returncode != 0:
                print('  pip failed: ' + ' | '.join((r.stderr or r.stdout).strip().splitlines()[-3:]), flush=True)
        except (OSError, subprocess.TimeoutExpired) as e:
            print(f"  pip could not run: {e}", flush=True)
        importlib.invalidate_caches()
        user_site = site.getusersitepackages()
        if os.path.isdir(user_site) and user_site not in sys.path:
            site.addsitedir(user_site)
        try:
            import psycopg2
        except ImportError:
            sys.exit(PSYCOPG2_MISSING)
    import psycopg2.errors
    pg = psycopg2


def shared_problems(cur):
    """What is missing in the shared schema for sign-in, as lines naming the fix."""
    cur.execute('SELECT current_user')
    role = cur.fetchone()[0]
    cur.execute('SELECT 1 FROM pg_namespace WHERE nspname = %s', (AUTH_DB_SCHEMA,))
    if not cur.fetchone():
        return [f'schema "{AUTH_DB_SCHEMA}" does not exist (321Theater creates it; check AUTH_DB_SCHEMA)']
    cur.execute('SELECT has_schema_privilege(%s, %s, %s)', (role, AUTH_DB_SCHEMA, 'USAGE'))
    if not cur.fetchone()[0]:
        return [f'no USAGE on schema "{AUTH_DB_SCHEMA}": GRANT USAGE ON SCHEMA "{AUTH_DB_SCHEMA}" TO "{role}";']
    problems = []
    for table, privileges in SHARED_NEEDS:
        cur.execute('SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace '
                    'WHERE n.nspname = %s AND c.relname = %s', (AUTH_DB_SCHEMA, table))
        if not cur.fetchone():
            problems.append(f'"{AUTH_DB_SCHEMA}".{table} does not exist (321Theater creates it on start)')
            continue
        missing = []
        for priv in privileges:
            cur.execute('SELECT has_table_privilege(%s, %s, %s)', (role, f'"{AUTH_DB_SCHEMA}".{table}', priv))
            if not cur.fetchone()[0]:
                missing.append(priv)
        if missing:
            problems.append(f'GRANT {", ".join(missing)} ON "{AUTH_DB_SCHEMA}".{table} TO "{role}";')
    return problems


def db_connect():
    conn = pg.connect(DATABASE_URL, connect_timeout=5, application_name='kennel',
                      options='-c statement_timeout=5000')
    conn.autocommit = True
    return conn


def _access_event(event, **fields):
    """Events of app_access.py -> emit(), with their severity."""
    if event == 'access_mode':
        level = 'info'
    elif event in ('access_unavailable', 'access_not_registered') and APP_ACCESS_ENFORCE:
        level = 'error'
    else:
        level = 'warning'
    if 'user' in fields:
        fields['user'] = _clean(fields['user'])
    emit(event, level, **fields)


def start_access():
    """Put The Kennel in 321Theater's list of apps. Whatever is missing there never stops sign-in here."""
    global app_access, access_gate, APP_ACCESS_ENFORCE
    import app_access
    APP_ACCESS_ENFORCE, problem = app_access.parse_enforce(APP_ACCESS_ENFORCE)
    if problem:
        log(f"WARNING: {problem}")
    access_gate = app_access.AppAccess(db_connect, APP_KEY, APP_NAME, description=APP_DESCRIPTION, url=APP_URL,
                                       version=VERSION, shared_schema=AUTH_DB_SCHEMA,
                                       enforce=APP_ACCESS_ENFORCE, notify=_access_event)
    access_gate.start()


def configure():
    """Read the settings (.env completed first), start syslog, turn sign-in on if configured."""
    global PORT, HOST, AUTH_DB_SCHEMA, DATABASE_URL, SESSION_COOKIE_SECURE, SESSION_COOKIE_DOMAIN
    global AUTH_ON, _SHARED_ERRORS, APP_ACCESS_ENFORCE, APP_URL
    ensure_env_file()
    file_values = read_env_file()

    def get(key, default):
        return os.environ[key] if key in os.environ else file_values.get(key, default)

    PORT = int(get('KENNEL_PORT', PORT))
    HOST = get('KENNEL_HOST', HOST)
    AUTH_DB_SCHEMA = get('AUTH_DB_SCHEMA', AUTH_DB_SCHEMA).strip()
    DATABASE_URL = get('DATABASE_URL', DATABASE_URL).strip()
    secure = get('SESSION_COOKIE_SECURE', SESSION_COOKIE_SECURE)
    SESSION_COOKIE_SECURE = secure is True or str(secure).strip().lower() in ('1', 'true', 'yes', 'on')
    SESSION_COOKIE_DOMAIN = get('SESSION_COOKIE_DOMAIN', SESSION_COOKIE_DOMAIN).strip()
    APP_ACCESS_ENFORCE = get('APP_ACCESS_ENFORCE', APP_ACCESS_ENFORCE)
    APP_URL = get('APP_URL', APP_URL).strip()
    syslog_port = get('SYSLOG_PORT', '514').strip() or '514'
    if not syslog_port.isdigit() or not 0 < int(syslog_port) < 65536:
        sys.exit(f"SYSLOG_PORT={syslog_port!r} is not a valid port.")
    configure_syslog(get('SYSLOG_HOST', '').strip(), int(syslog_port))

    if not AUTH_DB_SCHEMA:
        print("Sign-in: off (AUTH_DB_SCHEMA is empty) - every tool is visible and editable.", flush=True)
        return
    if not SCHEMA_RE.match(AUTH_DB_SCHEMA):
        sys.exit(f"AUTH_DB_SCHEMA={AUTH_DB_SCHEMA!r} is not a valid schema name.")
    if not DATABASE_URL:
        print(f"WARNING: sign-in is NOT on yet: AUTH_DB_SCHEMA={AUTH_DB_SCHEMA} but DATABASE_URL is empty.\n"
              f"         Fill in DATABASE_URL in {ENV_FILE} and restart. Until then The Kennel runs\n"
              f"         without sign-in: every tool is visible and anyone can edit them.", flush=True)
        return
    if SESSION_COOKIE_DOMAIN and not DOMAIN_RE.match(SESSION_COOKIE_DOMAIN):
        sys.exit(f"SESSION_COOKIE_DOMAIN={SESSION_COOKIE_DOMAIN!r} is not a valid domain.")
    _load_psycopg2()
    _SHARED_ERRORS = (pg.errors.UndefinedTable, pg.errors.InsufficientPrivilege,
                      pg.errors.InvalidSchemaName, pg.errors.UndefinedColumn)
    AUTH_ON = True
    print(f"Sign-in: ON (users from schema \"{AUTH_DB_SCHEMA}\""
          + (f", cookie domain {SESSION_COOKIE_DOMAIN}" if SESSION_COOKIE_DOMAIN else '')
          + (", secure cookie" if SESSION_COOKIE_SECURE else '') + ")", flush=True)
    try:
        conn = db_connect()
        try:
            with conn.cursor() as cur:
                problems = shared_problems(cur)
        finally:
            conn.close()
        for p in problems:
            emit('signin_unavailable', 'error', reason='grants', detail=p)
        if not problems:
            log("shared tables OK")
    except pg.Error as e:
        emit('signin_unavailable', 'error', reason='database', detail=_first_line(e))
    start_access()


def verdict(u):
    """Kennel's own permission verdict for a users row (never trust a sister app's flags).
    `deny` and `admin` are the old rule: they count only while APP_ACCESS_ENFORCE is 0."""
    admin = bool(u.get('is_app_admin') or u.get('role') == 'admin')
    allowed = bool(u.get('is_app_user') or admin)
    deny = None
    if not allowed:
        deny = NO_ACCESS
    elif u.get('must_change_password'):
        deny = CHANGE_PASSWORD
    return {'uid': u['id'], 'at': time.time(), 'deny': deny, 'name': u.get('display_name') or u['username'],
            'operate': not u.get('is_readonly'), 'admin': admin}


def rate_limited(ip):
    t = time.monotonic()
    with _attempts_lock:
        if len(_attempts) > 5000:
            _attempts.clear()
        recent = [x for x in _attempts.get(ip, []) if t - x < LOGIN_WINDOW_S] + [t]
        _attempts[ip] = recent
        return len(recent) > LOGIN_LIMIT


def safe_next(n):
    return n if isinstance(n, str) and NEXT_RE.match(n) and '\\' not in n else '/'


def session_cookie(sid=None):
    """Set-Cookie value for the shared `session` cookie; sid=None deletes it."""
    if sid is None:
        parts = ['session=', 'Expires=Thu, 01 Jan 1970 00:00:00 GMT', 'Max-Age=0']
    else:
        parts = [f'session={sid}', 'Expires=' + formatdate(time.time() + SESSION_LIFETIME_S, usegmt=True)]
    parts += ['Path=/', 'HttpOnly', 'SameSite=Lax']
    if SESSION_COOKIE_DOMAIN:
        parts.append(f'Domain={SESSION_COOKIE_DOMAIN}')
    if SESSION_COOKIE_SECURE:
        parts.append('Secure')
    return '; '.join(parts)


class Session(dict):
    """The shared session row's JSON. Keys other apps put there are kept."""
    def __init__(self, data=None, sid=None):
        super().__init__(data or {})
        self.new = sid is None
        self.sid = sid or secrets.token_urlsafe(32)
        self.modified = False


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
  <title>The Kennel</title>
  <!-- Fonts load async (media swap trick) so the page renders immediately even
       if the client can't reach fonts.googleapis.com -->
  <link href="https://fonts.googleapis.com/css2?family=Playfair+Display:wght@700;900&family=Barlow+Condensed:wght@400;600;700&family=Barlow:wght@400;500&display=swap" rel="stylesheet" media="print" onload="this.media='all'"/>
  <noscript><link href="https://fonts.googleapis.com/css2?family=Playfair+Display:wght@700;900&family=Barlow+Condensed:wght@400;600;700&family=Barlow:wght@400;500&display=swap" rel="stylesheet"/></noscript>
  <style>
    :root {
      --wood-dk:   #221208;
      --wood-md:   #2e1a0c;
      --wood-surf: #3d2410;
      --wood-hi:   #5a3818;
      --chain:     #6a7a62;
      --chain-dk:  #424e3c;
      --chain-hi:  #8a9a82;
      --rust:      #6e2006;
      --rust-lt:   #943010;
      --cream:     #cec3ae;
      --cream-dk:  #9a8e7a;
      --card-bg:   #1a0e06;
      --card-text: #bdb2a0;
      --card-sub:  #6a5e50;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      min-height: 100vh;
      font-family: 'Barlow', sans-serif;
      background-color: var(--wood-dk);
      background-image:
        repeating-linear-gradient(180deg, transparent 0px, transparent 68px, rgba(0,0,0,0.22) 68px, rgba(0,0,0,0.22) 71px),
        repeating-linear-gradient(176deg, transparent 0px, transparent 44px, rgba(0,0,0,0.025) 44px, rgba(0,0,0,0.025) 46px),
        linear-gradient(180deg, #261408 0%, #1e0e06 50%, #261408 100%);
    }
    body::before {
      content: '';
      position: fixed; inset: 0;
      pointer-events: none; z-index: 0;
      background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='400' height='400'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='turbulence' baseFrequency='0.018 0.5' numOctaves='3' stitchTiles='stitch'/%3E%3CfeColorMatrix type='saturate' values='0.2'/%3E%3C/filter%3E%3Crect width='400' height='400' filter='url(%23n)' opacity='0.28'/%3E%3C/svg%3E");
      mix-blend-mode: multiply; opacity: 0.5;
    }
    .mesh-overlay {
      position: fixed; inset: 0; pointer-events: none; z-index: 1;
      background-image:
        repeating-linear-gradient(45deg, transparent, transparent 13px, rgba(80,100,72,0.12) 13px, rgba(80,100,72,0.12) 14px),
        repeating-linear-gradient(-45deg, transparent, transparent 13px, rgba(80,100,72,0.12) 13px, rgba(80,100,72,0.12) 14px);
      background-size: 20px 20px;
    }
    .beam {
      height: 14px; background: var(--wood-md);
      border-top: 1px solid var(--wood-hi); border-bottom: 2px solid rgba(0,0,0,0.85);
      box-shadow: 0 4px 14px rgba(0,0,0,0.7); position: relative; z-index: 3;
    }
    .beam::before, .beam::after {
      content: ''; position: absolute; top: 50%; transform: translateY(-50%);
      width: 9px; height: 9px; border-radius: 50%;
      background: radial-gradient(circle at 38% 38%, #7a5030, #1e0a02);
      border: 1px solid rgba(0,0,0,0.55);
    }
    .beam::before { left: 20px; } .beam::after { right: 20px; }
    .wrapper { position: relative; z-index: 2; max-width: 1120px; margin: 0 auto; padding: 0 24px 60px; }

    /* ── Header bar ── */
    .header-bar {
      display: flex; align-items: stretch; justify-content: space-between;
      border-left: 10px solid var(--wood-surf); border-right: 10px solid var(--wood-surf);
      background: var(--wood-md); border-bottom: 2px solid rgba(0,0,0,0.7);
      box-shadow: 0 6px 20px rgba(0,0,0,0.6); position: relative;
    }
    .header-bar::before, .header-bar::after {
      content: ''; position: absolute; top: 50%; transform: translateY(-50%);
      width: 8px; height: 8px; border-radius: 50%;
      background: radial-gradient(circle at 38% 38%, #7a5030, #1e0a02);
      border: 1px solid rgba(0,0,0,0.5); z-index: 2;
    }
    .header-bar::before { left: -15px; } .header-bar::after { right: -15px; }
    .sign {
      padding: 14px 32px 13px 24px; position: relative;
      border-right: 2px solid rgba(0,0,0,0.35); flex-shrink: 0;
      display: flex; flex-direction: column; justify-content: center;
    }
    .sign::before {
      content: ''; position: absolute; inset: 0; pointer-events: none;
      background: repeating-linear-gradient(172deg, transparent 0, transparent 9px, rgba(0,0,0,0.04) 9px, rgba(0,0,0,0.04) 10px);
    }
    .sign h1 {
      font-family: 'Playfair Display', serif; font-size: clamp(1.6rem, 3.2vw, 2.4rem); font-weight: 900;
      color: var(--cream); text-shadow: 1px 1px 0 #0e0602, 0 2px 8px rgba(0,0,0,0.5);
      letter-spacing: 0.04em; line-height: 1; position: relative; z-index: 1; white-space: nowrap;
    }
    .sign .tagline {
      font-family: 'Barlow Condensed', sans-serif; font-size: 0.62rem; font-weight: 600;
      letter-spacing: 0.4em; text-transform: uppercase; color: rgba(160,148,128,0.45);
      margin-top: 5px; position: relative; z-index: 1; white-space: nowrap;
    }

    /* ── Inline player ── */
    .player-inline {
      flex: 1; display: flex; align-items: stretch; overflow: hidden;
      border-right: 1px solid rgba(0,0,0,0.35);
    }
    .player-btn {
      align-self: stretch; width: 52px; background: rgba(0,0,0,0.25); border: none;
      border-right: 1px solid rgba(0,0,0,0.35); cursor: pointer; display: flex;
      align-items: center; justify-content: center; flex-shrink: 0;
      transition: background 0.15s; outline: none;
    }
    .player-btn:hover { background: rgba(0,0,0,0.4); }
    .player-btn:active { background: rgba(0,0,0,0.5); }
    .player-btn svg { width: 16px; height: 16px; fill: var(--cream); opacity: 0.85; transition: opacity 0.15s; }
    .player-btn:hover svg { opacity: 1; }
    .player-name { padding: 0 14px; border-right: 1px solid rgba(0,0,0,0.25); flex-shrink: 0; display: flex; align-items: center; }
    .player-name span { font-family: 'Barlow Condensed', sans-serif; font-size: 0.72rem; font-weight: 600; letter-spacing: 0.2em; text-transform: uppercase; color: var(--cream-dk); opacity: 0.55; }
    .player-spacer { flex: 1; }
    .player-volume { display: flex; align-items: center; gap: 10px; padding: 0 16px; border-left: 1px solid rgba(0,0,0,0.25); flex-shrink: 0; }
    .player-volume svg { width: 13px; height: 13px; fill: var(--cream-dk); opacity: 0.5; flex-shrink: 0; }
    .volume-slider { -webkit-appearance: none; appearance: none; width: 88px; height: 3px; background: var(--chain-dk); border-radius: 2px; outline: none; cursor: pointer; }
    .volume-slider::-webkit-slider-thumb { -webkit-appearance: none; width: 12px; height: 12px; border-radius: 50%; background: radial-gradient(circle at 38% 38%, #c8a870, #6b3a18); border: 1px solid rgba(0,0,0,0.4); box-shadow: 0 1px 4px rgba(0,0,0,0.5); cursor: pointer; transition: transform 0.1s; }
    .volume-slider::-webkit-slider-thumb:hover { transform: scale(1.2); }
    .volume-slider::-moz-range-thumb { width: 12px; height: 12px; border-radius: 50%; background: radial-gradient(circle at 38% 38%, #c8a870, #6b3a18); border: 1px solid rgba(0,0,0,0.4); cursor: pointer; }

    /* ── Search area ── */
    .search-area { display: flex; justify-content: flex-end; align-items: center; padding: 0 20px 0 0; flex-shrink: 0; }
    .search-wrap { display: flex; align-items: stretch; height: 34px; }
    .search-wrap input {
      background: rgba(0,0,0,0.3); border: 1px solid var(--chain-dk); border-right: none;
      color: var(--cream); font-family: 'Barlow Condensed', sans-serif; font-size: 0.85rem;
      letter-spacing: 0.14em; text-transform: uppercase; padding: 0 16px; width: 200px; height: 34px;
      outline: none; display: block; transition: border-color 0.2s, background 0.2s;
      -webkit-appearance: none; appearance: none;
    }
    .search-wrap input::placeholder { color: var(--card-sub); opacity: 0.9; }
    .search-wrap input:focus { border-color: var(--chain); background: rgba(0,0,0,0.42); }
    .search-wrap .search-btn {
      background: rgba(0,0,0,0.3); border: 1px solid var(--chain-dk); border-left: none;
      color: var(--card-sub); width: 34px; height: 34px; display: flex; align-items: center; justify-content: center; flex-shrink: 0;
    }
    .search-wrap .search-btn svg { width: 14px; height: 14px; stroke: var(--card-sub); fill: none; stroke-width: 2; stroke-linecap: round; }

    /* ── Kennel grid ── */
    .kennel-frame { position: relative; padding: 10px 0; margin-top: 10px; }
    .kennel-frame::before, .kennel-frame::after {
      content: ''; position: absolute; left: -10px; right: -10px; height: 10px;
      background: var(--wood-surf); border-top: 1px solid var(--wood-hi);
      border-bottom: 2px solid rgba(0,0,0,0.8); box-shadow: 0 3px 10px rgba(0,0,0,0.5); z-index: 5;
    }
    .kennel-frame::before { top: 0; } .kennel-frame::after { bottom: 0; }
    #kennel-grid {
      display: grid; grid-template-columns: repeat(auto-fill, minmax(265px, 1fr)); gap: 0;
      border: 1px solid var(--wood-md); outline: 6px solid var(--wood-surf); background: var(--card-bg);
      box-shadow: 0 0 0 10px var(--wood-md), 0 0 0 14px var(--wood-dk), 0 18px 55px rgba(0,0,0,0.85);
    }
    .section-header {
      grid-column: 1 / -1; padding: 9px 16px 7px;
      font-family: 'Barlow Condensed', sans-serif; font-size: 0.6rem; font-weight: 700;
      letter-spacing: 0.38em; text-transform: uppercase; color: var(--cream-dk);
      background: rgba(0,0,0,0.18); border-bottom: 1px solid rgba(0,0,0,0.35); opacity: 0.65;
    }
    .kennel-card {
      position: relative; background: var(--card-bg); text-decoration: none;
      display: flex; flex-direction: column; border-right: 2px solid var(--wood-dk);
      border-bottom: 2px solid var(--wood-dk);
      transition: background 0.15s, transform 0.15s, box-shadow 0.15s, border-color 0.15s;
      overflow: hidden; animation: fadeIn 0.32s both; min-height: 175px;
    }
    .kennel-card::before {
      content: ''; position: absolute; inset: 0; pointer-events: none; z-index: 0;
      background-image:
        repeating-linear-gradient(45deg, transparent, transparent 9px, rgba(255,255,255,0.015) 9px, rgba(255,255,255,0.015) 10px),
        repeating-linear-gradient(-45deg, transparent, transparent 9px, rgba(255,255,255,0.015) 9px, rgba(255,255,255,0.015) 10px);
      background-size: 14px 14px;
    }
    .kennel-card:hover {
      background: #221408; transform: scale(1.022) translateY(-3px); z-index: 10;
      box-shadow: 0 14px 36px rgba(0,0,0,0.7), inset 0 0 0 1px var(--rust-lt); border-color: var(--rust);
    }
    .card-rail {
      height: 8px; background: var(--wood-surf); border-bottom: 1px solid rgba(0,0,0,0.75);
      position: relative; z-index: 1; flex-shrink: 0; transition: background 0.15s;
    }
    .kennel-card:hover .card-rail { background: var(--rust); }
    .card-rail-tag {
      position: absolute; right: 8px; top: -1px; background: var(--wood-md);
      border: 1px solid var(--wood-hi); border-top: none;
      font-family: 'Barlow Condensed', sans-serif; font-size: 0.5rem; font-weight: 700;
      letter-spacing: 0.12em; color: var(--cream-dk); padding: 1px 5px 2px; z-index: 2; opacity: 0.6;
    }
    .card-body { padding: 12px 15px 15px; position: relative; z-index: 1; flex: 1; display: flex; flex-direction: column; gap: 3px; }
    .card-name { font-family: 'Playfair Display', serif; font-size: 1.15rem; font-weight: 700; color: var(--cream); line-height: 1.2; }
    .card-url { font-family: 'Barlow Condensed', sans-serif; font-size: 0.62rem; letter-spacing: 0.08em; color: var(--chain); text-transform: uppercase; opacity: 0.55; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .card-divider { height: 1px; background: linear-gradient(90deg, transparent, var(--chain-dk), transparent); opacity: 0.45; margin: 5px 0; }
    .card-desc { font-size: 0.8rem; color: var(--card-sub); line-height: 1.6; flex: 1; }
    .card-cta { font-family: 'Barlow Condensed', sans-serif; font-size: 0.65rem; font-weight: 700; letter-spacing: 0.26em; text-transform: uppercase; color: var(--rust-lt); margin-top: 8px; opacity: 0; transform: translateY(4px); transition: opacity 0.16s, transform 0.16s; }
    .kennel-card:hover .card-cta { opacity: 1; transform: translateY(0); }
    #empty-msg { display: none; grid-column: 1/-1; text-align: center; color: var(--card-sub); font-family: 'Playfair Display', serif; font-size: 0.95rem; padding: 52px 0; opacity: 0.45; }
    footer { text-align: center; margin-top: 40px; font-family: 'Barlow Condensed', sans-serif; font-size: 0.62rem; letter-spacing: 0.3em; text-transform: uppercase; color: var(--wood-hi); opacity: 0.3; }
    @keyframes fadeIn { from { opacity: 0; transform: translateY(10px); } to { opacity: 1; transform: translateY(0); } }

    /* ── Signed-in user / sign-in strip ── */
    .user-bar {
      position: relative; z-index: 3; display: flex; justify-content: flex-end; align-items: center;
      flex-wrap: wrap; gap: 8px 14px; padding: 8px 0;
      font-family: 'Barlow Condensed', sans-serif; font-size: 0.68rem; font-weight: 600;
      letter-spacing: 0.2em; text-transform: uppercase; color: var(--cream-dk);
    }
    .user-bar .user-name { opacity: 0.75; }
    .user-bar .user-note { flex: 1 1 100%; text-align: right; color: var(--rust-lt); letter-spacing: 0.1em; }
    .user-bar a { color: var(--card-sub); text-decoration: none; transition: color 0.15s, border-color 0.15s, background 0.15s; }
    .user-bar a:hover { color: var(--cream); }
    .user-bar a.bar-btn {
      border: 1px solid var(--chain-dk); background: rgba(0,0,0,0.3); color: var(--cream-dk); padding: 5px 12px;
    }
    .user-bar a.bar-btn:hover { border-color: var(--chain); color: var(--cream); }
    .user-bar a.bar-btn.primary { border-color: var(--rust-lt); color: var(--rust-lt); background: rgba(110,32,6,0.18); }
    .user-bar a.bar-btn.primary:hover { background: rgba(110,32,6,0.32); border-color: var(--cream); color: var(--cream); }

    /* ── Responsive: hide stream name at narrow widths ── */
    @media (max-width: 800px) {
      .player-name { display: none; }
      .search-wrap input { width: 160px; }
    }
    /* ── Mobile: full stack ── */
    @media (max-width: 640px) {
      .header-bar { flex-direction: column; align-items: flex-start; }
      .sign { border-right: none; border-bottom: 2px solid rgba(0,0,0,0.35); width: 100%; }
      .player-inline { border-right: none; border-left: none; border-bottom: 2px solid rgba(0,0,0,0.35); width: 100%; }
      .player-name { display: flex; }
      .search-area { padding: 10px 16px; width: 100%; justify-content: flex-start; }
      .search-wrap input { flex: 1; width: auto; }
    }
  </style>
</head>
<body>
<div class="mesh-overlay"></div>
<div class="beam"></div>
<div class="wrapper">
  __USER_BAR__
  <div class="header-bar">
    <div class="sign">
      <h1>The Kennel</h1>
      <div class="tagline">Our tools &mdash; one kennel</div>
    </div>
    <div class="player-inline" id="player-section">
      <button class="player-btn" id="player-btn" title="Play stream">
        <svg id="icon-play" viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><path d="M8 5v14l11-7z"/></svg>
        <svg id="icon-stop" viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg" style="display:none;"><rect x="5" y="5" width="14" height="14" rx="1"/></svg>
      </button>
      <div class="player-name"><span id="player-stream-name">Stream</span></div>
      <div class="player-spacer"></div>
      <div class="player-volume">
        <svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><path d="M3 9v6h4l5 5V4L7 9H3zm13.5 3c0-1.77-1.02-3.29-2.5-4.03v8.05c1.48-.73 2.5-2.25 2.5-4.02z"/></svg>
        <input type="range" class="volume-slider" id="volume-slider" min="0" max="1" step="0.02" value="0.8"/>
      </div>
    </div>
    <div class="search-area">
      <div class="search-wrap">
        <input type="text" id="search-input" placeholder="Search&hellip;" autocomplete="off"/>
        <div class="search-btn">
          <svg viewBox="0 0 16 16" xmlns="http://www.w3.org/2000/svg">
            <circle cx="6.5" cy="6.5" r="4.5"/>
            <line x1="10.5" y1="10.5" x2="14" y2="14"/>
          </svg>
        </div>
      </div>
    </div>
  </div>
  <div class="kennel-frame">
    <div id="kennel-grid">
      <div id="empty-msg">No dogs in this run.</div>
    </div>
  </div>
  <footer>The Kennel &mdash; v__VERSION__</footer>
</div>

<script>
  const streamUrl  = __STREAM_URL__;
  const streamName = __STREAM_NAME__;
  const showPlayer = __SHOW_PLAYER__;
  const tools      = __TOOLS__;

  const grid     = document.getElementById('kennel-grid');
  const emptyMsg = document.getElementById('empty-msg');
  const search   = document.getElementById('search-input');

  function appendCard(tool, i) {
    const tag = tool.tag || ('RUN ' + String(i + 1).padStart(2, '0'));
    const displayUrl = tool.url.replace(/^https?:\/\/(www\.)?/, '').split('/')[0];
    const card = document.createElement('a');
    card.className = 'kennel-card';
    card.href = tool.url;
    card.target = '_blank';
    card.rel = 'noopener noreferrer';
    card.title = tool.name;
    card.style.animationDelay = (i * 0.05) + 's';
    card.innerHTML =
      '<div class="card-rail"><span class="card-rail-tag">' + tag + '</span></div>' +
      '<div class="card-body">' +
        '<div class="card-name">' + tool.name + '</div>' +
        '<div class="card-url">' + displayUrl + '</div>' +
        '<div class="card-divider"></div>' +
        '<div class="card-desc">' + (tool.desc || '') + '</div>' +
        '<div class="card-cta">Open &rarr;</div>' +
      '</div>';
    grid.insertBefore(card, emptyMsg);
  }

  function buildCards(list) {
    grid.querySelectorAll('.kennel-card, .section-header').forEach(function(c) { c.remove(); });
    if (list.length === 0) { emptyMsg.style.display = 'block'; return; }
    emptyMsg.style.display = 'none';
    var groups = {}, order = [];
    list.forEach(function(t) {
      var s = t.section || 'Other';
      if (!groups[s]) { groups[s] = []; order.push(s); }
      groups[s].push(t);
    });
    var idx = 0;
    order.forEach(function(sec) {
      var hdr = document.createElement('div');
      hdr.className = 'section-header';
      hdr.textContent = sec;
      grid.insertBefore(hdr, emptyMsg);
      groups[sec].forEach(function(t) { appendCard(t, idx++); });
    });
  }

  function filterTools(q) {
    if (!q) return tools;
    var lq = q.toLowerCase();
    return tools.filter(function(t) {
      return t.name.toLowerCase().includes(lq) ||
             (t.desc || '').toLowerCase().includes(lq) ||
             t.url.toLowerCase().includes(lq);
    });
  }

  function refresh() { buildCards(filterTools(search.value.trim())); }

  search.addEventListener('input', refresh);
  buildCards(tools);

  // ── Player ──────────────────────────────────────────────────────
  var playerSection = document.getElementById('player-section');
  if (!showPlayer) {
    playerSection.style.display = 'none';
  } else {
    document.getElementById('player-stream-name').textContent = streamName;
    var btn       = document.getElementById('player-btn');
    var iconPlay  = document.getElementById('icon-play');
    var iconStop  = document.getElementById('icon-stop');
    var volSlider = document.getElementById('volume-slider');
    var audio = null, playing = false;

    function setPlaying(state) {
      playing = state;
      iconPlay.style.display = state ? 'none' : '';
      iconStop.style.display = state ? '' : 'none';
      btn.title = state ? 'Stop stream' : 'Play stream';
    }

    // Pre-buffer: silently load the stream on first interaction so play is instant
    function initAudio() {
      if (audio) return;
      audio = new Audio(streamUrl);
      audio.muted = true;
      audio.volume = parseFloat(volSlider.value);
      audio.play().catch(function() {});
      audio.addEventListener('error', function() { if (!playing) audio = null; }, { once: true });
    }

    // Start pre-buffering as soon as user hovers the player or clicks anywhere
    playerSection.addEventListener('mouseenter', initAudio);
    document.addEventListener('click', initAudio, { once: true });

    btn.addEventListener('click', function() {
      if (!playing) {
        if (!audio) {
          audio = new Audio(streamUrl);
          audio.volume = parseFloat(volSlider.value);
        } else {
          audio.volume = parseFloat(volSlider.value);
        }
        audio.muted = false;
        audio.play().catch(function() {});
        setPlaying(true);
        audio.addEventListener('error', function() { setPlaying(false); audio = null; }, { once: true });
      } else {
        // Mute instead of disconnect — stays buffered for instant resume
        audio.muted = true;
        setPlaying(false);
      }
    });

    volSlider.addEventListener('input', function() {
      var v = parseFloat(volSlider.value);
      if (audio) audio.volume = v;
    });
  }
</script>
</body>
</html>"""



SETTINGS_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
  <title>The Kennel &mdash; Admin</title>
  <!-- Fonts load async (media swap trick) so the page renders immediately even
       if the client can't reach fonts.googleapis.com -->
  <link href="https://fonts.googleapis.com/css2?family=Playfair+Display:wght@700;900&family=Barlow+Condensed:wght@400;600;700&family=Barlow:wght@400;500&display=swap" rel="stylesheet" media="print" onload="this.media='all'"/>
  <noscript><link href="https://fonts.googleapis.com/css2?family=Playfair+Display:wght@700;900&family=Barlow+Condensed:wght@400;600;700&family=Barlow:wght@400;500&display=swap" rel="stylesheet"/></noscript>
  <style>
    :root {
      --wood-dk:   #221208;
      --wood-md:   #2e1a0c;
      --wood-surf: #3d2410;
      --wood-hi:   #5a3818;
      --chain:     #6a7a62;
      --chain-dk:  #424e3c;
      --rust:      #6e2006;
      --rust-lt:   #943010;
      --cream:     #cec3ae;
      --cream-dk:  #9a8e7a;
      --card-bg:   #1a0e06;
      --card-sub:  #6a5e50;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      min-height: 100vh; font-family: 'Barlow', sans-serif;
      background-color: var(--wood-dk);
      background-image:
        repeating-linear-gradient(180deg, transparent 0px, transparent 68px, rgba(0,0,0,0.22) 68px, rgba(0,0,0,0.22) 71px),
        linear-gradient(180deg, #261408 0%, #1e0e06 50%, #261408 100%);
    }
    body::before {
      content: ''; position: fixed; inset: 0; pointer-events: none; z-index: 0;
      background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='400' height='400'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='turbulence' baseFrequency='0.018 0.5' numOctaves='3' stitchTiles='stitch'/%3E%3CfeColorMatrix type='saturate' values='0.2'/%3E%3C/filter%3E%3Crect width='400' height='400' filter='url(%23n)' opacity='0.28'/%3E%3C/svg%3E");
      mix-blend-mode: multiply; opacity: 0.5;
    }
    .mesh-overlay {
      position: fixed; inset: 0; pointer-events: none; z-index: 1;
      background-image:
        repeating-linear-gradient(45deg, transparent, transparent 13px, rgba(80,100,72,0.12) 13px, rgba(80,100,72,0.12) 14px),
        repeating-linear-gradient(-45deg, transparent, transparent 13px, rgba(80,100,72,0.12) 13px, rgba(80,100,72,0.12) 14px);
      background-size: 20px 20px;
    }
    .beam {
      height: 14px; background: var(--wood-md);
      border-top: 1px solid var(--wood-hi); border-bottom: 2px solid rgba(0,0,0,0.85);
      box-shadow: 0 4px 14px rgba(0,0,0,0.7); position: relative; z-index: 3;
    }
    .beam::before, .beam::after {
      content: ''; position: absolute; top: 50%; transform: translateY(-50%);
      width: 9px; height: 9px; border-radius: 50%;
      background: radial-gradient(circle at 38% 38%, #7a5030, #1e0a02);
      border: 1px solid rgba(0,0,0,0.55);
    }
    .beam::before { left: 20px; } .beam::after { right: 20px; }
    .wrapper { position: relative; z-index: 2; max-width: 1280px; margin: 0 auto; padding: 0 24px 60px; }
    .admin-header {
      display: flex; align-items: center; justify-content: space-between; gap: 16px;
      padding: 18px 0; border-bottom: 1px solid rgba(255,255,255,0.05); margin-bottom: 22px;
    }
    .back-link {
      font-family: 'Barlow Condensed', sans-serif; font-size: 0.7rem; font-weight: 600;
      letter-spacing: 0.2em; text-transform: uppercase; color: var(--card-sub);
      text-decoration: none; transition: color 0.15s; flex-shrink: 0;
    }
    .back-link:hover { color: var(--cream); }
    .admin-title {
      font-family: 'Playfair Display', serif; font-size: 1.5rem; font-weight: 700;
      color: var(--cream); text-shadow: 1px 1px 0 #0e0602;
      letter-spacing: 0.04em; flex: 1; text-align: center;
    }
    .admin-actions { display: flex; gap: 10px; flex-shrink: 0; }
    .action-btn {
      font-family: 'Barlow Condensed', sans-serif; font-size: 0.68rem; font-weight: 700;
      letter-spacing: 0.2em; text-transform: uppercase; padding: 8px 18px; cursor: pointer;
      border: 1px solid var(--chain-dk); background: rgba(0,0,0,0.3); color: var(--cream-dk);
      transition: border-color 0.15s, color 0.15s, background 0.15s; outline: none;
    }
    .action-btn:hover { border-color: var(--chain); color: var(--cream); }
    .action-btn.primary { border-color: var(--rust-lt); color: var(--rust-lt); background: rgba(110,32,6,0.18); }
    .action-btn.primary:hover { background: rgba(110,32,6,0.32); border-color: var(--cream); color: var(--cream); }
    .status-msg {
      display: none; font-family: 'Barlow Condensed', sans-serif; font-size: 0.7rem; font-weight: 600;
      letter-spacing: 0.2em; text-transform: uppercase; padding: 9px 14px;
      margin-bottom: 16px; text-align: center;
    }
    .status-msg.visible { display: block; }
    .status-msg.success { color: #6a9a62; border: 1px solid rgba(106,154,98,0.35); background: rgba(106,154,98,0.08); }
    .status-msg.error   { color: var(--rust-lt); border: 1px solid rgba(148,48,16,0.35); background: rgba(148,48,16,0.08); }
    .table-wrap { overflow-x: auto; }
    table.tools-table {
      width: 100%; border-collapse: collapse;
      border: 1px solid var(--chain-dk); outline: 4px solid var(--wood-surf); background: var(--card-bg);
      box-shadow: 0 0 0 8px var(--wood-md), 0 0 0 12px var(--wood-dk), 0 14px 40px rgba(0,0,0,0.8);
    }
    .tools-table thead tr { background: var(--wood-surf); }
    .tools-table th {
      font-family: 'Barlow Condensed', sans-serif; font-size: 0.58rem; font-weight: 700;
      letter-spacing: 0.3em; text-transform: uppercase; color: var(--cream-dk);
      padding: 10px 10px; text-align: left; border-bottom: 2px solid rgba(0,0,0,0.5); white-space: nowrap;
    }
    .tools-table td { padding: 5px 6px; border-bottom: 1px solid rgba(0,0,0,0.3); vertical-align: middle; }
    .tools-table tr.tool-row:last-child td { border-bottom: none; }
    .tools-table tr.tool-row:hover td { background: rgba(255,255,255,0.02); }
    .tool-input {
      width: 100%; background: rgba(0,0,0,0.3); border: 1px solid var(--chain-dk);
      color: var(--cream); font-family: 'Barlow', sans-serif; font-size: 0.78rem;
      padding: 5px 8px; outline: none; transition: border-color 0.15s, background 0.15s;
    }
    .tool-input:focus { border-color: var(--chain); background: rgba(0,0,0,0.5); }
    .tool-input.url-input { font-family: 'Barlow Condensed', sans-serif; font-size: 0.72rem; letter-spacing: 0.03em; }
    .tool-input.tag-input { width: 72px; }
    .row-actions { white-space: nowrap; text-align: center; padding: 5px 8px; }
    .row-btn {
      background: none; border: 1px solid transparent; color: var(--card-sub);
      font-size: 0.65rem; padding: 3px 6px; cursor: pointer; outline: none;
      transition: color 0.15s, border-color 0.15s; margin: 0 1px; line-height: 1;
    }
    .row-btn:hover { color: var(--cream); border-color: var(--chain-dk); }
    .row-btn.del-btn:hover { color: var(--rust-lt); border-color: var(--rust); }
    footer { text-align: center; margin-top: 40px; font-family: 'Barlow Condensed', sans-serif; font-size: 0.62rem; letter-spacing: 0.3em; text-transform: uppercase; color: var(--wood-hi); opacity: 0.3; }
    .public-cell { text-align: center; }
    .public-cell input { width: 16px; height: 16px; accent-color: var(--rust-lt); cursor: pointer; }
    .admin-note { font-size: 0.78rem; color: var(--card-sub); margin: -10px 0 16px; line-height: 1.5; }

    /* ── Signed-in user / sign-in strip ── */
    .user-bar {
      position: relative; z-index: 3; display: flex; justify-content: flex-end; align-items: center;
      flex-wrap: wrap; gap: 8px 14px; padding: 8px 0;
      font-family: 'Barlow Condensed', sans-serif; font-size: 0.68rem; font-weight: 600;
      letter-spacing: 0.2em; text-transform: uppercase; color: var(--cream-dk);
    }
    .user-bar .user-name { opacity: 0.75; }
    .user-bar .user-note { flex: 1 1 100%; text-align: right; color: var(--rust-lt); letter-spacing: 0.1em; }
    .user-bar a { color: var(--card-sub); text-decoration: none; transition: color 0.15s, border-color 0.15s, background 0.15s; }
    .user-bar a:hover { color: var(--cream); }
    .user-bar a.bar-btn {
      border: 1px solid var(--chain-dk); background: rgba(0,0,0,0.3); color: var(--cream-dk); padding: 5px 12px;
    }
    .user-bar a.bar-btn:hover { border-color: var(--chain); color: var(--cream); }
    .user-bar a.bar-btn.primary { border-color: var(--rust-lt); color: var(--rust-lt); background: rgba(110,32,6,0.18); }
    .user-bar a.bar-btn.primary:hover { background: rgba(110,32,6,0.32); border-color: var(--cream); color: var(--cream); }
  </style>
</head>
<body>
<div class="mesh-overlay"></div>
<div class="beam"></div>
<div class="wrapper">
  __USER_BAR__
  <div class="admin-header">
    <a href="/" class="back-link">&larr; Back to Kennel</a>
    <div class="admin-title">The Kennel &mdash; Admin</div>
    <div class="admin-actions">
      <button class="action-btn" id="add-btn">+ Add Tool</button>
      <button class="action-btn primary" id="save-btn">Save Changes</button>
    </div>
  </div>
  <div class="admin-note">__PUBLIC_NOTE__</div>
  <div class="status-msg" id="status-msg"></div>
  <div class="table-wrap">
    <table class="tools-table">
      <thead>
        <tr>
          <th>Name</th>
          <th>URL</th>
          <th>Description</th>
          <th>Section</th>
          <th>Tag</th>
          <th title="Shown to visitors who are not signed in">Public</th>
          <th></th>
        </tr>
      </thead>
      <tbody id="tools-body"></tbody>
    </table>
  </div>
  <footer>The Kennel &mdash; Admin &mdash; v__VERSION__</footer>
</div>
<script>
  var initialTools = __TOOLS__;
  var tbody = document.getElementById('tools-body');

  function createRow(tool) {
    var tr = document.createElement('tr');
    tr.className = 'tool-row';

    var fields = [
      { key: 'name',    placeholder: 'Name',        cls: '' },
      { key: 'url',     placeholder: 'http://\u2026', cls: ' url-input' },
      { key: 'desc',    placeholder: 'Description',  cls: '' },
      { key: 'section', placeholder: 'Section',      cls: '' },
      { key: 'tag',     placeholder: 'Auto',          cls: ' tag-input' }
    ];

    fields.forEach(function(f) {
      var td  = document.createElement('td');
      var inp = document.createElement('input');
      inp.type = 'text';
      inp.className = 'tool-input' + f.cls;
      inp.placeholder = f.placeholder;
      inp.value = tool[f.key] || '';
      td.appendChild(inp);
      tr.appendChild(td);
    });

    var pubTd = document.createElement('td');
    pubTd.className = 'public-cell';
    var pub = document.createElement('input');
    pub.type = 'checkbox';
    pub.className = 'public-input';
    pub.title = 'Shown to visitors who are not signed in';
    pub.checked = tool.public === true;
    pubTd.appendChild(pub);
    tr.appendChild(pubTd);

    var actTd = document.createElement('td');
    actTd.className = 'row-actions';

    var upBtn = document.createElement('button');
    upBtn.className = 'row-btn'; upBtn.textContent = '\u25b2'; upBtn.title = 'Move up';
    upBtn.addEventListener('click', function() { if (tr.previousElementSibling) tbody.insertBefore(tr, tr.previousElementSibling); });

    var dnBtn = document.createElement('button');
    dnBtn.className = 'row-btn'; dnBtn.textContent = '\u25bc'; dnBtn.title = 'Move down';
    dnBtn.addEventListener('click', function() { if (tr.nextElementSibling) tbody.insertBefore(tr.nextElementSibling, tr); });

    var delBtn = document.createElement('button');
    delBtn.className = 'row-btn del-btn'; delBtn.textContent = '\u2715'; delBtn.title = 'Delete';
    delBtn.addEventListener('click', function() { if (confirm('Remove this tool?')) tr.remove(); });

    actTd.appendChild(upBtn);
    actTd.appendChild(dnBtn);
    actTd.appendChild(delBtn);
    tr.appendChild(actTd);
    return tr;
  }

  initialTools.forEach(function(t) { tbody.appendChild(createRow(t)); });

  document.getElementById('add-btn').addEventListener('click', function() {
    var row = createRow({ name: '', url: '', desc: '', section: '', tag: '', public: false });
    tbody.appendChild(row);
    row.querySelector('input').focus();
  });

  document.getElementById('save-btn').addEventListener('click', async function() {
    var rows  = Array.from(tbody.querySelectorAll('.tool-row'));
    var tools = rows.map(function(tr) {
      var inputs = Array.from(tr.querySelectorAll('input.tool-input'));
      var obj = {
        name:    inputs[0].value.trim(),
        url:     inputs[1].value.trim(),
        desc:    inputs[2].value.trim(),
        section: inputs[3].value.trim(),
        public:  tr.querySelector('input.public-input').checked
      };
      var tag = inputs[4].value.trim();
      if (tag) obj.tag = tag;
      return obj;
    }).filter(function(t) { return t.name || t.url; });

    var statusEl = document.getElementById('status-msg');
    statusEl.textContent = 'Saving\u2026';
    statusEl.className = 'status-msg visible';

    try {
      var res = await fetch('/api/save', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'Kennel' },
        body: JSON.stringify({ tools: tools })
      });
      if (res.ok) {
        statusEl.textContent = 'Saved successfully.';
        statusEl.className = 'status-msg visible success';
      } else {
        var info = {};
        try { info = await res.json(); } catch (e) {}
        if (res.status === 401) { location.href = '/login?next=' + encodeURIComponent('/kennel-admin'); return; }
        statusEl.textContent = (info && info.error ? info.error : 'Server error') + ' \u2014 changes not saved.';
        statusEl.className = 'status-msg visible error';
      }
    } catch (e) {
      statusEl.textContent = 'Network error \u2014 check server.';
      statusEl.className = 'status-msg visible error';
    }
    setTimeout(function() { statusEl.className = 'status-msg'; }, 4000);
  });
</script>
</body>
</html>"""



PANEL_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1.0"/>
  <title>__TITLE__ &mdash; The Kennel</title>
  <!-- Fonts load async (media swap trick) so the page renders immediately even
       if the client can't reach fonts.googleapis.com -->
  <link href="https://fonts.googleapis.com/css2?family=Playfair+Display:wght@700;900&family=Barlow+Condensed:wght@400;600;700&family=Barlow:wght@400;500&display=swap" rel="stylesheet" media="print" onload="this.media='all'"/>
  <noscript><link href="https://fonts.googleapis.com/css2?family=Playfair+Display:wght@700;900&family=Barlow+Condensed:wght@400;600;700&family=Barlow:wght@400;500&display=swap" rel="stylesheet"/></noscript>
  <style>
    :root {
      --wood-dk: #221208; --wood-md: #2e1a0c; --wood-surf: #3d2410; --wood-hi: #5a3818;
      --chain: #6a7a62; --chain-dk: #424e3c; --rust: #6e2006; --rust-lt: #943010;
      --cream: #cec3ae; --cream-dk: #9a8e7a; --card-bg: #1a0e06; --card-sub: #6a5e50;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      min-height: 100vh; font-family: 'Barlow', sans-serif; background-color: var(--wood-dk);
      background-image:
        repeating-linear-gradient(180deg, transparent 0px, transparent 68px, rgba(0,0,0,0.22) 68px, rgba(0,0,0,0.22) 71px),
        linear-gradient(180deg, #261408 0%, #1e0e06 50%, #261408 100%);
    }
    .mesh-overlay {
      position: fixed; inset: 0; pointer-events: none; z-index: 1;
      background-image:
        repeating-linear-gradient(45deg, transparent, transparent 13px, rgba(80,100,72,0.12) 13px, rgba(80,100,72,0.12) 14px),
        repeating-linear-gradient(-45deg, transparent, transparent 13px, rgba(80,100,72,0.12) 13px, rgba(80,100,72,0.12) 14px);
      background-size: 20px 20px;
    }
    .beam {
      height: 14px; background: var(--wood-md); border-top: 1px solid var(--wood-hi);
      border-bottom: 2px solid rgba(0,0,0,0.85); box-shadow: 0 4px 14px rgba(0,0,0,0.7); position: relative; z-index: 3;
    }
    .wrapper { position: relative; z-index: 2; max-width: 420px; margin: 0 auto; padding: 9vh 16px 60px; }
    .panel {
      background: var(--card-bg); border: 1px solid var(--wood-md); outline: 6px solid var(--wood-surf);
      box-shadow: 0 0 0 10px var(--wood-md), 0 0 0 14px var(--wood-dk), 0 18px 55px rgba(0,0,0,0.85);
    }
    .sign { background: var(--wood-md); padding: 16px 22px 14px; border-bottom: 2px solid rgba(0,0,0,0.6); }
    .sign h1 {
      font-family: 'Playfair Display', serif; font-size: 2rem; font-weight: 900; color: var(--cream);
      text-shadow: 1px 1px 0 #0e0602, 0 2px 8px rgba(0,0,0,0.5); letter-spacing: 0.04em; line-height: 1;
    }
    .sign .tagline {
      font-family: 'Barlow Condensed', sans-serif; font-size: 0.62rem; font-weight: 600; letter-spacing: 0.4em;
      text-transform: uppercase; color: rgba(160,148,128,0.45); margin-top: 5px;
    }
    .panel-body { padding: 20px 22px 22px; display: flex; flex-direction: column; gap: 14px; }
    .panel-body h2 { font-family: 'Playfair Display', serif; font-size: 1.15rem; font-weight: 700; color: var(--cream); }
    .panel-body p { font-size: 0.85rem; color: var(--card-sub); line-height: 1.6; }
    .panel-body p.message { color: var(--cream-dk); }
    label {
      display: flex; flex-direction: column; gap: 5px; font-family: 'Barlow Condensed', sans-serif;
      font-size: 0.66rem; font-weight: 700; letter-spacing: 0.26em; text-transform: uppercase; color: var(--cream-dk);
    }
    input[type=text], input[type=password] {
      width: 100%; background: rgba(0,0,0,0.3); border: 1px solid var(--chain-dk); color: var(--cream);
      font-family: 'Barlow', sans-serif; font-size: 1rem; letter-spacing: normal; text-transform: none;
      padding: 9px 10px; outline: none; transition: border-color 0.15s, background 0.15s;
      -webkit-appearance: none; appearance: none; border-radius: 0;
    }
    input:focus { border-color: var(--chain); background: rgba(0,0,0,0.5); }
    .action-btn {
      font-family: 'Barlow Condensed', sans-serif; font-size: 0.75rem; font-weight: 700; letter-spacing: 0.2em;
      text-transform: uppercase; padding: 11px 18px; cursor: pointer; text-align: center; text-decoration: none;
      border: 1px solid var(--rust-lt); color: var(--rust-lt); background: rgba(110,32,6,0.18);
      transition: border-color 0.15s, color 0.15s, background 0.15s;
    }
    .action-btn:hover { background: rgba(110,32,6,0.32); border-color: var(--cream); color: var(--cream); }
    .form-error {
      font-family: 'Barlow Condensed', sans-serif; font-size: 0.8rem; font-weight: 600; letter-spacing: 0.06em;
      color: #c8603a; border: 1px solid rgba(148,48,16,0.45); background: rgba(148,48,16,0.1); padding: 9px 12px;
    }
    .hint { font-size: 0.78rem !important; }
    .links { display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
    .links a {
      font-family: 'Barlow Condensed', sans-serif; font-size: 0.7rem; font-weight: 600; letter-spacing: 0.2em;
      text-transform: uppercase; color: var(--card-sub); text-decoration: none; transition: color 0.15s;
    }
    .links a:hover { color: var(--cream); }
    footer { text-align: center; margin-top: 40px; font-family: 'Barlow Condensed', sans-serif; font-size: 0.62rem; letter-spacing: 0.3em; text-transform: uppercase; color: var(--wood-hi); opacity: 0.3; }
  </style>
</head>
<body>
<div class="mesh-overlay"></div>
<div class="beam"></div>
<div class="wrapper">
  <div class="panel">
    <div class="sign">
      <h1>The Kennel</h1>
      <div class="tagline">Our tools &mdash; one kennel</div>
    </div>
    <div class="panel-body">
__BODY__
    </div>
  </div>
  <footer>The Kennel &mdash; v__VERSION__</footer>
</div>
</body>
</html>"""


def panel_html(title, body) -> str:
    return (PANEL_TEMPLATE.replace("__TITLE__", h(title)).replace("__VERSION__", VERSION)
            .replace("__BODY__", body))


def login_html(error='', username='', next_url='/') -> str:
    err = f'      <div class="form-error" role="alert">{h(error)}</div>\n' if error else ''
    return panel_html('Sign in', f"""      <h2>Sign in</h2>
{err}      <form method="post" action="/login" class="panel-body" style="padding:0">
        <label>Username
          <input type="text" name="username" value="{h(username)}" autocomplete="username"
                 autocapitalize="none" spellcheck="false" required{'' if username else ' autofocus'}/>
        </label>
        <label>Password
          <input type="password" name="password" autocomplete="current-password" required{' autofocus' if username else ''}/>
        </label>
        <input type="hidden" name="next" value="{h(next_url)}"/>
        <button type="submit" class="action-btn">Sign in</button>
      </form>
      <p class="hint">Same account as 321Theater and the other apps.</p>
      <div class="links"><a href="/">&larr; Back to The Kennel</a></div>""")


def message_html(title, message, signed_in=False) -> str:
    out = '<a href="/logout">Sign out</a>' if signed_in else ''
    return panel_html(title, f"""      <h2>{h(title)}</h2>
      <p class="message">{h(message)}</p>
      <div class="links"><a href="/">&larr; Back to The Kennel</a>{out}</div>""")


def user_bar(user, page='home', note=None) -> str:
    """The strip above the header: Sign in, or the user's name + Admin + Sign out."""
    if not AUTH_ON:
        return ''
    parts = [f'<span class="user-note">{h(note)}</span>'] if note else []
    if user is None:
        parts.append('<a class="bar-btn primary" href="/login">Sign in</a>')
    else:
        parts.append(f'<span class="user-name">{h(user["name"])}</span>')
        if user['admin'] and not user['deny'] and page != 'admin':
            parts.append('<a class="bar-btn" href="/kennel-admin">Admin</a>')
        parts.append('<a href="/logout">Sign out</a>')
    return '<div class="user-bar">' + ''.join(parts) + '</div>'


def build_html(tools, show_player=None) -> str:
    """Inject Python config values into the HTML template (__USER_BAR__ is filled per request)."""
    if show_player is None:
        show_player = SHOW_PLAYER
    html = HTML_TEMPLATE
    html = html.replace("__STREAM_URL__",  json.dumps(STREAM_URL if show_player else ""))
    html = html.replace("__STREAM_NAME__", json.dumps(STREAM_NAME if show_player else ""))
    html = html.replace("__SHOW_PLAYER__", "true" if show_player else "false")
    html = html.replace("__VERSION__",     VERSION)
    html = html.replace("__TOOLS__",       json.dumps(tools, ensure_ascii=False))
    return html


def build_settings_html(tools, bar='') -> str:
    note = ('Tick <b>Public</b> to show a tool to visitors who are not signed in; the rest need a sign-in.'
            if AUTH_ON else
            'Sign-in is off, so every tool is shown to everyone. <b>Public</b> matters once sign-in is on.')
    html = SETTINGS_TEMPLATE.replace("__USER_BAR__", bar).replace("__PUBLIC_NOTE__", note)
    html = html.replace("__VERSION__", VERSION)
    return html.replace("__TOOLS__", json.dumps(tools, ensure_ascii=False))


def rebuild_pages():
    """Cache the full dashboard and the signed-out one (public tools only)."""
    tools = load_tools()
    KennelHandler._page = build_html(tools)
    KennelHandler._page_public = build_html(public_tools(tools), SHOW_PLAYER and PLAYER_PUBLIC)


def _table(name):
    return f'"{AUTH_DB_SCHEMA}".{name}'


_reported = {}


def report_unavailable(reason, detail):
    """signin_unavailable, at most once a minute per reason (a dead DB must not flood syslog)."""
    now = time.monotonic()
    if now - _reported.get(reason, -1e9) >= 60:
        _reported[reason] = now
        emit('signin_unavailable', 'error', reason=reason, detail=detail)


_UNSET = object()


class KennelHandler(http.server.BaseHTTPRequestHandler):
    _page = None          # main page cache; rebuilt after every /api/save
    _page_public = None   # the same for signed-out visitors (public tools only)

    # Drop connections that go silent for 10s. Browsers open speculative
    # "preconnect" sockets that never send a request; without a timeout the
    # server would hold them open until the browser gives up (30-70s).
    timeout = 10

    def do_GET(self):
        self._handle('GET')

    def do_POST(self):
        self._handle('POST')

    # ── request plumbing ────────────────────────────────────────
    def _handle(self, method):
        self._db, self.sess, self._cu = None, None, _UNSET
        try:
            try:
                resp = self._route(method, self.path.split('?')[0])
                if AUTH_ON and self.sess is not None:
                    cookie = self._save_session()
                    if cookie:
                        resp[3].append(('Set-Cookie', cookie))
            except AuthUnavailable as e:      # fail closed
                resp = self._error(503, 'Sign-in unavailable', str(e))
            except Exception:
                import traceback
                traceback.print_exc()
                resp = (500, 'text/plain; charset=utf-8', b'Internal server error', [])
            self._respond(*resp)
        finally:
            self._drop_db()

    def _route(self, method, path):
        if method == 'GET':
            if path in ('/', ''):
                return self._dashboard()
            if path == '/kennel-admin':
                return self._admin_page()
            if AUTH_ON and path == '/login':
                return self._login_get()
        elif path == '/api/save':
            return self._save()
        elif AUTH_ON and path == '/login':
            return self._login_post()
        if AUTH_ON and path == '/logout':
            return self._logout()
        return (404, 'text/plain', b'Not found', [])

    def _respond(self, status, content_type, body, headers=()):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        if AUTH_ON:
            self.send_header('Cache-Control', 'no-store')
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def _html(status, text, headers=None):
        return (status, 'text/html; charset=utf-8', text.encode('utf-8'), list(headers or []))

    @staticmethod
    def _json(status, obj):
        return (status, 'application/json', json.dumps(obj, separators=(',', ':')).encode('utf-8'), [])

    @staticmethod
    def _redirect(location, headers=None):
        return (302, 'text/plain; charset=utf-8', b'Redirecting', [('Location', location)] + list(headers or []))

    def _error(self, status, title, message):
        if self.path.startswith('/api/'):
            return self._json(status, {'error': message})
        signed_in = self.sess is not None and self._cu not in (_UNSET, None)
        return self._html(status, message_html(title, message, signed_in))

    def _ip(self):
        return self.client_address[0] if self.client_address else '-'

    def _query(self, key):
        return parse_qs(urlsplit(self.path).query).get(key, [''])[0]

    def _read_body(self, limit):
        length = int(self.headers.get('Content-Length') or 0)
        if length < 0 or length > limit:
            return None
        return self.rfile.read(length)

    def _same_origin(self):
        """POSTs must come from our own pages: Origin (or Referer) host = Host, else our custom header."""
        host = (self.headers.get('Host') or '').strip().lower()
        if not host:
            return False
        for header in ('Origin', 'Referer'):
            value = self.headers.get(header)
            if value:
                return urlsplit(value).netloc.lower() == host
        return self.headers.get('X-Requested-With') == 'Kennel'

    # ── database (sign-in on only) ──────────────────────────────
    def _drop_db(self):
        if self._db is not None:
            try:
                self._db.close()
            except Exception:
                pass
            self._db = None

    def _sql(self, query, args=()):
        try:
            if self._db is None:
                self._db = db_connect()
            cur = self._db.cursor()
            cur.execute(query, args)
            return cur
        except _SHARED_ERRORS as e:
            detail = _first_line(e)
            try:
                with self._db.cursor() as cur:
                    detail = '; '.join(shared_problems(cur)) or detail
            except Exception:
                pass
            report_unavailable('grants', detail)
            raise AuthUnavailable(SIGNIN_UNAVAILABLE) from None
        except (pg.OperationalError, pg.InterfaceError) as e:
            self._drop_db()
            report_unavailable('database', _first_line(e))
            raise AuthUnavailable(DB_UNAVAILABLE) from None

    def _get_user(self, where, value):
        cols = [c.strip() for c in USER_COLS.split(',')]
        row = self._sql(f'SELECT {USER_COLS} FROM {_table("users")} WHERE {where} = %s LIMIT 1',
                        (value,)).fetchone()
        return dict(zip(cols, row)) if row else None

    # ── shared session ──────────────────────────────────────────
    def _cookie_values(self, name):
        found = []
        for header in self.headers.get_all('Cookie') or []:
            for part in header.split(';'):
                key, sep, value = part.strip().partition('=')
                if sep and key.strip() == name:
                    found.append(value.strip().strip('"'))
        return found[:4]

    def _load_session(self):
        """The shared row the `session` cookie names, or a new empty session (never adopt an unknown sid)."""
        for sid in self._cookie_values('session'):
            if not SID_RE.match(sid):
                continue
            row = self._sql(f'SELECT data, expires_at FROM {_table("app_sessions")} WHERE sid = %s',
                            (sid,)).fetchone()
            if not row:
                continue
            if row[1] is None or row[1] < utcnow():
                self._sql(f'DELETE FROM {_table("app_sessions")} WHERE sid = %s', (sid,))
                continue
            try:
                data = json.loads(row[0] or '{}')
            except ValueError:
                data = {}
            return Session(data if isinstance(data, dict) else {}, sid)
        return Session()

    def _save_session(self):
        """Write the session back if it changed; returns the Set-Cookie value or None."""
        s = self.sess
        if not s:
            if s.modified:                    # cleared (user deleted): drop row + cookie
                if not s.new:
                    self._sql(f'DELETE FROM {_table("app_sessions")} WHERE sid = %s', (s.sid,))
                return session_cookie(None)
            return None
        if not (s.modified or s.new):
            return None
        now = utcnow()
        self._sql(f"""INSERT INTO {_table("app_sessions")} (sid, user_id, data, last_seen, expires_at)
                      VALUES (%s, %s, %s, %s, %s)
                      ON CONFLICT (sid) DO UPDATE SET user_id = EXCLUDED.user_id, data = EXCLUDED.data,
                          last_seen = EXCLUDED.last_seen, expires_at = EXCLUDED.expires_at""",
                  (s.sid, s.get('user_id') if isinstance(s.get('user_id'), int) else None,
                   json.dumps(dict(s), default=str), now,
                   now + timedelta(seconds=SESSION_LIFETIME_S)))
        return session_cookie(s.sid)

    def _access(self, uid, username, v, fresh=False):
        """(deny message or None, admin) for a user with verdict v: the old rule's, or with
        APP_ACCESS_ENFORCE=1 321Theater's answer instead (never kept in the session)."""
        old = v.get('deny'), bool(v.get('admin'))
        if old[0] and not access_gate.enforce:
            return old
        try:
            answer = access_gate.decide(uid, username, old_admin=old[1], fresh=fresh)
        except app_access.AccessUnavailable as e:
            raise AuthUnavailable(SIGNIN_UNAVAILABLE if isinstance(e.__cause__, _SHARED_ERRORS)
                                  else DB_UNAVAILABLE) from None
        if answer is None:
            return old
        if answer.allowed:
            return None, answer.is_admin
        return CHANGE_PASSWORD if answer.reason == 'must_change_password' else NO_ACCESS, False

    def _user(self):
        """The signed-in user with Kennel's own verdict, or None. Re-reads the user every 5 min;
        321Theater's answer is at most 30 s old."""
        if self._cu is not _UNSET:
            return self._cu
        if self.sess is None:
            self.sess = self._load_session()
        s, user = self.sess, None
        uid = s.get('user_id')
        if isinstance(uid, int) and not isinstance(uid, bool) and 0 < uid < 2 ** 31:
            v = s.get('kennel')
            fresh = (isinstance(v, dict) and v.get('uid') == uid and isinstance(v.get('at'), (int, float))
                     and 0 <= time.time() - v['at'] <= RECHECK_S)
            if not fresh:
                u = self._get_user('id', uid)
                if u is None:                 # account deleted: the shared session is void everywhere
                    s.clear()
                    s.modified = True
                    v = None
                else:
                    v = s['kennel'] = verdict(u)
                    s.modified = True
            if v:
                username = str(s.get('username') or '')
                deny, admin = self._access(uid, username, v)
                user = {'id': uid, 'username': username, 'name': str(v.get('name') or ''),
                        'deny': deny, 'operate': bool(v.get('operate')), 'admin': admin}
        self._cu = user
        return user

    def _refuse(self, reason, status, message, user=None):
        emit('request_refused', 'warning', reason=reason, path=self.path.split('?')[0],
             user=user['username'] if user else None, ip=self._ip())
        return self._error(status, 'Not allowed', message)

    def _require(self, level, api=False):
        """None when the signed-in user may do `level` ('view', 'admin', 'save'), else the response."""
        user = self._user()
        if user is None:
            if api:
                return self._json(401, {'error': 'sign in required'})
            nxt = self.path if self.path.startswith('/') else '/'
            return self._redirect('/login?next=' + quote(nxt, safe=''))
        if user['deny']:
            return self._refuse('no_access', 403, user['deny'], user)
        if level in ('admin', 'save') and not user['admin']:
            return self._refuse('admin_only', 403, 'Only administrators can change The Kennel.', user)
        if level == 'save' and not user['operate']:
            return self._refuse('read_only', 403, 'Your account is read-only.', user)
        return None

    # ── pages ───────────────────────────────────────────────────
    def _dashboard(self):
        if not AUTH_ON:
            return self._html(200, KennelHandler._page.replace('__USER_BAR__', '', 1))
        note = None
        try:
            user = self._user()
        except AuthUnavailable as e:          # still show the public tools; sign-in just can't happen
            user, note, self.sess = None, str(e), None
        if user is not None and user['deny']:
            note = user['deny']
        page = KennelHandler._page if user is not None and not user['deny'] else KennelHandler._page_public
        return self._html(200, page.replace('__USER_BAR__', user_bar(user, note=note), 1))

    def _admin_page(self):
        bar = ''
        if AUTH_ON:
            denied = self._require('admin')
            if denied:
                return denied
            bar = user_bar(self._user(), page='admin')
        return self._html(200, build_settings_html(load_tools(), bar))

    def _save(self):
        user = None
        if AUTH_ON:
            denied = self._require('save', api=True)
            if denied:
                return denied
            user = self._user()
            if not self._same_origin():
                return self._refuse('cross_origin', 403, 'bad request origin', user)
        try:
            length = int(self.headers.get('Content-Length', 0))
            body   = json.loads(self.rfile.read(length).decode('utf-8'))
            tools  = body.get('tools', [])
            if not isinstance(tools, list):
                raise ValueError('tools must be a list')
            save_tools(tools)
            rebuild_pages()
            emit('admin_save', user=user['username'] if user else None, ip=self._ip(),
                 tools=len(tools), public=len(public_tools(tools)))
            return (200, 'application/json', b'{"ok":true}', [])
        except Exception as e:
            return self._json(500, {'error': str(e)})

    # ── sign in / out ───────────────────────────────────────────
    def _login_get(self):
        nxt = safe_next(self._query('next'))
        user = self._user()
        if user is not None and not user['deny']:
            return self._redirect(nxt)
        return self._html(200, login_html(next_url=nxt))

    def _login_post(self):
        ip = self._ip()
        origin = self.headers.get('Origin')
        host = (self.headers.get('Host') or '').strip().lower()
        if origin and urlsplit(origin).netloc.lower() != host:       # login CSRF
            return self._refuse('cross_origin', 403, 'bad request origin')
        raw = self._read_body(16384)
        if raw is None:
            return self._html(413, login_html('Request too large.'))
        form = parse_qs(raw.decode('utf-8', 'replace'), keep_blank_values=True)
        username = form.get('username', [''])[0].strip()[:150]
        password = form.get('password', [''])[0]
        nxt = safe_next(form.get('next', [''])[0])
        if rate_limited(ip):
            emit('rate_limited', 'warning', user=_clean(username), ip=ip)
            return self._html(429, login_html('Too many sign-in attempts. Wait a minute and try again.',
                                              username, nxt))
        self.sess = self._load_session()
        user = self._get_user('username', username) if username else None
        ok = check_password_hash(user['password_hash'] if user else DUMMY_HASH, password) and user is not None
        if not ok:
            emit('login_failed', 'warning', user=_clean(username), ip=ip)
            return self._html(401, login_html('Invalid username or password.', username, nxt))
        v = verdict(user)
        deny, _ = self._access(user['id'], user['username'], v, fresh=True)
        if deny:
            reason = 'must_change_password' if deny == CHANGE_PASSWORD else 'no_access'
            emit('login_refused', 'warning', user=user['username'], ip=ip, reason=reason)
            return self._html(403, login_html(deny, username, nxt))
        if not self.sess.new:                 # fixation defence: the old id is gone, a new one minted
            self._sql(f'DELETE FROM {_table("app_sessions")} WHERE sid = %s', (self.sess.sid,))
        s = self.sess = Session()
        s.update(user_id=user['id'], username=user['username'], display_name=v['name'],
                 user_role=user['role'], role=user['role'],      # both keys: the family reads either
                 is_readonly=bool(user.get('is_readonly')), is_app_user=bool(user.get('is_app_user')),
                 is_app_admin=bool(user.get('is_app_admin')), _role_checked_at=time.time(),
                 _permanent=True, kennel=v)
        s.modified = True
        self._cu = None
        emit('login_ok', user=user['username'], ip=ip)
        return self._redirect(nxt)

    def _logout(self):
        name = None
        try:
            s = self._load_session()
            name = s.get('username')
            if not s.new:
                self._sql(f'DELETE FROM {_table("app_sessions")} WHERE sid = %s', (s.sid,))
        except AuthUnavailable:
            pass                              # still drop the cookie in this browser
        self.sess = None
        if name:
            emit('logout', user=_clean(name), ip=self._ip())
        return self._redirect('/login', [('Set-Cookie', session_cookie(None))])

    def log_message(self, fmt, *args):
        print(f"  {self.address_string()} — {fmt % args}")


def main():
    configure()
    load_tools()
    rebuild_pages()

    def _stop(signum, frame):
        raise KeyboardInterrupt
    try:
        signal.signal(signal.SIGTERM, _stop)       # systemd stops the service with SIGTERM
    except (ValueError, AttributeError):
        pass

    # ThreadingHTTPServer handles each connection in its own daemon thread,
    # so one slow or idle client (e.g. a browser preconnect socket that never
    # sends a request) can no longer block every other visitor. It also sets
    # allow_reuse_address, so fast restarts don't hit 'Address already in use'.
    with ThreadingHTTPServer((HOST, PORT), KennelHandler) as httpd:
        addr = "http://localhost" + (f":{PORT}" if PORT != 80 else "")
        print(f"The Kennel v{VERSION} is running at {addr}")
        print(f"  Admin:  {addr}/kennel-admin")
        print("Press Ctrl-C to stop.\n", flush=True)
        emit('startup', version=VERSION, port=PORT, signin='on' if AUTH_ON else 'off')
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped.")
        finally:
            emit('shutdown', version=VERSION)
            syslog_flush()


if __name__ == "__main__":
    main()

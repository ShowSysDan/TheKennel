# The Kennel

**Version 1.3.0**

A small Python dashboard that gathers all of our production tools into one
place ("our tools — one kennel"). Serves a card grid grouped by section, with
built-in search, an inline stream player for DPC Radio, and a web-based admin
editor. No dependencies beyond the Python 3 standard library — except that the
optional family sign-in (see [Authentication](#authentication)) needs the
PostgreSQL driver `psycopg2`, imported only when sign-in is turned on.

## Files

| File        | Purpose                                                            |
|-------------|--------------------------------------------------------------------|
| `kennel.py` | The server: config, HTML templates, and HTTP handler.              |
| `app_access.py` | Moves sign-in from the old rule to 321Theater's answer (see [Who may use The Kennel](#who-may-use-the-kennel)). Used only when sign-in is on; the same file is in each app of the family. |
| `theater_access.py` | 321Theater's client file, copied unchanged. Don't edit it. |
| `data.json` | The tool list. Created automatically on first run; edited via the admin page. |
| `.env`      | Per-machine settings (sign-in database, syslog). Created and completed automatically on startup; not in git. |
| `tests/`    | `test_kennel.py`: unit and server tests; `test_app_access.py`: unit tests of `app_access.py` (stdlib `unittest`). |

## Running

```bash
sudo python3 kennel.py
```

Port 80 requires root on Linux/macOS (Administrator on Windows). Host, port,
and the stream player are configured in the `SERVER CONFIG` and
`STREAM PLAYER CONFIG` blocks at the top of `kennel.py`. `KENNEL_PORT` and
`KENNEL_HOST` (environment or `.env`) override the port and host without
editing the file, e.g. `KENNEL_PORT=8080 python3 kennel.py`.

- Dashboard: `http://<host>/`
- Admin editor: `http://<host>/kennel-admin` — add, edit, reorder, and delete
  tools, and tick **Public** on the ones signed-out visitors may see; changes
  are written to `data.json` and take effect immediately.

### Settings (`.env`)

On every start Kennel creates `.env` next to `kennel.py` if it is missing and
appends any setting it doesn't contain yet, each with a comment explaining it.
It never changes a line that is already there (a key that is present but
commented out counts as present), and it keeps the file at mode 600 because
`DATABASE_URL` holds a password. Values in the process environment (e.g. a
systemd `Environment=` line) win over `.env`.

| Key | Default written | Meaning |
|-----|-----------------|---------|
| `AUTH_DB_SCHEMA` | `shared` | Schema holding the family's `users` and `app_sessions` tables. Empty = no sign-in. |
| `DATABASE_URL` | *(empty)* | `postgresql://user:pass@host:5432/db`. Sign-in turns on once this is filled in. |
| `SESSION_COOKIE_SECURE` | *(commented)* | `1` = the sign-in cookie is only sent over HTTPS. |
| `SESSION_COOKIE_DOMAIN` | *(commented)* | e.g. `.example.org` to share the sign-in with apps on other host names. |
| `SYSLOG_HOST` | *(empty)* | Syslog server (e.g. FetchLog) for Kennel's events. Empty = off. |
| `SYSLOG_PORT` | `514` | Its UDP port. |
| `APP_ACCESS_ENFORCE` | `0` | `1` = 321Theater decides who may use The Kennel; `0` = the old rule does. See [Who may use The Kennel](#who-may-use-the-kennel). |
| `APP_URL` | *(empty)* | The Kennel's address (`http://…` or `https://…`), shown in 321Theater → Connected Apps. Optional. |
| `KENNEL_PORT` / `KENNEL_HOST` | *(not written)* | Override `PORT` / `HOST` from the config block. |

### Updating

An install is updated with `git pull` and a restart of the service, nothing
else:

```bash
cd /path/to/TheKennel && git pull && sudo systemctl restart kennel   # or however the service is named
```

Everything a new version needs happens on startup: new settings are appended
to `.env` (existing values untouched), and if sign-in is configured but
`psycopg2` is missing, Kennel tries `python3 -m pip install psycopg2-binary`
once. If that fails too (for example on a Debian/Raspberry Pi OS system Python
that refuses pip installs), Kennel prints what to run —
`sudo apt install python3-psycopg2` — and **refuses to start** rather than run
without sign-in.

## Authentication

The Kennel uses the family's shared sign-in (same accounts and same session as
321Theater, QSYSRadio, Leash and the other apps). It is **off** until both
`AUTH_DB_SCHEMA` and `DATABASE_URL` are set; with either empty The Kennel works
exactly as before 1.2.0 (no login, everyone sees and edits everything). With
`AUTH_DB_SCHEMA` set but `DATABASE_URL` empty — the state right after an update —
the startup log warns that sign-in is not on yet.

To turn it on, fill in `DATABASE_URL` in `.env` (the database that holds the
`shared` schema; the role needs `SELECT` on `shared.users` and
`SELECT, INSERT, UPDATE, DELETE` on `shared.app_sessions`) and restart.
Kennel never creates or alters anything in that schema; if a table or grant is
missing it logs the exact `GRANT` needed and sign-in answers 503.

**Who sees what**

| Visitor | Dashboard `/` | `/kennel-admin` and saving |
|---------|---------------|----------------------------|
| Signed out | Only tools marked **Public**, plus a **Sign in** button. The stream player only if `PLAYER_PUBLIC = True` (config block). | Sent to the sign-in page (API: `401`). |
| Signed in, no access to The Kennel (or a pending password change) | Same as signed out, with a note why. | `403`. |
| User | Every tool and the player. | `403`. |
| Administrator | Every tool, plus an **Admin** button. | Allowed — unless `is_readonly`, which can open the editor but not save. |

Non-public tools never reach a signed-out browser: the page, its embedded JSON
and the player URL are all built from the filtered list. Tools without a
`public` flag (everything from before 1.2.0) count as not public. While sign-in
is off the flag is ignored and every tool shows.

### Who may use The Kennel

When it starts with sign-in on, The Kennel puts itself in 321Theater's list of
apps (key `the-kennel`). `APP_ACCESS_ENFORCE` says who decides:

| | `0`, observe (default) | `1`, enforce |
|---|---|---|
| May use The Kennel | `is_app_user`, `is_app_admin` or role `admin` | **App User or App Admin**, and **selected for The Kennel** in 321Theater → Settings → Connected Apps; not locked or waiting for approval |
| Administrator | `is_app_admin` or role `admin` | **App Admin**, and selected |
| Takes effect | Within 5 minutes | Within 30 seconds |
| 321Theater gives no answer | The old rule decides | Nobody gets in: public tools only, everything else 503 |

In observe mode nothing changes for anybody; the log says who enforce would
refuse. In enforce mode the role `admin` alone no longer opens The Kennel or
makes an administrator: those people need App User or App Admin, and access. A
read-only user can't save in either mode.

To switch over:

1. Update 321Theater to 3.110.0 or later. If The Kennel has its own database
   role, the database owner runs once (with your role):

   ```sql
   GRANT USAGE ON SCHEMA shared TO kennel;
   GRANT SELECT ON shared.app_access_check TO kennel;
   GRANT SELECT, INSERT, UPDATE ON shared.app_registry TO kennel;
   ```

   Don't give it write rights on `app_access` or `users`.
2. Update and restart The Kennel. Without step 1 sign-in keeps working, and the
   log has `access_not_registered`.
3. In 321Theater, open **Settings → Connected Apps → The Kennel** and select its
   users.
4. Watch the log for `access_would_refuse` and `access_would_lose_admin` until
   only people who should lose access are left.
5. Set `APP_ACCESS_ENFORCE=1` in `.env` and restart. To undo, set it back to `0`
   and restart.

**Sessions.** The `session` cookie holds only a random id of a row in
`shared.app_sessions` (HttpOnly, SameSite=Lax, 12 hours, slid forward when the
session is saved). Signing in here therefore signs you in to the other family
apps on the same host — **cookies ignore ports**, so Kennel on port 80 and
apps on ports 5000, 5300, … share one sign-in — and signing out here signs you
out of all of them. Set `SESSION_COOKIE_DOMAIN` (e.g. `.example.org`) only if
apps on *different host names* should share it too; set
`SESSION_COOKIE_SECURE=1` once Kennel is served over HTTPS only. Kennel keeps
its own verdict (the old rule) under the session key `kennel` and re-reads the
user from the database every 5 minutes, so flags written by a sister app are
never trusted. 321Theater's answer is never kept in the session.

**Safety.** 15 sign-in attempts per minute per IP; same work for unknown users
as for wrong passwords; `next=` only to local paths; POSTs from other sites are
refused (Origin/Referer must match, or the page's `X-Requested-With: Kennel`
header). Database calls use a 5 s connect timeout and a 5 s statement timeout,
so a dead database never hangs a request; while it is unreachable Kennel fails
closed (public tools only, everything else 503). Passwords are checked with a
built-in, Werkzeug-compatible verifier (`scrypt` and `pbkdf2` hashes).

## Syslog events

With `SYSLOG_HOST` set, Kennel sends its events to that server as RFC 5424
over UDP (facility local0, app-name `kennel`, MSGID = the event name), as plain
`key=value` text, e.g.

```
<132>1 2026-12-08T09:14:03.120Z kennelhost kennel 812 login_failed - event=login_failed user=bob ip=10.0.0.5
```

The same line is printed to the console (journal). Sending never holds up a
request: events go through a small capped queue to one background thread; if
the queue is full events are dropped, and network errors are ignored.

| Event | Severity | Fields | When |
|-------|----------|--------|------|
| `startup` | info | `version`, `port`, `signin` (on/off) | The server started. |
| `shutdown` | info | `version` | The server stopped (Ctrl-C or SIGTERM). |
| `login_ok` | info | `user`, `ip` | Someone signed in. |
| `login_failed` | warning | `user`, `ip` | Wrong password or unknown user (the password is never logged). |
| `login_refused` | warning | `user`, `ip`, `reason` (`no_access` / `must_change_password`) | Right password, but the account may not use The Kennel. |
| `logout` | info | `user`, `ip` | Someone signed out. |
| `rate_limited` | warning | `user`, `ip` | More than 15 sign-in attempts in a minute from one IP. |
| `signin_unavailable` | error | `reason` (`database` / `grants`), `detail` | The database can't be reached, or the shared tables/grants are missing (at most once a minute per reason). |
| `admin_save` | info | `user`, `ip`, `tools`, `public` | The tool list was saved (`user` is absent while sign-in is off). |
| `request_refused` | warning | `reason` (`cross_origin` / `admin_only` / `read_only` / `no_access`), `path`, `user`, `ip` | A request was refused. |
| `access_mode` | info | `mode` (`observe` / `enforce`) | The server started with sign-in on. |
| `access_would_refuse` | warning | `user`, `uid`, `reason` | Observe: 321Theater would refuse this user (at most every 10 minutes per user). |
| `access_would_lose_admin` | warning | `user`, `uid`, `reason` | Observe: this administrator would be an ordinary user. |
| `access_refused` | warning | `user`, `uid`, `reason` (`no_access` / `not_app_user` / `locked` / `pending` / `must_change_password` / `unknown`) | Enforce: 321Theater refused this user (at most once a minute per user). |
| `access_unavailable` | error (observe: warning) | `reason`, `detail` | The access check got no answer. |
| `access_not_registered` | error (observe: warning) | `detail` | The Kennel could not put itself in 321Theater's list, or `APP_URL` is not a web address and was left out. |

## Tests

```bash
python3 -m unittest discover tests -v
# with the sign-in tests (needs the family database and its test users):
KENNEL_TEST_DATABASE_URL=postgresql://app:app@localhost:5432/family python3 -m unittest discover tests -v
# and the tests of 321Theater's answer (a throw-away database only: they add and delete users):
KENNEL_TEST_DATABASE_URL=... KENNEL_TEST_ADMIN_DATABASE_URL=postgresql://owner:pw@localhost:5432/family \
    python3 -m unittest discover tests -v
```

The server tests run a copy of the server in a temporary directory with its
own `data.json`, so the real one is never touched.

## Troubleshooting history: intermittent 30–70 second page hangs (fixed in 1.1.0)

### Symptom

Sometimes the page would not load at all, then 30–70 seconds later it would
suddenly finish loading and work fine. The service daemon showed no errors, and
port 80 never actually closed.

### Root cause

Versions before 1.1.0 used `socketserver.TCPServer`, which is
**single-threaded**: it handles exactly one connection at a time, and the
request handler had **no read timeout**.

Modern browsers (Chrome, Edge, etc.) open speculative "preconnect" TCP
connections to speed up anticipated navigation. These sockets connect but may
never send an HTTP request. The old server would `accept()` one of these empty
connections and then block forever waiting for a request line — and while it
was blocked, **every other connection sat unanswered in the kernel's listen
queue**. The page finally loaded when the browser gave up on its idle socket
(browsers drop unused preconnects after roughly 30–60 seconds), which matches
the observed 30–70 second hangs exactly.

This is also why the daemon log was clean and port 80 appeared healthy: nothing
crashed and the port never closed. The kernel kept accepting and queueing
connections — the Python process was simply stuck reading a socket that would
never speak. The same stall could be triggered by any slow or half-open client:
a port scanner, a monitoring probe that only checks TCP connect (e.g. an Uptime
Kuma TCP monitor), or a flaky Wi-Fi client.

The bug was reproduced by opening a raw TCP socket to the server without
sending anything: all other requests timed out until that socket was closed,
after which they completed in ~10 ms.

### Fix (1.1.0)

1. **Threaded server** — `http.server.ThreadingHTTPServer` replaces
   `socketserver.TCPServer`. Each connection is handled in its own daemon
   thread, so one slow or silent client can no longer block anyone else.
   (`ThreadingHTTPServer` also sets `allow_reuse_address`, preserving the
   fast-restart fix from before.)
2. **Per-connection timeout** — the handler now sets `timeout = 10`, so a
   connection that sends nothing for 10 seconds is closed instead of held
   open indefinitely. Reaped connections show up in the log as
   `Request timed out` lines — those are harmless preconnects/probes being
   cleaned up, not errors.
3. **Consistent `Content-Length` on every response** (including 404s and API
   errors), so clients never wait on a response whose end they can't detect.
4. **Non-blocking web fonts** — the Google Fonts stylesheet now loads
   asynchronously. Previously it was render-blocking, so a client machine
   without internet access (common on the production network) would show a
   blank page until the fonts request timed out. The page now renders
   immediately with fallback fonts and upgrades when/if the fonts arrive.

## Version history

| Version | Changes |
|---------|---------|
| 1.3.0   | Connects to 321Theater's Connected Apps (3.110+): The Kennel registers itself, and with `APP_ACCESS_ENFORCE=1` 321Theater decides who may use it and who is an administrator. Default `0`: the old rule still decides and the log says who would be refused. New settings `APP_ACCESS_ENFORCE`, `APP_URL`; new files `app_access.py`, `theater_access.py`; `access_*` events. |
| 1.2.0   | Family sign-in (shared `session` cookie and `shared.app_sessions` rows; off unless `AUTH_DB_SCHEMA` and `DATABASE_URL` are set). Per-tool **Public** flag: signed-out visitors see only public tools and a Sign in button; Admin button for admins only; `/kennel-admin` and saving need an admin who isn't read-only. Syslog events (RFC 5424/UDP). Settings in a self-completing `.env`; `KENNEL_PORT`/`KENNEL_HOST`; tests. |
| 1.1.0   | Fixed intermittent 30–70 s page hangs: threaded HTTP server, 10 s idle-connection timeout, `Content-Length` on all responses, async font loading. Version shown in page footers and startup banner. |
| 1.0.x   | Initial single-file server: card grid with sections and search, inline stream player with pre-buffering, `/kennel-admin` editor, `data.json` persistence, `SO_REUSEADDR` restart fix. |

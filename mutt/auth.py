"""Usernames, sign-in codes (6 digits, or 4 for older accounts), sessions and brute-force protection.

A 4-digit PIN only has 10,000 possibilities, so every guess is expensive
(scrypt + server-side pepper) and misses are limited at three levels:

- per account *and* source (IP, or IPv6 /64): 5 free misses, then an
  exponential back-off. Someone guessing from one place hits this first.
- per account from everywhere: 40 misses in a day closes it to new devices
  until they age out, so many sources can't guess through it either. A
  4-digit guess (older accounts, planet codes) stops at 10 misses a day.
  Browsers that have signed in to the account before carry a device cookie
  and skip this one, so the owner isn't locked out by someone else's guessing.
- per source across all accounts (in memory).

A planet shared with "Code" has its own code, set by its owner and never
their sign-in code. Wrong planet codes follow the same rules, counted
separately (share_failures), so they can't lock the owner out.
"""
import collections
import hashlib
import hmac
import ipaddress
import re
import secrets
import threading
import time

from . import db, p256

SESSION_COOKIE = 'mutt_session'
SESSION_TTL = 60 * 60 * 24 * 30
USERNAME_RE = re.compile(r'^[a-z0-9][a-z0-9_.-]{0,22}[a-z0-9]$')
# Sign-in codes: new ones are 6 digits; 4-digit codes made before that keep working.
PIN_RE = re.compile(r'^[0-9]{4}(?:[0-9]{2})?$')
NEW_PIN_RE = re.compile(r'^[0-9]{6}$')
# A planet's own code (for Code sharing) stays 4 digits.
CODE_RE = re.compile(r'^[0-9]{4}$')
# Codes people pick most often that the rules below don't already catch.
COMMON_PINS = {
    '123321', '654456', '112233', '332211', '111222', '222111', '102030', '147258', '258369', '369258',
    '159357', '357159', '147852', '258456', '852456', '456852', '789456', '456789', '987654', '159753',
    '753951', '951753', '135790', '246810', '696969', '420420', '520520', '131313', '007007', '010203',
}
RESERVED = {
    'admin', 'administrator', 'all', 'api', 'assets', 'bundles', 'drawers', 'everything',
    'help', 'login', 'logout', 'me', 'mutt', 'null', 'root', 'search', 'settings',
    'signup', 'support', 'system', 'undefined',
}
FREE_ATTEMPTS = 5
FAILURE_WINDOW = 24 * 60 * 60
ACCOUNT_LIMIT = 40  # one source can make at most ~35 misses a day, so it never reaches this alone
# A 4-digit guess can only open a 4-digit code (an older account, or a planet's
# code), where 10,000 tries cover every code, so those stop much sooner.
SHORT_LIMIT = 10
# Getting back in (11b). A trusted person's yes opens the way only after this
# wait, so every device of the account hears of it and can cancel first.
VOUCH_WAIT = 24 * 60 * 60
VOUCH_ASK_TTL = 7 * 24 * 60 * 60     # an ask nobody answered ends
VOUCH_OPEN_FOR = 7 * 24 * 60 * 60    # after the wait, how long the way stays open
DEVICE_ASK_TTL = 10 * 60             # a new device asking a signed-in one
TRUSTED_MOST = 5
ASK_TAKES = 0.25                    # seconds every ask takes, whether or not the name exists (writing one takes longer than not)
ASK_WRITE_MOST = 3.0               # seconds a real name's ask may wait for the database; later, dropped unseen (never landing after a cancel)
ASKS_OPEN_MOST = 3                   # open asks of one kind per account; more are dropped unseen
DEVICE_COOKIE = 'mutt_device'
DEVICE_TTL = 400 * 24 * 60 * 60  # the longest browsers keep a cookie

_pepper = None
_dummy_salt = secrets.token_bytes(16)


def _key():
    global _pepper
    if _pepper is None:
        _pepper = db.secret_key()
    return _pepper


def hash_pin(pin, salt):
    peppered = hmac.new(_key(), pin.encode(), hashlib.sha256).digest()
    return hashlib.scrypt(peppered, salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


def new_pin_hash(pin):
    salt = secrets.token_bytes(16)
    return hash_pin(pin, salt), salt


def check_pin(pin, salt, expected):
    return hmac.compare_digest(hash_pin(pin, salt), expected)


def burn_time(pin):
    """Do the same work as a real check so unknown usernames aren't faster."""
    hash_pin(pin, _dummy_salt)


# ---------------------------------------------------------------- getting back in

# A recovery key: 16 letters and digits in four groups (80 bits), from an
# alphabet with nothing that reads as something else (no I, L, O or U).
KEY_ALPHABET = '0123456789ABCDEFGHJKMNPQRSTVWXYZ'
KEY_LENGTH = 16
RESET_LINK_TTL = 3 * 24 * 60 * 60
NAME_MAX = 40


def new_recovery_key():
    raw = ''.join(secrets.choice(KEY_ALPHABET) for _ in range(KEY_LENGTH))
    return '-'.join(raw[i:i + 4] for i in range(0, KEY_LENGTH, 4))


def normalize_key(value):
    """A key as typed (any case, spaces or dashes, O for 0, I or L for 1) as
    its 16 characters, or '' if it can't be one."""
    raw = re.sub(r'[\s\-_.]', '', str(value or '')).upper()
    raw = raw.translate(str.maketrans({'O': '0', 'I': '1', 'L': '1', 'U': 'V'}))
    return raw if len(raw) == KEY_LENGTH and all(c in KEY_ALPHABET for c in raw) else ''


def new_key_hash(key):
    salt = secrets.token_bytes(16)
    return hash_pin('key:' + normalize_key(key), salt), salt


def try_key(conn, user, key, ip):
    """Check a recovery key under the same lockout rules as a code (its misses
    count with wrong codes). Returns None when it's right, else a failure."""
    raw = normalize_key(key)

    def ok():
        if not raw or not user['recovery_hash']:
            burn_time(raw)
            return False
        return check_pin('key:' + raw, user['recovery_salt'], user['recovery_hash'])
    failure, _ = _guarded(conn, 'login_failures', user['id'], ip, ok)
    if failure and failure[0] == 401:
        return 401, "That key isn't right.", {}
    return failure


def new_reset_token():
    """A one-time link's secret, and the hash that's stored."""
    token = secrets.token_urlsafe(24)
    return token, _token_hash(token)


def reset_token_hash(token):
    return _token_hash(token or '')


def clean_name(value):
    """A display name: any words someone wants to be called, or None."""
    name = re.sub(r'\s+', ' ', str(value or '')).strip()
    name = ''.join(c for c in name if c.isprintable())
    return name[:NAME_MAX] or None


def normalize_username(value):
    return (value or '').strip().lower().lstrip('@')


def username_problem(name):
    if len(name) < 2:
        return 'Usernames need at least 2 characters.'
    if len(name) > 24:
        return 'Usernames can be up to 24 characters.'
    if not USERNAME_RE.match(name):
        return 'Use letters, numbers, dots, dashes or underscores.'
    if name in RESERVED:
        return 'That username is reserved.'
    return None


def lock_seconds(failed):
    if failed < FREE_ATTEMPTS:
        return 0
    return min(3600, 30 * 2 ** (failed - FREE_ATTEMPTS))


class RateLimiter:
    """Sliding-window counter kept in memory."""

    def __init__(self, limit, window):
        self.limit = limit
        self.window = window
        self.hits = collections.defaultdict(collections.deque)
        self.lock = threading.Lock()

    def _trim(self, key, now):
        q = self.hits[key]
        while q and q[0] <= now - self.window:
            q.popleft()
        return q

    def retry_after(self, key):
        now = time.time()
        with self.lock:
            q = self._trim(key, now)
            if len(q) >= self.limit:
                return max(1, int(q[0] + self.window - now))
            return 0

    def hit(self, key):
        now = time.time()
        with self.lock:
            self._trim(key, now).append(now)
            if len(self.hits) > 10000:
                for stale in [k for k, q in self.hits.items() if not q or q[-1] <= now - self.window]:
                    del self.hits[stale]


login_failures_by_ip = RateLimiter(limit=30, window=15 * 60)
signups_by_ip = RateLimiter(limit=10, window=60 * 60)


def _token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


SEND_PREFIX = 'mutt-'


def new_send_key():
    """The Share menu key: long and random, so it needs no lockout. Only its hash is kept."""
    return SEND_PREFIX + secrets.token_urlsafe(24)


def send_key_hash(key):
    return _token_hash(key)


def send_key_user(conn, key):
    """Whose Share menu key this is, or None."""
    key = (key or '').strip()
    if key.lower().startswith('bearer '):
        key = key[7:].strip()
    if not key.startswith(SEND_PREFIX) or len(key) > 100:
        return None
    row = conn.execute('SELECT u.* FROM send_keys k JOIN users u ON u.id = k.user_id WHERE k.key_hash = ?',
                       (_token_hash(key),)).fetchone()
    if row:
        conn.execute('UPDATE send_keys SET used_at = ? WHERE key_hash = ?', (time.time(), _token_hash(key)))
    return row


def session_key(token):
    """Stable, non-secret id for a session (what unlocks are tied to)."""
    return _token_hash(token or '')


def source_key(ip):
    """Who is guessing, as a peppered hash: the IP, or its /64 for IPv6
    (one connection usually owns a whole /64)."""
    try:
        addr = ipaddress.ip_address(ip)
        if addr.version == 6 and not addr.ipv4_mapped:
            ip = str(ipaddress.ip_network(f'{ip}/64', strict=False).network_address)
        elif addr.version == 6:
            ip = str(addr.ipv4_mapped)
    except ValueError:
        pass
    return hmac.new(_key(), (ip or '').encode(), hashlib.sha256).hexdigest()[:32]


# Checks of one account's code run one at a time, so a burst of parallel
# guesses can't all slip past the counts before any is recorded.
_account_locks = [threading.Lock() for _ in range(64)]


def try_pin(conn, user, pin, ip, device=None):
    """Check a PIN against an account with the shared lockout rules.

    Returns None on success, else (status, message, extra) for an HttpError.
    `device` is the browser's device cookie when signing in to this account.
    """
    ok = lambda: check_pin(pin, user['pin_salt'], user['pin_hash'])
    limit = SHORT_LIMIT if len(pin) == 4 else ACCOUNT_LIMIT
    failure, _ = _guarded(conn, 'login_failures', user['id'], ip, ok, device, limit)
    return failure


def share_salt(owner_id):
    """Every planet of one owner hashes its code with the same salt, so one
    guess is one hash however many planets they have. The pepper is what
    keeps these 4 digits from being looked up."""
    return hashlib.sha256(f'mutt-planet-code:{int(owner_id)}'.encode()).digest()[:16]


def share_hash(owner_id, code):
    return hash_pin(code, share_salt(owner_id))


def try_share_code(conn, owner, code, ip):
    """Check a planet code against all of `owner`'s Code planets, with the
    same kind of limits as signing in but counted apart, so guessing a
    planet's code can't lock its owner out of their account.

    Returns (failure, ids): failure as in `try_pin`, ids the planets it opens.
    """
    def opens():
        digest = share_hash(owner['id'], code)
        rows = conn.execute("SELECT id, share_hash FROM drawers WHERE user_id = ? AND visibility = 'pin' "
                            'AND share_hash IS NOT NULL', (owner['id'],)).fetchall()
        return [r['id'] for r in rows if hmac.compare_digest(bytes(r['share_hash']), digest)]
    return _guarded(conn, 'share_failures', owner['id'], ip, opens, limit=SHORT_LIMIT)


def _guarded(conn, table, user_id, ip, check, device=None, limit=ACCOUNT_LIMIT):
    """Run `check` (truthy when the code is right) under the lockout rules,
    counting misses in `table` (login_failures or share_failures)."""
    source = source_key(ip)
    with _account_locks[user_id % len(_account_locks)]:
        now = time.time()
        cutoff = now - FAILURE_WINDOW
        failed, last = conn.execute(
            f'SELECT COUNT(*), MAX(at) FROM {table} WHERE user_id = ? AND source = ? AND at > ?',
            (user_id, source, cutoff)).fetchone()
        wait = last + lock_seconds(failed) - now if failed else 0
        if wait <= 0 and not known_device(conn, user_id, device):
            recent = conn.execute(
                f'SELECT at FROM {table} WHERE user_id = ? AND at > ? ORDER BY at DESC LIMIT ?',
                (user_id, cutoff, limit)).fetchall()
            if len(recent) >= limit:
                wait = recent[-1][0] + FAILURE_WINDOW - now
        if wait > 0:
            wait = int(wait) + 1
            return (429, f'Too many wrong codes. Try again in {format_wait(wait)}.', {'retryAfter': wait}), None
        result = check()
        if not result:
            conn.execute(f'INSERT INTO {table} (user_id, source, at) VALUES (?, ?, ?)', (user_id, source, now))
            login_failures_by_ip.hit(ip)
            failed += 1
            lock = lock_seconds(failed)
            if lock:
                return (429, f'Too many wrong codes. Try again in {format_wait(lock)}.', {'retryAfter': lock}), None
            left = FREE_ATTEMPTS - failed
            return (401, "That code isn't right.", {'attemptsLeft': left if left <= 2 else None}), None
        conn.execute(f'DELETE FROM {table} WHERE user_id = ? AND source = ?', (user_id, source))
    return None, result


def known_device(conn, user_id, token, by_code=False):
    """`by_code`: only a device that signed in with the code (never one let in by an ask)."""
    if not token or len(token) > 100:
        return False
    return bool(conn.execute('SELECT 1 FROM devices WHERE device_hash = ? AND user_id = ?' + (' AND by_ask = 0' if by_code else ''),
                             (_token_hash(token), user_id)).fetchone())


def device_hash(token):
    return _token_hash(token) if token and len(token) <= 100 else None


def remember_device(req, conn, user_id, by_ask=False):
    """Mark this browser as one that has signed in to the account.
    Returns the Set-Cookie header to send (the cookie is refreshed each time)."""
    token = req.cookie(DEVICE_COOKIE)
    if not token or not re.fullmatch(r'[\w-]{20,100}', token):
        token = secrets.token_urlsafe(32)
    conn.execute('INSERT OR REPLACE INTO devices (device_hash, user_id, seen_at, by_ask) VALUES (?, ?, ?, ?)',
                 (_token_hash(token), user_id, time.time(), 1 if by_ask else 0))
    return cookie_header(req, token, max_age=DEVICE_TTL, name=DEVICE_COOKIE)


def format_wait(seconds):
    if seconds < 90:
        return f'{seconds} seconds'
    if seconds < 5400:
        return f'{round(seconds / 60)} minutes'
    return f'{round(seconds / 3600)} hours'


def create_session(conn, user_id):
    token = secrets.token_urlsafe(32)
    now = time.time()
    conn.execute(
        'INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)',
        (_token_hash(token), user_id, now, now + SESSION_TTL),
    )
    return token


def session_user(conn, token):
    """Returns (user_row, refreshed) for a valid session token, else (None, False)."""
    if not token or len(token) > 100:
        return None, False
    now = time.time()
    row = conn.execute(
        'SELECT s.expires_at, u.* FROM sessions s JOIN users u ON u.id = s.user_id '
        'WHERE s.token_hash = ? AND s.expires_at > ?',
        (_token_hash(token), now),
    ).fetchone()
    if not row:
        return None, False
    refreshed = False
    if row['expires_at'] - now < SESSION_TTL / 2:
        conn.execute('UPDATE sessions SET expires_at = ? WHERE token_hash = ?',
                     (now + SESSION_TTL, _token_hash(token)))
        refreshed = True
    return row, refreshed


def end_session(conn, token):
    if token:
        conn.execute('DELETE FROM sessions WHERE token_hash = ?', (_token_hash(token),))


def end_other_sessions(conn, user_id, keep_token):
    conn.execute('DELETE FROM sessions WHERE user_id = ? AND token_hash != ?',
                 (user_id, _token_hash(keep_token or '')))
    drop_other_keys(conn, user_id, keep_token)


# ---------------------------------------------------------------- fingerprint keys (5f, inside the app only)

# The Mac keeps a key behind Touch ID; Mutt keeps its public half (device_keys) and signs in
# whoever signs a challenge it gave out in the last KEY_CHALLENGE_TTL seconds, once.
KEY_CHALLENGE_TTL = 60
KEY_CHALLENGE_PREFIX = 'mutt-key-sign-in.'   # what a key signs always starts so, so it signs nothing else of Mutt's
KEY_CHALLENGES_MAX = 2000                    # waiting at once, from everyone together
KEY_CHALLENGES_PER_PLACE = 20                # a minute, from one place (its address), so one place can't use up the rest
KEYS_PER_ACCOUNT = 20
key_challenges_by_ip = RateLimiter(limit=KEY_CHALLENGES_PER_PLACE, window=60)


def key_id(public_key):
    return hashlib.sha256(bytes(public_key)).hexdigest()[:32]


def keep_key(conn, user_id, public_key, token):
    """Keep a key's public half (65 bytes, x963) for `user_id`, tied to this sign-in. Returns its id,
    or None when another account keeps it."""
    kid, now = key_id(public_key), time.time()
    owner = conn.execute('SELECT user_id FROM device_keys WHERE key_id = ?', (kid,)).fetchone()
    if owner and owner[0] != user_id:
        return None   # kept for another account: never moved (a public key is no secret), never shared
    conn.execute('INSERT INTO device_keys (key_id, user_id, public_key, made_at, session_hash) VALUES (?, ?, ?, ?, ?) '
                 'ON CONFLICT(key_id) DO UPDATE SET session_hash = excluded.session_hash',
                 (kid, user_id, bytes(public_key), now, _token_hash(token)))
    conn.execute('DELETE FROM device_keys WHERE user_id = ? AND key_id NOT IN (SELECT key_id FROM device_keys '
                 'WHERE user_id = ? ORDER BY COALESCE(used_at, made_at) DESC LIMIT ?)', (user_id, user_id, KEYS_PER_ACCOUNT))
    return kid


def drop_other_keys(conn, user_id, keep_token=None):
    """A new code: every Mac's key but the one that came with `keep_token` (none: every key) goes."""
    conn.execute('DELETE FROM device_keys WHERE user_id = ? AND (session_hash IS NULL OR session_hash != ?)',
                 (user_id, _token_hash(keep_token) if keep_token else ''))


def new_key_challenge(conn):
    """A challenge for a key to sign, or None when too many are waiting."""
    now = time.time()
    conn.execute('DELETE FROM key_challenges WHERE made_at < ?', (now - KEY_CHALLENGE_TTL,))
    if conn.execute('SELECT COUNT(*) FROM key_challenges').fetchone()[0] >= KEY_CHALLENGES_MAX:
        return None
    challenge = KEY_CHALLENGE_PREFIX + secrets.token_urlsafe(32)
    conn.execute('INSERT INTO key_challenges (challenge_hash, made_at) VALUES (?, ?)', (_token_hash(challenge), now))
    return challenge


def take_key_challenge(conn, challenge):
    """Is `challenge` one Mutt gave out, unused and fresh? It is used up either way."""
    if not isinstance(challenge, str) or not challenge.startswith(KEY_CHALLENGE_PREFIX) or len(challenge) > 200:
        return False
    digest = _token_hash(challenge)
    row = conn.execute('SELECT made_at FROM key_challenges WHERE challenge_hash = ?', (digest,)).fetchone()
    if not row:
        return False
    conn.execute('DELETE FROM key_challenges WHERE challenge_hash = ?', (digest,))
    return time.time() - row[0] <= KEY_CHALLENGE_TTL


def try_device_key(conn, user, kid, challenge, signature, ip, device=None):
    """Check a signed challenge under the same lockout rules as a code (its misses count with
    wrong codes). Returns None when it signs in, else a failure as in `try_pin`."""
    tried = []
    def ok():
        tried.append(1)
        fresh = take_key_challenge(conn, challenge)
        row = conn.execute('SELECT public_key FROM device_keys WHERE key_id = ? AND user_id = ?',
                           (str(kid or '')[:64], user['id'])).fetchone()
        return bool(fresh and row and p256.verify(bytes(row[0]), challenge.encode(), signature))
    failure, _ = _guarded(conn, 'login_failures', user['id'], ip, ok, device)
    # (leftovers-4) a key tried and refused is said so even when its miss starts a lockout (counted all the same): the
    # Mac lets go of a refused key at once, so a dropped key's touches never go on locking the code
    if failure and (failure[0] == 401 or tried):
        return 401, 'Not recognised.', {}
    if failure and failure[0] == 429:   # (leftovers-4) no code was typed: the wait is said as the key route's own
        wait = failure[2].get('retryAfter') or 60
        return 429, f'Too many tries. Wait {format_wait(wait)} and try again.', {'retryAfter': wait}
    return failure


def key_signed_in(conn, kid, token):
    conn.execute('UPDATE device_keys SET used_at = ?, session_hash = ? WHERE key_id = ?', (time.time(), _token_hash(token), kid))


def prune_sessions(conn):
    conn.execute('DELETE FROM sessions WHERE expires_at < ?', (time.time(),))
    conn.execute('DELETE FROM unlocks WHERE expires_at < ?', (time.time(),))
    conn.execute('DELETE FROM drawer_unlocks WHERE expires_at < ?', (time.time(),))
    conn.execute('DELETE FROM share_failures WHERE at < ?', (time.time() - FAILURE_WINDOW,))
    conn.execute('DELETE FROM login_failures WHERE at < ?', (time.time() - FAILURE_WINDOW,))
    conn.execute('DELETE FROM devices WHERE seen_at < ?', (time.time() - DEVICE_TTL,))
    conn.execute('DELETE FROM vouches WHERE asked_at < ?', (time.time() - 30 * 24 * 60 * 60,))
    conn.execute('DELETE FROM ask_failures WHERE at < ?', (time.time() - FAILURE_WINDOW,))


def cookie_header(req, token, max_age=SESSION_TTL, name=SESSION_COOKIE):
    parts = [f'{name}={token}', 'Path=/', 'HttpOnly', 'SameSite=Lax', f'Max-Age={max_age}']
    if req.is_secure:
        parts.append('Secure')
    return ('Set-Cookie', '; '.join(parts))


def clear_cookie_header(req):
    return cookie_header(req, '', max_age=0)


def pin_problem(pin):
    """Why a new sign-in code is too easy to guess, or None if it's fine."""
    if not NEW_PIN_RE.match(pin):
        return 'Your code needs to be 6 digits.'
    if len(set(pin)) == 1:
        return 'One digit over and over is too easy to guess. Mix them up.'
    steps = {(int(b) - int(a)) % 10 for a, b in zip(pin, pin[1:])}
    if steps in ({1}, {9}):
        return 'A run of digits in order is too easy to guess.'
    for size in (2, 3):  # 121212, 123123
        if pin == pin[:size] * (6 // size):
            return 'A repeating pattern is too easy to guess.'
    if pin in COMMON_PINS or pin == pin[::-1] and len(set(pin)) <= 2:
        return 'That code is one lots of people pick. Try another.'
    for year in (pin[:4], pin[2:]):  # 1990xx, xx1990: a birth year with a month or day
        if 1940 <= int(year) <= 2039:
            return 'Codes with a year in them are easy to guess. Try another.'
    return None


def ask_token():
    """(token for the asker, its hash to keep, the three digits both sides see)."""
    token = secrets.token_urlsafe(32)
    return token, _token_hash(token), match_digits(token)


def match_digits(token):
    return '%03d' % (int.from_bytes(hashlib.sha256(('mutt-ask:' + token).encode()).digest()[:4], 'big') % 1000)


def ask_hash(token):
    return _token_hash(token) if token and len(token) <= 100 else None

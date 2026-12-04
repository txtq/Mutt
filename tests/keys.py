"""The keys suite (tests/keys.sh): p256.py against published vectors, then the three routes'
rules on a made-up account. The signing here is the test's own (Mutt only ever checks)."""
import base64, hashlib, http.cookiejar, json, os, secrets, sqlite3, sys, urllib.error, urllib.request

sys.path.insert(0, os.getcwd())
from mutt import p256

SP = sys.argv[1]
B = 'http://localhost:' + os.environ.get('MUTT_TEST_PORT', '8099')
DB = os.path.join(SP, 'data', 'mutt.db')


def rule(what, got, should):
    print(f'rule holds: {what} -> no' if got == should else f'RULE BROKEN: {what} (got {got}, should be {should})')


# ---- the curve: RFC 6979 A.2.5 (NIST P-256, SHA-256), its key and two signatures
D = 0xC9AFA9D845BA75166B5C215767B1D6934E50C3DB36E89B127B8A622B120F6721
Q = (0x60FED4BA255A9D31C961EB74C6356D68C049B8923B61FA6CE669622E60F29FB6,
     0x7903FE1008B8BC99A41AE9E95628BC64F2F1B20C2D7E9F5177A3C294D4462299)
VECTORS = [(b'sample', 0xEFD48B2AACB6A8FD1140DD9CD45E81D69D2C877B56AAF991C34D0EA84EAF3716,
            0xF7CB1C942D657C41D436C7A1B6E29F65F3E900DBB9AFF4064DC4AB2F843ACDA8),
           (b'test', 0xF1ABB023518351CD71D881567B1EA663ED3EFCF6C5132B354F28D3B0B7D38367,
            0x019F4113742A2B14BD25926B49C649155F267E60D3814B4C0CC84250E46F0083)]
raw = lambda r, s: r.to_bytes(32, 'big') + s.to_bytes(32, 'big')


def der(r, s):
    def i(v):
        b = v.to_bytes(33, 'big').lstrip(b'\0')
        b = b'\0' + b if b[0] & 0x80 else b
        return b'\x02' + bytes([len(b)]) + b
    body = i(r) + i(s)
    return b'\x30' + bytes([len(body)]) + body


print('the vectors\' key is d·G:', p256.multiply(D) == Q)
for m, r, s in VECTORS:
    print(f'vector "{m.decode()}": right {p256.verify(p256.x963(Q), m, raw(r, s))}, as DER {p256.verify(p256.x963(Q), m, der(r, s))}, '
          f'other words {p256.verify(p256.x963(Q), m + b"!", raw(r, s))}, s changed {p256.verify(p256.x963(Q), m, raw(r, s ^ 1))}, '
          f'-s (n-s) {p256.verify(p256.x963(Q), m, raw(r, p256.N - s))}')
m, r, s = VECTORS[0]
print('r = 0, s = n, a point off the curve:', p256.verify(p256.x963(Q), m, raw(0, s)), p256.verify(p256.x963(Q), m, raw(r, p256.N)),
      p256.public_key(p256.x963((Q[0], Q[1] ^ 1))))


def sign(d, message):
    e = int.from_bytes(hashlib.sha256(message).digest(), 'big') % p256.N
    while True:
        k = secrets.randbelow(p256.N - 1) + 1
        r = p256.multiply(k)[0] % p256.N
        s = pow(k, -1, p256.N) * (e + r * d) % p256.N
        if r and s:
            return base64.b64encode(raw(r, s)).decode()


def pub(d):
    return base64.b64encode(p256.x963(p256.multiply(d))).decode()


# ---- the routes
class Browser:
    def __init__(self, where='10.0.0.1'):
        self.jar = http.cookiejar.CookieJar()
        self.open = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar)).open
        self.where = where

    def call(self, method, path, body=None, app=True):
        head = {'Content-Type': 'application/json', 'X-Mutt': '1', 'X-Forwarded-For': self.where}
        if app:
            head['X-Mutt-App'] = '1'
        req = urllib.request.Request(B + path, json.dumps(body or {}).encode(), head, method=method)
        try:
            with self.open(req) as res:
                return res.status, json.loads(res.read() or b'{}')
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read() or b'{}')

    def challenge(self):
        return self.call('POST', '/api/auth/key/challenge')[1].get('challenge')

    def key_in(self, user, kid, d, challenge=None, signed=None):
        challenge = challenge or self.challenge()
        sig = sign(d, (signed or challenge).encode())
        return self.call('POST', '/api/auth/key/login', {'username': user, 'keyId': kid, 'challenge': challenge, 'signature': sig})


def db():
    c = sqlite3.connect(DB)
    c.isolation_level = None
    return c


owner = Browser('10.0.1.1')
print('signup:', owner.call('POST', '/api/auth/signup', {'username': 'keyholder', 'pin': '204857'})[0])
d1, d2 = secrets.randbelow(p256.N - 1) + 1, secrets.randbelow(p256.N - 1) + 1
print('keep a key, outside the app (expect 404):', owner.call('POST', '/api/auth/key', {'publicKey': pub(d1), 'pin': '204857'}, app=False)[0])
print('keep a key that is no key (expect 400):', owner.call('POST', '/api/auth/key', {'publicKey': base64.b64encode(p256.x963((Q[0], Q[1] ^ 1))).decode(), 'pin': '204857'})[0])
print('keep a key, signed out (expect 401):', Browser().call('POST', '/api/auth/key', {'publicKey': pub(d1), 'pin': '204857'})[0])
rule('a sign-in keeps a key without the code', owner.call('POST', '/api/auth/key', {'publicKey': pub(d1)})[0], 400)
rule('a sign-in keeps a key with a wrong code', owner.call('POST', '/api/auth/key', {'publicKey': pub(d1), 'pin': '999991'})[0], 403)
status, said = owner.call('POST', '/api/auth/key', {'publicKey': pub(d1), 'pin': '204857'})
kid = said.get('keyId')
print('keep a key, with the code:', status, 'its id is its key\'s:', kid == hashlib.sha256(p256.x963(p256.multiply(d1))).hexdigest()[:32])
print('a challenge, outside the app (expect 404):', owner.call('POST', '/api/auth/key/challenge', app=False)[0])
mac = Browser('10.0.2.1')
c = mac.challenge()
print('a challenge lasts (seconds):', mac.call('POST', '/api/auth/key/challenge')[1].get('seconds'))
status, said = mac.key_in('keyholder', kid, d1, c)
print('signed challenge (expect 200):', status, said.get('user', {}).get('username'))
print('then signed in as:', mac.call('GET', '/api/me')[1].get('user', {}).get('username'))
rule('a challenge used twice signs in', Browser('10.0.3.1').key_in('keyholder', kid, d1, c)[0], 401)
rule('a key not kept for the account signs in', Browser('10.0.3.2').key_in('keyholder', kid, d2)[0], 401)
old = Browser('10.0.3.3')
c = old.challenge()
db().execute('UPDATE key_challenges SET made_at = made_at - 61')
rule('a challenge older than its life signs in', old.key_in('keyholder', kid, d1, c)[0], 401)
rule('a challenge Mutt never gave signs in', Browser('10.0.3.4').key_in('keyholder', kid, d1, 'mutt-key-sign-in.' + secrets.token_urlsafe(32))[0], 401)
rule('a signature over other words signs in', Browser('10.0.3.5').key_in('keyholder', kid, d1, signed='mutt-key-sign-in.other')[0], 401)
other = Browser('10.0.1.2')
other.call('POST', '/api/auth/signup', {'username': 'keyless', 'pin': '304958'})
rule('someone else\'s key signs in to another account', Browser('10.0.3.6').key_in('keyless', kid, d1)[0], 401)
rule('a key signs in outside the app', Browser('10.0.3.7').call('POST', '/api/auth/key/login', {'username': 'keyholder', 'keyId': kid, 'challenge': mac.challenge(), 'signature': ''}, app=False)[0], 404)

# misses count with wrong codes: one place, five wrong keys, then even the right key waits
guess = Browser('10.0.4.1')
print('wrong keys from one place:', [guess.key_in('keyholder', kid, d2)[0] for _ in range(5)])
rule('the right key gets past a lockout its misses made', guess.key_in('keyholder', kid, d1)[0], 429)
rule('a right code gets past a lockout key misses made', guess.call('POST', '/api/auth/login', {'username': 'keyholder', 'pin': '204857'})[0], 429)
print('the right key from another place (expect 200):', Browser('10.0.4.2').key_in('keyholder', kid, d1)[0])

# signing out keeps the key; a key one account keeps is never moved to another
print('signed out:', mac.call('POST', '/api/auth/logout')[0], 'the key still signs in (expect 200):', mac.key_in('keyholder', kid, d1)[0])
print('another account keeps the same key (expect 409):', other.call('POST', '/api/auth/key', {'publicKey': pub(d1), 'pin': '304958'})[0],
      'and it still signs in its own (expect 200):', Browser('10.0.5.1').key_in('keyholder', kid, d1)[0])
flood = Browser('10.0.5.2')
print('challenges from one place in a minute, the 20th and 21st:', [flood.call('POST', '/api/auth/key/challenge')[0] for _ in range(21)][-2:])

# a new code: this Mac's key stays, every other Mac's goes
one, two = Browser('10.0.6.1'), Browser('10.0.6.2')
d1, d2 = secrets.randbelow(p256.N - 1) + 1, secrets.randbelow(p256.N - 1) + 1   # two Macs of its own
one.call('POST', '/api/auth/signup', {'username': 'twomacs', 'pin': '405869'})
k1 = one.call('POST', '/api/auth/key', {'publicKey': pub(d1), 'pin': '405869'})[1].get('keyId')
two.call('POST', '/api/auth/login', {'username': 'twomacs', 'pin': '405869'})
k2 = two.call('POST', '/api/auth/key', {'publicKey': pub(d2), 'pin': '405869'})[1].get('keyId')
print('a new code:', one.call('POST', '/api/me/pin', {'current': '405869', 'next': '516970'})[0])
print('this Mac\'s key after a new code (expect 200):', Browser('10.0.6.3').key_in('twomacs', k1, d1)[0])
rule('another Mac\'s key signs in after a new code', Browser('10.0.6.4').key_in('twomacs', k2, d2)[0], 401)

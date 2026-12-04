"""ECDSA over NIST P-256 with SHA-256: checking a signature, nothing else (5f).

The Mac app keeps a key in its Secure Enclave behind Touch ID and signs a
challenge Mutt gives it; Mutt keeps only the public half and checks the
signature here. Standard library only: plain integers, Jacobian points.
This never signs and holds no secret, so taking the same time for every
input is not needed here.
"""
import hashlib

P = 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff
A = P - 3
B = 0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b
N = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551
G = (0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296,
     0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5)


def on_curve(point):
    x, y = point
    return 0 <= x < P and 0 <= y < P and (y * y - (x * x * x + A * x + B)) % P == 0


def _double(p):
    if p is None:
        return None
    x, y, z = p
    if y == 0:
        return None
    delta = z * z % P
    gamma = y * y % P
    beta = x * gamma % P
    alpha = 3 * (x - delta) * (x + delta) % P
    x3 = (alpha * alpha - 8 * beta) % P
    z3 = ((y + z) * (y + z) - gamma - delta) % P
    y3 = (alpha * (4 * beta - x3) - 8 * gamma * gamma) % P
    return x3, y3, z3


def _add(p, q):
    if p is None:
        return q
    if q is None:
        return p
    x1, y1, z1 = p
    x2, y2, z2 = q
    z1z1, z2z2 = z1 * z1 % P, z2 * z2 % P
    u1, u2 = x1 * z2z2 % P, x2 * z1z1 % P
    s1, s2 = y1 * z2 * z2z2 % P, y2 * z1 * z1z1 % P
    if u1 == u2:
        return _double(p) if s1 == s2 else None
    h = (u2 - u1) % P
    i = 4 * h * h % P
    j = h * i % P
    r = 2 * (s2 - s1) % P
    v = u1 * i % P
    x3 = (r * r - j - 2 * v) % P
    y3 = (r * (v - x3) - 2 * s1 * j) % P
    z3 = ((z1 + z2) * (z1 + z2) - z1z1 - z2z2) * h % P
    return x3, y3, z3


def _affine(p):
    if p is None:
        return None
    x, y, z = p
    zi = pow(z, -1, P)
    zi2 = zi * zi % P
    return x * zi2 % P, y * zi2 * zi % P


def _twice(k1, p1, k2, p2):
    """k1·p1 + k2·p2 (Shamir's trick), in Jacobian points."""
    both = _add(p1, p2)
    out = None
    for bit in range(max(k1.bit_length(), k2.bit_length()) - 1, -1, -1):
        out = _double(out)
        a, b = (k1 >> bit) & 1, (k2 >> bit) & 1
        if a and b:
            out = _add(out, both)
        elif a:
            out = _add(out, p1)
        elif b:
            out = _add(out, p2)
    return out


def multiply(k, point=G):
    """k·point in affine form, or None for the point at infinity (for tests and checking keys)."""
    return _affine(_twice(k % N, (point[0], point[1], 1), 0, None))


def public_key(data):
    """A public key as CryptoKit gives it (x963: 04‖x‖y, 65 bytes; or raw x‖y, 64 bytes) → (x, y), or None."""
    if not isinstance(data, (bytes, bytearray)):
        return None
    if len(data) == 65 and data[0] == 4:
        data = data[1:]
    if len(data) != 64:
        return None
    point = int.from_bytes(data[:32], 'big'), int.from_bytes(data[32:], 'big')
    return point if on_curve(point) else None


def x963(point):
    return b'\x04' + point[0].to_bytes(32, 'big') + point[1].to_bytes(32, 'big')


def _der(data):
    """A DER ECDSA signature (SEQUENCE of two INTEGERs) → (r, s), or None."""
    def integer(at):
        if at + 2 > len(data) or data[at] != 2:
            return None, at
        size = data[at + 1]
        if size < 1 or size > 33 or at + 2 + size > len(data):
            return None, at
        return int.from_bytes(data[at + 2:at + 2 + size], 'big'), at + 2 + size
    if len(data) < 8 or data[0] != 0x30 or data[1] != len(data) - 2:
        return None
    r, at = integer(2)
    s, at = integer(at) if r is not None else (None, at)
    return (r, s) if s is not None and at == len(data) else None


def signature(data):
    """A signature as CryptoKit gives it (raw r‖s, 64 bytes) or as DER → (r, s), or None."""
    if not isinstance(data, (bytes, bytearray)):
        return None
    if len(data) == 64:
        return int.from_bytes(data[:32], 'big'), int.from_bytes(data[32:], 'big')
    return _der(bytes(data))


def verify_digest(point, digest, r, s):
    """Does (r, s) sign the 32-byte SHA-256 `digest` under the public key `point`?"""
    if point is None or not on_curve(point) or not (1 <= r < N and 1 <= s < N) or len(digest) != 32:
        return False
    e = int.from_bytes(digest, 'big') % N
    w = pow(s, -1, N)
    found = _affine(_twice(e * w % N, (G[0], G[1], 1), r * w % N, (point[0], point[1], 1)))
    return found is not None and found[0] % N == r


def verify(public, message, sig):
    """`public` and `sig` as bytes (see public_key and signature), `message` the bytes signed."""
    point, rs = public_key(public), signature(sig)
    if point is None or rs is None:
        return False
    return verify_digest(point, hashlib.sha256(message).digest(), *rs)

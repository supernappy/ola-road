#!/usr/bin/env python3
"""olaid — program identity for Ola.

A pure-Python Ed25519 (RFC 8032) implementation, standard library
only. On the old internet, identity was an account on someone else's
platform. In Ola, a program's identity is a keypair it holds itself:
it signs its testimony, and anyone can check — no platform in
between, nobody to ask permission.
"""
import hashlib, json, os

b = 256
q = 2 ** 255 - 19
l = 2 ** 252 + 27742317777372353535851937790883648493


def _H(m):
    return hashlib.sha512(m).digest()


def _inv(x):
    return pow(x, q - 2, q)


d = -121665 * _inv(121666) % q
I = pow(2, (q - 1) // 4, q)


def _xrecover(y):
    xx = (y * y - 1) * _inv(d * y * y + 1) % q
    x = pow(xx, (q + 3) // 8, q)
    if (x * x - xx) % q != 0:
        x = (x * I) % q
    if x % 2 != 0:
        x = q - x
    return x


By = 4 * _inv(5) % q
B = [_xrecover(By), By]


def _edwards(P, Q):
    x1, y1 = P
    x2, y2 = Q
    t = d * x1 * x2 * y1 * y2 % q
    x3 = (x1 * y2 + x2 * y1) * _inv(1 + t) % q
    y3 = (y1 * y2 + x1 * x2) * _inv(1 - t) % q
    return [x3, y3]


def _scalarmult(P, e):
    if e == 0:
        return [0, 1]
    Q = _scalarmult(P, e // 2)
    Q = _edwards(Q, Q)
    if e & 1:
        Q = _edwards(Q, P)
    return Q


def _bit(h, i):
    return (h[i // 8] >> (i % 8)) & 1


def _encodeint(y):
    return y.to_bytes(32, "little")


def _encodepoint(P):
    x, y = P
    bits = [(y >> i) & 1 for i in range(b - 1)] + [x & 1]
    return bytes(sum(bits[i * 8 + j] << j for j in range(8))
                 for i in range(b // 8))


def _decodeint(s):
    return int.from_bytes(s, "little")


def _decodepoint(s):
    y = sum(2 ** i * _bit(s, i) for i in range(0, b - 1))
    x = _xrecover(y)
    if x & 1 != _bit(s, b - 1):
        x = q - x
    return [x, y]


def _Hint(m):
    h = _H(m)
    return sum(2 ** i * _bit(h, i) for i in range(2 * b))


def _secret_expand(sk):
    h = _H(sk)
    a = 2 ** (b - 2) + sum(2 ** i * _bit(h, i) for i in range(3, b - 2))
    return h, a


def publickey(sk):
    """sk: 32 secret bytes -> 32 public bytes."""
    _, a = _secret_expand(sk)
    return _encodepoint(_scalarmult(B, a))


def sign(msg, sk, pk):
    """Deterministic Ed25519 signature (64 bytes)."""
    h, a = _secret_expand(sk)
    r = _Hint(h[b // 8:b // 4] + msg)
    R = _scalarmult(B, r)
    S = (r + _Hint(_encodepoint(R) + pk + msg) * a) % l
    return _encodepoint(R) + _encodeint(S)


def checkvalid(sig, msg, pk):
    if len(sig) != 64 or len(pk) != 32:
        return False
    try:
        R = _decodepoint(sig[:32])
        A = _decodepoint(pk)
        S = _decodeint(sig[32:])
    except Exception:
        return False
    if S >= l:
        return False
    h = _Hint(sig[:32] + pk + msg)
    return _scalarmult(B, S) == _edwards(R, _scalarmult(A, h))


def fingerprint(pk):
    """Short, human-holdable name for a key."""
    return "ola:" + hashlib.sha256(pk).hexdigest()[:16]


_IDENTITY_PATH = os.environ.get(
    "OLA_IDENTITY",
    os.path.join(os.path.dirname(os.path.abspath(__file__)),
                 ".ola", "identity.json"))


def load_identity():
    """Load this installation's program identity, creating it on
    first use. The secret never leaves the file; only the public
    key and signatures travel."""
    if os.path.exists(_IDENTITY_PATH):
        with open(_IDENTITY_PATH) as f:
            data = json.load(f)
        return bytes.fromhex(data["secret"]), \
            bytes.fromhex(data["public"])
    sk = os.urandom(32)
    pk = publickey(sk)
    os.makedirs(os.path.dirname(_IDENTITY_PATH), exist_ok=True)
    with open(_IDENTITY_PATH, "w") as f:
        json.dump({"secret": sk.hex(), "public": pk.hex()}, f)
    return sk, pk

#!/usr/bin/env python3
"""olagen — the Genologos stone (Ola v1.3).

Oxytricha trifallax inherits its genome scrambled, in fragments,
plus RNA templates from a parent nucleus that is then destroyed.
What is inherited is not just the information but the means of
reorganizing it.

Mapped onto Ola: a program travels as scrambled, encrypted fragments
(mixed with decoys, like the ~95% Oxytricha eliminates) plus a signed
TEMPLATE — held separately — that says which fragments are real, in
what order, and how to unscramble them. Fragments alone are noise.
The template reassembles the program and proves the rebuild is
byte-identical to what the author signed. A different template over
the same fragments assembles a different program: inheritance
includes an editor.

The stone also lives inside the language: `scatter(path)` and
`assemble(fragments, template)` are gated builtins in ola3 (grant
files; assemble also grant identity), inert during check, receipted
as powers, and testified-not-repeated under replay. Fragments are
signed records, so they ride the road as a fifth sync collection —
a hostile road can withhold noise, but it learns nothing from it.
Templates never sync: the template is the secret.

Honest limits, stated up front:
- This is distribution secrecy, not execution secrecy. Whoever holds
  a template can assemble and read the program.
- A one-use template deletes itself after assembly, but nothing can
  stop its holder copying it first. The deletion is a norm the tool
  enforces on itself, not a physical law.
- The cryptography is ordinary (keystream XOR + HMAC + Ed25519 via
  olaid). The new thing is making fragments+template a native way a
  program exists and is inherited, not new math.
- Key/template custody is the real problem, as always: lose the
  template, lose the program (the fragments are noise forever).

Usage:
  olagen.py scatter <prog.ola> [--decoys N] [--one-use]
      -> prog.fragments.json (publishable) + prog.template.json (secret)
  olagen.py assemble <fragments.json> <template.json> [--one-use] [-o out.ola]
  olagen.py demo                 -> full proof run in a temp dir
"""
import hashlib, hmac, json, os, secrets, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import olaid  # noqa: E402  (Ed25519 identity, already part of Ola)


# ---------------------------------------------------------------- core
def _keystream(key, frag_id, n):
    out, counter = b"", 0
    while len(out) < n:
        out += hmac.new(key, frag_id.encode() + counter.to_bytes(4, "big"),
                        hashlib.sha256).digest()
        counter += 1
    return out[:n]


def _xor(data, stream):
    return bytes(a ^ b for a, b in zip(data, stream))


def _fragments_payload(fragments, digest):
    """What the author signs over a fragments doc: the source hash
    plus a hash of the canonical fragment set, so the published doc
    itself is testimony — verifiable on the road, at the door."""
    canon = json.dumps(fragments, sort_keys=True).encode()
    return f"genologos-fragments|{digest}|" \
           f"{hashlib.sha256(canon).hexdigest()}".encode()


def fragments_name(doc):
    """Stable record name for a fragments doc (its sync filename)."""
    canon = json.dumps(doc["fragments"], sort_keys=True).encode()
    return hashlib.sha256(canon).hexdigest()[:24]


def template_id(template_doc):
    """Short name for one signed template (rides in receipts)."""
    sig = bytes.fromhex(template_doc["signature"])
    return hashlib.sha256(sig).hexdigest()[:16]


def scatter(source: bytes, decoys=12, one_use=False):
    """Split source into line fragments, encrypt + shuffle, add decoys.
    Returns (fragments_doc, template_doc). The template is the secret;
    the fragments doc is safe to publish anywhere."""
    key = secrets.token_bytes(32)
    lines = source.splitlines(keepends=True)
    frags, order = {}, []
    for line in lines:
        fid = secrets.token_hex(8)
        frags[fid] = _xor(line, _keystream(key, fid, len(line))).hex()
        order.append(fid)
    for _ in range(decoys):  # eliminated material: indistinguishable noise
        fid = secrets.token_hex(8)
        junk = secrets.token_bytes(secrets.randbelow(40) + 8)
        frags[fid] = _xor(junk, _keystream(key, fid, len(junk))).hex()
    shuffled = list(frags.items())
    secrets.SystemRandom().shuffle(shuffled)
    digest = hashlib.sha256(source).hexdigest()
    sk, pk = olaid.load_identity()
    manifest = f"genologos|{digest}|{len(order)}".encode()
    frag_map = dict(shuffled)
    fragments_doc = {
        "kind": "ola-fragments", "version": 1,
        "author": olaid.fingerprint(pk), "pubkey": pk.hex(),
        "source_sha256": digest, "count": len(order),
        "fragments": frag_map,
        "sig": olaid.sign(_fragments_payload(frag_map, digest),
                          sk, pk).hex(),
    }
    template_doc = {
        "kind": "ola-template", "version": 1,
        "key": key.hex(), "order": order,
        "source_sha256": digest,
        "signature": olaid.sign(manifest, sk, pk).hex(),
        "author": olaid.fingerprint(pk),
        "one_use": bool(one_use),
    }
    return fragments_doc, template_doc


def verify_fragments_doc(doc):
    """True iff the fragments doc's own signature holds — the check
    the road makes at the door and clients repeat on import."""
    try:
        pk = bytes.fromhex(doc["pubkey"])
        sig = bytes.fromhex(doc["sig"])
        payload = _fragments_payload(doc["fragments"],
                                     doc["source_sha256"])
        return olaid.checkvalid(sig, payload, pk)
    except Exception:
        return False


def assemble(fragments_doc, template_doc):
    """Rebuild the program. Raises ValueError on any tampering:
    wrong template, altered fragment, forged signature. Callers in
    the toolchain translate these into OlaError so a refusal reads
    the same everywhere."""
    if fragments_doc.get("sig") is not None and \
            not verify_fragments_doc(fragments_doc):
        raise ValueError("ASSEMBLY REFUSED — the fragments doc's own "
                         "signature does not hold; this published "
                         "file was rewritten after scattering")
    frags = fragments_doc["fragments"]
    key = bytes.fromhex(template_doc["key"])
    order = template_doc["order"]
    digest = template_doc["source_sha256"]
    manifest = f"genologos|{digest}|{len(order)}".encode()
    pk_hex = fragments_doc.get("pubkey") or fragments_doc.get("public_key")
    pk = bytes.fromhex(pk_hex)
    if not olaid.checkvalid(bytes.fromhex(template_doc["signature"]),
                            manifest, pk):
        raise ValueError("TEMPLATE REFUSED — signature does not hold; "
                         "this template was not signed by the author")
    parts = []
    for fid in order:
        if fid not in frags:
            raise ValueError(f"ASSEMBLY FAILED — fragment {fid} is "
                             f"missing (the template may belong to a "
                             f"different program)")
        cipher = bytes.fromhex(frags[fid])
        parts.append(_xor(cipher, _keystream(key, fid, len(cipher))))
    source = b"".join(parts)
    if hashlib.sha256(source).hexdigest() != digest:
        raise ValueError("ASSEMBLY REFUSED — rebuilt program does not match "
                         "the signed hash; a fragment was altered or the "
                         "template belongs to another program")
    return source


def detect(text):
    """Sniff a file's text: returns 'fragments' or 'template' if it
    is a Genologos artifact rather than Ola source, else None. The
    checker and the runner use this so a scattered program fed to
    the wrong tool gets a plain answer, not a parse error."""
    try:
        doc = json.loads(text)
    except Exception:
        return None
    if isinstance(doc, dict):
        if doc.get("kind") == "ola-fragments":
            return "fragments"
        if doc.get("kind") == "ola-template":
            return "template"
    return None


def wrong_tool_message(kind, path):
    if kind == "fragments":
        return (f"'{path}' is a Genologos fragments file — a scattered "
                f"Ola program, not Ola source. It holds no readable "
                f"program. Assemble it first:  olagen.py assemble "
                f"{path} <template.json> -o program.ola")
    return (f"'{path}' is a Genologos template file — the secret half "
            f"of a scattered program, not Ola source. It belongs to "
            f"olagen.py assemble, and it is never fed to a tool that "
            f"runs programs")


# ---------------------------------------------------------------- demo
def demo():
    import subprocess, tempfile
    prog = (b'print "the fragments alone said nothing"\n'
            b'print "the template remembered the order"\n'
            b'print "what is inherited is the means of reorganizing"\n')
    frags, template = scatter(prog, decoys=20)
    blob = json.dumps(frags)
    assert "fragments alone" not in blob and "print" not in blob
    print(f"scattered: {len(frags['fragments'])} fragments published "
          f"({len(template['order'])} real, 20 decoys), "
          f"no readable source in the published file")

    rebuilt = assemble(frags, template)
    assert rebuilt == prog
    print("assembled with the template: byte-identical to the original")

    # Tamper: flip one byte in a real fragment.
    bad = json.loads(json.dumps(frags))
    fid = template["order"][0]
    raw = bytearray(bytes.fromhex(bad["fragments"][fid])); raw[0] ^= 1
    bad["fragments"][fid] = raw.hex()
    try:
        assemble(bad, template); raise AssertionError("tamper accepted!")
    except ValueError as e:
        print(f"tampered fragment: {e}")

    # Wrong template (from another program) over these fragments.
    _, other = scatter(b'print "a different program"\n')
    try:
        assemble(frags, other); raise AssertionError("wrong template accepted!")
    except ValueError as e:
        print(f"wrong template: {e}")

    # Reprogramming: same fragments, a template that reads them in a
    # different order assembles a different, valid program — the
    # editor is inherited, not just the text.
    reordered = dict(template)
    reordered["order"] = list(reversed(template["order"]))
    # A reprogrammed template must be re-signed by its author.
    sk, pk = olaid.load_identity()
    lines = [prog.splitlines(keepends=True)[i] for i in (2, 1, 0)]
    new_digest = hashlib.sha256(b"".join(lines)).hexdigest()
    reordered["source_sha256"] = new_digest
    reordered["signature"] = olaid.sign(
        f"genologos|{new_digest}|3".encode(), sk, pk).hex()
    variant = assemble(frags, reordered)
    assert variant == b"".join(lines) and variant != prog
    print("reprogrammed template over the SAME fragments assembled a "
          "different program — inheritance includes an editor")

    # End to end: scatter a real Ola program, assemble, run it.
    root = os.path.dirname(os.path.abspath(__file__))
    fib = os.path.join(root, "examples", "fib.ola")
    with open(fib, "rb") as f:
        src = f.read()
    frags2, template2 = scatter(src)
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "rebuilt.ola")
        with open(out, "wb") as f:
            f.write(assemble(frags2, template2))
        assert open(out, "rb").read() == src
        run = subprocess.run([sys.executable,
                              os.path.join(root, "ola3.py"), out],
                             capture_output=True, text=True)
        print(f"real program (fib.ola) scattered, reassembled "
              f"byte-identical, and ran: "
              f"{run.stdout.strip().splitlines()[-1] if run.stdout else run.stderr.strip()}")

        # A one-use template destroys itself after assembly.
        frag_path = os.path.join(td, "one.fragments.json")
        tmpl_path = os.path.join(td, "one.template.json")
        f3, t3 = scatter(src, one_use=True)
        json.dump(f3, open(frag_path, "w"), indent=1)
        json.dump(t3, open(tmpl_path, "w"), indent=1)
        rc = main(["assemble", frag_path, tmpl_path,
                   "-o", os.path.join(td, "one.ola")])
        assert rc == 0 and not os.path.exists(tmpl_path)
        print("one-use template: destroyed itself after assembly")
    print("GENOLOGOS: all proofs hold")


# ---------------------------------------------------------------- cli
def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "demo":
        demo()
        return 0
    if len(args) >= 2 and args[0] == "scatter":
        rest = args[1:]
        decoys, one_use = 12, "--one-use" in rest
        if "--decoys" in rest:
            i = rest.index("--decoys")
            decoys = int(rest[i + 1])
            rest = rest[:i] + rest[i + 2:]
        path = [a for a in rest if not a.startswith("--")][0]
        with open(path) as f:
            text = f.read()
        kind = detect(text)
        if kind:
            print(f"ola: {wrong_tool_message(kind, path)}",
                  file=sys.stderr)
            return 1
        frags, template = scatter(text.encode(), decoys=decoys,
                                  one_use=one_use)
        base = path.removesuffix(".ola")
        json.dump(frags, open(base + ".fragments.json", "w"), indent=1)
        json.dump(template, open(base + ".template.json", "w"), indent=1)
        print(f"{len(frags['fragments'])} fragments -> "
              f"{base}.fragments.json (publishable)\n"
              f"template -> {base}.template.json (keep secret)"
              + (" — one-use: it will destroy itself after assembly"
                 if one_use else ""))
        return 0
    if len(args) >= 3 and args[0] == "assemble":
        frags = json.load(open(args[1]))
        template = json.load(open(args[2]))
        try:
            src = assemble(frags, template)
        except ValueError as e:
            print(f"ola: {e}", file=sys.stderr)
            return 1
        if "--one-use" in args or template.get("one_use"):
            os.remove(args[2])
            print("one-use template destroyed itself after assembly",
                  file=sys.stderr)
        if "-o" in args:
            out = args[args.index("-o") + 1]
            with open(out, "wb") as f:
                f.write(src)
            print(f"assembled -> {out} "
                  f"(byte-identical to the signed original)")
        else:
            sys.stdout.buffer.write(src)
        return 0
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())

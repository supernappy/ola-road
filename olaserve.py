#!/usr/bin/env python3
"""olaserve — the road.

A dumb, keyless testimony server. It stores signed claims,
verdicts, transfers, deal records, Genologos fragments,
directory listings, and resident halts, and carries them
between machines. It
holds no keys and can sign nothing, so it never has to be
trusted: it verifies every record at the door (a forgery is
refused on arrival), and every client verifies again on import
(so even a road turned hostile later can only withhold — never
forge). Withholding is visible in the counts; forgery is
impossible. That asymmetry is the whole design.

Usage: olaserve.py [port]     (storage: $OLA_SERVE_DIR or ./remote)

Deployed (Dec 19, 2026): when $PORT is set (a host like Render
assigning the port), the road binds 0.0.0.0:$PORT; $OLA_SERVE_HOST
overrides the bind host. Locally nothing changes: 127.0.0.1 and
the argument port, as always.
"""
import json, os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import olaid
import ola3
import olagen

ROOT = os.environ.get(
    "OLA_SERVE_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)),
                 "remote"))
KINDS = ("claims", "verdicts", "transfers", "deals", "fragments",
         "listings", "halts")


def _dir(kind):
    d = os.path.join(ROOT, kind)
    os.makedirs(d, exist_ok=True)
    return d


def _verify(kind, rec):
    try:
        pk = bytes.fromhex(rec["pubkey"])
        sig = bytes.fromhex(rec["sig"])
        if kind == "claims":
            return ola3._checkvalid_cached(sig, rec["text"].encode(), pk)
        if kind == "verdicts":
            payload = ola3._verdict_payload(rec["kind"], rec["about"],
                                            rec.get("note", ""))
            return ola3._checkvalid_cached(sig, payload.encode(), pk)
        if kind == "transfers":
            import hashlib
            expect = hashlib.sha256(
                ola3._transfer_payload(rec)).hexdigest()[:24]
            return rec.get("id") == expect and ola3._checkvalid_cached(
                sig, ola3._transfer_payload(rec), pk)
        if kind == "deals":
            return ola3._verify_deal_record(rec)
        if kind == "fragments":
            # a fragments doc is noise with an author's signature
            # over it; the road checks the signature and learns
            # nothing else — the template never travels
            return olagen.verify_fragments_doc(rec)
        if kind == "listings":
            # a listing is testimony like a claim: the road checks
            # that the signer owns it and the signature holds,
            # and learns only what the listing itself says
            return ola3._verify_listing_record(rec)
        if kind == "halts":
            # a halt is the owner's signed stop word for its own
            # resident: the road checks the subject is the signer
            # and the signature holds — it can carry the word,
            # but no stranger can speak it for someone else
            return ola3._verify_halt_record(rec)
    except Exception:
        return False
    return False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        kind = self.path.strip("/")
        if kind in KINDS:
            records = []
            d = _dir(kind)
            for name in sorted(os.listdir(d)):
                if name.endswith(".json"):
                    try:
                        with open(os.path.join(d, name)) as f:
                            records.append(json.load(f))
                    except Exception:
                        continue
            return self._send(200, {"records": records})
        counts = {k: len(os.listdir(_dir(k))) for k in KINDS}
        return self._send(200, {"olaserve": "the road holds no keys "
                                "and signs nothing", **counts})

    def do_POST(self):
        kind = self.path.strip("/")
        if kind not in KINDS:
            return self._send(404, {"error": "unknown collection"})
        try:
            n = int(self.headers.get("Content-Length", 0))
            rec = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._send(400, {"error": "malformed record"})
        if not _verify(kind, rec):
            return self._send(403, {
                "error": "refused at the door — the signature "
                         "does not verify"})
        name = ola3._record_name(kind, rec) + ".json"
        path = os.path.join(_dir(kind), name)
        existed = os.path.exists(path)
        with open(path, "w") as f:
            json.dump(rec, f, indent=1)
        return self._send(200 if existed else 201,
                          {"stored": name, "already": existed})


if __name__ == "__main__":
    port = int(os.environ.get("PORT")
               or (sys.argv[1] if len(sys.argv) > 1 else 8791))
    host = os.environ.get("OLA_SERVE_HOST") or (
        "0.0.0.0" if "PORT" in os.environ else "127.0.0.1")
    for k in KINDS:
        _dir(k)
    print(f"olaserve listening on {host}:{port} — storage {ROOT}")
    ThreadingHTTPServer((host, port), Handler).serve_forever()

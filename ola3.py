#!/usr/bin/env python3
"""Ola v0.3 — the language built for the AI era: software you can trust.

Superset of Ola v0.2 (Vows, Grants, Examples), plus:
  * DATA     — lists, records, indexing, field access, for-loops,
               and the everyday builtins (push, split, join, keys, ...).
  * GRANT NET — `fetch()` joins pay()/read_file() as a gated power.
  * RECEIPTS — every vow checked and every power used is written into a
               hash-chained receipt log (the ROLLBACK pattern, applied to
               programs). A run can testify about itself, and anyone can
               verify the testimony wasn't rewritten:
                   ola3.py <file.ola> --receipts
                   ola3.py verify <file.ola.receipts.json>

Usage:
  ola3.py <file.ola> [--receipts]   run (examples skipped)
  ola3.py check <file.ola>          run program + examples
  ola3.py verify <receipts.json>    verify a receipt chain
"""
import sys, os, json, hashlib

import olaid
import olagen

# ---------------------------------------------------------------- errors
class OlaError(Exception):
    pass

# ---------------------------------------------------------------- lexer
KEYWORDS = {"let", "fn", "return", "if", "else", "while", "true", "false",
            "and", "or", "not", "print", "grant", "requires", "ensures",
            "example", "check", "for", "in", "atomic", "budget",
            "shape", "where"}

class Token:
    def __init__(self, kind, value, line):
        self.kind, self.value, self.line = kind, value, line
    def __repr__(self):
        return f"Token({self.kind}, {self.value!r})"

def tokenize(src):
    toks, i, line = [], 0, 1
    while i < len(src):
        c = src[i]
        if c == "\n":
            toks.append(Token("NEWLINE", "\n", line)); line += 1; i += 1
        elif c in " \t\r":
            i += 1
        elif c == "#":
            while i < len(src) and src[i] != "\n":
                i += 1
        elif c == '"':
            j = i + 1; buf = []
            while j < len(src) and src[j] != '"':
                if src[j] == "\\" and j + 1 < len(src):
                    esc = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}
                    buf.append(esc.get(src[j + 1], src[j + 1])); j += 2
                else:
                    buf.append(src[j]); j += 1
            if j >= len(src):
                raise OlaError(f"line {line}: unterminated string")
            toks.append(Token("STRING", "".join(buf), line)); i = j + 1
        elif c.isdigit():
            j = i
            while j < len(src) and (src[j].isdigit() or src[j] == "."):
                j += 1
            text = src[i:j]
            toks.append(Token("NUMBER", float(text) if "." in text else int(text), line))
            i = j
        elif c.isalpha() or c == "_":
            j = i
            while j < len(src) and (src[j].isalnum() or src[j] == "_"):
                j += 1
            word = src[i:j]
            toks.append(Token("KW" if word in KEYWORDS else "IDENT", word, line))
            i = j
        elif src[i:i + 2] in ("==", "!=", "<=", ">="):
            toks.append(Token("OP", src[i:i + 2], line)); i += 2
        elif c in "+-*/%(){}<>=,;[]:.":
            toks.append(Token("OP", c, line)); i += 1
        else:
            raise OlaError(f"line {line}: unexpected character {c!r}")
    toks.append(Token("EOF", None, line))
    return toks

# ---------------------------------------------------------------- parser
class Parser:
    def __init__(self, toks):
        self.toks, self.pos = toks, 0
        self.shape_names = set()

    def peek(self, ahead=0):
        return self.toks[min(self.pos + ahead, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.pos]; self.pos += 1; return t

    def at_op(self, *ops):
        t = self.peek()
        return t.kind == "OP" and t.value in ops

    def at_kw(self, *kws):
        t = self.peek()
        return t.kind == "KW" and t.value in kws

    def expect_op(self, op):
        t = self.next()
        if t.kind != "OP" or t.value != op:
            raise OlaError(f"line {t.line}: expected {op!r}, got {t.value!r}")

    def skip_seps(self):
        while self.peek().kind == "NEWLINE" or self.at_op(";"):
            self.next()

    def skip_newlines(self):
        while self.peek().kind == "NEWLINE":
            self.next()

    def parse_program(self):
        stmts = []
        self.skip_seps()
        while self.peek().kind != "EOF":
            stmts.append(self.parse_stmt())
            self.skip_seps()
        return stmts

    def parse_block(self):
        self.expect_op("{")
        stmts = []
        self.skip_seps()
        while not self.at_op("}"):
            if self.peek().kind == "EOF":
                raise OlaError("unterminated block")
            stmts.append(self.parse_stmt())
            self.skip_seps()
        self.expect_op("}")
        return stmts

    def try_lvalue(self):
        """Parse IDENT ( [expr] | .field )* '=' expr, or backtrack."""
        save = self.pos
        try:
            if self.peek().kind != "IDENT":
                return None
            node = ("var", self.next().value)
            while True:
                if self.at_op("["):
                    self.next()
                    idx = self.parse_expr()
                    self.expect_op("]")
                    node = ("index", node, idx)
                elif self.at_op("."):
                    self.next()
                    k = self.next()
                    if k.kind != "IDENT":
                        raise OlaError("expected a field name after '.'")
                    node = ("index", node, ("str", k.value))
                else:
                    break
            if self.at_op("="):
                self.next()
                return (node, self.parse_expr())
            self.pos = save
            return None
        except OlaError:
            self.pos = save
            return None

    def parse_stmt(self):
        if self.at_kw("let"):
            self.next()
            name = self.next()
            if name.kind != "IDENT":
                raise OlaError(f"line {name.line}: expected a name after 'let'")
            self.expect_op("=")
            return ("let", name.value, self.parse_expr())
        if self.at_kw("grant"):
            self.next()
            names = []
            while self.peek().kind == "IDENT":
                names.append(self.next().value)
                if self.at_op(","):
                    self.next()
            if not names:
                raise OlaError("'grant' needs at least one capability name")
            return ("grant", names)
        if self.at_kw("shape"):
            self.next()
            name = self.next()
            if name.kind != "IDENT":
                raise OlaError(f"line {name.line}: expected a shape name")
            self.shape_names.add(name.value)
            self.expect_op("{")
            fields = []
            self.skip_seps()
            while not self.at_op("}"):
                fname = self.next()
                if fname.kind != "IDENT":
                    raise OlaError(f"line {fname.line}: expected a field "
                                   f"name in shape {name.value}")
                self.expect_op(":")
                rule = self.next()
                if rule.kind != "IDENT":
                    raise OlaError(f"line {rule.line}: expected a rule "
                                   f"for field {fname.value}")
                where = None
                if self.at_kw("where"):
                    self.next()
                    where = self.parse_expr()
                fields.append((fname.value, rule.value, where))
                if self.at_op(","):
                    self.next()
                self.skip_seps()
            self.expect_op("}")
            return ("shape", name.value, fields)
        if self.at_kw("atomic"):
            self.next()
            self.skip_newlines()
            return ("atomic", self.parse_block())
        if self.at_kw("budget"):
            self.next()
            cap = self.next()
            if cap.kind != "IDENT":
                raise OlaError(f"line {cap.line}: expected a capability "
                               f"name after 'budget'")
            return ("budget", cap.value, self.parse_expr())
        if self.at_kw("print"):
            self.next()
            return ("print", self.parse_expr())
        if self.at_kw("check"):
            self.next()
            return ("check", self.parse_expr())
        if self.at_kw("example"):
            self.next()
            name = self.next()
            if name.kind not in ("STRING", "IDENT"):
                raise OlaError(f"line {name.line}: expected an example name")
            self.skip_newlines()
            return ("example", name.value, self.parse_block())
        if self.at_kw("return"):
            self.next()
            if self.peek().kind == "NEWLINE" or self.at_op(";", "}"):
                return ("return", None)
            return ("return", self.parse_expr())
        if self.at_kw("if"):
            self.next()
            cond = self.parse_expr()
            self.skip_newlines()
            then = self.parse_block()
            otherwise = None
            save = self.pos
            self.skip_seps()
            if self.at_kw("else"):
                self.next()
                self.skip_newlines()
                otherwise = self.parse_block()
            else:
                self.pos = save
            return ("if", cond, then, otherwise)
        if self.at_kw("while"):
            self.next()
            cond = self.parse_expr()
            self.skip_newlines()
            body = self.parse_block()
            return ("while", cond, body)
        if self.at_kw("for"):
            self.next()
            var = self.next()
            if var.kind != "IDENT":
                raise OlaError(f"line {var.line}: expected a name after 'for'")
            if not self.at_kw("in"):
                raise OlaError(f"line {var.line}: expected 'in' in for loop")
            self.next()
            iterable = self.parse_expr()
            self.skip_newlines()
            body = self.parse_block()
            return ("for", var.value, iterable, body)
        if self.at_kw("fn"):
            self.next()
            name = self.next()
            if name.kind != "IDENT":
                raise OlaError(f"line {name.line}: expected a function name")
            self.expect_op("(")
            params = []
            if not self.at_op(")"):
                while True:
                    p = self.next()
                    if p.kind != "IDENT":
                        raise OlaError(f"line {p.line}: expected a parameter name")
                    params.append(p.value)
                    if self.at_op(","):
                        self.next(); continue
                    break
            self.expect_op(")")
            self.skip_newlines()
            requires = ensures = None
            if self.at_kw("requires"):
                self.next()
                requires = self.parse_expr()
                self.skip_newlines()
            if self.at_kw("ensures"):
                self.next()
                ensures = self.parse_expr()
            self.skip_newlines()
            body = self.parse_block()
            return ("fn", name.value, params, requires, ensures, body)
        lv = self.try_lvalue()
        if lv is not None:
            return ("settarget", lv[0], lv[1])
        return ("expr", self.parse_expr())

    def parse_expr(self):
        return self.parse_or()

    def _binop(self, sub, ops, kw_ops=()):
        left = sub()
        while True:
            t = self.peek()
            if (t.kind == "OP" and t.value in ops) or (t.kind == "KW" and t.value in kw_ops):
                op = self.next().value
                self.skip_newlines()
                left = ("binop", op, left, sub())
            else:
                return left

    def parse_or(self):
        return self._binop(self.parse_and, (), ("or",))

    def parse_and(self):
        return self._binop(self.parse_eq, (), ("and",))

    def parse_eq(self):
        return self._binop(self.parse_cmp, ("==", "!="))

    def parse_cmp(self):
        return self._binop(self.parse_term, ("<", "<=", ">", ">="))

    def parse_term(self):
        return self._binop(self.parse_factor, ("+", "-"))

    def parse_factor(self):
        return self._binop(self.parse_unary, ("*", "/", "%"))

    def parse_unary(self):
        if self.at_op("-"):
            self.next()
            return ("neg", self.parse_unary())
        if self.at_kw("not"):
            self.next()
            return ("not", self.parse_unary())
        return self.parse_call()

    def parse_call(self):
        expr = self.parse_postfix_target()
        while self.at_op("("):
            self.next()
            args = []
            self.skip_newlines()
            if not self.at_op(")"):
                while True:
                    args.append(self.parse_expr())
                    self.skip_newlines()
                    if self.at_op(","):
                        self.next(); self.skip_newlines(); continue
                    break
            self.expect_op(")")
            expr = ("call", expr, args)
            expr = self.parse_postfix_rest(expr)
        return expr

    def parse_postfix_target(self):
        return self.parse_postfix_rest(self.parse_primary())

    def parse_postfix_rest(self, expr):
        while True:
            if self.at_op("["):
                self.next()
                self.skip_newlines()
                idx = self.parse_expr()
                self.skip_newlines()
                self.expect_op("]")
                expr = ("index", expr, idx)
            elif self.at_op("."):
                self.next()
                k = self.next()
                if k.kind != "IDENT":
                    raise OlaError(f"line {k.line}: expected a field name after '.'")
                expr = ("index", expr, ("str", k.value))
            else:
                return expr

    def _parse_pairs(self, closer):
        pairs = []
        self.skip_newlines()
        if not self.at_op(closer):
            while True:
                k = self.next()
                if k.kind not in ("IDENT", "STRING"):
                    raise OlaError(f"line {k.line}: expected a field name")
                self.expect_op(":")
                pairs.append((k.value, self.parse_expr()))
                self.skip_newlines()
                if self.at_op(","):
                    self.next(); self.skip_newlines(); continue
                break
        self.expect_op(closer)
        return pairs

    def parse_primary(self):
        t = self.next()
        if t.kind == "NUMBER":
            return ("num", t.value)
        if t.kind == "STRING":
            return ("str", t.value)
        if t.kind == "IDENT":
            if t.value in self.shape_names and self.at_op("{"):
                self.next()  # the '{'
                return ("shape_make", t.value, self._parse_pairs("}"))
            return ("var", t.value)
        if t.kind == "KW" and t.value in ("true", "false"):
            return ("bool", t.value == "true")
        if t.kind == "OP" and t.value == "(":
            self.skip_newlines()
            e = self.parse_expr()
            self.skip_newlines()
            self.expect_op(")")
            return e
        if t.kind == "OP" and t.value == "[":
            items = []
            self.skip_newlines()
            if not self.at_op("]"):
                while True:
                    items.append(self.parse_expr())
                    self.skip_newlines()
                    if self.at_op(","):
                        self.next(); self.skip_newlines(); continue
                    break
            self.expect_op("]")
            return ("list", items)
        if t.kind == "OP" and t.value == "{":
            return ("record", self._parse_pairs("}"))
        raise OlaError(f"line {t.line}: unexpected token {t.value!r}")

# ---------------------------------------------------------------- unparse
def unparse(node):
    kind = node[0]
    if kind == "num": return fmt(node[1])
    if kind == "str": return '"' + node[1] + '"'
    if kind == "bool": return "true" if node[1] else "false"
    if kind == "var": return node[1]
    if kind == "neg": return "-" + unparse(node[1])
    if kind == "not": return "not " + unparse(node[1])
    if kind == "binop": return f"{unparse(node[2])} {node[1]} {unparse(node[3])}"
    if kind == "call":
        return (unparse(node[1]) + "("
                + ", ".join(unparse(a) for a in node[2]) + ")")
    if kind == "index": return unparse(node[1]) + "[...]"
    if kind == "list": return "[...]"
    if kind == "record": return "{...}"
    return "?"

# ---------------------------------------------------------------- runtime
class ReturnSignal(Exception):
    def __init__(self, value):
        self.value = value

class Env:
    def __init__(self, parent=None):
        self.vars, self.parent = {}, parent
    def get(self, name):
        if name in self.vars:
            return self.vars[name]
        if self.parent:
            return self.parent.get(name)
        raise OlaError(f"undefined name {name!r}")
    def has(self, name):
        try:
            self.get(name); return True
        except OlaError:
            return False
    def set_local(self, name, value):
        self.vars[name] = value
    def assign(self, name, value):
        if name in self.vars:
            self.vars[name] = value
        elif self.parent:
            self.parent.assign(name, value)
        else:
            raise OlaError(f"cannot assign to undefined name {name!r}")

class Function:
    def __init__(self, name, params, requires, ensures, body, env):
        self.name, self.params = name, params
        self.requires, self.ensures = requires, ensures
        self.body, self.env = body, env

RUNTIME = {"grants": set(), "mode": "run", "checks": 0, "examples": 0,
           "ledger": [], "receipts": [], "chain": "GENESIS",
           "budgets": {}, "spent": {"money": 0, "net": 0, "files": 0},
           "atomic_stack": [], "shapes": {}}

class ShapedRecord(dict):
    """A record born from a shape. It re-validates on every mutation —
    an invalid state cannot be reached, even after construction."""
    __shape__ = None

def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)

def _check_shape(name, data, env):
    """Raise OlaError unless data satisfies shape `name` exactly.
    Nested plain records are wrapped into their shapes in place."""
    fields = RUNTIME["shapes"].get(name)
    if fields is None:
        raise OlaError(f"SHAPE BROKEN: '{name}' is not a declared shape")
    declared = {f for f, _, _ in fields}
    for key in data:
        if key not in declared:
            raise OlaError(f"SHAPE BROKEN: {name} has no field "
                           f"called '{key}'")
    for fname, rule, where in fields:
        if fname not in data:
            raise OlaError(f"SHAPE BROKEN: {name} is missing its "
                           f"'{fname}' field")
        v = data[fname]
        if rule == "text":
            ok = isinstance(v, str)
        elif rule == "number":
            ok = _is_number(v)
        elif rule == "cents":
            ok = _is_number(v) and v >= 0
        elif rule == "count":
            ok = _is_number(v) and float(v).is_integer() and v >= 0
        elif rule == "bool":
            ok = isinstance(v, bool)
        elif rule == "anything":
            ok = True
        elif rule in RUNTIME["shapes"]:
            if isinstance(v, ShapedRecord) and v.__shape__ == rule:
                ok = True
            elif isinstance(v, dict):
                _check_shape(rule, v, env)
                wrapped = ShapedRecord(v)
                wrapped.__shape__ = rule
                data[fname] = wrapped
                ok = True
            else:
                ok = False
        else:
            raise OlaError(f"SHAPE BROKEN: unknown rule '{rule}' for "
                           f"{name}.{fname}")
        if not ok:
            raise OlaError(f"SHAPE BROKEN: {name}.{fname} must be "
                           f"{rule}, got {fmt(v)}")
        if where is not None:
            wenv = Env(env)
            wenv.set_local(fname, data[fname])
            if not truthy(eval_expr(where, wenv)):
                raise OlaError(f"SHAPE BROKEN: {name}.{fname} failed "
                               f"its where rule, got {fmt(data[fname])}")
    return data

def _make_shape(name, data, env):
    _check_shape(name, data, env)
    rec = ShapedRecord(data)
    rec.__shape__ = name
    receipt("shape", f"{name} made — valid by construction")
    return rec

def _spend(cap, amount):
    """Charge a use against the program's declared budget for a power.
    Grants bound WHAT a program may touch; budgets bound HOW MUCH."""
    RUNTIME["spent"][cap] = RUNTIME["spent"].get(cap, 0) + amount
    limit = RUNTIME["budgets"].get(cap)
    if limit is not None and RUNTIME["spent"][cap] > limit:
        raise OlaError(
            f"BUDGET EXCEEDED: the program declared 'budget {cap} "
            f"{fmt(limit)}' but tried to reach "
            f"{fmt(RUNTIME['spent'][cap])}")

def _chain_hash(i, kind, detail, prev, data=None):
    # Canonical form is a plain pipe-joined string so that ANY Ola
    # implementation (interpreter, JS compiler, future ports) produces
    # byte-identical chains — a receipt verifies across languages.
    # Entries that captured replay data bind it into the hash with one
    # more segment; entries without it keep the original form, so every
    # chain written before Replay still verifies.
    base = f"{i}|{kind}|{detail}|{prev}"
    if data is not None:
        base += f"|{data}"
    return hashlib.sha256(base.encode()).hexdigest()

def receipt(kind, detail, data=None):
    i = len(RUNTIME["receipts"])
    h = _chain_hash(i, kind, detail, RUNTIME["chain"], data)
    entry = {"i": i, "kind": kind, "detail": detail,
             "prev": RUNTIME["chain"], "hash": h}
    if data is not None:
        entry["data"] = data
    RUNTIME["receipts"].append(entry)
    RUNTIME["chain"] = h

def _replay_take(what):
    """In replay mode, hand back the next recorded power entry so the
    builtin answers from testimony instead of touching the world.
    Returns None in a normal run."""
    rp = RUNTIME.get("replay")
    if not rp:
        return None
    if rp["pos"] >= len(rp["queue"]):
        raise OlaError(
            f"REPLAY DIVERGED: the program used {what}, which the "
            f"recorded run never did")
    e = rp["queue"][rp["pos"]]
    rp["pos"] += 1
    return e

def _replay_expect(entry, detail):
    if entry["detail"] != detail:
        raise OlaError(
            f"REPLAY DIVERGED at entry {entry['i']}: the record says "
            f"'{entry['detail']}' but the program now does '{detail}'")

def _replay_data(entry, what):
    if "data" not in entry:
        raise OlaError(
            f"REPLAY IMPOSSIBLE at entry {entry['i']}: this receipt "
            f"predates replay recording — no captured {what}. Re-run "
            f"the program to record a replayable run")
    return entry["data"]

def verify_receipts(path):
    with open(path) as f:
        data = json.load(f)
    prev = "GENESIS"
    for i, e in enumerate(data):
        h = _chain_hash(e["i"], e["kind"], e["detail"], e["prev"],
                        e.get("data"))
        if e["prev"] != prev or e["hash"] != h:
            print(f"RECEIPT CHAIN BROKEN at entry {i} ({e.get('kind')}: "
                  f"{e.get('detail')}) — the record was rewritten")
            return 1
        prev = h
    print(f"RECEIPT CHAIN VALID — {len(data)} entries, "
          f"head {prev[:16]}… nothing was rewritten")
    sig_path = path.replace(".receipts.json", ".receipts.sig.json")
    if os.path.exists(sig_path):
        with open(sig_path) as f:
            side = json.load(f)
        try:
            pk = bytes.fromhex(side["pubkey"])
            sig = bytes.fromhex(side["signature"])
        except (ValueError, KeyError):
            print("⚠ SIGNATURE RECORD MALFORMED — authorship unproven")
            return 1
        if side.get("head") == prev and \
                olaid.checkvalid(sig, prev.encode(), pk):
            print(f"✍ signed by {olaid.fingerprint(pk)} — this "
                  f"testimony has an author, and the signature holds")
        else:
            print("⚠ SIGNATURE INVALID — the named author did not "
                  "sign this chain head")
            return 1
    else:
        print("  (unsigned testimony — no author on record)")
    return 0

def truthy(v):
    return bool(v)

def fmt(v):
    if v is True: return "true"
    if v is False: return "false"
    if v is None: return "nothing"
    if isinstance(v, float) and v.is_integer(): return str(int(v))
    if isinstance(v, list):
        return "[" + ", ".join(fmt(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{k}: {fmt(x)}" for k, x in v.items()) + "}"
    return str(v)

# ---------------------------------------------------------------- builtins
def _need(cap, fname):
    if cap not in RUNTIME["grants"]:
        raise OlaError(f"CAPABILITY DENIED: {fname}() needs 'grant {cap}' "
                       f"at the top of the program")

def _builtin_len(args):
    return len(args[0])

def _builtin_push(args):
    args[0].append(args[1])
    return args[0]

def _builtin_keys(args):
    return list(args[0].keys())

def _builtin_range(args):
    return list(range(int(args[0])))

def _builtin_upper(args):
    return str(args[0]).upper()

def _builtin_lower(args):
    return str(args[0]).lower()

def _builtin_split(args):
    return str(args[0]).split(str(args[1]))

def _builtin_join(args):
    return str(args[1]).join(fmt(x) for x in args[0])

def _identity():
    if "identity" not in RUNTIME:
        RUNTIME["identity"] = olaid.load_identity()
    return RUNTIME["identity"]

_VERIFY_CACHE = {}

def _checkvalid_cached(sig, msg, pk):
    """Signature verification is a pure function of the bytes:
    the same (signature, message, key) triple has the same
    verdict forever. Long-lived processes (a resident deriving
    its world every cycle, a road re-receiving the same records)
    re-ask the same questions constantly, so the runtime
    remembers verdicts. The mathematics is never skipped for a
    triple it has not seen — only repeated for none."""
    key = (sig, msg, pk)
    hit = _VERIFY_CACHE.get(key)
    if hit is None:
        hit = olaid.checkvalid(sig, msg, pk)
        _VERIFY_CACHE[key] = hit
    return hit

def _builtin_my_key(args):
    _, pk = _identity()
    return pk.hex()

def _builtin_fingerprint(args):
    try:
        pk = bytes.fromhex(args[0])
    except (ValueError, TypeError):
        raise OlaError("fingerprint expects a public key (hex)")
    return olaid.fingerprint(pk)

def _builtin_sign(args):
    _need("identity", "sign")
    sk, pk = _identity()
    sig = olaid.sign(str(args[0]).encode(), sk, pk)
    receipt("power", f"sign ({len(str(args[0]))} chars) by "
                     f"{olaid.fingerprint(pk)}")
    return sig.hex()

def _builtin_verify_claim(args):
    # verification is free — anyone may check anyone's word
    text, sig_hex, pk_hex = args
    try:
        sig = bytes.fromhex(sig_hex)
        pk = bytes.fromhex(pk_hex)
    except (ValueError, TypeError):
        return False
    return olaid.checkvalid(sig, str(text).encode(), pk)

def _commons_dir():
    d = os.environ.get(
        "OLA_COMMONS",
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "commons"))
    os.makedirs(d, exist_ok=True)
    return d

def _checking():
    return RUNTIME.get("mode") == "check"

def _builtin_claim(args):
    _need("identity", "claim")
    sk, pk = _identity()
    text = str(args[0])
    fp = olaid.fingerprint(pk)
    detail = f"claim published by {fp}: {text[:48]}"
    name = hashlib.sha256(pk + text.encode()).hexdigest()[:24]
    if _checking():
        # a check must never publish — inert, but shaped like the real thing
        return {"text": text, "by": fp, "id": name}
    e = _replay_take("claim")
    if e is not None:
        _replay_expect(e, detail)
        receipt("power", detail)
    else:
        sig = olaid.sign(text.encode(), sk, pk)
        with open(os.path.join(_commons_dir(), name + ".json"),
                  "w") as f:
            json.dump({"text": text, "pubkey": pk.hex(),
                       "sig": sig.hex()}, f, indent=1)
        receipt("power", detail)
    return {"text": text, "by": fp, "id": name}

def _builtin_read_claims(args):
    # the commons answers only with claims that still verify —
    # a rewritten claim simply has no voice here
    out = []
    d = _commons_dir()
    for name in sorted(os.listdir(d)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, name)) as f:
                c = json.load(f)
            if "text" not in c:
                continue
            pk = bytes.fromhex(c["pubkey"])
            sig = bytes.fromhex(c["sig"])
        except Exception:
            continue
        if _checkvalid_cached(sig, c["text"].encode(), pk):
            out.append({"text": c["text"],
                        "by": olaid.fingerprint(pk),
                        "id": name[:-5]})
    return out


def _standing_claims():
    """Verified claims in the commons, keyed by id."""
    out = {}
    d = _commons_dir()
    for name in sorted(os.listdir(d)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, name)) as f:
                c = json.load(f)
            if "text" not in c:
                continue
            pk = bytes.fromhex(c["pubkey"])
            sig = bytes.fromhex(c["sig"])
        except Exception:
            continue
        if _checkvalid_cached(sig, c["text"].encode(), pk):
            out[name[:-5]] = c
    return out

def _verdict_payload(kind, about, note):
    return f"ola-verdict-v1|{kind}|{about}|{note}"

def _publish_verdict(kind, args):
    _need("identity", kind)
    about = str(args[0])
    note = str(args[1]) if len(args) > 1 else ""
    if not _checking() and about not in _standing_things():
        raise OlaError(f"cannot {kind} claim {about}: "
                       "no standing claim or listing with that id")
    sk, pk = _identity()
    fp = olaid.fingerprint(pk)
    if _checking():
        return {"kind": kind, "about": about, "note": note, "by": fp}
    detail = f"{kind} claim {about} by {fp}"
    e = _replay_take(kind)
    if e is not None:
        _replay_expect(e, detail)
        receipt("power", detail)
    else:
        payload = _verdict_payload(kind, about, note)
        sig = olaid.sign(payload.encode(), sk, pk)
        name = hashlib.sha256(pk + payload.encode()).hexdigest()[:24]
        with open(os.path.join(_commons_dir(), name + ".json"),
                  "w") as f:
            json.dump({"kind": kind, "about": about, "note": note,
                       "pubkey": pk.hex(), "sig": sig.hex()}, f,
                      indent=1)
        receipt("power", detail)
    return {"kind": kind, "about": about, "note": note, "by": fp}

def _builtin_endorse(args):
    return _publish_verdict("endorse", args)

def _builtin_dispute(args):
    return _publish_verdict("dispute", args)

def _verified_verdicts(about):
    out = []
    d = _commons_dir()
    for name in sorted(os.listdir(d)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, name)) as f:
                v = json.load(f)
            if v.get("about") != about or \
                    v.get("kind") not in ("endorse", "dispute"):
                continue
            pk = bytes.fromhex(v["pubkey"])
            sig = bytes.fromhex(v["sig"])
        except Exception:
            continue
        payload = _verdict_payload(v["kind"], about,
                                   v.get("note", ""))
        if _checkvalid_cached(sig, payload.encode(), pk):
            out.append({"kind": v["kind"], "about": about,
                        "note": v.get("note", ""),
                        "by": olaid.fingerprint(pk),
                        "pubkey": v["pubkey"]})
    return out

def _builtin_read_verdicts(args):
    # free, like verification: anyone may inspect the trust web
    return [{k: v[k] for k in ("kind", "about", "note", "by")}
            for v in _verified_verdicts(str(args[0]))]

def _standing_counts(about, author):
    """Distinct verified voices for and against a signed
    statement, the author excluded: self-endorsement counts for
    nothing, one key speaking twice counts once, and a tampered
    verdict never arrives here at all."""
    endorsers, disputers = set(), set()
    for v in _verified_verdicts(about):
        if v["pubkey"] == author:
            continue
        (endorsers if v["kind"] == "endorse"
         else disputers).add(v["pubkey"])
    return len(endorsers), len(disputers)

def _builtin_trust(args):
    # Trust accumulates from OTHER verified voices: the author's
    # own endorsement counts for nothing, and one key endorsing
    # twice still counts once. Forged verdicts never arrive here.
    # Since Discovery (v1.5) a verdict may also attach to a
    # listing — testimony about testimony, either kind.
    about = str(args[0])
    if _checking():
        return {"about": about, "endorsements": 0,
                "disputes": 0, "standing": 0}
    things = _standing_things()
    if about not in things:
        raise OlaError(f"no standing claim or listing with id "
                       f"{about}")
    endorsements, disputes = _standing_counts(about, things[about])
    return {"about": about,
            "endorsements": endorsements,
            "disputes": disputes,
            "standing": endorsements - disputes}

# ---------------------------------------------------------- discovery
# The directory of programs (v1.5). On the old internet a
# directory is a registry somebody owns: you ask a platform who
# exists, and the platform can lie, delist, or charge for the
# answer. Here a listing is testimony, not registration — a
# signed record in the same commons as claims, carried by the
# same road, verified by the same mathematics. A listing's owner
# is definitionally its signer (a record naming someone else as
# owner does not verify, so nobody can list anybody else), and
# an identity's current listing is DERIVED from its verified
# records: the highest-sequence one wins, and a withdrawn one
# leaves the identity unlisted. Discovery answers only from
# verified, current listings, each carrying its trust standing —
# the same distinct-voices count Trust applies to claims, the
# lister's own voice excluded.

def _listing_payload(rec):
    return (f"ola-listing-v1|{rec['owner']}|{rec['name']}|"
            f"{','.join(rec['offers'])}|{rec['desc']}|"
            f"{rec['endpoint']}|{rec['seq']}|"
            f"{1 if rec['withdrawn'] else 0}").encode()

def _verify_listing_record(rec):
    """A listing stands only if it is well-formed AND its owner
    is its signer AND its signature verifies AND its id is the
    hash of its own payload — so no field (name, endpoint, tags)
    can be quietly rewritten after signing, and a listing signed
    by A naming B as owner is not B's listing: it is nothing."""
    try:
        if rec.get("kind") != "listing":
            return False
        pk = bytes.fromhex(rec["pubkey"])
        sig = bytes.fromhex(rec["sig"])
        if len(pk) != 32 or rec["owner"] != rec["pubkey"]:
            return False
        if not isinstance(rec["seq"], int) or \
                isinstance(rec["seq"], bool) or rec["seq"] < 0:
            return False
        if not all(isinstance(rec[k], str)
                   for k in ("name", "desc", "endpoint")):
            return False
        if not isinstance(rec["offers"], list) or \
                not all(isinstance(t, str) for t in rec["offers"]):
            return False
        if not isinstance(rec["withdrawn"], bool):
            return False
        expect = hashlib.sha256(
            _listing_payload(rec)).hexdigest()[:24]
        return rec.get("id") == expect and _checkvalid_cached(
            sig, _listing_payload(rec), pk)
    except Exception:
        return False

def _verified_listings():
    """Every listing record in the commons whose signature still
    verifies, deduped by id. A rewritten listing has no voice
    here — it simply is not in the directory."""
    out, seen = [], set()
    d = _commons_dir()
    for name in sorted(os.listdir(d)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, name)) as f:
                rec = json.load(f)
        except Exception:
            continue
        if rec.get("kind") != "listing":
            continue
        if not _verify_listing_record(rec):
            continue
        if rec["id"] in seen:
            continue
        seen.add(rec["id"])
        out.append(rec)
    return out

def _standing_things():
    """Verified signed statements a verdict can attach to, keyed
    by id -> author pubkey hex: claims in the commons, and
    listings in the directory. Testimony about testimony needs a
    standing text to point at — either kind qualifies."""
    things = {cid: c["pubkey"]
              for cid, c in _standing_claims().items()}
    for rec in _verified_listings():
        things[rec["id"]] = rec["pubkey"]
    return things

def _listing_dict(rec):
    endorsements, disputes = _standing_counts(rec["id"],
                                              rec["pubkey"])
    return {"id": rec["id"], "key": rec["pubkey"],
            "by": olaid.fingerprint(
                bytes.fromhex(rec["pubkey"])),
            "name": rec["name"], "offers": list(rec["offers"]),
            "desc": rec["desc"], "endpoint": rec["endpoint"],
            "endorsements": endorsements, "disputes": disputes,
            "standing": endorsements - disputes}

def _current_listings():
    """The directory as it stands: for each identity, its
    highest-sequence verified listing — unless that record is a
    withdrawal, in which case the identity is not listed at all.
    Superseded listings remain testimony (verdicts can still
    point at them) but they are not the current word."""
    best = {}
    for rec in _verified_listings():
        cur = best.get(rec["pubkey"])
        if cur is None or (rec["seq"], rec["id"]) > \
                (cur["seq"], cur["id"]):
            best[rec["pubkey"]] = rec
    return [_listing_dict(rec) for rec in best.values()
            if not rec["withdrawn"]]

def _publish_listing(name, offers, desc, endpoint, withdrawn):
    # a commons publication, like claim: testimony, once signed,
    # stands or falls on its signature — atomic rollback covers
    # money and files, not words already spoken to the commons
    sk, pk = _identity()
    seq = sum(1 for r in _verified_listings()
              if r["pubkey"] == pk.hex())
    rec = {"kind": "listing", "owner": pk.hex(), "name": name,
           "offers": offers, "desc": desc, "endpoint": endpoint,
           "seq": seq, "withdrawn": withdrawn,
           "pubkey": pk.hex()}
    rec["id"] = hashlib.sha256(
        _listing_payload(rec)).hexdigest()[:24]
    rec["sig"] = olaid.sign(_listing_payload(rec), sk, pk).hex()
    with open(os.path.join(_commons_dir(), rec["id"] + ".json"),
              "w") as f:
        json.dump(rec, f, indent=1)
    return rec

def _checked_listing_field(value, what):
    s = str(value)
    if "|" in s:
        raise OlaError(
            f"LISTING REFUSED: {what} may not contain '|' — a "
            f"listing is one signed line of testimony, and the "
            f"line must stay parseable")
    return s

def _builtin_list_service(args):
    _need("identity", "list_service")
    name = _checked_listing_field(args[0], "a listing name").strip()
    raw = args[1]
    if isinstance(raw, str):
        tags = [raw]
    elif isinstance(raw, list):
        tags = [str(t) for t in raw]
    else:
        raise OlaError("list_service expects a list of offering "
                       "tags (or a single tag)")
    tags = [_checked_listing_field(t, "an offering tag").strip()
            for t in tags]
    for t in tags:
        if "," in t:
            raise OlaError(
                "LISTING REFUSED: an offering tag may not "
                "contain ',' — tags are how programs find each "
                "other, and the line must stay parseable")
    tags = [t for t in tags if t]
    desc = _checked_listing_field(args[2], "a description")
    endpoint = _checked_listing_field(args[3], "an endpoint")
    if not name:
        raise OlaError("LISTING REFUSED: a listing needs a name")
    if not tags:
        raise OlaError("LISTING REFUSED: a listing needs at "
                       "least one offering tag — it is how "
                       "discovery finds it")
    if not endpoint:
        raise OlaError("LISTING REFUSED: a listing needs an "
                       "endpoint where the program can be "
                       "reached")
    _, pk = _identity()
    fp = olaid.fingerprint(pk)
    detail = f"listing published by {fp}: {name} " \
             f"[{', '.join(tags)}]"
    if _checking():
        # a check must never publish — inert, but shaped like
        # the real thing
        return {"id": "check-inert", "key": pk.hex(), "by": fp,
                "name": name, "offers": tags, "desc": desc,
                "endpoint": endpoint, "endorsements": 0,
                "disputes": 0, "standing": 0}
    e = _replay_take("list_service")
    if e is not None:
        # testified, not repeated: the listing is not published
        # twice, and the recorded record rides home in the data
        _replay_expect(e, detail)
        data = _replay_data(e, "listing")
        receipt("power", detail, data)
        return json.loads(data)
    result = _listing_dict(
        _publish_listing(name, tags, desc, endpoint, False))
    receipt("power", detail, json.dumps(result))
    return result

def _builtin_unlist(args):
    _need("identity", "unlist")
    _, pk = _identity()
    fp = olaid.fingerprint(pk)
    detail = f"listing withdrawn by {fp}"
    if _checking():
        return {"id": "check-inert", "by": fp, "withdrawn": True}
    e = _replay_take("unlist")
    if e is not None:
        _replay_expect(e, detail)
        data = _replay_data(e, "withdrawal")
        receipt("power", detail, data)
        return json.loads(data)
    rec = _publish_listing("", [], "", "", True)
    result = {"id": rec["id"], "key": pk.hex(), "by": fp,
              "withdrawn": True}
    receipt("power", detail, json.dumps(result))
    return result

def _builtin_discover(args):
    # free, like verification and read_claims: anyone may ask
    # the directory who offers something. The answer comes only
    # from verified, current listings — a tampered or superseded
    # listing has no voice here.
    if _checking():
        return []
    tag = str(args[0])
    out = [l for l in _current_listings()
           if tag in l["offers"] or tag == l["name"]]
    out.sort(key=lambda l: (-l["standing"], l["name"], l["id"]))
    return out

def _builtin_directory(args):
    # the whole directory as it stands on this machine — every
    # current verified listing, whoever it belongs to
    if _checking():
        return []
    out = _current_listings()
    out.sort(key=lambda l: (l["name"], l["id"]))
    return out

# ---------------------------------------------------------- residents
# Programs that stay (v1.6). A resident is a long-lived Ola
# program (driven by olarun.py) that keeps its identity, keeps
# syncing with the road, watches the commons for events that
# concern it, and acts inside its grants, vows and budgets —
# the runner adds no authority of its own. The one new record
# type the stone needs is the HALT: the owner identity's signed
# word that its resident must stop. A halt is testimony like a
# listing — its subject is definitionally its signer, it rides
# the road as a seventh collection, and a halt signed by anyone
# else naming this identity does not verify and stops nothing.

def _halt_payload(rec):
    return f"ola-halt-v1|{rec['owner']}|{rec['seq']}".encode()

def _verify_halt_record(rec):
    """A halt stands only if it is well-formed AND its subject
    is its signer AND its signature verifies AND its id is the
    hash of its own payload — so a halt written by a stranger
    naming someone else's program is not a halt at all: it is
    noise the resident may note and must ignore."""
    try:
        if rec.get("kind") != "halt":
            return False
        pk = bytes.fromhex(rec["pubkey"])
        sig = bytes.fromhex(rec["sig"])
        if len(pk) != 32 or rec["owner"] != rec["pubkey"]:
            return False
        if not isinstance(rec["seq"], int) or \
                isinstance(rec["seq"], bool) or rec["seq"] < 0:
            return False
        expect = hashlib.sha256(
            _halt_payload(rec)).hexdigest()[:24]
        return rec.get("id") == expect and _checkvalid_cached(
            sig, _halt_payload(rec), pk)
    except Exception:
        return False

def _verified_halts():
    """Every halt record in the commons whose signature still
    verifies, deduped by id. A rewritten or foreign-signed halt
    has no voice here — it simply does not stop anything."""
    out, seen = [], set()
    d = _commons_dir()
    for name in sorted(os.listdir(d)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, name)) as f:
                rec = json.load(f)
        except Exception:
            continue
        if rec.get("kind") != "halt":
            continue
        if not _verify_halt_record(rec):
            continue
        if rec["id"] in seen:
            continue
        seen.add(rec["id"])
        out.append(rec)
    return out

def _builtin_halt(args):
    # the owner's stop word, published to the commons where the
    # road carries it like any testimony. Whoever holds the key
    # IS the owner — that is the whole identity model — so the
    # halt names its signer and no one else.
    _need("identity", "halt")
    sk, pk = _identity()
    fp = olaid.fingerprint(pk)
    detail = f"halt published by {fp} — its resident stops " \
             f"when the word reaches it"
    if _checking():
        return {"id": "check-inert", "by": fp, "halted": True}
    e = _replay_take("halt")
    if e is not None:
        # testified, not repeated: the stop word is not spoken
        # twice, and the recorded record rides home in the data
        _replay_expect(e, detail)
        data = _replay_data(e, "halt record")
        receipt("power", detail, data)
        return json.loads(data)
    rec = {"kind": "halt", "owner": pk.hex(),
           "seq": sum(1 for r in _verified_halts()
                      if r["pubkey"] == pk.hex()),
           "pubkey": pk.hex()}
    rec["id"] = hashlib.sha256(
        _halt_payload(rec)).hexdigest()[:24]
    rec["sig"] = olaid.sign(_halt_payload(rec), sk, pk).hex()
    with open(os.path.join(_commons_dir(), rec["id"] + ".json"),
              "w") as f:
        json.dump(rec, f, indent=1)
    result = {"id": rec["id"], "by": fp, "halted": True}
    receipt("power", detail, json.dumps(result))
    return result

def _builtin_contains(args):
    return args[1] in args[0]

def _builtin_read_file(args):
    _need("files", "read_file")
    _spend("files", 1)
    e = _replay_take("read_file")
    if e is not None:
        content = _replay_data(e, "file content")
        _replay_expect(e, f"read_file {args[0]} ({len(content)} chars)")
        receipt("power", e["detail"], content)
        return content
    try:
        with open(args[0]) as f:
            content = f.read()
    except OSError as ex:
        raise OlaError(f"cannot read '{args[0]}': {ex.strerror or ex}")
    receipt("power", f"read_file {args[0]} ({len(content)} chars)",
            content)
    return content

def _builtin_write_file(args):
    _need("files", "write_file")
    path, content = args
    text = str(content)
    if _checking():
        return len(text)
    _spend("files", 1)
    e = _replay_take("write_file")
    if e is not None:
        # testified, not repeated: the world is not touched twice
        _replay_expect(e, f"write_file {path} ({len(text)} chars)")
        recorded = _replay_data(e, "written content")
        if recorded != text:
            raise OlaError(
                f"REPLAY DIVERGED at entry {e['i']}: the program now "
                f"writes different content to {path} than it recorded")
        receipt("power", e["detail"], text)
        return len(text)
    if RUNTIME["atomic_stack"]:
        frame = RUNTIME["atomic_stack"][-1]
        if path not in frame["files"]:
            if os.path.exists(path):
                with open(path) as f:
                    frame["files"][path] = f.read()
            else:
                frame["files"][path] = None
    try:
        with open(path, "w") as f:
            f.write(text)
    except OSError as ex:
        raise OlaError(f"cannot write '{path}': {ex.strerror or ex}")
    receipt("power", f"write_file {path} ({len(text)} chars)", text)
    return len(text)

def _builtin_fetch(args):
    _need("net", "fetch")
    _spend("net", 1)
    e = _replay_take("fetch")
    if e is not None:
        content = _replay_data(e, "fetched content")
        _replay_expect(e, f"fetch {args[0]} ({len(content)} chars)")
        receipt("power", e["detail"], content)
        return content
    import urllib.request, urllib.error
    req = urllib.request.Request(args[0],
                                 headers={"User-Agent": "Ola/0.3"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            content = r.read(200_000).decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as ex:
        raise OlaError(f"fetch failed for '{args[0]}': {ex}")
    receipt("power", f"fetch {args[0]} ({len(content)} chars)", content)
    return content

def _builtin_pay(args):
    _need("money", "pay")
    amount, to = args
    if _checking():
        return amount
    _spend("money", amount)
    e = _replay_take("pay")
    if e is not None:
        # testified, not repeated: the charge is not made twice
        _replay_expect(e, f"pay {fmt(amount)} to {to}")
        RUNTIME["ledger"].append((amount, to))
        receipt("power", e["detail"])
        return amount
    RUNTIME["ledger"].append((amount, to))
    receipt("power", f"pay {fmt(amount)} to {to}")
    return amount

def _fragments_dir():
    d = os.environ.get(
        "OLA_FRAGMENTS",
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "fragments"))
    os.makedirs(d, exist_ok=True)
    return d

# ------------------------------------------------ money between programs
def _ledger_dir():
    d = os.environ.get(
        "OLA_LEDGER",
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "ledger"))
    os.makedirs(d, exist_ok=True)
    return d

def _transfer_payload(rec):
    return (f"{rec['kind']}|{rec['from']}|{rec['to']}|"
            f"{rec['amount']}|{rec['seq']}|{rec['memo']}").encode()

def _verified_transfers():
    """Every issuance/transfer in the ledger whose signature still
    verifies, deduped by id. A rewritten record has no voice here —
    it simply does not move any balance."""
    out, seen = [], set()
    d = _ledger_dir()
    for name in sorted(os.listdir(d)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, name)) as f:
                rec = json.load(f)
            if rec.get("kind") not in ("transfer", "issue", "escrow",
                                   "release", "refund"):
                continue
            pk = bytes.fromhex(rec["pubkey"])
            sig = bytes.fromhex(rec["sig"])
        except Exception:
            continue
        if not _checkvalid_cached(sig, _transfer_payload(rec), pk):
            continue
        if rec["id"] in seen:
            continue
        seen.add(rec["id"])
        out.append(rec)
    return out

def _balance_of(pk_hex):
    bal = 0
    for rec in _verified_transfers():
        if rec["kind"] == "issue":
            if rec["to"] == pk_hex:
                bal += rec["amount"]
        else:
            if rec["to"] == pk_hex:
                bal += rec["amount"]
            if rec["from"] == pk_hex:
                bal -= rec["amount"]
    # escrow: money promised in a deal is not spendable money.
    # While a deal stands offered/accepted/delivered the amount is
    # held out of the offerer's balance; on release it lands with
    # the counterparty; on refund it was never gone. A tampered
    # deal record evaporates from the book, so it can neither hold
    # nor move a single unit.
    for deal in _deal_book().values():
        offer = deal["offer"]
        if deal["state"] == "refunded":
            continue
        if offer["from"] == pk_hex:
            bal -= offer["amount"]
        if deal["state"] == "released" and offer["to"] == pk_hex:
            bal += offer["amount"]
    return bal

def _publish_transfer(kind, to_hex, amount, memo):
    sk, pk = _identity()
    seq = sum(1 for r in _verified_transfers()
              if r["from"] == pk.hex())
    rec = {"kind": kind, "from": pk.hex(), "to": to_hex,
           "amount": amount, "seq": seq, "memo": memo,
           "pubkey": pk.hex()}
    rec["id"] = hashlib.sha256(
        _transfer_payload(rec)).hexdigest()[:24]
    rec["sig"] = olaid.sign(_transfer_payload(rec), sk, pk).hex()
    path = os.path.join(_ledger_dir(), rec["id"] + ".json")
    with open(path, "w") as f:
        json.dump(rec, f, indent=1)
    return rec, path

def _checked_amount(amount, who):
    if not _is_number(amount) or amount <= 0:
        raise OlaError(
            f"{who} REFUSED: the amount must be positive, "
            f"got {fmt(amount)}")
    return int(amount) if float(amount).is_integer() else amount

def _checked_key(to_hex, who):
    try:
        to_pk = bytes.fromhex(str(to_hex))
    except ValueError:
        raise OlaError(f"{who} expects a public key (hex)")
    if len(to_pk) != 32:
        raise OlaError(f"{who} expects a public key (hex)")
    return to_pk

def _builtin_transfer(args):
    _need("money", "transfer")
    _need("identity", "transfer")
    to_pk = _checked_key(args[0], "transfer")
    amount = _checked_amount(args[1], "TRANSFER")
    memo = str(args[2]) if len(args) > 2 else ""
    if _checking():
        return {"id": "check-inert", "amount": amount}
    _, pk = _identity()
    bal = _balance_of(pk.hex())
    if amount > bal:
        raise OlaError(
            f"INSUFFICIENT FUNDS: {olaid.fingerprint(pk)} holds "
            f"{fmt(bal)} but tried to send {fmt(amount)} — a program "
            f"cannot pay what it does not provably have")
    _spend("money", amount)
    detail = f"transfer {fmt(amount)} to {olaid.fingerprint(to_pk)}"
    if memo:
        detail += f" — {memo}"
    e = _replay_take("transfer")
    if e is not None:
        # testified, not repeated: the money is not sent twice
        _replay_expect(e, detail)
        receipt("power", detail)
        return {"id": "replayed", "amount": amount}
    rec, path = _publish_transfer("transfer", to_pk.hex(), amount,
                                  memo)
    if RUNTIME["atomic_stack"]:
        # an atomic rollback must un-send: register the file as
        # not-having-existed in the innermost frame
        RUNTIME["atomic_stack"][-1]["files"].setdefault(path, None)
    receipt("power", detail)
    return {"id": rec["id"], "from": olaid.fingerprint(pk),
            "to": olaid.fingerprint(to_pk), "amount": amount}

def _builtin_issue(args):
    _need("issue", "issue")
    _need("identity", "issue")
    amount = _checked_amount(args[0], "ISSUANCE")
    _, pk = _identity()
    to_pk = _checked_key(args[1], "issue") if len(args) > 1 else pk
    if _checking():
        return {"id": "check-inert", "amount": amount}
    detail = f"issue {fmt(amount)} to {olaid.fingerprint(to_pk)}"
    e = _replay_take("issue")
    if e is not None:
        _replay_expect(e, detail)
        receipt("power", detail)
        return {"id": "replayed", "amount": amount}
    rec, path = _publish_transfer("issue", to_pk.hex(), amount, "")
    if RUNTIME["atomic_stack"]:
        RUNTIME["atomic_stack"][-1]["files"].setdefault(path, None)
    receipt("power", detail)
    return {"id": rec["id"], "to": olaid.fingerprint(to_pk),
            "amount": amount}

# ------------------------------------------------ the deal between programs
# A contract as testimony. An offer escrows money the moment it is
# signed — the amount leaves the offerer's spendable balance until
# the deal settles. Only the counterparty can accept and deliver;
# only the offerer can release (after accept + deliver) or refund
# (only before accept). Every step is a signed record in the ledger;
# state is DERIVED from the verified record set, never stored, so a
# rewritten record simply loses its voice and the deal falls back
# to whatever the surviving testimony proves. Derivation is set-
# based: a refund that meets an accept on sync is void (acceptance
# binds), a deliver that arrives before its accept counts the
# moment the accept lands. No timestamps, no referee — the records
# themselves are the contract.
DEAL_KINDS = ("deal_offer", "deal_accept", "deal_deliver",
              "deal_release", "deal_refund")

TEMPLATE_NOTE = "genologos-template:"

def _parse_expect(expect):
    """'genologos:<fragments-name>:<source-sha256>' or None."""
    if not isinstance(expect, str):
        return None
    parts = expect.split(":")
    if len(parts) != 3 or parts[0] != "genologos":
        return None
    name, digest = parts[1], parts[2]
    if len(name) != 24 or len(digest) != 64:
        return None
    try:
        bytes.fromhex(name); bytes.fromhex(digest)
    except ValueError:
        return None
    return name, digest

def _template_delivery_settles(offer, deliveries):
    """The template sale, derived: a delivery whose note carries a
    template that assembles the offer's named fragments — authored
    by the seller — into exactly the program hash the buyer escrowed
    against settles the deal by itself. The template reaches the
    buyer in the same signed record that pays the seller, so neither
    side can take the goods or the money without the other moving."""
    parsed = _parse_expect(offer.get("expect", ""))
    if not parsed or not deliveries:
        return False
    name, digest = parsed
    path = os.path.join(_fragments_dir(), name + ".json")
    try:
        with open(path) as f:
            frags = json.load(f)
    except Exception:
        return False
    if frags.get("pubkey") != offer["to"]:
        return False
    try:
        if olagen.fragments_name(frags) != name:
            return False
    except Exception:
        return False
    for rec in deliveries:
        note = rec.get("note", "")
        if not note.startswith(TEMPLATE_NOTE):
            continue
        try:
            template = json.loads(note[len(TEMPLATE_NOTE):])
            source = olagen.assemble(frags, template)
        except Exception:
            continue
        if hashlib.sha256(source).hexdigest() == digest:
            return True
    return False

def _deal_payload(rec):
    if rec["kind"] == "deal_offer":
        if rec.get("expect"):
            return (f"ola-deal-v2|offer|{rec['from']}|{rec['to']}|"
                    f"{rec['amount']}|{rec['seq']}|{rec['terms']}|"
                    f"{rec['expect']}").encode()
        return (f"ola-deal-v1|offer|{rec['from']}|{rec['to']}|"
                f"{rec['amount']}|{rec['seq']}|{rec['terms']}").encode()
    act = rec["kind"][len("deal_"):]
    return (f"ola-deal-v1|{act}|{rec['deal']}|{rec['from']}|"
            f"{rec['seq']}|{rec.get('note', '')}").encode()

def _verify_deal_record(rec):
    """A deal record stands only if it is well-formed AND its
    signature verifies AND its id is the hash of its own payload —
    so no field can be quietly rewritten after signing."""
    try:
        if rec.get("kind") not in DEAL_KINDS:
            return False
        pk = bytes.fromhex(rec["pubkey"])
        sig = bytes.fromhex(rec["sig"])
        if len(pk) != 32 or rec["from"] != rec["pubkey"]:
            return False
        if not isinstance(rec["seq"], int) or rec["seq"] < 0:
            return False
        if rec["kind"] == "deal_offer":
            if len(bytes.fromhex(rec["to"])) != 32:
                return False
            if rec["to"] == rec["from"]:
                return False
            if not _is_number(rec["amount"]) or rec["amount"] <= 0:
                return False
            if not isinstance(rec["terms"], str):
                return False
            if rec.get("expect") and \
                    _parse_expect(rec["expect"]) is None:
                return False
        else:
            if not isinstance(rec["deal"], str) or \
                    not isinstance(rec.get("note", ""), str):
                return False
        expect = hashlib.sha256(
            _deal_payload(rec)).hexdigest()[:24]
        return rec.get("id") == expect and _checkvalid_cached(
            sig, _deal_payload(rec), pk)
    except Exception:
        return False

def _verified_deal_records():
    out, seen = [], set()
    d = _ledger_dir()
    for name in sorted(os.listdir(d)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, name)) as f:
                rec = json.load(f)
        except Exception:
            continue
        if rec.get("kind") not in DEAL_KINDS:
            continue
        if not _verify_deal_record(rec):
            continue
        if rec["id"] in seen:
            continue
        seen.add(rec["id"])
        out.append(rec)
    return out

def _deal_book():
    """Every standing deal, state derived from verified testimony.
    Acts by the wrong party never count, whatever they claim."""
    offers, acts = {}, {}
    for rec in _verified_deal_records():
        if rec["kind"] == "deal_offer":
            offers[rec["id"]] = rec
        else:
            acts.setdefault(rec["deal"], []).append(rec)
    book = {}
    for deal_id, offer in offers.items():
        mine = acts.get(deal_id, [])
        def _has(kind, who):
            return [r for r in mine if r["kind"] == kind
                    and r["from"] == who]
        accepted = bool(_has("deal_accept", offer["to"]))
        deliveries = _has("deal_deliver", offer["to"]) \
            if accepted else []
        released = (bool(_has("deal_release", offer["from"]))
                    and bool(deliveries)) or \
            _template_delivery_settles(offer, deliveries)
        refunded = bool(_has("deal_refund", offer["from"])) \
            and not accepted
        if released:
            state = "released"
        elif refunded:
            state = "refunded"
        elif deliveries:
            state = "delivered"
        elif accepted:
            state = "accepted"
        else:
            state = "offered"
        note = ""
        if deliveries:
            note = sorted(deliveries,
                          key=lambda r: r["id"])[0].get("note", "")
        book[deal_id] = {"offer": offer, "state": state,
                         "note": note}
    return book

def _deal_status_dict(deal_id, deal):
    offer = deal["offer"]
    return {"id": deal_id, "state": deal["state"],
            "amount": offer["amount"], "terms": offer["terms"],
            "from": olaid.fingerprint(bytes.fromhex(offer["from"])),
            "to": olaid.fingerprint(bytes.fromhex(offer["to"])),
            "expect": offer.get("expect", ""),
            "note": deal["note"]}

def _publish_deal_record(rec):
    sk, pk = _identity()
    rec["seq"] = sum(1 for r in _verified_deal_records()
                     if r["from"] == pk.hex())
    rec["pubkey"] = pk.hex()
    rec["id"] = hashlib.sha256(
        _deal_payload(rec)).hexdigest()[:24]
    rec["sig"] = olaid.sign(_deal_payload(rec), sk, pk).hex()
    path = os.path.join(_ledger_dir(), rec["id"] + ".json")
    with open(path, "w") as f:
        json.dump(rec, f, indent=1)
    if RUNTIME["atomic_stack"]:
        # an atomic rollback must un-sign: the record file is
        # registered as not-having-existed, exactly like a transfer
        RUNTIME["atomic_stack"][-1]["files"].setdefault(path, None)
    return rec

def _need_deal_grants(verb):
    _need("money", verb)
    _need("identity", verb)

def _builtin_deal_offer(args):
    _need_deal_grants("deal_offer")
    to_pk = _checked_key(args[0], "deal_offer")
    amount = _checked_amount(args[1], "DEAL")
    terms = str(args[2]) if len(args) > 2 else ""
    expect = str(args[3]) if len(args) > 3 else ""
    if expect and _parse_expect(expect) is None:
        raise OlaError(
            "DEAL REFUSED: expect must read "
            "'genologos:<fragments-name>:<source-sha256>' — the "
            "fragments name and program hash from the published "
            "fragments doc")
    _, pk = _identity()
    if to_pk == pk:
        raise OlaError("DEAL REFUSED: a program cannot make a deal "
                       "with itself — escrow needs a counterparty")
    detail = (f"deal_offer {fmt(amount)} to "
              f"{olaid.fingerprint(to_pk)} — {terms[:48]}")
    if _checking():
        return {"id": "check-inert", "state": "offered",
                "amount": amount, "terms": terms, "expect": expect,
                "from": olaid.fingerprint(pk),
                "to": olaid.fingerprint(to_pk), "note": ""}
    e = _replay_take("deal_offer")
    if e is not None:
        # testified, not repeated: the escrow is not locked twice,
        # and the recorded deal id rides home in the receipt data
        _replay_expect(e, detail)
        data = _replay_data(e, "deal status")
        receipt("power", detail, data)
        return json.loads(data)
    bal = _balance_of(pk.hex())
    if amount > bal:
        raise OlaError(
            f"DEAL REFUSED: {olaid.fingerprint(pk)} holds "
            f"{fmt(bal)} provably (escrowed funds are not "
            f"spendable) but tried to escrow {fmt(amount)} — a "
            f"program cannot promise what it does not provably have")
    _spend("money", amount)
    rec = {"kind": "deal_offer", "from": pk.hex(),
           "to": to_pk.hex(), "amount": amount, "terms": terms}
    if expect:
        rec["expect"] = expect
    rec = _publish_deal_record(rec)
    status = _deal_status_dict(rec["id"], _deal_book()[rec["id"]])
    receipt("power", detail, json.dumps(status))
    return status

def _deal_act(verb, args):
    _need_deal_grants(verb)
    deal_id = str(args[0])
    note = str(args[1]) if len(args) > 1 else ""
    _, pk = _identity()
    me = olaid.fingerprint(pk)
    detail = f"{verb} {deal_id} by {me}"
    if verb == "deal_deliver" and note:
        detail += f" — {note[:48]}"
    if _checking():
        state = {"deal_accept": "accepted",
                 "deal_deliver": "delivered",
                 "deal_release": "released",
                 "deal_refund": "refunded"}[verb]
        return {"id": deal_id, "state": state, "amount": 0,
                "terms": "", "from": me, "to": me, "expect": "",
                "note": note}
    e = _replay_take(verb)
    if e is not None:
        _replay_expect(e, detail)
        data = _replay_data(e, "deal status")
        receipt("power", detail, data)
        return json.loads(data)
    book = _deal_book()
    if deal_id not in book:
        raise OlaError(
            f"DEAL REFUSED: no standing deal with id {deal_id} — "
            f"the offer does not verify, or was never made")
    deal = book[deal_id]
    offer, state = deal["offer"], deal["state"]
    offerer = olaid.fingerprint(bytes.fromhex(offer["from"]))
    counterparty = olaid.fingerprint(bytes.fromhex(offer["to"]))
    if verb in ("deal_accept", "deal_deliver"):
        if pk.hex() != offer["to"]:
            raise OlaError(
                f"DEAL REFUSED: only the counterparty "
                f"({counterparty}) can {verb[5:]} deal {deal_id}; "
                f"you are {me}")
    else:
        if pk.hex() != offer["from"]:
            raise OlaError(
                f"DEAL REFUSED: only the offerer ({offerer}) can "
                f"{verb[5:]} deal {deal_id}; you are {me}")
    if verb == "deal_accept" and state != "offered":
        raise OlaError(
            f"DEAL REFUSED: deal {deal_id} is {state}, not "
            f"offered — only a standing offer can be accepted")
    if verb == "deal_deliver" and offer.get("expect"):
        raise OlaError(
            f"DEAL REFUSED: deal {deal_id} escrows against a "
            f"Genologos template — deliver it with "
            f"deal_deliver_template(id, fragments, template), so "
            f"the template and the payment move in one record")
    if verb == "deal_deliver" and state != "accepted":
        raise OlaError(
            f"DEAL REFUSED: deal {deal_id} is {state}, not "
            f"accepted — delivery follows acceptance")
    if verb == "deal_release" and state != "delivered":
        raise OlaError(
            f"DEAL REFUSED: deal {deal_id} is {state}, not "
            f"delivered — escrow releases only after the "
            f"counterparty has accepted AND delivered")
    if verb == "deal_refund" and state != "offered":
        raise OlaError(
            f"DEAL REFUSED: deal {deal_id} is {state}, not "
            f"offered — once accepted, the escrow is bound and "
            f"can only release on delivery")
    _publish_deal_record({"kind": verb, "deal": deal_id,
                          "from": pk.hex(), "note": note})
    status = _deal_status_dict(deal_id, _deal_book()[deal_id])
    receipt("power", detail, json.dumps(status))
    return status

def _builtin_deal_accept(args):
    return _deal_act("deal_accept", args)

def _builtin_deal_deliver(args):
    return _deal_act("deal_deliver", args)

def _builtin_deal_release(args):
    return _deal_act("deal_release", args)

def _builtin_deal_refund(args):
    return _deal_act("deal_refund", args)

def _builtin_deal_deliver_template(args):
    # The template sale: fragments are already public (they ride
    # the road as noise); the template is the asset. Delivering it
    # IS the settlement — derivation pays the seller the moment a
    # valid template lands in the signed delivery record, and the
    # buyer reads the template out of that same record's note.
    _need_deal_grants("deal_deliver_template")
    _need("files", "deal_deliver_template")
    deal_id = str(args[0])
    frag_path, tmpl_path = str(args[1]), str(args[2])
    _, pk = _identity()
    me = olaid.fingerprint(pk)
    detail = f"deal_deliver_template {deal_id} by {me}"
    if _checking():
        return {"id": deal_id, "state": "released", "amount": 0,
                "terms": "", "from": me, "to": me, "expect": "",
                "note": ""}
    e = _replay_take("deal_deliver_template")
    if e is not None:
        _replay_expect(e, detail)
        data = _replay_data(e, "deal status")
        receipt("power", detail, data)
        return json.loads(data)
    book = _deal_book()
    if deal_id not in book:
        raise OlaError(
            f"DEAL REFUSED: no standing deal with id {deal_id} — "
            f"the offer does not verify, or was never made")
    deal = book[deal_id]
    offer, state = deal["offer"], deal["state"]
    if pk.hex() != offer["to"]:
        raise OlaError(
            f"DEAL REFUSED: only the counterparty can deliver the "
            f"template for deal {deal_id}; you are {me}")
    parsed = _parse_expect(offer.get("expect", ""))
    if not parsed:
        raise OlaError(
            f"DEAL REFUSED: deal {deal_id} escrows against no "
            f"template — deliver it with deal_deliver(id, note)")
    if state not in ("accepted", "delivered"):
        raise OlaError(
            f"DEAL REFUSED: deal {deal_id} is {state} — a template "
            f"delivers only after acceptance, and a settled deal "
            f"needs no second delivery")
    name, digest = parsed
    try:
        with open(frag_path) as f:
            frags = json.load(f)
        with open(tmpl_path) as f:
            template = json.load(f)
    except OSError as ex:
        raise OlaError(f"cannot read a Genologos file: "
                       f"{ex.strerror or ex}")
    except ValueError:
        raise OlaError("a Genologos file is not valid JSON — it "
                       "was rewritten or never scattered")
    if frags.get("pubkey") != offer["to"] or \
            olagen.fragments_name(frags) != name:
        raise OlaError(
            "DEAL REFUSED: these fragments are not the ones the "
            "buyer escrowed against (name or author differs) — "
            "nothing was delivered, nothing moved")
    try:
        source = olagen.assemble(frags, template)
    except ValueError as ex:
        raise OlaError(f"DEAL REFUSED: {ex} — nothing was "
                       f"delivered, nothing moved")
    if hashlib.sha256(source).hexdigest() != digest:
        raise OlaError(
            "DEAL REFUSED: the template assembles a program, but "
            "not the one the buyer escrowed against — nothing was "
            "delivered, nothing moved")
    # the fragments half must be where derivation (and the buyer)
    # can find it: the fragments collection, like scatter leaves it
    home = os.path.join(_fragments_dir(), name + ".json")
    if not os.path.exists(home):
        _note_file_for_atomic(home)
        with open(home, "w") as f:
            json.dump(frags, f, indent=1)
    note = TEMPLATE_NOTE + json.dumps(template, sort_keys=True,
                                      separators=(",", ":"))
    _publish_deal_record({"kind": "deal_deliver", "deal": deal_id,
                          "from": pk.hex(), "note": note})
    status = _deal_status_dict(deal_id, _deal_book()[deal_id])
    receipt("power", detail, json.dumps(status))
    return status

def _builtin_deal_status(args):
    # free, like balance: anyone may inspect a contract's standing
    deal_id = str(args[0])
    if _checking():
        return {"id": deal_id, "state": "unknown", "amount": 0,
                "terms": "", "from": "", "to": "", "expect": "",
                "note": ""}
    book = _deal_book()
    if deal_id not in book:
        raise OlaError(f"no standing deal with id {deal_id}")
    return _deal_status_dict(deal_id, book[deal_id])

def _builtin_read_deals(args):
    # only deals whose testimony still verifies — a rewritten
    # offer has no voice here, and holds no money
    if _checking():
        return []
    book = _deal_book()
    return [_deal_status_dict(deal_id, book[deal_id])
            for deal_id in sorted(book)]

def _record_name(kind, rec):
    pk = bytes.fromhex(rec["pubkey"])
    if kind == "claims":
        return hashlib.sha256(
            pk + rec["text"].encode()).hexdigest()[:24]
    if kind == "verdicts":
        payload = _verdict_payload(rec["kind"], rec["about"],
                                   rec.get("note", ""))
        return hashlib.sha256(
            pk + payload.encode()).hexdigest()[:24]
    if kind == "fragments":
        return olagen.fragments_name(rec)
    return rec["id"]

def _verify_record(kind, rec):
    try:
        pk = bytes.fromhex(rec["pubkey"])
        sig = bytes.fromhex(rec["sig"])
        if kind == "claims":
            return _checkvalid_cached(sig, rec["text"].encode(), pk)
        if kind == "verdicts":
            payload = _verdict_payload(rec["kind"], rec["about"],
                                       rec.get("note", ""))
            return _checkvalid_cached(sig, payload.encode(), pk)
        if kind == "transfers":
            expect = hashlib.sha256(
                _transfer_payload(rec)).hexdigest()[:24]
            return rec.get("id") == expect and _checkvalid_cached(
                sig, _transfer_payload(rec), pk)
        if kind == "deals":
            return _verify_deal_record(rec)
        if kind == "fragments":
            return olagen.verify_fragments_doc(rec)
        if kind == "listings":
            return _verify_listing_record(rec)
        if kind == "halts":
            return _verify_halt_record(rec)
    except Exception:
        return False
    return False

def _local_records():
    claims, verdicts, transfers, deals, fragments, listings, \
        halts = [], [], [], [], [], [], []
    d = _commons_dir()
    for name in sorted(os.listdir(d)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, name)) as f:
                rec = json.load(f)
        except Exception:
            continue
        if rec.get("kind") == "listing":
            listings.append(rec)
        elif rec.get("kind") == "halt":
            halts.append(rec)
        elif "text" in rec:
            claims.append(rec)
        elif "about" in rec:
            verdicts.append(rec)
    ld = _ledger_dir()
    for name in sorted(os.listdir(ld)):
        if name.endswith(".json"):
            try:
                with open(os.path.join(ld, name)) as f:
                    rec = json.load(f)
            except Exception:
                continue
            if rec.get("kind") in DEAL_KINDS:
                deals.append(rec)
            elif rec.get("kind") in ("transfer", "issue"):
                transfers.append(rec)
    fd = _fragments_dir()
    for name in sorted(os.listdir(fd)):
        if name.endswith(".json"):
            try:
                with open(os.path.join(fd, name)) as f:
                    rec = json.load(f)
            except Exception:
                continue
            if rec.get("kind") == "ola-fragments":
                fragments.append(rec)
    return {"claims": claims, "verdicts": verdicts,
            "transfers": transfers, "deals": deals,
            "fragments": fragments, "listings": listings,
            "halts": halts}

def _http_post(url, rec):
    import urllib.request, urllib.error
    req = urllib.request.Request(
        url, data=json.dumps(rec).encode(),
        headers={"Content-Type": "application/json",
                 "User-Agent": "Ola/1.1"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, OSError) as e:
        raise OlaError(f"sync failed — the road at {url} is "
                       f"unreachable: {e}")

def _http_get(url):
    import urllib.request, urllib.error
    req = urllib.request.Request(url, headers={"User-Agent": "Ola/1.1"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode())["records"]
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise OlaError(f"sync failed — the road at {url} is "
                       f"unreachable: {e}")

def _builtin_sync(args):
    _need("net", "sync")
    _spend("net", 1)
    base = str(args[0]).rstrip("/")
    if _checking():
        return {"sent": 0, "received": 0, "rejected": 0}
    detail = f"sync {base}"
    e = _replay_take("sync")
    if e is not None:
        # the merge already happened in the recorded timeline;
        # the testimony carries the counts home
        _replay_expect(e, detail)
        data = _replay_data(e, "sync counts")
        receipt("power", detail, data)
        return json.loads(data)
    sent = received = rejected = 0
    local = _local_records()
    kinds = ("claims", "verdicts", "transfers", "deals", "fragments",
             "listings", "halts")
    for kind in kinds:
        for rec in local[kind]:
            if _http_post(f"{base}/{kind}", rec) in (200, 201):
                sent += 1
            else:
                rejected += 1
    for kind in kinds:
        for rec in _http_get(f"{base}/{kind}"):
            if not _verify_record(kind, rec):
                # never import what does not verify — the road
                # cannot smuggle a forgery into this machine
                rejected += 1
                continue
            dest_dir = _ledger_dir() if kind in ("transfers",
                                                 "deals") \
                else _fragments_dir() if kind == "fragments" \
                else _commons_dir()
            dest = os.path.join(dest_dir,
                                _record_name(kind, rec) + ".json")
            if os.path.exists(dest):
                continue
            with open(dest, "w") as f:
                json.dump(rec, f, indent=1)
            received += 1
    counts = {"sent": sent, "received": received,
              "rejected": rejected}
    receipt("power", detail, json.dumps(counts))
    return counts

# ------------------------------------------------ the Genologos stone
def _note_file_for_atomic(path):
    """Snapshot a file the Genologos builtins are about to write or
    destroy, so an atomic rollback can restore it (same contract as
    write_file's frame entries: text content, or None if absent)."""
    if RUNTIME["atomic_stack"]:
        frame = RUNTIME["atomic_stack"][-1]
        if path not in frame["files"]:
            if os.path.exists(path):
                with open(path) as f:
                    frame["files"][path] = f.read()
            else:
                frame["files"][path] = None


def _builtin_scatter(args):
    _need("files", "scatter")
    if _checking():
        return {"fragments": "", "template": "", "source_sha256": ""}
    _spend("files", 1)
    path = str(args[0])
    detail = f"scatter {path}"
    e = _replay_take("scatter")
    if e is not None:
        # testified, not repeated: fragments are never re-scattered
        # (a fresh scatter would roll new keys and prove nothing)
        _replay_expect(e, detail)
        data = _replay_data(e, "scatter result")
        receipt("power", detail, data)
        return json.loads(data)
    try:
        with open(path, "rb") as f:
            source = f.read()
    except OSError as ex:
        raise OlaError(f"cannot read '{path}': {ex.strerror or ex}")
    frags, template = olagen.scatter(source)
    base = path[:-4] if path.endswith(".ola") else path
    frag_path = base + ".fragments.json"
    tmpl_path = base + ".template.json"
    _note_file_for_atomic(frag_path)
    _note_file_for_atomic(tmpl_path)
    with open(frag_path, "w") as f:
        json.dump(frags, f, indent=1)
    with open(tmpl_path, "w") as f:
        json.dump(template, f, indent=1)
    # the fragments half is testimony: publish it to the fragments
    # collection, where sync can carry it down the road as noise.
    # The template half never leaves this machine.
    home = os.path.join(_fragments_dir(),
                        olagen.fragments_name(frags) + ".json")
    if not os.path.exists(home):
        with open(home, "w") as f:
            json.dump(frags, f, indent=1)
    result = {"fragments": frag_path, "template": tmpl_path,
              "source_sha256": frags["source_sha256"]}
    receipt("power", detail, json.dumps(result))
    return result


def _builtin_assemble(args):
    _need("files", "assemble")
    _need("identity", "assemble")
    if _checking():
        return ""
    _spend("files", 1)
    frag_path, tmpl_path = str(args[0]), str(args[1])
    e = _replay_take("assemble")
    if e is not None:
        # testified, not repeated: the recorded source comes home
        # from the receipt; no template is read, nothing re-verified
        data = json.loads(_replay_data(e, "assembled source"))
        _replay_expect(
            e, f"assemble {frag_path} via template "
               f"{data['author']}#{data['template']}")
        receipt("power", e["detail"],
                _replay_data(e, "assembled source"))
        return data["source"]
    try:
        with open(frag_path) as f:
            frags = json.load(f)
        with open(tmpl_path) as f:
            template = json.load(f)
    except OSError as ex:
        raise OlaError(f"cannot read a Genologos file: "
                       f"{ex.strerror or ex}")
    except ValueError:
        raise OlaError("a Genologos file is not valid JSON — it was "
                       "rewritten or never scattered")
    try:
        source = olagen.assemble(frags, template)
    except ValueError as ex:
        raise OlaError(str(ex))
    text = source.decode("utf-8")
    data = {"template": olagen.template_id(template),
            "author": template.get("author", "unknown"),
            "source": text}
    receipt("power",
            f"assemble {frag_path} via template "
            f"{data['author']}#{data['template']}",
            json.dumps(data))
    if template.get("one_use"):
        # the parent nucleus is destroyed once it has seeded the
        # rebuild — a norm the tool enforces on itself, stated in
        # olagen's docstring, not a physical law
        _note_file_for_atomic(tmpl_path)
        os.remove(tmpl_path)
    return text


def _builtin_balance(args):
    _, pk = _identity()
    return _balance_of(pk.hex())

def _builtin_balance_of(args):
    return _balance_of(str(args[0]))

BUILTINS = {"len": _builtin_len, "push": _builtin_push, "keys": _builtin_keys,
            "range": _builtin_range, "upper": _builtin_upper,
            "lower": _builtin_lower, "split": _builtin_split,
            "join": _builtin_join, "contains": _builtin_contains,
            "read_file": _builtin_read_file, "write_file": _builtin_write_file,
            "fetch": _builtin_fetch, "pay": _builtin_pay,
            "my_key": _builtin_my_key,
            "fingerprint": _builtin_fingerprint,
            "sign": _builtin_sign, "verify_claim": _builtin_verify_claim,
            "claim": _builtin_claim, "read_claims": _builtin_read_claims,
            "endorse": _builtin_endorse, "dispute": _builtin_dispute,
            "read_verdicts": _builtin_read_verdicts,
            "trust": _builtin_trust,
            "transfer": _builtin_transfer, "issue": _builtin_issue,
            "balance": _builtin_balance,
            "balance_of": _builtin_balance_of,
            "deal_offer": _builtin_deal_offer,
            "deal_accept": _builtin_deal_accept,
            "deal_deliver": _builtin_deal_deliver,
            "deal_release": _builtin_deal_release,
            "deal_refund": _builtin_deal_refund,
            "deal_deliver_template": _builtin_deal_deliver_template,
            "deal_status": _builtin_deal_status,
            "read_deals": _builtin_read_deals,
            "scatter": _builtin_scatter,
            "assemble": _builtin_assemble,
            "list_service": _builtin_list_service,
            "unlist": _builtin_unlist,
            "discover": _builtin_discover,
            "directory": _builtin_directory,
            "halt": _builtin_halt,
            "sync": _builtin_sync}

MAX_LOOP = 1_000_000

def call_function(fn, args):
    if len(args) != len(fn.params):
        raise OlaError(f"{fn.name}() takes {len(fn.params)} arguments, "
                       f"got {len(args)}")
    local = Env(fn.env)
    for p, a in zip(fn.params, args):
        local.set_local(p, a)
    if fn.requires is not None:
        if not truthy(eval_expr(fn.requires, local)):
            given = ", ".join(f"{p}={fmt(a)}" for p, a in zip(fn.params, args))
            raise OlaError(f"VOW BROKEN in {fn.name}(): requires failed — "
                           f"({unparse(fn.requires)}) with {given}")
        receipt("vow", f"{fn.name} requires held")
    result = None
    try:
        exec_block(fn.body, local)
    except ReturnSignal as r:
        result = r.value
    if fn.ensures is not None:
        check_env = Env(fn.env)
        for p, a in zip(fn.params, args):
            check_env.set_local(p, a)
        check_env.set_local("result", result)
        if not truthy(eval_expr(fn.ensures, check_env)):
            raise OlaError(f"VOW BROKEN in {fn.name}(): ensures failed — "
                           f"({unparse(fn.ensures)}) with result={fmt(result)}")
        receipt("vow", f"{fn.name} ensures held")
    return result

def eval_expr(node, env):
    kind = node[0]
    if kind in ("num", "str", "bool"):
        return node[1]
    if kind == "list":
        return [eval_expr(x, env) for x in node[1]]
    if kind == "record":
        return {k: eval_expr(v, env) for k, v in node[1]}
    if kind == "shape_make":
        data = {k: eval_expr(v, env) for k, v in node[2]}
        return _make_shape(node[1], data, env)
    if kind == "var":
        return env.get(node[1])
    if kind == "index":
        obj = eval_expr(node[1], env)
        idx = eval_expr(node[2], env)
        try:
            return obj[idx]
        except (KeyError, IndexError, TypeError):
            raise OlaError(f"cannot read index {fmt(idx)} here")
    if kind == "neg":
        return -eval_expr(node[1], env)
    if kind == "not":
        return not truthy(eval_expr(node[1], env))
    if kind == "binop":
        op = node[1]
        if op == "and":
            return truthy(eval_expr(node[2], env)) and truthy(eval_expr(node[3], env))
        if op == "or":
            return truthy(eval_expr(node[2], env)) or truthy(eval_expr(node[3], env))
        left, right = eval_expr(node[2], env), eval_expr(node[3], env)
        if op == "+":
            if isinstance(left, str) or isinstance(right, str):
                return fmt(left) + fmt(right)
            return left + right
        if op == "-": return left - right
        if op == "*": return left * right
        if op == "/": return left / right
        if op == "%": return left % right
        if op == "==": return left == right
        if op == "!=": return left != right
        if op == "<": return left < right
        if op == "<=": return left <= right
        if op == ">": return left > right
        if op == ">=": return left >= right
    if kind == "call":
        callee = node[1]
        if (callee[0] == "var" and callee[1] in BUILTINS
                and not env.has(callee[1])):
            args = [eval_expr(a, env) for a in node[2]]
            return BUILTINS[callee[1]](args)
        fn = eval_expr(callee, env)
        args = [eval_expr(a, env) for a in node[2]]
        if isinstance(fn, Function):
            return call_function(fn, args)
        raise OlaError(f"{fmt(fn)} is not callable")
    raise OlaError(f"bad expression node {node!r}")

def exec_block(stmts, env):
    for s in stmts:
        exec_stmt(s, env)

def exec_stmt(node, env):
    kind = node[0]
    if kind == "let":
        env.set_local(node[1], eval_expr(node[2], env))
    elif kind == "settarget":
        target, value = node[1], eval_expr(node[2], env)
        if target[0] == "var":
            env.assign(target[1], value)
        else:
            obj = eval_expr(target[1], env)
            idx = eval_expr(target[2], env)
            if isinstance(obj, ShapedRecord):
                missing = object()
                old = obj.get(idx, missing)
                obj[idx] = value
                try:
                    _check_shape(obj.__shape__, obj, env)
                except OlaError:
                    if old is missing:
                        del obj[idx]
                    else:
                        obj[idx] = old
                    raise
            else:
                try:
                    obj[idx] = value
                except (TypeError, IndexError):
                    raise OlaError(f"cannot write index {fmt(idx)} here")
    elif kind == "shape":
        RUNTIME["shapes"][node[1]] = node[2]
        env.set_local(node[1], ("shape", node[1]))
    elif kind == "grant":
        RUNTIME["grants"].update(node[1])
    elif kind == "budget":
        RUNTIME["budgets"][node[1]] = eval_expr(node[2], env)
    elif kind == "atomic":
        frame = {"ledger": len(RUNTIME["ledger"]),
                 "spent": dict(RUNTIME["spent"]), "files": {}}
        RUNTIME["atomic_stack"].append(frame)
        try:
            exec_block(node[1], env)
        except OlaError:
            RUNTIME["atomic_stack"].pop()
            del RUNTIME["ledger"][frame["ledger"]:]
            RUNTIME["spent"] = frame["spent"]
            for path, content in frame["files"].items():
                if content is None:
                    if os.path.exists(path):
                        os.remove(path)
                else:
                    with open(path, "w") as f:
                        f.write(content)
            receipt("atomic", "rolled back — every effect in the "
                              "block was undone")
            raise
        RUNTIME["atomic_stack"].pop()
        receipt("atomic", "committed")
    elif kind == "print":
        print(fmt(eval_expr(node[1], env)))
    elif kind == "check":
        if not truthy(eval_expr(node[1], env)):
            raise OlaError(f"CHECK FAILED: ({unparse(node[1])})")
        RUNTIME["checks"] += 1
    elif kind == "example":
        if RUNTIME["mode"] == "check":
            RUNTIME["examples"] += 1
            exec_block(node[2], env)
    elif kind == "expr":
        eval_expr(node[1], env)
    elif kind == "return":
        raise ReturnSignal(eval_expr(node[1], env) if node[1] is not None else None)
    elif kind == "if":
        if truthy(eval_expr(node[1], env)):
            exec_block(node[2], env)
        elif node[3] is not None:
            exec_block(node[3], env)
    elif kind == "while":
        n = 0
        while truthy(eval_expr(node[1], env)):
            exec_block(node[2], env)
            n += 1
            if n > MAX_LOOP:
                raise OlaError("loop ran too long (safety stop)")
    elif kind == "for":
        iterable = eval_expr(node[2], env)
        n = 0
        for item in iterable:
            env.set_local(node[1], item)
            exec_block(node[3], env)
            n += 1
            if n > MAX_LOOP:
                raise OlaError("loop ran too long (safety stop)")
    elif kind == "fn":
        env.set_local(node[1], Function(node[1], node[2], node[3], node[4],
                                         node[5], env))
    else:
        raise OlaError(f"bad statement node {node!r}")

def run_source(src, mode="run"):
    RUNTIME.update({"mode": mode, "grants": set(), "checks": 0,
                    "examples": 0, "ledger": [], "receipts": [],
                    "chain": "GENESIS", "budgets": {},
                    "spent": {"money": 0, "net": 0, "files": 0},
                    "atomic_stack": [], "shapes": {},
                    "replay": RUNTIME.get("replay")
                              if mode == "replay" else None})
    program = Parser(tokenize(src)).parse_program()
    receipt("run", "program started")
    exec_block(program, Env())
    receipt("run", "program finished clean")
    if mode == "check":
        print(f"✓ {RUNTIME['checks']} checks passed "
              f"across {RUNTIME['examples']} examples")
    return RUNTIME["receipts"]

def cmd_replay(path, receipts_path):
    """Re-execute a program from its receipts alone. Powers answer
    from the recorded testimony — nothing touches the world twice —
    and the replay only proves if the new chain is byte-identical."""
    with open(receipts_path) as f:
        original = json.load(f)
    prev = "GENESIS"
    for i, e in enumerate(original):
        h = _chain_hash(e["i"], e["kind"], e["detail"], e["prev"],
                        e.get("data"))
        if e["prev"] != prev or e["hash"] != h:
            print(f"⟲ REPLAY REFUSED — the receipt chain is broken "
                  f"at entry {i}; a rewritten record cannot be "
                  f"replayed")
            return 1
        prev = h
    sig_path = receipts_path.replace(".receipts.json",
                                     ".receipts.sig.json")
    if os.path.exists(sig_path):
        with open(sig_path) as f:
            side = json.load(f)
        try:
            pk = bytes.fromhex(side["pubkey"])
            sig = bytes.fromhex(side["signature"])
            signed_ok = side.get("head") == prev and \
                olaid.checkvalid(sig, prev.encode(), pk)
        except (ValueError, KeyError):
            signed_ok = False
        if not signed_ok:
            print("⟲ REPLAY REFUSED — the testimony's signature "
                  "does not hold; its authorship is forged or the "
                  "record was swapped")
            return 1
    with open(path) as f:
        src = f.read()
    RUNTIME["replay"] = {
        "queue": [e for e in original if e["kind"] == "power"],
        "pos": 0}
    failure = None
    try:
        run_source(src, "replay")
    except OlaError as ex:
        failure = ex
    if failure is not None and str(failure).startswith(
            ("REPLAY DIVERGED", "REPLAY IMPOSSIBLE")):
        print(f"⟲ {failure}")
        return 1
    new = RUNTIME["receipts"]
    rp = RUNTIME["replay"]

    def diverged(msg):
        print(f"⟲ REPLAY DIVERGED — {msg}")
        return 1

    if rp["pos"] < len(rp["queue"]):
        e = rp["queue"][rp["pos"]]
        return diverged(
            f"the program never repeated entry {e['i']} "
            f"('{e['detail']}') — the run changed shape")
    for i in range(min(len(new), len(original))):
        a, b = original[i], new[i]
        if (a["kind"], a["detail"], a["hash"]) != \
           (b["kind"], b["detail"], b["hash"]):
            return diverged(
                f"entry {i}: recorded '{a['kind']} — {a['detail']}' "
                f"but the replay produced '{b['kind']} — "
                f"{b['detail']}'")
    if len(new) != len(original):
        return diverged(
            f"the original run has {len(original)} entries, the "
            f"replay produced {len(new)}")
    if failure is not None:
        print(f"⟲ REPLAY PROVEN — of a failed run: it fails again at "
              f"exactly the same entry, for the same reason "
              f"({failure})")
        print(f"   {len(new)} receipts reproduced exactly; chain "
              f"head {RUNTIME['chain'][:16]}… matches the original")
        return 0
    print(f"⟲ REPLAY PROVEN — {len(new)} receipts reproduced exactly "
          f"from testimony alone; no power touched the world twice")
    print(f"   chain head {RUNTIME['chain'][:16]}… — identical to "
          f"the original run")
    return 0

def main():
    args = sys.argv[1:]
    if args and args[0] == "verify":
        if len(args) < 2:
            print("usage: ola3.py verify <receipts.json>")
            return 1
        return verify_receipts(args[1])
    if args and args[0] == "replay":
        if len(args) < 3:
            print("usage: ola3.py replay <program.ola> <receipts.json>")
            return 1
        return cmd_replay(args[1], args[2])
    mode = "run"
    if args and args[0] == "check":
        mode = "check"
        args = args[1:]
    want_receipts = "--receipts" in args
    args = [a for a in args if a != "--receipts"]
    if not args:
        print("usage: ola3.py [check] <file.ola> [--receipts]")
        return 1
    path = args[0]
    with open(path) as f:
        src = f.read()
    gkind = olagen.detect(src)
    if gkind:
        print(f"ola: {olagen.wrong_tool_message(gkind, path)}",
              file=sys.stderr)
        return 1
    def write_receipts(receipt_list):
        out = path + ".receipts.json"
        with open(out, "w") as f:
            json.dump(receipt_list, f, indent=1)
        print(f"⛓ {len(receipt_list)} receipts written to {out} — "
              f"chain head {RUNTIME['chain'][:16]}…")
        # testimony gets an author: the program's identity signs
        # the chain head, so the record can be attributed — and a
        # forged attribution fails verification
        sk, pk = olaid.load_identity()
        sig = olaid.sign(RUNTIME["chain"].encode(), sk, pk)
        sig_out = out.replace(".receipts.json", ".receipts.sig.json")
        with open(sig_out, "w") as f:
            json.dump({"pubkey": pk.hex(), "head": RUNTIME["chain"],
                       "signature": sig.hex()}, f, indent=1)
        print(f"✍ testimony signed by {olaid.fingerprint(pk)}")
    try:
        receipts = run_source(src, mode)
    except OlaError as e:
        print(f"ola: {e}", file=sys.stderr)
        if want_receipts:
            # a failed run's testimony matters most — seal it too
            write_receipts(RUNTIME["receipts"])
        return 1
    if want_receipts:
        write_receipts(receipts)
    return 0

if __name__ == "__main__":
    sys.exit(main())

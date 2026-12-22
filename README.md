# ola-road — the Eri road, deployed

`olaserve.py` is the road for the [Eri language](https://github.com/supernappy):
a dumb, keyless testimony server. It stores signed claims, verdicts,
transfers, deal records, Genologos fragments, directory listings and
resident halts, and carries them between machines. It holds no keys and
can sign nothing, so it never has to be trusted: it verifies every record
at the door (a forgery is refused on arrival, HTTP 403), and every client
verifies again on import — so even a road turned hostile can only
withhold, never forge. Withholding is visible in the counts; forgery is
impossible. That asymmetry is the whole design.

Run locally: `python3 olaserve.py [port]` (storage: `$OLA_SERVE_DIR` or
`./remote`). Deployed: binds `0.0.0.0:$PORT` when `$PORT` is set.

The runtime files (`ola3.py`, `olaid.py`, `olagen.py`) ride along because
the road verifies signatures with the language's own machinery. Eri is
stdlib-only — there is nothing to install.

## The name

The language was renamed **Ola → Eri** (Ẹ̀rí — testimony, evidence,
witness) on 2026-12-21, before publication. This repository and its
deployed address keep the `ola-road` name for now: renaming the
repo, the service, and the URL is a separate step, taken whole or
not at all. The bundle's internal filenames (`olaserve.py`,
`ola3.py`, `olaid.py`, `olagen.py`) likewise keep their names
inside this deployment. What the road says about itself is Eri:
its root status answers under `eriserve`.

"""wq-recall: grade one checker's items against the miss fixture (design L9, D6).

Every checker (inventory pass, closed-book exam, coverage lane) is graded here, on the
same fixture, so the numbers compare. A fixture row is caught when the checker emits an
item for the same video that

  * has its anchor in [t - 30 s, t + 90 s] of the row's time,
  * is in the same kind family (steps and framework are one family), and
  * shares at least half of the row's `quote` words.

The bar (owner ruling, AC5) on one split: at least 90% of core+useful rows, 75% of all
rows and 70% of each kind's rows. A precision guard sits beside it: the owner labels 30
checker-only flags (items that catch no row) and at least 70% must be real. The run passes,
and exits 0, only when every bar and the guard pass.

A run marked `--run tuning` is refused on the held-out split: grading it would leak the
half the bar is measured on into the tuning loop.

Nothing here names a video, a corpus or a fixture; every path is an argument (AC7).
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
from pathlib import Path

WINDOW_BEFORE = 30.0
WINDOW_AFTER = 90.0
MIN_OVERLAP = 0.5
BAR_CORE_USEFUL = 0.90
BAR_OVERALL = 0.75
BAR_KIND = 0.70
GUARD_SAMPLE = 30
GUARD_REAL = 0.70
SPLITS = ("tune", "heldout")
RUNS = ("tuning", "final")

_FAMILY = {"framework": "steps"}
_TOKEN = re.compile(r"[^\W_]+(?:'[^\W_]+)*")


def family(kind: str) -> str:
    k = kind.strip().lower()
    return _FAMILY.get(k, k)


def tokens(text: str) -> set[str]:
    return set(_TOKEN.findall(text.lower()))


def overlap(row_quote: str, item_quote: str) -> float:
    """Share of the row's quote words that the item's quote also carries."""
    want = tokens(row_quote)
    if not want:
        return 0.0
    return len(want & tokens(item_quote)) / len(want)


def seconds(stamp: str) -> float:
    """`h:mm:ss`, `mm:ss` (minutes may pass 59) or plain seconds."""
    parts = stamp.strip().split(":")
    if not 1 <= len(parts) <= 3:
        raise ValueError(f"bad time stamp {stamp!r}")
    total = 0.0
    for p in parts:
        total = total * 60 + float(p)
    return total


def matches(row: dict, item: dict) -> bool:
    try:
        anchor = float(item.get("anchor"))
    except (TypeError, ValueError):
        return False
    t = row["t"]
    return (t - WINDOW_BEFORE <= anchor <= t + WINDOW_AFTER
            and family(str(item.get("kind", ""))) == family(row["kind"])
            and overlap(row["quote"], str(item.get("quote") or "")) >= MIN_OVERLAP)


def read_fixture(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8", newline="") as fh:
        for n, rec in enumerate(csv.DictReader(fh, delimiter="\t"), start=2):
            try:
                rows.append({"video_id": rec["video_id"].strip(), "time": rec["time"].strip(),
                             "t": seconds(rec["time"]), "kind": rec["kind"].strip().lower(),
                             "weight": rec["weight"].strip().lower(), "quote": rec["quote"] or "",
                             "split": rec["split"].strip().lower()})
            except (KeyError, ValueError, AttributeError) as exc:
                raise ValueError(f"{path}:{n}: bad fixture row ({exc})") from exc
    return rows


def read_items(folder: Path, video_id: str) -> list[dict]:
    f = folder / f"{video_id}.json"
    if not f.is_file():
        return []
    data = json.loads(f.read_text(encoding="utf-8"))
    items = data.get("items", []) if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError(f"{f}: items must be a list, got {type(items).__name__}")
    out = []
    for n, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        anchor = item.get("anchor")
        if isinstance(anchor, bool) or not isinstance(anchor, (int, float)):
            raise ValueError(f"{f}: item {item.get('id', n)!s}: anchor {anchor!r} is not a number")
        out.append(item)
    return out


def read_labels(path: Path) -> dict[tuple[str, str], bool]:
    out = {}
    with path.open(encoding="utf-8", newline="") as fh:
        for n, rec in enumerate(csv.DictReader(fh, delimiter="\t"), start=2):
            vid, iid, real = rec.get("video_id"), rec.get("id"), rec.get("real")
            if vid is None or iid is None or real is None:
                raise ValueError(f"{path}:{n}: bad labels row, want video_id id real")
            out[(vid.strip(), iid.strip())] = real.strip().lower() == "yes"
    return out


def _scope(caught: int, total: int, bar: float) -> dict:
    rate = caught / total if total else None
    return {"caught": caught, "total": total, "recall": rate,
            "pass": True if rate is None else rate >= bar}


def grade(rows: list[dict], items_dir: Path, split: str,
          labels: dict[tuple[str, str], bool] | None, seed: int = 0) -> dict:
    graded = [r for r in rows if r["split"] == split]
    if not graded:
        raise ValueError(f"split {split!r} has no rows in the fixture; nothing to grade")
    for r in graded:
        r["caught"] = False
    checker_only = []
    for vid in sorted({r["video_id"] for r in graded}):
        vrows = [r for r in graded if r["video_id"] == vid]
        seen = set()
        for item in read_items(items_dir, vid):
            key = (str(item.get("kind")), item.get("anchor"), item.get("quote"))
            if key in seen:           # two windows listing one item count once (INVENTORY.md)
                continue
            seen.add(key)
            hit = False
            for r in vrows:
                if matches(r, item):
                    r["caught"] = True
                    hit = True
            if not hit:
                checker_only.append({"video_id": vid, "id": str(item.get("id")),
                                     "kind": item.get("kind"), "anchor": item.get("anchor"),
                                     "quote": item.get("quote")})

    def count(sel):
        return sum(1 for r in sel if r["caught"]), len(sel)

    kinds = {}
    for kind in sorted({r["kind"] for r in graded}):
        kinds[kind] = _scope(*count([r for r in graded if r["kind"] == kind]), BAR_KIND)
    overall = _scope(*count(graded), BAR_OVERALL)
    core_useful = _scope(*count([r for r in graded if r["weight"] in ("core", "useful")]),
                         BAR_CORE_USEFUL)

    flags = {(f["video_id"], f["id"]) for f in checker_only}
    labelled = {k: v for k, v in (labels or {}).items() if k in flags}
    need = min(GUARD_SAMPLE, len(flags))
    real = sum(labelled.values())
    guard = (len(labelled) >= need
             and (not labelled or real / len(labelled) >= GUARD_REAL)
             and (labels is not None or not flags))
    sample = random.Random(seed).sample(checker_only, need)
    precision = {"labelled": len(labelled), "real": real, "checker_only": len(flags),
                 "need": need, "pass": guard, "sample": sample}

    ok = (overall["pass"] and core_useful["pass"]
          and all(k["pass"] for k in kinds.values()) and guard)
    return {"split": split, "core_useful": core_useful, "overall": overall, "kinds": kinds,
            "precision": precision, "pass": ok}


def _pct(s: dict) -> str:
    rate = "n/a" if s["recall"] is None else f"{100 * s['recall']:.1f}%"
    return f"{s['caught']}/{s['total']} = {rate}  {'pass' if s['pass'] else 'FAIL'}"


def render(res: dict) -> str:
    lines = [f"split: {res['split']}",
             f"core+useful (bar {BAR_CORE_USEFUL:.0%}): {_pct(res['core_useful'])}",
             f"overall     (bar {BAR_OVERALL:.0%}): {_pct(res['overall'])}"]
    for kind, s in res["kinds"].items():
        lines.append(f"  {kind:<10}(bar {BAR_KIND:.0%}): {_pct(s)}")
    p = res["precision"]
    lines.append(f"precision guard (>= {GUARD_REAL:.0%} of {p['need']} labelled real): "
                 f"{p['real']}/{p['labelled']} labelled, {p['checker_only']} checker-only  "
                 f"{'pass' if p['pass'] else 'FAIL'}")
    if p["sample"]:
        lines.append("precision sample (label each: video_id<TAB>id<TAB>real yes|no):")
        lines += [f"  {s['video_id']}\t{s['id']}\t{s['kind']}\t{s['anchor']}\t{s['quote']}"
                  for s in p["sample"]]
    lines.append(f"RESULT: {'PASS' if res['pass'] else 'FAIL'}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="wq-recall", description=__doc__.split("\n")[0])
    ap.add_argument("--fixture", required=True, type=Path, help="miss fixture TSV")
    ap.add_argument("--items", required=True, type=Path, help="folder of <video_id>.json")
    ap.add_argument("--split", required=True, choices=SPLITS)
    ap.add_argument("--run", required=True, choices=RUNS)
    ap.add_argument("--labels", type=Path, help="TSV video_id id real (yes/no)")
    ap.add_argument("--seed", type=int, default=0, help="seed for the precision sample")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.run == "tuning" and a.split == "heldout":
        print("wq-recall: refused — a tuning run may not grade the held-out split",
              file=sys.stderr)
        return 2
    try:
        rows = read_fixture(a.fixture)
        labels = read_labels(a.labels) if a.labels else None
        res = grade(rows, a.items, a.split, labels, a.seed)
    except (OSError, ValueError, KeyError) as exc:
        print(f"wq-recall: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2) if a.json else render(res))
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())

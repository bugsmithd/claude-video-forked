"""Red tests for `wq-recall` (design L9, D6): grade a checker's items against the miss fixture.

Seam A: `watchquality.recall.main(argv) -> int`. Fixture TSV, per-video item files and the
owner labels file are written on `tmp_path`; the result is read from stdout (`--json`) and the
exit code. Contract these tests pin (proposed here, built by lane A1-recall):

  --fixture F   TSV, columns video_id time kind in_note weight content quote split
  --items D     folder of `<video_id>.json`, each an inventory.json `{"items": [...]}`
  --split S     `tune` or `heldout`;  --run R  `tuning` or `final`
  --labels L    TSV `video_id id real` (real = yes/no), one row per labelled checker-only flag
  --json        stdout is one JSON object: split, core_useful, overall, kinds{kind},
                precision{labelled, real, checker_only, pass}, pass; each scope {caught, total, pass}

Exit 0 only when every bar (90% core+useful, 75% overall, 70% per kind) and the precision guard
(at least 70% of 30 labelled flags real) pass. A refused run prints no JSON. Every video id here
is made up (AC7).
"""
from __future__ import annotations

import json

import pytest

HEADER = ["video_id", "time", "kind", "in_note", "weight", "content", "quote", "split"]


def _grade(tmp_path, capsys, rows, items, *, split="heldout", run="final", labels=None):
    """rows: (video_id, time, kind, weight, quote, split); items: {video_id: [(id, kind, anchor, quote)]}."""
    from watchquality import recall  # inside: a missing module fails each test, not collection

    fixture = tmp_path / "miss.tsv"
    lines = ["\t".join(HEADER)]
    for vid, time, kind, weight, quote, row_split in rows:
        # content is a paraphrase with no quote words: matching must use the quote column
        lines.append("\t".join([vid, time, kind, "absent", weight,
                                "a paraphrase written by the auditor", quote, row_split]))
    fixture.write_text("\n".join(lines) + "\n", encoding="utf-8")
    items_dir = tmp_path / "items"
    items_dir.mkdir()
    for vid, its in items.items():
        payload = {"items": [{"id": i, "kind": k, "anchor": a, "quote": q, "parent": None}
                             for i, k, a, q in its]}
        (items_dir / f"{vid}.json").write_text(json.dumps(payload), encoding="utf-8")
    argv = ["--fixture", str(fixture), "--items", str(items_dir),
            "--split", split, "--run", run, "--json"]
    if labels is not None:
        lab = tmp_path / "labels.tsv"
        lab.write_text("video_id\tid\treal\n"
                       + "".join(f"{v}\t{i}\t{r}\n" for v, i, r in labels), encoding="utf-8")
        argv += ["--labels", str(lab)]
    capsys.readouterr()
    code = recall.main(argv)
    out = capsys.readouterr().out
    return code, (json.loads(out) if out.strip() else None)


# ---- middle: one miss matched by time, kind and quote ------------------------------------

ROW_Q = "never charge before the first call"


@pytest.mark.parametrize("item, caught", [
    (("w1-01", "caveat", 610.0, ROW_Q), 1),                            # all three agree
    (("w1-01", "tool", 610.0, ROW_Q), 0),                              # kind differs
    (("w1-01", "caveat", 800.0, ROW_Q), 0),                            # t+200 s, past t+90
    (("w1-01", "caveat", 610.0, "price your offer hourly instead"), 0),  # 0 shared words
    (("w1-01", "caveat", 570.0, ROW_Q), 1),                            # t-30 s, window edge
    (("w1-01", "caveat", 569.0, ROW_Q), 0),                            # t-31 s
    (("w1-01", "caveat", 690.0, ROW_Q), 1),                            # t+90 s, window edge
    (("w1-01", "caveat", 691.0, ROW_Q), 0),                            # t+91 s
    (("w1-01", "caveat", 610.0, "never charge before"), 1),            # 3 of 6 words = 0.5
    (("w1-01", "caveat", 610.0, "never charge"), 0),                   # 2 of 6 words = 0.33
], ids=["match", "wrong-kind", "out-of-window", "no-quote-overlap",
        "t-30", "t-31", "t+90", "t+91", "overlap-0.5", "overlap-0.33"])
def test_row_caught_only_when_time_kind_and_quote_all_match(tmp_path, capsys, item, caught):
    # breaks: dropping any one of the three D6 conditions (kind, window, quote overlap)
    rows = [("vidm0000001", "10:00", "caveat", "core", ROW_Q, "heldout")]
    _, res = _grade(tmp_path, capsys, rows, {"vidm0000001": [item]})
    assert (res["overall"]["caught"], res["overall"]["total"]) == (caught, 1)
    assert res["kinds"]["caveat"]["caught"] == caught


# ---- middle: the per-kind recall table with the 90/75/70 bars -----------------------------

def _q(tag, n):
    return f"{tag}word{n} alpha{tag}{n} bravo{tag}{n} charlie{tag}{n}"


def test_per_kind_table_counts_rows_of_the_split_and_rules_each_bar(tmp_path, capsys):
    # breaks: a bar compared with > instead of >=, the split ignored, rows counted per item,
    # weights read wrong, or a fixed/always-100% answer. Hand count (heldout only):
    #   steps 7/10 = 70% pass; example 2/4 = 50% fail; caveat 3/3 pass
    #   overall 12/17 = 70.6% fail (<75); core+useful 9/10 = 90% pass
    steps_w = ["core"] * 4 + ["useful"] * 3 + ["minor"] * 3      # s1-s7 caught
    example_w = ["useful", "minor", "core", "minor"]              # e1, e2 caught
    caveat_w = ["useful", "minor", "minor"]                       # all caught
    rows, items = [], {}
    for kind, weights, n_caught, vid in (("steps", steps_w, 7, "vidk0000001"),
                                         ("example", example_w, 2, "vidk0000002"),
                                         ("caveat", caveat_w, 3, "vidk0000003")):
        items[vid] = []
        for n, w in enumerate(weights):
            t = 300 * (n + 1)                                     # 5:00, 10:00, ... 50:00
            rows.append((vid, f"{t // 60}:{t % 60:02d}", kind, w, _q(kind, n), "heldout"))
            if n < n_caught:
                items[vid].append((f"w{n + 1}-01", kind, t + 10.0, _q(kind, n)))
    # tune rows are never graded in a heldout run
    rows += [("vidk0000004", "5:00", "tool", "core", _q("tool", 0), "tune"),
             ("vidk0000004", "10:00", "tool", "core", _q("tool", 1), "tune")]
    code, res = _grade(tmp_path, capsys, rows, items)
    got = {k: (v["caught"], v["total"], v["pass"]) for k, v in res["kinds"].items()}
    assert got == {"steps": (7, 10, True), "example": (2, 4, False), "caveat": (3, 3, True)}
    assert (res["overall"]["caught"], res["overall"]["total"], res["overall"]["pass"]) == (12, 17, False)
    assert (res["core_useful"]["caught"], res["core_useful"]["total"],
            res["core_useful"]["pass"]) == (9, 10, True)
    assert res["pass"] is False and code != 0


# ---- edge: matcher boundaries -------------------------------------------------------------

def test_row_in_window_overlap_listed_by_two_windows_counts_once(tmp_path, capsys):
    # breaks: counting matching items instead of rows (2/1), or treating the duplicate as a flag.
    # Row at 9:50 = 590 s sits in the 510-600 s overlap of windows 1 and 2; both list it.
    q = "write the offer before you build the funnel"
    rows = [("vido0000001", "9:50", "steps", "core", q, "heldout"),
            ("vido0000001", "30:00", "number", "minor", "charge three hundred a month", "heldout")]
    items = {"vido0000001": [("w1-09", "steps", 590.0, q), ("w2-01", "steps", 590.0, q)]}
    _, res = _grade(tmp_path, capsys, rows, items)
    assert (res["overall"]["caught"], res["overall"]["total"]) == (1, 2)
    assert (res["kinds"]["steps"]["caught"], res["kinds"]["steps"]["total"]) == (1, 1)
    assert res["precision"]["checker_only"] == 0


@pytest.mark.parametrize("stamp, anchor, caught", [
    ("1:02:10", 3740.0, 1),   # h:mm:ss = 3730 s
    ("62:10", 3740.0, 1),     # mm:ss past an hour = 3730 s
    ("02:10", 140.0, 1),      # mm:ss = 130 s
    ("1:02:10", 130.0, 0),    # read as m:ss it would be 62 s and wrongly match 130 s
])
def test_hms_and_mmss_stamps_read_as_the_same_seconds(tmp_path, capsys, stamp, anchor, caught):
    # breaks: parsing only mm:ss (h:mm:ss read as 1 min 2 s) or splitting on the first colon
    q = "keep the camera at eye level"
    rows = [("vidh0000001", stamp, "tool", "useful", q, "heldout")]
    _, res = _grade(tmp_path, capsys, rows, {"vidh0000001": [("w7-03", "tool", anchor, q)]})
    assert (res["overall"]["caught"], res["overall"]["total"]) == (caught, 1)


@pytest.mark.parametrize("row_kind, item_kind, caught", [
    ("framework", "steps", 1),
    ("steps", "framework", 1),
    ("framework", "example", 0),   # family is steps+framework only
    ("caveat", "steps", 0),
])
def test_steps_and_framework_are_one_kind_family(tmp_path, capsys, row_kind, item_kind, caught):
    # breaks: exact-kind compare (misses the family) or a family wider than steps+framework
    q = "the four parts are hook story offer close"
    rows = [("vidf0000001", "20:00", row_kind, "core", q, "heldout")]
    _, res = _grade(tmp_path, capsys, rows, {"vidf0000001": [("w2-04", item_kind, 1205.0, q)]})
    assert (res["overall"]["caught"], res["overall"]["total"]) == (caught, 1)
    assert res["kinds"][row_kind]["caught"] == caught   # the row keeps its own kind in the table


# ---- bad: ways to game the harness --------------------------------------------------------

SPAM_KINDS = ["steps", "framework", "example", "caveat", "tool", "number"]


def _spam_case():
    """One heldout row per kind at 2:00, 4:00 ... 12:00, and a checker that emits every kind
    every 30 s from 0 to 900 s with that kind's row quote: 31 x 6 = 186 items, 5 per kind
    land in their row's [t-30, t+90] window (30 matched), so 156 are checker-only flags.
    Anchors 0, 30, 60, 840, 870 match no row for any kind: those 30 ids are the labelled sample."""
    vid = "vids0000001"
    rows, items = [], []
    for k, kind in enumerate(SPAM_KINDS):
        rows.append((vid, f"{2 * (k + 1)}:00", kind, "core", _q(kind, 0), "heldout"))
        for a in range(0, 901, 30):
            items.append((f"{kind}-{a}", kind, float(a), _q(kind, 0)))
    sample = [f"{kind}-{a}" for kind in SPAM_KINDS for a in (0, 30, 60, 840, 870)]
    return vid, rows, {vid: items}, sample


@pytest.mark.parametrize("n_real, guard_pass", [(9, False), (20, False), (21, True)])
def test_checker_emitting_every_30s_is_stopped_by_the_precision_guard(tmp_path, capsys,
                                                                      n_real, guard_pass):
    # breaks: no guard (every recall bar is 100% here), a guard below 70% (20/30 = 66.7%),
    # or a guard of > 70% (21/30 = 70% must pass)
    vid, rows, items, sample = _spam_case()
    labels = [(vid, i, "yes" if n < n_real else "no") for n, i in enumerate(sample)]
    code, res = _grade(tmp_path, capsys, rows, items, labels=labels)
    assert (res["overall"]["caught"], res["overall"]["total"]) == (6, 6)
    assert res["precision"]["checker_only"] == 156
    assert (res["precision"]["labelled"], res["precision"]["real"]) == (30, n_real)
    assert res["precision"]["pass"] is guard_pass
    assert (code == 0) is guard_pass


def test_no_labels_file_fails_the_bar_even_at_full_recall(tmp_path, capsys):
    # breaks: treating a missing labels file as "guard passed" (the guard is part of AC5)
    _, rows, items, _ = _spam_case()
    code, res = _grade(tmp_path, capsys, rows, items)
    assert (res["overall"]["caught"], res["overall"]["total"]) == (6, 6)
    assert res["precision"]["pass"] is False
    assert code != 0


@pytest.mark.parametrize("run, split, graded_total", [
    ("tuning", "heldout", None),   # refused: no numbers at all
    ("tuning", "tune", 3),
    ("final", "heldout", 2),
])
def test_tuning_run_is_refused_on_heldout_rows(tmp_path, capsys, run, split, graded_total):
    # breaks: a tuning run that grades (and so leaks) the held-out half, or a refusal that
    # also blocks the legal tune and final runs
    rows = [("vidt0000001", "1:00", "steps", "core", _q("t", 0), "tune"),
            ("vidt0000001", "5:00", "tool", "useful", _q("t", 1), "tune"),
            ("vidt0000002", "3:00", "caveat", "minor", _q("t", 2), "tune"),
            ("vidt0000003", "4:00", "steps", "core", _q("h", 0), "heldout"),
            ("vidt0000003", "8:00", "number", "minor", _q("h", 1), "heldout")]
    items = {"vidt0000003": [("w1-01", "steps", 245.0, _q("h", 0))]}
    code, res = _grade(tmp_path, capsys, rows, items, run=run, split=split)
    if graded_total is None:
        assert code != 0 and res is None
    else:
        assert res["split"] == split and res["overall"]["total"] == graded_total


# ---- property sweep over the match window and the 0.5 overlap -----------------------------
# FALLBACK:TOOL hypothesis->seeded stdlib random, because hypothesis is not installed in the
# venv. Invariants only; exact outcomes live in the literal cases above.

def test_invariants_hold_over_random_rows_and_items(tmp_path, capsys):
    # breaks: counting items not rows (caught > total), per-kind totals that do not add up,
    # or a matcher where one more item un-catches a row (non-monotone)
    import random

    rng = random.Random(20261221)
    words = [f"tok{n}" for n in range(12)]
    kinds = SPAM_KINDS
    for trial in range(25):
        vid = "vidp0000001"
        rows, items = [], []
        for n in range(rng.randint(1, 6)):
            t = rng.randint(0, 3600)
            rows.append((vid, f"{t // 60}:{t % 60:02d}", rng.choice(kinds),
                         rng.choice(["core", "useful", "minor"]),
                         " ".join(rng.sample(words, 4)), "heldout"))
        for n in range(rng.randint(0, 8)):
            items.append((f"w1-{n:02d}", rng.choice(kinds), float(rng.randint(0, 3700)),
                          " ".join(rng.sample(words, rng.randint(1, 6)))))
        extra = items + [(f"w9-{n:02d}", rng.choice(kinds), float(rng.randint(0, 3700)),
                          " ".join(rng.sample(words, 3))) for n in range(4)]
        base = tmp_path / f"a{trial}"
        more = tmp_path / f"b{trial}"
        base.mkdir()
        more.mkdir()
        _, r1 = _grade(base, capsys, rows, {vid: items})
        _, r2 = _grade(more, capsys, rows, {vid: extra})
        for res in (r1, r2):
            scopes = [res["overall"], res["core_useful"], *res["kinds"].values()]
            assert all(0 <= s["caught"] <= s["total"] for s in scopes)
            assert sum(s["total"] for s in res["kinds"].values()) == res["overall"]["total"] == len(rows)
        assert r2["overall"]["caught"] >= r1["overall"]["caught"]

"""Red tests for the cue tagger and the `inventory.json` schema check (design L8, D5, P3).

Seam B: `watchquality.inventory.main(argv) -> int`. Contract these tests pin (proposed here,
built by lane A2-tagger):

  tag <transcript.tsv> --out <inventory.json>   transcript in the `load_segments` .tsv shape
      (`start<TAB>end<TAB>text`, `#` header lines); writes `{"items": [...], "recap": [ids]}`.
      Each list cue is one item with the five D5 fields; its `anchor` is the `start` of the
      segment holding the cue's first word; a cue inside a recap is kept and its id listed
      under `recap`.
  check <inventory.json>   exit 0 when every item has the five fields and a D5 kind; else
      nonzero, naming the bad item's id.

Every transcript here is hand-written (AC7).
"""
from __future__ import annotations

import json

import pytest

LIST_FAMILY = {"steps", "framework"}
CONTROL_CUE = (60.0, 66.0, "now here are the four rules I follow")
FILLER = [(0.0, 4.2, "hey everyone welcome back to the channel"),
          (4.2, 9.8, "grab a coffee and let us get into it")]


def _tag(tmp_path, segments):
    from watchquality import inventory  # inside: a missing module fails each test, not collection

    tsv = tmp_path / "transcript.tsv"
    tsv.write_text("# start\tend\ttext\n"
                   + "".join(f"{s}\t{e}\t{t}\n" for s, e, t in segments), encoding="utf-8")
    out = tmp_path / "inventory.json"
    code = inventory.main(["tag", str(tsv), "--out", str(out)])
    assert code == 0
    return json.loads(out.read_text(encoding="utf-8"))


def _roots(inv):
    return [i for i in inv["items"] if i["parent"] is None]


# ---- middle: the common cue shapes --------------------------------------------------------

@pytest.mark.parametrize("text, cue", [
    ("so there are three questions you need to ask", "three questions"),
    ("most people make five mistakes when they start", "five mistakes"),
    ("I want to give you two reasons this works", "two reasons"),
])
def test_number_word_plus_plural_is_one_cue_anchored_at_its_segment(tmp_path, text, cue):
    # breaks: no number-word cue, anchor taken from the end or the next segment, or a cue
    # emitted for the filler segments
    inv = _tag(tmp_path, FILLER + [(9.8, 14.6, text), (14.6, 20.0, "and that is the plan")])
    roots = _roots(inv)
    assert [r["anchor"] for r in roots] == [9.8]
    assert roots[0]["kind"] in LIST_FAMILY
    assert cue in roots[0]["quote"].lower()


@pytest.mark.parametrize("run, anchors", [
    ([(9.8, 15.0, "first write down the result you want"),
      (15.0, 21.5, "second break it into tasks for the week"),
      (21.5, 27.0, "third put the first task on your calendar")], [9.8]),
    ([(9.8, 15.0, "the first thing is to pick one niche"),
      (15.0, 21.5, "the second thing is to pick one offer"),
      (21.5, 27.0, "and the third thing is to post every day")], [9.8]),
    ([(9.8, 15.0, "the first time I tried this it failed"),
      (15.0, 21.5, "so I went back and changed the hook")], []),   # a lone ordinal is no run
])
def test_ordinal_run_is_one_cue_at_its_first_ordinal(tmp_path, run, anchors):
    # breaks: one root per ordinal (three cues for one list), anchor at "second", or every
    # lone "first" counted as a list
    roots = _roots(_tag(tmp_path, FILLER + run))
    assert [r["anchor"] for r in roots] == anchors
    assert all(r["kind"] in LIST_FAMILY for r in roots)


@pytest.mark.parametrize("run", [
    [(30.5, 36.0, "step one open the settings page"),
     (36.0, 41.0, "step two turn off sync"),
     (41.0, 47.5, "step three restart the app")],
    [(30.5, 36.0, "okay step 1 is to export your contacts"),
     (36.0, 41.0, "then step 2 is to clean the list")],
])
def test_step_one_step_two_is_one_cue_at_step_one(tmp_path, run):
    # breaks: "step one" not a cue, a root per step, or digits ("step 1") missed
    roots = _roots(_tag(tmp_path, FILLER + run))
    assert [r["anchor"] for r in roots] == [30.5]
    assert roots[0]["kind"] == "steps"


# ---- schema check of a hand-written inventory.json ----------------------------------------

D5_KINDS = ["steps", "framework", "example", "caveat", "tool", "number", "definition"]


def _check(tmp_path, capsys, items):
    from watchquality import inventory

    path = tmp_path / "inventory.json"
    path.write_text(json.dumps({"items": items}), encoding="utf-8")
    capsys.readouterr()
    code = inventory.main(["check", str(path)])
    cap = capsys.readouterr()
    return code, cap.out + cap.err


def _item(i, kind, anchor=12.5, parent=None):
    return {"id": i, "kind": kind, "anchor": anchor,
            "quote": "these are the words the speaker said", "parent": parent}


@pytest.mark.parametrize("items", [
    [_item("w1-01", "steps"), _item("w1-02", "steps", 14.0, parent="w1-01")],
    [_item(f"w1-{n:02d}", k, 10.0 * n) for n, k in enumerate(D5_KINDS, 1)],
], ids=["steps-with-child", "all-seven-kinds"])
def test_schema_accepts_five_field_rows_of_the_seven_kinds(tmp_path, capsys, items):
    # breaks: a kind list missing one of the D5 seven, or "parent" required to be non-null
    code, _ = _check(tmp_path, capsys, items)
    assert code == 0


# ---- edge: false and split cues -----------------------------------------------------------

@pytest.mark.parametrize("text", [
    "I moved everyone to the $300 plan last year",
    "the whole call took three minutes",
    "about 20 people joined the first live",
])
def test_figure_that_is_not_a_list_yields_no_cue(tmp_path, text):
    # breaks: any number or number word taken as a list cue; the real cue after it keeps an
    # always-empty tagger from passing
    inv = _tag(tmp_path, FILLER + [(9.8, 14.6, text), CONTROL_CUE])
    assert [r["anchor"] for r in _roots(inv)] == [CONTROL_CUE[0]]


@pytest.mark.parametrize("recap", [
    (300.0, 306.0, "so to recap the three questions were price speed and trust"),
    (300.0, 306.0, "quick summary of the three questions price speed and trust"),
])
def test_cue_inside_a_recap_is_kept_and_marked(tmp_path, recap):
    # breaks: dropping recap cues (a list taught only in a recap would vanish), or marking
    # every cue as recap, or none
    inv = _tag(tmp_path, FILLER + [(10.0, 15.5, "there are three questions to ask a buyer"),
                                   (200.0, 205.0, "and that is how the call goes"), recap])
    by_anchor = {r["anchor"]: r["id"] for r in _roots(inv)}
    assert sorted(by_anchor) == [10.0, 300.0]
    assert inv["recap"] == [by_anchor[300.0]]


@pytest.mark.parametrize("pair", [
    [(40.2, 44.0, "today I will walk you through four"), (44.0, 48.5, "steps to fix your sleep")],
    [(40.2, 44.0, "and the mistakes come down to three"), (44.0, 48.5, "big mistakes beginners make")],
])
def test_cue_split_across_two_segments_found_once_at_first_start(tmp_path, pair):
    # breaks: scanning segment by segment (the cue is lost), or scanning both a joined and a
    # single view (found twice), or anchoring at the second segment
    inv = _tag(tmp_path, FILLER + pair + [(48.5, 53.0, "so let us start with the easy one")])
    assert [r["anchor"] for r in _roots(inv)] == [40.2]


# ---- bad: the known traps -----------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "a good seller holds two mindsets at the same time",
    "you need both sides of the coin to win here",
    "it is a tale of two cities in this market",
])
def test_inline_idiom_is_not_a_list_cue(tmp_path, text):
    # breaks: every number word plus plural noun taken as a cue (the resolve_note.py:830-844
    # false-positive class); the real cue after it keeps an always-empty tagger from passing
    inv = _tag(tmp_path, FILLER + [(9.8, 14.6, text), CONTROL_CUE])
    assert [r["anchor"] for r in _roots(inv)] == [CONTROL_CUE[0]]


@pytest.mark.parametrize("segs, anchor", [
    ([(70.0, 75.5, "I will show you the for steps to fix this")], 70.0),
    ([(70.0, 75.5, "there are for steps in this process")], 70.0),
    ([(70.0, 74.0, "these are the for"), (74.0, 78.0, "steps I use every week")], 70.0),
])
def test_garbled_for_steps_is_found_as_a_cue(tmp_path, segs, anchor):
    # breaks: a cue rule that needs an exact number word, so the decode "for" for "four" hides
    # the list (also across a segment cut)
    roots = _roots(_tag(tmp_path, FILLER + segs))
    assert [r["anchor"] for r in roots] == [anchor]
    assert roots[0]["kind"] == "steps"


def _without(item, key):
    return {k: v for k, v in item.items() if k != key}


@pytest.mark.parametrize("bad", [
    _item("w2-03", "story"),               # not one of the D5 seven
    _item("w2-03", "Steps"),               # kinds are spelled exactly as listed
    _without(_item("w2-03", "tool"), "anchor"),
], ids=["unknown-kind", "miscased-kind", "no-anchor"])
def test_schema_rejects_unknown_kind_or_missing_anchor(tmp_path, capsys, bad):
    # breaks: a check that accepts any kind string or skips a missing field; a valid row
    # before it keeps "reject everything" from passing silently
    code, said = _check(tmp_path, capsys, [_item("w2-01", "number"), bad])
    assert code != 0
    assert "w2-03" in said and "w2-01" not in said

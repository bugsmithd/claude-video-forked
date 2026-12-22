"""E-INV-UNACCOUNTED: a new note accounts for every list the cue tagger found.

ADR amendment 2026-12-22 (claude-video-forked): the gate runs only when the
note's run directory holds `inventory.json`, which only new `--make-note` runs
write, so an old note's gate output stays byte-identical. Items the tagger found
(`cue-NN`) block; items only the model pass found (`wN-NN`) warn until
A2-measure clears its bar.

A note accounts for an item with `{{INV <id>}}` where it covers it, or
`{{INV <id> skip: <reason>}}` when it leaves it out. Marking a list root
accounts for its members.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from watchquality import resolve_note as rn

from conftest import RENDERING


def _item(id_, kind="steps", anchor=0.0, parent=None):
    return {"id": id_, "kind": kind, "anchor": anchor,
            "quote": "hello there", "parent": parent}


INVENTORY = {
    "items": [
        _item("cue-01"),
        _item("cue-01.2", parent="cue-01"),
        _item("cue-02", kind="framework"),
        _item("w1-01", kind="caveat"),
        _item("w1-02", kind="steps"),
        _item("w1-03", kind="example", parent="w1-02"),
    ],
    "recap": [],
}


@pytest.fixture
def corpus(tmp_path: Path) -> Path:
    root = tmp_path.resolve()
    (root / "notes").mkdir()
    (root / "runs" / "VID").mkdir(parents=True)
    (root / "runs" / "VID" / "run.json").write_text(RENDERING, encoding="utf-8")
    return root


def _inventory(root: Path, data=INVENTORY) -> Path:
    p = root / "runs" / "VID" / "inventory.json"
    p.write_text(data if isinstance(data, str) else json.dumps(data),
                 encoding="utf-8")
    return p


FM = ('video_id: VID\nduration: "10:00"\nstatus: distilled\n'
      'oracle: runs/VID/run.json\n')


def _split(body: str) -> tuple[str, str, int]:
    return FM, body, len(FM.split("\n")) + 3


def _check(root: Path, body: str):
    fm, body, start = _split(body)
    return rn.check_inventory(fm, body, start, "n.md", root)


def _codes(lines):
    return [l.split()[1] for l in lines]


ALL_CUES = "# t\n\nSteps {{INV cue-01}}.\n\nFrame {{INV cue-02}}.\n"


# --- scope: old notes are untouched ------------------------------------------

def test_no_inventory_means_no_gate(corpus):
    """An old note's run has no inventory.json, so nothing changes for it."""
    assert _check(corpus, "# t\n\nNo marks at all.\n") == ([], [])


# --- tagger lists block ------------------------------------------------------

def test_tagger_list_missing_from_note_blocks(corpus):
    _inventory(corpus)
    defects, _ = _check(corpus, "# t\n\nSteps {{INV cue-01}}.\n")
    assert _codes(defects) == ["E-INV-UNACCOUNTED"], defects
    assert "cue-02" in defects[0]


def test_every_tagger_list_marked_passes(corpus):
    _inventory(corpus)
    defects, _ = _check(corpus, ALL_CUES)
    assert defects == [], defects


def test_marking_a_list_root_accounts_for_its_members(corpus):
    """cue-01.2 is a member of cue-01; the root's mark covers it."""
    _inventory(corpus)
    defects, _ = _check(corpus, ALL_CUES)
    assert not any("cue-01.2" in d for d in defects), defects


def test_skip_with_reason_accounts_for_a_list(corpus):
    _inventory(corpus)
    body = "# t\n\n{{INV cue-01}}\n\n{{INV cue-02 skip: recap of cue-01}}\n"
    defects, _ = _check(corpus, body)
    assert defects == [], defects


def test_skip_without_reason_is_a_defect(corpus):
    _inventory(corpus)
    body = "# t\n\n{{INV cue-01}}\n\n{{INV cue-02 skip: }}\n"
    defects, _ = _check(corpus, body)
    assert "E-INV-NOREASON" in _codes(defects), defects


def test_mark_naming_no_item_is_a_defect(corpus):
    """A typo'd id must not quietly account for nothing."""
    _inventory(corpus)
    defects, _ = _check(corpus, ALL_CUES + "\n{{INV cue-99}}\n")
    assert _codes(defects) == ["E-INV-UNKNOWN"], defects


def test_unreadable_inventory_is_a_defect(corpus):
    _inventory(corpus, "{not json")
    defects, _ = _check(corpus, ALL_CUES)
    assert _codes(defects) == ["E-INV-UNREADABLE"], defects


def test_inventory_failing_its_schema_is_a_defect(corpus):
    _inventory(corpus, {"items": [{"id": "cue-01"}]})
    defects, _ = _check(corpus, ALL_CUES)
    assert _codes(defects) == ["E-INV-UNREADABLE"], defects


# --- model-only items warn, never block --------------------------------------

def test_model_only_items_warn_and_do_not_block(corpus):
    _inventory(corpus)
    defects, warnings = _check(corpus, ALL_CUES)
    assert defects == []
    assert sorted(w.split()[2] for w in warnings) == ["w1-01", "w1-02"], warnings
    assert all(w.split()[1] == "W-INV-UNACCOUNTED" for w in warnings), warnings


def test_marked_model_items_do_not_warn(corpus):
    _inventory(corpus)
    body = ALL_CUES + "\n{{INV w1-01}} {{INV w1-02 skip: off topic}}\n"
    assert _check(corpus, body) == ([], [])


# --- wiring ------------------------------------------------------------------

def _note(root: Path, body: str) -> Path:
    note = root / "notes" / "2026-12-22--n--VID.md"
    note.write_text(f"---\n{FM}---\n{body}", encoding="utf-8")
    return note


def test_check_note_carries_the_gate(corpus):
    """A check nothing calls is a check nobody has."""
    _inventory(corpus)
    defects, _ = rn.check_note(_note(corpus, "# t\n\nNothing.\n"), corpus,
                               require_density=False)
    assert any("E-INV-UNACCOUNTED" in d for d in defects), defects


def test_check_run_prints_model_warnings_to_stderr(corpus, capsys):
    _inventory(corpus)
    note = _note(corpus, ALL_CUES)
    rn.main(["--check", "--no-require-density", str(note)], root=corpus)
    err = capsys.readouterr().err
    assert "W-INV-UNACCOUNTED w1-01" in err, err


def test_marks_do_not_count_as_words(corpus):
    """Density measures what the author wrote, not the bookkeeping marks."""
    assert rn.count_words("one two {{INV cue-01}} three "
                          "{{INV cue-02 skip: a recap}}") == 3

"""Red tests for the two V-A1 blockers on `wq-recall` (REPORT-V-A1.md B1, B2).

B1: a split with zero rows must not print `RESULT: PASS` or exit 0; it is a usage error (exit 2).
B2: a malformed labels row, an items file holding `{"items": null}`, or an anchor that is not a
number must surface as exit 2 with one stderr line naming the file (and the row or item), the way
`read_fixture` already reports a bad fixture row. Exit 1 is reserved for a real bar FAIL.
Every video id here is made up (AC7).
"""
from __future__ import annotations

import json

HEADER = "video_id\ttime\tkind\tin_note\tweight\tcontent\tquote\tsplit\n"
QUOTE = "never charge before the first call"


def _fixture(tmp_path, split="heldout"):
    f = tmp_path / "miss.tsv"
    f.write_text(HEADER + f"vidE0000001\t10:00\tcaveat\tabsent\tcore\tparaphrase\t{QUOTE}\t{split}\n",
                 encoding="utf-8")
    return f


def _items(tmp_path, payload):
    d = tmp_path / "items"
    d.mkdir()
    (d / "vidE0000001.json").write_text(json.dumps(payload), encoding="utf-8")
    return d


def _run(capsys, argv):
    from watchquality import recall

    capsys.readouterr()
    code = recall.main(argv)          # a crash here (traceback) fails the test: no exception may escape
    out, err = capsys.readouterr()
    return code, out, err


def _one_line_error(err, *names):
    lines = [ln for ln in err.splitlines() if ln.strip()]
    assert len(lines) == 1, f"want one stderr line, got {lines!r}"
    assert "Traceback" not in err
    for name in names:
        assert name in lines[0], f"{name!r} not named in {lines[0]!r}"


def test_zero_row_split_is_exit_2_never_result_pass(tmp_path, capsys):
    # B1 (recall.py:116-119, :156-162): every scope 0/0 counted as pass, guard needed 0 labels
    fixture = _fixture(tmp_path, split="tune")          # the heldout split has zero rows
    items = tmp_path / "items"
    items.mkdir()
    code, out, err = _run(capsys, ["--fixture", str(fixture), "--items", str(items),
                                   "--split", "heldout", "--run", "final"])
    assert "RESULT: PASS" not in out
    assert code == 2
    _one_line_error(err, "heldout")


def test_short_labels_row_is_exit_2_naming_file_and_row(tmp_path, capsys):
    # B2 (recall.py:112): a 2-column labels row raised AttributeError on None.strip()
    fixture = _fixture(tmp_path)
    items = _items(tmp_path, {"items": [{"id": "w9-01", "kind": "tool", "anchor": 30.0,
                                         "quote": "unrelated words only", "parent": None}]})
    labels = tmp_path / "labels.tsv"
    labels.write_text("video_id\tid\treal\nvidE0000001\tw9-01\n", encoding="utf-8")
    code, out, err = _run(capsys, ["--fixture", str(fixture), "--items", str(items),
                                   "--split", "heldout", "--run", "final",
                                   "--labels", str(labels)])
    assert code == 2 and not out.strip()
    _one_line_error(err, "labels.tsv", "2")             # data row 1 is file line 2


def test_items_null_is_exit_2_naming_file(tmp_path, capsys):
    # B2 (recall.py:104): {"items": null} raised TypeError: 'NoneType' object is not iterable
    fixture = _fixture(tmp_path)
    items = _items(tmp_path, {"items": None})
    code, out, err = _run(capsys, ["--fixture", str(fixture), "--items", str(items),
                                   "--split", "heldout", "--run", "final"])
    assert code == 2 and not out.strip()
    _one_line_error(err, "vidE0000001.json")


def test_non_number_anchor_is_exit_2_naming_file_and_item(tmp_path, capsys):
    # B2 (recall.py:132): a list anchor is unhashable and raised TypeError in the dedup key
    fixture = _fixture(tmp_path)
    items = _items(tmp_path, {"items": [{"id": "w1-01", "kind": "caveat", "anchor": [600, 610],
                                         "quote": QUOTE, "parent": None}]})
    code, out, err = _run(capsys, ["--fixture", str(fixture), "--items", str(items),
                                   "--split", "heldout", "--run", "final"])
    assert code == 2 and not out.strip()
    _one_line_error(err, "vidE0000001.json", "w1-01")

"""wq-inventory: the cue tagger and the `inventory.json` schema check (design L8, D5, P3).

Before a note is written, the video's teachable items are listed in `inventory.json`, so the
note can be checked for every one of them. Two writers fill it: this tagger (0 model calls)
and one model pass per window (`skills/watch/INVENTORY.md`). This module is the first writer
and the schema both share.

  tag <transcript> --out <inventory.json>
      Scans the transcript (any shape `transcript_align.load_segments` reads) for announced
      lists and writes `{"items": [...], "recap": [ids]}`. Each list is one root item; its
      members, when the speaker counts them out, are child items with `parent` set.
  check <inventory.json>
      Exit 0 when every item has the five D5 fields and one of the seven D5 kinds; else
      exit 1, naming each bad item. Exit 2 when the file cannot be read.

An item: `id`, `kind`, `anchor` (seconds; the start of the segment holding the cue's first
word), `quote` (the verbatim segment text), `parent` (an id, or null for a root).

Three cue shapes, all scanned on ONE joined text so a cue cut across two caption segments is
found once, at the first segment's start:

  * a count plus a list noun: "three questions", "four big mistakes";
  * an ordinal run: "first ... second ...", where a lone "first" is not a list;
  * a numbered step: "step one", "step 2".

What is NOT a cue, and why (the false-positive class of `resolve_note.py` E-SET-COUNT): a
count is a cue only before a noun that names list members (rules, steps, reasons), so an idiom
("two mindsets", "a tale of two cities") and a figure ("$300 plan", "three minutes",
"20 people") stay out. Decode noise is let in on purpose: "for steps" is the commonest decode
of "four steps", and a tagger that needs the exact number word hides the list.

A cue inside a recap ("so to recap", "quick summary") is kept, because a list may be taught
only there, and its id is listed under `recap` so the note checker can tell a repeat from a
first mention.

Nothing here names a video, a corpus or a path; every path is an argument (AC7).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

KINDS = ("steps", "framework", "example", "caveat", "tool", "number", "definition")
FIELDS = ("id", "kind", "anchor", "quote", "parent")

NUMBER_WORDS = ("two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
                "eleven", "twelve")
ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth",
            "ninth", "tenth")
STEP_NOUNS = ("steps", "stages", "phases")
# Nouns that name the members of a taught list. A count before any other noun is a figure
# or an idiom ("three minutes", "two mindsets"), not an announced list.
LIST_NOUNS = STEP_NOUNS + (
    "questions", "mistakes", "reasons", "rules", "ways", "tips", "things", "lessons",
    "principles", "pillars", "parts", "ideas", "habits", "keys", "factors", "strategies",
    "secrets", "levels", "types", "kinds", "components", "elements", "laws", "frameworks",
    "options", "signs", "categories", "buckets", "moves", "tactics", "methods", "techniques",
    "truths", "myths", "traits", "skills", "areas", "points", "pieces", "layers", "criteria",
    "problems", "benefits", "hacks", "tricks", "takeaways", "tests", "checks", "sections",
    "models", "approaches",
)
# Up to two words between the count and the noun ("three big mistakes", "four simple
# rules"), never more: past that the count belongs to some other phrase.
_COUNT = re.compile(
    r"\b(?P<n>" + "|".join(NUMBER_WORDS) + r"|[2-9]|1[0-2])\s+(?:[a-z'-]+\s+){0,2}?"
    r"(?P<noun>" + "|".join(sorted(set(LIST_NOUNS), key=len, reverse=True)) + r")\b")
# "for steps" is the decode of "four steps"; only the step nouns, only directly after.
_DECODE = re.compile(r"\bfor\s+(?P<noun>" + "|".join(STEP_NOUNS) + r")\b")
_ORDINAL = re.compile(r"\b(?P<o>" + "|".join(ORDINALS) + r")\b")
_STEP = re.compile(r"\bstep\s+(?P<n>one|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\b")
_RECAP = re.compile(r"\b(?:recap|summary|summarize|summarise|to sum up|in short|to review)\b")

ORDINAL_GAP = 90.0     # seconds from one ordinal to the next before the run is broken
STEP_GAP = 120.0       # seconds from one numbered step to the next
ATTACH_GAP = 60.0      # an ordinal or step run this soon after a count cue is its members
RECAP_REACH = 12.0     # a recap word this many seconds before a cue marks it
REPEAT_GAP = 20.0      # the same cue words again this soon is a rolling-caption repeat


def _value(word: str) -> int:
    if word.isdigit():
        return int(word)
    return (("one",) + NUMBER_WORDS).index(word) + 1


class _Text:
    """The transcript as one lowercase string, with a map from offset to segment."""

    def __init__(self, segments: list[dict]):
        self.segments = segments
        parts, self.starts = [], []
        pos = 0
        for seg in segments:
            self.starts.append(pos)
            t = " ".join(seg["text"].lower().split())
            parts.append(t)
            pos += len(t) + 1
        self.text = " ".join(parts)

    def seg_at(self, offset: int) -> int:
        lo, hi = 0, len(self.starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def quote(self, first: int, last: int) -> str:
        return " ".join(self.segments[i]["text"].strip() for i in range(first, last + 1))


def _in_recap(doc: _Text, offset: int) -> bool:
    i = doc.seg_at(offset)
    here = doc.text[doc.starts[i]:offset]
    if _RECAP.search(here):
        return True
    j = i - 1
    while j >= 0 and doc.segments[i]["start"] - doc.segments[j]["start"] <= RECAP_REACH:
        if _RECAP.search(doc.text[doc.starts[j]:doc.starts[j + 1]]):
            return True
        j -= 1
    return False


def tag(segments: list[dict]) -> dict:
    """Return `{"items": [...], "recap": [ids]}` for the announced lists in `segments`."""
    doc = _Text(segments)
    cues = []   # (offset, end_offset, kind, members); members = [(offset, end_offset)]

    for m in list(_COUNT.finditer(doc.text)) + list(_DECODE.finditer(doc.text)):
        kind = "steps" if m.group("noun") in STEP_NOUNS else "framework"
        cues.append({"at": m.start(), "end": m.end(), "kind": kind, "members": [], "count": True})

    def runs(pattern, value, gap, minimum, kind):
        open_run, last = None, None
        for m in pattern.finditer(doc.text):
            n = value(m)
            t = doc.segments[doc.seg_at(m.start())]["start"]
            if open_run and n == last and t - open_run["t_last"] <= REPEAT_GAP:
                continue     # a rolling caption repeating the same word, not a new member
            if open_run and n == last + 1 and t - open_run["t_last"] <= gap:
                open_run["members"].append((m.start(), m.end()))
                open_run["t_last"], last = t, n
                continue
            if open_run and len(open_run["members"]) >= minimum:
                yield open_run
            open_run, last = None, None
            if n == 1:
                open_run = {"at": m.start(), "end": m.end(), "kind": kind,
                            "members": [(m.start(), m.end())], "t_last": t, "count": False}
                last = 1
        if open_run and len(open_run["members"]) >= minimum:
            yield open_run

    sequences = list(runs(_ORDINAL, lambda m: ORDINALS.index(m.group("o")) + 1,
                          ORDINAL_GAP, 2, "steps"))
    sequences += list(runs(_STEP, lambda m: _value(m.group("n")), STEP_GAP, 1, "steps"))

    # A counted list followed by its members ("three steps ... first ... second") is one
    # list: the run becomes the count cue's members, not a second root.
    count_cues = sorted((c for c in cues if c["count"]), key=lambda c: c["at"])
    for run in sequences:
        t_run = doc.segments[doc.seg_at(run["at"])]["start"]
        owner = None
        for c in count_cues:
            t_c = doc.segments[doc.seg_at(c["at"])]["start"]
            if c["at"] <= run["at"] and t_run - t_c <= ATTACH_GAP and not c["members"]:
                owner = c
        if owner is not None:
            owner["members"] = run["members"]
        else:
            cues.append(run)

    # Rolling auto-captions say each line two or three times in overlapping cues; one
    # spoken cue must stay one item. Same words within REPEAT_GAP seconds is a repeat.
    cues.sort(key=lambda c: c["at"])
    kept, seen = [], {}
    for c in cues:
        words = doc.text[c["at"]:c["end"]]
        t = doc.segments[doc.seg_at(c["at"])]["start"]
        if words in seen and t - seen[words] <= REPEAT_GAP:
            continue
        seen[words] = t
        kept.append(c)
    cues = kept
    items, recap = [], []
    for n, c in enumerate(cues, 1):
        first, last = doc.seg_at(c["at"]), doc.seg_at(max(c["at"], c["end"] - 1))
        root = f"cue-{n:02d}"
        items.append({"id": root, "kind": c["kind"], "anchor": doc.segments[first]["start"],
                      "quote": doc.quote(first, last), "parent": None})
        if _in_recap(doc, c["at"]):
            recap.append(root)
        for k, (at, end) in enumerate(c["members"], 1):
            if at == c["at"]:
                continue     # the run's opening member is the root itself
            s, e = doc.seg_at(at), doc.seg_at(max(at, end - 1))
            items.append({"id": f"{root}.{k}", "kind": c["kind"],
                          "anchor": doc.segments[s]["start"], "quote": doc.quote(s, e),
                          "parent": root})
    return {"items": items, "recap": recap}


def problems(data) -> list[str]:
    """Every schema fault in a parsed `inventory.json`, one line each, naming the item."""
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return ["inventory: top level must be an object with an `items` list"]
    out, ids = [], set()
    items = data["items"]
    for n, item in enumerate(items):
        name = item.get("id") if isinstance(item, dict) else None
        label = f"item {name}" if isinstance(name, str) and name else f"item #{n}"
        if not isinstance(item, dict):
            out.append(f"{label}: not an object")
            continue
        missing = [f for f in FIELDS if f not in item]
        if missing:
            out.append(f"{label}: missing {', '.join(missing)}")
            continue
        if not isinstance(name, str) or not name:
            out.append(f"{label}: id must be a non-empty string")
        elif name in ids:
            out.append(f"{label}: duplicate id")
        ids.add(name)
        if item["kind"] not in KINDS:
            out.append(f"{label}: kind {item['kind']!r} is not one of {', '.join(KINDS)}")
        a = item["anchor"]
        if isinstance(a, bool) or not isinstance(a, (int, float)) or a < 0:
            out.append(f"{label}: anchor {a!r} is not a time in seconds")
        if not isinstance(item["quote"], str) or not item["quote"].strip():
            out.append(f"{label}: quote must be the speaker's words, not empty")
        p = item["parent"]
        if p is not None and not isinstance(p, str):
            out.append(f"{label}: parent must be an id or null")
    for n, item in enumerate(items):
        if isinstance(item, dict) and isinstance(item.get("parent"), str) \
                and item["parent"] not in ids:
            out.append(f"item {item.get('id', f'#{n}')}: parent {item['parent']!r} is not an id here")
    recap = data.get("recap", [])
    if not isinstance(recap, list):
        out.append("inventory: `recap` must be a list of ids")
    else:
        out += [f"inventory: recap id {r!r} is not an item" for r in recap if r not in ids]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="wq-inventory", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tag", help="write the tagger's inventory.json for one transcript")
    t.add_argument("transcript", type=Path)
    t.add_argument("--out", required=True, type=Path)
    c = sub.add_parser("check", help="schema-check one inventory.json")
    c.add_argument("inventory", type=Path)
    args = ap.parse_args(argv)

    if args.cmd == "tag":
        from .transcript_align import load_segments
        try:
            segments = load_segments(args.transcript)
        except (OSError, ValueError) as e:
            print(f"wq-inventory: cannot read {args.transcript}: {e}", file=sys.stderr)
            return 2
        result = tag(segments)
        args.out.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n",
                            encoding="utf-8")
        roots = sum(1 for i in result["items"] if i["parent"] is None)
        print(f"wq-inventory: {roots} lists, {len(result['items'])} items -> {args.out}")
        return 0

    try:
        data = json.loads(args.inventory.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"wq-inventory: cannot read {args.inventory}: {e}", file=sys.stderr)
        return 2
    found = problems(data)
    for line in found:
        print(line)
    if found:
        print(f"RESULT: FAIL ({len(found)} problems)")
        return 1
    print(f"RESULT: PASS ({len(data['items'])} items)")
    return 0

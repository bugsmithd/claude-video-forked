# Inventory pass

Run this pass once per window, before you write the note. It lists what the
video teaches. It does not write the note. The output goes into
`inventory.json`, and every later step (the writer, the gate, the coverage
lane) uses that one list.

## The windows

The windows come from `plan` in `note_windows.py`: 600 s windows that overlap
by 90 s, snapped to segment boundaries. Each window row has `window` (1, 2,
3 ...), `start`, `end` and `members` (the transcript segments inside it).
Read only the segments of your window. Do not read ahead and do not use what
you remember from another window.

## What to list

List every item the window teaches. One item is one of these seven kinds:

- `steps` — an ordered procedure: "first ..., then ..., then ...". List the
  procedure as one item, then each step as its own item with the procedure's
  `id` as its `parent`.
- `framework` — a named model, method or structure with parts. List the
  framework as one item, then each part as its own item with the framework's
  `id` as its `parent`.
- `example` — a concrete case the speaker uses to show a point.
- `caveat` — a warning, a limit, an exception, a "do not", a "this fails
  when".
- `tool` — a named product, library, command, service or piece of equipment.
- `number` — a figure the speaker gives: a price, a count, a percentage, a
  duration, a threshold, a date.
- `definition` — a term the speaker explains.

When an item fits two kinds, pick the kind a viewer would search for. A
price of a tool is a `number`; the tool itself is a separate `tool` item.

List small items too. A one-line caveat or a number said in passing counts.
Leave out greetings, sponsor reads, calls to subscribe and repeats of an item
already listed in this window.

## The item schema

Every item has exactly these five fields:

```json
{
  "id": "w3-07",
  "kind": "steps | framework | example | caveat | tool | number | definition",
  "anchor": 1284.36,
  "quote": "exact words copied from the transcript",
  "parent": "w3-02"
}
```

- `id` — `w<window>-<nn>`: the window number from `plan`, then a two-digit
  count that starts at `01` in each window. An id is never reused.
- `kind` — exactly one of the seven kinds above, spelled as shown.
- `anchor` — the start second of the segment where the item begins. It must
  be a value from `transcript.segment_starts`, copied as is. Do not round it
  and do not estimate it.
- `quote` — words copied from the transcript, character for character: same
  spelling, same filler words, same transcript errors. Use one contiguous run
  of 5 to 40 words that carries the item's key terms. Do not paraphrase, do
  not fix grammar, do not join two separate places with "...". The recall
  check matches these words against the transcript; a reworded quote counts
  as a miss.
- `parent` — the `id` of the `steps` or `framework` item this item belongs
  to, or `null` when it belongs to none. A parent always comes from the same
  window and is listed before its children.

## Items in the overlap

Consecutive windows share 90 s of transcript, so an item in that stretch is
visible to two windows. Each item has one owner, and only the owner lists it:

- A window owns an item when the item's `anchor` is at or after the window's
  `start` and before the next window's `start`. The last window owns every
  anchor from its `start` to the end.
- Read the overlap anyway, because an item that starts in your window can
  finish in the overlap. Quote it and anchor it at the second it starts.
- If a step's procedure starts before your window's `start`, the parent
  belongs to the previous window. List the step with `parent` set to `null`.
  The merge reconnects it to the previous window's procedure.

The merge also drops a second item with the same `kind`, `anchor` and
`quote`, so an item that two windows both list still counts once.

## Output

Return one JSON array with this window's items, in `anchor` order. Return
only the array: no prose before or after it. The merge step appends each
window's array to the `items` list in `inventory.json`. An empty window
returns `[]`.

## Check before you return

- Every `quote` is a contiguous run of words that you can find in the
  transcript exactly as written.
- Every `anchor` is a value in `transcript.segment_starts` and is owned by
  this window.
- Every `parent` is `null` or an `id` in this array that has kind `steps` or
  `framework`.
- No two items in the array have the same `kind`, `anchor` and `quote`.

# Campaign tools

For a new session open the same Documents project and say “Resume campaign.” A fresh chat is optional at a natural break after a verified pause. Keep one active writer. Switching copies requires reconciling both Saves and Chapters first.

## Reading

Use `python campaign.py brief` once at entry. Keep its current records in context and use verified changes thereafter. Search a name, promise or location before a callback. For example, `python campaign.py search "Grabbles" --field journal --limit 3`. Matches are literal, case insensitive, newest first within a field. Numbers are one-based. Use --offset to page. Review the exact text and later corrections. Check the full resume when details are uncertain. Never infer that a missing match disproves something.

## Updating

Illustrative fictional change file only. Use actual reviewed public events, exact current values and the verbatim open question. Include every affected field. No simulated rolls during play.

```json
{
  "set": {"time":"Practice day, noon","pending":"Which door?"},
  "add": {"party.Rose.hp":-2},
  "count": {"party.Finn.pools":{"# first-level slots left":-1,"Wand #/50":-1}},
  "replace": {"party.Rose.conditions":[["None","Prone"]]},
  "append": {"journal":["Practice event witnessed by all four."]}
}
```

Run `python campaign.py update N op_id path_to_json` only after reviewing the change. One action per path. Use set for values including a whole combat cursor or null, add for signed integer changes, count for unique text counters with # in place of the current number, replace for exact unique text pairs, append for lists of new entries. Use append for journal, rolls and memories. Counter changes reject negatives and check adjacent /maximum or first-level daily limit when present. Check other limits, durations, cost, ownership, arithmetic and conditions yourself. Numeric hp is authoritative. An explicit HP current/max in pools follows hp changes. Historical level-up text stays unchanged. A verified receipt includes the exact pending question. If interrupted retry the same file, base and ID. Never apply an event again under another ID.

## Chapter summaries

At natural scene boundaries or session end, inspect unindexed journal entries. When needed, use `python campaign.py resume` piped to a local JSON reader selecting only the desired journal slice. Run `python campaign.py archive N LAST "brief reviewed public summary"` where N is the current revision and LAST is the inclusive one-based journal number of the last completed event. Starts after the prior chapter. Keep unresolved matters, deadlines, promises, witnesses and uncertainties explicit. Leave the active scene unindexed. No invented conclusions or secrets. If interrupted, check brief before retrying.

Chapters are a searchable reading aid. The complete journal stays in every save. The brief retains the latest three entries even when indexed, all unindexed events and the latest two roll receipts. Older rolls remain searchable. A mismatch blocks the brief until reconciled. Use the original journal as authority. A missing index yields more text. Never discard save history.

Run `python campaign.py test` and `python -m unittest test_compact` for isolated rehearsals.

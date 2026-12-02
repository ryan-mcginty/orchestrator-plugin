# Rule placement counts

Every rule in the hand-tuned skills this plugin was extracted from has one row in a rule map, with a layer, a
target file and section, a generic restatement and the failure it prevents. The map is not published because its source
column quotes the originals. This file records only the counts, so a reader can see that nothing was left unplaced.

A rule is any sentence telling someone to do or not do something. Where one sentence mixed a generic rule and a
repo-specific mechanism, it was split so each part has one layer. The placement rule is design § Layers: true in any
repo goes in the core, a tool many repos share goes in a preset, one repo's bots, channels or skills go in that repo's
profile, and one person's choice goes in the policy file. A dropped row records why it was dropped (a duplicate, a
superseded mechanism, or personal content).

The baseline was checked twice: once when the map was built, and once by an independent reader who compared both source
skills against the map's line ranges. That second check found one paragraph added to a source skill after the map was
built, and it was folded in. A rule planted in a copy of a source skill was caught by the same check (positive control).

## Per layer

| Layer | Rows |
| --- | --- |
| core | 282 |
| profile | 45 |
| preset: paradev | 22 |
| preset: nx | 5 |
| preset: superpowers | 2 |
| policy | 4 |
| dropped | 10 |
| **total** | **370** |

There are 370 distinct ids: none is duplicated and none is unplaced.

## Per source

| Source | Rows | core | preset | profile | policy | dropped |
| --- | --- | --- | --- | --- | --- | --- |
| orchestrator skill | 228 | 169 | 23 | 28 | 4 | 4 |
| seat skill | 109 | 88 | 1 | 15 | 0 | 5 |
| four improvements reported by a second machine | 4 | 2 | 2 | 0 | 0 | 0 |
| the proposed lessons (four, plus one from the change log) | 5 | 5 | 0 | 0 | 0 | 0 |
| the warning text of the original hook | 11 | 10 | 0 | 0 | 0 | 1 |
| memory-only rules the skills relied on | 13 | 8 | 3 | 2 | 0 | 0 |

Each of the four improvements and each of the proposed lessons has exactly one row. The review-seat close-out
improvement is core only.

## Policy questions

The policy rows, with the personal choices the design names, become the questions `orchestrator-setup` asks: merge
authority, re-seating a seat without asking, re-seating the orchestrator itself, other standing authorisations, model
tiers, billing type and attribution lines. Each answer is one line in the personal policy file, never core text.

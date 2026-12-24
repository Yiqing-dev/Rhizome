# RXF — Rhizome Exchange Format

RXF is Rhizome's only input format: a YAML document a chat assistant writes at the end of a paper
discussion. It is versioned independently of the app.

| File | Purpose |
| --- | --- |
| `schema/rxf-v1.schema.json` | JSON Schema (draft 2020-12): a published copy generated from `backend/rhizome/rxf/schema.py`, which is the only source (the validator builds its schema from the models at runtime) |
| `schema/rxf-v2.schema.json` | The same for version 2, generated from `backend/rhizome/rxf/v2.py` |
| `examples/*.yaml` | Valid examples (synthetic papers) — contract-test inputs |
| `examples/invalid/*.yaml` | Must be rejected — contract-test inputs |
| `instructions/export-instructions.{zh,en}.md` | Text for the Claude / ChatGPT Project instructions (version 1) |
| `instructions/export-instructions-v2.{zh,en}.md` | The same for version 2 |

## Rules of the format

- Every document carries `rxf_version`; ingest validates against that version's schema.
- YAML is parsed, converted to JSON, validated with the JSON Schema, then parsed into typed models.
  Dates stay strings; a surrounding ```` ```yaml ```` fence and a BOM are tolerated.
- Field names are fixed English. Values may be in any language.
- Unknown fields are errors (they usually mean the model drifted from the skeleton).
- Items may carry a file-local `id`. When a file declares any ids, `user_insights[].links_to` and
  `review_cards[].about` must be ids declared in that file (pointing at a topic, claim, dataset,
  method, idea or user insight); on import each reference becomes an edge from the user's idea
  (`relates_to`, or `applicable_to` for a topic). Files without ids keep the older behaviour:
  references are names matched against the library.
- RXF is recognised by content (`rxf_version:` at the top level), not by file name or extension.
- A failed file is moved to `error/` with a report grouped by cause (path pattern + field, with a count
  and a fix hint); paste it back into the chat and ask for a corrected export.
- Known export drift (a flattened `transfer`, `topics[].new`) is never fixed silently. On request
  (`rhz ingest --repair`, "Repair and import" in the app) Rhizome imports a repaired copy: the original
  bytes stay in L0 and the L1 row records the repairs in `meta.repairs`.

## v1 additions beyond the original skeleton

All optional, defaults shown:

| Field | Default | Why |
| --- | --- | --- |
| `claims[].stance` | `supports` | lets an export state that the paper argues *against* a claim |
| `assets.datasets[].role` | `uses` | `uses` / `produces` edge |
| `assets.datasets[].name`, `.evidence` | — | datasets without an accession; evidence location |
| `assets.methods[].modality`, `.extends`, `.evidence`, `.biotools` | — | `of_modality` / `extends` edges, anchoring |
| `paper.authors`, `.venue`, `.url` | — | card display when OpenAlex is unavailable |
| `id` on topics, claims, datasets, methods, ideas, issues, user_insights, review_cards | — | in-file references from `links_to` / `about` |
| `id`, `exported_at`, `language` at the top level | — | stored in L1 and on the work; `language` sets the `lang` of non-Han aliases the export adds (Han script is always `zh`; a `zh` export keeps Latin names `en`) |
| `assets.datasets[].public`, `assets.methods[].maintained` | — | `true` / `false` / `unknown` (`yes` / `no` from older exports are accepted) |
| `assets.datasets[].database` | — | `GEO` `SRA` `ENA` `GSA` `CNGB` `ArrayExpress` `Zenodo` `other`; the accession is format-checked per database |
| `assets.ideas[].transfer.to` | — | the file-local id of the target topic (a free name is still accepted) |

## Version 2

Version 1 stays the default everywhere (`rhz rxf schema`, `rhz rxf instructions`, `GET /rxf/instructions`,
`rhz_rxf_guide`); ask for version 2 with `--version 2`, `?version=2` or `version=2`. A file is checked and
stored in the version it was written in. Nothing is added to an old file: no origin, evidence, ID or topic
is made up for it.

Version 2 keeps the lists of version 1 and adds:

| Field | Meaning |
| --- | --- |
| `observations[]` (top level) | something the paper reports that has no topic or use yet. `id`, `text` and `evidence` are required; `origin` is `paper` unless stated; `context`, `links_to`, `source_ref` are optional; `significance` needs `interpretation_origin` |
| `retrieve_when` on observations, claims, datasets, methods and ideas | 0 to 3 real questions this item helps to answer; they find the item and are never shown as evidence |
| `claims[].reasoning`, `.alternative_explanations` | how the paper gets there, and what else could explain it |
| `datasets[].experimental_design`, `.unique_properties`, `.validation_value`, `.limitations` | what a later study needs to know to reuse the data |
| `methods[].assumptions`, `.failure_conditions`, `.components`, `.complexity` | when it holds, when it breaks, which parts work alone |
| `ideas[].original_context`, `.abstraction`, `.prerequisites` | where it comes from, the principle, what it needs first |
| `field_origins` on claims, datasets, methods and ideas | per field: `paper`, `model` or `user` |
| `source_ref` | `{doc, page, section, figure, table}`; `page` counts PDF pages from 1. A place is only called verified after it was checked against the file |

Stricter than version 1: IDs are unique in the file; `transfer.to` points at a topic, `affected_claims` at claims;
self references, dangling references and references to the wrong kind are rejected with the path, the expected
kind and the value found.

`review_cards` left out or empty means that this export brings no cards. None are made up for it; the app offers
to add them. Version 1 files keep their template cards.

Which version to use: version 1 if a chat already writes it well; version 2 when you want to keep things that have no
topic yet, or questions the paper can answer later. A library holds both side by side, and a second export of a paper
in the other version replaces the first like any re-export. For an independent reading in a chat, use Settings →
*Reading prompts for a chat*; its answer is Markdown and is stored beside the export (`paper.open.md`), not as RXF.

## Changelog

- **v2** (2026-12-24) — observations, questions, origins per field, context of assets, checked references.

- **v1** (2026-10-03) — initial version.
- **v1, additive** (2026-10-04) — optional `id`s and in-file references, top-level `id` / `exported_at`
  / `language`. Older v1 files stay valid.
- **v1, additive** (2026-10-05) — `public` takes `unknown` like `maintained`; `GSA` joins the database enum.
  The export instructions were rewritten (17 numbered rules + an annotated skeleton, zh and en); the
  skeleton of each instruction file is a contract test. Older v1 files stay valid.
- **v1, instructions only** (2026-10-15) — no field or enum change. The export instructions ask for more
  from the free text: `claims.boundary` names the biological premises and the kill conditions of the
  mathematical assumptions; `ideas.text` is a portable operator / regulariser / sampling or validation
  design detached from the paper's species and genes, with a concrete `transfer.barrier`; `methods.io`
  is written as `input → [core mechanism] → output`; `review_cards` target operator principles, kill
  conditions and ground-truth-free validation. The validator unwraps markdown-autolinked URLs
  (`[url](url)`) in `paper.url` and `methods.repo`. `instructions_version` stays "2026.10".

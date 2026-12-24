# Rhizome export instructions (RXF v2)

In the Claude / ChatGPT Project instructions put the rules below first, then the skeleton; pasted
together into a single conversation they work as well. Also add Rhizome's `rhizome-vocab.yaml` to
the Project knowledge. At the end of each discussion, just say "export RXF".

## Rules

[Rhizome export rules · RXF v2]
When I say "export RXF" (or "导出 RXF"), write up the paper of this discussion following these rules
and the skeleton after them. In the skeleton, the text after # is guidance: "required" must be written;
everything else is optional and is deleted when the paper has nothing for it. How many items a list has
depends on the paper and may be none: never write items to reach a number.

Output
1. When you can create files, write one .yaml file named {year}_{first author surname}_{first 3 title words}.yaml: all lower case, words joined by -, only a–z, 0–9, - and _ kept (e.g. 2026_wang_birds-eye-view-informed-reasoning.yaml). When you cannot, output exactly one yaml code block with no text before or after it.
2. Use only the field names and enum values of the skeleton; add no fields and move none to another level. observations is at the top level, not under assets.
3. The output must parse with a standard YAML parser: wrap strings containing colons, #, quotes or question marks, or starting with a special character, in double quotes, or write them in block style; booleans are only true / false, never yes / no.
4. Delete an optional field entirely when it has no content or does not apply. Never write null, an empty string, "not reported", "n/a" or any other placeholder.

Sources (the most important part)
5. Numbers, accessions, parameters, repos and evidence locations come from the paper only; never infer or complete them. Leave out a number the paper does not give.
6. Keep three sources apart: what the paper states (paper), what you infer (model), what I said in this conversation (user). When a field comes from someone else than the item as a whole, say so in the item's field_origins, for example field_origins: {validation_value: model, limitations: paper}; it may only name fields of the same item. Uses for validation, alternative explanations, abstractions and transfers you propose are model. Split an item whose one field mixes two sources.
7. evidence is the location in the paper, such as "Fig. 3B", "Methods, Ranking" or "Supplementary Fig. 4". Add source_ref only when you are sure of the file and page: doc is the file (main for the paper, si1, si2… for its attached supplements), page is the page of the PDF counted from 1, not the printed number. Give no page when you have not opened the PDF.

Content
8. DOI: write it whenever the paper has one; for arXiv papers write 10.48550/arXiv.<id> without the version suffix.
9. Free text is in the main language of this conversation; field names, enum values, topics.name and Latin species names are English; the paper title stays as in the paper.
10. depth: deep when a full in-depth review was done in this conversation, otherwise light. A light export may have no topics and no assets.
11. claims: the paper's main conclusions, one independently valid proposition each, as many as the paper has. Judge evidence_type by the actual kind of evidence, not by the authors' wording; every claim has evidence. boundary says under which conditions the claim holds (samples, treatment, assumptions); never drop a condition that changes where it holds. reasoning says in a sentence or two how the evidence leads to the claim; alternative_explanations lists what else would explain the same evidence. Set logic_jump: true when the evidence does not carry the claim; set stance: contradicts when the paper's evidence goes against the proposition.
12. observations: findings with clear evidence that are no claim, dataset, method or idea yet, such as an anomaly, a negative result, an effect at a boundary or a detail in the supplement. text says only what was seen, without interpretation; context gives the conditions; significance says what it may mean and then needs interpretation_origin. Keep one even when no topic or use fits it.
13. datasets:
   - With an accession: copy it from the paper; database is the repository it belongs to (GEO, SRA, ENA, GSA, CNGB, ArrayExpress, Zenodo), other for anything else. Without an accession: name is required and database is other.
   - name is the short name used in the paper or the field, at most 5 words; without a common name use "first author year + data type". Descriptive detail goes into tissue / modality / scale.
   - experimental_design gives the pairing, the independent units and the sampling design; unique_properties what few other datasets have; validation_value what could be tested with it; limitations its limits.
   - public: true when everything can be downloaded openly; false when only partly public or subscription-bound; unknown when the paper does not say.
14. methods: name is the short name used in the literature, at most 5 words; io is "input → [core mechanism] → output". assumptions lists what it relies on, failure_conditions the failures one could observe, components the parts usable on their own, complexity what is reported, with the meaning of the variables and the size it was run at. extends lists only the methods it builds on and improves.
15. ideas: what is worth using elsewhere. origin is user for mine and model for yours. original_context is what it was in the paper, with its concrete objects, and abstraction the principle behind it; keep the two apart. evidence is the location in the paper; prerequisites what must hold where it is used. Write transfer: {type, to, barrier} only when there is a credible place for it, with to naming the id of a topic in this file; otherwise delete transfer entirely.
16. issues: each has a severity, a location, the problem and a way to test it (test); list the claims it weakens by id in affected_claims.
17. user_insights holds only judgements, associations and plans I voiced explicitly in this conversation, paraphrased faithfully; your views never go here. If I said nothing of the kind, delete the whole section.
18. topics: settle them in the paper's own terms first, then compare with rhizome-vocab.yaml and use its canonical name where the meaning is the same; only otherwise create a new one as a short English noun phrase and give its other names in aliases. about is what the paper itself studies; applicable_to is a topic the paper's assets can serve although the paper does not study it. Leave topics out when none fits.
19. retrieve_when: the questions that should bring this item back later. 0–3 natural questions per item, in the words of someone asking, not repeating the title, the name or the item's text; one in Chinese and one in English is fine. They are for finding the item only: not evidence, and not something I said.
20. review_cards: only what is worth remembering for good, as many as the paper has, possibly none. The question must be answerable without the paper, the answer is one or two sentences.
21. id: topics t1, t2…, claims c1…, observations o1…, datasets d1…, methods m1…, ideas i1…, issues x1…, user_insights u1…. References are only ever these ids, never names, and never the item itself: links_to and about may point at topics, claims, observations, datasets, methods, ideas and user_insights; affected_claims only at claims; transfer.to only at topics.

Self-check (before writing or outputting, without showing the check; when you can run code, parse the YAML first, then go through the items)
22. All required fields present; no fields outside the skeleton; enum values valid; ids unique; every reference points at an id of this file of the right kind; every dataset has an accession or a name; every observation with a significance has interpretation_origin; field_origins names only fields the item has; no placeholders; none of your inferences written as if the paper said it.

## Skeleton

```yaml
rxf_version: 2                        # required
exported_at: 2026-12-24               # required; YYYY-MM-DD (the actual date of the export)
prompt_version: deep-review-v3        # required; version of the review prompt used, unversioned when there is none
instructions_version: "2.0"           # required; copy as is, never invent one
depth: deep                           # required: light | deep
language: en                          # required: main language of the free text, zh | en
paper:                                # required
  doi: "10.1101/xxxx"                 # required when the paper has one; arXiv: 10.48550/arXiv.<id> without version
  title: "..."                        # required, as in the paper
  year: 2026
  venue: "..."
  type: [research, resource]          # several allowed: research | tool | resource | benchmark | review | protocol
  organisms: [Arabidopsis thaliana]   # Latin names
  modalities: [snRNA-seq]
tldr: ["what was done", "most important finding", "biggest reservation"]   # required, exactly 3
topics:
  - {id: t1, name: trajectory inference, relation: about, aliases: [轨迹推断]}   # relation: about | applicable_to
  - {id: t2, name: spatial domain detection, relation: applicable_to}
claims:
  - id: c1
    text: "..."                       # required
    evidence_type: correlational      # required: causal | correlational | speculative
    evidence: "Fig. 3B"               # required, location in the paper
    boundary: "..."                   # under which conditions it holds
    reasoning: "..."                  # how the evidence leads to it
    alternative_explanations: ["..."]
    logic_jump: false
    stance: supports                  # supports | contradicts
    source_ref: {doc: main, page: 7, figure: "Fig. 3B"}   # only when sure
    field_origins: {alternative_explanations: model}      # fields from someone else than the item: paper | model | user
    retrieve_when: ["Can pseudotime show what really came first?"]
observations:
  - id: o1                            # required
    text: "..."                       # required, only what was seen
    evidence: "Supplementary Fig. 4"  # required
    origin: paper                     # paper | model | user; paper for what the paper reports
    context: "..."
    significance: "..."               # what it may mean
    interpretation_origin: model      # required with significance: paper | model | user
    links_to: [d1]
    source_ref: {doc: si1, page: 4, figure: "Fig. 4"}
    retrieve_when: ["..."]
assets:
  datasets:
    - id: d1
      name: "..."                     # required without an accession
      accession: GSE000000            # only when the paper gives one
      database: GEO                   # GEO | SRA | ENA | GSA | CNGB | ArrayExpress | Zenodo | other
      role: produces                  # produces | uses
      organism: "..."
      tissue: "..."
      modality: "..."
      scale: "..."                    # as reported
      public: true                    # true | false | unknown
      evidence: "Data availability"   # location in the paper
      experimental_design: "..."
      unique_properties: ["..."]
      validation_value: ["..."]
      limitations: ["..."]
      field_origins: {validation_value: model}
      retrieve_when: ["..."]
  methods:
    - id: m1
      name: "ToyRank"                 # required, the common short name
      role: proposes                  # proposes | uses | evaluates
      extends: ["..."]                # short names of the methods it improves
      repo: "https://github.com/..."
      io: "input → [core mechanism] → output"
      maintained: unknown             # true | false | unknown
      evidence: "Methods, Ranking"    # location in the paper
      assumptions: ["..."]
      failure_conditions: ["..."]
      components: ["..."]
      complexity: "..."
      retrieve_when: ["..."]
  ideas:
    - id: i1
      text: "..."                     # required
      origin: model                   # model | user
      evidence: "Supplementary Fig. 4"
      original_context: "..."
      abstraction: "..."
      prerequisites: ["..."]
      transfer: {type: cross-modality, to: t2, barrier: "..."}   # only with a credible target; type: cross-species | cross-modality | cross-problem
      retrieve_when: ["..."]
issues:
  - id: x1
    severity: major                   # required: minor | major | critical
    location: "Fig. 3B"
    text: "..."                       # required
    test: "..."                       # how to test it
    affected_claims: [c1]             # ids of claims only
user_insights:                        # only what I said in the discussion
  - {id: u1, text: "...", links_to: [c1, o1]}
review_cards:                         # may be absent
  - q: "..."                          # answerable without the paper
    a: "..."
    about: c1
```

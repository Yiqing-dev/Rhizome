// SPDX-License-Identifier: Apache-2.0
// Thin REST client. The token arrives once in the URL fragment (#token=...) from `rhz serve` or
// the desktop shell and is kept in sessionStorage.

const BASE: string = import.meta.env.VITE_API_URL ?? "";
const KEY = "rhizome.token";

export function captureToken(): void {
  const m = window.location.hash.match(/token=([^&]+)/);
  if (m) {
    try {
      sessionStorage.setItem(KEY, decodeURIComponent(m[1]));
    } catch {
      /* storage unavailable: token lives for this page only */
      (window as unknown as { __rhzToken?: string }).__rhzToken = decodeURIComponent(m[1]);
    }
    history.replaceState(null, "", "#/"); // not a new history entry: Back must not return to #token=
  }
}

function token(): string {
  try {
    return sessionStorage.getItem(KEY) ?? (window as unknown as { __rhzToken?: string }).__rhzToken ?? "";
  } catch {
    return (window as unknown as { __rhzToken?: string }).__rhzToken ?? "";
  }
}

export class ApiError extends Error {
  constructor(public status: number, public detail: unknown) {
    super(typeof detail === "string" ? detail : `HTTP ${status}`);
  }
}

/** Readable text for any error: FastAPI 422 lists, {report} / {detail} objects, plain strings,
 * an unreachable backend. `t` translates the generic cases. */
export function errorText(e: unknown, t: (k: string) => string): string {
  if (!(e instanceof ApiError)) return e instanceof Error ? e.message : String(e);
  if (e.status === 0) return t("common.unreachable");
  if (e.status === 401) return t("common.unauthorized");
  const d = e.detail as any;
  if (typeof d === "string" && d.trim()) return d;
  if (Array.isArray(d)) return d.map((x) => (x?.loc ? `${x.loc.join(".")}: ` : "") + (x?.msg ?? JSON.stringify(x))).join("\n");
  if (d && typeof d === "object") return d.report ?? d.detail ?? d.error ?? JSON.stringify(d);
  return e.status === 404 ? t("common.not_found") : `${t("common.error")} (HTTP ${e.status})`;
}

async function req<T>(method: string, path: string, body?: unknown, params?: Record<string, unknown>): Promise<T> {
  const url = new URL(BASE + path, window.location.origin);
  for (const [k, v] of Object.entries(params ?? {})) {
    if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, String(v));
  }
  let res: Response;
  try {
    res = await fetch(url, {
      method,
      headers: { Authorization: `Bearer ${token()}`, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(0, null); // the backend is not reachable (stopped, restarting)
  }
  const ct = res.headers.get("content-type") ?? "";
  const data = ct.includes("json") ? await res.json() : await res.text();
  if (!res.ok) throw new ApiError(res.status, (data as { detail?: unknown })?.detail ?? data);
  if (method !== "GET") changed(); // counters and lists elsewhere on the page refresh themselves
  return data as T;
}

/** Absolute URL and auth header for the few requests that cannot go through `req` (an upload
 * that reports its progress needs XMLHttpRequest). */
export function apiUrl(path: string): string {
  return new URL(BASE + path, window.location.origin).toString();
}
export function authHeader(): string {
  return `Bearer ${token()}`;
}

/** Tell the open pages that the library changed (also dispatched by the file upload below). */
export function changed(): void {
  window.dispatchEvent(new Event("rhz:changed"));
}

export type EntityType = "work" | "dataset" | "method" | "idea" | "claim" | "observation" | "topic" | "concept" | "organism" | "modality";
/** Who something comes from: the paper, a model, or the user. */
export type Origin = "paper" | "model" | "user";

export interface Source { work_id: number; title: string; year: number | null; edge: string; evidence: string | null }
export interface Hit {
  kind?: "entity"; result_key?: string;
  id: number; key: string; type: EntityType; name: string; status: string; external_id: string | null;
  score: number | null; origin?: string | null; sources: Source[]; relevance?: number | null;
  matched_evidence?: Evidence[];
}
export type SearchScope = "assets" | "reports" | "source" | "all";
export type DocumentRole = "main" | "report" | "open_notes" | "supplement" | "comparison";
export type AttachRole = "main" | "report" | "open_notes" | "supplement";
export type SourceKind = "claim_statement" | "asset_context" | "issue" | "card" | "question" | "report" | "source" | "supplement";
/** Where in a file: 1-based pages, lines and table rows; `label` is a figure or table number the text itself gives. */
export interface Locator {
  doc?: string; heading?: string[]; label?: string; pages?: [number, number]; lines?: [number, number]; rows?: [number, number]; columns?: [number, number];
  table?: boolean; caption?: string; evidence?: string | null;
}
/** Something a paper or one of its files says, in the stored words. */
export interface Evidence {
  source_kind: SourceKind; chunk_key: string | null; work_key: string; work_id: number; title: string; year: number | null;
  item_path: string | null; locator: Locator | null; snippet: string; clipped?: [boolean, boolean]; terms?: string[];
  verification: "unverified" | "located" | "checked" | "disputed"; relevance: number | null; field?: string;
  boundary?: string | null; evidence?: string | null; evidence_type?: string | null; stance?: "supports" | "contradicts";
  logic_jump?: boolean; statement?: string | null; via?: string | null;
  /** Found by a question it answers; `statement`, `boundary` and `evidence` are then the item's own. */
  question?: string;
}
export interface ItemField { name: string; values: string[]; origin: Origin | null }
/** Everything one paper says about an asset in one place of its export. */
export interface Statement extends Evidence {
  fields: ItemField[]; questions: string[]; source_sha: string | null;
  document: { link_key: string; name: string; mime: string | null } | null;
}
/** A passage of a document. It has a `result_key`, no entity id: it is not an asset. */
export interface PassageHit extends Evidence { kind: "passage"; result_key: string; role: DocumentRole; file: string | null; folded: string[] }
export type SearchResult = Hit | PassageHit;
export const isPassage = (h: SearchResult): h is PassageHit => h.kind === "passage";
export interface IndexStatus {
  records: "ready" | "partial" | "missing"; chunks: Partial<Record<SourceKind, number>>; without_vector: number;
  documents: Partial<Record<DocumentRole, Partial<Record<DocumentStatus, number>>>>;
}
export interface SearchPage<R = SearchResult> { results: R[]; has_more?: boolean; total?: number; offset?: number; index?: IndexStatus }
export interface Excerpt extends Omit<Evidence, "snippet"> {
  text: string; before: { chunk_key: string; text: string; locator: Locator }[]; after: { chunk_key: string; text: string; locator: Locator }[];
  document: { link_key: string; role: DocumentRole; doc: string; name: string; mime: string | null; passages: number } | null;
}
export type DocumentStatus = "pending" | "ready" | "needs_ocr" | "unsupported" | "encrypted" | "damaged" | "missing" | "error" | "not_synced";
export interface DocumentView {
  link_key: string; role: DocumentRole; doc: string; name: string; mime: string | null; sha256: string; status: DocumentStatus;
  original: boolean;  // whether the file itself is still on this computer
  detail: { reason?: string; passages?: number; pages?: number; unread_pages?: number[]; lines?: number; rows?: number; columns?: number; left_out?: boolean }; extraction_id: number | null; created_at: string;
  isolation?: "unverified";  // added by hand: nobody can say what the chat it comes from knew
}
/** What the library holds against a claim: an opposing claim, or (id null) papers without one. */
export interface RecallConflict {
  id: number | null; key: string | null; name: string | null; status: "confirmed" | "unreviewed";
  papers: Source[]; papers_total: number; in_results: boolean;
}
export interface RecallHit extends Hit {
  good: boolean; forgetting: number; seen_days: number; sources_total: number; conflicts: RecallConflict[];
  /** The questions it answers, best first; no shared words means only the meaning is close. */
  matches: { question: string; n: number; relevance: number; shared: string[]; alias: string | null; evidence?: string | null }[];
}
export interface RecallPlan { questions: { text: string; results: number }[]; results: RecallHit[]; read: number }
/** A paper on the Home page's "recently captured" list. */
export interface RecentWork {
  id: number; key: string; name: string; created_at: string | null; depth: "light" | "deep" | null;
  via: "rxf" | "reader"; counts: Record<string, number>;
}
export interface EdgeView {
  id: number; type: string; direction: "in" | "out"; status: string; confidence: number; evidence: string | null;
  attrs: Record<string, unknown> & { bases?: RelationBasis[] }; other: { id: number; key: string; type: EntityType; name: string; status: string };
  papers?: Record<string, Named>;  // of the quotations a relation rests on
}
export interface Named { id: number; name: string; type: EntityType }
/** The quoted words one side of a relation rests on. */
export interface RelationRef { key?: string; work?: string; rxf?: string; path?: string; field?: string; text?: string; chunk_key?: string; locator?: Locator }
/** A result there is, one that could be had with these data, or a hypothesis. */
export type EvidenceStatus = "shown" | "potential" | "tentative";
/** What a confirmed relation rests on. The same relation can rest on several. */
export interface RelationBasis {
  source_refs: RelationRef[]; target_refs: RelationRef[]; rationale?: string; conditions?: string; counterevidence?: string;
  status_of_evidence?: EvidenceStatus; dependency?: "hard" | "usual"; generated_by?: "local" | "model" | "user"; reviewed_by?: string; model?: string;
}
/** What a model the user asked thinks of a possible relation. It settles nothing. */
export interface RelationJudgement {
  holds: "yes" | "no" | "cannot_tell"; type: string; rationale: string; conditions: string; counterevidence: string;
  status_of_evidence: EvidenceStatus; dependency: "hard" | "usual" | "not_applicable"; confidence: number; model: string;
}
interface PaperRef { id: number; title: string; year: number | null }
/** The payload and the context of a `relation` item. */
export interface RelationQuestion {
  type: string; src: string; dst: string; src_name: string; dst_name: string; source_refs: RelationRef[]; target_refs: RelationRef[]; rule: string;
  status_of_evidence: EvidenceStatus; options: { type: string; src: string; dst: string }[]; more_evidence: boolean; judgement?: RelationJudgement;
}
export interface RelationSides {
  src?: Named & { papers: PaperRef[] }; dst?: Named & { papers: PaperRef[] }; works: Record<string, { id: number; title: string }>;
}
export type Axis = "pattern" | "problem" | "principle";
export interface ConceptFields { definition?: string; include?: string[]; exclude?: string[]; examples?: string[]; counter_examples?: string[] }
/** The payload and the context of a `concept` item: a group that may be one, or who may belong to one. */
export interface ConceptQuestion {
  mode: "group" | "members"; axis: Axis; members: { key: string; type: EntityType; name: string; why: string; fit: number; weak?: boolean }[];
  words?: string[]; near?: { key: string; name: string; similarity: number }[]; suggestion?: "merge" | null; more?: number;
  proposal?: (ConceptFields & { name: string; model: string }) | null; concept?: string; concept_name?: string;
}
export interface ConceptSides {
  members: Record<string, Named & { papers: PaperRef[] }>; concept: (ConceptFields & { id: number; name: string }) | null;
  concepts: { id: number; key: string; name: string }[];
}
export interface ConceptOverview {
  axes: Record<Axis, { concepts: { id: number; key: string; name: string; definition: string | null; members: number; older_definition: number }[]; unclassified: number }>;
  assets: number; waiting: number; scan: Record<string, number>; new_papers: number; papers_per_scan: number; job: number | null;
}
/** What goes with an answer beyond one line. */
export interface AnswerData extends ConceptFields {
  name?: string; members?: string[]; into?: string;
  type?: string; reverse?: boolean; rationale?: string; conditions?: string; counterevidence?: string; status_of_evidence?: EvidenceStatus; dependency?: "hard" | "usual";
  text?: string; as?: FiledAs;
}
export type FiledAs = "claim_of" | "claim" | "observation" | "issue" | "idea" | "dataset" | "method";
export interface Answered { id: number; status: string; decision_id?: number | null; extraction_id?: number; work_id?: number }
export interface DigestSide extends Hit { papers: PaperRef[]; refs: { field: string | null; text: string | null; chunk_key: string | null }[] }
export interface Digest {
  since: string; ack_at: string | null; threshold: number; threshold_default: number; last_synthesis: string | null;
  pairs: { item_id: number; score: number; a: Hit; b: Hit }[];
  contradictions: { work: Hit; claim: Hit; evidence: string | null }[];
  contradictions_pending_review: { item_id: number; new_text?: string; claim_text?: string }[];
  relations: {
    pending: { item_id: number; type: string; rule: string; score: number; status_of_evidence: EvidenceStatus; judgement: RelationJudgement | null;
      src: DigestSide; dst: DigestSide }[];
    waiting: number; held: number;
    confirmed: Record<EvidenceStatus, { type: string; src: Hit; dst: Hit; rationale: string | null; conditions: string | null; counterevidence: string | null }[]>;
  };
}
/** An entry of the library a finding was compared with, as it stood then. */
export interface KnownEntry {
  path: string | null; rxf: string | null; entity: string | null; kind: string | null; statement: string | null; stance: string | null;
  evidence_type: string | null; logic_jump: boolean | null; boundary: string | null; evidence: string | null;
}
/** A question put to the library: what is known, and which passages may say more. Made on this computer. */
export interface RereadPassage {
  chunk_key: string; source_sha: string; source_kind: SourceKind; locator: Locator; file: string | null; snippet: string; clipped: [boolean, boolean];
  reason: { by: "words" | "meaning" | "report"; terms: string[]; relevance: number | null; place?: string | null };
  current_coverage: { state: "none" | "similar" | "same_place"; entries: { path: string; entity: string | null; text: string; same_place: boolean; score: number }[] };
  context: unknown[]; estimated_tokens: number;
}
export interface RereadPaper {
  work_key: string; work_id: number; title: string; year: number | null; on_topic: boolean; known_entries: number; passages: RereadPassage[];
  missing_materials: { code: string; doc?: string; file?: string }[]; estimated_tokens: number; known_tokens: number;
}
export interface RereadPlan {
  kind: string; version: number; query: string; asked: string; topic: { id: number; key: string; name: string } | null; within: boolean; created_at: string;
  known: { entity_id: number; key: string; type: EntityType; name: string; relevance: number | null; sources: Source[]; evidence: Partial<Evidence>[] }[];
  reports: (Pick<PassageHit, "chunk_key" | "work_key" | "work_id" | "title" | "year" | "role" | "file" | "locator" | "snippet" | "terms"> & { places: string[] })[];
  papers: RereadPaper[];
  estimate: { papers: number; passages: number; tokens: number; requests: number }; plan_hash: string;
}
/** What re-reading one passage brought up. */
export interface RereadFinding {
  verdict: "duplicate" | "condition" | "contrary" | "new" | "unverified"; said?: string | null; kind: string; text: string; conditions?: string | null; quote: string; why?: string | null;
  reasons: string[]; evidence_type?: string | null; name?: string | null; accession?: string | null; place?: string | null;
  passage: { chunk_key: string; source_sha: string; locator: Locator } | null; known: KnownEntry | null;
  item_id?: number | null; asked_before?: boolean; question?: ReadQuestion | null;
}
/** The payload and the context of a `reread` item. */
export interface RereadQuestion { work: string; work_name: string; run: string; query: string; model: string; finding: RereadFinding }
export interface RereadSides {
  work: { id: number; name: string } | null; known: (Named & { status: string }) | null; file: { link_key: string; name: string; doc: string; mime: string | null } | null;
}
/** One paper's part of a re-reading. */
export interface RereadRound extends ReadRun {
  query: string; title: string; passages: number; findings: RereadFinding[]; work: { id: number; key: string; name: string } | null;
  open?: string; nothing_in?: string[]; unaccounted?: string[]; counts?: Record<string, number>; changed?: string | null;
}
export interface ExportView {
  extraction_id: number; depth: string; prompt_version: string | null; created_at: string; tldr: string[];
  claims: { text: string; evidence_type: string; evidence: string; boundary?: string; logic_jump?: boolean }[];
  issues: { severity: string; location?: string; text: string; test?: string }[];
  observations: { text: string; evidence: string; origin: Origin; context?: string | null; significance?: string | null;
    interpretation_origin?: Origin | null; entity_id: number | null; key: string | null }[];
  schema_version: string; sha: string | null; without_cards: boolean;
  user_insights: { text: string; links_to: string[]; key?: string; entity_id?: number; name?: string; edited?: boolean }[];
  suspect: string[]; raw: string | null; has_pdf: boolean; report?: string | null; reader?: { model?: string; run_id?: string; mode?: ReadMode } | null;
  scope: "paper" | "supplement"; added?: { path: string; type: string; entity_id: number; name: string; evidence: string | null }[];  // only for entries added to a paper later
}
export interface Card extends Hit {
  attrs: Record<string, any>; aliases: { alias: string; lang: string; source: string }[];
  edges: Record<string, EdgeView[]>; edge_counts?: Record<string, number>; created_at: string;
  work?: { openalex_id: string | null; dois: string[]; year: number | null; tier: number } | null;
  exports?: ExportView[]; balance?: ClaimBalance; documents?: DocumentView[]; statements?: Statement[];
  readings?: ReadRun[];
}
export interface SidePaper { work_id: number; paper: string; year: number | null; strength: string | null }
/** One paper for or against a claim. `states` is the opposing claim it makes, if it makes one. */
export interface BalancePaper extends SidePaper {
  edge_id: number; status: string; work_key: string; evidence: string | null; inferred: boolean; logic_jump: boolean;
  evidence_type: string | null; boundary: string | null; states: number | null;
}
export interface ClaimBalance { supports: BalancePaper[]; contradicts: BalancePaper[]; opposing: Hit[] }
export interface GraphView {
  center: number;
  /** `hop`: steps from the centre; `links`: how many of the centre's neighbours the node is linked to. */
  nodes: { id: number; key: string; type: EntityType; name: string; status: string; year: number | null; hop: number; links: number }[];
  edges: { id: number; src: number; dst: number; type: string; status: string }[];
  total_nodes: number; offset: number; has_more: boolean;
}
export interface TopicMap {
  nodes: { id: number; key: string; name: string; status: string; counts: Record<string, number>; size: number; family: number | null }[];
  edges: { src: number; dst: number; status: string }[]; shared: { a: number; b: number; papers: number }[]; total_topics: number;
  ai?: { enabled: boolean; last_run: OrganiseRun | null };
}
export interface TopicItem extends Hit { roles: string[]; works: number; contested: boolean; year: number | null; supports?: number; contradicts?: number }
/** Papers about the topic, papers it only applies to, or both. "auto" asks for "about" when there are any. */
export type TopicScope = "about" | "applicable" | "all";
export interface Disagreement { claim: Hit; opposing: Hit | null; for: SidePaper[]; against: SidePaper[] }
export interface TopicOverview {
  scope: TopicScope; year: number | null; papers: Record<TopicScope, number>;
  timeline: { year: number; about: number; applicable: number }[]; undated: Record<"about" | "applicable", number>;
  matrix: {
    methods: { id: number; name: string; papers: number }[]; datasets: { id: number; name: string; papers: number }[];
    cells: { method: number; dataset: number; papers: number }[]; total_methods: number; total_datasets: number;
  };
  disagreements: Disagreement[];
}
export type TopicColumn = "dataset" | "method" | "idea" | "claim" | "observation" | "work";
export interface TopicPage {
  scope: TopicScope;
  topic: Hit & { attrs: Record<string, any> }; children: Hit[]; parents: Hit[]; subtree_size: number;
  columns: Record<TopicColumn, TopicItem[]>; totals: Record<TopicColumn, number>; limit: number;
  ai?: { enabled: boolean; last_run: OrganiseRun | null };
}
export interface ReviewItem {
  id: number; kind: string; payload: Record<string, any>; score: number; actions: string[]; created_at: string;
  context: Record<string, { id: number; name: string; type: string; aliases: string[]; definition?: string;
    connections: { type: string; direction: string; name: string }[]; statements?: ClaimStatement[] }>;
}
/** The payload of an `evidence_review` item: a point a reading could not settle by itself. */
export interface OpenPoint {
  run: string; group: string; verdict: string; coverage: CompareGroup["coverage"] | null; reasons: string[]; statement: string; basis: string;
  source_refs: ReadPlace[]; notes: ReadNote[];
}
/** What one paper behind a claim says about it. */
export interface ClaimStatement {
  work_id: number; paper: string; year: number | null; stance: "supports" | "contradicts"; evidence: string | null; inferred: boolean;
  evidence_type: string | null; strength: string | null; boundary: string | null;
}
export interface OrganiseRun { summary?: string; queued?: number; by_what?: Record<string, number>; at?: string; error?: string; stopped?: string; skipped?: string }
export interface ImportResult {
  name: string; ok?: boolean; work_key?: string; work_id?: number; duplicate?: boolean; repairs?: string[];
  related?: { work_id: number; title: string; via: { dimension: string }[] }[]; report?: string | null; repairable?: string[];
  attached?: { name: string; role: DocumentRole; doc: string | null; ok: boolean; code?: string }[];  // reports and supplements that came with it
  rxf_sha?: string; without_cards?: boolean;  // it brought no review cards: they can be asked for
  existing_exports?: number[]; replaced?: number[];  // the paper was in the library before: its earlier exports (kept / retracted)
}
export interface ImportProgress {
  batch: string; status: "queued" | "running" | "done" | "interrupted" | "cancelled"; total: number; done: number;
  current: string | null; files: { name: string; pdf: string | null; with?: [string, DocumentRole, string | null][] }[]; skipped: string[];
  results: Record<string, ImportResult>; error?: string | null; cancel?: boolean; remaining?: number; infer?: boolean;
}
export interface AgentVerdict { action?: string; confidence?: number; reason?: string; error?: string; model?: string }
export interface AgentSummary { enabled: boolean; unjudged?: number; applicable?: number; min_confidence?: number; limit?: number }
export interface DueCard { id: string; q: string; a: string; entity_key: string; entity_name: string | null; origin: string; new: boolean }
export interface Stats { entities: Record<string, number>; edges: number; review_queue: number; review_queue_by_kind: Record<string, number>; cards_due: number;
  inbox?: { watching: boolean; last_scan: string | null; pending: string[]; ignored: string[] };
  update?: { latest: string; url: string | null; current: string } | null;
  vocab?: { exported_at: string | null; stale: boolean | null };
  reader?: ReaderStatus;
  week: Record<string, number>; week_days: number; recent: RecentWork[];
  inference?: { backend: string; infer_on_import: boolean } }

export interface Decision { id: number; op: string; payload: Record<string, unknown>; created_at: string; revoked_at: string | null }
export interface JobView {
  id: number; kind: string; status: "queued" | "running" | "done" | "failed"; payload: Record<string, unknown>;
  result: Record<string, any> | null; error: string | null; created_at: string | null; started_at: string | null; finished_at: string | null;
  progress?: { step?: string; model?: string; done?: number; total?: number } | null;
  run?: ReadRun | null;
  rounds?: RereadRound[];  // of a re-reading, one per paper
}
export interface FailedFile { name: string; report: string | null; repairable: string[]; has_pdf: boolean; modified: string }

export type ReadMode = "legacy" | "open" | "deep" | "dual";
export interface ReaderStatus {
  enabled: boolean; reason: "backend" | "sdk_missing" | "no_key" | null; model?: string;
  mode?: ReadMode; modes?: { mode: ReadMode; steps: string[]; calls: number }[]; budget?: { max_calls: number; max_tokens: number };
}
export interface ReadUsage { calls: number; input: number; output: number; cache_read: number; cache_write: number }
/** One reading of one paper: what was asked for, how far it got and what it used. */
export interface ReadRun {
  run_id: string; mode: ReadMode; status: string; error_code: string | null; model: string | null; steps: string[]; finished: string[];
  only: "open" | "review" | null; reduced: string | null;  // settled for one of two readings, and why
  files: { doc: string; role: string; name: string; size: number }[]; usage: ReadUsage | null; budget?: { max_calls: number; max_tokens: number };
  stages: { stage: string; attempt: number; status: string; error_code: string | null; seconds: number | null }[];
  can_go_on: boolean; single: ("open" | "review")[]; extraction_id: number | null; created_at: string;
}
export interface ReadNote { id: string; text: string; locator: string | null; context?: string | null; interpretation?: string | null }
export interface ReadPlace { doc: string; locator: string; quote?: string | null; page?: number | null; check?: "located" | "not_found" | "unchecked"; quote_found?: boolean }
interface ReadEntity { id: number; name: string; type: string; status: string }
export interface ReadQuestion { id: number; status: string; answer: string | null }
/** What became of notes that say one thing: from which reading, the verdict with its basis, and where it went. */
export interface CompareGroup {
  group_id: string; inputs: string[]; coverage: "both" | "open_only" | "deep_only"; verdict: string; reasons: string[]; statement: string; basis: string;
  source_refs: ReadPlace[]; outputs: { path: string; id: string | null; entity: ReadEntity | null }[]; review_required: boolean; question: ReadQuestion | null;
}
export interface ReadRunDetails extends ReadRun {
  texts: { open: string | null; review: string | null }; work: { id: number; key: string; name: string } | null;
  comparison: {
    groups: CompareGroup[]; notes: Record<string, ReadNote>; not_covered: string[]; coverage: { open: string[] | null; deep: string[] | null };
    unmapped: { path: string; id: string; entity: ReadEntity | null; question: ReadQuestion | null }[]; unreadable?: string[];
  } | null;
}
export interface ReadManifest { papers: { main: number; attachments: { file: number; role: "supplement" }[] }[] }
export interface ReadResult {
  status: "duplicate" | "done" | "invalid" | "needs_review" | "partial" | "cancelled" | "unknown_outcome"; error_code?: string; review_items?: number;
  not_attached?: { file: string; code: string }[]; paper: { doi: string | null; arxiv_id: string | null; title: string; year: number | null; first_author: string | null };
  work?: { id: number | null; key: string | null; name?: string }; errors?: string; report?: string;
  usage?: ReadUsage; model?: string;
}

export interface AnthropicCheck {
  ok: boolean; model: string; display_name?: string | null; latency_ms?: number; stop_reason?: string | null;
  usage?: { input: number | null; output: number | null }; code?: string; error?: string;
}

export interface SystemInfo {
  frozen: boolean; platform: string; app_dir: string | null; portable: boolean; data_dir: string; default_data_dir: string;
  inbox: string; logs: string; models_dir: string; models_available: boolean;
  models: { key: string; kind: string; bytes: number; downloaded: boolean }[]; local_llm_available: boolean;
  anthropic_available: boolean; secrets: Record<string, "env" | "keyring" | null>;
  cli: string[]; claude_desktop: Record<string, unknown>; claude_config_paths: string[];
  backups: BackupStatus;
  model_problems: { kind: string; model: string; missing: string }[];
  index: { model: string | null; current: string | null; stale: boolean };
  network: { offline: boolean; hosts: Record<string, { ok: number; failed: number; last_error?: string }> };
}
export interface BackupStatus { dir: string; count: number; bytes: number; last: string | null; last_daily: string | null; error?: string }

export const api = {
  health: () => req<{ ok: boolean; version: string; read_only: boolean; moved_to?: string | null; language: string; theme?: string; accent?: string }>("GET", "/health"),
  stats: () => req<Stats>("GET", "/stats"),
  search: (q: string, f: Record<string, unknown> = {}) =>
    req<SearchPage<Hit>>("GET", "/search", undefined, { q, ...f }),
  /** With a scope: assets, passages of documents, or both. */
  searchIn: (scope: SearchScope, q: string, f: Record<string, unknown> = {}) =>
    req<SearchPage>("GET", "/search", undefined, { ...f, q, scope }),
  excerpt: (chunk: string, around = 1) => req<Excerpt>("GET", `/chunks/${encodeURIComponent(chunk)}`, undefined, { around }),
  indexStatus: () => req<IndexStatus>("GET", "/index/status"),
  reindex: (scope: "missing" | "all", workId?: number) => req<JobView>("POST", "/index/rebuild", { scope, work_id: workId }),
  documents: (workId: number) => req<{ documents: DocumentView[] }>("GET", `/entity/${workId}/documents`),
  attachDocuments: async (workId: number, files: File[], role: AttachRole) => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f, f.name));
    fd.append("role", role);
    const r = await fetch(apiUrl(`/entity/${workId}/documents`), { method: "POST", headers: { Authorization: authHeader() }, body: fd });
    const data = await r.json().catch(() => null);
    if (!r.ok) throw new ApiError(r.status, (data as { detail?: unknown } | null)?.detail ?? data);
    changed();
    return data as { documents: DocumentView[]; attached: string[]; job: JobView };
  },
  detachDocument: (workId: number, link: string) => req<{ documents: DocumentView[] }>("DELETE", `/entity/${workId}/documents/${link}`),
  documentFile: async (workId: number, link: string) => {
    const r = await fetch(apiUrl(`/entity/${workId}/documents/${link}/file`), { headers: { Authorization: authHeader() } });
    if (!r.ok) throw new ApiError(r.status, null);
    return r.blob();
  },
  /** `touch` false: a preview, which does not count as having looked at the item. */
  entity: (id: number, touch = true) => req<Card>("GET", `/entity/${id}`, undefined, touch ? {} : { touch: false }),
  neighbors: (id: number, hops = 1, offset = 0) => req<GraphView>("GET", `/entity/${id}/neighbors`, undefined, { hops, offset }),
  related: (id: number) => req<{ related: any[] }>("GET", `/entity/${id}/related`),
  topicAssets: (id: number, scope: TopicScope | "auto", year: number | null, role?: string, column?: string, offset = 0) =>
    req<TopicPage>("GET", `/topic/${id}/assets`, undefined, { scope, year: year ?? undefined, role, column, offset: offset || undefined }),
  topicOverview: (id: number, scope: TopicScope | "auto", year: number | null) =>
    req<TopicOverview>("GET", `/topic/${id}/overview`, undefined, { scope, year: year ?? undefined }),
  topicPapers: (id: number, having: number[], scope: TopicScope, year: number | null) =>
    req<{ papers: { id: number; name: string; year: number | null; roles: Record<string, string[]> }[]; total: number }>(
      "GET", `/topic/${id}/papers?${having.map((h) => `having=${h}`).join("&")}`, undefined, { scope, year: year ?? undefined }),
  entityEdges: (id: number, type: string, offset: number, limit = 100) =>
    req<{ edges: EdgeView[]; total: number }>("GET", `/entity/${id}/edges`, undefined, { type, offset, limit }),
  topicMap: (includeCandidates = false) => req<TopicMap>("GET", "/topic-map", undefined, { include_candidates: includeCandidates }),
  createTopic: (b: { name: string; definition?: string; examples?: string[]; counter_examples?: string[]; parent?: string }) =>
    req<{ topic_id: number; job_id: number | null }>("POST", "/topic", b),
  review: (kind?: string, first?: number, offset = 0) => req<{ items: ReviewItem[]; total: number; agent?: AgentSummary }>("GET", "/review", undefined, { kind, first, offset, limit: 50 }),
  applyAgent: (minConfidence = 0.8) => req<{ applied: number; by_action: Record<string, number> }>("POST", "/review/agent/apply", { min_confidence: minConfidence }),
  resolve: (id: number, action: string, note?: string, data?: AnswerData) => req<Answered>("POST", `/review/${id}`, { action, note, data }),
  concepts: () => req<ConceptOverview>("GET", "/concepts"),
  /** Look for shared ideas or relations on this computer. `ask` lets the chosen model name or judge what waits, which costs money. */
  discover: (kind: "concepts" | "relations", how: { full?: boolean; ask?: boolean; items?: number[] } = {}) => req<JobView>("POST", "/discovery", { kind, ...how }),
  /** A search on this computer; nothing is sent anywhere. */
  rediscover: (b: { query?: string; topic?: string; within?: boolean; works?: string[]; limit?: number }) => req<RereadPlan>("POST", "/rediscover", b),
  reread: (b: { plan: RereadPlan; chunks: string[]; model: string; max_papers: number; max_chunks: number; max_calls: number; again?: string; resend?: boolean }) =>
    req<{ jobs: JobView[]; already: { run_id: string; work_key: string; title: string; status: string }[]; left_out: { work_key: string; title: string; passages: string[] }[] }>("POST", "/reread", b),
  rereads: () => req<{ jobs: JobView[] }>("GET", "/reread"),
  decide: (op: string, payload: Record<string, unknown>) => req<{ id: number; rebuild_job: number | null }>("POST", "/decision", { op, payload }),
  decisions: (limit = 50, offset = 0) => req<{ decisions: Decision[]; names: Record<string, Named>; total: number }>("GET", "/decisions", undefined, { limit, offset }),
  revoke: (id: number) => req<{ revoked: number; changed: boolean; rebuild_job: number | null }>("DELETE", `/decision/${id}`),
  ingest: (text: string, filename: string) => req<any>("POST", "/ingest", { text, filename }),
  ingestFile: async (file: File, pdf?: File, repair = false) => {
    const form = new FormData();
    form.append("file", file, file.name);
    if (pdf) form.append("pdf", pdf, pdf.name);
    form.append("repair", String(repair));
    const res = await fetch(new URL(BASE + "/ingest", window.location.origin), {
      method: "POST", headers: { Authorization: `Bearer ${token()}` }, body: form,
    });
    const data = (res.headers.get("content-type") ?? "").includes("json") ? await res.json() : await res.text();
    if (!res.ok) throw new ApiError(res.status, (data as { detail?: unknown })?.detail ?? data);
    changed();
    return data;
  },
  inboxFailed: () => req<{ files: FailedFile[] }>("GET", "/inbox/failed"),
  importActive: () => req<{ active: ImportProgress | null }>("GET", "/import/active"),
  importRepair: (batch: string) => req<ImportProgress>("POST", `/import/${batch}/repair`),
  importCancel: (batch: string) => req<ImportProgress>("POST", `/import/${batch}/cancel`),
  importResume: (batch: string) => req<ImportProgress>("POST", `/import/${batch}/resume`),
  importDismiss: (batch: string) => req<{ dismissed: boolean }>("DELETE", `/import/${batch}`),
  inboxRetry: (name: string, repair: boolean) => req<any>("POST", `/inbox/failed/${encodeURIComponent(name)}`, { repair }),
  recall: (text: string) => req<RecallPlan>("POST", "/recall", { text }),
  cardsDue: () => req<{ cards: DueCard[] }>("GET", "/cards/due"),
  grade: (id: string, rating: number) => req<{ interval_days: number; due: string }>("POST", `/cards/${id}/grade`, { rating }),
  suspendCard: (id: string, entity = false) => req<{ suspended: boolean; cards: number }>("POST", `/cards/${id}/suspend`, { suspended: true, entity }),
  dismissReview: (kind: string, topic?: string) => req<{ dismissed: number }>("POST", "/review/dismiss", { kind, topic }),
  digest: () => req<Digest>("GET", "/digest"),
  digestAck: () => req<{ ack_at: string }>("POST", "/digest/ack"),
  settings: () => req<Record<string, any>>("GET", "/settings"),
  patchSettings: (b: Record<string, unknown>) => req<Record<string, any>>("PATCH", "/settings", b),
  testAnthropic: () => req<AnthropicCheck>("POST", "/settings/anthropic/test"),
  readStatus: () => req<ReaderStatus>("GET", "/read/status"),
  readPapers: async (files: File[], how: { mode: ReadMode; manifest: ReadManifest; request_id: string }) => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f, f.name));
    fd.append("mode", how.mode);
    fd.append("request_id", how.request_id);
    fd.append("manifest", JSON.stringify(how.manifest));
    const r = await fetch(apiUrl("/read"), { method: "POST", headers: { Authorization: authHeader() }, body: fd });
    if (!r.ok) throw new ApiError(r.status, ((await r.json().catch(() => null)) as { detail?: unknown } | null)?.detail ?? r.statusText);
    return (await r.json()) as { jobs: JobView[]; skipped: string[] };
  },
  readForce: (jobId: number) => req<JobView>("POST", `/read/${jobId}/force`),
  readRetry: (jobId: number, only?: "open" | "deep") => req<JobView>("POST", `/read/${jobId}/retry`, { only: only ?? null }),
  readDismiss: (jobId: number) => req<{ ok: boolean }>("POST", `/read/${jobId}/dismiss`),
  readJobs: () => req<{ jobs: JobView[] }>("GET", "/read/jobs"),
  readRun: (runId: string) => req<ReadRunDetails>("GET", `/read/runs/${runId}`),
  readPrompt: (name: string, lang: string) => req<string>("GET", `/read/prompts/${name}`, undefined, { lang }),
  cancelJob: (id: number) => req<JobView>("POST", `/jobs/${id}/cancel`),
  setSecret: (name: string, value: string | null) => req<{ name: string; source: "env" | "keyring" | null }>("POST", "/settings/secret", { name, value }),
  vocab: (includeCandidates = true, mark = false) => req<string>("GET", "/vocab", undefined, { include_candidates: includeCandidates, mark }),
  rxfInstructions: (lang: string, version: number) => req<string>("GET", "/rxf/instructions", undefined, { lang, version }),
  system: () => req<SystemInfo>("GET", "/system"),
  openFolder: (target: "data" | "inbox" | "logs" | "models" | "backups") => req<{ opened: string }>("POST", `/system/open/${target}`),
  backupNow: () => req<BackupStatus & { path: string | null }>("POST", "/system/backup"),
  restart: () => req<{ restarting: boolean }>("POST", "/system/restart"),
  connectClaude: () => req<{ written: string[]; entry: Record<string, unknown> }>("POST", "/system/claude-desktop"),
  moveDataDir: (path: string | null, copy = true) =>
    req<{ data_dir: string; copied: boolean; restart_required: boolean; claude_config_updated?: string[] }>("POST", "/system/data-dir", { path, copy }),
  runJob: (kind: string, payload: Record<string, unknown> = {}) => req<JobView>("POST", "/jobs", { kind, payload }),
  resetSynthesisThreshold: () => req<{ threshold: number }>("DELETE", "/synthesis/threshold"),
  job: (id: number) => req<JobView>("GET", `/jobs/${id}`),
  activeJobs: () => req<{ jobs: JobView[]; last_failed: JobView | null }>("GET", "/jobs", undefined, { active: true }),
};

// SPDX-License-Identifier: Apache-2.0
// The review questions that need more than one word to answer: what several assets have in common, how
// findings of two papers relate, and what reading a passage again brought up. Each form collects the
// `data` that goes with the answer; nothing here changes the library before a button is pressed.
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { api, errorText, type AnswerData, type ConceptFields, type ConceptQuestion, type ConceptSides, type EdgeView, type EvidenceStatus, type FiledAs,
  type RelationBasis, type RelationQuestion, type RelationRef, type RelationSides, type RereadFinding, type RereadQuestion, type RereadSides, type ReviewItem } from "../api";
import { href } from "../router";
import { TypeBadge, entityHref } from "./common";
import { Context, openDocument, where } from "./SourceExcerpt";
import { showToast } from "./Toast";

type Form = { item: ReviewItem; data: AnswerData; set: (d: AnswerData) => void };
export const UNDIRECTED = ["complements", "shares_assumption", "alternative_to"];
export const RELATIONS = ["solves", "validates", "complements", "shares_assumption", "violates_assumption", "alternative_to", "generalizes", "inspired_by",
  "requires", "explains"];
const CONCEPT_LISTS = ["include", "exclude", "examples", "counter_examples"] as const;
const FILED: FiledAs[] = ["claim", "observation", "issue", "idea", "dataset", "method"];
const lines = (s: string) => s.split("\n").map((x) => x.trim()).filter(Boolean);

/** The kinds a button means something else for than its usual word. */
export function actionKey(kind: string, action: string, mode?: string): string {
  if (kind === "concept" && action !== "skip") return `concept.action.${mode === "members" ? `members_${action}` : action}`;
  if (kind === "relation" && action !== "skip") return `relation.action.${action}`;
  if (kind === "reread" && action !== "skip") return `reread.action.${action}`;
  return `review.action.${action}`;
}

/** What a question starts from: the suggested members, the suggested relation, the model's words. */
export function startOf(item: ReviewItem): AnswerData {
  if (item.kind === "concept") {
    const p = item.payload as unknown as ConceptQuestion;
    const c = item.context as unknown as ConceptSides;
    const o = p.proposal;
    const there = p.members.filter((m) => c.members[m.key]);
    return { members: there.filter((m) => !m.weak).map((m) => m.key),
      ...(p.mode === "group" ? { name: o?.name ?? "", definition: o?.definition ?? "", include: o?.include ?? [], exclude: o?.exclude ?? [],
        examples: o?.examples ?? [], counter_examples: o?.counter_examples ?? [], into: p.suggestion === "merge" ? p.near?.[0]?.key ?? "" : "" } : {}) };
  }
  if (item.kind === "relation") {
    const p = item.payload as unknown as RelationQuestion;
    const j = p.judgement?.holds === "yes" ? p.judgement : undefined;
    const type = j?.type ?? p.type;
    return { type, rationale: j?.rationale ?? "", conditions: j?.conditions ?? "", counterevidence: j?.counterevidence ?? "",
      status_of_evidence: j?.status_of_evidence ?? p.status_of_evidence, dependency: j && j.dependency !== "not_applicable" ? j.dependency : undefined };
  }
  return {};
}

/** Only what the server takes, and nothing the user left empty. */
export function answerOf(item: ReviewItem, action: string, d: AnswerData): AnswerData | undefined {
  if (action === "skip" || action === "reject") return undefined;
  if (item.kind === "concept") {
    const mode = (item.payload as unknown as ConceptQuestion).mode;
    if (mode === "members") return { members: d.members };
    return action === "merge" ? { members: d.members, into: d.into } : { members: d.members, name: d.name, definition: d.definition,
      ...Object.fromEntries(CONCEPT_LISTS.map((k) => [k, d[k] ?? []])) };
  }
  if (item.kind === "relation") return { ...d, dependency: d.type === "requires" ? d.dependency : undefined };
  if (item.kind === "reread") return { ...(d.text?.trim() ? { text: d.text.trim() } : {}), ...(d.as ? { as: d.as } : {}) };
  return undefined;
}

/** Whether the answer can be given as the form stands. */
export function canAnswer(item: ReviewItem, action: string, d: AnswerData): boolean {
  if (item.kind !== "concept" || action === "skip" || action === "reject") return true;
  if (!d.members?.length) return false;
  if ((item.payload as unknown as ConceptQuestion).mode === "members") return true;
  return action === "merge" ? !!d.into : !!d.name?.trim();
}

function Papers({ papers }: { papers: { id: number; title: string; year: number | null }[] }) {
  if (!papers.length) return null;
  return <span className="small muted">{papers.map((p, i) => (
    <span key={p.id}>{i > 0 && " · "}<a href={href(`entity/${p.id}`)}>{p.title}</a>{p.year ? ` (${p.year})` : ""}</span>))}</span>;
}

/** The words of one side, as they stand in the library, with the way to read on. */
export function Quotes({ refs, works }: { refs: RelationRef[]; works?: Record<string, { id: number; title?: string; name?: string }> }) {
  const { t } = useTranslation();
  return (
    <ul className="plain quotes">
      {refs.map((r, i) => {
        const w = r.work ? works?.[r.work] : undefined;
        return (
          <li key={i} className="small">
            {r.field && <span className="lbl">{t(`field.${r.field}`, { defaultValue: r.field })}</span>}
            <blockquote>{r.text}</blockquote>
            <span className="tags">
              {r.locator?.evidence && <span className="evidence">{r.locator.evidence}</span>}
              {w && <a className="muted" href={href(`entity/${w.id}`)}>{w.title ?? w.name}</a>}
            </span>
            {r.chunk_key && !r.chunk_key.startsWith("concept:") && <Context v={{ chunk_key: r.chunk_key, terms: [] }} />}
          </li>
        );
      })}
    </ul>
  );
}

/** Name, definition and the rules of a concept; the lists have one entry per line. */
export function ConceptWords({ d, set, named = true, axis }: { d: ConceptFields & { name?: string }; set: (d: ConceptFields & { name?: string }) => void; named?: boolean; axis: string }) {
  const { t } = useTranslation();
  // typed as text: splitting on every key would eat the empty line one is about to fill
  const [raw, setRaw] = useState<Partial<Record<(typeof CONCEPT_LISTS)[number], string>>>({});
  return (
    <div className="stack-sm form">
      {named && <label>{t("concept.name")}<input value={d.name ?? ""} maxLength={200} onChange={(e) => set({ ...d, name: e.target.value })} placeholder={t(`concept.name_hint.${axis}`)} /></label>}
      <label>{t("attr.definition")}<textarea rows={2} value={d.definition ?? ""} onChange={(e) => set({ ...d, definition: e.target.value })} /></label>
      <details className="disclosure inline">
        <summary>{t("concept.rules")}</summary>
        <div className="grid-2">
          {CONCEPT_LISTS.map((k) => (
            <label key={k}>{t(`concept.${k}`)}
              <textarea rows={3} value={raw[k] ?? (d[k] ?? []).join("\n")} onChange={(e) => { setRaw({ ...raw, [k]: e.target.value }); set({ ...d, [k]: lines(e.target.value) }); }} /></label>
          ))}
        </div>
      </details>
    </div>
  );
}

/** Several assets with one idea, question or principle behind them, or new members of a known one. */
export function ConceptForm({ item, data, set }: Form) {
  const { t } = useTranslation();
  const p = item.payload as unknown as ConceptQuestion;
  const c = item.context as unknown as ConceptSides;
  const picked = new Set(data.members ?? []);
  const toggle = (k: string) => { const s = new Set(picked); if (!s.delete(k)) s.add(k); set({ ...data, members: p.members.map((m) => m.key).filter((x) => s.has(x)) }); };
  const near = p.near ?? [];
  const others = c.concepts.filter((x) => !near.some((n) => n.key === x.key));
  return (
    <div className="stack-sm">
      {p.mode === "members" && c.concept && (
        <div className="side">
          <div className="name"><a href={href(`entity/${c.concept.id}`)}>{c.concept.name}</a></div>
          {c.concept.definition && <p className="small">{c.concept.definition}</p>}
          <Rules c={c.concept} />
        </div>
      )}
      {p.mode === "group" && !!p.words?.length && <p className="small"><span className="muted">{t("concept.words")}:</span> {p.words.join(" · ")}</p>}
      <fieldset className="members">
        <legend>{t("concept.who")}</legend>
        {p.members.map((m) => {
          const e = c.members[m.key];
          return (
            <label key={m.key} className={picked.has(m.key) ? "on" : ""}>
              <input type="checkbox" checked={picked.has(m.key) && !!e} disabled={!e} onChange={() => toggle(m.key)} />
              <span>
                <TypeBadge type={m.type} /> {e ? <a href={entityHref(e)}>{e.name}</a> : <s>{m.name}</s>}
                {m.weak && <span className="pill">{t("concept.weak")}</span>}
                {m.why && m.why !== e?.name && <span className="small muted why">{m.why}</span>}
                {e && <Papers papers={e.papers} />}
              </span>
            </label>
          );
        })}
      </fieldset>
      {!!p.more && <p className="hint">{t("concept.more", { n: p.more })}</p>}
      {p.mode === "group" && (
        <>
          {p.proposal && <p className="hint">{t("concept.proposed", { model: p.proposal.model })}</p>}
          <ConceptWords key={item.id} d={data} set={(d) => set({ ...data, ...d })} axis={p.axis} />
          {(near.length > 0 || others.length > 0) && (
            <label className="form">{t("concept.or_merge")}
              <select value={data.into ?? ""} onChange={(e) => set({ ...data, into: e.target.value })}>
                <option value="">{t("concept.choose")}</option>
                {near.length > 0 && <optgroup label={t("concept.near")}>{near.map((x) => <option key={x.key} value={x.key}>{x.name}</option>)}</optgroup>}
                {others.length > 0 && <optgroup label={t("concept.others")}>{others.map((x) => <option key={x.key} value={x.key}>{x.name}</option>)}</optgroup>}
              </select></label>
          )}
        </>
      )}
      <p className="hint">{t(p.mode === "group" ? "concept.effect_group" : "concept.effect_members")}</p>
    </div>
  );
}

export function Rules({ c }: { c: ConceptFields }) {
  const { t } = useTranslation();
  const has = CONCEPT_LISTS.filter((k) => c[k]?.length);
  if (!has.length) return null;
  return <dl className="attrs">{has.map((k) => <div key={k}><dt>{t(`concept.${k}`)}</dt><dd>{(c[k] ?? []).join("; ")}</dd></div>)}</dl>;
}

/** How far the evidence for a relation goes. "Could be tested with" never reads like "was shown". */
export function EvidencePill({ s }: { s?: EvidenceStatus | null }) {
  const { t } = useTranslation();
  if (!s) return null;
  return <span className={`pill ${s === "shown" ? "ok" : s === "potential" ? "" : "warn"}`} title={t(`relation.status_hint.${s}`)}>{t(`relation.status.${s}`)}</span>;
}

export function RelationForm({ item, data, set, canAsk, onAsked }: Form & { canAsk: boolean; onAsked: () => void }) {
  const { t } = useTranslation();
  const [asking, setAsking] = useState(false);
  const p = item.payload as unknown as RelationQuestion;
  const c = item.context as unknown as RelationSides;
  const type = data.type ?? p.type;
  const ways = p.options.filter((o) => o.type === type);
  // as the server decides it: as suggested when that is possible, turned round when asked or when it is the only way
  const turned = !ways.some((o) => o.src === p.src) || !!data.reverse;
  const name = (k: "src" | "dst") => c[k]?.name ?? (k === "src" ? p.src_name : p.dst_name);
  const types = [...new Set(p.options.map((o) => o.type))];
  const j = p.judgement;
  async function ask() {
    if (!window.confirm(t("relation.ask_confirm"))) return;
    setAsking(true);
    try {
      let job = await api.discover("relations", { ask: true, items: [item.id] });
      while (job.status === "queued" || job.status === "running") {
        await new Promise((r) => window.setTimeout(r, 1000));
        job = await api.job(job.id);
      }
      const out = job.result ?? {};
      if (job.error || out.skipped || out.stopped || out.failed) showToast(job.error?.split("\n")[0] ?? out.skipped ?? out.stopped ?? t("relation.no_judgement"));
      onAsked();
    } catch (e) {
      showToast(errorText(e, t));
    } finally {
      setAsking(false);
    }
  }
  return (
    <div className="stack-sm">
      <div className="sides">
        {(["src", "dst"] as const).map((k) => (
          <div className="side" key={k}>
            <div className="name">{c[k] && <TypeBadge type={c[k].type} />} {c[k] ? <a href={entityHref(c[k])}>{name(k)}</a> : name(k)}</div>
            {c[k] && <Papers papers={c[k].papers} />}
            <Quotes refs={k === "src" ? p.source_refs : p.target_refs} works={c.works} />
          </div>
        ))}
      </div>
      <p className="small"><span className="muted">{t("relation.why_asked")}:</span> {t(`relation.rule.${p.rule}`, { defaultValue: p.rule })}
        {p.more_evidence && <> · {t("relation.more_evidence")}</>}</p>
      {j && (
        <div className="agent-note">
          <strong>{t(`relation.holds.${j.holds}`, { model: j.model, type: t(`edge.${j.type}`) })}</strong>
          <span className="muted small"> · {Math.round(j.confidence * 100)}%</span>
          <p className="small">{j.rationale}</p>
          {j.counterevidence && <p className="small"><span className="muted">{t("relation.counterevidence")}:</span> {j.counterevidence}</p>}
        </div>
      )}
      {!j && canAsk && <div><button type="button" className="ghost small" disabled={asking} onClick={ask}>{t(asking ? "review.agent.running" : "relation.ask")}</button></div>}
      <div className="stack-sm form">
        <div className="row wrap">
          <label>{t("relation.type")}
            <select value={type} onChange={(e) => set({ ...data, type: e.target.value, reverse: undefined })}>
              {types.map((x) => <option key={x} value={x}>{t(`edge.${x}`)}</option>)}
            </select></label>
          <label>{t("relation.evidence")}
            <select value={data.status_of_evidence ?? ""} onChange={(e) => set({ ...data, status_of_evidence: e.target.value as EvidenceStatus })}>
              {(["shown", "potential", "tentative"] as const).map((x) => <option key={x} value={x}>{t(`relation.status.${x}`)}</option>)}
            </select></label>
          {type === "requires" && (
            <label>{t("relation.dependency")}
              <select value={data.dependency ?? ""} onChange={(e) => set({ ...data, dependency: (e.target.value || undefined) as AnswerData["dependency"] })}>
                <option value="">{t("relation.dependency_open")}</option>
                <option value="hard">{t("relation.hard")}</option><option value="usual">{t("relation.usual")}</option>
              </select></label>
          )}
        </div>
        <p className="reads-as"><b>{name(turned ? "dst" : "src")}</b> <span>{t(`edge.${type}`)} {UNDIRECTED.includes(type) ? "↔" : "→"}</span> <b>{name(turned ? "src" : "dst")}</b>{" "}
          {ways.length > 1 && <button type="button" className="link small" onClick={() => set({ ...data, reverse: !turned })}>{t("relation.turn")}</button>}</p>
        <p className="hint">{t(`relation.status_hint.${data.status_of_evidence ?? p.status_of_evidence}`)}</p>
        <label>{t("relation.rationale")}<textarea rows={2} value={data.rationale ?? ""} onChange={(e) => set({ ...data, rationale: e.target.value })} placeholder={t(`relation.needs.${type}`)} /></label>
        <div className="grid-2">
          <label>{t("relation.conditions")}<textarea rows={2} value={data.conditions ?? ""} onChange={(e) => set({ ...data, conditions: e.target.value })} /></label>
          <label>{t("relation.counterevidence")}<textarea rows={2} value={data.counterevidence ?? ""} onChange={(e) => set({ ...data, counterevidence: e.target.value })} /></label>
        </div>
      </div>
      <p className="hint">{t("relation.effect")}</p>
    </div>
  );
}

/** A finding next to the entry it was compared with. The quotation is what the file says, checked word for word. */
export function FindingBody({ f, known, file }: { f: RereadFinding; known?: RereadSides["known"]; file?: { work: number; link_key: string; name: string; mime: string | null } | null }) {
  const { t } = useTranslation();
  const [msg, setMsg] = useState<string | null>(null);
  return (
    <div className="stack-sm">
      <div className="tags">
        <span className={`pill ${f.verdict === "contrary" ? "warn" : f.verdict === "unverified" ? "warn" : ""}`} style={{ marginLeft: 0 }}>{t(`reread.verdict.${f.verdict}`)}</span>
        <span className="small muted">{t(`reread.kind.${f.kind}`)}</span>
        {f.reasons.map((r) => <span key={r} className="pill warn">{t(`reread.reason.${r}`, { defaultValue: r })}</span>)}
      </div>
      <div className={f.known ? "sides" : ""}>
        <div className="side">
          <div className="lbl">{t("reread.found")}</div>
          <p>{f.text}</p>
          {f.conditions && <p className="small"><span className="muted">{t("review.limits")}:</span> {f.conditions}</p>}
          <blockquote className="doubt">{f.quote}</blockquote>
          <span className="small muted">{[file?.name, f.passage ? where(f.passage.locator, t) : null, f.place].filter(Boolean).join(" · ")}</span>
          {f.passage && <Context v={{ chunk_key: f.passage.chunk_key, terms: [] }} />}
          {file && <button type="button" className="link small" style={{ alignSelf: "flex-start", paddingLeft: 0 }} onClick={() => openDocument(file.work, file.link_key, file.name, file.mime, f.passage?.locator.pages?.[0]).catch(() => setMsg(t("source.no_original")))}>{t("source.original")}</button>}
          {msg && <span className="small muted">{msg}</span>}
        </div>
        {f.known && (
          <div className="side">
            <div className="lbl">{t("reread.known")}</div>
            <p>{known ? <a href={entityHref(known)}>{f.known.statement ?? known.name}</a> : f.known.statement}</p>
            {f.known.stance === "contradicts" && <span className="pill warn" style={{ marginLeft: 0, alignSelf: "flex-start" }}>{t("edge.contradicts")}</span>}
            {f.known.boundary && <p className="small"><span className="muted">{t("review.limits")}:</span> {f.known.boundary}</p>}
            {f.known.evidence && <span className="evidence small">{f.known.evidence}</span>}
          </div>
        )}
      </div>
      {f.why && <p className="small"><span className="muted">{t("reread.why")}:</span> {f.why}</p>}
    </div>
  );
}

export function RereadForm({ item, data, set }: Form) {
  const { t } = useTranslation();
  const p = item.payload as unknown as RereadQuestion;
  const c = item.context as unknown as RereadSides;
  const f = p.finding;
  const onClaim = f.known?.kind === "claim_statement";
  const usual: FiledAs = onClaim && (f.verdict === "condition" || f.verdict === "contrary") ? "claim_of" : (f.kind as FiledAs);
  const can = [...(onClaim ? ["claim_of" as const] : []), ...FILED.filter((k) => k !== "dataset" && k !== "method" || (k === "dataset" ? !!(f.accession || f.name) : !!f.name))];
  return (
    <div className="stack-sm">
      <p className="small">{c.work ? <a href={href(`entity/${c.work.id}`)}>{c.work.name}</a> : p.work_name}
        <span className="muted"> · {t("reread.asked")}: {p.query} · {p.model}</span></p>
      <FindingBody f={f} known={c.known} file={c.file && c.work ? { work: c.work.id, ...c.file } : null} />
      <div className="stack-sm form">
        <label>{t("reread.file_as")}
          <select value={data.as ?? usual} onChange={(e) => set({ ...data, as: e.target.value === usual ? undefined : e.target.value as FiledAs })}>
            {can.map((k) => <option key={k} value={k}>{t(`reread.filed.${k}`)}</option>)}
          </select></label>
        <label>{t("reread.own_words")}<textarea rows={2} value={data.text ?? ""} onChange={(e) => set({ ...data, text: e.target.value })} placeholder={f.text} /></label>
      </div>
      <p className="hint">{t("reread.effect")}</p>
    </div>
  );
}

const RANK: EvidenceStatus[] = ["shown", "potential", "tentative"];
export const strongest = (bases: RelationBasis[]) => RANK.find((s) => bases.some((b) => b.status_of_evidence === s)) ?? null;

/** What a confirmed relation rests on: the words of both papers, its conditions, what speaks against it. */
export function Bases({ e }: { e: EdgeView }) {
  const { t } = useTranslation();
  const bases = e.attrs.bases ?? [];
  if (!bases.length) return null;
  return (
    <details className="bases small">
      <summary>{t("relation.bases", { n: bases.length })}</summary>
      {bases.map((b, i) => {
        const [here, there] = e.direction === "out" ? [b.source_refs, b.target_refs] : [b.target_refs, b.source_refs];
        return (
          <div key={i} className="basis stack-sm">
            <span className="tags"><EvidencePill s={b.status_of_evidence} />
              {b.dependency && <span className="pill">{t(`relation.${b.dependency}`)}</span>}
              <span className="muted">{t(`relation.by.${b.generated_by ?? "user"}`, { model: b.model ?? "" })}</span></span>
            {b.rationale && <p>{b.rationale}</p>}
            {b.conditions && <p><span className="muted">{t("relation.conditions")}:</span> {b.conditions}</p>}
            {b.counterevidence && <p><span className="muted">{t("relation.counterevidence")}:</span> {b.counterevidence}</p>}
            {here.length > 0 && <div><span className="lbl">{t("relation.here")}</span><Quotes refs={here} works={e.papers} /></div>}
            {there.length > 0 && <div><span className="lbl">{e.other.name}</span><Quotes refs={there} works={e.papers} /></div>}
          </div>
        );
      })}
    </details>
  );
}

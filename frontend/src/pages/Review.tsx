// SPDX-License-Identifier: Apache-2.0
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, errorText, type AgentVerdict, type AnswerData, type Answered, type ClaimStatement, type ConceptQuestion, type OpenPoint, type RereadQuestion, type ReviewItem } from "../api";
import { ConceptForm, RelationForm, RereadForm, actionKey, answerOf, canAnswer, startOf } from "../components/DiscoveryReview";
import { Note, Places, reasonText } from "../components/ReadingComparison";
import { EmptyState, Loading, TypeBadge } from "../components/common";
import { CheckIcon } from "../components/icons";
import { useJob, useKeys, useLoad, useBusy, useRefreshOnFocus, useUndo } from "../hooks";
import { href, go } from "../router";

const KINDS = ["", "merge", "topic_relation", "contradiction", "retro_tag", "synthesis", "suggestion", "evidence_review", "concept", "relation", "reread"];
const FORMS = ["concept", "relation", "reread"]; // answered with more than one word

/** What one paper behind a claim says: two claims are the same, or opposed, only in their scope. */
function Statement({ x }: { x: ClaimStatement }) {
  const { t } = useTranslation();
  return (
    <div className="statement small">
      <div>{x.year ? <strong>{x.year} </strong> : null}<a href={href(`entity/${x.work_id}`)}>{x.paper}</a></div>
      <div className="tags">
        {x.stance === "contradicts" && <span className="pill warn">{t("edge.contradicts")}</span>}
        {x.evidence && <span className="evidence">{x.evidence}</span>}
        {x.evidence_type && <span className="pill">{t(`evidence.${x.evidence_type}`)}{x.strength ? ` · ${t(`strength.${x.strength}`)}` : ""}</span>}
        {x.inferred && <span className="muted">{t("review.inferred")}</span>}
      </div>
      {x.boundary && <div><span className="muted">{t("review.limits")}:</span> {x.boundary}</div>}
    </div>
  );
}

function Side({ label, side }: { label: string; side?: ReviewItem["context"][string] }) {
  const { t } = useTranslation();
  if (!side) return null;
  return (
    <div className="side">
      <div className="lbl">{label}</div>
      <div className="name"><TypeBadge type={side.type} /> <a href={href(`${side.type === "topic" ? "topic" : "entity"}/${side.id}`)}>{side.name}</a></div>
      {side.definition && <p className="small muted">{side.definition}</p>}
      {side.statements?.map((x) => <Statement key={`${x.work_id}-${x.stance}`} x={x} />)}
      {side.aliases.length > 1 && <div className="small muted">{t("asset.aliases")}: {side.aliases.join(" · ")}</div>}
      {!side.statements && side.connections.length > 0 && (
        <ul>{side.connections.map((c, i) => (
          <li key={i}>{c.direction === "out" ? "→" : "←"} <span className="muted">{t(`edge.${c.type}`)}</span> {c.name}</li>))}</ul>
      )}
    </div>
  );
}

/** The topic agent's verdict on this item: a suggestion with its reason, never a decision. */
function AgentNote({ v, own }: { v: AgentVerdict; own?: boolean }) {
  const { t } = useTranslation();
  if (v.error) return <div className="agent-note muted small">{t("review.agent.no_answer", { error: v.error })}</div>;
  if (!v.action) return null;
  return (
    <div className="agent-note">
      <strong>{own ? t("review.agent.why") : t("review.agent.suggests", { action: t(`review.action.${v.action}`) })}</strong>
      <span className="muted small"> · {Math.round((v.confidence ?? 0) * 100)}%</span>
      {v.reason && <p className="small">{v.reason}</p>}
    </div>
  );
}

/** A point a reading left open: what each reading wrote, where, and what is doubtful about it. */
function Doubt({ item, note, setNote }: { item: ReviewItem; note: string; setNote: (v: string) => void }) {
  const { t } = useTranslation();
  const p = item.payload as unknown as OpenPoint;
  const c = item.context as unknown as { work: { id: number; name: string } | null; entities: { id: number; name: string; type: string }[] };
  return (
    <div className="stack-sm">
      {c.work && <div className="small"><a href={href(`entity/${c.work.id}`)}>{c.work.name}</a></div>}
      <div className="tags">{p.reasons.map((r) => <span key={r} className="pill warn">{reasonText(r, t)}</span>)}</div>
      <blockquote className="doubt">{p.statement}</blockquote>
      {p.basis && <p className="small"><span className="muted">{t("reading.basis")}:</span> {p.basis}</p>}
      <Places refs={p.source_refs} />
      {p.notes.length > 0 && <div className="sides">{p.notes.map((n) => <Note key={n.id} n={n} />)}</div>}
      {c.entities.length > 0 && (
        <p className="small"><span className="muted">{t("review.in_library")}:</span>{" "}
          {c.entities.map((e) => <span key={e.id}><TypeBadge type={e.type} /> <a href={href(`entity/${e.id}`)}>{e.name}</a> </span>)}</p>)}
      {item.actions.includes("observation") && (
        <textarea rows={2} value={note} onChange={(e) => setNote(e.target.value)} placeholder={t("review.evidence_note")} aria-label={t("review.evidence_note")} />)}
      <p className="hint">{t(item.actions.includes("observation") ? "review.evidence_effect_new" : "review.evidence_effect_known")}</p>
    </div>
  );
}

const modeOf = (it: ReviewItem) => (it.kind === "concept" ? (it.payload as unknown as ConceptQuestion).mode : undefined);

/** What to call an item in the list. */
function useLabel() {
  const { t } = useTranslation();
  return (it: ReviewItem): string => {
    const p = it.payload;
    if (it.kind === "suggestion") {
      const more = p.value ?? p.other_name;
      return `${t(`review.suggestion_short.${p.what}`)} · ${p.topic_name}${more ? `: ${more}` : ""}`;
    }
    if (it.kind === "concept") {
      const c = p as unknown as ConceptQuestion;
      return c.mode === "members" ? `${c.concept_name} + ${c.members.length}` : c.proposal?.name ?? `${t(`concept.axis.${c.axis}`)}: ${(c.words ?? []).join(" ") || c.members[0]?.name}`;
    }
    const short = (x: unknown) => { const w = String(x ?? ""); return w.length > 44 ? `${w.slice(0, 42).trimEnd()}…` : w; };
    if (it.kind === "relation") return `${short(p.src_name)} – ${t(`edge.${p.type}`)} – ${short(p.dst_name)}`;
    if (it.kind === "reread") return `${t(`reread.verdict.${(p as unknown as RereadQuestion).finding.verdict}`)}: ${(p as unknown as RereadQuestion).finding.text}`;
    return p.a_name ?? p.name ?? p.new_text ?? p.statement ?? "";
  };
}

function question(it: ReviewItem, t: (k: string, o?: Record<string, unknown>) => string): string {
  const p = it.payload;
  if (it.kind === "suggestion") return t(`review.suggestion.${p.what}`, { ...p });
  if (it.kind === "merge" && p.type === "claim") return t("review.question.same_claim");
  if (it.kind === "concept") return modeOf(it) === "members" ? t("concept.question_members", { name: p.concept_name }) : t(`concept.question.${p.axis}`);
  if (it.kind === "reread") return t(`reread.question_${(p as unknown as RereadQuestion).finding.verdict === "new" ? "new" : "known"}`);
  return t(`review.question.${it.kind}`, { ...p });
}

/** Batch, keyboard-only: j/k move, 1–5 pick an action, s skip. */
export default function ReviewPage({ query }: { query?: URLSearchParams }) {
  const { t } = useTranslation();
  const kind = query?.get("kind") ?? "";  // the filter lives in the URL: Back and reload keep it
  const setKind = (k: string) => go("review", { kind: k || undefined });
  const [cur, setCur] = useState(0);
  const [note, setNote] = useState("");
  const first = Number(query?.get("item")) || undefined;  // a link to one question
  const q = useLoad(() => api.review(kind || undefined, first), [kind, first]);
  useRefreshOnFocus(q.reload);
  const [, guard] = useBusy();
  const items = q.data?.items ?? [];
  const item = items[Math.min(cur, Math.max(0, items.length - 1))];

  useEffect(() => setNote(""), [item?.id]);  // what was typed belongs to the item it was typed for
  const [typed, setTyped] = useState<{ id: number; data: AnswerData } | null>(null);
  const data: AnswerData = !item || !FORMS.includes(item.kind) ? {} : typed?.id === item.id ? typed.data : startOf(item);
  const setData = (d: AnswerData) => item && setTyped({ id: item.id, data: d });
  const [last, setLast] = useState<{ it: ReviewItem; action: string; out: Answered; name: string } | null>(null);
  const { undoing, undo } = useUndo(q.reload);
  const label = useLabel();

  const [err, setErr] = useState<string | null>(null);
  const [agentMsg, setAgentMsg] = useState<string | null>(null);
  const agent = q.data?.agent;
  const [limit, setLimit] = useState<number | null>(null);  // null: the agent_review_limit setting
  const batch = limit ?? agent?.limit ?? 25;
  const agentRun = useJob("agent_review", (j) => {
    const r = j.result ?? {};
    setAgentMsg(j.status === "failed" ? (j.error ?? "") : r.skipped ? t("review.agent.skipped", { reason: r.skipped })
      : t("review.agent.done", { judged: r.judged ?? 0, remaining: r.remaining ?? 0 }) + (r.stopped ? ` (${r.stopped})` : ""));
    q.reload();
  }, { limit: batch });
  function pickLimit(v: string) {  // remembered as the setting so the CLI and the next visit use it too
    const n = Math.round(Number(v));
    if (!(n >= 1 && n <= 500)) return;
    setLimit(n);
    if (n !== agent?.limit) api.patchSettings({ agent_review_limit: n }).catch(() => undefined);
  }
  async function applyAgent() {
    const n = agent?.applicable ?? 0;
    if (!n || !window.confirm(t("review.agent.apply_confirm", { n, pct: Math.round((agent?.min_confidence ?? 0.8) * 100) }))) return;
    await guard(async () => {
      try {
        const r = await api.applyAgent(agent?.min_confidence ?? 0.8);
        setAgentMsg(t("review.agent.applied", { n: r.applied }));
      } catch (e) {
        setErr(errorText(e, t));
      }
      q.reload();
    });
  }
  async function act(action: string) {
    if (!item || !canAnswer(item, action, data)) return;
    await guard(async () => {
      try {
        const out = await api.resolve(item.id, action, note || undefined, answerOf(item, action, data));
        setErr(null);
        setNote("");
        setLast(out.decision_id || out.extraction_id ? { it: item, action, out, name: (item.kind === "concept" && action === "accept" && data.name) || label(item) } : null);
        setTyped(null);
      } catch (e) {
        setErr(errorText(e, t)); // what was typed stays
      }
      q.reload();
    });
  }
  async function takeBack() {
    if (!last) return;
    try {
      await undo(last.out, last.it.payload.work as string | undefined);
      setLast(null);
    } catch (e) {
      setErr(errorText(e, t));
    }
  }

  useKeys((e) => {
    if (e.key === "j") setCur((c) => Math.min(c + 1, items.length - 1));
    else if (e.key === "k") setCur((c) => Math.max(c - 1, 0));
    else if (e.key === "s") act("skip");
    else if (/^[1-9]$/.test(e.key) && item) {
      const a = item.actions[Number(e.key) - 1];
      if (a) act(a);
    }
  }, [items, item, note, data]);

  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h1>{t("review.title")}</h1>
          <p className="sub">{t("review.keys")} <a href={href("decisions")}>{t("decisions.title")} →</a></p>
        </div>
        <div className="row wrap">
          <select value={kind} onChange={(e) => { setKind(e.target.value); setCur(0); }}>
            {KINDS.map((k) => <option key={k} value={k}>{k ? t(`review.kind.${k}`) : t("review.all")}</option>)}
          </select>
          <span className="muted small">{t("review.total", { n: q.data?.total ?? 0 })}</span>
          {kind && (q.data?.total ?? 0) > 1 && (
            <button className="ghost small" onClick={async () => {
              if (!window.confirm(t("review.dismiss_confirm", { n: q.data?.total ?? 0 }))) return;
              await api.dismissReview(kind);
              q.reload();
            }}>{t("review.dismiss_all")}</button>
          )}
        </div>
      </div>
      {agent?.enabled && !FORMS.includes(kind) && ((agent.unjudged ?? 0) > 0 || (agent.applicable ?? 0) > 0 || agentRun.running) && (
        <div className="notice row wrap">
          <span className="grow small">{t("review.agent.hint")}</span>
          {((agent.unjudged ?? 0) > 0 || agentRun.running) && (
            <span className="row agent-run">
              <label className="small">{t("review.agent.batch")}
                <input type="number" min={1} max={500} value={batch} disabled={agentRun.running}
                  onChange={(e) => setLimit(Math.round(Number(e.target.value)) || batch)} onBlur={(e) => pickLimit(e.target.value)} /></label>
              <button onClick={agentRun.start} disabled={agentRun.running}>
                {agentRun.running ? t("review.agent.running") : t("review.agent.run", { n: agent.unjudged ?? 0 })}</button>
            </span>
          )}
          {(agent.applicable ?? 0) > 0 && (
            <button className="primary" onClick={applyAgent}>{t("review.agent.apply", { n: agent.applicable })}</button>
          )}
        </div>
      )}
      {agentMsg && <div className="notice ok small">{agentMsg}</div>}
      <Loading error={q.error} loading={q.loading && !q.data} skeleton="review" />
      {err && <div className="notice error">{err}</div>}
      {last && (
        <div className="notice ok small row wrap" role="status">
          <span className="grow">{t(actionKey(last.it.kind, last.action, modeOf(last.it)))}: {last.name.slice(0, 120)}</span>
          <button type="button" className="link" disabled={undoing} onClick={takeBack}>{t(undoing ? "review.undoing" : "decisions.undo")}</button>
        </div>
      )}
      {q.data && !items.length && <EmptyState icon={<CheckIcon />} title={t("review.empty")} hint={t("review.empty_hint")} />}
      {items.length > 0 && (
        <div className="review-layout">
          <ol className="queue">
            {items.map((it, i) => (
              <li key={it.id} className={it === item ? "current" : ""} onClick={() => setCur(i)} tabIndex={0}
                  aria-current={it === item} onKeyDown={(e) => { if (e.key === "Enter") setCur(i); }}>
                <span className="kind">{t(`review.kind.${it.kind}`)}{(it.payload.agent as AgentVerdict | undefined)?.action ? " · ✓" : ""}</span>
                <span>{label(it).slice(0, 130)}</span>
              </li>
            ))}
          </ol>
          {item && (
            <div className="panel">
              <span className="eyebrow">{t(`review.kind.${item.kind}`)}</span>
              <div className="question">{question(item, t)}</div>
              {item.kind === "concept" ? <ConceptForm key={item.id} item={item} data={data} set={setData} />
                : item.kind === "relation" ? <RelationForm key={item.id} item={item} data={data} set={setData} canAsk={!!agent?.enabled} onAsked={() => { setTyped(null); q.reload(); }} />
                : item.kind === "reread" ? <RereadForm key={item.id} item={item} data={data} set={setData} />
                : item.kind === "evidence_review" ? <Doubt item={item} note={note} setNote={setNote} /> : <div className="sides">
                <Side label={t(item.kind === "contradiction" ? "review.new_claim" : "review.side_a")} side={item.context.a ?? item.context.key ?? item.context.new_claim} />
                <Side label={t(item.kind === "contradiction" ? "review.known_claim" : "review.side_b")} side={item.context.b ?? item.context.claim ?? item.context.topic} />
              </div>}
              {item.kind === "contradiction" && !item.context.new_claim && (
                <p className="small"><span className="muted">{t("review.new_claim")}:</span> {item.payload.new_text}
                  {item.payload.evidence ? <> · <span className="evidence">{item.payload.evidence}</span></> : null}</p>
              )}
              {item.kind === "synthesis" && (
                <textarea rows={2} value={note} onChange={(e) => setNote(e.target.value)} placeholder={t("review.synthesis_note")} />
              )}
              {item.payload.agent && <AgentNote v={item.payload.agent as AgentVerdict} own={item.kind === "suggestion"} />}
              <div className="actions">
                {item.actions.map((a, i) => {
                  const suggested = (item.payload.agent as AgentVerdict | undefined)?.action;
                  const primary = suggested && suggested !== "skip" && item.actions.includes(suggested) ? a === suggested : i === 0;
                  return <button key={a} className={primary ? "primary" : ""} disabled={!canAnswer(item, a, data)} onClick={() => act(a)}><kbd>{i + 1}</kbd> {t(actionKey(item.kind, a, modeOf(item)))}</button>;
                })}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

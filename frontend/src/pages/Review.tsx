// SPDX-License-Identifier: Apache-2.0
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, ApiError, type AgentVerdict, type ClaimStatement, type OpenPoint, type ReviewItem } from "../api";
import { Note, Places, reasonText } from "../components/ReadingComparison";
import { EmptyState, Loading, TypeBadge } from "../components/common";
import { CheckIcon } from "../components/icons";
import { useJob, useKeys, useLoad, useBusy, useRefreshOnFocus } from "../hooks";
import { href, go } from "../router";

const KINDS = ["", "merge", "topic_relation", "contradiction", "retro_tag", "synthesis", "suggestion", "evidence_review"];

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

/** Batch, keyboard-only: j/k move, 1–5 pick an action, s skip. */
export default function ReviewPage({ query }: { query?: URLSearchParams }) {
  const { t } = useTranslation();
  const kind = query?.get("kind") ?? "";  // the filter lives in the URL: Back and reload keep it
  const setKind = (k: string) => go("review", { kind: k || undefined });
  const [cur, setCur] = useState(0);
  const [note, setNote] = useState("");
  const q = useLoad(() => api.review(kind || undefined), [kind]);
  useRefreshOnFocus(q.reload);
  const [, guard] = useBusy();
  const items = q.data?.items ?? [];
  const item = items[Math.min(cur, Math.max(0, items.length - 1))];

  useEffect(() => setNote(""), [item?.id]);  // what was typed belongs to the item it was typed for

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
        setErr(String((e as ApiError).detail ?? e));
      }
      q.reload();
    });
  }
  async function act(action: string) {
    if (!item) return;
    await guard(async () => {
      try {
        await api.resolve(item.id, action, note || undefined);
        setErr(null);
      } catch (e) {
        setErr(String((e as ApiError).detail ?? e));
      }
      setNote("");
      q.reload();
    });
  }

  useKeys((e) => {
    if (e.key === "j") setCur((c) => Math.min(c + 1, items.length - 1));
    else if (e.key === "k") setCur((c) => Math.max(c - 1, 0));
    else if (e.key === "s") act("skip");
    else if (/^[1-9]$/.test(e.key) && item) {
      const a = item.actions[Number(e.key) - 1];
      if (a) act(a);
    }
  }, [items, item, note]);

  const label = (it: ReviewItem) => (it.kind === "suggestion"
    ? `${t(`review.suggestion_short.${it.payload.what}`)} · ${it.payload.topic_name}${(it.payload.value ?? it.payload.other_name) ? `: ${it.payload.value ?? it.payload.other_name}` : ""}`
    : it.payload.a_name ?? it.payload.name ?? it.payload.new_text ?? it.payload.statement ?? "") as string;
  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h1>{t("review.title")}</h1>
          <p className="sub">{t("review.keys")} <a href={href("decisions")}>{t("decisions.title")} →</a></p>
        </div>
        <div className="row">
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
      {agent?.enabled && ((agent.unjudged ?? 0) > 0 || (agent.applicable ?? 0) > 0 || agentRun.running) && (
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
      {q.data && !items.length && <EmptyState icon={<CheckIcon />} title={t("review.empty")} hint={t("review.empty_hint")} />}
      {items.length > 0 && (
        <div className="review-layout">
          <ol className="queue">
            {items.map((it, i) => (
              <li key={it.id} className={it === item ? "current" : ""} onClick={() => setCur(i)} tabIndex={0}
                  aria-current={it === item} onKeyDown={(e) => { if (e.key === "Enter") setCur(i); }}>
                <span className="kind">{t(`review.kind.${it.kind}`)}{(it.payload.agent as AgentVerdict | undefined)?.action ? " · ✓" : ""}</span>
                <span>{label(it).slice(0, 80)}</span>
              </li>
            ))}
          </ol>
          {item && (
            <div className="panel">
              <span className="eyebrow">{t(`review.kind.${item.kind}`)}</span>
              <div className="question">{item.kind === "suggestion"
                ? String(t(`review.suggestion.${item.payload.what}`, { ...item.payload }))
                : String(t(`review.question.${item.kind === "merge" && item.payload.type === "claim" ? "same_claim" : item.kind}`, { ...item.payload }))}</div>
              {item.kind === "evidence_review" ? <Doubt item={item} note={note} setNote={setNote} /> : <div className="sides">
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
                  return <button key={a} className={primary ? "primary" : ""} onClick={() => act(a)}><kbd>{i + 1}</kbd> {t(`review.action.${a}`)}</button>;
                })}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

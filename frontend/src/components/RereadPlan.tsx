// SPDX-License-Identifier: Apache-2.0
// Reading again on demand: a question is first put to the library on this computer, which shows what is
// known and which passages of the originals may say more. Only what is ticked, with the entries of those
// papers, goes to the model, after a confirmation that names it and the number of requests. What comes
// back are questions in the review queue.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, ApiError, errorText, type JobView, type ReaderStatus, type RereadPassage, type RereadPlan as Plan, type RereadRound } from "../api";
import { fmtDate, fmtNum } from "../i18n";
import { href } from "../router";
import { FindingBody } from "./DiscoveryReview";
import { TypeBadge } from "./common";
import { Context, Marked, where } from "./SourceExcerpt";

type T = (k: string, o?: Record<string, unknown>) => string;
const live = (j: JobView) => j.status === "queued" || j.status === "running";
const MOST = { papers: 20, passages: 60, calls: 40 }; // of one round, whatever is ticked

function why(code: string | null | undefined, t: T, more: Record<string, unknown> = {}): string {
  return code ? t(`reread.error.${code}`, { ...more, defaultValue: t(`read.why.${code}`, { limit: "", ...more, defaultValue: code }) }) : "";
}

function save(plan: Plan) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(plan, null, 2)], { type: "application/json" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = `reread-plan-${plan.plan_hash.slice(0, 8)}.json`;
  a.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

function Coverage({ x }: { x: RereadPassage }) {
  const { t } = useTranslation();
  const c = x.current_coverage;
  if (c.state === "none") return <span className="small covered none">{t("reread.cover.none")}</span>;
  return (
    <details className="small covered">
      <summary>{t(`reread.cover.${c.state}`)}</summary>
      <ul className="plain">{c.entries.map((e) => <li key={e.path}>{e.text}{e.same_place && <span className="muted"> · {t("reread.same_place")}</span>}</li>)}</ul>
    </details>
  );
}

function Passage({ x, on, toggle }: { x: RereadPassage; on: boolean; toggle: () => void }) {
  const { t } = useTranslation();
  const [before, after] = x.clipped;
  return (
    <li className={on ? "on" : ""}>
      <label>
        <input type="checkbox" checked={on} onChange={toggle} />
        <span className="stack-xs">
          <span className="small muted">{[x.file, where(x.locator, t)].filter(Boolean).join(" · ")}</span>
          <span className="quoted">{before ? "… " : ""}<Marked text={x.snippet.trim()} terms={x.reason.terms} />{after ? " …" : ""}</span>
          <span className="tags small">
            <span className="muted">{t(`reread.by.${x.reason.by}`)}{x.reason.place ? ` (${x.reason.place})` : ""}</span>
            <span className="muted">{t("reread.tokens", { n: x.estimated_tokens })}</span>
          </span>
        </span>
      </label>
      <div className="under"><Coverage x={x} /><Context v={{ chunk_key: x.chunk_key, terms: x.reason.terms }} /></div>
    </li>
  );
}

function Known({ plan }: { plan: Plan }) {
  const { t } = useTranslation();
  return (
    <>
      <details className="disclosure inline">
        <summary>{t("reread.known_n", { n: plan.known.length })}</summary>
        {!plan.known.length && <p className="small muted">{t("reread.known_none")}</p>}
        <ul className="plain related">{plan.known.map((k) => (
          <li key={k.key}><TypeBadge type={k.type} /> <a href={href(`${k.type === "topic" ? "topic" : "entity"}/${k.entity_id}`)}>{k.name}</a>
            {k.sources[0] && <span className="muted small"> · {k.sources[0].title}{k.sources[0].year ? ` (${k.sources[0].year})` : ""}</span>}</li>))}</ul>
      </details>
      {plan.reports.length > 0 && (
        <details className="disclosure inline">
          <summary>{t("reread.reports_n", { n: plan.reports.length })}</summary>
          <p className="hint">{t("reread.reports_hint")}</p>
          <ul className="plain related">{plan.reports.map((r) => (
            <li key={r.chunk_key}><a href={href(`entity/${r.work_id}`)}>{r.title}</a> <span className="muted small">{[r.file, where(r.locator, t)].filter(Boolean).join(" · ")}</span>
              <p className="small quoted"><Marked text={r.snippet.trim()} terms={r.terms} /></p></li>))}</ul>
        </details>
      )}
    </>
  );
}

/** One paper's round: what was found, each with the state of its question, and what had nothing in it. */
function Round({ r }: { r: RereadRound }) {
  const { t } = useTranslation();
  const n = r.counts ?? {};
  const over = r.status !== "done" && r.status !== "needs_review";
  return (
    <details className="disclosure inline round">
      <summary><b>{r.title}</b>
        <span className="small muted">{t("reread.passages_n", { n: r.passages })}</span>
        {over ? <span className="pill warn">{why(r.error_code, t) || t(`read.state.${r.status}`, { defaultValue: r.status })}</span>
          : ["condition", "contrary", "new", "duplicate", "unverified"].filter((k) => n[k]).map((k) => <span key={k} className={`pill ${k === "contrary" ? "warn" : ""}`}>{t(`reread.verdict.${k}`)} {n[k]}</span>)}
      </summary>
      <div className="stack">
        {r.findings.map((f, i) => (
          <div key={i} className="finding">
            <FindingBody f={f} />
            <p className="small muted">{f.question ? (f.question.status === "pending" ? <a href={href("review?kind=reread")}>{t("reread.waiting")} →</a>
              : f.question.answer ? t("reading.answered", { answer: t(`reread.action.${f.question.answer}`, { defaultValue: t(`review.action.${f.question.answer}`, { defaultValue: f.question.answer }) }) }) : null)
              : t(f.verdict === "duplicate" ? "reread.not_asked_known" : "reread.not_asked_unsure")}{f.asked_before ? ` · ${t("reread.asked_before")}` : ""}</p>
          </div>
        ))}
        {!over && !r.findings.length && <p className="small muted">{t("reread.nothing_found")}</p>}
        {!!r.nothing_in?.length && <p className="small muted">{t("reread.nothing_in", { n: r.nothing_in.length })}</p>}
        {!!r.unaccounted?.length && <p className="small warn-text">{t("reread.unaccounted", { n: r.unaccounted.length })}</p>}
        {r.open && <p className="small"><span className="muted">{t("reread.open")}:</span> {r.open}</p>}
      </div>
    </details>
  );
}

function RoundJob({ j, onCancel }: { j: JobView; onCancel: () => void }) {
  const { t, i18n } = useTranslation();
  const p = j.progress as { paper?: number; papers?: number; title?: string } | null | undefined;
  const r = j.result as { status?: string; calls?: number; max_calls?: number; error_code?: string | null; usage?: { input: number; output: number };
    unprocessed?: { work_key: string; title: string; code: string | null }[] } | null;
  const query = (j.rounds?.[0]?.query ?? j.payload.query ?? "") as string;
  return (
    <div className="round-job stack-sm">
      <div className="row wrap small">
        <b className="grow">{query}</b>
        {live(j) ? <span>{t("reread.running", { n: p?.paper ?? 0, total: p?.papers ?? j.rounds?.length ?? 1 })}</span>
          : <span className={`pill ${r?.status === "done" || r?.status === "needs_review" ? "ok" : "warn"}`}>{t(`reread.state.${j.status === "failed" ? "failed" : r?.status ?? "done"}`)}</span>}
        <span className="muted">{j.created_at ? fmtDate(j.created_at, i18n.language) : ""}</span>
        {live(j) && <button type="button" className="ghost small" onClick={onCancel}>{t("read.stop")}</button>}
      </div>
      {j.status === "failed" && <div className="notice error small">{(j.error ?? "").split("\n")[0]}</div>}
      {r?.calls !== undefined && <p className="small muted">{t("reread.used", { n: r.calls, most: r.max_calls ?? 0, input: fmtNum(r.usage?.input ?? 0, i18n.language), output: fmtNum(r.usage?.output ?? 0, i18n.language) })}</p>}
      {j.rounds?.map((x) => <Round key={x.run_id} r={x} />)}
      {!!r?.unprocessed?.length && <p className="small warn-text">{t("reread.unprocessed", { n: r.unprocessed.length, why: why(r.error_code ?? r.unprocessed[0].code, t) })}</p>}
    </div>
  );
}

export function RereadPlan({ query = "", topic }: { query?: string; topic?: { key: string; name: string; definition?: string } }) {
  const { t, i18n } = useTranslation();
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState(query);
  const [within, setWithin] = useState(true);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [calls, setCalls] = useState<number | null>(null); // null: enough for one answer and one correction per paper
  const [agreed, setAgreed] = useState(false);
  const [busy, setBusy] = useState<"plan" | "send" | null>(null);
  const [problem, setProblem] = useState<{ code: string | null; text: string } | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [status, setStatus] = useState<ReaderStatus | null>(null);
  const [jobs, setJobs] = useState<JobView[]>([]);
  const [again, setAgain] = useState(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => setQ(query), [query]);
  const refresh = useCallback(() => api.rereads().then((r) => { if (alive.current) setJobs(r.jobs); }).catch(() => undefined), []);
  useEffect(() => {
    if (!open) return;
    api.readStatus().then(setStatus).catch(() => undefined);
    void refresh();
  }, [open, refresh]);
  useEffect(() => { // follow what is under way, also one that was started before this page was opened
    if (!jobs.some(live)) return;
    const timer = window.setTimeout(refresh, 1500);
    return () => window.clearTimeout(timer);
  }, [jobs, refresh]);

  const all = useMemo(() => plan?.papers.flatMap((p) => p.passages.map((x) => ({ p, x }))) ?? [], [plan]);
  const chosen = all.filter(({ x }) => picked.has(x.chunk_key));
  const papers = plan?.papers.filter((p) => p.passages.some((x) => picked.has(x.chunk_key))) ?? [];
  const tokens = chosen.reduce((n, { x }) => n + x.estimated_tokens, 0) + papers.reduce((n, p) => n + p.known_tokens, 0);
  const most = calls ?? Math.min(MOST.calls, Math.max(1, papers.length * 2));
  const over = papers.length > MOST.papers || chosen.length > MOST.passages;
  const fresh = all.filter(({ x }) => x.current_coverage.state === "none");
  const choose = (s: Set<string>) => { setPicked(s); setAgreed(false); setAgain(false); setProblem(null); }; // another choice is another confirmation

  function fail(e: unknown) {
    const d = e instanceof ApiError ? (e.detail as { code?: string; reason?: string } | null) : null;
    setProblem(d?.code ? { code: d.code, text: why(d.code, t, d) } : { code: null, text: errorText(e, t) });
  }
  async function look() {
    setBusy("plan");
    setProblem(null);
    setNote(null);
    try {
      const p = await api.rediscover({ query: q.trim(), topic: topic?.key, within: !!topic && within });
      const there = new Set(p.papers.flatMap((w) => w.passages.map((x) => x.chunk_key)));
      setPicked(new Set([...picked].filter((k) => there.has(k))));
      setAgreed(false);
      setPlan(p);
    } catch (e) {
      fail(e);
    } finally {
      setBusy(null);
    }
  }
  async function send(how: { again?: boolean; resend?: boolean } = {}) {
    if (!plan || !status?.model || busy) return;
    setBusy("send");
    setProblem(null);
    setNote(null);
    try {
      const r = await api.reread({ plan, chunks: chosen.map(({ x }) => x.chunk_key), model: status.model, max_papers: papers.length, max_chunks: chosen.length, max_calls: most,
        ...(how.again ? { again: `ui-${Date.now().toString(36)}` } : {}), ...(how.resend ? { resend: true } : {}) });
      setAgain(!r.jobs.length && r.already.length > 0);
      setNote(r.already.length ? t("reread.already", { n: r.already.length }) : null);
      if (r.jobs.length) { setPicked(new Set()); setAgreed(false); }
      await refresh();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(null);
    }
  }

  return (
    <details className="card disclosure reread" open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary><h2>{t("reread.title")}</h2><span className="hint">{t("reread.sub")}</span></summary>
      {open && (
        <div className="stack">
          <form className="row wrap" onSubmit={(e) => { e.preventDefault(); void look(); }}>
            <input className="grow" value={q} onChange={(e) => setQ(e.target.value)} aria-label={t("reread.question")}
              placeholder={topic ? t("reread.question_topic", { name: topic.name }) : t("reread.question")} />
            {topic && <label className="check"><input type="checkbox" checked={within} onChange={(e) => setWithin(e.target.checked)} />{t("reread.within")}</label>}
            <button type="submit" className={plan ? "" : "primary"} disabled={busy !== null || !(q.trim() || topic)}>{t(busy === "plan" ? "reread.looking" : plan ? "reread.look_again" : "reread.look")}</button>
          </form>
          <p className="hint">{t("reread.local")}</p>
          {plan && (
            <>
              <Known plan={plan} />
              <section className="stack-sm">
                <div className="row wrap">
                  <h3 className="grow">{t("reread.passages")}</h3>
                  {fresh.length > 0 && <button type="button" className="ghost small" onClick={() => choose(new Set(fresh.slice(0, MOST.passages).map(({ x }) => x.chunk_key)))}>{t("reread.pick_new", { n: Math.min(fresh.length, MOST.passages) })}</button>}
                  {picked.size > 0 && <button type="button" className="ghost small" onClick={() => choose(new Set())}>{t("reread.pick_none")}</button>}
                </div>
                {!all.length && <p className="muted small">{t("reread.no_passages")}</p>}
                {plan.papers.map((p) => (
                  <div key={p.work_key} className="reread-paper">
                    <p><a href={href(`entity/${p.work_id}`)}><b>{p.title}</b></a>{p.year ? <span className="muted"> ({p.year})</span> : null}
                      <span className="muted small"> · {t("reread.entries_n", { n: p.known_entries })}</span></p>
                    {p.missing_materials.map((m, i) => <p key={i} className="small warn-text">{t(`reread.missing.${m.code}`, { file: m.file ?? m.doc ?? "", defaultValue: `${m.file ?? m.doc ?? ""}: ${t(`docs.status.${m.code}`, { defaultValue: m.code })}` })}</p>)}
                    <ul className="plain passages">{p.passages.map((x) => (
                      <Passage key={x.chunk_key} x={x} on={picked.has(x.chunk_key)} toggle={() => { const s = new Set(picked); if (!s.delete(x.chunk_key)) s.add(x.chunk_key); choose(s); }} />))}</ul>
                  </div>
                ))}
              </section>
              <div className="confirm stack-sm">
                <p><b>{t("reread.chosen", { passages: chosen.length, papers: papers.length })}</b>{chosen.length > 0 && <span className="muted"> · {t("reread.about_tokens", { n: fmtNum(tokens, i18n.language) })}</span>}</p>
                {over && <p className="small warn-text">{t("reread.too_many", { passages: MOST.passages, papers: MOST.papers })}</p>}
                {status && !status.enabled ? <p className="hint">{t("reread.no_model")} <a href={href("settings")}>{t("nav.settings")} →</a></p> : chosen.length > 0 && !over && status?.model && (
                  <>
                    <label className="row wrap small">{t("reread.max_calls")}
                      <input type="number" min={1} max={MOST.calls} value={most} onChange={(e) => { setCalls(Math.max(1, Math.min(MOST.calls, Math.round(Number(e.target.value)) || 1))); setAgreed(false); }} />
                      <span className="hint">{t("reread.max_calls_hint")}</span></label>
                    <label className="check"><input type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} />
                      <span>{t("reread.allow", { model: status.model, passages: chosen.length, calls: most })}</span></label>
                  </>
                )}
                <div className="row wrap">
                  {status?.enabled && <button type="button" className="primary" disabled={!agreed || !chosen.length || over || busy !== null} onClick={() => send()}>{t("reread.start")}</button>}
                  {again && <button type="button" disabled={busy !== null || !agreed} onClick={() => send({ again: true })}>{t("reread.again")}</button>}
                  {all.length > 0 && <button type="button" className="ghost" onClick={() => save(plan)}>{t("reread.export")}</button>}
                </div>
              </div>
            </>
          )}
          {note && <div className="notice small">{note}</div>}
          {problem && (
            <div className="notice error small row wrap"><span className="grow">{problem.text}</span>
              {problem.code === "plan_expired" && <button type="button" onClick={look}>{t("reread.look_again")}</button>}
              {problem.code === "unknown_outcome" && <button type="button" onClick={() => send({ resend: true })}>{t("read.send_again")}</button>}</div>
          )}
          {jobs.length > 0 && (
            <section className="stack-sm">
              <h3>{t("reread.rounds")}</h3>
              {jobs.map((j) => <RoundJob key={j.id} j={j} onCancel={() => api.cancelJob(j.id).then(refresh).catch(fail)} />)}
            </section>
          )}
        </div>
      )}
    </details>
  );
}

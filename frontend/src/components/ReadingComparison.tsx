// SPDX-License-Identifier: Apache-2.0
// What a reading wrote down and, when a paper was read twice, how the two compare: every note of both
// readings, what was made of it and why, and where it went. The two readings did not know of each other.
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { api, errorText, type CompareGroup, type ReadNote, type ReadRunDetails, type ReadRun } from "../api";
import { href } from "../router";
import { TypeBadge } from "./common";

type T = (k: string, o?: Record<string, unknown>) => string;
const SECTIONS = ["both", "open_only", "deep_only"] as const;

/** A reason or verdict the user should look at. */
export const reasonText = (r: string, t: T) => t(`reading.reason.${r}`, { defaultValue: r });

export function Note({ n }: { n: ReadNote }) {
  const { t } = useTranslation();
  return (
    <div className="reading-note small">
      <div className="lbl">{t(n.id.startsWith("open:") ? "reading.from_open" : "reading.from_deep")}{n.locator ? <span className="evidence"> {n.locator}</span> : null}</div>
      <p>{n.text}</p>
      {n.context && <p className="muted">{n.context}</p>}
      {n.interpretation && <p className="muted">{t("reading.judgement")}: {n.interpretation}</p>}
    </div>
  );
}

export function Places({ refs }: { refs: CompareGroup["source_refs"] }) {
  const { t } = useTranslation();
  return (
    <>{refs.map((r, i) => (
      <span key={i} className="tags small">
        <span className="evidence">{r.doc !== "main" ? `${r.doc} · ` : ""}{r.locator}</span>
        {r.page ? <span className="muted">{t("source.page", { p: r.page })}</span> : null}
        {r.check === "not_found" && <span className="pill warn">{t("reading.check.not_found")}</span>}
        {r.check === "unchecked" && <span className="muted">{t("reading.check.unchecked")}</span>}
        {r.quote_found === false && <span className="pill warn">{t("reading.check.quote")}</span>}
      </span>))}</>
  );
}

function Destination({ g }: { g: CompareGroup }) {
  const { t } = useTranslation();
  const there = g.outputs.filter((o) => o.entity || o.path === "issues" || o.path === "tldr");
  return (
    <div className="tags small">
      <span className="muted">{t("reading.went_to")}</span>
      {there.map((o, i) => (o.entity
        ? <span key={i}><TypeBadge type={o.entity.type} /> <a href={href(`entity/${o.entity.id}`)}>{o.entity.name}</a></span>
        : <span key={i}>{t(`reading.path.${o.path}`)}</span>))}
      {g.question?.status === "pending" && <a href={href("review?kind=evidence_review")}>{t("reading.asked")} →</a>}
      {g.question?.answer && <span>{t("reading.answered", { answer: t(`review.action.${g.question.answer}`) })}</span>}
      {!there.length && !g.question && <span>{t("reading.nowhere")}</span>}
    </div>
  );
}

function Group({ g, notes }: { g: CompareGroup; notes: Record<string, ReadNote> }) {
  const { t } = useTranslation();
  const calm = g.verdict === "kept" || g.verdict === "merged" || g.verdict === "kept_separate";
  return (
    <li className={`compare ${g.review_required ? "open" : ""}`}>
      <div className="tags">
        <span className={`pill ${calm ? "" : "warn"}`}>{t(`reading.verdict.${g.verdict}`)}</span>
        {g.reasons.filter((r) => r !== g.verdict).map((r) => <span key={r} className="small warn-text">{reasonText(r, t)}</span>)}
      </div>
      <p>{g.statement}</p>
      {g.basis && <p className="muted small">{t("reading.basis")}: {g.basis}</p>}
      <Places refs={g.source_refs} />
      <Destination g={g} />
      {g.inputs.some((x) => notes[x]) && (
        <details>
          <summary className="small muted">{t("reading.notes", { n: g.inputs.length })}</summary>
          <div className="sides">{g.inputs.map((x) => notes[x] && <Note key={x} n={notes[x]} />)}</div>
        </details>
      )}
    </li>
  );
}

function Contents({ d }: { d: ReadRunDetails }) {
  const { t } = useTranslation();
  const c = d.comparison;
  const two = d.mode === "dual" && !d.only;
  const unread = Array.from(new Set([...(c?.coverage.open ?? []), ...(c?.coverage.deep ?? []), ...(c?.not_covered ?? [])]));
  return (
    <div className="stack-sm">
      {c && SECTIONS.map((s) => {
        const gs = c.groups.filter((g) => g.coverage === s).sort((a, b) => Number(b.review_required) - Number(a.review_required));
        return gs.length ? (
          <section key={s}>
            {two && <div className="section-label">{t(`reading.coverage.${s}`)} · {gs.length}</div>}
            <ul className="plain">{gs.map((g) => <Group key={g.group_id} g={g} notes={c.notes} />)}</ul>
          </section>
        ) : null;
      })}
      {c && !c.groups.length && <p className="muted">{t("reading.nothing")}</p>}
      {c?.unmapped.length ? (
        <section>
          <div className="section-label">{t("reading.unmapped")}</div>
          <ul>{c.unmapped.map((x) => <li key={`${x.path}${x.id}`}>{x.entity
            ? <><TypeBadge type={x.entity.type} /> <a href={href(`entity/${x.entity.id}`)}>{x.entity.name}</a></> : `${x.path} ${x.id}`}</li>)}</ul>
        </section>
      ) : null}
      {(unread.length > 0 || !!c?.unreadable?.length) && (
        <section>
          <div className="section-label">{t("reading.not_covered")}</div>
          <ul className="small">{unread.map((x, i) => <li key={i}>{x}</li>)}
            {c?.unreadable?.length ? <li>{t("reading.unreadable", { files: c.unreadable.join(", ") })}</li> : null}</ul>
        </section>
      )}
      {(["open", "review"] as const).map((x) => d.texts[x] && (
        <details key={x} className="report">
          <summary>{t(`reading.text.${x}`)}</summary>
          <pre className="report-text">{d.texts[x]}</pre>
        </details>
      ))}
      <p className="muted small">{t("reading.checked_note")}</p>
    </div>
  );
}

/** One reading of a paper, opened on demand. */
export function ReadingComparison({ run }: { run: Pick<ReadRun, "run_id" | "mode" | "only" | "reduced"> }) {
  const { t } = useTranslation();
  const [d, setD] = useState<ReadRunDetails | null>(null);
  const [err, setErr] = useState<string | null>(null);
  function load(open: boolean) {
    if (open) api.readRun(run.run_id).then(setD).catch((e) => setErr(errorText(e, t)));
  }
  const two = run.mode === "dual" && !run.only;
  const open = d?.comparison?.groups.filter((g) => g.question?.status === "pending").length ?? 0;
  return (
    <details className="report reading" onToggle={(e) => { if (e.target === e.currentTarget) load(e.currentTarget.open); }}>
      <summary>{t(two ? "reading.title_two" : run.mode === "open" || run.only === "open" ? "reading.title_open" : "reading.title_one")}
        {open > 0 && <span className="muted small"> · {t("reading.open_points", { n: open })}</span>}</summary>
      {run.reduced && <p className="hint">{t("read.reduced", { which: t(`read.mode.${run.only === "review" ? "deep" : "open"}`), why: t(`read.why.${run.reduced}`, { defaultValue: run.reduced }) })}</p>}
      {err ? <div className="notice error">{err}</div> : d ? <Contents d={d} /> : <p className="muted small">{t("common.loading")}</p>}
    </details>
  );
}

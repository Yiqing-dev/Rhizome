// SPDX-License-Identifier: Apache-2.0
// What recall found for a pasted plan: a block per question in it, each result with the reason it is
// there and what your library holds against it.
import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import type { RecallConflict, RecallHit, RecallPlan, Source } from "../api";
import { fmtNum } from "../i18n";
import { href } from "../router";
import { EmptyState, entityHref } from "./common";
import { Marked } from "./SourceExcerpt";

type T = (k: string, o?: Record<string, unknown>) => string;

function seen(days: number, t: T): string {
  if (days < 1) return t("home.seen_today");
  if (days < 2) return t("home.seen_yesterday");
  if (days < 30) return t("home.seen_days", { n: Math.round(days) });
  return t("home.seen_months", { n: Math.max(1, Math.round(days / 30)) });
}

function Papers({ papers, total }: { papers: Source[]; total: number }) {
  const { t, i18n } = useTranslation();
  const p = papers[0];
  if (!p) return null;
  return (
    <>
      <a href={href(`entity/${p.work_id}`)}>{p.title}</a>{p.year ? ` · ${p.year}` : ""}
      {total > 1 ? ` · ${t("recall.more_papers", { n: fmtNum(total - 1, i18n.language) })}` : ""}
    </>
  );
}

function Conflict({ c }: { c: RecallConflict }) {
  const { t } = useTranslation();
  // papers that argue against it without a claim of their own
  if (c.id === null) return <li><b>{t("recall.against_papers")}</b> <Papers papers={c.papers} total={c.papers_total} /></li>;
  return (
    <li>
      <b>{t(c.status === "confirmed" ? "recall.against" : "recall.maybe_against")}</b>{" "}
      <a className="rival" href={href(`entity/${c.id}`)}>{c.name}</a>
      <span className="why"><Papers papers={c.papers} total={c.papers_total} />
        {c.status === "unreviewed" && <> · <a href={href("review?kind=contradiction")}>{t("recall.review")}</a></>}</span>
    </li>
  );
}

function Result({ h }: { h: RecallHit }) {
  const { t } = useTranslation();
  const [m, ...also] = h.matches;
  const src = h.sources[0];
  const said = h.matched_evidence?.find((v) => v.chunk_key === m.evidence);  // the words it was found by, when not its name
  return (
    <li className="recall-hit">
      <span className="label">{t(`type.${h.type}`)}
        {h.good && <span className="pill ok">{t("recall.good")}</span>}
        {h.origin === "user" && <span className="pill user">{t("origin.user")}</span>}
      </span>
      <a className="name" href={entityHref(h)}>{h.name}</a>
      <span className="why">
        {m.shared.length ? <>{t("recall.shared")} <b>{m.shared.join(", ")}</b></> : t("recall.meaning")}
        {m.alias && <> · {t("recall.alias", { name: m.alias })}</>}
      </span>
      {said && (
        <span className="why">
          {t(`source.kind.${said.source_kind}`)}{said.evidence ? ` § ${said.evidence}` : ""}: <Marked text={said.boundary ?? said.snippet.replace(/\n+/g, " · ")} terms={said.terms} />
          {said.logic_jump && <span className="pill warn">{t("paper.logic_jump")}</span>}
        </span>
      )}
      {src && <span className="why">{t(`recall.role.${src.edge}`)} <Papers papers={h.sources} total={h.sources_total} /></span>}
      {also.length > 0 && <span className="why">{t("recall.also")} {also.map((x) => `“${x.question}”`).join(" ")}</span>}
      <span className="why">{seen(h.seen_days, t)}</span>
      {h.conflicts.length > 0 && <ul className="conflicts">{h.conflicts.map((c, i) => <Conflict key={c.id ?? `p${i}`} c={c} />)}</ul>}
    </li>
  );
}

export default function RecallResults({ plan, onClose }: { plan: RecallPlan; onClose: () => void }) {
  const { t } = useTranslation();
  const box = useRef<HTMLElement>(null);
  // the results are below the form that asked for them
  useEffect(() => {
    box.current?.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    box.current?.focus({ preventScroll: true });
  }, [plan]);
  const one = plan.questions.length < 2;
  const missing = plan.questions.filter((q) => !q.results);
  return (
    <section className="recalls" ref={box} tabIndex={-1} aria-label={t("recall.title")}>
      <div className="head">
        <h2>{t("recall.title")}</h2>
        {plan.results.length > 0 && <span className="why">{t("recall.legend")}</span>}
        <button className="btn small" onClick={onClose}>{t("recall.close")}</button>
      </div>
      {!plan.results.length && <EmptyState title={t("common.no_results")} hint={t("home.recall_empty_hint")} />}
      {plan.results.length > 0 && plan.questions.map((q, n) => {
        // every result once, under the question it answers best
        const mine = plan.results.filter((h) => h.matches[0].n === n);
        if (!q.results) return null;
        return (
          <div key={n} className={`asked ${one ? "one" : ""}`}>
            {!one && <h3>{q.text}</h3>}
            {mine.length ? <ul>{mine.map((h) => <Result key={h.id} h={h} />)}</ul> : <p className="why">{t("recall.elsewhere")}</p>}
          </div>
        );
      })}
      {plan.results.length > 0 && missing.length > 0 && (
        <div className="asked">
          <h3>{t("recall.nothing_on")}</h3>
          <ul className="missing">{missing.map((q) => <li key={q.text}>{q.text}</li>)}</ul>
        </div>
      )}
    </section>
  );
}

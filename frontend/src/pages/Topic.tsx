// SPDX-License-Identifier: Apache-2.0
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, type OrganiseRun, type TopicItem, type TopicScope } from "../api";
import { Disagreements } from "../components/Evidence";
import { RereadPlan } from "../components/RereadPlan";
import { MethodDataset, Timeline } from "../components/TopicFigures";
import { EntityLink, Loading, TypeBadge } from "../components/common";
import { useJob, useLoad } from "../hooks";
import { href, go } from "../router";

const COLUMNS = ["dataset", "method", "idea", "claim", "observation", "work"] as const;
const ROLES = ["proposes", "uses", "produces", "evaluates"];
const SCOPES = ["about", "applicable", "all"] as const;

export default function TopicPage({ id, query }: { id: number; query?: URLSearchParams }) {
  const { t } = useTranslation();
  const asked = query?.get("role") ?? "";
  const role = ROLES.includes(asked) ? asked : "";
  // no scope in the address = papers about the topic, or all of them when none is about it
  const scope = SCOPES.find((s) => s === query?.get("scope")) ?? "auto";
  const year = Number(query?.get("year")) || null;
  const [mergeInto, setMergeInto] = useState("");
  const show = (q: { role?: string; scope?: TopicScope; year?: number | null }) => {
    const next = { role, scope: scope === "auto" ? undefined : scope, year, ...q };
    go(`topic/${id}`, { role: next.role || undefined, scope: next.scope, year: next.year ?? undefined });
  };
  const page = useLoad(() => api.topicAssets(id, scope, year, role || undefined), [id, scope, year, role]);
  const overview = useLoad(() => api.topicOverview(id, scope, year), [id, scope, year]);
  const [run, setRun] = useState<OrganiseRun | null>(null);
  const organise = useJob("organise_topic", (j) => {
    setRun(j.status === "failed" ? { error: j.error ?? "" } : (j.result as OrganiseRun));
    page.reload();
    overview.reload();
  }, { topic: page.data?.topic.key ?? "" });
  const [more, setMore] = useState<Record<string, TopicItem[]>>({});
  useEffect(() => setMore({}), [id, scope, year, role]);
  // what is on screen belongs to this topic: another one's figures do not stay up while it loads
  const p = page.data?.topic.id === id ? page.data : null;
  const o = p ? overview.data : null;
  useEffect(() => { if (p) document.title = `${p.topic.name} · ${t("app.name")}`; }, [p, t]);
  async function showMore(col: (typeof COLUMNS)[number]) {
    if (!p) return;
    const have = p.columns[col].length + (more[col]?.length ?? 0);
    const r = await api.topicAssets(id, scope, year, role || undefined, col, have);
    setMore({ ...more, [col]: [...(more[col] ?? []), ...r.columns[col]] });
  }
  return (
    <div className={`stack ${(page.loading || overview.loading) && p ? "reloading" : ""}`}>
      <Loading error={page.error} loading={page.loading && !p} skeleton="topic" />
      {p && (
        <>
          <header className="entity-head">
            <div className="row wrap">
              <TypeBadge type="topic" />
              {p.topic.status === "candidate"
                ? <span className="pill">{t("status.candidate")}</span>
                : <span className="pill ok">{t("status.active")}</span>}
              {p.subtree_size > 1 ? <span className="muted small">{t("topic.subtree", { n: p.subtree_size - 1 })}</span> : null}
            </div>
            <h1>{p.topic.name}</h1>
            {p.topic.attrs.definition && <p className="definition">{p.topic.attrs.definition}</p>}
            {(p.parents.length > 0 || p.children.length > 0) && (
              <div className="breadcrumbs">
                {p.parents.map((x) => <a key={x.id} href={href(`topic/${x.id}`)}>↑ {x.name}</a>)}
                {p.children.map((x) => <a key={x.id} href={href(`topic/${x.id}`)}>↓ {x.name}</a>)}
              </div>
            )}
            <div className="row wrap">
              {p.topic.status === "candidate" && (
                <button className="primary" onClick={() => api.decide("confirm_topic", { key: p.topic.key }).then(page.reload)}>
                  {t("topic.confirm")}
                </button>
              )}
              {p.ai?.enabled && (
                <button onClick={() => { setRun(null); organise.start(); }} disabled={organise.running} title={t("topic.organise_hint")}>
                  {organise.running ? t("topic.organising") : t("topic.organise")}</button>
              )}
            </div>
            {(() => {
              const r = run ?? p.ai?.last_run ?? null;
              if (!r || organise.running) return null;
              const problem = r.error || r.stopped || r.skipped;
              return (
                <div className={`notice ${problem ? "warn" : ""} small`}>
                  {problem ? t("topic.organise_failed", { error: problem }) : (
                    <>
                      {r.summary && <p>{r.summary}</p>}
                      {(r.queued ?? 0) > 0
                        ? <a href={href("review?kind=suggestion")}>{t("topic.organise_queued", { n: r.queued })} →</a>
                        : <span className="muted">{t("topic.organise_nothing")}</span>}
                      {r.at && <span className="muted"> · {new Date(r.at + (r.at.endsWith("Z") ? "" : "Z")).toLocaleDateString()}</span>}
                    </>
                  )}
                </div>
              );
            })()}
            <details className="edit-menu">
              <summary>{t("topic.manage")}</summary>
              <div className="row wrap">
                <input value={mergeInto} onChange={(e) => setMergeInto(e.target.value)} placeholder={t("topic.merge_placeholder")} style={{ minWidth: "14rem" }} />
                <button disabled={!mergeInto.trim()} onClick={() => {
                  if (window.confirm(t("topic.merge_confirm", { into: mergeInto.trim() }))) api.decide("merge", { from: p.topic.key, into: mergeInto.trim() }).then(page.reload);
                }}>{t("topic.merge")}</button>
                <span className="grow" />
                {p.topic.status !== "rejected" && (
                  <button className="danger" onClick={() => {
                    if (window.confirm(t("topic.reject_confirm", { name: p.topic.name }))) api.decide("reject_entity", { key: p.topic.key }).then(page.reload);
                  }}>{t("topic.reject")}</button>
                )}
              </div>
            </details>
          </header>
          {o && (
            <div className="row wrap topic-scope" role="group" aria-label={t("topic.scope")}>
              {SCOPES.map((s) => (
                <label key={s} className={`chip ${o.scope === s ? "on" : ""}`} title={t(`topic.scope_${s}_hint`)}>
                  <input type="radio" name="scope" checked={o.scope === s} onChange={() => show({ scope: s })} />
                  {t(`topic.scope_${s}`)} <b>{o.papers[s]}</b>
                </label>
              ))}
              {year !== null && <button type="button" className="chip on" onClick={() => show({ year: null })} aria-label={t("topic.clear_year", { year })}>{year} ✕</button>}
            </div>
          )}
          {o && <div className={`topic-figures ${o.matrix.datasets.length > 6 ? "wide" : ""}`}><Timeline o={o} onYear={(y) => show({ year: y })} /><MethodDataset id={id} o={o} /></div>}
          {o && <Disagreements items={o.disagreements} />}
          <RereadPlan key={p.topic.key} topic={p.topic} />
          <div className="row wrap topic-roles" role="group" aria-label={t("topic.role")}>
            <span className="muted small">{t("topic.role")}</span>
            {["", ...ROLES].map((r) => (
              <label key={r} className={`chip ${role === r ? "on" : ""}`}>
                <input type="radio" name="role" checked={role === r} onChange={() => show({ role: r })} />{r ? t(`edge.${r}`) : t("search.any_role")}
              </label>
            ))}
          </div>
          <div className="columns">
            {COLUMNS.map((col) => (
              <section key={col} className={`column t-${col}`}>
                <header><b>{t(`column.${col}`)}</b><span className="n">{p.totals?.[col] ?? p.columns[col].length}</span></header>
                {p.columns[col].length === 0 && <div className="empty-col empty" style={{ border: "none", background: "none", padding: "1rem" }}>{t("topic.no_items")}</div>}
                <ul>
                  {[...p.columns[col], ...(more[col] ?? [])].map((it: TopicItem) => (
                    <li key={it.id} className={it.contested ? "contested" : ""}>
                      <EntityLink e={it} />
                      {it.contested && <span className="pill warn">{t("topic.contested")}</span>}
                      {it.origin === "user" && <span className="pill user">{t("origin.user")}</span>}
                      <div className="roles">
                        {col === "claim" ? t("claim.tally", { for: it.supports ?? 0, against: it.contradicts ?? 0 }) : it.roles.map((r) => t(`edge.${r}`)).join(" · ")}
                        {it.year ? ` · ${it.year}` : ""}
                        {col !== "claim" && it.works > 1 ? ` · ${t("topic.n_works", { n: it.works })}` : ""}
                      </div>
                    </li>
                  ))}
                </ul>
                {(p.totals?.[col] ?? 0) > p.columns[col].length + (more[col]?.length ?? 0) && (
                  <button className="link" onClick={() => showMore(col)}>
                    {t("common.show_more", { n: (p.totals[col] - p.columns[col].length - (more[col]?.length ?? 0)) })}</button>
                )}
              </section>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

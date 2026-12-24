// SPDX-License-Identifier: Apache-2.0
import { useCallback, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, type OrganiseRun, type TopicMap } from "../api";
import { ConceptPanel } from "../components/ConceptPanel";
import TopicGraph from "../components/TopicGraph";
import { EmptyState, Loading } from "../components/common";
import { GraphIcon } from "../components/icons";
import { useJob, useLoad } from "../hooks";
import { go, href } from "../router";

type Topic = TopicMap["nodes"][number];
const MEASURES = ["work", "dataset", "method", "idea", "claim", "observation"] as const;

export default function MapPage() {
  const { t } = useTranslation();
  const [cands, setCands] = useState(false);
  const [hover, setHover] = useState<number | null>(null);
  const [focus, setFocus] = useState<number | null>(null);
  const [filter, setFilter] = useState("");
  const [by, setBy] = useState<(typeof MEASURES)[number]>("work");
  const [shared, setShared] = useState(true);
  const value = useCallback((n: Topic) => (by === "work" ? n.size : n.counts[by] ?? 0), [by]);
  const map = useLoad(() => api.topicMap(cands), [cands]);
  const loose = useLoad(() => api.search("", { types: "observation", no_topic: true, limit: 1 }), []);
  const [form, setForm] = useState({ name: "", definition: "", examples: "", counter: "", parent: "" });
  const [busy, setBusy] = useState(false);
  const onHover = useCallback((id: number | null) => setHover(id), []);
  const [run, setRun] = useState<OrganiseRun | null>(null);
  const organise = useJob("organise_tree", (j) => {
    setRun(j.status === "failed" ? { error: j.error ?? "" } : (j.result as OrganiseRun));
    map.reload();
  });
  const last = run ?? map.data?.ai?.last_run ?? null;

  async function create(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      const split = (s: string) => s.split("\n").map((x) => x.trim()).filter(Boolean);
      const r = await api.createTopic({ name: form.name, definition: form.definition || undefined, examples: split(form.examples),
        counter_examples: split(form.counter), parent: form.parent || undefined });
      go(`topic/${r.topic_id}`);
    } finally {
      setBusy(false);
    }
  }

  const nodes = useMemo(() => [...(map.data?.nodes ?? [])].sort((a, b) => value(b) - value(a) || a.name.localeCompare(b.name)), [map.data, value]);
  const families = new Set(map.data?.edges.map((e) => map.data!.nodes.find((n) => n.id === e.dst)?.family)).size;
  const looked = nodes.find((n) => n.id === (hover ?? focus));
  const needle = filter.trim().toLowerCase();
  const shown = needle ? nodes.filter((n) => n.name.toLowerCase().includes(needle)) : nodes;
  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h1>{t("map.title")}</h1>
          <p className="sub">{t("map.sub")}</p>
        </div>
        <div className="row wrap">
          {map.data?.ai?.enabled && (
            <button onClick={() => { setRun(null); organise.start(); }} disabled={organise.running} title={t("map.organise_hint")}>
              {organise.running ? t("map.organising") : t("map.organise")}</button>
          )}
          <label className="check"><input type="checkbox" checked={cands} onChange={(e) => setCands(e.target.checked)} />
            {t("map.show_candidates")}</label>
        </div>
      </div>
      {last && !organise.running && (
        <div className={`notice ${last.error || last.stopped || last.skipped ? "warn" : ""} small`}>
          {last.error || last.stopped || last.skipped ? t("topic.organise_failed", { error: last.error || last.stopped || last.skipped }) : (
            <>
              {last.summary && <p>{last.summary}</p>}
              {(last.queued ?? 0) > 0
                ? <a href={href("review?kind=suggestion")}>{t("topic.organise_queued", { n: last.queued })} →</a>
                : <span className="muted">{t("topic.organise_nothing")}</span>}
            </>
          )}
        </div>
      )}
      <Loading error={map.error} loading={map.loading && !map.data} skeleton="map" />
      {map.data && (nodes.length ? (
        <div className="map-layout">
          <section className="graph-card">
            <header>
              <GraphIcon />
              <b>{t("map.graph_title", { n: map.data.total_topics })}</b>
              <span className="grow" />
              <span className="muted small">{families > 0 ? t("map.families", { n: families }) : t("map.no_families")}</span>
            </header>
            <div className="map-filters">
              <label>{t("map.size_by")}
                <select value={by} onChange={(e) => setBy(e.target.value as typeof by)}>
                  {MEASURES.map((m) => <option key={m} value={m}>{t(`column.${m}`)}</option>)}
                </select></label>
              <label className="check"><input type="checkbox" checked={shared} onChange={(e) => setShared(e.target.checked)} />{t("map.show_shared")}</label>
            </div>
            <TopicGraph map={map.data} value={value} shared={shared} hover={hover ?? focus} focus={focus} onHover={onHover} />
            <div className="map-readout small">
              {looked
                ? <><b>{looked.name}</b>{looked.status === "candidate" && <span className="pill">{t("status.candidate")}</span>}
                  <span>{t("map.about", { n: looked.counts.work ?? 0 })}</span>
                  <span>{t("map.applicable", { n: looked.counts.applicable ?? 0 })}</span>
                  {MEASURES.slice(1).map((m) => <span key={m}>{t(`column.${m}`)} {looked.counts[m] ?? 0}</span>)}</>
                : <span className="muted">{t("map.legend")}</span>}
            </div>
          </section>
          <aside className="map-side">
            <section className="card">
              <header className="topic-list-head"><h3>{t("map.list_title", { by: t(`column.${by}`) })}</h3>
                <input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder={t("map.find")} aria-label={t("map.find")} /></header>
              <ul className="topic-list" onMouseLeave={() => setFocus(null)}>
                {shown.map((n) => (
                  <li key={n.id} onMouseEnter={() => setFocus(n.id)}
                    className={`${n.status === "candidate" ? "candidate" : ""} ${looked?.id === n.id ? "on" : ""}`}>
                    <i /><a href={href(`topic/${n.id}`)} title={n.name}>{n.name}</a><span className="n">{value(n)}</span>
                  </li>
                ))}
                {needle && !shown.length && <li className="muted small">{t("common.no_results")}</li>}
              </ul>
            </section>
          </aside>
        </div>
      ) : <EmptyState title={t("map.empty")} hint={t("map.empty_hint")} />)}
      {!!loose.data?.total && (
        <p><a href={href("search?types=observation&no_topic=true")}>{t("map.loose_observations", { n: loose.data.total })} →</a></p>
      )}
      <ConceptPanel />
      <details className="panel disclosure">
        <summary><h2>{t("map.new_topic")}</h2><span className="hint">{t("map.new_topic_hint")}</span></summary>
        <form className="stack-sm" onSubmit={create}>
        <div className="form-grid">
          <label>{t("map.name")}<input required value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></label>
          <label>{t("map.parent")}<input value={form.parent} onChange={(e) => setForm({ ...form, parent: e.target.value })} /></label>
        </div>
        <label>{t("map.definition")}<input value={form.definition} onChange={(e) => setForm({ ...form, definition: e.target.value })} /></label>
        <div className="form-grid">
          <label>{t("map.examples")}<textarea rows={3} value={form.examples} onChange={(e) => setForm({ ...form, examples: e.target.value })} /></label>
          <label>{t("map.counter")}<textarea rows={3} value={form.counter} onChange={(e) => setForm({ ...form, counter: e.target.value })} /></label>
        </div>
        <div className="row"><button type="submit" className="primary" disabled={busy || !form.name.trim()}>{t("map.create")}</button></div>
        </form>
      </details>
    </div>
  );
}

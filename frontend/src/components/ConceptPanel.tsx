// SPDX-License-Identifier: Apache-2.0
// What assets of different topics share: a line of thought, a question, a general principle. Three
// independent groupings beside the topic tree, never a replacement of it. What belongs to none stays
// listed as such.
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, errorText, type Axis, type Card, type ConceptFields, type ConceptOverview, type EdgeView } from "../api";
import { useJobFrom, useLoad, useRefreshOnFocus } from "../hooks";
import { href } from "../router";
import { ConceptWords, Rules } from "./DiscoveryReview";
import { EntityLink, Loading, TypeBadge } from "./common";

export const AXES: Axis[] = ["pattern", "problem", "principle"];
const enc = encodeURIComponent;
const empty: ConceptFields & { name?: string } = { name: "", definition: "", include: [], exclude: [], examples: [], counter_examples: [] };

/** All concepts of the library, and the way to look for more. */
export function ConceptPanel() {
  const { t } = useTranslation();
  const list = useLoad(() => api.concepts(), []);
  const stats = useLoad(() => api.stats(), []);
  useRefreshOnFocus(list.reload);
  const [making, setMaking] = useState<Axis | null>(null);
  const [full, setFull] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const scan = useJobFrom(() => api.discover("concepts", { full }), list.reload);
  const naming = useJobFrom(() => api.discover("concepts", { ask: true }), list.reload);
  const d = list.data;
  const running = scan.running || naming.running || !!d?.job;
  useEffect(() => { // one that was started elsewhere
    if (!d?.job || scan.running || naming.running) return;
    const timer = window.setTimeout(list.reload, 3000);
    return () => window.clearTimeout(timer);
  }, [d, scan.running, naming.running, list.reload]);
  const paid = stats.data?.inference?.backend === "anthropic";
  const failed = [scan, naming].map((j) => (j.error ? errorText(j.error, t) : j.job?.status === "failed" ? (j.job.error ?? "").split("\n")[0] : null)).find(Boolean);
  return (
    <section className="card concepts stack-sm" id="concepts">
      <div className="row wrap">
        <div className="grow"><h2>{t("concept.title")}</h2><p className="hint">{t("concept.sub")}</p></div>
        {!!d?.waiting && <a className="btn-link" href={href("review?kind=concept")}>{t("concept.waiting", { n: d.waiting })} →</a>}
      </div>
      <Loading error={list.error} loading={list.loading && !d} skeleton="list" />
      {d && (
        <>
          <div className="axes">
            {AXES.map((axis) => <AxisList key={axis} axis={axis} d={d} onNew={() => setMaking(making === axis ? null : axis)} />)}
          </div>
          {making && <NewConcept axis={making} onDone={() => { setMaking(null); list.reload(); }} onCancel={() => setMaking(null)} />}
          <div className="row wrap small">
            <button type="button" onClick={() => { setMsg(null); void scan.start(); }} disabled={running}>{t(running ? "concept.scanning" : "concept.scan")}</button>
            <label className="check"><input type="checkbox" checked={full} onChange={(e) => setFull(e.target.checked)} />{t("concept.full")}</label>
            {paid && d.waiting > 0 && <button type="button" className="ghost" disabled={running} onClick={() => { if (window.confirm(t("concept.name_confirm"))) { setMsg(null); void naming.start(); } }}>{t("concept.name_groups")}</button>}
            <span className="muted grow">{t("concept.schedule", { n: d.new_papers, every: d.papers_per_scan })}</span>
          </div>
          {!running && scan.job?.status === "done" && !scan.job.result?.next_job && (
            <p className="small muted" role="status">{t("concept.scan_done", { scanned: scan.job.result?.scanned ?? 0, groups: scan.job.result?.groups ?? 0, members: scan.job.result?.members ?? 0 })}</p>)}
          {!running && naming.job?.status === "done" && <p className="small muted" role="status">{t("concept.named", { n: naming.job.result?.named ?? 0 })}</p>}
          {(failed || msg) && <div className="notice error small">{failed ?? msg}</div>}
        </>
      )}
    </section>
  );
}

function AxisList({ axis, d, onNew }: { axis: Axis; d: ConceptOverview; onNew: () => void }) {
  const { t } = useTranslation();
  const a = d.axes[axis];
  const [all, setAll] = useState(false);
  const sorted = [...a.concepts].sort((x, y) => y.members - x.members || x.name.localeCompare(y.name));
  return (
    <div className="axis-list">
      <header><b>{t(`concept.axis.${axis}`)}</b><span className="n">{a.concepts.length}</span></header>
      <p className="hint">{t(`concept.axis_hint.${axis}`)}</p>
      <ul className="plain">
        {(all ? sorted : sorted.slice(0, 8)).map((c) => (
          <li key={c.id}><a href={href(`entity/${c.id}`)} title={c.definition ?? undefined}>{c.name}</a>
            <a className="n" href={href(`search?concept=${enc(c.key)}`)} aria-label={t("concept.show_members", { name: c.name })}>{c.members}</a></li>
        ))}
      </ul>
      {!sorted.length && <p className="small muted">{t("concept.none_yet")}</p>}
      {!all && sorted.length > 8 && <button type="button" className="link small" onClick={() => setAll(true)}>{t("common.show_more", { n: sorted.length - 8 })}</button>}
      <p className="small foot"><a href={href(`search?no_concept=${axis}`)}>{t("concept.unclassified", { n: a.unclassified })}</a>
        <button type="button" className="link small" onClick={onNew}>{t("concept.new")}</button></p>
    </div>
  );
}

function NewConcept({ axis, onDone, onCancel }: { axis: Axis; onDone: () => void; onCancel: () => void }) {
  const { t } = useTranslation();
  const [d, setD] = useState(empty);
  const [err, setErr] = useState<string | null>(null);
  async function make(e: React.FormEvent) {
    e.preventDefault();
    try {
      await api.decide("create_concept", { axis, ...clean(d), name: d.name?.trim() });
      onDone();
    } catch (x) {
      setErr(errorText(x, t));
    }
  }
  return (
    <form className="side" onSubmit={make}>
      <div className="lbl">{t("concept.new")} · {t(`concept.axis.${axis}`)}</div>
      <ConceptWords d={d} set={setD} axis={axis} />
      <p className="hint">{t("concept.new_effect")}</p>
      <div className="row"><button type="submit" className="primary" disabled={!d.name?.trim()}>{t("concept.create")}</button><button type="button" onClick={onCancel}>{t("edit.cancel")}</button></div>
      {err && <div className="notice error small">{err}</div>}
    </form>
  );
}

const clean = (d: ConceptFields) => ({ definition: d.definition?.trim() ?? "", include: d.include ?? [], exclude: d.exclude ?? [], examples: d.examples ?? [], counter_examples: d.counter_examples ?? [] });

/** The page of a concept: what it means, who belongs to it, under which wording that was confirmed. */
export function ConceptCard({ card, onChanged }: { card: Card; onChanged: () => void }) {
  const { t } = useTranslation();
  const a = card.attrs as ConceptFields & { axis: Axis; version?: number; generated_by?: string; model?: string };
  const version = a.version ?? 1;
  const [draft, setDraft] = useState<ConceptFields | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [more, setMore] = useState<EdgeView[]>([]);
  const waiting = useLoad(() => api.review("concept"), [card.id, card]);
  const open = (waiting.data?.items ?? []).filter((i) => i.payload.concept === card.key).reduce((n, i) => n + (i.payload.members as unknown[]).length, 0);
  const edges = [...(card.edges.has_concept ?? []), ...more].filter((e) => e.direction === "in" && e.status !== "rejected");
  const total = card.edge_counts?.has_concept ?? edges.length;
  async function run(op: string, payload: Record<string, unknown>) {
    try {
      await api.decide(op, payload);
      setDraft(null);
      setErr(null);
      setMore([]);
      onChanged();
    } catch (e) {
      setErr(errorText(e, t));
    }
  }
  return (
    <section className="card stack-sm concept-card">
      <div className="row wrap small"><span className="pill" style={{ marginLeft: 0 }}>{t(`concept.axis.${a.axis}`)}</span>
        <span className="muted">{t("concept.version", { n: version })} · {t(a.generated_by === "model" ? "concept.by_model" : "concept.by_user", { model: a.model ?? "" })}</span>
        <span className="grow" />
        <a href={href(`search?concept=${enc(card.key)}`)}>{t("concept.in_search")} →</a></div>
      {draft ? (
        <>
          <ConceptWords d={draft} set={setDraft} named={false} axis={a.axis} />
          <p className="hint">{t("concept.edit_effect")}</p>
          <div className="row"><button className="primary" onClick={() => run("edit_concept", { key: card.key, ...clean(draft) })}>{t("edit.save")}</button><button onClick={() => setDraft(null)}>{t("edit.cancel")}</button></div>
        </>
      ) : (
        <>
          <p>{a.definition ?? <span className="muted">{t("concept.no_definition")}</span>}</p>
          <Rules c={a} />
          <div><button type="button" className="link" style={{ paddingLeft: 0 }} onClick={() => setDraft({ ...clean(a) })}>{t("concept.edit")}</button></div>
        </>
      )}
      {err && <div className="notice error small">{err}</div>}
      <h3>{t("concept.members_n", { n: edges.length })}</h3>
      {open > 0 && <p className="small"><a href={href("review?kind=concept")}>{t("concept.to_confirm", { n: open })} →</a></p>}
      {!edges.length && <p className="muted small">{t("concept.no_members_yet")}</p>}
      <ul className="plain related">
        {edges.map((e) => (
          <li key={e.id} className="row wrap"><span className="grow"><TypeBadge type={e.other.type} /> <EntityLink e={e.other} />
            {((e.attrs.version as number | undefined) ?? 1) < version && <span className="pill warn" title={t("concept.older_hint")}>{t("concept.older")}</span>}</span>
            {((e.attrs.version as number | undefined) ?? 1) < version && <button type="button" className="link small" onClick={() => run("tag_concept", { concept: card.key, add: [e.other.key] })}>{t("concept.still")}</button>}
            <button type="button" className="link danger small" onClick={() => run("tag_concept", { concept: card.key, reject: [e.other.key] })}>{t("concept.remove")}</button></li>
        ))}
      </ul>
      {total > (card.edges.has_concept?.length ?? 0) + more.length && (
        <button type="button" className="link small" onClick={() => api.entityEdges(card.id, "has_concept", (card.edges.has_concept?.length ?? 0) + more.length).then((r) => setMore([...more, ...r.edges]))}>
          {t("common.show_more", { n: total - (card.edges.has_concept?.length ?? 0) - more.length })}</button>)}
    </section>
  );
}

/** Put an asset under a shared idea by hand: one that exists, or a new one. */
export function AddToConcept({ card, onDone }: { card: Card; onDone: (text: string, ok: boolean) => void }) {
  const { t } = useTranslation();
  const [axis, setAxis] = useState<Axis>("pattern");
  const [name, setName] = useState("");
  const list = useLoad(() => api.concepts(), [card]);
  const here = list.data?.axes[axis].concepts ?? [];
  const known = here.find((c) => c.name.toLowerCase() === name.trim().toLowerCase());
  async function add() {
    try {
      const r = await (known ? api.decide("tag_concept", { concept: known.key, add: [card.key] })
        : api.decide("create_concept", { axis, name: name.trim(), members: [card.key] }));
      setName("");
      onDone(t("edit.done", { id: r.id }), true);
    } catch (e) {
      onDone(errorText(e, t), false);
    }
  }
  return (
    <div className="row wrap">
      <select value={axis} onChange={(e) => setAxis(e.target.value as Axis)} aria-label={t("concept.kind")}>{AXES.map((x) => <option key={x} value={x}>{t(`concept.axis.${x}`)}</option>)}</select>
      <input className="grow" list={`concepts-${card.id}`} value={name} onChange={(e) => setName(e.target.value)} placeholder={t("concept.add_placeholder")} />
      <datalist id={`concepts-${card.id}`}>{here.map((c) => <option key={c.key} value={c.name} />)}</datalist>
      <button type="button" disabled={!name.trim()} onClick={add}>{t(name.trim() && !known ? "concept.add_new" : "concept.add")}</button>
    </div>
  );
}

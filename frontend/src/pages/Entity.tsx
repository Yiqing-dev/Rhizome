// SPDX-License-Identifier: Apache-2.0
import { Fragment, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, ApiError, errorText, type Card, type DocumentView, type EdgeView, type ExportView, type ReadRun } from "../api";
import { AddToConcept, ConceptCard } from "../components/ConceptPanel";
import { Bases, EvidencePill, strongest } from "../components/DiscoveryReview";
import { Documents } from "../components/Documents";
import { ClaimBalance, EdgeActions } from "../components/Evidence";
import LocalGraph from "../components/LocalGraph";
import { ReadingComparison } from "../components/ReadingComparison";
import { CardOffer, Derive, OriginBadge, PaperStatements } from "../components/Statements";
import { EntityLink, Loading, TypeBadge, edgeToken } from "../components/common";
import { useLoad } from "../hooks";
import { fmtDate } from "../i18n";
import { href } from "../router";

const NO_DOCS: DocumentView[] = [];
const EDGE_ORDER = ["about", "applicable_to", "proposes", "uses", "produces", "evaluates", "supports", "contradicts", "records",
  "extends", "cites", "is_a", "of_organism", "of_modality", "relates_to", "has_concept", "solves", "validates", "complements", "shares_assumption",
  "violates_assumption", "alternative_to", "generalizes", "inspired_by", "requires", "explains"];
const SHAREABLE = ["dataset", "method", "idea", "claim", "observation"]; // what can stand under a concept

/** Corrections as human decisions (each one listed under Decisions, where it can be undone). */
function EditMenu({ card, onDone }: { card: Card; onDone: () => void }) {
  const { t } = useTranslation();
  const [name, setName] = useState("");
  const [alias, setAlias] = useState("");
  const [into, setInto] = useState("");
  const [cands, setCands] = useState<{ key: string; name: string }[]>([]);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  async function run(op: string, payload: Record<string, unknown>, confirmText?: string) {
    if (confirmText && !window.confirm(confirmText)) return;
    try {
      const r = await api.decide(op, payload);
      setMsg({ ok: true, text: t(r.rebuild_job ? "edit.done_rebuild" : "edit.done", { id: r.id }) });
      setName(""); setAlias(""); setInto("");
      onDone();
    } catch (e) {
      setMsg({ ok: false, text: String((e as ApiError).detail ?? e) });
    }
  }
  async function suggest(q: string) {
    setInto(q);
    if (q.trim().length < 2) return setCands([]);
    const r = await api.search(q, { types: card.type, limit: 8 }).catch(() => ({ results: [] }));
    setCands(r.results.filter((h: any) => h.key !== card.key).map((h: any) => ({ key: h.key, name: h.name })));
  }
  return (
    <details className="edit-menu">
      <summary>{t("edit.title")}</summary>
      <div className="row wrap">
        <input className="grow" value={name} onChange={(e) => setName(e.target.value)} placeholder={t("edit.rename_placeholder")} />
        <button disabled={!name.trim()} onClick={() => run("rename", { key: card.key, name: name.trim() })}>{t("edit.rename")}</button>
      </div>
      <div className="row wrap">
        <input className="grow" value={alias} onChange={(e) => setAlias(e.target.value)} placeholder={t("edit.alias_placeholder")} />
        <button disabled={!alias.trim()} onClick={() => run("add_alias", { key: card.key, alias: alias.trim() })}>{t("edit.alias")}</button>
      </div>
      <div className="row wrap">
        <input className="grow" list={`merge-${card.id}`} value={into} onChange={(e) => suggest(e.target.value)} placeholder={t("edit.merge_placeholder")} />
        <datalist id={`merge-${card.id}`}>{cands.map((c) => <option key={c.key} value={c.key}>{c.name}</option>)}</datalist>
        <button disabled={!into.trim()} onClick={() => run("merge", { from: card.key, into: into.trim() }, t("edit.merge_confirm", { into: into.trim() }))}>{t("edit.merge")}</button>
      </div>
      {SHAREABLE.includes(card.type) && card.status !== "rejected" && <AddToConcept card={card} onDone={(text, ok) => { setMsg({ ok, text }); if (ok) onDone(); }} />}
      <div className="row wrap">
        {card.type === "work"
          ? <button className="danger" onClick={() => run("retract", { work: card.key }, t("edit.retract_confirm"))}>{t("edit.retract")}</button>
          : card.status !== "rejected" && <button className="danger" onClick={() => run("reject_entity", { key: card.key }, t("edit.reject_confirm"))}>{t("edit.reject")}</button>}
        <a className="small" href={href("decisions")}>{t("decisions.title")} →</a>
      </div>
      {msg && <div className={`notice ${msg.ok ? "ok" : "error"}`}>{msg.text}</div>}
    </details>
  );
}

function EdgeGroups({ card, onChanged }: { card: Card; onChanged: () => void }) {
  const { t } = useTranslation();
  const [extra, setExtra] = useState<Record<string, EdgeView[]>>({});
  const groups = Object.entries(card.edges)
    .filter(([type]) => !(card.balance && (type === "supports" || type === "contradicts")) && !(card.type === "concept" && type === "has_concept"))  // shown above
    .sort(([a], [b]) => EDGE_ORDER.indexOf(a) - EDGE_ORDER.indexOf(b))
    .map(([type, edges]) => [type, [...edges, ...(extra[type] ?? [])]] as [string, EdgeView[]]);
  async function more(type: string, have: number) {
    const r = await api.entityEdges(card.id, type, have);
    setExtra({ ...extra, [type]: [...(extra[type] ?? []), ...r.edges.filter((e) => !card.edges[type].some((x) => x.id === e.id))] });
  }
  if (!groups.length) return null;
  return (
    <div className="edge-groups">
      {groups.map(([type, edges]) => (
        <section key={type} className="edge-group" style={{ "--ec": edgeToken(type) } as React.CSSProperties}>
          <header><i className="dot" /><b>{t(`edge.${type}`)}</b><span className="n">{card.edge_counts?.[type] ?? edges.length}</span></header>
          <ul>
            {edges.map((e: EdgeView) => (
              <li key={e.id} className={e.status === "rejected" ? "rejected" : ""}>
                <span className="arrow">{e.direction === "out" ? "→" : "←"}</span>
                <span>
                  <TypeBadge type={e.other.type} /> <EntityLink e={e.other} />
                  {e.evidence && !e.attrs?.bases ? <> · <span className="evidence">{e.evidence}</span></> : null}
                  {e.attrs?.evidence_type ? <span className="pill">{t(`evidence.${e.attrs.evidence_type}`)}</span> : null}
                  {e.attrs?.logic_jump ? <span className="pill warn">{t("paper.logic_jump")}</span> : null}
                  {e.attrs?.strength ? <span className={`pill s-${e.attrs.strength}`}>{t(`strength.${e.attrs.strength}`)}</span> : null}
                  {e.attrs?.boundary ? <span className="muted small"> · {String(e.attrs.boundary)}</span> : null}
                  {e.attrs?.origin === "user" && !e.attrs.bases ? <span className="pill user">{t("origin.user")}</span> : null}
                  {e.attrs.bases ? <EvidencePill s={strongest(e.attrs.bases)} /> : null}
                  {e.status !== "auto" ? <span className="pill">{t(`status.${e.status}`)}</span> : null}
                  <Bases e={e} />
                </span>
                <EdgeActions src={e.direction === "out" ? card.key : e.other.key} dst={e.direction === "out" ? e.other.key : card.key} type={e.type} status={e.status} onChanged={onChanged} />
              </li>
            ))}
          </ul>
          {(card.edge_counts?.[type] ?? 0) > edges.length && (
            <button className="link" onClick={() => more(type, edges.length)}>
              {t("common.show_more", { n: (card.edge_counts?.[type] ?? 0) - edges.length })}</button>
          )}
        </section>
      ))}
    </div>
  );
}

function PaperCard({ card, onChanged }: { card: Card; onChanged: () => void }) {
  const { t, i18n } = useTranslation();
  const [showRaw, setShowRaw] = useState<number | null>(null);
  const a = card.attrs;
  const doi = card.work?.dois?.[0];
  return (
    <div className="stack">
      {card.attrs.suspect_ids?.length ? <div className="notice warn">{t("paper.suspect", { ids: card.attrs.suspect_ids.join(", ") })}</div> : null}
      {(a.authors?.length || a.abstract || doi || a.oa_url || a.url || a.paper_types?.length) ? (
        <section className="card" style={{ padding: "0.9rem 1.1rem" }}>
          <div className="row wrap small">
            {(a.paper_types ?? []).map((x: string) => <span key={x} className="pill" style={{ marginLeft: 0 }}>{t(`paper_type.${x}`, { defaultValue: x })}</span>)}
            {doi ? <a href={`https://doi.org/${doi}`} target="_blank" rel="noreferrer">{t("paper.doi")}</a> : null}
            {a.oa_url ? <a href={a.oa_url} target="_blank" rel="noreferrer">{t("paper.open_access")}</a> : null}
            {a.url && a.url !== a.oa_url ? <a href={a.url} target="_blank" rel="noreferrer">{t("paper.link")}</a> : null}
          </div>
          {a.authors?.length ? <p className="muted small">{a.authors.slice(0, 12).join(", ")}{a.authors.length > 12 ? " …" : ""}</p> : null}
          {a.abstract ? <details><summary>{t("paper.abstract")}</summary><p className="abstract">{a.abstract}</p></details> : null}
        </section>
      ) : null}
      {(card.exports ?? []).map((ex) => (ex.scope === "supplement"
        ? <Supplement key={ex.extraction_id} card={card} ex={ex} onChanged={onChanged} />
        : <section className="card export" key={ex.extraction_id}>
          <div className="export-head">
            <span className={`pill ${ex.depth === "deep" ? "ok" : ""}`} style={{ marginLeft: 0 }}>{t(`depth.${ex.depth}`)}</span>
            <span className="muted small">{fmtDate(ex.created_at, i18n.language)}{ex.prompt_version ? ` · ${ex.prompt_version}` : ""}</span>
            {ex.has_pdf ? <span className="pill">PDF</span> : null}
          </div>
          <ol className="tldr">{ex.tldr.map((x, i) => <li key={i}>{x}</li>)}</ol>
          {ex.report ? (
            <details className="report">
              <summary>{t("paper.report")}{ex.reader?.model ? <span className="muted small"> · {ex.reader.model}</span> : null}</summary>
              <pre className="report-text">{ex.report}</pre>
            </details>
          ) : null}
          {readingsOf(card, ex).map((r) => <ReadingComparison key={r.run_id} run={r} />)}
          {ex.user_insights.length ? (<>
            <div className="section-label">{t("paper.your_view")}</div>
            <div className="stack-sm">{ex.user_insights.map((u, i) => <Insight key={i} u={u} onChanged={onChanged} />)}</div>
          </>) : null}
          {ex.claims.length ? (<>
            <div className="section-label">{t("paper.logic")}</div>
            <div className="claims">{ex.claims.map((c, i) => (
              <div key={i} className="claim">
                {c.text}
                <div className="tags">
                  <span className="evidence">{c.evidence}</span>
                  <span className="pill">{t(`evidence.${c.evidence_type}`)}</span>
                  {c.logic_jump ? <span className="pill warn">{t("paper.logic_jump")}</span> : null}
                  {c.boundary ? <span className="muted small">· {c.boundary}</span> : null}
                </div>
              </div>))}</div>
          </>) : null}
          {ex.observations.length ? (<>
            <div className="section-label">{t("paper.observations")}</div>
            <div className="claims">{ex.observations.map((o, i) => (
              <div key={i} className="claim">
                {o.entity_id ? <a href={href(`entity/${o.entity_id}`)}>{o.text}</a> : o.text}
                <div className="tags">
                  <span className="evidence">{o.evidence}</span>
                  <OriginBadge origin={o.origin} />
                  {o.context ? <span className="muted small">· {o.context}</span> : null}
                </div>
                {o.significance ? <div className="tags small">{o.significance}<OriginBadge origin={o.interpretation_origin} /></div> : null}
              </div>))}</div>
          </>) : null}
          {ex.issues.length ? (<>
            <div className="section-label">{t("paper.issues")}</div>
            <ul className="issues">{ex.issues.map((x, i) => (
              <li key={i}><span className={`pill ${x.severity === "minor" ? "" : "warn"}`} style={{ marginLeft: 0 }}>{t(`severity.${x.severity}`)}</span>
                {x.location ? <span className="evidence"> {x.location} </span> : " "}{x.text}
                {x.test ? <span className="muted small"> — {x.test}</span> : null}</li>))}</ul>
          </>) : null}
          {ex.without_cards && ex.sha ? <CardOffer work={card.key} sha={ex.sha} /> : null}
          <div>
            <button className="link" style={{ paddingLeft: 0 }} onClick={() => setShowRaw(showRaw === ex.extraction_id ? null : ex.extraction_id)}>
              {showRaw === ex.extraction_id ? t("paper.raw_hide") : t("paper.raw")}
            </button>
          </div>
          {showRaw === ex.extraction_id && <pre className="raw">{ex.raw}</pre>}
        </section>
      ))}
      <Documents workId={card.id} initial={card.documents ?? NO_DOCS} onChanged={onChanged} />
    </div>
  );
}

function AssetAttrs({ card }: { card: Card }) {
  const { t } = useTranslation();
  const hidden = new Set(["id", "tldr", "rxf_extraction", "transfer", "links", "links_unresolved", "verified", "weight", "origin", "edited", "original_text", "context"]);
  const rows = Object.entries(card.attrs).filter(([k, v]) => !hidden.has(k) && v !== null && typeof v !== "object");
  if (!rows.length && !card.attrs.transfer && card.aliases.length <= 1) return null;
  return (
    <section className="card" style={{ padding: "0.9rem 1.1rem" }}>
      <dl className="attrs">
        {rows.map(([k, v]) => (<Fragment key={k}><dt>{t(`attr.${k}`, { defaultValue: k })}</dt><dd>{String(v)}</dd></Fragment>))}
        {card.attrs.transfer && (<><dt>{t("asset.transfer")}</dt>
          <dd>{t(`transfer.${card.attrs.transfer.type}`)}{card.attrs.transfer.to ? ` → ${card.attrs.transfer.to}` : ""}
            {card.attrs.transfer.barrier ? <span className="muted"> · {card.attrs.transfer.barrier}</span> : null}</dd></>)}
        {card.aliases.length > 1 && (<><dt>{t("asset.aliases")}</dt><dd>{card.aliases.map((a) => a.alias).join(" · ")}</dd></>)}
      </dl>
    </section>
  );
}

/** The readings an export comes from. A library recovered from its raw files has no list of runs, but the
 * export still names its own. */
function readingsOf(card: Card, ex: ExportView): Pick<ReadRun, "run_id" | "mode" | "only" | "reduced">[] {
  const own = (card.readings ?? []).filter((r) => r.extraction_id === ex.extraction_id);
  const runs = own.length || !ex.reader?.run_id ? own : [{ run_id: ex.reader.run_id, mode: ex.reader.mode ?? "legacy", only: null, reduced: null }];
  return runs.filter((r) => r.mode === "open" || r.mode === "dual");  // the others wrote the report shown above
}

/** Entries added to a paper after its export: by an answer in the review queue, or by a later look. */
function Supplement({ card, ex, onChanged }: { card: Card; ex: ExportView; onChanged: () => void }) {
  const { t, i18n } = useTranslation();
  const [err, setErr] = useState<string | null>(null);
  async function withdraw() {
    if (!window.confirm(t("paper.added_withdraw_confirm"))) return;
    try {
      await api.decide("retract", { work: card.key, extraction_ids: [ex.extraction_id] });
      onChanged();
    } catch (e) {
      setErr(errorText(e, t));
    }
  }
  return (
    <section className="card export">
      <div className="export-head">
        <span className="pill" style={{ marginLeft: 0 }}>{t("paper.added")}</span>
        <span className="muted small">{fmtDate(ex.created_at, i18n.language)}</span>
        <button type="button" className="link danger small" onClick={withdraw}>{t("paper.added_withdraw")}</button>
      </div>
      <ul className="plain">{(ex.added ?? []).map((a) => (
        <li key={a.path}><TypeBadge type={a.type} /> <a href={href(`entity/${a.entity_id}`)}>{a.name}</a>
          {a.evidence ? <> · <span className="evidence">{a.evidence}</span></> : null}</li>))}</ul>
      {err && <div className="notice error">{err}</div>}
    </section>
  );
}

/** One of your insights from an export: the current wording (editable in place; the export text
 * stays as written) with a link to the idea it became. */
function Insight({ u, onChanged }: { u: ExportView["user_insights"][number]; onChanged: () => void }) {
  const { t } = useTranslation();
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(u.name ?? u.text);
  const [err, setErr] = useState<string | null>(null);
  async function save() {
    if (!u.key || !text.trim() || text.trim() === (u.name ?? u.text)) { setEditing(false); return; }
    try {
      await api.decide("edit_text", { key: u.key, text: text.trim() });
      setEditing(false);
      onChanged();
    } catch (e) {
      setErr(errorText(e, t));
    }
  }
  if (editing) {
    return (
      <div className="user-insight">
        <textarea rows={3} value={text} onChange={(e) => setText(e.target.value)} style={{ width: "100%" }} />
        <div className="row small">
          <button className="primary" onClick={save}>{t("edit.save")}</button>
          <button onClick={() => { setEditing(false); setText(u.name ?? u.text); }}>{t("edit.cancel")}</button>
          {err && <span className="error">{err}</span>}
        </div>
      </div>
    );
  }
  return (
    <div className="user-insight">
      {u.entity_id ? <a href={href(`entity/${u.entity_id}`)}>{u.name ?? u.text}</a> : u.text}
      {u.edited ? <span className="muted small" title={u.text}> · {t("edit.edited")}</span> : null}
      {u.key ? <button className="ghost small" title={t("edit.insight")} onClick={() => setEditing(true)} style={{ marginLeft: "0.4rem" }}>✎</button> : null}
    </div>
  );
}

/** The entity's name in the interface language when the canonical one is in the other (the
 * zh/en alias language the exports carry finally shows). */
function otherName(c: Card, lng: string): string | null {
  const want = lng.startsWith("zh") ? "zh" : "en";
  const hasCjk = /[\u4e00-\u9fff]/.test(c.name);
  if ((want === "zh") === hasCjk) return null;
  const alt = c.aliases.find((a) => a.lang === want && a.alias !== c.name);
  return alt ? alt.alias : null;
}

export default function EntityPage({ id }: { id: number }) {
  const { t, i18n } = useTranslation();
  const card = useLoad(() => api.entity(id), [id]);
  const related = useLoad(() => api.related(id), [id]);
  const c = card.data;
  useEffect(() => { if (c) document.title = `${c.name} · ${t("app.name")}`; }, [c, t]);
  return (
    <div className="stack">
      <Loading error={card.error} loading={card.loading && !c} skeleton="entity" />
      {c && (
        <>
          <header className="entity-head">
            <div className="row wrap">
              <TypeBadge type={c.type} />
              {c.status === "candidate" ? <span className="pill">{t("status.candidate")}</span> : null}
              {c.status === "rejected" ? <span className="pill warn">{t("status.rejected")}</span> : null}
              {c.attrs.origin === "user" ? <span className="pill user">{t("origin.user")}</span> : null}
              {c.attrs.verified === "verified" ? <span className="pill ok">{t("asset.verified")}</span> : null}
            </div>
            <h1>{c.name}</h1>
            {otherName(c, i18n.language) && <p className="muted" style={{ margin: "-0.2rem 0 0.3rem" }}>{otherName(c, i18n.language)}</p>}
            <div className="idline">
              {c.work?.year ? <span>{c.work.year}</span> : null}
              {c.work?.dois?.map((d) => <span key={d}>{t("paper.doi")} <code>{d}</code></span>)}
              {c.work ? <span>{t("paper.tier", { tier: c.work.tier })}</span> : null}
              {c.external_id && c.type !== "work" ? <span>{t("asset.external_id")} <code>{c.external_id}</code></span> : null}
              {c.attrs.venue ? <span>{c.attrs.venue}</span> : null}
            </div>
          </header>
          {c.type === "work" ? <PaperCard card={c} onChanged={() => card.reload()} />
            : c.type === "concept" ? <ConceptCard key={c.id} card={c} onChanged={card.reload} /> : <AssetAttrs card={c} />}
          {c.id === id && <PaperStatements card={c} onChanged={card.reload} />}
          {c.type === "observation" && c.id === id ? <Derive key={c.key} card={c} onDone={card.reload} /> : null}
          <EditMenu card={c} onDone={card.reload} />
          {c.id === id && <ClaimBalance card={c} onChanged={card.reload} />}
          <LocalGraph center={c.id} version={c} />
          <div className="two-col">
            <EdgeGroups card={c} onChanged={card.reload} />
            <div className="stack">
              <section className="stack-sm">
                <h3>{t("entity.related")}</h3>
                {related.loading && !related.data && <p className="muted small">{t("common.loading")}</p>}
                {related.data && related.data.related.length === 0 && <p className="muted small">{t("entity.no_related")}</p>}
                <ul className="related">
                  {(related.data?.related ?? []).filter((r: any) => !(c.edges.has_concept ?? []).some((e) => e.other.id === r.id)).map((r: any) => (
                    <li key={r.work_id ?? r.id}>
                      <a href={href(`entity/${r.work_id ?? r.id}`)}>{r.title ?? r.name}</a>
                      {r.via ? (
                        <div className="via">
                          {Array.from(new Map<string, any>(r.via.map((v: any) => [v.dimension + v.theirs, v])).values()).slice(0, 3).map((v: any, i: number) => (
                            <span key={i}><TypeBadge type={v.dimension} /> {v.theirs}</span>
                          ))}
                        </div>
                      ) : r.type ? <div className="via"><TypeBadge type={r.type} /></div> : null}
                    </li>
                  ))}
                </ul>
              </section>
            </div>
          </div>
        </>
      )}
    </div>
  );
}

// SPDX-License-Identifier: Apache-2.0
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, errorText, isPassage, type IndexStatus, type SearchPage as Page, type SearchResult, type SearchScope } from "../api";
import { EmptyState, HitRow, Loading } from "../components/common";
import { PassageRow } from "../components/SourceExcerpt";
import { SearchIcon } from "../components/icons";
import { go } from "../router";

const TYPES = ["work", "dataset", "method", "idea", "claim", "observation", "topic"];
const ROLES = ["", "proposes", "uses", "produces", "evaluates", "supports", "contradicts", "records"];
const PAGE = 20;
const ADVANCED = ["organism", "modality", "year_min", "year_max", "edge_type", "logic_jump", "no_topic"];
const SCOPES: SearchScope[] = ["assets", "reports", "source", "all"];
const ROLES_IN: Record<SearchScope, string[]> = {
  assets: [], reports: ["report", "open_report"], source: ["main", "supplement"], all: ["report", "open_report", "main", "supplement"],
};

/** What the search could not look at, so that no hits is not read as "not in there". */
function IndexNotes({ scope, index }: { scope: SearchScope; index: IndexStatus }) {
  const { t } = useTranslation();
  const n = (...states: string[]) => ROLES_IN[scope].reduce((sum, role) =>
    sum + Object.entries(index.documents[role as keyof IndexStatus["documents"]] ?? {})
      .filter(([st]) => !states.length || states.includes(st)).reduce((a, [, k]) => a + (k ?? 0), 0), 0);
  const notes: string[] = [];
  if (index.records === "missing") notes.push(t("source.index_missing"));
  if (index.records === "partial") notes.push(t("source.index_partial"));
  if (scope !== "assets" && index.records !== "missing") {
    if (!n()) notes.push(t("docs.none_here"));
    if (n("pending")) notes.push(t("source.index_pending", { n: n("pending") }));
    if (n("not_synced")) notes.push(t("source.index_not_synced", { n: n("not_synced") }));
    const unread = n("needs_ocr", "unsupported", "encrypted", "damaged", "missing", "error");
    if (unread) notes.push(t("source.index_unread", { n: unread }));
  }
  if (index.without_vector) notes.push(t("source.index_words_only", { n: index.without_vector }));
  return notes.length ? <ul className="plain small muted index-notes">{notes.map((x) => <li key={x}>{x}</li>)}</ul> : null;
}

/** The query without paging: the page is keyed on it (App.tsx), so a top-bar search remounts the
 * form with the new values, while "load more" only changes the offset. */
export function searchKey(query: URLSearchParams): string {
  const p = new URLSearchParams(query);
  p.delete("offset");
  return p.toString();
}

export default function SearchPage({ query }: { query: URLSearchParams }) {
  const { t } = useTranslation();
  const [form, setForm] = useState(() => {
    const f = Object.fromEntries(query.entries()) as Record<string, string>;
    delete f.offset;
    return f;
  });
  const q = (query.get("q") ?? "").trim();
  const params = Object.fromEntries(query.entries());
  const offset = Number(params.offset ?? 0) || 0;
  const browsing = !q && !!params.types;  // tiles on the home page: list everything of a type
  const scope = (SCOPES as string[]).includes(params.scope) ? (params.scope as SearchScope) : "assets";
  const passagesOnly = scope === "reports" || scope === "source";  // what kind of asset does not apply to them
  const [items, setItems] = useState<SearchResult[]>([]);
  const [page, setPage] = useState<Omit<Page, "results"> | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!(q || browsing)) { setItems([]); setPage(null); return; }
    let live = true;
    setLoading(true);
    api.searchIn(scope, q, { ...params, limit: PAGE, offset })
      .then((r) => {
        if (!live) return;
        setItems((prev) => (offset > 0 ? [...prev, ...r.results] : r.results));
        setPage(r);
        setError(null);
      })
      .catch((e) => live && setError(errorText(e, t)))
      .finally(() => live && setLoading(false));
    return () => { live = false; };
  }, [query.toString()]);  // eslint-disable-line react-hooks/exhaustive-deps
  const set = (k: string, v: string) => setForm((f) => ({ ...f, [k]: v }));
  const pick = (s: SearchScope) => {
    const next: Record<string, string> = { ...form, scope: s === "assets" ? "" : s };
    if (s === "reports" || s === "source") delete next.types;
    go("search", next);
  };
  const types = (form.types ?? "").split(",").filter(Boolean);
  const toggleType = (ty: string) => set("types", (types.includes(ty) ? types.filter((x) => x !== ty) : [...types, ty]).join(","));
  const n = items.length;
  const countLabel = page?.total !== undefined
    ? t("search.results_of", { n, total: page.total })
    : page?.has_more ? t("search.results_more", { n }) : t("search.results_count", { n });

  return (
    <div className="stack">
      <form className="filters" onSubmit={(e) => { e.preventDefault(); go("search", form); }}>
        <div className="row">
          <div className="searchbar grow" style={{ boxShadow: "none" }}>
            <input value={form.q ?? ""} onChange={(e) => set("q", e.target.value)} placeholder={t("search.placeholder")} autoFocus />
            <button type="submit" className="primary"><SearchIcon />{t("search.go")}</button>
          </div>
        </div>
        <div className="segmented scopes" role="group" aria-label={t("search.scope")}>
          {SCOPES.map((s) => (
            <button key={s} type="button" className={scope === s ? "active" : ""} aria-pressed={scope === s} onClick={() => pick(s)}>{t(`search.scope_${s}`)}</button>
          ))}
        </div>
        {!passagesOnly && <div className="row wrap">
          {TYPES.map((ty) => (
            <label key={ty} className={`chip t-${ty} ${types.includes(ty) ? "on" : ""}`}>
              <input type="checkbox" checked={types.includes(ty)} onChange={() => toggleType(ty)} />
              {t(`type.${ty}`)}
            </label>
          ))}
        </div>}
        <details className="disclosure inline" open={ADVANCED.some((k) => !!form[k])}>
          <summary>{t("search.more_filters")}</summary>
        <div className="row wrap">
          <input value={form.organism ?? ""} onChange={(e) => set("organism", e.target.value)} placeholder={t("search.organism")} />
          <input value={form.modality ?? ""} onChange={(e) => set("modality", e.target.value)} placeholder={t("search.modality")} />
          <input type="number" value={form.year_min ?? ""} onChange={(e) => set("year_min", e.target.value)} placeholder={t("search.year_min")} />
          <input type="number" value={form.year_max ?? ""} onChange={(e) => set("year_max", e.target.value)} placeholder={t("search.year_max")} />
          <select value={form.edge_type ?? ""} onChange={(e) => set("edge_type", e.target.value)}>
            {ROLES.map((r) => <option key={r} value={r}>{r ? t(`edge.${r}`) : t("search.any_role")}</option>)}
          </select>
          {!passagesOnly && (
            <select value={form.logic_jump ?? ""} onChange={(e) => set("logic_jump", e.target.value)} aria-label={t("paper.logic_jump")}>
              <option value="">{t("search.any_claim")}</option>
              <option value="true">{t("search.with_jump")}</option>
              <option value="false">{t("search.without_jump")}</option>
            </select>
          )}
          <label className={`chip ${form.no_topic ? "on" : ""}`}>
            <input type="checkbox" checked={!!form.no_topic} onChange={(e) => set("no_topic", e.target.checked ? "true" : "")} />{t("search.no_topic")}
          </label>
        </div>
        </details>
      </form>
      <Loading error={error} loading={loading && !items.length} />
      {page && (q || browsing) && (
        <div className="row between">
          <span className="muted small">{countLabel}</span>
        </div>
      )}
      {page?.index && q && <IndexNotes scope={scope} index={page.index} />}
      {page && (n
        ? <ul className="hits">{items.map((h) => (isPassage(h) ? <PassageRow key={h.result_key} h={h} /> : <HitRow key={h.result_key ?? h.id} h={h} />))}</ul>
        : q || browsing ? <EmptyState title={t("common.no_results")} hint={t("search.empty_hint")} /> : null)}
      {page?.has_more && (
        <div className="row">
          <button disabled={loading} onClick={() => go("search", { ...params, offset: String(n) })}>{t("search.load_more")}</button>
        </div>
      )}
    </div>
  );
}

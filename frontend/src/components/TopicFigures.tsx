// SPDX-License-Identifier: Apache-2.0
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, type TopicOverview } from "../api";
import { useLoad } from "../hooks";
import { href } from "../router";
import { useTip } from "./Tip";

/** Papers per year; a click on a year narrows the page to it. */
export function Timeline({ o, onYear }: { o: TopicOverview; onYear: (y: number | null) => void }) {
  const { t } = useTranslation();
  const tip = useTip();
  if (!o.timeline.length) return null;
  const parts: ("about" | "applicable")[] = o.scope === "all" ? ["about", "applicable"] : [o.scope];
  const by = new Map(o.timeline.map((y) => [y.year, y]));
  const from = o.timeline[0].year, to = o.timeline[o.timeline.length - 1].year;
  const years = Array.from({ length: to - from + 1 }, (_, i) => ({ year: from + i, about: 0, applicable: 0, ...by.get(from + i) }));
  const sum = (y: (typeof years)[number]) => parts.reduce((n, k) => n + y[k], 0);
  const max = Math.max(1, ...years.map(sum));
  const step = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000].find((s) => max / s <= 4) ?? max;
  const top = Math.ceil(max / step) * step;
  const every = Math.ceil(years.length / 8);
  const undated = parts.reduce((n, k) => n + o.undated[k], 0);
  return (
    <section className="card figure">
      <header><h2>{t("topic.by_year")}</h2></header>
      <div className="timeline" role="group" aria-label={t("topic.by_year")} style={{ maxWidth: 26 + years.length * 64 }}>
        <div className="grid" aria-hidden>
          {Array.from({ length: top / step + 1 }, (_, i) => <span key={i} style={{ bottom: `${(i * step / top) * 100}%` }}>{i * step}</span>)}
        </div>
        <div className="bars">
          {years.map((y, i) => (
            <button key={y.year} type="button" className={o.year !== null && o.year !== y.year ? "off" : ""} aria-pressed={o.year === y.year}
              disabled={!sum(y)} onClick={() => onYear(o.year === y.year ? null : y.year)}
              aria-label={`${y.year}: ${t("topic.n_works", { n: sum(y) })}`}
              {...tip.on(<><b>{y.year}</b>{parts.map((k) => <span key={k}>{y[k]} · {t(`topic.scope_${k}`)}</span>)}</>)}>
              <span className="col">{[...parts].reverse().map((k) => y[k] > 0 && <i key={k} className={k} style={{ height: `${(y[k] / top) * 100}%` }} />)}</span>
              <span className="tick">{i % every === 0 ? y.year : ""}</span>
            </button>
          ))}
        </div>
      </div>
      <footer className="small muted">
        {parts.length > 1 && parts.map((k) => <span key={k} className="key"><i className={k} />{t(`topic.scope_${k}`)}</span>)}
        <span>{t("topic.by_year_hint")}{undated > 0 ? ` ${t("claim.undated", { n: undated })}` : ""}</span>
      </footer>
      {tip.node}
    </section>
  );
}

const SHADES = [10, 20, 34, 64, 82];  // % ink; none in the middle, where neither text colour reads well

/** Methods × datasets seen in the same papers; a cell opens the papers behind it. */
export function MethodDataset({ id, o }: { id: number; o: TopicOverview }) {
  const { t } = useTranslation();
  const m = o.matrix;
  const [cell, setCell] = useState<{ method: number; dataset: number } | null>(null);
  useEffect(() => setCell(null), [id, o]);
  const papers = useLoad(() => cell ? api.topicPapers(id, [cell.method, cell.dataset], o.scope, o.year) : Promise.resolve(null), [cell]);
  if (!m.cells.length) return null;
  const at = new Map(m.cells.map((c) => [`${c.method}-${c.dataset}`, c.papers]));
  const max = Math.max(...m.cells.map((c) => c.papers));
  const shade = (n: number) => SHADES[max <= SHADES.length ? n - 1 + (max < 4 ? 1 : 0) : Math.ceil((n / max) * SHADES.length) - 1];
  const name = (l: { id: number; name: string }[], i: number) => l.find((x) => x.id === i)?.name ?? "";
  return (
    <section className="card figure">
      <header><h2>{t("topic.matrix")}</h2></header>
      <div className="matrix-wrap">
        <table className="matrix">
          <thead><tr>
            <th className="corner"><span className="muted small">{t("topic.matrix_corner")}</span></th>
            {m.datasets.map((d) => <th key={d.id} scope="col"><a href={href(`entity/${d.id}`)} title={`${d.name} · ${t("topic.n_works", { n: d.papers })}`}>{d.name}</a></th>)}
          </tr></thead>
          <tbody>
            {m.methods.map((r) => (
              <tr key={r.id}>
                <th scope="row"><a href={href(`entity/${r.id}`)} title={r.name}>{r.name}</a></th>
                {m.datasets.map((d) => {
                  const n = at.get(`${r.id}-${d.id}`) ?? 0;
                  if (!n) return <td key={d.id} />;
                  const on = cell?.method === r.id && cell.dataset === d.id;
                  return (
                    <td key={d.id}>
                      <button type="button" aria-pressed={on} onClick={() => setCell(on ? null : { method: r.id, dataset: d.id })}
                        title={`${r.name} × ${d.name}: ${t("topic.n_works", { n })}`} className={shade(n) > 50 ? "dark" : ""}
                        style={{ "--shade": `${shade(n)}%` } as React.CSSProperties}>{n}</button>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {cell && (
        <div className="cell-papers">
          <b>{name(m.methods, cell.method)} × {name(m.datasets, cell.dataset)}</b>
          <ul className="plain">
            {papers.data?.papers.map((p) => (
              <li key={p.id}><b>{p.year ?? "—"}</b> <a href={href(`entity/${p.id}`)}>{p.name}</a>{" "}
                <span className="muted small">{[cell.method, cell.dataset].map((k) => (p.roles[k] ?? []).map((r) => t(`edge.${r}`)).join(", ") + " " + (k === cell.method ? name(m.methods, k) : name(m.datasets, k))).join(" · ")}</span></li>
            ))}
          </ul>
          {papers.data && papers.data.total > papers.data.papers.length && <span className="muted small">+{papers.data.total - papers.data.papers.length}</span>}
        </div>
      )}
      <footer className="small muted">
        <span>{t("topic.matrix_hint")}{" "}
          {(m.total_methods > m.methods.length || m.total_datasets > m.datasets.length)
            && t("topic.matrix_part", { m: m.methods.length, mt: m.total_methods, d: m.datasets.length, dt: m.total_datasets })}</span>
      </footer>
    </section>
  );
}

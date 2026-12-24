// SPDX-License-Identifier: Apache-2.0
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, type GraphView } from "../api";
import { useLoad } from "../hooks";
import { ENTITY_TYPES } from "./colors";
import { RELATIONS, UNDIRECTED } from "./DiscoveryReview";
import { EntityLink, TypeBadge, entityHref } from "./common";
import { GraphIcon } from "./icons";

type Node = GraphView["nodes"][number];
type Edge = GraphView["edges"][number];
type Row = { y: number; node?: Node; head?: string; count?: number; more?: { group: string; n: number } };

const ROW = 26, HEAD = 26, GAP = 8;
/** Everything is two steps away through an organism or a modality: off until asked for. */
const HIDDEN = ["organism", "modality"];

function useWidth() {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(([e]) => setWidth(Math.floor(e.contentRect.width)));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  return [ref, width] as const;
}

/** One column: the nodes grouped by type, each group cut to `cap` rows until it is opened. */
function column(col: number, nodes: Node[], cap: number, open: Set<string>): { rows: Row[]; height: number } {
  const rows: Row[] = [];
  let y = 0;
  for (const type of ENTITY_TYPES) {
    const all = nodes.filter((n) => n.type === type);
    if (!all.length) continue;
    const group = `${col}:${type}`;
    const shown = open.has(group) || all.length <= cap + 1 ? all : all.slice(0, cap);
    rows.push({ y, head: type, count: all.length });
    y += HEAD;
    for (const node of shown) { rows.push({ y, node }); y += ROW; }
    if (shown.length < all.length) { rows.push({ y, more: { group, n: all.length - shown.length } }); y += ROW; }
    y += GAP;
  }
  return { rows, height: y };
}

/** The neighbourhood of an entity, read from left to right: the entity, what it is linked to, and
 * what shares the most of that with it. Selecting a node previews it and lists its own links. */
export default function LocalGraph({ center, version }: { center: number; version?: unknown }) {
  const { t } = useTranslation();
  const [root, setRoot] = useState(center);
  const [sel, setSel] = useState<number | null>(null);
  const [hover, setHover] = useState<number | null>(null);
  const [off, setOff] = useState<Set<string>>(new Set(HIDDEN));
  const [link, setLink] = useState("");
  const [open, setOpen] = useState<Set<string>>(new Set());
  const recentre = (id: number) => { setRoot(id); setSel(null); setHover(null); setLink(""); setOpen(new Set()); };
  useEffect(() => recentre(center), [center]);
  const graph = useLoad(() => api.neighbors(root, 2), [root, version]);
  const g = graph.data?.center === root ? graph.data : null;
  const direct = sel !== null && g !== null && g.nodes.some((n) => n.id === sel && n.hop === 1);
  const near = useLoad(() => (direct ? api.neighbors(sel, 1) : Promise.resolve(null)), [direct ? sel : null, version]);
  const own = direct && near.data?.center === sel ? near.data : null;
  const [ref, width] = useWidth();

  const view = useMemo(() => {
    if (!g) return null;
    const pass = (e: Edge) => !link || e.type === link;
    const edges = [...new Map([...g.edges, ...(own?.edges ?? [])].map((e) => [e.id, e])).values()].filter(pass);
    const links = new Map<number, Set<number>>();
    const join = (a: number, b: number) => { if (!links.has(a)) links.set(a, new Set()); links.get(a)!.add(b); };
    edges.forEach((e) => { join(e.src, e.dst); join(e.dst, e.src); });
    const first = g.nodes.filter((n) => n.hop === 1 && !off.has(n.type) && links.get(root)?.has(n.id));
    const ids = new Set(first.map((n) => n.id));
    const shared = (n: Node) => [...(links.get(n.id) ?? [])].filter((x) => ids.has(x));
    // when only a part is loaded, the server's count over all of them is the true one
    const count = (n: Node) => (g.has_more && !link ? n.links : shared(n).length);
    const second = own
      ? own.nodes.filter((n) => n.hop === 1 && n.id !== root && !ids.has(n.id) && !off.has(n.type) && links.get(sel!)?.has(n.id))
      : g.nodes.filter((n) => n.hop === 2 && !off.has(n.type) && count(n) > 0).sort((a, b) => count(b) - count(a));
    return { edges, links, first, second, shared, count };
  }, [g, own, link, off, root, sel]);

  const counts = useMemo(() => {
    const c: Record<string, number> = {};
    g?.nodes.forEach((n) => { if (n.id !== root) c[n.type] = (c[n.type] ?? 0) + 1; });
    return c;
  }, [g, root]);
  const linkTypes = useMemo(() => [...new Set(g?.edges.map((e) => e.type) ?? [])].sort(), [g]);
  const centre = g?.nodes.find((n) => n.id === root);
  const back = root !== center;

  // read from left to right; between two findings the way round matters: "→" from a to b, "←" the other way
  const way = (e: Edge, a: number) => (!RELATIONS.includes(e.type) ? "" : UNDIRECTED.includes(e.type) ? " ↔" : e.src === a ? " →" : " ←");
  const between = (a: number, b: number) =>
    [...new Set((view?.edges ?? []).filter((e) => (e.src === a && e.dst === b) || (e.src === b && e.dst === a)).map((e) => t(`edge.${e.type}`) + way(e, a)))].join(" · ");

  let drawing = null;
  if (view && centre && width > 0) {
    const wide = width > 620;
    const w0 = wide ? 132 : 14, gapA = wide ? 56 : 26, gapB = wide ? 88 : 48;
    const w = (width - w0 - gapA - gapB) / 2;
    const xs = [0, w0 + gapA, w0 + gapA + w + gapB];
    const cols = [column(1, view.first, 10, open), column(2, view.second, own ? 10 : 5, open)];
    const height = Math.max(120, cols[0].height, cols[1].height);
    const rootY = Math.min(cols[0].height / 2, 240) || 40;
    const at = new Map<number, { col: number; y: number }>([[root, { col: 0, y: rootY }]]);
    cols.forEach((c, i) => c.rows.forEach((r) => { if (r.node) at.set(r.node.id, { col: i + 1, y: r.y + ROW / 2 }); }));
    const focus = hover ?? sel;
    const lit = focus === null || !at.has(focus) ? null : new Set([focus, ...(view.links.get(focus) ?? [])]);
    const paths = view.edges.map((e) => {
      const a = at.get(e.src), b = at.get(e.dst);
      if (!a || !b) return null;
      const [l, r] = a.col <= b.col ? [a, b] : [b, a];
      const on = focus !== null && (e.src === focus || e.dst === focus);
      if (l.col === r.col && !on) return null;  // links inside a column show when one end is looked at
      const x1 = l.col === 0 ? w0 : xs[l.col] + w + 4, x2 = l.col === r.col ? x1 : xs[r.col] - 5;
      const bend = l.col === r.col ? 34 : (x2 - x1) / 2;
      const d = l.col === r.col ? `M${x1},${l.y} C${x1 + bend},${l.y} ${x1 + bend},${r.y} ${x1},${r.y}`
        : `M${x1},${l.y} C${x1 + bend},${l.y} ${x2 - bend},${r.y} ${x2},${r.y}`;
      return <path key={e.id} d={d} className={`${on ? "on" : lit ? "dim" : ""} ${e.type === "contradicts" || e.type === "violates_assumption" ? "contra" : ""}`} />;
    });
    drawing = (
      <div className="lg-plot" style={{ height }} onPointerLeave={() => setHover(null)}>
        <svg width={width} height={height} aria-hidden>{paths}</svg>
        <div className={`lg-root t-${centre.type}`} style={{ top: rootY, width: w0 }}><i />{wide && <span>{centre.name}</span>}</div>
        {cols.map((c, i) => c.rows.map((r) => {
          const style = { left: xs[i + 1], top: r.y, width: w };
          if (r.head) return <div key={`h${i}${r.head}`} className="lg-head" style={style}>{t(`graph.group.${r.head}`)} <span>{r.count}</span></div>;
          if (r.more) {
            const { group, n } = r.more;
            return <button key={`m${group}`} type="button" className="link lg-more" style={style} onClick={() => setOpen(new Set([...open, group]))}>{t("common.show_more", { n })}</button>;
          }
          const n = r.node!;
          const note = i === 0 ? between(root, n.id) : own ? between(sel!, n.id) : t("graph.shared", { n: view.count(n) });
          return (
            <button key={n.id} type="button" title={n.name} aria-pressed={sel === n.id} style={style}
              className={`lg-node t-${n.type} ${lit && !lit.has(n.id) ? "dim" : ""} ${n.status === "candidate" ? "candidate" : ""}`}
              onPointerEnter={() => setHover(n.id)} onFocus={() => setHover(n.id)} onBlur={() => setHover(null)}
              onClick={() => setSel(sel === n.id ? null : n.id)}>
              <i /><span className="name">{n.name}</span><span className="note">{note}</span>
            </button>
          );
        }))}
        {!view.first.length && <p className="muted small" style={{ position: "absolute", left: xs[1], top: 0 }}>{t("graph.nothing")}</p>}
      </div>
    );
  }
  const chosen = sel === null ? null : [...(g?.nodes ?? []), ...(own?.nodes ?? [])].find((n) => n.id === sel) ?? null;
  return (
    <section className="graph-card">
      <header>
        <GraphIcon />
        <b>{t("graph.local")}</b>
        {back && centre && <span className="small lg-where">{t("graph.centred", { name: centre.name })} <button type="button" className="link" onClick={() => recentre(center)}>{t("graph.back")}</button></span>}
        <span className="grow" />
        <select value={link} onChange={(e) => setLink(e.target.value)} aria-label={t("graph.links")}>
          <option value="">{t("graph.all_links")}</option>
          {linkTypes.map((x) => <option key={x} value={x}>{t(`edge.${x}`)}</option>)}
        </select>
      </header>
      <div className="lg-filters" role="group" aria-label={t("graph.types")}>
        {ENTITY_TYPES.filter((x) => counts[x]).map((x) => (
          <button key={x} type="button" className={`t-${x} ${off.has(x) ? "" : "on"}`} aria-pressed={!off.has(x)}
            onClick={() => { const s = new Set(off); if (!s.delete(x)) s.add(x); setOff(s); }}>
            <i />{t(`graph.group.${x}`)} <span>{counts[x]}</span></button>
        ))}
      </div>
      <div className="lg">
        <div className={graph.loading && g ? "reloading" : ""} ref={ref}>{drawing}</div>
        <aside>
          {chosen && centre
            ? <Preview node={chosen} centre={centre} link={between(root, chosen.id)}
                shared={chosen.id === root || chosen.hop === 1 && !own ? [] : (view ? view.shared(chosen) : []).filter((x) => x !== sel).map((x) => g!.nodes.find((n) => n.id === x)!).filter(Boolean)}
                onCentre={() => recentre(chosen.id)} />
            : <div className="lg-hint small muted">{centre && <><p>{t("graph.hint_columns")}</p><p>{t("graph.hint_click")}</p></>}</div>}
        </aside>
      </div>
      {g?.has_more && <p className="muted small lg-cut">{t("graph.truncated", { shown: g.nodes.length, n: g.total_nodes })}</p>}
    </section>
  );
}

/** What a node is and why it is here, without leaving the page. */
function Preview({ node, centre, link, shared, onCentre }: { node: Node; centre: Node; link: string; shared: Node[]; onCentre: () => void }) {
  const { t } = useTranslation();
  const card = useLoad(() => api.entity(node.id, false), [node.id]);
  const c = card.data?.id === node.id ? card.data : null;
  const a = c?.attrs ?? {};
  const lines: string[] = node.type === "work" ? (c?.exports?.at(-1)?.tldr ?? []).slice(0, 3)
    : [a.definition, a.io, a.note].filter((x): x is string => typeof x === "string" && !!x);
  const b = c?.balance;
  return (
    <div className="lg-preview">
      <div className="row wrap"><TypeBadge type={node.type} />{node.year ? <span className="muted small">{node.year}</span> : null}
        {node.status === "candidate" && <span className="pill">{t("status.candidate")}</span>}</div>
      <a className="title" href={entityHref(node)}>{node.name}</a>
      {link && <p className="small"><span className="muted">{t("graph.linked", { name: centre.name })}</span> {link}</p>}
      {lines.map((x, i) => <p key={i} className="small">{x}</p>)}
      {b && <p className="small">{t("claim.tally", { for: b.supports.length, against: b.contradicts.length })}</p>}
      {shared.length > 0 && (
        <div className="small"><span className="muted">{t("graph.in_common", { name: centre.name })}</span>
          <ul className="plain">{shared.slice(0, 8).map((n) => <li key={n.id} className={`t-${n.type}`}><i /><EntityLink e={n} /></li>)}</ul>
          {shared.length > 8 && <span className="muted">+{shared.length - 8}</span>}</div>
      )}
      <div className="row wrap">
        <a className="btn-link" href={entityHref(node)}>{t("graph.open")}</a>
        <button type="button" onClick={onCentre}>{t("graph.centre_here")}</button>
      </div>
    </div>
  );
}

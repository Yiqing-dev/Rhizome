// SPDX-License-Identifier: Apache-2.0
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { TopicMap } from "../api";
import { graphFont } from "./colors";
import { LABEL_SIZE, labelSize, layoutMap, visibleLabels } from "./mapLayout";

type Camera = { x: number; y: number; k: number };  // screen = graph * k + (x, y)
const MIN = 0.1, MAX = 5;

const canvas = typeof document === "undefined" ? null : document.createElement("canvas").getContext("2d");
function measure(s: string, bold: boolean): number {
  if (!canvas) return s.length * 7;
  canvas.font = `${bold ? 800 : 600} ${LABEL_SIZE}px ${graphFont()}, sans-serif`;
  return canvas.measureText(s).width;
}

/** The topic layer: one block per family, squares sized by `value`, lines where topics share papers.
 * SVG in the page's own colours. `focus` centres on a topic (the list beside the map drives it). */
export default function TopicGraph({ map, value, shared, hover, focus, onHover }: {
  map: TopicMap; value: (n: TopicMap["nodes"][number]) => number; shared: boolean;
  hover: number | null; focus: number | null; onHover: (id: number | null) => void;
}) {
  const { t } = useTranslation();
  const box = useRef<HTMLDivElement>(null);
  const [frame, setFrame] = useState<{ w: number; h: number } | null>(null);
  const [fonts, setFonts] = useState(0);  // labels are measured again once the web font is in
  const [cam, setCam] = useState<Camera | null>(null);
  const live = useRef<Camera | null>(null);
  live.current = cam;
  const anim = useRef(0);
  const drag = useRef<{ x: number; y: number; cam: Camera; moved: boolean } | null>(null);
  const layout = useMemo(() => layoutMap(map, value, measure), [map, value, fonts]);
  useEffect(() => { document.fonts?.ready.then(() => setFonts(1)); }, []);
  useEffect(() => {
    if (!box.current) return;
    const ro = new ResizeObserver(([e]) => setFrame({ w: e.contentRect.width, h: e.contentRect.height }));
    ro.observe(box.current);
    return () => ro.disconnect();
  }, []);

  const fitted = useMemo<Camera | null>(() => {
    if (!frame) return null;
    const fit = (side: number) => Math.min(1.3, (frame.w - 32 - side) / layout.w, (frame.h - 32) / layout.h);
    const side = fit(0) < 0.85 ? Math.min(90, frame.w / 6) : 0;  // zoomed out, labels are wider than their blocks
    const k = fit(side);
    return { k, x: (frame.w - side) / 2 - (layout.x + layout.w / 2) * k, y: frame.h / 2 - (layout.y + layout.h / 2) * k };
  }, [frame, layout]);
  useEffect(() => { cancelAnimationFrame(anim.current); setCam(fitted); }, [fitted]);
  useEffect(() => () => cancelAnimationFrame(anim.current), []);

  const glide = useCallback((to: Camera) => {
    const from = live.current;
    cancelAnimationFrame(anim.current);
    if (!from || window.matchMedia("(prefers-reduced-motion: reduce)").matches) { setCam(to); return; }
    const t0 = performance.now();
    const step = (now: number) => {
      const p = Math.min(1, (now - t0) / 220), q = 1 - (1 - p) ** 3;
      setCam({ x: from.x + (to.x - from.x) * q, y: from.y + (to.y - from.y) * q, k: from.k + (to.k - from.k) * q });
      if (p < 1) anim.current = requestAnimationFrame(step);
    };
    anim.current = requestAnimationFrame(step);
  }, []);
  const zoomed = (c: Camera, f: number, px: number, py: number): Camera => {
    const k = Math.max(MIN, Math.min(MAX, c.k * f));
    return { k, x: px - (px - c.x) * (k / c.k), y: py - (py - c.y) * (k / c.k) };
  };
  useEffect(() => {  // not React's onWheel: that one is passive and cannot keep the page still
    const el = box.current;
    if (!el) return;
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      cancelAnimationFrame(anim.current);
      // one mouse notch (~100px) is a 1.22x step around the pointer; trackpad deltas are small and smooth
      const d = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaMode === 2 ? e.deltaY * 400 : e.deltaY;
      const f = Math.exp(-Math.max(-120, Math.min(120, d)) * (e.ctrlKey ? 0.01 : 0.002));
      const r = el.getBoundingClientRect();
      setCam((c) => c && zoomed(c, f, e.clientX - r.left, e.clientY - r.top));
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => el.removeEventListener("wheel", wheel);
  }, []);
  useEffect(() => {
    const p = focus === null ? undefined : layout.nodes.get(focus);
    if (!p || !frame || !live.current) return;
    const { x, y, k } = live.current;
    const sx = p.x * k + x, sy = p.y * k + y;
    if (k >= 0.7 && sx > 40 && sy > 40 && sx < frame.w - 160 && sy < frame.h - 40) return;  // in view already
    const to = Math.max(k, 0.9);
    glide({ k: to, x: frame.w / 2 - p.x * to, y: frame.h / 2 - p.y * to });
  }, [focus, layout, frame, glide]);

  const k = cam?.k ?? 1;
  const labels = useMemo(() => visibleLabels(layout, k), [layout, k]);
  const size = labelSize(k);
  const links = map.shared;
  const most = Math.max(1, ...links.map((l) => l.papers));
  const near = useMemo(() => {
    if (hover === null) return null;
    const s = new Set([hover]);
    map.edges.forEach((e) => { if (e.src === hover) s.add(e.dst); if (e.dst === hover) s.add(e.src); });
    if (shared) links.forEach((l) => { if (l.a === hover) s.add(l.b); if (l.b === hover) s.add(l.a); });
    return s;
  }, [hover, map, links, shared]);
  const candidate = useMemo(() => new Set(map.nodes.filter((n) => n.status === "candidate").map((n) => n.id)), [map]);
  // hundreds of lines at full strength are a grey sheet: they fade as they get many, hover brings them back
  const faint = Math.max(0.05, Math.min(0.16, 0.16 * Math.sqrt(50 / Math.max(1, links.length))));
  const zoom = (f: number) => { if (cam && frame) glide(zoomed(cam, f, frame.w / 2, frame.h / 2)); };

  return (
    <div className="graph-wrap">
      <div className="graph tall topic-graph" ref={box}
        onPointerDown={(e) => { if (cam && e.button === 0) { cancelAnimationFrame(anim.current); drag.current = { x: e.clientX, y: e.clientY, cam, moved: false }; } }}
        onPointerMove={(e) => {
          const d = drag.current;
          if (!d) return;
          const dx = e.clientX - d.x, dy = e.clientY - d.y;
          if (!d.moved && Math.hypot(dx, dy) < 4) return;
          if (!d.moved) { d.moved = true; e.currentTarget.setPointerCapture(e.pointerId); }
          setCam({ ...d.cam, x: d.cam.x + dx, y: d.cam.y + dy });
        }}
        onPointerUp={() => { const d = drag.current; if (d && !d.moved) drag.current = null; else window.setTimeout(() => { drag.current = null; }, 0); }}
        onPointerCancel={() => { drag.current = null; }}
        onClickCapture={(e) => { if (drag.current?.moved) { e.preventDefault(); e.stopPropagation(); } }}
        onDragStart={(e) => e.preventDefault()}>
        {cam && (
          <svg width="100%" height="100%" role="group" style={{ "--faint": faint } as React.CSSProperties} aria-label={t("map.title")}>
            <g transform={`translate(${cam.x},${cam.y}) scale(${cam.k})`}>
              {layout.blocks.map((b, i) => b.family !== null && (
                <g key={i} className="family">
                  <rect x={b.x} y={b.y} width={b.w} height={b.h} />
                  <g transform={`translate(${b.x + 12},${b.y + 12})`}>{b.stems.map((d, j) => <path key={j} d={d} />)}</g>
                </g>
              ))}
              {shared && links.map((l) => {
                const a = layout.nodes.get(l.a), b = layout.nodes.get(l.b);
                if (!a || !b) return null;
                const on = hover !== null && (l.a === hover || l.b === hover);
                const mx = (a.x + b.x) / 2 - (b.y - a.y) * 0.14, my = (a.y + b.y) / 2 + (b.x - a.x) * 0.14;
                return <path key={`${l.a}-${l.b}`} className={`shares ${on ? "on" : near ? "dim" : ""}`} strokeWidth={(1 + 3 * (l.papers / most)) / Math.max(k, 0.6)} d={`M${a.x},${a.y}Q${mx},${my} ${b.x},${b.y}`} />;
              })}
              {[...layout.nodes.values()].map((p) => {
                return (
                  <a key={p.id} href={`#/topic/${p.id}`} className={`topic ${near && !near.has(p.id) ? "dim" : ""} ${candidate.has(p.id) ? "candidate" : ""}`}
                    onPointerEnter={() => { if (!drag.current?.moved) onHover(p.id); }} onPointerLeave={() => onHover(null)} onFocus={() => onHover(p.id)} onBlur={() => onHover(null)}
                    aria-label={p.label}>
                    <rect className="hit" x={p.x - p.r - 4} y={p.y - Math.max(p.r, 9)} width={2 * p.r + 8 + (labels.has(p.id) ? (p.width * size / LABEL_SIZE) / k + 4 : 0)} height={2 * Math.max(p.r, 9)} />
                    <rect className="square" x={p.x - p.r} y={p.y - p.r} width={2 * p.r} height={2 * p.r} />
                    {hover === p.id && <rect className="ring" x={p.x - p.r - 3 / k} y={p.y - p.r - 3 / k} width={2 * p.r + 6 / k} height={2 * p.r + 6 / k} strokeWidth={2 / k} />}
                  </a>
                );
              })}
              {/* names last: no square is ever painted over one */}
              {[...layout.nodes.values()].filter((p) => (near ? near.has(p.id) : labels.has(p.id))).map((p) => (
                <text key={p.id} x={p.x + p.r + 6 / k} y={p.y} dy="0.35em" fontSize={size / k} strokeWidth={4 / k} className={p.root ? "root" : ""} aria-hidden>{p.label}</text>
              ))}
            </g>
          </svg>
        )}
      </div>
      <div className="graph-controls" role="group" aria-label={t("map.zoom")}>
        <button type="button" onClick={() => zoom(1.5)} title={t("map.zoom_in")} aria-label={t("map.zoom_in")}>+</button>
        <button type="button" onClick={() => zoom(1 / 1.5)} title={t("map.zoom_out")} aria-label={t("map.zoom_out")}>−</button>
        <button type="button" onClick={() => fitted && glide(fitted)} title={t("map.fit")} aria-label={t("map.fit")}>⤢</button>
      </div>
    </div>
  );
}

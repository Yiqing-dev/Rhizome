// SPDX-License-Identifier: Apache-2.0
// Where the squares of the topic map go. A family (topics joined by is_a) is one block, set as an
// outline: the parent on top, its sub-topics below, wide enough for their labels. The blocks are
// then packed around the biggest one, each next to those it shares papers with. No randomness and
// no simulation: the same library always gives the same map.
import type { TopicMap } from "../api";

export interface Placed { id: number; x: number; y: number; r: number; label: string; width: number; root: boolean; edge: number }
export interface Block { x: number; y: number; w: number; h: number; family: number | null; nodes: Placed[]; stems: string[] }
export interface MapLayout { nodes: Map<number, Placed>; blocks: Block[]; x: number; y: number; w: number; h: number }

type Topic = TopicMap["nodes"][number];
const LABEL_GAP = 6, INDENT = 12, PAD = 12, BETWEEN = 14, COLUMN_GAP = 18;
const short = (s: string) => (s.length > 40 ? s.slice(0, 38) + "…" : s);

export function layoutMap(map: TopicMap, value: (n: Topic) => number, measure: (s: string, bold: boolean) => number): MapLayout {
  const max = Math.max(1, ...map.nodes.map(value));
  const radius = (n: Topic) => 4 + 13 * Math.sqrt(value(n) / max);
  const order = [...map.nodes].sort((a, b) => value(b) - value(a) || a.name.localeCompare(b.name));
  const rank = new Map(order.map((n, i) => [n.id, i]));
  const byId = new Map(map.nodes.map((n) => [n.id, n]));
  // a topic with several parents hangs under the biggest one; the other links are drawn as lines
  const parent = new Map<number, number>();
  for (const e of map.edges) {
    const now = parent.get(e.src);
    if (now === undefined || rank.get(e.dst)! < rank.get(now)!) parent.set(e.src, e.dst);
  }
  for (const n of map.nodes) {  // is_a must not loop; if it ever does, cut the loop here
    const seen = new Set<number>();
    for (let x: number | undefined = n.id; x !== undefined; x = parent.get(x)) {
      if (seen.has(x)) { parent.delete(x); break; }
      seen.add(x);
    }
  }
  const children = new Map<number, Topic[]>();
  order.forEach((n) => { const p = parent.get(n.id); if (p !== undefined) children.set(p, [...(children.get(p) ?? []), n]); });

  const place = (n: Topic, left: number, top: number, root: boolean): Placed => {
    const r = radius(n), label = short(n.name);
    return { id: n.id, x: left + r, y: top + Math.max(12, r + 3), r, label, width: measure(label, root), root, edge: Infinity };
  };
  const rowHeight = (p: Placed) => Math.max(24, 2 * p.r + 6);
  const right = (p: Placed) => p.x + p.r + LABEL_GAP + p.width;

  const outline = (root: Topic): Block => {
    const head = place(root, 0, 0, true);
    const nodes = [head], stems: string[] = [];
    // each sub-topic with everything under it stays together; the lot is set in as many columns as
    // keep the block about half again as wide as tall
    const under = (n: Topic, left: number, top: number, trunk: number, from: string): number => {
      const p = place(n, left, top, false);
      nodes.push(p);
      stems.push(`${from}H${trunk}V${p.y}H${p.x - p.r}`);
      let y = top + rowHeight(p);
      for (const c of children.get(n.id) ?? []) y = under(c, p.x + INDENT, y, p.x, `M${p.x},${p.y + p.r}`);
      return y;
    };
    const size = (n: Topic): number => 1 + (children.get(n.id) ?? []).reduce((s, c) => s + size(c), 0);
    const kids = children.get(root.id) ?? [];
    const perColumn = Math.max(6, Math.sqrt(5 * size(root)));
    const start = rowHeight(head), bus = head.y + head.r + 4;
    let x = 0, y = start, rows = 0, bottom = start;
    for (const k of kids) {
      if (rows > 0 && rows + size(k) > perColumn) {
        x = Math.max(...nodes.slice(1).map(right)) + COLUMN_GAP;
        y = start; rows = 0;
      }
      const trunk = x === 0 ? head.x : x + 5;
      y = under(k, trunk + INDENT, y, trunk, `M${head.x},${head.y + head.r}V${bus}`);
      rows += size(k);
      bottom = Math.max(bottom, y);
    }
    nodes.forEach((p) => { p.x += PAD; p.y += PAD; });
    return { x: 0, y: 0, w: Math.max(...nodes.map(right)) + PAD, h: bottom + 2 * PAD - 4, family: root.family, nodes, stems };
  };

  const blocks: Block[] = order.filter((n) => !parent.has(n.id)).map((n) => {
    if (children.has(n.id)) return outline(n);
    const p = place(n, 0, 0, false);
    return { x: 0, y: 0, w: right(p), h: rowHeight(p), family: null, nodes: [p], stems: [] };
  });
  pack(blocks, map);

  const nodes = new Map<number, Placed>();
  blocks.forEach((b) => b.nodes.forEach((p) => { p.x += b.x; p.y += b.y; if (byId.has(p.id)) nodes.set(p.id, p); if (b.family !== null) p.edge = b.x + b.w; }));
  const x = Math.min(0, ...blocks.map((b) => b.x)), y = Math.min(0, ...blocks.map((b) => b.y));
  return { nodes, blocks, x, y, w: Math.max(1, ...blocks.map((b) => b.x + b.w)) - x, h: Math.max(1, ...blocks.map((b) => b.y + b.h)) - y };
}

/** Biggest block first; every next one goes to the free spot beside a placed block that is nearest
 * to the middle and to the blocks it shares papers with. */
function pack(blocks: Block[], map: TopicMap): void {
  const home = new Map<number, Block>();
  blocks.forEach((b) => b.nodes.forEach((p) => home.set(p.id, b)));
  const pull = new Map<Block, Map<Block, number>>();
  const join = (a: Block, b: Block, n: number) => { if (!pull.has(a)) pull.set(a, new Map()); pull.get(a)!.set(b, (pull.get(a)!.get(b) ?? 0) + n); };
  for (const e of map.shared) {
    const a = home.get(e.a), b = home.get(e.b);
    if (a && b && a !== b) { join(a, b, e.papers); join(b, a, e.papers); }
  }
  const placed: Block[] = [];
  const mid = (b: Block) => [b.x + b.w / 2, b.y + b.h / 2];
  for (const b of [...blocks].sort((p, q) => q.w * q.h - p.w * p.h)) {
    if (!placed.length) { b.x = -b.w / 2; b.y = -b.h / 2; placed.push(b); continue; }
    let best = Infinity, at: [number, number] = [0, 0];
    const friends = [...(pull.get(b) ?? [])].filter(([o]) => placed.includes(o));
    const weight = friends.reduce((s, [, n]) => s + n, 0);
    for (const o of placed) {
      const R = o.x + o.w + BETWEEN, L = o.x - BETWEEN - b.w, D = o.y + o.h + BETWEEN, U = o.y - BETWEEN - b.h;
      const xr = o.x + o.w - b.w, yb = o.y + o.h - b.h;
      for (const [x, y] of [[R, o.y], [R, yb], [L, o.y], [L, yb], [o.x, D], [xr, D], [o.x, U], [xr, U]]) {
        const cx = x + b.w / 2, cy = y + b.h / 2;
        let cost = Math.hypot(cx / 1.45, cy);  // the frame is wider than tall
        for (const [f, n] of friends) { const [fx, fy] = mid(f); cost += (0.8 * n / weight) * Math.hypot((cx - fx) / 1.45, cy - fy); }
        if (cost < best && !placed.some((p) => x < p.x + p.w + BETWEEN - 1 && p.x < x + b.w + BETWEEN - 1 && y < p.y + p.h + BETWEEN - 1 && p.y < y + b.h + BETWEEN - 1)) {
          best = cost; at = [x, y];
        }
      }
    }
    [b.x, b.y] = at;
    placed.push(b);
  }
}

/** Labels keep their size when zoomed out and grow a little when zoomed in. */
export const LABEL_SIZE = 12;
export const labelSize = (k: number): number => LABEL_SIZE * Math.max(1, Math.min(1.25, k));

/** Which labels fit at a zoom level: parents, then the biggest topics, none over another label. A sub-topic is named only inside its own block, so zoomed out the map names the families. */
export function visibleLabels(l: MapLayout, k: number): Set<number> {
  const size = labelSize(k);
  const all = [...l.nodes.values()].sort((a, b) => Number(b.root) - Number(a.root) || b.r - a.r);
  // left, top, right, bottom, radius (a label has none: Infinity)
  const boxes: [number, number, number, number, number][] = all.map((p) => [(p.x - p.r) * k, (p.y - p.r) * k, (p.x + p.r) * k, (p.y + p.r) * k, p.r]);
  const out = new Set<number>();
  for (const p of all) {
    const x = (p.x + p.r) * k + LABEL_GAP - 1, y = p.y * k - size / 2, r = x + p.width * (size / LABEL_SIZE), b = y + size;
    if (!p.root && r > p.edge * k) continue;
    // a name may lie over squares much smaller than its own, so the biggest topics are always named
    const over = 0.6 * p.r;
    if (boxes.some(([x1, y1, x2, y2, size]) => size > over && x < x2 && x1 < r && y < y2 && y1 < b)) continue;
    boxes.push([x, y, r, b, Infinity]);
    out.add(p.id);
  }
  return out;
}

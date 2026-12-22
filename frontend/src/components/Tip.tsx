// SPDX-License-Identifier: Apache-2.0
import { useState, type FocusEvent, type PointerEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";

/** One floating tooltip for a figure: spread `tip.on(body)` on a mark, render `tip.node` once.
 * Keyboard focus shows the same as the pointer. */
export function useTip() {
  const [at, setAt] = useState<{ x: number; y: number; body: ReactNode } | null>(null);
  const on = (body: ReactNode) => ({
    onPointerMove: (e: PointerEvent) => setAt({ x: e.clientX, y: e.clientY, body }),
    onPointerLeave: () => setAt(null),
    onFocus: (e: FocusEvent) => {
      const r = e.currentTarget.getBoundingClientRect();
      setAt({ x: r.left + r.width / 2, y: r.bottom, body });
    },
    onBlur: () => setAt(null),
  });
  const low = at !== null && at.y > window.innerHeight - 180;
  const node = at && createPortal(
    <div className="tip" role="tooltip" style={{ left: Math.max(8, Math.min(at.x + 12, window.innerWidth - 320)),
      ...(low ? { bottom: window.innerHeight - at.y + 12 } : { top: at.y + 16 }) }}>{at.body}</div>, document.body);
  return { on, node, hide: () => setAt(null) };
}

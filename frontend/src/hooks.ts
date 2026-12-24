// SPDX-License-Identifier: Apache-2.0
import React, { useCallback, useEffect, useRef, useState } from "react";
import { api, type JobView } from "./api";

export function useLoad<T>(fn: () => Promise<T>, deps: unknown[]): {
  data: T | null; error: unknown; loading: boolean; reload: () => void;
} {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let alive = true;
    setLoading(true);
    fn()
      .then((d) => alive && (setData(d), setError(null)))
      .catch((e) => alive && setError(e))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  const reload = useCallback(() => setTick((x) => x + 1), []);
  return { data, error, loading, reload };
}

export function useKeys(handler: (e: KeyboardEvent) => void, deps: unknown[]): void {
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if (document.body.dataset.importing === "1") return;  // an import holds the app
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      // a held key, an IME composition or a browser shortcut (Ctrl+1) must not grade or decide
      if (e.repeat || e.isComposing || e.ctrlKey || e.metaKey || e.altKey) return;
      handler(e);
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
}

/** Start a background job and follow it until it is done or failed (the button stays disabled
 * meanwhile, so repeated clicks don't queue the same work again). */
export function useJob(kind: string, onDone?: (j: JobView) => void, payload?: Record<string, unknown>): {
  job: JobView | null; running: boolean; start: () => Promise<void>;
} {
  const [job, setJob] = useState<JobView | null>(null);
  const timer = useRef<number | null>(null);
  const done = useRef(onDone);
  done.current = onDone;
  useEffect(() => () => { if (timer.current) window.clearTimeout(timer.current); }, []);
  const follow = useCallback((j: JobView) => {
    setJob(j);
    if (j.status === "queued" || j.status === "running") {
      timer.current = window.setTimeout(() => api.job(j.id).then(follow).catch(() => undefined), 1500);
    } else {
      done.current?.(j);
    }
  }, []);
  const body = JSON.stringify(payload ?? {});
  const start = useCallback(async () => follow(await api.runJob(kind, JSON.parse(body))), [kind, body, follow]);
  return { job, running: !!job && (job.status === "queued" || job.status === "running"), start };
}

/** The same for a job with a route of its own. A long run is split into jobs that name the next one. */
export function useJobFrom(begin: () => Promise<JobView>, onDone?: () => void): {
  job: JobView | null; running: boolean; error: unknown; start: () => Promise<void>;
} {
  const [job, setJob] = useState<JobView | null>(null);
  const [error, setError] = useState<unknown>(null);
  const timer = useRef(0);
  const done = useRef(onDone);
  done.current = onDone;
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const follow = useCallback((j: JobView) => {
    setJob(j);
    const next = j.status === "queued" || j.status === "running" ? j.id : (j.result?.next_job as number | undefined);
    if (next) timer.current = window.setTimeout(() => api.job(next).then(follow).catch(setError), 1000);
    else done.current?.();
  }, []);
  const start = async () => {
    setError(null);
    try { follow(await begin()); } catch (e) { setError(e); }
  };
  return { job, error, running: !!job && !error && (job.status === "queued" || job.status === "running" || !!job.result?.next_job), start };
}

/** Take an answer back: a decision is revoked, entries added to a paper are withdrawn. The library is
 * then rebuilt without it; what is on screen refreshes once that is done. */
export function useUndo(onDone: () => void): { undoing: boolean; undo: (a: { decision_id?: number | null; extraction_id?: number }, work?: string) => Promise<boolean> } {
  const [undoing, setUndoing] = useState(false);
  const done = useRef(onDone);
  done.current = onDone;
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const undo = useCallback(async (a: { decision_id?: number | null; extraction_id?: number }, work?: string) => {
    setUndoing(true);
    try {
      const r = a.decision_id ? await api.revoke(a.decision_id) : await api.decide("retract", { work, extraction_ids: [a.extraction_id] });
      const changed = !("changed" in r) || r.changed;
      let j = r.rebuild_job ? await api.job(r.rebuild_job) : null;
      while (j && alive.current && (j.status === "queued" || j.status === "running")) {
        await new Promise((ok) => window.setTimeout(ok, 1000));
        j = await api.job(j.id).catch(() => j);
      }
      if (alive.current) done.current();
      return changed;
    } finally {
      if (alive.current) setUndoing(false);
    }
  }, []);
  return { undoing, undo };
}

/** The model downloads and rebuilds under way, whoever started them (a page reload picks them up
 * again). `wanted` holds the models being fetched, `ended` the last of these jobs to finish while
 * watching; `onChange` runs after each. Call `follow` after starting one. */
export function useModelJobs(onChange: () => void): {
  download: JobView | null; wanted: Record<string, string>; rebuild: JobView | null; ended: JobView | null; follow: () => void;
} {
  const [active, setActive] = useState<JobView[]>([]);
  const [ended, setEnded] = useState<JobView | null>(null);
  const seen = useRef<number[]>([]);
  const timer = useRef(0);
  const alive = useRef(true);
  const change = useRef(onChange);
  change.current = onChange;
  const follow = useCallback(() => {
    window.clearTimeout(timer.current);
    api.activeJobs().then(async (r) => {
      const now = r.jobs.filter((j) => j.kind === "download_model" || j.kind === "rebuild");
      const gone = seen.current.filter((id) => !now.some((j) => j.id === id));
      seen.current = now.map((j) => j.id);
      const last = gone.length ? await api.job(gone[gone.length - 1]) : null;
      if (!alive.current) return;
      setActive(now);
      if (last) { setEnded(last); change.current(); } else if (now.length) setEnded(null);
      if (now.length) timer.current = window.setTimeout(follow, 1000);
    }).catch(() => { if (alive.current && seen.current.length) timer.current = window.setTimeout(follow, 3000); });
  }, []);
  useEffect(() => {
    alive.current = true;
    follow();
    return () => { alive.current = false; window.clearTimeout(timer.current); };
  }, [follow]);
  const pick = (kind: string) => active.find((j) => j.kind === kind && j.status === "running") ?? active.find((j) => j.kind === kind) ?? null;
  const wanted = Object.assign({}, ...active.filter((j) => j.kind === "download_model").map((j) => j.payload.models)) as Record<string, string>;
  return { download: pick("download_model"), wanted, rebuild: pick("rebuild"), ended, follow };
}

/** Re-run `reload` when the window comes back (another window, Claude or the inbox may have
 * changed the library meanwhile) and when this app reports a change of its own ("rhz:changed",
 * dispatched by api.ts after every write). */
export function useRefreshOnFocus(reload: () => void): void {
  useEffect(() => {
    let last = Date.now();
    const soft = () => {
      if (document.visibilityState === "visible" && Date.now() - last > 2000) { last = Date.now(); reload(); }
    };
    const hard = () => { last = Date.now(); reload(); };
    window.addEventListener("focus", soft);
    document.addEventListener("visibilitychange", soft);
    window.addEventListener("rhz:changed", hard);
    return () => {
      window.removeEventListener("focus", soft);
      document.removeEventListener("visibilitychange", soft);
      window.removeEventListener("rhz:changed", hard);
    };
  }, [reload]);
}

/** Guard an async action so a double key press or click runs it once at a time. */
export function useBusy(): [React.MutableRefObject<boolean>, <T>(fn: () => Promise<T>) => Promise<T | undefined>] {
  const busy = useRef(false);
  const run = useCallback(async <T,>(fn: () => Promise<T>) => {
    if (busy.current) return undefined;
    busy.current = true;
    try {
      return await fn();
    } finally {
      busy.current = false;
    }
  }, []);
  return [busy, run];
}

// SPDX-License-Identifier: Apache-2.0
// "Let Claude read a new paper": choose files, say which belong together and how to read them, see what
// will be sent, then start. One job per paper runs on the server (identify, check the library, read,
// export RXF, validate, import). The panel follows them, also after a reload, and offers what a stopped
// reading allows: go on with the missing part, settle for the one reading there is, or give it up.
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, ApiError, errorText, type JobView, type ReadMode, type ReadResult, type ReadRun, type ReaderStatus } from "../api";
import { href } from "../router";
import { SparkIcon } from "./icons";

const POLL_MS = 2000;
const ACCEPT = ".pdf,.md,.markdown,.txt,.csv,.tsv";
const READABLE = /\.(pdf|md|markdown|txt|csv|tsv)$/i;
const REQUESTS = ["identify", "open", "review", "reconcile", "export"]; // the steps that are requests

type T = (k: string, o?: Record<string, unknown>) => string;
/** `of`: the paper this file belongs to; null for a paper of its own; undefined until the user says. */
interface Pick { id: number; file: File; of: number | null | undefined }

const isPdf = (f: File) => /\.pdf$/i.test(f.name) || f.type === "application/pdf";
const live = (j: JobView) => j.status === "queued" || j.status === "running";
let nextPick = 1;

/** What went wrong, in words: refusals before anything is sent and stops of a run share the codes. */
function reason(code: string | null | undefined, t: T, more: Record<string, unknown> = {}): string {
  return code ? t(`read.why.${code}`, { ...more, defaultValue: code }) : "";
}

export default function ReadPanel({ status, onChanged }: { status?: ReaderStatus | null; onChanged?: () => void }) {
  const { t } = useTranslation();
  const [jobs, setJobs] = useState<JobView[]>([]);
  const [picks, setPicks] = useState<Pick[]>([]);
  const [picked, setPicked] = useState<ReadMode | null>(null); // null: the mode saved in Settings
  const [over, setOver] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const request = useRef(""); // the same for a repeated click: the server starts one reading, not two
  const changed = useRef(onChanged);
  changed.current = onChanged;
  const enabled = !!status?.enabled;
  const mode = picked ?? status?.mode ?? "legacy";
  const about = status?.modes?.find((m) => m.mode === mode);

  useEffect(() => { // under way, waiting for the user, or finished today
    api.readJobs().then((r) => setJobs((cur) => merge(r.jobs, cur))).catch(() => undefined);
  }, []);

  useEffect(() => { // follow the live ones
    const running = jobs.filter(live);
    if (!running.length) return;
    const timer = window.setTimeout(async () => {
      const fresh = await Promise.all(running.map((j) => api.job(j.id).catch(() => j)));
      setJobs((cur) => merge(cur, fresh));
      if (fresh.some((j) => !live(j))) changed.current?.();
    }, POLL_MS);
    return () => window.clearTimeout(timer);
  }, [jobs]);

  function choose(list: FileList | File[] | null) {
    const files = Array.from(list ?? []);
    if (!files.length) return;
    const wrong = files.filter((f) => !READABLE.test(f.name));
    setMsg(wrong.length ? { ok: false, text: t("read.skipped", { files: wrong.map((f) => f.name).join(", ") }) } : null);
    request.current = "";
    setPicks((cur) => {
      const next = [...cur];
      for (const file of files.filter((f) => READABLE.test(f.name))) {
        // a PDF is a paper until the user says otherwise; a table or text goes with the only paper there is
        next.push({ id: nextPick++, file, of: isPdf(file) ? null : undefined });
      }
      const papers = next.filter((p) => p.of === null);
      return next.map((p) => (p.of === undefined && papers.length === 1 ? { ...p, of: papers[0].id } : p));
    });
  }
  function assign(id: number, of: number | null | undefined) {
    request.current = "";
    setPicks((cur) => cur.map((p) => (p.id === id ? { ...p, of } : p.of === id && of !== null ? { ...p, of: undefined } : p)));
  }
  function drop(id: number) {
    request.current = "";
    setPicks((cur) => cur.filter((p) => p.id !== id).map((p) => (p.of === id ? { ...p, of: undefined } : p)));
  }

  const papers = picks.filter((p) => p.of === null);
  const open = picks.filter((p) => p.of === undefined);
  async function start() {
    if (busy || !papers.length || open.length) return;
    setBusy(true);
    setMsg(null);
    request.current ||= `ui-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
    const manifest = { papers: papers.map((p) => ({ main: picks.indexOf(p),
      attachments: picks.filter((x) => x.of === p.id).map((x) => ({ file: picks.indexOf(x), role: "supplement" as const })) })) };
    try {
      const r = await api.readPapers(picks.map((p) => p.file), { mode, manifest, request_id: request.current });
      setJobs((cur) => merge(cur, r.jobs));
      setPicks([]);
      request.current = "";
    } catch (e) {
      const d = e instanceof ApiError ? (e.detail as { code?: string } | null) : null;
      setMsg({ ok: false, text: d?.code ? reason(d.code, t, d) : errorText(e, t) });
    } finally {
      setBusy(false);
    }
  }

  async function act(j: JobView, what: () => Promise<JobView | null>) {
    setMsg(null);
    try {
      const nj = await what();
      setJobs((cur) => (nj ? merge(cur.filter((x) => x.id !== j.id), [nj]) : cur.filter((x) => x.id !== j.id)));
    } catch (e) {
      const d = e instanceof ApiError ? (e.detail as { code?: string } | null) : null;
      setMsg({ ok: false, text: d?.code ? reason(d.code, t, d) : errorText(e, t) });
    }
  }

  const why = status?.reason === "no_key" ? t("home.read_disabled_no_key")
    : status?.reason === "sdk_missing" ? t("home.read_disabled_sdk") : t("home.read_disabled_backend");
  return (
    <div className={`sub read-panel ${over ? "over" : ""}`}
      onDragOver={(e) => { if (enabled) { e.preventDefault(); setOver(true); } }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => { if (!enabled) return; e.preventDefault(); setOver(false); choose(e.dataTransfer.files); }}>
      <div className="h"><SparkIcon />{t("home.read_title")}</div>
      <p className="hint">{t("home.read_blurb")}</p>
      {!enabled && <p className="hint">{why} <a href={href("settings")}>{t("nav.settings")} →</a></p>}
      {enabled && (
        <div>
          <input ref={fileInput} type="file" accept={ACCEPT} multiple hidden onChange={(e) => { choose(e.target.files); e.target.value = ""; }} />
          <button type="button" className={`btn ${over ? "primary" : ""}`} onClick={() => fileInput.current?.click()} title={t("home.read_drop")}>
            {picks.length ? t("read.more_files") : t("home.read_choose")}
          </button>
        </div>
      )}
      {enabled && picks.length > 0 && (
        <div className="read-plan">
          <ul className="plain">
            {picks.map((p) => (
              <li key={p.id} className={p.of === null ? "" : "part"}>
                <span className="grow name">{p.file.name}</span>
                <select aria-label={t("read.belongs", { name: p.file.name })} value={p.of === null ? "paper" : p.of === undefined ? "" : String(p.of)}
                  onChange={(e) => assign(p.id, e.target.value === "paper" ? null : e.target.value ? Number(e.target.value) : undefined)}>
                  {p.of === undefined && <option value="">{t("read.choose_paper")}</option>}
                  {isPdf(p.file) && <option value="paper">{t("read.a_paper")}</option>}
                  {papers.filter((x) => x.id !== p.id).map((x) => <option key={x.id} value={x.id}>{t("read.part_of", { name: x.file.name })}</option>)}
                </select>
                <button type="button" className="link small" onClick={() => drop(p.id)} aria-label={t("read.remove", { name: p.file.name })}>✕</button>
              </li>
            ))}
          </ul>
          <label className="how">{t("read.how")}
            <select value={mode} onChange={(e) => { request.current = ""; setPicked(e.target.value as ReadMode); }}>
              {(status?.modes ?? []).map((m) => <option key={m.mode} value={m.mode}>{t(`read.mode.${m.mode}`)}</option>)}
            </select>
          </label>
          <p className="hint">{t(`read.mode_hint.${mode}`)}</p>
          <p className="hint">{t("read.estimate", { papers: papers.length, requests: papers.length * (about?.calls ?? 3), most: status?.budget?.max_calls ?? 8 })}{" "}
            {t("read.sent")}</p>
          {open.length > 0 && <p className="hint warn-text">{t("read.unassigned", { files: open.map((p) => p.file.name).join(", ") })}</p>}
          <div className="row">
            <button type="button" className="btn primary" disabled={busy || !papers.length || open.length > 0} onClick={start}>{t("read.start")}</button>
            <button type="button" className="btn" disabled={busy} onClick={() => setPicks([])}>{t("read.clear")}</button>
          </div>
        </div>
      )}
      {msg && <div className={`notice ${msg.ok ? "ok" : "error"}`}>{msg.text}</div>}
      {jobs.length > 0 && (
        <ul className="plain reads">
          {jobs.slice().sort((a, b) => b.id - a.id).map((j) => <ReadRow key={j.id} job={j} act={act} />)}
        </ul>
      )}
    </div>
  );
}

/** Requests of a run one after the other: done, being made, stopped here, to come. */
function Stages({ run, at, running }: { run: ReadRun; at: string; running: boolean }) {
  const { t } = useTranslation();
  const steps = run.steps.filter((s) => REQUESTS.includes(s) && !(run.only === "open" && s === "review") && !(run.only === "review" && s === "open")
    && !(run.only && s === "reconcile"));
  const last = run.stages[run.stages.length - 1];
  return (
    <ol className="read-stages">
      {steps.map((s) => {
        const state = run.finished.includes(s) ? "done" : running && s === at ? "now" : !running && last?.stage === s && last.status !== "done" ? "stopped" : "todo";
        return <li key={s} className={state} title={t(`read.stage_state.${state}`)}>
          <span aria-hidden>{state === "done" ? "✓" : state === "stopped" ? "✕" : state === "now" ? "●" : "○"}</span> {t(`home.read_step.${s}`)}
          <span className="sr-only"> ({t(`read.stage_state.${state}`)})</span></li>;
      })}
    </ol>
  );
}

function ReadRow({ job, act }: { job: JobView; act: (j: JobView, what: () => Promise<JobView | null>) => void }) {
  const { t } = useTranslation();
  const name = String(job.payload?.name ?? "");
  const running = live(job);
  const step = job.status === "queued" ? "queued" : job.progress?.step ?? "identify";
  const r = (job.result ?? null) as ReadResult | null;
  const run = job.run ?? null;
  const state = running ? "live" : job.status === "failed" ? "failed" : r?.status ?? "failed";
  const extra = run?.files.slice(1) ?? [];
  const code = run?.error_code ?? r?.error_code;
  const used = run?.usage ?? r?.usage;
  const good = state === "done" || state === "needs_review";
  return (
    <li className={`read-row ${job.status} is-${state}`}>
      <div className="row between wrap">
        <div className="grow">
          <strong>{r?.paper?.title || name}</strong>
          {r?.paper?.title && <span className="muted small"> · {name}</span>}
          {extra.length > 0 && <span className="muted small"> + {extra.map((f) => f.name).join(", ")}</span>}
        </div>
        {running ? <span className="pill busy">{t(`home.read_step.${step}`, { defaultValue: step })}</span>
          : <span className={`pill ${state === "done" ? "ok" : state === "duplicate" ? "" : "warn"}`}>{t(`read.state.${state}`)}</span>}
      </div>
      {run && state !== "duplicate" && <Stages run={run} at={step} running={running} />}
      {running && <div className="progress indeterminate"><i /></div>}
      {!running && !good && state !== "duplicate" && (
        <p className="hint">{reason(code ?? (state === "invalid" ? "invalid" : null), t, { limit: run?.budget?.max_calls }) || job.error?.split("\n")[0]}
          {run?.can_go_on && run.finished.length > 0 && <> {t("read.kept")}</>}</p>
      )}
      <div className="row wrap small">
        {good && r?.work?.id != null && <a href={href(`entity/${r.work.id}`)}>{t("home.read_show_report")} →</a>}
        {state === "needs_review" && <a href={href("review?kind=evidence_review")}>{t("read.questions", { n: r?.review_items ?? 0 })} →</a>}
        {state === "duplicate" && r?.work?.id != null && <a href={href(`entity/${r.work.id}`)}>{r.work.name ?? r.work.key}</a>}
        {running && run && <button type="button" className="btn" onClick={() => act(job, () => api.cancelJob(job.id))}>{t("read.stop")}</button>}
        {state === "duplicate" && <button type="button" className="btn" onClick={() => act(job, () => api.readForce(job.id))}>{t("home.read_force")}</button>}
        {!running && run?.can_go_on && (
          <button type="button" className="btn primary" onClick={() => act(job, () => api.readRetry(job.id))}>
            {t(state === "unknown_outcome" ? "read.send_again" : run.finished.length ? "read.go_on" : "read.try_again")}</button>
        )}
        {!running && run?.can_go_on && run.single.map((s) => (
          <button type="button" key={s} className="btn" title={t("read.alone_hint")}
            onClick={() => act(job, () => api.readRetry(job.id, s === "review" ? "deep" : "open"))}>{t(`read.alone.${s}`)}</button>
        ))}
        {!running && run && !good && (
          <button type="button" className="btn" onClick={() => act(job, () => api.readDismiss(job.id).then(() => null))}>{t("read.give_up")}</button>
        )}
        {used && used.calls > 0 && <span className="muted">{t("read.used", { n: used.calls, input: used.input + used.cache_read + used.cache_write, output: used.output })}</span>}
      </div>
      {run?.reduced && <p className="hint">{t("read.reduced", { which: t(`read.mode.${run.only === "review" ? "deep" : "open"}`), why: reason(run.reduced, t) })}</p>}
      {r?.not_attached?.length ? <p className="hint warn-text">{t("read.not_attached", { files: r.not_attached.map((f) => f.file).join(", ") })}</p> : null}
      {r?.status === "invalid" && r.errors && (
        <details><summary className="small">{t("home.read_show_errors")}</summary><pre>{r.errors}</pre></details>
      )}
    </li>
  );
}

function merge(cur: JobView[], incoming: JobView[]): JobView[] {
  const byId = new Map(cur.map((j) => [j.id, j]));
  for (const j of incoming) byId.set(j.id, j);
  return Array.from(byId.values());
}

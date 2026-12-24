// SPDX-License-Identifier: Apache-2.0
// The files behind a paper: its PDF, reports and supplements. They are read and searched on this
// computer; adding one sends nothing anywhere.
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, ApiError, errorText, type AttachRole, type DocumentView } from "../api";
import { openDocument } from "./SourceExcerpt";

const ROLES: AttachRole[] = ["supplement", "report", "open_notes", "main"];
const POLL_MS = 2000;

type T = (k: string, o?: Record<string, unknown>) => string;

/** 1, 2, 3, 7 as "1–3, 7". */
function ranges(pages: number[]): string {
  const out: [number, number][] = [];
  for (const p of pages) {
    const last = out[out.length - 1];
    if (last && p === last[1] + 1) last[1] = p;
    else out.push([p, p]);
  }
  return out.map(([a, b]) => (a === b ? `${a}` : `${a}–${b}`)).join(", ");
}

/** What became of a file, with the reason when its text could not be read. */
export function statusText(d: DocumentView, t: T): string {
  const x = d.detail ?? {};
  const parts = [t(`docs.status.${d.status}`)];
  if (x.reason && d.status !== "ready") parts.push(t(`docs.why.${x.reason}`, { defaultValue: String(x.reason) }));
  if (d.status === "ready" && x.passages !== undefined) parts.push(t("docs.passages", { n: x.passages }));
  if (x.pages) parts.push(t("docs.pages", { n: x.pages }));
  if (x.rows) parts.push(t("docs.rows", { n: x.rows }));
  if (x.unread_pages?.length && d.status === "ready") parts.push(t("docs.unread_pages", { pages: ranges(x.unread_pages) }));
  if (x.left_out) parts.push(t("docs.left_out", { n: x.passages }));
  return parts.join(" · ");
}

export function Documents({ workId, initial, onChanged }: { workId: number; initial: DocumentView[]; onChanged: () => void }) {
  const { t } = useTranslation();
  const [docs, setDocs] = useState(initial);
  const [role, setRole] = useState<AttachRole>("supplement");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => setDocs(initial), [initial]);
  const waiting = docs.some((d) => d.status === "pending");
  useEffect(() => { // the background job reads them
    if (!waiting) return;
    const timer = window.setInterval(() => api.documents(workId).then((r) => setDocs(r.documents)).catch(() => undefined), POLL_MS);
    return () => window.clearInterval(timer);
  }, [waiting, workId]);

  async function add(list: FileList | null) {
    const files = Array.from(list ?? []);
    if (!files.length || busy) return;
    setBusy(true);
    setMsg(null);
    try {
      const r = await api.attachDocuments(workId, files, role);
      setDocs(r.documents);
      setMsg({ ok: true, text: t("docs.added", { n: files.length }) });
    } catch (e) {
      const d = e instanceof ApiError ? (e.detail as { code?: string; file?: string | null } | null) : null;
      setMsg({ ok: false, text: d?.code ? t(`docs.error.${d.code}`, { file: d.file ?? "", defaultValue: errorText(e, t) }) : errorText(e, t) });
    } finally {
      setBusy(false);
    }
  }
  async function remove(d: DocumentView) {
    if (!window.confirm(t("docs.remove_confirm", { name: d.name }))) return;
    try {
      setDocs((await api.detachDocument(workId, d.link_key)).documents);
      onChanged();
    } catch (e) {
      setMsg({ ok: false, text: errorText(e, t) });
    }
  }
  async function open(d: DocumentView) {
    try {
      await openDocument(workId, d.link_key, d.name, d.mime);
    } catch {
      setMsg({ ok: false, text: t("source.no_original") });
    }
  }
  return (
    <section className="card documents">
      <h2>{t("docs.title")}</h2>
      {docs.length ? (
        <ul className="plain">
          {docs.map((d) => (
            <li key={d.link_key}>
              <span className="badge">{t(`docs.role.${d.role}`)}</span>
              <span className="grow"><b>{d.name}</b> <span className="muted small">{statusText(d, t)}{d.status === "ready" && !d.original ? ` · ${t("docs.original_gone")}` : ""}{d.isolation === "unverified" ? ` · ${t("docs.by_hand")}` : ""}</span></span>
              {d.original && <button type="button" className="link small" onClick={() => open(d)}>{t("source.original")}</button>}
              {d.extraction_id === null && <button type="button" className="link danger small" onClick={() => remove(d)}>{t("docs.remove")}</button>}
            </li>
          ))}
        </ul>
      ) : <p className="muted small">{t("docs.only_rxf")}</p>}
      <div className="row wrap">
        <select value={role} onChange={(e) => setRole(e.target.value as AttachRole)} aria-label={t("docs.kind")}>
          {ROLES.map((r) => <option key={r} value={r}>{t(`docs.role.${r}`)}</option>)}
        </select>
        <input ref={input} type="file" multiple={role !== "main"} hidden accept={role === "main" ? ".pdf" : ".pdf,.md,.markdown,.txt,.csv,.tsv"}
          onChange={(e) => { add(e.target.files); e.target.value = ""; }} />
        <button type="button" disabled={busy} onClick={() => input.current?.click()}>{t("docs.add")}</button>
        <span className="muted small">{t("docs.hint")}</span>
      </div>
      {msg && <div className={`notice ${msg.ok ? "ok" : "error"}`}>{msg.text}</div>}
    </section>
  );
}

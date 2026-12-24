// SPDX-License-Identifier: Apache-2.0
// Where a hit comes from: the words of a statement, an issue, a card or a passage of a document, as
// they are stored, with the place to check them. Everything here is shown as plain text: papers and
// reports are data, never markup.
import { Fragment, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, errorText, type Evidence, type Excerpt, type Locator, type PassageHit } from "../api";
import { href } from "../router";

type T = (k: string, o?: Record<string, unknown>) => string;

const span = ([a, b]: [number, number]) => (a === b ? String(a) : `${a}–${b}`);

/** "SI 1 · Methods › Sampling · p. 4 · lines 12–18": as precise as the file allows. */
export function where(l: Locator | null | undefined, t: T): string {
  if (!l) return "";
  return [
    l.heading?.length ? l.heading.join(" › ") : null,
    l.label ?? null,
    l.pages ? t(l.pages[0] === l.pages[1] ? "source.page" : "source.pages", { p: span(l.pages) }) : null,
    l.rows ? t(l.rows[0] === l.rows[1] ? "source.row" : "source.rows", { n: span(l.rows) }) : null,
    l.columns ? t("source.columns", { n: span(l.columns) }) : null,
    l.lines && !l.rows ? t(l.lines[0] === l.lines[1] ? "source.line" : "source.lines", { n: span(l.lines) }) : null,
  ].filter(Boolean).join(" · ");
}

/** The stored text with the words that were looked for marked. */
export function Marked({ text, terms }: { text: string; terms?: string[] }) {
  const words = (terms ?? []).filter(Boolean).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  if (!words.length) return <>{text}</>;
  const parts = text.split(new RegExp(`(${words.join("|")})`, "gi"));
  return <>{parts.map((p, i) => (i % 2 ? <mark key={i}>{p}</mark> : <Fragment key={i}>{p}</Fragment>))}</>;
}

function snippetOf(v: Evidence, sep: string): string {
  const [before, after] = v.clipped ?? [false, false];
  return (before ? "… " : "") + v.snippet.trim().replace(/\n+/g, sep) + (after ? " …" : "");
}

export function Verification({ v }: { v: Evidence["verification"] }) {
  const { t } = useTranslation();
  if (v === "unverified") return null; // the normal case; said in the opened excerpt
  return <span className={`pill ${v === "checked" ? "ok" : v === "disputed" ? "warn" : ""}`}>{t(`source.verification.${v}`)}</span>;
}

/** One thing a paper says that answers the search, under the asset it is about. */
export function EvidenceItem({ v, name }: { v: Evidence; name?: string }) {
  const { t } = useTranslation();
  const statement = v.source_kind === "claim_statement";
  // a question is only the way it was found: what is shown is what the paper says, and its limits
  const asked = v.source_kind === "question";
  // the claim's own wording is the title already
  const body = asked ? (v.boundary ?? "") : statement ? (v.boundary ?? "") : snippetOf(v, " · ");
  return (
    <li className={`found ${v.stance === "contradicts" ? "against" : ""}`}>
      <span className="tags small">
        <b>{t(v.stance === "contradicts" ? "source.kind.against" : `source.kind.${v.source_kind}`)}</b>
        {v.evidence && <span className="evidence"><Marked text={v.evidence} terms={v.terms} /></span>}
        {!v.evidence && v.locator?.evidence && <span className="evidence">{v.locator.evidence}</span>}
        {v.evidence_type && <span className="pill">{t(`evidence.${v.evidence_type}`)}</span>}
        {v.logic_jump && <span className="pill warn">{t("paper.logic_jump")}</span>}
        <Verification v={v.verification} />
        <a className="from" href={href(`entity/${v.work_id}`)}>{v.title}{v.year ? ` (${v.year})` : ""}</a>
      </span>
      {asked && <span className="small">“<Marked text={v.question ?? v.snippet} terms={v.terms} />”</span>}
      {(statement || asked) && v.statement && v.statement !== name && <span className="small"><Marked text={v.statement} terms={asked ? [] : v.terms} /></span>}
      {body && <span className="small">{(statement || asked) && <span className="muted">{t("review.limits")}: </span>}<Marked text={body} terms={v.terms} /></span>}
      <Context v={v} />
    </li>
  );
}

/** A passage of a report, a paper or a supplement: a hit of its own, never an asset. */
export function PassageRow({ h }: { h: PassageHit }) {
  const { t } = useTranslation();
  return (
    <li className="hit passage">
      <div className="title">
        <span className="badge">{t(`docs.role.${h.role}`)}</span>
        <a href={href(`entity/${h.work_id}`)}>{h.title}</a>
        {h.year ? <span className="muted">({h.year})</span> : null}
      </div>
      <p className="muted small">{[h.file, where(h.locator, t)].filter(Boolean).join(" · ")}</p>
      <p className="quoted"><Marked text={snippetOf(h, "\n")} terms={h.terms} /></p>
      <Context v={h} folded={h.folded.length} />
    </li>
  );
}

/** The whole passage with what stands before and after it, and the way to the original. */
export function Context({ v, folded = 0 }: { v: Pick<Evidence, "chunk_key" | "terms">; folded?: number }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<Excerpt | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  if (!v.chunk_key) return null;
  async function toggle() {
    setOpen(!open);
    if (open || data) return;
    setMsg(null);
    try {
      setData(await api.excerpt(v.chunk_key as string));
    } catch (e) {
      setMsg(errorText(e, t));
    }
  }
  async function original(d: Excerpt) {
    if (!d.document) return;
    try {
      await openDocument(d.work_id, d.document.link_key, d.document.name, d.document.mime, d.locator?.pages?.[0]);
      setMsg(null);
    } catch {
      setMsg(t("source.no_original")); // the text below stays, with its place, to be copied
    }
  }
  async function copy(d: Excerpt) {
    const place = [d.title, d.document?.name, where(d.locator, t), d.locator?.evidence].filter(Boolean).join(" · ");
    const text = [...d.before.map((x) => x.text), d.text, ...d.after.map((x) => x.text)].join("\n\n");
    try {
      await navigator.clipboard.writeText(`${text}\n\n— ${place}`);
      setMsg(t("source.copied"));
    } catch {
      setMsg(t("source.copy_failed"));
    }
  }
  return (
    <div className="context">
      <button type="button" className="link small" aria-expanded={open} onClick={toggle}>
        {t(open ? "source.hide" : "source.show")}{!open && folded > 0 ? ` (${t("source.folded", { n: folded })})` : ""}
      </button>
      {open && msg && <p className="small muted" role="status">{msg}</p>}
      {open && data && (
        <div className="excerpt">
          {data.before.map((x) => <p key={x.chunk_key} className="aside">{x.text}</p>)}
          <p><Marked text={data.text} terms={v.terms} /></p>
          {data.after.map((x) => <p key={x.chunk_key} className="aside">{x.text}</p>)}
          <div className="row wrap small">
            <span className="muted">{[data.document?.name, where(data.locator, t), t(`source.verification.${data.verification}`)].filter(Boolean).join(" · ")}</span>
            <button type="button" className="link" onClick={() => copy(data)}>{t("source.copy")}</button>
            {data.document && <button type="button" className="link" onClick={() => original(data)}>{t("source.original")}</button>}
          </div>
        </div>
      )}
    </div>
  );
}

/** Show a stored PDF at its page, or save any other file. Throws when it is not there. */
export async function openDocument(workId: number, linkKey: string, name: string, mime: string | null, page?: number): Promise<void> {
  const pdf = mime === "application/pdf";
  const win = pdf ? window.open("", "_blank") : null; // now, while the click still allows it
  let url: string;
  try {
    url = URL.createObjectURL(await api.documentFile(workId, linkKey));
  } catch (e) {
    win?.close();
    throw e;
  }
  if (win) {
    win.opener = null;
    win.location.href = url + (page ? `#page=${page}` : "");
  } else {
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    a.click();
  }
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

// SPDX-License-Identifier: Apache-2.0
// What each paper says about one asset, paper by paper: its fields with who they come from, the place
// to check them, and the questions the item is found by. Nothing here is merged between papers.
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { api, errorText, type Card, type ItemField, type Origin, type Statement } from "../api";
import { href } from "../router";
import { openDocument, Verification, where } from "./SourceExcerpt";

/** Who says it: the paper, a model's suggestion, or the user. */
export function OriginBadge({ origin }: { origin: Origin | null | undefined }) {
  const { t } = useTranslation();
  if (!origin) return null;
  return <span className={`pill origin ${origin}`}>{t(`origin_of.${origin}`)}</span>;
}

/** The fields of one item; a list stays a list. */
export function Fields({ fields }: { fields: ItemField[] }) {
  const { t } = useTranslation();
  if (!fields.length) return null;
  return (
    <>
      <dl className="attrs fields">
        {fields.map((f) => (
          <div key={f.name}>
            <dt>{t(`field.${f.name}`, { defaultValue: f.name })}<OriginBadge origin={f.origin} /></dt>
            <dd>{f.values.length > 1 ? <ul>{f.values.map((v, i) => <li key={i}>{v}</li>)}</ul> : f.values[0]}</dd>
          </div>
        ))}
      </dl>
      {fields.some((f) => !f.origin) && <p className="muted small">{t("origin_of.unknown")}</p>}
    </>
  );
}

/** The questions an item is found by. A correction is a decision; the export keeps its own. */
export function Questions({ v, entityKey, onChanged }: { v: Statement; entityKey?: string; onChanged: () => void }) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const editable = !!v.source_sha && !!v.item_path;
  async function save() {
    try {
      await api.decide("set_questions", {
        work: v.work_key, sha: v.source_sha, path: v.item_path, key: entityKey,
        questions: (draft ?? "").split("\n").map((q) => q.trim()).filter(Boolean),
      });
      setDraft(null);
      setMsg(null);
      onChanged();
    } catch (e) {
      setMsg(errorText(e, t));
    }
  }
  async function copy() {
    try {
      await navigator.clipboard.writeText(v.questions.join("\n"));
      setMsg(t("question.copied"));
    } catch {
      setMsg(t("source.copy_failed"));
    }
  }
  if (draft !== null) {
    return (
      <div className="questions">
        <label className="small">{t("question.edit_hint")}
          <textarea rows={Math.max(3, v.questions.length + 1)} value={draft} onChange={(e) => setDraft(e.target.value)} autoFocus />
        </label>
        <div className="row small">
          <button type="button" className="primary" onClick={save}>{t("edit.save")}</button>
          <button type="button" onClick={() => { setDraft(null); setMsg(null); }}>{t("edit.cancel")}</button>
          {msg && <span className="error" role="alert">{msg}</span>}
        </div>
      </div>
    );
  }
  if (!v.questions.length && !editable) return null;
  return (
    <div className="questions small">
      {v.questions.length > 0 && (
        <><span className="muted">{t("question.title")}</span>
          <ul>{v.questions.map((q) => <li key={q}>{q}</li>)}</ul></>
      )}
      <span className="row wrap">
        {v.questions.length > 0 && <button type="button" className="link" onClick={copy}>{t("question.copy")}</button>}
        {editable && <button type="button" className="link" onClick={() => setDraft(v.questions.join("\n"))}>{t(v.questions.length ? "question.edit" : "question.add")}</button>}
        {msg && <span className="muted" role="status">{msg}</span>}
      </span>
    </div>
  );
}

/** Where in the paper, with the way to the original file when the library has it. */
export function Place({ v }: { v: Statement }) {
  const { t } = useTranslation();
  const [msg, setMsg] = useState<string | null>(null);
  const at = [v.locator?.doc && v.locator.doc !== "main" ? v.locator.doc : null, where(v.locator, t)].filter(Boolean).join(" · ");
  const d = v.document;
  async function open() {
    if (!d) return;
    try {
      await openDocument(v.work_id, d.link_key, d.name, d.mime, v.locator?.pages?.[0]);
      setMsg(null);
    } catch {
      setMsg(t("source.no_original"));
    }
  }
  return (
    <>
      {v.evidence && <span className="evidence">{v.evidence}</span>}
      {at && <span className="muted">{at}</span>}
      {d && <button type="button" className="link" onClick={open}>{t("source.original")}</button>}
      <Verification v={v.verification} />
      {msg && <span className="muted" role="status">{msg}</span>}
    </>
  );
}

const NAMING = ["name", "text", "evidence", "evidence_type"]; // said by the title and the place
const SHARED = ["accession", "organism", "tissue", "modality", "scale", "io"]; // the page has them once already

/** Dataset, method, idea, observation: what every paper says about it. */
export function PaperStatements({ card, onChanged }: { card: Card; onChanged: () => void }) {
  const { t } = useTranslation();
  const list = (card.statements ?? []).filter((v) => v.fields.length || v.questions.length);
  if (card.type === "claim" || !list.length) return null;
  const shown = (v: Statement) => v.fields.filter((f) => !NAMING.includes(f.name)
    && !(SHARED.includes(f.name) && f.values.length === 1 && String(card.attrs[f.name] ?? "") === f.values[0]));
  const papers = new Set(list.map((v) => v.work_id)).size;
  return (
    <section className="card by-paper">
      <h2>{papers === 1 ? t("statement.one") : t("statement.many", { n: papers })}</h2>
      <ul className="plain">
        {list.map((v) => {
          const other = v.fields.find((f) => f.name === "text" && f.values[0] !== card.name)?.values[0];
          return (
            <li key={v.chunk_key} className="statement">
              <span><a href={href(`entity/${v.work_id}`)}><b>{v.title}</b></a>{v.year ? <span className="muted"> ({v.year})</span> : null}</span>
              <span className="tags small"><Place v={v} /></span>
              {other && <p>{other}</p>}
              <Fields fields={shown(v)} />
              <Questions v={v} entityKey={card.key} onChanged={onChanged} />
            </li>
          );
        })}
      </ul>
    </section>
  );
}

/** The user's own idea or claim from an observation. The observation stays; the new entry links to it. */
export function Derive({ card, onDone }: { card: Card; onDone: () => void }) {
  const { t } = useTranslation();
  const [as, setAs] = useState<"idea" | "claim">("idea");
  const [text, setText] = useState(card.name);
  const [kind, setKind] = useState("speculative");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  async function make() {
    try {
      const r = as === "idea"
        ? await api.decide("create_idea", { text: text.trim(), links: [card.key] })
        : await api.decide("derive_claim", { observation: card.key, text: text.trim(), evidence_type: kind });
      setMsg({ ok: true, text: t("edit.done", { id: r.id }) });
      onDone();
    } catch (e) {
      setMsg({ ok: false, text: errorText(e, t) });
    }
  }
  return (
    <details className="edit-menu derive">
      <summary>{t("derive.title")}</summary>
      <p className="hint">{t("derive.hint")}</p>
      <div className="row wrap" role="radiogroup" aria-label={t("derive.title")}>
        {(["idea", "claim"] as const).map((x) => (
          <label key={x} className={`chip t-${x} ${as === x ? "on" : ""}`}><input type="radio" name="derive" checked={as === x} onChange={() => setAs(x)} />{t(`type.${x}`)}</label>
        ))}
        {as === "claim" && (
          <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label={t("attr.evidence_type")}>
            {["causal", "correlational", "speculative"].map((k) => <option key={k} value={k}>{t(`evidence.${k}`)}</option>)}
          </select>
        )}
      </div>
      <textarea rows={2} value={text} onChange={(e) => setText(e.target.value)} aria-label={t("derive.text")} />
      <div className="row"><button className="primary" disabled={!text.trim()} onClick={make}>{t("derive.save")}</button></div>
      {msg && <div className={`notice ${msg.ok ? "ok" : "error"}`}>{msg.text}</div>}
    </details>
  );
}

/** An export that brought no review cards: they are made only when the user says so. */
export function CardOffer({ work, sha }: { work: string; sha: string }) {
  const { t } = useTranslation();
  const [state, setState] = useState<"idle" | "busy" | "done" | string>("idle");
  async function make() {
    setState("busy");
    try {
      await api.decide("make_cards", { work, sha });
      setState("done");
    } catch (e) {
      setState(errorText(e, t));
    }
  }
  if (state === "done") return <div className="small muted">{t("cards_offer.done")}</div>;
  return (
    <div className="row wrap small">
      <span className="muted">{t("cards_offer.none")}</span>
      <button type="button" className="ghost small" disabled={state === "busy"} onClick={() => void make()}>{t("cards_offer.make")}</button>
      {state !== "idle" && state !== "busy" && <span className="danger">{state}</span>}
    </div>
  );
}

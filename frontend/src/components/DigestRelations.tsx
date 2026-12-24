// SPDX-License-Identifier: Apache-2.0
// Relations between findings of two papers: what waits for an answer, with the words of both sides, and
// what was agreed, "shown" apart from "could be tested with" and from "a hypothesis".
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { api, errorText, type Answered, type Digest, type DigestSide } from "../api";
import { useUndo } from "../hooks";
import { href } from "../router";
import { EvidencePill, UNDIRECTED } from "./DiscoveryReview";
import { EntityLink, TypeBadge } from "./common";

type Pending = Digest["relations"]["pending"][number];

function Side({ s }: { s: DigestSide }) {
  return (
    <div className="side">
      <div className="lbl"><TypeBadge type={s.type} /></div>
      <div className="name"><EntityLink e={s} /></div>
      {s.papers.map((p) => <a key={p.id} className="small muted" href={href(`entity/${p.id}`)}>{p.title}{p.year ? ` (${p.year})` : ""}</a>)}
      {s.refs.slice(0, 2).map((r, i) => r.text && r.text !== s.name && <blockquote key={i} className="small">{r.text}</blockquote>)}
    </div>
  );
}

export function DigestRelations({ r, onChanged }: { r: Digest["relations"]; onChanged: () => void }) {
  const { t } = useTranslation();
  const [given, setGiven] = useState<{ p: Pending; action: string; out: Answered }[]>([]); // answered here, still to be taken back
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const { undoing, undo } = useUndo(onChanged);
  async function answer(p: Pending, action: string) {
    setBusy(true);
    try {
      const out = await api.resolve(p.item_id, action);
      if (out.decision_id) setGiven((g) => [{ p, action, out }, ...g]);
      setErr(null);
      onChanged();
    } catch (e) {
      setErr(errorText(e, t));
    } finally {
      setBusy(false);
    }
  }
  async function takeBack(out: Answered) {
    try {
      await undo(out);
      setGiven((g) => g.filter((x) => x.out !== out));
    } catch (e) {
      setErr(errorText(e, t));
    }
  }
  const name = (p: Pending) => `${p.src.name} – ${t(`edge.${p.type}`)} – ${p.dst.name}`;
  const [all, setAll] = useState(false);
  const shown = all ? r.pending : r.pending.slice(0, 5);
  const agreed = (["shown", "potential", "tentative"] as const).filter((s) => r.confirmed[s].length);
  return (
    <section className="stack-sm" id="relations">
      <div className="row wrap"><h3 className="grow">{t("relation.title")}</h3>
        {r.waiting > 0 && <a className="small" href={href("review?kind=relation")}>{t("relation.all_waiting", { n: r.waiting })} →</a>}</div>
      <p className="hint">{t("relation.sub")}</p>
      {err && <div className="notice error small">{err}</div>}
      {given.map((g) => (
        <div key={g.p.item_id} className="notice ok small row wrap" role="status"><span className="grow">{t(`relation.action.${g.action}`)}: {name(g.p)}</span>
          <button type="button" className="link" disabled={undoing} onClick={() => takeBack(g.out)}>{t(undoing ? "review.undoing" : "decisions.undo")}</button></div>
      ))}
      {!r.pending.length && !agreed.length && <p className="muted small">{t("relation.none")}</p>}
      {shown.map((p) => (
        <div className="card pair relation" key={p.item_id}>
          <Side s={p.src} />
          <div className="link-mark"><span className="verb">{t(`edge.${p.type}`)}</span><b>{UNDIRECTED.includes(p.type) ? "↔" : "→"}</b><EvidencePill s={p.status_of_evidence} /></div>
          <Side s={p.dst} />
          <p className="across small"><span className="muted">{t("relation.why_asked")}:</span> {t(`relation.rule.${p.rule}`, { defaultValue: p.rule })} · {t(`relation.status_hint.${p.status_of_evidence}`)}</p>
          {p.judgement && (
            <div className="agent-note across small"><b>{t(`relation.holds.${p.judgement.holds}`, { model: p.judgement.model, type: t(`edge.${p.judgement.type}`) })}</b>
              <p>{p.judgement.rationale}</p>
              {p.judgement.conditions && <p><span className="muted">{t("relation.conditions")}:</span> {p.judgement.conditions}</p>}
              {p.judgement.counterevidence && <p><span className="muted">{t("relation.counterevidence")}:</span> {p.judgement.counterevidence}</p>}</div>
          )}
          <div className="pair-actions">
            <a className="btn-link" href={href(`review?kind=relation&item=${p.item_id}`)}>{t("relation.open_form")}</a><span className="grow" />
            <button type="button" className="primary" disabled={busy} onClick={() => answer(p, "accept")}>{t("relation.action.accept")}</button>
            <button type="button" disabled={busy} onClick={() => answer(p, "reject")}>{t("relation.action.reject")}</button>
            <button type="button" className="ghost" disabled={busy} onClick={() => answer(p, "skip")}>{t("review.action.skip")}</button>
          </div>
        </div>
      ))}
      {shown.length < r.pending.length && <div><button type="button" onClick={() => setAll(true)}>{t("common.show_more", { n: r.pending.length - shown.length })}</button></div>}
      {r.held > 0 && <p className="small muted">{t("relation.held", { n: r.held })}</p>}
      {agreed.map((s) => (
        <div key={s} className="stack-sm">
          <h4>{t(`relation.confirmed.${s}`, { n: r.confirmed[s].length })}</h4>
          <ul className="plain related">
            {r.confirmed[s].map((c) => (
              <li key={`${c.src.key} ${c.type} ${c.dst.key}`}><EntityLink e={c.src} /> <span className="muted">{t(`edge.${c.type}`)} {UNDIRECTED.includes(c.type) ? "↔" : "→"}</span> <EntityLink e={c.dst} />
                {c.rationale && <p className="small">{c.rationale}</p>}
                {c.conditions && <p className="small"><span className="muted">{t("relation.conditions")}:</span> {c.conditions}</p>}
                {c.counterevidence && <p className="small"><span className="muted">{t("relation.counterevidence")}:</span> {c.counterevidence}</p>}</li>
            ))}
          </ul>
        </div>
      ))}
    </section>
  );
}

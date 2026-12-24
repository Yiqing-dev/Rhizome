// SPDX-License-Identifier: Apache-2.0
// Papers for and against a claim. One square is one paper, everywhere: filled = strong evidence,
// half = medium, empty = weak.
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { api, errorText, type BalancePaper, type Card, type Disagreement, type SidePaper } from "../api";
import { href } from "../router";
import { EntityLink } from "./common";
import { useTip } from "./Tip";
import { Verification } from "./SourceExcerpt";
import { Fields, Questions } from "./Statements";
import { showToast } from "./Toast";

type Tip = ReturnType<typeof useTip>;

function Square({ p, tip, note }: { p: SidePaper; tip: Tip; note?: string }) {
  const { t } = useTranslation();
  const strength = p.strength ? t(`claim.evidence_${p.strength}`) : t("claim.evidence_unknown");
  return (
    <a className={`ev s-${p.strength ?? "none"}`} href={href(`entity/${p.work_id}`)} onClick={tip.hide}
      aria-label={[p.paper, p.year, note, strength].filter(Boolean).join(" · ")}
      {...tip.on(<><b>{p.paper}</b><span>{[p.year, note, strength].filter(Boolean).join(" · ")}</span></>)} />
  );
}

export function StrengthKey() {
  const { t } = useTranslation();
  return (
    <span className="strength-key">
      <span>{t("claim.key")}</span>
      {(["strong", "medium", "weak"] as const).map((s) => <span key={s}><i className={`ev s-${s}`} />{t(`strength.${s}`)}</span>)}
    </span>
  );
}

/** Papers by year, those for the claim above the line and those against it below. */
function ByYear({ pro, con }: { pro: BalancePaper[]; con: BalancePaper[] }) {
  const { t } = useTranslation();
  const tip = useTip();
  const dated = [...pro, ...con].filter((p) => p.year);
  const years = dated.map((p) => p.year as number);
  const from = Math.min(...years), to = Math.max(...years);
  if (dated.length < 3 || from === to) return null;
  const span = Array.from({ length: to - from + 1 }, (_, i) => from + i);
  const every = Math.ceil(span.length / 12);
  const undated = pro.length + con.length - dated.length;
  return (
    <figure className="by-year">
      <div className="plot" style={{ gridTemplateColumns: `auto repeat(${span.length}, minmax(20px, 64px))` }}>
        <span className="side-name for">{t("edge.supports")}</span>
        {span.map((y) => <div key={y} className="stack-up for">{pro.filter((p) => p.year === y).map((p) => <Square key={p.edge_id} p={p} tip={tip} note={t("edge.supports")} />)}</div>)}
        <span className="axis" />
        {span.map((y, i) => <span key={y} className="axis">{i % every === 0 ? y : ""}</span>)}
        <span className="side-name against">{t("edge.contradicts")}</span>
        {span.map((y) => <div key={y} className="stack-down against">{con.filter((p) => p.year === y).map((p) => <Square key={p.edge_id} p={p} tip={tip} note={t("edge.contradicts")} />)}</div>)}
      </div>
      <figcaption><StrengthKey />{undated > 0 && <span className="muted">{t("claim.undated", { n: undated })}</span>}</figcaption>
      {tip.node}
    </figure>
  );
}

/** Every place in the paper that makes the claim, each with its own limits; the link itself holds only one. */
function placesOf(p: BalancePaper, card: Card, stance: "supports" | "contradicts") {
  const own = (card.statements ?? []).filter((v) => v.work_id === p.work_id && v.stance === stance);
  return own.length ? own.map((v) => ({ key: v.chunk_key ?? v.item_path ?? "", evidence: v.evidence, evidence_type: v.evidence_type,
    boundary: v.boundary, logic_jump: v.logic_jump, v }))
    : [{ key: "edge", evidence: p.evidence, evidence_type: p.evidence_type, boundary: p.boundary, logic_jump: p.logic_jump, v: null }];
}

function PaperRow({ p, card, stance, onChanged }: { p: BalancePaper; card: Card; stance: "supports" | "contradicts"; onChanged: () => void }) {
  const { t } = useTranslation();
  return (
    <li className={`statement ${p.status === "rejected" ? "rejected" : ""}`}>
      <span><i className={`ev s-${p.strength ?? "none"}`} aria-hidden /> <b>{p.year ?? "—"}</b> <a href={href(`entity/${p.work_id}`)}>{p.paper}</a></span>
      {placesOf(p, card, stance).map((x, i) => (
        <div key={x.key} className="place">
          <span className="tags small">
            {x.evidence && <span className="evidence">{x.evidence}</span>}
            {(x.evidence_type || (i === 0 && p.strength)) && (
              <span className="pill">{[x.evidence_type && t(`evidence.${x.evidence_type}`), i === 0 && p.strength && t(`strength.${p.strength}`)].filter(Boolean).join(" · ")}</span>
            )}
            {x.logic_jump && <span className="pill warn">{t("paper.logic_jump")}</span>}
            {x.v && <Verification v={x.v.verification} />}
          </span>
          {x.boundary && <span className="small"><span className="muted">{t("review.limits")}:</span> {x.boundary}</span>}
          {x.v && <Fields fields={x.v.fields.filter((f) => f.name === "reasoning" || f.name === "alternative_explanations")} />}
          {x.v && <Questions v={x.v} entityKey={card.key} onChanged={onChanged} />}
        </div>
      ))}
      <span className="tags small">
        {/* a paper that states the opposing claim is linked by your decision, not by a guess */}
        {p.inferred && !p.states && <span className="pill">{t("review.inferred")}</span>}
        {p.status === "rejected" && <span className="pill">{t("status.rejected")}</span>}
      </span>
      <EdgeActions src={p.work_key} dst={card.key} type={stance} status={p.status} onChanged={onChanged} />
    </li>
  );
}

/** Confirm or reject one link, as a decision that survives a rebuild. */
export function EdgeActions({ src, dst, type, status, onChanged }: { src: string; dst: string; type: string; status: string; onChanged: () => void }) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const set = async (s: string) => {
    if (busy) return;
    setBusy(true);
    try {
      await api.decide("edge_status", { src, dst, type, status: s });
      onChanged(); // the row's strike-through, pill and the graph follow the card, not local state
    } catch (err) {
      showToast(errorText(err, t));
    } finally {
      setBusy(false);
    }
  };
  return (
    <span className="edge-actions">
      {status !== "confirmed" && <button className="link" disabled={busy} onClick={() => set("confirmed")}>{t("action.confirm")}</button>}
      {status !== "rejected" && <button className="link danger" disabled={busy} onClick={() => set("rejected")}>{t("action.reject")}</button>}
    </span>
  );
}

/** The claim page: who says so, who says otherwise, on what evidence and within which limits. */
export function ClaimBalance({ card, onChanged }: { card: Card; onChanged: () => void }) {
  const { t } = useTranslation();
  const b = card.balance;
  if (!b) return null;
  const alive = (l: BalancePaper[]) => l.filter((p) => p.status !== "rejected");
  const pro = alive(b.supports), con = alive(b.contradicts);
  const direct = b.contradicts.filter((p) => !b.opposing.some((o) => o.id === p.states));
  const row = (p: BalancePaper, stance: "supports" | "contradicts") => <PaperRow key={p.edge_id} p={p} card={card} stance={stance} onChanged={onChanged} />;
  return (
    <section className="card balance">
      <ByYear pro={pro} con={con} />
      <div className="two-sides">
        <div className="for">
          <h2>{t("claim.for", { n: pro.length })}</h2>
          {b.supports.length ? <ul className="plain">{b.supports.map((p) => row(p, "supports"))}</ul> : <p className="muted small">{t("claim.for_none")}</p>}
        </div>
        <div className="against">
          <h2>{t("claim.against", { n: con.length })}</h2>
          {b.opposing.map((o) => (
            <div key={o.id} className="opposing">
              <p><span className="muted small">{t("claim.they_state")}</span> <EntityLink e={o} /></p>
              <ul className="plain">{b.contradicts.filter((p) => p.states === o.id).map((p) => row(p, "contradicts"))}</ul>
            </div>
          ))}
          {direct.length > 0 && (
            <>
              {b.opposing.length > 0 && <p className="muted small">{t("claim.direct")}</p>}
              <ul className="plain">{direct.map((p) => row(p, "contradicts"))}</ul>
            </>
          )}
          {!b.contradicts.length && !b.opposing.length && <p className="muted small">{t("claim.against_none")}</p>}
        </div>
      </div>
    </section>
  );
}

const SQUARES = 24;

function Side({ papers, tip }: { papers: SidePaper[]; tip: Tip }) {
  return (
    <div className="squares">
      <b>{papers.length}</b>
      <span>{papers.slice(0, SQUARES).map((p) => <Square key={p.work_id} p={p} tip={tip} />)}</span>
    </div>
  );
}

/** Under a topic: the claims papers disagree on, both sides facing each other. */
export function Disagreements({ items }: { items: Disagreement[] }) {
  const { t } = useTranslation();
  const tip = useTip();
  const [all, setAll] = useState(false);
  if (!items.length) return null;
  return (
    <section className="card figure versus">
      <header><h2>{t("topic.disagree", { n: items.length })}</h2><span className="grow" /><StrengthKey /></header>
      <ul className="plain">
        {items.slice(0, all ? undefined : 5).map((d) => (
          <li key={`${d.claim.id}-${d.opposing?.id ?? 0}`}>
            <EntityLink e={d.claim} />
            <Side papers={d.for} tip={tip} />
            <Side papers={d.against} tip={tip} />
            {d.opposing ? <EntityLink e={d.opposing} /> : <span className="muted">{t("claim.direct")}</span>}
          </li>
        ))}
      </ul>
      {items.length > 5 && !all && <button className="link" onClick={() => setAll(true)}>{t("common.show_more", { n: items.length - 5 })}</button>}
      {tip.node}
    </section>
  );
}

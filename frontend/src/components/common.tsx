// SPDX-License-Identifier: Apache-2.0
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { errorText, type EntityType, type Hit, type Source } from "../api";
import { href } from "../router";
import { LeafIcon } from "./icons";
import { EvidenceItem } from "./SourceExcerpt";
import { Skeleton, type SkeletonKind } from "./Skeleton";

export function TypeBadge({ type }: { type: EntityType | string }) {
  const { t } = useTranslation();
  return <span className={`badge t-${type}`}>{t(`type.${type}`)}</span>;
}

export function entityHref(e: { id: number; type: string }): string {
  return e.type === "topic" ? href(`topic/${e.id}`) : href(`entity/${e.id}`);
}

export function EntityLink({ e, className }: { e: { id: number; type: string; name: string }; className?: string }) {
  return <a className={className} href={entityHref(e)}>{e.name}</a>;
}

export function Sources({ sources, max = 3 }: { sources: Source[]; max?: number }) {
  const { t } = useTranslation();
  if (!sources.length) return null;
  return (
    <div className="sources">
      {sources.slice(0, max).map((s, i) => (
        <span key={i}>
          <span className="muted">{t(`edge.${s.edge}`)}</span>{" "}
          <a href={href(`entity/${s.work_id}`)}>{s.title}</a>
          {s.year ? <span className="muted"> ({s.year})</span> : null}
          {s.evidence ? <> · <span className="evidence">{s.evidence}</span></> : null}
        </span>
      ))}
      {sources.length > max ? <span className="muted small">+{sources.length - max}</span> : null}
    </div>
  );
}

export function ScoreBar({ value, type }: { value: number | null | undefined; type?: string }) {
  if (value === null || value === undefined) return null;
  const pct = Math.max(0, Math.min(1, value)) * 100;
  return (
    <span className={`score ${type ? `t-${type}` : ""}`} title={value.toFixed(3)}>
      <i style={{ "--w": `${pct}%` } as React.CSSProperties} />
      {value.toFixed(2)}
    </span>
  );
}

export function HitRow({ h, score }: { h: Hit; score?: number | null }) {
  const { t } = useTranslation();
  const shown = score ?? h.relevance ?? null;
  return (
    <li className={`hit t-${h.type}`}>
      <div className="title">
        <TypeBadge type={h.type} />
        <EntityLink e={h} />
        {h.status === "candidate" ? <span className="pill">{t("status.candidate")}</span> : null}
        {h.origin === "user" ? <span className="pill user">{t("origin.user")}</span> : null}
      </div>
      <Sources sources={h.sources} />
      {!!h.matched_evidence?.length && (
        <ul className="plain founds">{h.matched_evidence.map((v) => <EvidenceItem key={v.chunk_key ?? v.item_path} v={v} name={h.name} />)}</ul>
      )}
      {(shown !== null || h.external_id) && (
        <div className="meta">
          {h.external_id ? <code>{h.external_id}</code> : null}
          <ScoreBar value={shown} type={h.type} />
        </div>
      )}
    </li>
  );
}

/** Error notice, or while loading a skeleton in the shape of what the page will show. */
export function Loading({ error, loading, skeleton = "list" }: { error: unknown; loading: boolean; skeleton?: SkeletonKind }) {
  const { t } = useTranslation();
  if (error) {
    return <div className="notice error"><pre>{errorText(error, t)}</pre></div>;
  }
  return loading ? <Skeleton kind={skeleton} /> : null;
}

export function EmptyState({ title, hint, icon, children }: { title: string; hint?: string; icon?: ReactNode; children?: ReactNode }) {
  return (
    <div className="empty">
      {icon ?? <LeafIcon />}
      <b>{title}</b>
      {hint ? <span className="small">{hint}</span> : null}
      {children}
    </div>
  );
}

/** The colour of a link type, as a CSS value. */
export function edgeToken(e: string): string {
  const map: Record<string, string> = {
    about: "var(--c-topic)", applicable_to: "var(--c-topic)", proposes: "var(--c-idea)", uses: "var(--c-dataset)",
    produces: "var(--c-dataset)", evaluates: "var(--c-method)", supports: "var(--ok)", contradicts: "var(--err)",
    extends: "var(--c-method)", cites: "var(--c-modality)", is_a: "var(--c-work)", of_organism: "var(--c-organism)",
    of_modality: "var(--c-modality)", relates_to: "var(--c-idea)", records: "var(--c-observation)",
    has_concept: "var(--c-concept)", solves: "var(--c-method)", validates: "var(--c-dataset)", requires: "var(--c-dataset)",
    complements: "var(--c-idea)", inspired_by: "var(--c-idea)", alternative_to: "var(--c-method)", generalizes: "var(--c-claim)",
    explains: "var(--c-claim)", shares_assumption: "var(--c-claim)", violates_assumption: "var(--err)",
  };
  return map[e] ?? "var(--line-strong)";
}

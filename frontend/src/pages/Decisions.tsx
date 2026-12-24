// SPDX-License-Identifier: Apache-2.0
import { Fragment, useState } from "react";
import { useTranslation } from "react-i18next";
import { api, errorText, type Decision, type Named } from "../api";
import { EmptyState, Loading, entityHref } from "../components/common";
import { useLoad, useUndo } from "../hooks";
import { fmtDate } from "../i18n";

/** Everything you decided (merges, renames, rejections, withdrawn exports, ...), newest first;
 * each can be undone, after which the library is rebuilt without it. */
export default function DecisionsPage() {
  const { t, i18n } = useTranslation();
  const [offset, setOffset] = useState(0);
  const list = useLoad(() => api.decisions(50, offset), [offset]);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const { undoing, undo } = useUndo(list.reload); // names and states are right once the library is rebuilt

  async function takeBack(d: Decision) {
    const scope = t(`decisions.scope.${d.op}`, { defaultValue: "" });
    if (!window.confirm([scope, t("decisions.confirm", { id: d.id })].filter(Boolean).join("\n\n"))) return;
    setMsg({ ok: true, text: t("decisions.undoing", { id: d.id }) });
    try {
      const changed = await undo({ decision_id: d.id });
      setMsg({ ok: true, text: t(changed ? "decisions.undone" : "decisions.already", { id: d.id }) });
    } catch (e) {
      setMsg({ ok: false, text: errorText(e, t) });
    }
  }

  const rows = list.data?.decisions ?? [];
  return (
    <div className="stack">
      <div className="page-head">
        <div>
          <h1>{t("decisions.title")}</h1>
          <p className="sub">{t("decisions.hint")}</p>
        </div>
      </div>
      {msg && <div className={`notice ${msg.ok ? "ok" : "error"}`} role="status">{msg.text}</div>}
      <Loading error={list.error} loading={list.loading && !list.data} skeleton="table" />
      {list.data && !rows.length && <EmptyState title={t("decisions.empty")} />}
      {rows.length > 0 && (
        <table className="decisions">
          <thead><tr><th>#</th><th>{t("decisions.when")}</th><th>{t("decisions.what")}</th><th>{t("decisions.details")}</th><th /></tr></thead>
          <tbody>
            {rows.map((d) => (
              <tr key={d.id} className={d.revoked_at ? "revoked" : ""}>
                <td className="mono">{d.id}</td>
                <td className="small">{fmtDate(d.created_at, i18n.language)}</td>
                <td>{t(`decisions.op.${d.op}`, { defaultValue: d.op })}</td>
                <td className="small"><Details p={d.payload} names={list.data!.names} /></td>
                <td>{d.revoked_at
                  ? <span className="pill">{t("decisions.revoked")}</span>
                  : <button className="link danger" disabled={undoing} onClick={() => takeBack(d)}>{t("decisions.undo")}</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="row">
        {offset > 0 && <button onClick={() => setOffset(Math.max(0, offset - 50))}>{t("common.prev")}</button>}
        {offset + rows.length < (list.data?.total ?? 0) && <button onClick={() => setOffset(offset + 50)}>{t("common.next")}</button>}
      </div>
    </div>
  );
}

const SHOWN = ["from", "into", "concept", "key", "work", "src", "type", "dst", "a", "b", "axis", "name", "alias", "text", "status", "add", "members", "reject", "definition"];

/** What was decided, with the entries' present names. An entry that is gone keeps its key. */
function Details({ p, names }: { p: Record<string, unknown>; names: Record<string, Named> }) {
  const { t } = useTranslation();
  const one = (v: unknown) => {
    const e = typeof v === "string" ? names[v] : undefined;
    return e ? <a href={entityHref(e)}>{e.name}</a> : <span>{String(v).slice(0, 160)}</span>;
  };
  const value = (k: string, v: unknown) => {
    if (Array.isArray(v)) return <>{v.slice(0, 6).map((x, i) => <Fragment key={i}>{i > 0 && " · "}{one(x)}</Fragment>)}{v.length > 6 && ` +${v.length - 6}`}</>;
    if (k === "type") return <span>{t(`edge.${String(v)}`, { defaultValue: t(`type.${String(v)}`, { defaultValue: String(v) }) })}</span>;
    if (k === "axis") return <span>{t(`concept.axis.${String(v)}`)}</span>;
    if (k === "status") return <span>{t(`status.${String(v)}`, { defaultValue: String(v) })}</span>;
    return one(v);
  };
  if (p.src && p.dst && p.type) return <>{one(p.src)} <span className="muted">— {value("type", p.type)} →</span> {one(p.dst)}{p.status ? <> · {value("status", p.status)}</> : null}</>;
  const named = typeof p.key === "string" && names[p.key] ? names[p.key].name : null;
  const rows = SHOWN.filter((k) => !(k === "key" && named === p.name)).filter((k) => p[k] !== undefined && p[k] !== null && p[k] !== "" && !(Array.isArray(p[k]) && !(p[k] as unknown[]).length));
  return <>{rows.map((k, i) => <Fragment key={k}>{i > 0 && <br />}<span className="muted">{t(`decisions.field.${k === "key" && String(p.key).startsWith("concept:") ? "concept" : k}`)}:</span> {value(k, p[k])}</Fragment>)}</>;
}

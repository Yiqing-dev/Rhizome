// SPDX-License-Identifier: Apache-2.0
import { useTranslation } from "react-i18next";
import { api, errorText, type DocumentStatus, type JobView, type SourceKind } from "../api";
import { useJobFrom, useLoad } from "../hooks";
import { Loading } from "./common";

/** What the evidence index holds, and doing it again. All of it happens on this computer. */
export function IndexSettings() {
  const { t } = useTranslation();
  const st = useLoad(() => api.indexStatus(), []);
  const again = useJobFrom(() => api.reindex("all"), st.reload);
  const x = st.data;
  const files = Object.entries(x?.documents ?? {});
  const done = again.job?.status === "done" && !again.running;
  return (
    <section className="panel">
      <h2>{t("settings.index")}</h2>
      <p className="hint">{t("settings.index_hint")}</p>
      <Loading error={st.error} loading={st.loading && !x} />
      {x && (
        <dl className="attrs">
          <dt>{t("settings.index_entries")}</dt>
          <dd>{Object.entries(x.chunks).map(([k, n]) => `${t(`settings.index_kind.${k as SourceKind}`)} ${n}`).join(" · ") || "0"}</dd>
          <dt>{t("settings.index_files")}</dt>
          <dd>{files.length ? files.map(([role, by]) => (
            <div key={role}>{t(`docs.role.${role}`)}: {Object.entries(by ?? {}).map(([k, n]) => `${t(`docs.status.${k as DocumentStatus}`)} ${n}`).join(" · ")}</div>
          )) : t("settings.index_no_files")}</dd>
        </dl>
      )}
      {x?.records === "partial" && <p className="hint">{t("source.index_partial")}</p>}
      {!!x?.without_vector && <p className="hint">{t("source.index_words_only", { n: x.without_vector })}</p>}
      <div className="row wrap">
        <button onClick={again.start} disabled={again.running}>{again.running ? t("jobs.running") : t("settings.index_again")}</button>
        {done && <span className="pill ok">{t("settings.index_done")}</span>}
      </div>
      {(again.error || again.job?.status === "failed") && <div className="notice error">{again.error ? errorText(again.error, t) : firstLine(again.job)}</div>}
    </section>
  );
}

const firstLine = (j: JobView | null) => (j?.error ?? "").split("\n")[0];

// SPDX-License-Identifier: Apache-2.0
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { api, errorText, type JobView, type SystemInfo } from "../api";
import { useModelJobs } from "../hooks";
import { SettingsIcon } from "./icons";

type Kind = "embedder" | "reranker" | "nli";
const BUILTIN: Record<Kind, string> = { embedder: "hashing", reranker: "lexical", nli: "none" };
const NAMES: Record<string, string> = {
  "e5-small": "multilingual-e5-small", "bge-m3": "bge-m3", "bge-reranker-v2-m3": "bge-reranker-v2-m3",
  mdeberta: "mDeBERTa-v3-base-xnli",
};
const size = (bytes: number) => (bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.round(bytes / 1e6)} MB`);

/** How far a download or a rebuild is; an empty bar while the step has nothing to count yet. */
function JobProgress({ job, text }: { job: JobView; text: string }) {
  const p = job.progress;
  const pct = p?.total ? Math.min(100, Math.round((100 * (p.done ?? 0)) / p.total)) : 0;
  return (
    <div className="grow stack-sm">
      <span className="small">{text}</span>
      <div className="progress" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} aria-label={text}>
        <div style={{ width: `${pct}%` }} /></div>
    </div>
  );
}

/** Which models read the library: chosen here, downloaded on the spot, used once they are complete. */
export function ModelSettings({ s, si, patch, reload }: {
  s: Record<string, any>; si: SystemInfo | null; patch: (b: Record<string, unknown>) => Promise<void>; reload: () => void;
}) {
  const { t } = useTranslation();
  const [err, setErr] = useState<string | null>(null);
  const jobs = useModelJobs(reload);
  const { download, wanted, rebuild, ended } = jobs;

  async function choose(b: Record<string, unknown>) {
    setErr(null);
    try {
      await patch(b);
    } catch (e) {
      setErr(errorText(e, t));
    }
    jobs.follow();
  }
  // choosing the model already in use calls a download off
  const cancel = () => choose(Object.fromEntries(Object.keys(wanted).map((k) => [k, s[k]])));

  const select = (kind: Kind, off: string) => (
    <select value={wanted[kind] ?? s[kind]} disabled={rebuild?.status === "running"} onChange={(e) => choose({ [kind]: e.target.value })}>
      <option value={BUILTIN[kind]}>{off}</option>
      {(si?.models ?? []).filter((m) => m.kind === kind).map((m) => (
        <option key={m.key} value={m.key} disabled={!si?.models_available}>
          {NAMES[m.key] ?? m.key} · {t(m.downloaded ? "settings.model_here" : "settings.model_size", { size: size(m.bytes) })}</option>))}
    </select>
  );
  const p = download?.progress;
  const step = rebuild?.progress?.step;
  return (
    <section className="panel">
      <h2><SettingsIcon />{t("settings.models")}</h2>
      <p className="hint">{t("settings.models_hint")}</p>
      {si && !si.models_available && <div className="notice warn">{t("settings.models_not_installed")}</div>}
      <div className="form-grid">
        <label>{t("settings.embedder")}
          {select("embedder", t("settings.builtin"))}
          <span className="hint">{t(s.embedder === "hashing" ? "settings.lexical_only" : "settings.embedder_hint")}</span></label>
        <label>{t("settings.reranker")}
          {select("reranker", t("settings.builtin"))}
          <span className="hint">{t("settings.reranker_hint")}</span></label>
        <label>{t("settings.nli")}
          {select("nli", t("settings.off"))}
          <span className="hint">{t("settings.nli_hint")}</span></label>
        <label>{t("settings.inference")}
          <select value={s.inference_backend} onChange={(e) => choose({ inference_backend: e.target.value })}>
            <option value="queue">{t("settings.inference_queue")}</option>
            <option value="local" disabled={si ? !si.local_llm_available : false}>{t("settings.inference_local")}</option>
            <option value="anthropic" disabled={si ? !si.anthropic_available : false}>{t("settings.inference_anthropic")}</option>
          </select></label>
      </div>
      {s.inference_backend === "anthropic" && <p className="hint">{t("settings.anthropic_see_panel")}</p>}
      {err && <div className="notice error">{err}</div>}
      {download && (
        <div className="notice row wrap">
          <JobProgress job={download} text={p?.total
            ? t("settings.model_downloading", { model: NAMES[p.model ?? ""] ?? p.model, done: size(p.done ?? 0), total: size(p.total) })
            : t("settings.model_download_starts")} />
          <button onClick={cancel}>{t("settings.model_cancel")}</button>
        </div>
      )}
      <div className="row wrap">
        <button onClick={async () => { await api.runJob("rebuild").catch((e) => setErr(errorText(e, t))); jobs.follow(); }} disabled={!!rebuild}>
          {rebuild ? t("jobs.running") : t("settings.rebuild")}</button>
        {rebuild
          ? <JobProgress job={rebuild} text={step ? t(`jobs.step.${step}`, { done: rebuild.progress?.done ?? 0, total: rebuild.progress?.total ?? 0 })
            : t("jobs.step.graph")} />
          : <span className="hint">{t("settings.rebuild_hint")}</span>}
      </div>
      {ended?.status === "done" && ended.kind === "rebuild" && (
        <div className="notice ok">
          {t("jobs.rebuild_done", { entities: ended.result?.entities ?? 0, seconds: ended.result?.seconds ?? 0 })}
          {(ended.result?.warnings ?? []).map((w: string) => <div key={w} className="small">{w}</div>)}
        </div>
      )}
      {ended?.status === "failed" && (
        <div className="notice error">
          {ended.kind === "download_model" && <p>{t("settings.model_download_failed")}</p>}
          <pre>{(ended.error ?? "").split("\nTraceback")[0]}</pre>
        </div>
      )}
    </section>
  );
}

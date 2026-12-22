// SPDX-License-Identifier: Apache-2.0
import { lazy, Suspense, useEffect, useRef, useState, useCallback } from "react";
import { useTranslation } from "react-i18next";
import { api, errorText, type Stats } from "./api";
import { ErrorBoundary } from "./components/ErrorBoundary";
import ImportOverlay from "./components/ImportOverlay";
import { Skeleton } from "./components/Skeleton";
import { isLocked, refresh as refreshImport, useImport } from "./importStore";
import { showToast, Toasts } from "./components/Toast";
import { ChevronIcon, Mark, SearchIcon } from "./components/icons";
import { useJob, useModelJobs, useRefreshOnFocus } from "./hooks";
import { backendLang, setLanguage } from "./i18n";
import { go, href, useRoute } from "./router";
import Home from "./pages/Home";
import SearchPage, { searchKey } from "./pages/Search";
import TopicPage from "./pages/Topic";
import ReviewPage from "./pages/Review";
import CardsPage from "./pages/Cards";
import DigestPage from "./pages/Digest";
import SettingsPage from "./pages/Settings";
import DecisionsPage from "./pages/Decisions";

// graph libraries (Cytoscape, sigma) load only when a graph view is opened
const EntityPage = lazy(() => import("./pages/Entity"));
const MapPage = lazy(() => import("./pages/Map"));

// The main surface stays small: what you do every day. Maintenance and analysis views live in "More".
const NAV = [["", "nav.home"], ["map", "nav.map"], ["cards", "nav.cards"]] as const;
const MORE = [["search", "nav.search"], ["review", "nav.review"], ["digest", "nav.digest"], ["decisions", "nav.decisions"]] as const;

function MoreMenu({ head, queue }: { head: string; queue: number }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  useEffect(() => setOpen(false), [head]);  // navigating closes it
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!(e.target as Element).closest?.(".more-menu")) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("click", close);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("click", close); document.removeEventListener("keydown", esc); };
  }, [open]);
  const active = MORE.some(([p]) => p === head);
  return (
    <div className="more-menu">
      <button type="button" className={`nav-more ${active ? "active" : ""}`} aria-haspopup="menu" aria-expanded={open}
        onClick={() => setOpen((o) => !o)}>
        {t("nav.more")}{queue > 0 ? <span className="nav-count">{queue}</span> : null}<ChevronIcon />
      </button>
      {open && (
        <div className="menu" role="menu">
          {MORE.map(([p, k]) => (
            <a key={p} role="menuitem" href={href(p)} className={head === p ? "active" : ""}>
              {t(k)}{p === "review" && queue > 0 ? <span className="nav-count">{queue}</span> : null}
            </a>
          ))}
        </div>
      )}
    </div>
  );
}

function TopbarSearch() {
  const { t } = useTranslation();
  const [q, setQ] = useState("");
  return (
    <form className="topbar-search" role="search" onSubmit={(e) => { e.preventDefault(); if (q.trim()) { go("search", { q }); setQ(""); } }}>
      <SearchIcon />
      <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("search.placeholder")} aria-label={t("nav.search")} />
    </form>
  );
}

function LangToggle() {
  const { t, i18n } = useTranslation();
  const cur = i18n.language.startsWith("zh") ? "zh-CN" : "en";
  const pick = (l: "en" | "zh-CN") => {
    setLanguage(l);
    api.patchSettings({ language: backendLang(l) }).catch(() => undefined);
  };
  return (
    <div className="lang-toggle" role="group">
      <button type="button" className={cur === "en" ? "active" : ""} onClick={() => pick("en")} lang="en">{t("lang.short_en")}</button>
      <button type="button" className={cur === "zh-CN" ? "active" : ""} onClick={() => pick("zh-CN")} lang="zh-CN">{t("lang.short_zh")}</button>
    </div>
  );
}

/** A model named in settings.json that this program cannot load (e.g. bge-m3 chosen from a pip
 * install, while the desktop app has only the built-in models): every ingest and search fails,
 * so say it on every page and offer the fix. */
function ModelBanner() {
  const { t } = useTranslation();
  const [problems, setProblems] = useState<{ kind: string; model: string; missing: string }[]>([]);
  const [stale, setStale] = useState<{ model: string | null; current: string | null } | null>(null);
  const [done, setDone] = useState(false);
  const rebuild = useJob("rebuild", () => setStale(null));
  const check = useCallback(() => {
    api.system().then((s) => {
      setProblems(s.model_problems ?? []);
      setStale(s.index?.stale ? s.index : null);
    }).catch(() => undefined);
  }, []);
  useEffect(check, [check]);
  const { download: fetching, rebuild: rebuilding, ended, follow } = useModelJobs(check);
  useEffect(() => { if (ended?.kind === "download_model" && ended.status === "failed") showToast((ended.error ?? "").split("\n")[0]); }, [ended]);
  const fetchFiles = async () => {  // choosing the same models again fetches what is missing
    await api.patchSettings(Object.fromEntries(problems.map((p) => [p.kind, p.model]))).catch((e) => showToast(errorText(e, t)));
    follow();
  };
  if (!problems.length && stale && (!rebuilding || rebuild.running)) {  // a new model rebuilds by itself
    return (
      <div className="notice warn banner">
        <div className="row wrap">
          <span className="grow">{t("models.index_stale", { index: stale.model, current: stale.current })}</span>
          <button className="primary" onClick={rebuild.start} disabled={rebuild.running}>
            {rebuild.running ? t("jobs.running") : t("settings.rebuild")}</button>
        </div>
      </div>
    );
  }
  if (!problems.length) return null;
  if (fetching) return <div className="notice warn banner">{t("models.downloading")}</div>;
  const useBuiltin = async () => {
    await api.patchSettings({ embedder: null, reranker: null, nli: null });  // rebuilds by itself
    setDone(true);
  };
  const files = problems.every((p) => p.missing === "files");  // the runtime is fine, only the files are not here
  return (
    <div className={`notice banner ${done ? "ok" : "error"}`}>
      {done ? t("models.switched") : (
        <div className="row wrap">
          <span className="grow">{t(files ? "models.files_missing" : "models.unavailable", { models: problems.map((p) => p.model).join(", ") })}</span>
          {files && <button className="primary" onClick={fetchFiles}>{t("models.download")}</button>}
          <button className={files ? "" : "primary"} onClick={useBuiltin}>{t("models.use_builtin")}</button>
        </div>
      )}
    </div>
  );
}

/** While a rebuild runs, changes are refused (503): say so on every page and clear when done. */
function JobBanner() {
  const { t } = useTranslation();
  const [active, setActive] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    let timer = 0;
    const poll = () => api.activeJobs()
      .then((r) => {
        if (!alive) return;
        const run = r.jobs.find((j) => j.status === "running" && j.kind === "rebuild");
        setActive(run ? run.kind : null);
        timer = window.setTimeout(poll, run ? 3000 : 15000);
      })
      .catch(() => { if (alive) timer = window.setTimeout(poll, 15000); });
    poll();
    return () => { alive = false; window.clearTimeout(timer); };
  }, []);
  if (!active) return null;
  return <div className="notice warn banner">{t("jobs.rebuilding_banner")}</div>;
}

/** Read-only (a snapshot) or moved library: say so on every page; offer the restart. */
function ModeBanner() {
  const { t } = useTranslation();
  const [h, setH] = useState<{ read_only: boolean; moved_to?: string | null } | null>(null);
  useEffect(() => {
    api.health().then(setH).catch(() => undefined);
    const id = window.setInterval(() => api.health().then(setH).catch(() => undefined), 30000);
    return () => window.clearInterval(id);
  }, []);
  if (!h?.read_only) return null;
  if (h.moved_to) {
    return (
      <div className="notice warn banner row wrap">
        <span className="grow">{t("mode.moved", { path: h.moved_to })}</span>
        <button className="primary" onClick={() => api.restart().catch((e) => showToast(errorText(e, t)))}>{t("mode.restart")}</button>
      </div>
    );
  }
  return <div className="notice warn banner">{t("mode.read_only")}</div>;
}

/** "A newer version exists" once a day from the worker's check; dismissed per version. */
function UpdateBanner({ update }: { update: Stats["update"] }) {
  const { t } = useTranslation();
  const key = "rhizome.update.dismissed";
  const [dismissed, setDismissed] = useState<string | null>(() => { try { return localStorage.getItem(key); } catch { return null; } });
  if (!update || dismissed === update.latest) return null;
  return (
    <div className="notice banner row wrap">
      <span className="grow">{t("update.available", { latest: update.latest, current: update.current })}</span>
      {update.url && <a className="button" href={update.url} target="_blank" rel="noreferrer">{t("update.open")}</a>}
      <button className="ghost small" onClick={() => { try { localStorage.setItem(key, update.latest); } catch { /* ignore */ } setDismissed(update.latest); }}>{t("update.later")}</button>
    </div>
  );
}

export default function App() {
  const { t, i18n } = useTranslation();
  useEffect(() => {
    // anything that fails without its own handling still reaches the user
    const onRejection = (e: PromiseRejectionEvent) => showToast(errorText(e.reason, t));
    const onError = (e: ErrorEvent) => showToast(e.message);
    window.addEventListener("unhandledrejection", onRejection);
    window.addEventListener("error", onError);
    return () => {
      window.removeEventListener("unhandledrejection", onRejection);
      window.removeEventListener("error", onError);
    };
  }, [t]);
  const route = useRoute();
  const importing = isLocked(useImport());
  const shell = useRef<HTMLDivElement>(null);
  useEffect(() => { void refreshImport(); }, []);  // an import started before a reload is shown again
  useEffect(() => { shell.current?.toggleAttribute("inert", importing); }, [importing]);
  const [head, id] = route.path;
  const [queue, setQueue] = useState<number>(0);
  const [update, setUpdate] = useState<Stats["update"]>(null);
  useEffect(() => {
    document.documentElement.lang = i18n.language;
  }, [i18n.language]);
  useEffect(() => {  // the window title names the page (entity and topic pages set their own)
    const key = [...NAV, ...MORE].find(([p]) => p === (head ?? ""))?.[1] ?? (head === "settings" ? "nav.settings" : null);
    if (key && head !== "entity" && head !== "topic") document.title = head ? `${t(key)} · ${t("app.name")}` : t("app.name");
  }, [head, i18n.language, t]);
  useEffect(() => {  // "/" anywhere focuses the search box, as on most sites
    const on = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey || tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (document.body.dataset.importing === "1") return;
      const box = document.querySelector<HTMLInputElement>(".topbar-search input, .searchbar input");
      if (box) { e.preventDefault(); box.focus(); box.select(); }
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, []);
  const refreshQueue = useCallback(() => {
    api.stats().then((s) => { setQueue(s.review_queue + 0); setUpdate(s.update ?? null); }).catch(() => undefined);
  }, []);
  useEffect(refreshQueue, [route.path.join("/"), refreshQueue]);
  useRefreshOnFocus(refreshQueue);

  let page;
  switch (head) {
    case "search": page = <SearchPage key={searchKey(route.query)} query={route.query} />; break;
    case "entity": page = <EntityPage key={id} id={Number(id)} />; break;
    case "topic": page = <TopicPage key={id} id={Number(id)} query={route.query} />; break;
    case "map": page = <MapPage />; break;
    case "review": page = <ReviewPage query={route.query} />; break;
    case "cards": page = <CardsPage />; break;
    case "digest": page = <DigestPage />; break;
    case "settings": page = <SettingsPage />; break;
    case "decisions": page = <DecisionsPage />; break;
    default: page = <Home />;
  }
  const isHome = !head;
  return (
    <>
    <div className="shell" ref={shell} aria-busy={importing}>
      <header className="topbar">
        <div className="topbar-inner">
          <a className="brand" href={href("")}><Mark />{t("app.name")}</a>
          <nav>
            {NAV.map(([p, k]) => (
              <a key={p} href={href(p)} className={(head ?? "") === p ? "active" : ""}>{t(k)}</a>
            ))}
            <MoreMenu head={head ?? ""} queue={queue} />
            <a href={href("settings")} className={head === "settings" ? "active" : ""}>{t("nav.settings")}</a>
          </nav>
          <div className="topbar-right">
            {!isHome && <TopbarSearch />}
            <LangToggle />
          </div>
        </div>
      </header>
      <main className={isHome ? "home-main" : undefined}>
        <ModeBanner />
        <UpdateBanner update={update} />
        <ModelBanner />
        <JobBanner />
        <ErrorBoundary resetKey={route.path.join("/")}
          labels={{ title: t("common.page_error"), home: t("nav.home"), copy: t("common.copy_details") }}>
          <Suspense fallback={<Skeleton kind="page" />}>{page}</Suspense>
        </ErrorBoundary>
        <Toasts />
      </main>
    </div>
    <ImportOverlay />
    </>
  );
}

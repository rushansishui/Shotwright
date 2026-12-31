import { lazy, Suspense, useEffect, useState } from "react";
import { request } from "./api";
import { Cut } from "./components/Cut";
import { Home } from "./components/Home";
import { Workspace } from "./components/Workspace";
import { useI18n } from "./i18n";

type Route =
  | { page: "workspace" }
  | { page: "home" }
  | { page: "studio" }
  | { page: "settings" }
  | { page: "project"; id: string }
  | { page: "cut"; projectId?: string; assetId?: string };

function parseHash(): Route {
  const hash = window.location.hash.replace(/^#\/?/, "");
  const match = hash.match(/^p\/([A-Za-z0-9_-]{1,64})$/);
  if (match) return { page: "project", id: match[1] };
  if (hash === "workspace") return { page: "workspace" };
  if (hash === "studio") return { page: "studio" };
  if (hash === "settings") return { page: "settings" };
  const cut = hash.match(/^cut(?:\/([A-Za-z0-9_-]{1,64})\/([A-Za-z0-9_-]{1,64}))?$/);
  if (cut) return { page: "cut", projectId: cut[1], assetId: cut[2] };
  return { page: "home" };
}

const Editor = lazy(() => import("./components/Editor").then(m => ({ default: m.Editor })));
const Studio = lazy(() => import("./components/Studio").then(m => ({ default: m.Studio })));
const Settings = lazy(() => import("./components/Settings").then(m => ({ default: m.Settings })));

export function App() {
  const [route, setRoute] = useState<Route>(parseHash);
  const activeId = route.page === "project" ? route.id : route.page === "cut" ? route.projectId : undefined;
  useEffect(() => {
    if (activeId) {
      void request("/workspace/projects/" + activeId + "/opened", {method: "POST"})
        .catch(() => { /* Opening the editor should not depend on recent history. */ });
    }
  }, [activeId]);
  /** 正在编辑的项目来自创作还是剪辑，决定顶部导航高亮哪一个。 */
  const [projectOrigin, setProjectOrigin] = useState<"create" | "cut">("create");
  const inCut = route.page === "cut" || (route.page === "project" && projectOrigin === "cut");
  const { t, lang, setLang } = useI18n();

  useEffect(() => {
    const onChange = () => setRoute(parseHash());
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);

  return (
    <div className="app">
      <header className="topbar">
        <div className="topbar-inner">
          <a className="brand" href="#/">
            <span className="brand-mark" aria-hidden="true" />
            <span className="brand-name">Shotwright</span>
            <span className="brand-cn">{t("app.brandSub")}</span>
          </a>
          <nav className="nav" aria-label={t("nav.main")}>
            <a href="#/" className={route.page === "home" || route.page === "studio" || (route.page === "project" && !inCut) ? "active" : ""}>
              {t("nav.create")}
            </a>
            <a href="#/cut" className={inCut ? "active" : ""}>
              {t("nav.cut")}
            </a>
            <a href="#/workspace" className={route.page === "workspace" ? "active" : ""}>
              {lang === "zh" ? "工作区" : "Workspace"}
            </a>
            <a href="#/settings" className={route.page === "settings" ? "active" : ""}>
              {t("nav.status")}
            </a>
          </nav>
          <button
            type="button"
            className="btn ghost lang-switch"
            title={t("nav.switchLang")}
            aria-label={t("nav.switchLang")}
            onClick={() => setLang(lang === "zh" ? "en" : "zh")}
          >
            {lang === "zh" ? "EN" : "中文"}
          </button>
        </div>
      </header>
      {(route.page === "home" || route.page === "studio") && (
        <nav className="creation-modes" aria-label={lang === "zh" ? "创作类型" : "Creation mode"}>
          <a href="#/" aria-current={route.page === "home" ? "page" : undefined}>
            {lang === "zh" ? "通用视频" : "General video"}
          </a>
          <a href="#/studio" aria-current={route.page === "studio" ? "page" : undefined}>
            {lang === "zh" ? "商品广告" : "Product ads"}
          </a>
        </nav>
      )}
      {route.page === "workspace" && <Workspace />}
      {route.page === "home" && <Home />}
      <Suspense fallback={<p role="status">{t("common.loading")}</p>}>
        {route.page === "studio" && <Studio />}
        {route.page === "settings" && <Settings />}
        {route.page === "project" && <Editor key={route.id} projectId={route.id} onOrigin={setProjectOrigin} />}
      </Suspense>
      {route.page === "cut" && <Cut projectId={route.projectId} assetId={route.assetId} />}
    </div>
  );
}

import { useEffect, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import type { MessageKey } from "../messages";
import type { ProjectSummary } from "../types";
import { Icon } from "./Controls";

interface ProjectListProps {
  origin: "create" | "cut";
  className?: string;
  /** 紧凑列表：一行一个项目（小封面 + 标题 + 状态），用在首页侧栏。 */
  compact?: boolean;
  onError: (message: string) => void;
  /** 列表标题；默认「最近的项目」。 */
  title?: string;
  /** 列表为空时的提示。 */
  empty?: string;
  /** 提供时显示「打开示例项目」：标题栏一个小按钮，列表为空时再放一个醒目的。 */
  onSample?: () => Promise<void>;
}

function duration(seconds: number | null | undefined): string {
  if (!seconds && seconds !== 0) return "";
  const total = Math.round(seconds);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

/** 「刚刚 / 5 分钟前 / 昨天 14:30 / 10月21日」这样的时间。 */
function useRelativeTime() {
  const { t, lang } = useI18n();
  return (seconds: number) => {
    const date = new Date(seconds * 1000);
    const now = new Date();
    const diff = (now.getTime() - date.getTime()) / 1000;
    const locale = lang === "zh" ? "zh-CN" : "en";
    const clock = date.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" });
    if (diff < 60) return t("projects.justNow");
    if (diff < 3600) return t("projects.minutesAgo", { n: Math.floor(diff / 60) });
    const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    if (date.getTime() >= startOfToday) return t("projects.today", { time: clock });
    if (date.getTime() >= startOfToday - 86400000) return t("projects.yesterday", { time: clock });
    const sameYear = date.getFullYear() === now.getFullYear();
    return date.toLocaleDateString(locale, sameYear ? { month: "short", day: "numeric" } : { year: "numeric", month: "short", day: "numeric" });
  };
}

/** 首页的项目列表：带封面的卡片网格，可以搜索、复制、删除。 */
/** 打开项目的地址：还没生成镜头的剪辑任务回到剪辑页，其余进编辑器。 */
function projectHref(p: ProjectSummary): string {
  if (p.origin === "cut" && p.shots === 0 && p.source_asset) return `#/cut/${p.id}/${p.source_asset}`;
  return `#/p/${p.id}`;
}

export function ProjectList({
  origin,
  onError,
  className = "",
  compact = false,
  title,
  empty,
  onSample,
}: ProjectListProps) {
  const { t } = useI18n();
  const when = useRelativeTime();
  const [query, setQuery] = useState("");
  const [shown, setShown] = useState<ProjectSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [cursor, setCursor] = useState<string | null>(null);
  const [next, setNext] = useState<string | null>(null);
  const [generation, setGeneration] = useState(0);
  const [loading, setLoading] = useState(true);
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [broken, setBroken] = useState<Set<string>>(new Set());

  function onChanged() {
    setCursor(null);
    setGeneration((n) => n + 1);
  }

  useEffect(() => {
    let active = true;
    setLoading(true);
    setFailure("");
    const timer = window.setTimeout(() => {
      api.projectPage(origin, query.trim(), cursor).then((page) => {
        if (!active) return;
        setTotal(page.total);
        setNext(page.next_cursor);
        setShown((previous) => {
          const items = cursor ? [...previous, ...page.items] : page.items;
          return [...new Map(items.map((item) => [item.id, item])).values()];
        });
      }).catch((error: Error) => {
        if (active) setFailure(error.message);
      }).finally(() => {
        if (active) setLoading(false);
      });
    }, query.trim() && !cursor ? 200 : 0);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [origin, query, cursor, generation]);

  async function duplicate(p: ProjectSummary) {
    setBusy(p.id);
    try {
      const copy = await api.duplicateProject(p.id);
      window.location.hash = `#/p/${copy.id}`;
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  /** 导入之前导出的项目包：直接跳到新项目。 */
  async function importArchive(file: File) {
    setBusy("import");
    try {
      const project = await api.importArchive(file, "");
      onChanged();
      window.location.hash = `#/p/${project.id}`;
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  async function openSample() {
    if (!onSample) return;
    setBusy("sample");
    try {
      await onSample();
    } catch (e) {
      onError((e as Error).message);
      setBusy(null);
    }
  }

  async function remove(p: ProjectSummary) {
    if (!window.confirm(t("projects.deleteConfirm", { title: p.title }))) return;
    setBusy(p.id);
    try {
      await api.deleteProject(p.id);
      onChanged();
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  return (
    <section className={`card projects ${compact ? "compact" : ""} ${className}`}>
      <div className="projects-head">
        <h2>
          {title ?? t("home.recent")}
          {total > 0 && <span className="projects-count">{total}</span>}
        </h2>
        {(query || total > (compact ? 6 : 4)) && (
          <label className="projects-search">
            <Icon name="search" />
            <input
              type="search"
              value={query}
              placeholder={t("projects.search")}
              aria-label={t("projects.search")}
              maxLength={512}
              onChange={(e) => { setQuery(e.target.value); setCursor(null); }}
            />
          </label>
        )}
        {onSample && total > 0 && (
          <button
            type="button"
            className="btn small ghost project-sample"
            title={t("projects.sampleHint")}
            disabled={busy === "sample"}
            onClick={openSample}
          >
            <Icon name="film" />
            {busy === "sample" ? t("projects.sampleBusy") : t("projects.sample")}
          </button>
        )}
        <label className="btn small ghost project-import" title={t("projects.importHint")}>
          <Icon name="upload" />
          {busy === "import" ? t("projects.importing") : t("projects.import")}
          <input
            type="file"
            accept=".zip,application/zip"
            hidden
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) importArchive(file);
              e.target.value = "";
            }}
          />
        </label>
      </div>

      {failure && !cursor ? null : loading && !cursor ? (
        <p className="muted">{t("projects.loading")}</p>
      ) : total === 0 ? (
        <div className="projects-empty">
          <p className="muted">{empty ?? t("home.empty")}</p>
          {onSample && (
            <div className="sample-cta">
              <button type="button" className="btn" disabled={busy === "sample"} onClick={openSample}>
                <Icon name="film" />
                {busy === "sample" ? t("projects.sampleBusy") : t("projects.sampleOpen")}
              </button>
              <p className="muted small">{t("projects.sampleHint")}</p>
            </div>
          )}
        </div>
      ) : shown.length === 0 ? (
        <p className="muted">{t("projects.noMatch")}</p>
      ) : (
        <ul className="project-grid">
          {shown.map((p) => {
            const render = p.render;
            const status = render ? (render.stale ? "edited" : "done") : "draft";
            const cover = p.cover && !broken.has(p.id) ? p.cover : null;
            return (
              <li key={p.id} className={`project-card ${busy === p.id ? "busy" : ""}`}>
                <a href={projectHref(p)} className="project-link">
                  <div className={`project-cover a${p.aspect.replace(":", "-")}`}>
                    {cover ? (
                      <>
                        <img className="cover-blur" src={cover} alt="" aria-hidden="true" loading="lazy" />
                        <img
                          className="cover-img"
                          src={cover}
                          alt=""
                          loading="lazy"
                          onError={() => setBroken((current) => new Set(current).add(p.id))}
                        />
                      </>
                    ) : (
                      <div className="cover-empty">
                        <Icon name="film" />
                      </div>
                    )}
                    {!compact && (
                      <>
                        <span className={`project-status ${status}`}>
                          {t(`projects.status.${status}` as MessageKey)}
                          {render?.duration ? ` · ${duration(render.duration)}` : ""}
                        </span>
                        <span className="project-aspect">{p.aspect}</span>
                      </>
                    )}
                    {compact && render?.duration ? <span className="project-duration">{duration(render.duration)}</span> : null}
                  </div>
                  <div className="project-info">
                    <span className="project-title" title={p.title}>
                      {p.title}
                    </span>
                    <span className="project-meta">
                      {compact && <span className={`status-dot ${status}`}>{t(`projects.status.${status}` as MessageKey)}</span>}
                      {compact && <span className="project-meta-aspect">{p.aspect}</span>}
                      {!p.language.startsWith("zh") && <span className="tag">{p.language}</span>}
                      {t("projects.shots", { n: p.shots })}
                      <span aria-hidden="true"> · </span>
                      <time dateTime={new Date(p.updated_at * 1000).toISOString()} title={new Date(p.updated_at * 1000).toLocaleString()}>
                        {when(p.updated_at)}
                      </time>
                    </span>
                  </div>
                </a>
                <div className="project-actions">
                  <a
                    className="project-action"
                    href={api.archiveUrl(p.id)}
                    download
                    title={t("projects.exportHint")}
                    aria-label={`${t("projects.export")}：${p.title}`}
                  >
                    <Icon name="download" />
                  </a>
                  <button
                    type="button"
                    className="project-action"
                    disabled={busy !== null}
                    title={t("editor.duplicateHint")}
                    aria-label={`${t("editor.duplicate")}：${p.title}`}
                    onClick={() => duplicate(p)}
                  >
                    <Icon name="copy" />
                  </button>
                  <button
                    type="button"
                    className="project-action danger"
                    disabled={busy !== null}
                    title={t("projects.delete")}
                    aria-label={`${t("projects.delete")}：${p.title}`}
                    onClick={() => remove(p)}
                  >
                    <Icon name="trash" />
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
      {failure ? (
        <div role="alert">
          <p>{failure}</p>
          <button type="button" className="btn projects-more" onClick={() => setGeneration((n) => n + 1)}>
            {t("projects.retry")}
          </button>
        </div>
      ) : next && (!loading || cursor) ? (
        <button type="button" className="btn projects-more" disabled={loading} onClick={() => setCursor(next)}>
          {t(loading ? "projects.loading" : "projects.more")}
        </button>
      ) : null}
    </section>
  );
}

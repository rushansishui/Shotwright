import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { useI18n } from "../i18n";
import type { BgmCandidate, PostProductionSuggestions as Suggestions, Project } from "../types";

/**
 * 成片完成后的后期建议：自动取标题候选和 BGM 推荐，但只有用户点击才会应用。
 * 刷新页面或重新渲染后才会重新请求建议。
 */
export function PostProductionSuggestions({
  project,
  renderId,
  onChanged,
}: {
  project: Project;
  renderId: string;
  onChanged: () => void;
}) {
  const { t } = useI18n();
  const [data, setData] = useState<Suggestions | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [applying, setApplying] = useState<string | null>(null);
  const [appliedHeadline, setAppliedHeadline] = useState<string | null>(null);
  const [appliedIntro, setAppliedIntro] = useState<string | null>(null);
  const [bgmBusy, setBgmBusy] = useState<string | null>(null);
  const [appliedBgm, setAppliedBgm] = useState<string | null>(null);
  const started = useRef<string | null>(null);

  async function load() {
    setBusy(true);
    setError("");
    try {
      const next = await api.postProductionSuggest(project.id);
      setData(next);
    } catch (exc) {
      setError((exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (!renderId || started.current === renderId) return;
    started.current = renderId;
    setData(null);
    setAppliedHeadline(null);
    setAppliedIntro(null);
    setAppliedBgm(null);
    void load();
  }, [renderId, project.id]);

  async function applyHeadline(text: string) {
    if (!project.titles) return;
    setApplying(text);
    setError("");
    try {
      await api.updateProject(project.id, {
        titles: {
          ...project.titles,
          headline: { ...project.titles.headline, text, enabled: true },
        },
      });
      setAppliedHeadline(text);
      onChanged();
    } catch (exc) {
      setError((exc as Error).message);
    } finally {
      setApplying(null);
    }
  }

  async function applyIntro(subtitle: string) {
    if (!project.titles) return;
    setApplying(subtitle);
    setError("");
    try {
      await api.updateProject(project.id, {
        titles: {
          ...project.titles,
          intro: { ...project.titles.intro, subtitle, enabled: true },
        },
      });
      setAppliedIntro(subtitle);
      onChanged();
    } catch (exc) {
      setError((exc as Error).message);
    } finally {
      setApplying(null);
    }
  }

  async function applyBgm(candidate: BgmCandidate) {
    setBgmBusy(candidate.remote_id);
    setError("");
    try {
      await api.bgmDownload(project.id, candidate);
      setAppliedBgm(candidate.remote_id);
      onChanged();
    } catch (exc) {
      setError((exc as Error).message);
    } finally {
      setBgmBusy(null);
    }
  }

  if (!data && !busy && !error) return null;

  return (
    <section className="post-production">
      <div className="card-head">
        <h3>{t("post.title")}</h3>
        <button
          type="button"
          className="btn small ghost"
          disabled={busy}
          onClick={() => {
            started.current = renderId;
            void load();
          }}
        >
          {busy ? t("post.loading") : t("post.retry")}
        </button>
      </div>
      <p className="muted small">{t("post.hint")}</p>
      {busy && <p role="status" className="hint small">{t("post.loading")}</p>}
      {error && <p role="alert" className="hint warn small">{error}</p>}
      {data?.errors.titles && (
        <p role="alert" className="hint warn small">
          {t("post.titleFailed", { error: data.errors.titles })}
        </p>
      )}
      {data?.titles && (
        <div className="post-production-block">
          <strong>{t("post.headlines")}</strong>
          <div className="row">
            {data.titles.headlines.map((text) => (
              <button
                type="button"
                className={`btn small ${appliedHeadline === text ? "primary" : ""}`}
                key={text}
                disabled={applying !== null}
                onClick={() => void applyHeadline(text)}
              >
                {appliedHeadline === text ? t("post.applied") : text}
              </button>
            ))}
          </div>
          {data.titles.intro_subtitle && (
            <div className="row">
              <span className="muted small">{t("post.introSubtitle")}</span>
              <button
                type="button"
                className={`btn small ${appliedIntro === data.titles.intro_subtitle ? "primary" : ""}`}
                disabled={applying !== null}
                onClick={() => {
                  const subtitle = data.titles?.intro_subtitle;
                  if (subtitle) void applyIntro(subtitle);
                }}
              >
                {appliedIntro === data.titles.intro_subtitle
                  ? t("post.applied")
                  : t("post.applyIntro")}
              </button>
              <span className="muted small">{data.titles.intro_subtitle}</span>
            </div>
          )}
        </div>
      )}
      {data?.errors.bgm && (
        <p role="alert" className="hint warn small">
          {t("post.bgmFailed", { error: data.errors.bgm })}
        </p>
      )}
      {data?.bgm && (
        <div className="post-production-block">
          <strong>{t("post.bgm")}</strong>
          <ul className="post-production-bgm">
            {data.bgm.candidates.slice(0, 3).map((candidate) => (
              <li key={`${candidate.provider}:${candidate.remote_id}`}>
                <div>
                  <span>
                    {candidate.title || candidate.remote_id}
                    {candidate.author ? ` · ${candidate.author}` : ""}
                  </span>
                  <button
                    type="button"
                    className={`btn small ${appliedBgm === candidate.remote_id ? "primary" : ""}`}
                    disabled={bgmBusy !== null}
                    onClick={() => void applyBgm(candidate)}
                  >
                    {appliedBgm === candidate.remote_id
                      ? t("post.applied")
                      : bgmBusy === candidate.remote_id
                        ? t("post.usingBgm")
                        : t("post.useBgm")}
                  </button>
                </div>
                {candidate.preview_url && (
                  <audio src={candidate.preview_url} controls preload="none" />
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

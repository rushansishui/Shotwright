import { useEffect, useId, useState } from "react";
import { api, request } from "../api";
import { useI18n } from "../i18n";
import type { Project } from "../types";

type ProductReview = {
  reviewer: string;
  shots: Record<string, { verdict: "pass" | "reject"; note: string }>;
  approved: boolean;
  current: boolean;
};

type Verdict = "" | "pass" | "reject";

/** One shared review gate for the master and every generated variant. */
export function ProductReviewPanel({
  projectId,
  renderId,
  heading,
}: {
  projectId: string;
  renderId: string;
  heading?: string;
}) {
  const { lang } = useI18n();
  const l = (zh: string, en: string) => (lang === "zh" ? zh : en);
  const idPrefix = useId();
  const [project, setProject] = useState<Project | null>(null);
  const [reviewer, setReviewer] = useState("");
  const [verdicts, setVerdicts] = useState<Record<string, { verdict: Verdict; note: string }>>({});
  const [savedReview, setSavedReview] = useState<ProductReview | null>(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setProject(null);
    setSavedReview(null);
    setError("");
    setReviewer("");
    setVerdicts({});
    void (async () => {
      try {
        const loaded = await api.getProject(projectId);
        if (cancelled) return;
        const ids = loaded.product_ad ? Object.keys(loaded.product_ad.sources) : [];
        let existing: ProductReview | null = null;
        try {
          existing = await request<ProductReview>(`/projects/${projectId}/renders/${renderId}/product-review`);
        } catch {
          /* 404 means this render has not been reviewed yet. */
        }
        if (cancelled) return;
        setProject(loaded);
        setReviewer(existing?.reviewer ?? "");
        setVerdicts(
          Object.fromEntries(
            ids.map((id) => [id, existing?.shots[id] ?? { verdict: "", note: "" }]),
          ),
        );
        setSavedReview(existing);
      } catch (exc) {
        if (!cancelled) setError((exc as Error).message);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [projectId, renderId]);

  const protectedIds = project?.product_ad ? Object.keys(project.product_ad.sources) : [];

  async function save() {
    if (!project || !protectedIds.length) return;
    setError("");
    if (!reviewer.trim()) {
      setError(l("请填写审核人", "Enter a reviewer"));
      return;
    }
    if (protectedIds.some((id) => !verdicts[id]?.verdict || !verdicts[id]?.note.trim())) {
      setError(l("请为每个受保护商品镜头选择通过或驳回，并填写审核备注", "Choose pass or reject and add a note for every protected shot"));
      return;
    }
    setSaving(true);
    try {
      const saved = await request<ProductReview>(`/projects/${projectId}/renders/${renderId}/product-review`, {
        method: "PUT",
        body: JSON.stringify({
          reviewer: reviewer.trim(),
          shots: Object.fromEntries(
            protectedIds.map((id) => [
              id,
              { verdict: verdicts[id].verdict, note: verdicts[id].note.trim() },
            ]),
          ),
        }),
      });
      setSavedReview(saved);
    } catch (exc) {
      setError((exc as Error).message);
    } finally {
      setSaving(false);
    }
  }

  if (!project) {
    return error ? <p role="alert" className="hint error">{error}</p> : <p className="muted small">{l("正在载入审核信息…", "Loading review…")}</p>;
  }
  if (!protectedIds.length) {
    return <p role="alert" className="hint error">{l("这个项目没有受保护商品镜头，无法进行商品审核。", "This project has no protected product shots to review.")}</p>;
  }

  return (
    <div className="studio-review">
      {heading && <h3>{heading}</h3>}
      <p className="muted small">
        {l(
          "逐镜头确认商品形状、颜色、Logo、价格和 CTA；审核绑定当前项目修订和成片哈希，任何修改后都会失效。未通过时不能导出最终发布包。",
          "Check product shape, color, logo, price and CTA for every protected shot. Approval is bound to the current project revision and video hash; any change invalidates it. Export is blocked until approval.",
        )}
      </p>
      <div className="field">
        <label htmlFor={`${idPrefix}-reviewer`}>{l("审核人", "Reviewer")} *</label>
        <input
          id={`${idPrefix}-reviewer`}
          className="input"
          value={reviewer}
          onChange={(event) => setReviewer(event.target.value)}
          maxLength={120}
          placeholder={l("姓名或岗位", "Name or role")}
        />
      </div>
      {protectedIds.map((shotId, index) => {
        const entry = verdicts[shotId] ?? { verdict: "", note: "" };
        return (
          <div className="studio-review-shot" key={shotId}>
            <strong>
              {l(`受保护商品镜头 ${index + 1}`, `Protected product shot ${index + 1}`)}
            </strong>
            <div className="row">
              {(["pass", "reject"] as const).map((verdict) => (
                <button
                  type="button"
                  key={verdict}
                  className={`btn small ${entry.verdict === verdict ? (verdict === "pass" ? "primary" : "danger") : "ghost"}`}
                  aria-pressed={entry.verdict === verdict}
                  onClick={() =>
                    setVerdicts((previous) => ({ ...previous, [shotId]: { ...entry, verdict } }))
                  }
                >
                  {verdict === "pass" ? l("通过", "Pass") : l("驳回", "Reject")}
                </button>
              ))}
            </div>
            <input
              className="input"
              maxLength={500}
              aria-label={l(`镜头 ${index + 1} 审核备注`, `Review note for shot ${index + 1}`)}
              placeholder={l("审核备注（必填）：核对到了什么？", "Review note (required): what did you verify?")}
              value={entry.note}
              onChange={(event) =>
                setVerdicts((previous) => ({ ...previous, [shotId]: { ...entry, note: event.target.value } }))
              }
            />
          </div>
        );
      })}
      {error && <p role="alert" className="hint error">{error}</p>}
      {savedReview && (
        <p role="status" className={savedReview.approved && savedReview.current ? "hint" : "hint warn"}>
          {savedReview.approved && savedReview.current
            ? l("当前成片审核通过，可以导出最终发布包。", "Current video is approved and ready for final export.")
            : savedReview.current
              ? l("当前成片已保存审核，但存在驳回镜头，不能导出发布包。", "Review saved, but a shot was rejected. Publish export is blocked.")
              : l("审核已失效：项目或成片已变化，请重新渲染并审核。", "Review is stale: project or video changed. Re-render and review again.")}
        </p>
      )}
      <div className="row">
        <button type="button" className="btn" disabled={saving} onClick={() => void save()}>
          {saving ? l("保存中…", "Saving…") : l("保存审核", "Save review")}
        </button>
        {savedReview?.approved && savedReview.current && (
          <a className="btn primary" href={api.publishUrl(projectId)} download>
            {l("下载最终发布包", "Download final publish package")}
          </a>
        )}
      </div>
    </div>
  );
}

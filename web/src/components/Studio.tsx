import { type FormEvent, useEffect, useState } from "react";
import { api, renderUrl, request } from "../api";
import { useI18n } from "../i18n";
import { isJobTerminal, pollJob, pollJobs } from "../jobPolling";
import type { Job, LanguageInfo, Project, SpendMetrics } from "../types";
import { ProductReviewPanel } from "./ProductReviewPanel";
import "./Studio.css";

type StudioResponse = {
  project: Project;
  job: Job | null;
  render_error: string;
};

type PackResult = {
  batch_id: string;
  master_revision: number;
  variants: { id: string; title: string; language: string; aspect: string }[];
  jobs: Job[];
  render_errors: Record<string, string>;
  second_language?: string;
};

type BriefDraft = {
  product_name: string;
  sku: string;
  selling_point: string;
  cta: string;
  price: string;
  brand_name: string;
};

type StudioListItem = {
  id: string;
  title: string;
  language: string;
  aspect: string;
  sku: string;
  updated_at: number;
};

type StudioResume = StudioResponse & { pack: PackResult | null };

type AssetSuggestion = {
  index: number;
  role: "primary" | "detail" | "background" | "other";
  confidence: number;
  reason: string;
};

function fileLabel(file: File | null): string {
  return file ? `${file.name} · ${(file.size / 1024).toFixed(0)} KB` : "—";
}

/**
 * E-commerce Studio 的首个垂直切片：用户不经过脚本、分镜或 CLI，
 * 只提交一个商品和卖点，得到一个受保护的商品母版并可直接渲染。
 */
export function Studio() {
  const { lang } = useI18n();
  const l = (zh: string, en: string) => (lang === "zh" ? zh : en);
  const [name, setName] = useState("");
  const [brief, setBrief] = useState("");
  const [briefBusy, setBriefBusy] = useState(false);
  const [briefError, setBriefError] = useState("");
  const [sku, setSku] = useState("");
  const [sellingPoint, setSellingPoint] = useState("");
  const [cta, setCta] = useState(lang === "zh" ? "立即了解" : "Learn more");
  const [price, setPrice] = useState("");
  const [brandName, setBrandName] = useState("");
  const [rights, setRights] = useState("");
  const [aspect, setAspect] = useState<"9:16" | "16:9" | "1:1">("9:16");
  const [language, setLanguage] = useState(lang === "zh" ? "zh-CN" : "en-US");
  const [autoRender, setAutoRender] = useState(true);
  const [primary, setPrimary] = useState<File | null>(null);
  const [detail, setDetail] = useState<File | null>(null);
  const [background, setBackground] = useState<File | null>(null);
  const [assetBatch, setAssetBatch] = useState<File[]>([]);
  const [assetBusy, setAssetBusy] = useState(false);
  const [assetError, setAssetError] = useState("");
  const [assetNotice, setAssetNotice] = useState("");
  const [assetSuggestions, setAssetSuggestions] = useState<AssetSuggestion[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<StudioResponse | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [spend, setSpend] = useState<SpendMetrics | null>(null);
  const [languageOptions, setLanguageOptions] = useState<LanguageInfo[]>([]);
  const [secondLanguage, setSecondLanguage] = useState(lang === "zh" ? "en-US" : "zh-CN");
  const [llmReady, setLlmReady] = useState(false);
  const [packBusy, setPackBusy] = useState(false);
  const [packError, setPackError] = useState("");
  const [pollError, setPollError] = useState("");
  const [pollAttempt, setPollAttempt] = useState(0);
  const [packResult, setPackResult] = useState<PackResult | null>(null);
  const [packJobs, setPackJobs] = useState<Job[]>([]);
  const [openVariantId, setOpenVariantId] = useState<string | null>(null);
  const [bundleBusy, setBundleBusy] = useState(false);
  const [bundleError, setBundleError] = useState("");
  const [recent, setRecent] = useState<StudioListItem[]>([]);
  const [recentBusy, setRecentBusy] = useState(false);

  useEffect(() => {
    const activeJob = result?.job;
    if (!activeJob) return;
    return pollJob(activeJob, setJob, setError);
  }, [result?.job]);

  const renderId = job?.state === "done" ? job.result?.render_id : null;
  const protectedIds = result?.project.product_ad ? Object.keys(result.project.product_ad.sources) : [];

  useEffect(() => {
    void refreshRecent();
    api.languages().then(setLanguageOptions).catch(() => setLanguageOptions([]));
    api.providers()
      .then((providers) => setLlmReady(Boolean(providers.llm?.some((provider) => provider.default && provider.configured))))
      .catch(() => setLlmReady(false));
  }, []);

  useEffect(() => {
    setPollError("");
    if (!packResult || !packResult.jobs.length) return;
    return pollJobs(packResult.jobs, setPackJobs, setPollError);
  }, [packResult, pollAttempt]);

  useEffect(() => {
    if (!renderId || !result) return;
    let cancelled = false;
    setSpend(null);
    setBundleError("");
    void api.spend(result.project.id)
      .then((metrics) => {
        if (!cancelled) setSpend(metrics);
      })
      .catch(() => {
        /* The render is still usable when the optional cost receipt cannot be read. */
      });
    return () => {
      cancelled = true;
    };
  }, [renderId, result?.project.id]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError("");
    const missing: string[] = [];
    if (!name.trim()) missing.push(l("商品名称", "Product name"));
    if (!sku.trim()) missing.push(l("SKU 编号", "SKU code"));
    if (!sellingPoint.trim()) missing.push(l("核心卖点", "Selling point"));
    if (!cta.trim()) missing.push(l("CTA", "CTA"));
    if (!rights.trim()) missing.push(l("素材权属", "Asset rights"));
    if (!primary) missing.push(l("商品主图", "Primary product image"));
    if (missing.length) {
      setError(l(`请填写：${missing.join("、")}`, `Please fill in: ${missing.join(", ")}`));
      return;
    }
    const form = new FormData();
    form.append("name", name.trim());
    form.append("sku", sku.trim());
    form.append("selling_point", sellingPoint.trim());
    form.append("cta", cta.trim());
    form.append("price", price.trim());
    form.append("brand_name", brandName.trim());
    form.append("rights", rights.trim());
    form.append("aspect", aspect);
    form.append("language", language);
    form.append("auto_render", String(autoRender));
    form.append("primary", primary as File);
    if (detail) form.append("detail", detail);
    if (background) form.append("background", background);
    setBusy(true);
    setPackError("");
    setPackResult(null);
    setPackJobs([]);
    setOpenVariantId(null);
    setResult(null);
    setJob(null);
    setSpend(null);
    try {
      const response = await request<StudioResponse>("/studio/product-packages", {
        method: "POST",
        body: form,
      });
      setResult(response);
      setJob(response.job);
      void refreshRecent();
      if (response.project.language === secondLanguage) {
        setSecondLanguage(response.project.language.toLowerCase().startsWith("zh") ? "en-US" : "zh-CN");
      }
    } catch (exc) {
      setError((exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function parseBrief() {
    if (!brief.trim()) return;
    setBriefError("");
    setBriefBusy(true);
    try {
      const draft = await request<BriefDraft>("/studio/brief/parse", {
        method: "POST",
        body: JSON.stringify({ brief: brief.trim() }),
      });
      if (draft.product_name) setName(draft.product_name);
      if (draft.sku) setSku(draft.sku);
      if (draft.selling_point) setSellingPoint(draft.selling_point);
      if (draft.cta) setCta(draft.cta);
      if (draft.price) setPrice(draft.price);
      if (draft.brand_name) setBrandName(draft.brand_name);
    } catch (exc) {
      setBriefError((exc as Error).message);
    } finally {
      setBriefBusy(false);
    }
  }

  async function classifyAssets() {
    if (!assetBatch.length) return;
    setAssetError("");
    setAssetNotice("");
    setAssetBusy(true);
    try {
      const form = new FormData();
      for (const item of assetBatch) form.append("files", item);
      const response = await request<{ items: AssetSuggestion[] }>("/studio/assets/classify", {
        method: "POST",
        body: form,
      });
      const used = new Set<number>();
      const pick = (role: AssetSuggestion["role"]) => {
        const candidate = response.items
          .filter((item) => item.role === role && !used.has(item.index))
          .sort((left, right) => right.confidence - left.confidence)[0];
        if (candidate) used.add(candidate.index);
        return candidate;
      };
      const primaryChoice = pick("primary");
      const detailChoice = pick("detail");
      const backgroundChoice = pick("background");
      if (primaryChoice && assetBatch[primaryChoice.index - 1]) setPrimary(assetBatch[primaryChoice.index - 1]);
      if (detailChoice && assetBatch[detailChoice.index - 1]) setDetail(assetBatch[detailChoice.index - 1]);
      if (backgroundChoice && assetBatch[backgroundChoice.index - 1]) setBackground(assetBatch[backgroundChoice.index - 1]);
      setAssetSuggestions(response.items);
      setAssetNotice(l("已根据画面自动分配角色；请检查下方主图、细节图和背景图，必要时手动改。", "Roles were assigned from image content. Check the primary, detail and background fields below and adjust if needed."));
    } catch (exc) {
      setAssetError((exc as Error).message);
    } finally {
      setAssetBusy(false);
    }
  }

  const videoUrl = result && renderId ? renderUrl(result.project.id, renderId, "video.mp4") : "";
  const projectHref = result ? `#/p/${result.project.id}` : "";

  async function generateVariantPack() {
    if (!result) return;
    setPackError("");
    setPackBusy(true);
    try {
      const response = await request<PackResult>(
        `/studio/product-packages/${result.project.id}/variants`,
        {
          method: "POST",
          body: JSON.stringify({ second_language: secondLanguage, auto_render: true }),
        },
      );
      setPackResult(response);
      setPackJobs(response.jobs);
      setOpenVariantId(null);
      setBundleError("");
    } catch (exc) {
      setPackError((exc as Error).message);
    } finally {
      setPackBusy(false);
    }
  }

  async function refreshRecent() {
    try {
      const data = await request<{ items: StudioListItem[] }>("/studio/product-packages");
      setRecent(data.items);
    } catch {
      /* Optional history must not block creating a new package. */
    }
  }

  async function resumePackage(projectId: string) {
    setRecentBusy(true);
    setError("");
    try {
      const data = await request<StudioResume>(`/studio/product-packages/${projectId}`);
      setResult({ project: data.project, job: data.job, render_error: data.render_error });
      setJob(data.job);
      setPackResult(data.pack);
      setPackJobs(data.pack?.jobs ?? []);
      if (data.pack?.second_language) setSecondLanguage(data.pack.second_language);
      setOpenVariantId(null);
      setBriefError("");
      setPackError("");
      setBundleError("");
    } catch (exc) {
      setError((exc as Error).message);
    } finally {
      setRecentBusy(false);
    }
  }

  async function downloadBundle() {
    if (!result) return;
    setBundleError("");
    setBundleBusy(true);
    try {
      const response = await fetch(`/api/v2/studio/product-packages/${result.project.id}/export.zip`);
      if (!response.ok) {
        let message = l("整套广告包还不能导出", "The ad pack cannot be exported yet");
        try {
          const data = (await response.json()) as { detail?: unknown };
          if (typeof data.detail === "string") message = data.detail;
        } catch {
          /* Keep the generic localized message. */
        }
        throw new Error(message);
      }
      const url = URL.createObjectURL(await response.blob());
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `shotwright-studio-pack-${result.project.id}.zip`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (exc) {
      setBundleError((exc as Error).message);
    } finally {
      setBundleBusy(false);
    }
  }

  return (
    <main className="page narrow studio-page">
      <div className="studio-intro">
        <p className="eyebrow">{l("E-COMMERCE STUDIO · 商品广告生产线", "E-COMMERCE STUDIO · PRODUCT AD WORKFLOW")}</p>
        <h1>{l("商品广告母版", "Product ad master")}</h1>
        <p className="muted">
          {l(
            "提交商品、卖点和授权素材，直接生成受保护的商品母版。商品使用原图，不交给模型重画；价格和 CTA 是独立文字层。",
            "Submit a product, selling point and authorized assets to create a protected product master. The product stays original; price and CTA are separate text layers.",
          )}
        </p>
      </div>

      {recent.length > 0 && (
        <section className="card studio-recent" aria-label={l("最近的商品母版", "Recent product masters")}>
          <div className="card-head">
            <h2>{l("最近的商品母版", "Recent product masters")}</h2>
            <span className="muted small">{l("刷新或重启后可继续", "Resume after refresh or restart")}</span>
          </div>
          <div className="studio-recent-list">
            {recent.map((item) => (
              <div className="studio-recent-item" key={item.id}>
                <div>
                  <strong>{item.title}</strong>
                  <small className="muted">
                    {item.sku} · {item.language} · {item.aspect} · {new Date(item.updated_at * 1000).toLocaleString(lang === "zh" ? "zh-CN" : "en")}
                  </small>
                </div>
                <button type="button" className="btn small" disabled={recentBusy || busy || packBusy} onClick={() => void resumePackage(item.id)}>
                  {l("继续", "Resume")}
                </button>
              </div>
            ))}
          </div>
        </section>
      )}

      <form className="card studio-form" onSubmit={(event) => void submit(event)}>
        <div className="studio-brief">
          <label htmlFor="studio-brief">{l("一句诉求（可选）", "Describe the ad in one paragraph (optional)")}</label>
          <textarea
            id="studio-brief"
            className="input"
            rows={2}
            maxLength={4000}
            value={brief}
            onChange={(event) => setBrief(event.target.value)}
            placeholder={l(
              "例如：给一款 65W 氮化镓充电器做商品广告，SKU 是 GAN-65W，卖点是体积小巧、三口同时快充，价格 169 元，结尾引导立即了解。",
              "e.g. A product ad for a compact 65W GaN charger, SKU GAN-65W, three-device fast charging, price $49, CTA Learn more.",
            )}
          />
          <div className="row">
            <button
              type="button"
              className="btn small"
              disabled={briefBusy || !llmReady || !brief.trim()}
              onClick={() => void parseBrief()}
            >
              {briefBusy ? l("正在解析…", "Parsing…") : l("AI 解析并填入表单", "Extract into form")}
            </button>
            <span className="muted small">
              {llmReady
                ? l("只抽取诉求里明确写出的信息，缺失字段保持为空，不会编造。", "Only explicitly stated facts are extracted; missing fields stay empty.")
                : l("需要配置文字模型；也可以直接填写下方表单。", "Configure a text model, or fill the fields below directly.")}
            </span>
          </div>
          {briefError && <p role="alert" className="hint error">{briefError}</p>}
        </div>
        <div className="grid-2">
          <div className="field">
            <label htmlFor="studio-name">{l("商品名称", "Product name")} *</label>
            <input id="studio-name" className="input" maxLength={120} value={name} onChange={(event) => setName(event.target.value)} placeholder={l("例如：65W 氮化镓充电器", "e.g. 65W GaN charger")} />
          </div>
          <div className="field">
            <label htmlFor="studio-sku">{l("SKU 编号", "SKU code")} *</label>
            <input id="studio-sku" className="input" maxLength={64} value={sku} onChange={(event) => setSku(event.target.value)} placeholder="GAN-65W" />
          </div>
        </div>

        <div className="field">
          <label htmlFor="studio-point">{l("核心卖点", "Selling point")} *</label>
          <textarea id="studio-point" className="input" rows={2} maxLength={120} value={sellingPoint} onChange={(event) => setSellingPoint(event.target.value)} placeholder={l("例如：小巧体积，三口同时快充", "e.g. Compact size, three-device fast charging")} />
          <span className="muted small">{l("会进入商品镜头文案和画面；商品事实只能来自已核准资料，不要写未验证的承诺。", "Used in the product shot copy. Use only approved facts and claims.")}</span>
        </div>

        <div className="grid-2">
          <div className="field">
            <label htmlFor="studio-cta">CTA *</label>
            <input id="studio-cta" className="input" maxLength={120} value={cta} onChange={(event) => setCta(event.target.value)} />
          </div>
          <div className="field">
            <label htmlFor="studio-price">{l("价格（可选）", "Price (optional)")}</label>
            <input id="studio-price" className="input" maxLength={40} value={price} onChange={(event) => setPrice(event.target.value)} placeholder="¥169" />
          </div>
        </div>

        <div className="grid-2">
          <div className="field">
            <label htmlFor="studio-brand">{l("品牌名称（可选）", "Brand name (optional)")}</label>
            <input id="studio-brand" className="input" maxLength={60} value={brandName} onChange={(event) => setBrandName(event.target.value)} placeholder={l("留空则使用商品名称", "Defaults to product name")} />
          </div>
          <div className="field">
            <label htmlFor="studio-rights">{l("素材权属", "Asset rights")} *</label>
            <input id="studio-rights" className="input" maxLength={120} value={rights} onChange={(event) => setRights(event.target.value)} placeholder={l("例如：自有实拍，已确认商用授权", "e.g. Owned photography, commercial use authorized")} />
          </div>
        </div>

        <div className="grid-2">
          <div className="field">
            <label htmlFor="studio-aspect">{l("画幅", "Aspect")}</label>
            <select id="studio-aspect" className="input" value={aspect} onChange={(event) => setAspect(event.target.value as typeof aspect)}>
              <option value="9:16">9:16</option>
              <option value="16:9">16:9</option>
              <option value="1:1">1:1</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="studio-language">{l("语言", "Language")}</label>
            <select id="studio-language" className="input" value={language} onChange={(event) => setLanguage(event.target.value)}>
              <option value="zh-CN">简体中文</option>
              <option value="en-US">English</option>
            </select>
          </div>
        </div>

        <div className="studio-asset-ai">
          <div className="field">
            <label htmlFor="studio-asset-batch">{l("批量选图，让 AI 分配素材角色（可选）", "Select photos and let AI assign roles (optional)")}</label>
            <input
              id="studio-asset-batch"
              type="file"
              accept="image/*"
              multiple
              onChange={(event) => {
                setAssetBatch(Array.from(event.target.files ?? []).slice(0, 8));
                setAssetSuggestions([]);
                setAssetNotice("");
              }}
            />
          </div>
          <div className="row">
            <button type="button" className="btn small" disabled={assetBusy || !assetBatch.length} onClick={() => void classifyAssets()}>
              {assetBusy ? l("正在识别素材…", "Analyzing photos…") : l("AI 识别并分配主图／细节图／背景", "Assign primary, detail and background")}
            </button>
            <span className="muted small">
              {l("需要配置看图模型；一次最多 8 张图片。", "Requires a vision model; up to eight photos at once.")}
            </span>
          </div>
          {assetNotice && <p role="status" className="hint">{assetNotice}</p>}
          {assetError && <p role="alert" className="hint error">{assetError}</p>}
          {assetSuggestions.length > 0 && (
            <ul className="studio-asset-results">
              {assetSuggestions.map((item) => (
                <li key={item.index}>
                  {assetBatch[item.index - 1]?.name ?? `#${item.index}`} → {item.role} · {Math.round(item.confidence * 100)}% · {item.reason}
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="studio-upload-grid">
          <label className="field studio-file" htmlFor="studio-primary">
            <span>{l("商品主图", "Primary product image")} *</span>
            <input id="studio-primary" type="file" accept="image/*" onChange={(event) => setPrimary(event.target.files?.[0] ?? null)} />
            <small className="muted">{fileLabel(primary)}</small>
          </label>
          <label className="field studio-file" htmlFor="studio-detail">
            <span>{l("细节图（可选）", "Detail image (optional)")}</span>
            <input id="studio-detail" type="file" accept="image/*" onChange={(event) => setDetail(event.target.files?.[0] ?? null)} />
            <small className="muted">{fileLabel(detail)}</small>
          </label>
          <label className="field studio-file" htmlFor="studio-background">
            <span>{l("场景背景（可选）", "Scene background (optional)")}</span>
            <input id="studio-background" type="file" accept="image/*" onChange={(event) => setBackground(event.target.files?.[0] ?? null)} />
            <small className="muted">{fileLabel(background)}</small>
          </label>
        </div>
        <p className="hint">
          {l(
            "建议上传透明底 PNG 商品图；背景图只会在商品图有透明区域时参与合成。不透明图仍保留原图，不会被 AI 重绘。当前母版包含两个商品镜头和一个 CTA 镜头。",
            "Use a transparent PNG product image. The background is composited only when the product has transparency. Opaque images stay original and are never redrawn. This master has two protected product shots and one CTA shot.",
          )}
        </p>

        <div className="row">
          <label className="switch">
            <input type="checkbox" checked={autoRender} onChange={(event) => setAutoRender(event.target.checked)} />
            {l("创建后自动渲染成片", "Render after creating")}
          </label>
          <span className="muted small">{l("不调用收费画面生成；配音使用当前默认 TTS。", "No paid visual generation; voice uses the current default TTS.")}</span>
        </div>

        {error && <p role="alert" className="hint error">{error}</p>}
        <div className="row">
          <button type="submit" className="btn primary big" disabled={busy || recentBusy || packBusy}>
            {busy ? l("正在创建商品包…", "Creating product package…") : l("生成商品母版", "Create product master")}
          </button>
          {busy && <span className="spinner" aria-hidden="true" />}
        </div>
      </form>

      {result && (
        <section className="card studio-result" aria-live="polite">
          <div className="card-head">
            <h2>{l("已创建：", "Created: ")}{result.project.title}</h2>
          </div>
          <p className="muted small">
            {l("项目", "Project")} {result.project.id} · {result.project.language}
          </p>
          {result.render_error && <p role="alert" className="hint error">{result.render_error}</p>}
          {renderId && videoUrl && (
            <video className="studio-video" src={videoUrl} controls preload="metadata" aria-label={l("生成的商品广告", "Generated product ad")} />
          )}
          {job && !isJobTerminal(job.state) && (
            <>
              <p role="status">{job.message || l("正在生成…", "Generating…")} · {Math.round(job.progress * 100)}%</p>
              <progress max={1} value={job.progress} aria-label={l("渲染进度", "Render progress")} />
            </>
          )}
          {job?.state === "failed" && <p role="alert" className="hint error">{job.error || l("渲染失败", "Render failed")}</p>}
          {job?.state === "cancelled" && <p role="status" className="hint warn">{l("渲染已取消", "Render cancelled")}</p>}
          {job?.state === "done" && renderId && (
            <p className="hint">
              {l("渲染完成。请到项目里逐镜头审核商品、价格和 CTA，再导出最终交付包。", "Render complete. Review the protected shots, price and CTA in the project before exporting the final package.")}
            </p>
          )}
          {job?.state === "done" && protectedIds.length > 0 && (
            <div className="studio-pack">
              <h3>{l("多语言广告变体包", "Multilingual ad variant pack")}</h3>
              <p className="muted small">
                {l(
                  "从当前商品母版生成 2 个卖点表达 × 2 种语言 × 竖屏／横屏，共 8 条独立可编辑项目。文字模型生成的译文和第二卖点必须逐条审核后才能导出；价格保留原币种文本，不做自动换算。",
                  "Generate two copy angles × two languages × vertical/landscape from the current master: eight separate editable projects. Model-generated copy and translations must be reviewed before export; price text is retained without currency conversion.",
                )}
              </p>
              <div className="row">
                <label className="field" htmlFor="studio-second-language">
                  <span>{l("第二语言", "Second language")}</span>
                  <select
                    id="studio-second-language"
                    className="input"
                    value={secondLanguage}
                    onChange={(event) => setSecondLanguage(event.target.value)}
                  >
                    {languageOptions
                      .filter((item) => item.code !== result.project.language)
                      .map((item) => (
                        <option key={item.code} value={item.code}>
                          {item.name}
                        </option>
                      ))}
                  </select>
                </label>
                <button
                  type="button"
                  className="btn"
                  disabled={packBusy || recentBusy || !llmReady}
                  onClick={() => void generateVariantPack()}
                >
                  {packBusy ? l("正在生成变体…", "Generating variants…") : l("生成 8 条广告变体", "Generate eight ad variants")}
                </button>
              </div>
              {!llmReady && (
                <p className="hint warn">
                  {l("生成多语言变体需要先配置文字模型；单语言商品母版不受影响。", "Configure a text model to generate multilingual variants; the single-language master still works without one.")}
                </p>
              )}
              {packError && <p role="alert" className="hint error">{packError}</p>}
              {pollError && (
                <div role="alert" className="hint error">
                  {l("批次进度更新已暂停", "Batch updates paused")} · {pollError}{" "}
                  <button type="button" className="btn small" onClick={() => setPollAttempt(n => n + 1)}>
                    {l("重新查询", "Retry status check")}
                  </button>
                </div>
              )}
              {packResult && (
                <>
                  <p className="muted small">
                    {l("批次", "Batch")} {packResult.batch_id} · {l("母版修订", "master revision")} {packResult.master_revision}
                  </p>
                  <div className="studio-variant-list">
                    {packResult.variants.map((variant) => {
                      const latestJob = packJobs.find((item) => item.project_id === variant.id);
                      const renderError = packResult.render_errors[variant.id];
                      const variantVideo = latestJob?.state === "done" && latestJob.result?.render_id
                        ? renderUrl(variant.id, latestJob.result.render_id, "video.mp4")
                        : "";
                      return (
                        <div className="studio-variant" key={variant.id}>
                          <div>
                            <strong>{variant.title}</strong>
                            <small className="muted">{variant.language} · {variant.aspect} · {variant.id}</small>
                          </div>
                          <span className="muted small">
                            {latestJob ? `${latestJob.message || latestJob.state} · ${Math.round(latestJob.progress * 100)}%` : l("已创建", "Created")}
                          </span>
                          {renderError && <p role="alert" className="hint error">{renderError}</p>}
                          <div className="row">
                            {latestJob?.state === "done" && latestJob.result?.render_id && (
                              <button
                                type="button"
                                className="btn small"
                                aria-expanded={openVariantId === variant.id}
                                onClick={() => setOpenVariantId(openVariantId === variant.id ? null : variant.id)}
                              >
                                {openVariantId === variant.id ? l("收起审核", "Close review") : l("审核并导出", "Review and export")}
                              </button>
                            )}
                            <a className="btn small ghost" href={`#/p/${variant.id}`}>{l("打开项目", "Open project")}</a>
                            {variantVideo && <a className="btn small ghost" href={variantVideo} download>{l("下载成片", "Download")}</a>}
                          </div>
                          {openVariantId === variant.id && latestJob?.state === "done" && latestJob.result?.render_id && (
                            <div className="studio-variant-review">
                              <ProductReviewPanel
                                projectId={variant.id}
                                renderId={latestJob.result.render_id}
                                heading={l("变体商品真实性审核", "Variant product authenticity review")}
                              />
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                  {packJobs.length === packResult.variants.length && packJobs.every((item) => item.state === "done") && (
                    <div className="studio-bundle">
                      <p className="muted small">
                        {l(
                          "整套导出前，请逐条点开“审核并导出”并保存通过结论。只要有一条未审核、被驳回或审核失效，整套下载都会被拦截。",
                          "Before downloading the whole pack, open every variant and save a passing review. One pending, rejected or stale review blocks the bundle.",
                        )}
                      </p>
                      <div className="row">
                        <button type="button" className="btn primary" disabled={bundleBusy} onClick={() => void downloadBundle()}>
                          {bundleBusy ? l("正在打包…", "Preparing bundle…") : l("下载整套广告包（8 条）", "Download complete ad pack (8)")}
                        </button>
                      </div>
                      {bundleError && <p role="alert" className="hint error">{bundleError}</p>}
                    </div>
                  )}
                </>
              )}
            </div>
          )}
          {job?.state === "done" && spend && (
            <div className="studio-cost" aria-label={l("成本回执", "Cost receipt")}>
              <strong>{l("成本回执", "Cost receipt")}</strong>
              <span>{l("累计模型参考费用", "Reference model cost")} {spend.currency} {spend.total.toFixed(2)}</span>
              <span>{l("每秒成片", "Per output second")} {spend.currency} {spend.per_second.toFixed(3)}</span>
              <small className="muted">{l("最终发布包含 cost.json（成本回执）和 delivery.json（审核与溯源清单）。", "The final publish package includes cost.json and delivery.json with approval and provenance.")}</small>
            </div>
          )}
          {renderId && protectedIds.length > 0 && (
            <ProductReviewPanel
              projectId={result.project.id}
              renderId={renderId}
              heading={l("商品真实性审核", "Product authenticity review")}
            />
          )}
          <div className="row">
            <a className="btn primary" href={projectHref}>{l("打开项目检查与编辑", "Open project to review and edit")}</a>
            {renderId && videoUrl && <a className="btn" href={videoUrl} download>{l("下载当前成片", "Download current video")}</a>}
          </div>
        </section>
      )}
    </main>
  );
}

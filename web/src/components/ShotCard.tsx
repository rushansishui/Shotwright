import { useEffect, useRef, useState } from "react";
import { api, assetUrl, estimateSeconds, type GenerateOptions } from "../api";
import { providerName, useI18n } from "../i18n";
import type { MessageKey } from "../messages";
import { riskConfirmText, riskText } from "../risks";
import type { Asset, CameraMove, PrecheckRisk, Project, ProviderInfo, PromptPreview, Shot, ShotRole, ShotUpdate, ShotVisual, Take, VisualMode, VisualPatch } from "../types";
import { Icon, Segmented } from "./Controls";
import { ShotEdit } from "./ShotEdit";

export function Thumb(props: { project: Project; assetId: string | null; color: string; className?: string }) {
  const asset = props.assetId ? props.project.assets[props.assetId] : undefined;
  if (asset?.kind === "image") {
    return <img className={props.className} src={assetUrl(props.project.id, asset.id)} alt="" loading="lazy" />;
  }
  if (asset?.kind === "video") {
    return (
      <video
        className={props.className}
        src={`${assetUrl(props.project.id, asset.id)}#t=0.5`}
        muted
        playsInline
        preload="metadata"
      />
    );
  }
  return <div className={props.className} style={{ background: props.color }} />;
}

/** 候选缩略图上的版本号、检查得分和问题提示。 */
export function TakeBadge({ takes, assetId, asset }: { takes: Take[]; assetId: string; asset?: Asset }) {
  const { t } = useI18n();
  const index = takes.findIndex((item) => item.asset_id === assetId);
  if (index < 0) {
    // 素材库候选没有版本记录，但可能有看图排序的得分和问题。
    const issue = asset?.meta.issue;
    const score = asset?.meta.score;
    if (!issue && !score) return null;
    return (
      <span className={`take-badge ${issue ? "warn" : ""}`} title={issue ?? ""}>
        {score ? Math.round(Number(score) * 100) : ""}
        {issue ? " !" : ""}
      </span>
    );
  }
  const take = takes[index];
  const score = take.score === null ? "" : ` · ${Math.round(take.score * 100)}`;
  return (
    <span className={`take-badge ${take.issue ? "warn" : ""}`} title={take.issue || t(`take.kind.${take.kind}` as MessageKey)}>
      {t("take.version", { n: index + 1 })}
      {score}
      {take.issue ? " !" : ""}
    </span>
  );
}

const MODES: VisualMode[] = ["stock", "ai", "image", "upload", "color"];
const ROLES: ShotRole[] = ["hook", "product", "demo", "scene", "people", "explain", "talking", "cta"];
const CAMERAS: CameraMove[] = ["auto", "static", "push_in", "pull_out", "pan", "truck", "orbit", "crane", "handheld"];

export function ShotCard(props: {
  project: Project;
  shot: Shot;
  index: number;
  active: boolean;
  busy: boolean;
  /** 已经等了多少秒（生成 AI 画面可能要几分钟）。 */
  busySeconds?: number;
  /** 并发已满，正在排队等前面的生成做完。 */
  queued?: boolean;
  aiVideo: ProviderInfo | null;
  /** 已配置好的 AI 视频服务；有两个以上时每个镜头可以单独选。 */
  videoProviders?: ProviderInfo[];
  /** 素材还没确认：AI 视频、AI 图片暂不能生成。 */
  aiLocked?: boolean;
  /** 跳到「素材」那一步。 */
  onGotoMaterials?: () => void;
  aiImage: ProviderInfo | null;
  /** 服务 id → 画面来源，用来按当前来源筛选候选素材。 */
  sourceModes: Record<string, VisualMode>;
  onFocus: () => void;
  onUpdate: (body: ShotUpdate) => void;
  /** ``patch`` 是还没失焦保存的提示词，先存好再生成。 */
  onCandidates: (confirmCharge?: boolean, patch?: VisualPatch, editSelected?: boolean, options?: GenerateOptions) => void;
  /** 配置了大模型时可以让 AI 改写这个镜头的画面。 */
  canRewrite?: boolean;
  onRewrite?: (instruction: string) => void;
  onUploadRef: (file: File, refs: string[]) => void;
  onUpload: (file: File) => void;
  onMove: (delta: number) => void;
  onInsert: () => void;
  onSplit: (at: number) => void;
  /** 把配音文案从中间的句子处拆成两个镜头（配音超过 AI 视频单次上限时）。 */
  onSplitText?: () => void;
  onMerge: () => void;
  onDelete: () => void;
  /** 从这个镜头的候选素材里删掉一个。 */
  onRemoveCandidate: (assetId: string) => void;
  /** 简洁模式：只留「换一个、重做、改这句」，其余设置收进「更多」。 */
  simple?: boolean;
}) {
  const { project, shot, index } = props;
  const visual = shot.visual;
  const [text, setText] = useState(shot.text);
  const [terms, setTerms] = useState(visual.terms.join(", "));
  const [prompt, setPrompt] = useState(visual.prompt);
  const [link, setLink] = useState(visual.link ?? "");
  const [shotTitle, setShotTitle] = useState(shot.title ?? "");
  useEffect(() => setShotTitle(shot.title ?? ""), [shot.title]);
  const [still, setStill] = useState(visual.image_prompt ?? "");
  const [count, setCount] = useState(1);
  const [instruction, setInstruction] = useState("");
  const [quality, setQuality] = useState<"draft" | "final">("final");
  const fileInput = useRef<HTMLInputElement>(null);
  const textArea = useRef<HTMLTextAreaElement>(null);
  /** 简洁模式下点开「更多」就临时展开成完整界面。 */
  const [expanded, setExpanded] = useState(false);
  const simpleOn = !!props.simple && !expanded;
  const { t, lang } = useI18n();

  useEffect(() => setText(shot.text), [shot.text]);
  useEffect(() => setTerms(visual.terms.join(", ")), [visual.terms]);
  useEffect(() => setPrompt(visual.prompt), [visual.prompt]);
  useEffect(() => setLink(visual.link ?? ""), [visual.link]);
  useEffect(() => setStill(visual.image_prompt ?? ""), [visual.image_prompt]);
  /** AI 图片用单独的静态画面描述，为空时沿用视频的画面描述。 */
  const isImage = visual.mode === "image";
  const promptValue = isImage ? still : prompt;
  const setPromptValue = isImage ? setStill : setPrompt;
  const unsavedPrompt = (): VisualPatch | undefined =>
    isImage
      ? still !== (visual.image_prompt ?? "")
        ? { image_prompt: still }
        : undefined
      : prompt !== visual.prompt
        ? { prompt }
        : undefined;

  /** 镜头要播放的素材：选中的在前，多选的按顺序跟在后面。 */
  const chosen = visual.selected ? [visual.selected, ...(visual.sequence ?? []).filter((id) => id !== visual.selected)] : [];
  const toggleChosen = (id: string) => {
    if (!visual.selected) {
      props.onUpdate({ visual: { selected: id, sequence: [] } });
      return;
    }
    const rest = chosen.filter((item) => item !== id);
    if (rest.length === chosen.length) {
      props.onUpdate({ visual: { sequence: [...chosen.slice(1), id] } });
    } else if (id === visual.selected) {
      // 取消第一段：后面一段补上来成为选中的素材。
      props.onUpdate({ visual: { selected: rest[0], sequence: rest.slice(1) } });
    } else {
      props.onUpdate({ visual: { sequence: rest.slice(1) } });
    }
  };
  const videoProviders = props.videoProviders ?? [];
  // 镜头单独选了视频服务时用它，否则用默认服务。
  const aiVideo = videoProviders.find((p) => p.id === visual.provider) ?? props.aiVideo;
  const generator = visual.mode === "ai" ? aiVideo : visual.mode === "image" ? props.aiImage : null;

  /** 生成前检查（只看文字、不花钱）：描述改了就重新查，停顿一会儿再请求。 */
  const checkPrompt = isImage ? still || visual.prompt : prompt;
  const [risks, setRisks] = useState<PrecheckRisk[]>([]);
  const checkable = (visual.mode === "ai" || visual.mode === "image") && !visual.locked;
  useEffect(() => {
    if (!checkable || !checkPrompt.trim()) {
      setRisks([]);
      return;
    }
    let alive = true;
    const timer = window.setTimeout(() => {
      api
        .precheck(project.id, shot.id, checkPrompt)
        .then((data) => alive && setRisks(data.risks))
        .catch(() => alive && setRisks([]));
    }, 600);
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [checkable, checkPrompt, project.id, shot.id, shot.text, visual.mode, visual.provider, (shot.voice ?? project.voice).rate]);
  /** 点生成时再查一次（描述可能刚改完），把结果附在确认框里。 */
  const risksForConfirm = async (stillsOnly = false) => {
    if (!checkPrompt.trim()) return "";
    try {
      const found = (await api.precheck(project.id, shot.id, checkPrompt)).risks;
      // 关键帧只是静态图片：配音时长超限要到生成视频时才有影响，这里不提。
      return riskConfirmText(t, stillsOnly ? found.filter((risk) => risk.code !== "too_long") : found);
    } catch {
      return "";
    }
  };
  const modeOf = (asset: Asset | undefined): VisualMode | undefined => {
    if (!asset) return undefined;
    const mode = props.sourceModes[asset.source];
    // 视频服务只产出视频、图片服务只产出图片，同名服务用素材类型区分。
    if (mode === "ai" && asset.kind !== "video") return undefined;
    if (mode === "image" && asset.kind !== "image") return undefined;
    return mode;
  };
  const shown = visual.mode === "color" ? [] : visual.candidates.filter((id) => modeOf(project.assets[id]) === visual.mode);
  /** 属于其他画面来源的候选素材：切过去就能看到，这里给出数量提示。 */
  const elsewhere: { mode: VisualMode; count: number }[] = ["stock", "ai", "image", "upload"]
    .filter((mode) => mode !== visual.mode)
    .map((mode) => ({
      mode: mode as VisualMode,
      count: visual.candidates.filter((id) => modeOf(project.assets[id]) === mode).length,
    }))
    .filter((entry) => entry.count > 0);
  // AI 视频的首帧可以从这个镜头的任意图片里选（AI 图片或上传的图片）。
  const frameChoices = visual.mode === "ai" ? visual.candidates.filter((id) => project.assets[id]?.kind === "image") : [];
  const firstFrame = visual.mode === "ai" && !!visual.first_frame && !!project.assets[visual.first_frame];
  // 主体参考图：画面里提到的主体（没提到就是所有非场景主体）的全部参考图，供这个镜头挑颜色、款式。
  const refSubjects = (() => {
    if (visual.mode !== "ai" && visual.mode !== "image") return [];
    const subjects = (project.look?.subjects ?? []).filter((s) => s.kind !== "place" && (s.images ?? []).some((id) => project.assets[id]));
    const text = `${visual.prompt} ${visual.image_prompt ?? ""}`;
    const named = subjects.filter((s) => new RegExp(`(^|[^A-Za-z0-9_])${s.code}(?![A-Za-z0-9_])`).test(text));
    return named.length ? named : subjects;
  })();
  const customRefs = (visual.refs ?? []).filter((id) => project.assets[id]);
  const manual = visual.refs_manual || customRefs.length > 0;
  const libraryRefs = project.references.filter((r) => r.enabled && ["product", "person"].includes(r.role)).map((r) => r.asset_id);
  const defaults = refSubjects.map((s) => s.images?.[0] ?? "");
  const activeRefs = [...new Set(manual ? customRefs : [...defaults, ...libraryRefs])]
    .filter((id) => project.assets[id]?.kind === "image");
  const refChoices = [...new Set([...activeRefs, ...refSubjects.flatMap((s) => s.images ?? []), ...Object.keys(project.assets)])]
    .filter((id) => project.assets[id]?.kind === "image");
  const toggleRef = (id: string) => {
    const next = activeRefs.includes(id) ? activeRefs.filter((other) => other !== id) : [...activeRefs, id];
    props.onUpdate({ visual: { refs: next, refs_manual: true } });
  };
  const emptyHint: Partial<Record<VisualMode, string>> = {
    stock: t("shot.empty.stock"),
    ai: t("shot.empty.ai"),
    image: t("shot.empty.image"),
    upload: t("shot.empty.upload"),
  };
  const generate = async () => {
    if (!generator) return;
    const what =
      visual.mode === "ai"
        ? t(firstFrame ? "shot.confirm.videoFirstFrame" : "shot.confirm.video")
        : t("shot.confirm.image");
    const cost = generator.paid ? `\n${t("shot.confirm.cost", { name: providerName(generator, lang) })}` : "";
    const times = visual.mode === "ai" && count > 1 ? `\n${t("shot.confirm.count", { n: count })}` : "";
    const warned = await risksForConfirm();
    if (window.confirm(t("shot.confirm.question", { n: index + 1, what }) + times + cost + warned)) {
      props.onCandidates(true, unsavedPrompt(), false, visual.mode === "ai" ? { count, quality } : {});
    }
  };

  /** 先出关键帧：用 AI 图片服务出几张静态画面，选一张作首帧再生成视频。 */
  const keyframes = async () => {
    if (!props.aiImage) return;
    const cost = props.aiImage.paid ? `\n${t("shot.confirm.cost", { name: providerName(props.aiImage, lang) })}` : "";
    const warned = await risksForConfirm(true);
    if (window.confirm(t("shot.confirm.keyframes", { n: index + 1, count: 3 }) + cost + warned)) {
      props.onCandidates(true, unsavedPrompt(), false, { keyframes: 3 });
    }
  };

  /**
   * 关键帧先行（默认）：AI 视频镜头还没有首帧、也配了 AI 图片服务时，主按钮是「先出关键帧」，
   * 直接生成视频退为次要按钮。图片便宜得多，挑满意的一张作首帧再生成视频，少抽卡。
   */
  const keyframeFirst = visual.mode === "ai" && !!props.aiImage && !firstFrame && frameChoices.length === 0;
  const keyframesDisabled =
    props.aiLocked || props.busy || visual.locked || !props.aiImage || !(promptValue.trim() || still.trim());

  const generating = visual.mode === "ai" || visual.mode === "image";
  const busyVerb = t(props.queued ? "shot.busy.queued" : generating ? "shot.busy.generating" : visual.mode === "stock" ? "shot.busy.searching" : "shot.busy.working");
  const busyLabel = props.busySeconds ? `${busyVerb} ${props.busySeconds}s` : busyVerb;

  /**
   * 改画面：当前已选中的素材是视频、且生成服务支持视频转视频时才能用。
   * 结果作为新的候选素材，原素材保留。
   */
  const selectedAsset = visual.selected ? project.assets[visual.selected] : undefined;
  const editable =
    visual.mode !== "color" && (selectedAsset?.kind === "video" || selectedAsset?.kind === "image");
  const canModify =
    !!aiVideo &&
    aiVideo.video_to_video &&
    selectedAsset?.kind === "video" &&
    !visual.locked &&
    !props.busy;
  const modify = () => {
    if (!prompt.trim()) return;
    const name = aiVideo ? providerName(aiVideo, lang) : "";
    if (window.confirm(t("shot.confirm.modify", { n: index + 1, name }))) {
      props.onCandidates(true, prompt !== visual.prompt ? { prompt } : undefined, true);
    }
  };

  const seconds = estimateSeconds({ ...shot, text }, (shot.voice ?? project.voice).rate);
  /** 这个镜头所有生成版本一共花了多少（元），显示在单镜头上限旁边。 */
  const takesCost = (visual.takes ?? []).reduce((sum, item) => sum + (item.cost ?? 0), 0);
  // 生成服务的时长上限；超过时提示用户，避免生成被服务端截断。
  const maxDuration = generator?.max_duration ?? null;
  const exceedsMax = !!maxDuration && seconds > maxDuration;
  const isLast = index === project.shots.length - 1;
  const commitTerms = () => {
    const next = terms
      .split(/[,，]/)
      .map((t) => t.trim())
      .filter(Boolean);
    if (next.join("|") !== visual.terms.join("|")) props.onUpdate({ visual: { terms: next } });
  };

  return (
    <article
      className={`shot ${props.active ? "active" : ""} ${simpleOn ? "shot-simple" : ""}`}
      onFocusCapture={props.onFocus}
      onClick={props.onFocus}
    >
      <div className="shot-side">
        <span className="shot-index">{index + 1}</span>
        <div className="shot-thumb-wrap">
          <Thumb project={project} assetId={visual.mode === "color" ? null : visual.selected} color={visual.color} className={`shot-thumb a${project.canvas.aspect.replace(":", "-")}`} />
          {props.busy && (
            <div className="shot-busy" role="status" aria-live="polite">
              <span className="spinner" aria-hidden="true" />
              <span>{busyLabel}</span>
            </div>
          )}
        </div>
        <span
          className={`muted small ${exceedsMax ? "warn-text" : ""}`}
          title={exceedsMax ? t("shot.overMaxDuration", { max: maxDuration }) : undefined}
        >
          {t("shot.duration", { n: seconds })}
          {exceedsMax ? ` · ${t("shot.overMaxDurationShort", { max: maxDuration })}` : ""}
        </span>
      </div>

      <div className="shot-main">
        <label className="sr-only" htmlFor={`text-${shot.id}`}>
          {t("shot.textLabel", { n: index + 1 })}
        </label>
        <textarea
          id={`text-${shot.id}`}
          ref={textArea}
          className="input shot-text"
          rows={2}
          value={text}
          placeholder={t("shot.textPlaceholder")}
          onChange={(e) => setText(e.target.value)}
          onBlur={() => text !== shot.text && props.onUpdate({ text })}
        />
        {shot.speech === "original" && <p className="muted small original-note">{t("shot.originalSpeech")}</p>}

        <div className="shot-visual-row">
          <Segmented
            label={t("shot.source")}
            value={visual.mode}
            options={MODES.map((value) => {
              const m = { value, label: t(`shot.mode.${value}`) };
              const provider = value === "ai" ? props.aiVideo : value === "image" ? props.aiImage : undefined;
              if (provider === null && visual.mode !== value) {
                return { ...m, disabled: true, title: t("shot.notConfigured", { name: m.label }) };
              }
              return provider?.paid ? { ...m, title: `${providerName(provider, lang)}${t("common.paidSuffix")}` } : m;
            })}
            disabled={visual.locked || props.busy}
            onChange={(mode) => props.onUpdate({ visual: { mode } })}
          />
          <button
            type="button"
            className={`btn icon ${visual.locked ? "on" : ""}`}
            aria-pressed={visual.locked}
            aria-label={visual.locked ? t("shot.unlock") : t("shot.lock")}
            title={visual.locked ? t("shot.lockedTip") : t("shot.lock")}
            onClick={() => props.onUpdate({ visual: { locked: !visual.locked } })}
          >
            <Icon name={visual.locked ? "lock" : "unlock"} />
          </button>
        </div>

        {visual.mode === "stock" && (
          <div className="inline-field">
            <label htmlFor={`terms-${shot.id}`}>{t("shot.terms")}</label>
            <input
              id={`terms-${shot.id}`}
              className="input"
              value={terms}
              placeholder={t("shot.termsPlaceholder")}
              disabled={visual.locked}
              onChange={(e) => setTerms(e.target.value)}
              onBlur={commitTerms}
              onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()}
            />
            <button type="button" className="btn" disabled={props.busy || visual.locked} onClick={() => props.onCandidates()}>
              <Icon name="refresh" />
              {props.busy ? `${busyLabel}…` : shown.length ? t("shot.more") : t("shot.search")}
            </button>
          </div>
        )}

        {(visual.mode === "ai" || visual.mode === "image") && (
          <div className="inline-field">
            <label htmlFor={`prompt-${shot.id}`}>{t("shot.prompt")}</label>
            <textarea
              id={`prompt-${shot.id}`}
              className="input prompt-area"
              rows={3}
              value={promptValue}
              placeholder={visual.mode === "ai" ? t("shot.promptVideo") : visual.prompt || t("shot.promptImage")}
              disabled={visual.locked}
              onChange={(e) => setPromptValue(e.target.value)}
              onBlur={() => {
                const patch = unsavedPrompt();
                if (patch) props.onUpdate({ visual: patch });
              }}
            />
            <FullPrompt projectId={project.id} shotId={shot.id} version={visual} />
            {visual.mode === "ai" && videoProviders.length > 1 && (
              <select
                className="input video-model"
                aria-label={t("shot.videoModel")}
                title={t("shot.videoModelHint")}
                value={aiVideo?.id ?? ""}
                disabled={props.busy || visual.locked}
                onChange={(e) => props.onUpdate({ visual: { provider: e.target.value } })}
              >
                {videoProviders.map((p) => (
                  <option key={p.id} value={p.id}>
                    {providerName(p, lang)}
                    {p.default ? t("shot.videoModelDefault") : ""}
                  </option>
                ))}
              </select>
            )}
            {keyframeFirst && (
              <button
                type="button"
                className="btn primary"
                disabled={keyframesDisabled}
                title={t("shot.keyframesFirstHint")}
                onClick={keyframes}
              >
                {t("shot.keyframesFirst")}
              </button>
            )}
            <button
              type="button"
              className="btn"
              disabled={props.aiLocked || props.busy || visual.locked || !generator || !(promptValue.trim() || (isImage && visual.prompt.trim()))}
              title={
                props.aiLocked
                  ? t("steps.lockedHint")
                  : generator
                    ? `${providerName(generator, lang)}${generator.paid ? t("common.paidSuffix") : ""}`
                    : t("shot.noGenerator")
              }
              onClick={generate}
            >
              {props.busy ? (
                <>
                  <span className="spinner" aria-hidden="true" />
                  {busyLabel}
                </>
              ) : keyframeFirst ? (
                t(generator?.paid ? "shot.generateDirectPaid" : "shot.generateDirect")
              ) : generator?.paid ? (
                t("shot.generatePaid")
              ) : (
                t("shot.generate")
              )}
            </button>
          </div>
        )}
        {risks.length > 0 && (
          <div className="hint warn small risks" role="note">
            <p className="risks-title">{t("risk.title", { n: risks.length })}</p>
            <ul>
              {risks.map((risk) => {
                const { what, fix } = riskText(t, risk);
                return (
                  <li key={risk.code}>
                    {what}
                    <br />
                    <span className="muted">
                      {t("risk.fixLabel")}
                      {fix}
                    </span>
                    {risk.remedies && risk.remedies.length > 0 && (
                      <span className="checkup-remedies">
                        {risk.remedies.map((item, i) => (
                          <span key={i} className={`remedy ${item.cost}`}>
                            {t(`checkup.remedy.${item.cost}` as MessageKey)}：{item.message}
                          </span>
                        ))}
                      </span>
                    )}
                    {risk.code === "too_long" && props.onSplitText && (
                      <button type="button" className="linkish" disabled={props.busy || visual.locked} onClick={props.onSplitText}>
                        {t("risk.splitText")}
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
            {props.canRewrite && props.onRewrite && risks.some((risk) => risk.code !== "too_long") && (
              <button
                type="button"
                className="btn small"
                disabled={visual.locked || props.busy}
                title={t("risk.aiFixHint")}
                onClick={() => {
                  // 改写要求：每条风险的建议（时长问题靠拆镜头或删文案解决，不交给改写）。
                  const tips = risks
                    .filter((risk) => risk.code !== "too_long")
                    .map((risk) => riskText(t, risk).fix)
                    .join("；");
                  props.onRewrite?.(`${t("risk.aiFixPrefix")}${tips}`.slice(0, 500));
                }}
              >
                {t("risk.aiFix")}
              </button>
            )}
          </div>
        )}
        {props.aiLocked && (visual.mode === "ai" || visual.mode === "image") && (
          <p className="hint warn small lock-note">
            {t("steps.lockedShort")}
            <button type="button" className="linkish" onClick={props.onGotoMaterials}>
              {t("steps.gotoMaterials")}
            </button>
          </p>
        )}
        {visual.mode === "ai" && (
          <div className="inline-field gen-options">
            <span className="label">{t("shot.genOptions")}</span>
            <select
              className="input compact"
              aria-label={t("shot.count")}
              value={count}
              disabled={visual.locked}
              onChange={(e) => setCount(Number(e.target.value))}
            >
              {[1, 2, 3].map((n) => (
                <option key={n} value={n}>
                  {t("shot.countValue", { n })}
                </option>
              ))}
            </select>
            <select
              className="input compact"
              aria-label={t("shot.genQuality")}
              value={quality}
              disabled={visual.locked}
              onChange={(e) => setQuality(e.target.value as "draft" | "final")}
            >
              <option value="final">{t("shot.genQuality.final")}</option>
              <option value="draft">{t("shot.genQuality.draft")}</option>
            </select>
            {!keyframeFirst && (
              <button
                type="button"
                className="btn small"
                disabled={keyframesDisabled}
                title={props.aiImage ? t("shot.keyframesHint") : t("shot.noGenerator")}
                onClick={keyframes}
              >
                {t("shot.keyframes")}
              </button>
            )}
          </div>
        )}
        {frameChoices.length > 0 && (
          <div className="first-frame">
            <span className="label">{t("shot.firstFrame")}</span>
            <div className="candidates small" role="listbox" aria-label={t("shot.firstFrameLabel")}>
              <button
                type="button"
                role="option"
                aria-selected={!firstFrame}
                className={`candidate none ${!firstFrame ? "on" : ""}`}
                disabled={visual.locked || props.busy}
                onClick={() => props.onUpdate({ visual: { clear_first_frame: true } })}
              >
                {t("shot.firstFrameNone")}
              </button>
              {frameChoices.map((id) => (
                <button
                  type="button"
                  key={id}
                  role="option"
                  aria-selected={visual.first_frame === id}
                  className={`candidate ${visual.first_frame === id ? "on" : ""}`}
                  disabled={visual.locked || props.busy}
                  onClick={() => props.onUpdate({ visual: { first_frame: id } })}
                  title={t("shot.firstFrameTip")}
                >
                  <Thumb project={project} assetId={id} color={visual.color} className="candidate-media" />
                </button>
              ))}
            </div>
            <span className="muted small">{firstFrame ? t("shot.firstFrameOn") : t("shot.firstFrameOff")}</span>
          </div>
        )}

        {(visual.mode === "ai" || isImage) && (
          <div className="first-frame shot-refs">
            <span className="label">{t("shot.refs")}</span>
            <div className="candidates small" role="group" aria-label={t("shot.refsLabel")}>
              {refChoices.map((id) => {
                const subject = project.look?.subjects.find((s) => s.images?.includes(id));
                const label = subject?.image_labels?.[id];
                const on = activeRefs.includes(id);
                return (
                  <button
                    type="button"
                    key={id}
                    aria-pressed={on}
                    className={`candidate ref ${on ? "on" : ""}`}
                    disabled={visual.locked || props.busy || (!on && activeRefs.length >= 10)}
                    onClick={() => toggleRef(id)}
                    title={subject ? `${subject.code} ${subject.name}` : project.assets[id].filename}
                  >
                    <Thumb project={project} assetId={id} color={visual.color} className="candidate-media" />
                    <span className="ref-tag">{label || subject?.code || project.assets[id].filename.slice(0, 6)}</span>
                  </button>
                );
              })}
            </div>
            <span className="muted small">
              <label className="btn small ghost">
                {t("shot.addRef")}
                <input hidden type="file" accept="image/*" disabled={visual.locked || props.busy || activeRefs.length >= 10}
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    event.target.value = "";
                    if (file) props.onUploadRef(file, activeRefs);
                  }} />
              </label>
              {activeRefs.length}/10 · {manual ? t("shot.refsCustom") : t("shot.refsDefault")}
              {manual && (
                <button type="button" className="link-btn" disabled={visual.locked || props.busy} onClick={() => props.onUpdate({ visual: { refs: [], refs_manual: false } })}>
                  {t("shot.refsReset")}
                </button>
              )}
            </span>
          </div>
        )}

        <details className="shot-more">
          <summary>{t("shot.moreSettings")}</summary>
          <div className="shot-more-body">
            {(shot.speech === "original" || visual.mode === "upload") && (
              <div className="inline-field">
                <span className="label">{t("shot.speech")}</span>
                <select
                  className="input role-select"
                  aria-label={t("shot.speech")}
                  value={shot.speech ?? "tts"}
                  onChange={(e) => props.onUpdate({ speech: e.target.value as "tts" | "original" })}
                >
                  <option value="original">{t("shot.speechOriginal")}</option>
                  <option value="tts">{t("shot.speechTts")}</option>
                </select>
              </div>
            )}
            <div className="inline-field">
              <span className="label">{t("shot.role")}</span>
              <select
                className="input role-select"
                aria-label={t("shot.role")}
                title={t("shot.roleHint")}
                value={shot.role ?? ""}
                onChange={(e) => e.target.value && props.onUpdate({ role: e.target.value as ShotRole })}
              >
                <option value="" disabled>
                  {t("shot.role")}
                </option>
                {ROLES.map((role) => (
                  <option key={role} value={role}>
                    {t(`shot.role.${role}` as MessageKey)}
                  </option>
                ))}
              </select>
            </div>
            <div className="inline-field">
              <span className="label">{t("shot.titleShort")}</span>
              <input
                className="input shot-title"
                aria-label={t("shot.titleLabel")}
                placeholder={t("shot.titlePlaceholder")}
                value={shotTitle}
                maxLength={60}
                onChange={(e) => setShotTitle(e.target.value)}
                onBlur={() => shotTitle !== (shot.title ?? "") && props.onUpdate({ title: shotTitle })}
              />
            </div>
            {visual.mode === "ai" && (
              <div className="inline-field shot-link">
                <label htmlFor={`camera-${shot.id}`}>{t("shot.camera")}</label>
                <select
                  id={`camera-${shot.id}`}
                  className="input camera"
                  value={visual.camera ?? "auto"}
                  disabled={visual.locked}
                  onChange={(e) => props.onUpdate({ visual: { camera: e.target.value as CameraMove } })}
                >
                  {CAMERAS.map((camera) => (
                    <option key={camera} value={camera}>
                      {t(`shot.camera.${camera}` as MessageKey)}
                    </option>
                  ))}
                </select>
                <label htmlFor={`link-${shot.id}`} className="sr-only">
                  {t("shot.link")}
                </label>
                <textarea
                  id={`link-${shot.id}`}
                  className="input"
                  rows={1}
                  value={link}
                  placeholder={`${t("shot.link")}：${t("shot.linkPlaceholder")}`}
                  disabled={visual.locked}
                  onChange={(e) => setLink(e.target.value)}
                  onBlur={() => link !== (visual.link ?? "") && props.onUpdate({ visual: { link } })}
                />
              </div>
            )}
            {props.canRewrite && (visual.mode === "ai" || visual.mode === "image") && (
              <div className="inline-field">
                <label htmlFor={`rewrite-${shot.id}`}>{t("shot.rewrite")}</label>
                <input
                  id={`rewrite-${shot.id}`}
                  className="input"
                  value={instruction}
                  placeholder={t("shot.rewritePlaceholder")}
                  disabled={visual.locked || props.busy}
                  onChange={(e) => setInstruction(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && instruction.trim()) {
                      props.onRewrite?.(instruction.trim());
                      setInstruction("");
                    }
                  }}
                />
                <button
                  type="button"
                  className="btn small"
                  disabled={visual.locked || props.busy || !instruction.trim()}
                  title={t("shot.rewriteHint")}
                  onClick={() => {
                    props.onRewrite?.(instruction.trim());
                    setInstruction("");
                  }}
                >
                  {t("shot.rewriteRun")}
                </button>
              </div>
            )}
            {canModify && (
              <div className="inline-field">
                <label htmlFor={`modify-${shot.id}`}>{t("shot.modify")}</label>
                <input
                  id={`modify-${shot.id}`}
                  className="input"
                  value={prompt}
                  placeholder={t("shot.modifyPlaceholder")}
                  onChange={(e) => setPrompt(e.target.value)}
                  onBlur={() => prompt !== visual.prompt && props.onUpdate({ visual: { prompt } })}
                />
                <button
                  type="button"
                  className="btn"
                  disabled={props.aiLocked || !prompt.trim()}
                  title={t("shot.modifyHint")}
                  onClick={modify}
                >
                  {t("shot.modifyRun")}
                </button>
              </div>
            )}
            {(visual.mode === "ai" || visual.mode === "image") && (
              <div className="inline-field shot-limits">
                <span className="label" title={t("shot.limitsHint")}>
                  {t("shot.limits")}
                </span>
                <label className="muted small" htmlFor={`shot-budget-${shot.id}`}>
                  {t("shot.limitBudget")}
                </label>
                <input
                  id={`shot-budget-${shot.id}`}
                  className="input compact num"
                  type="number"
                  min={0}
                  step={0.5}
                  value={visual.budget ?? ""}
                  placeholder={t("shot.limitNone")}
                  disabled={visual.locked}
                  onChange={(e) => {
                    const raw = e.target.value.trim();
                    props.onUpdate({ visual: { budget: raw === "" ? -1 : Number(raw) } });
                  }}
                />
                <label className="muted small" htmlFor={`shot-takes-${shot.id}`}>
                  {t("shot.limitTakes")}
                </label>
                <input
                  id={`shot-takes-${shot.id}`}
                  className="input compact num"
                  type="number"
                  min={0}
                  step={1}
                  value={visual.max_takes ?? ""}
                  placeholder={t("shot.limitNone")}
                  disabled={visual.locked}
                  onChange={(e) => {
                    const raw = e.target.value.trim();
                    props.onUpdate({ visual: { max_takes: raw === "" ? 0 : Number(raw) } });
                  }}
                />
                {visual.takes?.length ? (
                  <span className="muted small">
                    {t("shot.limitUsed", {
                      // 关键帧不计入次数上限（见后端 generation_takes），这里按同一口径显示。
                      n: visual.takes.filter((item) => item.kind !== "keyframe").length,
                      cost: takesCost,
                    })}
                  </span>
                ) : null}
              </div>
            )}
          </div>
        </details>

        {visual.mode === "upload" && (
          <div className="inline-field">
            <span className="label">{t("shot.material")}</span>
            <input
              ref={fileInput}
              type="file"
              accept="video/*,image/*"
              hidden
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) props.onUpload(file);
                e.target.value = "";
              }}
            />
            <button type="button" className="btn" disabled={props.busy || visual.locked} onClick={() => fileInput.current?.click()}>
              <Icon name="upload" />
              {props.busy ? t("shot.uploading") : t("shot.upload")}
            </button>
          </div>
        )}

        {visual.mode === "color" && (
          <div className="inline-field">
            <label htmlFor={`color-${shot.id}`}>{t("shot.background")}</label>
            <input
              id={`color-${shot.id}`}
              type="color"
              value={visual.color.toLowerCase()}
              disabled={visual.locked}
              onChange={(e) => props.onUpdate({ visual: { color: e.target.value.toUpperCase() } })}
            />
          </div>
        )}

        {visual.mode !== "color" && shown.length === 0 && !props.busy && (
          <p className="muted small">{keyframeFirst ? t("shot.empty.aiKeyframes") : emptyHint[visual.mode]}</p>
        )}
        {shown.length > 0 && (
          // 只有一个候选时它就是左边的缩略图：简洁模式下不再重复显示（样式里按 single 隐藏）。
          <div
            className={`candidates ${shown.length === 1 ? "single" : ""}`}
            role="listbox"
            aria-label={t("shot.candidates")}
            aria-multiselectable="true"
          >
            {shown.map((id) => {
              const order = chosen.indexOf(id);
              return (
                <div className="candidate-wrap" key={id}>
                  <button
                    type="button"
                    role="option"
                    aria-selected={order >= 0}
                    className={`candidate ${visual.selected === id ? "on" : order > 0 ? "also" : ""}`}
                    disabled={visual.locked}
                    onClick={() => props.onUpdate({ visual: { selected: id } })}
                    title={project.assets[id]?.meta.author ? t("shot.author", { name: project.assets[id].meta.author }) : ""}
                  >
                    <Thumb project={project} assetId={id} color={visual.color} className="candidate-media" />
                    <TakeBadge takes={visual.takes ?? []} assetId={id} asset={project.assets[id]} />
                  </button>
                  <button
                    type="button"
                    className={`pick ${order >= 0 ? "on" : ""}`}
                    disabled={visual.locked || (order === 0 && chosen.length === 1)}
                    aria-label={order >= 0 ? t("shot.multiRemove") : t("shot.multiAdd")}
                    title={order >= 0 ? t("shot.multiRemove") : t("shot.multiAdd")}
                    onClick={() => toggleChosen(id)}
                  >
                    {order >= 0 ? order + 1 : "+"}
                  </button>
                  <button
                    type="button"
                    className="remove"
                    disabled={visual.locked || props.busy}
                    aria-label={t("shot.removeCandidate")}
                    title={t("shot.removeCandidate")}
                    onClick={() => {
                      const paid = visual.mode === "ai" || visual.mode === "image";
                      const question = t("shot.removeCandidateConfirm", { n: index + 1 }) + (paid ? t("shot.removeCandidatePaid") : "");
                      if (window.confirm(question)) props.onRemoveCandidate(id);
                    }}
                  >
                    ×
                  </button>
                </div>
              );
            })}
          </div>
        )}
        {shown.length > 1 && <p className="muted small">{chosen.length > 1 ? t("shot.multiOn", { n: chosen.length }) : t("shot.multiHint")}</p>}
        {(() => {
          const take = visual.takes?.find((item) => item.asset_id === visual.selected);
          return take?.issue ? (
            <p className="hint warn small take-issue">{t("take.issue", { issue: take.issue })}</p>
          ) : null;
        })()}
        {elsewhere.length > 0 && (
          <p className="muted small elsewhere">
            {t("shot.elsewhere")}{" "}
            {elsewhere.map((entry, position) => (
              <span key={entry.mode}>
                {position > 0 && t("shot.elsewhereSep")}
                <button
                  type="button"
                  className="linkish"
                  disabled={visual.locked}
                  onClick={() => props.onUpdate({ visual: { mode: entry.mode } })}
                >
                  {t(`shot.mode.${entry.mode}`)} {t("shot.elsewhereCount", { n: entry.count })}
                </button>
              </span>
            ))}
            {t("shot.elsewhereHint")}
          </p>
        )}
        {editable && selectedAsset && (
          <ShotEdit
            project={project}
            shot={shot}
            asset={selectedAsset}
            disabled={visual.locked || props.busy}
            onUpdate={(patch) => props.onUpdate({ visual: patch })}
            onSplit={props.onSplit}
          />
        )}
        {shot.error && <p className="hint error">{shot.error}</p>}
        {props.simple && (
          <div className="shot-simple-actions">
            {/* 上传、纯色、素材检索的镜头没有可以重新生成的东西：不显示这两个按钮，免得一直灰着。 */}
            {generator && (
              <>
                <button
                  type="button"
                  className="btn"
                  disabled={props.aiLocked || props.busy || visual.locked}
                  title={t("shot.simple.anotherHint")}
                  onClick={keyframeFirst ? keyframes : generate}
                >
                  <Icon name="refresh" /> {t("shot.simple.another")}
                </button>
                <button
                  type="button"
                  className="btn"
                  disabled={props.busy || visual.locked}
                  title={t("shot.simple.redoHint")}
                  onClick={generate}
                >
                  <Icon name="refresh" /> {t("shot.simple.redo")}
                </button>
              </>
            )}
            <button
              type="button"
              className="btn"
              disabled={visual.locked || props.busy}
              title={t("shot.simple.editHint")}
              onClick={() => {
                textArea.current?.focus();
                textArea.current?.scrollIntoView({ block: "center", behavior: "smooth" });
              }}
            >
              {t("shot.simple.edit")}
            </button>
            <button type="button" className="btn ghost" onClick={() => setExpanded(!expanded)}>
              {expanded ? t("shot.simple.less") : t("shot.simple.more")}
            </button>
          </div>
        )}
      </div>

      <div className="shot-actions">
        <button type="button" className="btn icon ghost" aria-label={t("shot.moveUp")} title={t("shot.moveUp")} disabled={index === 0} onClick={() => props.onMove(-1)}>
          <Icon name="up" />
        </button>
        <button type="button" className="btn icon ghost" aria-label={t("shot.moveDown")} title={t("shot.moveDown")} disabled={isLast} onClick={() => props.onMove(1)}>
          <Icon name="down" />
        </button>
        <button type="button" className="btn icon ghost" aria-label={t("shot.insert")} title={t("shot.insert")} onClick={props.onInsert}>
          <Icon name="plus" />
        </button>
        <button
          type="button"
          className="btn icon ghost"
          aria-label={t("shot.merge")}
          title={t("shot.mergeHint")}
          disabled={isLast || props.busy}
          onClick={props.onMerge}
        >
          <Icon name="merge" />
        </button>
        <button type="button" className="btn icon ghost danger" aria-label={t("shot.delete")} title={t("shot.delete")} onClick={props.onDelete}>
          <Icon name="trash" />
        </button>
      </div>
    </article>
  );
}

/**
 * 镜头卡片上的「完整提示词」：点开才拉一次，不占用卡片常驻空间。
 *
 * 卡片里写的只是这个镜头自己的画面描述；真正交给模型的是拼上运镜、衔接、主体外观、
 * 场景风格、参考图要求和禁止项的整段（和全片提示词页用同一个接口）。
 */
function FullPrompt({ projectId, shotId, version }: { projectId: string; shotId: string; version: ShotVisual }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [preview, setPreview] = useState<PromptPreview | null>(null);
  const [failed, setFailed] = useState(false);
  // 画面来源、描述、运镜、衔接或参考图改了，展开时重新拉一份，别显示旧的那段。
  const key = `${version.mode}|${version.provider ?? ""}|${version.prompt}|${version.image_prompt ?? ""}|${version.camera ?? ""}|${version.link ?? ""}|${(version.refs ?? []).join(",")}`;

  useEffect(() => {
    if (!open) return;
    let stopped = false;
    setFailed(false);
    api
      .shotPrompt(projectId, shotId)
      .then((data) => !stopped && setPreview(data))
      .catch(() => !stopped && setFailed(true));
    return () => {
      stopped = true;
    };
  }, [open, projectId, shotId, key]);

  return (
    <div className="full-prompt">
      <button type="button" className="btn small ghost" onClick={() => setOpen(!open)} title={t("prompt.hint")}>
        {open ? t("prompt.hideFull") : t("prompt.showFull")}
      </button>
      {open && (
        <div className="full-prompt-body">
          {failed && <p className="hint small">{t("prompt.loadFailed")}</p>}
          {!failed && preview === null && <p className="muted small">{t("prompt.loading")}</p>}
          {preview && (
            <>
              {preview.supported && (
                <p className="prompt-meta">
                  {preview.provider_name}
                  {" · "}
                  <span className={preview.characters > preview.budget ? "warn" : ""}>
                    {t("prompt.chars", { n: preview.characters, budget: preview.budget })}
                  </span>
                  {preview.reference_count > 0 && ` · ${t("prompt.refs", { n: preview.reference_count })}`}
                </p>
              )}
              {preview.empty ? <p className="hint small">{t("prompt.empty")}</p> : <pre className="prompt-text">{preview.text}</pre>}
              {preview.translated && <p className="muted small">{t("prompt.translated")}</p>}
              {(preview.dropped.length > 0 || preview.trimmed > 0 || preview.truncated) && (
                <p className="muted small">
                  {preview.dropped.length > 0 &&
                    t("prompt.dropped", { list: preview.dropped.map((k) => t(`prompt.section.${k}` as MessageKey)).join("、") })}
                  {preview.trimmed > 0 && ` ${t("prompt.trimmed", { n: preview.trimmed })}`}
                  {preview.truncated && ` ${t("prompt.truncated")}`}
                </p>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}

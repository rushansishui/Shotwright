import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { ProjectList } from "./ProjectList";
import { BRIEF_TEMPLATES, VIDEO_TYPES, checkBrief, hasIssues, MAX_SUBJECT_BYTES, utf8Bytes } from "../briefs";
import { useI18n } from "../i18n";
import type { MessageKey } from "../messages";
import type { Aspect, LanguageInfo, Providers, VideoType } from "../types";
import { Icon, Segmented } from "./Controls";
import { MaterialsPicker, type PendingMaterial } from "./MaterialsPicker";
import { SetupCard } from "./SetupCard";
import { ProductBrief } from "./ProductBrief";
import { DRAFT_KEY, loadDraft, saveDraft, type Step } from "../draft";

/** 估算朗读秒数（和后端 silent.estimate_seconds 一致：中文每秒约 4.5 字）。 */
function speakSeconds(text: string): number {
  const cjk = (text.match(/[぀-ヿ㐀-鿿가-힯]/g) ?? []).length;
  const words = (text.replace(/[぀-ヿ㐀-鿿가-힯]/g, " ").match(/[A-Za-z0-9]+/g) ?? []).length;
  return Math.max(1.5, cjk / 4.5 + words / 2.6);
}

export function Home() {
  const [initial] = useState(loadDraft);
  const [step, setStep] = useState<Step>(initial.step ?? 1);
  const [idea, setIdea] = useState(initial.idea ?? "");
  const [subject, setSubject] = useState(initial.subject ?? "");
  const [title, setTitle] = useState(initial.title ?? "");
  const [lines, setLines] = useState<string[]>(initial.lines ?? []);
  const [videoType, setVideoType] = useState<VideoType>(initial.videoType ?? "product_ad");
  const [materials, setMaterials] = useState<PendingMaterial[]>([]);
  const [analyzing, setAnalyzing] = useState(false);
  /** 诉求检查发现问题时先提示；用户点「仍然继续」后才往下走。 */
  const [warned, setWarned] = useState<"script" | "board" | null>(null);
  const [aspect, setAspect] = useState<Aspect>(initial.aspect ?? "9:16");
  const [duration, setDuration] = useState(initial.duration ?? 30);
  /** 用户自己改过类型 / 比例 / 时长；没改过时交给 AI 按想法判断。 */
  const [customized, setCustomized] = useState(initial.customized ?? false);
  /** AI 为什么这么定，显示在输入框下面。 */
  const [decision, setDecision] = useState("");
  /** 视频设置默认收起，只留一个输入框。 */
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [busy, setBusy] = useState<"normalize" | "script" | "create" | null>(null);
  const [progress, setProgress] = useState("");
  const [error, setError] = useState("");
  /** null 表示还在加载，避免先闪一下「还没有项目」。 */
  const [providers, setProviders] = useState<Providers | null>(null);
  const [languages, setLanguages] = useState<LanguageInfo[]>([]);
  const { t, lang } = useI18n();
  const [language, setLanguage] = useState(initial.language ?? (lang === "zh" ? "zh-CN" : "en-US"));

  const settingsKey = JSON.stringify([videoType, aspect, duration, language]);
  const [briefSettings, setBriefSettings] = useState<string | null>(
    initial.briefSettings !== undefined ? initial.briefSettings : initial.settingsChanged ? null : settingsKey,
  );
  const scriptKey = JSON.stringify([settingsKey, subject]);
  const [scriptSource, setScriptSource] = useState<string | null>(
    initial.scriptSource !== undefined ? initial.scriptSource : initial.settingsChanged ? null : scriptKey,
  );
  const settingsChanged = briefSettings !== settingsKey;
  const scriptChanged = lines.some((line) => line.trim()) && scriptSource !== scriptKey;
  const latestInput = useRef({ idea, subject });
  latestInput.current = { idea, subject };

  useEffect(() => {
    api.providers().then(setProviders).catch(() => setProviders(null));
    api.languages().then(setLanguages).catch(() => setLanguages([]));
  }, []);

  useEffect(
    () => saveDraft({ step, idea, subject, title, lines, videoType, aspect, duration, language, customized, briefSettings, scriptSource }),
    [step, idea, subject, title, lines, videoType, aspect, duration, language, customized, briefSettings, scriptSource],
  );

  const llmReady = providers?.llm?.some((p) => p.default && p.configured) ?? false;
  const subjectBytes = utf8Bytes(subject);
  const tooLong = subjectBytes > MAX_SUBJECT_BYTES;
  const templates = BRIEF_TEMPLATES[lang === "zh" ? "zh" : "en"];
  const issues = checkBrief(subject, videoType);
  const cleanLines = lines.map((line) => line.trim()).filter(Boolean);
  const scriptSeconds = Math.round(cleanLines.reduce((sum, line) => sum + speakSeconds(line), 0));
  const materialNotes = (items: PendingMaterial[]) =>
    items.map((item) => ({
      kind: item.kind,
      role: item.role,
      name: item.file.name,
      note: item.note,
      analysis: item.analysis,
    }));

  /** 诉求、脚本和分镜之前先读图/视频画面；没有看图模型或识别失败时退回文件说明，不阻断原流程。 */
  async function ensureMaterialAnalysis(items: PendingMaterial[]): Promise<PendingMaterial[]> {
    const pending = items.filter((item) => item.kind !== "audio" && !item.analysis.trim());
    if (!pending.length) return items;
    try {
      const result = await api.analyzeMaterials(
        pending.map((item) => item.file),
        language,
      );
      const byKey = new Map<string, { ok: boolean; summary?: string; error?: string }>();
      result.items.forEach((entry, index) => {
        const item = pending[index];
        if (item) byKey.set(item.key, entry);
      });
      const errors: string[] = [];
      const next = items.map((item) => {
        const entry = byKey.get(item.key);
        if (!entry) return item;
        if (entry.ok && entry.summary) return { ...item, analysis: entry.summary };
        errors.push(`${item.file.name}：${entry.error || t("materials.analyzeFailed")}`);
        return item;
      });
      if (errors.length) setError(t("flow.materialAnalyzeFailed", { error: errors.join("；") }));
      setMaterials(next);
      return next;
    } catch (exc) {
      setError(t("flow.materialAnalyzeFailed", { error: (exc as Error).message }));
      return items;
    }
  }

  function useTemplate() {
    if (subject.trim() && !window.confirm(t("home.templateReplace"))) return;
    setSubject(templates[videoType].template);
    setWarned(null);
  }

  async function normalize() {
    setBusy("normalize");
    setError("");
    try {
      // 用户没自己改过设置时，先让 AI 判断类型、时长和比例，再按对应的模板整理诉求。
      let kind = videoType;
      let seconds = duration;
      let ratio = aspect;
      if (!customized && !subject.trim()) {
        try {
          const decided = await api.decideSettings({
            idea: idea.trim(),
            language,
            video_type: videoType,
            aspect,
            duration,
          });
          kind = decided.video_type;
          seconds = decided.duration;
          ratio = decided.aspect;
          setVideoType(kind);
          setDuration(seconds);
          setAspect(ratio);
          setDecision(decided.reason);
        } catch {
          // 判断失败就用当前的设置继续，不打断流程。
        }
      }
      const prepared = await ensureMaterialAnalysis(materials);
      const result = await api.normalizeBrief({
        idea: idea.trim() || subject.trim(),
        current_brief: subject.trim() || undefined,
        template: BRIEF_TEMPLATES[lang === "zh" ? "zh" : "en"][kind].template,
        video_type: kind,
        language,
        aspect: ratio,
        duration: seconds,
        materials: materialNotes(prepared),
      });
      if (latestInput.current.subject !== subject || latestInput.current.idea !== idea) {
        setError(t("flow.briefEditedDuringUpdate"));
        return;
      }
      if (subject.trim() && subject.trim() !== result.brief.trim() && !window.confirm(t("flow.replaceBrief"))) return;
      setSubject(result.brief);
      setBriefSettings(JSON.stringify([kind, ratio, seconds, language]));
      setWarned(null);
      setStep(2);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  async function writeScript(force = false) {
    if (!force && hasIssues(issues)) {
      setWarned("script");
      return;
    }
    if (cleanLines.length && !window.confirm(t("flow.replaceScript"))) return;
    setBusy("script");
    setError("");
    try {
      const prepared = await ensureMaterialAnalysis(materials);
      const result = await api.writeScript({
        brief: subject.trim(),
        video_type: videoType,
        language,
        aspect,
        duration,
        materials: materialNotes(prepared),
      });
      setScriptSource(scriptKey);
      setLines(result.lines);
      setTitle(result.title);
      setWarned(null);
      setStep(3);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  /** 先建空项目、上传素材，再写分镜（素材要先有 id 才能放进镜头和主体）。失败时删掉这个空项目。 */
  async function createFromBrief(useScript: boolean, force = false) {
    if (!useScript && !force && hasIssues(issues)) {
      setWarned("board");
      return;
    }
    setBusy("create");
    setError("");
    const preparedMaterials = await ensureMaterialAnalysis(materials);
    let projectId: string | null = null;
    try {
      const project = await api.createProject({
        mode: "empty",
        title: useScript ? title.trim() : "",
        canvas: { aspect },
        language,
        video_type: videoType,
        duration,
      });
      projectId = project.id;
      const uploaded = await uploadMaterials(project.id, preparedMaterials);
      setProgress(t("flow.writingBoard"));
      await api.storyboard(project.id, {
        subject: subject.trim(),
        idea: idea.trim(),
        script: useScript ? cleanLines : null,
        duration,
        materials: uploaded,
      });
      localStorage.removeItem(DRAFT_KEY);
      window.location.hash = `#/p/${project.id}`;
    } catch (e) {
      setError((e as Error).message);
      if (projectId) await api.deleteProject(projectId).catch(() => undefined);
    } finally {
      setBusy(null);
      setProgress("");
    }
  }

  async function uploadMaterials(projectId: string, items: PendingMaterial[]) {
    const uploaded = [];
    for (const [index, item] of items.entries()) {
      setProgress(t("flow.uploading", { n: index + 1, total: items.length }));
      const asset = await api.upload(projectId, item.file, item.kind === "audio", item.analysis);
      uploaded.push({
        kind: item.kind,
        role: item.role,
        name: item.file.name,
        note: item.note,
        analysis: item.analysis,
        asset_id: asset.id,
      });
    }
    return uploaded;
  }

  /** 不用大模型：自己写口播脚本。想法里已经写了几句话时，按句拆成初稿。 */
  function writeOwn() {
    if (!cleanLines.length) {
      setScriptSource(scriptKey);
      const drafted = idea
        .split(/(?<=[。！？!?；;\n])/)
        .map((part) => part.trim())
        .filter(Boolean)
        .slice(0, 60);
      setLines(drafted.length ? drafted : ["", "", ""]);
    }
    setWarned(null);
    setStep(3);
  }

  function setLine(index: number, value: string) {
    setLines(lines.map((line, i) => (i === index ? value : line)));
  }

  function moveLine(index: number, delta: number) {
    const next = [...lines];
    const [item] = next.splice(index, 1);
    next.splice(index + delta, 0, item);
    setLines(next);
  }

  const steps: { n: Step; label: MessageKey }[] = [
    { n: 1, label: "flow.step1" },
    { n: 2, label: "flow.step2" },
    { n: 3, label: "flow.step3" },
  ];
  const reachable = (n: Step) => n === 1 || (n === 2 && (subject.trim() || step >= 2)) || (n === 3 && lines.length > 0);
  const working = busy !== null || analyzing;

  /** 视频设置：类型、语言、比例、时长。默认收起，用户开箱只有一个输入框；改过就按用户选的来。 */
  const settings = (
    <div className="video-settings">
      <div className="settings-summary">
        <span className="muted small">
          {customized
            ? t("home.settingsCustom", {
                type: t(`videoType.${videoType}` as MessageKey),
                aspect: t(`home.aspect.${aspect === "9:16" ? "portraitShort" : aspect === "16:9" ? "landscapeShort" : "squareShort"}` as MessageKey),
                n: duration,
              })
            : decision || t("home.settingsAuto")}
        </span>
        <button type="button" className="linkish" onClick={() => setSettingsOpen(!settingsOpen)} aria-expanded={settingsOpen}>
          {settingsOpen ? t("home.settingsHide") : t("home.settingsShow")}
        </button>
      </div>
      {settingsOpen && (
        <>
          <div className="field">
            <span className="label">{t("home.videoType")}</span>
            <Segmented
              label={t("home.videoType")}
              value={videoType}
              onChange={(value) => {

                setVideoType(value);
                setCustomized(true);
                setDecision("");
                setWarned(null);
              }}
              options={VIDEO_TYPES.map((value) => ({ value, label: t(`videoType.${value}` as MessageKey) }))}
            />
            {videoType === "footage" && <p className="hint small">{t("home.footageHint")}</p>}
          </div>
          <div className="settings-row three">
            <div className="field">
              <label htmlFor="language" title={t("home.languageHint")}>
                {t("home.language")}
              </label>
              <select id="language" className="input" value={language} onChange={(e) => {

                setLanguage(e.target.value);
              }}>
                {languages.map((l) => (
                  <option key={l.code} value={l.code}>
                    {lang === "zh" && l.name_zh !== l.name ? `${l.name_zh} · ${l.name}` : l.name}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <span className="label">{t("home.aspect")}</span>
              <Segmented
                label={t("home.aspect")}
                value={aspect}
                onChange={(value) => {

                  setAspect(value);
                  setCustomized(true);
                  setDecision("");
                }}
                options={[
                  { value: "9:16", label: t("home.aspect.portraitShort") },
                  { value: "16:9", label: t("home.aspect.landscapeShort") },
                  { value: "1:1", label: t("home.aspect.squareShort") },
                ]}
              />
            </div>
            <div className="field">
              <div className="field-row">
                <label htmlFor="duration" title={t("home.durationHint")}>
                  {t("home.duration")}
                </label>
                <span className="muted small">{t("home.durationValue", { n: duration })}</span>
              </div>
              <input
                id="duration"
                type="range"
                min={10}
                max={180}
                step={5}
                value={duration}
                onChange={(e) => {

                  setDuration(Number(e.target.value));
                  setCustomized(true);
                  setDecision("");
                }}
              />
            </div>
          </div>
        </>
      )}
    </div>
  );

  return (
    <main className="page home-layout">
      <section className={`card new-video home-create${step === 1 ? " home-create-ideas" : ""}`}>
        <div className="card-head new-video-head">
          <h1>{t("home.newVideo")}</h1>
        </div>

        {providers && !llmReady && (
          <SetupCard
            providers={providers}
            onConfigured={() => api.providers().then(setProviders).catch(() => undefined)}
          />
        )}

        <ol className="flow-steps" aria-label={t("flow.steps")}>
          {steps.map((item) => (
            <li key={item.n} className={step === item.n ? "on" : step > item.n ? "done" : ""}>
              <button type="button" disabled={working || !reachable(item.n)} aria-current={step === item.n ? "step" : undefined} onClick={() => setStep(item.n)}>
                <span className="flow-num">{step > item.n ? "✓" : item.n}</span>
                {t(item.label)}
              </button>
            </li>
          ))}
        </ol>

        <fieldset disabled={working} className="settings-fieldset">{settings}</fieldset>
        {settingsChanged && subject.trim() && (
          <div className="hint" role="status">
            <p>{t("flow.settingsChanged")}</p>
            <div className="row">
              {llmReady && <button type="button" className="btn" disabled={working || tooLong} onClick={normalize}>
                {busy === "normalize" ? t("flow.normalizing") : t("flow.updateBrief")}
              </button>}
              <button type="button" className="btn ghost" disabled={working} onClick={() => setBriefSettings(settingsKey)}>{t("flow.confirmBriefSettings")}</button>
            </div>
          </div>
        )}

        {scriptChanged && (
          <div className="hint" role="status">
            <p>{t("flow.scriptSettingsChanged")}</p>
            <button type="button" className="btn ghost" disabled={working} onClick={() => setScriptSource(scriptKey)}>{t("flow.confirmScriptSettings")}</button>
          </div>
        )}

        {step === 1 && (
          <div className="flow-body">
            <ProductBrief hidden={videoType !== "product_ad"} disabled={working} onApply={(brief) => {
              if ((subject.trim() || idea.trim()) && !window.confirm(t("home.productBriefReplace"))) return false;
              setBriefSettings(JSON.stringify(["product_ad", aspect, duration, language]));
              setSubject(brief);
              setIdea(brief);
              setVideoType("product_ad");
              setCustomized(true);
              setWarned(null);
              setStep(2);
              return true;
            }} />
            <div className="field grow">
              <div className="field-row">
                <label htmlFor="idea">{t("flow.idea")}</label>
                <span className="muted small">{t("flow.ideaHint")}</span>
              </div>
              <textarea
                id="idea"
                className="input"
                rows={5}
                maxLength={4000}
                placeholder={t(`flow.ideaExample.${videoType}` as MessageKey)}
                value={idea}
                onChange={(e) => setIdea(e.target.value)}
              />
            </div>
            <MaterialsPicker analyzing={analyzing} setAnalyzing={setAnalyzing} items={materials} onChange={setMaterials} videoType={videoType} disabled={working} />
            {error && <p className="hint error">{error}</p>}
            <div className="flow-actions">
              {llmReady || !providers ? (
                <button type="button" className="btn primary big" disabled={!idea.trim() || working} onClick={normalize}>
                  {busy === "normalize" ? t("flow.normalizing") : t("flow.normalize")}
                </button>
              ) : (
                <button type="button" className="btn primary big" disabled={working} onClick={writeOwn}>
                  {t("setup.writeOwn")}
                </button>
              )}
              <button
                type="button"
                className="btn ghost"
                disabled={working}
                onClick={() => {
                  if (!subject.trim()) setSubject(templates[videoType].template);
                  setStep(2);
                }}
              >
                {t("flow.writeMyself")}
              </button>
            </div>
          </div>
        )}

        {step === 2 && (
          <div className="flow-body">
            <div className="field grow">
              <div className="field-row">
                <label htmlFor="subject">{t("home.subject")}</label>
                <span className={`muted small ${tooLong ? "bad" : ""}`}>
                  {subjectBytes} / {MAX_SUBJECT_BYTES} {t("home.subjectBytes")}
                </span>
              </div>
              <p className="muted small">{t("flow.briefHint")}</p>
              <textarea
                id="subject"
                className="input"
                rows={12}
                placeholder={t("home.subjectExample", { example: templates[videoType].example })}
                value={subject}
                onChange={(e) => {
                  setSubject(e.target.value);
                  setWarned(null);
                }}
                aria-invalid={tooLong}
              />
              <div className="row">
                <button type="button" className="btn small" onClick={useTemplate}>
                  {t("home.useTemplate")}
                </button>
                <button
                  type="button"
                  className="btn small ghost"
                  onClick={() => {
                    setSubject(templates[videoType].example);
                    setWarned(null);
                  }}
                >
                  {t("home.useExample")}
                </button>
                {(idea.trim() || subject.trim()) && llmReady && (
                  <button type="button" className="btn small ghost" disabled={working} onClick={normalize}>
                    {busy === "normalize" ? t("flow.normalizing") : t("flow.renormalize")}
                  </button>
                )}
              </div>
              <details className="brief-tips">
                <summary>{t("home.tips")}</summary>
                <ul>
                  {["purpose", "audience", "message", "appearance", "style", "include", "noText"].map((key) => (
                    <li key={key}>{t(`home.tip.${key}` as MessageKey)}</li>
                  ))}
                </ul>
              </details>
              {tooLong && <p className="hint error">{t("home.subjectTooLong")}</p>}
            </div>
            {materials.length > 0 && <p className="muted small">{t("flow.materialsCount", { n: materials.length })}</p>}
            {error && <p className="hint error">{error}</p>}
            {warned && hasIssues(issues) && (
              <div className="hint warn brief-check" role="alert">
                <p>{t("home.checkTitle")}</p>
                <ul>
                  {issues.unfilled > 0 && <li>{t("home.checkUnfilled", { n: issues.unfilled })}</li>}
                  {issues.tooShort && <li>{t("home.checkShort")}</li>}
                  {issues.noAppearance && <li>{t("home.checkAppearance")}</li>}
                </ul>
              </div>
            )}
            <div className="flow-actions">
              {llmReady || !providers ? (
                <>
                  <button
                    type="button"
                    className="btn primary big"
                    disabled={!subject.trim() || tooLong || working}
                    onClick={() => writeScript(warned === "script")}
                  >
                    {busy === "script" ? t("flow.scripting") : warned === "script" && hasIssues(issues) ? t("flow.scriptAnyway") : t("flow.writeScript")}
                  </button>
                  <button
                    type="button"
                    className="btn"
                    disabled={!subject.trim() || tooLong || working}
                    onClick={() => createFromBrief(false, warned === "board")}
                  >
                    {busy === "create" ? progress || t("home.writing") : warned === "board" && hasIssues(issues) ? t("home.submitAnyway") : t("flow.skipScript")}
                  </button>
                </>
              ) : (
                <button type="button" className="btn primary big" disabled={working} onClick={writeOwn}>
                  {t("setup.writeOwn")}
                </button>
              )}
              <button type="button" className="btn ghost" disabled={working} onClick={() => setStep(1)}>
                {t("flow.back")}
              </button>
            </div>
          </div>
        )}

        {step === 3 && (
          <div className="flow-body">
            <div className="field grow">
              <label htmlFor="title">{t("flow.title")}</label>
              <input id="title" className="input" maxLength={120} value={title} onChange={(e) => setTitle(e.target.value)} />
            </div>
            <div className="field grow script-field">
              <div className="field-row">
                <span className="label">{t("flow.script")}</span>
                <span className={`muted small ${Math.abs(scriptSeconds - duration) > Math.max(5, duration * 0.3) ? "bad" : ""}`}>
                  {t("flow.scriptStats", { n: cleanLines.length, seconds: scriptSeconds, target: duration })}
                </span>
              </div>
              <p className="muted small">{t("flow.scriptHint")}</p>
              <ol className="script-lines">
                {lines.map((line, index) => (
                  <li key={index} className="script-line">
                    <span className="script-num">{index + 1}</span>
                    <textarea
                      className="input"
                      rows={2}
                      aria-label={t("flow.lineLabel", { n: index + 1 })}
                      value={line}
                      onChange={(e) => setLine(index, e.target.value)}
                    />
                    <span className="muted small script-sec">{line.trim() ? `${Math.round(speakSeconds(line))}s` : ""}</span>
                    <div className="script-tools">
                      <button type="button" className="btn icon ghost" aria-label={t("flow.lineUp")} title={t("flow.lineUp")} disabled={index === 0} onClick={() => moveLine(index, -1)}>
                        <Icon name="up" />
                      </button>
                      <button
                        type="button"
                        className="btn icon ghost"
                        aria-label={t("flow.lineDown")}
                        title={t("flow.lineDown")}
                        disabled={index === lines.length - 1}
                        onClick={() => moveLine(index, 1)}
                      >
                        <Icon name="down" />
                      </button>
                      <button
                        type="button"
                        className="btn icon ghost danger"
                        aria-label={t("flow.lineRemove")}
                        title={t("flow.lineRemove")}
                        onClick={() => setLines(lines.filter((_, i) => i !== index))}
                      >
                        <Icon name="trash" />
                      </button>
                    </div>
                  </li>
                ))}
              </ol>
              <button type="button" className="btn small" onClick={() => setLines([...lines, ""])} disabled={lines.length >= 60}>
                <Icon name="plus" /> {t("flow.lineAdd")}
              </button>
            </div>
            {materials.length > 0 && <p className="muted small">{t("flow.materialsCount", { n: materials.length })}</p>}
            {error && <p className="hint error">{error}</p>}
            <div className="flow-actions">
              <button type="button" className="btn primary big" disabled={!cleanLines.length || working} onClick={() => createFromBrief(true)}>
                {busy === "create" ? progress || t("home.writing") : t("flow.createFromScript")}
              </button>
              {(llmReady || !providers) && (
                <button type="button" className="btn" disabled={working || !subject.trim()} onClick={() => writeScript(true)}>
                  {busy === "script" ? t("flow.scripting") : t("flow.rewriteScript")}
                </button>
              )}
              <button type="button" className="btn ghost" disabled={working} onClick={() => setStep(2)}>
                {t("flow.back")}
              </button>
            </div>
          </div>
        )}

      </section>

      <ProjectList
        className="home-projects"
        compact
        origin="create"
        onError={setError}
        onSample={async () => {
          const project = await api.createSample(language);
          window.location.hash = `#/p/${project.id}`;
        }}
      />
    </main>
  );
}

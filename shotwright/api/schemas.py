"""API 请求体。只列出允许修改的字段，其余字段（id、素材表、修订号）由服务端维护。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from shotwright.core.models import (
    MAX_SUBJECT_IMAGES,
    BgmSettings,
    CameraMove,
    Canvas,
    DeliveryPlatform,
    FillMode,
    FitMode,
    Look,
    Overlay,
    ProjectOrigin,
    Pronunciation,
    ReferenceAsset,
    ReviewMark,
    SfxSettings,
    ShotRole,
    SpeechMode,
    SubtitleStyle,
    TitleSettings,
    TransitionSettings,
    VideoType,
    VisualMode,
    VoiceSettings,
    check_subject,
)


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateProject(_Body):
    subject: str = ""
    """视频诉求：想要什么内容。上限 4096 字节。"""
    idea: str = Field("", max_length=4000)
    """用户最初随手写的想法，留作创作记录。"""
    script: str = Field("", max_length=20000)
    title: str = Field("", max_length=120)
    mode: Literal["llm", "split", "empty"] = "split"
    video_type: VideoType | None = None
    """视频类型（商品广告、品牌宣传、知识科普、口播、原片改造），写分镜时据此安排结构。"""
    """llm：让大模型写文案并拆镜头；split：把 script 按句拆成镜头；empty：空项目。"""
    shots: int | None = Field(None, ge=1, le=60)
    """期望的镜头数；为空时由大模型按目标时长和诉求内容自行决定。"""
    duration: float | None = Field(None, gt=0, le=1800)
    """目标总时长（秒）；为空时由大模型按诉求内容估算。"""
    language: str = Field("zh-CN", max_length=40)
    """视频内容的语言代码（见 /api/v2/languages），也接受"简体中文"这类旧写法。"""
    canvas: Canvas | None = None
    voice: VoiceSettings | None = None
    origin: ProjectOrigin = "create"
    """cut：剪辑页导入已有视频建的项目，在「剪辑」的任务列表里显示。"""

    @field_validator("subject")
    @classmethod
    def _subject_within_limit(cls, value: str) -> str:
        return check_subject(value)


class UpdateProject(_Body):
    title: str | None = Field(None, max_length=120)
    idea: str | None = Field(None, max_length=4000)
    """创作记录：原始想法。"""
    script: list[str] | None = Field(None, max_length=60)
    """创作记录：分镜脚本，每段一个镜头；整体替换，不改现有镜头。"""

    @field_validator("idea")
    @classmethod
    def _clean_idea(cls, value: str | None) -> str | None:
        return None if value is None else value.strip()

    @field_validator("script")
    @classmethod
    def _clean_script(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else [line.strip()[:500] for line in value if line.strip()]

    language: str | None = Field(None, max_length=40)
    """切换视频语言：同时换成该语言的默认配音声音和字幕字体（文案不变）。"""
    subject: str | None = None
    """视频诉求；上限 4096 字节。"""
    video_type: VideoType | None = None
    look: Look | None = None
    """全片设定；整体替换。"""
    titles: TitleSettings | None = None
    """标题：常驻大标题、片头标题卡、镜头小标题样式；整体替换。"""
    chain_frames: bool | None = None
    budget: float | None = Field(None, ge=0.0, le=1_000_000)
    """项目费用上限（元）；显式传 null 表示不限，不传则不改。"""
    """首尾帧衔接开关。"""
    target_seconds: float | None = Field(None, gt=0, le=1800)
    """目标总时长（秒）。"""
    canvas: Canvas | None = None
    voice: VoiceSettings | None = None
    pronunciations: list[Pronunciation] | None = Field(None, max_length=200)
    """读音纠正；整体替换。"""
    subtitle: SubtitleStyle | None = None
    overlays: list[Overlay] | None = None
    """叠加文字与图形；整体替换。"""
    transition: TransitionSettings | None = None
    ai_badge: bool | None = None
    """画面上是否显示「AI 生成」角标。"""
    bgm: BgmSettings | None = None
    delivery: DeliveryPlatform | None = None
    """交付平台：决定编码参数和字幕、叠加文字的安全区。"""
    sfx: SfxSettings | None = None
    """音效层：转场音效和环境声。"""
    loudness: float | None = Field(None, ge=-30.0, le=-5.0)
    """导出响度（LUFS）；显式传 null 表示不做响度处理，不传则不改。"""
    references: list[ReferenceAsset] | None = None
    """项目级参考素材库；整体替换。"""

    @field_validator("subject")
    @classmethod
    def _subject_within_limit(cls, value: str | None) -> str | None:
        return None if value is None else check_subject(value)


class VisualPatch(_Body):
    mode: VisualMode | None = None
    terms: list[str] | None = Field(None, max_length=10)
    prompt: str | None = Field(None, max_length=2000)
    image_prompt: str | None = Field(None, max_length=2000)
    camera: CameraMove | None = None
    link: str | None = Field(None, max_length=400)
    provider: str | None = None
    selected: str | None = None
    sequence: list[str] | None = Field(None, max_length=10)
    """多选：在选中的素材之后依次播放的其他素材（按顺序）；传空列表取消多选。"""
    first_frame: str | None = None
    refs: list[str] | None = Field(None, max_length=MAX_SUBJECT_IMAGES)
    refs_manual: bool | None = None
    """这个镜头用哪些主体参考图；传空列表恢复默认（各主体的主图）。"""
    clear_first_frame: bool = False
    """为真时取消首帧，改为纯文字生成视频。"""
    color: str | None = None
    fit: FitMode | None = None
    focus_x: float | None = Field(None, ge=0.0, le=1.0)
    focus_y: float | None = Field(None, ge=0.0, le=1.0)
    trim_start: float | None = Field(None, ge=0.0, le=36000)
    trim_end: float | None = Field(None, gt=0.0, le=36000)
    clear_trim_end: bool = False
    """为真时出点回到素材结尾。"""
    skips: list[tuple[float, float]] | None = Field(None, max_length=300)
    """入出点之间要剪掉的片段（素材里的秒数）；传空列表恢复为不剪。"""
    prompt_override: str | None = Field(None, max_length=8000)
    """手动改过的完整提示词；传空字符串恢复为按全片设定自动拼接。"""
    fill: FillMode | None = None
    source_volume: float | None = Field(None, ge=0.0, le=2.0)
    locked: bool | None = None
    review: ReviewMark | None = None
    """审片结论：ok 通过、redo 重做、空字符串清除。"""
    review_note: str | None = Field(None, max_length=300)
    budget: float | None = Field(None, ge=-1.0, le=1_000)
    """这个镜头最多花多少（元）；传 -1 表示清除，跟随项目上限。"""
    max_takes: int | None = Field(None, ge=0, le=50)
    """这个镜头最多生成几版；传 0 表示不限。"""


class UpdateShot(_Body):
    text: str | None = Field(None, max_length=2000)
    duration: float | None = Field(None, gt=0, le=120)
    clear_duration: bool = False
    visual: VisualPatch | None = None
    title: str | None = Field(None, max_length=60)
    """镜头小标题；传空字符串清除。"""
    role: ShotRole | None = None
    voice: VoiceSettings | None = None
    clear_voice: bool = False
    speech: SpeechMode | None = None
    """original：保留原片人声、文案只做字幕；tts：用文案配音。"""


class AddShot(_Body):
    text: str = Field("", max_length=2000)
    after: str | None = None
    """插在哪个镜头之后；为空时追加到末尾。"""


class SplitShot(_Body):
    at: float = Field(..., gt=0, le=36000)
    """拆分点：从镜头片段开头算起的秒数。"""


class Precheck(_Body):
    prompt: str | None = Field(None, max_length=4000)
    """还没保存的画面描述；为空时检查镜头里已保存的。"""


class ReorderShots(_Body):
    order: list[str]


class ChargeConsent(_Body):
    confirm_charge: bool = False
    """用户已确认这次操作可以调用收费服务（AI 视频、AI 图片）。"""
    quality: Literal["draft", "final"] = "final"
    """draft：快速低质量预览；final：正常成片。"""


class RenderRequest(ChargeConsent):
    sample: bool = False
    """整片样片：先用免费方式把整片跑一遍（草稿档、AI 镜头改用素材检索或纯色），
    确认节奏和文案后再正式出片。为真时忽略 ``confirm_charge``，不会花钱。"""


class CandidatesRequest(ChargeConsent):
    edit_selected: bool = False
    """改画面：把当前选中的视频交给支持视频转视频的 AI 服务按提示词改写。"""
    count: int = Field(1, ge=1, le=3)
    """AI 视频一次生成几条，同一批供挑选；费用按条数成倍增加。"""
    keyframes: int = Field(0, ge=0, le=3)
    """AI 视频镜头先出几张关键帧图片（0 表示直接生成视频）。"""
    quality: Literal["draft", "final"] = "final"
    """草稿档用较低分辨率生成 AI 视频。"""


class GenerateAll(ChargeConsent):
    only_redo: bool = False
    """只重新生成审片时标记重做的镜头。"""


class AmbienceSearch(_Body):
    query: str = Field("", max_length=200)
    """英文检索词，例如 rain ambience；为空时按第一个镜头的检索词自动生成。"""


class PreviewVoice(_Body):
    text: str = Field(min_length=1, max_length=500)


class SuggestTitles(_Body):
    shot_titles: bool = True
    """同时为还没有小标题的镜头写小标题（已有的不覆盖）。"""
    apply_headline: bool = False
    """直接把第一条候选设为常驻大标题并打开。"""


class DuplicateProject(_Body):
    title: str = Field("", max_length=120)
    """新项目的标题；为空时用「原标题（副本）」。"""


class RewriteShot(_Body):
    instruction: str = Field(..., min_length=1, max_length=500)
    """一句改写要求，例如「改成俯拍特写，突出按键」。"""


class ExpandRequest(_Body):
    only_short: bool = True
    """只补全画面描述太短或缺少衔接的镜头；为假时重写所有非纯色镜头。"""


class CreateVersion(_Body):
    language: str = Field(..., max_length=40)
    """要生成的语言版本，例如 en-US。"""


class BgmSearch(_Body):
    query: str = Field("", max_length=200)
    """检索词；留空时由大模型从视频诉求和镜头提示词提炼。"""


class ImportFootage(_Body):
    threshold: float = Field(0.35, ge=0.05, le=1.0)
    """画面变化阈值：越小切得越碎。"""
    max_shots: int = Field(30, ge=1, le=60)
    replace_shots: bool = False
    """为真时替换现有镜头，否则追加到末尾。"""


class BgmDownload(_Body):
    provider: str
    """候选所属的 Provider id，例如 "archive"。"""
    remote_id: str = Field(..., max_length=400)
    """候选的远端唯一标识，来自搜索结果的 remote_id。"""
    url: str = Field(..., max_length=2000)
    """下载地址，来自搜索结果的 url。"""
    preview_url: str = Field("", max_length=2000)
    """试听地址；界面会把整条候选原样发回来，这里接受但不用。"""
    title: str = Field("", max_length=200)
    author: str = Field("", max_length=200)
    duration: float = Field(0.0, ge=0)
    meta: dict[str, str] = Field(default_factory=dict)


class MaterialNote(_Body):
    """新建视频时上传的一份素材：类型、用途、文件名、说明；已上传到项目时带上素材 id。"""

    kind: Literal["image", "video", "audio"]
    role: Literal["product", "person", "logo", "style", "footage", "bgm"]
    name: str = Field("", max_length=200)
    note: str = Field("", max_length=300)
    asset_id: str | None = None
    analysis: str = Field("", max_length=800)
    """看图模型对素材内容的说明，用户可修改；随素材说明交给诉求、脚本和分镜。"""


class NormalizeBrief(_Body):
    current_brief: str | None = Field(None, max_length=4096)
    idea: str = Field(min_length=1, max_length=4000)
    """用户随手写的想法。"""
    template: str = Field("", max_length=6000)
    """所选视频类型的诉求模板（界面语言版本）。"""
    video_type: VideoType | None = None
    language: str = Field("zh-CN", max_length=40)
    aspect: str | None = Field(None, max_length=8)
    duration: float | None = Field(None, gt=0, le=1800)
    materials: list[MaterialNote] = Field(default_factory=list, max_length=30)


class DecideSettings(_Body):
    """一句话想法 → 建议的视频类型、时长和比例。用户已经选好的项原样沿用。"""

    idea: str = Field(min_length=1, max_length=4000)
    language: str = Field("zh-CN", max_length=40)
    video_type: VideoType | None = None
    aspect: str | None = Field(None, max_length=8)
    duration: float | None = Field(None, gt=0, le=1800)


class ScriptRequest(_Body):
    brief: str = Field(min_length=1, max_length=8000)
    video_type: VideoType | None = None
    language: str = Field("zh-CN", max_length=40)
    aspect: str | None = Field(None, max_length=8)
    duration: float | None = Field(None, gt=0, le=1800)
    materials: list[MaterialNote] = Field(default_factory=list, max_length=30)


class StoryboardRequest(_Body):
    """给已建好的（空）项目写分镜：诉求 + 可选的定稿脚本 + 已上传的素材。"""

    subject: str = ""
    """视频诉求；自己写好了脚本时可以留空。"""
    idea: str = Field("", max_length=4000)
    """用户最初随手写的想法，留作创作记录。"""
    script: list[str] | None = Field(None, max_length=60)
    """用户确认过的脚本，每段一个镜头；为空时由大模型写文案。"""
    duration: float | None = Field(None, gt=0, le=1800)
    materials: list[MaterialNote] = Field(default_factory=list, max_length=30)

    @field_validator("subject")
    @classmethod
    def _subject_within_limit(cls, value: str) -> str:
        return check_subject(value) if value else value

    @model_validator(mode="after")
    def _needs_subject_or_script(self) -> StoryboardRequest:
        if not self.subject.strip() and not any(line.strip() for line in self.script or []):
            raise ValueError("请填写视频诉求或脚本")
        return self


class ApplyMaterials(_Body):
    materials: list[MaterialNote] = Field(default_factory=list, max_length=30)


class ProviderValues(_Body):
    """设置页保存一个服务的配置：字符串设置；空字符串删除这一项；不传的项不改。"""

    values: dict[str, str] = Field(default_factory=dict)


class DefaultProvider(_Body):
    kind: str = Field(..., max_length=20)
    provider: str = Field(..., max_length=40)


class AppSettings(_Body):
    proxy: str | None = Field(None, max_length=300)
    """访问外网用的代理，例如 http://127.0.0.1:7890；空字符串清除，不传则保持原设置。"""
    vision_provider: str | None = Field(None, max_length=40)
    """图片/视频分析专用 Provider；空字符串跟随默认文字模型，不传则保持原设置。"""
    local_only_analysis: bool | None = None
    """只允许本机/内网 Provider 分析图片/视频；不传则保持原设置。"""
    whole_short_video: bool | None = None
    material_analysis_transcribe: bool | None = None
    """分析视频时是否同时做口播转写；不传则保持原设置。"""


class TranscribeRequest(_Body):
    """识别原片里的人声。``provider`` 为空时用默认的语音识别服务，``language`` 为空时用项目语言。"""

    provider: str | None = Field(None, max_length=40)
    language: str | None = Field(None, max_length=20)


class CutRequest(_Body):
    """按文字剪辑：删掉的词、是否压缩长停顿，生成原声镜头（替换现有镜头）。"""

    asset_id: str = Field(..., max_length=40)
    removed: list[int] = Field(default_factory=list, max_length=50000)
    max_pause: float | None = Field(None, ge=0.3, le=10.0)
    """超过这么长的停顿压缩掉；为空时保留所有没说话的画面。"""
    split_scenes: bool = True
    texts: dict[str, str] = Field(default_factory=dict, max_length=5000)
    """改过错字的词：下标 → 新文字。"""


class CutDraft(_Body):
    """剪辑页的进度：删掉的词、改过的字、停顿和分镜设置。"""

    removed: list[int] = Field(default_factory=list, max_length=50000)
    texts: dict[str, str] = Field(default_factory=dict, max_length=5000)
    pauses: bool = False
    max_pause: float | None = Field(None, ge=0.3, le=10.0)
    scenes: bool = True

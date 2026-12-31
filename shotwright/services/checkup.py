"""渲染前体检：渲染之前把容易出问题的地方列出来，用户决定要不要先改。

只读项目、不改任何东西，也不调用外部服务。检查项：
缺画面、AI 镜头没有画面描述、素材明显比配音短（会大段定格或循环）、素材分辨率
不足、叠加文字与字幕或彼此重叠、按当前设置渲染会超出费用上限、AI 镜头多但没有
全片设定、还没生成的 AI 镜头画面描述里有容易翻车的内容或配音超过模型单次上限（见 precheck）。
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from shotwright.config import Settings
from shotwright.core import languages, platforms, speech
from shotwright.core.models import MIN_SLOW_SPEED, Project
from shotwright.pipeline.shots import shot_assets, usable_length
from shotwright.services.durations import estimated_shot_seconds

LOW_RESOLUTION = 0.6
"""素材短边不到画布短边的这个比例时，放大后会明显发虚。"""
SHORT_FOOTAGE = 1.0
"""慢放到最慢之后仍差这么多秒以上，才算「素材明显比配音短」。"""

REMEDIABLE = frozenset(
    {
        "no_prompt",
        "no_visual",
        "low_resolution",
        "short_footage",
        "overlay_subtitle",
        "overlay_overlap",
        "platform_aspect",
        "no_look",
        "subject_in_stock",
        "subject_no_image",
        "over_budget",
    }
)
"""会报出来的问题 code。每一条都要在 ``services/remedy.py`` 里有对应的补救建议。"""


@dataclass
class CheckIssue:
    code: str
    message: str
    shot: int | None = None
    """镜头序号（从 1 开始）；整片问题为空。"""
    params: dict | None = None
    """界面按 code 和这些参数显示本地化的文字（message 是中文版，供命令行使用）。"""
    level: str = "warn"


# 只判断明显不属于目标语言的文字系统。共用字母的语言无法据此区分。
_SCRIPTS = {
    "han": r"[㐀-䶿一-鿿豈-﫿]",
    "kana": r"[ぁ-ゖァ-ヺ]",
    "ko": r"[가-힣ㄱ-ㆎ]",
    "ru": r"[А-Яа-яЁё]",
    "th": r"[ก-ฮ]",
    "latin": r"[A-Za-zÀ-ÖØ-öø-ÿĀ-ɏḀ-ỿ]",
}


def _screen_language(project: Project) -> list[CheckIssue]:
    target = languages.normalize(project.language).split("-")[0]
    allowed = {"zh": {"han"}, "ja": {"han", "kana"}, "ko": {"ko", "han"}, "ru": {"ru"}, "th": {"th"}}.get(
        target, {"latin"}
    )
    issues = []

    def check(field: str, text: str, n: int | None = None) -> None:
        text = text.strip()
        if not text:
            return
        for script, pattern in _SCRIPTS.items():
            match = re.search(pattern, text)
            if script in allowed or not match:
                continue
            # 混排品牌名、SKU 和单位常见，只在整段都是拉丁文字时提示。
            if script == "latin" and (
                any(re.search(_SCRIPTS[key], text) for key in allowed)
                or len(re.findall(pattern, text)) < 4
                or text.isupper()
                or any(c.isdigit() for c in text)
            ):
                continue
            start = max(0, match.start() - 12)
            excerpt = (
                ("…" if start else "") + text[start : start + 48] + ("…" if len(text) > start + 48 else "")
            )
            location = f"镜头 {n} " if n else ""
            params = {"field": field, "text": excerpt, "language": project.language, "n": n or 0}
            issues.append(
                CheckIssue(
                    "screen_language",
                    f"{location}{field}可能与目标语言 {project.language} 不符：{excerpt}",
                    n,
                    params,
                )
            )
            break

    titles = project.titles
    if titles.headline.enabled:
        check("大标题", titles.headline.text)
    if titles.intro.enabled:
        check("片头标题", titles.intro.text or titles.headline.text or project.title)
        check("片头副标题", titles.intro.subtitle)
    for i, overlay in enumerate(project.overlays, 1):
        if overlay.enabled:
            check(f"叠加文字 {i}", overlay.text)
    for i, shot in enumerate(project.shots, 1):
        check("小标题", shot.title, i)
        if project.subtitle.enabled:
            check("字幕", speech.plain(shot.text), i)
    return issues


def check_project(project: Project, settings: Settings, *, quality: str = "final") -> list[CheckIssue]:
    issues: list[CheckIssue] = _screen_language(project)
    short_side = min(project.canvas.width, project.canvas.height)
    ai_shots = 0
    for index, shot in enumerate(project.shots, start=1):
        visual = shot.visual
        if visual.mode in ("ai", "image"):
            ai_shots += 1
            if not (visual.prompt.strip() or visual.image_prompt.strip()):
                issues.append(
                    CheckIssue("no_prompt", f"镜头 {index} 是 AI 画面，但没有画面描述", index, {"n": index})
                )
        if visual.mode == "color":
            continue
        asset = project.assets.get(visual.selected or "")
        if asset is None or asset.kind not in ("video", "image"):
            issues.append(
                CheckIssue(
                    "no_visual",
                    f"镜头 {index} 还没有画面，渲染时会自动检索素材，拿不到就用纯色",
                    index,
                    {"n": index},
                )
            )
            if visual.mode in ("ai", "image"):
                issues.extend(_risk_issues(project, shot, settings, index))
            continue
        chosen = shot_assets(project, shot)
        low = next(
            (
                a
                for a in chosen
                if a.width and a.height and min(a.width, a.height) < short_side * LOW_RESOLUTION
            ),
            None,
        )
        if low is not None:
            issues.append(
                CheckIssue(
                    "low_resolution",
                    f"镜头 {index} 的素材只有 {low.width}×{low.height}，放大到画布后会发虚",
                    index,
                    {"n": index, "size": f"{low.width}×{low.height}"},
                )
            )
        if all(a.kind == "video" and a.duration for a in chosen):
            # 多选时几段素材依次播放，可用长度相加。
            length = sum(usable_length(visual, a, i == 0) for i, a in enumerate(chosen))
            needed = estimated_shot_seconds(project, shot)
            gap = needed - length / (MIN_SLOW_SPEED if visual.fill == "slow_hold" else 1.0)
            if gap > SHORT_FOOTAGE:
                how = {"slow_hold": "慢放后定格", "hold": "定格", "loop": "循环"}[visual.fill]
                issues.append(
                    CheckIssue(
                        "short_footage",
                        f"镜头 {index} 的素材约 {length:.1f} 秒，配音约 {needed:.1f} 秒，会{how}补足约 {gap:.1f} 秒",
                        index,
                        {
                            "n": index,
                            "footage": round(length, 1),
                            "voice": round(needed, 1),
                            "gap": round(gap, 1),
                        },
                    )
                )
    issues += _overlay_issues(project)
    spec = platforms.platform(project.delivery)
    if project.canvas.aspect not in spec.aspects:
        issues.append(
            CheckIssue(
                "platform_aspect",
                f"交付平台「{spec.name}」推荐 {' / '.join(spec.aspects)}，当前画面比例是 {project.canvas.aspect}",
                None,
                {"platform": spec.name, "aspects": " / ".join(spec.aspects), "aspect": project.canvas.aspect},
            )
        )
    if ai_shots >= 2 and project.look.is_empty():
        issues.append(
            CheckIssue("no_look", "有多个 AI 镜头但没有全片设定，人物和产品在各镜头可能不一致", None, {})
        )
    issues += _consistency_issues(project)
    if project.budget is not None:
        from shotwright.services import cost

        estimate = cost.estimate_render_cost(project, settings, quality).total
        if estimate > 0 and project.cost_credits + estimate > project.budget:
            issues.append(
                CheckIssue(
                    "over_budget",
                    f"按当前设置生成缺少的 AI 画面约需 {estimate:.2f} 元，会超出费用上限 {project.budget:.2f} 元"
                    f"（已花 {project.cost_credits:.2f} 元）",
                    None,
                    {
                        "estimate": f"{estimate:.2f}",
                        "budget": f"{project.budget:.2f}",
                        "spent": f"{project.cost_credits:.2f}",
                    },
                )
            )
    return issues


def _consistency_issues(project: Project) -> list[CheckIssue]:
    """同一个人物、产品在各镜头是否能保持一致。

    - 出现在 AI 镜头里、却没有参考图的主体：只靠文字描述，各镜头生成的样子会不一样；
    - 画面里有人物、产品、物品，却用素材库画面的镜头：素材里是别的人、别的东西。
    """
    from shotwright.services import prompting

    issues: list[CheckIssue] = []
    subjects = [s for s in project.look.subjects if s.kind != "place"]
    if not subjects:
        return issues
    used_by_ai: set[str] = set()
    for index, shot in enumerate(project.shots, start=1):
        visual = shot.visual
        codes = prompting.used_codes(
            project, visual.image_prompt or visual.prompt if visual.mode == "image" else visual.prompt
        )
        codes = [code for code in codes if any(s.code == code for s in subjects)]
        if visual.mode in ("ai", "image"):
            used_by_ai.update(codes or [s.code for s in subjects])
        elif visual.mode == "stock" and codes:
            names = "、".join(codes)
            issues.append(
                CheckIssue(
                    "subject_in_stock",
                    f"镜头 {index} 的画面里有 {names}，但用的是素材库画面，里面是别的人或东西，和其他镜头对不上；建议改用 AI 视频",
                    index,
                    {"n": index, "codes": names},
                )
            )
    for subject in subjects:
        if subject.code in used_by_ai and not subject.images:
            name = subject.name or subject.code
            issues.append(
                CheckIssue(
                    "subject_no_image",
                    f"主体 {subject.code}（{name}）没有参考图，各镜头生成的样子可能不一样；"
                    "请在全片设定里上传照片或生成定妆图",
                    None,
                    {"code": subject.code, "name": name},
                )
            )
    return issues


def _overlay_issues(project: Project) -> list[CheckIssue]:
    """叠加文字和字幕在同一位置、时间重叠，或叠加文字彼此重叠。"""
    issues: list[CheckIssue] = []
    total = sum(estimated_shot_seconds(project, shot) for shot in project.shots)
    overlays = [o for o in project.overlays if o.enabled and o.text.strip()]

    def span(item) -> tuple[float, float]:
        end = item.start + item.duration if item.duration else total
        return item.start, end

    def overlap(a: tuple[float, float], b: tuple[float, float]) -> bool:
        return a[0] < b[1] - 0.05 and b[0] < a[1] - 0.05

    if project.subtitle.enabled:
        for item in overlays:
            if item.position == project.subtitle.position:
                issues.append(
                    CheckIssue(
                        "overlay_subtitle",
                        f"叠加文字「{item.text[:12]}」和字幕都在画面{_POSITIONS[item.position]}，可能互相遮挡",
                        None,
                        {"text": item.text[:12], "position": item.position},
                    )
                )
    for i, first in enumerate(overlays):
        for second in overlays[i + 1 :]:
            if first.position == second.position and overlap(span(first), span(second)):
                issues.append(
                    CheckIssue(
                        "overlay_overlap",
                        f"叠加文字「{first.text[:12]}」和「{second.text[:12]}」同时出现在画面{_POSITIONS[first.position]}",
                        None,
                        {"a": first.text[:12], "b": second.text[:12], "position": first.position},
                    )
                )
    return issues


_POSITIONS = {"top": "顶部", "middle": "中间", "bottom": "底部"}


def _risk_issues(project: Project, shot, settings: Settings, index: int) -> list[CheckIssue]:
    """还没生成画面的 AI 镜头：画面描述里的高风险内容、配音超过模型单次上限（生成前检查）。"""
    from shotwright.services import precheck, visuals

    longest = visuals.shot_max_duration(settings, shot) if shot.visual.mode == "ai" else None
    return [
        CheckIssue(
            f"risk_{risk.code}",
            f"镜头 {index}：{risk.message}。建议：{risk.advice}",
            index,
            {"n": index, **risk.params},
            level="info",
        )
        for risk in precheck.shot_risks(project, shot, longest=longest)
    ]


def to_dicts(issues: list[CheckIssue]) -> list[dict]:
    return [asdict(issue) for issue in issues]

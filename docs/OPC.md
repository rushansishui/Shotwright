# 商品广告母版与变体接口

## 技术方案与任务

1. 以已审核商品项目为母版。批量复制画面、设置和可复用缓存，按稳定镜头及叠加文字 ID 更新文案。语言变体支持调用方提供审定译文，避免自动翻译价格和营销声明。
2. REST 与 CLI 共享严格输入模型及服务。创建项目这一阶段保持独立，渲染、下载、费用回执和镜头修订继续调用现有接口。
3. 增加 API、CLI、验证边界和多语种 FFmpeg 回归测试，提供可复现案例和 n8n 调用说明。
4. 授权 SKU 实拍、真实配音与真实视觉 Provider 验收需要用户提供授权资产和可用服务。仓库样片使用程序自绘素材。

## API 与 CLI

`POST /api/v2/projects/{id}/ad-variants` 从含镜头的商品广告母版创建 1–20 个项目，返回 HTTP 201 和 `{"variants":[{"id":"...","title":"...","language":"en-US","budget":0}]}`。CLI `shotwright ad-variants <母版ID> <UTF-8 JSON 路径>` 使用相同请求与响应格式。下面是同语种钩子测试的最小示例，镜头 ID 从母版读取。

```json
{
  "variants": [
    {"title": "通勤版", "shots": {"真实镜头ID": {"text": "通勤路上，来一瓶顺滑冷萃。"}}, "budget": 0},
    {"title": "口味版", "shots": {"真实镜头ID": {"text": "低温慢萃，顺滑好入口。"}}, "budget": 0}
  ]
}
```

- 每项必填 `title`。可选 `language` 使用系统语言代码，如 `zh-CN`、`en-US`。跨语言必须为已有镜头文案和镜头小标题、原声镜头、启用的文字叠加层及启用的独立片头/常驻标题提供对应文本。若须删除原文，可显式传空串。图案、Logo 和素材中已经烘焙的文字随母版保留。
- 可选字段 `shots` 以镜头 ID 映射到 `{text?, title?}`，`overlays` 以叠加 ID 映射到字符串。标题字段为 `headline`、`intro_title`、`intro_subtitle`。覆盖原声镜头文案会切换为 TTS、静音原素材人声。同一视频的历史创作脚本和素材上的文字保持原样。
- 可选 `voice` 提供现有 `VoiceSettings` 结构，例如 `{"provider":"silent"}`。指定它会用统一配置配音；否则已有镜头声音配置随项目继承，Edge 声音按语言切换。其他 TTS 的声音应按目标语言显式配置。
- `budget` 用元计，省略时采用母版规则，传 `null` 清除上限。变体从零开始累计视觉生成费用，已选画面继续可用。通过 `GET /api/v2/projects/{id}/cost-estimate` 查询估算，通过 `GET /api/v2/projects/{id}/spend` 查询费用回执。
- 批次输入先整体校验。未知 ID、不支持的语言或缺少本地化字段返回 422。每次成功提交会创建新项目，创建超时时先查项目列表，避免重复提交。渲染使用单独的 `POST /api/v2/projects/{id}/renders`，同一个项目和请求可用稳定的 `Idempotency-Key` 查询或重试提交。
- 默认复用母版的画面、参考素材和可命中的渲染缓存。创建变体本身不提交 Provider 任务。每条变体独立编辑和渲染。项目预算覆盖现有视觉生成估算范围，费用以供应商实际账单为准。变体创建没有跨请求幂等和进程崩溃后的批次恢复；批量预算也尚未统一。
- 可复现案例见 [演示与授权素材流程](../examples/opc/README.md)，n8n 节点配置见 [自动化示例](../examples/n8n/README.md)。

## 模块、接口与验证范围

路径均相对于 `/api/v2`。完整请求模型由 FastAPI `/docs` 和 `/openapi.json` 提供。

| 模块 | 关键依赖及接口 | 基线验证 |
| --- | --- | --- |
| 商品项目与分镜 | `routes/projects.py` 编排 brief、storyboard、localize、archive、readiness。项目新建、素材确认、复制、语言版本、归档及费用估算。 | `test_brief_flow.py`、`test_languages.py`、`test_archive.py`、`test_duplicate.py` |
| 镜头与画面 | `routes/shots.py` 管镜头文案、顺序和候选；`routes/generation.py` 经 visuals 和 Provider 生成候选；`/generate-all` 选择缺画面或待重做项。 | `test_readiness.py`、`test_subject_images.py`、`test_batch.py`、`test_quality.py`、`test_video_providers.py` |
| 素材与品牌 | `routes/assets.py` 处理上传、导入和音频资源；`routes/library.py` 管理 `/library/brands` 与 `/library/subjects`。持久化由 ProjectStore 和项目级资产目录提供。 | `test_library.py`、`test_v04.py`、`test_editing.py` |
| 渲染、费用与交付 | `routes/renders.py` 将 `/projects/{id}/renders` 交给 JobManager；Renderer 编排语音、镜头和合成。费用由 cost、spend 和镜头候选记录提供。 | `test_render.py`、`test_jobs_ffmpeg.py`、`test_limits.py`、`test_spend_remedy.py`、`test_publish.py` |
| 部署与使用 | `routes/system.py`、`routes/settings.py` 提供运行环境、Provider 和配置；Web 构建后由服务托管，容器以工作目录保存项目与日志。 | `test_settings_api.py`、`test_logs.py`、`test_serve_port.py`、`web/e2e/main.spec.ts` |

## 已知问题与验收边界

- 当前工作流的口播时长会影响镜头与字幕时序，叠加文字仍沿用母版时间轴。目标市场版本应复核 CTA、售价和字幕安全区。
- 批量变体以审核后的母版为输入。画面指标和真实商品一致性需要实拍参考、真实视觉 Provider 和人工确认。仓库演示没有商家授权实拍，使用虚构商品插画，实际运行验证了 Edge 中英文配音。
- n8n 批量工作流提供提交和任务 ID，完整轮询需按编排文档接入。此轮对批量流程完成 JSON、节点连线和 JavaScript 检查，并用 HTTP 演示验证相同的接口调用，未在 n8n 容器中联跑。
- 项目级预算沿用视觉估算规则。跨项目预算、账单对账、任务恢复和企业权限的支持范围以对应接口说明为准。

## 本次验收记录

- 基线 pytest 512 通过，1 跳过；修改后 515 通过，1 跳过（非 Windows 专用检查）。新增用例覆盖批次校验、CLI、双语实渲染、缓存复用和复制失败回滚。Web 构建通过，Playwright Chromium 14 通过。Ruff 与仓库分层检查通过。
- HTTP 演示创建两条 1080×1920 H.264/AAC 广告。中文 20.38 秒、英文 15.42 秒，两条均有实际 Edge 配音、SRT 和 0 元视觉生成费用回执。片尾抽帧确认了售价、CTA 和字幕。
- 使用同一批次文件实际调用 CLI 生成两条新项目。对其中一条已渲染变体，仅修改首镜后重渲染，配音及画面阶段均复用了其余 4 个镜头。
- 本地三镜头基准通过，修改首镜后只重渲 1 个镜头，单次测得整片冷启动 3.97 秒、局部修改重渲 2.99 秒。

# Shotwright 系统架构

适用版本 **v1.0.2** · 代码基线 [45b6fa6](https://github.com/rushansishui/Shotwright/tree/45b6fa6) · SQLite 结构版本 **0004**

[运行架构](#运行架构) · [工作区与存储](#工作区与存储) · [任务恢复](#渲染任务生命周期) · [部署与运维](#部署与运维) · [代码目录](#目录) · [接口](#api)

Shotwright 以**镜头（Shot）**为基本单位：一个视频是一个项目（Project），项目由有序的镜头组成，每个镜头引用素材（Asset）。渲染按镜头增量进行，修改镜头后可复用指纹未变的中间结果。字幕、转场、混音等全局处理仍可能需要重新执行。

## 系统概览

| 入口或组件 | 职责 | 代码入口 |
| --- | --- | --- |
| Web 与桌面 | 创建项目、按文字剪辑、编辑分镜、审片和导出。Windows 桌面窗口承载同一套 Web 界面 | [React 应用](../web/src/App.tsx)、[桌面入口](../shotwright/desktop.py) |
| FastAPI 与 CLI | 接收项目操作和渲染请求，调用服务层和渲染引擎 | [FastAPI 应用](../shotwright/api/app.py)、[CLI](../shotwright/cli.py) |
| 本地项目存储 | 原子写入项目 JSON，按内容哈希登记素材，维护项目和渲染缓存路径 | [ProjectStore](../shotwright/core/store.py) |
| 外部服务 | 按配置提供大模型、图像与视频生成、语音和素材检索，部分能力可用本地 Provider | [Provider 注册表](../shotwright/providers/registry.py) |
| 本地媒体引擎 | 处理选段、配音、字幕、混音、拼接和编码 | [渲染调度](../shotwright/pipeline/render.py)、[FFmpeg 封装](../shotwright/media/ffmpeg.py) |

从想法或脚本创建项目时，分镜服务把文案、画面描述和主体设定写入项目。从原片开始时，剪辑服务根据文稿编辑或画面切点创建原声镜头，通过入出点引用原文件。两个入口共用分镜编辑、素材选择、审片和渲染流程。

项目、素材和成片存放在本地。启用云端 Provider 时，调用所需的文案、参考图或音频按服务能力发送给对应 Provider。部署和配置入口见 [README](../README.md)。

## 运行架构

Shotwright 采用本地优先的模块化单体架构。浏览器和 Windows 桌面窗口共用 React 18、TypeScript 和 Vite 构建的界面。FastAPI 在本机提供静态资源和 REST API，后台线程负责渲染调度、目录同步与备份。CLI 复用 Python 业务模块，可直接执行离线维护。图中的箭头表示调用或数据访问关系。

```mermaid
flowchart TB
    Web["浏览器 / Windows WebView2"] --> UI["React 工作界面"]
    UI --> API["Uvicorn + FastAPI /api/v2"]
    Auto["n8n / 自动化客户端"] --> API
    API --> Services["项目、分镜、剪辑、广告变体"]
    CLI["CLI"] --> Services
    API --> Queue["渲染任务管理"]
    API --> Catalog["目录同步与工作区维护"]
    Queue --> Pipeline["镜头渲染、配音、字幕与合成"]
    Services --> Store["ProjectStore"]
    Services --> Providers["Provider 注册表"]
    Pipeline --> Providers
    Pipeline --> Media["FFmpeg / FFprobe"]
    Pipeline --> Store
    Store --> Files["项目 JSON、素材与成片"]
    Media --> Files
    Catalog --> Files
    Catalog --> SQL[("SQLite")]
    Queue --> SQL
    Services --> Journal["远程请求与费用记录"]
    Journal --> SQL
    Providers --> Local["本地能力"]
    Providers --> Cloud["已配置的外部服务"]
```

[应用入口](../shotwright/api/app.py) 创建 Settings、ProjectStore、Catalog 和任务管理器，通过 [ApiContext](../shotwright/api/context.py) 供路由共用。启动时检查已有任务和远程生成记录。关闭时停止后台服务。SQLite 关闭后，图中的数据库路径不再承担在线业务。

### 工作区入口

| 页面 | 主要操作 | 后端入口 |
| --- | --- | --- |
| 项目管理 | 搜索、标签、收藏、回收站、历史版本 | [management.py](../shotwright/api/routes/management.py) |
| 任务中心 | 查看渲染事件、重试、取回已受理的视频 | [workspace.py](../shotwright/api/routes/workspace.py)、[app.py](../shotwright/api/app.py) |
| 素材中心 | 查找素材引用和缺失文件 | [resources.py](../shotwright/db/resources.py) |
| 费用分析 | 按项目、模型和日期核对估算、确认金额及退款 | [resources.py](../shotwright/db/resources.py) |
| 系统管理 | 查看容量、检查环境、维护索引、归档和备份 | [系统诊断](../shotwright/api/routes/system.py)、[数据库维护](../shotwright/db/maintenance.py) |

前端入口为 [Workspace.tsx](../web/src/components/Workspace.tsx)。系统概览定期读取轻量统计。完整性检查、归档和压缩由用户单独触发。原有「项目管理 → 备份恢复」仍可访问。

## 工作区与存储

**完整项目由项目文件保存。任务、付费请求和账务历史依赖 SQLite。** 重新索引可以恢复项目查询能力，无法从项目文件完整推导出这些历史记录。

| 数据 | 主要存放位置 | 读写责任 |
| --- | --- | --- |
| 分镜、文案、画布、素材选择、修订号 | 每个项目目录的 `project.json` | ProjectStore 在项目锁内校验修订并原子保存 |
| 上传素材、生成结果、缓存和成片 | 项目目录及共享素材库 | 媒体引擎读写文件，SQLite 保存引用与摘要 |
| 目录、偏好、任务、远程请求、费用 | 项目根目录下的 `.shotwright/database/shotwright.db` | [数据库引擎](../shotwright/db/engine.py) 管理只读访问、写事务和维护锁 |
| 服务配置与密钥 | `config.toml` 及环境变量 | [配置模块](../shotwright/config.py) 加载。迁移时另行保护与转移 |

### 数据库运行模式

`SHOTWRIGHT_DATABASE_MODE` 优先于 `config.toml` 的 `[database].mode`。新模板采用 `on`，旧配置缺少该项时默认关闭。

| 模式 | 项目列表 | 任务与管理 |
| --- | --- | --- |
| `off` | 文件读取 | 使用传统任务记录，删除项目不进入工作区回收站 |
| `shadow` | 维护影子索引，列表仍走文件路径 | 用于过渡核验，不启用完整工作区及回收站 |
| `on` | 优先使用 SQLite 分页，异常时保留文件浏览能力 | 持久化队列、任务核对、费用、回收站和备份管理 |

### 结构版本与数据归属

[迁移脚本](../shotwright/db/migrations/versions) 按四个版本建立 17 张核心业务表。这里不计 Alembic 版本表及全文检索辅助结构。

| 迁移 | 数据表 | 关联方式 |
| --- | --- | --- |
| 0001 项目索引 | `workspace_meta`、`projects`、`project_index`、`project_render_summary`、`index_state` | 工作区身份校验后，按项目 ID 关联摘要、成片和同步状态 |
| 0002 任务 | `jobs`、`job_events`、`job_attempts`、`provider_requests`、`renders` | 任务 ID 关联事件及执行尝试。供应商远程编号与本地任务 ID 分开保存 |
| 0003 素材与费用 | `asset_contents`、`asset_files`、`project_assets`、`model_calls`、`cost_records` | 内容哈希关联文件和素材引用。调用记录与费用核对分别维护 |
| 0004 项目管理 | `project_preferences`、`project_search` | 按项目 ID 关联偏好与检索内容 |

### 写入、失效与重建

1. 编辑保存先检查项目修订号。成功写入后标记摘要失效，由 [Catalog](../shotwright/db/catalog.py) 刷新列表和检索数据。文件保存与数据库更新跨越两个存储介质，允许短暂延迟。
2. 启动时可先使用已有索引，后台核对外部变化。首次建库或索引损坏需要全量扫描。达到 100 个非隐藏目录项时，[重建程序](../shotwright/db/index.py) 每批处理最多 64 项，最多四个线程并行读取。
3. 读取失败时保留旧索引。写入使用单个事务，提交前复核项目清单、文件大小和修改时间。发现变化时回滚。该检查不能识别保留大小和时间戳的所有外部修改，重建期间应暂停编辑。

## 部署与运维

| 运行方式 | 入口 | 数据边界 |
| --- | --- | --- |
| 源码或浏览器 | `python -m shotwright serve` | 默认访问 `http://127.0.0.1:8000`，端口冲突时以终端输出为准 |
| Windows 安装版 | [desktop.py](../shotwright/desktop.py) | pywebview 承载同一套页面。升级前退出旧进程并保留工作区 |
| Docker Compose | [docker-compose.yml](../docker-compose.yml) | 默认将宿主机 `./docker-data` 挂载到 `/data`。重建容器时保留整个挂载目录 |

推荐一个应用实例管理一个本地工作区。跨进程锁和租约用于协调本机访问。远程镜像目录仅用于备份。服务默认面向本机使用，对外开放前需单独设计访问控制，主机名校验无法替代用户身份认证。

| 运维操作 | 覆盖范围与限制 |
| --- | --- |
| 环境诊断 | `GET /api/v2/diagnostics` 返回版本、工具是否可找到、磁盘可用空间和数据库可读性。此检查不执行转码或数据库完整性扫描 |
| 健康检查 | `POST /api/v2/workspace/maintenance` 检查 SQLite 完整性、外键及搜索索引。附加 `?rebuild=true` 触发重建 |
| 归档及压缩 | `POST /api/v2/workspace/maintenance/archive` 保存数据库副本。附加 `?compact=true` 时先归档再执行 VACUUM。需暂停编辑并处理活动任务 |
| 完整备份与恢复 | [工作区备份](../shotwright/db/workspace_backup.py) 包含项目、媒体、共享库及数据库。校验 SHA-256 后恢复到独立目录。配置与密钥单独保存 |
| 自动镜像 | 默认关闭。设置 `SHOTWRIGHT_BACKUP_MIRROR` 并启用自动备份后复制到独立目录。本地轮换与镜像成功与否分开处理。镜像未加密，需限制目录访问 |

升级、回退和镜像配置参见 [SQLite 运维说明](SQLITE_DEVELOPMENT_PLAN.md#数据库运维) 和 [v1.0.2 发布说明](RELEASE_1.0.2.md)。

## 分层

```text
┌──────────────────────────────────────────────────────────────┐
│ 入口层     web/（React）   shotwright/api（FastAPI）   shotwright/cli.py │
├──────────────────────────────────────────────────────────────┤
│ 服务层     services/（分镜、画面、剪辑、原片、费用、本地化）  api/jobs.py │
├──────────────────────────────────────────────────────────────┤
│ 渲染引擎   pipeline/（整片调度、镜头、配音、元数据）  media/（FFmpeg、字幕） │
├──────────────────────────────────────────────────────────────┤
│ Provider   providers/{llm,tts,stock,video_gen,image_gen}/ + registry.py │
├──────────────────────────────────────────────────────────────┤
│ 核心       core/models.py  core/store.py  core/fingerprint.py  core/languages.py │
└──────────────────────────────────────────────────────────────┘
```

核心处理模块按下述依赖方向组织。API 入口负责装配服务和运行上下文，数据库模块负责索引与持久化。

这条规则由 `scripts/check_layers.py` 在 CI 里检查（顺序是 `core < providers < media < pipeline < services`）。确实有意的例外写在脚本的 `EXCEPTIONS` 里，每条带理由；新增的向上依赖会让 CI 直接失败。目前登记的例外只有三类：渲染时补素材（`pipeline/render.py` → `services.visuals`）、成片抽帧检查与原声镜头的识别时间（懒加载 `services.inspect` / `services.transcribe`），以及 Provider 直接用 `media/ffmpeg.py` 做音频转码。

## 目录

```text
shotwright/
├── core/
│   ├── models.py        Project / Shot / ShotVisual / Asset 等 Pydantic 模型
│   ├── store.py         项目存储：原子写入、素材按 SHA-256 去重、路径越界校验
│   ├── fingerprint.py   阶段指纹
│   ├── pronounce.py     读音纠正：易读错的词换成同音字（纯文本，渲染引擎直接用）
│   ├── speech.py        配音标注：[停顿]、*强调*（纯文本）
│   ├── sysinfo.py       峰值内存、平台信息（基准报告用）
│   ├── platforms.py     交付平台规格表：推荐比例、安全区、编码参数（唯一一份）
│   └── ids.py
├── providers/
│   ├── base.py          ProviderSpec、ConfigField、各类别的协议（Protocol）
│   ├── registry.py      注册表：显式列出内置模块、惰性导入、按配置实例化
│   ├── llm/openai_compat.py  OpenAI 兼容实现 + 豆包 Seed / DeepSeek / Kimi / 通义千问预设
│   ├── stock/pixabay.py      默认素材库，方向与画布一致的素材优先
│   ├── stock/pexels.py
│   ├── stock/coverr.py       免 Key，横屏为主；下载地址要二次查询
│   ├── tts/edge.py      Edge 在线语音（免费，返回逐词时间戳）
│   ├── tts/silent.py    静音配音（离线预览、测试）
│   ├── tts/http_tts.py  收费配音的公共部分：发请求、校验音频、抹掉密钥
│   ├── tts/azure.py     Azure 官方语音（SSML）
│   ├── tts/siliconflow.py   硅基流动
│   ├── tts/minimax.py   MiniMax（返回 JSON，需二次下载或十六进制解码）
│   ├── tts/elevenlabs.py    ElevenLabs
│   ├── music/archive.py Internet Archive 背景音乐（免 Key，按授权过滤）
│   ├── asr/faster_whisper.py 本地语音识别（faster-whisper，不联网、不收费，原片不出本机）
│   ├── asr/openai_asr.py     云端语音识别：OpenAI 兼容的 /audio/transcriptions（逐词时间戳）
│   ├── paid_task.py     收费异步任务：提交不重试、轮询、下载
│   ├── video_gen/seedance.py      火山方舟 Seedance：文生视频、首帧图生视频、视频转视频（改画面）
│   ├── video_gen/common.py        各家视频服务共用：模型能力表 VideoModel、时长取档、图片编码、参考价、任务骨架
│   ├── video_gen/wan.py           通义万相（阿里云百炼）：文生、首帧、参考图（wan3.0 最多 10 张）
│   ├── video_gen/kling.py         可灵：JWT 鉴权；文生、首帧，可选多图参考
│   ├── video_gen/minimax.py       MiniMax 海螺：Hailuo（v1 接口）与 H3（v2 接口，参考图最多 9 张）
│   ├── video_gen/fal.py           fal.ai 聚合平台：填模型路径即可，参数写法可配置
│   └── image_gen/openai_images.py Seedream / OpenAI 兼容文生图
├── services/
│   ├── storyboard.py    诉求 → 全片设定 + 文案 + 镜头（叙事结构、画面描述、运镜、衔接，出稿自检）
│   ├── prompting.py     拼装交给生成模型的完整提示词（全片设定、运镜、衔接、禁止项），按模型语言翻译
│   ├── rewrite.py       单镜头 AI 改写、短提示词和老项目一键补全
│   ├── inspect.py       看图检查：生成结果打分（产品保真）、素材排序、成片抽帧检查
│   ├── checkup.py       渲染前体检
│   ├── precheck.py      生成前检查：画面描述里容易翻车的内容、配音超过模型单次上限
│   ├── pronounce.py     读音纠正的 AI 检查（纯替换在 core/pronounce.py）
│   ├── bench.py         质量基准集：固定诉求跑分镜和成片，输出可对比的指标
│   ├── bench_local.py   本地渲染基准：不联网、不花钱，测冷启动和改一个镜头的重渲耗时
│   ├── visuals.py       检索（带检索缓存）/ 生成候选素材，登记上传文件，改画面，恢复收费任务
│   ├── editing.py       镜头内剪辑：拆分、合并镜头（改入出点，不切文件）；按文案句子拆镜头
│   ├── transcribe.py    剪辑页：语音识别原片、按文字剪、生成原声镜头
│   ├── readiness.py     素材准备清单：主体就绪条件与确认，确认前拦住 AI 收费生成
│   ├── footage.py       原片导入：按画面变化切镜，每个镜头引用原片的一段
│   ├── cost.py          费用预估与累计（参考单价）
│   ├── music.py         背景音乐：提炼检索词、检索、登记候选
│   ├── localize.py      语言版本：翻译文案和叠加文字、共用素材
│   ├── duplicate.py     复制项目：素材、设置和渲染缓存一起复制，不含历史成片和累计费用
│   ├── titles.py        标题：生成候选大标题、片头副标题和各镜头小标题；挑选字幕高亮关键词
│   ├── durations.py     时长估算
│   ├── brief.py         引导式新建：想法 → 完整诉求 → 逐段脚本；判类型 / 时长 / 比例；归位素材
│   ├── batch.py         一键生成：要生成哪些镜头、参考费用合计、后台进度（落盘到 cache/batch/）
│   ├── remedy.py        能修就不重做：检查出问题后按「不花钱 → 比重做便宜 → 再花钱」给建议
│   ├── spend.py         花钱指标：每秒成片花费、首次可用率、平均重做次数、浪费金额
│   ├── model_rules.py   各模型的提示词预算和建议描述长度；超预算时按优先级丢内容
│   ├── publish.py       发布包：成片、封面、字幕和 publish.json（标题、简介、话题标签）打包
│   ├── archive.py       项目导出 / 导入：项目设置、镜头和素材打包成 ZIP，导入时分配新 ID
│   └── library.py       品牌包与主体库：存在 storage/library/，普通 JSON 加图片文件
├── media/
│   ├── ffmpeg.py        FFmpeg / FFprobe 封装（禁止网络协议）、响度测量、取帧、拼接
│   ├── subtitles.py     字幕切分、像素级换行、ASS / SRT
│   ├── grades.py        统一调色预设
│   └── beats.py         背景音乐节拍检测（纯 Python）与切点对齐
├── pipeline/
│   ├── render.py        整片调度：画面准备、时间轴（含转场重叠）、拼接、字幕与叠加、导出
│   ├── voice.py         配音阶段
│   ├── shots.py         镜头渲染：入出点、慢放定格 / 循环、取景、原声与压低
│   ├── metadata.py      成片元数据：AI 生成标识、背景音乐署名
│   └── render_types.py  阶段记录、渲染结果等公共类型
├── api/
│   ├── app.py           创建应用：中间件、异常处理、启动时恢复收费任务
│   ├── context.py       路由共用的依赖（存储、配置、渲染队列、改项目的锁内读写）
│   ├── routes/          按主题分的接口：system、settings、projects、shots、transcripts、
│   │                    generation（生成与一键生成）、assets（素材与音乐）、renders
│   ├── schemas.py       请求体
│   ├── jobs.py          传统任务队列
│   └── durable_jobs.py  SQLite 持久化任务与租约
├── db/                  迁移、索引、请求日志、费用和备份
├── config.py            config.toml + 环境变量
└── cli.py
web/                     React + Vite 前端
resources/fonts/         内置字体（思源黑体 / 宋体、站酷、马善政等，均为 OFL）
storage/fonts/           用户导入的字体（不进仓库）
resources/bench/         质量基准集的固定诉求
docs/BRIEF_TEMPLATES.md  五类视频诉求模板
tests/                   pytest
```

## 数据模型

| 对象 | 说明 |
| --- | --- |
| `Project` | 一个视频的全部状态：来源 `origin`（`create` 创作 / `cut` 剪辑，两边的任务列表分开显示）、画布（比例、帧率）、视频类型、标题 `titles`（常驻大标题、片头标题卡、小标题样式）、全片设定 `look`、默认配音、字幕样式、背景音乐（闪避、淡入淡出、节拍对齐）、音效层 `sfx`、导出响度、交付平台、叠加文字与图形、转场、AI 角标、首尾帧衔接开关、主体库（参考素材）、镜头列表、素材表、费用上限与累计生成费用、修订号 |
| `Look` | 全片设定：主体列表（代号、名称、类别、外观、最多 10 张参考图 `images`，第一张是主图；`image_labels` 记每张图的颜色/款式；`no_reference` 表示用户确认这个主体不需要参考图）、场景、视觉风格、禁止项、统一调色预设、素材确认状态 `confirmed` 和确认后又改过的时间 `revised_at`（这两个由服务端维护）；预留风格参考图和品牌包 |
| `Shot` | 文案（可含 `[停顿]`、`*强调*` 标注）、镜头小标题、镜头类型 `role`、声音来源 `speech`（`tts` 按文案配音 / `original` 保留原片人声，剪辑页生成）、固定时长（为空则跟随配音）、画面 `ShotVisual`、可选的单独配音设置 |
| `ShotVisual` | 画面来源 `mode`（`stock` 检索 / `ai` AI 视频 / `image` AI 图片 / `upload` 上传 / `color` 纯色）、检索词、画面描述 `prompt`、静态画面描述 `image_prompt`、运镜 `camera`、衔接说明 `link`、候选素材、已选素材、多选的其他素材 `sequence`（依次播放）、首帧、生成版本记录 `takes`、锁定标记、未取回的收费任务 `pending`，以及剪辑设置（见下） |
| `Take` | 一次生成的版本记录：素材、类别（视频 / 图片 / 关键帧 / 改画面 / 续生成）、批次、生成时的画面描述、看图检查得分和问题 |
| `Asset` | 落盘的媒体文件：类型、来源、SHA-256、尺寸与时长、作者和授权信息 |

上表只列了承载主要逻辑的对象，`Project` 里还有几组较小的设置，完整字段见 `core/models.py`：`TitleSettings`（常驻大标题、片头标题卡、小标题样式、AI 候选标题）、`SfxSettings`（转场音效、环境声）、`Pronunciation`（读数纠正表，项目上是一个列表）、以及 `delivery`（交付平台）、`loudness`（响度目标）、`budget`（费用上限）这几个标量字段。

存储结构：

```text
storage/projects/<项目id>/
├── project.json      项目状态（原子替换写入）
├── assets/           素材按来源分目录，文件名 <sha256 前 16 位>.<扩展名>
│   ├── ai-video/     AI 生成的视频（Seedance 等）
│   ├── ai-image/     AI 生成的图片（Seedream 等）
│   ├── stock/        素材库下载（Pixabay、Pexels、Coverr）
│   ├── upload/       用户上传的画面和音频
│   ├── music/        自动检索到的背景音乐
│   └── other/        其他来源
├── cache/            voice/ shots/ assembly/ final/，按指纹命名，可随时删除
│                     stock-search/ 检索结果缓存，相同检索词 7 天内复用
└── renders/<渲染id>/ video.mp4、subtitles.srt、render.json、cost.json
```

镜头内剪辑的设置都在 `ShotVisual` 里：

| 字段 | 说明 |
| --- | --- |
| `trim_start` / `trim_end` | 视频素材的入点、出点（秒）；出点为空表示到素材结尾 |
| `fill` | 选段比镜头短时的补足方式：`slow_hold`（默认，先慢放到不低于 0.8 倍，再定格最后一帧）、`hold`（直接定格）、`loop`（循环） |
| `fit`、`focus_x` / `focus_y` | 适配方式：`cover` 铺满裁切（按取景中心裁）、`contain` 完整加黑边、`blur` 完整加模糊背景 |
| `source_volume` | 原声音量，0 表示不用原声；有配音时用侧链压缩自动压低 |
| `skips` | 入出点之间要剪掉的片段（素材里的秒数），剪辑页按文字剪时写入；渲染时先用 `select` / `aselect` 去掉这些片段，剩下的拼成一个连续文件再按整段处理 |
| `edit_asset` | 入出点和取景是针对哪个素材设的；换了素材后这些设置自动失效，不会把旧素材的入出点套到新素材上 |

原片导入后不再切成单独的文件：每个镜头都引用同一段原片，用入出点选出自己那一段，原声默认保留。拆分、合并镜头只是改入出点，可以随时撤回重来。

素材的子目录记在 `Asset.folder`。v0.3 之前的项目素材直接放在 `assets/` 下，服务或命令行启动时会自动按来源移到对应子目录（先移动文件再保存项目，中途中断也能找到文件）；渲染缓存按内容哈希计算，移动后不会重新渲染。

所有 id 只允许 `[A-Za-z0-9_-]`，路径都在项目目录内解析并校验，杜绝路径穿越。密钥不进入项目文件。

## 渲染流水线

```text
每个镜头：  画面准备 ─→ 配音 ─→ 镜头渲染（选段、慢放定格、取景、混入原声与配音）
                                      │
整片：                        拼接 ─→ 字幕与背景音乐 ─→ 导出
```

| 阶段 | 范围 | 指纹输入（任一变化即重做） |
| --- | --- | --- |
| 配音 | 每个镜头 | 读音纠正后的文案（含停顿、强调标注）、配音服务、声音、语速、音量 |
| 镜头渲染 | 每个镜头 | 配音指纹、时长、所选素材的 SHA-256（或纯色）、适配方式与取景、选段与补足方式、原声音量、图片运动效果版本、画布、草稿 / 成片 |
| 拼接 | 整片 | 所有镜头渲染指纹及顺序、转场类型与时长 |
| 字幕与声音 | 整片 | 拼接指纹、字幕条目与样式、叠加文字与图形、AI 角标、字体文件、背景音乐及其设置、音效层与切点、导出响度、统一调色、交付平台、草稿 / 成片 |

最终合成会单独为画面计算指纹，并在适用时复用 `final-video` 缓存。仅改混音时，可以复用已合成文字层的画面。改动镜头画面后，整片字幕、转场和叠加层仍可能需要重新合成。耗时分布与基准复现方式见 [BENCHMARK.md](../BENCHMARK.md)。

### 渲染任务生命周期

应用根据数据库模式选择任务管理器。本地渲染和远程付费生成分别恢复，避免用重提渲染的方式处理状态不明的付费请求。

**SQLite 开启时**，[DurableJobs](../shotwright/api/durable_jobs.py) 将渲染意图写入数据库，执行者通过事务领取任务，按所有者和租约更新进度与终态。租约为 45 秒。取消运行中的任务需要等待执行器检查取消标记。

```mermaid
sequenceDiagram
    participant UI as 客户端
    participant API as 渲染接口
    participant DB as SQLite
    participant Worker as 本地执行者
    participant Disk as 项目目录
    UI->>API: 提交渲染，可附幂等键
    API->>DB: 核对请求并登记排队任务
    API-->>UI: 返回任务编号
    Worker->>DB: 原子领取并写入执行记录
    loop 执行期间
        Worker->>DB: 续租、更新进度、检查取消标记
    end
    Worker->>Disk: 成功时保存成片与元数据
    Worker->>DB: 校验所有者和租约后更新终态
    UI->>API: 查询进度和结果
```

| 中断位置 | 恢复方式 |
| --- | --- |
| 已入队、尚未领取 | 服务启动后继续调度持久化队列 |
| 执行者失联、租约到期 | 核对磁盘产出，无法确认完成时记录中断。旧执行者不能覆盖新结果 |
| 供应商可能已受理，远程编号未知 | [请求日志](../shotwright/db/requests.py) 标记待核对，阻止自动重复提交。人工核对不会下载文件或触发退款 |
| 已取得视频远程编号 | 启动恢复和任务中心的手动取回共用镜头请求锁。支持恢复的供应商继续查询原请求，暂时失败保留待处理状态 |
| 视频已保存、请求日志尚未更新 | 启动时核对候选素材、供应商、原任务编号和文件存在性，匹配后补记完成 |

**SQLite 关闭或使用影子模式时**，[JobManager](../shotwright/api/jobs.py) 在进程内调度，任务记录保存在项目根目录的 `.render-jobs/`。重启后检查未结束任务的 `render.json` 与 `video.mp4`，没有有效成片则标记失败。切换到持久化队列后，导入旧历史不会触发重新执行。

### 渲染规则



1. **画面准备**：渲染时，没有画面且未锁定的镜头会自动检索或生成一次。`ai` / `image` 镜头只有在提交渲染时确认了收费（`confirm_charge`）才会调用 AI；未确认、未配置或生成失败时，有检索词就改用素材检索，仍拿不到素材才使用纯色画面。每种情况都在结果里给出提示，不中断渲染。
2. **图片镜头**：图片素材（上传或 AI 图片）渲染时加慢推镜头（Ken Burns）：先按两倍画布适配，再用 `zoompan` 从 1.0 匀速放大到 1.1 倍。
3. **锁定**：锁定的镜头不会被自动补素材，也不允许重新检索。
4. **配音失败会中断渲染**，并指出是第几个镜头。
5. 渲染期间对项目的编辑不会被覆盖：自动补的素材只合并进最新的项目文件。
6. **镜头内剪辑**：视频素材按入出点取一段（`-ss` / `-t`）。选段比镜头短时，默认先 `setpts` 慢放（最慢 0.8 倍，原声同步 `atempo`），还不够就用 `tpad` 定格最后一帧；选 `loop` 时循环播放（选段先切成临时文件再循环）。原声开启时，原声以配音为侧链做压缩（`sidechaincompress`），配音响起时自动压低，再和配音混合。
7. **转场**：有转场时，相邻镜头在交界处重叠转场时长，时间轴和拼接用同一条规则；没设时长的镜头尾部至少留出转场那么长的空白，配音不会叠在一起。音频不做交叉淡化，每个镜头的音轨按它的起点延迟后混合。任何镜头比转场还短时整片改为硬切。
8. 字幕在每个镜头的配音时段内，按标点切分、按真实字体的像素宽度换行，并尽量让两行等长。时间分配优先用配音服务返回的逐词时间戳（Edge 会返回）；服务不提供时间戳、或时间戳与文案对不上时，退回按字数比例分配。
9. **多选素材**：镜头里选了几段素材时（`selected` + `sequence`，最多 6 段），按各段可用长度分配镜头时长，每段单独渲染成无声画面后依次拼接，再混入配音；第一段沿用入出点和取景，其他段用整段素材、居中取景，多选时不混原声。
10. **声音**：背景音乐以配音（含原声）为侧链压缩，说话时自动压低；开头淡入、结尾淡出。环境声循环铺满整片，转场音效在每个切点前 0.25 秒播放。混音之后用两遍 loudnorm（线性模式）把整片统一到 -14 LUFS、真峰值 -1.5 dBTP，静音的片子不处理。
11. **配音标注**：文案里的 `[停顿]` / `[停顿 1.2]` 和 `*强调*` 会让这个镜头分段合成：停顿处插入静音，强调的部分语速放慢一成、音量提高两成、前面留 0.12 秒；字幕和时长估算都去掉标注。
12. **读音纠正**：多数配音服务不支持指定多音字读音，`core/pronounce.py` 在合成前把项目读音纠正表（`Project.pronunciations`，长词优先、互不重叠）里的词换成同音字，中文项目再套用几条内置的安全规则（「打着飞的」「打的去」的「的」读 dī）。替换后的文字只交给配音服务并参与配音指纹；字幕仍用原文，配音返回的逐词时间戳按替换时记录的位置映射对回原文。界面可以让大模型检查文案里易读错的词（`services/pronounce.py`），也可以试听（`POST /projects/{id}/voice/preview`，按内容缓存）。
13. **节拍对齐**（可选）：检测背景音乐的拍点，把镜头切换点向后挪到 0.35 秒内最近的拍点，只延长镜头，手动设了时长的镜头不动。
14. **统一调色与交付**：调色在字幕和叠加文字之前做；选了交付平台时，成片档按平台参数重新编码（H.264 High、码率上限），字幕和叠加文字的边距挪进平台安全区。
15. **标题**：常驻大标题（可加底色）、片头标题卡（开头几秒压暗画面、居中显示标题和副标题，不增加时长，片头结束后大标题才出现）、镜头小标题（镜头出现期间显示，在顶部时自动排在大标题下面）都用 ASS 和字幕一起合成，边距按交付平台安全区调整。
16. **成片抽帧检查**：配置了看图模型时，成片档渲染后每个镜头取一帧检查手指、面部、乱码文字等瑕疵，结果写进 `render.json` 并作为提示显示。

## 分步编辑与素材确认

编辑页按制作顺序分五步：① 素材 → ② 画面 → ③ 配音与字幕 → ④ 音乐与音效 → ⑤ 标题与文字，当前步骤记在浏览器里。

AI 画面要和商品一致，前提是全片设定里的主体都备好了参考图（`services/readiness.py`）：

- 每个非场景主体要有外观描述和参考图（勾选「不需要参考图」的除外）；一个主体有多张图（不同颜色）时每张都要标注是哪一款，人物除外。
- 新建项目和写分镜得到的全片设定 `Look.confirmed = False`；用户在素材清单里确认后（`POST /projects/{id}/look/confirm`，缺东西时返回 409 和缺的项）才能为镜头生成 AI 画面、渲染时收费补生成，否则候选接口和渲染接口返回 409。没有主体的项目、旧项目（`confirmed` 为空）不拦。
- 确认后再改设定内容会记下 `Look.revised_at`，素材清单提示哪些镜头是在改之前生成的，需要重新确认。`confirmed` 和 `revised_at` 只能由服务端改，PATCH 时保留原值。

## 剪辑：按文字剪已有视频

`services/transcribe.py`，界面在 `web/src/components/Cut.tsx`（路由 `#/cut`）。剪辑页建的项目 `origin = "cut"`，在剪辑页右侧的任务列表里显示，编辑这类项目时导航高亮「剪辑」、返回也回到剪辑页（旧项目没有这个字段时，有原声镜头或识别过原片的也算剪辑任务）。剪辑页有两种剪法：「按画面剪」不识别语音，直接调用原片导入（`POST /projects/{id}/footage`，第一段替换镜头、其余依次追加）；「按说的话剪」走下面的流程：

1. 上传原片后 `POST /projects/{id}/transcripts/{asset}` 在后台线程识别：ffmpeg 抽出单声道 16kHz 音轨交给 `asr` 类 Provider（`faster_whisper` 本地 / `openai` 云端；本地识别同样用 ffmpeg 把音频解码成 16kHz 采样交给模型，不经过 PyAV，新版 PyAV 与 faster-whisper 不兼容。模型第一次使用时下载：先查本地缓存，再依次试配置的地址、Hugging Face、hf-mirror.com，连不上的 8 秒内跳过，下载中按已下载字节报告进度），结果（逐词时间戳 + 分句）存在 `cache/transcripts/<素材 id>.json`，页面轮询 GET 查看进度。
2. 用户在文稿里删词（语气词按语言内置词表一键勾选；`/retakes` 让大模型按句找出重说和说一半放弃的部分），可选压缩长停顿。
3. `POST /projects/{id}/cut`：`plan_ranges` 算出保留的时间段（删掉的词前后留 0.08 秒余量；压缩停顿时两边各留 0.25 秒），再在画面切换处、较长时在句末切成镜头；被口误、停顿隔开的相邻片段并进同一个镜头，剪掉的部分记在 `ShotVisual.skips`，渲染时先用 select/aselect 把这些片段去掉再按整段处理。生成的镜头 `Shot.speech = "original"`：不调用配音服务（只生成镜头时长的静音轨），原声按 `source_volume` 混入，字幕按识别的逐词时间（扣掉前面跳过的时间）对齐，不做读音纠正。
4. 拆分、合并原声镜头时按镜头时间换算素材时间（`to_source_time` / `to_shot_time`），`skips` 和字幕文字跟着分开或合并；合并同一原片里中间隔着一段的两个镜头时，中间那段记为 `skips`。翻译出的其他语言版本改为 `speech = "tts"`、原声音量置 0，重新配音。

## 从诉求到画面

视频质量的大部分取决于「从诉求到画面」这一段，处理流程：

1. **诉求**：首页先选视频类型（商品广告、品牌宣传、知识科普、口播、原片改造），按类型给模板和例子（见 `docs/BRIEF_TEMPLATES.md`），提交前检查没填的占位、诉求太短、没写外观。
1.5 **引导式新建**（`services/brief.py`，首页「从主题开始」）：`POST /brief/normalize` 把一句话想法按视频类型的诉求模板（界面传入当前语言的模板）整理成完整诉求，不能编造的事实写成【待补充：…】；`POST /brief/script` 按诉求写逐段口播脚本，交给用户修改。确认后界面先建空项目、上传素材，再调 `POST /projects/{id}/storyboard`：带定稿脚本时大模型只配画面，镜头文案逐字替换成脚本（多的镜头去掉、少的补上）；素材说明以 M1、M2… 编号交给大模型，它可以给镜头标 `footage` 建议直接用哪段素材。`apply_materials` 再把素材归位：产品图 / 人物照片进第一个同类主体的 `images`，Logo / 风格图进主体库，画面素材先按建议、其余按顺序放进镜头，音频作背景音乐。粘贴文案模式用 `POST /projects/{id}/materials` 只做归位。创作记录：`Project.idea` 存用户最初的想法，`Project.subject` 是诉求，`Project.script` 存生成分镜时的文案（定稿脚本、AI 写的或粘贴拆出的段落），之后改镜头文案不影响；复制项目时一起带走。编辑页「以此为基础新建」把它们和视频设置写进浏览器里的新建草稿（`web/src/draft.ts`），回到首页继续改。
1.6 **素材理解**（`services/material_analysis.py`，可选）：整理诉求、写脚本和分镜之前，首页先调 `POST /materials/analyze` 用看图模型读待分析图片或视频的三帧画面，返回结构化结果（`summary` / `subjects` / `scene` / `on_screen_text` / `limitations` / `transcript`）和可改写的合并文本。视频取 20% / 50% / 80% 三帧，结果按文件 SHA-256、分析版本、语言、视觉 Provider 和模型、是否转写及 ASR 模型缓存到 `storage/projects/cache/material-analysis/`，重复分析直接命中缓存。`material_analysis_transcribe=true` 时再调可用的 ASR 转写视频口播，并写入 `transcript`；音频素材本身仍只按用途/备注处理。结果写入 `MaterialNote.analysis` 并随素材上传存到 `Asset.meta["analysis"]`，`brief` / `script` / `storyboard` 的 M1、M2… 素材说明中带「画面分析：…」。分析接口一次最多 20 个文件。视觉 Provider 通过 `[app].vision_provider`（或 `SHOTWRIGHT_VISION_PROVIDER`）独立选择，留空跟随默认文字模型；`[app].local_only_analysis=true` 时，任何非本机/非内网的视觉 Provider 都会被拒绝，主体描述、生成画面检查、成片抽检和选素材也共用这条限制，不静默回退云端。没有可用/合规的看图模型或识别失败时退回文件名、用途和用户备注，不阻断原流程。
2. **写分镜**（`services/storyboard.py`）：把视频类型、画面比例、目标时长、主体库说明和诉求原文交给大模型。先定全片设定（主体代号与外观、场景、风格、禁止项、调色），再按视频类型的叙事结构写镜头：每个镜头有镜头类型、文案、检索词、画面描述（中文 120–200 字 / 英文 60–120 词）、静态画面描述、运镜和衔接说明。出稿后自检（时长、缺主体、描述过短、缺衔接、未定义代号），不合格时带着问题重写一次。按镜头类型选默认画面来源。
3. **拼提示词**（`services/prompting.py`）：镜头里只存这个镜头本身的描述；生成时按「镜头描述 → 运镜 → 衔接 → 用到的主体外观 → 场景与风格 → 主体库参考要求 → 禁止项（含不出现文字）」拼出完整提示词。主体上传了参考图（产品实拍、人物照片）时：AI 视频没有指定首帧时，生成服务支持参考图（Seedance 2.x 的 `reference_image`）就把画面里提到的主体的图片作为参考图提交，构图不受限制、外观保持一致，模型拒绝时（4xx，不扣费）改用第一张作为首帧重试；不支持参考图的服务直接用第一张作为首帧；提示词里写明「参考图 N = 哪个主体（哪一款）」，并要求颜色、图案、Logo 和参考图完全一致；同一主体的几张图常是不同颜色，默认每个主体只交主图，镜头可以用 `ShotVisual.refs` 指定用哪几张（`prompting.shot_references` 统一决定，生成、看图检查共用）；画面描述里点名了几款颜色时带上这几款；参考图上限跟生成服务走（Seedance 2.x 9 张，其他 4 张），放不下时产品优先于人物；提示词要求款式结构（领型、帽子、拉链、口袋、缝线）照参考图，人物参考图只参考五官发型、不照搬衣服；`POST /projects/{id}/look/{code}/describe` 用看图模型按参考图写外观描述（不收费）；没有照片的主体可以用 `POST /projects/{id}/look/{code}/image` 生成一张纯色背景的定妆图（收费，需确认），作为该主体的参考图；写分镜后画面里出现产品、人物、物品的镜头默认用 AI 来源而不是素材库；渲染前体检提示「主体没有参考图」和「画面里有主体却用素材库」；AI 图片在服务支持时（Seedream 4.0 起）把这些图缩到 1536 宽作为参考图一起提交，模型不接受时（4xx，不扣费）去掉参考图重试；提示词里加一句保持外观一致的要求；看图检查也拿这些图对比。提示词跟随项目语言（中文项目用中文，其他用英文），模型不支持时提交前用大模型翻译（Provider 的 `prompt_languages`）。编辑器「完整提示词」页可以逐段改写并保存 `prompt_override`；`GET /projects/{id}/prompts` 同时返回 `prompting.review_fingerprint()` 计算的 `review`，`POST /projects/{id}/prompts/confirm` 保存当前确认指纹与时间，提示词相关字段改变后确认自动失效；该标记供人核对，不阻止生成。
4. **生成**（`services/visuals.py`）：可以先出关键帧再图生视频、一次生成多条、按草稿 / 成片分辨率生成；首尾帧衔接（可选）用上一个 AI 镜头的最后一帧作首帧；配音超过模型一段的上限时分段续生成再拼接。每次生成记一条版本（`Take`），收费前检查费用上限。
5. **检查**（`services/inspect.py`，需要看图模型）：生成结果按切题程度和主体一致性打分，多条时选最好的；素材库候选按切题排序、标出水印和文字；成片档渲染后抽帧找瑕疵。
6. **改写与补全**（`services/rewrite.py`）：单镜头按一句要求改写，老项目和短提示词一键补全，都不改文案、不收费。
7. **渲染前体检**（`services/checkup.py`）：只读检查，渲染面板列出问题。

8. **成片后的建议**（`api/routes/postproduction.py`，不自动应用）：渲染完成后编辑页自动调 `POST /projects/{id}/post-production/suggest`，独立尝试标题候选（`titles.suggest_titles`）和背景音乐候选（`music.search_bgm_candidates`），一项失败不阻断另一项。标题候选和片头副标题写入项目供确认，背景音乐只返回试听候选、不下载；用户在面板里点击标题后调用普通项目更新接口启用大标题/片头卡，点击音乐后调用 `POST /projects/{id}/bgm/download` 下载并设为 BGM。没有人工确认时不会修改画面文字或音轨。

质量基准集（`shotwright bench`）用 `resources/bench/briefs.json` 里固定的五条诉求、横竖屏各跑一次，输出画面描述长度、衔接覆盖率、全片设定、自检剩余问题、响度、慢放定格占比、纯色占比等指标，并与上一次对比。

## Provider 插件

每类外部服务都是"规格声明 + 工厂函数 + 协议"：

```python
registry.register(
    ProviderSpec(kind="stock", id="pexels", name="Pexels",
                 fields=(ConfigField("api_key", "API Key", required=True, secret=True),)),
    PexelsStock,   # 接收配置字典，返回实现了 StockProvider 协议的对象
)
```

- 配置来自 `config.toml` 的 `[providers.<类别>.<id>]`，可用环境变量 `SHOTWRIGHT_<类别>_<ID>_<字段>` 覆盖。
- `/api/v2/providers` 直接遍历注册表生成，只报告是否已配置，不返回任何配置值。
- 网页的「服务设置」页用 `/settings` 系列接口改配置（`config_edit.py`）：按行改 `config.toml` 里对应小节的那几行，保留注释和换行风格，写之前用 `tomllib` 解析校验，再原子替换文件；同时更新内存里的 `Settings`，立即生效。读取时密钥只返回是否已填和后 4 位。测试连接调 Provider 的 `check()`：大模型发一个 `max_tokens=1` 的请求，视频服务查询一个不存在的任务（只验证 Key 和地址，不提交生成）。
- 收费的服务设置 `paid=True`，界面会标出"收费"。
- **视频服务按模型声明能力**（`video_gen/common.py`）：每家服务列出自己各个模型的 `VideoModel`——支持的输入方式（文生、首帧、首尾帧、参考图）、时长范围或固定档位、分辨率、参考图上限、是否带声音、各分辨率参考单价。`TaskVideoProvider` 统一处理：时长向上取到模型支持的档位（多出的渲染时裁掉，超过上限的由镜匠分段续生成）、模型不支持参考图时把第一张参考图作为首帧、参考图被拒（4xx，未扣费）时退回首帧重试一次、提示词超长截断。各家只写请求怎么拼、结果怎么取。`ProviderSpec.pricing` / `billing` 给费用估算用（不需要实例化服务），`price` 配置项可以覆盖参考价。镜头的 `visual.provider` 指定这个镜头用哪家服务，界面在配好两家以上时显示选择。保存的任务 id 带上接口信息（可灵 `image2video:xxx`、MiniMax `v1:xxx`、fal `owner/app|request_id`），重启后知道去哪里查询。
- `shared_key_from` 让同一平台的服务共用一把 Key：Seedance、Seedream 自己的 `api_key` 为空时使用 `[providers.llm.doubao]` 的方舟 Key。
- **语音识别**（`asr` 类别，剪辑页用）：协议返回逐词时间戳和分句。`faster_whisper` 在本机跑（首次使用时下载模型，可用 `device` / `compute_type` 调 CPU 或 CUDA），`openai` 走兼容的 `/audio/transcriptions`（需要 `verbose_json` 和逐词时间戳，单文件 25MB 上限）。识别结果存在项目的 `cache/transcripts/` 里，换服务重新识别会覆盖。

### 收费生成

AI 视频和 AI 图片按次计费，处理规则沿用 MoneyPrinterTurbo 的做法：

| 场景 | 处理 |
| --- | --- |
| 用户没有确认 | 抛 `ChargeConfirmationRequired`，API 返回 402，不发出任何请求 |
| 提交时超时、5xx、重定向、响应无法解析 | 远端可能已经建好任务并扣费：抛 `UnconfirmedTaskError`，**不自动重试**，提示到控制台核对 |
| 提交返回 4xx | 远端明确拒绝、没有扣费，直接报错 |
| 轮询状态时网络抖动、429、5xx | 查询不收费，线性退避重试；超过次数或总时长后报"无法确认"并附任务 id |
| 远端明确报告任务失败、取消或过期 | 共享轮询逻辑抛出 `RemoteTaskFailed`，附服务商给出的原因 |
| 成功 | 立即下载结果（Seedance 的地址约 24 小时失效），按 SHA-256 入库并选中 |

AI 视频镜头已选中一张图片时（例如先用 AI 图片生成、或上传了一张图），会把这张图作为首帧走图生视频。

#### 跨进程恢复

```mermaid
sequenceDiagram
    participant API as Shotwright
    participant Remote as 视频 Provider
    participant Store as 项目存储
    API->>Remote: 提交已确认的生成请求
    Remote-->>API: 返回远端任务 ID
    API->>Store: 持久化 pending
    API->>Remote: 查询任务并尝试下载
    Remote-->>API: 暂时无法取回结果
    Note over API,Store: 保留 pending
    API->>Store: 下次启动时读取 pending
    API->>Remote: 按原任务 ID 查询
    alt 下载成功
        API->>Store: 登记候选和参考费用，清除 pending
    else 远端明确失败
        API->>Store: 清除匹配的 pending
    else 暂时仍不可用
        Note over API,Store: 保留 pending 供后续恢复
    end
```

1. 支持异步任务的 AI 视频 Provider 返回任务 ID 后，画面服务将 Provider 和任务 ID 写入镜头的 `pending` 字段。
2. FastAPI 启动时扫描项目的待恢复任务，通过原 Provider 的 `resume` 查询该任务和下载结果。
3. 轮询超时、下载失败等暂时性错误保留任务记录，后续启动继续尝试。镜头有待恢复任务时，生成入口会拦住再次提交。远端明确失败后，启动恢复流程清除对应记录。
4. 下载成功后，服务在项目锁内重新读取项目并核对待恢复任务。匹配时，将素材、候选版本、参考费用和清除待恢复记录一并写入项目。

实现入口见 [API 启动恢复](../shotwright/api/app.py)、[画面服务](../shotwright/services/visuals.py)和[共享付费任务逻辑](../shotwright/providers/paid_task.py)。

手动恢复、异常退出验证及其他工程优化的进度与验收条件见 [产品路线图](ROADMAP.md#本轮工程检查)。

新增一家服务的步骤见 [PROVIDERS.md](PROVIDERS.md)。

### 大模型预设

`llm` 类别内置四个预设，共用 OpenAI 兼容实现，只是默认的 Base URL、推荐模型和超时不同。在 `[defaults]` 里选好后，只需在对应小节填写 `api_key`；`model` 可以覆盖。

| 预设 | Base URL | 推荐模型 |
| --- | --- | --- |
| `doubao` 豆包 Seed（默认） | `https://ark.cn-beijing.volces.com/api/v3` | `doubao-seed-2-1-pro-260915` |
| `deepseek` | `https://api.deepseek.com` | `deepseek-flash` |
| `kimi` | `https://api.moonshot.cn/v1` | `kimi-k3` |
| `qwen` 通义千问 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |
| `openai`（自定义） | 自行填写 | 自行填写 |

每个大模型都可以另填 `vision_model`（看图模型）：填了之后生成结果、素材候选和成片会多一道看图检查；留空时不检查。

Base URL 误填成完整的 `/chat/completions` 地址时会自动纠正。

## 多语种

- **视频语言**：`Project.language` 使用 BCP-47 代码（`zh-CN`、`en-US`、`ja-JP`……），语言目录在 `core/languages.py`：每种语言给大模型的语言名、可选的 Edge 声音、默认字幕字体。切换语言时自动换成该语言的默认声音和字体，文案不变。
- **字幕**：按可断行的最小单位换行——中日文、泰文逐字，拉丁、西里尔、韩文按词；泰文、越南语的组合符号不会被拆到行首。字体缺字时（例如中文字体显示韩文）渲染会自动换用 `resources/fonts` 里能显示的字体（优先通用黑体）并给出提示。
- **文字样式**：字幕和三种标题共用 `TextStyle`（`core/models.py`）：字体、加粗 / 倾斜 / 下划线、对齐、描边、阴影、底框、发光、字间距、不透明度、入场效果、卡拉 OK 高亮色。`media/fonts.py` 把字体文件按字体族分组，「加粗」在同族里挑字重最接近的文件，没有粗体文件时由 libass 合成加粗（倾斜同理）。ASS 里底框用 BorderStyle 3；逐字效果（打字、卡拉 OK）配底框时，底框单独画一层，避免每个字各画一个框叠出条纹。标题没选字体时跟随字幕字体。
  一条文字最多拆成 4 层 Dialogue（层号 = 基础层 + 0..3）：模糊阴影或配第二层描边时阴影单独一层（文字和描边透明、只画阴影）、第二层描边（加粗描边换色）、逐字效果的底框、文字本身；各元素的基础层错开（字幕 0、叠加文字 10、镜头小标题 20、常驻大标题 30、片头压暗 40、片头标题 50），同层没有 `\pos` 的事件才不会被 libass 当成重叠挪开。阴影方向用 `\xshad` / `\yshad`；设了行间距的多行文字逐行用 `\pos` 定位（行高按字号算，和 libass 自身排版逐像素一致），逐字效果的时间仍按整段分配，后面的行先用一段空的 `\k` 等前面的行。出场效果（淡出、缩小、下滑）和循环效果（呼吸、摇摆）都是 `\t` / `\move` / `\fad` 标签；常驻大标题显示到成片结尾。字幕关键词高亮用 `\1c` 和 `\fs` 包住关键词，结束后恢复成样式原值（卡拉 OK 时恢复成高亮色）；换行时按关键词放大比例给行宽多留余量。
- **语言版本**：`POST /projects/{id}/versions` 让大模型翻译标题和每个镜头的文案，生成一个新项目。新项目与原项目共用 `group`，镜头 id、画面素材（硬链接，不额外占磁盘）、锁定状态都相同，配音和字幕换成目标语言。各语言版本独立渲染、独立缓存。
- **界面**：`web/src/messages.ts` 存中英文界面文字，`web/src/i18n.tsx` 提供切换，选择保存在浏览器里。服务端返回的错误提示按请求的 `Accept-Language` 返回中文或英文：`api/errors.py` 维护固定提示文案的对照表，带变量的消息（例如「镜头 2 配音失败：…」）保持原文，因为拆模板比逐条翻译更容易出错，而这类消息通常附带英文的底层原因。

## 日志

`storage/logs/shotwright.log`（存储目录的上一级），每天零点切分，保留 14 天。记录：收费任务的模型、任务 id、结果和用时；检索 / 生成的开始与结果；渲染任务的开始、完成、提示和失败堆栈；接口报错。所有日志经过脱敏，配置和环境变量里的 API Key 会被替换成 `***`。

## API

所有接口在 `/api/v2` 下，完整文档见运行时的 `/docs`。

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/providers`、`/voices?language=`、`/voices?provider=` | 服务状态、可选声音（Edge 按语言，其他配音服务按服务） |
| GET | `/settings` | 设置页：默认服务、代理、图片/视频分析 Provider 与本地限制状态、各服务填写的值（密钥只返回后 4 位） |
| PUT | `/settings/providers/{kind}/{id}`、`/settings/defaults`、`/settings/app` | 改一个服务的配置（空字符串删除该项）、默认服务、代理、图片/视频分析 Provider、仅本地分析和视频口播转写开关；写回 `config.toml` 并立即生效 |
| POST | `/settings/providers/{kind}/{id}/test` | 测试连接（不提交收费任务） |
| GET / POST | `/projects/{id}/transcripts/{asset}` | 剪辑页：查看 / 开始识别原片里的人声（后台进行，完成时带语气词下标） |
| POST | `/projects/{id}/transcripts/{asset}/retakes` | AI 去口误：返回重说、说一半放弃的句子里所有词的下标 |
| POST | `/projects/{id}/cut` | 按删掉的词和停顿设置生成原声镜头（替换现有镜头） |
| POST | `/projects/{id}/look/confirm` | 确认素材准备好，解锁 AI 画面生成 |
| GET | `/languages` | 支持的视频语言 |
| GET / POST | `/projects/{id}/versions` | 同一视频的语言版本；POST `{"language": "en-US"}` 翻译出新版本 |
| GET / POST | `/projects` | 列出、创建项目（`mode`：`llm` / `split` / `empty`） |
| GET / PATCH / DELETE | `/projects/{id}` | 读取、修改设置、删除（渲染进行中需 `?force=true`） |
| POST | `/projects/{id}/titles/suggest` | AI 生成标题：候选大标题、片头副标题，并为还没有小标题的镜头写小标题 |
| POST | `/projects/{id}/duplicate` | 复制成新项目继续编辑（素材、设置、镜头和渲染缓存一起复制，不含历史成片和累计费用）；命令行 `shotwright copy` |
| POST | `/projects/{id}/shots` | 新增镜头（可指定插在哪个镜头之后） |
| PUT | `/projects/{id}/shots/order` | 调整镜头顺序 |
| PATCH / DELETE | `/projects/{id}/shots/{shot}` | 修改、删除镜头（含入出点、补足方式、取景、原声音量） |
| POST | `/projects/{id}/shots/{shot}/split` | 在镜头片段的第 `at` 秒处拆成两个镜头 |
| POST | `/projects/{id}/shots/{shot}/merge` | 和后一个镜头合并；同一段视频里相邻的片段连成一段 |
| POST | `/projects/{id}/footage` | 导入原片，按画面变化切成镜头（`?replace_shots=true` 替换现有镜头） |
| GET | `/projects/{id}/cost-estimate` | 渲染前的预计费用（`?quality=draft` 按草稿分辨率估算） |
| GET | `/projects/{id}/spend` | 花费指标和花费回执：每秒成片花费、首次可用率、平均重做次数、浪费金额；`receipt` 是纯文本账单，`markdown` 可直接贴到 issue（渲染完成后同样写进 `renders/<id>/cost.json`） |
| GET | `/projects/{id}/checkup` | 渲染前体检：缺画面、素材太短、分辨率不足、文字重叠、超出费用上限、画面比例不合平台等 |
| GET | `/platforms` | 交付平台规格（推荐比例、安全区） |
| POST | `/projects/{id}/shots/{shot}/rewrite` | 单镜头 AI 改写：`{"instruction": "..."}`，只改画面描述、运镜和衔接 |
| POST | `/projects/{id}/expand` | 一键补全：扩写过短的画面描述、补衔接，没有全片设定时一并生成 |
| POST | `/projects/{id}/sfx/ambience` | 自动配环境声：按镜头检索词从音乐库找一段环境声 |
| GET | `/projects/{id}/in-progress` | 正在检索或生成的镜头，页面刷新后用来恢复"生成中"状态 |
| POST | `/projects/{id}/shots/{shot}/candidates` | 为镜头检索或生成候选素材；收费生成需带 `{"confirm_charge": true}`，否则返回 402；`{"edit_selected": true}` 是改画面（把当前选中的视频交给支持视频转视频的服务）；`count`（1–3）一次生成几条、`keyframes`（2–3）先出关键帧、`quality`（`draft` / `final`）生成分辨率 |
| DELETE | `/projects/{id}/shots/{shot}/candidates/{asset}` | 删除一个候选素材（选中的被删时自动选下一段） |
| GET | `/projects/{id}/generate-all` | 一键生成的计划（要生成哪些镜头、每个的参考费用、合计、是否收费）和最近一次的进度；`?quality=draft` 按草稿档估价，`?only_redo=true` 只看审片标记重做的镜头 |
| POST | `/projects/{id}/generate-all` | 一键生成：没有可用画面的 AI 视频 / 图片镜头和标记重做的镜头在后台排队，逐个调用单镜头生成（扣费确认、费用上限、防重复提交规则相同）；用到收费服务时需带 `confirm_charge`，预计费用超出项目上限返回 409；`only_redo` 只重做标记的镜头，有修改意见时先按意见改写画面描述，成功后清掉标记 |
| POST | `/projects/{id}/generate-all/cancel` | 停止一键生成：当前镜头做完后停下 |
| POST | `/projects/{id}/subtitle/keywords` | AI 从文案里挑字幕高亮关键词 |
| POST | `/projects/{id}/pronunciations/suggest` | AI 检查文案里容易读错的词，返回候选读音纠正项 |
| GET | `/fonts`、`/fonts/{name}` | 可选字体列表与字体文件（内置 + 用户导入） |
| POST | `/projects/{id}/bgm/candidates` | 检索背景音乐候选（只返回试听地址）；`{"query": "..."}` 留空时由大模型提炼 |
| POST | `/projects/{id}/bgm/download` | 下载选中的背景音乐整首并登记为素材 |
| POST | `/projects/{id}/assets` | 上传图片、视频或音频 |
| GET | `/projects/{id}/assets/{asset}` | 读取素材文件 |
| POST | `/materials/analyze` | 新建视频前分析图片/视频画面（一次最多 20 个文件；返回结构化结果、可修改文本和缓存命中标记，不建项目、不保存原文件） |
| GET | `/projects/{id}/prompts` | 每个镜头自动拼好的完整提示词，以及当前提示词确认状态 `review` |
| POST | `/projects/{id}/prompts/confirm` | 确认当前完整提示词并记录指纹；之后相关字段变化时确认自动失效 |
| POST | `/projects/{id}/post-production/suggest` | 成片后的标题候选与 BGM 试听推荐；只写入标题候选，不应用标题、不下载 BGM |
| POST | `/projects/{id}/renders` | 提交渲染任务；`{"confirm_charge": true}` 时允许为缺画面的 AI 镜头收费生成；`{"quality": "draft"}` 是草稿档 |
| POST | `/renders/{job}/cancel` | 取消渲染（会终止正在运行的 FFmpeg） |
| GET | `/renders/{job}`、`/projects/{id}/renders` | 任务进度、历史渲染 |
| GET | `/projects/{id}/renders/{render}/video.mp4` | 下载成片（还有 `subtitles.srt`） |

错误响应的 `detail` 会按请求的 `Accept-Language` 返回中文或英文；带变量的消息（例如"镜头 2 配音失败：…"）保持原文。

收费生成和本地语音识别各有一个进程级的并发上限（`core/limits.py`，默认 AI 视频 / 图片同时 4 个、语音识别 1 个，可在 `config.toml` 的 `[app]` 里用 `ai_concurrency`、`asr_concurrency` 修改）：几个项目同时一键生成时，超出的请求排队等待。一键生成的进度写在项目的 `cache/batch/batch.json` 里，服务重启后显示为「已中断」，已生成的镜头保留。

### 渲染提交重试

调用 `POST /api/v2/projects/{project_id}/renders` 时，自动化客户端可发送
`Idempotency-Key`。每次新的渲染意图生成一个键（如 UUID），网络超时重试时复用原键。
键最长 128 字符，接受可见 ASCII 字符，不含空格。同一项目内，相同键和等效渲染参数
返回原任务（202），不同参数返回 409。无需重试保护的现有调用可省略此头。

这项保证适用于单个 Shotwright 实例，跨服务重启有效，直到作业历史清理该记录。
服务保留最近 200 条已结束任务。原任务失败或取消时，复用原键仍返回原任务。
调用方确认要重新渲染后，应使用新键。

作业记录只保存请求键的哈希值，API 响应不返回该值。样片请求按草稿、无付费生成的有效参数比较。

### 项目归档导入

`POST /api/v2/projects/import` 接收最多 2 GiB 的 ZIP 文件。归档服务在解包前校验最多 10,000 个条目、声明的解压总量最多 4 GiB，以及项目和清单 JSON 各最多 16 MiB。项目会分配新 ID，并清除累计费用和待恢复的付费任务。素材在存储根目录下的临时项目中解包，成功后才移入正式位置。导入出错时清理临时项目。

## 安全约束

- FFmpeg 以参数列表调用，不经过 shell；输入限制为本地文件协议。
- 上传文件限制 500MB，先用 FFprobe 识别类型再入库；素材下载限制 500MB。
- 错误信息不包含密钥；`/providers` 不返回配置值，`/settings` 只返回密钥后 4 位；设置写接口也受 Host 和 Origin 中间件约束。
- 字体只能是字体库里的文件名（`resources/fonts` 或用户导入的 `storage/fonts`）。
- 只接受发给本机地址（或 `allowed_hosts` 里配置的地址）的请求，写请求还校验 `Origin`，防止 DNS 重绑定和跨站请求。
- 支持恢复的 Provider 将已知远端任务 ID 写入 `ShotVisual.pending`，恢复时查询原任务。
- Host 和 Origin 校验无法验证调用方身份。跨信任边界提供服务时，需要在可信网络或带访问控制的网关后运行。


## OPC 渐进式演进方案

以下约定用于 [MVP](REQUIREMENTS.md)。沿用入口 → 服务 → pipeline → Provider/媒体与 core 的依赖检查，`scripts/check_layers.py` 为实际规则。Studio 是现有 React 工作台的电商向导，通过 FastAPI/CLI 共用服务。一般项目可继续使用原有编辑、归档和渲染入口。产品层新增能力集中于现有服务与库边界。

- **Video Compiler / EP01**：保留 `Renderer`、现有 `Project/Shot` 与 FFmpeg。编译输入包括项目快照、素材哈希、画布、语言、阶段参数。变体沿用复制机制后测量实际缓存命中；确认 cache key 对素材与构图参数充分敏感后再扩大复用。成片元数据记录修订、耗时、重渲镜头数、编码及输出哈希。
- **Product Consistency Engine / EP02–05**：扩展 `services/library.py` 保存 SKU、素材角色和授权修订；项目保存适度的可选快照，复用 `Asset`、`LookSubject` 与 BrandPack，便于旧项目载入和归档迁移。模板生成带角色的素材与镜头计划。独立商品层按目标画布 contain 或有边界地合成，AI 只生产场景，真实性规则在生成/批准边界生效。
- **Video Intelligence Engine / EP08、EP12**：复用 precheck、inspect、remedy 与 spend，汇总确定性媒体检查、可选视觉评分与人工结论。审批标识关联镜头/成片指纹。变体导出稳定标识以关联未来回写的曝光、点击与花费；推荐排序在数据有足够样本后评估。
- **批量执行 / EP06、EP09–11**：保留 `JobManager`、项目锁和本地持久化，扩展一个批次回执记录母版修订、规范化请求哈希和各项状态。先写受理记录再开始派生；失败保留已提交的项目和任务引用供核对。单进程锁原子更新预算和幂等记录，先预占再调用，供应商状态不明确时保留待核实余额。独立阶段区分受理、生成、审核、最终交付及失败/取消。已生成的输出和供应商任务以引用恢复。
- **兼容与部署**：新增业务字段采用可选值并覆盖历史 JSON、复制和归档往返测试；不改变项目路径或公开 v2 响应的现有字段语义。独立实例部署，平台接入通过 REST 轮询和已有 n8n 样例扩展。模型继续通过 Provider 规格和工厂选择。部署沿用 Windows/Docker 入口。

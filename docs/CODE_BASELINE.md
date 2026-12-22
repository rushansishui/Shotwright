# Shotwright 代码基线

## V2.0 规划静态基线（2026-12-22）

本次固定 GitHub main HEAD `45b6fa6a80cc3fcc6f840c8bc014e75f8c8de0d6`（2026-12-18 合并），`pyproject.toml` 声明 v1.0.2。只读核对远端仓库目录、Provider、商品/变体服务、配置及版本文档，未运行代码或真实模型。当前已有 Ollama 本地 LLM 适配、本地 faster-whisper ASR、FFmpeg 编译、SKU/母版、静态商品层、变体 aspect 和可选批次幂等、SQLite 工作区及已受理视频恢复。统一按任务的硬件调度、严格离线总策略、本地图像/视频生成及离线 TTS 仍为新增验证范围。详见 [算力适配计划](ADAPTIVE_COMPUTE_PLAN.md) 和 [差距矩阵](GAP_ANALYSIS.md)。

以下为原 2026-12-08 工作区的历史基线及当时测试记录，保留原始证据，不代表 v1.0.2 的最新实跑结果。

## 2026-12-08 历史记录

2026-12-08 本地分支 `main`，HEAD `8cae8e1d26e24861096d5a1eae529656f83ea90d`，与本地记录的 `origin/main` 一致。未 fetch，远程当前状态未核实。HEAD 无直接标签。Python 和 Web 声明版本均为 0.5.1。仓库根目录、两级父目录及仓库文件扫描未发现 AGENTS.md。开发约定依据 CONTRIBUTING.md、ARCHITECTURE.md、PROVIDERS.md、pyproject.toml 及 CI。

开始时的已修改文件为 README.md、README.en.md、docs/ROADMAP.md、examples/n8n/README.md、shotwright/api/routes/projects.py、shotwright/cli.py、shotwright/services/duplicate.py。未跟踪文件或目录为 CHANGELOG.md、docs/OPC.md、examples/n8n/shotwright-ad-variants.json、examples/opc/、shotwright/services/ad_variants.py、tests/test_ad_variants.py。以下以该工作区为基线，含广告变体原型；已提交能力可通过相对 HEAD 的差异识别。

## 目录与正常运行路径

| 目录 | 职责与证据 |
|---|---|
| `web/src`、`shotwright/desktop.py` | React + TypeScript 单页，通过 REST 使用工作台；桌面封装同一服务。入口 `web/src/App.tsx` |
| `shotwright/api`、`shotwright/cli.py` | FastAPI `create_app` 注册 v2 路由；CLI 提供 new、shot、render、translate、copy、spend、bench、doctor 等；工作区新增 `cmd_ad_variants` |
| `shotwright/services` | brief/storyboard 将诉求和文案转为镜头；visuals 处理素材/生成；editing、footage、transcribe 处理原片；library、archive、duplicate 管理复用；localize/publish 做版本和交付 |
| `shotwright/pipeline`、`shotwright/media` | `Renderer` 编排配音、镜头片段、拼接、字幕叠加及最终导出，FFmpeg/ffprobe 执行媒体处理 |
| `shotwright/providers` | `base.py` 定义能力和协议，`registry.py` 注册并按设置构造 Provider；类别含 LLM、ASR、TTS、素材、音乐、图像与视频 |
| `shotwright/core` | Pydantic 模型、项目文件存储、语言与平台、内容指纹；`ProjectStore` 用文件目录和原子 JSON 写入、进程内项目锁及素材哈希 |
| `tests`、`web/e2e`、`.github/workflows` | 模型、服务、Provider、REST、真实 FFmpeg、Chromium 流程及打包自动化；`scripts/check_layers.py` 检查依赖方向，当前登记 8 条例外 |
| `examples`、`resources`、`scripts` | n8n 示例、OPC 演示、字体和 Windows 打包辅助 |

`core/models.py` 中 `Project` 保存画布、语音、Look、素材、叠加层、镜头、费用与项目版本关系。`Shot` 保存台词、镜头时间和 `ShotVisual`；台词可由手写脚本或 LLM 分镜填入，配音或原声按镜头处理。`ShotVisual` 管理来源、引用、剪裁、首帧、生成候选 `Take` 与预算。`Asset` 是本地可渲染素材；`ReferenceAsset`、`LookSubject` 与 `Look` 提供主体设定和引用。`PendingTask` 保存需跟踪的供应商任务。新增 SKU 及授权修订可从现有库扩展。

`brief.normalize_brief/write_script` → `storyboard.generate_storyboard` → 素材绑定和 `readiness.confirm` → 镜头生成/选片 → `Renderer`。Provider 支持能力差异，需按 `services/model_rules.py` 和具体适配器核对时长、参考图、模式及分辨率。收费提交经 `providers/paid_task.py` 记录提交/轮询语义，无法确认结果时避免自动重复提交。项目和镜头现有预算以视觉生成成本估算为主，完整跨项目账单仍待建设。

`core/fingerprint.py` 与渲染阶段输入决定是否复用 voice、shot、assembly、final 等缓存；字幕、叠加层和拼接的下游失效仍会带来额外编码。`api/jobs.py:JobManager` 支持进程内执行、进度、取消、记录恢复；`routes/renders.py:start_render` 接受渲染幂等键，重启后的中断任务需核对。该机制不能直接为跨项目变体复制或批次预算提供事务保障。

`services/library.py` 提供 BrandPack / SubjectTemplate 复用，`brief.apply_materials` 与主体确认机制支撑商品广告，`inspect.score_asset/inspect_final` 提供有视觉 Provider 时的审查。工作区 `create_variants` 从商品广告母版复制，预先校验 1–20 条请求及语言文案，支持 REST 与 CLI；已审母版是当前流程约定，接口校验只要求商品类型和非空镜头。现有字段不含画幅补丁，且原型没有跨重试批次 ID。详见 [OPC 记录](OPC.md) 与 [差距矩阵](GAP_ANALYSIS.md)。

REST 以 `/api/v2` 提供项目、资产、分镜、设置、生成、渲染和发布。提交渲染返回任务 ID，并可轮询、取消、下载。`examples/n8n/shotwright-sample.json` 和工作区广告样例以 HTTP 节点调用；变体样例完整轮询及容器联跑待验证。

Docker Compose 默认仅绑定本机并持久化数据卷；Windows 支持本地启动和 PyInstaller 打包。`config.py:load_settings / Settings.provider_settings` 读取 TOML 及环境覆盖，`routes/settings.py` 提供设置入口；掩码与日志脱敏由设置和日志测试覆盖。配置文件可明文存储 Key，应限制文件权限、分离备份配置并在外部接入时加鉴权。Host/Origin/CORS 限制只提供本机边界。云 Provider 会接收调用所需素材或文本，须记录每种服务的外发内容。

## 技术债务和商业化风险

1. 商品真实性仍依赖人工确认、构图和模型能力，缺 SKU 级主素材保护及不可变审核证据。
2. 工作区母版复制失败可回滚部分错误，进程中断、重放和多项目额度共享需要批次记录；供应商返回不确定与费用估算差异需对账。
3. 变体文案影响口播时序，叠加层原有绝对时间可能导致 CTA 越界；画幅变更需验证裁切和字幕安全区。
4. 单机文件和进程锁适用于单实例，外部接入、权限和恢复必须演练；SECURITY.md 尚有模板文字。CONTRIBUTING.md 写 Python 3.11/3.12，当前 CI 实际是 3.11/3.13。
5. 实拍授权、模板和字体等素材权属，以及发行包 FFmpeg 与第三方许可，需要逐项审核。风险处置见 [商业化](COMMERCIALIZATION.md)。

## 实测记录

Windows 11，Python 3.12.10，FFmpeg 9.0.2。pytest 使用临时项目、假 Provider 或 HTTP mock 及真实 FFmpeg；E2E 通过本机服务并使用静音配音配置。没有以真实付费模型或客户素材发起任务。

| 检查 | 结果 |
|---|---|
| pytest | 515 通过，1 跳过，309.56 秒；跳过项为只在非 Windows 检查的 test_desktop_window.py:85 |
| Ruff lint / format / 分层 | lint 通过，171 个文件格式检查通过；分层通过，8 个已登记例外 |
| Web 构建 | TypeScript + Vite 通过 |
| Playwright Chromium | 14 通过，36.1 秒；Windows 本地服务日志出现间歇性 WinError 10054，套件退出码 0 |
| 本地 Benchmark | 3 镜 draft 冷渲染 8.04 秒，改单镜 5.36 秒，重渲 1/3，复用 4/9；CLI 写出 report.json、report.md 和 sample.mp4。首个报告读取命令漏了时间戳子目录，随后找到实际报告。复跑退出码 0，冷渲染 8.35 秒、改单镜 3.07 秒，镜头及阶段计数一致 |
| 未运行 | CI 的 Ubuntu/Python 矩阵、Windows 安装包实装、Docker 恢复、容器 n8n 全流程、真实模型/授权商品真实性验收 |

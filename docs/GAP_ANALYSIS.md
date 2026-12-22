# 商业化差距矩阵

> 2026-12-22：以下 EP01–12 的旧状态和 71 人日估算为历史记录。V2.0 当前剩余工作及新专项见文末，不把原估算作为现阶段工期。

以 2026-12-08 的工作区为准，含尚未提交的广告变体原型。测试列表示已有覆盖，本轮实跑结果见 [代码基线](CODE_BASELINE.md)。人日含实现、测试及文档，按一个人全职投入估算；不确定项约 ±30%，同一行中的依赖为可开工前置或集成前置。

| 编号 | 状态 | 代码证据 | 测试覆盖 | 已知差距及改进 | 依赖 | 人日 | 验收 | 优先级 |
|---|---|---|---|---|---|---:|---|---|
| EP01-01 | 部分实现 | `pipeline/render.py:Renderer`、`core/fingerprint.py`、`services/bench_local.py` | test_render、test_bench_local、test_quality | 全局字幕和叠加层仍有 final 编码；先输出指纹/阶段统计，保留现有 fallback | EP03、EP07 输出契约 | 4 | 冷渲染 3 镜，改单镜重渲 1 镜；MP4/SRT/清单可追溯 | P0 |
| EP02-01 | 部分实现 | `core/models.py:Asset,ReferenceAsset,LookSubject`、`core/store.py:ProjectStore.add_asset`、`services/library.py:Library` | test_models_store、test_library | 有项目素材和主体库；缺 SKU、修订、权属和角色；以库层扩展，投影到项目素材 | 无 | 8 | 重复导入去重，修订可追查，非法或缺必填输入被拒绝 | P0 |
| EP03-01 | 部分实现 | `services/readiness.py:confirm`、`services/brief.py:apply_materials`、`services/inspect.py:score_asset` | test_consistency、test_readiness、test_subject_images | 参考图和评分只能辅助；商品镜用实拍或独立商品层，记录来源并阻断重绘 | EP02、EP05 | 10 | 预设故障样本全部拦截，交付中关键货品、Logo 错误为零 | P0 |
| EP04-01 | 部分实现 | `services/library.py:BrandPack,Library`、`api/routes/library.py:register` | test_library | 已有复用包；补修订快照、词表与试点审核字段 | EP02 导入约定 | 4 | 更新库中的品牌包后旧项目可复现；禁用词有错误位置 | P0 |
| EP05-01 | 部分实现 | `services/brief.py:normalize_brief,write_script`、`services/storyboard.py:generate_storyboard`、`docs/BRIEF_TEMPLATES.md` | test_brief_flow、test_storyboard_subtitles | 已有诉求模板和分镜；增加可列举的版本化商品模板、证据和镜头角色 | EP02、EP04 | 5 | 固定输入生成含商品约束的可编辑母版，缺必填明确失败 | P0 |
| EP06-01 | 部分实现 | 工作区 `services/ad_variants.py:AdVariants,create_variants`、`services/duplicate.py:duplicate_project` | 工作区 test_ad_variants；test_duplicate、test_batch | 已有 1–20 项复制及异常回滚；缺批次修订、重试去重及画幅字段；从原型演进 | EP05；联调 EP07/09 | 6 | 8 项独立可编辑，重放稳定，部分失败可恢复 | P0 |
| EP07-01 | 部分实现 | `services/localize.py:create_language_version`、`core/platforms.py`、`services/publish.py:build_pack` | test_languages、test_publish | 语言版本及平台预设已有；补变体画幅、CTA 锚点和尺寸检查 | EP05 模板角色、EP06 补丁契约 | 7 | 中英 × 双画幅，SRT、CTA、货币与安全区正确 | P0 |
| EP08-01 | 部分实现 | `services/inspect.py:inspect_takes,inspect_final`、`services/precheck.py`、`services/remedy.py` | test_quality、test_precheck、test_spend_remedy | 检查和补救建议已有；补按修订保留审批、结构化缺陷和最终输出复核 | EP03、EP07 | 6 | 关键缺陷阻断、修改后审批失效、人工路径可用 | P0 |
| EP09-01 | 部分实现 | `api/jobs.py:JobManager.submit,_restore`、`providers/paid_task.py`、`services/cost.py:estimate_render_cost` | test_jobs_ffmpeg、test_quality、test_ai_providers | 有单机任务、渲染幂等、持久化记录及收费任务恢复语义；补批次预算、明细和中断核对 | EP06 批次契约 | 9 | 抢占同一预算不超额，重启不重复扣费，取消不发新请求 | P0 |
| EP10-01 | 部分实现 | `api/routes/projects.py:create_ad_variants`、`api/routes/renders.py:start_render,get_job`、`cli.py`、`examples/n8n` | test_api、test_ad_variants；完整 n8n 联跑待验证 | 复用 v2 API，补稳定回执、轮询/取消、错误分支和 OpenAPI 示例 | EP06、EP09 | 5 | 隔离实例中 n8n 空跑、实渲染、重放、超时及取消有证据 | P0 |
| EP11-01 | 部分实现 | `api/app.py:create_app`、`config.py:Settings`、Dockerfile、docker-compose.yml、scripts/freeze.py | test_settings_api、test_logs、test_serve_port、test_desktop；真机/恢复待验证 | 默认本地主机边界；试点补单实例安全接入、凭据隔离、备份恢复与分发清单 | EP09 日志、EP10 接入 | 6 | 备份恢复完整，试点数据隔离，服务日志脱敏 | P0 |
| EP12-01 | 部分实现 | `services/publish.py:PublishPack`、`services/spend.py` 为输出和制作成本基础；营销回写未实现 | test_publish、test_spend_remedy；营销回写无 | 先导出稳定变体 ID，随后按归因窗口导入聚合数据 | EP06、EP07、EP10 | 1 + 6 | 导出可关联；CSV 可幂等回写并显示缺失数据 | P0 标识 / P1 回写 / P2 平台连接 |

P0 合计 71 人日；P1 回写另计 6 人日。试点夹具、跨模块联调、质量复核和交付预留见路线图。


## V2.0 算力差距（2026-12-22 静态核对）

基线 main `45b6fa6`，v1.0.2。代码存在不等于商业验证；本轮未运行源码测试或真实推理。SW-01–06 已有实现证据，SW-07 部分具备 aspect 字段、CTA 时序待验证。SQLite/任务中心/系统诊断已演进，旧差距不应全部重做；实际剩余任务见 [Backlog](BACKLOG.md#v20-剩余-opc-工作)。

| 专项 | 当前状态与证据 | 缺口 / 验收 |
|---|---|---|
| EP13 | 部分：系统管理/诊断已有 FFmpeg、磁盘和 SQLite；ASR 已支持 device | 统一 CPU/GPU/RAM/VRAM/模型能力探测，失效和缺资源处理 |
| EP14 | 部分：`providers/llm/openai_compat.py` 含 Ollama、模型探测和兼容协议 | 真实量化模型结构化输出、CPU 时间/内存、离线文案质量 |
| EP15 | 部分：Pillow、商品静态层、faster-whisper；`image_gen/openai_images.py` 是收费 HTTP 接口 | 可选本地生图、离线双语 TTS、真实图片质量/资源测试；网络服务不得误标离线 |
| EP16 | 部分：现有 FFmpeg 和镜头缓存支持确定性编译 | 从授权商品及本地模型输出生成合格广告；本地生成式视频 Provider 尚待限时试验 |
| EP17 | 新能力：已有通用视频协议与多个云 Provider，ASR CUDA 不等于视频 GPU 运行时 | 选一个 GPU 参考后端，真实工作流约束、进度/取消、显存/模型兼容 |
| EP18 | 部分：Provider 可配置、付费确认及任务恢复 | 严格离线总策略、分任务路由、网络边界、预算与解释、显式跨端回退 |
| EP19 | 部分：ASR 有本地下载/缓存、Ollama 可发现本机模型 | 模型清单、许可/哈希校验、统一下载授权/离线导入及资源约束 |
| EP20 | 部分：`services/bench_local.py` 等已有编译、质量基准和费用记录 | GPU/CPU/云统一端到端通过成本、人工耗时、能耗、峰值内存、真实设备/模型测试 |

具体研发任务 LC-01–08、依赖及新估算以 [Backlog](BACKLOG.md#本地算力研发任务) 为准，不与历史 71 人日相加。

## V2.1 差异化待验证项

本次仅补充战略和验收，不声称新增代码能力已完成。已有商品修订/变体与本地编译能力继续复用；生产证据、客户价值和生态差距通过现有任务验证。

| 差距 | 对应任务 | 证据与放行 |
|---|---|---|
| 跨批次商品资产和模板的实际复用价值未验证 | M-01 / LC-05 | 第二批实际或标明模拟；重复录入、镜头复用、商品及审查指纹；导出和版本变更可恢复 |
| 生产知识未形成客户可控的完整证据链 | M-02 / LC-06 | 设备/模型/耗时/成本/审核等本地最小回执、错误与返工；没有默认遥测、未经批准跨客户使用或训练 |
| 业务适配和退出能力需实测 | M-03 / LC-06/07 | 稳定任务和资产 ID、接口复用、开放资产导出及还原；先一个真实接口需求，避免提前建设通用集成平台 |
| 低价云模型情景下的客户价值及付费复用未知 | M-04 / LC-07 | 同质对照与敏感性分析，实际付费和后续批次需求、支持工时记录；无法测量即标待验证 |

上述条目只补足已有 P0 验收与试点报表。完整行业模板、伙伴连接器和自动策略学习均为条件式 P1/P2，另行估算；不与原 71 人日或 LC 人日再次叠加。详见 [Backlog](BACKLOG.md#v21-差异化验收与后续任务)。

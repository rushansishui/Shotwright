# 自适应算力引擎（Adaptive Compute Engine）研发规划

2026-12-22 · V2.0 产品规划配套设计；以下为待实施的候选架构和验收门槛，不是已有运行时或性能承诺。

## 1. 最新工程基础与复用

基于 main `45b6fa6` 静态核对：`pyproject.toml` 版本 1.0.2；`providers/llm/openai_compat.py` 已注册本地 Ollama、探测本机模型和 OpenAI 兼容 LLM；`providers/asr/faster_whisper.py` 已有本地 ASR 与 CPU/CUDA 配置、模型缓存；`providers/base.py` 与 `registry.py` 定义扩展协议。现有 `image_gen/openai_images.py` 是收费语义下的 HTTP 图像接口，不能直接当作无费离线后端；视频 Provider 主要为远程服务。现有 Edge TTS、素材/音乐检索等依赖网络，不代表完整离线。

`services/product_ads.py` 已有 SKU 修订、商品母版与背景合成，`services/ad_variants.py` 已有 aspect 字段及可选批次幂等记录；参考 [演示](../examples/opc/README.md)。透明商品层目前为静态场景图，CTA 时序锚点、跨批次预算和真实客户验收仍有缺口。镜头级缓存/FFmpeg、工作区 SQLite、任务中心恢复和诊断继续复用；不把历史 0.5.1 基线当成现在的实现状态。

## 2. 统一逻辑架构

```mermaid
flowchart TD
    U["Studio UI / REST / CLI"] --> S["现有项目、商品、镜头、审核与批次服务"]
    S --> P["任务计划与策略 / Adaptive Compute"]
    P --> R["Provider 注册表 + 能力与资源声明"]
    R --> C["本地 CPU worker"]
    R --> G["可选 GPU worker / ComfyUI"]
    R --> D["云端自托管 worker / 已授权云 API"]
    P --> X["现有任务中心与 SQLite 账本"]
    C --> A["Asset / Take + 来源与回执"]
    G --> A
    D --> A
    A --> F["Video Compiler / FFmpeg 缓存"]
    F --> V["Product Consistency + 审批 / Intelligence"]
    V --> O["MP4 / SRT / 交付清单"]
```

保持依赖方向（入口 → 服务 → 渲染/Provider → 核心）。执行策略为服务层的纯决策逻辑，Provider 封装具体运行时；重型/不可信推理组件由受限子进程或用户授权的服务承载，不把 PyTorch/CUDA 或模型大文件变成核心必需依赖。先复用现在的本地服务协议，不建分布式平台；云端先单实例扩展。

建议新增的数据契约（命名可在实现 PR 确认）：

| 契约 | 最小字段 |
|---|---|
| ComputeProfile | os/arch、CPU 指令集与核数、可用 RAM、磁盘、GPU 后端/显存、硬件与驱动探测状态、已安装运行时和模型、探测时间 |
| ModelManifest | 模型/量化/运行时版本、来源、校验值、磁盘和 RAM/VRAM 估算、任务能力、语言/画幅/分辨率/时长、许可及外发要求 |
| ComputePolicy | deployment（pc_cpu/pc_gpu/cloud）、mode（offline/economy/balanced/quality）、允许设备/网络/供应商、预算币种与上限、最长等待时间、质量门槛、并发限制 |
| ExecutionPlan | project/shot/task/batch ID、输入修订、候选与选中后端/理由、模型参数、资源估算、预计费用/时间、许可状态、是否批准回退 |
| ExecutionReceipt | 计划 ID/幂等键、实际运行时/设备/模型/种子及参数、输入输出指纹、资源峰值/耗时、已确认/未知费用、失败/回退原因、审核状态 |

模型与运行时版本或参数变更应触发对应生成阶段指纹变化；缓存命中记录生成来源，旧已确认资产仍可复用。随机模型不能承诺跨后端像素级复现，输出文件、参数及审核指纹要可复查。

## 3. 按任务选型与交付分级

候选技术依据主项目文档选取；需固定版本、确认兼容性/模型使用条款并在机器上测量，未经验证不设置为默认。

| 任务 | CPU 目标 | GPU/云选项 | 当前状态 / 放行 |
|---|---|---|---|
| 文案、提示词、分镜、翻译 | 复用 Ollama/OpenAI 兼容；候选 1.5–4B 量化指令模型；32GB 机器可评估 7–8B | 同协议 GPU/云 LLM | 已有接入，结构化 JSON、商品声明约束、离线质量待实测 |
| ASR 与字幕 | faster-whisper CPU int8、已有时间戳与 FFmpeg | faster-whisper GPU、云 ASR | 已有本地路由；离线模型缓存与资源门槛待验 |
| 配音 | 候选离线 TTS（Piper/Kokoro 或其他经许可审核的中/英语音）；许可不符时导入授权录音或静音草稿 | 兼容 GPU TTS/经批准云 TTS | 新后端；最终有声交付须实际核验发音和授权，不以静音充数 |
| 商品图片处理 | Pillow/OpenCV/ONNX Runtime 候选；裁切、安全区、透明层合成；保留原始 SKU 像素 | GPU 加速可选 | 基础静态合成已有；自动抠图为候选，不能默许商品失真 |
| 生成式 AI 图片 | **P0 实验与验证**：OpenVINO GenAI CPU 或 stable-diffusion.cpp 二选一优先，轻量 SD1.5/LCM 类模型、低分辨率低步数、静物背景 | ComfyUI/兼容 GPU 或已批准云生图 | 现有收费接口不是本地能力；目标真实本地生成背景 PNG，失败回退授权图片/底色 |
| 确定性动态视频 | **P0 交付**：实拍、AI/本地图、Ken Burns、裁切、平移、淡入淡出、图层与字幕合成 | 可选硬件编码 | 已有 FFmpeg 部分路径；补规格、质量、批次与时序验收 |
| 生成式 AI 视频 | **P0 限时实验**：stable-diffusion.cpp 可用的小型量化短视频模型候选，如 Wan 2.1 1.3B；记录是否纯 CPU、完整编码/解码及峰值内存。先做低分辨率 2–4 秒短场景，不做长片保证 | P1 ComfyUI 上选择兼容显存的轻量视频模型；云使用已接入 Provider | 新能力，CPU 跑不动、太慢或质量不足也要记录；明确区分 AI 图片运镜与真正生成式视频 |
| 商品/成片检测 | 来源哈希、版式/字幕/尺寸规则 + 本地轻量视觉候选 + 人审 | 可选模型审查 | 既有评分和人审，无法核实的自动判定不能变成自动批准 |

候选技术参考：
- [Ollama 结构化输出](https://ollama.com/blog/structured-outputs)；先复用原有兼容接口和 Pydantic 校验，是否采用原生 schema 由兼容性测试决定。
- [OpenVINO GenAI 文生图示例](https://docs.openvino.ai/2026/openvino-workflow-generative/inference-with-genai.html)（示例支持 CPU 设备；不代表目标 PC 延迟）。
- [stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp)（候选图片及视频推理运行时；模型兼容和实际 CPU 性能需核验）。
- [ComfyUI 开发文档](https://docs.comfy.org/development/overview)（可选工作流服务；本地部署及节点许可、外部网络行为需单独确认）。

禁止把生成式视频模型的可加载当成可商用。P0 真视频实验限定 3 工程人日；若在参考 32GB CPU PC 无法在客户确认预算时间内完成有效样本，标为实验/暂缓；仍可使用同 SKU 的确定性视频完成试点。GPU/云端能力同样经过可用性门槛再发布。

## 4. 硬件验证矩阵（选取真实机器，非最低配置承诺）

| 配置组 | 先测什么 | 放行原则 |
|---|---|---|
| CPU-A：8GB RAM、无独显 | 模板/实拍合成、低资源缓存、手写/轻量文本路径 | 不因模型未安装或资源不足阻塞已有基础出片 |
| CPU-B：16GB RAM、无独显 | 轻量 LLM、ASR/TTS、512 级生图、30 秒成片、串行推理 | 首批 CPU 完整工作流目标；生成图片耗时和质量达到客户阈值才开放 |
| CPU-C：32GB RAM、无独显 | 更大 LLM、生图对比、纯 CPU 真短视频实验 | 记录实际耗时、资源、电量、失败原因；不承诺默认支持真视频 |
| GPU-A：8GB VRAM、16–32GB RAM | 本地 LLM/图像、可加载的视频模型筛选 | 检查驱动/显存不足，不支持的模型在开始前阻断 |
| GPU-B：12–16GB VRAM、32GB RAM | 图生/文生短视频、工作流与回退 | 实测确认模型与分辨率组合；不承诺所有模型 |
| 云端参考实例 | CPU 或 GPU VM，或已批准 API；独立存储/账本 | 同一项目可部署，访问鉴权，资源与费用可追踪 |

所有组记录 CPU 型号、指令/线程、OS/驱动、RAM/VRAM、可用磁盘、输入修订、运行时/模型及实际执行设备；纯 CPU 测试要禁用 GPU/NPU 加速。iGPU/NPU、macOS、AMD/Intel GPU 为后续独立兼容性验证，而非默认列为支持。

## 5. 决策、运行与安全

1. 先查授权素材、批准输出与缓存；已有商品镜尽量不重生成。判断任务是否必须使用生成式模型；需要商品真实像素时只允许匹配保护规则的方案。
2. 根据能力清单过滤：设备/模型/许可、RAM/VRAM/磁盘、网络、画幅/时长、截止时间、预算、质量门槛；输出选中后端及解释。
3. 严格离线时只运行本地模型与资产，禁用 Edge TTS、素材库、云 LLM、云视觉、远程音乐等外部调用；缺模型提供离线导入和本地模板/录音替代。模型下载是独立的用户授权步骤，不混入任务执行；没有下载完成不得标记可用。
4. 省钱模式默认优先本地素材/CPU；均衡模式优先本地可用 CPU/GPU，只有用户选用且审批后才触发远程；质量模式也不得绕过预算和数据权限。失败时按已批准路径择可用本地方案，禁止默默发起付费请求。
5. 首版限制重型本地任务并发为 1，允许配置 CPU 线程上限和内存/磁盘保护；进程退出、超时、取消、资源不足时保留可恢复任务记录与已成功资产。外部供应商已受理但结果未知时保持待核实，不重提。
6. 权重管理包含下载体积提示、来源/版本/校验值、商业授权确认、缓存位置、离线导入、模型移除时确认，不删项目素材；不要自动执行远程代码或未知 ComfyUI 自定义节点。对外接口鉴权、隔离客户资产和密钥；诊断/回执脱敏。

## 6. 验收及研发任务

详细任务编号见 [Backlog](BACKLOG.md#本地算力研发任务)，时间以 [路线图](ROADMAP.md#opc-90-天交付计划) 为准。至少完成真实 CPU 本地 LLM 与本地图片实验、确定性视频的端到端跑通、断网验收；CPU 真生成式视频实验有独立 go/no-go 记录；GPU/云端以同一任务契约接入，不因后端不同复制业务服务。各档位用 [算力与生产成本基准](../BENCHMARK.md#算力与生产成本基准) 统一测量，生成能力未达到门槛则标明不可用。

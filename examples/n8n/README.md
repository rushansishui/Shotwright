# Shotwright × n8n 演示

手动开始 → 创建虚构冷萃咖啡示例项目 → 提交样片 → 每五秒查询进度 → 输出项目、MP4 和字幕地址 → 下载 MP4。

使用 Shotwright [v1.0.1](../../README.md#工作区与升级) 并开启 SQLite 后，可在「工作区 → 任务中心」按项目名或任务 ID 查找 n8n 提交的渲染任务。工作流仍通过 API 轮询进度。

## 使用

1. 在 Shotwright 项目目录运行 `shotwright serve`，确认终端显示的服务地址。默认地址为 `http://127.0.0.1:8000`。
2. 在 n8n 的工作流菜单选择 Import from File，导入 `shotwright-sample.json`。
3. 打开“连接设置”节点，将 `baseUrl` 改为 n8n 能访问的 Shotwright 地址。地址末尾不要加 `/`。可将 `language` 改为 `en-US`。
4. 执行整个工作流。在“成片地址”节点查看 `projectUrl`、`videoUrl` 和 `subtitlesUrl`。在“下载 MP4”节点的二进制输出中查看或下载 `video`，也可以将它交给后续的存储节点。

## 网络连接

n8n 与 Shotwright 直接运行在同一台电脑时，使用 `http://127.0.0.1:8000`，端口按实际启动输出填写。

n8n 运行在 Docker Desktop 中、Shotwright 运行在 Windows 宿主机时，使用 `http://host.docker.internal:8000`。Shotwright 需通过 `shotwright serve --host 0.0.0.0` 监听容器可达的地址，并在 `config.toml` 的 `[app]` 中将 `host.docker.internal` 加入 `allowed_hosts`。保留已有白名单条目，并确保防火墙允许该连接。成片链接中的主机名是容器使用的地址，在电脑浏览器中可替换为 `127.0.0.1`。

n8n Cloud 需要可访问的服务地址。演示优先使用本地 n8n，远程部署需自行配置访问鉴权。

## 行为与限制

- 每次完整执行都会新建一个示例项目。写请求没有自动重试，避免请求超时后重复提交。
- 使用 `sample: true`、`confirm_charge: false` 和 `quality: draft`。现有样片模式禁止收费 AI 画面生成，示例项目自带程序绘制的插画。
- 渲染仍需要 Shotwright 的本地运行依赖，例如 FFmpeg，配音受当前 TTS 配置与网络影响。
- 失败或取消时，检查节点显示具体原因。查询达到120次后停止等待，实际渲染可能继续，可在 Shotwright 页面查看。
- HTTP 请求失败会直接结束流程。服务重启后，进程内任务状态可能丢失。已完成成片可在项目页面查找。
- 此示例用于验证接口编排。商品资料输入、审批、持久化任务与防重复请求可在后续流程中加入。

## 验证情况

已用 Docker 中的 n8n 2.43.5 导入并执行完整工作流，确认「下载 MP4」节点收到 `video/mp4` 二进制输出。联调使用独立的 Shotwright 临时项目目录和静音配音。

## 批量商品广告变体

现有示例可作为每条变体的渲染流程。先按 [OPC 演示](../opc/README.md) 准备母版项目和 JSON 请求，再按下列步骤组装父流程。

1. HTTP Request 节点将请求发到 `POST /api/v2/projects/{母版ID}/ad-variants`。Body 选 JSON，填入批次对象。关闭创建节点自动重试。
2. Split Out 节点拆分 `variants`，再用 Loop Over Items 按每批 1 条调用子流程。传入当前项的 `id` 和 Shotwright 的 `baseUrl`。
3. 在子流程中把现有「创建示例项目」换成子工作流触发器，使用输入的项目 ID 调用「提交样片渲染」。配置固定渲染参数和 `Idempotency-Key`，例如 `opc-draft-v1`。幂等键在项目内生效，调整渲染参数或开始下一轮修改时用新键。
4. 子流程沿用等待、轮询和下载节点。使用 `GET /api/v2/projects/{id}/spend` 取回该条广告的费用统计。失败项保留项目 ID 和渲染任务 ID，可单独处理。

渲染状态和下载路径的响应结构与现有样片相同。父流程的变体 POST、渲染与下载可用同一份 [Python HTTP 演示](../opc/demo.py) 验证。

也可直接导入 [批量变体提交工作流](shotwright-ad-variants.json)。在「连接设置」填写服务地址、母版 ID，并把演示导出的批次对象粘贴到 `manifest`。末节点返回每条草稿渲染的任务 ID 和项目 ID，可交给下游轮询 `GET /api/v2/renders/{任务ID}`。此工作流在提交阶段结束。需要将轮询和下载纳入同一次执行时，可按上面的父子流程步骤接入。

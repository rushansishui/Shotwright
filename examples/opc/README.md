# 商品广告批量生产演示

脚本以仓库自绘的虚构冷萃咖啡样片为母版，制作中文通勤版和英文广告版。两条成片使用同一组商品插画，输出 MP4、SRT 和花费 JSON。默认使用静音配音进行离线验证。加上 `--voice edge` 可通过联网 Edge TTS 合成中英文配音。

使用 Shotwright [v1.0.1](../../README.md#工作区与升级) 时，可在服务地址后加 `/#/workspace`，进入「任务中心」查看渲染进度、执行记录和成片。

## 运行

在工程根目录安装 Shotwright 并确认 FFmpeg 可用。分别在两个 PowerShell 窗口运行下面的命令。服务启动时会显示实际端口。

```powershell
$env:SHOTWRIGHT_STORAGE = Join-Path (Join-Path $env:TEMP ("shotwright-opc-" + [guid]::NewGuid())) "projects"
$env:SHOTWRIGHT_DATABASE_MODE = "on"
python -m shotwright --config config.e2e.toml serve --port 8874
```

```powershell
python examples/opc/demo.py --base-url http://127.0.0.1:8874 --output storage/opc-demo
```

输出目录须为新目录。脚本也保存 `variants.json`，其中的镜头与叠加文字 ID 绑定终端打印的母版项目。可将同一请求交给 CLI 或 n8n 重现创建过程。

```powershell
$env:SHOTWRIGHT_STORAGE = "<服务使用的项目目录>"
python -m shotwright --config config.e2e.toml ad-variants <母版ID> storage/opc-demo/variants.json
```

## 使用授权商品素材

在 Shotwright 新建「商品广告」，录入卖点、限制和目标受众。上传获授权的实拍或商品图，设为商品参考，绑定已审核的素材到镜头并确认全片设定。审核 AI 镜头时可先选关键帧、定稿后锁定镜头。通过 `GET /api/v2/projects/{id}` 获取正式母版的镜头和叠加文字 ID，用审核通过的口播、标题、价格和 CTA 组装批次请求。核对各市场的发音、商品细节与字幕，并检查目标语速下售价和 CTA 的出现时间。

修改成片时，用 `PATCH /api/v2/projects/{id}/shots/{shot_id}` 改相应镜头，再提交一次渲染。语音和镜头阶段是否复用可从任务的 `result.stages[].reused` 查看。

## 首批 SKU 母版接口

在已启动的本地实例上使用 `/api/v2`。先将获授权的主图或视频上传到一个源项目。SKU 勿使用带空格的显示名称，`sku` 使用可作标识的字母、数字、下划线或连字符。

| 操作 | 请求与结果 |
|---|---|
| 上传素材 | `POST /projects/{source_id}/assets`，multipart 字段 `file`，取响应 `id` |
| 登记 SKU | `POST /projects/{source_id}/library/skus`，传 SKU、名称、授权说明及素材 ID，取 `revision`。相同内容和元数据复用修订，内容不同创建新修订 |
| 查找 SKU 修订 | `GET /library/skus/{sku}`，返回可供其他项目引用的修订 |
| 选品牌 | 从 `GET /library/brands` 选择品牌包，或用 `POST /library/brands` 建立品牌 |
| 创建母版 | 在空白项目上调用 `POST /projects/{master_id}/product-master`，传 SKU 修订、品牌、卖点和 CTA |
| 创建变体 | `POST /projects/{master_id}/ad-variants`，可传 `Idempotency-Key` 请求头和变体 `aspect` 字段，拿到项目 ID 后按常规流程渲染 |

SKU 请求示例：

```json
{
  "sku": "MUG-01",
  "name": "旅行杯",
  "rights": "品牌已授权用于本次试点",
  "assets": {"primary": "主素材ID", "detail": "细节素材ID"}
}
```

母版请求示例：

```json
{
  "sku": "MUG-01",
  "revision": "<SKU 接口返回的修订>",
  "brand_id": "<品牌包 ID>",
  "template": "product-display-v1",
  "selling_point": "轻巧好带",
  "price": "¥29",
  "cta": "马上了解"
}
```

商品展示模板通过离线分镜生成商品展示、卖点和 CTA。主素材必填，缺少细节素材时复用主素材。母版保留 SKU 修订、授权说明、品牌快照和商品镜头的素材哈希。商品镜以完整显示模式渲染，丢失或修改原始文件会阻断渲染。商品镜静态图保持完整画面，视频复用原始画面。品牌 Logo、售价和 CTA 作为独立叠加层。CTA 当前由整片叠加层承载，按镜头锚点和目标市场时序的适配留在 SW-07。

同一母版上用相同的键和请求重试会返回同一批次及项目 ID。请求不同返回 409。未完成批次若母版仍为原修订，可以用原键续作；若母版已更新，先核对已创建的项目，再用新键提交。未提供键时沿用原有复制及失败回滚行为。CLI 可以用相同的键查询或恢复批次：

```powershell
python -m shotwright --config config.e2e.toml ad-variants <母版ID> <清单路径> --idempotency-key trial-mug-01
```

批次幂等覆盖项目派生。渲染提交使用现有渲染幂等键，批次级付费额度仍由后续任务实现。

## 商品透明层与成片审核

- 在母版请求中填 `background`，或使用 `PUT /api/v2/projects/{id}/product-background` 提交 `{"asset_id":"场景图片ID"}`。可选择项目内已确认的本地图片或已生成的图片，素材记录保留来源。传 `null` 清除场景。透明商品图等比完整合成，场景缺失、内容不匹配或未选时使用镜头底色。实拍视频和不透明商品图保持原有完整显示路径。合成和回退都在本地完成。
- 场景生成沿用已有素材生成入口和 Provider 配置。可以在独立场景镜生成素材，审核后显式绑定背景。首批合成接受静态图片，场景视频合成尚未接入。
- 渲染后调用 `PUT /api/v2/projects/{id}/renders/{render_id}/product-review`。请求包含 `reviewer` 和以受保护镜头 ID 为键的 `shots`，每条提供 `verdict`（`pass` 或 `reject`）及 `note`。逐镜检查商品身份、包装、Logo 和价格。所有镜头均通过后才返回 `approved: true`。
- 用同路径的 `GET` 读取审核记录。记录绑定项目修订和 MP4 的 SHA-256。项目或成片变化时，旧记录的 `current` 为 false，交付方须同时检查 `approved` 和 `current`。审核记录保存在渲染目录，现有普通下载接口仍可供审片使用。

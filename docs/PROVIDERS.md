# 新增一个 Provider

以新增一个素材库为例，其他类别（`llm`、`tts`、`stock`、`video_gen`、`image_gen`、`music`、`asr`）步骤相同，只是实现的协议不同（见 `shotwright/providers/base.py`）。

## 1. 新建文件

`shotwright/providers/stock/pixabay.py`：

```python
from pathlib import Path

from shotwright.providers import registry
from shotwright.providers.base import ConfigField, ProviderError, ProviderSpec, StockCandidate


class PixabayStock:
    def __init__(self, settings: dict[str, str]):
        self.api_key = settings["api_key"]   # 必填字段已由注册表校验
        self.proxy = settings.get("proxy")   # 全局代理会自动传入

    def search(self, query: str, *, aspect: str, min_duration: float, limit: int) -> list[StockCandidate]:
        ...  # 调用接口，失败时抛 ProviderError（消息展示给用户，不能包含密钥）

    def download(self, candidate: StockCandidate, output: Path) -> Path:
        ...  # 下载到 output（可改扩展名），返回实际路径


registry.register(
    ProviderSpec(
        kind="stock",
        id="pixabay",
        name="Pixabay",
        fields=(ConfigField("api_key", "API Key", required=True, secret=True),),
        docs_url="https://pixabay.com/api/docs/",
    ),
    PixabayStock,
)
```

## 2. 登记模块

在 `shotwright/providers/registry.py` 的 `_BUILTIN_MODULES` 中加一行：

```python
"shotwright.providers.stock.pixabay",
```

## 3. 配置

```toml
[providers.stock.pixabay]
api_key = "..."
```

如需设为默认，在 `[defaults]` 中写 `stock = "pixabay"`；也可以只在某个镜头的 `visual.provider` 中指定。

## 4. 测试

参考 `tests/conftest.py` 中的 `FakeStock`：用离线的假实现测试上层逻辑，真实接口的解析逻辑用录制好的响应 JSON 做单元测试，不要在测试里访问网络。

## 约定

- 网络请求使用 `httpx`，设置超时，支持 `proxy`。
- 下载要限制文件大小。
- 收费服务设置 `paid=True`。
- 只把可公开的信息（作者、来源页面、授权）放进 `StockCandidate.meta`。

## 可选扩展的兼容性目标

以下为拟议约定，当前仍按上文注册内置 Provider。先用一个有明确使用场景的适配器验证接口。

- 清单声明唯一 ID、版本、兼容的核心和接口版本、任务类型、配置格式、数据流向、联网与费用需求。默认关闭，不自动下载或安装。
- 加载前检查兼容范围、来源和显式启用状态。标识重复或版本不兼容时跳过并说明原因。进程内代码拥有进程权限，只加载可信实现。
- 扩展通过公共服务读取项目快照并交回候选结果，不直接写 SQLite。核心统一执行[算力选择约束](ADAPTIVE_COMPUTE_PLAN.md)、预算、审核和任务恢复。
- 契约测试应覆盖缺失、冲突、异常退出、升级和卸载。移除扩展后，基础编辑、已有成片读取和公共构建仍可用。

## 上传视频分析

在服务设置中开启「短视频整段分析」（配置文件 [app] 下 whole_short_video，默认关闭）后，时长不超过 60 秒且大小不超过 7,000,000 字节的 MP4 会连同音轨发送给视觉服务。模型需要支持 video_url 内嵌 MP4 数据。请求失败时可关闭此选项后重新分析。

超过 60 秒的视频始终在本机检测切镜，长镜头定时补帧，最多发送 24 帧。开启整段分析时其他不符合条件的视频也按此方式处理。关闭时短视频取 20%、50%、80% 三帧。

## 分镜并发

一键生成和渲染补画面默认每个视频同时处理 3 个镜头。在配置文件的 `[app]` 中设置 `shot_concurrency = 1` 可恢复串行。服务级 `ai_concurrency` 仍限制所有项目的 AI 图片和视频调用。设置项目预算时逐镜处理。开启尾帧衔接后，未指定独立首帧的 AI 视频镜头等待前一镜完成。停止时已启动的镜头会继续完成，可能产生费用。

## 成片后台核查

网页提交的正式渲染完成后即可播放、下载视频。配置视觉模型后，后台按镜头抽帧，每 6 帧一批，核查状态和问题保存在对应成片记录中。核查失败不影响视频下载。草稿跳过核查。命令行直接渲染仍同步返回检查结果。

## 多语言成片体检

渲染前体检在本机检查启用的片头、大标题、镜头小标题、字幕和文字叠加。点击镜头提示可定位到分镜，确认品牌名后可以继续导出。检查按文字系统判断，无法区分同用拉丁字母的英语和法语，也不识别原片、包装或图片里的文字。

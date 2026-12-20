# Codex Token Panel

在 Windows 版 Codex 的「帮助」菜单旁，点开 **Token 用量**，就能查看剩余额度、当前任务的速度，以及最近几天消耗最多的项目和会话。

**[下载最新版 ZIP](https://github.com/Prinny-X/codex-token-panel/releases/latest) · [安装依赖](#安装依赖) · [界面导览](#界面导览) · [数据与隐私](#数据与隐私)**

<p align="center">
  <img src="docs/images/demo.gif" width="460" alt="演示从 7 天切换到 14 天，查看费用，再切换今天和最近 24 小时的折线图">
  <br>
  <sub>按日期跟踪同一根柱子，切换 Token 和费用时直接对比走势。动图已放慢，所有图示均使用虚构数据。</sub>
</p>

这是一个非官方的独立浮窗，跟随 Codex 前台窗口显示。无需 API Key，无需修改 Codex 程序文件。默认手动启动，关闭 Codex 后浮窗随之退出。

## 安装依赖

**下载包仅包含项目源码、脚本、测试和图文文档。** Python 和第三方库需要单独安装。启动脚本只检查环境，不会自动下载软件或注册服务。

| 需要准备 | 已验证版本 | 用途 |
| --- | --- | --- |
| Windows x64 + [Codex 桌面版](https://openai.com/codex/) | Microsoft Store 包 | 识别前台窗口，读取本机用量记录 |
| [CPython](https://www.python.org/downloads/windows/) | 3.14.8 x64 | 使用 3.14 标准库中的 `compression.zstd` 读取压缩日志，需要 `pythonw.exe` |
| [PySide6](https://pypi.org/project/PySide6/) | 6.11.2 | 浮窗、Qt WebEngine 和 WebChannel |
| [pywin32](https://pypi.org/project/pywin32/) | 312 | Windows 窗口定位、进程识别和回收站操作 |

1. 安装 **Python 3.14 x64**，打开一次 Codex 桌面版，完成至少一轮对话。
2. 完整解压 ZIP 到可写目录。在有 `Start.cmd` 的文件夹中打开 PowerShell。
3. 执行下面的命令。第一行创建独立环境，第二行按 [requirements.txt](requirements.txt) 安装依赖，第三行仅检查能否正常加载。

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\Start.cmd --check
```

<details>
<summary>已经在用 uv？可以改用这组命令</summary>

```powershell
uv venv --python 3.14 .venv
uv pip install --python .\.venv\Scripts\python.exe -r requirements.txt
.\Start.cmd --check
```

如果本机没有对应的 Python，uv 可能会下载解释器。两种安装方式任选一种即可。
</details>

4. 保持 Codex 打开，双击 **`Start.cmd`**，然后切回 Codex。以后每次打开 Codex 后，只需再次双击脚本。

左键点「Token 用量」展开或收起，按 `Esc` 关闭浮窗，右键点入口可退出面板。启动脚本优先使用项目里的 `.venv`，找不到时才尝试已激活的虚拟环境。

## 界面导览

| 实时监控 | 用量统计 |
| :---: | :---: |
| [![深色主题下的实时速度、额度与活跃任务](docs/images/live.png)](docs/images/live.png) | [![浅色主题下的 Token 总览、每日趋势与会话排行](docs/images/usage.png)](docs/images/usage.png) |
| 选中对话查看速度和首字延迟。切到老对话，额度仍取本机最新有效记录。 | 选择项目和时段，按模型、项目或会话排行。能识别归属的子代理用量合并到主对话。 |

**想找出哪一天、哪段对话消耗最多？** 先在「用量统计」选择 7 天或 30 天，把鼠标移到峰值柱子上查看模型构成。再用「自定义」缩小时间范围，切到「会话」排行。图表获得焦点后，也可以用 `←` `→` 查看相邻日期，按 `Enter` 固定提示。

| 控制中心 | 存储管理 |
| :---: | :---: |
| [![刷新频率、四项监控指标和每百万 Token 参考价](docs/images/settings.png)](docs/images/settings.png) | [![本地空间占用、残留检查和分类明细](docs/images/storage.png)](docs/images/storage.png) |
| 自定义四项监控指标、刷新频率和模型参考价。更新参考价会覆盖匹配模型的手填价格。 | 按类别查看文件占用、查看路径和扫描疑似残留。可以只查看，不执行任何清理。 |

> [!WARNING]
> **清理会话会永久删除历史记录。** 该操作需要支持 `codex delete` 的 npm 全局 Windows x64 版 Codex CLI，找不到对应程序时会锁定。普通文件请求移入 Windows 回收站，能否恢复取决于系统和磁盘。图片、备份和任务交付物可能只有一份，执行前请逐项核对路径并备份。跨页全选会包含其他页的匹配项。

## 怎样理解数字

- **模型归属** 优先读取每次请求的用量记录和明确的模型路由事件。日志只提供会话模型时，排行会标注「按设定归类」。将鼠标停在模型行可查看来源及模型变化。服务端没有披露的路由无法在本机还原。
- 在「全部项目 → 用量排行 → 模型」底部，**Skydive 语音**按时段显示语音摘要任务数。默认模型取自启动偏好，不能据此推算实际 Token 或费用。**本机桌面后台**单列有明确用量记录的自动建议、标题生成等任务，点击可看明细。这两项都不并入对话总计。
- **总 Token** 为输入与输出之和。缓存读取已包含在输入里，推理已包含在输出里。重复的累计值会去重，记录条数不等于 API 请求次数。
- **费用估算** 按新输入、缓存读取、输出三档分别计价。举例来说，100 万输入中有 80 万命中缓存，另有 10 万输出，那么费用就是 `0.2 × 新输入单价 + 0.8 × 缓存单价 + 0.1 × 输出单价`。单价单位是美元／百万 Token。缺价模型可能导致低估，订阅实际账单以官方为准。
- **可用额度** 来自近 7 天活跃会话里的最新有效额度事件。已重置或缺少记录时，下一次产生用量后再查看。面板不会向账号服务轮询额度。
- **速度与延迟** 受工具调用耗时影响。首字延迟取自已完成轮次的日志。删除历史或缺少日志都会影响统计覆盖范围。

## 数据与隐私

| 操作 | 数据范围 |
| --- | --- |
| 查看用量 | 从 `CODEX_HOME`（默认 `%USERPROFILE%\.codex`）读取 SQLite 索引、项目与会话标题、`sessions` 和 `archived_sessions` 下的日志。统计在本机完成。 |
| 桌面附加统计 | 本机浮窗读取 Skydive 任务的来源和创建时间、启动偏好中的默认模型，以及 Windows 商店版 Codex 日志中的后台用量事件。不会提取语音内容。后台事件按本机保留的日志统计，可能跨账号。缺少记录时隐藏对应项，多个 Skydive 配置共存时跳过语音统计。 |
| 本地存储 | `app\preferences` 保存界面偏好；`%LOCALAPPDATA%\CodexTokenPanel\metrics-v1` 缓存事件时间、标识符、模型和计数等统计信息。请勿把这些文件发到公开 Issue。 |
| 手动更新参考价 | 读取本机可选模型目录，向 [OpenAI 公开价格页](https://developers.openai.com/api/docs/pricing.md) 请求价表，在本地匹配模型。请求不附带对话、用量或本机模型清单。 |
| 存储扫描 | 枚举 Codex 数据、桌面缓存、面板目录以及 `Documents\Codex`、`Documents\CodexBackups` 等位置。扫描残留时会在本地检查历史内容中的文件引用。扫描本身不会删除文件。 |

<details>
<summary><strong>可选：使用 Codex CLI 注册 MCP 和自动启动</strong></summary>

日常手动启动无需 MCP。注册后，Codex 可通过 `open_usage` 打开面板，`usage_data` 会向 MCP 宿主返回项目名、会话标题、标识符和用量等信息。请先确认你愿意向该宿主提供这些信息。

在项目目录中执行以下命令。若已有同名 `codex_usage` 服务，请先核对原有配置，避免覆盖。

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
$server = (Resolve-Path .\app\server.py).Path
codex mcp add codex_usage -- $python -B $server --auto-start
```

重新启动 Codex 后，MCP 初始化时会尝试唤起入口。若只需要按需调用，可省略 `--auto-start`。移动目录前或卸载时，用 `codex mcp remove codex_usage` 注销自己添加的服务。

</details>

## 常见问题

**启动后看不到入口？** 确认使用的是 Windows 商店版 Codex，切回前台并放大窗口。入口依赖 `WindowsApps\OpenAI.Codex_*\app\ChatGPT.exe` 这一安装结构。只安装命令行版、使用浏览器或其他桌面封装时不会出现。可先运行 `.\Start.cmd --check` 检查依赖。

**看不到统计或价格？** 先完成一次对话并打开模型选择器。自定义了 `CODEX_HOME` 时，请从设置了相同环境变量的终端启动。Codex 更新可能改变本地数据库结构，价格页格式变化也会影响同步。

**如何卸载？** 右键退出面板。如果注册过 MCP，先注销，再移除解压目录及其中的虚拟环境。统计缓存独立存放，可按需移除 `metrics-v1` 子目录。不要删除 Codex 的会话目录。

## 开发与测试

界面位于 [panel.html](app/panel.html)，窗口由 [overlay.py](app/overlay.py) 托管。[usage.py](app/usage.py) 解析历史事件，[live.py](app/live.py) 处理实时指标和额度。安装好依赖后可运行离线测试，测试使用临时数据库和虚构的日志。

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

反馈问题时，请附上 Windows、Codex 和 Python 版本，以及能重现问题的步骤。截图前请遮住项目名、会话标题和个人路径。

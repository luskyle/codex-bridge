# Codex + DeepSeek + 阿里云百炼 Token Plan + GitHub Copilot

在使用 Codex 配置的 ChatGPT 桌面端、Codex CLI 中，通过本地网关切换 DeepSeek、阿里云百炼 Token Plan（个人版）和 GitHub Copilot 模型。GitHub Copilot 可用模型从当前账号自动发现，DeepSeek 和 Token Plan 可用模型从各自 `/models` 接口同步，支持 Responses 和 Chat Completions 两类上游；Token Plan 个人版模型使用官方 Responses API。

> 这是非官方项目，不属于 OpenAI、DeepSeek、阿里云或 GitHub。这里的 ChatGPT 桌面端是**使用 Codex 配置的客户端**，不适用于 chatgpt.com，也不代表所有同名客户端都支持自定义模型目录。Copilot 的第三方接入可能受服务条款、组织策略和版本变化影响，请自行确认使用权限。

## 工作方式

```text
Codex 客户端 ──(Responses, 127.0.0.1)──> LiteLLM
                                        ├──> DeepSeek Responses API
                                        ├──> 阿里云百炼 Token Plan 个人版（Responses）
                                        └──> GitHub Copilot（Responses / Chat Completions）
```

DeepSeek 本身原生支持 Responses API，单独使用 DeepSeek **不需要网关**。网关用于在同一个提供商入口切换多家的模型，以及适配 Copilot 的接口。Copilot 订阅不包含 DeepSeek 或 Token Plan API 费用；Token Plan 模型调用消耗套餐额度（超出后可能返回 429）；Copilot 模型调用也可能消耗订阅额度或高级请求，具体以各供应商计费为准。对话、工具结果及发送的文件内容会传给所选模型的供应商。

同步程序每五分钟查询当前账号的 Copilot 模型列表，只添加账号可见、已启用且声明支持流式输出和工具调用的聊天模型；配置了对应 API Key 时，还会查询 DeepSeek `/models` 和 Token Plan `/models` 更新平台可用模型，未配置 Key 或查询失败时保留内置/已有列表。Copilot 模型的端点、上下文、推理强度和视觉能力从账号返回的元数据生成；其他平台的已知模型使用内置元数据，新发现的模型使用通用默认元数据。模型兼容性依赖 LiteLLM、Codex 和上游，不能保证未来所有模型均可用。失去访问权限或不在平台返回列表中的已管理模型从选择器隐藏，但路由保留以免直接破坏旧会话；已撤销的模型仍可能调用失败。

网关会在转发 `/v1/responses` 请求前修复工具调用历史：把被用户消息、推理项等隔开的 `function_call_output` / `custom_tool_call_output` 移回对应工具调用之后，并为缺失输出的旧工具调用补上占位结果，避免严格上游以 `No tool output found for tool call ...` 拒绝整个会话。`sync` 会把修复模块安装到 `~/.config/copilot-chatgpt/tool_call_repair.py` 并登记到 LiteLLM 的 `callbacks` 中。

已知例外：`grok-4.7` 的普通工具调用可用，但它拒绝 Codex `0.178.0-alpha.5` 发送的部分工具格式，故暂时从选择器隐藏。修复兼容性之前，不建议依赖该模型的旧会话。

Codex 启动时读取模型目录。为避免中断对话，同步在检测到 ChatGPT/Codex 进程或网关活动连接时推迟；完全退出客户端后等待定时器执行，或手动执行 `sync`，然后再打开客户端。进程和连接检查是尽力保护，不是跨所有客户端的无竞争事务。

## 安装

目前支持 **Linux（systemd 用户服务）和 macOS（launchd LaunchAgent），Python 3.10–3.15**。需要可用的 GitHub Copilot 账号、DeepSeek API key、可访问 GitHub 和 DeepSeek 的网络，以及支持 `model_catalog_json` 的 Codex 客户端；使用阿里云百炼 Token Plan 时还需要个人版 Token Plan API Key 和可访问 `token-plan.cn-beijing.maas.aliyuncs.com` 的网络。已测试 Codex `0.178.0-alpha.5`；DeepSeek 官方配置要求 Codex 0.164 或更新版。

1. 可选：按 [DeepSeek 官方 Codex 接入指南](https://api-docs.deepseek.com/zh-cn/quick_start/agent_integrations/codex/)配置 DeepSeek，以获得官方的 DeepSeek 模型指令和能力设置。未执行此步骤时，本项目的 `setup`（或界面中的“一键配置 Bridge 与 Codex”按钮）会自动创建 `~/.codex/config.toml`，并在 `~/.codex/models.json` 中补充 `deepseek-flash`、`deepseek-v4-pro` 和 `token-plan-*` 的内置基础条目；已有目录条目不会被覆盖。
2. 克隆本仓库，创建虚拟环境并安装依赖：

   ```bash
   git clone https://github.com/luskyle/codex-bridge.git
   cd codex-bridge
   python3 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   ```

   macOS 自带的 `python3` 可能低于 3.10；可先用 Homebrew 安装新版 Python（例如 `brew install python@3.12`），再用 `/opt/homebrew/bin/python3.12 -m venv .venv` 创建虚拟环境。

3. 使用 LiteLLM 的 GitHub 设备授权流程登录。根据终端显示的地址和一次性代码在浏览器授权：

   ```bash
   .venv/bin/python bridge.py login
   ```

4. 完全退出 ChatGPT/Codex 及其正在使用网关的请求后，执行：

   ```bash
   .venv/bin/python bridge.py setup
   ```

   首次运行会隐藏输入 DeepSeek API key；已有本项目配置时会复用私有凭据，不会再次询问。若要在本次配置中启用阿里云百炼 Token Plan 个人版，还会提示输入 Token Plan API Key（`sk-sp-...`），可留空跳过，之后在图形界面中填写或手动写入 `~/.config/copilot-chatgpt/token-plan.env`。脚本会自动创建或修复 Codex 配置和模型目录、设置本地提供商、配置系统服务（Linux 使用 systemd，macOS 使用 `~/Library/LaunchAgents/` 下的 LaunchAgent）并同步模型，保留其他 Codex 配置项；默认选择 DeepSeek Flash。原始 Codex 配置和模型目录首次备份到 `~/.codex/backup-copilot-chatgpt/`。保留仓库目录及虚拟环境：后台服务依赖其中的脚本和可执行文件。

5. 打开或重启客户端，在模型选择器中选择 `DeepSeek-*`、`Token Plan ...` 或 `Copilot ...`。

首次 setup 后，将来重启服务也会使用最后成功同步的目录。Linux 下服务和定时器在用户 systemd 会话中运行；系统是否在用户退出登录后继续运行取决于系统的 user lingering 设置，本项目不会修改该设置。macOS 下 LaunchAgent 在用户图形登录会话中运行，登录后自动加载，对话期间每五分钟同步一次。

如果本机开启了系统代理（例如 Clash Verge），项目会自动让后台服务和 Codex 启动的命令使用该代理：

- 网关通过 `gateway_launcher.py` 启动，在启动时读取系统代理并写入上游请求环境；模型同步、GitHub 授权、用量查询和图形界面触发的命令也会读取同一份代理设置。
- macOS 读取“系统设置 → 网络 → 代理”中的手动 HTTP/HTTPS/SOCKS 配置（即 `scutil --proxy` 的结果）；Linux 读取 GNOME 的手动代理配置；如果进程环境中已经存在 `http_proxy`、`https_proxy` 或 `all_proxy`，则优先使用环境变量。
- `setup` 会生成 `~/.config/copilot-chatgpt/shell-proxy.sh`，并在 `~/.zshenv` 中加入带标记的启动钩子（已有文件会先备份到 `~/.config/copilot-chatgpt/backups/`）。之后每个新的 zsh（包括 Codex 桌面端终端启动的命令）都会动态读取当前系统代理，即使 Codex 本身由 Finder 启动、没有继承 `http_proxy` 也能工作；代码块会在系统代理关闭或端口变化时自动更新。Linux 下使用 bash 时也会安装到 bash 启动文件。
- `setup` 还会把检测到的代理写入 `~/.codex/config.toml` 的 `[shell_environment_policy.set]`，作为 Codex 自身启动子进程时的补充。已有的用户自定义值不会被覆盖，系统代理关闭后由本工具写入的条目会被自动清理。
- `no_proxy` 始终包含 `127.0.0.1`、`localhost` 和 `::1`，并合并系统代理的例外列表，保证发往本地网关和用量服务的请求不会绕进代理。
- `setup` 同时启用 `[features]` 下的 `respect_system_proxy = true`，让 Codex 自身的请求按系统代理例外列表直连 `127.0.0.1`。如果没有该选项或系统代理例外列表缺少 `127.0.0.1`、`localhost`，Codex 可能把本地网关请求发给代理并出现 `502 Bad Gateway`。

Clash 监听的端口或代理开关发生变化后，重启网关（`bridge.py restart` 或界面中的“重启网关”）会先刷新 `service.env` 中的代理块再重启，因此上游请求会使用新设置；Codex 终端里的新命令通过 `~/.zshenv` 钩子自动读取新设置，无需重启 Codex。项目不会自动求值 PAC 脚本；仅启用 SOCKS 时会写入 `all_proxy`，需要客户端支持 SOCKS（使用 Clash Verge 混合端口时建议同时开启系统 HTTP/HTTPS 代理）。

## 图形界面（Qt）

项目提供一个基于 PySide6 的本地控制面板，不必手动执行服务命令：

```bash
.venv/bin/python gui.py
```

macOS 上还可以生成可双击启动的应用图标（安装到 `~/Applications/Codex Bridge.app`）：

```bash
.venv/bin/python install_macos_app.py
open -a "$HOME/Applications/Codex Bridge.app"
```

Linux 下可以生成应用菜单/启动器图标（安装到 `~/.local/share/applications/codex-bridge.desktop` 和图标目录）：

```bash
.venv/bin/python install_linux_desktop.py
```

安装后在应用菜单中搜索并点击 **Codex Bridge** 即可打开。如果图形界面和网关命令使用不同的 Python 环境（例如用 conda base 运行 PySide6，而网关仍在独立虚拟环境中），可用 `--python` 指定带 PySide6 的 GUI 解释器、用 `--bridge-python` 指定带 litellm 的网关命令解释器；使用 `--uninstall` 可移除启动器。

```bash
conda run -n base python install_linux_desktop.py --bridge-python /path/to/venv/bin/python
```

![Codex Bridge 概览页](assets/screenshot-overview.png)

界面支持：

- 查看网关状态、模型数量、GitHub Copilot 授权状态、DeepSeek API key 和 Token Plan API key 状态；
- 查看 DeepSeek 余额、Token Plan 个人版余量和 GitHub Copilot 剩余额度；
- 在“概览”页顶部查看 Token 速度平滑曲线图：网关实时采样流式输出速度（每秒一个采样点），在界面中绘制滚动曲线，并标注最新、最高和平均速度（平均速度按非空闲采样点计算）；曲线下方显示 24 行 × 360 列的 24 小时 Token 热力图，每 10 秒一个点、按该 10 秒平均速度着色（0-500 tok/s 分档，速度越高颜色越红，超过 500 按最深红色），鼠标悬停可查看时间区间与平均速度；
- 一键启动、停止、重启本地网关；
- 在界面中安全保存 DeepSeek API key、Token Plan 个人版 API key 和用于查询 Token Plan 余量的阿里云 AccessKey，保存 API key 后自动重启网关；
- 通过本地 Key 配置文件导入/导出上述 Key，方便在不同电脑之间迁移；
- 左侧 tab 在“概览”“模型”“媒体”“凭据”“服务”“日志”之间切换；
- 启动界面时自动同步各平台可用模型（客户端占用时会推迟），也可在“模型”页点击“同步模型”手动更新；
- 在“模型”页搜索、按提供商和模型系列筛选并切换 Codex 默认模型（切换后需完全退出并重新打开 ChatGPT/Codex）；
- 在“媒体”页配置 Codex 调用 Token Plan 和 GitHub Copilot 媒体模型时的默认模型、尺寸、数量、视频参数、语音音色和输出目录；
- 在“凭据”页登录或重新授权 GitHub Copilot；在“服务”页一键配置 Bridge 与 Codex（自动创建/修复 `~/.codex/config.toml`、模型目录和后台服务）；
- 在“日志”页打开配置目录、日志目录和 Codex 目录。

同步模型和一键配置仍然需要先完全退出 ChatGPT/Codex 客户端；若检测到客户端正在运行，界面会提示更新已推迟。

## 本地 Key 配置文件

为方便在多台电脑之间迁移凭据，Codex Bridge 界面“凭据”页提供“本地 Key 配置文件”区域，支持导入或导出 DeepSeek API Key、Token Plan API Key 和阿里云 AccessKey。文件可使用 `KEY=VALUE` 的 `.env` 格式（`#` 开头为注释，可带 `export ` 前缀），也可使用 JSON 对象；支持的环境变量名为：

```bash
API_GPT_DEEPSEEK=sk-...
API_GPT_TOKEN_PLAN=sk-sp-...
ALIBABA_CLOUD_ACCESS_KEY_ID=...
ALIBABA_CLOUD_ACCESS_KEY_SECRET=...
```

JSON 文件中也可以使用 `deepseek_api_key`、`token_plan_api_key`、`aliyun_access_key_id`、`aliyun_access_key_secret` 别名。

- 默认路径为仓库根目录下的 `local-keys.env`（已加入 `.gitignore`，不会提交到 Git）；也可以在界面中修改路径或点击“选择文件…”。
- 点击“导入到 Bridge”会把文件中的 Key 写入 `~/.config/copilot-chatgpt/deepseek.env` 和 `token-plan.env`（权限 `600`）；网关运行时自动重启。文件中未包含的 Key 保持不变。
- 点击“导出当前 Key”会把当前已配置的 Key 写入该文件（权限 `600`），复制到另一台电脑后导入即可。导出文件为明文，请妥善保管并避免提交到 Git。
- GitHub Copilot 授权（`~/.config/copilot-chatgpt/github-token/`）不包含在该文件中，需要在每台电脑单独登录。

## 阿里云百炼 Token Plan（个人版）

本项目只集成了 Token Plan **个人版**，使用百炼官方文档中的 Codex 接入配置：

- API Base URL：`https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`
- 使用 Responses API（`wire_api = "responses"`）
- Token Plan 专属 API Key 以 `sk-sp-` 开头；团队版、按量计费和 Coding Plan 的 Key 与额度互不相通，不在本项目中自动配置
- 模型元数据来自[百炼 Codex 文档](https://docs.bailian.console.aliyun.com/zh/model-studio/codex)；为避免与 DeepSeek 官方模型重名，本地模型 ID 统一加上 `token-plan-` 前缀，例如 `token-plan-auto`、`token-plan-qwen3.8-max`、`token-plan-glm-5.4`

### 1. 开通 Token Plan 个人版并创建模型 API Key

1. 用阿里云账号登录[百炼控制台](https://bailian.console.aliyun.com/cn-beijing/subscription/token-plan/personal)，订阅 Token Plan **个人版**（目前仅支持华北2（北京）地域）。
2. 在[个人版 Token Plan 页面](https://bailian.console.aliyun.com/cn-beijing/subscription/token-plan/personal)创建或查看 Token Plan 专属 API Key。该 Key 以 `sk-sp-` 开头，只在生成时完整显示一次，请妥善保存。
3. Token Plan 专属 API Key（`sk-sp-`）、百炼按量计费 API Key（`sk-`）和 Coding Plan Key 互不相通，必须与各自的 Base URL 配套使用；本项目使用上面的 Token Plan Base URL。

### 2. 配置 Token Plan API Key（用于模型调用）

以下任一方式均可：

- 运行 `bridge.py setup` 时按提示输入 `sk-sp-...`（可留空跳过，稍后补填）；
- 在 Qt 界面“阿里云百炼 Token Plan（个人版）”区域填入 API Key 并点击“保存 API Key”；
- 或手动写入 `~/.config/copilot-chatgpt/token-plan.env`（仅当前用户可读，权限 `600`）：

  ```bash
  API_GPT_TOKEN_PLAN=sk-sp-你的key
  ```

保存 API Key 后重新启动网关（界面会自动重启）。已有安装升级到本版本后，建议重新执行一次 `bridge.py setup` 或 `bridge.py sync`，以补齐 `token-plan-*` 网关路由和 Codex 模型目录。确认配置后，可在 Codex 模型选择器中选择 `Token Plan auto`、`Token Plan qwen3.8-max` 等对应模型。

### 3. 配置阿里云账号（用于查询 Token Plan 余量）

`sk-sp-` API Key 只能用于模型调用，不能查询套餐余量。个人版余量查询使用百炼控制台凭据：本项目在本机用阿里云 AccessKey 生成临时 CLI 控制台令牌（`GenerateCLIAccessToken`，ACS3-HMAC-SHA256 签名）并内存缓存，再调用百炼个人版额度接口 `zeldaHttp.apikeyMgr./tokenplan/personal/api/v2/usage`。令牌不会写入磁盘。

AccessKey 只用于余量查询；不配置 AccessKey 时模型调用功能不受影响，界面会显示“未配置”。

**方案 A：直接使用主账号 AccessKey（最简单）**

1. 用主账号登录阿里云，在 RAM 控制台的 [AccessKey 管理](https://ram.console.aliyun.com/manage/ak) 创建或查看 AccessKey。建议优先使用 RAM 子账号 AccessKey；如临时用主账号，请注意其权限较大并妥善保管。
2. 在 Codex Bridge 界面“阿里云百炼 Token Plan（个人版）”区域填写 **AccessKey ID** 和 **AccessKey Secret**，点击“保存 AccessKey”。
3. 保存后刷新界面即可看到“Token Plan 余量”卡片、Codex 状态栏和用量面板中的 Token Plan 余量。

**方案 B：使用 RAM 子账号 AccessKey（推荐，需授权）**

1. 主账号登录 RAM 控制台，为子账号创建 AccessKey。
2. 在 RAM 控制台给该子账号授予以下策略（只读即可查询余量，管理需求可用 FullAccess 版本）：
   - `AliyunTokenPlanReadOnlyAccess`（或 `AliyunTokenPlanFullAccess`）
   - `AliyunBSSReadOnlyAccess`（或 `AliyunBSSFullAccess`）
3. 用主账号或管理员登录百炼控制台，在账号管理/权限管理中将该 RAM 子账号分配为**管理员**或**订阅套餐**权限；如果使用了团队/组织，还需将该子账号加入对应组织并分配相应权限。
4. 将子账号的 AccessKey ID / Secret 填入 Codex Bridge 界面并保存，或在 `~/.config/copilot-chatgpt/token-plan.env` 中写入：

  ```bash
  ALIBABA_CLOUD_ACCESS_KEY_ID=你的AccessKeyId
  ALIBABA_CLOUD_ACCESS_KEY_SECRET=你的AccessKeySecret
  ```

也可以使用环境变量或文件提供凭据，读取优先级从高到低为：

- 直接提供的百炼控制台访问令牌：环境变量 `TOKEN_PLAN_CONSOLE_ACCESS_TOKEN` / `BAILIAN_CONSOLE_ACCESS_TOKEN`，或 `token-plan.env` 中的同名变量；提供后不需要 AccessKey；
- 环境变量 `BAILIAN_ACCESS_KEY_ID` / `BAILIAN_ACCESS_KEY_SECRET`（可选 `BAILIAN_SECURITY_TOKEN`）；
- 环境变量 `ALIBABA_CLOUD_ACCESS_KEY_ID` / `ALIBABA_CLOUD_ACCESS_KEY_SECRET`（可选 `ALIBABA_CLOUD_SECURITY_TOKEN`）；
- `token-plan.env` 中的 `BAILIAN_*` 或 `ALIBABA_CLOUD_*` 同名变量。

**方案 C：手动配置（命令行或配置文件）**

如果无法打开图形界面，可直接编辑 `~/.config/copilot-chatgpt/token-plan.env`，同时保存模型 API Key 和查询余量所需凭据：

```bash
API_GPT_TOKEN_PLAN=sk-sp-你的key
ALIBABA_CLOUD_ACCESS_KEY_ID=你的AccessKeyId
ALIBABA_CLOUD_ACCESS_KEY_SECRET=你的AccessKeySecret
```

文件权限必须为仅当前用户可读写（`chmod 600 ~/.config/copilot-chatgpt/token-plan.env`）。修改后重启网关和 ChatGPT/Codex。

### 4. 验证与常见问题

- 在 Codex Bridge 界面点击刷新，或打开用量面板查看“Token Plan 余量”；Codex CLI 状态栏也会显示 `Token Plan 剩余 xx%`。
- 余量数据缓存 60 秒；控制台未返回额度窗口时显示“无额度数据”，未配置 AccessKey 时显示“未配置”。
- `BailianGateway.Team.NotAuthorised`：RAM 子账号没有所访问团队/组织或百炼控制台权限。请按方案 B 补齐策略，并在百炼控制台账号管理中加入/授权该子账号，或改用主账号 AccessKey。
- `BailianGateway.Workspace.NotAuthorised`：RAM 子账号没有对应业务空间权限，请由主账号或管理员开通。
- 控制台登录失效：删除 `TOKEN_PLAN_CONSOLE_ACCESS_TOKEN`（如配置过），并确认 AccessKey 有效后重试。
- `401 InvalidApiKey`：确认模型调用使用的是 `sk-sp-` Token Plan 专属 Key，而不是其他方案的 Key，且复制完整无空格。
- `429 Allocated quota exceeded` / `Your token-plan quota has been exhausted`：当前订阅月额度已用尽，需要等待额度重置、购买用量包或升级套餐。
- 完整账单和用量可在百炼控制台[个人版用量详情](https://bailian.console.aliyun.com/cn-beijing/subscription/token-plan/personal/usage-detail)查看。
- 相关文档：[Token Plan 权限与使用规范](https://docs.bailian.console.aliyun.com/zh/model-studio/token-plan-permissions-and-usage)、[Token Plan API 认证](https://docs.bailian.console.aliyun.com/zh/model-studio/token-plan-api-authentication)。

## Token Plan 图像、视频与语音

Codex 的模型选择器只接受用 Responses 或 Chat Completions 协议的对话模型。Token Plan
里的图像生成、视频生成、语音合成、语音识别、实时语音和决策模型使用各自的 HTTP 接口，
不能作为普通推理模型加入 `models.json`。本项目通过统一的
`codex-bridge@codex-copilot-deepseek` 插件调用它们：这个插件同时提供用量面板、
Token Plan 媒体工具和 GitHub Copilot 图像工具。插件内只需要一个 `codex_bridge`
MCP 服务；`sync` 和 `setup` 会把仓库的 `codex-plugin/` 复制到
`~/.config/copilot-chatgpt/codex-plugin/`，安装并启用该单一插件，同时从插件目录、
Codex 插件缓存和 `config.toml` 中移除旧的 `copilot-usage`、`token-plan-media`
独立插件。插件使用当前虚拟环境的 Python 和仓库内的 `codex_bridge_plugin.py`，
沿用现有的 `API_GPT_TOKEN_PLAN`（`sk-sp-` 开头）、GitHub Copilot 授权和系统代理。
插件源文件或源码指纹变化后，`sync` 会自动刷新安装目录和 `~/.codex/plugins/cache/`
下的缓存副本，并更新 `~/.codex/config.toml` 中的本地插件注册信息。

| 能力 | 工具 | 默认模型 | 其他常用模型 |
| --- | --- | --- | --- |
| 图像生成与编辑 | `token_plan_generate_image` | `qwen-image-3.0-pro` | `wan2.7-image`、`wan2.7-image-pro`、`qwen-image-3.5`；GitHub Copilot `gpt-image-2.5-flare` |
| 视频生成 | `token_plan_submit_video` + `token_plan_video_status` | `happywan` | `wan3.0-video`、`happyhorse-1.1-t2v`、`happyhorse-1.1-i2v`、`happyhorse-1.1-r2v` |
| 语音合成 | `token_plan_synthesize_speech` | `qwen-audio-3.0-tts-plus` | 可通过 `voice` 选择音色 |
| 语音识别 | `token_plan_transcribe_audio` | `qwen-audio-3.0-asr-flash` | 支持本地文件（受限大小）或公网 URL |
| 结构化判定 | `token_plan_decision` | `decision-model` | choice / score / noul 问题 |
| 查看账号模型 | `token_plan_media_models` | — | 按能力列出账号当前可用的 Token Plan 模型 |

`token_plan_media_models` 会同时返回账号 `/models` 中当前可见的模型和工具内置的
已记录模型，并把普通文本模型与图像、视频、语音合成、语音识别、实时语音、决策模型
分开。读取或调用前应优先以该工具返回的账号清单为准；某些模型虽出现在已记录清单中，
当前账号可能无权使用。

直接在 Codex 对话中提出请求即可，例如：

- “用 `wan2.7-image-pro` 生成一张 2K 的产品海报，保存到项目目录。”
- “用 GitHub Copilot 的 `gpt-image-2.5-flare` 生成一张 1024×1024 图片。”
- “用 `happyhorse-1.1-i2v` 把这张首帧图生成 5 秒视频，生成完告诉我文件在哪。”
- “用 Token Plan 把这段文案合成中文语音，输出 WAV。”
- “用 Token Plan 把这段会议录音转成文字。”

Codex 插件入口会显示一组可直接点击的建议用法，覆盖用量查看、Token Plan 模型清单、
图像生成与编辑、GitHub Copilot 图像生成与编辑、视频提交与进度查询、语音合成、语音识别、
结构化判定、多模型对比、媒体配置检查和批量品牌图生成。也可以按同样格式自行描述
模型、尺寸、时长、音色、保存目录和是否等待视频完成。

图片、视频和语音结果会立即下载到
`~/Documents/Codex-Bridge/token-plan-media`，工具会返回可供后续操作使用的绝对文件路径；
可在请求中指定项目的输出目录。视频是异步任务：`token_plan_submit_video` 返回
`task_id`，`token_plan_video_status` 查询进度，成功后下载 MP4。任务 ID 有效期为 24 小时。
图片生成、视频生成、语音合成和语音识别消耗 Token Plan 额度，会产生相应费用。

#### 图像工具参数

`token_plan_generate_image` 同一个工具会根据 `model` 选择 Token Plan 或 GitHub
Copilot 后端。`prompt` 必填；`model` 省略时使用媒体配置中的默认模型。常用参数：

- `size`：模型支持的尺寸。Qwen-Image 常用 `1024*1024`；Wanxiang 常用 `1K`、`2K`、`4K`；留空时由模型自动选择。
- `n`：生成数量，1 到 6。数量越多，费用通常越高。
- `reference_images`：参考图或编辑输入，可为 URL、data URL 或本机绝对路径。GitHub Copilot 模型最多接受 16 张参考图，并在提供参考图时改用图像编辑接口。
- `negative_prompt`、`prompt_extend`：Token Plan Qwen-Image 的负向提示和提示词优化选项。
- `thinking_mode`：Wanxiang 的慢速思考模式开关。
- `watermark`、`seed`：可见水印和随机种子。
- `quality`、`output_format`：GitHub Copilot `gpt-image-2.5-flare` 的质量与输出格式。

Token Plan 与 GitHub Copilot 的参数并不通用。Token Plan 的 Qwen-Image 最多接受
10 张参考图，Wanxiang 最多接受 9 张；Wanxiang 不支持 `negative_prompt` 和
`prompt_extend`，Qwen-Image 不使用 `thinking_mode`，且 `negative_prompt` 仅适用于
Qwen-Image 3.0 系列。GitHub Copilot 模型启用 `watermark` 时会直接报错；工具会忽略
Copilot 不支持的 Token Plan 专属参数。生成结果直接保存到本地，返回每个文件的
绝对路径、字节数、MIME 类型、使用量和请求 ID（如果上游提供）。

#### 视频工具参数

`token_plan_submit_video` 提交异步任务并立即返回 `task_id`。`prompt` 是纯文本生成
视频时的描述；`model` 省略时使用媒体配置中的默认模型。可选项包括：

- `media`：媒体引用数组，每项为 `{type, url}`。`type` 可使用 `first_frame`、`last_frame`、`reference_image`、`reference_video`、`reference_audio`；`wan3.0-video` 还可使用 `file`、`link`。
- `resolution`、`ratio`、`duration`：分辨率、宽高比和时长；`duration` 为 `-1` 时表示模型支持的智能时长。
- `audio`、`watermark`、`seed`、`prompt_extend`：音频、水印、随机种子和提示词优化。
- `reference_task_type`：HappyWan 的 `auto`、`reference`、`edit`、`extend` 模式；纯文生视频或图生视频通常使用 `auto`。

图像引用可为 URL、data URL 或绝对本机路径；`happywan` 的 `reference_audio` 支持
本机音频路径，其他媒体类型需要模型支持的公网 URL。模型之间的输入组合和数量限制
不同，提交前应先用 `token_plan_media_models` 确认账号可见的模型。

`token_plan_video_status` 用于轮询同一任务，不要把轮询误当成重新提交：

- `task_id`：提交后返回的任务 ID，任务 ID 的有效期为 24 小时。
- `wait_seconds`：等待完成的最长秒数，0 到 120，默认 0。
- `download`：任务成功后是否下载视频，默认 `true`。
- `output_dir`：下载目录，省略时使用媒体配置中的输出目录。

任务成功后会保存 MP4 并返回绝对路径；仍在运行时返回状态和原 `task_id`，应间隔
轮询。工具超时为 600 秒，视频生成通常需要数十秒到数分钟。

#### 语音与决策工具参数

`token_plan_synthesize_speech` 使用 `text`（必填）以及可选的 `model`、`voice`、
`format`、`sample_rate`、`language_hints`、`output_dir`。支持 `mp3`、`pcm`、`wav`、
`opus`；在不指定时采用媒体配置页的默认值。内置默认音色是 `longanhuan_v3.6`，
其他官方系统音色或自定义音色必须在 `voice` 中传完整 ID，且要与
`qwen-audio-3.0-tts-plus` 匹配。

`token_plan_transcribe_audio` 使用 `audio`（绝对本机路径或公网 HTTP(S) URL），
可选 `model`、`format`、`sample_rate`、`language_hints`。本地文件通过 Base64 内联
上传，约为 7 MB 原始音频上限；URL 音频不受同一本地 Base64 限制。音频最长 5 分钟，
支持常见音频和视频容器格式。工具会返回文本，以及上游提供的句子级或词级时间戳
和使用量。

`token_plan_decision` 接收 `state`（字符串、对象或数组）和 `questions` 映射；
每个问题对象可设置 `type` 为 `choice`、`score` 或 `noul`，并提供 `instructions`
和 `criteria`。可通过 `images` 传入最多 16 张图片（URL、data URL 或本机绝对路径），
通过 `model` 覆盖默认的 `decision-model`。返回包含 `choice`、`score` 或 `noul`，
以及 `probabilities` 和 `confidence`。

### 媒体配置界面

Codex Bridge 桌面控制面板的“媒体”页可配置 Codex 工具的默认值，保存在
`~/.config/copilot-chatgpt/token-plan-media.json`（权限 600），保存后对下一次工具调用生效，
无需重启网关。工具调用时显式传入的参数优先于界面默认值。

- **图像**：默认模型、输出尺寸、数量和水印开关；模型列表同时包含 Token Plan 和 GitHub Copilot 图像模型，也可以手动输入模型 ID。
- **视频**：默认模型、分辨率、宽高比和时长；时长选择“不指定（API 默认）”或设为 0 时不发送该参数，使用模型 API 的默认时长。
- **语音合成**：默认音色（官方系统音色下拉，也支持直接输入自定义音色 ID）、音频格式、采样率和语言提示。当前模型固定为 `qwen-audio-3.0-tts-plus`。
- **输出目录**：可指定所有生成结果的保存目录，留空使用 `~/Documents/Codex-Bridge/token-plan-media`。
- **保存与恢复**：点击“保存媒体配置”后立即生效；点击“恢复默认”恢复内置默认值，仍需点击保存。

`qwen-audio-3.0-tts-plus` 的系统音色 ID 必须与该模型匹配，不能混用其他模型的音色；例如
`longanhuan_v3.6` 是内置默认音色，官方的 `longanlingxin`、`longanlufeng` 也在界面下拉中。
如需使用复刻音色或其他系统音色，在音色输入框中填写完整 ID 即可。

当前 MCP 工具没有覆盖实时语音 WebSocket（`qwen-audio-3.0-realtime-plus`）。模型清单
接口会列出它，但普通对话不能直接调用实时语音。接口说明参见官方
[Token Plan 接入概览](https://help.aliyun.com/zh/model-studio/token-plan-integration-overview)、
[图像生成](https://help.aliyun.com/zh/model-studio/token-plan-image-generation)、
[视频生成](https://help.aliyun.com/zh/model-studio/token-plan-video-generation)、
[语音合成](https://help.aliyun.com/zh/model-studio/token-plan-speech-synthesis) 和
[语音识别](https://help.aliyun.com/zh/model-studio/token-plan-speech-recognition)。

GitHub Copilot 图像调用使用现有的 GitHub Copilot 授权，不额外要求 Token Plan Key；
Token Plan 图像、视频、语音和决策调用使用 `API_GPT_TOKEN_PLAN`。两类调用都会读取
同一份系统代理设置，并遵循 `no_proxy` 中本地地址的例外。

## 用量与 Token 速度

`setup` 会在 Codex 中安装本地插件 `codex-bridge@codex-copilot-deepseek`（源码在仓库的 `codex-plugin/`），并配置用量显示和媒体工具：

- **Codex 插件**：插件提供 `codex_bridge` MCP 服务、`usage_status` 工具、`codex-bridge` 技能和全部媒体工具。桌面端插件列表中会显示 **Codex Bridge**；可以在输入框通过插件选择/提及它，或直接对 Codex 说“显示用量”。工具调用会以 MCP App 形式打开交互式用量面板，包含 DeepSeek 余额、Token Plan 余量、Copilot 用量进度和最近几轮 Token 速度表格，并定时刷新；如果先显示为内联卡片，展开即可进入侧栏标签页。
- **Codex CLI 状态栏**：写入 `[tui]` 的 `status_line_provider`，底部状态栏直接显示当前模型、DeepSeek 余额、Token Plan 余量、Copilot 剩余额度（超出时会标红）和 Token 速度（tok/s）。生成过程中显示网关实时采样速度，空闲时显示最近一轮平均速度。状态栏由插件内同一个 `codex_bridge` stdio MCP 服务提供，Codex 每秒刷新一次，余额和额度缓存 60 秒。
- **网页备用面板**：本地用量服务监听 `127.0.0.1:41438`，可直接在浏览器打开 `http://127.0.0.1:41438/dashboard`。

Token 速度由网关侧的 `speed_monitor.py` 回调实时统计：`sync`/`setup` 会把该模块安装到 `~/.config/copilot-chatgpt/speed_monitor.py` 并登记到 LiteLLM `callbacks`。回调不依赖固定事件白名单，而是从所有流式事件中提取增量文本（Responses API 任意 `*.delta` 事件、done 完整快照的缺失补全、Chat Completions 的文本/推理/工具调用增量；排除二进制音频增量），用 tiktoken 估算已输出 Token 数，按最近 3 秒窗口计算实时 tok/s，每秒写入一份包含最近 240 个采样点的滚动序列 `~/.config/copilot-chatgpt/live-speed.json`（权限 600），并每 10 秒把该 10 秒的平均速度写入 `~/.config/copilot-chatgpt/speed-heatmap.json`（仅保留最近 24 小时）。Qt 界面每秒读取这些文件更新平滑曲线和热力图，鼠标移到热力图点上会显示对应时间区间和平均速度；StatusWorker 每 5 秒同步其他额度信息。空闲时曲线回落到 0 并标注“空闲”。没有网关实时数据时，界面会回退到从 `~/.codex/sessions/` 会话记录解析的平均速度。

数据来源：DeepSeek 官方 `/user/balance` 接口、阿里云百炼 Token Plan 个人版用量接口（通过阿里云 AccessKey 生成临时控制台令牌）、GitHub Copilot `/copilot_internal/user` 接口、网关流式速度回调，以及 `~/.codex/sessions/` 中最新的 Codex 会话记录。查询失败时会显示缓存数据或错误提示，不会影响网关本身。

`enable_mcp_apps` 目前是 Codex 的实验性功能，若 Codex 后续版本调整该扩展机制，相关行为可能变化。

### 用量工具与插件资源

`codex_bridge` MCP 服务同时暴露 `usage_status` 工具和本地 UI 资源：

- `usage_status`：返回额度与最近 Token 速度的文字摘要，并声明交互式资源入口；可在 Codex 对话、Codex CLI 状态栏和桌面端 MCP App 中使用。
- `ui://copilot-chatgpt/statusline`：Codex CLI 状态栏使用的紧凑状态资源。
- `ui://copilot-chatgpt/dashboard`：用量面板使用的完整 UI 资源；面板随工具返回的资源内容显示，并定时刷新。
- 本地用量服务在 `127.0.0.1:41438` 提供网页面板，可在浏览器打开 `http://127.0.0.1:41438/dashboard`。

如果状态栏只显示模型名称，或某个供应商显示“不可用”，请检查对应凭据、网络和网关是否正在运行。用量查询失败不会阻止聊天模型请求。`setup` 会把 `[tui]` 的 `status_line_provider` 指向 `codex_bridge` 的 `usage_status` 工具，并把旧的 `copilot_usage`、`token_plan_media` 状态栏引用迁移到新的服务名。

## 使用与维护

关闭客户端后立即刷新：

```bash
.venv/bin/python bridge.py sync
```

`sync` 会同步 GitHub Copilot、DeepSeek 和 Token Plan 的可用模型，并安装或更新工具调用历史修复模块和流式速度监控模块；更新仓库代码或供应商模型列表后执行一次 `sync`，再重启客户端即可让已有会话继续使用修复后的网关。图形界面启动时也会自动执行一次同步，若 ChatGPT/Codex 正在运行则只记录推迟提示，不会弹出阻塞窗口。

更新发生在插件、技能或插件的默认提示中时，同样的 `sync` 还会比较 `codex-plugin/` 的源码指纹，重新复制插件目录、刷新 Codex 插件缓存，并更新 `config.toml` 的本地插件注册信息。安装或同步后的检查顺序是：先确认 `bridge.py setup` 或 `bridge.py sync` 正常结束；再完全退出并重新打开 Codex，让它读取新的模型目录；随后确认 Codex 插件列表中的 **Codex Bridge** 已启用、MCP 服务名为 `codex_bridge`，并让 Codex 调用 `token_plan_media_models` 或 `usage_status` 验证结果。

也可以直接用命令行启动、停止或重启网关：

```bash
.venv/bin/python bridge.py start
.venv/bin/python bridge.py stop
.venv/bin/python bridge.py restart
```

查看服务、定时器和错误日志（Linux）：

```bash
systemctl --user status copilot-chatgpt.service copilot-chatgpt-sync.timer
systemctl --user list-timers copilot-chatgpt-sync.timer
journalctl --user -u copilot-chatgpt-sync.service -n 50 --no-pager
journalctl --user -u copilot-chatgpt.service -n 50 --no-pager
```

查看服务状态和日志（macOS）：

```bash
launchctl print gui/$(id -u)/com.copilot-chatgpt.gateway
launchctl print gui/$(id -u)/com.copilot-chatgpt.sync
tail -n 50 ~/Library/Logs/copilot-chatgpt/gateway.err.log
tail -n 50 ~/Library/Logs/copilot-chatgpt/sync.err.log
```

同步失败会保留先前的目录；重启失败会尝试恢复旧文件和旧服务。目录名冲突时跳过非本工具管理的条目。若授权失效，请关闭客户端后重新运行 `login`（先按需移走旧的私有 `access-token` 文件），再运行 `sync`。模型选择器不更新时，请确认定时器无错误、客户端及后台进程完全退出后重新启动。

常用诊断命令：

```bash
# 查看当前使用的模型目录和用量面板健康状态
.venv/bin/python - <<'PY'
import json
from pathlib import Path
state = json.loads(Path.home().joinpath('.config/copilot-chatgpt/managed-models.json').read_text())
print('managed models:', len(state.get('models', [])))
print('codex catalog:', Path.home().joinpath('.codex/models.json').exists())
PY
curl -sS http://127.0.0.1:41438/health
```

停止服务（Linux）：

```bash
systemctl --user disable --now copilot-chatgpt-sync.timer copilot-chatgpt.service
```

停止服务（macOS）：

```bash
launchctl bootout gui/$(id -u)/com.copilot-chatgpt.gateway
launchctl bootout gui/$(id -u)/com.copilot-chatgpt.sync
rm ~/Library/LaunchAgents/com.copilot-chatgpt.gateway.plist ~/Library/LaunchAgents/com.copilot-chatgpt.sync.plist
```

需要恢复原配置时，先关闭客户端并停止服务，然后手动比较和恢复 `~/.codex/backup-copilot-chatgpt/` 中的备份。备份是首次安装时的快照，直接覆盖会丢失安装后添加的设置。凭据保存在 `~/.config/copilot-chatgpt/`；确认不再需要后可由本人手动删除。

## 安全与限制

- 网关仅监听 `127.0.0.1:41437`，使用随机主密钥鉴权；本机其他用户仍可能访问监听端口，保护好密钥文件。密钥和 GitHub 授权位于权限受限的用户配置目录（DeepSeek、Token Plan 和 GitHub 授权分别保存在 `deepseek.env`、`token-plan.env` 和 `github-token/`），不写入仓库。用于导入/导出的本地 Key 配置文件（默认 `local-keys.env`）为明文且不加密，请仅保存在可信位置并确认未提交到 Git。
- 目录同步只向固定的 `https://api.githubcopilot.com/models` 发送 GitHub 授权，并分别向 `https://api.deepseek.com/models` 和 Token Plan 兼容模式 `/models` 发送对应的 API Key，均不跟随重定向。默认 GitHub.com 账号已验证；企业自托管端点未实现。
- LiteLLM 遥测被禁用，模型成本表使用本地副本；供应商本身仍会处理 API 请求。使用前请审阅依赖及其隐私条款。
- 媒体和决策工具会把提示词、输入图片、音频、视频引用及其元数据发送给对应的 Token Plan 或 GitHub Copilot 服务；媒体配置会把默认输出目录和媒体偏好保存到 `~/.config/copilot-chatgpt/token-plan-media.json`。不要向不可信的上游提交敏感素材。
- 当前项目只提供这里列出的 Token Plan 和 GitHub Copilot 媒体能力；办公文档生成、Keynote 自动化和音乐生成尚未实现。
- 不会测试或保证自动发现的每个模型、每档推理强度、图片输入、电脑操作、联网搜索、并行工具及长上下文在当前版本均可用。能力声明和实际服务可能发生变化。
- 定时更新不会静默丢弃不支持的推理参数；不兼容时请求会返回错误。请勿公开日志、配置、会话或凭据。

## 测试

```bash
.venv/bin/python -m unittest discover -s tests -v
```

单元测试不需要网络或真实凭据。完整验证还需要真实账号、正在运行的网关和 Codex 客户端；这些调用可能产生费用。

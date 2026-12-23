# Codex + DeepSeek + 阿里云百炼 Token Plan + GitHub Copilot

在使用 Codex 配置的 ChatGPT 桌面端、Codex CLI 中，通过本地网关切换 DeepSeek、阿里云百炼 Token Plan（个人版）和 GitHub Copilot 模型。GitHub Copilot 可用模型从当前账号自动发现，支持 Responses 和 Chat Completions 两类上游；Token Plan 个人版模型使用官方 Responses API。

> 这是非官方项目，不属于 OpenAI、DeepSeek、阿里云或 GitHub。这里的 ChatGPT 桌面端是**使用 Codex 配置的客户端**，不适用于 chatgpt.com，也不代表所有同名客户端都支持自定义模型目录。Copilot 的第三方接入可能受服务条款、组织策略和版本变化影响，请自行确认使用权限。

## 工作方式

```text
Codex 客户端 ──(Responses, 127.0.0.1)──> LiteLLM
                                        ├──> DeepSeek Responses API
                                        ├──> 阿里云百炼 Token Plan 个人版（Responses）
                                        └──> GitHub Copilot（Responses / Chat Completions）
```

DeepSeek 本身原生支持 Responses API，单独使用 DeepSeek **不需要网关**。网关用于在同一个提供商入口切换多家的模型，以及适配 Copilot 的接口。Copilot 订阅不包含 DeepSeek 或 Token Plan API 费用；Token Plan 模型调用消耗套餐额度（超出后可能返回 429）；Copilot 模型调用也可能消耗订阅额度或高级请求，具体以各供应商计费为准。对话、工具结果及发送的文件内容会传给所选模型的供应商。

同步程序每五分钟查询当前账号的 Copilot 模型列表，只添加账号可见、已启用且声明支持流式输出和工具调用的聊天模型。模型的端点、上下文、推理强度和视觉能力从账号返回的元数据生成；模型兼容性依赖 LiteLLM、Codex 和上游，不能保证未来所有模型均可用。失去访问权限的已管理模型从选择器隐藏，但路由保留以免直接破坏旧会话；已撤销的模型仍可能调用失败。

网关会在转发 `/v1/responses` 请求前修复工具调用历史：把被用户消息、推理项等隔开的 `function_call_output` / `custom_tool_call_output` 移回对应工具调用之后，并为缺失输出的旧工具调用补上占位结果，避免严格上游以 `No tool output found for tool call ...` 拒绝整个会话。`sync` 会把修复模块安装到 `~/.config/copilot-chatgpt/tool_call_repair.py` 并登记到 LiteLLM 的 `callbacks` 中。

已知例外：`grok-4.7` 的普通工具调用可用，但它拒绝 Codex `0.178.0-alpha.5` 发送的部分工具格式，故暂时从选择器隐藏。修复兼容性之前，不建议依赖该模型的旧会话。

Codex 启动时读取模型目录。为避免中断对话，同步在检测到 ChatGPT/Codex 进程或网关活动连接时推迟；完全退出客户端后等待定时器执行，或手动执行 `sync`，然后再打开客户端。进程和连接检查是尽力保护，不是跨所有客户端的无竞争事务。

## 安装

目前支持 **Linux（systemd 用户服务）和 macOS（launchd LaunchAgent），Python 3.10–3.15**。需要可用的 GitHub Copilot 账号、DeepSeek API key、可访问 GitHub 和 DeepSeek 的网络，以及支持 `model_catalog_json` 的 Codex 客户端；使用阿里云百炼 Token Plan 时还需要个人版 Token Plan API Key 和可访问 `token-plan.cn-beijing.maas.aliyuncs.com` 的网络。已测试 Codex `0.178.0-alpha.5`；DeepSeek 官方配置要求 Codex 0.164 或更新版。

1. 可选：按 [DeepSeek 官方 Codex 接入指南](https://api-docs.deepseek.com/zh-cn/quick_start/agent_integrations/codex/)配置 DeepSeek，以获得官方的 DeepSeek 模型指令和能力设置。未执行此步骤时，本项目的 `setup`（或界面中的“一键配置 Bridge 与 Codex”按钮）会自动创建 `~/.codex/config.toml`，并在 `~/.codex/models.json` 中补充 `deepseek-flash`、`deepseek-v4-pro` 和 `token-plan-*` 的内置基础条目；已有目录条目不会被覆盖。
2. 克隆本仓库，创建虚拟环境并安装依赖：

   ```bash
   git clone https://github.com/luskyle/codex-copilot-deepseek.git
   cd codex-copilot-deepseek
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

界面支持：

- 查看网关状态、模型数量、GitHub Copilot 授权状态、DeepSeek API key 和 Token Plan API key 状态；
- 查看 DeepSeek 余额、Token Plan 个人版余量、GitHub Copilot 剩余额度和最近一轮 Token 生成速度；
- 一键启动、停止、重启本地网关；
- 在界面中安全保存 DeepSeek API key、Token Plan 个人版 API key 和用于查询 Token Plan 余量的阿里云 AccessKey，保存 API key 后自动重启网关；
- 切换 Codex 默认模型（切换后需完全退出并重新打开 ChatGPT/Codex）；
- 登录或重新授权 GitHub Copilot、立即同步模型、一键配置 Bridge 与 Codex（自动创建/修复 `~/.codex/config.toml`、模型目录和后台服务）；
- 打开用量面板、配置目录、日志目录和 Codex 目录。

同步模型和一键配置仍然需要先完全退出 ChatGPT/Codex 客户端；若检测到客户端正在运行，界面会提示更新已推迟。

## 阿里云百炼 Token Plan（个人版）

本项目只集成了 Token Plan **个人版**，使用百炼官方文档中的 Codex 接入配置：

- API Base URL：`https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`
- 使用 Responses API（`wire_api = "responses"`）
- Token Plan 专属 API Key 以 `sk-sp-` 开头；团队版、按量计费和 Coding Plan 的 Key 与额度互不相通，不在本项目中自动配置
- 模型元数据来自[百炼 Codex 文档](https://docs.bailian.console.aliyun.com/zh/model-studio/codex)；为避免与 DeepSeek 官方模型重名，本地模型 ID 统一加上 `token-plan-` 前缀，例如 `token-plan-auto`、`token-plan-qwen3.8-max`、`token-plan-glm-5.4`

配置 Key 的方式：

- 运行 `bridge.py setup` 时按提示输入（可留空跳过）；
- 在 Qt 界面“阿里云百炼 Token Plan API Key（个人版，可选）”中输入并保存；
- 或手动写入 `~/.config/copilot-chatgpt/token-plan.env`（仅当前用户可读）：

  ```bash
  API_GPT_TOKEN_PLAN=sk-sp-你的key
  ```

保存 Key 后重启网关即可生效。已有安装升级到本版本后，建议重新执行一次 `setup`（或运行一次 `sync`）以补充 Token Plan 路由和模型目录；`sync` 会自动补齐 `token-plan-*` 路由与目录条目。

### Token Plan 余量显示

界面、Codex 状态栏和用量面板会显示 Token Plan 个人版当前周期的剩余百分比、已用百分比和重置时间。`sk-sp-` API Key 只能用于模型调用，不能直接查询额度；百炼个人版额度接口需要使用控制台凭据。本项目会在本机使用阿里云 AccessKey 自动生成临时 CLI 控制台令牌并缓存，再调用百炼官方控制台接口 `zeldaHttp.apikeyMgr./tokenplan/personal/api/v2/usage`。

在以下任一位置配置阿里云 AccessKey 即可：

- Qt 界面“阿里云百炼 Token Plan（个人版）”区域填写 AccessKey ID 和 AccessKey Secret 并保存；
- 或在 `~/.config/copilot-chatgpt/token-plan.env` 中写入（权限 600）：

  ```bash
  ALIBABA_CLOUD_ACCESS_KEY_ID=你的AccessKeyId
  ALIBABA_CLOUD_ACCESS_KEY_SECRET=你的AccessKeySecret
  ```

也可以使用 `BAILIAN_ACCESS_KEY_ID` / `BAILIAN_ACCESS_KEY_SECRET` 环境变量或 `ALIBABA_CLOUD_SECURITY_TOKEN` 临时凭证；如果已有可用的控制台访问令牌，可写入 `TOKEN_PLAN_CONSOLE_ACCESS_TOKEN`。未配置 AccessKey 时，其余功能不受影响，只显示“未配置”。

额度数据 60 秒缓存一次；如需在百炼控制台直接查看完整账单和用量，可打开“个人版用量详情”。若请求返回 `429 Allocated quota exceeded` 或 `Your token-plan quota has been exhausted`，表示当前订阅月额度已用尽，需要等待额度重置、购买用量包或升级套餐。

## 用量与 Token 速度

`setup` 会在 Codex 中安装本地插件 `copilot-usage@codex-copilot-deepseek`（源码在仓库的 `codex-plugin/`），并配置用量显示：

- **Codex 插件**：插件提供 `copilot_usage` MCP 服务、`usage_status` 工具和 `copilot-usage` 技能。桌面端插件列表中会显示 **Copilot Usage**；可以在输入框通过插件选择/提及它，或直接对 Codex 说“显示用量”。工具调用会以 MCP App 形式打开交互式用量面板，包含余额、Copilot 用量进度和最近几轮 Token 速度表格，并定时刷新；如果先显示为内联卡片，展开即可进入侧栏标签页。
- **Codex CLI 状态栏**：写入 `[tui]` 的 `status_line_provider`，底部状态栏直接显示当前模型、DeepSeek 余额、Copilot 剩余额度（超出时会标红）和最近一轮的输出速度（tok/s）。状态栏由插件的 `usage_mcp.py` stdio MCP 服务提供，Codex 每秒刷新一次，余额和额度缓存 60 秒。
- **网页备用面板**：本地用量服务监听 `127.0.0.1:41438`，可直接打开 `http://127.0.0.1:41438/dashboard`，或在 Qt 面板点击“打开用量面板”。

数据来源：DeepSeek 官方 `/user/balance` 接口、阿里云百炼 Token Plan 个人版用量接口（通过阿里云 AccessKey 生成临时控制台令牌）、GitHub Copilot `/copilot_internal/user` 接口，以及 `~/.codex/sessions/` 中最新的 Codex 会话记录（用于计算每轮输出 Token 速度）。查询失败时会显示缓存数据或错误提示，不会影响网关本身。

`enable_mcp_apps` 目前是 Codex 的实验性功能，若 Codex 后续版本调整该扩展机制，相关行为可能变化。

## 使用与维护

关闭客户端后立即刷新：

```bash
.venv/bin/python bridge.py sync
```

`sync` 也会安装或更新工具调用历史修复模块；更新仓库代码后执行一次 `sync`，再重启客户端即可让已有会话继续使用修复后的网关。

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

- 网关仅监听 `127.0.0.1:41437`，使用随机主密钥鉴权；本机其他用户仍可能访问监听端口，保护好密钥文件。密钥和 GitHub 授权位于权限受限的用户配置目录（DeepSeek、Token Plan 和 GitHub 授权分别保存在 `deepseek.env`、`token-plan.env` 和 `github-token/`），不写入仓库。
- 目录同步只向固定的 `https://api.githubcopilot.com/models` 发送 GitHub 授权，不跟随重定向。默认 GitHub.com 账号已验证；企业自托管端点未实现。
- LiteLLM 遥测被禁用，模型成本表使用本地副本；供应商本身仍会处理 API 请求。使用前请审阅依赖及其隐私条款。
- 不会测试或保证自动发现的每个模型、每档推理强度、图片输入、电脑操作、联网搜索、并行工具及长上下文在当前版本均可用。能力声明和实际服务可能发生变化。
- 定时更新不会静默丢弃不支持的推理参数；不兼容时请求会返回错误。请勿公开日志、配置、会话或凭据。

## 测试

```bash
.venv/bin/python -m unittest discover -s tests -v
```

单元测试不需要网络或真实凭据。完整验证还需要真实账号、正在运行的网关和 Codex 客户端；这些调用可能产生费用。

# Codex + DeepSeek + GitHub Copilot

在使用 Codex 配置的 ChatGPT 桌面端、Codex CLI 中，通过本地网关切换 DeepSeek 和 GitHub Copilot 模型。GitHub Copilot 可用模型从当前账号自动发现，支持 Responses 和 Chat Completions 两类上游。

> 这是非官方项目，不属于 OpenAI、DeepSeek 或 GitHub。这里的 ChatGPT 桌面端是**使用 Codex 配置的客户端**，不适用于 chatgpt.com，也不代表所有同名客户端都支持自定义模型目录。Copilot 的第三方接入可能受服务条款、组织策略和版本变化影响，请自行确认使用权限。

## 工作方式

```text
Codex 客户端 ──(Responses, 127.0.0.1)──> LiteLLM
                                        ├──> DeepSeek Responses API
                                        └──> GitHub Copilot（Responses / Chat Completions）
```

DeepSeek 本身原生支持 Responses API，单独使用 DeepSeek **不需要网关**。网关用于在同一个提供商入口切换两家的模型，以及适配 Copilot 的接口。Copilot 订阅不包含 DeepSeek API 费用；Copilot 模型调用也可能消耗订阅额度或高级请求，具体以各供应商计费为准。对话、工具结果及发送的文件内容会传给所选模型的供应商。

同步程序每五分钟查询当前账号的 Copilot 模型列表，只添加账号可见、已启用且声明支持流式输出和工具调用的聊天模型。模型的端点、上下文、推理强度和视觉能力从账号返回的元数据生成；模型兼容性依赖 LiteLLM、Codex 和上游，不能保证未来所有模型均可用。失去访问权限的已管理模型从选择器隐藏，但路由保留以免直接破坏旧会话；已撤销的模型仍可能调用失败。

已知例外：`grok-4.7` 的普通工具调用可用，但它拒绝 Codex `0.178.0-alpha.5` 发送的部分工具格式，故暂时从选择器隐藏。修复兼容性之前，不建议依赖该模型的旧会话。

Codex 启动时读取模型目录。为避免中断对话，同步在检测到 ChatGPT/Codex 进程或网关活动连接时推迟；完全退出客户端后等待定时器执行，或手动执行 `sync`，然后再打开客户端。进程和连接检查是尽力保护，不是跨所有客户端的无竞争事务。

## 安装

目前仅支持 **Linux、systemd 用户服务、Python 3.10–3.15**。需要可用的 GitHub Copilot 账号、DeepSeek API key、可访问 GitHub 和 DeepSeek 的网络，以及支持 `model_catalog_json` 的 Codex 客户端。已测试 Codex `0.178.0-alpha.5`；DeepSeek 官方配置要求 Codex 0.164 或更新版。

1. 先按 [DeepSeek 官方 Codex 接入指南](https://api-docs.deepseek.com/zh-cn/quick_start/agent_integrations/codex/)配置 DeepSeek。确认 `~/.codex/config.toml` 和包含 `deepseek-flash`、`deepseek-v4-pro` 的 `~/.codex/models.json` 已生成。官方目录包含 DeepSeek 的模型指令和能力设置，本项目不会将其复制进仓库。
2. 克隆本仓库，创建虚拟环境并安装依赖：

   ```bash
   git clone https://github.com/luskyle/codex-copilot-deepseek.git
   cd codex-copilot-deepseek
   python3 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   ```

3. 使用 LiteLLM 的 GitHub 设备授权流程登录。根据终端显示的地址和一次性代码在浏览器授权：

   ```bash
   .venv/bin/python bridge.py login
   ```

4. 完全退出 ChatGPT/Codex 及其正在使用网关的请求后，执行：

   ```bash
   .venv/bin/python bridge.py setup
   ```

   首次运行会隐藏输入 DeepSeek API key；已有本项目配置时会复用私有凭据，不会再次询问。脚本设置本地提供商、配置系统服务并同步模型，保留其他 Codex 配置项；默认选择 DeepSeek Flash。原始 Codex 配置和模型目录首次备份到 `~/.codex/backup-copilot-chatgpt/`。保留仓库目录及虚拟环境：systemd 服务依赖其中的脚本和可执行文件。

5. 打开或重启客户端，在模型选择器中选择 `DeepSeek-*` 或 `Copilot ...`。

首次 setup 后，将来重启服务也会使用最后成功同步的目录。服务和定时器在用户 systemd 会话中运行；系统是否在用户退出登录后继续运行取决于系统的 user lingering 设置，本项目不会修改该设置。

## 使用与维护

关闭客户端后立即刷新：

```bash
.venv/bin/python bridge.py sync
```

查看服务、定时器和错误日志：

```bash
systemctl --user status copilot-chatgpt.service copilot-chatgpt-sync.timer
systemctl --user list-timers copilot-chatgpt-sync.timer
journalctl --user -u copilot-chatgpt-sync.service -n 50 --no-pager
journalctl --user -u copilot-chatgpt.service -n 50 --no-pager
```

同步失败会保留先前的目录；重启失败会尝试恢复旧文件和旧服务。目录名冲突时跳过非本工具管理的条目。若授权失效，请关闭客户端后重新运行 `login`（先按需移走旧的私有 `access-token` 文件），再运行 `sync`。模型选择器不更新时，请确认定时器无错误、客户端及后台进程完全退出后重新启动。

停止服务：

```bash
systemctl --user disable --now copilot-chatgpt-sync.timer copilot-chatgpt.service
```

需要恢复原配置时，先关闭客户端并停止服务，然后手动比较和恢复 `~/.codex/backup-copilot-chatgpt/` 中的备份。备份是首次安装时的快照，直接覆盖会丢失安装后添加的设置。凭据保存在 `~/.config/copilot-chatgpt/`；确认不再需要后可由本人手动删除。

## 安全与限制

- 网关仅监听 `127.0.0.1:41437`，使用随机主密钥鉴权；本机其他用户仍可能访问监听端口，保护好密钥文件。密钥和 GitHub 授权位于权限受限的用户配置目录，不写入仓库。
- 目录同步只向固定的 `https://api.githubcopilot.com/models` 发送 GitHub 授权，不跟随重定向。默认 GitHub.com 账号已验证；企业自托管端点未实现。
- LiteLLM 遥测被禁用，模型成本表使用本地副本；供应商本身仍会处理 API 请求。使用前请审阅依赖及其隐私条款。
- 不会测试或保证自动发现的每个模型、每档推理强度、图片输入、电脑操作、联网搜索、并行工具及长上下文在当前版本均可用。能力声明和实际服务可能发生变化。
- 定时更新不会静默丢弃不支持的推理参数；不兼容时请求会返回错误。请勿公开日志、配置、会话或凭据。

## 测试

```bash
.venv/bin/python -m unittest discover -s tests -v
```

单元测试不需要网络或真实凭据。完整验证还需要真实账号、正在运行的网关和 Codex 客户端；这些调用可能产生费用。

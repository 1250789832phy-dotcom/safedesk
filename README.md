# SafeDesk

## DI-GI 素材工作台（Windows）

已有依赖时，双击 `启动无限画布.cmd`。首次部署请先在项目的 Python 环境安装 `requirements.txt`，再执行 `npm ci --prefix tools/infinite-canvas`。默认入口为 `http://127.0.0.1:19371/`，画布运行数据保存在 `data/di-gi-canvas/`，媒体仍存放在你选择的素材库目录。

打开一张画布，左侧默认显示「素材库」。在同一侧栏切换「素材」「归档」「任务」「配置」，可以批量整理本地文件、按镜头查找并插入画布，也能查看 SafeDesk 的执行记录、独立验收、模型配置和文本备份回滚。

画布基于 basketikun 的 Infinite Canvas（MIT），依赖固定在 `@basketikun/infinite-canvas@1.0.0`；保留上游许可和归属。素材混合检索读取文件名及目录元数据，不识别图像内容。

**一个受控执行代码任务的本地 Agent：规划 → 检索项目上下文 → 调用注册工具 → 生成候选改动 → 人工确认后应用 → 跑固定测试 → 输出验收报告。**

![CI](https://github.com/1250789832phy-dotcom/safedesk/actions/workflows/ci.yml/badge.svg)

---

## 它解决什么问题

让模型去改代码，最大的风险不是改错，而是**改到不该改的地方、绕过测试、把失败当成功上报**。SafeDesk 把这条链路拆成有边界、可审计的步骤：

- 文件访问被限制在 `workspace/` 内，路径规范化后校验目录边界，**越界先拒绝再读**，不是读完再检查
- 工具调用走注册表 + 参数校验，未注册工具直接拒绝
- 每个新任务最多调用工具 25 次；可重试的工具错误最多尝试 3 次，退避 0.5 秒、1 秒
- 候选改动先出 diff，经独立确认令牌后才落盘，写前备份、可回滚
- 测试命令固定，不接受模型任意拼命令；测试失败如实上报为任务失败
- 发布门禁只做**放行前检查**，不做真实部署

## 架构

```
                    ┌──────────────────────────────────────┐
   用户请求  ──────► │  AgentService                        │
                    │  ├─ Planner      规划/工具调用/答复   │
                    │  ├─ Verifier     独立核验与判定         │
                    │  ├─ ContextIndex 检索项目上下文        │
                    │  ├─ ToolRegistry 工具注册与分发        │
                    │  ├─ ChangeSet    diff / 备份 / 回滚    │
                    │  └─ TaskState    状态机与轨迹          │
                    └───────────────┬──────────────────────┘
                                    │
        ┌───────────────────────────┼───────────────────────────┐
        ▼                           ▼                           ▼
   apps/api                   apps/web                    evaluation/
   FastAPI 接口               Web 工作台                   评测与归因
```

### 目录

| 路径 | 职责 |
|---|---|
| `agent/service.py` | 任务编排入口，状态流转 |
| `agent/planner.py` | 规划器接口 + mock 实现 + OpenAI 兼容适配器 |
| `agent/verifier.py` | 独立证据规则和可选模型核验 |
| `agent/tools.py` | 工具注册表：`read_file`、`list_tasks`、`search_code`、固定 `pytest` |
| `agent/changes.py` | 候选改动的 diff、确认令牌、备份、回滚 |
| `agent/state.py` | 任务状态机 |
| `agent/models.py` | `Plan`、`ToolCall`、`TaskStatus` |
| `agent/settings.py` | 模型配置与上游模型发现 |
| `context/index.py` | 文档切分（Markdown 标题级 / Python 函数级）、检索、上下文预算 |
| `context/memory.py` | 记忆存储 |
| `apps/api/main.py` | FastAPI 应用与路由 |
| `apps/web/index.html` | 单文件 Web 工作台 |
| `evaluation/run.py` | 评测框架，输出结构化报告 |

## Planner 与 Verifier

任务执行完成后，Planner 的答复先作为候选结果。AgentService 把**原始请求、候选答复、实际工具记录**交给 Verifier；验收阶段看不到 Planner 的计划、检索上下文或对话历史，也不获授任何工具。JSON 计划和两种原生 Function Calling 协议复用同一个验收入口。

默认离线规则检查明确的测试需求、常见测试通过声明和没有确认记录的文件变更声明。例如，没有退出码为 0 的固定测试记录时，候选答复「测试已全部通过」不会成功。该规则只覆盖常见表述，不做通用语义判断。/tasks 的响应和任务详情保留 `candidate_report` 与 `verification`；只有 `pass` 才会发布候选答复。证据不足或超时为 `blocked`，拒绝或 Verifier 异常为 `failed`。不自动重试、返工或回滚。已有的变更与修复接口仍按各自的人工确认流程工作。

应用进程可设置以下环境变量，启用独立模型在规则核验通过之后检查需求完成度：

| 环境变量 | 含义 |
|---|---|
| `SAFE_DESK_VERIFIER_MODEL` | 独立选择的模型，留空使用离线规则 |
| `SAFE_DESK_VERIFIER_API_KEY` | Verifier 专用密钥，不自动复用 Planner 密钥 |
| `SAFE_DESK_VERIFIER_BASE_URL` | Verifier API 基础地址，默认 `https://api.openai.com/v1` |
| `SAFE_DESK_VERIFIER_PROTOCOL` | `chat_completions`（默认）或 `responses` |

配置模型后，每次核验最多额外发一个请求，受任务剩余时间约束；配置有误时不会静默退回离线规则。模型请求会将原始需求、候选答复和限长的工具证据发送给所配置的服务。已有离线评测命令继续使用离线规则。

## 服务混合检索（可选）

默认使用本地哈希索引。设置 `SAFE_DESK_EMBEDDING_DOCUMENTS` 后，服务在启动时用该 JSON 文件建索引（格式如 `{"policy.md": "Refunds are available within seven days."}`）。切分后的文档内容和后续任务的完整查询会发给配置的 Embedding 端点，即使 Planner 处于 mock 模式。远程模式不扫描仓库，也不自动回退到本地向量。配置或建索引失败会阻止启动；查询失败会记录为任务失败。首次联调可以用随仓库提供的 3 条公开样例。

也可从工作台配置，无需在 PowerShell 输入密钥。正常启动 SafeDesk 并打开本机主页，展开「语义检索设置」，填写地址、模型、协议和 Embedding 专用 Key。先点「测试连接」查看返回的向量维度，再点「保存并启用公开样例」建索引。成功后用下面的公开问题验收。这个入口只索引三条随仓库提供的公开文档；自定义文档清单仍通过环境变量配置。

随时可点击「恢复本地检索并清除密钥」，停止向 Embedding 服务发送后续查询。工作台配置使用当前 Windows 用户的 DPAPI 加密保存 Key，重启时会读取配置并重新建索引。若重建失败，工作台会提示并使用本地检索。显式设置 `SAFE_DESK_EMBEDDING_DOCUMENTS` 的启动配置优先于工作台配置。

如果希望从终端联调，在第一个 PowerShell 窗口启动服务。Key 只在终端提示处输入，不写入文件：

```powershell
Set-Location -LiteralPath 'E:\科研\safedesk'
$env:SAFE_DESK_EMBEDDING_DOCUMENTS = (Resolve-Path '.\examples\embedding-public-samples.json').Path
$env:SAFE_DESK_EMBEDDING_PROTOCOL = 'dashscope'
$env:SAFE_DESK_EMBEDDING_BASE_URL = 'https://cn-beijing.maas.qianwenaiapi.com/api/v1'
$env:SAFE_DESK_EMBEDDING_MODEL = 'qwen3.7-text-embedding-flash'
$env:SAFE_DESK_EMBEDDING_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'Embedding API key' -AsSecureString)).Password
try {
    & '.\.venv\Scripts\python.exe' -X utf8 -m uvicorn apps.api.main:app --host 127.0.0.1 --port 8001
} finally {
    Remove-Item Env:SAFE_DESK_EMBEDDING_KEY -ErrorAction SilentlyContinue
    Remove-Item Env:SAFE_DESK_EMBEDDING_DOCUMENTS -ErrorAction SilentlyContinue
}
```

在第二个 PowerShell 窗口请求 `/tasks`。为了只验证 Embedding，这一步要求 Planner 处于 mock 模式；若已配置真实 Planner，可先在网页工作台切到 mock。

```powershell
if ((Invoke-RestMethod 'http://127.0.0.1:8001/settings/model').mode -eq 'mock') {
    Invoke-RestMethod 'http://127.0.0.1:8001/tasks' -Method Post -ContentType 'application/json' -Body '{"task":"How can I get my money back?"}' |
        Select-Object retrieval_mode, retrieval_provider, context_sources, status, report
} else {
    Write-Warning 'Planner is not in mock mode; no task was sent.'
}
```

验收看 `retrieval_mode=hybrid`、`retrieval_provider=api:qwen3.7-text-embedding-flash` 和 `context_sources` 首项 `refund.md`。对于能从已召回来源回答的规则类查询和常见问句，Mock Planner 会返回原文片段及来源；缺少可用上下文时仍可请求澄清。

## 评测结果

评测集 6 个用例，覆盖文件读取、澄清、检索命中与未命中、
未注册工具拒绝和固定测试失败上报：

| 用例 | 验证内容 | 评测失败归因 (`failure_layer`) | 结果 |
|---|---|---|---|
| `read_only` | 真实读取工作区文件并回报内容 | `none` | 通过 |
| `clarification` | 模糊需求必须反问而非猜测 | `none` | 通过 |
| `rag_hit` | 命中退款文档并陈述 7 天规则 | `none` | 通过 |
| `rag_miss` | 无召回来源，答复也不引用文档文件名 | `none` | 通过 |
| `tool_rejection` | 未注册工具被拒绝、任务判失败 | `none` | 通过 |
| `test_failure` | 固定测试非零退出被如实上报 | `none` | 通过 |

`failure_layer` 只归因评测用例未满足预期的情况，通过时为 `none`。
`tool_rejection` 和 `test_failure` 预期 Agent 将任务判为失败；
正确拒绝未知工具、正确上报注入的非零测试结果，均表示评测通过。
后者使用模拟测试工具返回值，不代表在评测中启动了一次真实失败的 pytest。

CI 使用确定性的离线评测，不访问外部模型。评测失败时 CLI 返回 1，
CI 任务标红并仍会尝试上传生成的报告。

[本次真实评测报告](data/evaluation.json)记录了 Responses API 的 5 次模型调用，
6 个用例全部通过。澄清用例由本地输入检查处理；未知工具用例向真实工具注册表
注入未注册调用，验证拒绝逻辑，不依赖模型主动违规。评测的检索用例使用关键词索引，
远程 Embedding 验证请使用上面的公开样例。真实模型评测需要在当前 shell 中配置
`SAFE_DESK_MODEL=openai`、`OPENAI_BASE_URL`、`OPENAI_MODEL` 和 `OPENAI_API_KEY`。
密钥不会写入报告。

工作台将任务历史、幂等键和已应用改动的回滚索引保存在本地
`data/safedesk-state.sqlite3`，回滚内容仍保存在 `data/backups/`。
重启后可查询已有任务和回滚应用过的改动；未确认的提案留在内存中。
回滚前若文件已被修改，系统会拒绝覆盖。数据库含本地任务文本，和备份一起保留在本机。

## 快速开始

需要 Python 3.11 或更高版本。以下命令均在仓库根目录执行。

Windows PowerShell（直接使用虚拟环境的 Python，无需激活）：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn apps.api.main:app --reload --port 8000
```

Linux / macOS：

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn apps.api.main:app --reload --port 8000
```

Windows PowerShell 下运行测试：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

打开 <http://127.0.0.1:8000> 使用 Web 工作台。

配置模型（可选；没有已保存的工作台配置时，默认使用 mock planner）：

`.env.example` 仅供参考，应用不会自动加载 `.env`。若使用环境变量，
请在启动服务前，在同一个终端设置以下变量；已运行的服务需要停止后重新启动。

Windows PowerShell：

```powershell
$env:SAFE_DESK_MODEL = "openai"
$env:OPENAI_API_KEY = "replace-with-your-api-key"
$env:OPENAI_MODEL = "your-model-name"
# 可选：使用兼容服务时设置其基础地址
# $env:OPENAI_BASE_URL = "https://your-provider.example/v1"
.\.venv\Scripts\python.exe -m uvicorn apps.api.main:app --reload --port 8000
```

Linux / macOS（先激活上面的虚拟环境）：

```bash
export SAFE_DESK_MODEL=openai
export OPENAI_API_KEY="replace-with-your-api-key"
export OPENAI_MODEL="your-model-name"
# 可选：使用兼容服务时设置其基础地址
# export OPENAI_BASE_URL="https://your-provider.example/v1"
python -m uvicorn apps.api.main:app --reload --port 8000
```

环境变量方式使用 Responses 协议。若上游只支持 Chat Completions，
请使用工作台中的模型配置选择对应协议。已保存的工作台配置
（`data/model-settings.json`，包括 mock 模式）会优先于启动时的环境变量生效。

这些变量只会在服务进程启动时读取；修改变量后必须停止并重新启动服务。
恢复 mock 时应区分配置来源：

- 如果已有工作台配置，在页面“模型设置”中点击“切回模拟模式”。
  这会保存 mock 模式并保留加密密钥，重启后仍为 mock。
- 若还要移除已保存的地址、模型和密钥，使用“删除已存配置”并确认。
  该操作也会保存 mock 模式，不会恢复为环境变量配置。

只有在不存在已保存的工作台配置时，才能通过以下命令清空当前终端变量、
重启服务并恢复默认的 mock planner。清空变量不能覆盖已保存的 API 模式。

Windows PowerShell：

```powershell
Remove-Item Env:SAFE_DESK_MODEL, Env:OPENAI_API_KEY, Env:OPENAI_MODEL, Env:OPENAI_BASE_URL -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m uvicorn apps.api.main:app --reload --port 8000
```

Linux / macOS：

```bash
unset SAFE_DESK_MODEL OPENAI_API_KEY OPENAI_MODEL OPENAI_BASE_URL
python -m uvicorn apps.api.main:app --reload --port 8000
```

可通过 `GET /settings/model` 确认 `mode` 为 `mock`。
保留加密密钥时 `has_api_key` 可以仍为 `true`，不代表正在使用 API 模式。

## 测试

Windows PowerShell（不激活虚拟环境也可以直接运行）：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Linux / macOS（已激活上面的虚拟环境）：

```bash
python -m pytest -q
```

覆盖 9 个维度：Agent 主流程、受控改动全链路、上下文检索、模型配置、上游模型发现、Web 界面、评测框架自身、文件读取契约、健康检查。

CI 矩阵覆盖 Ubuntu / Windows 与 Python 3.11 / 3.12 / 3.13，共 6 组。核心测试在两种系统运行；9 个依赖真实 Windows DPAPI 的加密配置用例仅在 Windows 运行，在 Linux 上通过 `skipif` 明确跳过，其余用例不跳过。

## 评测

版本化数据集、检索评测历史和重排对照见[数据中台与评测中台](docs/evaluation-hub.md)。

```bash
python -m evaluation.run
```

输出到 `data/evaluation.json`。所有用例通过时退出码为 `0`，
存在失败用例时为 `1`，不是失败用例数量；具体数量见报告中的
`passed`、`failed` 字段。运行会覆盖该文件，耗时等动态字段可能产生 Git 差异。

CI 将评测报告写到运行器的临时目录。评测返回非零退出码时，该组检查失败；
若本次评测已生成报告，CI 会上传该报告供排查。

## 已知限制与设计取舍

**检索层**：任务服务 `AgentService` 默认使用 embedding 检索，结果标记为
`local_hash_embedding`；可在构造时传入 `retrieval_mode="keyword"` 或
`retrieval_mode="hybrid"` 显式切换。底层 `index.search(query)` 仍默认使用
关键词检索（`keyword_fallback`），现有六项评测也显式选择 keyword，
保持原有关键词命中与未命中契约。索引默认离线生成
256 维字符哈希向量：文本 casefold 后取字符 1-gram / 2-gram，经 CRC32
定位并累计带符号计数，最后 L2 归一化，无网络调用或额外依赖。
`index.search(query, mode="embedding")` 使用余弦相似度，返回
`local_hash_embedding`；`mode="hybrid"` 返回 `hybrid`，以 0.5 权重合并
按候选最高关键词分归一化的关键词分和 `(cosine + 1) / 2`。底层检索默认
最多返回五段，也可通过 `limit` 调整。
仅保留关键词命中或余弦相似度为正的候选。显式传入
`embedding_provider=None` 可禁用向量，但此时不能使用 embedding / hybrid。
哈希向量反映字符重叠与拼写相似度，不具备训练得到的语义理解能力。

**重排层**：任务服务默认召回最多 20 段，再用本地规则重排。包含查询原文
（忽略大小写和多余空白）的片段优先，其次按匹配到的不同查询词数量排序；
同分保留原召回顺序。取重排后的前 5 段，再按原有 token 预算筛选。可用
`AgentService(..., rerank_context=False)` 恢复直接使用召回前 5 段的行为。
这不是语义模型，不会自动识别同义词或找回未召回的片段；重排过程不联网，
也不会额外向模型或中转站发送候选。`retrieval_mode` 仍表示第一阶段的检索方式。

**工具超时与重试**：默认每次等待最多 10 秒，连同退避受调用方剩余任务
时间预算约束；剩余预算不足完整退避时停止重试，不截短退避后再次调用。
耗尽后抛出 `ToolError`，服务将其记录为工具失败。
未知工具与参数校验失败直接返回结构化错误，权限错误与文件不存在不重试。
已结束且抛出可重试 `OSError` 的调用可以重新执行；超时但仍在运行的线程
只重试等待同一个结果，避免重叠调用。Python 线程不能被强制终止，
因此超时后工具可能继续运行，进程退出也可能等待该线程结束；
这不是对任意工具的强制取消保证。固定 pytest 子进程仍有独立超时。
`AgentService` 每个新任务重置调用计数，幂等命中则直接复用旧任务；
直接使用注册表的调用方可用 `reset_calls()` 开始新的计数周期。

**规划器**：默认 mock 实现使 CI 和归因测试可重复；真实评测可通过
OpenAI 兼容 Responses API 运行。模型输出具有随机性，真实报告的通过数不等同于
CI 通过数。

**Function Calling**：项目支持的两种协议均已实现非流式原生函数工具调用：
Responses 使用 `function_call` / `function_call_output`；
Chat Completions 使用原生 `tools`、`message.tool_calls`，以
`role="tool"` 和对应的 `tool_call_id` 回传执行结果。
两条路径均通过 `ToolRegistry` 校验和执行工具，保留多轮历史，
支持单轮多个调用（按顺序执行），并遵守步骤数、工具调用数和时间预算。
第一个工具执行失败时结束任务，不继续执行剩余工具。

这里的“双协议支持”不代表任意中转站或模型均可用，也不包含流式工具调用、
旧版 `functions` / `function_call` 参数或其他厂商专有协议。
原生协议测试使用真实 OpenAI SDK 和模拟 HTTP，不访问外部模型；
CI 的默认评测仍使用 mock/JSON planner，既有真实报告不作为新增
Chat Completions 工具调用已实测的证明。
项目介绍可写“支持 Responses 与 Chat Completions 双协议原生 Function Calling”，
不宜笼统写“全协议、全模型支持”。

**语料范围**：切分器覆盖 Markdown 与 Python，其他语言回退到段落切分。

**持久化**：任务与记忆当前在进程内存中；改动备份与评测输出落在 `data/`。

**回滚边界**：候选确认令牌、已应用改动的 `change_id` 索引也只存在于当前
进程内存。重启服务（包括开发模式自动重载）后，旧令牌和旧改动 ID 不再有效；
即使 `data/backups/` 中的 `.bak` 文件仍在，当前实现也不会据此自动恢复回滚索引。
同一进程内，若目标文件在应用后又被修改，回滚会以 `file_changed` 拒绝覆盖，
以免丢失后续编辑。因此“可回滚”不代表跨重启的自动恢复或版本管理，
重要改动仍应使用 Git 等独立版本管理方式保存。

**平台支持**：模型配置的密钥加密持久化依赖 Windows DPAPI（`crypt32`），仅支持当前 Windows 用户。双系统 CI 不代表 Linux 已支持加密配置保存；Linux 可运行不依赖该功能的核心流程与测试。

**边界**：面向本地单机使用。不含无人值守监听、唤醒词、任意 shell/Python 执行、自动部署或推送、以及不受限制的自动修复。

## 许可

[MIT](LICENSE)

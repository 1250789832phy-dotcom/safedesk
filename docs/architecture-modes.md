# SafeDesk 架构实验入口

默认 /tasks 维持原有 Planner → 工具执行 → Verifier 流程。/architecture 是另外一组只接受本机请求的 API，用提交进来的文本文档验证调度、证据检查和数据回流。文档名只是标签；运行时不读取同名磁盘文件，也不执行文档里的指令。它只输出引用原文。成功表示引用存在且覆盖非停用词查询词，不是语义正确性的证明。请使用测试数据：任务文档和结果会保存在本机 SQLite 中。

候选角色默认使用离线规则。需要真实候选模型时，先在网页的“模型设置”中保存并测试 Planner/API 配置，然后创建任务时显式传 `use_model: true`。候选模型只收到查询、各来源的短摘录及角色反馈，只能返回已有来源标签；原文提取和规则核验仍在本地执行。配置缺失、超时、上游错误或响应格式不合规时任务失败，不会回退到离线规则。若 `AgentService` 配置了独立 Verifier，它只会在本地规则核验通过后另行核验候选；其 `SAFE_DESK_VERIFIER_*` 配置与 Planner/API 凭证分开，调用数单独记录。

## 运行一次

在项目根目录用 PowerShell 启动服务：

    ./.venv/Scripts/python.exe -m uvicorn apps.api.main:app --host 127.0.0.1 --port 8000

然后通过本机 /docs 操作，或在另一终端运行：

    $root = 'http://127.0.0.1:8000/architecture'
    $task = @{mode='moa'; query='refund policy'; documents=@{'policy.md'='Refund policy: seven days.'}}
    $queued = Invoke-RestMethod "$root/tasks" -Method Post -ContentType 'application/json' -Body ($task | ConvertTo-Json)
    $worker = @{worker='demo'; skills=@('knowledge','code')}
    Invoke-RestMethod "$root/work" -Method Post -ContentType 'application/json' -Body ($worker | ConvertTo-Json)
    Invoke-RestMethod "$root/tasks/$($queued.id)"

一个 /work 请求最多取一个任务。可以用不同进程同时发起 /work；SQLite 按技能进行原子认领。过期任务在下一次认领时恢复一次，可复用已保存的候选引用；旧 Worker 无法提交结果。超过恢复次数后由下一次认领标为终止。可启动独立 Worker 持续轮询，停止后可由另一进程接手；没有跨任务的 Worker 对话记忆。外部模型回调必须自行遵守超时，应用只能停止等待，不能强杀线程。

| 模式 | 所执行的动作及边界 |
| --- | --- |
| pipeline | 先选引用，再由独立执行函数取原文，最后由程序检查证据 |
| central / hierarchical | 中央入口选择通用 Worker；分层入口区分代码和文档角色。暂不含会递归拆分子任务的多级模型网络 |
| market | Worker 通过共享 SQLite 队列按技能竞争认领；未接分布式消息总线 |
| review_critic | 候选和另一条审查路径对比来源覆盖，最后仍独立验收 |
| debate / moa | 两个策略产生候选。Debate 把领先来源和分数交给一次修订并设有停止条件；MoA 由程序 Judge 选引用。默认是规则策略；`use_model: true` 时两个候选角色分别调用真实模型并行生成来源建议 |
| orbit | 组合技能认领、候选选择、检查点和终验；不是厂商实现的复刻 |
| trident | 受约束的来源建议、程序权限边界与独立验收。未实现三 LLM 的完整体系 |
| probe / beam | 兼容后端可通过 create_app(architecture_runtime=...) 注入。没配置时返回 unavailable，不使用文本文字推断隐层。未内置探针或 Beam 模型 |

使用真实候选模型（PowerShell）：

    $root = 'http://127.0.0.1:8000/architecture'
    $task = @{mode='moa'; use_model=$true; query='refund policy'; documents=@{'policy.md'='Refund policy: seven days.'}}
    $queued = Invoke-RestMethod "$root/tasks" -Method Post -ContentType 'application/json' -Body ($task | ConvertTo-Json -Depth 5)
    $worker = @{worker='real-model'; skills=@('knowledge','code')}
    $result = Invoke-RestMethod "$root/work" -Method Post -ContentType 'application/json' -Body ($worker | ConvertTo-Json)
    Invoke-RestMethod "$root/tasks/$($queued.id)"

`model_usage.candidate_calls` 记录候选角色实际发出的模型请求数；`independent_verifier` 是 `rules`、`model` 或 `unavailable`，`independent_verifier_calls` 单独计数。当前 `beam` 与 `probe` 仍需各自兼容后端；普通聊天补全不能代表 Beam 或隐层探针。

要让 Worker 持续轮询而无需手动触发 /work，在另一个终端启动：

    ./.venv/Scripts/python.exe -m agent.architecture_worker --worker local-worker --skill knowledge --skill code

加 --once 只尝试取一个任务。

## 从失败到回归

1. POST /architecture/feedback/{task_id} 记录结果分类。原 /tasks 中的记录用 ?legacy=true；自动保留的评审元数据只有 ID、状态和判定。原任务的完整内容不自动复制到回归数据。
2. POST /architecture/cases?feedback_id=... 提交经人工脱敏的 fixture、expected_source 与 approved=true；也可 POST /architecture/verifier-cases?feedback_id=...，提供 request、candidate、recorded_test_exit、expected 和 approved=true，复放已有独立 Verifier 的规则检查。测试退出码是离线测试证据，不会执行命令。
3. POST /architecture/eval 分别以相同数据集版本运行 first_match 和 coverage。报告包括逐例通过结果。
4. POST /architecture/promote 提交 baseline_id、candidate_id 与 approved=true。只有在最新相同集上严格提升且无退化才允许更换本机实验策略。它不会改默认 /tasks、推送或部署，也不自动优化提示词。

专项验证命令：

    ./.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider tests/test_architecture.py

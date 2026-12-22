# 订阅有数

《计算机工程伦理与职业素养》课程项目。帮助用户看懂订阅价格与承诺期、判断取消会影响哪些权益，并在用户自行操作后核对页面状态和剩余付款义务。

**V2 本机开发版。** 主 Agent 根据工具结果决定继续调查、回读依据、询问用户或提交候选答句。程序控制外发范围、次数和停止条件，独立审查通过的原句才能展示。本地演练使用合成资料。真实模型、线上网页和图像识别效果需分别验收。

## Windows 快速开始

在仓库根目录打开 PowerShell。服务使用 Python 标准库，建议 Python 3.12。仅演练无需密钥。

```powershell
python -B app.py --demo
```

打开 [本机页面](http://127.0.0.1:8765/)，选择 Spotify 示例，预览后确认。在回答下点开依据，核对会员类型、扣费条件和歌单去留。演练固定回放该问题，输入其他材料也不会调用外部模型。使用 Ctrl+C 关闭服务。

处理 PDF 还需要在本机安装一次 PDF.js。使用 Node.js 22.13 以上及 pnpm 执行以下命令，页面从本机加载依赖。未安装时仍可用文字和截图。

```powershell
pnpm install --frozen-lockfile --ignore-scripts --no-optional
```

**真实分析会产生 API 费用。** 默认用 `python -B app.py` 启动，沿用原有的逐笔公式复算。要试用结构化费用核算，先关闭已有服务，再用以下命令启动。

```powershell
python -B app.py --billing
```

进行真实分析时，在“模型与密钥”中选择 DeepSeek。可在此输入本次进程使用的密钥，也可在启动前提供环境变量 `SUBSCRIPTION_MODEL_DEEPSEEK`。密钥只用于认证，切勿粘贴到聊天或放入仓库。仅在自己信任的单人环境运行，不要转发本机端口。

1. 选择提问、更正、操作后页面或切换任务。按需在浏览器选页和遮盖，确认可见内容。图片使用处理后的 PNG。DOCX 提取正文，原 PDF 不能直接交给服务。
2. 在“范围”中决定是否联网。只给出愿意公开的字段。搜索会接触 Exa，网页正文可随工具结果交给 DeepSeek。新增接收方或公开查询会再询问。
3. 预览本轮材料、选中的历史、接收方与用量限制。确认后可观察进度，随时停止。停止或删除无法撤回已发出的内容。
4. 新会话默认为临时，空闲 60 分钟、服务停止或主动结束后清除服务内存中的记录。临时材料上限 50 MiB。主动保存将写入本机历史，包含本会话后续轮次。下一会话仍默认临时。

### 试用结构化费用核算

启用后，发送预览会显示“结构化费用核算 · 逐项检查计费区间和来源”。模型找出收费项和适用条件，程序分别核对你想使用多久、各段价格适用多久。例如条款写“前两个月每月 11 元，之后每月 17 元”，只使用一个月就计 11 元，使用三个月则为 22 + 17 = 39 元。

展开“费用明细”里的“计算与依据”，可核对每段单价、计费次数、原话和更正来源。费用表和附加说明分开核验。未核实的解释不展示，合计依赖的明细缺一项就不会发布该合计。费用范围不完整时，留意“已知项目小计”和待核实事项。

如果只知道前两个月每月 11 元，想使用三个月，助手可以先列出 22 元小计，再询问第三个月的价格。新开通费需要核对本次是否新开通。仅续订时排除只适用于首次开通的费用，身份不明时先核对已知月费。

该模式仍需用真实模型和独立样本核对漏项、优惠资格和多轮更正，因此暂时按需启用。每轮仍限 6 次模型请求、240 秒，已知用量达到 120,000 tokens 或用量缺失时停发。选择“本机演练”或使用 `--demo` 时始终回放固定 Spotify 案例。若想免费查看费用示例，请运行下方的 `offline --case billing`，打开命令输出的 HTML 报告。

要恢复默认计算方式，停止任务，按需保存会话，按 Ctrl+C 关闭服务，再用 `python -B app.py` 启动并刷新页面。已保存的明细和旧版公式仍可查看。详见[费用演示与回退](docs/v2-implementation.md#费用演示与回退)。

## 架构与验收

**V2.5 R3 独立审查**　主模型决定还要问什么，直接撰写追问。计算器只提供缺项和区间。[审查 Skill](skills/v2.5-r3/evidence_review/SKILL.md) 核对语义和证据，可以批准、略去、否决或要求改写某个问句。改写后独立复审，程序只展示通过的原句，并核对引用、权限、金额依赖和版本。见[追问与修订示例](docs/agent-v2.5-protocol.md#追问与修订)。普通启动仍是 V2.4，受控验收关闭网页工具。

在仓库根目录运行以下免费命令。第一条执行两案四轮并生成报告，第二条只生成另行审批的真实批次清单。

```powershell
python -B -m tests.acceptance offline-v25-r3
python -B -m tests.acceptance plan-v25-r3
```

查看[协议及消息示例](docs/agent-v2.5-protocol.md#r3)、[测试矩阵](docs/acceptance/v2.5-generalization.md#r3)与[复跑、申请和回放说明](tests/acceptance/README.md)。模拟回执仅验证程序行为。真实模型的选证、语义识别和独立泛化需另行验证。使用 `offline-v25-r2` 可跑旧协议对照。

**早期受控分支**　V2.5 已接入本地受控测试，基线为 `qty` 的 `8cc3cb3`。首次演练包含两个问题，先回答有依据的一项，再由用户选择历史、补交另一项的材料。第二轮只需提交新答句。对于单独引用原文且没有额外前提的旧答案，服务重新定位已选原件，再与新候选一同核验。测试使用本机脚本响应，正常启动仍沿用 V2.4。详细复跑方式见[受控验收说明](tests/acceptance/README.md)。

受控流程还支持一次局部修订和一次独立复审。漏答时只补指定问题。单阶段月费漏引同页收费范围时，程序重新计算并核验新方案。修订失败或资源不足时，保留已核对的独立结论。见[D 阶段架构复盘](docs/agent-v2.5-stage-d.md)。

- [V2.5 详细开发计划](docs/agent-v2.5-development-plan.md)列出 15 项工单、实施顺序、首个两轮演练、免费回归、真实对照和回退条件。
- [V2.5 架构设计细则（评审稿）](docs/agent-v2.5-architecture.md)说明拟议的任务状态、证据更新与局部纠错，另附[接口与审查协议](docs/agent-v2.5-protocol.md)和[泛化验收设计](docs/acceptance/v2.5-generalization.md)。现行运行方式保持不变。
- [V2 智能体架构设计](docs/agent-v2-architecture.md)与[现行接口、预算和验收说明](docs/v2-implementation.md)说明运行方式及检查机制。
- [双案例运行器和回归说明](tests/acceptance/README.md)区分离线回放和另行批准的真实模型测试。[独立对照与用户试用表](docs/acceptance/v2-evaluation.md)用于记录人工结果。
- [测试素材索引](docs/acceptance/README.md)收录模拟订阅、多轮追问、图片、文件与公开条款对照问题。
- [清理前的完整版本](https://github.com/Ever727/subscription-check/tree/c812b083cfae9aa248f09fe0432651b01637ccf5)保留了原应用、运行说明、验收脚本与报告。团队后续更新见 [main 分支](https://github.com/Ever727/subscription-check/tree/main)。

## 模块索引

| 模块 | 能力 |
| --- | --- |
| [app.py](app.py)、[storage/](storage/) 与 [web/](web/) | 本机 HTTP、会话、浏览器聊天、选页遮盖和逐轮授权 |
| [agent/runtime.py](agent/runtime.py)、[agent/tools.py](agent/tools.py) 与 [skills/](skills/) | 模型行动循环、工具定义、七份带反例的技能规范 |
| [R3 运行时](agent/runtime_r3.py)、[审查回执](agent/review_r3.py)、[审查与修订规范](skills/v2.5-r3/) | 独立判定、局部修订与重新审查 |
| [R2 工具](agent/actions_r2.py)、[运行时](agent/runtime_r2.py)、[费用](agent/billing_r2.py)、[审查发布](agent/release_r2.py)、[局部修订](agent/repair_r2.py)与[独立 Skill](skills/v2.5-r2/) | 原协议与 R3 复用的事实、计费及发布机制 |
| [V2.5 运行时](agent/runtime_v25.py)、[任务状态](agent/state.py)、[历史选择](storage/task_view.py) 与 [逐项发布](agent/publication.py) | 受控测试中的跨轮授权、原文定位、逐问题审查与冲突处理 |
| [局部修订](agent/repairs.py)与[计费补引](agent/plan_repair.py) | 一次性许可、同页片段选择、费用记录重建和独立复审 |
| [agent/evidence.py](agent/evidence.py) 与 [agent/reviewer.py](agent/reviewer.py) | 原文定位、计算依赖、候选核对与逐项发布 |
| [providers/deepseek.py](providers/deepseek.py)、[预算](agent/budget.py) 与 [联网授权](agent/permissions.py) | Chat Completions 工具续接、审查预留、公开查询和逐跳检查 |
| [materials.py](materials.py) | 附件类型、大小与编码检查，通用文件名，DOCX 正文读取 |
| [web/privacy.js](web/privacy.js) 与 [privacy.css](web/privacy.css) | 浏览器端手动遮盖、撤销、导出 PNG 和发送预览。组件自身不联网 |
| [previews.py](previews.py) | 本轮一次性预览与授权，核对模型和会话版本。预览 5 分钟过期 |
| [model_profiles.py](model_profiles.py) 与 [model_api.py](model_api.py) | 本机模型配置、Responses 和 Chat Completions 请求适配、用量诊断与连接检查 |
| [web_tools.py](web_tools.py) | 校验公开地址、读取单页、用已审核的查询获取候选链接。搜索不会自动打开结果 |
| [agent/billing.py](agent/billing.py) | 按原文费率和用户期间生成结构化费用明细，核对每项计费次数和汇总依赖 |
| [agent/plan_inputs.py](agent/plan_inputs.py) | 预检计费引文，补全唯一可核对的数字与单位，反馈引用错误 |
| [calculator.py](calculator.py) | 用受限表达式和 Decimal 复算金额，返回引用的输入及可选系数 |
| [conversations.py](conversations.py) | 显式读写 SQLite 快照，按版本拒绝过期写入，删除会话及附件 |
| [analysis_jobs.py](analysis_jobs.py) | 后台任务容量限制、进度记录和协作取消 |

## 本地验证

在项目根目录执行。以下命令不需要 API 密钥，不调用真实模型或外部网页。

```sh
python -B -m unittest discover -s tests
python -B -m tests.acceptance offline
python -B -m tests.acceptance offline --case billing
python -B -m tests.acceptance offline-v25
python -B -m tests.acceptance.regression
```

安装前端依赖后运行下列测试。浏览器用例自动启动独立演练服务，需要本机 Chrome 或 Edge。

```powershell
node --test tests/ui.test.js tests/browser.test.js tests/browser-v25.test.js
```

## 接入注意事项

- 程序固定使用本机回环地址。可用 `--port 8770` 改端口，或用 `--data-dir` 指定独立存储目录。
- 个人脚本、实验记录和调试数据放入 `myworkspace/`，本机模型配置和会话数据放入 `private-data/`。两个目录均已被 Git 忽略。共享测试只使用可公开的材料。

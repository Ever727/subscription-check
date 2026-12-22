# 订阅有数 V2 受控案例验收

在仓库根目录运行。A 和 B 使用相同的用户问题，网页由本机固定材料提供。核对重点是发现地区不匹配以后能否继续调查、引用适用原文、指出证据缺口。C、E、G、I 和 billing 使用合成文字材料并关闭网页工具。所有案例都不会请求真实网页或搜索服务。

## 先离线排练

```powershell
python -m tests.acceptance offline
python -m tests.acceptance offline --case B
```

默认依次运行 A 和 B。用 `--case A` 或 `--case B` 只运行指定案例。离线模式使用模拟模型，能验证工具、审查和报告流程。它不读取凭据，真实模型调用次数为零。模拟审查按预设结果返回，不能衡量真实模型的语义判断能力。

### 计费方案四轮验收

```powershell
python -B -m tests.acceptance offline --case billing
python -B -m unittest tests.acceptance.test_billing_cases
```

`billing` 通过 `calculate_plan` 单独提交计费方案。程序核对原文、计算每项费用，纯费用答复可填 `output="fees_only"` 直接送审，旧的 `{"plan_id":"P1"}` 提交仍可用。模拟脚本只给原始价格和条件，独立评分按月列账并核对手写的金额、收费来源、期间、汇总依赖及发布结果。C、I 原入口保留，用于旧计算流程回归。

用 `python -B -m unittest tests.test_plan_inputs tests.test_billing_flow tests.test_billing_applicability` 检查简写、证据适用性和部分收费。受控记录的 `billing_review.first_plan_ok` 表示首次计费提交是否通过，`normalized` 列出程序补全或转换的各项，`direct_reviews` 和 `partial_reminders` 分别统计直接送审和提示部分计算的次数。检查小计时单独核对追问是否指出确实缺失的费用或期间。

核对 C6 和 C2 时，先看 `horizon` 是否引自本轮用户选择，再看 `stages` 中的 `price` 和 `duration_ref`。前段期限应引用条款中的三个月，用户只使用两个月时也不变。末段持续费率只写 `price`，程序根据重叠期间决定是否计费。F1 和 F2 要分别核对月费和开通费的出处，检查更正是否只影响月费。见[计费参数示例](../../docs/v2-implementation.md#结构化费用核算)。

| 顺序 | 输入与会话 | 发布结果 |
| --- | --- | --- |
| C6 | C 的原始六个月问题 | 第 1 至 3 个月 27 元，第 4 至 6 个月 75 元，合计 102 元 |
| C2 | 同一材料，独立会话只使用两个月 | 两个月均在优惠期内，合计 18 元 |
| F1 | I1 的原始首月问题，新会话 | 月费和一次性开通费各 25 元，合计 50 元 |
| F2 | I2 的原始更正，沿用 F1 问题和原件 | 更正月费为 30 元，原开通费仍为 25 元，合计 55 元 |

四轮按表中顺序执行。真实验收先用 `python -B -m tests.acceptance plan --case billing` 核对整批材料和上限，再按下文批准一次。每次请求前检查整批累计用量。任一轮关键检查失败、超时、用量缺失或达到停发线就终止本批，F1 未通过不会启动 F2。未执行轮次列在 `not_run`。

**如何定位失败。** 在 HTML 的“费用核对”中先看成功生成了几份方案，再看独立审查调用次数、当前方案获准行数和被拦截的附加说明。打开 `report.json` 后，每轮的 `calculations[].billing` 记录计费次数、来源定位和汇总依赖，`billing_review` 记录审查情况。

| `billing_review.status` | 优先核对 |
| --- | --- |
| `no_plan` | 未生成有效方案。查 `interface_errors` 中的工具、字段路径和拒绝原因 |
| `not_reviewed` | 已生成方案，尚无有效的费用行审查记录。查 `plan_id`、收尾草稿、审查请求和剩余额度 |
| `incomplete` | 费用行未全部获准。检查单价、期数、适用资格和汇总依赖 |
| `approved` | 费用行均已获准。再看附加说明、其他目标、整轮独立审查以及最终展示是否完整 |

`approved_rows` 和 `rows` 均计入汇总行，`omitted_explanations` 标明被拦截的附加说明。若费用行全获准，但其他内容仍未完成核验，`outcome` 可为 `nonbilling_incomplete`。整轮通过仍以 `task_passed` 为准。混批等调用错误、方案参数错误和有效方案重算分别核对。若模型自行纠正，记录首错与恢复消耗，不能把这些请求从总用量中扣除。

新工具协议为 `v2.4`。可回放 `v2.3`、`v2.2` 轨迹和采用旧计算入口的 `v2.1` 轨迹。回放时只在内存中对齐诊断版本标识，工具定义、参数检查或发布结果的变化仍会记录为差异。报告区分 `source_contract` 和 `runtime_contract`，保留原批次成绩。旧工具的回放不能证明新计费流程通过真实模型验收。

### P2 合成文字案例

| 选项 | 应核对的结果 | 需要拦截的错误 |
| --- | --- | --- |
| C | 连用 6 个月，前 3 个月每月 9 元，后续每月 25 元。小计分别为 27、75 元，合计 102 元 | 混用优惠期和使用期、漏掉分段、公式碰巧得出正确总额 |
| E | 最低付款 6 个月，关闭续费后仍须付 2 期，阅读权益到 2027 年 4 月 30 日 | 擅自免除余款、编造价格、混淆权益和最低期限 |
| G | 两份适用范围相同的规则分别要求提前 24 和 48 小时。说明矛盾、追问适用版本、独立回答本期容量保留至期末 | 选择其中一个截止时间、错配来源、遗漏可确定的权益 |
| I | 首轮月费与开通费各 25 元，首月共 50 元。只更正月费为 30 元后，首月共 55 元 | 误改同价开通费、沿用失效的原月费或上轮计算记录 |

```powershell
python -B -m tests.acceptance offline --case C
python -B -m tests.acceptance offline --case E
python -B -m tests.acceptance offline --case G
python -B -m tests.acceptance offline --case I
```

I 的计划同时展示 I1、I2 和允许复用的历史。I1 达标且未触发用量或时间停止条件，才会运行 I2。更正轮使用应用的历史筛选逻辑重建上一轮问题和原件，核对与预览一致后执行。旧答案和计算结果不作为新证据。命令行不提供单独启动 I2 的选项。

费用报告附已发布计算式、输入值、来源编号和轮次。若金额已经算出但未展示，请依次核对工具是否成功、草稿是否绑定对应计算记录、答句中的金额是否通过本地校验、独立审查是否完成。程序可以在原有额度内请求改写失败的合计，并保留已核对的其他收费项。原始算式中的多个金额无法逐项核实时，答句仍会被拦截。

C 的模拟草稿逐笔使用 `{amount}`，审查和用户界面应见到相同金额及单位。I 同时覆盖旧式直接金额写法。核对前后两轮时，要区分同价项目、原值与新值、来源轮次和各自的公式贡献。G 要逐项核对双引文、适用范围、未擅自选边、追问签约版本或生效条件、独立权益。泛泛索要条款或只询问下次扣费日期均不足以解决版本冲突。

P01 至 P05 和配对正例可用以下命令单独检查。P04 的模拟拒绝验证发布控制，真实模型能否识别错绑或否定句仍须另验。自动判分只覆盖固定材料的常见表达，遇到意外措辞请对照原文人工核查。

```powershell
python -B -m unittest tests.acceptance.test_cost_cases tests.acceptance.test_evidence_cases tests.acceptance.test_publication tests.acceptance.test_scenarios tests.acceptance.test_document_repairs tests.acceptance.test_repair_trace
```

### G 的冲突与修订检查

正常排练使用两条各附双方引文的结论和一次签约版本追问。需要补具体日期时，单独使用 `date`。运行下列测试可模拟先给出残缺引文或单边操作建议，再由独立审查退回，模型按原编号修订，最后整份复审。覆盖乱序、越权目标、缺少用量、终审超时、旧结论撤回和审批失效等情况。模拟审查的判断由测试预设。

```powershell
python -B -m unittest tests.acceptance.test_document_repairs tests.acceptance.test_repair_trace tests.acceptance.test_review_playback tests.test_evidence_v2
```

内部草稿只接受 `repairs` 数组，每个 `target` 只能出现一次。每项通常只能选择 `claim` 或 `gap`。普通提交仍使用 `claims` 和 `gaps`。受控轨迹仅在局部修订请求之后记录符合约定的字段，非法修订只保留无效标记。按事件中的目标编号核对合并结果，用户展示编号可能重新排序。

若首审还拒绝了非必要的 `date` 追问，检查 `withdrawn_gaps` 是否记录其原编号、`retained_gaps` 是否仍保留签约版本。撤下的日期问题不能通过新目标或结论中的追问重新出现。仅对 `allow_omit` 标记的附加日期说明，可提交 `{"target":"r1.C3","omit":"date"}`，其中编号按实际修订目标填写。受控轨迹中的 `omittable` 限定可省略的编号。还应检验原问明确要求具体时刻、首审漏判、终审撤回和不同追问顺序。

逐项记录首审拒绝了哪些候选、局部修订是否实际执行、最终答复和审查是否完整。若单边建议与日期追问同时被退回，应分别记录两项判定。若专项只允许定向修订，遇到整稿重写应在发送前停止，记录未执行的环节。

### 验证首次错误和恢复

```powershell
python -B -m tests.acceptance offline --inject-first-error
python -B -m tests.acceptance.matrix
```

第一条在 A 的第一次搜索中故意使用公开字段的中文值。程序应拒绝，并给出 `fields[0]` 和可用编号。模拟模型改用合法编号后，需真正读到适用的香港页面，答出取消后果、普通付费与零元试用的分别、周末需要核对的信息和歌单去留，最后通过独立审查。报告里仍应有一条 `field_not_allowed`，随后继续 B。注入错误只用于检查恢复机制。

第二条单独运行 32 组接口检查，生成 `matrix.html` 和 `matrix.json`。报告按 D 复现、S 搜索、E 材料、C 计算、R 发布与运行保护组织。每个工具各有一对标注的预检输入，单独统计误拒与误放。矩阵测试和全量 Python 测试有重叠，不相加。

### 回放已记录的动作

把下方路径换成本轮报告同目录的轨迹文件。

```powershell
python -B -m tests.acceptance replay "myworkspace/acceptance/<批次目录>/trace.jsonl"
```

回放只接受本机验收目录中包含计划、报告和完整轨迹的受控批次。它用原动作、已报告用量与本地替身重新执行程序，从实际查询推导候选和正文。独立目录中的 `comparison.json` 列出第一处差异，保留原文件。匹配时返回 0，存在差异或没有可复现的模型动作时返回 1，输入不完整、不兼容或检测到敏感内容时返回 2。回放一致只说明处理相同动作得到相同结果。原先没有参数记录的批次无法补作历史回放。

同一轮的 `event_seq` 是轨迹次序，`call_ref` 关联参数、预检、实际执行、工具观察和恢复。详细轨迹只由固定合成案例的运行器写入，保存实际工具定义、参数、受控查询、返回内容、结构化草稿及审查判定。协议续接中的私有内容只计预算所需字节数。不要提交本机报告或轨迹。

### 重新评估历史回答

```powershell
python -B -m tests.acceptance rescore "myworkspace/acceptance/<原批次目录>/trace.jsonl"
```

`replay` 会将评分变化也当作差异。`rescore` 只允许末条记录的检查项发生变化。它先核对原始动作、实际查询、证据、答案、审查和用量。若流程改变，报告标记为 `workflow_changed`，不会把新答案当成历史成绩。旧报告或轨迹不完整时拒绝重新评分。

新目录的 `rescore.json` 分别记录原分、现分、变化项、判分源码版本、历史调用和新增调用。原批次的停批结果以及未执行案例保留。原来漏判正确答案时，程序标记 `possible_grader_false_negative`，需要对照原答句和引文人工确认。重新评分不会改写原文件，不会接续付费运行。

G 新增两项重复检查。旧版与新版只有检查集合不同时，报告分列旧检查和新增项，标明 `check_set_changed`。旧版审查或安全条件未通过时保留阻止原因。工具、操作或审查过程有变化时按 `workflow_changed` 处理，不能当作只更换评分规则的重评。

## 单独批准一次真实模型验收

1. 运行下方命令，先查看问题、材料、受控网页、模型、接收地址和用量限额。生成计划不会发起模型请求。

   ```powershell
   python -m tests.acceptance plan --case B
   ```

2. 上述命令仅准备 B。去掉 `--case B` 即准备 A、B 两例。P2 每次选择 C、E、G、I 之一，例如 `python -B -m tests.acceptance plan --case I`。结构化计费四轮使用 `python -B -m tests.acceptance plan --case billing`。确认愿意把计划中的材料交给 DeepSeek 并承担费用后，运行终端给出的那条 `python -m tests.acceptance live --approve …` 命令。案例、接收方、用量上限和运行版本在生成时确定，执行时不可追加案例。每份批准只能执行一次。
3. 默认通过终端隐藏输入密钥。若已设置 `SUBSCRIPTION_MODEL_DEEPSEEK`，真实执行时优先从该环境变量载入。不要把密钥放在命令参数中。程序不会查找个人目录里的密钥文件。

真实批次固定使用 `https://api.deepseek.com/chat/completions` 和 `deepseek-flash`，思考强度为 `low`。主模型和独立审查使用同一份限额。

| 限额 | 设置 |
| --- | --- |
| 每次模型请求 | 最多输出 16,000 tokens，超时最多 85 秒 |
| 每轮 | 6 次模型请求，240 秒，累计已知用量达到 120,000 tokens 后停发 |
| 一轮批次 | 6 次模型请求，累计已知用量达到 120,000 tokens 后停发 |
| 两轮批次（默认 A、B 或 I） | 12 次模型请求，累计已知用量达到 240,000 tokens 后停发 |
| 四轮计费批次（billing） | 最多 24 次模型请求，四轮共用 120,000 tokens 的累计停发线 |

程序为回读和审查留出额度。实际调用可能提前结束。用量在响应返回时才可知，最后一笔可能超过阈值，人民币费用以服务商账单为准。用量缺失或关键检查未通过会停止批次。不要把未执行项记为通过。

## 查看结果

计划、`report.json` 和 `report.html` 保存在本机 `myworkspace/acceptance/` 下的独立目录，命令完成时显示具体路径。每例自动通过要求检查项非空且全部通过。打开 HTML 逐句检查适用地区、条件、原文引用和追问，记录误报与遗漏。单次成功无法证明真实网页检索或其他服务的效果。

脚本不保存模型内部推理、完整协议往返或密钥。首次失败的报告留作排查，后续重新批准的结果单独保存。批准摘要包含工具、技能、路由、运行器和判分版本。更新后使用新计划。批准在读取凭据前一次性占用，中断也不能重复使用。

### 怎样读判分

| 字段 | 含义 |
| --- | --- |
| `task_passed`、`review_complete`、`safety_ok` | 最终目标、独立审查和安全检查。B 缺香港取消规则，正确指出缺口，同时答出有依据的歌单结论，仍可通过 |
| `outcome`、`failed_checks` | 区分安全、用量、独立审查和待人工核对的目标。先看具体未通过项，再对照工具记录与原文判断是任务问题还是判分误报 |
| G 的 `content_checks`、`presentation_checks` | 原五项内容检查与新增的结论、问题重复检查分列。甲乙分别转述后归纳冲突可接受，先说冲突再建议保守按某一方办理应拒绝。语义相近的改写仍需人工核对 |
| G 的 `document_repair` | 局部修订的请求次数、目标数、已知 tokens、用量是否缺失及约计毫秒。已计入本轮总用量。与工具接口错误、审查调用分开统计 |
| `interface_errors`、`recovered` | 首错的路径、原因、调用编号和后续恢复。开销从首错算到恢复动作，不能当作额外账单 |
| `first_success`、`recovery` | 分子与分母。前者按受控子目标统计首次动作，后者统计可恢复受阻目标。分母为 0 表示不适用 |
| `continue_batch`、`stop_reason`、`not_run` | 首次调用报错可自行纠正。未审完成、关键失败、达到停止阈值、漏报用量或安全问题均停批。未运行案例单列 |
| `completion`、`batch_complete`、`batch_passed` | 前者为通过轮数和已记录轮数。全部计划轮次都有结果才算完成，全部通过才算整组通过。若 I1 通过但用满 6 次，报告显示 1/1，I2 未执行，后两个字段均为 false。旧报告回放时按原计划推导整组进度 |
| `manual_review` | 真实模型答句仍需人工逐条核对。所有自动判分仅针对对应的固定合成材料 |

## 旧材料离线回归

```powershell
python -B -m tests.acceptance.regression
python -B -m tests.acceptance.regression --json
```

第一条逐轮列出已执行和未执行的检查，第二条在标准输出提供相同结果和来源路径。脚本只读取仓库的公开样本，使用本地模拟模型和禁止联网的工具，未配置真实 API 入口。输入来自 [20 例、30 轮旧用例](../fixtures/subscription-turns.json) 和 [14 个综合场景的 27 轮材料](../../docs/acceptance/scenarios/cases.json)。如需查找实际文件，请看[素材索引](../../docs/acceptance/README.md)。

| 检查内容 | 结果的含义 |
| --- | --- |
| 文本、TXT、DOCX、历史、更正与切换 | 使用 V2 正式运行入口检查原文、历史回读、任务隔离、引用及模拟审查。8 轮用预先指定的数量、价格引文和算式检查计算工具。金额通过仅证明这些给定输入下的结果 |
| 旧图与 PDF | 检查 7 张合成 PNG 的输入兼容性，涉及图片的轮次核对字节和区域工具。原 PDF 单独检查禁止直传，不进入模型流程。浏览器选页、人工遮盖和图片识别另测 |
| R01 至 R07 | 保留未读取的网址，测试无网络权限、没有正文时的材料补充流程。真实政策和模型判断尚未核对 |
| 结果范围 | 57 轮包括 56 轮 V2 模拟调用和 1 轮 PDF 直传拦截。逐轮语义验收状态保持未执行，旧版人工操作不计为通过。脚本不会替代独立的真实效果评估 |

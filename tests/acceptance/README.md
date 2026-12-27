# 订阅有数受控案例验收

[24 道决策题的实验记录](../../docs/decision-evaluation.md)包含合成题、分组结果、匿名评分、未通过的原答与修订后的单独复验，以及四项授权边界检查。使用 `python3.12 -B -m tests.acceptance.decisions` 可只列题，不外发材料。

## V3 双案例验收

在仓库根目录运行。`python -B -m tests.acceptance` 与 `python -B -m tests.acceptance.v3` 共用同一入口。验收脚本默认选并行科技，应用默认选 DeepSeek 直连。每组单独建临时会话，第二轮授权回读第一轮。费用组先问八个月费用，再补标准价。截图组先看开启页面，再确认属于同一次操作且第二张图较晚，核对关闭、权益和余款。图片为 [01](../../docs/acceptance/images/01-active.png) 和 [02](../../docs/acceptance/images/02-closed.png) 两张公开模拟页，账号为合成文字。两组均关闭搜索和网页读取。

```powershell
python -B -m tests.acceptance.v3 offline
python -B -m tests.acceptance.v3 offline --provider deepseek
```

以上命令只用脚本响应，分别通过并行科技、DeepSeek 两套请求适配器，测试实际预览、单次确认、图片字节、历史、发布和记录流程。报告在 `myworkspace/acceptance/v3-offline-*/report.json`。模拟通过不能作为模型准确性成绩。

V3.4 的费用模拟使用主答算式标记。本地展开后，核对首轮小计 48 元、补价后合计 183 元、各阶段明细及引用。首审和复审看到实际待发正文及本机已核算的算式，只有修订者拿到标记布局。审查者只能批准目前整稿或要求修订。未获准的正文不进入发布、记忆或后续展示。单独运行 `python -B -m unittest tests.test_v3_arithmetic tests.test_v3_calculations tests.test_v3_calculation_reuse tests.test_v33_review tests.test_v34_review` 可检验解析、拒绝错误等式、单次修订、完整交付和评分流程。真实验收另查主模型能否按原价和数量列式、审查能否发现单位及抵扣次数错误。记录 `calculations` 与 `invalid_calculation`，原价引用或纯追问可无算式。

如需准备一次真实测试，用下列命令生成新清单。只执行此命令不会读取密钥或外发。

```powershell
python -B -m tests.acceptance.v3 plan --provider paratera
```

如选择 DeepSeek 直连，改用 `--provider deepseek` 重新生成清单。核对输出目录的 `plan.json`，包括固定材料、目的地、版本、技能、预算和仅供本机评分的标准。**另行批准本批费用后**，在交互式终端执行生成的 `live --approve` 命令，按提示输入对应密钥。清单在读取密钥前即被占用，改动、过期版本或重复执行均需重新生成并确认。旧版批准无效。

真实批次串行运行，最多 4 轮、24 次请求，每轮最多 6 次，单次上限 16,000 个输出 tokens、85 秒。整批已知累计达到 120,000 tokens 即停发，最后一笔可能超出。超时、用量未知、核验未完成、范围异常停止，无自动重跑。已发请求按服务商实际用量计费。

`report.json` 记录可见答复、引用、核验决定、工具错误、用量、阶段和停止原因。真实结果需逐项对照 `check` 人工评分，未执行轮次单列。检查答案正确性、缺项追问、引用支持范围、是否过度保证，以及从首轮到补证后的改善。审查通过不自动计为任务通过。

## V3.4 逐轮评分

只在本地复核已交付的答复。以以上批次打印出的 `report.json` 真实路径替换示例路径，先生成核对表。命令不会覆盖已有表。

```powershell
python -B -m tests.acceptance.v3_grading "myworkspace/acceptance/批次目录/report.json"
```

对照报告中每轮的 `answer`、`check` 及原始材料，编辑同目录的 `report-marks.json`。核对表与整份报告绑定，不修改报告本身。未核对的条目全部留为 null。例如以下记录只标注了一项交互建议。

```json
{"risk":false,"error":false,"omission":false,"inference":"none","ux":true,"reason":"收藏无依据已说明，可顺带引导补交同套餐的收藏条款。"}
```

`risk` 记录会误导操作或付款的无据保证，`error` 记录其余事实、逻辑或引文错误，`omission` 记录关键漏答。前三项都为 false 才算核心通过。`inference` 分为 none、clear、unmarked，`ux` 只记交互改进。具体口径见[计划](../../docs/agent-v3.4-plan.md#评分口径)。

```powershell
python -B -m tests.acceptance.v3_grading "myworkspace/acceptance/批次目录/report.json" --marks "myworkspace/acceptance/批次目录/report-marks.json"
```

汇总中 `planned` 是总轮次，`passed` 与 `failed` 仅针对有交付且已完成复核的轮次。待核对、未交付、未执行分别列为 `pending`、`unavailable`、`unexecuted`。报告完整任务比例请用 `passed / planned`。不同错误维度可重叠，不能直接相加。演练批次允许练习填表，拒绝按真实结果计分。

## 其他场景

[素材索引](../../docs/acceptance/README.md)中的图片、跨格式附件和合成问答可用于手动测试。双案例运行器只接受内置样本，网页工具始终关闭。要验收真实联网，可在应用的“范围”里单独允许公开搜索，记录实际访问的网站和正文范围。找到候选地址却没有读到适用正文时，按调查未完成记录。

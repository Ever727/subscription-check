# 测试素材索引

本目录保留 V1 使用过的材料，供 V2 复测和对照。原来的分组、按钮名称与日期反映当时的测试设计。所有已用于开发和修复的案例都按回归材料记录，评估泛化能力时另选独立样本。

V2 的[运行脚本](../../tests/acceptance/README.md)包含历史输入回放、双例模拟及一次性批准的真实测试。独立对照请使用[工作室案例与记录表](v2-evaluation.md)。

| 材料 | 用法 |
| --- | --- |
| [10 组模拟场景与预期](materials.md) | 每组两个变体，覆盖优惠、最低承诺、权益、付款义务、纠错、渠道切换和材料内指令 |
| [20 例、30 轮输入](../../tests/fixtures/subscription-turns.json) | 从原验收脚本提取的消息、范围、材料用途、图片名和人工核对动作。每例独立运行，按顺序读取 steps。图片名相对 [images](images/) |
| [14 个综合场景](scenarios/cases.json) | 多轮问题、公开来源、核对标准和失败示例。附件路径相对于 [scenarios](scenarios/)，可复制[空白记录](scenarios/results-template.json)使用 |
| [跨格式附件](scenarios/fixtures/) | 模拟订阅条款的 TXT、PDF、DOCX 版本，另有外币年付和含干扰指令的页面 |
| [公开条款对照清单](public-cases-2026-12-05.json) | 四个来源、十个问题和历史对照配置。清单不含完整网页正文，使用时记录实际取得的版本 |
| [基础价格案例](../../tests/fixtures/pricing_cases.json)与[历史提取样本](../../tests/fixtures/live-selftest-regressions.json) | 复现缺项、冲突和模型遗漏。历史模型输出只能用于诊断 |
| [基线提示词](baseline-prompt.md)与[人工记录模板](record-template.md) | 固定同模型对照的目标与材料，分开记录首次失败和复测 |

给模型的输入只包含本轮用户消息、必要的公开条件和已授权材料。不要把场景标题、预期结论、核对动作、模型旧答或判分规则一并发送。使用公开政策时记录来源、地区、渠道、取证时间及未读取的部分。

七张图片是合成页面。[生成脚本](../../tests/make_fixture_images.ps1)仅供在 Windows 上重建图片，普通测试直接读取已有文件。个人验收记录与真实 API 结果放在 Git 忽略的 `myworkspace/`。

查询 [V1 原始用例与运行器](https://github.com/Ever727/subscription-check/tree/c812b083cfae9aa248f09fe0432651b01637ccf5/tests/acceptance) 或 [历史测试报告](https://github.com/Ever727/subscription-check/tree/c812b083cfae9aa248f09fe0432651b01637ccf5/docs/acceptance/scenarios)时，请使用相同提交对应的程序。

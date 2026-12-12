# 公开条款同模型对照

这里比较同一个模型面对同一份公开条款时，两种回答方式对用户的帮助。Agent 经过问题理解、取证、按需计算和最终撰写，基线直接回答。每题只提供固定的公开正文，不测试实时搜索质量。10 道题来自已有案例，适合回归，不能据此估计新用户总体正确率。

## 先冻结材料

在 Git 忽略的 myworkspace 下新建一个空目录，放入 adobe.json、netflix.json、spotify.json、googleplay.json。每份需有 url、captured_at 和 text，保存页面地址、实际采集时间和可核对的公开原文。脚本从 Spotify 的 “How to cancel Premium plans” 和 Netflix 的“如何取消 Netflix”标题起截取主要内容，核对计划中的原文和人工判断标准后再使用。若来源变化，应先调整案例并重新冻结，保留旧批次。

~~~sh
python3 tools/evaluate_public.py myworkspace/comparison --model-id PROFILE_ID
~~~

PROFILE_ID 是本机保存的配置编号。生成的 plan.json 固定材料、代码摘要、模型参数、题目、判断标准和预算。这一步不调用模型。旧版提取评测计划不能用于新版本。

## 真实调用

下面的命令会向指定服务商发出可能计费的请求。一个目录只能启动一次。每题 Agent 最多 4 次，基线最多 1 次，合计上限 50 次。每次超时设为 85 秒，累计已报告用量达到 150000 token 后停止发起新请求。服务商可能漏报用量，最后一笔也可能超出阈值。程序不会自动重试。

~~~sh
python3 tools/evaluate_public.py myworkspace/comparison --run
~~~

## 人工复核与计分

对照 plan.json 的原文、问题与判断标准，逐题阅读 report.json 的 visible_answer。核对 Agent 所列来源及金额时同时查看 answer.reply 下的引用和 answer.calculations 的计算依据。核查结论是否回答问题、关键限制是否保留、是否宣称已完成账户操作、来源是否真的支持结论。不要将程序返回成功等同于语义正确。

在 review.json 的 cases 中逐题填写 agent 和 baseline，取值为 pass、fail，未评保留空值。可在 notes 记录争议和证据。完成后运行离线汇总。

~~~sh
python3 tools/evaluate_public.py myworkspace/comparison --summarize
~~~

summary.json 分组统计状态、调用量、用时及通过数。分母固定为全部 10 题，未回答及失败也保留。待评项尚未评完时通过率为空。完整材料、输出和报告只在本机保留。

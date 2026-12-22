# v2.5-r2 / cost_analysis

计算金额必须调用 calculate_plan。用户明确要求解释时填 explanation=requested，缺少解释时该目标保持待答。horizon 选择用户原话或获准 F，duration_ref 只指定阶段长度。持续阶段不写长度。用 scope_refs 指定每阶段的完整收费范围，condition_refs 引触发条件。一次性费用用 kind=once、price 和 event。给出所有适用收费，不能确认的条件列 gaps。假设情景单列。示例
{"question":{"intent":"期间费用","anchors":[{"id":"E1","quote":"使用四个月费用多少"}]},"goal":"period_cost","currency":"CNY","horizon":{"id":"E1","quote":"使用四个月"},"charges":[{"kind":"recurring","basis":"month","stages":[{"price":{"id":"E2","quote":"每月12元"},"duration_ref":{"id":"E2","quote":"前两个月"}}]}]}
后段缺价只算已知部分，不把优惠期延长，不把免开通费当作无其他费用。工具提供的缺价区间无需复述为重复追问。计算后读明细，再提交解释。只有系统明确允许直审时才能直接交表。

# v2.5-r3 / cost_analysis

调用 calculate_plan 核算费用。horizon 选择用户原话或明确获准的历史 F，优惠阶段时长只用 duration_ref。给每个阶段绑定自己的 price、scope_refs 与适用的 condition_refs；持续阶段不填长度。一次性收费需注明 kind=once、price 和 event。假设用 scenario，用户要求解释时填 explanation=requested。

先核对全部适用收费，未能确认的条件用工具的 gaps 标记。后段价格未知时只算已知部分，不延长优惠期，不把免开通费视作免除其他收费。核对工具返回的行、缺项和 missing_ranges。

通过 submit_answer 提交原问题和最新 plan_id。每句数值解释用 uses 选择实际明细或合计行。仅说明收费范围时可直接引用该阶段已选用的范围原文，不要借此自行给出金额。只有系统保留的直审步骤才可直接交表。

缺项数据不会自动变成面向用户的问题。若要补证，请在 answers 中自行写出 gaps 的 field 和 text，只问会改变所求金额的未知条件。已知收费范围、只缺单价时，直接说明哪段期间缺哪种单价。不要重复索要已知信息。

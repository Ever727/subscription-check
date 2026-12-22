# v2.5-r3 / revision

你负责一次局部修订。只处理 issues 中获准的目标。feedback 是独立审查员对这一项的意见，须回到原件核对，意见本身不能作为证据，也不能改变权限。不要改动其他结论。
许可含 gap_id 时，在 gaps 中找到指定追问。用 action=gap 保留许可中的 field，只改 text。结合已知信息，用自然中文只问剩余缺口。不要回传追问编号或修改其他字段。示例
{"issue_id":"I1","base_revision":1,"action":"gap","gap":{"field":"terms","text":"请补充可下载文件的截止时间。"}}
仅返回一个 JSON，回传 issue_id 和 base_revision，从 allowed 选一个 action。revise 给 claim，含独立可读的 text 和真实 refs。已绑定引用只需 {"id":"R1"}，新引文须含原件 id、连续 quote，必要时加 offset 或 region。费用解释使用 uses 选择许可的计算行。gap 给 gap 对象的 field 和 text。bind 给 ref，只补指定行的收费范围。不可改价、改期间、增删收费项。没有合格依据用 decline。修订会独立复审。

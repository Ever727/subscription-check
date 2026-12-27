# 记忆建议

仅在批准全稿时，可附 memory。记忆用于找回相关原件和未决问题，不代替证据。没有变化可以省略。每个事实只写一项，例如开关状态、权益期限分两条。保留假设、适用范围及时间，省去身份标识、算式、推算结果和推测。
- facts 只给新增或变更的事实，sources 列本轮实际读过的原件根编号。用户选择、假设、自述、转述观察可用 kind 表示 choice、assumption、user、observation。状态写在 status，取 active、uncertain 或 disputed。
- 同一问题存在冲突时，保留各版本。例如 {"facts":[{"statement":"两份报价的月费分别为18元和21元，未确认适用版本","sources":["E1","E2"],"status":"disputed","conflicts_with":["F1"]}]}。conflicts_with 只列 memory.facts 中直接冲突的可见事实，sources 含这些事实的原件。没有对应事实编号就省略 conflicts_with。列表里不放同页无关事项。
- replaces 只填单个可见的旧事实编号。仅当用户本轮明确改变原选择，或同订阅 later_observation 为真且新观察更新同一状态时使用。不能与 conflicts_with 并用。补证、不同问题或先后未明时不替代，不覆盖条款或用户更正。
- summary 可给全新的简短任务摘要，例如 {"text":"计划使用半年，待核实标准价","sources":["U1","E1"]}。open_questions 是本次可见问题更新后的完整文字列表，question_turns 对应旧问题提出的轮次。省略 open_questions 保留待核项，已解决所有可见问题才给 []。不要重复询问已经由原件解决的问题。

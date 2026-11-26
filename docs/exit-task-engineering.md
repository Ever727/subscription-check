# 退出任务工程说明

实现基线：qty 分支；原始版本 aa67853。2026-11-26 本轮改动。真实模型验收状态：待用户手动执行。所有自动验证使用模拟接口。

## 数据流

```mermaid
flowchart LR
 A[浏览器遮盖/匿名化] --> B[本地预览与版本校验]
 B --> C{用户确认}
 C -->|确认| D[冻结的材料和历史摘要交给模型]
 D --> E[字段与引文校验]
 E --> F[任务范围与证据合并]
 F --> G[分别展示状态/权益/义务/费用]
 G --> H[用户逐项核对或选定依据]
 H --> F
 F --> I[默认内存会话]
 I -->|明确保存| J[本机 SQLite]
```

app.py 负责本机 HTTP 边界；sessions.py 管理预览、临时会话、版本和存储；chat_agent.py 串联模型取证与范围隔离；exit_task.py 执行任务字段校验、证据合并、人工核对和确定性展示；task_types.py 定义新增任务字段和提取约束。

现有七个计费字段继续保留，auto_renewal 的界面含义改为「套餐续费规则」。新增 observations：renewal_state、entitlement、entitlement_end、obligation、action、observed_at。未知不填，不从默认续费机制推断账户状态，不以会员有效期替代最低付费期限。

日期仅展示有原文支持的日期；没有日历推演。页面时间与上传时间区分。操作步骤必须原样引用，不编造按钮。图片/文件仍需要人工核对，文本的任务结论采用有限的直接措辞检查；未覆盖表达可能保留未知，应通过真实验收扩展，不能把模拟测试当作自然语言覆盖证明。

## 多轮与人工复核

context.version=2，包含 task_id、scope、findings、observations、cautions、audit、result_turn。证据以字段、值、来源、轮次和引文生成稳定标识。服务、渠道或套餐变化、明确新任务，及模型识别的不同订阅会隔离上下文。

新旧值不同则保留差异。人工 confirm 只核对指定证据；replace 选定本项适用依据，把其他依据记入 audit；dismiss_risk 表示用户确认该风险不适用，保留记录。所有核对都会更新上下文和最新回复，而不是只解锁当前费用。历史轮次的原结果保留，不改写为新的结论。

提交「操作后结果页面」时，只将该轮或之后的状态和页面时间用于当前观察；没有状态文字或时间时不能沿用操作前的数据。此前观察保留在上下文与历史轮次，标记 historical_observation，不进入当前核对项和下一轮外发摘要；现行依据标记 active。普通补充材料中的差异仍保留冲突，不因最后提交就覆盖。报价、权益规则和付款义务仍独立核对。人工核对不是账户独立验证。

诊断分 not_extracted、rejected、conflict、blocked，不包含完整请求或密钥。正常界面不显示；开发验收时在页面 URL 增加 diagnostics=1 可展开查看。风险仅针对其影响的费用或付款义务，不全局封锁任务结果。

## HTTP 接口

所有写接口只接受本机 Host/Origin 和 JSON，使用现有大小限制。错误请求在有限大小内先读完请求体，避免 Windows 因未读数据关闭连接而吞掉错误状态。

| 接口 | 主要输入 | 返回/行为 |
| --- | --- | --- |
| POST /api/preview | conversation_id、after_turn、revision、model_id、message、attachments、update_kind、scope | 无外部调用；返回 preview_id、接收方、模型、实际待发送内容；5 分钟有效 |
| POST /api/preview/cancel | preview_id | 释放尚未发送的预览 |
| POST /api/chat | preview_id、model_id、consent=true | 消费一次性预览；材料从冻结草稿读取；返回轮次、结果、revision、saved |
| POST /api/confirm | conversation_id、turn、revision、confirmed=true、decisions | 每个 decision 含 evidence_id 与 confirm/replace/dismiss_risk；更新上下文及最新结果 |
| POST /api/conversations/save | conversation_id、revision、confirmed=true | 主动保存当前及后续轮次 |
| POST /api/conversations/end | conversation_id、revision | 清除临时会话；已保存会话释放活动状态、保留历史 |
| POST /api/conversations/delete | conversation_id、revision | 删除数据库中的会话、轮次、附件及活动状态 |
| GET /api/conversations | 无 | 只列出已保存会话 |
| GET /api/conversations/{id} | 无 | 读取可用临时或已保存会话，包括 revision、saved、expires_in |
| GET /api/conversations/{id}/{turn}/{position} | 无 | 读取对应附件；结束或删除的临时材料不可访问 |

update_kind 为 supplement/correction/result/new_task；scope 可包含 service/channel/plan，不能代替材料中的账户事实。conversation_id 沿用 32 位十六进制；revision 对每次成功追加、复核、保存递增。确认只针对最新轮次。旧客户端直接提交原始 /api/chat 请求会被拒绝，前后端应一同更新。

## 生命周期、兼容与并发

- 新会话仅进程内存；空闲 60 分钟由服务定期清理。预览不写盘。累计大小含消息、附件、结果和上下文，默认 50 MiB。
- 保存使用 SQLite 事务；后续修改对数据库版本作比较，避免覆盖其他进程的新状态。
- 分析开始时取得会话对象与版本；提交结果时再次检查。结束、删除、过期会撤销活动引用和预览；即使同 ID 的保存记录重新打开，旧请求也不能写回。
- HTTP 请求失败不追加半轮记录。接口没有自动付费重试。
- SQLite 表结构保持原样，版本信息在 context JSON 内。旧历史继续可读；缺少 observations 的记录保持账户状态未知。旧的整轮确认入口已替换为带版本的逐项核对。
- 图片在浏览器像素层实色遮盖并重新编码为 PNG，原始文件名不进入预览请求；后端再次匿名化。PDF 整体发送，DOCX 外发本地提取的正文，须在预览中明确检查。保存的非图片文件仍为用户提交的原文件。
- 本机历史删除是逻辑删除，不承诺清理数据库页、系统备份或服务商记录。应用只用于本机单人原型，不提供多人身份隔离。

## 验收与后续

运行 README 的免费测试和独立 mock 页面。手动验收包中的三个冻结组在开发调试期间不用于调整提示词；如果据其结果修改实现，需要重新准备独立验收材料，并记录新版本。模拟材料不能宣称外部效度。

后续顺序：真实读图和任务闭环验收 → 小规模理解试用 → 按真实失败考虑有限分阶段月费 → 显式联网与更多渠道 → 单独评估多人部署。

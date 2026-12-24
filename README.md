# 订阅有数

《计算机工程伦理与职业素养》课程项目 · 第七组 · V3.4

想用八个月，优惠页只写前三个月每月 16 元，剩下五个月该付多少？助手先算出已知的 48 元，提示补交续费页。补上标准月费 27 元后，沿用同一任务的八个月计划，展示 `3 × 16 + 5 × 27 = 183 元` 和两份依据。

也可用它核对取消条件和操作后页面。套餐默认续费、账户当前开关、本期权益、剩余付款义务需要各自的依据。用户自己操作账户，助手只分析已授权的材料和公开网页。

## 本机演练

在仓库根目录打开 PowerShell，建议使用 Python 3.12。服务端使用 Python 标准库。以下模式无需 API 密钥，禁用外部模型和网页请求。

```powershell
python -B app.py --demo
```

1. 打开 [本机页面](http://127.0.0.1:8765/)，载入费用演练的第 1 轮，核对预览后确认。查看已知小计和待补的标准月费。
2. 载入第 2 轮，保留第 1 轮历史，核对预览中的两份材料。确认后查看 183 元合计，点引用回看原件。
3. 打开“记忆与更正”，选择续费页，将 27 元更正为 29 元，注明依据并确认。再次预览可检查旧值是否已屏蔽。更正可撤回。演练只回放固定两轮，自由提问需要真实服务。

按 Ctrl+C 停止服务。程序只监听本机回环地址，可用 `--port 8770` 改端口，用 `--data-dir` 指定独立数据目录。请在可信的单人环境使用，避免转发端口。

## 使用真实模型

**确认发送后会产生 API 费用。** 停止演练服务，按所用密钥选择一条命令。V3 是唯一运行入口，旧命令中的 `--v3` 仍兼容。命令行选定服务商后，在浏览器“模型与密钥”中切换到真实服务。

| 启动命令 | 服务商与模型 | 可选的密钥环境变量 |
| --- | --- | --- |
| `python -B app.py` | DeepSeek 直连，`deepseek-flash`。也可显式指定 `--provider deepseek` | `SUBSCRIPTION_MODEL_DEEPSEEK` |
| `python -B app.py --provider paratera` | 并行科技，`DeepSeek-V4.1-Flash-1017` | `SUBSCRIPTION_MODEL_PARATERA` |

密钥可在本机页面输入，或在启动前设置对应环境变量。密钥只用于认证，请勿粘贴到聊天或提交到仓库。开发验收中另用过 Qwen4-Max，表中的应用配置均未切换到该模型。

### 从材料到回答

1. **提交材料。** 可粘贴文字，上传 TXT、Markdown、DOCX 或截图。DOCX 提取正文。图片与 PDF 选页在浏览器手动遮盖，再导出为新的 PNG。发送前检查处理后的内容及所有可见个人信息。
2. **选择范围。** 不同订阅可分开建任务。同一任务需沿用早期条款时，勾选对应历史轮次。更新识别结果请用“记忆与更正”。核对操作后截图时，确认是否属于同一订阅及页面先后。
3. **按需联网。** 在“范围”中设置可公开的查询字段和允许读取的域名。搜索使用 Exa，读取到的网页正文可随调查结果交给模型。新增主题或网站需再次确认。当前读页工具直接连接网站，部分网络下可能无法建立连接，单页响应体上限为 1,500,000 字节。未取得正文时可补充网页文字或截图。
4. **预览与核对。** 确认本轮材料、可回读的历史、模型接收方和授权范围后再发送。主模型判断证据、选取数字并列式，本机执行四则运算，同一模型另开请求核对整稿。允许一次修订与复审。单价、计费期间、资格及适用条件仍需核对原件。

主答与审查每轮共用最多 6 次模型请求、240 秒。单次最多 16,000 个输出 tokens，超时 85 秒。已知用量达到 120,000 tokens 或用量缺失时停止后续请求，最后一笔可能超过阈值。网页调查每轮最多搜索 2 次、读取 4 页、发起 12 次 HTTP 请求。

### 安装 PDF 与浏览器测试依赖

使用 Node.js 22.13 或更高版本及 pnpm，在仓库根目录执行一次。页面从本机加载 PDF.js。未安装时仍可用文字和截图。

```powershell
pnpm install --frozen-lockfile --ignore-scripts --no-optional
```

### 会话与历史

新会话默认临时，保存在服务进程内存中。空闲 60 分钟、主动结束或停止服务后清除，累计材料上限 50 MiB。主动保存会将该会话及后续轮次写入本机 SQLite，下一会话仍默认临时。旧版已保存记录可查看或删除。结束已保存的会话不会删除本机历史。停止请求或删除历史无法撤回已发给服务商的内容。

本机数据默认位于 `private-data/`，个人调试和验收记录放在 `myworkspace/`。这两个目录均由 Git 忽略，请勿在共享测试中使用私人材料。

## 本地验证

下面的 Python 命令不调用真实模型。应用默认使用 DeepSeek 直连，双案例验收脚本默认使用并行科技的适配器。

```powershell
python -B -m unittest discover -s tests
python -B -m tests.acceptance offline
python -B -m tests.acceptance.v3 offline --provider deepseek
```

安装前端依赖后运行以下检查。浏览器测试需要本机 Chrome 或 Edge。

```powershell
pnpm run test:ui
pnpm run test:browser
```

[双案例验收说明](tests/acceptance/README.md)涵盖离线演练、付费测试与逐轮复核。[测试素材索引](docs/acceptance/README.md)包含订阅条款、合成截图、跨格式附件和记录模板。

## 开发导航

| 主题 | 入口 |
| --- | --- |
| 设计与验收 | [智能体架构](docs/agent-v3-architecture.md) · [接口、存储与验收矩阵](docs/agent-v3-contracts.md) · [V3.4 评测记录](docs/agent-v3.4-plan.md) |
| 交互和授权 | [本机 HTTP 服务](app.py) · [界面](web/) · [附件](materials.py) · [预览](previews.py) · [异步作业](analysis_jobs.py) |
| 模型和计算 | [主循环](agent/v3/runtime.py) · [角色规范](skills/v3/) · [算术](agent/v3/arithmetic.py) · [算式展开](agent/v3/calculations.py) |
| 原件和记忆 | [来源目录](agent/v3/sources.py) · [记忆](agent/v3/memory.py) · [会话](storage/v3.py) · [存储](storage/v3_store.py) |
| 外部请求 | [模型适配器](providers/) · [预算](agent/budget.py) · [联网授权](agent/permissions.py) · [网页读取](web_tools.py) |

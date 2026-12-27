# 订阅有数

《计算机工程伦理与职业素养》课程项目 · 第七组 · V3.4

想用八个月，优惠页只写前三个月每月 16 元，剩下五个月该付多少？助手先算出已知的 48 元，提示补交续费页。补上标准月费 27 元后，沿用同一任务的八个月计划，展示 `3 × 16 + 5 × 27 = 183 元` 和两份依据。

也可用它核对取消条件和操作后页面。套餐默认续费、账户当前开关、本期权益、剩余付款义务需要各自的依据。用户自己操作账户，助手只分析已授权的材料和公开网页。

## 快速开始

- **本机试用**可双击 `启动订阅有数.command` 或 `启动订阅有数.bat`，Linux 使用 `sh start.sh`。也可运行 `python3 -B launch.py`。[启动与使用说明](docs/quickstart.md)包含模型设置、联网预览与会话管理。
- **公开试用**可按 [Railway 部署指南](docs/public-trial.md) 单独上线。项目组在服务端设置 `SUBSCRIPTION_TRIAL_API_KEY` 后，访客就能免注册提问，也可切换到自己的模型。支持按需联网、图片与文档、发送预览、追问和自愿反馈。试用记录只在服务器内存中保留，空闲 2 小时或服务重启后清除。
- **邀请试用**由组织者单独运行 [trial_server.py](docs/invitation-trial.md)。每个邀请码拥有独立的内存历史和额度，试用服务重启后清除。仅支持文字、TXT 和 Markdown，使用指定模型，关闭网页检索和个人模型管理。
- [中期演示和课程摘要](https://cloud.tsinghua.edu.cn/f/b7b6375b50c6411c9ce8/)记录了较早版本。[项目状态](docs/project-status.md)区分了当前验证和历史评测。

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

**模型测试和分析可能产生 API 费用。** 使用普通启动入口时，可在「模型与密钥」里管理自定义模型，设置 Chat Completions 或 Responses 接口、服务地址、认证方式、模型和参数，获取列表或测试连接。输入区可直接切换。模型需支持工具调用及结构化审查。图片和 PDF 需要视觉能力。

启动时优先选择本机首个可用配置。选择对当前本机进程生效，切换会使之前的发送授权失效。配置参数保存在 `private-data/model-profiles.json`，界面输入的密钥只保存在服务进程中，也可指定环境变量。显式指定 `--provider` 可优先选择内置服务。原 `--v3` 命令仍兼容。

| 启动命令 | 服务商与模型 | 可选的密钥环境变量 |
| --- | --- | --- |
| `python -B app.py` | 没有可用自定义配置时使用 DeepSeek 直连，`deepseek-flash`。可显式指定 `--provider deepseek` | `SUBSCRIPTION_MODEL_DEEPSEEK` |
| `python -B app.py --provider paratera` | 并行科技，`DeepSeek-V4.1-Flash-1017` | `SUBSCRIPTION_MODEL_PARATERA` |

密钥可在本机页面输入，或在启动前设置对应环境变量。密钥只用于认证，请勿粘贴到聊天或提交到仓库。开发验收中另用过 Qwen4-Max，表中的应用配置均未切换到该模型。

自定义 Chat Completions 配置中，使用并行科技 DeepSeek V4 且推理强度为「低」时，「复核推理」默认自动关闭复核请求的深度思考，减少长时间等待。主答仍使用所选参数，审查仍核对整稿与证据。可在「生成参数与能力」中选择「跟随主答」。其他服务保持原有请求参数。

### 本机版从材料到回答

1. **提交材料。** 可粘贴文字，上传 TXT、Markdown、DOCX 或截图。DOCX 提取正文。图片与 PDF 选页在浏览器手动遮盖，再导出为新的 PNG。发送前检查处理后的内容及所有可见个人信息。
2. **选择范围。** 不同订阅可分开建任务。同一任务需沿用早期条款时，勾选对应历史轮次。更新识别结果请用“记忆与更正”。核对操作后截图时，确认是否属于同一订阅及页面先后。
3. **按需联网。** 直接问「网易云音乐有哪些会员，月付和年付哪个划算？」或粘贴公开链接。预览确认后，主模型判断是否需要查证。模型提出搜索时，请核对完整查询词。点击「允许本次查询」后才能向 Exa 搜索并读取结果站点，网页正文会交给模型。直接访问粘贴的链接或新增域名时也会核对授权。可拒绝并继续、手动限定范围，或在预览中选择「仅分析所选材料」。单页响应体上限为 2,000,000 字节，至多提取 10,000 字正文。网页受限时可补交文字或截图。自动模式下，若直接读取失败，每轮还可以向 Exa 请求一次搜索结果页的正文副本，仅限 Exa 先前返回的公开地址。粘贴的地址、站内链接和重定向目标不会作为副本请求转发。副本会标注来源，可能与实时网页有差异。
4. **预览与核对。** 确认本轮材料、可回读的历史、模型接收方和授权范围后再发送。主模型判断证据、选取数字并列式，本机执行四则运算，同一模型另开请求核对整稿。允许一次修订与复审。单价、计费期间、资格及适用条件仍需核对原件。
5. **先看结论。** 回答先说明关键条件和扣费风险。需要了解例外或具体入口时，展开「条款细节」或「操作步骤」，点击引用回看原件。简单问题通常只显示短答。没有清晰分段的回复和旧记录会保留全文。

模型根据问题选页，查价可找公开购买页或应用商店，核对退订可找帮助中心或服务协议。候选标题和网址仅用于选页，实际读到的原文才可作为网页依据。中英文提问会引导原文检索和回答语言，明确的语言要求优先。

主答与审查每轮共用最多 6 次模型请求、240 秒。单次最多 16,000 个输出 tokens，超时 85 秒。已知用量达到 120,000 tokens 或用量缺失时停止后续请求，最后一笔可能超过阈值。网页调查每轮最多搜索 2 次、读取 4 页、发起 12 次 HTTP 请求。

### 安装 PDF 与浏览器测试依赖

使用 Node.js 22.13 或更高版本及 pnpm，在仓库根目录执行一次。页面从本机加载 PDF.js。未安装时仍可用文字和截图。

```powershell
pnpm install --frozen-lockfile --ignore-scripts --no-optional
```

打包时运行 `python3 -B tools/build_trial.py`。程序按清单将运行代码、提示词、本地启动器和 PDF.js 资源写入 `myworkspace/releases/subscription-check-trial.zip`，同时生成校验文件。包内不含邀请服务、个人配置、密钥或历史。

### 本机会话与历史

普通新会话在第一轮分析完成后自动写入 SQLite，此后逐轮保存。空白会话和预览不写入历史。刷新或重启可恢复，默认建议携带同一任务和模型下最近两轮符合条件的材料，预览时可以检查和调整。V3 之前的历史与新记录共用数据库，旧记录保留为只读，可以查看或删除。旧记录不会自动带进新任务。

可选「临时会话」将材料留在进程内存中，空闲 60 分钟、主动结束或停止服务后清除，累计材料上限 50 MiB。手动保存后该会话转为自动保存。停止分析或删除会话无法撤回已发给外部服务的内容。

本机数据默认位于 `private-data/`，个人调试和验收记录放在 `myworkspace/`。这两个目录均由 Git 忽略，请勿在共享测试中使用私人材料。

## 本地验证

下面的 Python 命令不调用真实模型。双案例验收脚本默认使用并行科技的适配器。要一并测试公开版的 Waitress 启动流程，请先在虚拟环境运行 `python -m pip install -r requirements-public.txt`。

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

[DeepSeek 联网实测记录](docs/deepseek-live-check.md)列出样例、失败原因和修复后的单次观测。[双案例验收说明](tests/acceptance/README.md)涵盖离线演练、付费测试与逐轮复核。[测试素材索引](docs/acceptance/README.md)包含订阅条款、合成截图、跨格式附件和记录模板。

## 开发导航

| 主题 | 入口 |
| --- | --- |
| 设计与验收 | [智能体架构](docs/agent-v3-architecture.md) · [接口、存储与验收矩阵](docs/agent-v3-contracts.md) · [V3.4 评测记录](docs/agent-v3.4-plan.md) |
| 交互和授权 | [本机 HTTP 服务](app.py) · [界面](web/) · [附件](materials.py) · [预览](previews.py) · [异步作业](analysis_jobs.py) |
| 公开试用 | [访客隔离](public_trial/server.py) · [模型选择](public_trial/models.py) · [额度与反馈](public_trial/usage.py) · [部署与验收](docs/public-trial.md) |
| 模型和计算 | [主循环](agent/v3/runtime.py) · [角色规范](skills/v3/) · [算术](agent/v3/arithmetic.py) · [算式展开](agent/v3/calculations.py) |
| 原件和记忆 | [来源目录](agent/v3/sources.py) · [记忆](agent/v3/memory.py) · [会话](storage/v3.py) · [存储](storage/v3_store.py) |
| 按需联网 | [公开调查 Skill](skills/v3/web_research/SKILL.md) · [工具定义](agent/v3/tools.py) · [调查与复核](agent/v3/runtime.py) · [授权控制](agent/permissions.py) |
| 外部请求 | [模型适配器](providers/) · [预算](agent/budget.py) · [联网授权](agent/permissions.py) · [网页读取](web_tools.py) |

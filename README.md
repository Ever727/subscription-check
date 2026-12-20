# 订阅有数

《计算机工程伦理与职业素养》课程项目。帮助用户看懂订阅价格与承诺期、判断取消会影响哪些权益，并在用户自行操作后核对页面状态和剩余付款义务。

**V2 本机开发版。** 主 Agent 根据工具结果决定继续调查、回读依据、询问用户或提交候选答句。程序控制外发范围、次数和停止条件，独立审查通过的原句才能展示。本地演练使用合成资料。真实模型、线上网页和图像识别效果需分别验收。

## Windows 快速开始

在仓库根目录打开 PowerShell。服务使用 Python 标准库，建议 Python 3.12。仅演练无需密钥。

```powershell
python -B app.py --demo
```

打开 [本机页面](http://127.0.0.1:8765/)，选择 Spotify 示例，预览后确认。在回答下点开依据，核对会员类型、扣费条件和歌单去留。演练固定回放该问题，输入其他材料也不会调用外部模型。使用 Ctrl+C 关闭服务。

处理 PDF 还需要在本机安装一次 PDF.js。使用 Node.js 22.13 以上及 pnpm 执行以下命令，页面从本机加载依赖。未安装时仍可用文字和截图。

```powershell
pnpm install --frozen-lockfile --ignore-scripts --no-optional
```

**真实分析会产生 API 费用。** 用 `python -B app.py` 启动，在“模型与密钥”选择 DeepSeek，输入本次进程使用的密钥，或在启动前提供环境变量 `SUBSCRIPTION_MODEL_DEEPSEEK`。密钥只用于认证，切勿粘贴到聊天或放入仓库。仅在自己信任的单人环境运行，不要转发本机端口。

1. 选择提问、更正、操作后页面或切换任务。按需在浏览器选页和遮盖，确认可见内容。图片使用处理后的 PNG。DOCX 提取正文，原 PDF 不能直接交给服务。
2. 在“范围”中决定是否联网。只给出愿意公开的字段。搜索会接触 Exa，网页正文可随工具结果交给 DeepSeek。新增接收方或公开查询会再询问。
3. 预览本轮材料、选中的历史、接收方与用量限制。确认后可观察进度，随时停止。停止或删除无法撤回已发出的内容。
4. 新会话默认为临时，空闲 60 分钟、服务停止或主动结束后清除服务内存中的记录。临时材料上限 50 MiB。主动保存将写入本机历史，包含本会话后续轮次。下一会话仍默认临时。

## 架构与验收

- [V2 智能体架构设计](docs/agent-v2-architecture.md)与[现行接口、预算和验收说明](docs/v2-implementation.md)说明运行方式及检查机制。
- [双案例运行器和回归说明](tests/acceptance/README.md)区分离线回放和另行批准的真实模型测试。[独立对照与用户试用表](docs/acceptance/v2-evaluation.md)用于记录人工结果。
- [测试素材索引](docs/acceptance/README.md)收录模拟订阅、多轮追问、图片、文件与公开条款对照问题。
- [清理前的完整版本](https://github.com/Ever727/subscription-check/tree/c812b083cfae9aa248f09fe0432651b01637ccf5)保留了原应用、运行说明、验收脚本与报告。团队后续更新见 [main 分支](https://github.com/Ever727/subscription-check/tree/main)。

## 模块索引

| 模块 | 能力 |
| --- | --- |
| [app.py](app.py)、[storage/](storage/) 与 [web/](web/) | 本机 HTTP、会话、浏览器聊天、选页遮盖和逐轮授权 |
| [agent/runtime.py](agent/runtime.py)、[agent/tools.py](agent/tools.py) 与 [skills/](skills/) | 模型行动循环、工具定义、七份带反例的技能规范 |
| [agent/evidence.py](agent/evidence.py) 与 [agent/reviewer.py](agent/reviewer.py) | 原文定位、计算依赖、候选核对与逐项发布 |
| [providers/deepseek.py](providers/deepseek.py)、[预算](agent/budget.py) 与 [联网授权](agent/permissions.py) | Chat Completions 工具续接、审查预留、公开查询和逐跳检查 |
| [materials.py](materials.py) | 附件类型、大小与编码检查，通用文件名，DOCX 正文读取 |
| [web/privacy.js](web/privacy.js) 与 [privacy.css](web/privacy.css) | 浏览器端手动遮盖、撤销、导出 PNG 和发送预览。组件自身不联网 |
| [previews.py](previews.py) | 本轮一次性预览与授权，核对模型和会话版本。预览 5 分钟过期 |
| [model_profiles.py](model_profiles.py) 与 [model_api.py](model_api.py) | 本机模型配置、Responses 和 Chat Completions 请求适配、用量诊断与连接检查 |
| [web_tools.py](web_tools.py) | 校验公开地址、读取单页、用已审核的查询获取候选链接。搜索不会自动打开结果 |
| [calculator.py](calculator.py) | 用受限表达式和 Decimal 复算金额，返回引用的输入及可选系数 |
| [conversations.py](conversations.py) | 显式读写 SQLite 快照，按版本拒绝过期写入，删除会话及附件 |
| [analysis_jobs.py](analysis_jobs.py) | 后台任务容量限制、进度记录和协作取消 |

## 本地验证

在项目根目录执行。以下命令不需要 API 密钥，不调用真实模型或外部网页。

```sh
python -B -m unittest discover -s tests
python -B -m tests.acceptance offline
python -B -m tests.acceptance.regression
```

安装前端依赖后运行下列测试。浏览器用例自动启动独立演练服务，需要本机 Chrome 或 Edge。

```powershell
node --test tests/ui.test.js tests/browser.test.js
```

## 接入注意事项

- 程序固定使用本机回环地址。可用 `--port 8770` 改端口，或用 `--data-dir` 指定独立存储目录。
- 个人脚本、实验记录和调试数据放入 `myworkspace/`，本机模型配置和会话数据放入 `private-data/`。两个目录均已被 Git 忽略。共享测试只使用可公开的材料。

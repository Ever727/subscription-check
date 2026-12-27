# 订阅有数 · 公开试用

公开版适合小范围课程试用。项目组在服务器配置一把专用密钥，访客打开链接就能提问，无需注册。输入框旁可以切换到个人模型。访客能看到模型名称、接收地址、谁付费和当天剩余额度。

本机长期保存版仍由 [launch.py](../launch.py) 启动。[邀请码版](invitation-trial.md) 继续提供仅文字、关闭联网的独立入口。请只把本文介绍的公开服务接入公网。

## 在 Railway 部署

1. 新建项目，选择从 GitHub 部署 `Ever727/subscription-check` 的 `main` 分支，使用仓库根目录。保留默认启动命令。[railway.toml](../railway.toml) 指定 [Dockerfile](../Dockerfile)、单副本和 `/healthz`。容器安装 PDF.js 和 Waitress，运行 `python -m public_trial` 并监听平台下发的 `PORT`。参见 [Railway 配置文件](https://docs.railway.com/config-as-code/reference)。
2. 在服务上添加 [Volume](https://docs.railway.com/volumes)，挂载到 **`/data`**。容器启动时创建子目录 `/data/trial`，以普通用户运行服务。卷中保存统计、限额数据和用于生成匿名标识的随机文件。缺少卷时，替换容器可能丢失统计、重置额度。
3. 在服务的 [Variables](https://docs.railway.com/variables) 里单独添加 **`SUBSCRIPTION_TRIAL_API_KEY`**，填写为本次试用新建的并行科技密钥。建议在服务商侧设置独立预算和停用条件。切勿把密钥写进仓库、前端、截图或 Docker 构建参数。若密钥曾发在聊天里，建议先轮换。
4. 在 Settings → Networking → Public Networking 中点击 **Generate Domain**，应用变更并重新部署。程序自动使用 [`RAILWAY_PUBLIC_DOMAIN`](https://docs.railway.com/variables/reference) 生成 HTTPS 来源。未分配域名时，Railway 环境中只有健康检查可用。如果使用自定义域名，将 `PUBLIC_ORIGIN` 设为完整的 HTTPS 来源，例如 `https://try.example.org`，不含结尾斜杠和路径。同一部署只接受一个域名。参见 [Railway 公网设置](https://docs.railway.com/networking/public-networking)。
5. 用隐私窗口按下方清单实际验证后再把链接分享给试用者。服务重启、替换部署或休眠后，内存会话会丢失。请维持一个进程、一个副本，避免同一访客的请求落到不同实例。

[健康检查](https://docs.railway.com/deployments/healthchecks) 只验证 HTTP 服务已启动。首次部署尚未生成域名、未设置密钥、模型欠费或上游不可达时，健康检查仍可能成功。应用没有开放远程管理和统计下载接口。

## 选择开放方式

| 要提供的入口 | Railway 服务变量 |
| --- | --- |
| 团队模型和个人模型共存 | 设置 `SUBSCRIPTION_TRIAL_API_KEY`，保留默认个人接口列表 |
| 只让用户自行配置 | 省略 `SUBSCRIPTION_TRIAL_API_KEY`，保留默认个人接口列表 |
| 只使用项目组模型 | 设置团队密钥，将 `PUBLIC_MODEL_ENDPOINTS` 显式设为空字符串 |

如果团队模型使用下列默认参数，只需设置团队密钥。切换服务商时请同时确认模型、协议、图片能力和适用的密钥。

```dotenv
PUBLIC_MODEL_BASE_URL=https://llmapi.paratera.com/v1
PUBLIC_MODEL_ID=DeepSeek-V4.1-Flash-1017-EV
PUBLIC_MODEL_PROTOCOL=chat
PUBLIC_MODEL_IMAGES=true
PUBLIC_MODEL_ENDPOINTS=https://llmapi.paratera.com/v1,https://api.openai.com/v1,https://api.deepseek.com
```

- `PUBLIC_MODEL_ENDPOINTS` 是访客可选的 HTTPS 基址，用英文逗号分隔。基址不含 `/chat/completions` 或 `/responses`。需要支持新供应商时，由维护者先把可信的基址加入列表。访客无法更改团队密钥的目标地址。
- 点击输入框旁的模型按钮，选择个人模型的服务地址和协议，填入模型 ID 和个人密钥，按需勾选图片能力。支持采用 Bearer 密钥认证的 Chat Completions（`chat`）和 Responses（`responses`）。模型需支持工具调用、结构化审查及用量返回。测试连接会用个人账户发送固定样例，可能计费。实际联网、工具和审查能力仍需用真实案例验证。
- 个人密钥经 HTTPS 交给试用服务器，由后端代发请求。切回团队模型后，个人配置仍可再次选中。可点「清除个人密钥」单独移除。更换配置会让旧预览失效，旧材料不会自动带入其他模型。额度用完不会自动切换到另一方付费。

## 试用范围与数据去向

- 用户可以直接提问、贴公开链接、上传 TXT、Markdown、DOCX、图片或 PDF 选页。截图和 PDF 选页在浏览器遮盖，再导出为 PNG。每轮最多 5 份，合计 8 MiB，每个选中页计一份。纯文字模型不接收图片或 PDF 选页。
- 点击预览时，材料会上传到试用服务器。核对材料、历史轮次和模型，确认后才进行分析。开启按需联网时，模型可提议查询。确认完整搜索词后才向 Exa 搜索并读取结果站点。新增域名另行询问。网页正文会交给所选模型。可以选择「仅分析所选材料」禁用网页请求。请先遮盖账号、订单和付款信息。
- 对话、附件和个人密钥保留在服务进程内存。相同浏览器的标签页共用会话，刷新后可从侧栏继续。空闲 2 小时后失效，后台每 30 秒清理。更换浏览器、部署重启后无法找回。公用设备用完请点「清除本次试用」。在途请求可能仍需等待结束，删除记录无法撤回已发给外部服务的内容。
- 浏览器持有独立的会话 Cookie 和 24 小时额度标识。应用在 Railway 环境使用平台设置的 [X-Real-IP](https://docs.railway.com/networking/public-networking/specs-and-limits) 做限额，统计库只保存按日生成的网络标识及计数，次日清理网络计数。不要在 Railway 之外自设平台环境标志信任未经验证的转发头。
- 每日使用统计及用户主动提交的反馈保留 30 天，不随清除会话重置。反馈不自动附带对话原文、文件或密钥。选填意见仍可能含个人信息，请勿填写或公开。应用无法控制托管平台的访问日志和外部服务的数据保留规则。

## 额度和资源

| 环境变量 | 默认值 | 含义 |
| --- | ---: | --- |
| `PUBLIC_HOSTED_DAILY` | 5 | 每个浏览器每天可用的团队轮数 |
| `PUBLIC_SITE_DAILY` | 100 | 全站每天可用的团队轮数，设为 0 可暂停团队分析 |
| `PUBLIC_PERSONAL_DAILY` | 20 | 每个浏览器每天可用的个人模型轮数 |
| `PUBLIC_IP_DAILY` | 30 | 同一出口 IP 的两类模型共用轮数，校园网可能多人共用 |
| `PUBLIC_CONCURRENCY` | 3 | 分析和连接测试共用的并发上限 |
| `PUBLIC_MAX_VISITORS` | 150 | 同时保留的浏览器会话上限 |
| `PUBLIC_INPUT_MIB` | 96 | 全站已保留材料的估算额度，单访客另限 24 MiB，需为 HTTP 缓冲和模型结果预留额外内存 |
| `PUBLIC_WEB` | true | 是否允许经用户确认后搜索和读取公开网页 |
| `PUBLIC_USAGE_DB` | `/data/trial/usage.sqlite3` | Docker 环境的默认路径，裸机直接运行默认只保存在内存 |

额度以北京时间零点为界。预览、返回修改、未通过授权或启动失败不消耗轮数。分析成功启动后即计一次，包括中途停止和上游失败。个人连接测试不扣分析轮数，单个 IP 每分钟最多 4 次。

一轮包含主答和独立审查。团队模型最多 6 次请求。个人模型按需联网后，若初稿需要修订且次数不足，可另行同意只为修订和复审追加 1 至 2 次请求，拒绝或超时会停止本轮。单次最多输出 6,000 tokens，最多搜索 2 次、读取 4 页。轮数限制无法精确限制金额。匿名访客可能更换浏览器或网络，建议从较小的全站限额开始，并在供应商侧另设费用上限。

## 查看统计

在有权访问数据卷的服务终端内运行。默认仅查看当天汇总。第二条命令中的日期为示例。

```sh
python -m public_trial.usage --db /data/trial/usage.sqlite3
python -m public_trial.usage --db /data/trial/usage.sqlite3 --date 2026-12-01 --comments
```

`visitors` 统计当天至少启动过一次分析的浏览器标识，不能直接作为独立真人数。`starts` 包括团队和个人模型已启动的轮次。`feedback` 按答复计数，同一答复再次提交会覆盖。来源按反馈者最近一次明确选择统计。`solved_rate` 为反馈中选择「已解决」的比例，无反馈时为 `null`。课程汇报中请列明参与范围、分母和时间段，不能据此推断模型准确率。

## 本机预演与上线验收

在仓库根目录使用 Python 3.12 和 Node.js 22.13 以上版本运行。未提供团队密钥时会显示个人模型配置入口。公开服务不会读取本机模型档案或历史库。

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-public.txt
pnpm install --frozen-lockfile --ignore-scripts --no-optional
python -B -m public_trial
```

打开 [本机公开版预演](http://127.0.0.1:8772/)。有 Docker 时也可在仓库根目录构建，以下命令默认只开放给这台电脑，不写入密钥。

```sh
docker build -t subscription-check-public .
docker run --rm -p 127.0.0.1:8772:8772 -v subscription-trial:/data subscription-check-public
```

自动化测试均使用模拟上游。部署冒烟测试需要安装 `requirements-public.txt`。浏览器测试还需要本机 Chrome 或 Edge。

```sh
python -B -m unittest tests.test_public_models tests.test_public_usage tests.test_public_server tests.test_public_deploy
pnpm run test:ui
pnpm run test:browser
```

上线后请使用合成材料做一次真实验收。确认发送或测试密钥会产生外部请求，可能计费。

1. 打开公开域名的 `/healthz`，确认返回 `{"ok":true}`。打开首页，确认浏览器能看到团队模型和剩余额度。
2. 提问「网易云音乐有哪些会员，月付和年付哪个划算？」。先返回修改，确认额度不变。再预览并发送，等模型申请查询。检查完整搜索词、确认后的搜索和读页记录、引用、答复和剩余额度。用已给定月价和年价的算术题做对照，观察能否直接回答。
3. 在新会话上传一张只写有虚构价格的截图，核对预览并追问。再用独立的浏览器隐私窗口打开，确认看不到前一个浏览器的历史记录。
4. 配置个人模型并测试，确认预览显示个人付费。切回团队模型，确认不会自动发送个人模型的历史。清除本次试用后，历史和个人配置应消失，额度仍然保留。
5. 自愿提交一次不含个人信息的反馈，在服务终端检查统计。若公网访问失败，先核对变量、域名和部署版本。若页面正常但没有回答，再核对模型权限、额度、所在地区和上游网络。

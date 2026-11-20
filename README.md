# 订阅有数

「订阅有数」是《计算机工程伦理与职业素养》课程项目，帮助用户在开通或续订数字服务前，核对价格、自动续费和退出条件。

## 运行

在安装 Python 3.9 或更高版本后，从仓库目录启动服务。

```bash
python3 app.py
```

打开 [本地页面](http://127.0.0.1:8765)。端口可用 `--port` 调整。

## 配置与选择模型

打开「模型配置」，选择「添加模型」。填写 API 地址、接口协议、认证方式和模型 ID。提供商支持 `/models` 时可以点击「读取模型」，也可以手动填写 ID。

- 接口支持 Responses 和 OpenAI 兼容的 Chat Completions。API 地址可以是基础 URL（如 `https://api.openai.com/v1`），也可以直接填写匹配协议的完整端点。本机模型支持 `http://127.0.0.1:11434/v1` 这类 HTTP 地址。
- 「生成参数与能力」可以设置最大输出、温度、推理强度、JSON 模式，以及是否启用图片、PDF 和网页工具。具体支持情况以接口与模型为准。Chat Completions 可选择 `max_tokens` 或 `max_completion_tokens`。
- 「测试连接」会用当前配置发送一个短请求，检查结构化回复。启用图片时同时测试图片输入。「保存并选择」会在对话框中选中该模型，后续可在发送前切换。
- 网页工具可以跟随对话选择的 Responses 模型，也可以在配置面板底部指定另一支持网页工具的 Responses 模型。使用分开配置时，网页模型接收公开查询，当前对话模型负责取证和分析。

模型设置保存在本机的 `private-data/model-profiles.json`。直接填写的 API Key 只保留在当前服务进程中。需要跨重启使用时，选择「环境变量」并指定以 `SUBSCRIPTION_MODEL_` 开头的变量名。也可设置 `OPENAI_API_KEY`，或运行 `python3 app.py --ask-api-key`，将 OpenAI 加到模型列表。该配置默认用 GPT-6.1 Terra，可通过 `OPENAI_MODEL` 切换。[模型文档](https://developers.openai.com/api/docs/models/gpt-6.1-terra)

## 在同一个对话框里发送

| 想做什么 | 可以怎么发 |
| --- | --- |
| 看懂一份订阅条款 | 直接粘贴页面文字，或只发截图、PDF、Word（DOCX）、TXT、Markdown。支持在一条消息里混合添加 |
| 读取网页 | 粘贴公开订阅页或协议链接，Agent 会尝试打开网页 |
| 按服务查找 | 例如「帮我查哔哩哔哩大会员在 App Store 怎么取消」 |
| 继续核对 | 在同一对话追加截图或协议，也可以说「按三个月算」 |

点击「添加附件」、把文件拖进输入框，或把截图粘贴进输入框。每条消息最多 5 个附件，每个 8 MB，合计 20 MB。选择启用了对应输入能力的模型读取图片和 PDF。DOCX 读取正文及表格文字，嵌在 Word 里的截图可作为图片单独发。[文件输入说明](https://developers.openai.com/api/docs/guides/file-inputs)

使用时长、购买渠道和服务名都可以从消息里理解。没指定时长时，程序在条款齐备的情况下给首个计费月或最低订阅期限的示例。发生价格冲突、条件缺失或额外收费时，会显示对应依据和要核实的事项。换另一份订阅时，可以点「新对话」。

## Agent 怎样决定下一步

1. **理解请求和材料。** 内置提示词区分用户的实际问题、粘贴的条款和附件。模型输出本轮意图、计划时长以及带原文的订阅条件。
2. **按需查公开网页。** 消息包含公开链接或查找服务的请求时，调用 OpenAI Responses 的 `web_search`。工具只接收公开查询所需的信息。可查看有来源链接的网页摘录。登录后或无法读取的页面，可用截图或原文补充。[网页工具文档](https://developers.openai.com/api/docs/guides/tools-web-search)
3. **核对后测算。** 程序检查引文、冲突和金额。图片、文档或网页摘录提供的新条件由用户核对后再用于显示测算。费用测算覆盖人民币月付场景。
4. **延续同一份订阅。** 页内对话保留已提取的条件和来源。追问会复用这些证据，新一轮无需再次发送旧附件。

发送时，本轮材料和相关上下文交给所选模型的服务处理。网页工具通过独立请求接收公开链接、服务名和渠道等查询条件。应用在内存中处理上传内容，Responses 请求使用 `store: false`。使用自定义接口时，材料按对应服务商的数据规则处理。使用 OpenAI 官方接口时可参考 [OpenAI API 数据说明](https://developers.openai.com/api/docs/guides/your-data)。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

测试覆盖模型配置、接口测试、两种协议的请求形状，以及附件、联网、连续追问、证据核对和费用计算。自动测试使用模拟服务。添加真实接口后，从「测试连接」验证自己的模型配置。

界面在 `web/`，本地服务入口是 `app.py`。对话流程在 `chat_agent.py`，内置提示词和模型调用在 `model_api.py`，证据检查和测算在 `agent.py`、`subscription.py`。

课程时间与交付见 [中期开发计划](docs/midterm.md) 和 [课程项目说明](https://dbgroup.cs.tsinghua.edu.cn/jnwang/cs-ethics/ethics-agent-project-2026.html)。

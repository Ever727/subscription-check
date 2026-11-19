# 订阅有数

「订阅有数」是《计算机工程伦理与职业素养》课程项目，帮助用户在开通或续订数字服务前，核对价格、自动续费和退出条件。

## 运行

在安装 Python 3.9 或更高版本后，从仓库目录启动服务。

```bash
python3 app.py --ask-api-key
```

在终端提示出现后输入 OpenAI API Key，打开 [本地页面](http://127.0.0.1:8765)。也可预先设置环境变量 `OPENAI_API_KEY`，用 `python3 app.py` 启动。端口可用 `--port` 调整。默认使用 GPT-6.1 Terra，可通过 `OPENAI_MODEL` 指定支持 Responses API、图片、结构化输出和网页搜索的模型。模型与搜索费用计入对应 API 项目。[模型文档](https://developers.openai.com/api/docs/models/gpt-6.1-terra)

## 在同一个对话框里发送

| 想做什么 | 可以怎么发 |
| --- | --- |
| 看懂一份订阅条款 | 直接粘贴页面文字，或只发截图、PDF、Word（DOCX）、TXT、Markdown。支持在一条消息里混合添加 |
| 读取网页 | 粘贴公开订阅页或协议链接，Agent 会尝试打开网页 |
| 按服务查找 | 例如「帮我查哔哩哔哩大会员在 App Store 怎么取消」 |
| 继续核对 | 在同一对话追加截图或协议，也可以说「按三个月算」 |

点击「添加附件」、把文件拖进输入框，或把截图粘贴进输入框。每条消息最多 5 个附件，每个 8 MB，合计 20 MB。DOCX 读取正文及表格文字，嵌在 Word 里的截图可作为图片单独发。[文件输入说明](https://developers.openai.com/api/docs/guides/file-inputs)

使用时长、购买渠道和服务名都可以从消息里理解。没指定时长时，程序在条款齐备的情况下给首个计费月或最低订阅期限的示例。发生价格冲突、条件缺失或额外收费时，会显示对应依据和要核实的事项。换另一份订阅时，可以点「新对话」。

## Agent 怎样决定下一步

1. **理解请求和材料。** 内置提示词区分用户的实际问题、粘贴的条款和附件。模型输出本轮意图、计划时长以及带原文的订阅条件。
2. **按需查公开网页。** 消息包含公开链接或查找服务的请求时，调用 OpenAI Responses 的 `web_search`。工具只接收公开查询所需的信息。可查看有来源链接的网页摘录。登录后或无法读取的页面，可用截图或原文补充。[网页工具文档](https://developers.openai.com/api/docs/guides/tools-web-search)
3. **核对后测算。** 程序检查引文、冲突和金额。图片、文档或网页摘录提供的新条件由用户核对后再用于显示测算。费用测算覆盖人民币月付场景。
4. **延续同一份订阅。** 页内对话保留已提取的条件和来源。追问会复用这些证据，新一轮无需再次发送旧附件。

发送时，本轮材料和相关上下文交给 OpenAI 处理。网页工具通过独立请求接收公开链接、服务名和渠道等查询条件。建议发脱敏材料。应用在内存中处理上传内容，Responses 请求使用 `store: false`。服务方的数据处理规则见 [OpenAI API 数据说明](https://developers.openai.com/api/docs/guides/your-data)。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

测试覆盖直接贴条款、附件、链接、自然语言搜索、连续追问、证据核对及费用计算。模型和搜索响应使用模拟数据。配置真实 API Key 后，可用脱敏截图、公开链接和自然语言查询验证线上效果。

界面在 `web/`，本地服务入口是 `app.py`。对话流程在 `chat_agent.py`，内置提示词和模型调用在 `model_api.py`，证据检查和测算在 `agent.py`、`subscription.py`。

课程时间与交付见 [中期开发计划](docs/midterm.md) 和 [课程项目说明](https://dbgroup.cs.tsinghua.edu.cn/jnwang/cs-ethics/ethics-agent-project-2026.html)。

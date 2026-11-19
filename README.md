# 订阅有数

「订阅有数」帮助正在开通或续订数字服务的用户核对价格、续费和取消条件，弄清订阅义务后自主决定。

这是《计算机工程伦理与职业素养》课程项目。可以同时提交订阅页面文字、图片和协议文件，核对价格、续费方式、最低期限与取消条件。系统把判断和原文放在一起，条件齐备时按使用时长和最低期限测算月付订阅费。

## 本地运行

需要 Python 3.9 或更高版本。进入仓库目录运行下面的命令，打开 [本地页面](http://127.0.0.1:8765)。端口可通过 `--port` 修改。按 Ctrl+C 停止。

```bash
python3 app.py
```

「本地规则」可以直接用粘贴的文字、TXT 和 Markdown，也可点击「条件齐全」等按钮试跑模拟材料。

### 启用模型与联网搜索

```bash
python3 app.py --ask-api-key
```

在终端提示出现后输入 OpenAI API Key，输入不会显示在屏幕上。也可预先设置服务器环境变量 `OPENAI_API_KEY` 再直接启动。默认使用 GPT-6.1 Terra，可通过 `OPENAI_MODEL` 换成支持 Responses、图片、结构化输出和网页搜索的模型。模型与工具的费用计入该 API 项目。[模型文档](https://developers.openai.com/api/docs/models/gpt-6.1-terra)

1. **添加材料。** 可以混合粘贴文字、粘贴或拖入 PNG、JPG、WebP 图片，以及上传 PDF、Word（DOCX）、TXT、Markdown 文件。最多 5 个附件，每个最多 8 MB，合计最多 20 MB。文字附件各限 20,000 字。
2. **选择模型分析。** 读取图片、PDF、DOCX 时使用模型。DOCX 支持正文和表格文字，其中的截图可以单独作为图片上传。看清页面提示后同意本次发送，再点击「核对订阅条件」。[OpenAI 文件输入说明](https://developers.openai.com/api/docs/guides/file-inputs)
3. **核对结果。** 价格和其他关键字段附有材料名称与引文。文字证据会同原文匹配。只由模型读到的关键字段需要人工核对后才显示测算。遇到冲突、条件缺失或额外收费时，先核实条款。
4. **联网查找公开资料。** 勾选「联网搜索」，输入公开服务名并选购买渠道。支持只有服务名的搜索，也支持随材料一起分析。结果带可点开的来源链接，费用以核实过的订阅材料为依据。找到适用的官方条款后，可以贴回材料重新核对。[OpenAI 搜索文档](https://developers.openai.com/api/docs/guides/tools-web-search)

本地服务在内存中处理材料。启用模型分析时，已确认的材料通过 Responses API 发给 OpenAI。联网搜索使用独立请求，内容仅包含公开服务名和渠道。启用前请先移除账号、订单号和二维码等信息。应用不保存上传内容，并将 Responses API 的 `store` 设为 `false`。服务方的数据处理规则见 [OpenAI API 数据说明](https://developers.openai.com/api/docs/guides/your-data)。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

测试覆盖收费计算、来源冲突、附件、模型证据校验、人工确认与联网请求。自动测试用模拟服务响应。真实模型连通后，用一组脱敏图片、PDF 与公开服务名分别验证解析、引文和搜索链接。

本地服务入口在 `app.py`，界面在 `web/`。资料读取在 `materials.py`，分析流程和证据核验在 `agent.py`，模型与搜索接口在 `model_api.py`，条款规则与测算在 `subscription.py`。真实用户记录放在 Git 忽略的 `private-data/`。

## 小组进度

下一阶段的分工、验收条件和课程节点见 [中期开发计划](docs/midterm.md)。

课程要求以[项目说明页](https://dbgroup.cs.tsinghua.edu.cn/jnwang/cs-ethics/ethics-agent-project-2026.html)为准。

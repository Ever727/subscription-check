# 聊天交互回归

`chat.test.cjs` 直接加载仓库的 HTML 和 `web/app.js`，模拟模型选择、隐私预览和 HTTP 响应，验证发送、附件、失败、停止、重试、会话切换与进度恢复，以及回复去重、引用跳转、冲突和适用条件保留、模型计算详情、识别结果确认和旧记录兼容。

`trial.test.cjs` 加载登录页、聊天页和实际的模型选择与发送预览组件。测试用模拟 HTTP 响应验证邀请码登录、文本文件限制、取消预览、剩余轮次、额度用尽后删除会话、登录过期和退出登录，同时检查普通模式的模型管理功能。

新模型回复由正文展示结论，计算式及假设放在引用详情中；失败或待确认结果不显示金额，也不回退到旧估算。旧费用计划记录仍保留中英文费用明细、小计、按计划筛选确认项及回答编辑失败后的展示。测试兼容 LF/CRLF 换行，不联网、不调用模型，不代替真实浏览器的视觉检查。此前 34 项记录包含 27 个固定测试和 7 项本地专项，与当前固定测试分开统计。

运行环境为 Node.js 18 以上，jsdom 26.1.0 只用于测试。可安装到临时目录，不改变应用依赖：

```sh
npm install --prefix /tmp/subscription-ui-check --ignore-scripts --no-audit --no-fund jsdom@26.1.0
NODE_PATH=/tmp/subscription-ui-check/node_modules node --test tests/ui/chat.test.cjs tests/ui/trial.test.cjs
```

Windows PowerShell 可将依赖放在已忽略的本地工作区（需先安装 Node.js/npm）：

```powershell
npm install --prefix myworkspace/ui-test --ignore-scripts --no-audit --no-fund jsdom@26.1.0
$env:NODE_PATH = (Resolve-Path myworkspace/ui-test/node_modules).Path
node --test tests/ui/chat.test.cjs tests/ui/trial.test.cjs
```

应用与试用包运行仍只需要 Python 标准库。

可设置 `SUBSCRIPTION_REPLY_SAMPLE` 为本机保存的单轮回复 JSON 文件路径，额外回放一次真实历史回复的排版；该文件采用会话接口中一条 `turns` 记录的格式。样本放在忽略的 `myworkspace/` 中，不提交个人会话或附件。

可设置 `SUBSCRIPTION_WRITTEN_SAMPLE` 为本机保存的 GPT 政策回复，额外检查价格直接展示、中文回答和引用恢复。

可用 `SUBSCRIPTION_CALCULATION_SAMPLES` 指定本机保存的合成计算样本（JSON 数组）。每项为路径或 `{"file": "路径", "absentAmounts": ["180"]}`，可断言未算成的差额没有泄漏。该入口接受 `job.result.answer` 及 `restored` 的测试记录，不需要加入个人历史。这些可选样本不随仓库分发。

12 月 8 日另做过 1280×720 和 390×844 实际浏览器检查，并从空白会话完成一次 C02 浏览器真实 API 提交、引用打开和刷新恢复。这些是独立记录，不属于上述 DOM 测试，也不随运行此命令再次调用模型。范围和遗留问题见[项目状态](../../docs/project-status.md)。

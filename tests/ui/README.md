# 聊天交互回归

27个仓库固定测试直接加载仓库的HTML和`web/app.js`，模拟模型选择、隐私预览和HTTP响应，验证发送、附件、失败、停止、重试、会话切换与进度恢复，以及回复去重、引用跳转、冲突和适用条件保留、费用明细及小计、中英文费用展示、逐项确认和旧记录兼容。新增检查还覆盖按当前费用计划筛选核对项、真实冲突及更正保留、没有时长时的付款依据核对，以及回答编辑失败后仍展示费用。此前34项记录包含7项本地专项，与此命令默认执行的27项分开统计。测试兼容LF/CRLF换行，不联网、不调用模型，不代替真实浏览器的视觉检查。

运行环境为 Node.js 18 以上，jsdom 26.1.0 只用于测试。可安装到临时目录，不改变应用依赖：

```sh
npm install --prefix /tmp/subscription-ui-check --ignore-scripts --no-audit --no-fund jsdom@26.1.0
NODE_PATH=/tmp/subscription-ui-check/node_modules node --test tests/ui/chat.test.cjs
```

Windows PowerShell可将依赖放在已忽略的本地工作区（需先安装Node.js/npm）：

```powershell
npm install --prefix myworkspace/ui-test --ignore-scripts --no-audit --no-fund jsdom@26.1.0
$env:NODE_PATH = (Resolve-Path myworkspace/ui-test/node_modules).Path
node --test tests/ui/chat.test.cjs
```

应用与试用包运行仍只需要 Python 标准库。

可设置 `SUBSCRIPTION_REPLY_SAMPLE` 为本机保存的单轮回复 JSON 文件路径，额外回放一次真实历史回复的排版；该文件采用会话接口中一条 `turns` 记录的格式。样本放在忽略的 `myworkspace/` 中，不提交个人会话或附件。

12月8日另做过1280×720和390×844实际浏览器检查，并从空白会话完成一次C02浏览器真实API提交、引用打开和刷新恢复。这些是独立记录，不属于上述DOM测试，也不随运行此命令再次调用模型。范围和遗留问题见[项目状态](../../docs/project-status.md)。

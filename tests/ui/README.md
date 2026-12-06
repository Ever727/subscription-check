# 聊天交互回归

直接加载仓库的 HTML 和 `web/app.js`，模拟模型选择、隐私预览和 HTTP 响应，验证发送、附件、失败、停止、重试、会话切换与进度恢复。测试不联网、不调用模型，不代替真实浏览器的视觉检查。

运行环境为 Node.js 18 以上，jsdom 26.1.0 只用于测试。可安装到临时目录，不改变应用依赖：

```sh
npm install --prefix /tmp/subscription-ui-check --ignore-scripts --no-audit --no-fund jsdom@26.1.0
NODE_PATH=/tmp/subscription-ui-check/node_modules node --test tests/ui/chat.test.cjs
```

应用与试用包运行仍只需要 Python 标准库。

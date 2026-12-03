# 安全说明

## 不要提交运行数据

`data/` 目录里有 API Key、Cookie、登录态、聊天记录和记忆库，`.gitignore` 已默认忽略。
提交前请确认：

```powershell
git status --ignored --short | Select-String 'data/'
```

## 报告问题

发现安全问题请走仓库的 Security → Report a vulnerability，不要直接开 Issue 贴密钥或日志全文。

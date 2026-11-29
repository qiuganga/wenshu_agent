# Data Agent Frontend

Vue 3 智能数据问答控制台，展示后端 SSE 执行进度、结果样本及错误信息。

## 开发

需要 Node.js 22.12+（22.x）或 24+，以及 npm。

```sh
npm ci
npm run dev
```

默认后端为 `http://127.0.0.1:8001`。在项目根目录的 `.env.local` 设置
`BACKEND_URL` 可覆盖开发代理目标，配置示例见 `.env.example`。
此变量只供 Vite 开发服务器使用，不会将密钥打包进浏览器。

## 接口契约

- `GET /health/ready`：HTTP 成功且 JSON 为 `{"status":"ok"}` 时显示就绪；5 秒超时。
- `POST /api/v1/query`：发送 `query`、`request_id`、`user_id`。
- 响应 Content-Type 为 `text/event-stream`。每个事件 JSON 包含 `event`，
  可包含 `sequence`、`node`、`message`、`status`、`data`。
- 处理 `started`、`stage`、`sql_generated`、`result`、`final`、
  `error`、`cancelled`、`done`。成功流必须以 `done` 结束。
- `result/final.data` 可含 `final_answer` 和 `result_summary`；
  后者的 `columns`、`sample`、`row_count`、`truncated` 用于表格和统计。
- SSE 解析使用 eventsource-parser，支持 UTF-8 分片、CRLF、心跳及多行 data。
  无效 JSON、非 SSE、HTTP 错误和提前断流都会显示错误。
- 请求总时限 180 秒。停止按钮会中断浏览器请求；后端任务能否立即终止取决于后端断连处理。
- 不自动重试查询。用户重试会创建新的 request_id，避免静默重复执行。
- `user_id` 是演示标识，生产身份与权限必须由后端认证决定。

## 验证

```sh
npm test
npm run build
npx playwright install chromium
npm run test:e2e
```

单元测试覆盖流解析、响应式更新、异常结束、后端错误和取消并发。
Playwright 在桌面及手机视口用模拟后端验证查询、表格、重试和横向溢出，
不代表真实数据库与模型的端到端验收。GitHub Actions 自动执行这些检查。

若已有本机 Chrome，可通过环境变量 `PLAYWRIGHT_CHANNEL=chrome` 使用它。
PowerShell：`$env:PLAYWRIGHT_CHANNEL='chrome'; npm run test:e2e`。

## 部署

`npm run build` 输出到 `dist/`。Vite 开发代理不会随静态资源部署，
生产服务器必须代理 `/api/` 和 `/health/` 到后端。

```sh
docker build -t data-agent-frontend .
docker run --rm -p 8080:80 --network your-network data-agent-frontend
```

示例 Nginx 配置要求同一网络中的后端服务名为 `backend`，端口为 `8001`。
部署到其他环境时修改 `nginx.conf` 中的 upstream。
SSE 必须关闭代理缓冲，代理读取超时应长于前端 180 秒时限。

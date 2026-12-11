# wenshu-agent

![CI](https://github.com/qiuganga/wenshu_agent/actions/workflows/ci.yml/badge.svg)

`wenshu-agent` 是一个 Python 后端 Agent 项目，用来演示“自然语言问题 → 元数据召回 → LLM 生成 SQL → SQL 安全校验 → 只读查询 → SSE 流式返回”的完整工程链路。项目重点不是简单调用大模型，而是把 Agent、数据库安全、可测试性、CI、离线评测和 Demo 启动流程放到同一个可运行的后端工程里。

## 项目背景

很多 Text-to-SQL Demo 只展示 Prompt 生成 SQL，但真实后端项目还需要回答这些问题：

- LLM 生成了危险 SQL 怎么办？
- 表、字段、函数、`SELECT *`、`LIMIT` 和查询成本如何控制？
- 结果如何脱敏，SSE 如何避免泄露完整 SQL 或原始行？
- 没有生产数据库和真实 LLM 时，项目如何被测试和演示？
- README 里的说明是否能被代码、测试和 CI 证明？

本仓库围绕这些工程问题构建，适合作为后端 Agent 项目学习和面试展示材料。

## 解决的问题

- 使用 FastAPI 提供后端查询接口。
- 使用 LangGraph 编排多节点 Agent 流程。
- 使用 Qdrant 和 Elasticsearch 召回表、字段、指标和字段值元数据。
- 使用结构化输出和重试机制约束 LLM 生成 SQL。
- 使用 `sqlglot` 和自定义安全网关校验 SQL。
- 使用只读数据库账号、只读事务、超时、成本估计和结果行数限制降低风险。
- 使用 SSE 返回阶段事件、token 批次和最终结果。
- 使用离线 fake LLM 评测、单元测试、集成测试和 GitHub Actions 保证基础质量。

## 技术栈

- FastAPI / Starlette
- LangGraph / LangChain
- MySQL / SQLAlchemy Async
- Qdrant / Elasticsearch
- HuggingFace Embedding Endpoint
- sqlglot
- pytest / pytest-cov
- ruff / mypy
- uv
- Docker Compose

## 前端控制台

前端位于 [frontend/](frontend/README.md)，使用 Vue 3 和 Vite。
在该目录运行 `npm ci` 和 `npm run dev` 即可启动。
默认代理后端 `http://127.0.0.1:8001`，后端启动端口应与之保持一致。
支持 SSE 执行进度、结果样本、停止接收、超时和手动重试。
部署配置、接口契约和测试命令见前端 README。

## 架构图

```mermaid
flowchart TD
    U["用户问题"] --> API["FastAPI /api/v1/query"]
    API --> SSE["SSE text/event-stream"]
    API --> G["LangGraph Agent"]
    G --> K["extract_keywords"]
    K --> C["recall_column / Qdrant"]
    K --> M["recall_metric / Qdrant"]
    K --> V["recall_value / Elasticsearch"]
    C --> Merge["merge_retrieved_info"]
    M --> Merge
    V --> Merge
    Merge --> FT["filter_table"]
    Merge --> FM["filter_metric"]
    FT --> CTX["add_extra_context"]
    FM --> CTX
    CTX --> PLAN["plan_query"]
    PLAN --> GEN["generate_sql"]
    GEN --> SEC["security_validate_sql"]
    SEC --> DBV["database_validate_sql"]
    DBV --> COST["evaluate_sql_cost"]
    COST --> EXE["execute_sql"]
    SEC --> COR["correct_sql"]
    DBV --> COR
    COST --> COR
    COR --> SEC
    SEC --> FAIL["failed"]
    DBV --> FAIL
    COST --> FAIL
    EXE --> SUM["summarize_result"]
    SUM --> INT["interpret_result"]
    INT --> SSE
```

## LangGraph 流程

正常链路：

```text
START
-> extract_keywords
-> recall_column / recall_value / recall_metric
-> merge_retrieved_info
-> filter_table / filter_metric
-> add_extra_context
-> plan_query
-> generate_sql
-> security_validate_sql
-> database_validate_sql
-> evaluate_sql_cost
-> execute_sql
-> summarize_result
-> interpret_result
-> END
```

修正链路：

```text
security/database/cost validation failed
-> correct_sql
-> security_validate_sql
-> database_validate_sql
-> evaluate_sql_cost
```

失败链路：

```text
retry exceeded
-> failed
-> END
```

## SQL 安全设计

Prompt 不是安全边界，本项目把安全边界放在代码和数据库权限中：

- 通过 `sqlglot` AST 解析限制单条 `SELECT` 或 `WITH ... SELECT`。
- 表级和字段级权限来自召回后的 `table_infos`。
- 默认禁止 `SELECT *`、`table.*`、CTE 星号和派生表星号。
- 强制外层 `LIMIT`，并通过 `agent.max_result_rows` 封顶。
- 禁止危险函数，例如 `sleep`、`benchmark`、`get_lock`、`load_file`。
- 禁止 MySQL 危险能力，例如 `INTO OUTFILE`、`INTO DUMPFILE`、`LOAD DATA`、`HANDLER`、`PREPARE`、`EXECUTE`。
- 危险能力扫描会跳过字符串字面量、quoted identifier 和 SQL 注释，避免误杀 `SELECT 'prepare'` 这类合法查询。
- 动态表名和字段名必须通过 identifier 校验和 MySQL 反引号安全引用。
- 数据库层仍要求只读账号，这是最后一道权限边界。

关键文件：

- `app/security/sql_security.py`
- `app/security/sql_identifiers.py`
- `app/security/sql_cost.py`
- `app/agent/nodes/security_validate_sql.py`
- `app/agent/nodes/evaluate_sql_cost.py`

## RAG 元数据召回设计

本项目的 RAG 是“元数据 RAG”，不是普通文档 chunk RAG。

- `conf/meta_config.yaml` 定义表、字段、指标、别名和字段值同步策略。
- 字段和指标写入 Qdrant，用向量召回相关元数据。
- 字段值写入 Elasticsearch，用关键词召回可能的过滤条件。
- 召回结果进入 `merge_retrieved_info`，再交给后续节点过滤、规划和生成 SQL。

## SSE 设计

查询接口返回 `text/event-stream`。事件包含 `request_id`、`event`、`node`、`message`、`sequence`、`elapsed_ms` 和 `data`。

默认不会向前端暴露完整 SQL 或原始明细行：

- `execute_sql` 输出行数、截断标记、执行耗时和引用表摘要。
- `summarize_result` 生成摘要和脱敏样本。
- `interpret_result` 批量输出 token delta，最后输出最终答案。
- `agent.max_sse_payload_bytes` 控制单个 SSE payload 大小。
- `agent.sse_queue_maxsize` 控制队列背压。
- `agent.token_batch_chars` 控制 token 合并粒度。

## 取消机制

`app/service/query_service.py` 会同时运行 graph task 和客户端断开监听任务。客户端断开后会取消 graph task 并关闭 async generator，断开后不会继续发送 `error` 或 `done` 事件。

## 数据脱敏

`app/security/data_masking.py` 会对 `phone`、`mobile`、`id_card`、`email`、`bank_card`、`password`、`token`、`api_key` 等字段做脱敏。字段集合可通过 `security.sensitive_fields` 配置。

## 配置说明

复制示例配置。

Windows PowerShell：

```powershell
Copy-Item conf\app_config.example.yaml conf\app_config.yaml
```

Linux/macOS：

```bash
cp conf/app_config.example.yaml conf/app_config.yaml
```

需要填写的核心配置：

```yaml
llm:
  api_key: your_api_key_here

db_dw:
  user: ghy_readonly
```

常用运行限制：

```yaml
agent:
  max_result_rows: 200
  result_sample_rows: 20
  query_timeout_seconds: 10
  max_sse_payload_bytes: 262144
  sse_queue_maxsize: 100
  token_batch_chars: 80
  expose_sql_to_client: false
  expose_raw_rows_to_client: false
  expose_trace_to_client: false
```

## 一键启动步骤

Windows PowerShell：

```powershell
git clone https://github.com/qiuganga/wenshu_agent.git
cd wenshu_agent
git checkout feature/interview-project-upgrade
uv sync
Copy-Item conf\app_config.example.yaml conf\app_config.yaml
docker compose -f docker/docker-compose.yaml up -d
uv run python -m app.scripts.bootstrap_demo --check-only
uv run fastapi dev main.py
```

Linux/macOS：

```bash
git clone https://github.com/qiuganga/wenshu_agent.git
cd wenshu_agent
git checkout feature/interview-project-upgrade
uv sync
cp conf/app_config.example.yaml conf/app_config.yaml
docker compose -f docker/docker-compose.yaml up -d
uv run python -m app.scripts.bootstrap_demo --check-only
uv run fastapi dev main.py
```

## API 示例

```powershell
curl -N -X POST http://127.0.0.1:8000/api/v1/query `
  -H "Content-Type: application/json" `
  -H "X-Request-ID: demo-001" `
  -d '{"query":"按地区统计去年的销售额","max_rows":100}'
```

Linux/macOS：

```bash
curl -N -X POST http://127.0.0.1:8000/api/v1/query \
  -H "Content-Type: application/json" \
  -H "X-Request-ID: demo-001" \
  -d '{"query":"按地区统计去年的销售额","max_rows":100}'
```

## 参考知识的两阶段访问

参考 [RubikSQL-HB](https://arxiv.org/abs/2611.32772) 的两阶段示例接口，
规划阶段只读取参考问题、ID 和 SQL 长度；计划最多选择两个 ID，
生成和纠错阶段才展开选中的 SQL。展开时重新核对当前数据库、租户、
候选表与字段；知识只提供参考，不扩大执行权限，也不绕过 SQL 安全校验。

管理员可在 `conf/sql_examples.yaml` 中维护已审核的参考查询：

```yaml
examples:
  - database: dw
    tenant: default
    question: 按地区统计销售额
    sql: >-
      SELECT r.region_name, SUM(o.order_amount) AS sales
      FROM fact_order AS o JOIN dim_region AS r ON o.region_id = r.region_id
      GROUP BY r.region_name
```

知识文件默认是空的，未配置时不添加参考 SQL，也不增加模型调用。
配置示例仅用于说明文件格式，不是线上已验证查询。
文件上限 1 MiB、1000 条记录；目录最多 8 项，单条 SQL 最多 4000 字符。
当前实现使用进程内缓存，更新知识文件后应重启全部 worker；
知识内容摘要参与答案缓存版本，防止新知识复用旧答案。
不得将评测集标准答案或未经审核的用户查询自动写入该文件。

本次实现是论文接口设计的局部落地，尚未实现其多候选 Judge、
实时数据库调查和风险门控 Reviewer，也未复现论文的 BIRD 准确率。

## 健康检查

```http
GET /health/live
GET /health/ready
```

`ready` 只返回依赖状态，不返回密码、DSN 或连接细节。
六项依赖检查并发执行，每项最多等待 2 秒，为 Kubernetes 的 3 秒探针超时留出响应时间。
全部依赖可用时返回 HTTP 200；依赖故障或超时返回 HTTP 503，响应体状态为 `degraded`。

查询在缓存命中、失败、取消和流提前关闭时均会释放并发名额与当前持有的缓存租约，
回收 SSE 读取任务并恢复请求执行上下文；某一清理步骤失败不会跳过后续资源释放。

## 测试命令

```powershell
uv run python -m compileall -q app tests evals scripts
uv run python scripts/check_text_encoding.py
uv run python scripts/check_no_secrets.py
uv run python scripts/check_readme_commands.py
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
uv run pytest --cov=app --cov-report=term-missing
uv run mypy app/security app/agent app/service app/api app/core app/cache
uv run python -m evals.run_evaluation --smoke
```

## CI 说明

`.github/workflows/ci.yml` 会运行：

- lint：ruff、format check、编码检查、README 命令检查。
- test：pytest。
- type-check：mypy 核心目录检查。
- evaluation-smoke：fake LLM 离线评测。
- security：密钥和敏感配置扫描。

CI 不依赖真实 MySQL、Qdrant、Elasticsearch 或 LLM。

Dependabot 配置在 `.github/dependabot.yml`，覆盖 Python 依赖和 GitHub Actions。

## 元数据同步

元数据同步入口：

```powershell
uv run python -m app.scripts.sync_metadata --target all
```

安全预览，不写入 MySQL、Qdrant、Elasticsearch 或 Embedding 服务：

```powershell
uv run python -m app.scripts.sync_metadata --target all --dry-run
```

只同步 Qdrant 语义元数据：

```powershell
uv run python -m app.scripts.sync_metadata --target qdrant
```

只同步 Elasticsearch 字段值：

```powershell
uv run python -m app.scripts.sync_metadata --target es
```

可调参数：

- `metadata_sync.max_values_per_column`：每个字段最多同步多少个去重字段值，默认 `5000`。
- `metadata_sync.batch_size`：Qdrant upsert 和 Elasticsearch bulk 的批大小，默认 `100`。
- `--recreate-index`：显式删除并重建 ES index，默认不会删除。
- `--recreate-collections`：显式删除并重建 Qdrant collections，默认不会删除。

数据边界：

- `conf/meta_config.yaml` 是人工维护的语义定义来源，包含表、字段、指标、别名、描述和 `sync:true` 标记。
- Qdrant 只存字段/指标语义 payload 和 embedding，不保存真实订单明细。
- Elasticsearch 只存 `sync:true` 且非敏感字段的 DW `SELECT DISTINCT` 字段值，用于字段值召回。
- `security.sensitive_fields` 中命中的字段不会同步到 ES，即使配置了 `sync:true`。
- Elasticsearch 不是最终业务查询数据源；最终业务结果仍由 DW MySQL 执行 SQL 计算。
- 重复执行同步会使用稳定 ID 覆盖同一份 Qdrant point / ES document，不会因为随机 ID 产生重复数据。

同步命令会输出 JSON 摘要，例如：

```json
{
  "status": "ok",
  "columns_indexed": 25,
  "metrics_indexed": 2,
  "value_documents_indexed": 120,
  "skipped_sensitive_columns": 1,
  "truncated_columns": 0,
  "duration_ms": 1234,
  "errors": []
}
```

验证方式：

- 在 Qdrant Dashboard 查看字段和指标两个 collection 的 point 数量。
- 在 Kibana 或 ES `_count` API 查看 `app_config.es.index_name` 对应 index 的 document 数量。
- 先使用 `--dry-run` 对比预计同步规模，再执行真实同步。

## Demo 数据说明

Demo 使用 `conf/app_config.yaml` 中配置的 `db_meta.database` 和 `db_dw.database`，不再在脚本中硬编码数据库名。

Demo 数据是合成数据，不包含真实个人信息。

```powershell
uv run python -m app.scripts.bootstrap_demo --check-only
uv run python -m app.scripts.reset_demo
```

当前 bootstrap 脚本用于本地演示前置检查；只有显式传入 `--sync-metadata` 时才会复用 `sync_metadata` 执行真实元数据同步。

## 离线评测说明

`evals/` 提供 fake LLM 回归评测，默认不访问真实 LLM，也不读取生产数据库。

```powershell
uv run python -m evals.run_evaluation --smoke
```

离线评测用于 smoke regression，不代表模型在真实业务上的绝对准确率。


## 已知限制

- 只读事务和 MySQL 执行超时是应用层与数据库层的组合保护，最终仍必须使用只读数据库账号。
- 字段级权限依赖元数据质量，来源不明确时采用 fail-closed。
- SQL 成本来自 EXPLAIN 估算，不等同于真实运行成本。
- Trace 目前是轻量能力，尚未覆盖所有 node 的统一装饰器接入。
- Demo bootstrap 当前偏 smoke 检查，不是完整生产级数据初始化器。
- 离线评测只能证明基础回归链路，不证明真实模型绝对正确。

## 后续规划

- 使用 `sqlglot.optimizer.scope.build_scope` 进一步增强复杂 SQL 的字段来源分析。
- 完善真实 MySQL demo seed、Qdrant 构建和 Elasticsearch 字段值构建。
- 补充 provider-specific token price 配置。
- 增加更细粒度的 readonly session 检查。
- 增加 PR 模板和更完整的 GitHub Actions 状态说明。

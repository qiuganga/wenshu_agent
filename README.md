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

## 健康检查

```http
GET /health/live
GET /health/ready
```

`ready` 只返回依赖状态，不返回密码、DSN 或连接细节。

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

## 订单业务口径与主动澄清

默认启用 `agent.business_semantics_enabled`。规则针对本仓库的订单演示仓库，切换到其他库时请先关闭该开关。
`conf/business_semantics.yaml` 是受版本控制的业务定义；调整别名、维度或示例后需重启服务。
部署时需包含该文件。示例只使用配置中的标识符和聚合类型，不接受用户提供的 SQL。

| 指标 | 计算口径 |
| --- | --- |
| GMV / 销售额 | `SUM(fact_order.order_amount)` |
| AOV / 平均订单金额 | `AVG(fact_order.order_amount)` |
| 销量 | `SUM(fact_order.order_quantity)` |
| 订单数 | `COUNT(fact_order.order_id)`，演示库每单一行 |

维度包括地区、省份、品类、品牌、商品和会员等级。演示数据没有支付、取消或退款字段，以上口径不扣退款。

1. 提问「查询 2025 年各地区销售情况」。通过准入和提示词安全检查后，返回
   `started → result (node=clarify_query) → done`。澄清信息位于 `data.final_answer`，不查答案缓存、不调用模型或数据仓库。
2. 用新请求 ID 提交完整问题「查询 2025 年各地区销售额，按销售额从高到低排序」。澄清是无状态的，不能只回复序号。
3. 元数据合并时按字段 ID 补查定义，仅保留真实候选。规划使用业务口径；生成和修正阶段按指标、分组精确选取至多一条
   通过当前候选表列校验的示例。示例不直接执行，不写入 State。答案缓存区分目录版本、指标、分组、年度和排序。
4. SQL 通过只读和权限检查后，解析语法树检查聚合、关联键、请求分组、已识别整年条件和单指标排序方向。
   不匹配返回内部错误码 `SQL_SEMANTIC_MISMATCH` 进入原有有限次修正，校验通过后仍需数据库验证和成本检查。

规则覆盖单层聚合查询。明确要求明细、同比、环比等不适用此口径的问题沿用原流程；
命中聚合规则后，复杂 CTE、子查询或窗口 SQL 需要改写。规则不能证明任意 SQL 等价，
也不校验所有自然语言筛选条件。新增示例需对照 `conf/meta_config.yaml` 和固定数据的预期结果验证：

```bash
uv run pytest tests/unit/test_business_semantics.py tests/integration/test_business_query_flow.py -q -p no:cacheprovider
```

## 离线评测说明

`evals/` 提供 fake LLM 回归评测，默认不访问真实 LLM，也不读取生产数据库。

```powershell
uv run python -m evals.run_evaluation --smoke
```

离线评测用于 smoke regression，不代表模型在真实业务上的绝对准确率。

### 多关键词召回与排序评测

表和指标按关键词分别保留向量排名。每个关键词下同一张表只投一次票，避免宽表因列多而占优。
至少两组有效排名时，对每组去重后的名次（从 1 开始）计算 `1 / (2 + rank)`，累加后按每组均获第一的理论上限归一化。
`agent.candidate_ranking.rrf_weight` 默认 0.2，仅替换向量打分项的 20%；设为 0 即回到原最高相似度策略。
单组结果不混合。此处在应用侧融合已有 Qdrant 查询结果，不需要新索引或额外模型调用。
排序开关与融合权重参与答案缓存键计算。首次部署会冷启动缓存，旧条目按原 TTL 过期。

`app.evaluation.runner.EvaluationRunner` 与上面的 smoke 命令是不同入口。Runner 使用传入的查询服务；
传入真实服务会访问其依赖。每次评测使用新请求 ID 并绕过答案缓存，保留准入和 SQL 安全校验。
用 `expected_retrieval` 标注预期表名，用 `metadata.expected_metrics` 标注指标名。
在 LLM 重排前计算 Recall@5、MRR@5 和 nDCG@5，仅对标注了相关项的用例评分。
候选名称不写入公共 SSE。未提供结果比对证据时不报告 `result_match`。

运行可重复的模拟 A/B 检查（不访问真实数据库或付费模型）：

```bash
uv run pytest tests/integration/test_retrieval_fusion.py -q -p no:cacheprovider
```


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

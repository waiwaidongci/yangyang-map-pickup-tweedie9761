# 步道纸地图领取点印刷补给

迎溪步道协会三段巡访组的物料交接岗的纯后端工作流。巡访队出发前将纸地图交接箱送往领取点。一次巡访可能没有领图，也可能消耗多个小包，过时地图一律装满会积压，统一小包数又会在活动日断供。给印刷与巡访组提供非负补给估算、按语言及剩余箱量的整箱分派和需要现场盘点的领取点。

## 本机启动

```bash
cp .env.example .env
python3 -c 'import pathlib,secrets; p=pathlib.Path(".env"); s=p.read_text(); p.write_text(s.replace("replace-with-a-random-string-of-32-or-more-characters",secrets.token_hex(32))); p.chmod(0o600)'
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18306/healthz
curl --fail http://127.0.0.1:18306/api/workflow
```

直接访问 API 使用端口 19306，通过网关使用 18306，PostgreSQL 映射至 17806。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `yingxi-map-pickup-M08.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-map-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/trail-map-pickup-records` 定位 `yingxi-map-pickup-M08.csv`。自有批次通过 `POST /api/trail-map-pickup-records` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 复合 Poisson–Gamma Tweedie 回归 指标 `holdout_tweedie_deviance`。门槛为 ≤ 4.8，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18306/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-map-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 容量约束交接

审批通过后，`GET /api/runs/{id}/release/trail-map-refill-bundles?capacity=5` 生成本班次计划。
容量接受 0–500 的整数。容量为 0 时交接项为空，同时保留本批的需求摘要。下游可用返回的输入 SHA-256 定位源批次。

### 巡访出车前的地图补给

巡访协调员从 `yingxi-map-pickup-M08.csv` 录入领用站、语言、已报名人数、开放时长、剩余份数与活动标记。按 4 包装一交接箱，实绩以按份数换算的等价包计量，因此允许零和小数。待巡访行的实绩填零，拟合至少需要十条正补给和十条零补给。

复合 Poisson–Gamma 对应方差指数严格介于 1 与 2 的 Tweedie 回归，使用对数链接得到正的条件均值。以零/正标签分层留出四分之一，记录 Tweedie 偏差、训练平均量基线及包数 MAE。开放时长为零或均值不足半包的点不请求整箱，超出历史可见测量范围的点先盘点。

巡访物料岗在审批后提交可装箱数 `capacity`。分派按发车倒计时优先，最后一站可分配部分请求箱数，余量列在缺箱清单。回传按地图语言的交接箱数、未装箱余额和需先盘点的领取点。容量 0 保留缺箱和盘点清单，容量 5 最多装五箱。

## 补给模型换版、盘点更正与接印

印刷组评估是否把补给模型从现版（默认 `variance_power=1.5`）换到候选版（如 `1.7`）。换版门槛由 `/api/workflow` 的 `supply_switch` 给出，全部规则在 `backend/src/domain/supply_switch.py`：

1. **同一批留出记录比较**：`POST /api/supply-switch/evaluations`（analyst）提交 `dataset_id`、`current_variance_power`、`candidate_variance_power`。两版复用 `algorithm.split_holdout` 的同一确定性分层留出（种子 201、25%），返回各自的 `holdout_tweedie_deviance`、MAE、`holdout_ids` 与 `same_holdout=true`。
2. **断供站分摊与稳健门槛**：请求体可选 `inventory`：`total_demand`（当场需求总数）与每个断供站的 `stop_id`、`demand_lower`、`demand_upper`（盘点上下界），`prediction` 可省略——省略时由候选版在该批观测上拟合预测。可行分摊满足 `Σlower ≤ total ≤ Σupper`。门槛要求**存在可行分摊**且新版在**每一种**可行分摊下的 Tweedie 偏差都不高于 `4.8`；凸偏差在分摊多面体顶点取最大，服务枚举全部顶点得到精确的 `worst_deviance` 与 `worst_allocation`。`switch_allowed=true` 才允许换版。
3. **审核结论**：reviewer 用 `PUT /api/supply-switch/evaluations/{id}/decision` 写入 `switch` 或 `keep` 与 8–600 字说明；记录 `switch` 时服务端复验门槛，未过返回 409 `switch_gate_not_met`。重复提交相同结论幂等，改结论返回 409 `switch_decision_finalized`。
4. **盘点与迟到更正**：analyst 用 `POST /api/inventory-counts` 录入首版盘点（修订 1），用 `POST /api/inventory-corrections` 提交迟到更正（修订递增）。更正事务把该批次所有仍为 `pending` 的印单置为 `awaiting_revalidation`，并在响应 `affected_order_ids` 中列出；已 `accepted` 的印单不受影响，仍按接印时锁定的 `model_version`（原版）印刷。`GET /api/batches/{dataset_id}/inventory/latest` 取最新盘点，`GET /api/inventory-counts/{id}` 取明细。
5. **印单与接印**：`POST /api/print-orders`（analyst）可直接给 `items`，或给已成功的 `run_id` 由其产物记录生成印单行；创建时若已有盘点会保存门槛快照与 `validated_revision`。`POST /api/print-orders/{id}/accept`（analyst）接印，可带 `Idempotency-Key`；成功返回凭据 `id` 与 `credential_code`。
   - 接印重试（相同 `Idempotency-Key`，或对已接印单再次调用）**不新增印单/凭据**，返回首次入账的同一凭据（`replayed=true`，保留原 `created_at`）；`GET /api/print-orders/{id}/credential` 随时取回原凭据。同一幂等键用于另一张印单返回 409 `idempotency_key_conflict`。
   - 印单处于 `awaiting_revalidation`（或最新盘点修订新于印单已校验修订）时，接印先按最新盘点重算稳健门槛：通过才入账并标 `revalidated=true`；不通过返回 409 `revalidation_failed`，印单保持未接，等待下一次盘点更正。
   - 接印与盘点更正按批次获取事务级 advisory lock 串行化，状态转移用 `SELECT ... FOR UPDATE` 与条件更新，凭据表对 `print_order_id` 和 `(actor_id, idempotency_key)` 建唯一约束；`GET /api/batches/{dataset_id}/supply-ledger`（reviewer）按 `seq` 返回批次流水账，`seq` 即入账先后，并发时以先提交事务的结果为准。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `station` | 类别字符串 |
| `language` | 类别字符串 |
| `scheduled_walkers` | 0–500 |
| `trail_open_hours` | 0–24 |
| `carryover_maps` | 0–500 |
| `event_day` | 0–1 |
| `minutes_to_route` | 0–240 |
| `refill_packs` | 0–150 |
| `observed` | 0–1 |

调优字段为 `variance_power`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发使用 Python 3.11.2，容器构建时验证补丁版本。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT

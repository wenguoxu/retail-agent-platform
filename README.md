# Retail Agent Platform

基于 **LangGraph + FastAPI** 的中文电商售后与运营分析工作台。用同一批模拟订单观察顾客申请、人工审核和运营报表之间的关系。Python 3.12，默认离线可用。

## 运行

在仓库根目录用单进程启动。演示模式允许切换身份，仅限本机。不要绑定公网地址。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.lock
RETAIL_DEMO=1 python -m uvicorn retail.api:app --host 127.0.0.1 --port 8620
```

打开 [工作台](http://127.0.0.1:8620/) 或 [API 文档](http://127.0.0.1:8620/docs)。依赖锁定清单在 Linux x86_64、Python 3.12 上验证。其他平台可按 `requirements.txt` 解析依赖。

### 三分钟走完一次退货

1. 在顾客视图中选 `DEMO2026110004`，查询订单并查看退货政策。该订单是一件 199 元的办公键盘，按固定快照已签收 5 天。
2. 点“申请退货”。核对商品、金额后确认，也可直接撤回。此时订单仍为“已完成”。
3. 切换到审核员，批准或驳回。批准后订单变为“退货已申请”，没有真实资金变动。
4. 切换到运营分析，查看“售后统计”和实际 SQL。审批结果会反映在报表中。

默认使用 `var/` 存储本地数据库。设置 `RETAIL_DATA` 指向一个新的空目录即可开启另一套演示。订单快照固定为 2026-11-10，所有日期判断以此为准。

## 设计

```mermaid
flowchart LR
    UI[工作台] --> API[FastAPI 身份校验]
    API --> G[LangGraph 路由]
    G --> R[客服 · 政策检索 / 订单查询]
    G --> D[售后 · 资格与草稿]
    D --> C{顾客确认}
    C -->|同意| H{人工复核}
    H -->|批准| T[校验订单版本并提交]
    T --> DB[(SQLite 订单与审批记录)]
    DB -->|四字段快照| A[运营 · SQL 校验与执行]
    G --> A
```

- **售后**使用 LangGraph interrupt/resume 和 SQLite checkpoint。两次决策都经服务端检查角色、订单归属和状态。一个订单最多有一张活动申请，订单版本变化会使旧申请失效。只支持已完成订单的整单无理由退货。质量申诉需人工处理。
- **客服**对 39 篇中文政策执行 BM25 检索，返回前三篇来源。无模型时返回原文。已登录用户的订单只通过业务工具查询。
- **运营**用单独的内存数据库，仅复制商品、状态、金额和数量。先检查查询计划，再限制函数、读取范围和执行预算。离线支持三组固定报表，配置模型后可生成 SQLite 查询并纠错一次。用户输入不会直接作为 SQL 执行。
- **MCP**提供本地只读 stdio 服务。用 `python -m retail.mcp_server` 启动，提供 `my_order` 和 `find_policy`。演示身份固定为 buyer。Web 图直接复用同一业务层，写入只走审批接口。

### 模型与权限

如需模型增强，在启动进程前同时设置 `RETAIL_BASE_URL`（兼容 OpenAI 的 API 根地址，含版本前缀）、`RETAIL_MODEL` 和 `RETAIL_API_KEY`。模型用于模糊意图分类、从政策生成回答和 Text2SQL。配置后，问题和相关政策片段可能发往所选提供商。不要提交密钥。模型不可用时回退到本地检索和固定报表。

关闭 `RETAIL_DEMO` 后，为所需角色分别注入不同的 `RETAIL_BUYER_TOKEN`、`RETAIL_OTHER_TOKEN`、`RETAIL_REVIEWER_TOKEN`、`RETAIL_ANALYST_TOKEN`。未配置的角色默认拒绝。令牌只用于本地原型。两位模拟顾客各有十笔订单。

| 接口 | 用途 |
| --- | --- |
| `GET /health` | 查询快照日期、演示模式与模型配置状态 |
| `GET /api/workspace` | 获取当前角色可见的订单及申请 |
| `POST /api/chat` | 提交 `question` 和可选的 `order_id` |
| `POST /api/tickets/{id}/decision` | 提交 `step`（customer 或 reviewer）及布尔值 `accept` |

## 自动验证

```bash
python -m pytest -q
python -m evaluate_retrieval
```

当前离线基线使用 65 个公开检索问题。首位命中 54/65，平均 Recall@3 为 99.23%，MRR 为 0.9026。查询标签仅在评测时读取。该结果不衡量回答质量或售后任务完成率。

可选的 τ² Retail 写操作回放可独立运行。下载脚本锁定上游提交并校验文件摘要，文件留在本地。

```bash
python -m retail.vendor.prepare_assets --directory var/tau --download
python -m retail.check_tau
```

回放按每题独立的数据库快照处理参考轨迹中的写操作，检查参数和业务约束。没有调用模拟用户、模型或官方评分器，不能据此计算 Pass^k。114 个任务含 176 个参考写操作，当前有 2 次因业务规则被拒绝。详见本地 `var/tau/replay.json`。不要将参考动作和评分标签注入对话。

## 边界与来源

当前版本是单进程、单商店的模拟环境。未接入真实支付、物流、生产认证或多租户。教学数仓的流程已适配到共享订单表，未部署独立数仓。上游代码、数据的版本和修改范围见 [NOTICE.md](NOTICE.md)。

# 来源与改动

本项目保留上游的署名和许可证。新编排代码把各模块接入共享的模拟订单、审批状态机与只读报表。以下许可证分别适用于相应上游材料。

| 项目与版本 | 本仓库使用范围 | 上游许可 |
| --- | --- | --- |
| [Enterprise Support Agent V2](https://github.com/KaelLee335/enterprise-support-agent-v2/tree/9608c3718802f5b2ea0370f82e56a986db860a4d) | `retail/vendor/eligibility.py` 保留资格计算，裁去后续回答措辞函数。`data/orders.json` 来自 `data/seed/v1_orders.json`，本地加载时分配演示身份。 | [MIT](licenses/KaelLee335.txt) |
| [OrderWeave](https://github.com/zaughterCoding/OrderWeave/tree/6d4f146323837eb95ced710c6d880f735bdb2746) | `retail/vendor/retail_domain.py` 与 `prepare_assets.py`，保留上游操作语义及资源校验。平台业务仅调用整单退货，其余写操作仅用于独立回放。 | [MIT](licenses/OrderWeave.txt) |
| [τ²-bench](https://github.com/sierra-research/tau2-bench/tree/fc0055dc4e0a316c3f83133267fbd6faaa770992) | OrderWeave 的零售领域规则来源。官方数据可选下载，未随仓库分发。 | [MIT](licenses/tau2-bench.txt) |
| [Adaptive-RAG](https://github.com/JEen-wang/Adaptive-rag/tree/2a12a62382a8c3ec033fa9a5b19b9b23b8780ab8) | `knowledge/` 中的政策示例和 `eval/dataset/rag_eval.jsonl` 中的检索题。 | [MIT](licenses/Adaptive-RAG.txt) |
| [Shopkeeper Agent](https://github.com/didilili/shopkeeper-agent/tree/5f9ec8d85e0620264b14ef8d1182f7d4d7793a8e) | 参考生成、校验、纠错与执行的流程。重新实现 SQLite 只读统计和可选的模型调用，未复制 MySQL 数仓。 | [MIT](licenses/Shopkeeper.txt) |

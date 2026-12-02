# 业务接口与发布契约

`POST /lunch` 接收对象。`text` 为查询内容，`context` 包含业务参数，`limit` 限制返回条数。
`session` 与正整数 `turn` 必须一起出现。只有运营角色可以显式回放 `at`。时间为 UTC Unix 秒，区间左闭右开。
请求中的角色字段不参与授权。HTTP 角色由凭证分配，CLI 的 `--role` 由已获本地数据库访问权限的操作员传入。

`GET /healthz` 返回健康状态和当前发布游标。`GET /routes` 列出所有路由。
`POST /lunch/batch` 接收最多 30 个无会话请求，返回逐条结果与汇总。
`POST /lunch/inspect` 返回查询归一、来源、许可过滤、召回和排序的统计，需要运营角色。

## 履约去向

同一档口可以发布多种交接方式（例如末班送上门、家属到店代领）。服务为每个入选档口解析出全部去向，
在 `context` 中读取券面收餐时限 `collect_before`、自付预算 `budget_cents` 与券面上限
（`voucher_cap_cents` 总额，或 `voucher_cap_per_portion_cents` 每份额；也可写在档案 `meta` 上）。
每条去向的补贴、价格、就绪时间、可售份数可写在 `meta.handoff_options` 列表中，也可写在
`channels` 配合 `subsidy_by_channel` / `price_by_channel` / `ready_by_channel` 映射中。

- 去向的 `ready_at` 必须严格早于收餐时限；等于收餐时限记为 `handoff-at-collection-deadline`，不签出。
- 代领权限默认关闭。只有请求 `context.proxy_pickup`（或等价字段）、角色或去向自带
  `proxy_pickup: true` 显式开通时才允许代领去向，否则记为 `proxy-pickup-not-permitted`。
- 自付金额按该去向自己的补贴计算：`(price − subsidy) × requested`。超出券面上限的去向记为
  `self-pay-exceeds-voucher-cap`，不得签出。
- 多个可行去向时取最早就绪的一条；就绪时间相同时优先送上门。
- 同一档口所有去向都被拒绝时不签出该档口；全部档口都不可行时回执 `status` 为 `manual-review`，
  `details.refused_destinations` 记录各原因计数，`items[].destination_evidence` 保留每个去向的
  判断依据（`alternatives`、`refusals`、`self_pay_cents`、`self_pay_cap_cents`、`handoff_deadline`）。

## 发布与回滚

`POST /publications` 需要 `expected_cursor`、`effective` 和 `patch`。
`records` 用于全量档案，`changes` 接收包含 `action`、`id`、`at` 的记录级事件。`upsert` 另带 `record`。
档案记录需要 `id`、`label`，可带 `begin`、`until`、`updated`、`text`、`tags`、`roles` 与 `meta`。
发布游标单调递增。SQLite 事务并发比较当前游标。冲突返回 409，运营员可查看 `GET /versions` 后重提。
回滚请求提供 `expected_cursor`、`generation`、`effective`。回滚产生新游标，保留中间发布历史。
回执包含游标、来源摘要、原因码、匹配证据和实际业务行动。需要转人工时 `status` 为 `manual-review`。

## 身份与部署

`OPERATOR_KEY` 提供运营密钥。`READER_KEYS` 为 JSON 对象，键是读取密钥，值形如 `{"id":"reader-01","roles":["membership"]}`。
`--sample` 会加载演示角色和固定时钟，供本机操作。服务接收最大 512 KB 的请求体。持久化文件启用 SQLite WAL。
具体的档案字段、查询、变更与业务状态可以查看本工程自带的数据文件。

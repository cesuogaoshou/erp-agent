# 采购样板 API 契约

接口覆盖请购读取、报价录入与核验、草稿和审批。接口统一使用 `/api` 前缀。业务操作者从服务端身份上下文取得。所有金额使用整数分，时间使用带时区的 ISO 8601 字符串。

## 登录与活动

- `GET /api/auth/config` 返回 `demo_mode`，工作台据此选择登录界面或本地演示模式。
- 账号模式下，`POST /api/auth/login` 接收 `username` 和 `password`，成功返回 `token` 和 `actor`，凭据错误返回 `401`。
- 登录后的请求携带 `Authorization: Bearer <token>`。`GET /api/auth/me` 返回当前身份，`GET /api/activities` 返回可访问的活动列表。列表项的 `id` 用作请购 ID。
- `POST /api/auth/logout` 撤销当前会话。过期或已撤销的会话返回 `401`。访问其他活动的业务资源返回 `404`，同活动内缺少操作权限返回 `403`。

| 接口 | 输入 | 输出 |
| --- | --- | --- |
| `GET /api/requisitions/{id}` | 请购 ID | 请购状态、预算、原始物料清单和最晚到货时间。 |
| `POST /api/requisitions/{id}/quotes` | 商家名、首条原始报价消息 | 报价 ID、原始消息 ID、当前报价状态。 |
| `POST /api/quotes/{id}/messages` | 新增的原始报价消息 | 消息 ID。 |
| `POST /api/quotes/{id}/versions` | 人工录入的整份报价字段、字段对应的原始消息 ID | 报价版本 ID、确认状态、逐项与整单核验结果。字段缺失或冲突时保留待确认。 |
| `GET /api/requisitions/{id}/evaluations` | 请购 ID | 各商家的最新核验结论、原因、实际采购数量、金额及字段出处。 |

报价版本按请购行记录单价、可供量、包装方式及倍数、承诺到货时间。运费在报价版本头部记录。未知字段用 `null` 表示。核验结论定义为 `feasible`、`infeasible`、`needs_confirmation`。额度、包装与交期等按业务原因返回，便于界面定位。

## 报价请求字段

- 创建报价传入 `vendor`、`message`，追加消息只传 `message`。同一请购内商家名称唯一。读核验结果时同时返回原始消息。
- 创建报价版本传入 `lines`，用请购行 ID 作键。每行支持 `unit_price`、`available_quantity`、`package_multiple`、`arrival_at` 和 `sources`。按单件出售时包装倍数为 1。单价和可供量均以请购单位为基准。
- `sources` 将字段名映射到原始消息 ID。头部的 `freight_source` 指向运费依据。确认时，已填写的字段须关联同一商家报价的消息。
- `confirmed` 表示采购员提交人工核对声明，`accept_extra` 表示接受本版本计算出的加购量，默认均为 false。返回的 `confirmed` 表示全部必需字段和确认事项已满足。方案仍可能因迟到或超预算不可行。
- 核验结果含 `subtotal`、`freight`、`total` 和 `budget_difference`。预算差额为预算减去总价，负数表示超出。确定违背硬约束时为不可行，仍会列出缺项。
- 本地演示使用固定身份头 `Authorization: Bearer campus-buyer`、`Bearer campus-approver` 或 `Bearer campus-warehouse`。只有请购单采购员可以录入或确认报价，负责人审批，库房人员办理库存出入。

请购、报价或草稿不存在返回 `404`，身份缺失返回 `401`，角色不足返回 `403`，无效请求字段返回 `422`，冲突状态返回 `409`。业务错误包含稳定错误码和可读说明。

## 报价预填

模型分支要求包装建议的引用片段明确支持其出售方式或包装数量。模型省略字段时，只从最后一条原始消息中规则可提取的明确字段补齐。显式的 `null` 保持待确认，不从旧消息回填。响应的 `rule_fallback_fields` 列出补齐的字段，每条 `changes` 另含布尔值 `rule_fallback`，用于标记其来源。

响应另含 `baseline_version_id`（最近一次由采购员声明已核对的报价版本，首次为 `null`）及 `changes`。每项含 `field`、`previous`、`suggested`、`status`、`excerpt`、`message_id`。状态为 `added`、`changed`、`unchanged` 或 `needs_confirmation`。建议缺失时显示待确认。预填若识别到取消或冲突，待确认行也会显示原文片段及消息 ID，两者在没有可验证片段时均为空。旧值作为核对参考，由采购员决定录入内容。

报价预填使用 `POST /api/quotes/{id}/prefill`，采购员传入 `method` 为 `rule` 或 `model`。返回可编辑的 `suggestion` 和按字段映射的原文片段 `evidence`。后端核对片段确实位于所引用的报价消息中，片段能否支持建议值由采购员核对。建议默认未确认且未接受加购，保存仍走既有报价版本接口。无模型配置或调用失败时返回 `503 model_unavailable`。原文总量超过 32,000 字符时返回 `422 prefill_input_too_large`。

## 草稿、提交与审批

| 接口 | 请求 | 响应 |
| --- | --- | --- |
| `POST /api/requisitions/{id}/drafts` | 采购员提供 `quote_id`、`quote_version_id` | `201`，创建可行报价对应的草稿。 |
| `GET /api/drafts/{id}` | 任一演示身份 | 当前草稿状态和 `submission_id`，以及按提交顺序排列的 `submissions`。 |
| `GET /api/requisitions/{id}/drafts` | 任一演示身份 | 该请购单的草稿列表，包含 `id`、`quote_id`、`vendor`、`status`、`quote_version_id`、`submission_id`。 |
| `POST /api/drafts/{id}/submit` | 采购员提供刚核对的 `quote_version_id` | `200`，返回待审批状态、提交 ID 和快照。 |
| `POST /api/drafts/{id}/abandon` | 采购员操作处于需重新核验的草稿 | `200`，状态变为 `abandoned`。 |
| `POST /api/drafts/{id}/decision` | 负责人提供 `submission_id` 和 `decision`（`approved` 或 `rejected`），驳回时提供非空 `reason` | `200`，返回终态和对应提交 ID。 |

草稿状态为 `draft`、`pending`、`needs_recheck`、`abandoned`、`approved` 或 `rejected`。快照保存采购清单、金额、到货条件、加购确认和引用的原始消息。历史审批记录包含操作者、时间和驳回原因。

报价核验列表返回最新录入版本 `version_id` 及最近一次由采购员声明已核对的版本 `latest_confirmed_version_id`。后者的金额、结论和字段依据随 `confirmed_evaluation` 返回。对应版本不存在时字段为 `null`。最近核对版本仍须通过可行性规则才能提交。草稿列表的不适用提交 ID 为 `null`，确认和审批以详情快照为准。

追加报价消息或保存未核对提取结果可用于继续整理。提交始终针对最近一次声明已人工核对的报价版本，并再次核验可行性。采购员确认新的关键条件时，现有待审批状态转为 `needs_recheck`。同一请购已有待审批方案时返回 `pending_draft_exists`。旧版本审批返回 `approval_conflict`，客户端应重新读取草稿。
## 模型报价后台任务

- `POST /api/quotes/{id}/prefill-jobs` 接收空对象并返回 `202` 与 `{job}`。输入未变时复用排队、运行中或成功的任务，失败后再次提交创建重试任务。
- `GET /api/quotes/{id}/prefill-jobs` 读取最新任务。对象包含 `id`、`status`、`error`。状态为 `queued`、`running`、`succeeded`、`failed` 或 `stale`。
- `GET /api/quotes/{id}/prefill-jobs/{job_id}` 在结果仍有效且已完成时返回 `job.result`，字段结构与同步预填相同。
- 使用模型任务结果保存核对版本时，报价版本请求另带 `prefill_job_id`。报价已变化、任务不属于该报价或任务未成功时，返回冲突。

## 交期变更影响

本地演示身份均可访问，数据范围为校园请购 `REQ-001`。

- `GET /api/requisitions/{id}/delivery-impact/scenarios` 返回快照选项 `scenarios` 和可编辑的示例分批承诺 `commitments`。
- `POST /api/requisitions/{id}/delivery-impact/extract` 接收 `text`（最多 8,000 字符）和 `method`（`rule` 或 `model`）。返回 `lines`，每行包含 `line_id`、`status`、`evidence` 和 `batches`。批次包含 `quantity`、`arrival_at` 和 `evidence`。状态为 `proposed`、`unchanged` 或 `needs_confirmation`。到货未知时返回 `null`，提取不产生物理批次编号。模型不可用时返回 `503 model_unavailable`。
- `POST /api/requisitions/{id}/delivery-impact` 使用请求体 `{scenario, commitments}` 做只读试算。每个批次包含 `line_id`、`batch_id`、`quantity`、`arrival_at`、`evidence` 和 `matches_spec`（默认 true）。到货未知传 `null`。同一物理批次使用同一编号。
- 响应按请购行返回需求量、预计可用量、待确认量、缺口、待确认批次全部按期到达时的假设缺口，以及每笔供给的计入、预留、排除原因和依据。批次冲突和请购行缺失返回 `422`。

## 采购收货台账

- `GET /api/requisitions/{id}/fulfillment` 供演示身份读取。未批准时返回 `{plan: null, lines: [], receipts: []}`。
- `POST /api/requisitions/{id}/fulfillment/receipts` 由该请购单的采购员提交 `{submission_id, line_id, receipt_ref, quantity}`。成功或同一请求重试时返回当前完整台账。
- `plan` 包含获批的 `submission_id`、`vendor` 和 `status`。状态为 `awaiting_receipt`、`partial` 或 `received`。
- `lines` 包含 `line_id`、`name`、`unit`、`ordered_quantity`、`received_quantity`、`remaining_quantity` 与 `promised_arrival_at`。`receipts` 按登记顺序返回 `receipt_ref`、`line_id`、`quantity` 和 `recorded_at`。
- 未批准、提交版本不符、凭据已用于另一笔登记或数量超过未收数量时，需读取当前台账并核对后再提交。

## 校园库房

- `GET /api/requisitions/{id}/warehouse` 返回 `lines`、`pending` 和 `movements`。无获批方案时返回三个空数组。
- `lines` 每行包含 `line_id`、`name`、`unit`、`received_quantity`、`stocked_quantity`、`issued_quantity`、`available_quantity`。待入库 `pending` 含 `receipt_ref`、`line_id`、`quantity`。
- `POST /api/requisitions/{id}/warehouse/stock-in` 由库房人员提供 `{receipt_ref}`，按已验收数量整笔入库。
- `POST /api/requisitions/{id}/warehouse/issues` 由库房人员提供 `{issue_ref, line_id, quantity, recipient}` 登记活动组领用。可领不足或领用凭据内容冲突返回 `409`。
- 写入成功或同内容重试后返回当前库存台账。流水 `movements` 含 `kind`（`in` 或 `out`）、`reference`、`line_id`、`quantity`、`recorded_at` 和 `recipient`。入库的 `recipient` 为 `null`。
- `POST /api/requisitions/{id}/warehouse/adjustments` 由库房人员提供 `{adjustment_ref, issue_ref, kind, quantity, reason}`，按原领用凭据登记退回（`return`）或整笔错录冲销（`void`）。调整凭据与同一内容可安全重试，调整量或状态冲突返回 `409`。
- 台账的 `adjustments` 含 `adjustment_ref`、`issue_ref`、`kind`、`line_id`、`quantity`、`reason` 和 `recorded_at`。`issued_quantity` 返回扣除退回和冲销后的净领用量，`movements` 仍展示原始出入库记录。

## 供应商收货异常

- `GET /api/requisitions/{id}/supplier-exceptions` 返回获批 `submission_id`、物料行 `lines`、异常 `exceptions` 和未关联收货凭据 `available_receipts`。未获批时提交号为 `null`，列表为空。
- 采购员向该路径 POST `{submission_id, exception_ref, line_id, kind, quantity, note}`，异常类型为 `shortage` 或 `damage`。同一获批提交中相同凭据及内容可以重试。
- 采购员向该路径的 `/replacements` POST `{submission_id, exception_ref, receipt_ref}`，将一次已验收收货关联至对应异常。
- 异常的 `remaining_quantity` 扣除已关联的补发量，`eligible_receipt_refs` 列出当前可关联的收货凭据编号。物料行的 `remaining_quantity` 来自收货台账。关联请求返回更新后的台账，实收与库存只在各自原接口记账。


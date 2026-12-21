# ERP Agent

面向 ERP 业务的 AI 辅助系统。第一期从采购开始，用校园比赛物料采购验证从请购、报价核对到方案审批的流程。

从[项目索引](docs/PROJECT_INDEX.md)查阅业务背景、需求和验收用例。

## 本地运行

使用 Docker Desktop 时，在项目根目录的 PowerShell 中执行下列命令。首次启动空库时，为六个账号分别输入不同的密码，每个密码 12–256 个字符。

```powershell
$bootstrapPasswords = @{}
foreach ($account in 'buyer-a', 'approver-a', 'warehouse-a', 'buyer-b', 'approver-b', 'warehouse-b') {
    $credential = [pscredential]::new($account, (Read-Host "Password for $account" -AsSecureString))
    $bootstrapPasswords[$account] = $credential.GetNetworkCredential().Password
}
$env:ERP_ACCOUNT_BOOTSTRAP_PASSWORDS = $bootstrapPasswords | ConvertTo-Json -Compress
try {
    docker compose up --build -d --wait
} finally {
    Remove-Item Env:ERP_ACCOUNT_BOOTSTRAP_PASSWORDS
    Remove-Variable bootstrapPasswords, credential
}
```

打开 `http://127.0.0.1:18180/`。A 组账号进入 `REQ-001`，B 组账号进入 `REQ-002`。使用同组采购员录入核对报价并提交，负责人批准，采购员登记收货，库房人员入库。规则预填和人工录入可在无模型配置时使用。重复启动已有数据库时直接运行 Compose 命令。端口冲突时可在同一终端设置 `ERP_WEB_PORT`、`ERP_API_A_PORT` 和 `ERP_API_B_PORT`。 [Compose 运行与验收](docs/DEPLOYMENT_ACCEPTANCE.md)

### SQLite 演示

在项目根目录使用 Python 3.12 或 3.13：

```powershell
python -m pip install -r requirements.txt
python -m alembic upgrade head
python -m backend.seed
python -m uvicorn backend.main:app
```

在另一个终端进入 `frontend/`，使用 Node.js 22.12 或更高的 22.x 版本运行：

```powershell
npm.cmd ci
npm.cmd run dev
```

打开 Vite 终端显示的本地地址。种子创建请购单 `REQ-001`，可在界面选择采购员、负责人或库房人员身份。前端默认将 API 请求转到 `http://127.0.0.1:8000`。如需不同端口，在启动 Vite 前设置 `ERP_API_TARGET`。

后端接口文档位于 `http://127.0.0.1:8000/docs`。后端测试用 `python -m pytest -q`，使用临时数据库。前端构建用 `npm.cmd run build`。

### MySQL 本地集成

SQLite 是默认的本地演示库。也可为项目准备一个独立的 MySQL 8.4 空库，通过环境变量 `ERP_DATABASE_URL` 注入 `mysql+pymysql` 连接字符串。使用项目自己的库账号，连接信息保留在本地环境中。

在同一个终端设置连接后，依次运行 `python -m alembic upgrade head`、`python -m backend.seed` 和 `python -m uvicorn backend.main:app`。Alembic 与应用使用同一个连接设置。种子创建示例请购；已有 SQLite 记录仍保留在 SQLite 库中。 [MySQL 集成验收](docs/MYSQL_ACCEPTANCE.md)

## 报价预填

报价卡片提供规则预填和模型预填，结果进入同一个核对表单。默认复用旧 ERP 的环境变量 `OPENAI_BASE_URL`、`OPENAI_MODEL_USER`（其次为 `OPENAI_MODEL`）和 `OPENAI_API_KEY`，项目目录无需另存密钥。若需为本项目使用独立配置，设置 `ERP_MODEL_URL`、`ERP_MODEL_NAME` 和服务要求的 `ERP_MODEL_KEY`，整组独立配置优先。模型地址可以是 API 基址或完整的 Chat Completions 地址。点击模型预填时，当前报价原文会发送到配置的模型服务。请使用允许发送的样例。

工作台的模型预填由独立 worker 执行。先升级数据库，再另开终端从项目根目录运行 `python -m backend.prefill_worker`。该终端与 API 需要指向同一数据库，worker 读取模型配置。页面可以查看进度并在完成后打开核对。规则预填和手工录入直接在工作台使用。 [后台任务验收](docs/PREFILL_JOBS_ACCEPTANCE.md)

在项目根目录用 `python -m backend.benchmark_prefill --method rule` 复跑规则基线。配置模型后可将方法改为 `model`。对照指标和人工录入验收见[预填验收](docs/QUOTE_PREFILL_ACCEPTANCE.md)。

## 交期变更影响

在工作台打开「交期变更影响」，载入模拟计划，可手工修改，也可粘贴商家原文用规则提取分批建议。应用建议后核对每行计划，并填写实际批次编号。选择模拟供给快照，试算截止前缺口。使用 `python -B -m scripts.compare_delivery_extraction --method expanded_rule` 验证工作台的规则，使用 `--method all` 可同时比较基础规则和已配置的模型。[交期验证结果](docs/DELIVERY_IMPACT_RESULTS.md)

## 采购收货

获批后在收货台账查看采购数量和承诺到货时间。采购员按物料填写收货凭据编号及本批验收合格数量，负责人可查看进度和历史。已有本地数据库需执行上述升级命令以创建台账。[验收样例](docs/FULFILLMENT_ACCEPTANCE.md)

## 校园库房

采购员收货后，切换为库房人员，在库房台账按收货凭据入库。活动组签领时，由库房人员登记领用编号、物料、领用人和数量。采购员和负责人可查看台账。 [入库与领用验收](docs/WAREHOUSE_ACCEPTANCE.md)

活动组实际退回后，库房人员可按原领用凭据登记退回。整笔错录且货物未交付时，可按原凭据办理冲销。两种操作均保留原始流水。

## 供应商收货异常

采购员可记录已核实的少发或破损。补发合格后先登记收货，再在异常区关联该收货凭据。 [验收样例](docs/SUPPLIER_EXCEPTIONS_ACCEPTANCE.md)

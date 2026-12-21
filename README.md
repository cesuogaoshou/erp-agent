# 校园采购工作台

一套可本地运行的采购流程样板。以校园比赛物料为例，采购员把商家消息整理为结构化报价，负责人审批，库房人员按收货凭据入库。系统保留报价原文、审批时的方案和库存流水，便于核对每一步的依据。

**Python · FastAPI · SQLAlchemy · Alembic · MySQL / SQLite · Redis · Vue 3 · Docker Compose**

## 业务流程

**请购 → 报价核对 → 审批 → 分批收货 → 入库 → 领用与退回**

| 角色 | 工作台中的操作 |
| --- | --- |
| 采购员 | 录入报价原文，手工填写或预填单价、供货量与交期，核对后检查预算、包装与到货条件，再提交审批。获批后登记分批收货，也可记录少发、破损和补发。 |
| 负责人 | 核对提交时保存的报价版本和方案快照，批准或驳回。 |
| 库房人员 | 按收货凭据入库，登记活动组领用、退回和错录冲销。 |

报价预填提供规则和模型两条路径。模型建议进入人工核对表单，审批与库存写入由后端规则和对应角色的操作决定。示例提供两组活动账号。整单采购以一家商家供齐为前提，交期试算使用第一组活动的模拟快照。

## 架构

```mermaid
flowchart LR
    UI["Vue 工作台"] --> Web["Nginx"]
    Web --> A["FastAPI 实例 A"]
    Web --> B["FastAPI 实例 B"]
    A & B --> DB[("MySQL 业务数据、会话与任务")]
    A & B --> Redis[("Redis 模型任务共享配额")]
    Worker["报价预填 Worker"] --> DB
    Worker --> Model["可选模型 API"]
```

- **审批与库存**。MySQL 事务先锁定请购单，再校验状态和版本。数据库唯一约束限制同一请购最多一份待审批草稿，重复提交同一收货凭据的入库操作时复用已有记录。
- **任务恢复**。预填任务持久化到 MySQL。Worker 领取时写入租约和领取令牌，超时后任务可被重新领取，迟到的 Worker 无法覆盖新结果。两个 API 实例通过 Redis 共享新任务提交配额。
- **权限隔离**。API 从服务端会话解析身份和角色，再检查业务资源所属的活动。两个 API 实例共享会话和成员记录。

## 本地运行

### Docker Compose

从 GitHub 克隆仓库，在项目根目录运行。需要 Docker 和 Compose v2。以下首次初始化示例使用 PowerShell，输入六个不同的密码，每个 12–256 个字符。

```powershell
git clone https://github.com/cesuogaoshou/erp-agent.git
cd erp-agent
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

打开 [采购工作台](http://127.0.0.1:18180/)。以后使用原账号密码，直接运行 `docker compose up -d --wait` 即可。停止服务用 `docker compose down`，命名卷会保留。若端口冲突，可设置 `ERP_WEB_PORT`、`ERP_API_A_PORT` 和 `ERP_API_B_PORT`。默认配置用于回环地址上的本地演示。

### 按角色走一遍

1. 用 `buyer-a` 登录 `REQ-001`，录入商家报价。选择规则预填或人工录入，核对原文并生成草稿，提交审批。
2. 用 `approver-a` 查看草稿和方案快照，批准方案。
3. 用 `buyer-a` 登记收货凭据及合格数量。切换 `warehouse-a`，按凭据入库并查看库存。
4. 用 B 组账号对 `REQ-002` 重走流程，核对两组业务数据各自独立。

直接可用的报价原文、金额和验收结果见[演示用例](docs/FREEZE_ACCEPTANCE.md#演示复现)。

### SQLite 开发模式与可选模型

使用 Python 3.12 或 3.13，在项目根目录运行：

```powershell
python -m pip install -r requirements.txt
python -m alembic upgrade head
python -m backend.seed
python -m uvicorn backend.main:app
```

另开终端进入 `frontend/`，使用 Node.js 22.12 或更高的 22.x 版本，执行 `npm.cmd ci` 和 `npm.cmd run dev`。打开 Vite 打印的地址，可切换种子请购单的演示角色。API 文档位于 [本地 Swagger UI](http://127.0.0.1:8000/docs)。

模型预填可通过环境变量 `ERP_MODEL_URL`、`ERP_MODEL_NAME` 和服务要求的 `ERP_MODEL_KEY` 启用，报价原文会发到配置的模型服务。直接运行 SQLite 模式时，在同一数据库配置下另起 `python -m backend.prefill_worker`。完整的部署设置见 [Compose 部署说明](docs/DEPLOYMENT_ACCEPTANCE.md)。

## 验收与文档

- **真实部署**。从空 MySQL 卷启动 Compose，Chrome 使用六个账号完成两组报价到入库，核对活动隔离、错角色审批拒绝和重复入库。见 [冻结验收](docs/FREEZE_ACCEPTANCE.md)。
- **回归测试**。冻结轮共 78 项通过，含 3 项 MySQL 专项。默认使用临时 SQLite，运行 `python -m pytest -q`。专项需要[独立 MySQL 环境](docs/MYSQL_ACCEPTANCE.md)。
- **深入阅读**。[业务规则](docs/REQUIREMENTS.md) · [架构](docs/ARCHITECTURE.md) · [API 契约](docs/API.md) · [项目索引](docs/PROJECT_INDEX.md)

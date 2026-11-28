# 岩土工程勘察数据管理系统

岩土工程师、钻探技师和试验员共同管理勘察钻孔数据，记录岩土样品试验结果，核验地层分层后按勘察规范编制报告。

这是一个前后端分离的管理平台：前端 Vue 3 + Vite + TypeScript，后端 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 项目登记 | `project_register` | 勘察项目 | 项目编号、项目名称、工程地点 |
| 钻孔记录 | `borehole_record` | 钻孔档案 | 钻孔编号、所属项目、钻孔深度 |
| 地层划分 | `stratum_layer` | 地层记录 | 所属钻孔、层序编号、层底深度 |
| 土样采集 | `soil_sample` | 土样档案 | 样品编号、取样钻孔、取样深度 |
| 室内试验 | `lab_test` | 试验记录 | 试验编号、样品编号、试验项目 |
| 原位测试 | `in_situ_test` | 测试记录 | 测试编号、测试钻孔、测试类型 |
| 岩样鉴定 | `rock_sample` | 岩样档案 | 岩样编号、取样钻孔、岩石名称 |
| 水文观测 | `groundwater_obs` | 水文记录 | 钻孔编号、初见水位、稳定水位 |
| 钻探日志 | `drilling_log` | 钻探记录 | 钻孔编号、钻进回次、进尺深度 |
| 测绘布点 | `survey_point` | 测点档案 | 测点编号、所属项目、坐标X |
| 剖面图编绘 | `profile_section` | 剖面资料 | 剖面编号、所属项目、剖面起点 |
| 承载力分析 | `bearing_capacity` | 分析结果 | 分析对象、持力层深度、承载力特征值 |
| 物探测试 | `seismic_survey` | 物探数据 | 测线编号、测试方法、测线长度 |
| 参数统计 | `parameter_stat` | 统计成果 | 统计范围、参数名称、样本数量 |
| 勘察报告 | `survey_report` | 报告编制 | 报告编号、所属项目、报告章节 |
| 质量审查 | `quality_check` | 审查记录 | 审查对象、审查类型、审查标准 |
| 仪器标定 | `equipment_calib` | 标定记录 | 仪器名称、仪器编号、标定日期 |
| 数据归档 | `data_archive` | 归档档案 | 归档对象、归档类型、数据量 |

## 钻孔终孔与末轮日志审阅的交接

一次交接只绑定一个钻孔的**最后一个钻进回次**，钻探日志的末轮审阅与钻孔终孔
共用同一张交接回执：

- `确认终孔` 按本孔（不是本项目）的末轮班报签发「终孔完成回执」，回执里带
  钻孔编号、最后回次、班报 id 和交接编号；不会签同项目其他钻孔的班报。
- 末轮班报 `审阅通过` 时签发「审阅回执」，与终孔回执引用同一班报。值班员从
  `审阅通过` 入口继续交接时，可以带回终孔回执（`receipt` / `receipt_id` /
  `handover_id`），服务端据此确认是同一回次。
- 重复请求（断线重试、并发重试）是幂等的：回执编号与结果确定，不会多记一轮
  已审阅班报。可带 `request_id` 或 `Idempotency-Key` 头做重试去重。
- 已封孔钻孔、早于本轮的已审阅班报保持原状态，不参与本轮交接。
- 普通终孔/审阅（不带回执）的输入输出与原来一致，原有动作入口继续可用。

### 交接接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/borehole_record/{id}/actions` | `{"action": "确认终孔"}`，响应多出 `receipt`/`handover`/`completed` |
| POST | `/api/borehole_record/{id}/finalize` | 确认终孔的显式入口，载荷同上 |
| POST | `/api/drilling_log/{id}/actions` | `{"action": "审阅通过"}`，可附 `receipt`/`receipt_id`/`handover_id` |
| POST | `/api/drilling_log/{id}/review` | 审阅通过的显式入口 |
| GET | `/api/handover?borehole=ZK-A1` | 交接清单，可按钻孔/项目/状态过滤 |
| GET | `/api/handover/{交接编号或回执编号}` | 回查这次交接是否完成 |
| GET | `/api/borehole_record/{id}/handover` | 从钻孔档案回查交接 |
| GET | `/api/drilling_log/{id}/handover` | 从班报回查交接 |

回执编号是确定的：终孔回执 `ZKH-<钻孔id>-<班报id>`，审阅回执
`SYH-<班报id>`，交接编号 `HJ-<钻孔id>-<班报id>`。交接记录以
`交接`、`终孔回执`/`审阅回执`、`交接编号` 的形式挂在钻孔档案和钻探记录上，
直接查询这两类记录也能看到。

## 约定

- 全部模块共享前端工作台和一套资源路由。各模块的业务规则位于 `backend/app/services/`。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`；
  动作结果按需附带 `receipt`/`handover`/`completed`/`idempotent`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

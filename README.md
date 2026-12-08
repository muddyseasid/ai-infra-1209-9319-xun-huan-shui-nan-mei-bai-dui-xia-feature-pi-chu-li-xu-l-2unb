> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 循环水南美白对虾特征桥接与溶氧断连兜底引擎 (`ras_shrimp_feats`)

面向循环水养殖车间（RAS）南美白对虾（*Litopenaeus vannamei*）投喂推荐场景的在线特征工程服务，基于 **Python 3.11 纯标准库**构建（零第三方运行时依赖）。核心解决跨代氨氮/溶氧特征契约演进兼容、未来偷料氨氮波动防穿越、溶氧探头断连三级兜底与批不变特征帧打包问题。

## 目录结构

- `src/ras_shrimp_feats/pond_stream_guard/`：严格点时间（Point-in-Time）特征流过滤，阻断 `event_ts >= decision_ts` 的投喂后氨氮升高穿越。
- `src/ras_shrimp_feats/ammonia_schema_bridge/`：`v1/v2/v3` 氨氮/溶氧跨代契约转换（含 Weiss 饱和溶氧与 Emerson 游离氨平衡）及衍生特征 DAG 环检测。
- `src/ras_shrimp_feats/dissolved_welford_stat/`：Welford 单趟在线均值与方差计算，避免大常数偏移下的灾难性抵消与零方差除零。
- `src/ras_shrimp_feats/probe_outage_mux/`：三级溶氧探头断连多路复用（光学溶氧探头 -> 生物滤池回水探头 -> 池龄历史基线曲线）及 Helmholtz 自由能 OOD 缺氧拒识。
- `src/ras_shrimp_feats/feed_batch_pack/`：批不变投喂特征帧打包与多料斗最大余额配额守恒。
- `src/ras_shrimp_feats/ras_feat_vault/`：基于 SQLite WAL `BEGIN IMMEDIATE` 乐观锁的特征契约发布/回滚与 `config_hash` 缓存失效广播。
- `src/ras_shrimp_feats/pond_rule_router/`：逐池规则换版路由（系统决定每个虾池何时换版）、两代氨氮仪表混报的逐事件代际识别，以及特征帧的单版本钉扎（一帧只用一版规则，含回滚钉扎）。
- `src/ras_shrimp_feats/frame_build_guard/`：换版高峰单核构帧的 P99 时延与峰值内存 1.2 倍预算护栏（`tracemalloc` 采样 + 最近秩 P99）。
- `src/ras_shrimp_feats/shrimp_feat_audit/`：SHA-256 哈希链特征溯源账本、篡改核验与原子 JSON 导出。
- `src/ras_shrimp_feats/ras_drift_eval/`：离线 PSI 漂移检测、断连兜底覆盖率统计及空切片/全负切片安全评估。

## 混报与逐池换版语义

- **两代仪表混报**：同一虾池窗口内可同时收到一代（`do_pct_sat` 百分比饱和、未做盐度校正的 TAN）与二代（`do_probe_mg_l` 直读探头、盐度校正 TAN）报文。`pond_rule_router` 按物理字段形态逐事件识别代际，帧内每个事件以各自代际桥接；混报帧中的某代事件与等值单代帧的同事件在 TAN/NH3/DO/投喂建议上严格一致。
- **一帧一版规则**：`build_feeding_frame` 在处理任何事件前先解析唯一规则版本（逐池滚动计划 / 帧级 `contract_version` 覆盖 / 当前激活契约），并以帧内独立、钉扎到该 `config_hash` 的桥接器与多路复用器完成整帧计算；构帧途中发生发布或回滚都不会在帧内混用两版规则。回滚产生单调递增的新版本并在帧里以 `ROLLBACK_TARGET_PIN` 标注。
- **逐池换版决策**：每个虾池的换版时间由 `pond_rule_rollout_plan`（或 `POST /api/ponds/rollout-plan`）决定，支持 `effective_after_ts` 生效时间；特征帧的 `frame_rule_resolution` 与审计账本同时记录版本与理由，保证老池投喂建议与当班记录对得上。
- **1.2 倍单核预算**：换版高峰按单核运行，`frame_build_guard` 逐帧记录耗时与峰值内存，并以现版基线的 1.2 倍为 P99 时延/峰值内存上限，超预算在帧观测与 `/api/features/frame-budget` 报告中标记。

## 快速运行

```bash
# 运行全部单元测试
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行正常投喂与退化断连演示场景
PYTHONPATH=src python3 -m ras_shrimp_feats.cli demo
PYTHONPATH=src python3 -m ras_shrimp_feats.cli degraded
# 两代氨氮仪表混报 + 逐池换版钉扎场景
PYTHONPATH=src python3 -m ras_shrimp_feats.cli mixed-generation
# 查看逐池换版计划与单核 1.2 倍构帧预算报告
PYTHONPATH=src python3 -m ras_shrimp_feats.cli rollout-plan
PYTHONPATH=src python3 -m ras_shrimp_feats.cli frame-budget

# 启动 HTTP JSON API 服务（容器内端口 8000，Compose 映射至 23319）
PYTHONPATH=src python3 -m ras_shrimp_feats.server --host 0.0.0.0 --port 8000
```

## Docker Compose 部署

```bash
docker compose up --build -d
curl -s http://127.0.0.1:23319/healthz
curl -s http://127.0.0.1:23319/routes
```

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
- `src/ras_shrimp_feats/shrimp_feat_audit/`：SHA-256 哈希链特征溯源账本、篡改核验与原子 JSON 导出。
- `src/ras_shrimp_feats/ras_drift_eval/`：离线 PSI 漂移检测、断连兜底覆盖率统计及空切片/全负切片安全评估。

## 快速运行

```bash
# 运行全部单元测试
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行正常投喂与退化断连演示场景
PYTHONPATH=src python3 -m ras_shrimp_feats.cli demo
PYTHONPATH=src python3 -m ras_shrimp_feats.cli degraded

# 启动 HTTP JSON API 服务（容器内端口 8000，Compose 映射至 23319）
PYTHONPATH=src python3 -m ras_shrimp_feats.server --host 0.0.0.0 --port 8000
```

## Docker Compose 部署

```bash
docker compose up --build -d
curl -s http://127.0.0.1:23319/healthz
curl -s http://127.0.0.1:23319/routes
```

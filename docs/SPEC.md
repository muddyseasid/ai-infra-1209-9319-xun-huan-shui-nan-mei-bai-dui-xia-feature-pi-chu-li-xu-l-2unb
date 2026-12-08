# `ras_shrimp_feats` 规格与契约说明

## 1. 核心数据契约与数值容限
- **时间窗口契约**：所有时间戳经 `parse_utc_epoch` 解析为 UTC POSIX 秒（支持 `Z`、`+08:00` 与时区偏移）。历史采集半开区间为 `[decision_epoch - lookback_window_sec, decision_epoch)`；凡 `event_epoch >= decision_epoch` 均以原因码 `FUTURE_EVENT_LEAKAGE` 拦截。
- **水质化学转换公式**：
  - 盐水饱和溶氧（`v1` 饱和百分比转 `mg/L`）：基于 Benson-Krause / Weiss 多项式计算水温和盐度下的饱和溶氧 `DO_sat(T, S)`，按 `(do_pct_sat / 100.0) * DO_sat` 换算。
  - 游离氨 `NH3-N`（Emerson 平衡方程）：`pK_a = 0.09018 + 2729.92 / (T_C + 273.15)`，`f_NH3 = 1 / (1 + 10^(pK_a - pH))`，`NH3 = TAN * f_NH3`。
- **数值稳定与精度容限**：
  - Welford 单趟方差：`delta = x - mean_k-1`，`mean_k = mean_k-1 + delta / k`，`M2_k = M2_k-1 + delta * (x - mean_k)`，`std_safe = sqrt(max(0, M2 / N) + eps)`（默认 `eps = 1e-8`）。相对 50 位 `Decimal` 参考实现，均值误差 `< 1e-6`、方差误差 `< 1e-8`。
  - 平移 `LogSumExp` 与温度缩放 `Softmax`：`max_shift = max(x_i / T)`，相对 50 位 `Decimal` 参考实现最大绝对误差 `< 1e-6`。
  - 批不变性：`batch=1` 逐池推理与 `batch=N` 变长 Padding 拼批推理输出向量误差 `< 1e-6`。

## 2. 三级溶氧断连兜底与 OOD 拒识规则
1. **一级 `OPTICAL_PROBE`**：`probe_online=True`、读数非空、采样延迟 `<= probe_stale_sec` 且落入物理域 `[0.0, 22.0] mg/L`。
2. **二级 `BIOFILTER_SUMP`**：主探头不可用时启用生物滤池回水探头，扣除回水增氧偏移量 `sump_return_offset_mg_l`（默认 `0.45 mg/L`）。
3. **三级 `POND_AGE_BASELINE`**：两级传感器均不可用时，按养殖天数 `doc_days` 在池龄历史基线表做分段线性插值，并按养殖生物量 `biomass_kg_m3` 与水温 `temp_c` 修正。
4. **OOD 缺氧拒识**：若传感器读数超出物理域 `[0, 22] mg/L`、盐度超出 `[0.5, 45.0] ppt`、水温超出 `[10, 40] C` 或 Helmholtz 自由能 `E(x) = -T * logsumexp(logits / T) > ood_energy_threshold`，输出 `is_ood=True` 且决策降级为 `OOD_REJECT_MANUAL_CHECK` / `HOLD_STOP`。

## 3. HTTP API 与 CLI 规范
- `GET /healthz`：返回服务状态、`storage_mode`、当前 `contract_version` 与 `config_hash`。
- `GET /routes`：返回全部注册路由清单。
- `GET /api/contracts/active`：返回激活契约快照及失效广播历史。
- `GET /api/audit/verify`：核验 SHA-256 哈希链溯源账本完整性。
- `POST /api/features/frame`：执行完整特征帧构建管道；畸形 JSON 或缺失参数返回 `HTTP 400`。
- `POST /api/contracts/publish` / `POST /api/contracts/rollback`：执行乐观锁发版或回滚；陈旧 `expected_version` 返回 `HTTP 409 STALE_VERSION_CONFLICT`。
- `POST /api/schema/validate-dag`：校验衍生特征图无环性；含环输入返回 `HTTP 400` 及环路径。
- `POST /api/eval/drift`：执行离线 PSI 漂移、兜底覆盖率及切片评估。
- CLI 子命令：`demo`、`degraded`、`build-frame`、`publish-contract`、`rollback-contract`、`eval-drift`、`export-audit`。

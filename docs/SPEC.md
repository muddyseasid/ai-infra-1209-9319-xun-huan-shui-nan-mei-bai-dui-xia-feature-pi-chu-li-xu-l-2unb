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
- `GET /api/ponds/rollout-plan` / `POST /api/ponds/rollout-plan`：查看或登记逐池规则换版指令（含 `contract_version`、`reason`、可选 `effective_after_ts`）。
- `GET /api/features/frame-budget`：返回换版高峰单核构帧的 P99 时延、峰值内存及相对现版基线 1.2 倍的预算判定。
- CLI 子命令：`demo`、`degraded`、`mixed-generation`、`build-frame`、`publish-contract`、`rollback-contract`、`rollout-plan`、`frame-budget`、`eval-drift`、`export-audit`。

## 4. 混报识别、逐池换版与帧级版本钉扎
- **逐事件代际识别**：帧内事件按物理字段形态识别仪表代际——仅含 `do_pct_sat`（无直读 `do_probe_mg_l`）判为 `v1`；含直读探头字段判为 `v2/v3`，同构报文再以事件内 `schema_version`/`source_schema` 提示区分；无任何特征时回退帧默认代际。`mixed_generation_report.schema_counts` 出现多于一个代际即标记 `is_mixed=true`。
- **混报等值不变式**：混报帧中的每个事件以其自身代际桥接；同一物理事件在混报帧与等值单代帧中的 `tan_mg_l`、`nh3_unionized_mg_l`、`do_mg_l`、`oxygen_demand_idx` 及投喂层级完全一致（差异 `< 1e-6`）。注意 `v1` 的 TAN 不做盐度校正（`tan_v1_unadjusted`），`v2+` 做盐度校正，这是契约差异而非混报偏差。
- **一帧一版规则**：特征帧在读取任何事件前解析唯一 `ContractSnapshot`，优先级为帧级 `contract_version` 覆盖 > 逐池滚动计划（含生效时间判断）> 当前激活契约；解析后以帧内独立的桥接器/多路复用器钉扎到该 `config_hash`，构帧途中的发布或回滚不影响本帧。引用历史中不存在的版本返回 `ROLLOUT_PLAN_INVALID`（HTTP 400）。
- **回滚钉扎**：回滚始终产生单调递增的新版本号并恢复目标版本载荷；当钉扎快照 `notes` 为回滚标记时，帧 `frame_rule_resolution.selection_reason` 记为 `ROLLBACK_TARGET_PIN`，版本与理由同时写入 SHA-256 审计账本。
- **单核 1.2 倍预算**：`frame_build_guard` 以 `time.perf_counter` 计时、`tracemalloc` 采样峰值内存；P99 采用最近秩分位数，预算上限 = 现版基线 × 1.2（时延与峰值内存分别判定），任一超限即 `within_budget=false` 并在对应观测上标记 breach。

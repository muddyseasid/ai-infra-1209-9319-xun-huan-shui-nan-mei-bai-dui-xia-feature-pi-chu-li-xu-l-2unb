# 循环水南美白对虾特征桥接与溶氧断连兜底引擎设计文档

## 1. 项目定位与核心目标
- 应用领域：AI/ML - 搜索与推荐（线上特征版本兼容与兜底）
- 工程定位：通过严格点时间因果过滤、多代水质化学契约对齐、三级探头断连回退与 SQLite WAL 乐观锁版本广播，保障投喂推荐模型在传感器故障与契约升版期间输出一致、可溯源的特征帧。
- 目标场景：循环水南美白对虾养殖车间技术员在每日多餐投喂决策前调用特征服务，识别未来氨氮泄露、桥接历史 `v1/v2` 与当前 `v3` 水质契约并在主探头离线时平滑切换至生物滤池或池龄历史基线。

## 2. 系统模块划分与调用入口
| 子系统模块 | 核心职责 | 对外入口 | 核心实现 | 测试套件 |
|---|---|---|---|---|
| `pond_stream_guard` | 点时间流过滤与乱序/重复键归因 | `CLI demo/degraded` / `POST /api/features/frame` | `src/ras_shrimp_feats/pond_stream_guard/service.py` | `tests/test_pond_stream_guard.py` |
| `ammonia_schema_bridge` | 多代 TAN/NH3/DO 桥接与 DAG 环检 | `POST /api/schema/validate-dag` / `POST /api/features/frame` | `src/ras_shrimp_feats/ammonia_schema_bridge/service.py` | `tests/test_ammonia_schema_bridge.py` |
| `dissolved_welford_stat` | Welford 单趟稳健统计与零方差保护 | `POST /api/features/frame` | `src/ras_shrimp_feats/dissolved_welford_stat/service.py` | `tests/test_dissolved_welford_stat.py` |
| `probe_outage_mux` | 三级溶氧断连复用与 OOD 缺氧拒识 | `POST /api/features/frame` | `src/ras_shrimp_feats/probe_outage_mux/service.py` | `tests/test_probe_outage_mux.py` |
| `feed_batch_pack` | 批不变变长特征打包与料斗配额守恒 | `POST /api/features/frame` | `src/ras_shrimp_feats/feed_batch_pack/service.py` | `tests/test_feed_batch_pack.py` |
| `ras_feat_vault` | WAL 乐观锁发版回滚与失效广播 | `POST /api/contracts/publish` / `rollback` | `src/ras_shrimp_feats/ras_feat_vault/service.py` | `tests/test_ras_feat_vault.py` |
| `pond_rule_router` | 逐池换版路由、两代仪表混报识别与帧级单版本钉扎 | `POST /api/features/frame` / `GET|POST /api/ponds/rollout-plan` | `src/ras_shrimp_feats/pond_rule_router/service.py` | `tests/test_pond_rule_router.py` / `tests/test_pond_rollout_e2e.py` |
| `frame_build_guard` | 单核构帧 P99 时延与峰值内存 1.2 倍预算护栏 | `GET /api/features/frame-budget` / `CLI frame-budget` | `src/ras_shrimp_feats/frame_build_guard/service.py` | `tests/test_frame_build_guard.py` |
| `shrimp_feat_audit` | SHA-256 哈希链溯源与原子导出 | `GET /api/audit/verify` / `CLI export-audit` | `src/ras_shrimp_feats/shrimp_feat_audit/service.py` | `tests/test_shrimp_feat_audit.py` |
| `ras_drift_eval` | 离线 PSI 漂移、兜底覆盖与切片评估 | `POST /api/eval/drift` / `CLI eval-drift` | `src/ras_shrimp_feats/ras_drift_eval/service.py` | `tests/test_ras_drift_eval.py` |

## 3. 关键边界条件与防错设计
| 边界场景 | 潜在风险 | 本项目设计策略 | 代码实现 | 验证测试 |
|---|---|---|---|---|
| 投喂后氨氮升高事件混入历史流 | 未来标签穿越导致离线与线上特征错位 | 统一归约至 UTC 秒并在 `[decision_ts - window, decision_ts)` 半开区间拦截 `event_ts >= decision_ts` | `src/ras_shrimp_feats/pond_stream_guard/service.py` | `tests/test_pond_stream_guard.py::TestPondStreamGuard::test_blocks_future_post_feeding_ammonia_spike_and_boundary` |
| 衍生特征表达式形成依赖环或自引用 | 递归计算栈溢出或拓扑排序死循环 | 执行三色 DFS 环检测并抛出含完整环路径的显式异常 | `src/ras_shrimp_feats/ammonia_schema_bridge/service.py` | `tests/test_ammonia_schema_bridge.py::TestAmmoniaSchemaBridge::test_multi_node_cycle_returns_explicit_cycle_path` |
| 高电导率/大偏移量下计算样本方差 | `E[x^2] - E[x]^2` 灾难性抵消或常数值除零 | 单趟 Welford 在线归约并将 `eps` 置于 `sqrt(var + eps)` 内部 | `src/ras_shrimp_feats/dissolved_welford_stat/service.py` | `tests/test_dissolved_welford_stat.py::TestDissolvedWelfordStat::test_high_constant_offset_avoids_catastrophic_cancellation` |
| 溶氧探头断连与超饱和尖峰异常 | 缺氧误放行或 OOD 噪点输出高置信错误建议 | 三级降级复用结合温度缩放概率校准与 Helmholtz 自由能 OOD 拒识 | `src/ras_shrimp_feats/probe_outage_mux/service.py` | `tests/test_probe_outage_mux.py::TestProbeOutageMux::test_ood_probe_spike_and_high_free_energy_trigger_rejection` |
| 变长序列拼批推理受 Padding 污染 | `batch=1` 与混长 `batch=N` 推荐分值偏移 | 逐样本锁定规范化常量并沿有效步长掩码做均值与末步读取 | `src/ras_shrimp_feats/feed_batch_pack/service.py` | `tests/test_feed_batch_pack.py::TestFeedBatchPack::test_batch_one_matches_mixed_length_padded_batch_within_1e6` |
| 并发发版与不可写数据库路径 | 陈旧版本覆盖新契约或容器只读路径报错退出 | `BEGIN IMMEDIATE` 校验单调版本号，不可写时降级原子 JSON/内存存储 | `src/ras_shrimp_feats/ras_db.py` | `tests/test_ras_feat_vault.py::TestRasFeatVault::test_stale_expected_version_commit_is_rejected` |
| 契约换版后下游复用旧特征缓存 | 桥接、基线与审计视图仍命中旧参数缓存 | 由 `config_hash` 驱动广播失效至桥接器、多路复用器与审计账本 | `src/ras_shrimp_feats/pipeline.py` | `tests/test_end_to_end.py::TestEndToEndRasShrimpFeats::test_contract_publish_propagates_config_hash_and_invalidates_m2_m4_m7` |
| 空切片或全负样本池评估缺氧召回 | `0/0` 除零异常或虚高准确率掩盖零召回 | 显式标注 `EMPTY_SLICE` 与 `ALL_NEGATIVE_SLICE` 并将不可靠准确率标记为 `true` | `src/ras_shrimp_feats/ras_drift_eval/service.py` | `tests/test_ras_drift_eval.py::TestRasDriftEval::test_all_negative_slice_marks_accuracy_unreliable_and_avoids_div0` |
| 同一虾池收到两代氨氮仪表混报 | 帧内统一按默认代际桥接导致一代报文 DO/TAN 失真、投喂建议漂移 | 按物理字段逐事件识别代际并各自桥接，混报帧事件与等值单代帧严格对齐 | `src/ras_shrimp_feats/pond_rule_router/service.py` | `tests/test_pond_rollout_e2e.py::TestMixedGenerationParity` |
| 规则切换/回滚与构帧并发 | 单帧混用两版规则，老池投喂建议与当班记录对不上 | 帧首解析唯一 `ContractSnapshot` 并以帧内独立服务钉扎，发布/回滚不影响在途帧 | `src/ras_shrimp_feats/pipeline.py` | `tests/test_pond_rollout_e2e.py::TestFramePinningAndRollback` |
| 逐池换版引用不存在的历史版本 | 钉扎到空规则引发静默错误 | 滚动计划/帧覆盖版本必须存在于 vault 修订历史，否则抛 `RolloutPlanError`（HTTP 400） | `src/ras_shrimp_feats/pond_rule_router/service.py` | `tests/test_pond_rule_router.py::TestFrameRuleResolution::test_missing_revision_raises_explicit_rollout_error` |
| 换版高峰构帧资源膨胀 | P99 时延或峰值内存突破单核 1.2 倍上限而无告警 | `tracemalloc` 逐帧采样 + 最近秩 P99，对照基线 1.2 倍预算标记 breach | `src/ras_shrimp_feats/frame_build_guard/service.py` | `tests/test_frame_build_guard.py::TestFrameBuildGuard` |

## 4. 核心一致性与工程不变式
- **版本单调与传播一致性**：每次契约发布或回滚均在事务内单调递增 `version`，生成规范化 SHA-256 `config_hash` 并同步清除下游模块旧缓存，避免新旧特征配置混用。
- **帧级单版本钉扎**：一张特征帧只采用一版规则；帧首解析的 `config_hash` 贯穿 M1/M2/M4/M7 全部产出，回滚以单调新版本落地并标注 `ROLLBACK_TARGET_PIN`，版本与理由同时进入帧体与哈希链账本。
- **混报等值不变式**：同一物理事件无论处于混报帧还是等值单代帧，桥接出的 TAN/NH3/DO 与投喂层级完全一致；代际差异仅来自契约本身（如 v1 TAN 不做盐度校正）。
- **确定性重放与批不变性**：输入相同时间窗事件流与契约版本时，无论批内附带多少不同长度的其它池序列或补齐长度，`batch=1` 与 `batch=N` 输出差异严格 `< 1e-6`。
- **账本防篡改与原子落盘**：所有特征帧均追加至 SHA-256 哈希链账本，导出 JSON 采用同目录临时文件 + `fsync` + `os.replace` 原子替换。
- **单核资源预算**：换版高峰构帧按单核运行，P99 时延与峰值内存均不得超过现版基线的 1.2 倍，超限在帧观测与预算报告中显式标记。

## 5. 当前范围与运行边界
- 本服务完全基于 Python 3.11 标准库在离线与容器化环境独立运行，不依赖外网模型权重、第三方消息队列或外部数据库。
- 已知非目标范围：不包含硬件 PLC 串口驱动采集与实时水泵变频控制指令下发。

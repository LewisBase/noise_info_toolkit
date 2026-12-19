# Noise Info Toolkit v2.0.0-field

发布日期：2026-12-19

相对 `v2.0.0-rc7-field` 的稳定发行版本。

## 运行稳定性

- 修复停止监测时 worker 仍可能在等待文件稳定后继续处理的问题；
- 启动扫描使用无界队列，worker 在扫描前启动，积压文件按 mtime 排序，避免再次出现“只处理 1000 个 CH1 文件后停止”；
- watchdog 递归监听日期/会话子目录，并保留周期性兜底扫描；
- 监控目录持久化到数据库，重启后自动恢复；
- 停止/手动导出改为后台线程并逐行流式写 CSV；
- 同一文件失败重试时更新原时间窗，启动时清理历史重复时间窗；
- 事件音频查询改为按 `event_id` 直接查询，支持超过 5000 条事件；
- 修复事件音频 `post_s=0`、`event_max_s` 截断元数据、TDMS 文件句柄泄漏；
- SSE 初始快照改为最新记录，`NIT_EVENT_AUDIO_SUBTYPE` 真正生效。

## 配置项落地

- `NIT_REQUIRE_CALIBRATION=true` 时，未校准文件进入 `quarantined`，不生成时程/剂量结果；登记校准后自动重新入队。若现场必须继续处理未校准数据，请显式设为 `false`；
- `NIT_MAX_FILE_BYTES` 现在会拒绝超大 TDMS 并标记为 `quarantined`；
- `NIT_EVENT_RETENTION_DAYS` 现在会在 production 模式下将过期事件音频移入 trash（debug 模式永不删除）；
- `history_step_s` 已移除，事件历史缓存长度按实际 `analysis_step_s` 构建；
- `MonitorStart.channel` 已移除，通道选择仅用于页面显示，监测仍处理文件内全部通道。

## 峰度分段校正

依据 Liu et al., Ear & Hearing 2025;46(6):1428-1439
(DOI `10.1097/AUD.0000000000001674`) 的 Scheme 3：

```text
L'Aeq = LAeq + λ · log10(β / 3)
```

- 新增 `NIT_KURTOSIS_LAMBDA`，默认 `5.4`；
- 按分钟合并原始矩计算 β，对每分钟 LAeq 校正；
- 用校正后 LAeq 重算 NIOSH/OSHA PEL/OSHA HCA/EU-ISO 分钟剂量，并返回查询范围内未校正与校正后的累计剂量；
- 历史页、会话页显示校正 LAeq 与校正后累计剂量；
- 详细信息与限制见 `KURTOSIS_ADJUSTMENT.md`。

## 验证

- 当前完整自动测试：`124 passed, 6 skipped`；
- 6 个跳过为当前环境缺少 `nptdms` 的 TDMS 专项测试，需在现场/完整依赖环境补跑；
- Windows 实机安装、NSSM、7 天 soak、真实设备 94/114 dB 校准等封版验收项仍需现场按清单完成。

# Noise Info Toolkit v2.0.1-field

发布日期：2026-12-20

相对 `v2.0.0-field` 的补丁发行版。

## 修复

- 历史页/会话页在增加峰度校正字段后丢失原有指标列的问题（历史页最大 LCpeak、会话页分钟记录数）；
- 未校准模式保留相对 LAeq 的峰度校正值，但不输出校正剂量和累计剂量；界面不再把缺失的累计校正剂量显示为 `0.000%`；
- 隔离任务重新进入 `running` 时清除旧的 `finished_at`；
- 后端补充 `NIT_MAX_FILE_BYTES`、`NIT_DELETE_SOURCE_AFTER_DAYS`、`NIT_EVENT_RETENTION_DAYS` 的校验，Windows 启动器同步补充留存天数校验。

## 验证

当前完整自动测试：`128 passed, 6 skipped`；6 个跳过为构建环境缺少 `nptdms` 的 TDMS 专项测试。

Windows 实机的源码包重新生成、实机安装、7 天 soak 和真实设备验收由现场在发布前完成。

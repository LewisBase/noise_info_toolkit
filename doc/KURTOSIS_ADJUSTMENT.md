# 峰度分段校正与校正后剂量

> 文献：Liu H, Zhang M, Sun X, Hu W, Zou H, Li J, Qiu W.
> *Analysis of Adjusted Exposure Levels Based on Different Kurtosis Adjustment
> Algorithms and Their Performance Comparison in Evaluating Noise-Induced
> Hearing Loss.* Ear & Hearing 2025;46(6):1428-1439.
> DOI: `10.1097/AUD.0000000000001674`。
> 全文：https://pmc.ncbi.nlm.nih.gov/articles/PMC12354008/

## 1. 采用的公式

Goley 等人提出的峰度调整公式为：

```text
L'Aeq = LAeq + λ · log10(β / 3)
```

- `β`：噪声峰度，高斯噪声为 `β_G = 3`；
- `λ`：调整系数；
- 论文的 Scheme 3（segmented adjustment）在每 60 s 窗口内分别计算
  `LAeq,60sec` 和 `β`，对每个 60 s 的 `LAeq,60sec` 应用上式，再对调整后的
  值做能量平均，得到整个工作日的 `L'Aeq,8hr`；
- 论文用多层感知机回归得到 `λ = 5.4`，并报告其与 Scheme 2（几何平均，
  `λ = 6.5`）性能相当。

本项目的配置项：

```dotenv
NIT_KURTOSIS_LAMBDA=5.4
```

若设为 `0`，校正不改变 LAeq；默认值 `5.4` 用于论文的 segmented adjustment。

## 2. 项目中的实现方式

原始 10 s `time_history` 记录已经保存了：

- `laeq`（10 s A 计权等效声级）；
- `n_samples` 以及未加权信号的原始幂和 `s1/s2/s3/s4`；
- 每 10 s 的剂量增量。

历史接口按分钟聚合时（`aggregate=minute`）：

1. 按 UTC 整分钟分组（与前端显示时区无关）；
2. 把同一分钟内的 `n_samples`、`s1..s4` 相加，用
   `kurtosis_from_moments` 计算这一分钟的 `β`；
3. 用同一组 10 s 窗口的能量平均得到分钟的 `LAeq`；
4. 计算 `laeq_adjusted = laeq + λ·log10(β/3)`；
5. 若该分钟数据已校准（`calibrated=true`），用校正后的 `LAeq` 和分钟时长
   重新计算各标准的剂量增量；
6. 在返回结果上继续计算所选时间范围的累计剂量。

### 新增字段

分钟聚合结果中：

| 字段 | 含义 |
|---|---|
| `beta_kurtosis` | 该分钟合并原始矩后得到的峰度 β |
| `kurtosis_total` | 同上（兼容旧字段） |
| `kurtosis_adjustment_db` | `λ·log10(β/3)`，β 无效时为 `null` |
| `kurtosis_adjustment_applied` | 是否实际应用了峰度校正 |
| `laeq_adjusted` | 校正后的分钟 LAeq |
| `dose_niosh_adjusted` | 校正后 NIOSH 分钟剂量（%） |
| `dose_osha_pel_adjusted` | 校正后 OSHA PEL 分钟剂量（%） |
| `dose_osha_hca_adjusted` | 校正后 OSHA HCA 分钟剂量（%） |
| `dose_eu_iso_adjusted` | 校正后 EU/ISO 分钟剂量（%） |
| `cumulative_dose_*` | 未校正累计剂量（%，从查询范围起点开始） |
| `cumulative_dose_*_adjusted` | 校正后累计剂量（%） |

`GET /api/v1/metrics/history` 和
`GET /api/v1/sessions/{session_id}/metrics?aggregate=minute` 都支持这些字段；
历史页和会话页会显示校正后的 LAeq 与累计剂量图。

## 3. 校准与数据质量限制

- 论文的 λ 基于 dB SPL；校正项的数值只取决于峰度，因此未校准模式可以显示
  相对校正后 LAeq，但未校准数据不会产生校正后剂量和累计剂量；
  `NIT_REQUIRE_CALIBRATION=true` 时未校准文件会被 `quarantined`，登记有效
  校准记录后自动重新入队；
- 本项目的分钟边界按 UTC 整分钟聚合；论文的 60 s 窗是从记录起点连续划分。
  在文件起始时间不落在整分钟时，边界分钟可能不是完整 60 s；
- 按公式，`β < 3` 会产生负校正；论文队列以 `β ≥ 3` 的工业噪声为主，
  对非常安静的分钟或异常信号应结合 QC 标志解释；
- 论文指出 70 dBA 以下峰度对 NIHL 的影响可能不明显；本项目没有额外加入
  70 dBA 硬门槛；
- segmented adjustment 对极端值敏感，论文在分析前清除了麦克风敲击等伪迹。
  现场应结合过载、欠量程、伪迹事件审核结果使用；
- λ 是该论文队列拟合得到的经验系数，更换行业/设备/人群后应重新标定。

# 现场部署重构：实现状态与运行说明

## 基线

- Tag：`v1.1.0-field-baseline`
- 开发分支：`feat/field-deployment-hardening`
- 方案：`doc/field_deployment_optimization_plan.md`
- 审计：`doc/code_quality_and_windows_deployment_audit.md`

## 已完成（垂直切片）

### 1. SciPy DSP

- `app/dsp/filters.py`
  - A/C：8/16/32/44.1/48 kHz 加载 SciPy `least_squares` + 优化 peaking 的 SOS 缓存（A 约 0.13–0.67 dB，C 约 0.04–0.29 dB，均达 IEC Class 1 ±0.7 dB）；其他采样率回退 NumPy matched-z + SciPy `zpk2sos` / `sosfreqz`；
  - 1/3 oct：SciPy `butter(..., output="sos")`；
  - 不对整段音频滤波。
- `app/dsp/processor.py`
  - `StreamingNoiseProcessor`：SciPy `sosfilt` 状态保持；
  - LAF/LAS/LCF/LCS、LAFmax/LASmax/LCSmax、LAPeak；
  - 10 s 窗口 / 1 s 子块；
  - 静音/NaN 返回 `None`，不产生 `-inf/NaN`。
- `app/dsp/aggregation.py`
  - 时长加权的能量平均、S1–S4 累加、事件/QC 合并。

### 2. 校准与 TDMS

- `app/domain/calibration.py`：Pa/V/mV/counts 统一转 Pa，未校准显式标记。
- `app/io/tdms_source.py`：`TdmsFile.open` + `read_data` 分块，读取 `wf_increment`/`wf_start_time`，不生成临时 WAV。

### 3. 异常与事件音频

- `app/dsp/event_detector.py`：D1–D4 四维判定 + 过载直通。
- `app/services/event_audio.py`：
  - 默认前 5 s + 后 10 s，单事件最长 60 s；
  - 会话/通道级有界环形缓冲，跨 10 s 窗口；`ProcessingService` 跨分块文件持有 capture；
  - FLOAT WAV（无 soundfile 时用 scipy fallback）、sha256、事件元数据。
- `app/services/anomalies.py`：系统异常去重记录。

### 4. 留存

- `app/services/retention.py`：
  - `debug` 默认，绝不删除；只输出 preview 审计；
  - `production` 先 dry-run；6 个条件；先移动 `trash/`；审计。
- `app/storage/repository.py` 提供 jobs/events/audit 查询与 `task_jobs_for_retention`。
- `tools/migrate_legacy_db.py`：旧 `time_history`/`session_summary`/`event_log` → 新 schema，保留 `legacy_*` 表，支持 dry-run/备份。

### 5. 存储

- `app/storage/models.py`：sessions/jobs/time_history/events/system_events/retention_audit/calibrations。
- SQLite WAL、busy_timeout、UTC TypeDecorator。
- `time_history` 存 10 s 行；freq_spl/freq_moments 为 JSON。

### 6. API v1 与 Streamlit

- `app/api/app.py`：
  - `/health/live`、`/health/ready`；
  - `/api/v1/channels`、`metrics/latest`、`metrics/history`；
  - `monitor/config|start|stop`、`fs/dirs` 服务端目录浏览；
  - sessions/current/stop/metrics/events、event audio、system events、calibration、retention preview。
- `app/services/processing_service.py`：watcher 只入队、单 worker、幂等 job、稳定文件检测、多通道 job、会话级事件音频 capture。
- `app/web/streamlit_app.py`：
  - 恢复四标签页：实时监控、历史数据、会话管理、系统状态；
  - 侧边栏监控目录输入、服务端目录浏览、开始/停止监测、通道/刷新/会话控制；
  - 实时/历史/会话均含声级、峰值、峰度、剂量累计、1/3 倍频程及频谱热力图；
  - 事件音频播放、调试模式提示、系统异常、留存/校准状态；
  - 无 Tk、无 sleep；纯格式化函数在 `app/web/formatters.py`，AppTest 覆盖无后端与有后端渲染。

## 运行

```bash
# 1. 安装新栈（Python 3.11；Windows 建议生成 lock/wheelhouse）
pip install -r requirements-field.txt

# 2. 处理一个 TDMS（写入 SQLite + 事件音频）
python -m app.cli process D:\NoiseData\CH1_001.tdms --channel CH1

# 3. 启动 API v1（单 worker）
python start_field_server.py
# 或 uvicorn app.api.app:app --host 127.0.0.1 --port 8000 --workers 1

# 4. 启动 Streamlit
python -m streamlit run app/web/streamlit_app.py --global.developmentMode=false --server.address 127.0.0.1 --server.port 8501 --server.headless true
```

## 测试

```bash
python -m pytest -q tests
```

当前覆盖：SciPy 处理器、1 kHz/100 Hz、静音、块状态、10 s 聚合、事件音频、debug/生产留存、TDMS 源、pipeline、真实 TDMS 端到端、ProcessingService→SQLite、API v1、API Key、校准、旧库迁移、跨 TDMS 分块事件音频、monitor/fs API、Streamlit 四页图表 + AppTest（安装 nptdms+Streamlit 后 39 passed）。

## 已知限制 / 下一步

1. 8–48 kHz A/C 已达到 Class 1；非标准采样率仍回退 matched-z。
2. `ProcessingService` 时间戳断档时不会强制 reset capture；跨文件连续事件已支持，边界策略仍可加强。
3. `retention/run` 已把成功移动的 job 标记 `source_deleted`；仍需真实生产 dry-run/7 天验收。
4. Streamlit AppTest 已在本地临时环境（Streamlit 1.67）跑通；有后端时渲染 20 个指标卡/8 个图表。
5. 旧 `main.py` 仍为 legacy；新入口是 `start_field_server.py` + `app/web/streamlit_app.py`。
6. Windows NSSM/备份/反向代理/烟测脚本已提供，需在真实 Windows 上验证。
7. TLS/认证加固、生产 dry-run、7 天 soak 仍需现场执行。

## 2026-11-17 UI 深度优化

- Tag：`v1.2.0-field-ui`（四页 UI + monitor API + Class 1 计权基线）
- 侧边栏后端地址/API Key 提前渲染并重建 `ApiClient`，修改后当前 rerun 生效；
- 目录浏览/监控增加 `NIT_ALLOWED_WATCH_ROOTS` 白名单；为空时 `/health/ready` 标记 `directory_guard=unrestricted` 并在 UI 警示；
- 页面改为分段控件按需加载，避免四个页面每次 rerun 都请求；
- 实时页增加质量标志、事件竖线标记、异常事件表；
- 会话/历史页增加事件波形与频谱；
- 系统页增加处理任务列表、校准记录写入表单、目录白名单状态；
- 新增 `/api/v1/jobs`，展示 queued/running/done/failed/quarantined job；
- 新增 `tests/test_api_client.py`、`tests/test_api_directory_guard.py`、`tests/test_api_monitor.py`。
- 当前测试：默认 `36 passed, 5 skipped`；安装 nptdms+Streamlit 后 `41 passed`。

### UI 优化续

- 多通道对比：实时/历史页叠加其他通道 LAeq；
- 处理任务列表 `/api/v1/jobs` 和系统页任务表；
- 事件波形/频谱、质量标志、事件竖线；
- 校准记录前端表单；
- 目录浏览/监控白名单；
- 页面按需加载（不再四个页面同时拉数据）；
- 侧边栏后端地址/API Key 即时生效。
- 当前优化 tag：`v1.2.1-field-ui-optimized`。

## 2026-11-21 实时/治理升级

- **SSE/WebSocket**：`GET /api/v1/stream`、`WS /api/v1/ws`，事件总线由 worker 线程推送到 asyncio；Streamlit 实时卡片使用 EventSource，详细图表轮询改为可选。
- **历史分页/分钟聚合**：`/api/v1/metrics/history?aggregate=minute&limit=&offset=`，返回 `total`；UI 增加页码/每页/分钟聚合。
- **事件参数 UI**：`/api/v1/event-config` 持久化到 `app_config`，支持阈值、前/后触发、最长、最小间隔；下一文件生效。
- **人工审核**：事件 `review_state=unreviewed|confirmed|false_positive`，审核写入 `event_review_audit` 和事件字段；会话页可确认/误报/重置。
- **角色**：`operator/calibrator/admin`，通过 `NIT_*_API_KEY` 或 legacy `NIT_API_KEY`；校准/事件参数需 calibrator，留存需 admin，监控/数据需 operator。
- **Windows**：`restore.ps1`、`soak_test.ps1`、`soak_report.ps1`、`SOAK_ACCEPTANCE.md`；7 天验收需在真实 Windows 执行。
- 测试：默认 `41 passed, 5 skipped`；安装 nptdms+Streamlit 后 `46 passed`。

## 2026-11-21 实时流/反馈/角色/Soak 收尾

- Tag：`v1.3.0-field-realtime`
- SSE：`/api/v1/stream` 已实际收到 `metric` 事件；WebSocket `/api/v1/ws` 有测试；
- Streamlit 实时卡片使用 EventSource，详细图表自动刷新默认关闭，手动“刷新详细图表”；
- 历史分页/分钟聚合、事件参数表单、事件人工审核、角色权限；
- Windows `restore.ps1`、`soak_test.ps1`、`soak_report.ps1`、`SOAK_ACCEPTANCE.md`；
- 默认测试 `41 passed, 5 skipped`；安装 nptdms+Streamlit 后 `46 passed`。
- 未执行：真实 Windows 的 NSSM/恢复/7 天 soak（需现场环境）。

## 2026-11-21 停止监控自动导出

- `NIT_EXPORT_DIR` 默认 `./exports`；`NIT_AUTO_EXPORT_ON_STOP=true`。
- `POST /api/v1/monitor/stop` 会先停止 worker/flush 事件，再导出：
  - `results_YYYYmmdd_HHMMSS.csv`：每 10 s 一行；
  - `events_YYYYmmdd_HHMMSS.csv`：每个事件一行，含审核字段。
- UI 停止监测后显示导出路径；侧边栏也可手动“导出全部结果”。
- CLI：`python -m app.cli export`。
- CSV 使用 UTF-8-BOM，Excel 可直接打开；JSON 字段（频谱/矩/触发维度）序列化为 JSON 字符串。
- 注意：`time_history` 当前没有 `file_path` 字段，导出结果按 session/channel/timestamp 记录，不能直接追溯到源 TDMS/WAV 文件；`jobs` 只有处理状态。

## 2026-11-21 文件级结果 `file_results`

- 新增 `file_results` 表：每个输入文件/通道一行，包含文件路径/大小/mtime、session、job、采样率、时长、汇总声级/峰值/剂量、事件数、过载数、无效比例、状态、错误、处理器版本。
- `time_history` 和 `events` 新增 `file_result_id` 外键字段；旧库通过 `ALTER TABLE` 自动补列。
- `ProcessingService` 处理每个文件时创建 file_result，10 s 结果和事件写入关联 ID，完成后汇总；失败也会保留 failed 记录和错误。
- 新增：
  - `GET /api/v1/file-results`
  - `GET /api/v1/file-results/{id}`
  - `GET /api/v1/file-results/{id}/metrics`
  - `GET /api/v1/file-results/{id}/events`
- Streamlit 新增“文件结果”页：文件列表、汇总卡、文件内声级/峰值/剂量/频谱、事件音频。
- 自动导出新增 `file_results_YYYYmmdd_HHMMSS.csv`；`time_history`/`events` 导出包含 `file_result_id`。
- 测试：`tests/test_file_results.py`、`tests/test_export.py`、`tests/test_processing_service.py`。

## 2026-11-22 本地测试可用性修正

- `time_history.recorded_at`：区分“数据时间”和“入库时间”，开始监测后使用本次运行过滤，未开始监测时实时页显示 0，而不是历史库值。
- `ProcessingService.started_at`：API 返回本次监测开始时间；`/metrics/latest?since=` 只返回本次运行写入的数据。
- SSE CORS：默认允许 `127.0.0.1:8501`/`localhost:8501`；LAN 访问需配置 `NIT_CORS_ORIGINS`。
- SSE 组件移出详细图表 fragment，避免 10 s 自动刷新重建 EventSource。
- 文件结果页增加“该文件 N 个 10 s 窗口”和明细表，明确文件汇总与 10 s 明细的区别。
- 新增 `doc/EXPORT_SCHEMA.md`，解释 `id/session_id/file_result_id/job_id/event_id` 和 CSV 行含义。
- 当前测试：默认 `46 passed, 5 skipped`；完整依赖 `51 passed`。

## 现场录音文件的通道命名

部分录音设备每个物理通道生成一个 TDMS 文件，但文件内部统一使用
`Microphone` 作为 group/channel 名称，例如：

```text
CH1_20261205_152250.tdms   ← 内部 Microphone
CH2_20261205_152251.tdms   ← 内部 Microphone
```

当前适配规则：

1. 文件名前缀匹配 `CH<数字>` 或 `MIC<数字>` 时，前缀作为逻辑通道名；
2. 内部 group/channel 名称仍用于选择 TDMS 数据；
3. 无前缀时回退到内部 channel 名称；
4. 同一文件有多个内部通道且文件名有前缀时，逻辑名为
   `<前缀>:<内部通道>`。

现场文件验证结果：

- 4 个文件均按 CH1/CH2 分开入库；
- 每个文件 60 s、2880000 samples，按 48 kHz 回退；
- 文件无 `unit_string`，因此显示 dBFS，不是 dB SPL；
- 若需要 dB SPL，必须提供校准记录或写入正确的 Pa 单位/灵敏度。

未校准时，原始计数值按 dBFS 计算（参考值 1.0），不会再错误地按
20 µPa 显示成 110+ dBFS。

## CH1/CH2 现场数据复核（2026-12-12 定稿）

对 `audio_files/` 中 2026-12-05 的 4 个 CH1/CH2 TDMS 做了独立复算，用于确认现场双通道数据能否互换、以及差异来自哪里。要点：

- 每文件 60 s / 2,880,000 samples；文件无 `unit_string`，仍按未校准 dBFS（re 1.0）处理；
- 两通道同步、同源：420/1261 Hz 相干 0.999/0.996；但不能当等效通道（宽带差 3.2–3.8 dB、峰值差 12–13 dB）；
- 频带差不是全频段增益差：1–2 kHz 几乎一致，低频 5.3–7.7 dB、高频 3.6–7.7 dB；
- 差异不能用“未校准”或“距离差”解释；更可能是固定频响/摆位差 + CH2 局部低频/脉冲干扰；
- 哪支麦克风更好：当前数据不能判定，需并排同点、交换通道/线缆、94 dB 标定。

详见 [`ch1_ch2_analysis_20261211/`](ch1_ch2_analysis_20261211/)（技术报告 + 白话讲解）。

## CH1/CH2 麦克风调换测试（2026-12-16）

对 2026-12-10（D10：CH1=进口/CH2=国产）和 2026-12-15（D15：CH1=国产/CH2=进口）两个包各 10 对 TDMS 做了独立复算，用于判定差异跟麦克风还是跟通道/位置。要点：

- 20/20 对同步（lag=0）、主谱线同相（±1°）、相干 0.9999；本次无传播时延；
- 电平跟麦克风：进口 > 国产，LAeq +1.18/+1.15 dB、主谱线 +1.77/+1.62 dB，20/20 对一致；
- 高频/脉冲跟 CH2 位置：4k/16k CH2 两个包均 10/10 对更高；2k CH2 10/10 对更低；>4×RMS 脉冲 CH2 D10 10/10、D15 8/10；换麦不变；
- 1 kHz 标定后 LAeq 残差约 −0.2 dB；仍有 414 Hz +0.4 dB、2–8 kHz −1.0～−1.3 dB 的残余频响倾斜；
- 自噪尚未判定；哪支“更准”仍需 94 dB 校准 + 参考声级计；CH2 的 HF/脉冲问题不是麦克风，换麦不会解决。

详见 [`ch1_ch2_analysis_20261216/`](ch1_ch2_analysis_20261216/)（技术报告 + 目录索引）。

## 2026-12-19 运行稳定性复查

针对现场反馈和代码审计又修复了一批残留问题：

- 停止监测时，等待文件稳定的 worker 现在会响应 `_stop` 并及时退出，不再在停止后继续处理队列中的文件；
- `/api/v1/metrics/history?aggregate=minute` 改为流式读取并增量聚合，移除了只取前 10000 条原始记录的隐性上限；
- SSE 初始快照改为取最新 `limit` 条后按时间升序推送，不再推送最早的 500 条；
- 事件音频查询改为按 `event_id` 直接查库，不再受“最近 5000 条事件”限制；
- 同一 `file_result_id` 的同一时间窗重试时改为更新原记录；启动时清理旧版本留下的重复时间窗，并补充 `(file_result_id, timestamp_utc)` 索引；
- `NIT_EVENT_AUDIO_SUBTYPE` 现在真正传入事件音频写入；
- `post_s=0` 时事件音频在触发窗口立即收尾；触及 `event_max_s` 截断时同步修正 `audio_start_utc/pre_s/post_s`；
- TDMS 文件初始化失败时关闭已打开的文件句柄；
- 启动器补充了 `NIT_RESCAN_INTERVAL_S` 的必填/必须大于 0 校验；
- 处理服务测试的 `nptdms` 改为按测试延迟导入，缺少 TDMS 依赖时队列/监听测试仍会运行。

v2.0.0-field 发布时完整测试：`124 passed, 6 skipped`（6 个跳过均为当前环境缺少 `nptdms` 的 TDMS 测试）。

此前列出的配置缺口现已落实：

- `NIT_REQUIRE_CALIBRATION`：未校准文件进入 `quarantined`，不产生时程/剂量结果；登记有效校准后自动重新入队；
- `NIT_MAX_FILE_BYTES`：超过限制的文件进入 `quarantined`；
- `NIT_EVENT_RETENTION_DAYS`：production 模式下过期事件音频移入 trash，debug 模式永不删除；
- `history_step_s`：已移除；事件检测历史缓存长度改为按实际 `analysis_step_s` 构建；
- `MonitorStart.channel`：已移除；通道选择仅用于页面显示，处理仍覆盖文件内所有通道。

## 2026-12-19 峰度分段校正与校正后剂量

依据 Liu et al., Ear & Hearing 2025;46(6):1428-1439
(DOI `10.1097/AUD.0000000000001674`) 的 Scheme 3，加入：

- 分钟聚合时由合并的原始矩计算分钟峰度 β；
- 按 `L'Aeq = LAeq + λ·log10(β/3)` 对每分钟 LAeq 校正，λ 由
  `NIT_KURTOSIS_LAMBDA` 配置，默认 5.4；
- 以校正后 LAeq 重新计算 NIOSH/OSHA PEL/OSHA HCA/EU-ISO 分钟剂量，并给出
  查询范围内未校正与校正后的累计剂量；
- 历史页和会话页显示校正 LAeq 与校正后累计剂量；
- 详细公式、字段和适用限制见 [`KURTOSIS_ADJUSTMENT.md`](KURTOSIS_ADJUSTMENT.md)。


## 2026-12-20 发布后复查

对 `v2.0.0-field` 之后的代码再次做了针对性复查，修复了以下回归/一致性问题：

- 历史页/会话页加入校正指标后丢失了部分原有指标列（历史页最大 LCpeak、会话页分钟记录数），已恢复；
- 未校准模式保留相对 LAeq 的峰度校正值，但不输出校正剂量和累计剂量；UI 不再把缺失的累计校正剂量显示成 `0.000%`；
- 处理任务重新进入 running 时清除旧的 `finished_at`，避免隔离文件重试期间显示旧完成时间；
- `NIT_MAX_FILE_BYTES`、`NIT_DELETE_SOURCE_AFTER_DAYS`、`NIT_EVENT_RETENTION_DAYS` 加入后端配置校验，Windows 启动器同步补充留存天数校验。

当前完整测试：`128 passed, 6 skipped`（6 个跳过为当前环境缺少 `nptdms` 的 TDMS 测试）。

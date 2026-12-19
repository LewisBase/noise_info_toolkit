# 完整配置与使用说明

> 适用版本：`v2.0.0-rc5-field` 及之后  
> 安装方式：便携 EXE / Windows 服务  
> 本说明覆盖启动器配置、`.env`、页面、监测流程和常见问题。

---

## 1. 系统组成

```text
TDMS 文件
  ↓
FastAPI 后端（127.0.0.1:8000）
  ├── 文件监控
  ├── 10 s 窗口 DSP
  ├── SQLite
  ├── 事件音频
  └── SSE
  ↓
Streamlit 前端（127.0.0.1:8501）
  ↓
浏览器
```

启动器 `NoiseToolkit.exe` 负责启动两个子进程：

```text
runtime\python.exe -m uvicorn ...
runtime\python.exe -m streamlit ...
```

Streamlit 页面始终在浏览器显示。

---

## 2. 启动器配置

启动器保存：

```text
D:\NoiseToolkit\config\launcher.json
D:\NoiseToolkit\.env
```

可配置项（“配置”页 6 个标签页，覆盖 `.env` 全部配置项）：

| 标签页 | 内容 |
|---|---|
| 基本 | 监控数据目录、后端/前端端口、监听地址、显示时区、启动后打开浏览器 |
| 目录 | 数据库文件、日志、事件音频、导出、临时、回收站目录 |
| 处理 | 读取窗口、分析步长、入库窗口、滤波器阶数、文件稳定等待、TDMS 回退采样率、最大文件字节数、事件音频编码 |
| 事件 | 事件前置/后置/最长/最小间隔 |
| 留存与导出 | 留存模式、原始/事件音频保留天数、留存演练、停止自动导出 |
| 安全与网络 | Operator/Calibrator/Admin Key、旧版 Key、目录白名单、CORS 来源、必须校准 |

点击“保存配置”会同时写入 `config\launcher.json` 与 `.env`；
写入前会校验端口、窗口/步长、事件时长、JSON 数组等约束，校验失败会列
出具体项且不保存。底部“恢复默认值”可一键回到出厂配置。

注意：

- 三个 Key 全空 = 本机无认证模式；
- 现场至少设置一个随机 Key；
- 修改配置后需要“停止 → 启动”；
- `.env` 修改后需要重启后端。

---

## 3. `.env` 完整配置

### 3.1 路径

```dotenv
NIT_WATCH_DIR=D:/NoiseData
NIT_DB_PATH=D:/NoiseToolkit/Database/noise_info.db
NIT_LOG_DIR=D:/NoiseToolkit/log
NIT_EVENT_DIR=D:/NoiseToolkit/audio_events
NIT_TEMP_DIR=D:/NoiseToolkit/temp
NIT_TRASH_DIR=D:/NoiseToolkit/trash
NIT_EXPORT_DIR=D:/NoiseToolkit/exports
```

推荐使用正斜杠。

### 3.2 服务

```dotenv
NIT_HOST=127.0.0.1
NIT_PORT=8000
NIT_BACKEND_URL=http://127.0.0.1:8000
NIT_TIMEZONE=Asia/Shanghai
NIT_CORS_ORIGINS=["http://127.0.0.1:8501","http://localhost:8501"]
```

- 默认只绑定本机；
- 不要直接暴露 8000/8501 到公网；
- 局域网访问建议 IIS/Nginx + TLS + 认证。

### 3.3 API Key / 角色

```dotenv
NIT_OPERATOR_API_KEY=
NIT_CALIBRATOR_API_KEY=
NIT_ADMIN_API_KEY=
# NIT_API_KEY=旧版 admin key，建议不使用
```

行为：

| 配置 | 结果 |
|---|---|
| 全部为空 | 无认证，所有请求视为 admin |
| 任一非空 | 请求必须带 `X-API-Key` |
| 不带 Key | 401 |
| operator | 查看、监测、会话、事件审核 |
| calibrator | operator + 校准 + 事件配置 |
| admin | 全部权限 |

### 3.4 目录白名单

```dotenv
NIT_ALLOWED_WATCH_ROOTS=["D:/NoiseData"]
```

- 空数组 = 不限制，仅限调试；
- 现场必须设置；
- 所有监控/浏览目录必须在白名单内。

### 3.5 DSP / 采样率

```dotenv
NIT_READ_WINDOW_S=10
NIT_ANALYSIS_STEP_S=1
NIT_PERSIST_WINDOW_S=10
NIT_BAND_ORDER=4
NIT_STABLE_SECONDS=2
NIT_RESCAN_INTERVAL_S=300
NIT_KURTOSIS_LAMBDA=5.4
NIT_TDMS_FALLBACK_FS=48000
```

- 10 s 读取窗口；
- 1 s 分析步长；
- 10 s 入库；
- 即使 watchdog 正常也会每 300 s 做一次兜底全量扫描，补漏并重试队列溢出文件；
- 峰度分段校正：`L'Aeq = LAeq + λ·log10(β/3)`，默认 λ=5.4；
- 48 kHz 仅用于 TDMS 缺失采样率时；
- 必须与录音设备一致。

### 3.6 事件

```dotenv
NIT_EVENT_PRE_S=5
NIT_EVENT_POST_S=10
NIT_EVENT_MAX_S=60
NIT_EVENT_MIN_GAP_S=2
```

事件阈值通过页面：

```text
系统状态 → 事件检测参数
```

保存到数据库，下一文件生效。

### 3.7 留存 / 导出

```dotenv
NIT_RETENTION_MODE=debug
NIT_DELETE_SOURCE_AFTER_DAYS=7
NIT_EVENT_RETENTION_DAYS=365
NIT_RETENTION_DRY_RUN=true
NIT_AUTO_EXPORT_ON_STOP=true
```

- `debug`：不删除任何音频；
- `production`：才可能执行留存策略；源音频和过期事件音频都先移入 trash；
- 第一次 production 必须 `DRY_RUN=true`；
- 停止监测后在后台自动导出 CSV，不阻塞停止请求。

---

## 4. TDMS 输入与通道

### 4.1 支持格式

当前只支持 `.tdms`。

不支持：

- WAV 输入；
- 实时声卡采集。

### 4.2 文件名通道

现场录音可能：

```text
CH1_20261205_152250.tdms  （内部 Microphone）
CH2_20261205_152251.tdms  （内部 Microphone）
```

系统按文件名前缀识别逻辑通道：

```text
CH1 → CH1
CH2 → CH2
```

规则：

- `CH<数字>` 或 `MIC<数字>` 前缀优先；
- 无前缀时使用内部 channel；
- 多内部通道时逻辑名为 `前缀:内部通道`；
- 内部 group/channel 仍用于读取数据。

### 4.3 采样率

优先：

1. `wf_increment`；
2. `SampleRate`/`sample_rate`/`NI_Sample_Rate`；
3. `NIT_TDMS_FALLBACK_FS`。

### 4.4 单位和校准

- 文件有 `unit_string=Pa` → 文件级 dB SPL；
- 文件有灵敏度/V/mV → 可换算；
- 文件无单位 → 未校准 dBFS；
- 系统校准记录可应用于 raw/counts 文件。

详见 [CALIBRATION.md](CALIBRATION.md)。

---

## 5. 页面使用

### 5.1 实时监控

纯 SSE 页面，不需要自动刷新：

- LAeq/LCeq/LAF/LAS；
- LZpeak/LCpeak；
- NIOSH 剂量；
- 最近窗口趋势；
- 最近 10 s 窗口列表（含文件 ID）；
- 异常提示。

SSE 只推送**本次监测运行**的窗口。  
切换到其他页面再回来会重新回放最近窗口。

### 5.2 历史数据

- 按日期范围查询；
- 可按分钟聚合；
- 分页；
- 只显示本次监测运行的数据；
- 时间按北京时间显示。

### 5.3 文件结果

- 每个文件/通道一行；
- 文件汇总 LAeq；
- 可展开 10 s 明细；
- 事件音频；
- 时间显示为北京时间。

### 5.4 会话管理

- 会话列表；
- 时序图；
- 事件列表；
- 选择一个事件后加载对应音频；
- 事件审核：确认/误报/重置。

### 5.5 系统状态

- API 状态；
- 校准状态；
- 留存模式；
- 监控目录；
- 任务列表；
- 系统异常；
- 校准记录；
- 事件参数；
- 目录浏览。

---

## 6. 标准操作流程

### 6.1 开始监测

1. 打开实时监控；
2. 确认后端地址；
3. 选择/填写监控目录；
4. 点击“开始监测”；
5. 设备开始产生 TDMS；
6. 系统自动处理。

### 6.2 停止监测

点击：

```text
■ 停止监测
```

不要直接杀进程。  
停止时会：

- 停止 watcher/worker；
- 关闭运行中会话；
- flush 事件音频；
- 在后台自动导出 CSV（页面显示后台导出状态，可继续操作）。

### 6.3 校准

1. 94/114 dB 校准器；
2. 录稳定数据；
3. 计算：

```text
pa_per_unit = (20e-6 × 10^(dB/20)) / raw_rms
```

4. 系统状态 → 写入校准记录；
5. 新文件生效；
6. 确认 `/health/ready` 的 `calibrated=true`。

### 6.4 导出

停止监测后自动按通道生成：

```text
exports\file_results_CH1_<时间>.csv
exports\results_CH1_<时间>.csv
exports\events_CH1_<时间>.csv
```

CH2 等其它通道各自一套文件，互不混写；事件音频也按通道分目录存放在
`audio_events\CH1\`、`audio_events\CH2\`。手动导出接口
`POST /api/v1/export` 返回同样的按通道路径映射（键为
`metrics:<通道>`、`file_results:<通道>`、`events:<通道>`）。

---

## 7. 数据与备份

需要备份：

```text
Database\noise_info.db
audio_events\
exports\
.env
```

原始 TDMS：

```text
D:\NoiseData
```

建议：

- 程序和数据分开；
- 每日备份数据库；
- 定期验证恢复；
- debug 验收期间不要清理原始音频。

---

## 8. 常见问题

### 历史数据为空

- 只显示本次运行；
- 文件已处理过会被跳过；
- 日期范围可能不包含数据时间；
- 检查“开始/结束日期”。

### 实时页没有变化

- 当前信号可能是稳态；
- 文件可能已处理过；
- 本次运行没有新文件；
- 新文件需保持唯一文件名/内容。

### 显示 dBFS 不是 dB SPL

- 文件没有 Pa 单位；
- 尚未写入系统校准；
- 校准后只对新文件生效。

### 通道不对

- 文件名是否以 `CH1_`/`CH2_` 开头；
- 内部 channel 可能都叫 `Microphone`；
- 新版本已按文件名优先。

### 页面 401

- 配置了 API Key；
- 侧边栏填写对应 Key；
- 不要混用 operator/calibrator/admin。

### 服务启动失败

查看：

```text
log\launcher-backend.log
log\launcher-frontend.log
log\backend.log
```

并检查端口占用。

---

## 9. 现场验收

- [ ] D 盘安装；
- [ ] 启动器配置向导可用；
- [ ] 无 Python/GitHub 环境可运行；
- [ ] CH1/CH2 正确分开；
- [ ] 60 s/长文件处理；
- [ ] 停止自动导出；
- [ ] 校准记录写入；
- [ ] 断网运行；
- [ ] 重启恢复；
- [ ] 备份/恢复；
- [ ] 7 天 debug 零删除；
- [ ] 杀毒软件白名单；
- [ ] 服务/启动器稳定性。

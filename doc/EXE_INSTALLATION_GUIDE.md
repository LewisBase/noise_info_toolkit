# EXE 安装说明

> 适用版本：`v2.0.0-rc5-field` 及之后  
> 安装目录：`D:\NoiseToolkit`  
> 数据目录：`D:\NoiseData`

---

## 1. 安装前准备

目标机：

- Windows 10/11 x64 或 Server 2019+；
- 本地 D 盘，至少预留 2 GB 程序空间；
- 数据盘可用空间按现场录音量预估；
- 管理员权限；
- 浏览器（Edge/Chrome）；
- 端口 `8000`、`8501` 未被占用；
- 系统时间已同步。

建议创建数据目录：

```powershell
New-Item -ItemType Directory -Force D:\NoiseData
```

目标机不需要 Python、uv、GitHub 或 PyPI。

---

## 2. 运行安装包

双击：

```text
NoiseToolkit-Setup-2.0.0-rc5.exe
```

安装向导：

1. 接受许可；
2. 安装目录保持：

```text
D:\NoiseToolkit
```

3. 选择是否创建桌面快捷方式；
4. 完成安装；
5. 勾选“启动 Noise Toolkit”。

如果 Windows Defender/SmartScreen 提示，请先确认安装包来源和签名，再允许运行。

---

## 3. 首次配置向导

首次启动 `NoiseToolkit.exe` 会打开配置窗口。

### 3.1 监控数据目录

例如：

```text
D:\NoiseData
```

该目录必须存在，且后续 TDMS 文件放在这里。

### 3.2 后端/前端端口

默认：

```text
后端 8000
前端 8501
```

如果被占用，可改为例如 `18000/18501`。  
修改后页面地址也随之变化。

### 3.3 API Key

三个 Key：

```text
Operator Key
Calibrator Key
Admin Key
```

本地单机测试可以全部留空：

- 此时 API 无认证，任何人访问本机都可操作；
- 只适合本机调试。

现场部署建议设置随机长字符串：

- 页面侧边栏填写对应 Key；
- 不填 Key 的请求会返回 401；
- `operator` 只能操作；
- `calibrator` 可校准/事件配置；
- `admin` 拥有全部权限。

### 3.4 TDMS 回退采样率

默认：

```text
48000
```

如果录音设备实际采样率不是 48 kHz，必须改为实际值。  
TDMS 有 `wf_increment`/`SampleRate` 时优先使用文件值。

### 3.5 留存模式

首次安装建议：

```text
debug
```

debug 模式不会删除原始音频/事件音频。  
完成 7 天验收后再评估 production。

### 3.6 保存并启动

点击：

```text
保存配置
→ 启动
```

启动器会：

1. 生成 `.env`；
2. 启动 FastAPI；
3. 启动 Streamlit；
4. 等待健康检查；
5. 自动打开浏览器。

---

## 4. 打开系统

默认：

```text
http://127.0.0.1:8501
```

健康检查：

```text
http://127.0.0.1:8000/health/ready
```

侧边栏后端地址：

```text
http://127.0.0.1:8000
```

如果配置了 API Key，在侧边栏“API Key”中填写。

---

## 5. 启动器按钮

- **保存配置**：写入 `config\launcher.json` 和 `.env`；
- **启动**：启动后端和前端；
- **停止**：停止两个子进程；
- **打开页面**：打开当前前端端口；
- **查看日志**：查看启动器日志尾部。

关闭启动器窗口会停止子进程。  
如果需要关机后自动运行，请使用 Windows 服务方案（NSSM）。

---

## 6. 目录结构

```text
D:\NoiseToolkit\
├── NoiseToolkit.exe
├── runtime\
├── app\
├── config\launcher.json
├── .env
├── Database\noise_info.db
├── audio_events\
├── exports\
├── log\
│   ├── backend.log
│   ├── launcher-backend.log
│   └── launcher-frontend.log
├── temp\
└── trash\
```

数据文件不要放在安装目录里的 `Database` 之外随意移动；备份时整体备份 `Database`、`audio_events`、`exports`、`.env`。

---

## 7. 升级

升级前：

1. 停止监测；
2. 关闭启动器；
3. 备份：

```text
D:\NoiseToolkit\Database
D:\NoiseToolkit\audio_events
D:\NoiseToolkit\exports
D:\NoiseToolkit\.env
```

然后运行新安装包覆盖安装。

注意：

- 新版本可能执行数据库结构迁移；
- 升级后先检查 `/health/ready`；
- 不要删除旧数据库；
- 建议先在测试机验证。

---

## 8. 卸载

通过 Windows“应用和功能”卸载。

卸载程序不会自动删除：

- `D:\NoiseData` 原始音频；
- `Database` 中的业务数据（取决于安装包是否保留用户文件）；
- 事件音频；
- 导出文件。

卸载前请手动备份。

---

## 9. 常见问题

### 双击没有反应

查看：

```text
D:\NoiseToolkit\launcher-error.log
D:\NoiseToolkit\log\launcher-backend.log
D:\NoiseToolkit\log\launcher-frontend.log
```

### 页面打不开

1. 确认启动器显示“运行中”；
2. 检查端口是否被占用；
3. 打开：

```text
http://127.0.0.1:8000/health/ready
```

### 页面提示 401

配置了 API Key，但侧边栏没有填或填错。  
填写与 `.env` 中一致的角色 Key。

### 没有声音数据

确认：

- 监控目录正确；
- TDMS 文件已放入；
- 点击了“开始监测”；
- 文件不是已经处理过的同名/同大小/同 mtime 文件。

### 显示 dBFS 而不是 dB SPL

TDMS 没有 `unit_string=Pa`，且没有写入系统校准记录。  
见 [CALIBRATION.md](CALIBRATION.md)。

---

## 10. 安装后验收清单

- [ ] 启动器能启动/停止；
- [ ] `/health/ready` 返回 200；
- [ ] 页面可访问；
- [ ] 放入 TDMS 能处理；
- [ ] CH1/CH2 按文件名区分；
- [ ] 停止监测能导出；
- [ ] 日志有记录；
- [ ] 备份/恢复演练完成；
- [ ] 杀毒软件已测试；
- [ ] 校准记录已写入。

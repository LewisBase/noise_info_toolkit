# Windows 构建说明：便携目录与 EXE 安装包

> 适用版本：`v2.0.0-rc5-field` 及之后  
> 构建机：Windows 10/11 x64 或 Windows Server 2019+  
> 目标机：可完全离线

---

## 1. 构建目标

最终输出：

```text
dist\portable\
├── NoiseToolkit.exe         启动器 + 首次配置向导
├── runtime\
│   ├── python.exe
│   └── Lib\site-packages\
├── app\
├── deploy\
├── doc\
├── tools\
├── config\
├── Database\
├── audio_events\
├── exports\
├── log\
└── .env.example
```

以及 Inno Setup 安装包：

```text
NoiseToolkit-Setup-2.0.0-rc5.exe
```

目标机安装后不需要：

- GitHub；
- uv；
- PyPI；
- 系统 Python；
- 手工编辑 `.env`。

---

## 2. 构建机要求

必须使用 **Windows x64 构建机**，不能在 Linux 上直接生成 Windows EXE。

需要：

- Windows 10/11 x64；
- Python 3.11（用于 PyInstaller/Tkinter）；
- uv；
- PyInstaller；
- Inno Setup 6（生成安装包时需要）；
- Python 3.11 embeddable zip：

```text
python-3.11.9-embed-amd64.zip
```

下载后放在例如：

```text
D:\build\python-3.11.9-embed-amd64.zip
```

检查：

```powershell
uv --version
py -3.11 --version
```

如果系统没有 `py` 启动器，把后面命令中的 `py -3.11` 改成实际 Python 3.11 的 `python.exe`。

---

## 3. 获取源码

```powershell
git clone --branch v2.0.0-rc5-field `
  https://github.com/LewisBase/noise_info_toolkit.git `
  D:\src\noise_info_toolkit

cd D:\src\noise_info_toolkit
```

如果目标网络不能访问 GitHub，可以先把源码包复制到构建机，解压后得到同样目录。

---

## 4. 构建便携目录

```powershell
cd D:\src\noise_info_toolkit

.\deploy\windows\launcher\build_portable.ps1 `
  -SourceDir D:\src\noise_info_toolkit `
  -PythonEmbedZip D:\build\python-3.11.9-embed-amd64.zip `
  -OutputDir D:\src\noise_info_toolkit\dist\portable
```

可选参数：

```powershell
# 只准备 runtime/site-packages，不构建启动器
-SkipLauncherBuild
```

脚本执行内容：

1. 复制 `app`、`deploy`、`doc`、`tools` 和项目元数据；
2. 解压 embedded Python 到 `dist\portable\runtime`；
3. 修改 `python311._pth`，启用 `Lib\site-packages` 和 `import site`；
4. 用 uv 把 Windows 依赖安装到：

```text
dist\portable\runtime\Lib\site-packages
```

5. 用 PyInstaller 构建启动器：

```text
dist\portable\NoiseToolkit.exe
```

启动器只使用标准库（Tkinter + subprocess + urllib），**不导入 Streamlit**。  
FastAPI/Streamlit 由 `runtime\python.exe` 作为子进程运行，页面通过浏览器访问。

---

## 5. 构建后自检

在构建机上：

```powershell
cd D:\src\noise_info_toolkit\dist\portable

Test-Path .\NoiseToolkit.exe
Test-Path .\runtime\python.exe
Test-Path .\runtime\Lib\site-packages\streamlit
Test-Path .\app\api\app.py
```

启动：

```powershell
.\NoiseToolkit.exe
```

首次启动应出现配置向导。填写测试目录和端口后点击“启动”。

检查：

```text
http://127.0.0.1:8000/health/ready
http://127.0.0.1:8501
```

建议在**没有 Python/uv 的干净 Windows 虚拟机**中再测一次，确保没有误用构建机环境。

---

## 6. 生成 Inno Setup 安装包

安装 Inno Setup 6 后：

```powershell
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" `
  D:\src\noise_info_toolkit\deploy\windows\launcher\NoiseToolkit.iss
```

脚本默认读取：

```text
D:\src\noise_info_toolkit\dist\portable\*
```

并安装到：

```text
D:\NoiseToolkit
```

生成位置通常在：

```text
D:\src\noise_info_toolkit\deploy\windows\launcher\Output\
```

安装包名称：

```text
NoiseToolkit-Setup-2.0.0-rc5.exe
```

如果自定义了 `-OutputDir`，请同步修改 `NoiseToolkit.iss` 的 `[Files]` 路径。

---

## 7. 版本与签名

建议：

1. 更新 `NoiseToolkit.iss` 中的 `MyAppVersion`；
2. 给 `NoiseToolkit.exe` 和安装包做代码签名；
3. 在干净 Windows 机器上测试安装、启动、卸载；
4. 记录构建机 Python/uv/依赖版本。

---

## 8. 常见构建问题

### `PythonEmbedZip` 找不到

检查文件名和路径是否为 Windows x64 版本。

### `uv pip install` 失败

构建机需要能访问 PyPI 或内部镜像；目标机不需要。

### `py -3.11` 不存在

改用实际 Python 3.11：

```powershell
python --version
python -m PyInstaller ...
```

### `NoiseToolkit.exe` 启动后立即退出

检查：

```text
launcher-error.log
log\launcher-backend.log
log\launcher-frontend.log
```

### 杀毒软件拦截

便携 Python + 单文件启动器容易触发启发式误报。需要：

- 代码签名；
- 添加目录白名单；
- 在目标机安全软件中测试。

### Linux 无法构建

PyInstaller、embedded Python 和 Windows 依赖都必须在 Windows x64 上处理；Linux 构建机只能生成 Linux 产物。

---

## 9. 交付物

构建完成后交付：

```text
NoiseToolkit-Setup-2.0.0-rc5.exe
```

可选同时交付便携目录 zip：

```text
NoiseToolkit-portable.zip
```

不要把以下内容打进交付包：

- `.git`；
- 开发数据库；
- 测试 TDMS；
- 事件音频；
- 本机 `.env`。

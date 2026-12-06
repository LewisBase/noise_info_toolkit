# Portable EXE / Inno Setup build

目标：

```text
D:\NoiseToolkit\
├── NoiseToolkit.exe         启动器 + 配置向导
├── runtime\python.exe       便携 CPython 3.11
├── runtime\Lib\site-packages
├── app\
├── config\
├── Database\ audio_events\ exports\ log\
└── .env
```

`NoiseToolkit.exe` **只负责启动子进程和配置向导**，不把 Streamlit
打进 PyInstaller。Streamlit/FastAPI 用 `runtime\python.exe` 作为子进程运行，
页面仍通过浏览器访问，因此避免了 PyInstaller 对 Streamlit 动态导入的
打包问题。

## 构建机要求

- Windows 10/11 x64；
- Python 3.11（用于构建 launcher 和 PyInstaller）；
- uv；
- Python 3.11 embeddable zip：
  `python-3.11.9-embed-amd64.zip`；
- 可选 Inno Setup 6。

构建机需要联网一次下载依赖；**目标机完全离线**。

## 构建 portable 目录

```powershell
cd D:\src\noise_info_toolkit

.\deploy\windows\launcher\build_portable.ps1 `
  -SourceDir D:\src\noise_info_toolkit `
  -PythonEmbedZip D:\build\python-3.11.9-embed-amd64.zip `
  -OutputDir D:\src\noise_info_toolkit\dist\portable
```

脚本会：

1. 复制 app、deploy、doc、tools；
2. 解压 embedded Python；
3. 修改 `python311._pth` 启用 `Lib\site-packages` 和 `import site`；
4. 用 uv 把 Windows 依赖安装到 runtime；
5. PyInstaller 打包 `NoiseToolkit.exe` 启动器；
6. 生成可复制到目标机的目录。

## 构建安装包

Inno Setup 打开：

```text
deploy\windows\launcher\NoiseToolkit.iss
```

或者命令行：

```powershell
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" `
  .\deploy\windows\launcher\NoiseToolkit.iss
```

生成的安装包默认安装到：

```text
D:\NoiseToolkit
```

安装程序会把 `dist\portable\*` 打包进去。

## 目标机首次启动

1. 双击 `NoiseToolkit.exe`；
2. 配置向导选择数据目录、端口、API Key；
3. 点击“保存配置”；
4. 点击“启动”；
5. 浏览器打开 `http://127.0.0.1:8501`。

## 注意

- 不能在 Linux 上直接生成 Windows EXE/portable 目录；
- embedded Python 必须和 Windows x64 匹配；
- `requirements-field.txt` 需要一次性在构建机解析为 Windows wheels；
- 如果杀毒软件拦截，需给安装目录和启动器做签名/白名单；
- 数据目录不要放 `Program Files`，默认使用 `D:\NoiseData`；
- 生产环境仍需设置随机 API Key，不要把 Key 留空。

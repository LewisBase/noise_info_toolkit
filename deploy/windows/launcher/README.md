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
5. 写入 `runtime\sitecustomize.py`，让嵌入式解释器能找到安装根目录
   （它忽略 `PYTHONPATH`，而 Streamlit 以 `app\web` 作为 `sys.path[0]`）；
6. PyInstaller 打包 `NoiseToolkit.exe` 启动器；
7. 生成可复制到目标机的目录。

可选参数：

```powershell
# 构建机没有 py 启动器时，显式指定 3.11 解释器与 uv
-PythonExe D:\build\build-venv\Scripts\python.exe `
-UvExe     D:\build\build-venv\Scripts\uv.exe

# 跳过运行时导入自检（CI/后台任务里自检可能极慢）
-SkipSmoke

# 只准备 runtime，不构建启动器
-SkipLauncherBuild
```

`uv pip install` 已加 `--python <OutputDir>\runtime\python.exe`，确保按 3.11
解析 wheel（构建机同时装了别的 Python 版本时也不会装错 ABI）。

## 构建安装包

在仓库根目录执行以下命令。构建脚本从锁文件导出带哈希的依赖清单，安装器版本由项目元数据提供。缺少简体中文语言包时使用英文安装界面。

~~~powershell
$version = python tools/release_version.py
if ($LASTEXITCODE -ne 0) { throw "Version check failed" }
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" "/DMyAppVersion=$version" `
  .\deploy\windows\launcher\NoiseToolkit.iss
~~~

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

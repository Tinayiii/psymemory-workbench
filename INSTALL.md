# 安装 PsyMemory

DSH Desktop 和本地浏览器使用同一套 PsyMemory 业务界面。你可以在工作台中整理记忆，再让 DSH 会话或支持本地 STDIO MCP 的 AI 客户端按授权检索。原文和整理结果保存在本机 SQLite 记忆库，读取范围由连接所绑定的库和权限决定。

| 你想做什么 | 从哪里开始 |
| --- | --- |
| 在 DSH 中整理和检索记忆 | 按系统准备 Python 和依赖，再[安装 DSH 工作台](#在-dsh-中安装和配置) |
| 只在本机浏览器整理记忆 | 按系统准备 Python 和依赖，再[启动本地服务](#在本地浏览器使用)。可跳过 DSH 安装 |
| 在 Codex 或其他本地 AI 中读取记忆 | 先在工作台授权目标记忆库，再[添加只读 MCP](#连接-codex-或其他本地-ai) |
| 在微信中通过 DSH 查询记忆 | 在同一 DSH Profile 中配置[微信 Claw 通道](#连接微信-claw)，并验证该会话可调用记忆工具 |

Windows 和 macOS 共用一份工作台 TGZ 和一份 `requirements.txt`。TGZ 提供 PsyMemory 程序，Python 和第三方依赖安装在各自系统的专用虚拟环境中。安装依赖需要联网。0.5.0 的 Windows 和 macOS 安装步骤均使用下面的 Python 方式。

正式发布后，从同一 [GitHub Release](https://github.com/Tinayiii/psymemory-workbench/releases) 获取 TGZ、`requirements.txt` 和 `SHA256SUMS`，逐项核对校验值。若该版本也把依赖清单放入了 TGZ，使用同版清单即可。以下命令使用 0.5.0 的文件名举例，实际安装时以你取得的发行文件为准。

各平台实际验收范围见对应版本的 [发行说明](https://github.com/Tinayiii/psymemory-workbench/releases)。下面的 Python、依赖和入口检查，用于确认本机环境已准备好。

## Windows：准备 Python 与程序

从 [Python 官网](https://www.python.org/downloads/windows/)安装 Python 3.13 常规 x64 版本，确保有 pip 且 `py` 能调用它。在 PowerShell 运行 `py -3.13 --version` 检查。通过 DSH 使用时，再安装 [DSH Desktop](https://dshdesktop.com/) 的 Windows x64 版本。

下面把发行文件放在「下载」文件夹。使用时将版本改为实际下载的版本。程序和数据分别存放，位置可自选。

```powershell
$psyVersion = '0.5.0'
$psyArchive = Join-Path $env:USERPROFILE "Downloads/psy-memory-dsh-workbench-$psyVersion.tgz"
$psyRequirements = Join-Path $env:USERPROFILE 'Downloads/requirements.txt'
$psyHome = Join-Path $env:LOCALAPPDATA "PsyMemory/program/$psyVersion"
$psyData = Join-Path $env:LOCALAPPDATA 'PsyMemory/data'

Get-FileHash -Algorithm SHA256 -LiteralPath $psyArchive, $psyRequirements
```

先核对输出与发行的 `SHA256SUMS` 一致，再继续。已有资料时，把 `$psyData` 改为原来的数据目录，不能用新建的空目录替代。曾用默认 runtime ZIP 安装的用户，原数据通常在当前 DSH Profile 的 `harness/psy-memory/workbench-runtime/data`；自定义过位置的以原配置为准。

```powershell
New-Item -ItemType Directory -Force -Path $psyHome, $psyData | Out-Null
tar -xzf $psyArchive -C $psyHome

py -3.13 -m venv "$psyHome/.venv"
& "$psyHome/.venv/Scripts/python.exe" -m pip install --only-binary=:all: -r $psyRequirements
& "$psyHome/.venv/Scripts/python.exe" -m pip check
& "$psyHome/.venv/Scripts/python.exe" "$psyHome/package/app/scripts/serve_dsh_demo.py" --help
```

每一步成功后再执行下一步。如果 `py -3.13` 找不到已经安装的 Python 3.13，可以核对 Python Launcher 安装，或用该版本的 `python.exe` 绝对路径运行 `-m venv`。依赖安装或入口加载报错时，保留错误供排查。

打印稍后需要填写的绝对路径：

```powershell
"projectRoot: $psyHome/package/app"
"pythonCommand: $psyHome/.venv/Scripts/python.exe"
"runtimeDir: $psyData"
```

## macOS：准备 Python 与程序

从 [Python 官网](https://www.python.org/downloads/macos/)安装 Python 3.13，选择常规 `universal2` 安装器。运行 `python3.13 --version` 确认。通过 DSH 使用时，再从 [DSH Desktop 官网](https://dshdesktop.com/)选择对应的 Apple Silicon 或 Intel 版本。PsyMemory 的 macOS 路线仍待实机验收。

把同一发行版 TGZ 和 `requirements.txt` 放在“下载”文件夹。在终端执行：

```sh
psy_version="0.5.0"
psy_archive="$HOME/Downloads/psy-memory-dsh-workbench-$psy_version.tgz"
psy_requirements="$HOME/Downloads/requirements.txt"
psy_home="$HOME/Applications/PsyMemory/$psy_version"
psy_data="$HOME/Library/Application Support/PsyMemory/dsh-data"

shasum -a 256 "$psy_archive" "$psy_requirements"
```

先核对输出与发行的 `SHA256SUMS` 一致，再继续。目录可以自选；已有资料时让 `psy_data` 保持为原数据目录。

```sh
mkdir -p "$psy_home" "$psy_data"
tar -xzf "$psy_archive" -C "$psy_home"

python3.13 -m venv "$psy_home/.venv"
"$psy_home/.venv/bin/python" -m pip install --only-binary=:all: -r "$psy_requirements"
"$psy_home/.venv/bin/python" -m pip check
"$psy_home/.venv/bin/python" "$psy_home/package/app/scripts/serve_dsh_demo.py" --help

printf 'projectRoot: %s/package/app\n' "$psy_home"
printf 'pythonCommand: %s/.venv/bin/python\n' "$psy_home"
printf 'runtimeDir: %s\n' "$psy_data"
```

每一步成功后再继续。若没有匹配版本或没有可用 wheel，保留错误供平台验收排查；不要求用户自己编译 Python、Rust 等依赖。不要把 Windows 的解释器、wheel 或 `.venv` 复制到 Mac。

## 在 DSH 中安装和配置

1. 在 DSH Desktop 中通过本地插件安装入口添加同一份 TGZ，例如「插件 → 添加插件」中选择本机文件。若宿主支持在会话中安装本地工作台，也可以把 TGZ 的绝对路径交给 DSH。正式上架后，可在工作台市场搜索 PsyMemory 安装对应版本。 [工作台本地安装规范](https://dshdesktop.com/workbench/docs/development/) · [市场安装指引](https://www.dshdesktop.com/tutorials/guide-workbench-install.html)
2. 如果 DSH 提供 **PsyMemory 服务端插件配置**表单，在表单中填写上面打印出的三个路径。没有表单时，跳到[用环境变量启动 DSH](#用环境变量启动-dsh)。

   | 配置项 | 内容 |
   | --- | --- |
   | `projectRoot` | 解压后 `package/app` 的绝对路径，内含 `scripts/serve_dsh_demo.py` |
   | `pythonCommand` | 此版本虚拟环境中 Python 的绝对路径，Windows 为 `.venv/Scripts/python.exe`，Mac 为 `.venv/bin/python` |
   | `runtimeDir` | 自选数据目录的绝对路径，更新时沿用 |

   把三个路径填写为本机的完整绝对路径，并保留 DSH 自动设置的 `root`。

3. 保存设置，按 DSH 的提示重新加载或重启。从左侧「工作台」旁的切换器打开 PsyMemory，核对顶栏版本。若列表中没出现 PsyMemory，先到「已安装」核对工作台是否已启用。
4. 按下节设置提取模型。用一段合成文字试走「档案 → 导入 → 提取记忆」，再到「记忆」核对并确认。打开图谱查看结果，重新打开工作台后再核对是否仍能读到。
5. 要在 DSH 对话中检索，先在工作台为目标库启用[记忆读取权限](#为目标记忆库授权)，再问「请从 PsyMemory 找一次我遇到临时改需求的经历，并说明依据」。DSH 使用原生工具 `psy_memory_recall`，可用同一工具展开返回的证据引用。若工具提示有多个可用连接，选择绑定了目标库的连接。

### 用环境变量启动 DSH

先通过 DSH 安装工作台，保存当前操作，再从 DSH 菜单完全退出应用。回到准备 Python 时使用的终端，设置三个路径，并从同一终端启动 DSH。这样新启动的 DSH 和 Harness 能读取这些变量。以后仍可从设置了变量的终端启动，或将同样的路径保存到宿主提供的配置表单中。

**Windows（PowerShell）**

在资源管理器查找 DSH Desktop 快捷方式的「目标」，将 `$psyDshExe` 改为该可执行文件的实际路径。以下沿用 Windows 准备步骤里的 `$psyHome` 和 `$psyData`。新开终端时先重新设置这两个变量。

```powershell
$env:PSYMEMORY_DSH_PROJECT_ROOT = Join-Path $psyHome 'package/app'
$env:PSYMEMORY_PYTHON = Join-Path $psyHome '.venv/Scripts/python.exe'
$env:PSYMEMORY_DSH_RUNTIME_DIR = $psyData
$psyDshExe = 'C:/实际安装目录/DSH Desktop.exe'
& $psyDshExe
```

**macOS（终端，待实机验证）**

将 `psy_dsh_app` 改为本机 DSH 应用的实际路径。以下沿用 macOS 准备步骤里的 `psy_home` 和 `psy_data`。

```sh
export PSYMEMORY_DSH_PROJECT_ROOT="$psy_home/package/app"
export PSYMEMORY_PYTHON="$psy_home/.venv/bin/python"
export PSYMEMORY_DSH_RUNTIME_DIR="$psy_data"
psy_dsh_app="/Applications/DSH Desktop.app"
psy_dsh_exe=$(/usr/libexec/PlistBuddy -c 'Print CFBundleExecutable' "$psy_dsh_app/Contents/Info.plist") &&
  "$psy_dsh_app/Contents/MacOS/$psy_dsh_exe"
```

从 DSH 左侧切换到 PsyMemory。若仍提示缺运行组件，核对这三个变量指向的程序、Python 和数据目录，并确认 DSH 已完全退出、这次是从设置了变量的终端启动的。成功打开后，继续上面的提取和读取授权步骤。

## 配置提取模型

在 PsyMemory 打开「设置 → 模型配置 → 自己配置 API」，选择服务商，核对 **API 地址、原文提取模型 ID 和 API Key**。可先用「测试连接」发送示例文本，再点「保存并继续」。需要在线提取时，按「外部模型授权」和提取前的提示选择允许发送的材料。把安装路径填在 DSH 的插件配置里，把模型参数填在 PsyMemory 的设置里。

DSH 会话模型和 PsyMemory 提取模型分别配置。当前的「使用 DSH 模型」页签提供说明，仍需返回「自己配置 API」填写同一家服务商的参数。**外部模型授权**控制哪些原文能交给提取模型处理，**记忆读取权限**控制对话工具可以查询哪些记忆。

## 在本地浏览器使用

完成上面的 Python 与依赖准备后，从解压出来的程序目录启动同版工作台服务。下面的变量沿用系统对应的安装步骤。只用浏览器时，`$psyData` 或 `psy_data` 可以指向专用数据目录。若要让浏览器接手已有的 DSH 数据，先退出正在使用该目录的 DSH，再将变量指向原数据目录。

**Windows（PowerShell）**

```powershell
& "$psyHome/.venv/Scripts/python.exe" "$psyHome/package/app/scripts/serve_dsh_demo.py" --runtime-dir "$psyData" --port 8765 --frame-origin http://127.0.0.1:8765
```

**macOS（终端）**

```sh
"$psy_home/.venv/bin/python" "$psy_home/package/app/scripts/serve_dsh_demo.py" --runtime-dir "$psy_data" --port 8765 --frame-origin http://127.0.0.1:8765
```

启动后打开终端中 `PSYMEMORY_DSH_READY` 那一行的 **`url` 字段完整地址**。该地址包含本次启动需要的参数，保留在本机使用。若 `8765` 被占用，换一个空闲端口，并同时修改 `--port` 和 `--frame-origin`。保持终端运行即可操作工作台，用 `Ctrl+C` 停止服务。SQLite 文件保存在所选运行目录的 `database` 子目录内。

## 连接 Codex 或其他本地 AI

PsyMemory 通过本地只读 STDIO MCP 提供 `memory_search`（查找获授权的记忆）和 `memory_get_evidence`（用搜索返回的引用打开相关证据）。客户端按配置启动本机 Python 进程。授权完成后，浏览器页面和 PsyMemory 的 HTTP 服务都可以关闭。请在能访问这些本机路径的 Codex 本地会话或其他本地客户端中使用。

### 为目标记忆库授权

1. 在工作台切到想读取的记忆库，再打开「设置 → 记忆读取权限」。
2. 选择已有连接，或选「新建 DSH 连接」后填写一个好认的名称，例如 `Codex 本地`。勾选允许读取的记忆类型，按「创建连接」或「保存权限」。名称只是方便管理，客户端使用连接 ID。
3. 选中已保存的连接，展开「STDIO MCP 连接参数」，复制 **控制目录（`--control-root`）** 和 **连接 ID（`--connection-id`）**。控制目录通常是运行目录下的 `port`，请以界面给出的路径为准。

连接会绑定授权时选定的库。多个客户端使用同一连接 ID 时，共享同一授权范围。需要分别管理权限时，为每个客户端建立单独的连接。连接 ID 和控制目录只填在自己的本地客户端中。

### 添加到 Codex

`PYTHONPATH` 使用上文的 `projectRoot`，即含 `src/memory_port/mcp_server.py` 的 `package/app`。命令中调用的是上文的 `pythonCommand`。将控制目录和连接 ID 的占位文字替换成刚复制的真实值。如果换了终端，先重新设置对应系统的程序目录变量。

**Windows（PowerShell）**

```powershell
$psyControlRoot = '填入控制目录的绝对路径'
$psyConnectionId = '填入连接 ID'
codex mcp add psymemory --env "PYTHONPATH=$psyHome/package/app" -- "$psyHome/.venv/Scripts/python.exe" -m src.memory_port.mcp_server --control-root "$psyControlRoot" --connection-id "$psyConnectionId"
```

**macOS（终端）**

```sh
psy_control_root='填入控制目录的绝对路径'
psy_connection_id='填入连接 ID'
codex mcp add psymemory --env "PYTHONPATH=$psy_home/package/app" -- "$psy_home/.venv/bin/python" -m src.memory_port.mcp_server --control-root "$psy_control_root" --connection-id "$psy_connection_id"
```

运行 `codex mcp list` 检查是否登记了 `psymemory`，然后新开一个本地对话。若旧会话还看不到工具，重新打开客户端。终端交互界面也可输入 `/mcp` 查看活动连接。 [Codex MCP 官方配置说明](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)

### 添加到其他本地 AI 客户端

在客户端的 MCP 设置中新建 **STDIO** 服务。支持 `mcpServers` 配置的客户端可参考以下 Windows 示例。macOS 的 `command` 改为对应虚拟环境的 `.venv/bin/python`，其余路径也替换为本机绝对路径。

```json
{
  "mcpServers": {
    "psymemory": {
      "command": "C:/PsyMemory/program/0.5.0/.venv/Scripts/python.exe",
      "args": [
        "-m", "src.memory_port.mcp_server",
        "--control-root", "C:/PsyMemory/data/port",
        "--connection-id", "填入连接 ID"
      ],
      "env": {
        "PYTHONPATH": "C:/PsyMemory/program/0.5.0/package/app"
      }
    }
  }
}
```

### 接好后检验

> 请从 PsyMemory 找一次我遇到临时改需求的经历，先说你找到了什么，再打开相关证据，告诉我当时实际尝试过哪种办法。

首次验证时，可以改搜一条在目标库里确实存在的合成事件。若工具没有启动，先检查 Python、`PYTHONPATH`、控制目录和连接 ID。若工具成功调用但没有匹配，检查连接是否绑定正确的库、是否允许读取事件，以及库里有无相应记录。

## 连接微信 Claw

微信 Claw 负责把微信消息转到 DSH 会话。以带悬浮球的实现为例，在安装了 PsyMemory 的同一个 DSH Profile 中启用微信插件，打开悬浮球，选用该通道的模型或跟随 DSH 默认模型，按面板提示用微信扫码绑定。不同微信插件的入口和模型设置以它自己的文档为准。 [微信悬浮球插件说明](https://github.com/lubaiUwU/DSH-WeChatClawBot)

扫码后，先发一条普通消息确认 DSH 能正常回话。再在 PsyMemory 为目标库设置记忆读取权限，并检查 **微信发起的 DSH 会话**是否能使用 `psy_memory_recall`。满足这两个条件后，可以用合成资料试问「帮我找一次以前应对类似反馈的经历，并说说依据」，再到 DSH 核对实际工具调用。微信通道调用 PsyMemory 的端到端流程仍待实测。

## 数据、更新与可选 runtime

`requirements.txt` 固定直接依赖，传递依赖由 pip 解析，因此不是所有平台完整依赖的锁文件。

更新时另建新版本程序目录与 `.venv`，使用新版本依赖清单，更新 `projectRoot` 和 `pythonCommand`，保留 `runtimeDir`。若已接入 Codex 或其他本地客户端，也要同步更新其中的 Python 路径和 `PYTHONPATH`。停止本地任务和记忆服务后再备份整个数据目录。

若这一版本另外提供 Windows x64 runtime ZIP 和配套安装脚本，可选择这种预配置方式。先核对 ZIP 的 SHA-256，再按对应 Release 的说明使用脚本。已经手动配置了程序和虚拟环境的用户可以直接沿用手动安装路线。

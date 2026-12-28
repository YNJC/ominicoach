<p align="center">
  <img src="./icon.png" width="88" height="88" alt="OmniCoach 应用图标">
</p>

# OmniCoach 安装助手

**先商量怎么装，再动手拼。每做完一步，让镜头帮你核对。**

OmniCoach 是运行在松果派 MaixCAM2 上的中文语音与视觉助手。把镜头对准零件和图纸，说出你的目标。确认计划后，屏幕会显示当前动作和方向，等画面核对通过再进入下一步。讲解时你随时可以插话，比如拿起一块积木问“是这一块吗？”

**v1.6.0** · [从源码打包并安装](#从源码打包并安装) · [折一架纸飞机](#折一架纸飞机) · [指导自己的项目](#指导自己的项目) · [工作原理](#工作原理) · [本地开发](#本地开发) · [常见问题](#常见问题)

> [!IMPORTANT]
> 需要配有面壁 O5 运行环境的 MaixCAM2、网络和面壁 MAP API 密钥。实时对话和视觉复核都在云端完成。设备桌面名称和应用 ID 都是 `ominicoach`。

## 选择一种用法

| 首页入口 | 可以怎么用 | 进度与复核 |
| --- | --- | --- |
| **安装指导** | 展示自己的材料和图纸，先听计划，再补充要求 | 确认最新计划后，逐步核对零件、位置和方向 |
| **纸飞机折叠** | 用一张 A4 纸体验完整流程 | 点按即开始固定的五步练习，每步核对纸张轮廓 |
| **双工对话** | 边听边问，或说“帮我检查一下链路” | 支持按需检查音视频传输，无逐步复核 |
| **自由对话** | 在原生界面随时提问 | 无步骤提示和独立视觉复核 |

本应用仅适合桌面拼装、积木、折纸等低风险任务。“已核对”只表示模型判断画面符合当前条件，单张图片可能误判。牢固程度、扭矩、内部接线和密封性都无法靠画面确认。请勿用本应用指导电气、燃气、高处或承重作业。

## 从源码打包并安装

**本仓库只发布源码。** 在电脑上把 8 个运行文件打成 ZIP，再通过 SCP 上传到 MaixCAM2，在板端解压并刷新应用列表。安装完成后，可以直接从板子的桌面启动，无需电脑常驻。

| 在哪里操作 | 需要准备 |
| --- | --- |
| 电脑 | Python 3.10 或更高版本、`ssh` 和 `scp`。打包只用 Python 标准库，无需安装 MaixPy 或其他 Python 包 |
| MaixCAM2 | 摄像头、麦克风、扬声器、触摸屏，已开启 SSH，允许使用 root 登录。记下板子的 IP 地址，确保电脑能访问它 |
| 板端系统 | MaixPy、Python 3.10 或更高版本、`websockets` 15 或更高版本，以及启用回声消除的面壁 `map_omni_cam2` 套件 |
| 面壁 MAP | 板子能访问 `api.modelbest.cn`。准备可调用 `minicpm-o5-realtime` 的密钥。安装指导和纸飞机折叠还需要 `MiniCPM-V-4.7-35B-A3B` 的权限和额度 |

### 1. 在电脑上获取源码

在 GitHub 仓库首页点 **Code**，复制 HTTPS 地址，用 `git clone` 克隆仓库。也可以选 **Code → Download ZIP**，下载后先解压。GitHub 下载的源码 ZIP 不能直接安装到板子上。

打开源码文件夹，确认能同时看到 [app.yaml](./app.yaml)、[main.py](./main.py) 和 [icon.png](./icon.png)。在这个文件夹里打开 **PowerShell**（Windows）或**终端**（macOS / Linux），执行以下命令。

```sh
python --version
python -c "from pathlib import Path; print(Path('app.yaml').read_text(encoding='utf-8'))"
```

确认 Python 版本至少为 3.10，第二条命令输出包含 `id: ominicoach` 和 `version: 1.6.0`。若系统使用 `python3` 或 Windows 的 `py -3`，请把下文**电脑端**命令开头的 `python` 换成对应命令。

### 2. 在电脑上生成安装包

在同一个终端中，**一次复制并执行下面整个代码块**。它按 v1.6.0 的文件清单打包，自动添加板端需要的 `ominicoach/` 目录。源码文件夹叫什么名字都可以。

```sh
python -c "
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
import hashlib

files = ('app.yaml', 'icon.png', 'main.py', 'bridge.py', 'guide.py',
         'duplex.py', 'noise.py', 'coach_display.py')
missing = [name for name in files if not Path(name).is_file()]
if missing:
    raise SystemExit('Missing files: ' + ', '.join(missing))

package = Path('dist/ominicoach_v1.6.0.zip')
package.parent.mkdir(exist_ok=True)
with ZipFile(package, 'w', compression=ZIP_DEFLATED) as archive:
    for name in files:
        archive.write(name, 'ominicoach/' + name)
with ZipFile(package) as archive:
    if archive.testzip() is not None:
        raise SystemExit('ZIP check failed')
    for name in archive.namelist():
        print(name)
print('Package:', package.resolve())
print('SHA256:', hashlib.sha256(package.read_bytes()).hexdigest())
"
```

成功后会列出 8 个以 `ominicoach/` 开头的文件、安装包路径和 SHA-256 校验值。**保留这串校验值**，稍后用它检查上传是否完整。再次运行会覆盖本地同名安装包。

只需上传新生成的 **`dist/ominicoach_v1.6.0.zip`**。无需运行 `tools/release.py`，也无需上传源码目录、测试文件或密钥。

### 3. 从电脑上传到板子

保持电脑终端位于源码根目录。把下面两处 `BOARD_IP` 替换成板子的实际 IP 地址。第一条命令成功后再执行第二条，按提示登录。

```sh
scp ./dist/ominicoach_v1.6.0.zip root@BOARD_IP:/root/
ssh root@BOARD_IP
```

**从这里开始，所有安装命令都在板子的 SSH 终端运行。** 先计算板子收到的文件的校验值。

```sh
python3 -c "from pathlib import Path; import hashlib; print(hashlib.sha256(Path('/root/ominicoach_v1.6.0.zip').read_bytes()).hexdigest())"
```

将输出与第 2 步的 `SHA256` 逐字比对。若不一致，先重新上传，校验通过后再继续。

### 4. 检查板端环境

先退出开发模式和其他占用摄像头、麦克风或扬声器的应用，确认系统升级已结束。下面的命令用于检查板子上的依赖。

```sh
python3 -c 'import sys, maix, websockets; from websockets.asyncio.client import connect; print(sys.version, websockets.__version__)'
ls -l /maixapp/apps/gen_app_info.py /maixapp/share/font/SourceHanSansCN-Regular.otf
command -v systemd-run
command -v unshare
command -v mount
ls -l /maixapp/modelbest/current/apps/map_omni_cam2/
```

确认 Python 模块能正常导入、版本符合要求，三个系统命令都能找到。套件目录需要包含 `o5-harness-rs`、`o5-axera-capture`、`o5-hwref-capture`、`feeder_camera.py`、`feeder_display.py`、`config.example.json` 和 `assets/`。缺少组件时请先检查设备固件和厂家套件，源码打包不会安装这些系统依赖。

### 5. 在板子上配置 MAP 密钥

应用从 `/etc/ominicoach/map.key` 读取密钥。目录和文件都应归 root 所有，权限分别为 `700` 和 `600`。已经配置过的设备可用 `ls -ld /etc/ominicoach /etc/ominicoach/map.key` 检查权限，确认后跳到下一步。

首次配置时，请在交互式 SSH 终端运行以下代码，看到 `MAP Key` 提示后再粘贴密钥。输入不会回显，已有文件不会被覆盖。请勿把密钥放进源码、命令行参数或 Issue。

```sh
python3 - <<'PY'
import getpass
import os
import warnings
from pathlib import Path

warnings.simplefilter("error", getpass.GetPassWarning)
folder = Path("/etc/ominicoach")
if os.geteuid() != 0 or folder.is_symlink():
    raise SystemExit("请使用 root 并检查凭证目录")
folder.mkdir(mode=0o700, exist_ok=True)
if folder.stat().st_uid != 0:
    raise SystemExit("目录所有者应为 root")
path = folder / "map.key"
if path.exists() or path.is_symlink():
    raise SystemExit("密钥文件已存在，未覆盖")
folder.chmod(0o700)
key = getpass.getpass("MAP Key: ").strip()
if not 1 <= len(key) <= 4096 or not all(33 <= ord(c) <= 126 for c in key):
    raise SystemExit("密钥格式不正确")
os.umask(0o077)
with path.open("x", encoding="ascii") as f:
    f.write(key)
PY
```

### 6. 在板子上安装并刷新桌面

以下命令用于首次安装。设备忙或存在同名应用时会停止。请保留厂家管理的 `/maixapp/modelbest/` 目录，应用应安装在 `/maixapp/apps/` 下。

```sh
(
  set -eu
  cd /maixapp/apps
  test ! -e /maixapp/modelbest/run/busy || { echo "请先退出当前会话"; exit 1; }
  test ! -e ominicoach && test ! -L ominicoach || { echo "已有同名应用，请先备份"; exit 1; }
  python3 -m zipfile -e /root/ominicoach_v1.6.0.zip .
  test -f ominicoach/main.py
  grep '^version:' ominicoach/app.yaml
  python3 gen_app_info.py
)
```

确认输出包含 `version: 1.6.0`，且应用索引生成成功。安装后的主程序路径应为 `/maixapp/apps/ominicoach/main.py`。若桌面没有立即显示新图标，请重新进入桌面。

**升级与回退**　退出应用，备份 `/maixapp/apps/app.info`，将旧的 `ominicoach/` 整个移到应用目录之外，再安装新版本。需要回退时，先移出新版本，恢复旧目录，然后在 `/maixapp/apps/` 下重新执行 `python3 gen_app_info.py`。密钥可沿用。

### 7. 验证安装

> [!NOTE]
> **数据与费用**　点选入口后会启动实时会话，默认使用视频模式。面壁 MAP 会接收会话音频，在视频模式下还会接收相机画面。逐步复核还会多次发送请求，每次包含当前步骤的判断条件和一张 JPEG，可能产生额外费用。请在开始前移开敏感资料，并告知画面内或麦克风附近的人。
>
> 应用关闭了原生长期对话记忆和音频调试转储。正常退出时会清理 `/run` 下的临时会话目录，保留设备上的密钥。云端数据处理与计费以服务提供方的约定为准。

1. 在板子桌面打开 **ominicoach**。看到四个入口，说明应用已加载。
2. 准备一张 A4 纸，点 **纸飞机折叠**，问“第一步怎么折？”确认扬声器能播放回答。
3. 按下面的说明完成第一折。保持视频模式，等屏幕从 `1/5` 变成 `2/5`，确认视觉复核能推动步骤前进。

## 折一架纸飞机

把一张白色 A4 纸竖放在深色桌面上，让镜头拍到整张纸。选择 **纸飞机折叠**，保持视频模式。

**第一折压实后先别展开。** 松开手，等屏幕从 `1/5` 变成 `2/5`。如果马上把纸摊开，镜头就看不到第一步要找的窄长矩形。

| 步骤 | 动手做 | 留给镜头看的特征 |
| --- | --- | --- |
| 1 · 中线 | 把左长边对齐右长边，压实折痕 | 窄长的矩形 |
| 2 · 机头 | 展开，把上面两个角折到中线 | 一端有尖角，另一端保留宽大的矩形 |
| 3 · 收窄 | 把两条斜边再向中线折一次 | 两条长斜边向尖端收拢 |
| 4 · 机身 | 沿中线把右半边向后折，侧放机身 | 合拢后窄长、带尖的侧面轮廓 |
| 5 · 双翼 | 留约两厘米机身，平行于折边折下一翼，翻面折另一翼，再展开双翼 | 机身两侧各有一片展开的机翼 |

每次等屏幕换到下一步再继续。最后看到“本段可见条件已核对”，就可以试飞了。

## 指导自己的项目

选择 **安装指导**，把零件和参照图一起放进画面。下面用一座积木桥演示如何修改和确认计划。

| 时机 | 你可以说 |
| --- | --- |
| 说明目标 | “我想照这张图搭一座桥。桌上有两块蓝积木和一块黄色长板，先说说你打算怎么搭。” |
| 屏幕显示“待确认” | “两个桥墩之间要留出让这辆小车通过的空隙，重新说一下计划。” |
| 听完修改后的计划 | “确认，按这个计划开始。” |
| 还没放好零件 | “等一下，我手里这块应该横着放吗？” |
| 已经放好零件 | “我调整好了，请重新检查这一步。” |

拿在手里时，可以问助手有没有选对零件。要核对安装结果，请把零件放到操作位置，让镜头看清它与其他零件的相对位置。说“好了”可以请求重新取图，无法直接跳步。即使桥的外形通过核对，小车能否通过也要实际试一下。

### 切换、暂停与退出

- **切换音视频**　底部模式键可切换音频和视频。纯音频下可以继续聊天，步骤会等到有新画面后再核对。若回到待机页，点“开始对话”。
- **暂停采集**　在会话页点左下角“暂停”，等屏幕显示“已暂停采集”。点“继续会话”会新建实时连接，保留本次应用进程中的计划和步骤。
- **结束使用**　点右上角“退出”，或在暂停页点“结束退出”。退出应用后不保留进度。自由对话使用原生界面和原生控制键。

## 工作原理

**语音回答和步骤推进由不同的流程处理。** 实时模型负责听懂问题、讲解和提出计划。视觉模型只看当前步骤和一张新画面。设备负责判断这份结果能否用于当前步骤。

```mermaid
flowchart LR
    subgraph Device["MaixCAM2"]
        H["O5 采集与播放"] <--> B["本地会话中继"]
        B <-->|计划与复核结果| G["步骤管理"]
        G --> U["屏幕提示与方向图"]
    end
    subgraph Cloud["面壁 MAP"]
        R["MiniCPM-o5 实时对话"]
        V["MiniCPM-V 视觉复核"]
    end
    B <-->|实时音视频与工具调用| R
    B -->|当前步骤与单张 JPEG| V
    V -->|符合、未符合、看不清或无目标| B
```

1. **制定计划**　安装指导通过 `propose` 提交一段 1–8 步的计划。每步包含动作、对象、方向和 1–4 项可见条件。修改要求会生成新版本，`confirm` 只有匹配最新版本才生效。
2. **独立复核**　视频可用时，应用按需选取新画面，复核请求的最短启动间隔为 3.5 秒。安装指导检查目标、摆放方向和全部可见条件。折纸练习只看当前外形，允许旋转或用手扶住纸张。
3. **更新进度**　设备核对会话、计划版本、步骤、复核轮次和画面时间。一次有效的肯定结果只推进一步。`recheck` 会让旧证据失效，暂停前或修改计划前发出的请求即使晚到，也不能推进新步骤。

例如，折纸时模型可以回答“两个角要折向中线”。只有视觉模型在新画面中识别到尖角和宽大的矩形底部，且结果通过设备端校验后，屏幕才会从 `2/5` 变为 `3/5`。屏幕上的文字和方向箭头仅用于显示，不会叠加到送去复核的照片里。

## 本地开发

以下测试可选。在电脑的源码根目录运行，建议使用独立的 Python 3.10+ 环境。只想安装应用的用户可直接按[源码打包和安装步骤](#从源码打包并安装)操作。

### 运行测试

```bash
python -m pip install "websockets>=15"
python -X utf8 -B -m unittest discover -s tests -v
```

[测试集](./tests/)覆盖计划变更、过期结果、插话处理、降噪和进程管理。[回环测试](./tests/test_loopback.py) 在本机模拟 O5、实时服务和视觉复核，无需设备或 MAP 密钥。部分用例依赖 Linux 的 `/proc`、POSIX shell 或目录符号链接，环境不满足时会跳过。

### 阅读源码

| 模块 | 职责 |
| --- | --- |
| [main.py](./main.py) | 首页、凭证检查、原生引擎启动与会话清理 |
| [bridge.py](./bridge.py) | 本地 WebSocket 中继、实时连接、工具调用和视觉请求 |
| [guide.py](./guide.py) | 计划校验、折纸示例、复核结果与步骤推进 |
| [duplex.py](./duplex.py) · [noise.py](./noise.py) | 插话判断、播放回声参考、迟到音频过滤和上行降噪 |
| [coach_display.py](./coach_display.py) | 屏幕提示、方向示意图和触控处理 |
| [tools/trial.py](./tools/trial.py) | 在电脑端生成单文件试跑脚本。例如 `python -B tools/trial.py --example` 生成 `dist/example_trial.py`，不会连接设备 |

## 常见问题

| 现象 | 建议检查 |
| --- | --- |
| 电脑提示 `Missing files` 或找不到 `app.yaml` | 确认源码已完整下载并解压。请在能直接看到 `main.py` 和 `app.yaml` 的目录中打开终端。 |
| 上传时提示找不到本地 ZIP | 确认第 2 步已打印 `Package` 和 `SHA256`。从源码根目录运行 `scp`，路径要包含 `dist/`。 |
| 运行 `tools/release.py` 出现 `AssertionError` | 该脚本还会检查公开源码中未包含的历史试跑记录。请使用第 2 步的 Python 命令直接打包。 |
| 桌面找不到应用 | 确认主程序位于 `/maixapp/apps/ominicoach/main.py`，没有重复嵌套目录。检查应用索引是否生成成功，再重新进入桌面。 |
| 打开后立即返回 | 先查设备是否正忙、O5 套件和字体是否齐全。若点选入口后才退出，再检查密钥的路径、所有者和权限。 |
| 画面正常但听不到回复 | 检查原生麦克风开关、扬声器音量和蓝牙输出。在“双工对话”中说“检查链路”，可请求统计接下来 6 秒的音频包、视频帧和返回音频片段。 |
| 能聊天，步骤却没有变化 | 确认选了安装指导或折纸入口、已确认计划并开启视频。移开遮挡，露出物体边缘和相对位置，再说“请重新检查这一步”。 |
| 提示“复核排队中”或“复核较慢” | 保持目标在画面内，等待自动重试。若提示鉴权失败、权限不足或额度异常，请分别检查 MAP 密钥、视觉模型权限和账户余额。 |
| 进入设置后步骤消失 | 设置、待机和结束页面使用原生界面。返回正在运行的会话页即可查看步骤。 |

提交 Issue 时，请附上应用版本、设备固件版本、所选入口、音视频模式、复现步骤和屏幕提示。需要诊断信息时，可摘录标准输出中 `COACH` 的 `guide_stats` 计数。`audio_forwarded` 表示已转发的输入音频包数，`replies_forwarded` 表示已发给原生端的回复片段数。实际是否出声请单独说明。请勿上传密钥、完整会话日志或含有个人信息的画面。

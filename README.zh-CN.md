# macos-gaokun3（`dev` 分支 · macOS 27.3.1 / `26C91`）

[English](README.md) · **简体中文**

为 **华为 MateBook E Go（`gaokun3`，高通 SC8280XP / Adreno 690 / WCN6855）** 打造的简洁、开箱即用、可复现的 **macOS 27.3.1（`26C91`）** 移植仓库，基于 [UniXNU](https://github.com/UniXNU/UniXNU) 与 [NativeMetal](https://github.com/UniXNU/NativeMetal) 构建。

硬件实测状态与已知边界见 [STATUS.md](STATUS.md)，完整命令清单、分区细节与首启排查见 [REPRODUCE.md](REPRODUCE.md)。

## 直接下载（开箱即用成品镜像）

- **完整开箱即用镜像包（OneDrive 网盘）**：**[gaokun3-macos](https://1drv.ms/f/c/ff4d884b3727a25f/IgAhRIXHimFdSImZo9s0NRxPAXo-RRgZsYwvMbfz1JMewUs?e=gWlAYa)** —— 包含 `MAC27EFI.img.zst`、2 GiB 分片 `Shared.raw.zst.part-*`、`flash-gaokun3.sh`、`identity.py`、`grow_apfs.py`、`SHA256SUMS` 与 `README-FLASH.txt`。无需 Fork、无需 Mac，进入最新 `gaokun3-26C91-*` 目录将全部文件下载到平板 Linux 同一文件夹后即可直接刷入。
- **纯 EFI + 驱动包（GitHub Actions）**：可在 [Actions](https://github.com/gaokun3/macos/actions/workflows/build-tablet-image.yml) 最新通过的构建底部直接下载 `gaokun3-26C91-esp-*`。

### AI 助手一键引导提示词（刷机 / 构建复现）

> 如果你在平板 Linux 或开发机上使用 AI 终端助手（Claude Code / Codex / Gemini / Antigravity），可直接复制下方提示词，让它严格按「先只读预检、确认后再写入」的安全流程带你完成分区刷机或自定义构建：

```text
请严格按照本仓库的 REPRODUCE.md 和 tools/flash-gaokun3.sh 帮我在华为 MateBook E Go（gaokun3）上安装或更新 macOS 27.3.1（26C91）：
1. 先只读检查当前 NVMe 分区布局（lsblk -o NAME,SIZE,FSTYPE,PARTLABEL,MOUNTPOINT 与 sudo sgdisk -p /dev/nvme0n1），确认磁盘任意位置（盘首/盘中/盘尾）是否存在 ≥ 65 GiB 未分配空间，或是否已有 MAC27EFI / macOS 分区；不要直接改动分区。
2. 核对下载目录中的全部镜像与校验文件齐全后，先运行默认【只读预检模式】：首次安装使用 `sudo ./flash-gaokun3.sh --auto-partition --disk /dev/nvme0n1 --dir <目录>`，已有系统仅升级内核使用 `sudo ./flash-gaokun3.sh --esp-dev <EFI分区> --esp-only --dir <目录>`。
3. 将完整的预检方案（保持不动的 Windows/Linux 分区、选中的空闲空间或目标分区、三码 IDENTITY.BIN 方案）展示给我，等待我明确确认后再加 `--yes` 执行实际分区与刷写。
（如果我需要修改 build.env 并通过 GitHub Actions 或本地 Mac 复现构建，请直接按 REPRODUCE.md 逐步引导我完成。）
```

## 默认开箱包含的功能

所有已经过真机验证的硬件驱动和体验优化在 `dev` 分支均默认编译并启用，不再需要挑选历史变体，也不再需要手抄平板的 GPT `PARTUUID`：

- **macOS 27.3.1（`26C91`）单容器四卷共享 APFS**（`System` / `Data` / `AppOS` / `SystemOS`），默认启用 **Portable GPT** 便携匹配模式（开机按容器 UUID、分区大小与主备 GPT CRC 安全识别目标分区），完整保留 `Data` 卷服务目录元数据（`com.apple.rootless` / `SF_RESTRICTED`），预建可直接 `sudo` 的管理员账号（默认 `gaokun` / `0000`）
- **Adreno 690 M9 GPU**（GMEM 分块渲染 + 私有 UBWC4、512 MiB 缓冲上限、Mesa IR3 寄存器压力调度、小缓冲视图复用），默认包含进程独立 GPU 页表与别名隔离、分进程 CP 环背压、完整 DCVS 调频阶梯（含视频硬解防抖）、120 Hz DPU8 双 VIG 硬件旋转以及**原生无黑块扁平菜单栏**
- **Iris VPU2 VideoToolbox 视频硬解**（默认开启 H.264 / HEVC Main / Main10 / **VP9 Profile 0 & 2**；另支持 `--iris-encode` 可选开启 H.264 / HEVC Main 硬件编码）
- **内置双扬声器与内置麦克风**（仓库已直接内置 `firmware/qcadsp8280.mbn` 供 `AdspTrial.efi` 打包，配套输出 `GaokunAudio.driver` 与 `GaokunMic.driver`）
- **8 核 Edge 调度**、EPSS 动态 CPU/L3 调频、RSC CPU 空闲与 GMU 四档带宽投票、CPU/MMU LLCC 缓存片、Inner Shareable 内存一致性、桌面级 XNU 资源配额、后台守护进程小核绑定、NVMe APST 节电以及合盖息屏待机
- **WCN6855 `ath11k` Wi-Fi**（自动重连、PHY 模式、BPF 抓包、已连网后台扫描抑制）、**HX83121A SPI6 触屏**（空闲降频与跳频）、**华为磁吸键盘盖与触控板**、**USB-C 左侧 C0 10 Gbps 高速模式**、EC 电池电量、双路背光与实体按键

## 复现流程大纲

你并不需要手头有一台 Mac 才能编译内核、GPU 插件、Wi-Fi 或 EFI 引导。本仓库同时支持 **GitHub Actions 云端出包** 与 **本地构建**，两者共用根目录的 [`build.env`](build.env) 配置文件和 `tools/` 下的同一套脚本。

### 方式一：GitHub Actions 云端构建 + Linux 下直接刷入（推荐）

1. **按需修改 [`build.env`](build.env)**：先 Fork 本仓库（如果想直接通过 Actions Artifact 下载完整 `Shared.raw.zst`，请将 Fork 设为 **Private** 私有仓库；公开仓库只会产出开源的 EFI 与驱动包，或可通过 `rclone` 把系统镜像传到你自己的网盘）。打开根目录的 `build.env`，填好想要的 APFS 容器容量（默认 `64` GiB）、初始用户名和输出方式即可。管理员初始密码默认为 `0000`，只要在仓库 Secrets 里配置了 `MACOS_ADMIN_PASSWORD` 就会自动覆盖默认值；如果希望首次开机自己走设置助理建账号，把 `IMAGE_NO_USER` 改成 `true` 即可。
2. **手动触发云端出包**：镜像构建**不会在 `push` 时自动触发**，需要出新包时手动通过 `workflow_dispatch`（Run workflow）触发即可；手动填写的非空参数优先级更高，留空或保持 `inherit` 的项自动继承 `build.env`。
3. **云端流水线如何工作**：所有重编译任务——包括 AArch64 EFI 三件套、`AdspTrial.efi`、扬声器/麦克风 HAL、`ath11k` Wi-Fi 核心、Mesa 与 M9 GPU 插件、5 份内核旋转着色器、完整的 `26C91` XNU 内核以及最终的 1 GiB `MAC27EFI.img.zst`——全部跑在 **ARM64 Linux（`ubuntu-24.04-arm`）+ iDroid 无头 Xcode 27.3** 上；`macos-15-intel` 节点仅做零编译的 `Shared.raw` APFS 组装，并**自动把 `GaokunAudio.driver`、`GaokunMic.driver` 和视频硬解固件 `qcvss8280.mbn` 预装进 `Data` 卷**。
4. **在平板的 Linux 环境下自动分区并刷入**：平板进入 Linux ARM64 系统（Ubuntu / Fedora 均可，先安装 `gdisk zstd mtools parted`），只要内置 NVMe 任意位置（盘首、盘中或盘尾均可）留有至少 `1 GiB + IMAGE_SIZE_GIB`（默认 65 GiB）的**未分配空闲空间**，运行 `sudo ./flash-gaokun3.sh --auto-partition --expand-tail --disk /dev/nvme0n1 --dir .` 即可只读预检并自动规划分区（随系统语言自动显示中英文提示），确认不动 Windows/Linux 分区后加 `--yes` 一步完成分区、个性化三码、刷写与原地扩容（也可先按 64 GiB 刷入，日后随时用 `--grow-macos` 无损扩满尾部空闲区，无需重刷或重编内核）；也继续支持手动建好分区（`--esp-dev`/`--macos-dev`）及兼容已扩容分区的 `--esp-only` 升级。不确定该传哪些参数时，直接运行 `sudo ./flash-gaokun3.sh`（或加 `-i`）进入交互向导：自动列出磁盘、分区、空闲区与镜像目录，先做只读预检并打印等效命令行，输入 `yes` 后才会写入。
5. **首次进入 macOS 即开箱即用**：开机进桌面后，扬声器、麦克风、Iris 视频硬解、M9 GPU、120 Hz 旋转、Wi-Fi、触屏与键盘盖全部自动生效，无需再手工拷贝任何驱动或固件；若沿用了默认密码 `0000`，进系统后记得及时修改。

### 方式二：本地构建（macOS 宿主机 / Linux 辅助）

1. **拉取依赖并准备配置**：先拉取锁定的公开上游仓库，再通过 HTTP Range 按需拉取 `26C91` 所需的 Apple DMG（不必完整下载 24 GiB 的 IPSW）。如果你想在本地长期覆盖 `build.env` 里的容量或用户名而不弄脏 Git 工作区，建一份被忽略的 `build.local.env` 即可。
2. **编译引导、音视频、GPU 与内核**：编译 EFI 引导组和 `AdspTrial.efi`（自动读取仓库内置的 `firmware/qcadsp8280.mbn`）、扬声器与麦克风 HAL、Mesa 与旋转着色器、M9 GPU 插件，以及 `26C91` XNU 内核启动包。
3. **组装预装驱动的 `Shared.raw`**：在 macOS 上读取 `build.env` 一键生成四卷共享的 `Shared.raw` 与 `layout.json`——便携式 GPT 已作为内置默认行为无需额外开关，同时工具会自动把 `qcvss8280.mbn` 以及本地刚编好的 `GaokunAudio.driver` / `GaokunMic.driver` 预装进 `Data` 卷。
4. **导出 ESP 并写入平板**：直接导出 ESP 目录（默认自动应用 `daily.flags`、带上 `AdspTrial.efi` 并启用扬声器/麦克风）或打包成 1 GiB `MAC27EFI.img`，随后切到平板的 Linux 环境刷入即可。

## 镜像附加内容总览（EFI 与 APFS）

相对于原版 Apple macOS 27.3.1（`26C91`），本仓库附加的所有引导、内核、驱动与固件均清晰隔离在两处（完整文件树与权限清单见 **[REPRODUCE.md](REPRODUCE.md#镜像附加内容总清单efi-与-apfs-文件树)**）：

- **EFI 分区（`MAC27EFI`，1 GiB FAT32）**：UniXNU 引导链（`BOOTAA64.EFI`、`Gaokun3SlBounce.efi`、`DarwinBoot.efi`、`tcblaunch.exe`、`AdspTrial.efi`）、XNU 内核及配套 `.adt` / `.vroot` / `.trustcache` / `.gpuaddon`（含 M9 `NativeAdrenoMetal.bundle` 与 `apfs_boot_util`）、`WIFI_FW/`（WCN6855 固件）、Visor 菜单项、`GK3LOG.BIN` 持久日志，以及刷机时按机自动生成并持久继承的 `EFI/UniXNU/IDENTITY.BIN`（本机三码）。
- **APFS 容器（`Shared.raw`，四卷共享）**：Apple 原版 `System`、`SystemOS`、`AppOS` 保持封签不改；`Data` 卷预装 `/Library/Audio/Plug-Ins/HAL/{GaokunAudio,GaokunMic}.driver` 与 `/private/var/db/gaokun-video/qcvss8280.mbn`；M9 显卡包、Wi-Fi 后台服务（`unixnu-wpa_supplicant` / `unixnu-absentd`）和可选屏幕键盘由内核在启动时自动校验并挂载到位。

每一步的完整命令、完整附加文件树、分区参数、外置 USB-C 试启动与排障方式，请直接查阅 **[REPRODUCE.md](REPRODUCE.md)**。

## 仓库目录结构

- `build.env` — 本地构建与 GitHub Actions 共用的声明式默认变量（优先级：`workflow_dispatch` / 命令行环境变量 > 本地 `build.local.env` > `build.env`）
- `board/` — SC8280XP 板级配置、设备树、A690/MSM 表、整合后的 `armcpu`/`display` 与 XNU 补丁、日用启动参数 `daily.flags` 及板级驱动源码
- `efi/slbounce/` 与 `efi/adsp/` — 开源 `Gaokun3SlBounce.efi`（EL1→EL2 跳板，含双系统回退）与 `AdspTrial.efi` 音频预加载器
- `firmware/` — 锁定的 GPU、Wi-Fi、Iris 视频与 ADSP（`qcadsp8280.mbn`）固件（见 [firmware/README.md](firmware/README.md)）
- `gpu/` — NativeMetal A690 M9 PM4/AIR 兼容层、内核 GPU 驱动与旋转/UBWC4 着色器
- `pins/` — 锁定的公开上游提交（`sources.lock.toml`）与 Apple `26C91` 元数据（`apple.lock.toml`）
- `tools/` — 本地与云端共用的构建脚本（[命令总览](tools/README.md)、[镜像制作说明](tools/SHARED_APFS.md)、[`flash-gaokun3.sh`](tools/flash-gaokun3.sh)）
- `.github/workflows/` — `host.yml`（ARM64 Linux 单测与 ASan/UBSan）与 `build-tablet-image.yml`（两阶段云端出图流水线）

## 许可说明

详见 [LICENSE](LICENSE)、[NOTICE](NOTICE) 及各源文件头部的 SPDX 标识。分发任何固件或系统镜像前请先阅读 [firmware/README.md](firmware/README.md)。

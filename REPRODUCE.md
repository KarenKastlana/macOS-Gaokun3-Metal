# 从零复现与刷机指南（macOS 27.3.1 / `26C91`）

本文说明如何在 **华为 MateBook E Go（`gaokun3`，SC8280XP / Adreno 690 / WCN6855）** 上通过 **GitHub Actions 云端一键构建** 或 **本地构建** 产出完整的 macOS 27.3.1（`26C91`）可刷入镜像并在 Linux 下写入平板。

> 建议保留平板原有 Windows 分区（`p1`–`p4`）以及一份可启动的 Ubuntu ARM64 救援系统，以便出故障时回退并读取 `GK3LOG.BIN` 持久日志。

**直接下载开箱即用成品镜像（无需 Fork、无需 Mac）**：前往 **[gaokun3-macos (OneDrive)](https://1drv.ms/f/c/ff4d884b3727a25f/IgAhRIXHimFdSImZo9s0NRxPAXo-RRgZsYwvMbfz1JMewUs?e=gWlAYa)**，下载最新 `gaokun3-26C91-*` 目录下的全部文件，然后直接跳到下方 [第 2 节「在 Linux 下刷入平板」](#2-下载产物并在-linux-下刷入平板) 即可。

> **AI 助手一键引导提示词（可直接复制给 Claude Code / Codex / Gemini / Antigravity）**
>
> ```text
> 请阅读本仓库的 REPRODUCE.md、build.env 与 tools/flash-gaokun3.sh，按我的目标协助我完成华为 MateBook E Go（gaokun3）的 macOS 27.3.1（26C91）刷机或构建复现：
> - 若我在平板 Linux 上刷机：先只读检查 `lsblk` 与 `sudo sgdisk -p /dev/nvme0n1`，确认硬盘任意位置（盘首/盘中/盘尾）是否有 ≥ 65 GiB 未分配空间（或已有 MAC27EFI / macOS 分区）；若空间不足，指导我如何安全收缩现有分区；随后先用 `flash-gaokun3.sh` 默认【只读预检模式】核验所有镜像与分区方案，展示给我并等待我明确确认后，再加 `--yes` 执行实际分区与写入。
> - 若我要从零构建自定义镜像：根据我指定的容量/用户名修改 `build.env`（或本地 `build.local.env`），并按 REPRODUCE.md 的 GitHub Actions 云端流水线或本地 macOS 流程逐步执行与校验。
> ```

默认配置**开箱即用**，所有已验证功能直接内置启用，无需任何开关参数：默认即包含 **M9 GPU（GMEM + 私有 UBWC4 + 120 Hz 双 VIG 旋转 + 原生无黑块扁平菜单栏 + Mesa IR3 调度/小缓冲复用）**、**Iris VideoToolbox 视频硬解（H.264 / HEVC Main / Main10 / VP9 Profile 0 & 2）**、**内置双扬声器 + 内置麦克风**、**8 核 Edge + EPSS + CPU/MMU LLCC + 桌面级 XNU 资源配额 + NVMe APST**、**合盖息屏**、**WCN6855 Wi-Fi（含已连网后台扫描抑制）**、**SPI6 触屏**、**磁吸键盘盖/触控板**、**USB-C C0 10 Gbps** 与 **内置便携式 GPT 识别**（无需手抄任何平板 `PARTUUID`）。

---

## 方式一：GitHub Actions 云端构建 + Linux 一键刷入（推荐，无需本地 Mac）

本分支的 [`.github/workflows/build-tablet-image.yml`](.github/workflows/build-tablet-image.yml) 已将**全部编译任务迁至 ARM64 Linux（`ubuntu-24.04-arm`）+ iDroid 无头 Xcode 27.3**：

- **`efi-linux`（`ubuntu-24.04-arm`）**：编译 `UniXNU.efi`、`DarwinBoot.efi`、`Gaokun3SlBounce.efi`、`AdspTrial.efi`（读取仓库内置 `firmware/qcadsp8280.mbn`）。
- **`audio-hal-idroid`（`ubuntu-24.04-arm` + iDroid，独立缓存）**：编译并签名 `GaokunAudio.driver`、`GaokunMic.driver`，尽早解锁 `apfs-macos` 并行组装。
- **`darwin-userspace-idroid`（`ubuntu-24.04-arm` + iDroid，独立缓存）**：编译 `libAth11kCore.a`、交叉编译 Mesa + M9 `NativeAdrenoMetal.bundle`，并在原生 Linux 上编译校验全部 5 份内核旋转 IR3 着色器。
- **`apfs-macos`（`macos-15-intel`，零编译）**：通过 HTTP Range 按需拉取 Apple 26C91 DMG，制作五卷共享 APFS 镜像 `Shared.raw`（完整保留 `Data` 卷服务目录 `com.apple.rootless` / `SF_RESTRICTED` 属性），自动将 `GaokunAudio.driver`、`GaokunMic.driver` 与 `firmware/qcvss8280.mbn` 预装进 `Data` 卷，仅向 Stage B 传递纯哈希策略（`layout.json`、`System.vroot`、`GaokunImages.h`）。
- **`kernel-idroid`（`ubuntu-24.04-arm` + iDroid）**：先在 Linux 宿主机校验 `tcblaunch.exe` SHA-256，然后在 iDroid 内编译 `26C91` XNU 内核并直接运行 `esp_export.py`（保留完整 `codesign` 与 `xcrun dyld_info` 签名校验），退出 iDroid 后在 Linux 校验导出清单和内核 `GK3LAY01` 布局绑定并用 `mtools` 生成 1 GiB FAT32 `MAC27EFI.img.zst` 打包发布。

### 1. 配置 `build.env` 并触发云端构建

本分支参考 `gaokun3/build`，通过根目录 [`build.env`](build.env) 预填构建默认参数（容量、用户名、输出模式等），优先级从高到低为：
**`workflow_dispatch` 手动输入（非空时覆盖） > 环境变量 / `build.local.env`（本地忽略） > `build.env`**。

1. Fork 本仓库（如需通过 Actions Artifact 直接下载 `Shared.raw.zst`，请设为 **Private** 仓库；公开仓库保持 `IMAGE_OUTPUT_MODE="efi-only"` 或改用 `rclone-remote`）。
2. 在仓库 **Settings → Secrets and variables → Actions** 中按需配置：
   - `MACOS_ADMIN_PASSWORD`（**可选**）：设置后将覆盖默认初始密码 `0000`（未设置时自动使用 `build.env` 里的默认密码 `0000`，首次进入桌面后请尽快修改；如需开机首启再建账号可把 `IMAGE_NO_USER=true`）。
   - 若选用 `rclone-remote`：额外配置 `RCLONE_CONFIG_B64`（`base64` 编码的 `rclone.conf`）与 `RCLONE_DEST`。
3. **手动触发构建**（仅 `workflow_dispatch`，不会随 `push` 自动触发）：
   - 从 `dev` 开发并在本地验收。经验证的提交合入 `main` 后，在 **Actions → Build ready-to-flash tablet image (EFI + APFS) → Run workflow** 选择 `main`。默认从 `build.env` 读取配置，使用 `rclone-remote` 发布到已配置的存储。
   - **全程无需填写任何 `PARTUUID`、`esp_serial` 或 LBA 偏移**。

### 2. 下载产物并在 Linux 下刷入平板

构建完成后会得到：
- `MAC27EFI.img.zst`（1 GiB 可直接 `dd` 写入的 FAT32 ESP 镜像，已内置 `tcblaunch.exe`、`AdspTrial.efi`、`Gaokun3SlBounce.efi`、`DarwinBoot.efi`、`UniXNU.efi`、内核、ADT、trustcache、`GK3LOG.BIN` 与 `WIFI_FW/`）
- `gaokun3-esp.tar.zst`（同内容的目录归档，方便增量复制或手动检查）
- `GaokunAudio.driver.tar.zst` 与 `GaokunMic.driver.tar.zst`（macOS CoreAudio 扬声器与麦克风 HAL 插件）
- `Shared.raw.zst`（或其分片 `Shared.raw.zst.part-*`，仅 `private-artifact` / `rclone-remote` 模式产出）
- `flash-gaokun3.sh` 与 `SHA256SUMS`

在平板进入 Linux（Ubuntu ARM64 / Fedora ARM64 均可；`flash-gaokun3.sh` 会根据 `LC_ALL`/`LANG` 自动切换中英文提示，也可用 `--lang zh` 或 `--lang en` 手动指定），先安装所需工具：

```bash
# Ubuntu / Debian:
sudo apt update && sudo apt install -y gdisk zstd mtools parted
# Fedora:
sudo dnf install -y gdisk zstd mtools parted
```

把同一个运行目录的文件下载到同一文件夹。保留原文件名。云端的 `Shared.raw.zst.part-aa`、`part-ab` 等每片最多 2 GiB，最后一片可能更小。脚本逐片核对 SHA-256、整条压缩流及解压后的容器，无需合并。本地打包默认提供单个 `Shared.raw.zst`。两种形式不要混放。

在 Linux 刷机包目录运行 `sudo bash ./flash-gaokun3.sh` 进入向导。先核对分区列表、预期容量和备份方案，输入 `yes` 才写入。以下命令行示例只做预检，确认无误后再在同一条命令末尾加 `--yes`。盘符仅为示例，先用 `lsblk -o NAME,SIZE,PARTLABEL,FSTYPE,MOUNTPOINTS` 查实。开始前备份用户数据，保持供电，卸载要写入的目标分区。

1. **首次安装到未分配空间**

   ```bash
   sudo bash ./flash-gaokun3.sh --auto-partition --disk /dev/nvme0n1 --dir .
   ```

   默认基础镜像 64 GiB，另需 1 GiB EFI。请预留至少 65 GiB 连续、对齐后的未分配空间。脚本先写入基础镜像，再将 APFS 原地扩到所选空闲区的上限。100 GiB 可分约 1 GiB EFI 和 99 GiB macOS。系统只占其中一部分，剩余容量由同一容器的各卷共享。已有 Windows、Linux 分区内的可用空间不会被划走。

   可以从 USB 移动硬盘启动临时 Linux，镜像和分片也可放在 USB 盘上。先运行 `lsblk -o NAME,MODEL,TRAN,SIZE,PARTLABEL,FSTYPE,MOUNTPOINTS`，按型号、容量、接口和已有分区核实内置盘。向导用“第 1 步”等标明阶段，方括号内的数字是可选项。选择 `[1]` 后要明确选盘，识别为 USB 的整盘不列入编号候选。手动输入路径或指定 `--disk` 时请自行核对，勿选启动盘。

   仅支持 512 字节逻辑扇区的 GPT 目标盘。盘首、盘中和盘尾都能安装。按物理位置寻找一整段未分配空间，不跨越相邻分区，也不拼接多段空间。自动安装会修改主备 GPT，先备份重要数据。已有同名同类型的 macOS 分区时自动安装会拒绝继续。选 `[4]` 会覆盖所选分区，请勿把 Windows 或 Linux 的 EFI 分区当成 MAC27EFI。

   多段空间满足时，用 `--gap 2` 等指定一段。要留出空间可用 `--max-gib 80` 限制 macOS 容量。当前上限为 1354 GiB。若后来出现紧接分区尾部的空闲空间，可先运行 `sudo bash ./flash-gaokun3.sh --grow-macos --disk /dev/nvme0n1` 预检。

2. **已有分区完整重刷，会清空 macOS 数据**

   ```bash
   sudo bash ./flash-gaokun3.sh --esp-dev /dev/nvme0n1p7 --macos-dev /dev/nvme0n1p8 --dir .
   ```

   选择 1 GiB 的 `MAC27EFI` 和不小于基础镜像的 `macOS` 分区。更大目标必须已是名为 `macOS` 的 Apple_APFS，容量须为 4 KiB 整数倍。脚本保持分区边界，写入后把容器扩回原分区大小。设备身份可以继承，个人文件需要另行备份。

3. **仅更新内核 / EFI（保留现有 `Data` 与 APFS 容器）**：
   - 使用 `--esp-only`（脚本会先严格核对现有 APFS 容器与全部五卷 UUID，并自动备份旧 `MAC27EFI`）：
     ```bash
     sudo bash ./flash-gaokun3.sh --esp-dev /dev/nvme0n1p7 --esp-only --dir .
     ```
   - **一机一码与升级继承（三码 / `IDENTITY.BIN`）**：云端 `MAC27EFI.img.zst` 保持通用占位（避免多人撞码）；首次刷入时，`flash-gaokun3.sh` 会自动调用同目录的 `identity.py` 为当前平板生成一套符合 Apple 2021+ 规范的 64 字节 `IDENTITY.BIN`（10 位大写序列号 + 17 位 MLB + 本地单播 ROM + 8 字节 ECID，兼容一加 `DRID` v2 格式），注入 `kernel-rw2.macho.adt`（含 V3 NVRAM `MLB`/`ROM`）并持久保存在 `MAC27EFI/EFI/UniXNU/IDENTITY.BIN`。后续 `--esp-only` 升级时会自动从旧 `MAC27EFI`（优先 `IDENTITY.BIN`，兼容读取旧版已个性化的 `.adt`）无损继承原有三码，不丢 Keychain / 登录状态；如需指定已有三码可加 `--identity <profile.bin>`。
   - 刷写完成后重启平板，按 **F12** 选择 **MAC27EFI** 启动项进入 UniXNU macOS 27.3.1。

### 3. 首次进入 macOS 说明（已预装，无需手工拷贝）

通过 `build-tablet-image.yml` 或本地 `make shared-apfs` 生成的 `Shared.raw` **已经将以下运行时组件以 `root:wheel` 权限预装进了 `Data` 卷**，首次开机即生效：
- `/Library/Audio/Plug-Ins/HAL/GaokunAudio.driver`（双扬声器 CoreAudio HAL）
- `/Library/Audio/Plug-Ins/HAL/GaokunMic.driver`（内置麦克风 CoreAudio HAL）
- `/private/var/db/gaokun-video/qcvss8280.mbn`（Iris VPU2 视频硬解固件，`0444`）

如果是**仅刷入了 `MAC27EFI.img` 升级旧系统**（未重写 `Shared.raw`），可按需手动补装或更新这三个文件：

```bash
sudo mkdir -p /Library/Audio/Plug-Ins/HAL
sudo tar -I zstd -xf GaokunAudio.driver.tar.zst -C /Library/Audio/Plug-Ins/HAL/
sudo tar -I zstd -xf GaokunMic.driver.tar.zst   -C /Library/Audio/Plug-Ins/HAL/
sudo killall coreaudiod

sudo mkdir -p /private/var/db/gaokun-video
sudo install -o root -g wheel -m 0444 firmware/qcvss8280.mbn /private/var/db/gaokun-video/qcvss8280.mbn
```

---

### 浏览器兼容设置

新镜像为预建账户写入 `disabled.501.plist`，并在 Data 卷的 `/Library/LaunchAgents` 中安装 `org.gaokun3.browser-compat.plist`。本地用户进入图形桌面时，它在该用户的会话中停用启动失败的通行密钥代理，随后退出。已有明确启用或停用设置的用户保持原选择。Chrome 和 Edge 仍需从官方安装。此兼容设置会使系统通行密钥弹窗不可用，系统签名检查保持原样。

五卷镜像通过[软件密钥服务](board/gaokun3/SYSTEM_KEYCHAIN.md)支持创建本地账户和重启后登录。没有硬件安全隔区，不支持 FileVault。升级时请保留原设备身份、Data 和 Preboot。旧内核可能无法使用新版保存的项目。Apple 账户登录仍未解决。

仅升级 EFI 不会把上述登录任务写入旧 Data。如果旧系统上的浏览器卡在通行密钥查询，请先正常退出浏览器，再由受影响的桌面用户执行以下命令，无需 sudo。

```sh
agent=com.apple.AuthenticationServicesCore.AuthenticationServicesAgent
domain="gui/$(id -u)"
launchctl disable "$domain/$agent"
if launchctl print "$domain/$agent" >/dev/null 2>&1; then
    launchctl bootout "$domain/$agent"
fi
launchctl print-disabled "$domain" | grep -F "$agent"
```

如需恢复，执行以下命令并注销后重新登录。

```sh
launchctl enable "gui/$(id -u)/com.apple.AuthenticationServicesCore.AuthenticationServicesAgent"
```

### 日用启动参数

`gk3=1` 启用板级默认值。生成 EFI 时先确认内核包含同一套默认值，再精简菜单。显式参数优先，用户态和固件需要直接读取的参数继续保留。导出校验包含音频引导器附加的 14 个字符，总长最多 935 个字符。查看刷新率用 `sysctl kern.gaokun_hz`。升级时务必保留原设备身份和 Data 卷。

## 镜像附加内容总清单（EFI 与 APFS 文件树）

以下列出本构建产物相较于原版 Apple macOS 27.3.1（`26C91`）所附加的**全部文件与来源**，方便审计与排障。

### 1. EFI 分区（`MAC27EFI`，1 GiB FAT32）

```text
MAC27EFI/
├── tcblaunch.exe                                # 旧版高通 EL1→EL2 SMC 跳板（来自 gaokun3/packages）
├── GK3LOG.BIN                                   # 4 MiB 预分配持久内核日志（带 GK3LOG01 头与 CRC）
├── SHA256SUMS                                   # 导出目录全部文件的 SHA-256 校验清单
├── loader/
│   └── entries/
│       └── gaokun3-unixnu.conf                  # Visor 图形引导菜单项，指向 /EFI/BOOT/BOOTAA64.EFI
├── WIFI_FW/                                     # WCN6855 Wi-Fi 固件（来自仓库 firmware/wcn6855/）
│   ├── amss.bin
│   ├── board-2.bin
│   ├── m3.bin
│   └── regdb.bin
└── EFI/
    ├── BOOT/
    │   └── BOOTAA64.EFI                         # UniXNU AArch64 引导入口（make efi）
    └── UniXNU/
        ├── unixnu.toml                          # 启动菜单与全功能内核启动参数（daily.flags + gk-spk=1 gk-mic=1）
        ├── IDENTITY.BIN                         # [刷机自动生成并持久化] 64 字节本机三码（Serial/MLB/ROM/ECID，升级自动继承）
        ├── Drivers/
        │   ├── Gaokun3SlBounce.efi              # 开源 EL1→EL2 UEFI 驱动（含双系统回退）
        │   └── DarwinBoot.efi                   # UniXNU Darwin 加载驱动
        └── Payloads/
            ├── AdspTrial.efi                    # ADSP 预加载应用（内嵌仓库 firmware/qcadsp8280.mbn）
            ├── kernel-rw2.macho                 # 26C91 XNU 内核（含 ath11k、M9 KMD、Iris VT、ADSP、EPSS 等）
            ├── kernel-rw2.macho.adt             # SC8280XP 8 核 Apple DeviceTree
            ├── kernel-rw2.macho.vroot           # APFS 只读卷 SHA-256 根哈希校验表（System.vroot）
            ├── kernel-rw2.macho.trustcache      # 合并后的 Apple + GPU + BootShim + OSK + Wi-Fi 信任缓存
            └── kernel-rw2.macho.gpuaddon        # 打包的 M9 NativeAdrenoMetal.bundle + apfs_boot_util
```

### 2. APFS 容器（`Shared.raw`，五卷共享）

| 角色或卷 | 挂载点 | 用途 |
|---|---|---|
| System / Macintosh HD | `/` | 只读根卷。与 Data 同组，安装器按卷组解析可写路径 |
| Data | `/System/Volumes/Data` | 应用、用户目录、可写系统数据、安装沙箱 |
| Preboot | `/System/Volumes/Preboot` | 独立的 APFS 启动卷，提供两个组件挂载点 |
| SystemOS | `/System/Volumes/Preboot/Cryptexes/OS` | 密封的系统组件和动态链接共享缓存 |
| AppOS | `/System/Volumes/Preboot/Cryptexes/App` | 密封的应用组件 |

旧四卷安装缺少 Preboot，无法只换 EFI 升级为五卷。请先把需要的文件备份到其他磁盘，再完整重装。日后只换内核时仍需使用匹配这组卷 UUID 的启动包。

- **`Data` 卷（可读写卷）**附加内容：

```text
/System/Volumes/Data/
├── Library/
│   ├── Audio/Plug-Ins/HAL/
│   │   ├── GaokunAudio.driver/                  # [预装于 Shared.raw] 48 kHz 双声道扬声器 HAL（root:wheel）
│   │   │   └── Contents/{Info.plist, MacOS/GaokunAudio, _CodeSignature/CodeResources}
│   │   └── GaokunMic.driver/                    # [预装于 Shared.raw] 48 kHz 单声道麦克风 HAL（root:wheel）
│   │       └── Contents/{Info.plist, MacOS/GaokunMic, _CodeSignature/CodeResources}
│   ├── GPUBundles/
│   │   └── NativeAdrenoMetal.bundle/            # [开机由 kernel-rw2.macho.gpuaddon 自动释放] A690 M9 Metal 插件
│   ├── Gaokun3/
│   │   ├── unixnu-wpa_supplicant                # [开机由内核自动释放] WCN6855 WPA 客户端
│   │   ├── unixnu-absentd                       # [开机由内核自动释放] Wi-Fi 协同守护进程
│   │   ├── gaokun-wpa.conf                      # [开机由内核自动释放] wpa_supplicant 配置
│   │   └── gaokun-osk                           # [开机由内核自动释放] 登录/锁屏辅助屏幕键盘代理
│   ├── LaunchDaemons/
│   │   └── org.gaokun3.wifi.supplicant.plist    # [开机由内核自动释放] Wi-Fi LaunchDaemon
│   └── LaunchAgents/
│       └── org.gaokun3.osk.plist                # [开机由内核自动释放] 屏幕键盘 LaunchAgent
├── private/var/db/gaokun-video/
│   └── qcvss8280.mbn                            # [预装于 Shared.raw] Iris VPU2 视频硬解固件（root:wheel, 0444）
└── Users/<IMAGE_USERNAME>/                      # [预装于 Shared.raw] 初始管理员用户目录（当 IMAGE_NO_USER=false）
```

---

## 方式二：本地构建（macOS 宿主机 / Linux 辅助）

### 1. 环境准备

- **macOS 宿主机**（Apple Silicon 推荐，完整 Xcode 27.3，`xcode-select -p` 指向 `/Applications/Xcode.app/Contents/Developer`）：
  ```bash
  brew install llvm lld dtc meson ninja bison glslang cmake zstd mtools blacktop/tap/ipsw
  python3 -m pip install cryptography
  ```
- **Rust 1.98.0（含 `rust-src`）**：执行 `make rust` 自动安装到仓库内 `.build/rustup`。
- **Linux（ARM64 / x86_64）**：可离线运行 `make check`（全部单元测试 + ASan/UBSan），并独立编译 `make slbounce`、`make efi`、`make adsp-efi`。

### 2. Apple 26C91 载荷与前置固件

所有官方 Apple 载荷均锁在 [pins/apple.lock.toml](pins/apple.lock.toml)：

- 文件：`UniversalMac_27.3.1_26C91_Restore.ipsw`（`25,731,481,818` 字节）
- SHA-256：`92b0957141a4685d6beed7c9b8c58b2384ca18c28c3bac627b0aa9e0c45845e8`
- **推荐按需下载（无需下完 24 GiB 整包）**：运行 `make images REMOTE=1` 通过 HTTP Range 仅拉取所需的 3 份 DMG 与 `kernelcache` 并校验 SHA-256；或把本地 IPSW 放至 `.build/ipsw/UniversalMac_27.3.1_26C91_Restore.ipsw`（或设置 `UNIXNU_IPSW`）后运行 `make images`。
- **旧版 `tcblaunch.exe`**：从 `https://github.com/gaokun3/packages/blob/main/platform/el2/tcblaunch.exe` 下载（新版 Windows 11 自带的可能无法进入 EL2）。
- **ADSP 固件 `qcadsp8280.mbn`**：已内置在仓库 `firmware/qcadsp8280.mbn`，`make adsp-efi` 自动读取并校验 SHA-256，无需额外下载或传参。

### 3. 本地构建和打包

```bash
git clone --branch dev https://github.com/gaokun3/macos.git
cd macos
make image-all
make flash-pack
```

首次构建自动拉取锁定源码和所需 Apple 载荷，构建固件加载器、音频、M9、内核及系统镜像。打包按 `build.env` 校验 `tcblaunch.exe`，核对内核绑定、EFI 功能、FAT 文件回读并压缩。把 `.build/local-flash-pack/` 整个目录复制到平板 Linux。再次打包前先移走已有输出，脚本不会覆盖它。若需改变基础镜像容量，用 `IMAGE_SIZE_GIB=96 make image-all` 或在 `build.local.env` 配置。仅扩容目标盘无须重编。

| 修改内容 | 执行命令 |
| --- | --- |
| 复用现有 `.build/26C91/layout.json` | `make build` |
| 只改内核，复用已构建的 Wi-Fi | `make kernel SKIP_WIFI=1` |
| 只校验当前候选包 | `make package` |
| 提交前运行主机测试 | `make check && make check-apple` |

日用参数由 [daily.flags](board/gaokun3/daily.flags) 和内核默认配置提供。不要手工复制旧版的启动行。外置盘试启动见 [USB-C 说明](docs/USB-TRIAL-BOOT.md)。

## 首启验收与故障排查

协作时先核对下载目录里的 `BUILD-INFO.txt`，记录提交、运行编号和目标构建号。完整安装应在同一运行目录内同时看到 `MAC27EFI.img.zst`、`Shared.raw.zst.sha256`、全部分片、`layout.json`、`manifest.json`、`SHA256SUMS` 和刷机脚本。只看到系统分片时，请等内核和 EFI 阶段完成。下载后在 Linux 运行 `sha256sum -c SHA256SUMS`，再按上面的刷机预检检查分片。不同运行的内核与系统卷绑定可能不同，不能混用。

在“系统设置 → 显示器”选 120 Hz 后，用 `sysctl kern.gaokun_hz hw.unixnu_panel_hz` 核实两个数值。驱动等待背光和触控就绪后才接受切频，只有硬件确认后才上报成功。若停在 60 Hz，请记录 `kern.gaokun_drr_info`、`kern.gaokun_pace` 和 `GK3Rate` 日志。再切到 60 Hz、切回 120 Hz 并复核。主动选择 60 Hz 时面板应保持 60 Hz。夜览和辅助功能调色由 `gk-pcc=1` 开启。


进入桌面后可通过终端逐项核对：

```bash
# 1. CPU 核数（8 核）、Edge 调度与 EPSS 动态调频
sysctl machdep.cpu.brand_string hw.physicalcpu hw.logicalcpu kern.sched

# 2. Wi-Fi 与联网
/usr/bin/curl -q -fsS --max-time 10 -o /dev/null -w "%{http_code}\n" https://www.apple.com/library/test/success.html

# 3. 120 Hz M9 GPU + 双 VIG UBWC4 旋转（期望 ubwc=1 drot=1 uerr=0）
sysctl kern.gaokun_hz hw.unixnu_panel_hz kern.gaokun_drr_info kern.gaokun_pace

# 4. 触屏、EC 电量与背光
ioreg -r -c GaokunTouch -l -w0 | grep '"GaokunTouch'
pmset -g batt

# 5. Iris 视频硬解（期望 vt_boot=2，vt_info 含 up=1 mask=1f pv=2）与双扬声器/麦克风
sysctl kern.gaokun_vt_boot kern.gaokun_vt_info kern.gaokun_avc_info kern.gaokun_adsp_info
ioreg -r -c GaokunAudio -w0
```

视频工具见 [VideoToolbox 验收](board/gaokun3/VIDEO.md)。`up=1` 表示服务已经注册。播放或编码时还要查看硬件属性和实际输入、输出计数增量。

### 命令行开发工具

在桌面终端运行 `xcode-select --install`，用系统窗口确认。安装完成后用 `xcode-select -p` 和 `xcrun clang --version` 核对。若安装末尾报错，请检查 `/var/log/install.log`、`diskutil apfs listVolumeGroups`、`ls -ldO /Library/Apple` 和 `df -h /Library/Apple/System/Library/InstallerSandboxes`。最后一条应显示 Data 卷。不要通过降低系统防护来处理安装目录问题。

### 多系统引导提示（MateBook E Go 固件特性）

MateBook E Go（`gaokun3`）原厂 UEFI 固件存在已知限制：**仅能稳定识别每个 EFI 分区的默认路径 `\EFI\BOOT\BOOTAA64.EFI`**，无法像常规 x86/ARM 机型那样可靠地通过自定义 NVRAM 路径指定单个 `.efi` 文件，一次性 UEFI `BootNext` 在该固件上也可能不生效或被忽略；同时，如果从 `systemd-boot` 直接 chainload `EFI/BOOT/BOOTAA64.EFI`，还可能因高地址常规内存占用导致 `DarwinBoot.efi` 的 `AllocateSpan` 返回 `EFI_OUT_OF_RESOURCES`。

因此，最稳妥的多系统切换方式是：
- **为 macOS 保留独立的 1 GiB `MAC27EFI` 分区**（本仓库默认布局，已直接将 `UniXNU.efi` 放在 `\EFI\BOOT\BOOTAA64.EFI`）；
- **开机按 `F12` 从固件启动菜单切换不同 EFI 分区**（分别对应 Windows / Linux / `MAC27EFI`，由固件以干净的内存图直接加载该分区的 `\EFI\BOOT\BOOTAA64.EFI`）；
- 若需要图形多系统菜单，可使用 Visor，不建议通过 `systemd-boot` chainload 或依赖 `BootNext`。

### 启动失败回退

进入 Ubuntu 救援系统挂载 `MAC27EFI` 读取 `GK3LOG.BIN`（或还原备份的 `MAC27EFI.img`）。若故障发生在进入内核前，请核对 `Gaokun3SlBounce.efi`、`DarwinBoot.efi`、`BOOTAA64.EFI` 三者为同一次 `make efi` 产出，并确认使用的是旧版 `tcblaunch.exe`。

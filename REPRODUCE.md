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
- **`apfs-macos`（`macos-15-intel`，零编译）**：通过 HTTP Range 按需拉取 Apple 26C91 DMG，制作四卷共享 APFS 镜像 `Shared.raw`（完整保留 `Data` 卷服务目录 `com.apple.rootless` / `SF_RESTRICTED` 属性），自动将 `GaokunAudio.driver`、`GaokunMic.driver` 与 `firmware/qcvss8280.mbn` 预装进 `Data` 卷，仅向 Stage B 传递纯哈希策略（`layout.json`、`System.vroot`、`GaokunImages.h`）。
- **`kernel-idroid`（`ubuntu-24.04-arm` + iDroid）**：先在 Linux 宿主机校验 `tcblaunch.exe` SHA-256，然后在 iDroid 内编译 `26C91` XNU 内核并直接运行 `esp_export.py`（保留完整 `codesign` 与 `xcrun dyld_info` 签名校验），退出 iDroid 后在 Linux 校验导出清单和内核 `GK3LAY01` 布局绑定并用 `mtools` 生成 1 GiB FAT32 `MAC27EFI.img.zst` 打包发布。

### 1. 配置 `build.env` 并触发云端构建

本分支参考 `gaokun3/build`，通过根目录 [`build.env`](build.env) 预填构建默认参数（容量、用户名、输出模式等），优先级从高到低为：
**`workflow_dispatch` 手动输入（非空时覆盖） > 环境变量 / `build.local.env`（本地忽略） > `build.env`**。

1. Fork 本仓库（如需通过 Actions Artifact 直接下载 `Shared.raw.zst`，请设为 **Private** 仓库；公开仓库保持 `IMAGE_OUTPUT_MODE="efi-only"` 或改用 `rclone-remote`）。
2. 在仓库 **Settings → Secrets and variables → Actions** 中按需配置：
   - `MACOS_ADMIN_PASSWORD`（**可选**）：设置后将覆盖默认初始密码 `0000`（未设置时自动使用 `build.env` 里的默认密码 `0000`，首次进入桌面后请尽快修改；如需开机首启再建账号可把 `IMAGE_NO_USER=true`）。
   - 若选用 `rclone-remote`：额外配置 `RCLONE_CONFIG_B64`（`base64` 编码的 `rclone.conf`）与 `RCLONE_DEST`。
3. **手动触发构建**（仅 `workflow_dispatch`，不会随 `push` 自动触发）：
   - 打开 **Actions → Build ready-to-flash tablet image (EFI + APFS) → Run workflow**（留空或保持 `inherit` 的字段自动继承 `build.env`，填写的字段优先级更高、直接覆盖 `build.env`；注：若默认分支尚未切到 `dev`，需确保默认分支也有同名 `workflow_dispatch` 入口后才能在网页/CLI 选择 `dev` 分支手动触发）。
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

把下载好的压缩包、分片（如有）、`layout.json`、`SHA256SUMS`、`Shared.raw.zst.sha256`、`identity.py`、`grow_apfs.py` 与 `flash-gaokun3.sh` 放到同一目录。脚本**默认是只读预检**（不传 `--yes` 不会改表或写盘），会自动校验全部文件与分片 SHA-256、流式解压完整性、解压后精确容量、APFS `NXSB` 容器 UUID 与主/备 GPT CRC：

1. **方式 A（推荐）：从未分配空闲空间自动分区并刷写（盘首 / 盘中 / 盘尾均可）**
   - 只要内置 NVMe 的**任意位置**留出至少 `1 GiB + layout.json 容量`（默认 `65 GiB`）的**未分配空间**（例如在 Windows 磁盘管理中压缩卷，或在 Linux 救援盘用 GParted 收缩分区），**不需要手算扇区或手动建分区**；即使当前 Linux 根分区挂载在同一块 NVMe 上也可安全新增分区且**绝不触碰现有 Windows/Linux 分区**：
     ```bash
     chmod +x flash-gaokun3.sh
     # 1) 只读预检（默认，不改 GPT、不写盘；如希望一步把选中空闲区全部划给 macOS 并原地扩容 APFS，加上 --expand-tail）
     sudo ./flash-gaokun3.sh --auto-partition --expand-tail --disk /dev/nvme0n1 --dir .
     # 2) 确认方案无误后显式加 --yes 执行自动分区、个性化三码、写入、原地扩容与回读校验
     sudo ./flash-gaokun3.sh --auto-partition --expand-tail --disk /dev/nvme0n1 --dir . --yes
     ```
   - 若磁盘同时存在多段满足容量的未分配空间，脚本会列出所有可选区间并拒绝猜测，按提示加传 `--gap <编号>`（如 `--gap 2`）即可；如只想先按原始 `64 GiB` 刷入、以后再扩，去掉 `--expand-tail` 即可（也可传 `--max-gib <N>` 限制最大扩容上限，最高支持 `1354 GiB`）。
   - **后续随时无损扩容（不重刷、不丢数据、无需重编内核）**：如果你先刷了 `64 GiB`（或日后收缩了紧邻其后的分区腾出了未分配空间），在 Linux 下随时运行下面两行即可把 `macOS` 分区与 APFS 容器原地无损延伸到尾部未分配空间（同样默认先只读预检，确认后再加 `--yes`）：
     ```bash
     sudo ./flash-gaokun3.sh --grow-macos --disk /dev/nvme0n1
     sudo ./flash-gaokun3.sh --grow-macos --disk /dev/nvme0n1 --yes
     ```
     > 注意：由于 `GaokunNvme` 驱动为保护 Windows/Linux 分区只向 macOS 暴露单个 `macOS` 分区、不暴露整盘 GPT，因此扩容必须在 Linux 下通过 `--grow-macos`（或 `--expand-tail`）执行，不能在 macOS 磁盘工具里直接拉大分区。

2. **方式 B：使用已手动建好的分区（或重刷已有 macOS 分区）**
   - 目标分区需满足：`MAC27EFI` 恰好 `1 GiB`（`1,073,741,824` 字节，`EF00`），`macOS` 恰好等于 `layout.json` 的 `bytes`（默认 `64 GiB`，`AF0A` / `7C3457EF-0000-11AA-AA11-00306543ECAC`）：
     ```bash
     # 1) 只读预检（默认，不写盘、不改 GPT）
     sudo ./flash-gaokun3.sh --esp-dev /dev/nvme0n1p5 --macos-dev /dev/nvme0n1p6 --dir .
     # 2) 全部预检通过后显式确认写入（如分区尚未设置 EF00/MAC27EFI 与 AF0A/macOS 标签可加 --relabel-gpt）
     sudo ./flash-gaokun3.sh --esp-dev /dev/nvme0n1p5 --macos-dev /dev/nvme0n1p6 --dir . --yes
     ```

3. **仅更新内核 / EFI（保留现有 `Data` 与 APFS 容器）**：
   - 使用 `--esp-only`（脚本会先严格核对现有 APFS 容器与全部四卷 UUID，并自动备份旧 `MAC27EFI`）：
     ```bash
     sudo ./flash-gaokun3.sh --esp-dev /dev/nvme0n1p5 --esp-only --dir .
     sudo ./flash-gaokun3.sh --esp-dev /dev/nvme0n1p5 --esp-only --dir . --yes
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

### 2. APFS 容器（`Shared.raw`，单容器四卷共享）

- **`System`、`SystemOS`、`AppOS`（只读封签卷）**：直接来自 Apple 官方 `26C91` 明文 DMG，**零修改**，运行时由 `kernel-rw2.macho.vroot` 做只读哈希校验。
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

### 3. 一键本地构建流程

如需在本机长期修改容量、用户名等默认参数且不污染 Git 状态，可新建被 `.gitignore` 忽略的 `build.local.env`，并用 `make config` 随时查看最终生效值：

```bash
cat > build.local.env <<'EOF'
IMAGE_SIZE_GIB=96
IMAGE_USERNAME="gaokun"
EOF
make config
```

```bash
# 1. 环境体检 & 拉取锁定上游仓库
make doctor
make fetch

# 2. 构建 EFI 引导组、ADSP 加载器（内置 firmware/qcadsp8280.mbn）与 Audio/Mic HAL
make efi
make adsp-efi
make audio

# 3. 准备 26C91 DMG 并制作四卷共享 APFS 镜像（自动读取 build.env，并自动预装 qcvss8280.mbn 与刚编好的 Audio/Mic HAL）
make images REMOTE=1
make shared-apfs
# 也可以直接用环境变量覆盖默认容量：
# IMAGE_SIZE_GIB=128 make shared-apfs

# 也可直接用一条命令从零构建整套产物（含 Shared.raw）：make image-all
# 已有 .build/26C91/layout.json 时增量重编：make build
# 4. 构建 Mesa、旋转着色器、M9 GPU 插件与 26C91 内核启动包
make mesa
make rotate
make plugin
make kernel
```

增量开发常用命令：
```bash
python3 tools/build_kernel.py --skip-wifi   # 复用已编好的 ath11k，只重编内核
make package                                 # 只重新校验并打包当前候选内核
make check && make check-apple               # 运行全部离线单测 + OSK 校验
```

### 4. 导出 ESP 目录或生成 1 GiB `MAC27EFI.img`

`tools/esp_export.py` 默认自动读取 `board/gaokun3/daily.flags`、自动带入 `.build/efi/adsp/AdspTrial.efi` 并启用双扬声器与内置麦克风：

```bash
esp_guid="$(python3 -c 'import json; print(json.load(open(".build/26C91/layout.json"))["esp_guid"])')"

python3 tools/esp_export.py \
  --efi-dir .build/efi/pair \
  --tcblaunch /path/to/legacy/tcblaunch.exe \
  --esp-partuuid "$esp_guid" \
  --output .build/esp-export
```

如需打包成整块 1 GiB FAT32 镜像并整理成与云端一致、可直接拷贝到平板用 `tools/flash-gaokun3.sh` 刷入的发布目录：

```bash
PYTHONPATH=tools/_lib python3 -B -c '
import json, pathlib, esp_fat
layout = json.loads(pathlib.Path(".build/26C91/layout.json").read_text())
esp_fat.build_image(pathlib.Path(".build/esp-export"), pathlib.Path(".build/MAC27EFI.img"), layout, 2048)
'
mkdir -p .build/local-flash-pack
zstd -T0 -9 -f .build/MAC27EFI.img -o .build/local-flash-pack/MAC27EFI.img.zst
zstd -T0 -3 -f .build/26C91/Shared.raw -o .build/local-flash-pack/Shared.raw.zst
cp .build/26C91/layout.json tools/flash-gaokun3.sh tools/identity.py tools/grow_apfs.py .build/local-flash-pack/
chmod +x .build/local-flash-pack/{flash-gaokun3.sh,identity.py,grow_apfs.py}
(cd .build/local-flash-pack && shasum -a 256 Shared.raw.zst > Shared.raw.zst.sha256)
(cd .build/local-flash-pack && shasum -a 256 MAC27EFI.img.zst layout.json flash-gaokun3.sh identity.py grow_apfs.py > SHA256SUMS)
```

导出目录包含 `EFI/BOOT/BOOTAA64.EFI`、`EFI/UniXNU/Drivers/{Gaokun3SlBounce,DarwinBoot}.efi`、`EFI/UniXNU/Payloads/{AdspTrial.efi,kernel-rw2.macho*}`、`EFI/UniXNU/unixnu.toml`、`loader/entries/gaokun3-unixnu.conf`、`WIFI_FW/`、`tcblaunch.exe`、`GK3LOG.BIN` 与 `SHA256SUMS`。

---

## 4. 常用启动参数与外置盘试启动

日用全功能参数统一维护在 [board/gaokun3/daily.flags](board/gaokun3/daily.flags)，常见覆盖开关如下：

| 开关 | 作用 |
| :--- | :--- |
| `gaokun-osk=1 gaokun-osk-lock=1 gaokun-osk-login=1` | 无外接键盘时在登录/锁屏窗口启用屏幕辅助键盘 |
| `gk-vp9=0` | 关闭 VP9 Profile 0/2 硬解（`daily.flags` 默认已开启 `gk-vp9=1`；H.264/HEVC 主解码不受影响） |
| `gk-drr=1` | 启用保守自适应刷新率 120↔60 Hz（默认关闭，保持恒定 120 Hz） |
| `gk-hw-cursor=1` | 启用 DPU DMA3 硬件光标叠层（默认关闭，使用软件光标） |
| `gk-wifi-ps=1` | 启用 Wi-Fi WMI STA BMPS 省电（默认关闭，避免长空闲 ping 延迟升高） |
| `gk-llcc=0` | 关闭 CPU/MMU LLCC 缓存片激活（默认 `gk-llcc=1`） |
| `gk-ssmask=0` | 关闭左侧 USB-C C0 SuperSpeed（回退 USB 2.0 固件路径） |
| `gaokun-lid=0` | 禁用合盖息屏（默认启用合盖息屏与背光淡入淡出） |
| `gk8=0 cpus=7` | 回退 7 核兼容模式（默认 8 核 `gk8=2`） |
| `gaokun-esp-rw=1` | 允许 macOS 内通过 FSKit 读写 `MAC27EFI` 分区 |

如需启用实验性 **H.264 / HEVC Main 硬件编码**（录屏 / 高性能屏幕共享，默认关闭以保持 CB15 ARP 域原状），可在构建内核时显式传参：`python3 tools/build_kernel.py --iris-encode`（详见 [board/gaokun3/VIDEO.md](board/gaokun3/VIDEO.md#videotoolbox-编码实验)）。

外置 USB-C 试启动请使用专用加载器 `python3 tools/build_efi.py --usb` 与 `gaokun-usb-store=2`，详见 [docs/USB-TRIAL-BOOT.md](docs/USB-TRIAL-BOOT.md)。

---

## 5. 首启验收与故障排查

进入桌面后可通过终端逐项核对：

```bash
# 1. CPU 核数（8 核）、Edge 调度与 EPSS 动态调频
sysctl machdep.cpu.brand_string hw.physicalcpu hw.logicalcpu kern.sched

# 2. Wi-Fi 与联网
/usr/bin/curl -q -fsS --max-time 10 -o /dev/null -w "%{http_code}\n" https://www.apple.com/library/test/success.html

# 3. 120 Hz M9 GPU + 双 VIG UBWC4 旋转（期望 ubwc=1 drot=1 uerr=0）
sysctl kern.gaokun_hz kern.gaokun_pace

# 4. 触屏、EC 电量与背光
ioreg -r -c GaokunTouch -l -w0 | grep '"GaokunTouch'
pmset -g batt

# 5. Iris 视频硬解（期望 vt_boot=2，vt_info 含 up=1 mask=1f pv=2）与双扬声器/麦克风
sysctl kern.gaokun_vt_boot kern.gaokun_vt_info kern.gaokun_adsp_info
ioreg -r -c GaokunAudio -w0
```

### 多系统引导提示（MateBook E Go 固件特性）

MateBook E Go（`gaokun3`）原厂 UEFI 固件存在已知限制：**仅能稳定识别每个 EFI 分区的默认路径 `\EFI\BOOT\BOOTAA64.EFI`**，无法像常规 x86/ARM 机型那样可靠地通过自定义 NVRAM 路径指定单个 `.efi` 文件，一次性 UEFI `BootNext` 在该固件上也可能不生效或被忽略；同时，如果从 `systemd-boot` 直接 chainload `EFI/BOOT/BOOTAA64.EFI`，还可能因高地址常规内存占用导致 `DarwinBoot.efi` 的 `AllocateSpan` 返回 `EFI_OUT_OF_RESOURCES`。

因此，最稳妥的多系统切换方式是：
- **为 macOS 保留独立的 1 GiB `MAC27EFI` 分区**（本仓库默认布局，已直接将 `UniXNU.efi` 放在 `\EFI\BOOT\BOOTAA64.EFI`）；
- **开机按 `F12` 从固件启动菜单切换不同 EFI 分区**（分别对应 Windows / Linux / `MAC27EFI`，由固件以干净的内存图直接加载该分区的 `\EFI\BOOT\BOOTAA64.EFI`）；
- 若需要图形多系统菜单，可使用 Visor，不建议通过 `systemd-boot` chainload 或依赖 `BootNext`。

### 启动失败回退

进入 Ubuntu 救援系统挂载 `MAC27EFI` 读取 `GK3LOG.BIN`（或还原备份的 `MAC27EFI.img`）。若故障发生在进入内核前，请核对 `Gaokun3SlBounce.efi`、`DarwinBoot.efi`、`BOOTAA64.EFI` 三者为同一次 `make efi` 产出，并确认使用的是旧版 `tcblaunch.exe`。

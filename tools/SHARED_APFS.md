# 按 GiB 生成 Shared.raw（macOS 27.3.1 / `26C91`）

在 Mac 上先在仓库根目录执行 `make fetch`，然后准备 26C91 的 Apple DMG（推荐使用 HTTP Range 按需拉取，无需下载 24 GiB 完整 IPSW）：

```bash
make images REMOTE=1
```

（如本地已有 `UniversalMac_27.3.1_26C91_Restore.ipsw`，放到 `.build/ipsw/` 或用 `--ipsw` 指定后运行 `make images` 即可。）

## 一键生成五卷共享镜像（自动读取 `build.env`，无需手抄 PARTUUID）

```bash
make shared-apfs
# 或直接指定容量：
python3 tools/make_shared_apfs.py --from-cache --gib 64
```

- 改末尾数字即可换容量，例如 `--gib 48`、`--gib 96`、`--gib 128`（仅支持整数 GiB，范围 `22..1354`，默认读 `build.env` 的 `64`）。`System`、`Data`、`AppOS`、`SystemOS`、`Preboot` 五个 APFS 卷共享这份总容量。
- 便携式 GPT 匹配已作为内核唯一默认行为内置：内核启动时按 `Apple_APFS` 类型 + 精确 `NXSB` 容器 UUID + 分区字节数 + 主备 GPT CRC 安全定位目标分区，无需提前读取或手填平板的 `PARTUUID`。
- 生成 `Data` 卷时会自动预装仓库内的视频硬解固件 `/private/var/db/gaokun-video/qcvss8280.mbn`（`root:wheel`, `0444`），以及已构建的 `/Library/Audio/Plug-Ins/HAL/{GaokunAudio,GaokunMic}.driver`（可用 `--audio-hal-dir` 指定目录）。
- 本地交互模式会提示设置管理员密码；希望首次开机再创建账号时追加 `--no-user`；CI/自动化可用 `--password-env`。
- 默认输出 `.build/26C91/Shared.raw` 与 `.build/26C91/layout.json`。重新生成会替换同名文件，需保留旧镜像时请先备份。

## 系统卷与数据卷

`System` 直接挂载在 `/`，与 `Data` 组成 APFS 卷组。`Preboot` 具有角色 B，包含 `Cryptexes/OS` 和 `Cryptexes/App` 挂载点，分别承载密封的 `SystemOS` 与 `AppOS`。不要按卷名或固定盘号判断启动来源，使用 `diskutil info /`、`diskutil apfs listVolumeGroups` 和 `mount` 核实。

`/Library/Apple` 是 Data 上的真实目录。若它指向只读模板，Apple 安装器可能把无法创建安装沙箱报告成授权错误 Code 100。参考[一加 2 Pro 的安装问题和复测](https://github.com/yzddmr6/onepluspad-2pro-macos/issues/183)。

## 内置分区与外置试启动说明

- **写入内置分区与后续无损扩容**：首次写入后可用 [`tools/flash-gaokun3.sh`](flash-gaokun3.sh) 配合 `--auto-partition` 默认分配 1 GiB EFI，其余所选空闲区扩入 APFS（上限 1354 GiB），或随时在 Linux 下运行 `--grow-macos` 将已有 `64 GiB` 分区无损原地扩容至紧邻尾部的未分配空间（上限 `1354 GiB`，无需重刷或重编内核）。更换基础镜像时请使用配套 `layout.json` 重建内核与 `System.vroot`。
- **外置 USB-C 试启动盘**：把完整 `Shared.raw` 放到外置 exFAT 分区根目录（分区容量大于镜像大小），搭配 `python3 tools/build_efi.py --usb` 与 `gaokun-usb-store=2`，详见 [docs/USB-TRIAL-BOOT.md](../docs/USB-TRIAL-BOOT.md)。

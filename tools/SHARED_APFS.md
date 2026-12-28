# 按 GiB 生成 Shared.raw（macOS 27.3.1 / `26C91`）

在 Mac 上先在仓库根目录执行 `make fetch`，然后准备 26C91 的 Apple DMG（推荐使用 HTTP Range 按需拉取，无需下载 24 GiB 完整 IPSW）：

```bash
make images REMOTE=1
```

（如本地已有 `UniversalMac_27.3.1_26C91_Restore.ipsw`，放到 `.build/ipsw/` 或用 `--ipsw` 指定后运行 `make images` 即可。）

## 制作便携式 64 GiB 镜像（推荐，无需手抄 PARTUUID）

```bash
python3 tools/make_shared_apfs.py --from-cache --portable --gib 64
```

- 改末尾数字即可换容量，例如 `--gib 48`、`--gib 96`、`--gib 128`（仅支持整数 GiB，范围 `22..1354`，默认 `36`）。`System`、`Data`、`AppOS`、`SystemOS` 四个 APFS 卷共享这份总容量。
- `--portable` 启用 **Portable GPT** 模式（`GK3_PORTABLE_GPT=1`）：内核启动时按 `Apple_APFS` 类型 + 精确 `NXSB` 容器 UUID + 分区字节数 + 主备 GPT CRC 安全定位目标分区，无需提前读取或手填平板的 `PARTUUID`。
- 默认按提示设置管理员密码；希望首次开机再创建账号时追加 `--no-user`；CI/自动化可用 `--password-env MACOS_ADMIN_PASSWORD`。
- 默认输出 `.build/26C91/Shared.raw` 与 `.build/26C91/layout.json`。重新生成会替换同名文件，需保留旧镜像时请先备份。

## 内置分区与外置试启动说明

- **写入内置分区**：目标 `macOS` 分区字节数必须正好等于 `GiB × 1,073,741,824`，且 GPT 分区类型为 `Apple_APFS`（`7C3457EF-0000-11AA-AA11-00306543ECAC`）。刷入可直接使用 [`tools/flash-gaokun3.sh`](flash-gaokun3.sh)。如需强制绑定到指定分区的 PARTUUID，去掉 `--portable` 并传入 `--store-guid "$STORE_GUID"`。更换镜像后请使用配套的 `layout.json` 重建内核与 `System.vroot`。
- **外置 USB-C 试启动盘**：把完整 `Shared.raw` 放到外置 exFAT 分区根目录（分区容量大于镜像大小），搭配 `python3 tools/build_efi.py --usb` 与 `gaokun-usb-store=2`，详见 [docs/USB-TRIAL-BOOT.md](../docs/USB-TRIAL-BOOT.md)。

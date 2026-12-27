# 从外置 USB-C 盘试启动 macOS 27.3

适用于华为 MateBook E Go（gaokun3）和 26C62 共享 APFS 镜像。内置盘沿用原来的单项菜单。外置盘有自己的 EFI 和一项菜单，开机时用固件的一次性启动菜单选盘。

| 外置 EFI 的启动参数 | 选择系统盘的规则 |
| --- | --- |
| 省略或 `gaokun-usb-store=0` | 只走原有的内置 NVMe 启动流程 |
| `gaokun-usb-store=1` | 先检查内置盘。仅当有效的内置 GPT 没有 macOS 分区时才尝试 USB。链路故障、损坏或不匹配的系统盘都会停止启动 |
| **`gaokun-usb-store=2`** | **只用外置盘**。跳过内置 NVMe 驱动探测。内外盘均有 macOS、只想试外置系统，或没有内置 NVMe 时选这个 |

启动后不会自动换盘。只连接一个试启动盘。系统运行时拔盘可能损坏外置镜像，切回内置前请彻底关机。

## 准备镜像和 EFI

1. 按 [复现指南](../REPRODUCE.md) 准备源码、固件和 IPSW。已有一套匹配的镜像、布局和内核时可以直接导出 EFI。需要新镜像时，先在仓库根目录执行 `python3 tools/make_shared_apfs.py --gib 64`，把 64 改成所需整数 GiB。内核要用同一份 `.build/26C62/layout.json` 重新构建。外置盘的 exFAT 分区 GUID 不需要填入镜像的 `store_guid`。
2. 按复现指南完成内核构建。外置引导器使用上游 UniXNU 的 `PcdUniXNUConfigPath` 单独指定 `EFI/UniXNU/GK3USB.CFG`，避免固件回退扫描时读入内置的 `unixnu.toml`。下面使用仓库日用图形配置。若使用 M9 插件，将日用参数中的 `gkh=7` 改为 `gkh=8`，需要双 VIG 旋转时再追加 `gk-dpu-rot=1`。将 `TCBLAUNCH` 设为已验证的配套文件路径，输出目录须为空。

```sh
make check-candidates
python3 tools/build_efi.py --usb
flags="$(cat board/gaokun3/configs/rework-daily.args)"
python3 tools/esp_export.py --output .build/usb-esp \
  --efi-dir .build/efi/usb-pair --tcblaunch "$TCBLAUNCH" \
  --boot-args "$flags gaokun-usb-store=2"
```

导出工具会校验内核支持外置模式，并覆盖日用配置里默认的 EFI 写入开关。不要使用内部更新器、内置盘的 `--esp-partuuid` 或持久日志文件。

## 外置盘布局

选用支持 USB 大容量存储 BOT、512 字节逻辑扇区和 SCSI 缓存同步的设备。优先直连 USB-C。仅支持 UAS 或 4Kn 的设备不适用。先核对外置盘的类型、容量和分区，备份需要保留的数据。重新分区会清掉原有内容。

用 GPT 建立下面两个分区，避免混合 MBR 和其他分区。

| 分区 | 格式 | 内容 |
| --- | --- | --- |
| EFI System Partition，建议 1 GiB | FAT32，卷标 `MAC27EFI` | 把导出目录的**内容**复制到分区根目录，包括 `EFI/BOOT/BOOTAA64.EFI`、`EFI/UniXNU`、`tcblaunch.exe` 和启用 Wi-Fi 时的 `WIFI_FW` |
| Microsoft Basic Data，剩余空间 | exFAT，建议卷标 `GK3DATA` | 根目录的 `Shared.raw`，容量应超过镜像的逻辑大小，还要给文件系统留空间 |

若磁盘工具只允许格式化普通数据分区，可用 mtools 在本机生成 1 GiB 的 FAT32 分区镜像，再只写入已核对的、同样大小的外置 EFI 分区。这里 `ESP_START` 是该分区的起始 LBA。写入后回读分区比对摘要，确认 GPT 类型仍为 EFI System Partition。

```sh
mformat -i .build/usb-efi.img -C -T 2097152 -F -c 8 -H "$ESP_START" \
  -N 0x9865fa98 -v MAC27EFI ::
mcopy -s -i .build/usb-efi.img .build/usb-esp/* ::/
```

把镜像完整复制到新格式化的 exFAT 卷，避免稀疏占位和过度碎片化。以下命令假设数据分区已挂到 `/Volumes/GK3DATA` 且没有同名文件。复制后安全卸载，再只读挂载并对两个文件执行 `shasum -a 256`。摘要应相同。

```sh
cp -n .build/26C62/Shared.raw /Volumes/GK3DATA/Shared.raw
```

## 启动和排查

安全弹出后接到平板。开机按 F12 进入一次性启动菜单，选择外置 UEFI 项。若通过 Visor 启动，选择 `Gaokun3 USB - macOS 27.3`。外置专用 UniXNU 菜单标有 `USB ONLY`，单项直接启动，无需再按回车。加载器按最多 256 KiB 分段读取文件并报告进度。若仍显示内置日用标题，请重新确认固件选盘。进桌面后检查 `sysctl -n kern.bootargs` 中的 `gaokun-usb-store=2`，并执行 `ioreg -r -n GaokunUsbSharedStore` 确认设备已发布。两边的镜像可能有相同 UUID，只看桌面无法判断来源。

- 看不到启动项时，检查 GPT 类型、FAT32 卷标和可移动介质引导文件路径。重试前彻底关机。
- 若反复回到菜单，先看 `returned` 后的状态。读完 `.vroot` 后显示 `COMPROMISED DATA` 时，先核对 DarwinBoot 的 GOP 日志。部分华为固件横屏模式的显存基址为零。USB 引导复用 [Gaokun3-UniXNU 的原生显示模式处理](https://github.com/grayawa/Gaokun3-UniXNU/blob/691328224104a897131ad26764e4edf09c563a2d/integration/DarwinBoot.patch)，仅在匹配原生 1600×2560 模式时使用显示保留区。
- USB 设备树为 DarwinBoot 预留 128 条内存排除记录和 64 条窗口外记录，并保留位于 `0xc6200000` 的 36 MiB 显存区域。日志中的 `memory span 1` 表示可跨越内存空洞。上述步骤发生在内核接管 USB 之前，无需为此重新制作 APFS 镜像。
- 停在 USB 探测时，检查接口供电、BOT 支持和缓存同步。两个 USB-C 口按 c0、c1 顺序尝试，失败的端口只有在控制器和映射安全回收后才可交给系统。
- 找不到镜像时，检查 exFAT 是否干净、文件是否完整分配、根目录位置以及内核和布局是否同批。支持单 FAT、最多 64 个文件区段和连续的分配位图、大小写表。镜像仅允许写入通过 APFS 身份和原有可写范围检查的块。
- 如果外置桌面没联网，先查只读 EFI 上的四个 Wi-Fi 固件。外置专用路径在无线设备静止时才初始化 PCIe 共享队列，只为 WCN6855 建立映射。仅看固件文件存在不能确认联网。

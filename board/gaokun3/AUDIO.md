# Gaokun3 双扬声器输出

SC8280XP / macOS 27.3（26C62），内置盘。系统输出设备为 **Gaokun3 Speakers**，48 kHz、双声道。CoreAudio 经 Pipa HAL 写入共享环，内核按 480 帧分段，AudioReach 将 PCM 送到 SWR0 上的两颗 WSA883x。设备树节点名为 WSA8830，本机两颗芯片 `var=5/5 rev=1/1`，按 [Linux 的变体表](https://github.com/gaokun3/linux/blob/fc0dc32e1664ed38a7dc94921d571edeb8f6db72/sound/soc/codecs/wsa883x.c) 为 WSA8835 V2。仅支持外放。耳机、麦克风和蓝牙未启用。

## 构建与安装

1. 按[复现指南](../../REPRODUCE.md)准备内核、Shared.raw、EFI 配对和固件。已验证组合使用[视频硬解版](VIDEO.md)的 M9 插件和参数。先保留已验证的独立恢复槽。使用[锁定版本的同机 ADSP 固件](https://github.com/gaokun3/firmware/blob/922f5fb76687908e2971b4c8880ee4becad9c03e/firmware/qcom/sc8280xp/HUAWEI/gaokun3/qcadsp8280.mbn)。构建会检查长度 12,950,508 字节和 SHA-256。
2. 在构建机仓库根目录执行以下命令。已有与当前布局匹配的 Wi-Fi 产物时可给内核构建加 `--skip-wifi`。

```sh
make fetch
make efi-pair
make mesa
make local-nm-rotate
python3 tools/fetch.py --video-planes
export GK3_NM_BUNDLE_DIR="$PWD/.build/nm_a690_plugin/m9-$(date +%Y%m%d-%H%M%S)"
python3 tools/build_plugin.py --ws-gmem --ws-capture-fix --sync-video-planes --work-dir "$GK3_NM_BUNDLE_DIR"
python3 tools/fetch.py --audio-hal
make check-candidates
python3 -B tests/check_adsp.py
python3 -B tests/check_iris.py
python3 tools/build_audio_hal.py
python3 tools/build_adsp_efi.py --firmware /path/to/qcadsp8280.mbn
python3 tools/build_kernel.py --iris-vt

flags="$(sed 's/gkh=7/gkh=8/g' board/gaokun3/configs/rework-daily.args) gk-dpu-rot=1 gk-vfw=1 gk-vt=1"
python3 tools/esp_export.py --efi-dir .build/efi/pair --tcblaunch /path/to/tcblaunch.exe \
    --speaker-efi .build/efi/adsp/AdspTrial.efi \
    --boot-args "$flags" --output .build/esp-speakers
```

3. 核对生成的 `SHA256SUMS`，按指南安装到内置 ESP。导出器生成一个 EFI 启动项，将该包的内核及配套文件命名为 `kernel-rw2.macho*`。应用位于同卷 `EFI/UniXNU/Payloads/AdspTrial.efi`，只由这个入口加载。不要改动共享驱动表。若已有其他系统，保留它们的启动文件。
4. 复制构建工具输出的整个 `GaokunAudio.driver` 到平板。首次安装时在该目录的上级运行以下命令。避免覆盖其他插件。更新已有版本时请先单独备份。重启平板进入新入口。

```sh
codesign --verify --strict GaokunAudio.driver
hal=/Library/Audio/Plug-Ins/HAL/GaokunAudio.driver
test ! -e "$hal" && sudo ditto GaokunAudio.driver "$hal" &&
    sudo chown -R root:wheel "$hal" && sudo chmod -R u=rwX,go=rX "$hal"
```

## 验收

- 内核自动初始化需要菜单提供 `gk-spk=1` 且 EFI 实际写入 `gk-adsp-pre=0`。不能手填后者。普通 XNU 启动项不发布此服务。要回退，切到保存的普通入口并重启。若还要移除插件，只移动上面的 `GaokunAudio.driver`，保留其他 HAL。
- 进入桌面后检查 `sysctl -n kern.gaokun_adsp_info` 和 `ioreg -r -c GaokunAudio`。空闲时应有 `stage=16 err=0 pre=0 up=1 spf=1/1/1`、`dev=2/1` 或 `1/2`、`svc=1/...`。初次建图前 `amp` 和 `pcm` 均为零，开机没有提示音。系统设置中先选中扬声器并把音量调低。
- 用 `afplay` 播放已知的左右声道测试文件。等结束约两秒后再次读取状态，播放中设备独占可能返回忙。`pcm` 前两项是发出和完成的周期数，必须相等，后两项在途和错误数均为零。`out` 为完成周期、非静音周期、峰值、欠载。`work` 为启动、停止、错误码。`amp=3/3/3/...` 表示两颗芯片都已检查、启用、关闭。`prm=3f/3f/0`、`graph=7f/3/3/0`、`map=6/<槽>/8/3/0/0/1` 分别表示时钟、图和 DMA 已释放。
- 回包计数不能证明声音已送到扬声器。要实际核对左、右和双声道，并检查音量调零时 `svc` 请求数增加、`work` 保持不变。应用播放过程中保留常规的听音距离。若出现异常发热、破音、明显直流冲击或映射未回收，立即停止播放并关机，检查保护与路由，不要绕过故障锁定。

## 26C62 验收记录

- 最终内核 SHA-256 前缀 `a237a889`，系统自动识别并选中 **Gaokun3 Speakers**。35%、60%、80%、100% 四档短音和一次满音量左右扫频，共 2,309 个周期全部回收，欠载为零。实机听音确认左右正常且音量够用。测试后恢复 55%。没有进行声压、失真或长时热负载标定。
- 两颗芯片通过保护检查后先发送全零周期，三次各收齐 16 个 WRITE_DONE，关图、解除映射并静音。随后在平板实际听到左右两边出声。早期测试音量偏低，保留了原 PA 模拟增益和保护设置，只调整数字余量。
- 自动注册版内核 `3e05b3aa` 分别先开音频和先开 HEVC Main10。音频每轮完成 365 个周期，129 个含有效采样，欠载为零。视频每轮 144 帧通过参考对照，音视频映射均已回收。另测音量调零，系统发出起停请求，功放工作次数未增加。
- 判断效果时分开记录实际听感、数字峰值和 DSP 回包。峰值增加不等于声压级按同样的分贝数增加。

## 实现与排障

- **预加载**。同机 Linux 使用 [qebspil](https://github.com/stephan-gh/qebspil/tree/8e4d9e676a3b3afe136cda9b953a2139ff1a32d0)。普通入口曾只得到 `items=30c`，缺少接收队列。[EFI 应用](../../efi/adsp/AdspTrial.c)检查 32 MiB 保留区和已有 FDT，按原协议提交认证和启动。内核只挂接。保留已入队的 GLINK 消息，不重置 DSP。原因区的 `SFR Init` 字样可能是固件初始化文本，结合 SMP2P 状态判断。
- **时钟与枚举**。[板级适配](../../tools/_lib/adsp.py)复用 sheng 传输层、[Gaokun3 R35](https://github.com/grayawa/Gaokun3-UniXNU/tree/691328224104a897131ad26764e4edf09c563a2d/UniXNU-gaokun3/drivers/GaokunR3Support) 的 GPR、AudioReach、SWR 寄存器和 FIFO。VA 版本 0x0201。WSA 的 0x88 开钟前后可能都读零，实际时钟使能和控制器版本、参数需单独检查。清 VA 帧计数器后，在时钟开启时处理 CGCR 复位。实测 `swr=1060000/1684066/7f/1`。按 [Linux qcom_swrm_enumerate](https://github.com/gaokun3/linux/blob/fc0dc32e1664ed38a7dc94921d571edeb8f6db72/drivers/soundwire/qcom.c) 解析总线字节序，匹配 0217:0202、类别 0 及唯一编号 1/2。此次左侧是设备 2，右侧是设备 1。
- **功放**。仅使用 GPIO 178/179 和 LPI 10/11。基于 [WSA883x 驱动](https://github.com/gaokun3/linux/blob/fc0dc32e1664ed38a7dc94921d571edeb8f6db72/sound/soc/codecs/wsa883x.c) 和 R35 初始化，检查保护状态、过流和限流、TAGC、VAGC、时钟及 PDM 看门狗。保持数字静音，先送零，按顺序开启 DRE 和 PA，再将增益交回 DRE。退出先静音、关闭 PA 和看门狗，最后将 SD_N 拉低。PCM 限定在半幅以内，起声用 20 ms 淡入。WSA 的 RX0、RX1 为 −3 dB，PA 启动控制值为 15，开启 COMP 后切回 DRE。保留限流与热保护，未做扬声器专用声学校准。
- **并发**。Q6APM 的 SID 0x0c01 使用 CB103，八个 4 KiB 槽仅允许 DSP 读取。仅在分配和拆除时与 CB101/102 串行，运行期间各管自己的 DMA。早期视频活动时音频报 `-16`，因为两个精确的视频 SID 被误判为冲突。现在只认可视频当前持有的精确槽对。未知路由、错误上下文及重叠别名仍被拒绝。
- **手动诊断**。保留 EFI 入口但去掉 `gk-spk=1`，在独立测试启动中按序执行 `sudo sysctl -w kern.gaokun_adsp_probe=N`，每步核查状态。1–4 是 SMEM、SPF、Q6PRM 和宏版本，5–8 是数字时钟、建图关图、只读路由核查及 32 KiB 映射闭环。9 枚举并复位，10 静音配置两颗芯片，11 发送 16 段全零 PCM。12 会实际播放左右短音，确认安全后再执行。13 仅在上述诊断通过后发布服务。自动启动不执行 12。

## 内置麦克风准备

**仅通过主机测试**。日用内核和 HAL 仍只提供外放。以下命令在完成常规 `make fetch` 的构建机上执行，使用合成样本，不访问麦克风。

```sh
python3 tools/fetch.py --audio-mic
python3 -B tests/check_mic.py
```

- 沿用[同机 R35 采集图](https://github.com/grayawa/Gaokun3-UniXNU/blob/691328224104a897131ad26764e4edf09c563a2d/UniXNU-gaokun3/drivers/GaokunR3Support/GaokunAudio.cpp#L1898-L1917)，首测选 `VA_CODEC_DMA_TX_0`、48 kHz、单声道、16 位，每 10 ms 读 480 帧（960 字节）。[主机测试](../../tests/adsp_capture_host.cpp)检查建图、配置、拆图及 READ 报文。
- [R35 解析器](https://github.com/grayawa/Gaokun3-UniXNU/blob/691328224104a897131ad26764e4edf09c563a2d/UniXNU-gaokun3/drivers/GaokunR3Support/qcom/QcomAudioReach.c#L478-L487)将偏移固定为零。[同机 Linux 的 V2 结构](https://github.com/gaokun3/linux/blob/fc0dc32e1664ed38a7dc94921d571edeb8f6db72/sound/soc/qcom/qdsp6/audioreach.h#L378-L395)在载荷第 20 字节给出数据偏移，第 24 字节才是时间戳。[采集适配](native/GaokunAdspCapture.h)核对令牌、端口、地址、句柄与有效区间。真机仍需确认回包长度和布局。
- [输入适配](native/GaokunMicInput.h)复用 [sheng 的单声道转换与增益](https://github.com/UniXNU/UniXNU-sheng/blob/82b9ecf61bb4509fd69581cc8e160cc4a2e81272/hal/ShengAudioMic.h)，保留现有 v1 控制区。覆盖回绕、旧采样、欠载补零与饱和测试。
- 下一步先单独验证一路 DMIC 时钟、偏置和 VA 路由。为采集单独分配限界可写、不可执行的槽位，保持 CB103 外放页只读。按提交令牌跟踪在途请求，完成后同步缓存，超时隔离槽位。确认停止采集后时钟、映射和句柄均可回收，再接入 CoreAudio 的授权输入和双向并发测试。

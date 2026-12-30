# 本地运行

Windows 用户请在 WSL 中执行命令。仓库仅发布源码、合成测试和输入摘要，不附带固件、dump、密钥、私人图片、运行日志或研究记录。

Windows 下也可以用仓库根的 `zf.ps1` 经 WSL 执行同样的命令：`.\zf.ps1 build -Jobs 4`、`.\zf.ps1 verify`、`.\zf.ps1 plan -Config D:\zf-local\config.json`、`.\zf.ps1 run`、`.\zf.ps1 web -Port 8766`、`.\zf.ps1 demo -Port 8766`；`-DryRun` 只打印将要执行的 WSL 命令而不运行。配置路径依次取 `-Config`、环境变量 `ZF_QEMU_CONFIG`、仓库下 `.local\config.json` 或 `config.local.json`。

1. 按 README 安装构建依赖，运行 `python3 tools/build.py --jobs 4`。默认仅下载官方 QEMU 源码，生成的构建缓存不会提交。
2. 将 `config.example.json` 复制到本地私有位置，填写 QEMU 和六项输入路径。输入规格见 `inputs.md`。`state_dir` 选择一个较短的 Linux 路径，用于 Unix socket、卡片、日志和运行结果。
3. 运行 `python3 -m zf_qemu verify --config /path/to/local-config.json`：固定固件组件检查长度和 SHA256；本地 `snor_user`、`nand` 只检查文件存在且可读，不计算或绑定其大小、SHA256。
4. 命令行运行：`python3 -m zf_qemu run --config /path/to/local-config.json`，按 Ctrl+C 停止。只打印启动计划（校验输入并输出命令行与 manifest，不启动 QEMU、不写 state_dir）：`python3 -m zf_qemu run --config /path/to/local-config.json --check-only`。
5. 网页运行：`python3 -m zf_qemu web --config /path/to/local-config.json --port 8766`，打开 `http://127.0.0.1:8766/` 后点击“启动”。不接固件/QEMU 的离线演示：`python3 -m zf_qemu web --dry-run --port 8766`（仅合成画面、状态与一张合成 JPEG 卡片画面，可演示 DCIM 列表/预览/导出，不读写真实卡片）。

`inputs.snor_user` 填自己的 Zf 导出的 SNOR_USER 用户区原始镜像，不填 EG、整包固件或未经提取的整片 Flash dump。`inputs.nand` 填兼容模型的模拟 NAND 镜像模板，不填 LI 文件。两类本地镜像均为必填项，保存在本机，具体格式和配置示例见 `inputs.md`。

命令行和网页共用启动实现，均明确加载 LI，默认没有会话时限。QEMU 以独立进程组启动（`start_new_session=True`），停止/重启只对本次启动的进程组发信号（先 QMP quit，再 SIGTERM，超时 SIGKILL），不会搜索或终止其他 QEMU 进程。启动过程中点击“停止”或关闭 WebUI 服务（Ctrl+C / `SIGTERM` / `SIGBREAK`）会立即取消启动循环并结束本次拉起的 QEMU 进程，不再等 90 秒就绪超时。启动成功后 `/api/state` 会立即报告运行中，不再在首帧捕获前短暂沿用启动前的已停止缓存状态。网页只监听 localhost，并校验 Host/Origin 必须为同端口回环地址；每次启动生成会话 token，页面内所有 POST 自动携带 `X-Zf-Token`，缺头或跨站请求返回 403。画面缓存超过 5 秒未更新时状态显示“画面停更”。读取/导出卡片期间持有 state_dir 会话锁，另一会话占用同一 state_dir 时直接报错。设备状态里的“拍图 D980 / JPEG 引擎 / 152C 请求”来自模型只读属性 `/machine/z9lab`，仅当模型提供时出现。两张空白 FAT32 模拟卡自动生成，上传文件、列出/下载 DCIM 画面或导出 ZIP 前都须停止虚拟机。自定义图片作为传感器输入，不覆盖 LCD/EVF 输出；修改输入后会重启正在运行的虚拟机。

点击或按住拖动后屏画面会向机内触摸面板注入触摸：坐标按 1024×682 屏幕映射（原点左上），按下即发送 `x:y`，拖动约每 50 ms 更新，松开/取消发送抬起。前端通过 `POST /api/control {"kind":"touch","value":"x:y"}` 写入 `/machine` 的 `touch` 属性（`x:y+x:y` 表示双指，`up` 或空串抬起）；触摸仅在机内触摸控制器已使能（扫描中）时生效。

会话运行中，页面支持相机键盘快捷键：方向键=导航、Enter=OK、Esc=左/返回、M=菜单、P=回放、I=信息、Delete=删除。焦点位于输入框、下拉框或文件选择等表单控件、按住 Ctrl/Alt/Meta、按键自动重复或会话未运行时忽略，不会抢走输入或误发按键。

网页会话运行中可用 `python3 tools/verify_ui.py --url http://127.0.0.1:8766 --output .local/ui-verification-YYYYMMDD` 做一次真实 WebUI 验收：只允许回环地址，输出目录必须是新的；脚本用页面会话 token 调用同源接口，保存后屏/EVF PNG 与 `result.json`（默认显示模式下 EVF 输出可能为黑屏，报告中的 `evf_blank` 会如实记录），校验错误 token 被 403 拒绝、帧持续推进、暂停期间画面与 `frame_version` 不变、恢复后继续推进、帧尺寸与模型状态一致。加 `--menu` 会按 MENU 等菜单画面出现，再按 MENU 直到回到菜单前参考帧；视固件启动与菜单动画可能需要数十秒。脚本不启动或停止 QEMU；若在暂停检查中失败会自动恢复运行。

网页工具栏提供暂停、继续、重启，以及后屏/EVF 当前画面的 PNG 下载。“卡片导出（DCIM）”可列出模拟卡 DCIM 目录下的 JPG/NEF/MOV/MP4/HIF/HEIC 文件（列表返回 `kind` 与 `paired`，页面显示类型与 RAW+JPEG 配对标记），单独下载或打包 ZIP；只读解析 FAT32，qcow2 覆盖层由本地 qemu-img 转成临时 raw 副本。单文件读取上限 512 MiB，ZIP 导出上限 2 GiB；manifest 含每文件 `kind`/`paired` 与分类计数，ZIP 内另附 `audit.json`。文件链接默认带附件头下载；JPG/PNG 与 MOV/MP4 另有“预览”按钮，在当前页面内按内联方式显示（`/api/sd/file/<路径>?...&inline=1` 去掉 `Content-Disposition`，不改变原有下载行为）；NEF 等 RAW 文件不在浏览器内解码。DCIM 导出代码适配自 Z50II-QEMU 的 `tools/sd_export.py`（GPL-2.0-or-later）。`--dry-run` 下卡片接口由一张带 `synthetic: true` 标记的合成 JPEG（`DCIM/DSC_0001.JPG`）提供，可在没有固件和卡片镜像时演示列表、预览与 ZIP 导出，不读取任何真实卡。演示会话里镜头、曝光模式、接近感应、模式杆与 Fn 控件会保存本地合成状态并在页面回显，同样不接触 QEMU 或真实文件。

EVF 接近感应选择器下方可设置模拟镜头的光圈和焦距。光圈提供 f/1、1.2、1.4、1.6、1.8、2、2.2、2.5、2.8、3.2、3.5、4、5、5.6、6.3、7.1、8、9、10、11、13、14、16；焦距支持 6–1200 mm 的任意整数。焦距输入完成、回车或离开输入框后保存，设置保存在本地 `state_dir/lens-settings.json`，刷新页面和重启会话后仍保持。停止期间也可设置。

这两个控件改变合成镜头的原生串行参数回复，由机内程序读取。当前光圈实现为报告相同最小/最大光圈的固定光圈镜头，不模拟光圈马达或光学景深。焦距按镜头协议的对数码量化，设备状态中同时列出请求值和近似编码值。不会把用户参数直接绘入 OSD。镜头协议仍是实验模型，不代表完整实机镜头兼容性。

命令行可使用 `python3 -m zf_qemu run --config /path/to/local-config.json --option zf-lens-settings=137:560`，表示 137 mm、f/5.6（冒号后的整数是光圈值 × 100）。命令行使用显式参数或默认 50 mm、f/1，不读取网页保存的镜头设置。运行时也可通过 QMP 的 `qom-set` 写入 `/machine` 的 `zf-lens-settings` 属性，并通过 `zf-lens-state` 查看编码和参数回复计数。

快门滑杆与转盘均从 `1/3 STEP` 开始，顺时针依次为 `1/8000 s` 至 `4 s`，最后是 `B`、`T`、`X`，20 个位置等角度分布。界面标签和后端共用一份顺序表；原始接点码保持，标签与实机触点的完整对应仍待验证。

可选只读执行 trace 插件见 `plugins/README.md`：用 `python3 plugins/build.py` 针对同一份 QEMU 源码构建（默认读 `.cache/source`、写 `.cache/zftrace.so`），再在 `python3 -m zf_qemu run` 后加 `--plugin 路径[,key=value...]`，例如 `--plugin .cache/zftrace.so,out=/tmp/zf-trace.jsonl,calls=0x40160040`。默认会话不加载插件；`--check-only` 的 manifest 会记录插件路径、选项与 SHA256。插件只读，只观察显式给出的指令地址与内存/代码区间，拒绝未知/重复选项和已存在的输出文件。

命令行还可用 `--replay plan.json` 在 QMP 就绪后按宿主时间回放输入计划（不是虚拟客体时间）：`python3 -m zf_qemu run --config /path/to/local-config.json --replay plan.json`。计划是 JSON 数组（1–1000 条），每条必须恰好含 `after`、`kind`、`value` 三个键：`after` 为相对回放起点、非递减的宿主单调秒数（0–3000）；`kind` 为 `key`（值取网页同名按键：menu/up/down/left/right/ok/play/delete/ae-af-lock/i/zoom-in/zoom-out/disp/movie/display-mode/fn/half-shutter/shutter）或 `control`（值为对象，支持 mode/eye/dial/retro/touch，语义同网页控制）；不支持 lever/lens/Fn 锁切换。例如：`[{"after":0,"kind":"key","value":"menu"},{"after":1,"kind":"control","value":{"kind":"mode","value":"M"}}]`。计划在启动 QEMU 前校验，非法计划直接退出；`--check-only` 输出会附带 replay 摘要；每条已执行动作追加到运行目录的 `replay.jsonl`。若 `--seconds` 先到期则剩余动作不再发送并在摘要中标记 completed=false。

一条命令跑完源码侧检查：`python3 tools/check.py`（单元测试 + C 契约 + 发布扫描）。另有 `python3 tools/audit_privacy.py`（扫描已跟踪源码里的私密路径/凭据模式，只打印类别与行号；加 `--history` 再扫描所有可达 Git 对象）。

后续修改直接在本仓库创建分支或 worktree，例如 `git worktree add -b codex/my-change ../zf-qemu-my-change main`。修改 `qemu/` 下实际源码并重新构建，不再运行旧研究目录中的补丁脚本。

模拟器仍不完整。合成电池、镜头与传感器只提供功能模型；视频录制、完整 Linux 启动和实机等价性不作为发布承诺。RAW 流水线 supplier 准入沿用固件的打包字段格式（固定值 0x2 或特性掩码 bit1 / 字内 bit9 置位，覆盖 0x200/0x202 配置字与录制启动时的 0xA02；预览/停止转换段的 0x3802/0x3801 掩码为 0x38，不被该判据接纳），不再用固定白名单；视频 DMA 回放由此可走到 picture 事件、record-event88 回调与 producer 状态 06，但端到端录制仍未验证。静拍方面，FINE 回放在关闭镜头模型（`lens=off`）时可走完合成 JPEG；启用模拟镜头时当前模型会停在 JPEG 之前的静拍准备/复位路径，带镜头静拍仍未验证。详见 `verification-status.md`。

## WiFi SDIO 验证（Linux 客体内）

WLSD SDIO 卡模型提供 BCM43455 的 SDIO/背板/F2 控制面应答（模型侧 dongle 仿真，不是固件执行）。在 Linux 客体内加载 `sdhci-nikon.ko` 后：

1. `insmod /lib/modules/$(uname -r)/kernel/drivers/mmc/host/sdhci-nikon.ko`：brcmfmac 绑定并打印 `Firmware: BCM4345/6 ... zfqemu`，注册 `wlan0`，MAC 为合成的 `02:00:00:00:00:01`。
2. 查看与拉起：`ls /sys/class/net`、`cat /sys/class/net/wlan0/address`、`iw dev`（channel 1 / 2412 MHz / 20 MHz、txpower 20.00 dBm）、`ip link set wlan0 up`、`iw list`（Band 1 信道 1–14、Band 2 信道 34–165，共 43 条频率；信道 14/34/38/42/46 在 up 后可能短暂显示 disabled，其余显示 20.0 dBm）。
3. 扫描：`iw dev wlan0 scan`。模型接受 `escan` iovar（以及扫描取消 dcmd 50），在控制响应之后按 QEMU 虚拟时钟延迟 500 ms 投递一条合成 `BRCMF_E_ESCAN_RESULT`(69) 部分结果（单个 BSS：SSID `zf-qemu-ap`、BSSID `02:1a:2b:3c:4d:5e`、2.4 GHz 信道 1 / 2412 MHz、100 TU、-45 dBm、8 个速率）和一条成功完成事件；`iw` 随即结束并列出该 BSS。延迟模拟真实扫描耗时，同时让客体 `iw` 在触发命令返回后完成对 cfg80211 scan 组播组的订阅（立即投递会与订阅竞态，`iw` 可能阻塞在 recvmsg）。这是固定的模型侧 dongle 仿真：不校验请求的 SSID/信道、不做结果过滤，下载的固件未执行。
4. 边界：关联、其余固件事件与 802.11 数据通路未建模；未关联时 `ip link show wlan0` 为 `NO-CARRIER`。

模型的可观测计数通过 QEMU QOM 只读属性 `sdio-stats` 读取（QMP `qom-get` 查询 `nikon-sdio-wifi` 对象的 `sdio-stats`，含 `ctl_ok/ctl_err/ctl_tail`、`clm_chunks/clm_bytes`、`f2_tx_frames/f2_rx_frames`、`escan_req/escan_events`、`irq_asserts` 等；每轮扫描 `escan_events` 增 2（部分结果 + 完成事件））。

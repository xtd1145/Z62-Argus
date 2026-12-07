# Nikon Z 6II Firmware Lab (`d:\z6ii_fw_lab`) — 强制工程与侧载优先规范

本规范对在本工作区工作的**所有 AI Agent（Antigravity / Gemini / Claude / DeepSeek / Codex 等）及自动化工作流**永久强制生效。任何新功能开发、参数实验、Bug 修复、菜单改动或逆向验证，均必须在动工前阅读并严格执行本文件全部条款。

---

## 1. 最高原则：侧载优先，真机稳定后才允许做整包（Sideload-First Policy）

1. **一律先走 SD 卡侧载（`B:\Z62APP.BIN` + 可选 `B:\Z62*.CFG`）**：
   - 目标机身已刷入一次性的 SD 动态加载宿主固件 `Z6_2_0170_sdhost.bin`（基于 Nikon Z 6II C 1.70 `eg1850_mas_01700`，基址 `0x10020000`）。
   - **所有**功能迭代（预拍摄、连拍优化、菜单交互、曝光/存储路由、DRAM 结构快照与参数改写等）**必须首先封装为可重定位 `Z62M` 卡上模块 `B:\Z62APP.BIN`（及卡上配置文件 `B:\Z62APP.CFG` / `B:\Z62BURST.CFG`）交付验证**。
   - **严禁**在未经侧载真机实测稳定的情况下，直接修改 `eg1850_mas_01700` 生成整包刷机固件（`Z6_2_0170*.bin`）或编程器 NOR 镜像（`*_nor.bin`）让用户反复刷机。
2. **唯一例外（ROM 代码页只读钩点取证）**：
   - 因原厂 MMU 将 `eg1850_mas` 代码段（`0x10020000..0x12520000`）映射为只读，运行期侧载模块严禁改写代码页。
   - 仅当**确需捕获无 RAM 函数指针槽的底层硬件/SIF 寄存器入参**且只读 DRAM 快照无法替代时，才允许在**明确告知用户并获用户同意**的前提下评估最小只读自武装钩点取证包（仅限 `dist/split/Z6_2_0170_events_sif_auto.bin`，且刷前须先用只读 `0xF032` 完成目标状态区全场景差分确认）；**严禁使用 `dist/v56w_safe_armed/Z6_2_0170_v56w_safe_armed_nor.bin`**（该 `_nor.bin` 因构建脚本路径乱码残留了带武装代码却顶着 `HKRS` 标签的错配镜像）；取证完成后，参数落地与业务实现**必须立即回到 `B:\Z62APP.BIN` 侧载模块**。
3. **整包固化准入门槛**：
   - 只有当某个侧载功能在**真机实拍/实测完全稳定**，且用户**明确要求合入整包固件**时，才允许调用 `repack_firmware.py` 生成最终刷机包，且必须保留原厂回退路径。

---

## 2. 六条不可违背的安全不变式（Hard Safety Invariants）

| 编号 | 不变式 | 强制要求 |
|---|---|---|
| **I1** | **无卡文件 = 100% 原厂** | 当 SD 卡不存在 `B:\Z62APP.BIN`，或魔数/Target(`0x01700062`)/CRC32/重定位表校验不通过时，宿主加载器必须零钩子退出，机身 100% 原厂运行。 |
| **I2** | **拔卡/删 CFG 即无损回退（Fail-Closed）** | 拔出 SD 卡或删除 `B:\Z62APP.BIN` 冷启动即恢复原厂。任何 `B:\Z62*.CFG` 缺失、空文件、UTF-8 BOM 外语法错误、越界或部分损坏时，**必须整文件拒绝写入（Fail-Closed）并降级为纯只读遥测或安全默认值**，严禁“部分行报错仍执行其余改写”。 |
| **I3** | **子功能故障隔离** | 连拍侧载、菜单挂载等辅助单元失败时，只允许更新自身遥测错误码，不得阻塞预拍摄主状态机，也不得在 `z62_main()` 已挂钩回调槽后返回非 0 导致宿主释放模块内存（防悬空函数指针）。 |
| **I4** | **运行期只写已验证 DRAM** | 侧载模块运行期严禁写代码段（`0x10020000..0x12520000`）与 NOR Flash；仅允许改写模块自身 BSS/Data、已验证 RAM 回调槽、以及经反汇编确认边界的 DRAM 结构；任何周期轮询或设置改写必须避开高速拍摄/DMA 忙态（`in_flight / ring_busy / peer_active`）。 |
| **I5** | **USB 遥测严格只读（禁用 `0xF033`）** | 严禁在固件或主机脚本中使用尼康厂商 PTP 写命令 `0xF033`（真机已证实其 bulk-OUT 数据阶段会卡死机身 USB 栈）。主机端仅允许通过只读 `0xF032`（`work/ptpread/ptp_read.py`）读取遥测窗口（`0xC5EFFE80` 预拍摄、`0xC5EFFEC0` 连拍、`0xC5EFF000` 钩点环）。 |
| **I6** | **零猜测地址与属性 ID** | 任何固件函数地址、全局结构基址/大小、设置属性 ID 都**必须**先在 `all_modules/Z6_2_0170/eg1850_mas_01700`（**注意加载基址 `MAS_BASE = 0x10020000`，绝不可漏加 `0x20000`！**）反汇编核实后才允许写入 C 代码；Unicorn 测试严禁用虚构 Python stub 掩盖未核实的固件 API 语义。 |

---

## 3. 架构基线速查（Nikon Z 6II C 1.70 `eg1850_mas_01700`）

- **固件加载基址**：`MAS_BASE = 0x10020000`（文件偏移 `file_off` 对应虚拟地址 **`0x10020000 + file_off`**）。
- **SD 动态加载宿主（`Z6_2_0170_sdhost.bin`）**：
  - 容器大小：`49,002,888 B`（K8 签名 + XOR 解密可逆）。
  - 钩点：`0x1045063C`（10 B AUTOOP 初始化跳转）→ 尾部空洞加载器 `0x12498300`（`host/host.c` + `host/entry.S`）。
  - BSS 锚点：`0xC18AEDB8`（`f=0x140C4` 起下移 8 B）；`Z62M` 状态锚点可读地址 `0xC18AEDB0..0xC18AEDBF`。
  - 菜单版本串注意：`0x1121878E`（`MAS_BASE + 0x11F878E`，UTF-16LE）在 `sdhost` 与 `events_sif_auto`/`burst_sif_auto` 中均为 `HKR1`，**严禁凭机身菜单显示 `HKR1` 判断在机固件类型**；必须通过只读 `0xF032` 读 `0xC18AEDB0`（`sdhost` 锚点）或 `0xC5EFFE80`/`0xC5EFF000` 魔数区分。
  - 版本说明：
    - **v1（用户真机已刷基线）**：SHA-256 `fe19de28f2b0ad3e402bc0c0e6a7d483e15a77ce1e199eab5425c8c74f1c5cf0`（真机已验证菜单与预拍摄运行正常）。
    - **v2（含 `0x1403C` scatter-zero 修复）**：SHA-256 `00b5c36004da2f551b369cf5e54bcb1e6093163e5c74a1ca8ad5dd5084864a21`（将 `0xC6100000` 段 handler 从 `__scatterload_copy` `0x1002006C` 改为 `__scatterload_zeroinit` `0x10020088`）。v1 与 v2 对所有 `Z62M` 侧载模块 100% 二进制兼容。
- **模块二进制格式（`Z62M` ABI v1）**：
  - 64 B 文件头：magic `'Z62M'` (`0x4D32365A`)、`abi = 1`、`target = 0x01700062`、`file_bytes`、`image_bytes`、`bss_bytes`、`entry_offset`（Thumb 偶数偏移）、`reloc_count`、`crc32`（偏移 `0x20` 置 0 后 IEEE CRC-32）。
  - 独立编译参数：`zig cc -target thumb-freestanding-eabi -mcpu=cortex_a9 -mthumb -mfloat-abi=soft -Os -fPIC -ffreestanding -fno-builtin` + `zig ld.lld --emit-relocs --no-undefined`；必须内置 `__aeabi_memclr*` / `__aeabi_memcpy*`。
- **已反汇编核实的关键固件接口**：
  - 卡槽模式查询：`0x104994AB()`（`1` = 单卡/双卡溢出，`2` = 双卡备份/RAW+JPEG 分槽，`0` = 无可用卡）。
  - 静音摄影（电子快门）：读 `0x1063F9E9(0x057A)`（`0`=关，`1`=开）；官方 SDK 写入口 `0x104D273B(&u8_val)`（校验表 + 写属性 `0x057A` + 更新缓存 `[0xC188C214+5]` 与 `0x5003` 事件，返回 `0x2001` 成功）。
  - 释放模式（快门驱动模式）：读 `0x104D4A2F()`（返回 SDK 码：`0x0001` 单拍、`0x8010` CL、`0x0002` CH、`0x8019` 高速连拍延长 `H*`、`0x8011` 自拍，底层对应属性对 `0x0209`/`0x020A`，**绝非布尔属性 `0x057B`**）；官方 SDK 写入口 `0x104D4B45(&u16_le_mode)`（原子更新 `0x0209`/`0x020A` 与 `0x0008`，返回 `0x2001` 成功）。
  - SIF 传感器控制子系统：真实 `SIF-common` 入口位于 **`0x1032C9CC`**（`file_off = 0x30C9CC`），`SIF-table-A` 位于 `0x1032CA68`（`file_off = 0x30CA68`），`SIF-table-B` 位于 `0x1032CC50`；SIF 活动模式参数 128 B 块位于 **`0xC1867E38..0xC1867EB7`**（所属状态簇 `0xC1867D38`），**绝非 `0x1030C9C8` / `0xC2941F58`**。
  - 动态菜单 ASCII 槽：`Z62_LBL_* = 255..267`（8-bit 单字节渲染，原厂字体该通道无 CJK 字形，菜单文案统一使用英文 ASCII，避免空心圆乱码）。

---

## 4. 标准研发与交付门控流程（Mandatory Workflow）

每次修改侧载模块或打包交付时，Agent **必须按顺序执行并通过以下全部门控**：

1. **反汇编前置核验**：凡新增/修改固件调用点、属性 ID 或 DRAM 地址，先用 `work/z6ii_precapture/disasm_mas.py` 在 `eg1850_mas_01700`（`BASE = 0x10020000`）核对指令序列、参数个数、返回值与结构边界。
2. **确定性模块构建**：
   ```powershell
   python work/z6ii_precapture/build_z6ii_module.py work/z6ii_precapture/z62_precapture_main.c --output dist/precapture/Z62APP.BIN
   ```
   连续两次构建 SHA-256 必须一致。
3. **Unicorn 真 ROM 回归门控**：
   - 运行 `python work/z6ii_precapture/test_z62app_unicorn.py`（预拍摄全套 T1–T9c 必须全绿）；
   - 运行 `python work/z6ii_precapture/test_z62burst_unicorn.py`（连拍侧载探测、快照、Fail-Closed CFG、静音/释放模式真实 ROM 路径必须全绿）。
4. **独立源码包自包含复现门控（Out-of-Tree Pack Gate）**：
   - 任何打包产物（如 `Z62_sideload_pack_*.zip`）解压到**全新的独立临时目录**后，`PACKAGING.md` 中列出的模块构建命令（`python tools/build_z6ii_module.py src/z62_precapture_main.c --output ...`）与 `CHECKSUMS.txt` 校验**必须零报错直接跑通**，不得依赖写死的原仓库相对目录结构；
   - 按用户要求随源码包交付宿主固件时，必须同时标明真机已刷 v1（`fe19de28…`）与 v2（`00b5c360…`）的 SHA-256 与兼容性说明。
5. **真机侧载渐进验证**：
   - 先拷入 `B:\Z62APP.BIN`（不带或 `enable=0` 的 `B:\Z62BURST.CFG`）冷启动；
   - 用 `python work/ptpread/ptp_read.py read --addr 0xC5EFFE80 --len 64` 与 `0xC5EFFEC0` 只读核验 `status == 0`；
   - 真机多场景稳定后，方可应用户要求评估是否合并整包固件。

详细 ABI、CFG 语法、遥测字节布局与回退阶梯见 `work/z6ii_precapture/SIDELOAD_SPEC.md`。

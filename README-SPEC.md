# Z6 II 侧载补丁包 · 设计规范（SIDELOAD SPEC v1.1）

> 修订日期：2026-12-16 · Argus v2.2
> 适用对象：Nikon Z 6II C 1.70（`eg1850_mas_01700`，加载基址 `MAS_BASE = 0x10020000`）
> 交付形态：SD 动态加载宿主（刷一次）+ 卡上 `Z62M` 模块（可换、可删、拔卡回退）
> 强制总纲：工作区根目录 `AGENTS.md`（侧载优先，真机稳定后才允许做整包）
> 以下以 B 卡为例。V2.2 配套模块跟随实际启动卡读取配置，无有效配置时预拍默认关闭。

---

## 1. 范围与强制开发策略（Sideload-First）

1. **侧载优先总则**：所有新功能、参数实验、UI/菜单修改与 Bug 修复，**必须首先封装为 SD 卡 `B:\Z62APP.BIN`（及 `B:\Z62*.CFG`）侧载模块交付验证**；严禁在侧载真机实测稳定并获用户明确要求前直接打整包固件或 NOR 镜像。
2. **唯一例外**：仅当原厂只读代码页（`0x10020000..0x12520000`）无 RAM 回调槽、且必须捕获底层硬件/SIF 寄存器入参时，才允许在用户同意后使用 `dist/split/Z6_2_0170_events_sif_auto.bin` 做只读自武装取证；取证完毕后参数落地仍回到 `B:\Z62APP.BIN`。
3. **非目标**：不做 NOR 裸扇区写、不碰引导分区、运行期绝不改写原厂代码页、绝不预置未经真机验证的猜测 SIF 参数。

---

## 2. 系统组成与六条安全不变式

```
                    ┌────────────────────────────────────────────────────────┐
  本机/离线          │  build_z6ii_host.py   → Z6_2_0170_sdhost*.bin  (刷一次) │
                    │  build_z6ii_module.py → Z62APP.BIN (Z62M)      (每次换) │
                    └────────────────────────────────────────────────────────┘
                                      │
  SD 卡根             B:\Z62APP.BIN   │ 模块（预拍摄 V3 + 连拍侧载 V4）
                      B:\Z62BURST.CFG │ 可选：连拍注入规则（默认 enable=0，Fail-Closed）
                      B:\Z62APP.CFG   │ 自动维护：预拍摄用户设置持久化槽 A
                      B:\Z62APP.CF2   │ 自动维护：预拍摄用户设置持久化槽 B
                                      ▼
  相机               宿主（10 B AUTOOP 钩子 0x1045063C → 0x12498300 加载器）
                        │ 开机检测并校验加载 B:\Z62APP.BIN
                        ▼
                     模块 z62_main() → 挂接预拍摄 11 槽 + 安装菜单 + 启动 worker
                       worker(50ms): 预拍摄状态机 + 空闲态连拍轮询（SIF 快照 / CFG 写）
```

| 不变式 | 强制要求 |
|---|---|
| **I1 无卡不加载** | 两张卡均无有效模块时不执行任何扩展模块。机身宿主仍在。 |
| **I2 拔卡/删 CFG 回退（Fail-Closed）** | 两卡均移除模块并冷启动后停用扩展；任何 `B:\Z62*.CFG` 语法错、越界、缺头或损坏时**整文件拒绝改写（`cfg_state=2`，0 写入）** |
| **I3 子功能故障隔离** | 连拍侧载或菜单挂载异常只写自身状态码，不影响预拍摄主状态机，也不触发模块内存释放 |
| **I4 运行期只写已验证 DRAM** | 严禁写只读代码段（`0x10020000..0x12520000`）与 NOR；轮询与设置写入在拍摄忙态（`in_flight / half_latch / full_latch / ring_busy / peer_active`）下自动暂停 |
| **I5 USB 遥测严格只读** | 严禁调用尼康 PTP `0xF033` 写命令（真机已证实卡死 bulk-OUT）；仅允许通过只读 `0xF032` 读取遥测块 |
| **I6 零猜测地址与属性 ID** | 所有地址、结构大小与属性 ID 必须按 `MAS_BASE = 0x10020000` 反汇编 `eg1850_mas_01700` 核实；禁止在 Unicorn 中用虚构高层桩掩盖未核实 API |

---

## 3. 宿主固件规范（v1 真机已刷基线 & v2.2 修订版）

| 项 | 值 |
|---|---|
| 容器大小 | 原厂 `49,002,888 B` K8 重签容器，长度不变 |
| 启动钩点 | `0x1045063C`（10 B `ldr.w pc,[pc,#0]` 跳转至 `extension_init_hook`） |
| 尾部加载器 | `0x12498300`（`f=0x2478300`，`4,844 B` ≤ `8,192 B`；`host/host.c` + `host/entry.S`） |
| BSS 锚点 | `0xC18AEDB8`（`f=0x140C4` v2.2 BSS 起点为 0xC18AEDB4）；状态锚点可读窗口 `0xC18AEDB0..0xC18AEDBF` |
| PTP 只读洞 | 44 B `0xF032` 只读内存读取支持（不含 `0xF033`） |
| **宿主 v1（真机已刷）** | `Z6_2_0170_sdhost_flashed_v1.bin`，SHA-256 `fe19de28f2b0ad3e402bc0c0e6a7d483e15a77ce1e199eab5425c8c74f1c5cf0`（`build_z6ii_host.py --legacy-v1-flashed` 可精确逐字节复现；已在真机验证加载预拍摄模块与菜单正常） |
| **宿主 v2.2（含 scatter 修复）** | `Z6_2_0170_sdhost.bin`，SHA-256 `aa57ecba00e615e07eb1f0f1e0220175512e3317ffd1a068202adab129ca3da6`（保留 4 B 修复：将 `f=0x1403C` `0xC6100000` 段 handler 从 `__scatterload_copy` `0x1002006C` 改为 `__scatterload_zeroinit` `0x10020088`） |

> **兼容性**　v1 与 v2.2 宿主都支持本包 ABI v1 模块。双卡加载和强制 B 卡推送需要修订宿主及配套工具。

---

## 4. 模块 ABI（`Z62M` v1）

```
偏移 0x00  magic   'Z62M' = 0x4D32365A
偏移 0x04  abi     1
偏移 0x08  target  0x01700062
偏移 0x0C  size    文件总长（325,800 B）
偏移 0x10  image   .text+.rodata+.data 长度（64 对齐）
偏移 0x14  bss     未初始化段长度
偏移 0x18  entry   入口偏移（偶数，调用时置 Thumb 位 | 1）
偏移 0x1C  relocs  R_ARM_ABS32 重定位条目数
偏移 0x20  crc32   整包 IEEE CRC-32（偏移 0x20 置 0 后计算）
偏移 0x24..0x3F    保留（全 0）
0x40       image
0x40+image relocs[]（4 B/条，严格递增）
```

入口签名：`z62_u32 z62_main(const struct z62_api *api)`，返回 `0` 保留模块驻留内存；返回非 `0`（仅限尚未挂接任何回调槽时）由宿主释放内存并退回原厂。

---

## 5. 探测与注入面（经 `eg1850_mas_01700` 反汇编核实）

### 5.1 SIF 入口只读双点探测（禁止写代码页）

| 探测点 | 虚拟地址（`0x10020000 + file_off`） | 原厂首 8 B（两个 u32） | 说明 |
|---|---|---|---|
| **Site A：`SIF-common`** | **`0x1032C9CC`**（`f=0x30C9CC`） | `0x47F0E92D`、`0x540BE9DD` | `push.w {r4..sl, lr}`；`ldrd r5, r4, [sp, #0x2c]`（bit 0 → `probe |= 1`） |
| **Site B：`SIF-table-B`** | **`0x1032CC50`**（`f=0x30CC50`） | `0x4FFFE92D`、`0x68C04606` | `push.w {r0..fp, lr}`；负责向 `0xC1867E38` 写入活动模式参数（bit 1 → `probe |= 2`） |

- 两点均匹配时 `probe = 3`、`status = 0`；任一不匹配则 `status = 1`，跳过一切 CFG 设置/DRAM 改写，预拍摄继续正常运行。
- **修正说明**：早期草稿漏加 `MAS_BASE` 偏移 `0x20000`，误将 `0x1030C9C8`（实为 `f=0x2EC9C8` 的 `SIF_5-static` 错误计数器）当成 `SIF-common`；v1.1 已按真实 `eg1850_mas_01700` 修正。

### 5.2 SIF 活动模式参数块快照与掩码写

| 项 | 值 |
|---|---|
| 结构基址 | **`0xC1867E38`**（所属 SIF 状态簇 `0xC1867D38 + 0x100`，下一全局块起于 `0xC1867EB8`） |
| 精确边界 | `128 B` = `32 × u32`（`offset = 0x00..0x7C`，严格落在单一结构块内，绝不越界污染相邻全局变量） |
| 快照环 | 64 条 × 140 B（`seq`、`CNTVCT lo/hi`、32 个 `u32`），仅在空闲态（`z62_burst_capture_idle()`）轮询 |
| 掩码写 | 当且仅当 `status==0 && cfg_state==1 && enable==1` 时，对 `0xC1867E38 + off` 执行 `*p = (*p & ~mask) | (value & mask)` |

### 5.3 连拍设置项覆盖（静音电子快门 & 释放模式）

| 功能 | 读接口 | 官方 SDK 写接口 | 参数与底层机制 |
|---|---|---|---|
| **静音摄影（电子快门）** | `0x1063F9E9(0x057A)` → `0\|1` | **`0x104D273B(&u8_val)`** → `0x2001` | 查表 `0x119FAC8C+0x28`、写属性 `0x057A`、同步更新 `[0xC188C214+5]` 与 `0x5003` 通知；**同时支持 `silent=1`（开）与 `silent=0`（关）** |
| **释放模式（连拍档位）** | `0x104D4A2F()` → SDK 码 | **`0x104D4B45(&u16_le_mode)`** → `0x2001` | 查表 `0x119FBB10+0x24`，原子更新属性对 `(0x0209, 0x020A)` 与自拍 `0x0008`：`0x0001`=单拍、`0x8010`=CL、`0x0002`=CH、**`0x8019`=高速连拍延长 `H*`（`0x0209=1, 0x020A=2`）**、`0x8011`=自拍。（修正了早期误写布尔属性 `0x057B` 的缺陷） |

---

## 6. CFG 规范（`B:\Z62BURST.CFG`，Fail-Closed）

UTF-8（兼容 BOM）或 ASCII 文本，严格 `< 1,024 B`（≤ `1,023 B`）：

```ini
Z6BR1
enable=0
# silent=1          # 0=关闭静音摄影, 1=开启静音摄影 (0x104D273B)
# release=0x8019    # 0x8019=Continuous H* (0x104D4B45 -> 0x0209=1, 0x020A=2)
# field=0x10,0x0000ffff,0x0002
```

- `enable=0` 或缺少 enable 时，field、silent 和 release 均不改写。重复 enable 使整份配置无效。
- 首条非空非注释行必须为 `Z6BR1`；支持行尾 `#` 注释。
- `field=offset,mask,value`：三项均支持十进制与 `0x` 十六进制；`offset` 必须 4 字节对齐且 `<= 0x7C`，最多 8 条。
- **Fail-Closed 铁律**：若出现任何未知指令、数值语法错误、未对齐/越界 `offset`、缺失 `Z6BR1` 头或文件 ≥ 1024 B，`z62_burst_cfg_load()` 立即置 `cfg_state = 2`（`INVALID`），清空全部待执行项（**0 次 DRAM 写、0 次设置写**）。

---

## 7. 遥测窗口布局（PTP `0xF032` 只读）

### 7.1 预拍摄遥测 `0xC5EFFE80`（64 B = 16 × u32）

| 字 `[i]` / 偏移 | 字段含义 |
|---|---|
| `[0]` `0x00` | magic `'Z6CP'` = `0x5043365A` |
| `[1]` `0x04` | `status`（`0`=正常，`1`=`pre_capture_ready` 槽不匹配，`2`=worker 创建失败） |
| `[2]` `0x08` | 低 16 位 `RING_SLOTS` (`64`) \| 高 16 位预拍摄遥测协议版本 (`3`) |
| `[3]` `0x0C` | `RING_BYTES` (`0x22000000` = 544 MiB：384 MiB RAW + 160 MiB JPEG) |
| `[4]` `0x10` | `duration_index \| (boot_source << 8) \| (saves_ok << 16) \| (save_errors << 24)` |
| `[5]` `0x14` | `jpeg_start_mode \| (menu_installed << 8) \| (cfg_seq << 16)` |
| `[6..13]` `0x18..0x34` | `&enabled`, `&ring_count`, `&ring_peak`, `&cache_saves`, `af_stats`, `stream`, `card_burst_stats`, `&z62_cfg` |
| `[14]` `0x38` | `task_result` |
| `[15]` `0x3C` | `~magic` (`0xAFBCC9A5`) |

### 7.2 连拍侧载遥测 `0xC5EFFEC0`（64 B = 16 × u32）

| 字 `[i]` / 偏移 | 字段含义 |
|---|---|
| `[0]` `0x00` | magic `'Z6BR'` = `0x5242365A` |
| `[1]` `0x04` | `status`（`0`=正常，`1`=ROM 入口探测不匹配，`2`=内部错误） |
| `[2]` `0x08` | `probe` 位掩码（`bit0`=`0x1032C9CC` 匹配，`bit1`=`0x1032CC50` 匹配；正常为 `3`） |
| `[3]` `0x0C` | `seq`（空闲轮询总次数） |
| `[4]` `0x10` | `hits`（CFG `field=` 掩码写累计次数） |
| `[5]` `0x14` | `cfg_state`（`0`=无 CFG 文件，`1`=加载成功，`2`=Fail-Closed 拒绝） |
| `[6]` `0x18` | `fields \| (errors << 16)` |
| `[7]` `0x1C` | `&z62_burst_prof`（指向模块自有 64 B `Z6BP` 逐曝光计时与 `CAPSEQ` 遥测块，魔数 `0x5042365A`） |
| `[8..11]` `0x20..0x2C` | `0xC1867E38` 最近快照前 4 个 `u32`（`+0x00..+0x0C`） |
| `[12]` `0x30` | `silent_before \| (silent_after << 8) \| (silent_cfg_enc << 16) \| (set_err << 24)`（`silent_cfg_enc`: `0`=未配，`1`=配 `0`，`3`=配 `1`；`set_err`: `bit0`=silent 失败，`bit1`=release 失败） |
| `[13]` `0x34` | `release_before`（`0x104D4A2F()` 返回的 SDK 码，如 `0x0001` / `0x8019`） |
| `[14]` `0x38` | `release_after`（写后回读 SDK 码） |
| `[15]` `0x3C` | `~magic` (`0xADBD C9A5` = `0xADBDC9A5`) |

---

## 8. 自包含打包与复现门控

源码包 解压到**任意独立目录**后，以下操作必须直接通过：

1. `python tools/build_z6ii_module.py src/z62_precapture_main.c --output artifacts/Z62APP.BIN`（自动定位 `src/sdk/module.ld`，与预置 `artifacts/Z62APP.BIN` SHA-256 完全一致）；
2. `python tools/build_z6ii_host.py --compile-only <out.bin>`（无尼康原厂包时亦可独立编译验证 4,844 B 宿主加载器；传入 `--repo-root` 可重签完整 v1/v2 宿主固件）；
3. 仓库不附机身固件。历史测试使用的宿主为 `Z6_2_0170_sdhost_flashed_v1.bin`（`fe19de28…`）与 V2.2 `Z6_2_0170_sdhost.bin`（`aa57ecba…`）；
4. `CHECKSUMS.txt` 覆盖包内所有成员文件并逐项通过 SHA-256 核验。

---

## 9. 菜单文案与中文限制说明

预拍摄菜单使用原厂动态 ASCII 槽（`Z62_LBL_* = 255..267`，单字节 `strlen` + 8-bit 字形表）。QEMU 实测写入 UTF-8 中文会因该字体通道无 CJK 字形而渲染为空心圆占位符，因此当前侧载模块保持清晰稳定的英文菜单文案（`Pre-capture` / `Pre-capture time` / `Start pre-capture` / `AF replay`）。

---

## 10. AF Replay & Live In-Camera v28.2 主体注入单元（`plugin/z62_af_replay.h`）

1. **两阶段架构（遵守安全不变式 I1–I6）**：
   - 内置 `edge_student_v28_2_pchead_mix` 冻结权重（`plugin/af28_weights.bin`，`273,600 B`，21 层 `dw3x3` / `pw1x1` Q31 定点卷积 + `plugin/af28_model_data.h` Q16/Q12 查找表）。
   - **第一步（`AF replay: Off` 冷启动透传取证，100% 原厂零改写）**：
     - `worker()` 首次轮询通过原子 CAS 挂接经 `eg1850_mas_01700`（`MAS_BASE = 0x10020000`）反汇编与真机 `0xF032` 核实的 **13 个可写 DRAM LiveView AF 回调槽**：
       - 7 个 60 Hz 实时主体汇合槽（`0xC186B0D4`, `0xC186B5BC`, `0xC186BCD4`, `0xC186C410`, `0xC186C9EC`, `0xC186CED4`, `0xC186D610` → 原厂 `0x10273051`，覆盖 `#0x200..#0x206` 全部自动区域/人物/动物/追踪管线）；
       - 3 个 60 Hz `0x041D0005` 主体对焦框发布槽（`0xC186B7D4`, `0xC186BEEC`, `0xC186D0EC` → 原厂 `0x10273447`，镜像 `0xC23E7D18` 并回调 `[job+0x1AC]`）；
       - 2 个原生追踪步进槽（`0xC186C4F8`, `0xC186D6F8` → 原厂 `0x10272459`，工作块 `0xC23E7A70`）；
       - 1 个 LiveView AF 对焦框主绘制槽（`0xC181A5EC` → 原厂 `0x1076C6AD`，LCD 矩形表 `0xC1FA3BC0`、请求表 `0xC1FA3DC8`）。
     - 当菜单保持 `AF replay: Off`（`mode == 0`）时，仅被动记录活动槽位掩码 `active_slot_mask`、`[job+0x124]`（`384×256` NV12 Y 平面，如 `0x8CD96180`）、`[job+0x128]`（`192×128×2` NV12 UV 色彩平面及中心采样字节）、原生 `job+0x1C4`/`job+0x708` 检测框与 LCD 绘制矩形，**零额外后台推理任务、零对焦数据改写**。
   - **第二步（`Aircraft / Vehicle / Vessel` 实时 LiveView NV12 全彩推理 + `job+0x1C4` & `0x041D0005` 双路主体框注入）**：
     - 当用户在 `Setup Menu -> Pre-capture -> AF replay` 中选择 `Aircraft`（`1`）/ `Vehicle`（`2`）/ `Vessel`（`3`）时，惰性拉起 `af_replay_worker`：
       1. 若卡上存在有效 `B:\Z62AF.FRM`（`110,600 B` `ZAF1` + 流式 IEEE CRC-32），先完成单帧离线回放（`AFR1` 1296/1296 逐字节精确匹配 Q31 参考）；
       2. 随后自动进入连续 LiveView 推理环：无锁握手（`AF_LV_WANT -> AF_LV_FILLING -> AF_LV_READY`）从 `[job+0x124]` + `[job+0x128]` 抓取最新 `384×256` NV12 全彩实时帧（2×2 亮度均值 + 1:1 UV 色度 BT.601 转 BGR + `-127` 上下信箱边填充为 `192×192×3` INT8 张量），以每轮 `4` 切片（`1 ms` 主动让出 CPU，半按/连拍/写卡忙态经 `z62_burst_capture_idle()` 立即避让）完成 21 层推理。
       3. 命中目标类别时（含 `hold_misses` 短时保持抗闪烁），清空竞争的原生人物/动物框（`job+0x1C4` / `job+0x708` / `job+0xCBC`），将 `192×192` 检测框逆映射回 `384×256` 写入 `job + 0x1C8`（`18 B` 记录送入 `0x10273051 -> 0x102EF97E` 选框追踪器），同时在 `0x10273447` 发布钩点按 60 Hz 向 `[job+0x1AC]` 发送 `0x041D0005`（`28 B` 框包并同步 `0xC23E7D18`），原生驱动黄色对焦框与相位/反差 AF 伺服。
2. **可选卡上调参文件（`B:\Z62AF.CFG`，Fail-Closed）**：
   - UTF-8（兼容 BOM）/ ASCII `key=value` 文本（`<= 512 B`），支持 `#` 或 `;` 注释：
     - `live=0|1`（默认 `1`，开关实时 LiveView 抓帧推理）
     - `inject=0|1`（默认 `1`，`0` 时仅跑实时推理遥测、不向 AF 注入框）
     - `gate_q16=-65536..262144`（默认 `42770`，即 `logit 0.6526`）
     - `hold_misses=0..16`（默认 `4` 帧目标保持）
     - `score=100..1000`（默认 `850`，注入 `18 B` 记录的置信度分值）
     - `color_src=0|1|2`（默认 `0`=NV12 `Cb,Cr` 全彩；`1`=NV21 `Cr,Cb`；`2`=仅亮度 `(Y,Y,Y)`）
   - 任何未知键、语法错误、越界或空文件立即整文件拒绝写入（`cfg_status >= 2`，保持安全默认参数）。
3. **只读遥测布局（`AFR1` `40 B` + `AFL1` `192 B`）**：
   - `0xC5EFFE80` 预拍摄遥测块 `t[10] -> af_stats[7]` 指向 `af_replay`（`40 B`，魔数 `'AFR1' = 0x31524641`），其 `+0x24` 字段 `live_ptr` 指向 `192 B`（`48 × u32`）实时遥测块 `af_live`（魔数 `'AFL1' = 0x314C4641`）：
     - `+0x00..+0x1F`：`magic`、`version`（含 `cfg_status` / `color_src`）、`hooked_mask`（全部成功为 `0x1FFF`）、`active_slot_mask`、`fdsv_calls`、`disp_hits`、`track_hits_202/205`；
     - `+0x20..+0x47`：`slot_hits[0..9]`（10 个 FDSV 槽独立命中计数）；
     - `+0x48..+0x67`：`last_job`、`last_ctx`、`last_res_buf`、`img3b0_ptr/geom`、`img3d8_p0/geom/sample`；
     - `+0x68..+0x87`：原生 `native_count/cx_cy/w_h/score_kind`、LCD `disp_last_req/rect0_xy/rect0_wh`、`track_pos_ext`；
     - `+0x88..+0xBC`：`frame_state`、`lv_frames_grabbed`、`lv_inferences`、`lv_hits`、`lv_last_ms`、`lv_gate_q16`、`box_valid/mode/xy0/xy1`、`injected_cx_cy/w_h/count`、`dropped_native`。
   - 可通过 `python work/z6ii_precapture/probe_live_z62.py` 经只读 `0xF032` 一键读取解析。


---

## 11. v2 增强特性（高速单事务加载、双卡槽、组合键干净启动、通用 NOR 素材槽）

1. **单事务高速加载 + 查表 CRC-32（`src/host/host.c`）**：
   - `READ_CHUNK = MAX_FILE`（`1,048,576 B`）：直接分配 64 B 对齐的 `raw` 缓冲（含尾部 EOF 字节），≤ 1 MiB 的模块通过 **单次 `FS_READ`（`0x104d6927`）事务** 一次读完，消除早期 512 B 分块循环的数百次系统调用。
   - 使用 16 项半字节查表 `crc_nibble` 与 32 位字对齐拷贝/清零；轮询间隔降至 `20 ms`。
2. **双卡槽侧载（`A:\` CFexpress/XQD 优先，回退 `B:\` SD）**：
   - 宿主 `worker()` 轮询 Slot 0（`0x1050c051(0)` → `A:\Z62APP.BIN`）与 Slot 1（`0x1050c051(1)` → `B:\Z62APP.BIN`），通过 `struct z62_api`（`size >= 28`，向后兼容 v1 宿主与旧模块）将实际 `boot_drive`（`'A'` / `'B'`）传给 `z62_main()`，配置与持久化文件自动跟随启动盘符。
3. **组合按键干净启动（`CLEAN_BOOT = 12`）**：
   - 开机瞬间同时按住 **`MENU` + `OK`**（实机 DRAM 差分核实 `0xC1818D80` bit15=MENU、bit0=OK），即使插着带 `Z62APP.BIN` 的卡也会跳过扩展加载，保留机身宿主。
4. **通用只读 NOR 素材槽（`Z62A` @ `0x12600000..0x129BFFFF`，上限 3.75 MiB）**：
   - 开放 `eg1850_mas_01700` 末梢（`0x125147B9`）之后、工厂资产区（`0x12A00000`）之前经实片与页表核实的空闲 NOR 区间，**不预设具体素材内容**，供开发者按需存放任意只读大块数据（模型权重、LUT、字库等）。
   - `tools/build_z6ii_host.py --nor-asset <file> [--nor-asset-flags <u32>]` 自动生成 64 B `Z62A` 头（magic `0x4132365A`、version `1`、size、flags、payload CRC32、header CRC32）并重签 K8 容器。
   - 运行期由 `host.c` 校验后经 `api->nor_asset_va`（`0x12600040`）与 `api->nor_asset_size` 传递给卡上模块；无卡时绝不触碰或执行；旧版自启动模块标记不再生效。
5. **PTP 远程推送（`SendObjectInfo 0x100C` / `SendObject 0x100D` 劫持，`Z62P` 协议）**：
   - tools/push.py 仅配套 V2.2。普通对象请求仍交给原厂处理。USB 与 Wi-Fi 传输未在真机验证。
   - 允许 Z62APP.BIN、Z62BURST.CFG、Z62AF.CFG 和 Z62AF.FRM，最多 1 MiB。CFG 在原始文件前加 14 字节的 #Z22:、8 位大写十六进制 CRC32 和 LF。原始连拍配置最多 1009 字节，AF 配置最多 498 字节。直接放卡的普通配置仍可读取。
   - 接收前和写入前均检查同名文件。只有明确返回文件不存在时可新建。写后关闭并重新打开，校验长度和 CRC32。文件已存在、盘不可用、写入失败和暂时繁忙分别返回 0x200C、0x2013、0x2002 和 0x2015。接收期间拒绝第二个传输。请勿在传输时换卡或并发修改文件。
6. **JPEG 前处理通道（`0x102C3D36` 14 B gate + 模块 ABI v2 `Z62C` 通道表）**：
   - 主固件 `0x102C3D36..0x102C3D43`（已扫描确认无内部分支落入）替换为 14 B `movw/movt r12 -> orr #1 -> bx r12`，跳入 `entry.S` 的 `z62_jpeg_pre_gate`（`0x12498316`）。
   - `Z62_CH_SLOT` 位于 **`0xC18AEDB4`**（已将 `0x140C4` BSS 起点下移至 `0xC18AEDB4`、长度 `0x1298A9C`，由 `__scatterload_zeroinit` 在开机前自动清零并确保映射有效，与 `ANCHOR 0xC18AEDB8` 相邻）。
   - `host.c` 同时兼容模块 ABI `v1`（`0x24..0x3F` 全 0）与 `v2`（`0x24`=`channels` 表偏移、`0x28`=`count`、`0x2C..0x3F` 全 0）；解析 `'Z62C'`（ver=1）表中的 `id=1`（`Z62_CH_JPEG_PRE`），仅在模块入口成功返回后写入 `Z62_CH_SLOT`（异常表静默忽略、模块卸载/失败清 0、无模块时 `Z62_CH_SLOT==0` 直通原厂）。
7. **防旧状态残留与加载诊断（`Z6DG` @ `state_ptr + 0x70`）**：
   - `0x140C4` scatter 表项 `BSS_NEW = (0xC18AEDB4, 0x1298A9C)` 由 `__scatterload_zeroinit` 在每次开机冷启动时（待机唤醒不重跑、同轮不重复）自动清零 `Z62_CH_SLOT (0xC18AEDB4)` 与 `ANCHOR (0xC18AEDB8..0xC18AEDBF)`，减少旧指针残留风险；同轮内 `host_state()` 仍保持去重。
   - `struct state + 0x70` 新增 32 B `Z6DG` 诊断块（`magic='Z6DG'`, `version=1`, `stage`, `fail_stage`, `attempts`, `slot_idx`, `fs_open_rc`, `fs_err_rc`），区分 `NO_CARD / NO_FILE / OPEN_ERR / READ_FAILED / VERIFY / MODULE_FAILED`，并保留首次失败原因；可通过 `tools/push.py status` 或 `0xF032` 只读查看。
8. **USB/MTP 联机态与只读 NOR 素材**：
   - `worker()` 门控由硬卡 `app[16]==3` 放宽为 `app[0]==1 && app[24]==2 && (app[16]!=0 || attempt>=100)`，解决插手机/电脑开机时 MTP 抢占 USB 导致跳过读卡的问题；`push.c` 的 `app_idle_ready()` 同步放宽为 `app[0]==1 && app[24]==2`。
   - v2.2 仅允许卡上模块，旧 NOR flags 1 和 3 均不启动。静态素材只在有效卡上模块加载后检查。
9. **远程传输版本 3**
   - 自动、强制 A、强制 B 的 flags 为 0、2、4。仅自动模式使用已成功启动的盘，若没有成功加载模块则只接受唯一就绪盘。不能唯一决定时要求指定盘。显式选盘也要检查就绪。最后一块另加 bit 0。匹配文件名和 CRC 的零长度 INFO 携带 flags 8 表示取消。
   - 传输按顺序校验偏移、序号和 CRC。暂忙保留进度。按文件长度分配缓冲，成功、终止错误或取消后释放。断链或不匹配的消息可能使未完成传输保留至关机。没有确认相机具备独占创建或原子替换能力，禁止并发写入。写新文件失败可能留下残件。

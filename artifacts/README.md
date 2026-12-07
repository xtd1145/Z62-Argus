# Nikon Z 6II C 1.70 预拍摄 + 连拍侧载（SD 加载宿主 + 可回退卡上模块）

> 日期：2026-11-25
> 强制规范：工作区根目录 `AGENTS.md`（**所有开发一律先走 SD 卡侧载，真机实测稳定后才允许做整包**）
> 详细设计规范：`work/z6ii_precapture/SIDELOAD_SPEC.md`（v1.1）；连拍审计与设计：`work/z6ii_precapture/BURST_SIDELOAD.md`

---

## 1. 交付产物与 SHA-256

| 文件 | 大小 | SHA-256 | 作用 |
|---|---|---|---|
| `Z6_2_0170_sdhost_flashed_v1.bin` | 49,002,888 B | `fe19de28f2b0ad3e402bc0c0e6a7d483e15a77ce1e199eab5425c8c74f1c5cf0` | **你真机当前已刷入的 v1 侧载宿主固件**（含 1,460 B 加载器 + 44 B 只读 PTP `0xF032`；直接兼容最新版 V4 `Z62APP.BIN`，**无需重刷机身**） |
| `Z6_2_0170_sdhost.bin` | 49,002,888 B | `00b5c36004da2f551b369cf5e54bcb1e6093163e5c74a1ca8ad5dd5084864a21` | **v2 侧载宿主固件**（在 v1 基础上增加 `0x1403C` `__scatterload_zeroinit` 4 B 修复，供归档/新机刷入；无卡模块时 100% 原厂运行） |
| `Z62APP.BIN` | 323,240 B | `8ebb7e9164bad060da0a1187b1ce9a6248d881a7b0f8e785ed3a385adc78a8f4` | **预拍摄 V3 + 连拍侧载 V4.2（含 `Z6BP` `CAPSEQ` 微秒级逐曝光计时器）+ AF Live/Replay v28.2** `Z62M` 可重定位模块（拷至 `B:\Z62APP.BIN`，**拔卡即回原厂**）：预拍摄 V3（双记录配置持久化 + RAW/JPEG + 双卡）+ 连拍侧载（真实 `0x1032C9CC` 探测、`0xC1867E38` 32 字快照、Fail-Closed CFG、官方 SDK `0x104D273B`/`0x104D4B45`、`Z6BP` 48 MHz `CAPSEQ` 逐帧微秒间隔遥测）+ **AF Live & Replay v28.2**（挂接 13 个 60 Hz LiveView AF RAM 回调槽：`0xC186B0D4..D610` 合并×7 + `0xC186B7D4/BEEC/D0EC` `0x041D0005` 发布×3 + 追踪×2 + LCD 绘框×1；`Off` 档 100% 零改写透传取证 `AFL1`；`Setup Menu -> Pre-capture -> AF replay` 选 `Aircraft / Vehicle / Vessel` 时执行机内实时 `176×118` 三平面 YCbCr / `384×256` NV12 `-> 192×192×3` 21 层 INT8 Q31 推理 + 双路注入 `job+0x1C4` & `0x041D0005` / `0xC23E7D18`，并兼容 `B:\Z62AF.FRM` 离线回放与可选 `B:\Z62AF.CFG` Fail-Closed 调参） |
| `Z62BURST.CFG` | 432 B | `4f4b537edb1b1e63cd30b83ccbc3b415e42633ef4c23a9474a2de332d3fb70f5` | 连拍侧载配置模板（默认 `enable=0`，纯只读快照不改参数；任何语法/越界错误整文件 Fail-Closed 拒绝） |
| `Z62AF.FRM` | 110,600 B | `b39c4c2f746590fd7058a4efcd728b423df7b9d4c4e551621d484369a3f7510f` | 确定性 `ZAF1` 合成测试帧模板（`192×192×3` INT8 + `'ZAF1'` + IEEE CRC-32 `0xfb7dd0c1`；可用 `make_af_frame.py pack --input <jpg>` 生成实拍目标帧） |

---

## 2. 核心能力摘要

1. **预拍摄 V3 全能力**：
   - `Setup Menu -> Pre-capture`（英文菜单，规避动态 ASCII 槽无 CJK 字形导致的空心圆）：支持开关（On/Off）、预拍窗口（0.3 / 0.5 / 0.7 / 1.0 s）、触发键（Half-press / AF-ON / Either）。
   - **卡上双记录 CRC 持久化**：空闲态自动交替写入 `B:\Z62APP.CFG` 与 `B:\Z62APP.CF2`（单调序号 + 按位取反 + IEEE CRC-32 + 写后立即回读校验），断电损坏自动回退上一条有效记录。
   - **RAW（NEF 12/14-bit）+ JPEG + 双卡全模式**：支持**单卡槽**及**双卡溢出（Overflow）/ 双卡备份（Backup）/ RAW 主卡槽 1 + JPEG 副卡槽 2**；独立 RAW 池（`Pool 0x50/0x00`，384 MiB）与 JPEG 池（`Pool 0x0f`，160 MiB）共 544 MiB 预算，池满按最老曝光组整组淘汰，乱序/迟到帧按曝光号重排。
2. **连拍侧载 V4.1（经反汇编修正）**：
   - **只读双点探测**：核验真实 `SIF-common` `0x1032C9CC` 与 `SIF-table-B` `0x1032CC50`（`probe = 3`），零代码页写入。
   - **真实 SIF 活动模式块快照**：仅在空闲态（非半按/全按/写卡忙态）快照 `0xC1867E38..0xC1867EB7`（32 字 = 128 B）入 64 条环，并在 `enable=1` 时支持最多 8 条 4 字节对齐掩码写。
   - **官方 SDK 静音快门与释放模式覆盖**：`silent=0|1` 调用 `0x104D273B`（属性 `0x057A`）；`release=0x8019` 调用 `0x104D4B45` 原子切换至高速连拍延长 `H*`（更新 `0x0209=1, 0x020A=2`）。

---

## 3. 真机验证与回退步骤

1. **无需重刷机身**：你机身已刷入 `Z6_2_0170_sdhost_flashed_v1.bin`（`fe19de28…`），只需将 `Z62APP.BIN` 拷入 SD 卡根目录 `B:\Z62APP.BIN`（可选同时拷入默认 `enable=0` 的 `B:\Z62BURST.CFG`）。
2. **开机设置**：照片模式 + **静音摄影 ON** + **释放模式 H*（高速连拍延长）** + 单卡或任意双卡模式。
3. **只读 USB 遥测核验（严禁使用 `0xF033`）**：
   ```powershell
   python work\ptpread\ptp_read.py read --addr 0xC5EFFE80 --len 64   # 预拍摄: magic='Z6CP', status=0
   python work\ptpread\ptp_read.py read --addr 0xC5EFFEC0 --len 64   # 连拍侧载: magic='Z6BR', status=0, probe=3
   ```
4. **三级无损回退**：删 `B:\Z62BURST.CFG`（停用连拍 CFG）→ 拔卡或删 `B:\Z62APP.BIN`（冷启动 100% 恢复原厂逻辑）→ 菜单回刷原厂 1.70 固件。

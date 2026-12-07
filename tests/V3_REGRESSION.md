# Z62APP.BIN V3 回归套件：从 6/10 到 10/10

> 日期：2026-11-24
> 对象：`dist/precapture/Z62APP.BIN`（32,600 B，`1d7567bd…8d2e`）
> 脚本：`work/z6ii_precapture/test_z62app_unicorn.py`（Unicorn，真 ROM `eg1850_mas_01700`）
> 结论：**T1–T9c 10/10 PASS**；其中 3 处失败是测试装置（harness）错误，1 处是模块诊断字段语义不精确，已分别修正。

---

## 1. 接手时的状态

上一轮（Gemini）已经把 V3 模块与 T1–T9c 套件写到一半，实测停在：

| 套件 | 接手时 | 现象 |
|---|---|---|
| T1–T5 | PASS | 头部/CRC、11 槽挂接、V3 遥测、fail-open 均已通过 |
| T6 | FAIL | `cold_fallback=(en=0,src=1,seq=1)`，断言期望 `src=3` |
| T7 | 崩溃 | `AssertionError: Pre-trigger record not intercepted! rem=2` |
| T8–T9c | 未执行 | 被 T7 断言中断 |

---

## 2. 根因与修复

### 2.1 T7 崩溃：输入回调表顺序错位（harness bug）

`Z62Harness` 把 `INPUT_CBS`（原生注册 0..3）写成
`[0x1022a8d9, 0x1022a8a1, 0x1022a921, 0x1022a8f5]`，但模块按
**0..3 = 半按 down / 全按 down / 全按 up / 半按 up**
解释（见 `pre_capture.c` 的 `input_dispatch`，`0x1022a8ff / 0x1022a8d9 / 0x1022a8a1 / 0x1022a869`）。

于是 `send_input(0)`（本意"半按"）实际投递 `0x1022a8d9`＝全按 down，模块立刻置
`control |= FROZEN` 并 `triggered=1`；后续所有"预拍"记录都被 `card_queue_pre_slot()`
按"冻结后(post)"过滤掉，`CARD_SLOT` 不拦截，`request+0x7c` 不减，断言失败。

**修复**：`INPUT_CBS` 改为正确顺序；`0x1022ce22` 对 `0x58`（物理半按查询）也返回 `sw1_down`。
修复后 `control=0x8`（仅 generation），`post_seen=0`，拦截恢复正常。

### 2.2 T6：`boot_source` 语义（模块侧改进 + 断言对齐）

旧实现 two-slot 都失效时用 `seq_a > 1 ? 3 : 1` 猜"是否回退"，既不精确，也无法表达
"只有 B 有效且 B 就是最新"这一常见情形（旧代码一律返回 3）。

双记录按 **seq 奇→A、偶→B** 交替写，因此可以精确判定：

| 现场 | `boot_source` |
|---|---|
| A、B 都在，取 seq 大者 | 1（A 新）/ 2（B 新） |
| 只有 A 有效 | 1（A 必为最新，奇 seq 写 A） |
| 只有 B 有效，seq 偶 | 2（B 是最新） |
| 只有 B 有效，seq 奇 | 3（更新的 A 记录丢失，回退） |
| 都无效/首次 | 0（默认值） |

**修复**：`sdk/z62_config.h` 的 `z62_cfg_boot_load()` 按上表实现；测试补成 4 种冷启动
（both / only-A / only-B / odd-seq-B）并断言各自来源。`boot_source` 仍在遥测 `[4]` 高字节。

### 2.3 T7 / T9a 通知顺序：两条发布路径本来不同（断言对齐）

模块对完成通知有两条路径，顺序契约不同：

- **预拍帧（pre-trigger）**：写卡落地时按 **曝光序 + 同曝光内 ring 到达序** 发布
  （`store_reserve()` 用 `store_before()` 排序：exposure → RAW 优先 → 卡槽 → DCF ID）。
- **全按后帧（post-trigger）**：`card_stream_close()` 缓存，`finish_image_notice()`
  按 **曝光序 + 同一曝光内 DCF 身份升序** 重排后统一回放。

所以同一曝光的 NEF/JPEG：预拍保持到达序，全按后按 ID 升序（fmt 0 的 JPEG 先）。
原断言对两条路径用了同一个假设，故失败。

**修复**：断言按各自的确定性契约书写。T9a 同时验证了迟到帧 **7133 被插回 7133 位**
（实际通知序列 `7132-nef,7132-jpg,7133-nef,7133-jpg,7134-nef,7134-jpg,7135-jpg,7135-nef`），
即 R70 的"乱序帧不丢且回到曝光位"成立。

---

## 3. 10 个套件覆盖的内容

| 套件 | 覆盖 |
|---|---|
| T1 | `Z62M` 头、ABI、target `0x01700062`、整包 CRC32、重定位表 |
| T2 | `z62_main(&api)` 返回 0、worker 任务创建 |
| T3 | 11 个原生回调槽全部指向模块（含 `FILE_STATE+0x14`） |
| T4 | V3 遥测：`slots=64`、`544 MiB`、`enabled=1`、Setup Menu 44 行 `Pre-capture` |
| T5 | 任一槽不匹配 → 返回 2、其余槽零改动（fail-open） |
| T6 | 双记录 CRC 配置：交替写、回读校验、4 种上电来源 |
| T7 | NEF 4 段 + JPEG 6 段同号配对、Pool 0x50/0x0f 独立分配、字节级回读 |
| T8 | 双卡：Slot 1 NEF + Slot 2 JPG 经 peer 通道、交错通知顺序 |
| T9a | 迟到预拍帧保留并插回曝光位（8/8 文件） |
| T9b | RAW 池压力：整组淘汰最老曝光对、`0x10509ce9` 回滚 2 个 ID |
| T9c | 半按取消：0 写卡、4 个 DCF ID 回滚、0 泄漏租约、二次触发正常 |

---

## 4. 整机侧证据（QEMU 全机模型）

Unicorn 之外，V3 也被本机 `nikon-z62-dual-lab` 整机加载过一次（4 GiB FAT32 卡镜像、
卡根 `B:\Z62APP.BIN`，宿主仍是 v2 `Z6_2_0170_sdhost.bin`）。guest 3.96 s 时：

```
anchor       : c2cc0030 | 3d33ffcf
loader state : task 0x010000f3 / entry 0x1249840f / stack 0x2000
               image 0xc2d0d280 / mem 0x3aca8 (240,808 B) / last_status 0x0b = LOADED
telemetry    : 5043365a 00000000 00030040 22000000 00000003 00000102
               'Z6CP'   status=0 64槽/V3   544 MiB    dur=3    start=2/菜单已装
```

即钩子 → 任务 → 读卡 → 校验 → 重定位 → 安装 11 回调 → 遥测，全链路在整机模型里成立，
`task_result=0`。

复现：`work/z6ii_precapture/diag_v3_boot.py --card=.local/sdcard_z62app_v3.raw
--no-cores --guest-target=3.2 --every=45`（约 2.5 分钟到 guest 3.9 s）。

同一读数的可判定版本：`verify_v3_host.py --card=.local/sdcard_z62app_v3.raw`
（13 条断言 + JSON，PASS 才退出 0）。本机一次实测 **PASS**：wall 112.6 s、guest 3.32 s，
结果 `dist/precapture/Z62APP_v3_host_result.json`（含卡上模块 SHA-256 与逐项检查明细）。

> 注意：整机早期 guest 时钟约 0.007–0.03 guest 秒/墙钟秒；每次 HMP 采样四个核的 PC
> 会把它再拖慢 3–4 倍。所以只读遥测时不要顺带查寄存器。

## 5. 连拍侧载（V4 增补，v2.1 反汇编核实版）

V4 在同一模块里集成了连拍侧载单元（`plugin/z62_burst.c`，见 `SIDELOAD_SPEC.md`）：**只读双点探测**真实
`SIF-common`（`0x1032C9CC`）与 `SIF-table-B`（`0x1032CC50`）、在空闲态每 50 ms 快照真实 SIF 活动模式参数块
`0xC1867E38`（32 字 = 128 B，64 条环）、按 `B:\Z62BURST.CFG` 执行 **Fail-Closed** 掩码写与官方 SDK
静音快门（`0x104D273B`）/ 释放模式（`0x104D4B45` → `0x8019`）切换，遥测位于 `0xC5EFFEC0`（`'Z6BR'`）。

> v1 的"入口写 8 B 跳转 + trampoline"已被实测否决：QEMU 冷启动写完后 guest 冻结在 ~2.7 s
> （原厂代码页只读）。规范禁止运行期改代码页，详见 `SIDELOAD_SPEC.md` §5.1。

`test_z62burst_unicorn.py`（基于真实 `eg1850_mas_01700` ROM 代码路径，8 套）：

| 套件 | 覆盖 |
|---|---|
| T_B1 | 只读探测真实 `0x1032C9CC` + `0x1032CC50` → `status=0 / probe=3` |
| T_B2 | 空闲轮询：`seq` 递增、快照 `0xC1867E38` 32 字入环 |
| T_B3 | UTF-8 BOM + 十进制/十六进制 `field=` → `0xC1867E38+off` 掩码写命中 |
| T_B4 | 入口字节不匹配 → `status=1`，ROM 与 DRAM 零写入 |
| T_B5 | Fail-Closed：含语法错或非对齐 `offset` 的 CFG → `cfg_state=2`，整文件 0 次 DRAM/设置写入 |
| T_B6 | `silent=1` 与 `silent=0` 走真 ROM `0x104D273B` + `0x1063F9E9(0x057A)` 双向切换 |
| T_B7 | `release=0x8019` 走真 ROM `0x104D4B45` + `0x104D4A2F` 原子更新 `(0x0209=1, 0x020A=2)`，非法码 `0x9999` 置 `set_err=2` |
| T_B8 | 拍摄忙态门控：半按触发期间自动暂停后台轮询，零锁竞争 |

结果 **8/8 PASS**；同一构建上 `test_z62app_unicorn.py` **10/10 PASS**（预拍摄零退化；菜单文案保持英文，中文限制见 `SIDELOAD_SPEC.md` §9）。

新增脚本：

- `z62_burst.c`：SIF 钩子/记录/CFG/遥测（include 进 `z62_precapture_main.c`）。
- `test_z62burst_unicorn.py`：T_B1–T_B5。
- `make_burst_cfg.py`：生成/校验 `B:\Z62BURST.CFG`。
- `verify_v4_host.py`：整机双遥测 gate（预拍摄 + 连拍）。
- `disasm_mas.py`：按 VA 反汇编 stock mas（挂钩点核对用）。

---

## 6. 产物与复现

```powershell
# 模块（确定性构建；改 C 后必须重跑）
C:\Python314\python.exe work\z6ii_precapture\build_z6ii_module.py work\z6ii_precapture\z62_precapture_main.c --output dist\precapture\Z62APP.BIN
# 十套回归（约 1 分钟）
C:\Python314\python.exe work\z6ii_precapture\test_z62app_unicorn.py
# 符号地址（调试用，保留 module.elf 到 .local/z62dbg）
C:\Python314\python.exe work\z6ii_precapture\dump_symbols.py --rebuild
```

本轮新增辅助脚本：

- `work/z6ii_precapture/dump_symbols.py`：保留 `module.elf` 并导出关键全局符号地址
  （`enabled / in_flight / fallback / card_*` 等），供 Unicorn 侧定点观察。
- `work/z6ii_precapture/diag_t7.py`、`diag_t7b.py`：单曝光与 T7/T9a 场景的分量打印，
  把"没拦截"拆成具体守卫（`in_flight` / `fallback[7]` / `file_done` / RAM 窗口 / ID 校验）。

---

## 7. 仍然没被这层覆盖的面

- Unicorn 只建模到"回调 → 池租约 → 写卡对象 API → 通知"的接口边界；真机的卡驱动、
  FAT 事务、掉电时序仍不在模型内。
- `0x1050c19f/0x1050c1a5`（ID 校验）、`0x104f12d3`（peer 解包）等在 harness 里是真 ROM 调用，
  但其内部依赖的存储/对象状态是桩；T8 的 peer 通道是接口级验证。
- 30–45 fps（DX 高速）仍受 SIF/TG 运行期配置限制，见主 README 第 2 节。

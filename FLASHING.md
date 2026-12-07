# Z62-Argus 刷机与 SD 卡侧载使用指南

> 发布版本：**Z62-Argus**
> 适用机型：**Nikon Z 6II**（仅限固件版本 **C 1.70** / `eg1850_mas_01700`）
> 技术规范：详见同级目录 [`README-SPEC.md`](README-SPEC.md)（`SIDELOAD_SPEC v1.1` + AF Live/Replay v28.2）
> 安全准则：详见 [`AGENTS.md`](AGENTS.md)

---

## 0. 安全声明与三层无损回退

1. **实验性质**：本发布包为 Nikon Z 6II C 1.70 的研究与互操作侧载扩展包，刷机与使用风险自负。请务必保留一份**尼康官方原厂 C 1.70 固件（`Z6_2_0170.bin`）**作为最终回退保障。
2. **核心原理（刷一次宿主，换无数次卡上模块）**：
   - **SD 动态加载宿主固件**（`Z6_2_0170_sdhost*.bin`）只需通过相机菜单刷入机身一次；
   - 当 SD 卡根目录不存在 `B:\Z62APP.BIN`（或校验不通过）时，宿主加载器零钩子退出，机身 **100% 按原厂逻辑运行**；
   - 所有扩展功能（预拍摄 V3、连拍侧载 V4.2、AF Live & Replay v28.2）均封装在可重定位卡上模块 `B:\Z62APP.BIN` 中，**拔卡或删文件冷启动即恢复原厂**。
3. **三层无损回退阶梯**：
   - **L1（停用配置）**：删除 SD 卡上的 `B:\Z62BURST.CFG` / `B:\Z62AF.CFG`，仅保留基础侧载或恢复默认安全参数。
   - **L2（秒回原厂）**：冷启动前拔出 SD 卡或删除 `B:\Z62APP.BIN`，相机 100% 恢复原厂行为。
   - **L3（卸载宿主）**：将官方原厂 `Z6_2_0170.BIN` 拷入卡根，通过相机 `设定菜单 -> 固件版本 -> 升级` 回刷即可彻底恢复出厂固件。

---

## 1. 第一阶段：刷入 SD 动态加载宿主固件（仅需刷一次）

### 1.1 先确认你的机身是否需要刷机

- **若你此前已刷过 v1 宿主**（`artifacts/Z6_2_0170_sdhost_flashed_v1.bin`，SHA-256 `fe19de28f2b0ad3e402bc0c0e6a7d483e15a77ce1e199eab5425c8c74f1c5cf0`）：
  **无需重刷机身！** v1 与 v2 使用完全相同的 `Z62M` ABI v1，直接跳到 **第 2 节（部署 SD 卡侧载模块）**。
- **若机身当前是官方原厂 C 1.70（或尚未刷过宿主）**：
  请使用 **`artifacts/Z6_2_0170_sdhost.bin`**（v2，SHA-256 `00b5c36004da2f551b369cf5e54bcb1e6093163e5c74a1ca8ad5dd5084864a21`，大小 `49,002,888 B`）。

### 1.2 宿主固件刷机步骤

1. **校验文件完整性**：在电脑上核对 `artifacts/Z6_2_0170_sdhost.bin` 的 SHA-256（见 `CHECKSUMS.txt`），确认无损。
2. **准备电池与存储卡**：
   - 确保相机电池电量 **≥ 50%**（建议满电，切勿在刷机途中断电或拔卡）。
   - 使用相机机身格式化一张存储卡（建议仅插单张卡）。
3. **拷贝并重命名固件**：
   - 将 `artifacts/Z6_2_0170_sdhost.bin` 拷贝到存储卡**根目录**（最顶层目录，不要放进 `DCIM` 或 `NIKON` 文件夹）。
   - 将该文件重命名为 **`Z6_2_0170.BIN`**。
4. **在相机上执行升级**：
   - 将卡插入相机，开机。
   - 进入 **`设定菜单（Setup Menu） -> 固件版本（Firmware version）`**，选择 **`升级（Update）`** 并确认。
   - 等待进度条走完且相机自动重启提示完成（约数分钟）。
5. **清理刷机文件**：
   - 关机取出存储卡，在电脑上删除卡根目录的 `Z6_2_0170.BIN`，避免下次误触发升级提示。

> **关于固件版本显示 `HKR1` 的说明**：
> 刷入宿主固件后，相机菜单内版本号会显示为 `HKR1`。因多款实验/取证包均共用该版本串，请勿仅凭菜单显示区分版本；如需精确确认，可通过只读 PTP `0xF032` 读取 `0xC18AEDB0` 状态锚点。

---

## 2. 第二阶段：部署 SD 卡侧载模块（无需再刷机）

> **重要**：Z 6II 宿主加载器固定从 **SD 卡槽（`B:`）** 读取 `B:\Z62APP.BIN`。即使你在 CFexpress/XQD 卡槽（`A:`）也插了卡，也请将以下文件放入 **SD 卡根目录**。

| SD 卡路径 | 来源文件 | 是否必需 | 说明 |
|---|---|---|---|
| `B:\Z62APP.BIN` | `artifacts/Z62APP.BIN` | **必需** | Z62-Argus 核心侧载模块（预拍摄 V3 + 连拍侧载 V4.2 + AF Live/Replay v28.2） |
| `B:\Z62BURST.CFG` | `artifacts/Z62BURST.CFG` | 可选 | 连拍侧载配置模板（默认 `enable=0` 纯只读快照；任何语法/越界错误整文件 Fail-Closed 拒绝） |
| `B:\Z62AF.FRM` | `artifacts/Z62AF.FRM` | 可选 | `192×192×3` INT8 合成/实拍 AF 测试帧（`ZAF1` 格式，可用 `tools/make_af_frame.py` 生成） |
| `B:\Z62AF.CFG` | 自行按规范创建 | 可选 | AF 实时推理与注入调参（`live`、`inject`、`gate_q16`、`hold_misses`、`score`、`color_src`，Fail-Closed） |

> 注：`B:\Z62APP.CFG` 与 `B:\Z62APP.CF2` 为模块运行期在空闲态自动交替维护的双记录设置持久化文件，无需手动创建。

---

## 3. 第三阶段：开机验证与只读遥测

1. **装卡冷启动**：将带有 `B:\Z62APP.BIN` 的 SD 卡插入相机 SD 卡槽，开机。
2. **菜单核验**：
   - 进入 **`设定菜单（Setup Menu） -> Pre-capture`**（因原厂动态 ASCII 槽无 CJK 字形，菜单为英文）。
   - 可配置：开关（On/Off）、预拍窗口（`0.3 / 0.5 / 0.7 / 1.0 s`）、触发键（`Half-press / AF-ON / Either`）、`AF replay`（`Off / Aircraft / Vehicle / Vessel`）。
   - 推荐初始拍摄验证组合：照片模式 + **静音摄影 ON** + **释放模式 H\*（高速连拍延长）**。
3. **只读 USB 遥测核验（严禁使用 PTP 写命令 `0xF033`）**：
   在原仓库环境下可通过只读 PTP `0xF032` 查看模块状态：
   ```powershell
   python work\ptpread\ptp_read.py read --addr 0xC5EFFE80 --len 64   # 预拍摄遥测: magic='Z6CP', status=0
   python work\ptpread\ptp_read.py read --addr 0xC5EFFEC0 --len 64   # 连拍侧载遥测: magic='Z6BR', status=0, probe=3
   ```

---

## 4. 源码独立复现与校验

本发布包支持解压到任意独立目录后直接复现编译与校验，详细命令见 [`PACKAGING.md`](PACKAGING.md)：

```powershell
# 校验包内所有文件 SHA-256
python -c "import hashlib, pathlib; ok=all(hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()==h for h,p in (l.split('  ',1) for l in pathlib.Path('CHECKSUMS.txt').read_text('utf-8').splitlines() if l.strip())); print('CHECKSUMS OK' if ok else 'MISMATCH'); raise SystemExit(0 if ok else 1)"

# 重新编译 B:\Z62APP.BIN（产物应与 artifacts/Z62APP.BIN 逐字节一致）
python tools/build_z6ii_module.py src/z62_precapture_main.c --output artifacts/Z62APP_rebuilt.bin
```

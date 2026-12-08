# Z62-Argus — Nikon Z 6II C 1.70 侧载扩展与完整源码包

**Z62-Argus** 是面向 **Nikon Z 6II（固件版本 C 1.70 / `eg1850_mas_01700`）** 的侧载补丁与研究交付包，包含完整 C/汇编源码、独立离线构建与校验工具、Unicorn 真 ROM 回归测试套件、SD 卡动态加载宿主固件以及可直接部署的可重定位卡上模块（`Z62M`）。

> **核心理念：刷一次宿主，换无数次卡上模块。**
> 当 SD 卡根目录不存在 `B:\Z62APP.BIN`（或文件校验不通过）时，宿主加载器零钩子退出，机身 **100% 按原厂逻辑运行**；拔卡或删文件冷启动即可无损恢复原厂。

---

## 核心功能

- **预拍摄 V3（Pre-Capture V3）**（`src/plugin/pre_capture.c`）：环形帧缓冲、自动曝光/存储路由与持久化配置（`B:\Z62APP.CFG` / `CF2`）。
- **连拍侧载 V4.2（Burst Sideload V4.2）**（`src/plugin/z62_burst.c`）：基于 Fail-Closed 策略的 `B:\Z62BURST.CFG` 规则解析，支持空闲态 SIF 参数快照与只读遥测。
- **AF Live / Replay v28.2**（`src/plugin/z62_af_replay.h`、`src/plugin/z62_af_z8ui.h`、`src/plugin/af28_weights.bin`）：端侧轻量级主体检测模型与 Z8 风格对焦 UI 叠加，支持离线帧回放验证（`Z62AF.FRM`）。
- **SD 动态加载宿主（`Z62M` ABI v1）**（`src/host/`）：开机自动校验魔数、Target、CRC-32 与重定位表后加载 `B:\Z62APP.BIN` 到 DRAM 运行，运行期不写原厂只读代码页与 NOR Flash。
- **全套自动化回归验证**（`tests/`）：包含预拍摄（`10/10`）、连拍侧载（`10/10`）与 AF Live/Replay（`9/9`）Unicorn 真 ROM 回归套件及 QEMU 验收报告。

---

## 快速开始与三层无损回退

1. **下载完整压缩包**：前往 [Releases (v1.0)](https://github.com/xtd1145/Z62-Argus/releases/tag/v1.0) 下载 `Z62-Argus.zip`（含预编译的 `Z6_2_0170_sdhost.bin` v2 与 `Z6_2_0170_sdhost_flashed_v1.bin` v1 宿主固件）。
2. **刷入 SD 宿主固件（仅需一次）**：
   - 将压缩包内 `artifacts/Z6_2_0170_sdhost.bin` 重命名为 `Z6_2_0170.BIN` 拷入存储卡根目录，通过相机 `设定菜单 -> 固件版本 -> 升级` 完成刷入（若机身已刷过 v1 宿主则无需重刷，ABI 完全兼容）。
3. **部署卡上模块**：
   - 将 `artifacts/Z62APP.BIN`（以及可选的 `artifacts/Z62BURST.CFG`、`artifacts/Z62AF.FRM`）拷贝到 SD 卡根目录即可生效。
4. **三层无损回退**：
   - **L1**：删除 `B:\Z62BURST.CFG` 恢复默认安全参数；
   - **L2**：冷启动前拔出 SD 卡或删除 `B:\Z62APP.BIN`，相机 100% 恢复原厂；
   - **L3**：使用尼康官方原厂 `Z6_2_0170.BIN` 覆盖刷机彻底还原出厂固件。

详细刷机步骤、只读 USB 遥测核验方法与独立离线编译命令，请查阅：
- [FLASHING.md](FLASHING.md) — 刷机与 SD 卡侧载安装指南
- [PACKAGING.md](PACKAGING.md) — 独立目录一键编译复现指南
- [README-SPEC.md](README-SPEC.md) — `SIDELOAD_SPEC v1.1` 与 AF v28.2 技术规范
- [AGENTS.md](AGENTS.md) — 侧载优先工程与六条安全不变式
- [CHECKSUMS.txt](CHECKSUMS.txt) — 全部文件 SHA-256 校验表

---

## 目录结构

| 路径 | 说明 |
|---|---|
| `src/` | 全部源码：侧载主入口、SDK 头文件、预拍摄 V3 / 连拍 V4.2 / AF v28.2 插件与宿主加载器 |
| `tools/` | 独立自包含的模块构建、宿主重签、CFG/AF 帧生成与校验、反汇编、符号导出及打包脚本 |
| `tests/` | Unicorn 真 ROM 回归套件、QEMU 验收脚本与实测 JSON 报告 |
| `design/` | 连拍侧载审计与设计文档（`BURST_SIDELOAD.md`） |
| `artifacts/` | 预编译卡上模块（`Z62APP.BIN`）、默认配置（`Z62BURST.CFG`）与测试帧（`Z62AF.FRM`）；两版 49 MB 宿主固件位于 Release 压缩包中 |

---

## 免责声明

本项目为 Nikon Z 6II C 1.70 固件互操作与侧载研究实验包，刷机与使用存在一定风险，请务必备份官方原厂 `Z6_2_0170.bin` 固件，并确保刷机时电池电量 ≥ 50%。

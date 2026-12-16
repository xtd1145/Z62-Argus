"""Build the complete Z 6II C 1.70 side-load source + host firmware pack.

    python work/z6ii_precapture/make_sideload_pack.py
    python work/z6ii_precapture/make_sideload_pack.py --out dist/precapture/Z62_sideload_pack_20261125.zip

Works both in-repo (`work/z6ii_precapture/`) and inside an already extracted pack (`tools/`).
Includes:
  - AGENTS.md & README-SPEC.md (mandatory Sideload-First policy & v1.1 design spec)
  - Full relocatable module + SD-host loader sources (`src/`)
  - Standalone-ready build, CFG, disassembly, symbol, and SD injection tools (`tools/`)
  - Unicorn real-ROM regression suites, host gates, and JSON verification reports (`tests/`)
  - Ready-to-use module `Z62APP.BIN`, `Z62BURST.CFG`, AND both the user-flashed v1
    (`Z6_2_0170_sdhost_flashed_v1.bin`, sha256 fe19de28...) and v2 (`Z6_2_0170_sdhost.bin`,
    sha256 00b5c360...) Z 6II SD-host firmware containers (`artifacts/`).
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import zipfile
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
IN_PACK = (HERE.parent / 'src' / 'z62_precapture_main.c').is_file()
PACK_ROOT = HERE.parent if IN_PACK else None
REPO_ROOT = HERE.parents[1] if not IN_PACK else None

SRC = [
    'z62_precapture_main.c',
    'sdk/z62.h', 'sdk/z62_menu.h', 'sdk/z62_config.h', 'sdk/module.ld',
    'plugin/pre_capture.c',
    'plugin/pre_capture_af_sdk.h', 'plugin/pre_capture_exposure.h',
    'plugin/pre_capture_jpeg_input.h', 'plugin/pre_capture_promote.h',
    'plugin/pre_capture_ring.h', 'plugin/pre_capture_native_queue.h',
    'plugin/pre_capture_stream.h', 'plugin/pre_capture_store.h',
    'plugin/pre_capture_jpeg_menu.h', 'plugin/z62_burst.c',
    'plugin/z62_af_replay.h', 'plugin/z62_af_z8ui.h', 'plugin/af28_model_data.h', 'plugin/af28_weights.bin',
    'host/host.c', 'host/entry.S', 'host/host.ld', 'host/platform.h',
]
TOOLS = [
    'build_z6ii_module.py', 'build_z6ii_host.py', 'sd_inject.py', 'extract_sd_file.py',
    'make_burst_cfg.py', 'make_af_frame.py', 'disasm_mas.py', 'dump_symbols.py',
    'make_sideload_pack.py',
]
TESTS = [
    'test_z62app_unicorn.py', 'test_z62burst_unicorn.py', 'test_z62af_unicorn.py',
    'verify_v3_host.py', 'verify_v4_host.py', 'diag_v3_boot.py',
    'qemu_check_sdhost10.py', 'probe_sdhost_state.py',
    'probe_live_z62.py', 'probe_module_diag.py',
    'capture_menu_zh.py', 'capture_menu_zh2.py', 'capture_menu_zh3.py',
]
REPORTS = [
    'Z62APP_v3_host_result.json',
    'Z62APP_v4_host_result.json',
    'Z6_2_0170_sdhost_sdhost10_result.json',
]

PACKAGING = """# 打包与独立复现指南（PACKAGING）

本包为 Nikon Z 6II C 1.70 侧载补丁包的**完整源码 + 构建/校验工具 + Unicorn 回归 + 强制规范 + 卡上模块与机身侧载宿主固件合集**。
本包支持解压到**任意全新的独立目录**直接编译复现，无需放回原仓库子目录。

---

## 1. 在任意独立解压目录内一键复现

```powershell
# ① 编译可重定位卡上模块 B:\\Z62APP.BIN（自动识别 src/sdk/module.ld，与预置产物逐字节一致）
python tools/build_z6ii_module.py src/z62_precapture_main.c --output artifacts/Z62APP_rebuilt.bin

# ② 编译验证 1,460 B 宿主加载器裸二进制（无需尼康原厂包即可独立验证编译）
python tools/build_z6ii_host.py --compile-only artifacts/sdhost_loader.bin

# ③ 生成或校验 Fail-Closed 连拍侧载配置 B:\\Z62BURST.CFG 与 AF Replay 帧 B:\\Z62AF.FRM
python tools/make_burst_cfg.py --check artifacts/Z62BURST.CFG
python tools/make_af_frame.py verify artifacts/Z62AF.FRM --infer

# ④ 导出模块 ELF 符号表
python tools/dump_symbols.py --rebuild

# ⑤ 若本机有原仓库 ROM（设置 Z62_REPO_ROOT 指向含 eg1850_mas_01700 的仓库根目录），可直接跑真 ROM Unicorn 全量门控与重签宿主：
$env:Z62_REPO_ROOT = "D:\\z6ii_fw_lab"
python tests/test_z62app_unicorn.py        # 预拍摄 T1–T9c (10/10 PASS)
python tests/test_z62burst_unicorn.py      # 连拍侧载 T_B1–T_B10 真 ROM 回归 (10/10 PASS)
python tests/test_z62af_unicorn.py         # AF Replay & 实时注入 AF-T1–AF-T9 回归 (9/9 PASS)
python tools/build_z6ii_host.py --repo-root $env:Z62_REPO_ROOT --legacy-v1-flashed --no-nor --out artifacts/rebuilt_v1.bin
python tools/build_z6ii_host.py --repo-root $env:Z62_REPO_ROOT --no-nor --out artifacts/rebuilt_v2.bin
```

---

## 2. 目录与宿主固件版本说明

| 路径 | 说明 |
|---|---|
| `AGENTS.md` | 工作区所有 Agent 必须遵守的“侧载优先，真机稳定后再做整包”强制规范 |
| `README-SPEC.md` | 侧载补丁包技术规范（`SIDELOAD_SPEC v1.1` + AF Live/Replay v28.2 规范） |
| `FLASHING.md` | **刷机与侧载安装指南**（宿主刷机步骤、SD 卡模块部署、只读遥测核验与三层无损回退） |
| `src/` | 全部源码：`z62_precapture_main.c`、`sdk/`、`plugin/`（预拍摄 V3 + 连拍侧载 V4.2 + AF Live/Replay v28.2）、`host/`（SD 宿主加载器） |
| `tools/` | 独立自包含构建、宿主签名、CFG 生成/校验、AF 帧打包/参考推理、反汇编、符号导出、FAT32 注入、打包脚本 |
| `tests/` | 真 ROM Unicorn 回归套件（`10/10` + `10/10` + `9/9`）、QEMU 整机验收脚本及 JSON 验收证据 |
| `design/BURST_SIDELOAD.md` | 连拍侧载与 `dist/split/` 钩点取证包完整审计与设计说明 |
| `artifacts/Z62APP.BIN` | 交付卡上模块（`323,304 B`，SHA-256 `76fcadb2c6cdcc2ae57030768ef9672df6d032617c24b8639df3e7c72b63970d`） |
| `artifacts/Z62BURST.CFG` | 默认 `enable=0` 的 Fail-Closed 连拍侧载配置模板 |
| `artifacts/Z62AF.FRM` | 确定性 `ZAF1` 合成帧模板（`110,600 B`，CRC-32 `0xfb7dd0c1`，供离线/上机自检） |
| `artifacts/Z6_2_0170_sdhost_flashed_v1.bin` | **你之前已刷入 Z 6II 真机的 v1 侧载宿主固件**（`49,002,888 B`，SHA-256 `fe19de28f2b0ad3e402bc0c0e6a7d483e15a77ce1e199eab5425c8c74f1c5cf0`，直接兼容 `Z62APP.BIN`，无需重刷机身） |
| `artifacts/Z6_2_0170_sdhost.bin` | **v2 侧载宿主固件**（`49,002,888 B`，SHA-256 `00b5c36004da2f551b369cf5e54bcb1e6093163e5c74a1ca8ad5dd5084864a21`，增加 `0x1403C` `__scatterload_zeroinit` 4 B 修复） |

---

## 3. 全量文件完整性校验

`CHECKSUMS.txt` 采用标准 `sha256sum` 格式覆盖包内每一个文件，可一键核验：

```powershell
python -c "import hashlib, pathlib; ok=all(hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()==h for h,p in (l.split('  ',1) for l in pathlib.Path('CHECKSUMS.txt').read_text('utf-8').splitlines() if l.strip())); print('CHECKSUMS OK' if ok else 'MISMATCH'); raise SystemExit(0 if ok else 1)"
```
"""


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def collect_members(with_host_fw: bool = True) -> list[tuple[str, Path]]:
    members: list[tuple[str, Path]] = []
    if IN_PACK and PACK_ROOT is not None:
        members.append(('AGENTS.md', PACK_ROOT / 'AGENTS.md'))
        members.append(('README-SPEC.md', PACK_ROOT / 'README-SPEC.md'))
        members.append(('FLASHING.md', PACK_ROOT / 'FLASHING.md'))
        members.append(('design/BURST_SIDELOAD.md', PACK_ROOT / 'design' / 'BURST_SIDELOAD.md'))
        members.append(('tests/V3_REGRESSION.md', PACK_ROOT / 'tests' / 'V3_REGRESSION.md'))
        for rel in SRC:
            members.append((f'src/{rel}', PACK_ROOT / 'src' / rel))
        for rel in TOOLS:
            members.append((f'tools/{rel}', PACK_ROOT / 'tools' / rel))
        for rel in TESTS:
            members.append((f'tests/{rel}', PACK_ROOT / 'tests' / rel))
        for rep in REPORTS:
            p = PACK_ROOT / 'tests' / 'reports' / rep
            if p.is_file():
                members.append((f'tests/reports/{rep}', p))
        art_files = ['README.md', 'Z62APP.BIN', 'Z62BURST.CFG', 'Z62AF.FRM']
        if with_host_fw:
            art_files += [
                'Z6_2_0170_sdhost_flashed_v1.bin',
                'Z6_2_0170_sdhost.bin',
                'Z6_2_0170_sdhost.manifest.json',
            ]
        for af in art_files:
            members.append((f'artifacts/{af}', PACK_ROOT / 'artifacts' / af))
    else:
        assert REPO_ROOT is not None
        dist_dir = REPO_ROOT / 'dist' / 'precapture'
        members.append(('AGENTS.md', REPO_ROOT / 'AGENTS.md'))
        members.append(('README-SPEC.md', HERE / 'SIDELOAD_SPEC.md'))
        members.append(('FLASHING.md', HERE / 'FLASHING.md'))
        members.append(('design/BURST_SIDELOAD.md', HERE / 'BURST_SIDELOAD.md'))
        members.append(('tests/V3_REGRESSION.md', HERE / 'V3_REGRESSION.md'))
        for rel in SRC:
            members.append((f'src/{rel}', HERE / rel))
        for rel in TOOLS:
            members.append((f'tools/{rel}', HERE / rel))
        for rel in TESTS:
            members.append((f'tests/{rel}', HERE / rel))
        for rep in REPORTS:
            p = dist_dir / rep
            if p.is_file():
                members.append((f'tests/reports/{rep}', p))
        art_files = ['README.md', 'Z62APP.BIN', 'Z62BURST.CFG', 'Z62AF.FRM']
        if with_host_fw:
            art_files += [
                'Z6_2_0170_sdhost_flashed_v1.bin',
                'Z6_2_0170_sdhost.bin',
                'Z6_2_0170_sdhost.manifest.json',
            ]
        for af in art_files:
            members.append((f'artifacts/{af}', dist_dir / af))
    return members


def main() -> int:
    ap = argparse.ArgumentParser()
    stamp = datetime.now().strftime('%Y%m%d')
    default_out = (
        (PACK_ROOT / f'Z62_sideload_pack_{stamp}.zip')
        if IN_PACK and PACK_ROOT is not None
        else (REPO_ROOT / 'dist' / 'precapture' / f'Z62_sideload_pack_{stamp}.zip')
    )
    ap.add_argument('--out', type=Path, default=default_out)
    ap.add_argument('--no-host-fw', action='store_true',
                    help='omit the 49 MB Z6_2_0170_sdhost*.bin containers from artifacts/')
    args = ap.parse_args()

    members = collect_members(with_host_fw=not args.no_host_fw)
    missing = [(n, p) for n, p in members if not p.is_file()]
    if missing:
        for n, p in missing:
            print(f'missing: {n} <- {p}')
        raise SystemExit('cannot pack: missing files')

    lines = [f'{sha256(path)}  {name}' for name, path in members]
    packaging_bytes = PACKAGING.encode('utf-8')
    packaging_sha = hashlib.sha256(packaging_bytes).hexdigest()
    lines.append(f'{packaging_sha}  PACKAGING.md')
    checksums = '\n'.join(lines) + '\n'

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.out, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for name, path in members:
            # Store already-encrypted 49 MB firmware blobs with ZIP_STORED or fast deflate
            comp = zipfile.ZIP_STORED if path.suffix.lower() == '.bin' and path.stat().st_size > (1 << 20) else zipfile.ZIP_DEFLATED
            z.write(path, name, compress_type=comp)
        z.writestr('PACKAGING.md', packaging_bytes, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr('CHECKSUMS.txt', checksums.encode('utf-8'), compress_type=zipfile.ZIP_DEFLATED)

    size = args.out.stat().st_size
    print(f'packed {len(members) + 2} files -> {args.out} ({size:,} B)')
    print(f'zip sha256 {sha256(args.out)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())

# Argus v2.2 独立校验和构建

在完整包根目录运行。测试环境使用 Windows、Python 3.12 和 Zig 0.17.1。Unicorn 2.1.4、Capstone 5.0.7、NumPy 用于额外验证。宿主加载器和卡上模块可以脱离原工程编译。

## 校验与独立构建

```powershell
python -c "import hashlib,pathlib; P=pathlib.Path; rows=[r.split('  ',1) for r in P('CHECKSUMS.txt').read_text('utf8').splitlines()]; bad=[n for h,n in rows if hashlib.sha256(P(n).read_bytes()).hexdigest()!=h]; print('checked',len(rows),'failed',bad); raise SystemExit(bool(bad))"
python tools/build_z6ii_module.py src/z62_precapture_main.c --output artifacts/Z62APP_rebuilt.bin
python tools/build_z6ii_host.py --compile-only artifacts/sdhost_loader.bin
python tools/make_burst_cfg.py --check artifacts/Z62BURST.CFG
python tools/make_af_frame.py verify artifacts/Z62AF.FRM --infer
python tools/dump_symbols.py --rebuild
```

模块应与 artifacts/Z62APP.BIN 完全相同。宿主加载器应为 4,844 字节，摘要见 artifacts/Z6_2_0170_sdhost.manifest.json 中的 loader_sha256。v1 源码位于 legacy_v1/src，单独构建时加 --legacy-v1-flashed。历史版本仅供对照。

## 可选 ROM 测试

本仓库不含原厂 ROM、机身升级文件、私人备份或签名材料。以下两组测试使用不同输入目录。

1. 模块测试使用 Z62_REPO_ROOT 下的 all_modules/Z6_2_0170/eg1850_mas_01700。此次完整主程序的 SHA-256 见 artifacts/Z6_2_0170_sdhost.manifest.json 的 mas_sha256。

~~~powershell
python tests/test_z62app_unicorn.py
python tests/test_z62burst_unicorn.py
python tests/test_z62af_unicorn.py
~~~

2. 宿主测试将 Z62_REPO_ROOT 改为包含本地 decrypt_firmware.py 的目录。Z62_KEY_JSON 指向本地所需的输入文件，Z62_TEST_FIRMWARE_DIR 指向已有的 Z6_2_0170_sdhost.bin 所在目录。加载对照还需要同目录的 Z6_2_0170_sdhost_flashed_v1.bin。请将这些输入保留在仓库外。

~~~powershell
python tests/test_host_v2_unicorn.py
python tests/compare_load.py
~~~

## 源码包

~~~powershell
python tools/make_sideload_pack.py --no-host-fw --out ../Argus-v2.2-source.zip
~~~

打包工具只收录清单中的文件，校验卡上模块、加载器测试记录和校验清单。工具不打包机身固件。发布包的校验值按 LF 换行计算。严格 QEMU 记录沿用对应宿主上一次测试，重新编译的加载器已与其摘要对照。历史 V3、V4 报告只供参考。

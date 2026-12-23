# OpenCore EFI 全自动生成工具

面向 Windows 的黑苹果（Hackintosh）OpenCore EFI 自动化工具：自动扫描本机硬件，按「具体硬件 + 目标 macOS 版本」匹配兼容驱动，生成完整的 `EFI`、`config.plist`、SMBIOS 三码和硬件检测说明；并支持一键制作 macOS 启动 U 盘（自动分区、下载并校验 Apple 恢复镜像、写入 EFI）。

作者：[博音琴行 · 0mac.cn](https://0mac.cn)  
官网教程：<https://0mac.cn/archives/124795>

![主界面](assets/screenshot.png)

## 下载

- **最新版 exe（v1.8.7）**：[release/OpenCore-EFI-Auto-v1.8.7.exe](release/OpenCore-EFI-Auto-v1.8.7.exe)
- **GitHub Releases**：<https://github.com/0MAC1112/OpenCore-EFI-Auto/releases/latest>
- **官网下载页**：<https://0mac.cn/archives/124795>

> 下载后直接双击运行，无需安装 Python 或运行库。只生成 EFI 不需要管理员权限；制作启动 U 盘请右键“以管理员身份运行”。

## 功能特性

- **硬件自动扫描**：CPU、主板、BIOS、核显/独显、有线/无线网卡、声卡、蓝牙、内存、磁盘、电池等。
- **按硬件 + 系统匹配驱动**：读取各仓库 Releases，选择与目标 macOS 版本兼容的 OpenCorePkg、Lilu、VirtualSMC、WhateverGreen、AppleALC、RTL812xLucy、itlwm 等版本，不盲目取最新版；无兼容版本时明确提示。
- **config.plist 自动配置**：Kernel > Add、Quirks、NVRAM boot-args、UEFI Drivers、ACPI、SMBIOS 三码、CPUID 仿冒等，并用官方 `ocvalidate` 校验。
- **新平台支持**：Intel Core Ultra 200S（Arrow Lake，如 265K/285K，Comet Lake CPUID 仿冒 + SSDT-PLUG-ALT）；NVIDIA Turing 及更新显卡（NullMoth macOS 驱动 1401 安装器与启动参数）；Realtek RTL8125 / RTL8126（Mieze/RTL812xLucy）。
- **一键制作 macOS 启动 U 盘**：
  - 自动检测 USB 磁盘，每 6 秒刷新，排除系统盘；
  - 可选择写入 U 盘的系统版本（macOS 26 / 15 / 14 / 13 / 12 / 11 / 10.15 / 10.14 / 10.13），默认跟随目标系统；
  - 向 Apple 恢复服务在线查询并下载 `BaseSystem.dmg` 与 `BaseSystem.chunklist`，校验 RSA 签名、逐块 SHA-256 和总大小；
  - 普通可移动 U 盘采用单 FAT32 分区（EFI、恢复镜像、NVIDIA 安装器、说明文件放同一分区）；SSD 移动硬盘/虚拟盘采用 EFI + MACOS + DATA 三分区；
  - 自动处理盘符冲突（排除断开的网络驱动器）、diskpart 报“设备未就绪”时自动 rescan/online 并改用 Windows 存储管理接口兜底。
- **输出完整说明**：《硬件检测与使用说明.txt》包含本机硬件、目标系统、驱动版本、警告、BIOS 建议、硬件支持的 macOS 版本目录和 NVIDIA 驱动安装说明。

## 系统要求

- Windows 10 / 11 x64
- 制作启动 U 盘：管理员权限 + 至少 4GB（建议 8GB 以上）USB 闪存盘
- 生成 EFI / 下载恢复镜像需要联网

## 使用步骤

1. 下载并运行 `OpenCore-EFI-Auto.exe`。
2. 选择「目标 macOS 版本」和输出目录（默认桌面临时目录）。
3. 只生成 EFI：点击 **🚀 一键扫描并生成 EFI**。
4. 制作启动盘：插入 U 盘，确认 U 盘下拉框已识别，必要时选择「写入 U 盘的系统」，点击 **💾 一键制作启动 U 盘** 并确认。
5. 完成后先阅读输出目录 / U 盘里的《硬件检测与使用说明.txt》，再按说明设置 BIOS 并从 U 盘启动。

详细教程、兼容列表、config.plist 参数与常见问题：<https://0mac.cn/archives/124795>

## 从源码运行 / 构建

源码仅使用 Python 标准库（GUI 使用 tkinter）。

```powershell
# 直接运行源码
python src\oc_efi_auto.py

# 安装打包工具并生成单文件 exe
python -m pip install pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --windowed --name OpenCore-EFI-Auto `
  --hidden-import tkinter --hidden-import tkinter.ttk --hidden-import tkinter.filedialog `
  --hidden-import tkinter.messagebox --hidden-import tkinter.scrolledtext `
  --distpath dist --workpath build --specpath . src\oc_efi_auto.py
```

也可以直接运行 `build.bat`。

### 命令行用法

```powershell
OpenCore-EFI-Auto.exe --cli --output D:\EFI --macos 15
OpenCore-EFI-Auto.exe --cli --make-usb --disk 2 --macos 15 --usb-macos 14 --yes
```

参数：`--cli`、`--output`、`--no-zip`、`--macos`、`--make-usb`、`--disk`、`--yes`、`--usb-macos`。

## 缓存与日志

- 缓存：`%LOCALAPPDATA%\OCEFIAuto\cache`
- 恢复镜像缓存：`%LOCALAPPDATA%\OCEFIAuto\cache\recovery`
- 运行日志：`%LOCALAPPDATA%\OCEFIAuto\last_run.log`

## 目录结构

```text
.
├─ src/oc_efi_auto.py              # 主程序源码
├─ assets/screenshot.png           # 界面截图
├─ release/                        # 预编译 exe（最新版本）
├─ docs/                           # 使用说明与更新记录
├─ .github/workflows/release.yml   # 推送 tag 自动构建并发布 Release
├─ build.bat                       # 本地一键打包脚本
└─ README.md
```

## 自动发布 Release

仓库已配置 GitHub Actions：推送形如 `v1.8.7` 的 tag 时，会自动在 Windows 环境用 PyInstaller 打包 `OpenCore-EFI-Auto.exe` 并创建 GitHub Release，附上 exe 与校验文件。

```bash
git tag v1.8.8
git push origin v1.8.8
```

## 免责声明

本工具仅用于学习与个人研究，请勿用于商业分发或违反 Apple 软件许可协议的用途。制作启动 U 盘会清空所选磁盘，请自行备份数据并核对磁盘型号与容量；因误操作造成的数据丢失由使用者自行承担。

## 相关资源

- [Dortania OpenCore Install Guide](https://dortania.github.io/OpenCore-Install-Guide/)
- [OpenCorePkg](https://github.com/acidanthera/OpenCorePkg)
- [NullMoth NVIDIA macOS 驱动](https://github.com/nullmoth/nvidia-macos-driver)
- [Mieze/RTL812xLucy](https://github.com/Mieze/RTL812xLucy)
- [0mac.cn 黑苹果教程](https://0mac.cn/class/hm)

## License

MIT © 博音琴行 · 0mac.cn
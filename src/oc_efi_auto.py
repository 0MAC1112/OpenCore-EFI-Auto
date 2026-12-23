# -*- coding: utf-8 -*-
"""
OpenCore EFI 全自动生成工具
扫描 Windows 本机硬件 -> 匹配 OpenCore 驱动 -> 下载最新版组件 -> 生成可启动 EFI 文件夹。
作者：博音琴行 · 0mac.cn
网站：https://0mac.cn
"""
import hashlib
import json
import os
import plistlib
import random
import re
import shutil
import string
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

APP_NAME = "OpenCore EFI 全自动生成工具"
APP_VERSION = "1.8.7"
APP_AUTHOR = "博音琴行 · 0mac.cn"
APP_SITE = "https://0mac.cn"
APP_AD = "更多黑苹果 EFI、macOS 镜像、OpenCore 教程与实用软件，请访问 0mac.cn；吉他谱、乐器选购与音乐学习，欢迎关注博音琴行。"
USER_AGENT = "OC-EFI-Auto/1.0 (Windows)"

MIRRORS = [
    "https://gh-proxy.com/",
    "https://ghproxy.net/",
    "",
]

# 目标 macOS 版本选项：key 传给 CLI / 内部解析，label 显示在 GUI
MACOS_CHOICES = [
    ("auto", "自动（按硬件推荐）"),
    ("26", "macOS 26 Tahoe"),
    ("15", "macOS 15 Sequoia"),
    ("14", "macOS 14 Sonoma"),
    ("13", "macOS 13 Ventura"),
    ("12", "macOS 12 Monterey"),
    ("11", "macOS 11 Big Sur"),
    ("10.15", "macOS 10.15 Catalina"),
    ("10.14", "macOS 10.14 Mojave"),
    ("10.13", "macOS 10.13 High Sierra"),
]
MACOS_LABEL_TO_KEY = {label: key for key, label in MACOS_CHOICES}


def parse_macos_version(value):
    """把 15 / 15.5 / 14 / 10.15 / macOS 名称 解析成可比较的浮点数。"""
    if value is None:
        return None
    s = str(value).strip().lower().replace("macos", "").replace("mac os", "").strip()
    if not s or s == "auto":
        return None
    names = {
        "tahoe": 26.0, "sequoia": 15.0, "sonoma": 14.0, "ventura": 13.0,
        "monterey": 12.0, "big sur": 11.0, "bigsur": 11.0,
        "catalina": 10.15, "mojave": 10.14, "high sierra": 10.13, "highsierra": 10.13,
    }
    for k, v in names.items():
        if k in s:
            return v
    m = re.search(r"\d+(?:\.\d+)?", s)
    if not m:
        return None
    v = float(m.group(0))
    return v


def mac_tuple(v):
    """把 10.13 / 10.15 / 15.5 转成 (主版本, 次版本)，避免 10.13 < 10.4 的浮点误判。"""
    if v is None:
        return None
    f = float(v)
    major = int(f)
    frac = f - major
    if major == 10:
        # 10.13 -> (10,13)，而 10.4 -> (10,4)：需区分一位/两位小版本
        f10 = frac * 10
        minor = int(round(f10)) if abs(f10 - round(f10)) < 1e-9 else int(round(frac * 100))
    elif major < 10:
        minor = int(round(frac * 100))
    else:
        minor = int(round(frac * 10))
    return (major, minor)


def macos_label(v):
    if v is None:
        return "未指定"
    t = mac_tuple(v)
    if t >= (26, 0):
        return "macOS 26 Tahoe"
    if t >= (15, 5):
        return "macOS 15.5 Sequoia 或更新版本"
    if t >= (15, 0):
        return "macOS 15 Sequoia"
    if t >= (14, 0):
        return "macOS 14 Sonoma"
    if t >= (13, 0):
        return "macOS 13 Ventura"
    if t >= (12, 0):
        return "macOS 12 Monterey"
    if t >= (11, 0):
        return "macOS 11 Big Sur"
    if t >= (10, 15):
        return "macOS 10.15 Catalina"
    if t >= (10, 14):
        return "macOS 10.14 Mojave"
    if t >= (10, 13):
        return "macOS 10.13 High Sierra"
    return f"macOS {v:g}"


def recommended_macos_version(a):
    """返回按本机硬件推荐的目标 macOS 数值版本。"""
    if a.get("nvidia_nullmoth"):
        return 15.5
    if a.get("cpu_vendor") == "intel":
        g = a.get("cpu_gen")
        if g == 200:
            return 15.0
        if g == 100:
            return 14.0
        if g in (12, 13, 14):
            return 15.0
        if g == 11:
            return 14.0
        if g == 10:
            return 14.0
        if g in (8, 9):
            return 13.0
        if g in (6, 7):
            return 12.0
        if g is not None and g <= 5:
            return 10.13
        return 14.0
    if a.get("cpu_vendor") == "amd":
        return 14.0
    return 14.0


def resolve_target_macos(a, override=None):
    """根据手动选择或硬件推荐值，确定本次生成使用的目标 macOS 版本。"""
    auto_v = recommended_macos_version(a)
    if override is None or str(override).strip().lower() in ("", "auto", "自动"):
        return auto_v, "自动推荐"
    v = parse_macos_version(override)
    if v is None:
        raise RuntimeError("无法识别目标 macOS 版本：" + str(override))
    return v, "手动选择"


def apply_target_compatibility(a, target, log=lambda s: None):
    """按目标 macOS 版本裁剪不适用的驱动与配置，并给出警告。"""
    a["target_macos"] = target
    target_t = mac_tuple(target)
    warnings = a.setdefault("warnings", [])
    if a.get("nvidia_nullmoth") and target_t < (15, 5):
        msg = (f"所选目标为 {macos_label(target)}，但 NVIDIA NullMoth 驱动要求 macOS 15.5 Sequoia+ / macOS 26 Tahoe；"
               "本次不添加 AMFIPass 与 NullMoth 启动参数，也不下载 1401 安装器。请改选 macOS 15.5 或更新版本。")
        warnings.append(msg)
        a["nvidia_nullmoth"] = False
        a["kext_requests"] = [r for r in a.get("kext_requests", []) if r[0] != "AMFIPass"]
        a["notes"] = [n for n in a.get("notes", []) if not n.startswith("检测到 NVIDIA 显卡")]
        if not a.get("intel_igpu_supported") and not a.get("has_supported_amd"):
            a["gpu_accel"] = False
            warnings.append("目标系统下没有可用的 NVIDIA 驱动加速，安装后可能无法进入图形桌面。")
    # RTL812xLucy 仅适用于 macOS 10.15 Catalina 及以上
    if target_t < (10, 15):
        kept = []
        removed = False
        for r in a.get("kext_requests", []):
            if r[0] == "Mieze/RTL812xLucy":
                removed = True
                continue
            kept.append(r)
        if removed:
            a["kext_requests"] = kept
            if a.get("ethernet_kext") == "RTL812xLucy.kext":
                a["ethernet_kext"] = None
            a["notes"] = [n for n in a.get("notes", []) if not n.startswith("检测到 Realtek RTL8125 / RTL8126")]
            warnings.append(f"所选目标为 {macos_label(target)}，低于 RTL812xLucy 的最低要求 macOS 10.15 Catalina；已不添加该有线网卡驱动。")
    # 基础 CPU 支持范围提醒
    if a.get("cpu_vendor") == "intel":
        g = a.get("cpu_gen")
        min_map = {200: 15.1, 100: 14.0, 12: 12.0, 13: 12.0, 14: 12.0, 11: 10.15, 10: 10.15, 8: 10.14, 9: 10.14, 6: 10.12, 7: 10.12}
        if g in min_map and target_t < mac_tuple(min_map[g]):
            warnings.append(f"所选 {macos_label(target)} 低于该 CPU 平台参考最低版本 {macos_label(min_map[g])}，可能无法启动或缺少驱动。")
        max_map = {6: 13.0, 7: 13.0, 8: 15.0, 9: 15.0, 10: 15.0, 11: 15.0}
        if g in max_map and target_t > mac_tuple(max_map[g]):
            warnings.append(f"所选 {macos_label(target)} 高于该 CPU 平台常见参考上限 {macos_label(max_map[g])}，需视主板、补丁与实测情况而定。")
    elif a.get("cpu_vendor") == "amd" and target_t < (11, 0):
        warnings.append(f"所选 {macos_label(target)} 低于 AMD Ryzen 常见参考下限 macOS 11 Big Sur，可能需要旧版内核补丁。")


def apply_target_compatibility_log(a, target, log=lambda s: None):
    apply_target_compatibility(a, target, log)
    return a


def app_data_dir():
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    d = Path(base) / "OCEFIAuto"
    d.mkdir(parents=True, exist_ok=True)
    return d


CACHE_DIR = app_data_dir() / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------------------
# 硬件扫描
# ---------------------------------------------------------------------------
PS_SCAN = r'''
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8
$ErrorActionPreference='SilentlyContinue'
$cs = Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer,Model,TotalPhysicalMemory
$cpu = @(Get-CimInstance Win32_Processor | Select-Object Name,Manufacturer,NumberOfCores,NumberOfLogicalProcessors)
$gpus = @(Get-CimInstance Win32_VideoController | Select-Object Name,PNPDeviceID,AdapterRAM,DriverVersion)
$net = @(Get-CimInstance Win32_NetworkAdapter -Filter "PhysicalAdapter=True" | Select-Object Name,PNPDeviceID,MACAddress)
$pci = @(Get-CimInstance Win32_PnPEntity | Where-Object {$_.PNPDeviceID -match '^(PCI|USB)\\VEN_'} | Select-Object Name,PNPDeviceID,Class,Manufacturer,Service)
$audio = @(Get-CimInstance Win32_SoundDevice | Select-Object Name,PNPDeviceID)
$disks = @(Get-CimInstance Win32_DiskDrive | Select-Object Model,InterfaceType,MediaType,Size)
$battery = @(Get-CimInstance Win32_Battery | Select-Object Name,Status)
$base = Get-CimInstance Win32_BaseBoard | Select-Object Manufacturer,Product,Version
$bios = Get-CimInstance Win32_BIOS | Select-Object SMBIOSBIOSVersion,ReleaseDate
$mem = @(Get-CimInstance Win32_PhysicalMemory | Select-Object Capacity,Speed,Manufacturer)
[pscustomobject]@{computer=$cs;cpu=$cpu;gpus=$gpus;net=$net;pci=$pci;audio=$audio;disks=$disks;battery=$battery;baseboard=$base;bios=$bios;memory=$mem} | ConvertTo-Json -Depth 6 -Compress
'''


def _list(x):
    if x is None:
        return []
    if isinstance(x, list):
        return x
    return [x]


def scan_hardware(log=lambda s: None):
    log("正在调用 Windows WMI 扫描本机硬件...")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", PS_SCAN],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=120, creationflags=flags,
    )
    out = (proc.stdout or "").strip()
    if not out:
        raise RuntimeError("硬件扫描失败：" + (proc.stderr or "PowerShell 无输出"))
    # PowerShell 有时会在 JSON 前输出空行/警告，取第一个 { 到最后一个 }
    start = out.find("{")
    end = out.rfind("}")
    if start < 0 or end < 0:
        raise RuntimeError("硬件扫描返回内容无法解析：" + out[:300])
    hw = json.loads(out[start:end + 1])
    for k in ("cpu", "gpus", "net", "pci", "audio", "disks", "battery", "memory"):
        hw[k] = _list(hw.get(k))
    hw["computer"] = hw.get("computer") or {}
    hw["baseboard"] = hw.get("baseboard") or {}
    hw["bios"] = hw.get("bios") or {}
    return hw


# ---------------------------------------------------------------------------
# 硬件分析
# ---------------------------------------------------------------------------
def parse_intel_gen(cpu_name):
    n = cpu_name.lower()
    m = re.search(r"core\(tm\)?\s*i[3579][- ]?(\d{4,5})", n)
    if m:
        digits = m.group(1)
        if len(digits) == 5:
            g = int(digits[:2])
            if 10 <= g <= 19:
                return g
        if len(digits) == 4:
            if digits.startswith("10"):
                return 10
            if digits.startswith("11"):
                return 11
            if digits.startswith("12"):
                return 12
            if digits.startswith("13"):
                return 13
            if digits.startswith("14"):
                return 14
            return int(digits[0])
    m = re.search(r"core\(tm\)?\s*ultra\s*[579]\s*(\d{3})", n)
    if m:
        series = int(m.group(1)[0])
        # 100 = 第一代 Core Ultra（Meteor Lake 等）；200 = Core Ultra 200S（Arrow Lake，如 265K/285K）
        return 200 if series >= 2 else 100
    if "pentium" in n or "celeron" in n or "xeon" in n:
        return None
    return None


def analyze_hardware(hw):
    comp = hw["computer"]
    cpu = hw["cpu"][0] if hw["cpu"] else {}
    cpu_name = (cpu.get("Name") or "").strip()
    cpu_mfr = (cpu.get("Manufacturer") or "").lower()
    is_intel = "intel" in cpu_mfr or "genuineintel" in cpu_mfr
    is_amd = "amd" in cpu_mfr or "authenticamd" in cpu_mfr
    gen = parse_intel_gen(cpu_name) if is_intel else None

    pci = hw["pci"]
    all_names = []
    for item in hw["gpus"] + hw["net"] + hw["audio"] + pci:
        if item.get("Name"):
            all_names.append(item["Name"])
    joined = " | ".join(all_names).lower()

    # 显卡
    gpus = []
    for g in hw["gpus"]:
        name = (g.get("Name") or "").strip()
        pnp = (g.get("PNPDeviceID") or "").upper()
        if not name or pnp.startswith("ROOT\\") or "oray" in name.lower() or "virtual" in name.lower():
            continue
        vendor = "unknown"
        if "VEN_10DE" in pnp:
            vendor = "nvidia"
        elif "VEN_1002" in pnp:
            vendor = "amd"
        elif "VEN_8086" in pnp:
            vendor = "intel"
        gpus.append({"name": name, "vendor": vendor, "pnp": pnp})

    gpu_accel = False
    warnings = []
    notes = []
    has_nvidia = False
    nvidia_nullmoth = False
    has_supported_amd = False
    amd_580_2048 = False
    intel_igpu_supported = False
    intel_igpu_model = ""
    for g in gpus:
        n = g["name"].lower()
        if g["vendor"] == "nvidia":
            has_nvidia = True
            # NullMoth 驱动支持 Turing 及更新：GTX 16 / RTX 20 / 30 / 40 / 50 / TITAN RTX / Quadro RTX / T 系列
            if re.search(r"gtx\s*16\d\d|rtx\s*(20|30|40|50)\d\d|rtx\s*a\d{4}|titan\s*rtx|quadro\s*rtx|rtx\s*\d{4}|geforce\s*rtx|\brtx\s*t\d{4}", n):
                nvidia_nullmoth = True
                gpu_accel = True
                notes.append(f"检测到 NVIDIA 显卡 {g['name']}：支持 NullMoth macOS 驱动（macOS 15.5+ Sequoia / 26 Tahoe，x86_64，Turing 及更新架构）。已自动加入 AMFIPass.kext 与 NullMoth 所需启动参数；驱动需在 macOS 安装完成后通过 1401 应用安装。")
            else:
                warnings.append(f"检测到 NVIDIA 显卡：{g['name']}。NullMoth 驱动仅支持 Turing 及更新架构（GTX 16 / RTX 20 及以上），较老的 NVIDIA 显卡仍不支持。")
        elif g["vendor"] == "amd":
            if re.search(r"rx\s*(6600|6650|6700|6750|6800|6900|6950|5700|5600|5500|580|590|570|480|470)|radeon\s+vii|pro\s+(5300|5500|5700|w[0-9])|wx\s*[0-9]", n):
                has_supported_amd = True
                gpu_accel = True
                if "580" in n and "2048" in n:
                    amd_580_2048 = True
                    warnings.append("检测到 RX 580 2048SP：该版本需要先刷写为 2304SP 的 BIOS 才能正常驱动，请自行确认显卡版本。")
            else:
                notes.append(f"检测到 AMD 显卡 {g['name']}，驱动支持情况需按具体型号确认。")
        elif g["vendor"] == "intel":
            if re.search(r"uhd\s*graphics\s*(630|620|530|617)|hd\s*graphics\s*(630|620|530|460)|iris\s*(plus|pro)", n):
                intel_igpu_supported = True
                intel_igpu_model = g["name"]
                gpu_accel = True
            elif "intel" in n and "graphics" in n:
                notes.append(f"检测到 Intel 核显 {g['name']}，该型号可能不受 macOS 原生支持（尤其 11 代及更新的 Xe/Arc 核显）。")
    if not gpu_accel:
        warnings.append("未检测到明确受 macOS 支持的显卡，安装后可能没有图形加速（会非常卡或无法进入桌面）。")

    # 笔记本判断
    battery = hw["battery"]
    model_text = f"{comp.get('Manufacturer','')} {comp.get('Model','')} {hw['baseboard'].get('Product','')}".lower()
    is_laptop = bool(battery) or any(k in model_text for k in ("laptop", "notebook", "thinkpad", "ideapad", "xps", "matebook", "macbook", "portable"))

    # 网络 / 无线 / 蓝牙
    net_names = " | ".join((x.get("Name") or "") for x in hw["net"] + hw["pci"]).lower()
    kext_requests = []  # list of (repo, asset_regex, set(wanted_bundles))

    def add_req(repo, asset_re, wanted):
        for r, a, w in kext_requests:
            if r == repo:
                w.update(wanted)
                return
        kext_requests.append((repo, asset_re, set(wanted)))

    ethernet_kext = None
    if re.search(r"rtl8126|rtl8125|realtek.*(?<!2\.)5\s*gb|5gbe|realtek.*2\.5\s*gb|2\.5gbe", net_names):
        add_req("Mieze/RTL812xLucy", r"(?i).*\.zip$", {"RTL812xLucy.kext"})
        ethernet_kext = ethernet_kext or "RTL812xLucy.kext"
        notes.append("检测到 Realtek RTL8125 / RTL8126 2.5G/5G 有线网卡：已加入 Mieze/RTL812xLucy 驱动并配置 config.plist（Kernel>Add 启用、MinKernel=19.0.0 即 macOS 10.15+、Kernel>Quirks>DisableIoMapper=True 关闭 AppleVTD）。")
    if re.search(r"rtl8111|rtl8168|rtl8169", net_names) or (
        re.search(r"realtek.*gbe", net_names) and not re.search(r"2\.5g|5g|8125|8126", net_names)
    ):
        add_req("Mieze/RTL8111_driver_for_OS_X", r"(?i).*\.zip$", {"RealtekRTL8111.kext"})
        ethernet_kext = ethernet_kext or "RealtekRTL8111.kext"
    if re.search(r"i219|i217|i218|i211|i210|intel.*ethernet connection", net_names):
        if re.search(r"i225|i226", net_names):
            warnings.append("检测到 Intel I225/I226 2.5G 网卡：较新 macOS 可能需要额外 device-id 补丁或使用 AppleIntelI210Ethernet，不一定开箱即用。")
        else:
            add_req("acidanthera/IntelMausi", r"(?i)IntelMausi-.*-RELEASE\.zip$", {"IntelMausi.kext"})
            ethernet_kext = ethernet_kext or "IntelMausi.kext"
    if not ethernet_kext:
        notes.append("未检测到明确匹配的常见有线网卡驱动；如使用 USB 网卡请确认 macOS 兼容性。")

    wifi_kext = None
    if re.search(r"ax200|ax201|ax210|ax211|ax411|wireless-ac\s*9\d\d\d|intel.*wi-?fi.*6|killer.*wi-?fi", net_names):
        add_req("OpenIntelWireless/itlwm", r"(?i)itlwm_v.*_stable\.kext\.zip$", {"itlwm.kext"})
        wifi_kext = "itlwm.kext"
        notes.append("Intel Wi-Fi 已加入 itlwm.kext；使用前请在 macOS 安装 HeliPort 客户端（https://github.com/OpenIntelWireless/HeliPort/releases）。")
    elif re.search(r"bcm94360|bcm94352|bcm94350|broadcom.*(wireless|802\.11)", net_names):
        add_req("acidanthera/AirportBrcmFixup", r"(?i)AirportBrcmFixup-.*-RELEASE\.zip$", {"AirportBrcmFixup.kext"})
        wifi_kext = "AirportBrcmFixup.kext"
    elif re.search(r"mediatek|mt7921|mt7922|realtek.*wireless|rtl8852|rtl8822", net_names):
        warnings.append("检测到目前 macOS 支持较差的无线网卡（MediaTek/Realtek），Wi-Fi 可能不可用，建议换博通免驱网卡或使用有线网络。")

    # 蓝牙
    if re.search(r"intel.*bluetooth|wireless.*bluetooth", net_names):
        add_req("OpenIntelWireless/IntelBluetoothFirmware", r"(?i)IntelBluetooth.*\.zip$", {"IntelBluetoothFirmware.kext", "IntelBTPatcher.kext"})
        add_req("acidanthera/BrcmPatchRAM", r"(?i)BrcmPatchRAM-.*-RELEASE\.zip$", {"BlueToolFixup.kext"})
    elif re.search(r"broadcom.*bluetooth|bcm.*bluetooth", net_names):
        add_req("acidanthera/BrcmPatchRAM", r"(?i)BrcmPatchRAM-.*-RELEASE\.zip$", {"BrcmPatchRAM3.kext", "BrcmPatchRAM2.kext", "BrcmFirmwareData.kext", "BlueToolFixup.kext"})

    # 声卡
    audio_names = " | ".join((x.get("Name") or "") for x in hw["audio"] + hw["pci"]).lower()
    if re.search(r"realtek|high definition audio|intel.*audio|amd.*audio|conexant|analog devices", audio_names) or not audio_names:
        add_req("acidanthera/AppleALC", r"(?i)AppleALC-.*-RELEASE\.zip$", {"AppleALC.kext"})
        notes.append("AppleALC 已加入，但声卡 layout-id 需要根据具体声卡型号微调（可尝试 alcid=1/3/5/7/11/12）。")

    # 基础驱动
    add_req("acidanthera/Lilu", r"(?i)Lilu-.*-RELEASE\.zip$", {"Lilu.kext"})
    add_req("acidanthera/VirtualSMC", r"(?i)VirtualSMC-.*-RELEASE\.zip$", {"VirtualSMC.kext", "SMCProcessor.kext", "SMCSuperIO.kext", "SMCBatteryManager.kext"})
    add_req("acidanthera/WhateverGreen", r"(?i)WhateverGreen-.*-RELEASE\.zip$", {"WhateverGreen.kext"})
    if nvidia_nullmoth:
        # AMFIPass 由 Dortania OCLP 仓库提供，用于配合 NullMoth 驱动的 AMFI 设置
        add_req("AMFIPass", "", {"AMFIPass.kext"})

    if is_laptop:
        add_req("acidanthera/VoodooPS2", r"(?i)VoodooPS2Controller-.*-RELEASE\.zip$", {"VoodooPS2Controller.kext"})
        add_req("VoodooI2C/VoodooI2C", r"(?i)VoodooI2C-.*-RELEASE\.zip$", {"VoodooI2C.kext", "VoodooI2CHID.kext"})
        add_req("1Revenger1/ECEnabler", r"(?i)ECEnabler-.*-RELEASE\.zip$", {"ECEnabler.kext"})
        notes.append("检测到笔记本：已加入 VoodooPS2Controller、VoodooI2C、VoodooI2CHID、ECEnabler，并启用电池管理。")

    # 平台支持评估
    if is_intel:
        if gen == 200:
            notes.append("检测到 Intel Core Ultra 200 系列（Arrow Lake，如 265K/285K）：可按 Rocket Hackintosh 社区方案运行 macOS Sequoia 15.1+，已自动配置 Comet Lake CPUID 仿冒、ProvideCurrentCpuInfo 与 SSDT-PLUG-ALT.aml；仍建议按具体 Z890/B860 主板实测微调 BIOS。")
        elif gen == 100:
            warnings.append("检测到第一代 Intel Core Ultra（Meteor Lake 等）：目前缺少稳定黑苹果案例，自动 EFI 仅作为基础模板，需自行验证。")
        elif gen in (12, 13, 14):
            notes.append(f"检测到 Intel 第 {gen} 代平台：已自动启用 CPUID 仿冒（Comet Lake）与 iMacPro1,1 类 SMBIOS。")
        elif gen is None:
            notes.append("未能识别 Intel CPU 具体代数，将使用通用配置，请手动核对平台。")
        elif gen >= 11:
            notes.append(f"检测到 Intel 第 {gen} 代平台：核显通常不受支持，建议搭配免驱 AMD 独显或使用 NullMoth 驱动的 NVIDIA 显卡。")
    elif is_amd:
        warnings.append("检测到 AMD 平台：OpenCore 需要额外 AMD Vanilla 内核补丁，本工具生成基础 EFI 结构，但不会自动补全全部 AMD 内核补丁，需按 Dortania AMD 指南处理。")
    else:
        warnings.append("未能识别 CPU 厂商，生成的 EFI 为通用模板。")

    # SSDT 选择
    ssdts = ["SSDT-EC-USBX.aml"]
    if is_intel:
        # Alder Lake 及更新的 Core Ultra 平台 CPU 对象可能是 Device，使用 SSDT-PLUG-ALT
        if gen is not None and gen >= 100:
            ssdts.append("SSDT-PLUG-ALT.aml")
        else:
            ssdts.append("SSDT-PLUG.aml")
    if is_laptop:
        ssdts.extend(["SSDT-PNLF.aml", "SSDT-ALS0.aml"])

    # SMBIOS
    if is_laptop:
        if gen == 10:
            smbios = "MacBookPro16,2"
        elif gen in (8, 9):
            smbios = "MacBookPro15,2"
        elif gen in (6, 7):
            smbios = "MacBookPro14,1"
        else:
            smbios = "MacBookPro16,2"
    else:
        if is_amd:
            smbios = "iMacPro1,1"
        elif nvidia_nullmoth:
            smbios = "iMacPro1,1"
        elif is_intel and gen == 10:
            smbios = "iMac20,1"
        elif is_intel and gen in (8, 9):
            smbios = "iMac19,1" if intel_igpu_supported and not has_supported_amd else "iMacPro1,1"
        elif is_intel and gen in (6, 7):
            smbios = "iMac18,3"
        elif is_intel and gen is not None and gen <= 5:
            smbios = "iMac17,1"
        else:
            smbios = "iMacPro1,1"

    return {
        "cpu_name": cpu_name,
        "cpu_vendor": "intel" if is_intel else ("amd" if is_amd else "unknown"),
        "cpu_gen": gen,
        "is_laptop": is_laptop,
        "gpus": gpus,
        "gpu_accel": gpu_accel,
        "has_nvidia": has_nvidia,
        "nvidia_nullmoth": nvidia_nullmoth,
        "has_supported_amd": has_supported_amd,
        "intel_igpu_supported": intel_igpu_supported,
        "intel_igpu_model": intel_igpu_model,
        "kext_requests": kext_requests,
        "ethernet_kext": ethernet_kext,
        "wifi_kext": wifi_kext,
        "ssdts": ssdts,
        "smbios": smbios,
        "warnings": warnings,
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# 下载
# ---------------------------------------------------------------------------
def _open(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return urllib.request.urlopen(req, timeout=timeout)


def get_json(url, cache_name=None):
    if cache_name:
        cp = CACHE_DIR / cache_name
        if cp.exists() and time.time() - cp.stat().st_mtime < 3600:
            try:
                return json.loads(cp.read_text(encoding="utf-8"))
            except Exception:
                pass
    last = None
    for attempt in range(3):
        try:
            with _open(url, timeout=25) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            if cache_name:
                cp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return data
        except Exception as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"访问 GitHub API 失败：{e}") from last


def _tag_version(tag):
    nums = [int(x) for x in re.findall(r"\d+", str(tag or ""))]
    return tuple((nums + [0, 0, 0])[:3])


# 各仓库已知的最低目标系统（按官方 README / Release Notes）
REPO_MIN_MACOS = {
    "acidanthera/OpenCorePkg": 10.4,
    "acidanthera/Lilu": 10.4,
    "acidanthera/VirtualSMC": 10.4,
    "acidanthera/WhateverGreen": 10.8,
    "acidanthera/AppleALC": 10.8,
    "acidanthera/AirportBrcmFixup": 10.8,
    "acidanthera/BrcmPatchRAM": 10.5,
    "acidanthera/IntelMausi": 10.9,
    "acidanthera/VoodooPS2": 10.6,
    "VoodooI2C/VoodooI2C": 10.11,
    "1Revenger1/ECEnabler": 10.7,
    "OpenIntelWireless/IntelBluetoothFirmware": 10.13,
    "OpenIntelWireless/itlwm": 10.12,
    "Mieze/RTL812xLucy": 10.15,
    "Mieze/RTL8111_driver_for_OS_X": 10.12,
    "nullmoth/nvidia-macos-driver": 15.5,
    "dortania/OpenCore-Legacy-Patcher": 10.8,
}


def release_supports(repo, tag, target_macos):
    """判断某个 Release 是否与目标 macOS 版本兼容（按版本号与已知规则筛选）。"""
    if target_macos is None:
        return True
    t = mac_tuple(target_macos)
    v = _tag_version(tag)
    if repo == "Mieze/RTL8111_driver_for_OS_X":
        # 2.4.x：10.12+；2.5.0：明确支持 10.13 High Sierra+；3.0.0：Tahoe 及现代系统
        if t < (10, 13):
            return v <= (2, 4, 2)
        if t < (10, 14):
            return v <= (2, 5, 0)
        return True
    if repo == "OpenIntelWireless/itlwm":
        # 1.1.x 明确支持 10.12+；2.x 面向 10.13+ 的新系统
        if t <= (10, 12):
            return v <= (1, 1, 0)
        return True
    if repo == "Mieze/RTL812xLucy":
        # RTL812xLucy 从 Catalina 起提供支持；RTL8126A 还要求 >= 1.0.300
        return t >= (10, 15)
    if repo == "nullmoth/nvidia-macos-driver":
        # 1401 安装器只支持 15.5+ / 26 Tahoe；旧系统没有对应自动安装器
        return t >= (15, 5)
    return t >= mac_tuple(REPO_MIN_MACOS.get(repo, 10.8))


def resolve_asset(repo, asset_re, target_macos=None):
    """从 GitHub Releases 中选择与目标 macOS 兼容的最新版本，而非一律取 latest。"""
    releases = get_json(
        f"https://api.github.com/repos/{repo}/releases?per_page=100",
        cache_name=repo.replace("/", "_") + "_releases.json",
    )
    if isinstance(releases, dict):
        releases = [releases]
    rx = re.compile(asset_re)
    skipped = []
    for rel in releases or []:
        if rel.get("draft") or rel.get("prerelease"):
            continue
        tag = rel.get("tag_name") or ""
        assets = [x for x in (rel.get("assets") or []) if rx.match(x.get("name", ""))]
        if not assets:
            continue
        if not release_supports(repo, tag, target_macos):
            skipped.append(tag)
            continue
        # 优先非 debug 资产
        pick = next((x for x in assets if "debug" not in x.get("name", "").lower()), assets[0])
        # 该版本匹配资产；如前面跳过了更新的版本，属于按目标系统主动回退
        return pick["name"], pick["browser_download_url"], tag
    if skipped:
        raise RuntimeError(f"{repo} 最新版 {skipped[0]} 不兼容 {macos_label(target_macos)}，且没有找到兼容的旧版本")
    raise RuntimeError(f"{repo} 没有找到匹配的发布包（{asset_re}）")


def download_file(url, dest, log, label, expect_zip=True):
    dest = Path(dest)
    min_size = 1000 if expect_zip else 100000
    if dest.exists() and dest.stat().st_size > min_size and (not expect_zip or zipfile.is_zipfile(dest)):
        log(f"使用缓存：{dest.name}")
        return dest
    tmp = dest.with_suffix(dest.suffix + ".part")
    last = None
    for prefix in MIRRORS:
        cand = (prefix + url) if prefix else url
        try:
            log(f"下载 {label} ...")
            with _open(cand, timeout=60) as r:
                total = int(r.headers.get("Content-Length") or 0)
                done = 0
                last_t = time.time()
                with open(tmp, "wb") as f:
                    while True:
                        chunk = r.read(64 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if time.time() - last_t > 5:
                            last_t = time.time()
                            if total:
                                log(f"  {label}: {done * 100 // total}% ({done // 1024}KB/{total // 1024}KB)")
                            else:
                                log(f"  {label}: {done // 1024}KB")
            if tmp.exists() and tmp.stat().st_size > min_size and (not expect_zip or zipfile.is_zipfile(tmp)):
                if dest.exists():
                    dest.unlink()
                tmp.replace(dest)
                log(f"下载完成：{dest.name}（{dest.stat().st_size // 1024}KB）")
                return dest
            raise RuntimeError("下载内容不是有效的 ZIP" if expect_zip else "下载内容无效或文件过小")
        except Exception as e:
            last = e
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
            log(f"  镜像失败：{e}")
            continue
    raise RuntimeError(f"下载 {label} 失败：{last}")


# ---------------------------------------------------------------------------
# ZIP / Kext 处理
# ---------------------------------------------------------------------------
def extract_kexts(zpath, wanted, dest):
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    got = set()
    with zipfile.ZipFile(zpath) as z:
        names = z.namelist()
        kext_dirs = set()
        for n in names:
            parts = n.split("/")
            for i, p in enumerate(parts):
                if p.lower().endswith(".kext"):
                    kext_dirs.add("/".join(parts[:i + 1]))
                    break
        for kd in sorted(kext_dirs, key=len):
            base = kd.split("/")[-1]
            if base not in wanted:
                continue
            # 避免嵌套插件被当作独立顶层 kext 覆盖：只提取匹配目录
            for n in names:
                if n == kd or n == kd + "/":
                    continue
                if n.startswith(kd + "/"):
                    rel = n[len(kd) + 1:]
                    if not rel or n.endswith("/"):
                        continue
                    target = dest / base / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(n) as src, open(target, "wb") as out:
                        shutil.copyfileobj(src, out)
            got.add(base)
    return got


def kext_entry(kext_dir, min_kernel="", max_kernel="", comment="Auto by 0mac.cn"):
    kext_dir = Path(kext_dir)
    info = kext_dir / "Contents" / "Info.plist"
    exe = ""
    if info.exists():
        try:
            with open(info, "rb") as f:
                pl = plistlib.load(f)
            exe = pl.get("CFBundleExecutable", "") or ""
        except Exception:
            exe = ""
    exec_path = f"Contents/MacOS/{exe}" if exe and (kext_dir / "Contents" / "MacOS" / exe).exists() else ""
    return {
        "Arch": "Any",
        "BundlePath": kext_dir.name,
        "Comment": comment,
        "Enabled": True,
        "ExecutablePath": exec_path,
        "MaxKernel": max_kernel,
        "MinKernel": min_kernel,
        "PlistPath": "Contents/Info.plist",
    }


def generate_smbios(macserial_exe, model):
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        r = subprocess.run([str(macserial_exe), "-m", model, "-n", "1"],
                           capture_output=True, text=True, timeout=15, creationflags=flags)
        out = (r.stdout or "") + "\n" + (r.stderr or "")
        m = re.search(r"([A-Z0-9]{10,14})\s*\|\s*([A-Z0-9]{10,20})", out)
        if m:
            return m.group(1), m.group(2)
    except Exception:
        pass
    serial = "C02" + "".join(random.choices(string.ascii_uppercase + string.digits, k=9))
    mlb = "".join(random.choices(string.ascii_uppercase + string.digits, k=17))
    return serial, mlb


# ---------------------------------------------------------------------------
# 生成 EFI
# ---------------------------------------------------------------------------
def build_efi(out_dir, make_zip=True, log=lambda s: None, progress=lambda n: None, target_macos=None):
    log(f"{APP_NAME} v{APP_VERSION} | 作者：{APP_AUTHOR} | {APP_SITE}")
    # 1. 扫描
    progress(3)
    hw = scan_hardware(log)
    progress(10)
    a = analyze_hardware(hw)
    target, target_source = resolve_target_macos(a, target_macos)
    a["target_source"] = target_source
    apply_target_compatibility(a, target, log)
    a["kext_versions"] = {}

    comp = hw["computer"]
    base = hw["baseboard"]
    cpu = hw["cpu"][0] if hw["cpu"] else {}
    log("=" * 56)
    log(f"整机：{comp.get('Manufacturer','')} {comp.get('Model','')}")
    log(f"主板：{base.get('Manufacturer','')} {base.get('Product','')}")
    log(f"CPU：{a['cpu_name']}（{a['cpu_vendor']}，代数：{a['cpu_gen']}）")
    log(f"形态：{'笔记本' if a['is_laptop'] else '台式机 / 迷你主机'}")
    for g in a["gpus"]:
        log(f"显卡：{g['name']}（{g['vendor']}）")
    log(f"目标 macOS：{macos_label(target)}（{target_source}）")
    for w in a["warnings"]:
        log("⚠ 警告：" + w)
    for n in a["notes"]:
        log("提示：" + n)

    # 输出目录
    out_dir = Path(out_dir)
    if out_dir.exists() and any(out_dir.iterdir()):
        out_dir = out_dir.parent / (out_dir.name + "-" + datetime.now().strftime("%H%M%S"))
    out_dir.mkdir(parents=True, exist_ok=True)
    efi_dir = out_dir / "EFI"
    oc_dir = efi_dir / "OC"
    for d in [efi_dir / "BOOT", oc_dir / "ACPI", oc_dir / "Drivers", oc_dir / "Kexts", oc_dir / "Resources"]:
        d.mkdir(parents=True, exist_ok=True)
    work = out_dir / "_work"
    work.mkdir(exist_ok=True)

    # 2. OpenCorePkg
    progress(15)
    log("获取兼容目标 macOS 的 OpenCorePkg 版本...")
    _, oc_url, oc_tag = resolve_asset("acidanthera/OpenCorePkg", r"(?i)^OpenCore-.*-RELEASE\.zip$", target_macos=a["target_macos"])
    a["opencore_version"] = oc_tag
    log(f"  选择 OpenCorePkg {oc_tag}（适配 {macos_label(a['target_macos'])}）")
    oc_zip = download_file(oc_url, CACHE_DIR / oc_url.split("/")[-1], log, "OpenCorePkg")
    log("解压 OpenCore 基础文件...")
    macserial = work / "macserial.exe"
    ocval = work / "ocvalidate.exe"
    with zipfile.ZipFile(oc_zip) as z:
        for n in z.namelist():
            if n.startswith("X64/EFI/") and not n.endswith("/"):
                rel = n[len("X64/EFI/"):]
                if rel.startswith("OC/Resources/") and rel.count("/") > 2:
                    pass  # 保留资源
                target = efi_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(n) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
        sample_bytes = z.read("Docs/Sample.plist")
        acpi_dir = oc_dir / "ACPI"
        for s in a["ssdts"]:
            name = "Docs/AcpiSamples/Binaries/" + s
            if name in z.namelist():
                (acpi_dir / s).write_bytes(z.read(name))
            else:
                log(f"  未找到 SSDT：{s}")
        if "Utilities/macserial/macserial.exe" in z.namelist():
            macserial.write_bytes(z.read("Utilities/macserial/macserial.exe"))
        ocval = work / "ocvalidate.exe"
        if "Utilities/ocvalidate/ocvalidate.exe" in z.namelist():
            ocval.write_bytes(z.read("Utilities/ocvalidate/ocvalidate.exe"))
    for must in [efi_dir / "BOOT" / "BOOTx64.efi", oc_dir / "OpenCore.efi", oc_dir / "Drivers" / "OpenRuntime.efi"]:
        if not must.exists():
            raise RuntimeError(f"OpenCore 基础文件缺失：{must}")
    # 统一 HFS 驱动
    if (oc_dir / "Drivers" / "OpenHfsPlus.efi").exists():
        hfs_name = "OpenHfsPlus.efi"
    elif (oc_dir / "Drivers" / "HfsPlus.efi").exists():
        hfs_name = "HfsPlus.efi"
    else:
        hfs_name = "OpenHfsPlus.efi"
    progress(28)

    # 3. 下载 kexts
    staging = work / "kexts_all"
    staging.mkdir(exist_ok=True)
    total_req = len(a["kext_requests"])
    for idx, (repo, asset_re, wanted) in enumerate(a["kext_requests"], 1):
        try:
            rel_tag = ""
            if repo == "AMFIPass":
                asset_name = "AMFIPass-v1.4.1-RELEASE.zip"
                asset_url = "https://github.com/dortania/OpenCore-Legacy-Patcher/raw/main/payloads/Kexts/Acidanthera/AMFIPass-v1.4.1-RELEASE.zip"
                rel_tag = "v1.4.1"
            else:
                asset_name, asset_url, rel_tag = resolve_asset(repo, asset_re, target_macos=a["target_macos"])
                log(f"  版本匹配：{repo.split('/')[-1]} → {rel_tag}（适配 {macos_label(a['target_macos'])}）")
            zpath = download_file(asset_url, CACHE_DIR / asset_name, log, f"{'AMFIPass' if repo == 'AMFIPass' else repo.split('/')[-1]}（{idx}/{total_req}）")
            got = extract_kexts(zpath, wanted, staging)
            for b in got:
                a["kext_versions"][b] = rel_tag or "内置"
            log(f"  提取：{', '.join(sorted(got)) if got else '（未发现目标 kext）'}")
        except Exception as e:
            log(f"⚠ {repo} 处理失败：{e}")
            a["warnings"].append(f"{repo} 下载或解压失败：{e}")
        progress(28 + int(45 * idx / max(1, total_req)))

    # 4. 排序并复制 kexts
    order = [
        "Lilu.kext", "VirtualSMC.kext", "SMCProcessor.kext", "SMCSuperIO.kext", "SMCBatteryManager.kext",
        "AMFIPass.kext", "WhateverGreen.kext", "AppleALC.kext",
        "IntelMausi.kext", "RealtekRTL8111.kext", "RTL812xLucy.kext", "LucyRTL8125Ethernet.kext",
        "itlwm.kext", "AirportBrcmFixup.kext",
        "IntelBluetoothFirmware.kext", "IntelBTPatcher.kext",
        "BlueToolFixup.kext", "BrcmFirmwareData.kext", "BrcmPatchRAM3.kext", "BrcmPatchRAM2.kext",
        "VoodooPS2Controller.kext", "VoodooI2C.kext", "VoodooI2CHID.kext", "ECEnabler.kext",
    ]
    chosen = []
    seen = set()
    for name in order:
        src = staging / name
        if not src.exists() or name in seen:
            continue
        if name == "SMCBatteryManager.kext" and not a["is_laptop"]:
            continue
        # 优先 BrcmPatchRAM3，存在则不选 2
        if name == "BrcmPatchRAM2.kext" and (staging / "BrcmPatchRAM3.kext").exists():
            continue
        dst = oc_dir / "Kexts" / name
        shutil.copytree(src, dst)
        chosen.append(name)
        seen.add(name)

    # 5. 生成 config.plist
    progress(78)
    log("生成 config.plist ...")
    p = plistlib.loads(sample_bytes)
    for k in list(p.keys()):
        if k.startswith("#WARNING"):
            del p[k]

    # ACPI
    p["ACPI"]["Add"] = [{"Comment": "Auto by 0mac.cn", "Enabled": True, "Path": s} for s in a["ssdts"] if (oc_dir / "ACPI" / s).exists()]
    # Kernel Add
    p["Kernel"]["Add"] = [
        kext_entry(
            oc_dir / "Kexts" / k,
            min_kernel="19.0.0" if k == "RTL812xLucy.kext" else "",
            comment="Auto by 0mac.cn - RTL812x RTL8125/RTL8126 (macOS 10.15+)" if k == "RTL812xLucy.kext" else "Auto by 0mac.cn",
        )
        for k in chosen
    ]
    # Kernel Quirks
    kq = p["Kernel"]["Quirks"]
    kq["DisableLinkeditJettison"] = True
    kq["AppleXcpmCfgLock"] = True
    kq["DisableIoMapper"] = True
    if "RTL812xLucy.kext" in chosen:
        # RTL812xLucy 支持 AppleVTD，但为保证兼容性默认关闭 AppleVTD（DMAR / VT-d）
        kq["DisableIoMapper"] = True
        kq["DisableIoMapperMapping"] = False
        log("  已配置 RTL812xLucy 所需参数：Kernel>Add 已启用且 MinKernel=19.0.0（macOS 10.15+），Kernel>Quirks>DisableIoMapper=True（关闭 AppleVTD）")
    if a["cpu_vendor"] == "intel" and (a["cpu_gen"] in (12, 13, 14) or (a["cpu_gen"] is not None and a["cpu_gen"] >= 100)):
        kq["ProvideCurrentCpuInfo"] = True
        p["Kernel"]["Emulate"]["Cpuid1Data"] = bytes.fromhex("55060A00000000000000000000000000")
        p["Kernel"]["Emulate"]["Cpuid1Mask"] = bytes.fromhex("FFFFFFFF000000000000000000000000")
        log("  已设置 CPUID 仿冒（Comet Lake）与 ProvideCurrentCpuInfo")
    # UEFI Drivers
    p["UEFI"]["Drivers"] = [
        {"Arguments": "", "Comment": "OpenRuntime (Required)", "Enabled": True, "HideVerbose": False, "LoadEarly": False, "Path": "OpenRuntime.efi"},
        {"Arguments": "", "Comment": "OpenHfsPlus (HFS+)", "Enabled": True, "HideVerbose": True, "LoadEarly": False, "Path": hfs_name},
    ]
    # NVIDIA NullMoth 驱动要求的 OpenCore 基础参数
    if a.get("nvidia_nullmoth"):
        p["Misc"]["Security"]["SecureBootModel"] = "Disabled"
        p["UEFI"]["Quirks"]["ResizeGpuBars"] = -1
        p["Booter"]["Quirks"]["ResizeAppleGpuBars"] = 0
        log("  已启用 NVIDIA NullMoth 驱动所需配置：SecureBootModel=Disabled、ResizeGpuBars=-1、ResizeAppleGpuBars=0")
    # Misc
    mb = p["Misc"]["Boot"]
    mb["PickerMode"] = "Builtin"
    mb["ShowPicker"] = True
    mb["Timeout"] = 5
    ms = p["Misc"]["Security"]
    ms["ScanPolicy"] = 0
    ms["SecureBootModel"] = "Disabled"
    ms["Vault"] = "Optional"
    # NVRAM
    nv = p["NVRAM"]["Add"].get("7C436110-AB2A-4BBB-A880-FE41995C9F82", {})
    if a.get("nvidia_nullmoth"):
        nv["boot-args"] = "nvfb=1 nvaccel=1 nvfbheads=4 -nvkmsnosmooth amfi_get_out_of_my_way=0x1 amfi=0x80 ipc_control_port_options=0 -v keepsyms=1 debug=0x100"
        nv["csr-active-config"] = b"\x43\x0a\x00\x00"
    else:
        nv["boot-args"] = "-v keepsyms=1 debug=0x100"
        nv["csr-active-config"] = b"\x00\x00\x00\x00"
    try:
        nv["prev-lang:kbd"] = b"zh-Hans:252"
    except Exception:
        pass
    p["NVRAM"]["Add"]["7C436110-AB2A-4BBB-A880-FE41995C9F82"] = nv

    # PlatformInfo / SMBIOS
    models = a["smbios"]
    serial, mlb = generate_smbios(macserial, models)
    rom = bytes(random.randint(1, 254) for _ in range(6))
    gen_info = p["PlatformInfo"]["Generic"]
    gen_info["SystemProductName"] = models
    gen_info["SystemSerialNumber"] = serial
    gen_info["MLB"] = mlb
    gen_info["SystemUUID"] = str(uuid.uuid4()).upper()
    gen_info["ROM"] = rom
    gen_info["SpoofVendor"] = True

    # DeviceProperties: 仅对明确可用的 Intel 8/9 代核显补一个常见平台 ID
    try:
        dp = p["DeviceProperties"]["Add"]
        if a["cpu_vendor"] == "intel" and a["intel_igpu_supported"] and not a["has_supported_amd"]:
            if a["is_laptop"]:
                ig = bytes.fromhex("00009B3E")
            elif a["cpu_gen"] in (8, 9):
                ig = bytes.fromhex("07009B3E")
            else:
                ig = None
            if ig:
                dp["PciRoot(0x0)/Pci(0x2,0x0)"] = {"AAPL,ig-platform-id": ig}
    except Exception:
        pass

    with open(oc_dir / "config.plist", "wb") as f:
        plistlib.dump(p, f, sort_keys=False)

    # 用 OpenCore 官方 ocvalidate 校验
    if ocval.exists():
        try:
            log("使用官方 ocvalidate 校验 config.plist ...")
            r = subprocess.run([str(ocval), str(oc_dir / "config.plist")],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            out = ((r.stdout or "") + (r.stderr or "")).strip()
            if r.returncode == 0 and "No issues found" in out:
                log("  ocvalidate：通过，未发现问题")
            else:
                log("  ocvalidate 输出：" + out.replace("\n", " | ")[:500])
                a["warnings"].append("ocvalidate 提示配置需要检查，详见运行日志。")
        except Exception as e:
            log(f"  ocvalidate 执行失败（不影响生成）：{e}")

    # 清理临时工作目录
    shutil.rmtree(work, ignore_errors=True)

    # 6. 写说明
    progress(88)
    nv_info = None
    if a.get("nvidia_nullmoth"):
        log("准备 NVIDIA NullMoth 驱动安装器与说明...")
        nv_info = prepare_nvidia_driver(out_dir, log, target_macos=a.get("target_macos"))
    report = build_report(hw, a, models, serial, chosen, oc_zip)
    (out_dir / "硬件检测与使用说明.txt").write_text(report, encoding="utf-8")

    # 7. 打包
    zip_path = None
    if make_zip:
        progress(93)
        zip_path = out_dir.parent / (out_dir.name + ".zip")
        log(f"打包 ZIP：{zip_path.name}")
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in out_dir.rglob("*"):
                if f.is_file():
                    zf.write(f, f.relative_to(out_dir.parent))
    progress(100)
    log("=" * 56)
    log(f"EFI 生成完成：{out_dir}")
    if zip_path:
        log(f"ZIP 压缩包：{zip_path}")
    return {"out_dir": str(out_dir), "zip": str(zip_path) if zip_path else None, "report": report, "warnings": a["warnings"], "summary": a}


def prepare_nvidia_driver(out_dir, log, target_macos=15.5):
    """下载与目标 macOS 版本匹配的 NullMoth 1401 Mac 安装器并生成安装说明。"""
    nv_dir = out_dir / "NVIDIA-NullMoth"
    nv_dir.mkdir(parents=True, exist_ok=True)
    target_txt = macos_label(target_macos if target_macos is not None else 15.5)
    if target_macos is not None and mac_tuple(target_macos) < (15, 5):
        log(f"⚠ 目标 {target_txt} 低于 NullMoth 驱动最低要求 macOS 15.5，跳过 1401 安装器下载。")
        return None
    app_name = ""
    drv_tag = ""
    try:
        name, url, drv_tag = resolve_asset("nullmoth/nvidia-macos-driver", r"(?i)^1401-Mac-.*\.dmg$", target_macos=target_macos)
        app_name = name
        log(f"  NullMoth 版本匹配：选择 {drv_tag}（{name}，适配 {target_txt}）")
        cache = download_file(url, CACHE_DIR / name, log, "NullMoth 1401 Mac 安装器", expect_zip=False)
        shutil.copy2(cache, nv_dir / name)
        log(f"  已保存 1401 安装器：{nv_dir / name}")
    except Exception as e:
        log(f"⚠ 1401 Mac 安装器下载失败（可稍后手动从 GitHub Releases 下载）：{e}")
    guide = f"""NVIDIA NullMoth 驱动安装说明
================================
作者：{APP_AUTHOR}
网站：{APP_SITE}
{APP_AD}

驱动项目：https://github.com/nullmoth/nvidia-macos-driver
发布页面：https://github.com/nullmoth/nvidia-macos-driver/releases

本次目标系统：{target_txt}
已选择驱动版本：{drv_tag or '未获取到（请按目标系统手动选择 1401 版本）'}（按目标 macOS 版本自动选择，而非盲目取最新）

支持范围（以官方 README 为准）：
- macOS 15.5 Sequoia 或更新版本 / macOS 26 Tahoe，仅 x86_64（Intel Mac / OpenCore 黑苹果）
- NVIDIA Turing 及更新架构：GTX 16、RTX 20、RTX 30、RTX 40、RTX 50、TITAN RTX、Quadro RTX、T 系列
- 官方主要在 RTX 5060 上测试

本工具已经为你的 NVIDIA 显卡写入以下 OpenCore 配置：
- boot-args 包含：nvfb=1 nvaccel=1 nvfbheads=4 -nvkmsnosmooth amfi_get_out_of_my_way=0x1 amfi=0x80 ipc_control_port_options=0
- csr-active-config = 430A0000
- Misc > Security > SecureBootModel = Disabled
- Booter > Quirks > ResizeAppleGpuBars = 0
- UEFI > Quirks > ResizeGpuBars = -1
- Kernel > Add 已加入 Lilu.kext 与 AMFIPass.kext
- 未加入 nv_disable=1、-wegnoegpu、agdpmod=pikera

安装步骤：
1. 先用本次生成的 EFI 启动并安装 macOS 15.5 Sequoia 或更新版本（推荐 15.5+）。
2. 进入 macOS 桌面后，打开本目录中的 1401 磁盘映像（{app_name or '1401-Mac-*.dmg'}），运行 1401。
3. 按 1401 提示操作。保持安装/启动用的 U 盘或 OpenCore 磁盘连接，1401 会修改它所在 EFI 分区里的 config.plist。
4. 1401 会自动安装 NVRM / NVAccel / NVRMFB / NVRMAGDC 驱动与 Metal 插件，并为 OpenCore 添加 Kernel > Block：com.apple.iokit.IONDRVSupport（Strategy: Exclude）等配置。
5. 首次加载驱动重启时，打开“系统设置 → 隐私与安全性”，允许 NullMoth 的内核扩展，然后再次重启。
6. 首次启动可能会在 “PCI configuration end” 停留最多约 1 分钟，属于正常现象。

注意：
- 不要把 NVRM / NVAccel 等驱动 kext 放进 EFI/OC/Kexts；它们由 1401 安装到 /Library/Extensions 并通过 Auxiliary Kernel Collection 加载。
- 如果桌面闪烁/撕裂，可在 boot-args 中加 -nvrmnoflip。
- 如果睡眠唤醒后显卡丢失，可加 -nvrmnopm。
- 如需卸载：运行 1401 的 “Remove NVIDIA driver”，或在驱动包目录执行 sudo ./uninstall.sh 后重启。
- 验证是否加载：
  kmutil showloaded --list-only | grep nullmoth
  system_profiler SPDisplaysDataType | head -20

本工具只负责提前配置 OpenCore 和保存 1401 安装器；实际驱动安装、内核扩展授权和重启需要在 macOS 中完成。

================================
作者：{APP_AUTHOR}
{APP_AD}
"""
    (nv_dir / "NVIDIA驱动安装说明.txt").write_text(guide, encoding="utf-8")
    return {"app_name": app_name, "dir": str(nv_dir)}


def recommended_macos(a):
    """根据检测到的 CPU / 显卡给出推荐 macOS 版本。"""
    if a.get("nvidia_nullmoth"):
        if a.get("cpu_vendor") == "intel" and a.get("cpu_gen") == 200:
            return "macOS 15.5 Sequoia 或更新版本（推荐 15.7.x / 15.8.1），或 macOS 26 Tahoe（x86_64，需实测）；NVIDIA NullMoth 驱动要求 15.5+"
        return "macOS 15.5 Sequoia 或更新版本 / macOS 26 Tahoe（x86_64）；NVIDIA NullMoth 驱动要求 15.5+，且仅支持 x86_64"
    if a.get("cpu_vendor") == "intel":
        g = a.get("cpu_gen")
        if g == 200:
            return "macOS 15.1+ Sequoia（推荐 15.5+），macOS 26 Tahoe 可尝试但需实测"
        if g == 100:
            return "macOS 14 Sonoma / 15 Sequoia（需实测，第一代 Core Ultra 案例较少）"
        if g in (12, 13, 14):
            return "macOS 12 Monterey ~ 15 Sequoia（推荐 14 Sonoma / 15 Sequoia）；macOS 26 Tahoe 视主板与补丁实测"
        if g == 11:
            return "macOS 10.15 Catalina ~ 15 Sequoia（核显不受支持，建议搭配免驱 AMD 或 NullMoth NVIDIA 独显）"
        if g == 10:
            return "macOS 10.15 Catalina ~ 15 Sequoia（推荐 12~14）"
        if g in (8, 9):
            return "macOS 10.14 Mojave ~ 15 Sequoia（推荐 12 Monterey ~ 14 Sonoma）"
        if g in (6, 7):
            return "macOS 10.12 Sierra ~ 13 Ventura（推荐 10.15 Catalina ~ 12 Monterey）"
        if g is not None and g <= 5:
            return "macOS 10.13 High Sierra 或更早（需旧版 OpenCore / 旧平台补丁）"
        return "macOS 12 Monterey ~ 15 Sequoia（平台未完全识别，请先核对 CPU 支持）"
    if a.get("cpu_vendor") == "amd":
        return "macOS 11 Big Sur ~ 15 Sequoia（推荐 12 Monterey ~ 14 Sonoma；需 AMD Vanilla 内核补丁，且需免驱 AMD 独显）"
    return "请按硬件型号查询 Dortania 指南；通用推荐 macOS 12~15"


def macos_version_catalog(a):
    lines = []
    lines.append("五、硬件支持的 macOS 版本目录")
    lines.append("  说明：以下为常见硬件在 OpenCore / 社区方案下的参考范围，实际以 Dortania 指南和主板/BIOS 实测为准。")
    lines.append("  【本次目标系统】" + macos_label(a.get("target_macos")) + f"（{a.get('target_source', '自动推荐')}）")
    lines.append("  【你的硬件推荐版本】" + recommended_macos(a))
    lines.append("")
    lines.append("  1. Intel Core Ultra 200S（Arrow Lake，265K / 285K）")
    lines.append("     → macOS 15.1+ Sequoia（推荐 15.5+）；使用 NVIDIA NullMoth 驱动需 15.5+；macOS 26 Tahoe 需实测")
    lines.append("     说明：Rocket Hackintosh 社区方案；需 Comet Lake CPUID 仿冒、ProvideCurrentCpuInfo、SSDT-PLUG-ALT。")
    lines.append("  2. Intel 第 12 / 13 / 14 代（Alder Lake / Raptor Lake）")
    lines.append("     → macOS 12 Monterey ~ 15 Sequoia（推荐 14 Sonoma / 15 Sequoia）")
    lines.append("     说明：核显无原生支持，需搭配免驱 AMD 独显或 NullMoth 支持的 NVIDIA 显卡。")
    lines.append("  3. Intel 第 11 代（Rocket Lake）")
    lines.append("     → macOS 10.15 Catalina ~ 15 Sequoia")
    lines.append("     说明：11 代核显不受支持，建议使用独显。")
    lines.append("  4. Intel 第 10 代（Comet Lake）")
    lines.append("     → macOS 10.15 Catalina ~ 15 Sequoia（推荐 12~14）")
    lines.append("     说明：UHD 630 核显可用；macOS 26 Tahoe 对 Intel 支持缩减，需实测。")
    lines.append("  5. Intel 第 8 / 9 代（Coffee Lake / Coffee Lake Refresh）")
    lines.append("     → macOS 10.14 Mojave ~ 15 Sequoia（推荐 12 Monterey ~ 14 Sonoma）")
    lines.append("     说明：UHD 630 核显常见可用；部分 8/9 代主板需关闭 CFG Lock 或加 Quirks。")
    lines.append("  6. Intel 第 6 / 7 代（Skylake / Kaby Lake）")
    lines.append("     → macOS 10.12 Sierra ~ 13 Ventura（推荐 10.15 Catalina ~ 12 Monterey）")
    lines.append("  7. Intel 第 5 代及更早（Broadwell / Haswell / Ivy Bridge 等）")
    lines.append("     → macOS 10.13 High Sierra 或更早；较新版本需 OpenCore Legacy Patcher 类补丁")
    lines.append("  8. AMD Ryzen（Zen / Zen 2 / Zen 3 / Zen 4 等）")
    lines.append("     → macOS 11 Big Sur ~ 15 Sequoia（推荐 12 Monterey ~ 14 Sonoma）")
    lines.append("     说明：需要 AMD Vanilla 内核补丁；无核显加速，必须搭配免驱 AMD 独显或 NullMoth NVIDIA 驱动。")
    lines.append("  9. NVIDIA GeForce RTX 20 / 30 / 40 / 50、GTX 16 及更新（NullMoth）")
    lines.append("     → macOS 15.5 Sequoia 或更新版本 / macOS 26 Tahoe（x86_64）")
    lines.append("     说明：需安装 NullMoth 驱动（1401 应用）并保留本工具写入的 boot-args、AMFIPass、SIP 等设置。")
    lines.append(" 10. NVIDIA Pascal / Maxwell / Kepler 等较老显卡")
    lines.append("     → 仅旧版 macOS（最高约 macOS 10.13 High Sierra，需 NVIDIA Web Driver）；本工具不支持自动驱动")
    lines.append(" 11. AMD RX 6000 系列（6600 / 6800 / 6900 等）")
    lines.append("     → macOS 12 Monterey 及以上（推荐 12.1+ ~ 15 Sequoia）")
    lines.append(" 12. AMD RX 5000 系列（5500 / 5600 / 5700 等）")
    lines.append("     → macOS 10.15 Catalina 及以上（推荐 11 Big Sur ~ 15 Sequoia）")
    lines.append(" 13. AMD RX 500 系列（RX 580 / 590 / 570）与 RX 480 / 470")
    lines.append("     → macOS 10.12 Sierra 及以上（推荐 10.15 Catalina ~ 12 Monterey；RX 580 2048SP 需刷 2304SP BIOS）")
    lines.append(" 14. Realtek RTL8125 / RTL8126（2.5G / 5G 有线网卡）")
    lines.append("     → macOS 10.15 Catalina 及以上（Mieze/RTL812xLucy；config.plist：Kernel>Add 启用 + MinKernel=19.0.0，Kernel>Quirks>DisableIoMapper=True 关闭 AppleVTD，已测试 Monterey / Sequoia / Tahoe）")
    lines.append(" 15. 无线 / 蓝牙")
    lines.append("     → Intel AX200/AX210：itlwm + HeliPort（macOS 10.13+ 常见可用）；Broadcom 免驱卡按具体型号选择对应版本")
    lines.append("")
    return lines


def build_report(hw, a, model, serial, kexts, oc_zip):
    comp = hw["computer"]
    base = hw["baseboard"]
    lines = []
    lines.append(APP_NAME + f" v{APP_VERSION} - 硬件检测与使用说明")
    lines.append("生成时间：" + datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    lines.append(f"作者：{APP_AUTHOR}")
    lines.append(f"网站：{APP_SITE}")
    if a.get("target_macos") is not None:
        lines.append(f"目标 macOS：{macos_label(a.get('target_macos'))}（{a.get('target_source', '自动推荐')}）")
    lines.append("")
    lines.append("目录")
    lines.append("  一、本机硬件")
    lines.append("  二、已加入的 Kext")
    lines.append("  三、SMBIOS（由 OpenCore macserial 生成）")
    lines.append("  四、需要注意 / 警告")
    lines.append("  五、硬件支持的 macOS 版本目录")
    lines.append("  六、BIOS 建议设置")
    lines.append("  七、使用方法")
    if a.get("nvidia_nullmoth"):
        lines.append("  八、NVIDIA NullMoth 驱动安装")
        lines.append("  九、免责声明")
    else:
        lines.append("  八、免责声明")
    lines.append("")
    lines.append("一、本机硬件")
    lines.append(f"整机：{comp.get('Manufacturer','')} {comp.get('Model','')}")
    lines.append(f"主板：{base.get('Manufacturer','')} {base.get('Product','')}")
    lines.append(f"CPU：{a['cpu_name']}")
    lines.append(f"平台：{a['cpu_vendor']}，代数：{a['cpu_gen']}，形态：{'笔记本' if a['is_laptop'] else '台式机'}")
    for g in a["gpus"]:
        lines.append(f"显卡：{g['name']}（{g['vendor']}）")
    lines.append("")
    lines.append("二、已加入的 Kext")
    kvers = a.get("kext_versions") or {}
    for k in kexts:
        ver = kvers.get(k)
        lines.append("  - " + k + (f"（{ver}）" if ver else ""))
    if a.get("opencore_version"):
        lines.append(f"  OpenCorePkg：{a.get('opencore_version')}")
    lines.append(f"  版本选择：按目标 {macos_label(a.get('target_macos'))} 从官方 Releases 中选择兼容版本，不盲目使用最新版。")
    lines.append("")
    lines.append("三、SMBIOS（由 OpenCore macserial 生成）")
    lines.append(f"  SystemProductName: {model}")
    lines.append(f"  SystemSerialNumber: {serial}")
    lines.append("  ※ 如需登录 iCloud / App Store，请自行验证序列号是否有效；可重复运行工具换一个序列号。")
    lines.append("")
    lines.append("四、需要注意 / 警告")
    if a["warnings"]:
        for w in a["warnings"]:
            lines.append("  ⚠ " + w)
    else:
        lines.append("  未发现明显不兼容项（仍需首次启动验证）。")
    if a["notes"]:
        lines.append("")
        lines.append("提示：")
        for n in a["notes"]:
            lines.append("  - " + n)
    lines.append("")
    lines.extend(macos_version_catalog(a))
    lines.append("六、BIOS 建议设置")
    lines.append("  关闭：Secure Boot、Fast Boot、CSM、VT-d、Serial/COM Port")
    if a.get("nvidia_nullmoth"):
        lines.append("  开启：Above 4G Decoding、AHCI（SATA 模式）")
        lines.append("  Resizable BAR 保持默认即可，不要强行修改；Above 4G Decoding 必须开启")
    else:
        lines.append("  开启：Above 4G Decoding、AHCI（SATA 模式）；Resizable BAR 可先关闭")
    lines.append("  BIOS 更新到最新版（AMD 微星 500 系列除外，按 Dortania 说明）")
    lines.append("")
    lines.append("七、使用方法")
    lines.append("  1. 用 DiskGenius 或 macOS 磁盘工具把 U 盘的 EFI 分区格式化/挂载。")
    lines.append("  2. 将本目录的 EFI 文件夹整体复制到 U 盘 EFI 分区根目录。")
    lines.append("  3. 重启并从 U 盘 UEFI 启动，选择 Install macOS。")
    lines.append("  4. 首次启动保持 -v 参数，便于查看卡代码位置。")
    lines.append("  5. 成功进入系统后，可将 EFI 复制到系统盘 EFI 分区。")
    lines.append("")
    if a.get("nvidia_nullmoth"):
        lines.append("八、NVIDIA NullMoth 驱动安装")
        lines.append("  1. 本工具已在 config.plist 中写入 NullMoth 所需的 boot-args、csr-active-config=430A0000、")
        lines.append("     SecureBootModel=Disabled、ResizeAppleGpuBars=0、ResizeGpuBars=-1，并加入 Lilu 与 AMFIPass.kext。")
        lines.append("  2. 先用本 EFI 安装 macOS 15.5 Sequoia 或更新版本 / macOS 26 Tahoe（仅 x86_64）。")
        lines.append("  3. 进入 macOS 后，打开 NVIDIA-NullMoth 文件夹里的 1401-Mac-*.dmg，运行 1401 按提示安装驱动。")
        lines.append("  4. 保持安装用 U 盘/OpenCore 磁盘连接，1401 会修改对应 EFI 分区的 config.plist 并安装驱动。")
        lines.append("  5. 首次加载驱动后在“系统设置 → 隐私与安全性”允许内核扩展，再重启。")
        lines.append("  6. 不要把 NVRM/NVAccel 等驱动 kext 放进 EFI/OC/Kexts，它们由 1401 安装到 /Library/Extensions。")
        lines.append("  7. 详细说明见 NVIDIA-NullMoth\\NVIDIA驱动安装说明.txt。")
        lines.append("")
        lines.append("九、免责声明")
    else:
        lines.append("八、免责声明")
    lines.append("  本工具根据本机硬件自动匹配常见 OpenCore 组件与基础参数，但黑苹果受主板 BIOS、")
    lines.append("  具体批次、声卡 layout-id、USB 端口等因素影响，不能保证 100% 一次启动成功。")
    lines.append("  工具不修改本机系统，不自动写 U 盘；生成的 EFI 请自行备份并谨慎测试。")
    lines.append("")
    lines.append("=" * 56)
    lines.append(f"作者：{APP_AUTHOR}")
    lines.append(f"网站：{APP_SITE}")
    lines.append(APP_AD)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 一键制作 macOS 启动 U 盘（自动分区 + 下载校验恢复镜像 + 写入 EFI）
# ---------------------------------------------------------------------------
# 与 OpenCorePkg Utilities/macrecovery/recovery_urls.txt 及 Dortania 在线安装指南一致
APPLE_RECOVERY_TABLE = [
    ((26, 0), "macOS 26 Tahoe", "Mac-CFF7D910A743CAAF", "00000000000000000", "latest", "26"),
    ((15, 0), "macOS 15 Sequoia", "Mac-7BA5B2D9E42DDD94", "00000000000000000", "default", "15"),
    ((14, 0), "macOS 14 Sonoma", "Mac-827FAC58A8FDFA22", "00000000000000000", "default", "14"),
    ((13, 0), "macOS 13 Ventura", "Mac-B4831CEBD52A0C4C", "00000000000000000", "default", "13"),
    ((12, 0), "macOS 12 Monterey", "Mac-E43C1C25D4880AD6", "00000000000000000", "default", "12"),
    ((11, 0), "macOS 11 Big Sur", "Mac-2BD1B31983FE1663", "00000000000000000", "default", "11"),
    ((10, 15), "macOS 10.15 Catalina", "Mac-CFF7D910A743CAAF", "00000000000PHCD00", "default", "10.15"),
    ((10, 14), "macOS 10.14 Mojave", "Mac-7BA5B2DFE22DDD8C", "00000000000KXPG00", "default", "10.14"),
    ((10, 13), "macOS 10.13 High Sierra", "Mac-7BA5B2D9E42DDD94", "00000000000J80300", "default", "10.13"),
]

APPLE_EFI_ROM_PUBLIC_KEY = 0xC3E748CAD9CD384329E10E25A91E43E1A762FF529ADE578C935BDDF9B13F2179D4855E6FC89E9E29CA12517D17DFA1EDCE0BEBF0EA7B461FFE61D94E2BDF72C196F89ACD3536B644064014DAE25A15DB6BB0852ECBD120916318D1CCDEA3C84C92ED743FC176D0BACA920D3FCF3158AFF731F88CE0623182A8ED67E650515F75745909F07D415F55FC15A35654D118C55A462D37A3ACDA08612F3F3F6571761EFCCBCC299AEE99B3A4FD6212CCFFF5EF37A2C334E871191F7E1C31960E010A54E86FA3F62E6D6905E1CD57732410A3EB0C6B4DEFDABE9F59BF1618758C751CD56CEF851D1C0EAA1C558E37AC108DA9089863D20E2E7E4BF475EC66FE6B3EFDCF
_APPLE_CHUNK_HEADER = struct.Struct("<4sIBBBxQQQ")
_APPLE_CHUNK = struct.Struct("<I32s")

PS_DISK_LIST = r'''
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8
$ErrorActionPreference='SilentlyContinue'
$sys = $env:SystemDrive.TrimEnd(':')
$sysDisk = -1
try { $sd = Get-Partition -DriveLetter $sys -ErrorAction SilentlyContinue | Select-Object -First 1; if ($sd) { $sysDisk = [int]$sd.DiskNumber } } catch {}
$mediaMap = @{}
Get-CimInstance Win32_DiskDrive -ErrorAction SilentlyContinue | ForEach-Object { $mediaMap[[int]$_.Index] = [string]$_.MediaType }
$disks = @(Get-Disk | __FILTER__ | ForEach-Object {
  $d = $_
  $parts = @(Get-Partition -DiskNumber $d.Number -ErrorAction SilentlyContinue | ForEach-Object {
    $dl = ''
    if ($_.DriveLetter) { $dl = [string]$_.DriveLetter }
    [pscustomobject]@{ DriveLetter=$dl; Size=$_.Size; Type=[string]$_.Type; IsSystem=[bool]$_.IsSystem; IsBoot=[bool]$_.IsBoot }
  })
  $hasSys = (($sysDisk -ge 0 -and [int]$d.Number -eq $sysDisk) -or [bool]($parts | Where-Object { $_.DriveLetter -and $_.DriveLetter -eq $sys }))
  $mt = ''
  if ($mediaMap.ContainsKey([int]$d.Number)) { $mt = [string]$mediaMap[[int]$d.Number] }
  [pscustomobject]@{
    Number=$d.Number; FriendlyName=$d.FriendlyName; Size=$d.Size; BusType=[string]$d.BusType;
    IsBoot=[bool]$d.IsBoot; IsSystem=[bool]$d.IsSystem; OperationalStatus=[string]$d.OperationalStatus;
    MediaType=$mt; IsRemovable=($mt -match 'Removable');
    HasSystemPartition=$hasSys; Partitions=$parts
  }
})
if ($disks.Count -gt 0) { ConvertTo-Json -InputObject @($disks) -Depth 5 } else { '[]' }
'''


def is_admin():
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def list_disks(usb_only=True):
    """列出可移动 USB 磁盘（usb_only=False 用于测试虚拟磁盘）。"""
    script = PS_DISK_LIST.replace(" | __FILTER__", " | Where-Object { $_.BusType -eq 'USB' }" if usb_only else "")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=90, creationflags=flags,
    )
    out = (proc.stdout or "").strip()
    if not out:
        raise RuntimeError("读取磁盘列表失败：" + (proc.stderr or "PowerShell 无输出"))
    starts = [p for p in (out.find("["), out.find("{")) if p >= 0]
    if not starts:
        return []
    start = min(starts)
    try:
        data = json.loads(out[start:])
    except Exception:
        end = out.rfind("]") if out[start] == "[" else out.rfind("}")
        data = json.loads(out[start:end + 1])
    if isinstance(data, dict):
        data = [data]
    # 兼容只返回分区数组的异常输出
    if isinstance(data, list) and data and all(isinstance(x, dict) and "Number" not in x and "Partitions" not in x for x in data):
        return []
    return data or []


def disk_size_text(size):
    try:
        gb = float(size) / (1024 ** 3)
        return f"{gb:.1f} GB"
    except Exception:
        return "未知容量"


def disk_display_name(d):
    name = (d.get("FriendlyName") or "USB 磁盘").strip()
    return f"磁盘 {d.get('Number')} | {name} | {disk_size_text(d.get('Size'))}"


def select_recovery_spec(target):
    t = mac_tuple(target)
    for min_t, label, bid, mlb, os_type, key in APPLE_RECOVERY_TABLE:
        if t >= min_t:
            return {"label": label, "board_id": bid, "mlb": mlb, "os_type": os_type, "key": key}
    raise RuntimeError(f"目标 {macos_label(target)} 低于 macOS 10.13，Apple 恢复镜像接口不支持自动下载")


def _apple_open(url, headers, data=None, timeout=60):
    req = urllib.request.Request(url, data=data, headers=headers)
    return urllib.request.urlopen(req, timeout=timeout)


def apple_recovery_query(spec):
    """向 Apple Internet Recovery 查询指定机型/MLB 对应的 BaseSystem.dmg 与 chunklist。"""
    headers = {"Host": "osrecovery.apple.com", "Connection": "close", "User-Agent": "InternetRecovery/1.0"}
    try:
        with _apple_open("http://osrecovery.apple.com/", headers, timeout=30) as r:
            cookies = r.headers.get_all("Set-Cookie") or []
    except Exception as e:
        raise RuntimeError(f"连接 Apple 恢复服务器失败：{e}") from e
    session = next((c.split(";")[0] for c in cookies if c.startswith("session=")), None)
    if not session:
        raise RuntimeError("Apple 恢复服务器未返回 session")
    h2 = {
        "Host": "osrecovery.apple.com", "Connection": "close",
        "User-Agent": "InternetRecovery/1.0", "Cookie": session, "Content-Type": "text/plain",
    }
    post = {
        "cid": "".join(random.choices("0123456789ABCDEF", k=16)),
        "sn": spec["mlb"], "bid": spec["board_id"],
        "k": "".join(random.choices("0123456789ABCDEF", k=64)),
        "fg": "".join(random.choices("0123456789ABCDEF", k=64)),
        "os": spec["os_type"],
    }
    data = "\n".join(f"{k}={v}" for k, v in post.items()).encode()
    try:
        with _apple_open("http://osrecovery.apple.com/InstallationPayload/RecoveryImage", h2, data=data, timeout=30) as r:
            output = r.read().decode("utf-8", "ignore")
    except Exception as e:
        raise RuntimeError(f"查询 Apple 恢复镜像信息失败：{e}") from e
    info = {}
    for line in output.splitlines():
        if ": " in line:
            k, v = line.split(": ", 1)
            info[k] = v.strip()
    need = ("AP", "AU", "AH", "AT", "CU", "CH", "CT")
    missing = [k for k in need if k not in info]
    if missing:
        raise RuntimeError("Apple 恢复服务器返回缺少字段：" + ", ".join(missing))
    return info


def _apple_download(url, session, dest, label, log, progress=None, timeout=90):
    dest = Path(dest)
    tmp = dest.with_suffix(dest.suffix + ".part")
    last = None
    for attempt in range(3):
        try:
            if tmp.exists():
                tmp.unlink()
            headers = {"User-Agent": "InternetRecovery/1.0", "Connection": "close", "Cookie": f"AssetToken={session}"}
            log(f"下载 {label} ...")
            with _apple_open(url, headers, timeout=timeout) as r:
                total = int(r.headers.get("Content-Length") or 0)
                done = 0
                last_t = time.time()
                with open(tmp, "wb") as f:
                    while True:
                        chunk = r.read(1024 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if time.time() - last_t > 2:
                            last_t = time.time()
                            if total:
                                log(f"  {label}: {done / 1048576:.1f}/{total / 1048576:.1f} MB ({done * 100 / total:.0f}%)")
                            if progress and total:
                                progress(min(1.0, done / total))
                if total and done != total:
                    raise RuntimeError(f"下载大小不一致：期望 {total}，实际 {done}")
            os.replace(tmp, dest)
            if progress:
                progress(1.0)
            return dest
        except Exception as e:
            last = e
            log(f"  下载重试 {attempt + 1}/3：{e}")
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{label} 下载失败：{last}") from last


def verify_chunklist_file(cnkpath):
    """按 Apple chunklist 格式校验签名并逐个产出 (块大小, SHA-256)。移植自 OpenCore macrecovery。"""
    with open(cnkpath, "rb") as f:
        header = f.read(_APPLE_CHUNK_HEADER.size)
        if len(header) != _APPLE_CHUNK_HEADER.size:
            raise RuntimeError("chunklist 文件过短")
        magic, header_size, file_version, chunk_method, signature_method, chunk_count, chunk_offset, signature_offset = _APPLE_CHUNK_HEADER.unpack(header)
        if magic != b"CNKL" or header_size != _APPLE_CHUNK_HEADER.size or file_version != 1 or chunk_method != 1:
            raise RuntimeError("chunklist 文件头无效")
        if signature_method not in (1, 2) or chunk_count <= 0:
            raise RuntimeError("chunklist 签名/块数量无效")
        if chunk_offset != 0x24 or signature_offset != chunk_offset + _APPLE_CHUNK.size * chunk_count:
            raise RuntimeError("chunklist 偏移无效")
        hash_ctx = hashlib.sha256()
        hash_ctx.update(header)
        chunks = []
        for _ in range(chunk_count):
            data = f.read(_APPLE_CHUNK.size)
            if len(data) != _APPLE_CHUNK.size:
                raise RuntimeError("chunklist 数据不完整")
            hash_ctx.update(data)
            csize, chash = _APPLE_CHUNK.unpack(data)
            chunks.append((csize, chash))
        digest = hash_ctx.digest()
        if signature_method == 1:
            sig = f.read(256)
            if len(sig) != 256:
                raise RuntimeError("chunklist 签名不完整")
            signature = int.from_bytes(sig, "little")
            template = "0x1" + "f" * 404 + "003031300d060960864801650304020105000420" + "0" * 64
            plaintext = int(template, 16) | int.from_bytes(digest, "big")
            if pow(signature, 0x10001, APPLE_EFI_ROM_PUBLIC_KEY) != plaintext:
                raise RuntimeError("chunklist RSA 签名校验失败")
        elif signature_method == 2:
            sig = f.read(32)
            if sig != digest:
                raise RuntimeError("chunklist 摘要签名校验失败")
        if f.read(1) != b"":
            raise RuntimeError("chunklist 尾部存在多余数据")
        return chunks


def verify_recovery_files(dmgpath, cnkpath, expect_sha256=None, log=lambda s: None, progress=None):
    dmgpath = Path(dmgpath); cnkpath = Path(cnkpath)
    chunks = verify_chunklist_file(cnkpath)
    total = sum(c[0] for c in chunks)
    log(f"校验恢复镜像：{len(chunks)} 个数据块，共 {total / 1048576:.1f} MB ...")
    h = hashlib.sha256()
    done = 0
    with open(dmgpath, "rb") as f:
        for idx, (csize, chash) in enumerate(chunks, 1):
            buf = f.read(csize)
            if len(buf) != csize:
                raise RuntimeError(f"恢复镜像第 {idx} 块大小不符")
            if hashlib.sha256(buf).digest() != chash:
                raise RuntimeError(f"恢复镜像第 {idx} 块 SHA-256 不匹配")
            h.update(buf)
            done += csize
            if progress:
                progress(done / total if total else 1.0)
            if idx % 40 == 0:
                log(f"  已校验 {done / 1048576:.1f}/{total / 1048576:.1f} MB")
        if f.read(1) != b"":
            raise RuntimeError("恢复镜像大小超过 chunklist 记录")
    # 说明：Apple 返回的 AH 字段随会话变化，不能当作整包 SHA-256；这里以签名 chunklist 中的逐块哈希为准
    log("恢复镜像校验通过：chunklist RSA 签名、逐块 SHA-256 与总大小均一致")
    return True


def ensure_recovery_image(spec, log, progress=None):
    info = apple_recovery_query(spec)
    product = info["AP"]
    rdir = CACHE_DIR / "recovery" / f"{spec['key']}_{product}"
    rdir.mkdir(parents=True, exist_ok=True)
    dmg = rdir / "BaseSystem.dmg"
    cnk = rdir / "BaseSystem.chunklist"
    if dmg.exists() and cnk.exists():
        try:
            verify_recovery_files(dmg, cnk, info.get("AH"), log, progress)
            log(f"使用已缓存的恢复镜像：{dmg}")
            return {"dmg": dmg, "chunklist": cnk, "product": product, "info": info, "spec": spec}
        except Exception as e:
            log(f"缓存恢复镜像校验失败，将重新下载：{e}")
            try:
                dmg.unlink()
            except Exception:
                pass
            try:
                cnk.unlink()
            except Exception:
                pass
    log(f"查询到 Apple 恢复镜像：{spec['label']}，产品 {product}")
    _apple_download(info["CU"], info["CT"], cnk, "恢复镜像校验清单（chunklist）", log, None)
    _apple_download(info["AU"], info["AT"], dmg, f"恢复镜像 BaseSystem.dmg（{spec['label']}）", log,
                    (lambda f: progress(f * 0.98)) if progress else None, timeout=120)
    if progress:
        progress(1.0)
    verify_recovery_files(dmg, cnk, info.get("AH"), log, None)
    return {"dmg": dmg, "chunklist": cnk, "product": product, "info": info, "spec": spec}


def _free_drive_letters(count):
    used = set()
    for c in string.ascii_uppercase:
        if c in "AB":
            continue
        if os.path.exists(f"{c}:\\"):
            used.add(c)
    # 断开的网络驱动器/WebDAV 映射在 os.path.exists 下为 False，但仍占用盘符
    try:
        ps = "(Get-CimInstance Win32_LogicalDisk | Select-Object -ExpandProperty DeviceID) -join ','"
        p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for part in (p.stdout or "").replace("\r", "").replace("\n", "").split(","):
            part = part.strip().upper()
            if len(part) >= 2 and part[1] == ":":
                used.add(part[0])
    except Exception:
        pass
    avail = [c for c in reversed(string.ascii_uppercase) if c not in "AB" and c not in used]
    if len(avail) < count:
        raise RuntimeError("没有足够的空闲盘符分配给 U 盘分区")
    return avail[:count]


def _find_volume_letter(label):
    ps = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        f"(Get-Volume -FileSystemLabel '{label}' -ErrorAction SilentlyContinue | "
        "Where-Object { $_.DriveLetter } | Select-Object -First 1 -ExpandProperty DriveLetter)"
    )
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=30, creationflags=flags)
    out = (p.stdout or "").strip()
    out = "".join(ch for ch in out if ch.isalpha())
    return out[:1].upper() or None


def _run_diskpart(lines, timeout=180):
    sp = Path(tempfile.gettempdir()) / f"ocefi_diskpart_{os.getpid()}_{int(time.time() * 1000) % 100000}.txt"
    sp.write_text("\r\n".join(list(lines) + ["exit"]) + "\r\n", encoding="ascii", errors="ignore")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(["diskpart", "/s", str(sp)], capture_output=True, text=True,
                              encoding="mbcs", errors="replace", timeout=timeout, creationflags=flags)
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    finally:
        try:
            sp.unlink()
        except Exception:
            pass
    return proc.returncode, out


def _diskpart_bad(rc, out):
    markers = (
        "Virtual Disk Service error", "DiskPart has encountered an error", "DiskPart 遇到错误",
        "磁盘分区服务错误", "虚拟磁盘服务错误", "可移动媒体不支持", "设备未就绪",
    )
    if any(m in out for m in markers):
        return True
    # diskpart 有时在命令全部成功时也返回非 0 退出码，不能只看 rc。
    if "成功" in out or "successfully" in out.lower():
        return False
    return rc != 0


def _diskpart_log_tail(out, log, n=6):
    for ln in [x.strip() for x in out.splitlines() if x.strip()][-n:]:
        log("  diskpart: " + ln)


def _ps_storage_single_partition(num, letter, size_mb, total_mb, log):
    """diskpart 报“设备未就绪”等错误时的兜底：用 Windows 存储管理接口清盘并建单个 FAT32 分区。"""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if size_mb >= total_mb - 64:
        new_part = f"New-Partition -DiskNumber {num} -UseMaximumSize -DriveLetter {letter} -ErrorAction Stop | Out-Null"
    else:
        new_part = f"New-Partition -DiskNumber {num} -Size {size_mb}MB -DriveLetter {letter} -ErrorAction Stop | Out-Null"
    ps = (
        "$ErrorActionPreference='Stop'; "
        f"Update-HostStorageCache -ErrorAction SilentlyContinue; "
        f"Get-Disk -Number {num} | Update-Disk -ErrorAction SilentlyContinue; "
        f"Clear-Disk -Number {num} -RemoveData -RemoveOEM -Confirm:$false -ErrorAction Stop; "
        "Start-Sleep -Seconds 2; "
        f"if ((Get-Disk -Number {num}).PartitionStyle -eq 'RAW') {{ Initialize-Disk -Number {num} -PartitionStyle GPT -Confirm:$false -ErrorAction Stop | Out-Null }}; "
        "Start-Sleep -Seconds 2; "
        f"{new_part}; "
        "Start-Sleep -Seconds 3; "
        f"Format-Volume -DriveLetter {letter} -FileSystem FAT32 -NewFileSystemLabel 'OPENCORE' "
        "-Confirm:$false -Force -ErrorAction Stop | Out-Null; "
        "Write-Output 'STORAGE_OK'"
    )
    try:
        p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=300, creationflags=flags)
        out = (p.stdout or "") + "\n" + (p.stderr or "")
        ok = p.returncode == 0 and "STORAGE_OK" in (p.stdout or "")
        if ok:
            log("  Windows 存储管理接口分区成功")
        else:
            log("  存储管理接口兜底也失败：" + " | ".join(x.strip() for x in out.splitlines() if x.strip())[-300:])
        return ok, out
    except Exception as e:
        log(f"  存储管理接口兜底异常：{e}")
        return False, str(e)


def prepare_usb_partitions(disk, log, progress=None):
    """清空并重建 GPT：EFI(FAT32) + MACOS(FAT32) [+ DATA(exFAT)]。
    为兼容可移动 U 盘（VDS 限制），分阶段执行：先建普通 GPT 分区，等待系统识别卷后再分配盘符与格式化。"""
    if not is_admin():
        raise RuntimeError("制作启动 U 盘需要管理员权限，请右键以管理员身份运行本工具")
    num = int(disk["Number"])
    if disk.get("HasSystemPartition"):
        raise RuntimeError("目标磁盘包含当前 Windows 系统分区，拒绝格式化")
    total_mb = int(int(disk.get("Size") or 0) // (1024 * 1024))
    if total_mb < 4096:
        raise RuntimeError(f"U 盘容量过小（{disk_size_text(disk.get('Size'))}），至少需要 4 GB")
    efi_mb = 300
    remaining = total_mb - efi_mb
    recovery_mb = remaining if remaining <= 16384 + 512 else 16384
    create_data = (remaining - recovery_mb) >= 512
    single = bool(disk.get("IsRemovable"))

    if single:
        # 普通 U 盘（可移动媒体）在 Windows 下只允许一个分区：
        # 第二分区会报“非空可移动磁盘不支持此操作”，因此采用单 FAT32 分区，
        # 把 EFI、com.apple.recovery.boot、NVIDIA 安装器与说明文件都放在同一分区根目录。
        letters = _free_drive_letters(1)
        usb_l = letters[0]
        log(f"正在清空并分区磁盘 {num}（{disk.get('FriendlyName','')}，{disk_size_text(disk.get('Size'))}）...")
        log("  分区方案：可移动 U 盘单分区 FAT32（EFI + 恢复镜像 + 说明文件放在同一分区）")
        if progress:
            progress(0.1)
        size_mb = min(total_mb - 4, 32000)
        create_cmd = "create partition primary" if size_mb >= total_mb - 64 else f"create partition primary size={size_mb}"
        pre_formatted = False
        _run_diskpart(["rescan"], timeout=60)
        time.sleep(1)
        rc, out = _run_diskpart(
            [f"select disk {num}", "online disk noerr", "attributes disk clear readonly noerr",
             "clean", "convert gpt", create_cmd], timeout=300)
        _diskpart_log_tail(out, log)
        if _diskpart_bad(rc, out):
            tail = " ".join(x.strip() for x in out.splitlines() if x.strip())[-200:]
            log("  diskpart 清盘/分区未成功，刷新磁盘状态后改用 Windows 存储管理接口重试 ...")
            _run_diskpart(["rescan"], timeout=60)
            time.sleep(2)
            ok, sout = _ps_storage_single_partition(num, usb_l, size_mb, total_mb, log)
            if ok:
                pre_formatted = True
            else:
                raise RuntimeError(
                    "diskpart 创建分区失败（可移动 U 盘单分区模式）：" + out[-300:]
                    + "\n兜底重试也失败：" + str(sout)[-200:]
                    + "\n提示：请拔下 U 盘重新插入（或换一个 USB 口）后再试；仍失败可先在磁盘管理中删除该 U 盘上的所有分区。")
        expected = 1
        parts_spec = [(1, "USB", "fat32", "OPENCORE", usb_l)]
        mount_spec = [("USB", usb_l)]
    else:
        letters = _free_drive_letters(3 if create_data else 2)
        efi_l, mac_l = letters[0], letters[1]
        data_l = letters[2] if create_data else ""
        log(f"正在清空并分区磁盘 {num}（{disk.get('FriendlyName','')}，{disk_size_text(disk.get('Size'))}）...")
        log(f"  分区方案：EFI {efi_mb}MB FAT32 + MACOS {recovery_mb}MB FAT32" + (" + DATA 剩余空间 exFAT" if create_data else ""))
        if progress:
            progress(0.1)
        # 阶段 1：clean / convert gpt / 只创建分区（不格式化、不分配盘符）
        stage1 = [f"select disk {num}", "clean", "convert gpt",
                  f"create partition primary size={efi_mb}",
                  f"create partition primary size={recovery_mb}" if create_data else "create partition primary"]
        if create_data:
            stage1.append("create partition primary")
        rc, out = _run_diskpart(stage1, timeout=300)
        _diskpart_log_tail(out, log)
        if _diskpart_bad(rc, out):
            raise RuntimeError("diskpart 创建分区失败：" + out[-400:])
        expected = 3 if create_data else 2
        parts_spec = [(1, "EFI", "fat32", "EFI", efi_l), (2, "MACOS", "fat32", "MACOS", mac_l)]
        if create_data:
            parts_spec.append((3, "DATA", "exfat", "DATA", data_l))
        mount_spec = [("EFI", efi_l), ("MACOS", mac_l)] + ([("DATA", data_l)] if create_data else [])
        pre_formatted = False

    # 让系统重新扫描并等待分区/卷对象出现（真实 U 盘比虚拟磁盘慢）
    _run_diskpart(["rescan"], timeout=60)
    for _ in range(20):
        ps = f"(Get-Partition -DiskNumber {num} -ErrorAction SilentlyContinue | Measure-Object).Count"
        try:
            p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                               timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            cnt = (p.stdout or "").strip()
            if cnt.isdigit() and int(cnt) >= expected:
                break
        except Exception:
            pass
        time.sleep(1)
    time.sleep(2)

    # 阶段 2：逐分区分配盘符 + 格式化（失败自动重试，最后用 PowerShell Format-Volume 兜底）
    if not pre_formatted:
        for idx, label, fs, volname, letter in parts_spec:
            rc, out = _run_diskpart([f"select disk {num}", f"select partition {idx}", f"assign letter={letter}"], timeout=120)
            _diskpart_log_tail(out, log)
            if _diskpart_bad(rc, out):
                raise RuntimeError(f"给 {label} 分区分配盘符 {letter}: 失败：" + out[-300:])
            time.sleep(1)
            ok = False
            last_out = ""
            for attempt in range(4):
                rc, out = _run_diskpart(
                    [f"select disk {num}", f"select partition {idx}", f'format quick fs={fs} label="{volname}"'],
                    timeout=240)
                last_out = out
                if not _diskpart_bad(rc, out):
                    ok = True
                    break
                log(f"  格式化 {label} 分区第 {attempt + 1} 次未成功，等待后重试...")
                _run_diskpart(["rescan"], timeout=60)
                time.sleep(2)
            if not ok:
                ps = (f"Format-Volume -DriveLetter {letter} -FileSystem {fs.upper()} "
                      f"-NewFileSystemLabel '{volname}' -Confirm:$false -Force -ErrorAction Stop | Out-Null")
                try:
                    p = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                                       encoding="utf-8", errors="replace", timeout=300,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    if p.returncode == 0:
                        ok = True
                    else:
                        last_out = (p.stderr or p.stdout or last_out)
                except Exception as e:
                    last_out += f"\n{e}"
            if not ok:
                _diskpart_log_tail(last_out, log)
                raise RuntimeError(f"格式化 {label} 分区失败：" + str(last_out)[-300:])
            log(f"  {label} 分区已格式化并挂载为 {letter}:")

    # 等待最终卷挂载完成
    vols = {}
    for label, letter in mount_spec:
        found = None
        for _ in range(15):
            if Path(f"{letter}:\\").exists():
                found = letter
                break
            time.sleep(1)
        if not found:
            found = _find_volume_letter("OPENCORE" if single else label)
        if not found or not Path(f"{found}:\\").exists():
            raise RuntimeError(f"分区 {label} 未挂载成功，请拔插 U 盘后重试")
        vols[label.lower()] = found
    if single:
        # 单分区：EFI 与恢复镜像使用同一个盘符
        vols = {"efi": vols["usb"], "macos": vols["usb"]}
        log(f"分区完成（单分区）：U 盘={vols['efi']}:")
    else:
        log(f"分区完成：EFI={vols['efi']}:，MACOS={vols['macos']}:" + (f"，DATA={vols['data']}:" if "data" in vols else ""))
    if progress:
        progress(0.35)
    return vols


def _set_esp_type(disk_number, log, partition_number=1):
    """把已写入 EFI 的分区类型改为 EFI System Partition（ESP）。"""
    script = (f"select disk {int(disk_number)}\r\n"
              f"select partition {int(partition_number)}\r\n"
              'set id="c12a7328-f81f-11d2-ba4b-00a0c93ec93b"\r\n'
              "exit\r\n")
    sp = Path(tempfile.gettempdir()) / f"ocefi_esp_{os.getpid()}.txt"
    sp.write_text(script, encoding="ascii", errors="ignore")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    log("正在把 EFI 分区标记为 UEFI 系统分区（ESP）...")
    try:
        proc = subprocess.run(["diskpart", "/s", str(sp)], capture_output=True, text=True,
                              encoding="mbcs", errors="replace", timeout=120, creationflags=flags)
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        bad = (proc.returncode != 0 or "Virtual Disk Service error" in out or "DiskPart has encountered an error" in out
               or "虚拟磁盘服务错误" in out or "可移动媒体不支持" in out)
        if bad:
            log("  ⚠ 设置 ESP 类型失败：" + " | ".join(x.strip() for x in out.splitlines()[-4:] if x.strip()))
        else:
            log("  EFI 分区类型已设为 ESP（c12a7328-f81f-11d2-ba4b-00a0c93ec93b）")
    except Exception as e:
        log(f"  ⚠ 设置 ESP 类型失败：{e}")
    finally:
        try:
            sp.unlink()
        except Exception:
            pass


def _write_volume_cache(letters, log):
    if not letters:
        return
    ps = "; ".join(f"Write-VolumeCache -DriveLetter {l} -ErrorAction SilentlyContinue" for l in letters)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=120, creationflags=flags)
        log("已刷新磁盘写入缓存")
    except Exception as e:
        log(f"刷新写入缓存失败（不影响文件已复制）：{e}")


def prepare_usb_from_build(disk, build_res, log, progress=None, allow_nonusb=False, recovery_macos=None):
    """把已生成的 EFI、校验过的恢复镜像写入 U 盘。"""
    if not allow_nonusb and str(disk.get("BusType", "")).upper() != "USB":
        raise RuntimeError(f"磁盘 {disk.get('Number')} 不是 USB 磁盘（BusType={disk.get('BusType')}），已拒绝")
    a = build_res["summary"]
    target = recovery_macos or a.get("target_macos")
    spec = select_recovery_spec(target)
    log(f"目标系统：{macos_label(target)} → 自动下载 {spec['label']} 恢复镜像（Apple 产品由接口实时查询）")
    if progress:
        progress(0.40)
    rec = ensure_recovery_image(spec, log, lambda f: progress(0.40 + f * 0.30) if progress else None)
    if progress:
        progress(0.72)
    vols = prepare_usb_partitions(disk, log, lambda f: progress(0.72 + f * 0.10) if progress else None)
    efi_root = Path(f"{vols['efi']}:\\")
    mac_root = Path(f"{vols['macos']}:\\")
    build_dir = Path(build_res["out_dir"])
    log("复制 EFI 到 EFI 分区 ...")
    shutil.copytree(build_dir / "EFI", efi_root / "EFI", dirs_exist_ok=True)
    if progress:
        progress(0.86)
    rec_dir = mac_root / "com.apple.recovery.boot"
    rec_dir.mkdir(parents=True, exist_ok=True)
    log(f"写入恢复镜像到 MACOS 分区：{rec['dmg'].name}（{rec['dmg'].stat().st_size / 1048576:.1f} MB）...")
    shutil.copy2(rec["dmg"], rec_dir / "BaseSystem.dmg")
    shutil.copy2(rec["chunklist"], rec_dir / "BaseSystem.chunklist")
    if progress:
        progress(0.95)
    extra_root = Path(f"{vols.get('data', vols['macos'])}:\\")
    nv_src = build_dir / "NVIDIA-NullMoth"
    if nv_src.exists():
        log("复制 NVIDIA-NullMoth 安装器到 U 盘 ...")
        shutil.copytree(nv_src, extra_root / "NVIDIA-NullMoth", dirs_exist_ok=True)
    report = build_dir / "硬件检测与使用说明.txt"
    if report.exists():
        shutil.copy2(report, extra_root / report.name)
    _write_volume_cache(list(dict.fromkeys(vols.values())), log)
    if vols["efi"] != vols["macos"]:
        _set_esp_type(disk.get("Number", disk.get("DiskNumber", 0)), log, 1)
    if progress:
        progress(1.0)
    log("=" * 56)
    log("启动 U 盘制作完成，可以插入目标电脑从 UEFI 启动：")
    log(f"  EFI 分区：{vols['efi']}:\\EFI")
    log(f"  恢复分区：{vols['macos']}:\\com.apple.recovery.boot（OpenCore 菜单选择 macOS Base System / Install macOS）")
    if "data" in vols:
        log(f"  数据分区：{vols['data']}:\\（说明文件和 NVIDIA 安装器）")
    log("首次启动建议在 OpenCore 菜单按空格，选择带 -v 的恢复项查看日志。")
    return {"volumes": vols, "recovery": rec, "target": target, "build_dir": str(build_dir)}


def make_boot_usb(disk_number, target_macos=None, log=lambda s: None, progress=lambda n: None,
                  allow_nonusb=False, out_base=None, usb_macos=None):
    """从头到尾一键制作 macOS 启动 U 盘：生成 EFI → 下载并校验恢复镜像 → 分区 → 写入。
    usb_macos 用于单独指定要写入 U 盘的系统版本；不指定时跟随 target_macos。"""
    # 允许非 USB 磁盘仅用于自动化测试，必须显式设置环境变量
    allow_nonusb = bool(allow_nonusb and os.environ.get("OCEFI_TEST_ALLOW_NONUSB") == "1")
    if not is_admin():
        raise RuntimeError("制作启动 U 盘需要管理员权限，请右键以管理员身份运行本工具")
    disks = list_disks(usb_only=not allow_nonusb)
    disk = next((d for d in disks if int(d.get("Number", -1)) == int(disk_number)), None)
    if not disk:
        raise RuntimeError(f"未找到磁盘 {disk_number}，请确认 U 盘已插入并刷新列表")
    if disk.get("HasSystemPartition"):
        raise RuntimeError("目标磁盘包含当前 Windows 系统分区，拒绝操作")
    if not allow_nonusb and str(disk.get("BusType", "")).upper() != "USB":
        raise RuntimeError(f"磁盘 {disk_number} 不是 USB 磁盘，已拒绝操作")
    base = Path(out_base) if out_base else (CACHE_DIR / "usb_build")
    base.mkdir(parents=True, exist_ok=True)
    build_dir = base / ("OpenCore-EFI-USB-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    effective_usb = usb_macos if usb_macos not in (None, "", "auto") else target_macos
    log("=" * 64)
    log(f"一键制作 macOS 启动 U 盘：磁盘 {disk_number} | {disk.get('FriendlyName','')} | {disk_size_text(disk.get('Size'))}")
    if usb_macos not in (None, "", "auto"):
        log(f"写入 U 盘的系统版本（单独选择）：{usb_macos}")
    log("步骤 1/4：扫描硬件并生成 EFI / config.plist（先完成全部配置与校验，不动 U 盘）...")
    build_res = build_efi(build_dir, make_zip=False, log=log,
                          progress=lambda n: progress(int(n * 0.40)), target_macos=effective_usb)
    log("步骤 2/4：下载并校验对应版本的 macOS 恢复镜像 ...")
    result = prepare_usb_from_build(disk, build_res, log,
                                    progress=lambda p: progress(40 + int(max(0.0, min(1.0, (p - 0.40) / 0.60)) * 60)),
                                    allow_nonusb=allow_nonusb, recovery_macos=effective_usb)
    result["build"] = build_res
    return result


# ---------------------------------------------------------------------------
# 命令行 / GUI
# ---------------------------------------------------------------------------
def default_out_dir():
    desktop = Path.home() / "Desktop"
    if not desktop.exists():
        desktop = Path.home() / "Documents"
    return desktop / ("OpenCore-EFI-" + datetime.now().strftime("%Y%m%d-%H%M%S"))


def main_cli(argv):
    import argparse
    ap = argparse.ArgumentParser(description=APP_NAME)
    ap.add_argument("--cli", action="store_true")
    ap.add_argument("--output", default=None, help="EFI 输出目录；--make-usb 时为构建缓存根目录")
    ap.add_argument("--no-zip", action="store_true")
    ap.add_argument("--macos", default="auto", help="目标 macOS 版本，例如 26 / 15 / 15.5 / 14 / 13 / 12 / 11 / 10.15 / 10.14 / 10.13 / auto")
    ap.add_argument("--make-usb", action="store_true", help="生成 EFI 并制作 macOS 启动 U 盘（会清空 --disk 指定的磁盘）")
    ap.add_argument("--usb-macos", default=None, help="单独指定要写入 U 盘的系统版本，例如 26 / 15 / 14 / 13 / 12 / 11 / 10.15 / 10.14 / 10.13；不填则跟随 --macos")
    ap.add_argument("--disk", type=int, help="要写入的 U 盘磁盘编号（Get-Disk 的 Number）")
    ap.add_argument("--yes", action="store_true", help="确认清空 --disk 指定的 U 盘")
    args = ap.parse_args(argv)
    logfile = app_data_dir() / "last_run.log"

    def log(s):
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {s}"
        print(line, flush=True)
        try:
            with open(logfile, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    try:
        if args.make_usb:
            if args.disk is None:
                raise RuntimeError("使用 --make-usb 时必须通过 --disk 指定 U 盘磁盘编号")
            if not args.yes:
                raise RuntimeError("制作启动 U 盘会清空整个磁盘，请确认后追加 --yes")
            allow_nonusb = os.environ.get("OCEFI_TEST_ALLOW_NONUSB") == "1"
            res = make_boot_usb(args.disk, target_macos=args.macos, log=log, progress=lambda n: None,
                                allow_nonusb=allow_nonusb, out_base=args.output, usb_macos=args.usb_macos)
            print(json.dumps({"ok": True, "volumes": res["volumes"], "target": res["target"],
                              "recovery_product": res["recovery"]["product"]}, ensure_ascii=False))
            return 0
        out_dir = args.output or str(default_out_dir())
        res = build_efi(out_dir, make_zip=not args.no_zip, log=log, progress=lambda n: None, target_macos=args.macos)
        print(json.dumps({"ok": True, "out_dir": res["out_dir"], "zip": res["zip"], "warnings": res["warnings"]}, ensure_ascii=False))
        return 0
    except Exception as e:
        log("❌ 失败：" + str(e))
        log(traceback.format_exc())
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 1


def main_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk, scrolledtext

    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    root = tk.Tk()
    root.title(f"{APP_NAME} v{APP_VERSION} | {APP_AUTHOR}")
    root.geometry("980x960")
    root.minsize(880, 820)
    root.configure(bg="#eef2f7")

    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass
    FONT = "Microsoft YaHei UI"
    style.configure(".", font=(FONT, 10), background="#eef2f7", foreground="#0f172a")
    style.configure("Card.TFrame", background="#ffffff")
    style.configure("Card.TLabel", background="#ffffff", foreground="#334155", font=(FONT, 10))
    style.configure("CardHint.TLabel", background="#ffffff", foreground="#94a3b8", font=(FONT, 9))
    style.configure("Card.TCheckbutton", background="#ffffff", foreground="#334155", font=(FONT, 10))
    style.map("Card.TCheckbutton", background=[("active", "#ffffff")])
    style.configure("TEntry", fieldbackground="#ffffff", foreground="#0f172a", padding=5, bordercolor="#cbd5e1", lightcolor="#cbd5e1", darkcolor="#cbd5e1")
    style.configure("TCombobox", fieldbackground="#ffffff", background="#ffffff", foreground="#0f172a", padding=5, bordercolor="#cbd5e1", arrowcolor="#475569")
    style.map("TCombobox", fieldbackground=[("readonly", "#ffffff")], selectbackground=[("readonly", "#ffffff")], selectforeground=[("readonly", "#0f172a")])
    style.configure("Accent.TButton", background="#2563eb", foreground="#ffffff", font=(FONT, 10, "bold"),
                    padding=(16, 8), borderwidth=0, focusthickness=0, relief="flat")
    style.map("Accent.TButton", background=[("active", "#1d4ed8"), ("disabled", "#93c5fd")],
              foreground=[("disabled", "#eff6ff")])
    style.configure("Usb.TButton", background="#059669", foreground="#ffffff", font=(FONT, 10, "bold"),
                    padding=(16, 8), borderwidth=0, focusthickness=0, relief="flat")
    style.map("Usb.TButton", background=[("active", "#047857"), ("disabled", "#6ee7b7")],
              foreground=[("disabled", "#ecfdf5")])
    style.configure("Ghost.TButton", background="#e2e8f0", foreground="#0f172a", font=(FONT, 10),
                    padding=(12, 7), borderwidth=0, relief="flat")
    style.map("Ghost.TButton", background=[("active", "#cbd5e1"), ("disabled", "#f1f5f9")])
    style.configure("Accent.Horizontal.TProgressbar", troughcolor="#e2e8f0", background="#2563eb",
                    bordercolor="#e2e8f0", lightcolor="#2563eb", darkcolor="#2563eb", thickness=10)

    # ---------- 顶部横幅 ----------
    header = tk.Frame(root, bg="#0f172a", highlightthickness=0)
    header.pack(fill="x")
    header_inner = tk.Frame(header, bg="#0f172a")
    header_inner.pack(fill="x", padx=22, pady=(10, 8))
    tk.Label(header_inner, text="黑苹果 OpenCore EFI 全自动生成", font=(FONT, 18, "bold"),
             bg="#0f172a", fg="#ffffff").pack(anchor="w")
    tk.Label(header_inner, text="自动扫描硬件 · 匹配驱动与参数 · 生成 EFI · 一键制作 macOS 启动 U 盘",
             font=(FONT, 10), bg="#0f172a", fg="#94a3b8").pack(anchor="w", pady=(5, 0))
    tk.Label(header_inner, text=f"v{APP_VERSION}   |   {APP_AUTHOR}   |   {APP_SITE}",
             font=(FONT, 9), bg="#0f172a", fg="#64748b").pack(anchor="e", pady=(2, 0))

    body = tk.Frame(root, bg="#eef2f7")
    body.pack(fill="both", expand=True, padx=18, pady=8)

    def make_card(parent, title, subtitle=None):
        wrap = tk.Frame(parent, bg="#ffffff", highlightbackground="#dbe3ee", highlightthickness=1, bd=0)
        wrap.pack(fill="x", pady=(0, 8))
        head = tk.Frame(wrap, bg="#ffffff")
        head.pack(fill="x", padx=16, pady=(8, 1))
        tk.Label(head, text=title, font=(FONT, 11, "bold"), bg="#ffffff", fg="#0f172a").pack(side="left")
        if subtitle:
            tk.Label(head, text=subtitle, font=(FONT, 9), bg="#ffffff", fg="#94a3b8").pack(side="left", padx=(10, 0), pady=(2, 0))
        inner = ttk.Frame(wrap, style="Card.TFrame")
        inner.pack(fill="x", padx=16, pady=(4, 8))
        return inner

    # ---------- 卡片 1：EFI 生成 ----------
    card1 = make_card(body, "1  EFI 生成设置", "按目标 macOS 版本自动匹配驱动")

    row = ttk.Frame(card1, style="Card.TFrame")
    row.pack(fill="x", pady=3)
    ttk.Label(row, text="输出目录", style="Card.TLabel").pack(side="left")
    out_var = tk.StringVar(value=str(default_out_dir()))
    out_entry = ttk.Entry(row, textvariable=out_var)
    out_entry.pack(side="left", fill="x", expand=True, padx=(10, 8))

    def choose_dir():
        d = filedialog.askdirectory(title="选择输出目录")
        if d:
            out_var.set(str(Path(d) / ("OpenCore-EFI-" + datetime.now().strftime("%Y%m%d-%H%M%S"))))

    ttk.Button(row, text="浏览...", command=choose_dir, style="Ghost.TButton", width=8).pack(side="left")

    mac_row = ttk.Frame(card1, style="Card.TFrame")
    mac_row.pack(fill="x", pady=(6, 2))
    ttk.Label(mac_row, text="目标 macOS 版本", style="Card.TLabel").pack(side="left")
    mac_var = tk.StringVar(value=MACOS_CHOICES[0][1])
    mac_combo = ttk.Combobox(mac_row, textvariable=mac_var, values=[label for _, label in MACOS_CHOICES],
                             state="readonly", width=34)
    mac_combo.pack(side="left", padx=(10, 8))
    ttk.Label(mac_row, text="NVIDIA 建议 15.5+；驱动按目标系统自动匹配",
              style="CardHint.TLabel").pack(side="left")

    opts = ttk.Frame(card1, style="Card.TFrame")
    opts.pack(fill="x", pady=(8, 8))
    zip_var = tk.BooleanVar(value=True)
    ttk.Checkbutton(opts, text="同时打包 ZIP 压缩包", variable=zip_var, style="Card.TCheckbutton").pack(side="left")
    open_var = tk.BooleanVar(value=True)
    ttk.Checkbutton(opts, text="完成后自动打开输出文件夹", variable=open_var, style="Card.TCheckbutton").pack(side="left", padx=22)

    btn_row = ttk.Frame(card1, style="Card.TFrame")
    btn_row.pack(fill="x", pady=(2, 0))
    start_btn = ttk.Button(btn_row, text="🚀 一键扫描并生成 EFI", style="Accent.TButton", width=24)
    start_btn.pack(side="left")
    status_var = tk.StringVar(value="就绪：点击按钮开始")
    status_lbl = tk.Label(btn_row, textvariable=status_var, font=(FONT, 10), bg="#dbeafe", fg="#1d4ed8", padx=12, pady=5)
    status_lbl.pack(side="left", padx=14)

    # ---------- 卡片 2：启动 U 盘 ----------
    card2 = make_card(body, "2  一键制作 macOS 启动 U 盘", "自动分区 · 下载并校验恢复镜像 · 写入 EFI")

    usb_row = ttk.Frame(card2, style="Card.TFrame")
    usb_row.pack(fill="x", pady=2)
    ttk.Label(usb_row, text="U 盘", style="Card.TLabel").pack(side="left")
    usb_var = tk.StringVar()
    usb_combo = ttk.Combobox(usb_row, textvariable=usb_var, state="readonly", width=40)
    usb_combo.pack(side="left", padx=(10, 8))
    refresh_btn = ttk.Button(usb_row, text="刷新", style="Ghost.TButton", width=6)
    refresh_btn.pack(side="left")
    usb_btn = ttk.Button(usb_row, text="💾 一键制作启动 U 盘", style="Usb.TButton", width=22)
    usb_btn.pack(side="left", padx=(12, 0))

    usb_os_row = ttk.Frame(card2, style="Card.TFrame")
    usb_os_row.pack(fill="x", pady=(8, 2))
    ttk.Label(usb_os_row, text="写入 U 盘的系统", style="Card.TLabel").pack(side="left")
    USB_FOLLOW = "跟随上方目标系统（推荐）"
    usb_mac_var = tk.StringVar(value=USB_FOLLOW)
    usb_mac_combo = ttk.Combobox(usb_os_row, textvariable=usb_mac_var, state="readonly", width=32,
                                 values=[USB_FOLLOW] + [label for _, label in MACOS_CHOICES[1:]])
    usb_mac_combo.pack(side="left", padx=(10, 8))
    ttk.Label(usb_os_row, text="支持 macOS 26 ～ 10.13，自动下载并校验对应恢复镜像",
              style="CardHint.TLabel").pack(side="left", padx=2)
    usb_status = tk.StringVar(value="正在检测 U 盘...")
    usb_status_lbl = tk.Label(card2, textvariable=usb_status, font=(FONT, 9), bg="#fef3c7", fg="#b45309",
                              padx=10, pady=4, anchor="w", justify="left")
    usb_status_lbl.pack(fill="x", pady=(5, 0))
    usb_map = {}

    # ---------- 进度与日志 ----------
    prog_wrap = tk.Frame(body, bg="#ffffff", highlightbackground="#dbe3ee", highlightthickness=1)
    prog_wrap.pack(fill="x", pady=(0, 8))
    tk.Label(prog_wrap, text="进度", font=(FONT, 10, "bold"), bg="#ffffff", fg="#0f172a").pack(side="left", padx=(14, 10), pady=5)
    prog = ttk.Progressbar(prog_wrap, mode="determinate", maximum=100, style="Accent.Horizontal.TProgressbar")
    prog.pack(side="left", fill="x", expand=True, padx=(0, 14), pady=7)

    log_wrap = tk.Frame(body, bg="#ffffff", highlightbackground="#dbe3ee", highlightthickness=1)
    log_wrap.pack(fill="both", expand=True)
    tk.Label(log_wrap, text="运行日志", font=(FONT, 10, "bold"), bg="#ffffff", fg="#0f172a").pack(anchor="w", padx=14, pady=(5, 2))
    log_box = scrolledtext.ScrolledText(log_wrap, wrap="word", font=("Consolas", 10), height=16,
                                        bg="#0f172a", fg="#e2e8f0", insertbackground="#ffffff",
                                        relief="flat", bd=0, padx=10, pady=8)
    log_box.pack(fill="both", expand=True, padx=12, pady=(0, 8))
    log_box.insert("end", f"{APP_NAME} v{APP_VERSION}\n")
    log_box.insert("end", f"作者：{APP_AUTHOR}    网站：{APP_SITE}\n")
    log_box.insert("end", f"{APP_AD}\n")
    log_box.insert("end", "-" * 64 + "\n")
    log_box.insert("end", "说明：\n")
    log_box.insert("end", "1. 准备只生成 EFI 时无需管理员权限；制作启动 U 盘会清空所选 U 盘，需要管理员权限。\n")
    log_box.insert("end", "2. 制作 U 盘流程：生成 EFI → 下载并校验 macOS 恢复镜像 → 自动分区 → 写入 U 盘。\n")
    log_box.insert("end", "3. 可在“写入 U 盘的系统”里单独选择要写入的系统版本，不选则跟随上方目标系统。\n")
    log_box.insert("end", "4. 生成完成后请先阅读输出目录/ U 盘里的《硬件检测与使用说明.txt》。\n")
    log_box.configure(state="disabled")

    running = {"v": False}

    def ui_log(s):
        def do():
            log_box.configure(state="normal")
            log_box.insert("end", s + "\n")
            log_box.see("end")
            log_box.configure(state="disabled")
        root.after(0, do)

    def ui_progress(n):
        root.after(0, lambda: prog.configure(value=max(0, min(100, n))))

    def thread_log(s):
        ui_log(s)
        try:
            with open(app_data_dir() / "last_run.log", "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now().strftime('%H:%M:%S')}] {s}\n")
        except Exception:
            pass

    usb_scanning = {"v": False}

    def refresh_usb():
        if usb_scanning["v"]:
            return
        usb_scanning["v"] = True
        usb_status.set("正在检测 U 盘...")

        def job():
            try:
                disks = []
                for d in list_disks(True):
                    try:
                        size = int(d.get("Size") or 0)
                    except Exception:
                        size = 0
                    if d.get("HasSystemPartition"):
                        continue
                    if size < 4 * 1024 ** 3:
                        continue
                    disks.append(d)

                def apply():
                    usb_scanning["v"] = False
                    usb_map.clear()
                    labels = []
                    for d in disks:
                        lbl = disk_display_name(d)
                        usb_map[lbl] = d
                        labels.append(lbl)
                    usb_combo["values"] = labels
                    if labels:
                        if usb_var.get() not in labels:
                            usb_var.set(labels[0])
                        usb_status.set(f"检测到 {len(labels)} 个可用 U 盘；制作会清空所选 U 盘，请核对容量和型号")
                    else:
                        usb_var.set("")
                        usb_status.set("未检测到可用 USB 磁盘（需 ≥4GB，已排除系统盘），插入 U 盘后会自动检测")
                root.after(0, apply)
            except Exception as e:
                def fail_scan():
                    usb_scanning["v"] = False
                    usb_status.set("U 盘检测失败：" + str(e))
                root.after(0, fail_scan)
        threading.Thread(target=job, daemon=True).start()

    def auto_refresh_usb():
        if not running["v"]:
            refresh_usb()
        root.after(6000, auto_refresh_usb)

    def finish_ok(status_text, msg, open_path=None):
        status_var.set(status_text)
        start_btn.configure(state="normal")
        usb_btn.configure(state="normal")
        refresh_btn.configure(state="normal")
        running["v"] = False
        messagebox.showinfo("完成", msg)
        if open_var.get() and open_path:
            try:
                os.startfile(open_path)
            except Exception:
                pass

    def finish_fail(status_text, err, detail):
        status_var.set(status_text)
        start_btn.configure(state="normal")
        usb_btn.configure(state="normal")
        refresh_btn.configure(state="normal")
        running["v"] = False
        messagebox.showerror("操作失败", err + "\n\n详细信息已写入日志。")

    def reset_log():
        log_box.configure(state="normal")
        log_box.delete("1.0", "end")
        log_box.configure(state="disabled")

    def worker():
        try:
            out = out_var.get().strip() or str(default_out_dir())
            mac_key = MACOS_LABEL_TO_KEY.get(mac_var.get(), "auto")
            res = build_efi(out, make_zip=zip_var.get(), log=thread_log, progress=ui_progress, target_macos=mac_key)

            def done():
                msg = f"EFI 已生成：\n{res['out_dir']}"
                if res.get("zip"):
                    msg += f"\n\nZIP：\n{res['zip']}"
                if res["warnings"]:
                    msg += "\n\n⚠ 注意：\n" + "\n".join("• " + w for w in res["warnings"][:5])
                    if len(res["warnings"]) > 5:
                        msg += "\n..."
                msg += "\n\n请先阅读输出目录中的《硬件检测与使用说明.txt》。"
                finish_ok("✅ 生成完成", msg, res["out_dir"])
            root.after(0, done)
        except Exception as e:
            err = traceback.format_exc()
            ui_log("❌ 失败：" + str(e))
            ui_log(err)
            root.after(0, lambda: finish_fail("❌ 生成失败", str(e), err))

    def usb_worker(disk, mac_key, usb_key=None):
        try:
            res = make_boot_usb(int(disk["Number"]), target_macos=mac_key, log=thread_log,
                                progress=ui_progress, out_base=CACHE_DIR / "usb_build", usb_macos=usb_key)

            def done():
                vols = res["volumes"]
                msg = ("启动 U 盘制作完成：\n"
                       f"EFI 分区：{vols['efi']}:\\EFI\n"
                       f"恢复镜像：{vols['macos']}:\\com.apple.recovery.boot\n"
                       f"目标系统恢复镜像：{res['recovery']['spec']['label']}（产品 {res['recovery']['product']}）")
                if "data" in vols:
                    msg += f"\n数据分区：{vols['data']}:\\"
                msg += ("\n\n插入目标电脑，从 UEFI 启动 U 盘；在 OpenCore 菜单选择 macOS Base System / Install macOS。\n"
                        "首次启动建议按空格选择带 -v 的项目。")
                finish_ok("✅ 启动 U 盘制作完成", msg, f"{vols['efi']}:\\")
            root.after(0, done)
        except Exception as e:
            err = traceback.format_exc()
            ui_log("❌ U 盘制作失败：" + str(e))
            ui_log(err)
            root.after(0, lambda: finish_fail("❌ U 盘制作失败", str(e), err))

    def start():
        if running["v"]:
            return
        running["v"] = True
        start_btn.configure(state="disabled")
        usb_btn.configure(state="disabled")
        status_var.set("正在扫描并生成，请稍候...")
        prog.configure(value=0)
        reset_log()
        threading.Thread(target=worker, daemon=True).start()

    def start_usb():
        if running["v"]:
            return
        lbl = usb_var.get().strip()
        disk = usb_map.get(lbl)
        if not disk:
            messagebox.showwarning("请选择 U 盘", "没有选中可用的 USB 磁盘，请插入 U 盘后点击“刷新”。")
            return
        if not is_admin():
            messagebox.showerror("需要管理员权限", "制作启动 U 盘需要清空并分区磁盘，请关闭本工具后右键“以管理员身份运行”。")
            return
        usb_label = usb_mac_var.get()
        usb_key = None if usb_label == USB_FOLLOW else MACOS_LABEL_TO_KEY.get(usb_label)
        used_label = mac_var.get() if usb_key is None else usb_label
        confirm = (
            f"目标磁盘：磁盘 {disk.get('Number')} | {disk.get('FriendlyName')} | {disk_size_text(disk.get('Size'))}\n\n"
            f"写入 U 盘的系统：{used_label}\n\n"
            "⚠ 即将清空整个磁盘并重新分区（普通 U 盘采用单 FAT32 分区，SSD/移动硬盘采用 EFI + MACOS + DATA），数据无法恢复！\n"
            "请再次核对磁盘编号和容量，确认这不是你的移动硬盘或系统盘。\n\n确认开始制作？"
        )
        if not messagebox.askyesno("确认清空 U 盘", confirm, icon="warning"):
            return
        running["v"] = True
        start_btn.configure(state="disabled")
        usb_btn.configure(state="disabled")
        refresh_btn.configure(state="disabled")
        status_var.set("正在制作启动 U 盘，请勿拔出 U 盘...")
        prog.configure(value=0)
        reset_log()
        mac_key = MACOS_LABEL_TO_KEY.get(mac_var.get(), "auto")
        threading.Thread(target=usb_worker, args=(disk, mac_key, usb_key), daemon=True).start()

    start_btn.configure(command=start)
    usb_btn.configure(command=start_usb)
    refresh_btn.configure(command=refresh_usb)
    refresh_usb()
    root.after(6000, auto_refresh_usb)
    root.mainloop()


if __name__ == "__main__":
    if "--cli" in sys.argv:
        sys.exit(main_cli(sys.argv[1:]))
    main_gui()
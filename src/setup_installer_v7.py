#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI-VOX3 组播发送端 —— 安装器（纯标准库）
=====================================================================================
PyInstaller --onefile 打包后，主程序 exe / 说明 / 启动 bat 作为数据文件内嵌。
运行时释放到目标目录（默认 %LOCALAPPDATA%\\AI-VOX3\\组播发送端_v1），
创建开始菜单 + 桌面快捷方式（用 WScript.Shell COM，零第三方依赖），
写 HKCU 卸载注册表项，并提供"卸载"能力。

命令：
  Setup.exe                    图形安装向导
  Setup.exe /S /D=C:\\Some\\Dir 静默安装（可选 /D 指定目录）
  Setup.exe /U                 静默卸载
"""
import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

APP_NAME = "AI-VOX3流媒体服务器_v7"
APP_TITLE = "AI-VOX3 多通道·多来源·多格式转发服务器 v7"
TX_EXE = "AI-VOX3流媒体服务器_v7.exe"
RX_EXE = "AI-VOX3音视频接收端_v3.exe"
EXE_NAME = TX_EXE  # 兼容旧引用
PAYLOAD = [TX_EXE, RX_EXE, "使用说明.txt", "安装ffmpeg到本目录.bat", "web_dashboard.html", "启动流媒体服务器.bat", "启动接收端.bat"]
DEFAULT_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
                           "AI-VOX3", "流媒体服务器_v7")
UNINST_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\AI-VOX3-MediaServer-v7"

try:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="replace")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="replace")
except Exception:
    pass


def resource_path(rel):
    """PyInstaller onefile 解包目录 或 源码目录。"""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "assets", rel) if os.path.isdir(os.path.join(base, "assets")) \
        else os.path.join(base, rel)


def _shortcut(path, target, workdir=None, desc=None, icon=None):
    """用 ctypes 直接调 COM (IShellLinkW) 创建 .lnk —— 零第三方依赖、零子进程。
    ★ 不用 PowerShell WScript.Shell：在 --noconsole 的 onefile 里起 PowerShell
      子进程会因句柄继承挂死（实测安装器卡住不退出），必须用进程内 COM。"""
    import uuid
    CLSID_ShellLink = uuid.UUID("{00021401-0000-0000-C000-000000000046}")
    IID_IShellLinkW = uuid.UUID("{000214F9-0000-0000-C000-000000000046}")
    IID_IPersistFile = uuid.UUID("{0000010B-0000-0000-C000-000000000046}")

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                    ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]

    def to_guid(u):
        b = u.bytes_le
        g = GUID()
        g.Data1 = int.from_bytes(b[0:4], "little")
        g.Data2 = int.from_bytes(b[4:6], "little")
        g.Data3 = int.from_bytes(b[6:8], "little")
        for i in range(8):
            g.Data4[i] = b[8 + i]
        return g

    ole32 = ctypes.windll.ole32
    ole32.CoInitialize(None)
    try:
        clsid, iid = to_guid(CLSID_ShellLink), to_guid(IID_IShellLinkW)
        p = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, 1,  # CLSCTX_INPROC_SERVER
                                    ctypes.byref(iid), ctypes.byref(p))
        if hr != 0 or not p.value:
            return False
        vt = ctypes.cast(p, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        HRESULT = ctypes.c_long

        def call(index, argtypes, *a):
            fn = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, *argtypes)(vt[index])
            return fn(p, *a)

        # IShellLinkW vtable 索引（IUnknown 0-2 之后）：
        # 3 GetPath, 4 GetIDList, 5 SetIDList, 6 GetDescription, 7 SetDescription,
        # 8 GetWorkingDirectory, 9 SetWorkingDirectory, 10 GetArguments, 11 SetArguments,
        # 12 GetHotkey, 13 SetHotkey, 14 GetShowCmd, 15 SetShowCmd,
        # 16 GetIconLocation, 17 SetIconLocation, 18 SetRelativePath, 19 Resolve, 20 SetPath
        call(7, (ctypes.c_wchar_p,), desc or APP_TITLE)          # SetDescription
        call(9, (ctypes.c_wchar_p,), workdir or os.path.dirname(target))  # SetWorkingDirectory
        call(11, (ctypes.c_wchar_p,), "")                        # SetArguments
        call(17, (ctypes.c_wchar_p, ctypes.c_int), icon or target, 0)  # SetIconLocation
        call(20, (ctypes.c_wchar_p,), target)                    # SetPath
        # QueryInterface -> IPersistFile
        iidp = to_guid(IID_IPersistFile)
        ppf = ctypes.c_void_p()
        fn_qi = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.POINTER(GUID),
                                   ctypes.POINTER(ctypes.c_void_p))(vt[0])
        if fn_qi(p, ctypes.byref(iidp), ctypes.byref(ppf)) != 0 or not ppf.value:
            return False
        pvt = ctypes.cast(ppf, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        # IPersistFile::Save 是索引 6（0-2 IUnknown, 3 GetClassID, 4 IsDirty, 5 Load, 6 Save）
        fn_save = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.c_wchar_p,
                                     ctypes.c_int)(pvt[6])
        hr = fn_save(ppf, path, 0)  # STGM_WRITEONLY? 0=STGM_READWRITE
        return hr == 0
    except Exception:
        return False
    finally:
        try:
            ole32.CoUninitialize()
        except Exception:
            pass


def shortcuts(install_dir, remove=False):
    """创建桌面 + 开始菜单快捷方式（发送端、接收端各一个）。"""
    desktop = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), "Desktop")
    start = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows",
                         "Start Menu", "Programs", APP_NAME)
    pair = [
        (TX_EXE, "AI-VOX3 转发服务器", "多通道 · 多来源 · 转发矩阵 · 多格式 · WEB/软件双管理"),
        (RX_EXE, "AI-VOX3 音视频接收端", "音视频 组播/单播接收 · 播放 + 录制"),
    ]
    targets = []
    for exe, label, _desc in pair:
        targets.append(os.path.join(desktop, label + ".lnk"))
        targets.append(os.path.join(start, label + ".lnk"))
    if remove:
        for p in targets:
            try:
                os.remove(p)
            except Exception:
                pass
        try:
            os.rmdir(start)
        except Exception:
            pass
        return
    os.makedirs(start, exist_ok=True)
    for exe, label, desc in pair:
        target = os.path.join(install_dir, exe)
        for p in (os.path.join(desktop, label + ".lnk"), os.path.join(start, label + ".lnk")):
            _shortcut(p, target, workdir=install_dir, desc=desc, icon=target)


def write_uninstall(install_dir):
    try:
        import winreg
        key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINST_KEY)
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_TITLE)
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, "7.0")
        winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, "AI-VOX3")
        winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, install_dir)
        uninst = os.path.join(install_dir, "卸载.exe")
        winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, f'"{uninst}"')
        winreg.SetValueEx(key, "QuietUninstallString", 0, winreg.REG_SZ, f'"{uninst}" /U')
        winreg.CloseKey(key)
    except Exception:
        pass


def remove_uninstall():
    try:
        import winreg
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINST_KEY)
    except Exception:
        pass


def do_install(install_dir, log=None):
    def out(m):
        if log:
            log(m)
        print(m)
    try:
        os.makedirs(install_dir, exist_ok=True)
        for rel in PAYLOAD:
            src = resource_path(rel)
            dst = os.path.join(install_dir, rel)
            if not os.path.exists(src):
                raise FileNotFoundError(f"缺少内嵌资源: {rel}")
            shutil.copy2(src, dst)
            out(f"  写入 {dst}")
        # 卸载器：把当前 Setup 复制一份到安装目录，/U 即卸载
        try:
            setup_dst = os.path.join(install_dir, "卸载.exe")
            if getattr(sys, "frozen", False):
                shutil.copy2(sys.executable, setup_dst)
        except Exception:
            pass
        shortcuts(install_dir)
        write_uninstall(install_dir)
        out("  创建快捷方式 + 注册卸载项")
        return True, install_dir
    except Exception as e:
        out(f"安装失败: {e}")
        return False, str(e)


def do_uninstall(log=None):
    def out(m):
        if log:
            log(m)
        print(m)
    install_dir = DEFAULT_DIR
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINST_KEY)
        v, _ = winreg.QueryValueEx(k, "InstallLocation")
        install_dir = v
        winreg.CloseKey(k)
    except Exception:
        pass
    shortcuts(install_dir, remove=True)
    remove_uninstall()
    # 自删：延迟到进程结束后由 cmd 删除目录（含自身）
    try:
        bat = os.path.join(tempfile.gettempdir(), "ai_vox3_uninst.bat")
        with open(bat, "w", encoding="gbk") as f:
            f.write('@echo off\r\n')
            f.write(f'timeout /t 2 /nobreak >nul\r\n')
            f.write(f'rmdir /s /q "{install_dir}"\r\n')
            f.write(f'del "%~f0"\r\n')
        subprocess.Popen(["cmd", "/c", bat], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=0x08000000)
    except Exception:
        try:
            shutil.rmtree(install_dir, ignore_errors=True)
        except Exception:
            pass
    out("已卸载")
    return True


def run_gui():
    import ui_theme as th
    root = tk.Tk()
    header, content = th.setup(root, APP_TITLE + " · 安装",
                               "SRS 架构 · 一次编码多路分发  ·  v3.0",
                               size="580x420", minsize=(560, 400))
    th.set_lamp(header, th.CYAN)
    # 安装向导不需要缩放
    root.resizable(False, False)
    v_dir = tk.StringVar(value=DEFAULT_DIR)
    v_log = tk.StringVar(value="准备安装。请确认目标目录后点『安装』。")

    f = th.card(content, "目标目录")
    f.pack(fill="x", pady=4)
    ttk.Entry(f, textvariable=v_dir, width=48).pack(side="left", padx=(4, 4), pady=6)
    ttk.Button(f, text="浏览…", width=8, command=lambda: v_dir.set(
        filedialog.askdirectory(initialdir=v_dir.get()) or v_dir.get())).pack(side="left", padx=4)

    lbl = ttk.Label(content, textvariable=v_log, style="Muted.TLabel", justify="left", wraplength=520)
    lbl.pack(fill="x", padx=4, pady=8)

    btns = tk.Frame(content, bg=th.BG)
    btns.pack(side="bottom", pady=12)
    btn_inst = ttk.Button(btns, text="安装", style="Accent.TButton")
    btn_inst.pack(side="left", padx=6)
    btn_un = ttk.Button(btns, text="卸载", style="Danger.TButton",
                        command=lambda: (do_uninstall(v_log.set), messagebox.showinfo(APP_TITLE, "已卸载")))
    btn_un.pack(side="left", padx=6)
    ttk.Button(btns, text="退出", command=root.destroy).pack(side="left", padx=6)

    def install():
        btn_inst.config(state="disabled")
        ok, info = do_install(v_dir.get().strip(), v_log.set)
        btn_inst.config(state="normal")
        if ok:
            messagebox.showinfo(APP_TITLE, f"安装完成！\n\n目录：{info}\n\n桌面与开始菜单已生成快捷方式。")
            root.destroy()
        else:
            messagebox.showerror(APP_TITLE, f"安装失败：\n{info}")

    btn_inst.config(command=install)
    root.mainloop()


def _logline(m):
    try:
        with open(os.path.join(tempfile.gettempdir(), "ai_vox3_setup.log"), "a", encoding="utf-8") as f:
            f.write(str(m) + "\n")
    except Exception:
        pass


def main():
    args = sys.argv[1:]
    _logline("argv=" + repr(args))
    target = DEFAULT_DIR
    # 同时支持 /D=C:\path 与 /D C:\path 两种写法（大小写不敏感）
    for i, a in enumerate(args):
        u = a.upper()
        if u.startswith("/D="):
            target = a[3:]
        elif u == "/D" and i + 1 < len(args):
            target = args[i + 1]
    if any(a.upper() == "/U" for a in args):
        return 0 if do_uninstall() else 1
    if any(a.upper() == "/S" for a in args):
        try:
            ok, info = do_install(target)
        except Exception as e:
            _logline("FATAL: " + repr(e))
            print("[安装] 失败:", e)
            return 1
        _logline(f"install ok={ok} info={info}")
        print("[安装] " + ("完成: " + str(info) if ok else "失败: " + str(info)))
        return 0 if ok else 1
    run_gui()
    return 0


if __name__ == "__main__":
    sys.exit(main())

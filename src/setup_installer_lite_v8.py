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
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

APP_NAME = "AI-VOX3流媒体服务器"
APP_TITLE = "AI-VOX3 流媒体服务器 v10.3"
TX_EXE = "AI-VOX3流媒体服务器_v10.3.0.exe"
RX_EXE = "AI-VOX3音视频接收端_v3.exe"
TESTER_EXE = "AI-VOX3拉流测试客户端_v10.2.0.exe"
EXE_NAME = TX_EXE  # 兼容旧引用
# 安装清单：全部内嵌在安装包内，换机安装不依赖联网下载、不依赖目机已装 ffmpeg。
# ffmpeg.exe  是出流关键依赖（拉流/转封装/编码全靠它），缺少时通道必然启动失败。
# ffplay.exe  是本地全帧率预览依赖（「▶ 用 ffplay / VLC 播放」按钮），
#             v10.3 起一并内嵌，避免换机后点播放弹「未找到 ffplay / VLC」。
PAYLOAD = [TX_EXE, RX_EXE, TESTER_EXE, "ffmpeg.exe", "ffplay.exe",
           "使用说明.txt",
           "web_dashboard.html", "启动流媒体服务器.bat", "启动接收端.bat",
           "启动拉流测试客户端.bat", "安装ffmpeg到本目录.bat"]
DEFAULT_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
                           "AI-VOX3", "流媒体服务器")
UNINST_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\AI-VOX3-MediaServer-v10"
DISPLAY_VERSION = "10.3.0"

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
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, DISPLAY_VERSION)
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


def _free_mb(path):
    """目标盘可用空间（MB）；拿不到返回 -1（不做拦截）。"""
    try:
        import shutil as _sh
        return int(_sh.disk_usage(path).free / 1048576)
    except Exception:
        try:
            p = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
            free = ctypes.c_ulonglong(0)
            ctypes.windll.kernel32.GetDiskFreeSpaceExW(
                ctypes.c_wchar_p(p), None, None, ctypes.byref(free))
            return int(free.value / 1048576)
        except Exception:
            return -1


def _payload_bytes():
    total = 0
    for rel in PAYLOAD:
        try:
            total += os.path.getsize(resource_path(rel))
        except Exception:
            pass
    return total


def _probe_bin(path, token, label, detail):
    """跑 `xxx -version` 校验二进制能否启动（杀软拦截/文件截断都会在这里暴露）。"""
    if not os.path.isfile(path):
        detail.append("未找到 %s（%s）" % (os.path.basename(path), label))
        return False
    try:
        r = subprocess.run([path, "-version"], stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=20,
                           creationflags=0x08000000)
        if r.returncode == 0 and token in r.stdout:
            first = r.stdout.split(b"\n")[0].decode("utf-8", "replace").strip()
            detail.append("%s 可用: %s" % (os.path.basename(path), first[:80]))
            return True
        detail.append("%s 无法运行（可能被杀软拦截或文件损坏）" % os.path.basename(path))
        return False
    except Exception as e:
        detail.append("%s 自检异常: %s" % (os.path.basename(path), e))
        return False


def verify_install(install_dir):
    """安装后自检：关键文件是否到齐、ffmpeg / ffplay 能否运行。返回 (ok, 明细列表)。"""
    detail = []
    ok = True
    for rel in PAYLOAD:
        p = os.path.join(install_dir, rel)
        if not os.path.isfile(p):
            detail.append("缺失: " + rel)
            ok = False
    # ffmpeg：出流必需
    if not _probe_bin(os.path.join(install_dir, "ffmpeg.exe"),
                      b"ffmpeg version", "拉流/转封装会失败", detail):
        ok = False
    # ffplay：本地预览必需（v10.3 起内嵌）
    if not _probe_bin(os.path.join(install_dir, "ffplay.exe"),
                      b"ffplay version", "本地播放按钮不可用", detail):
        ok = False
    return ok, detail


def do_install(install_dir, log=None):
    def out(m):
        if log:
            log(m)
        print(m)
    try:
        # ---- 安装前检查：换机安装最常见的三类失败都在这里提前拦住并给出可读原因
        if not install_dir:
            raise ValueError("安装目录不能为空")
        need = _payload_bytes()
        free = _free_mb(os.path.dirname(os.path.abspath(install_dir)) or install_dir)
        if free >= 0 and free * 1048576 < need + 100 * 1048576:
            raise OSError("目标磁盘空间不足：需要约 %d MB，可用 %d MB"
                          % ((need // 1048576) + 100, free))
        try:
            os.makedirs(install_dir, exist_ok=True)
        except PermissionError:
            raise PermissionError("没有写入权限：%s\n请换一个目录（如 D 盘），或以管理员身份运行"
                                  % install_dir)
        except OSError as e:
            raise OSError("无法创建目录 %s：%s" % (install_dir, e))
        # 写权限探测：Program Files 等受保护目录在此提前失败，避免装到一半报错
        probe = os.path.join(install_dir, ".write_test")
        try:
            with open(probe, "wb") as f:
                f.write(b"ok")
            os.remove(probe)
        except Exception:
            raise PermissionError("安装目录不可写：%s\n请换到用户目录或 D 盘" % install_dir)

        for rel in PAYLOAD:
            src = resource_path(rel)
            dst = os.path.join(install_dir, rel)
            if not os.path.exists(src):
                raise FileNotFoundError("安装包缺少内嵌资源: %s\n请重新获取完整安装包" % rel)
            try:
                shutil.copy2(src, dst)
            except PermissionError:
                raise PermissionError("写入被拒绝：%s\n该文件可能正在运行，请先退出程序再安装" % dst)
            except OSError as e:
                raise OSError("复制失败 %s：%s" % (rel, e))
            out("  写入 %s (%.1f MB)" % (dst, os.path.getsize(dst) / 1048576.0))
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
        ok, detail = verify_install(install_dir)
        for d in detail:
            out("  " + d)
        try:
            with open(os.path.join(install_dir, "安装日志.txt"), "w", encoding="utf-8") as f:
                f.write(APP_TITLE + " " + DISPLAY_VERSION + "\n")
                f.write("安装目录: " + install_dir + "\n")
                for d in detail:
                    f.write(d + "\n")
        except Exception:
            pass
        if not ok:
            return False, "安装完成但自检未通过：\n" + "\n".join(detail)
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
    # 卸载只删本产品安装清单里的文件，绝不整目录 rmdir：
    # 用户可能把配置/录像放在安装目录，整目录删除会造成不可逆数据丢失。
    for rel in list(PAYLOAD):
        p = os.path.join(install_dir, rel)
        try:
            if os.path.isfile(p):
                os.remove(p)
        except Exception:
            pass
    # 卸载器自身正在运行，无法直接删除。做法：
    #   1) 把运行中的「卸载.exe」改名成 ASCII 名 uninst_tmp.exe（Windows 允许重命名运行中的镜像）；
    #   2) 用一个全 ASCII 的批处理延时删除它。
    # 为什么不用中文文件名直接删：bat 按系统 OEM 代码页解析，非 936 环境下中文文件名
    # 会被解析成乱码，del 静默失败 → 实测残留 137MB 的「卸载.exe」。
    # 为什么不用 timeout 延时：CREATE_NO_WINDOW 下没有控制台标准输入，timeout 直接报错。
    ran = False
    try:
        self_exe = sys.executable if getattr(sys, "frozen", False) else ""
        tmp_exe = os.path.join(install_dir, "uninst_tmp.exe")
        renamed = False
        # 只有「正在运行的这份 exe 就在安装目录里」时才需要自改名删除。
        # 用户也可能直接双击当初下载的安装包再点卸载，那份在下载目录：
        # 早期实现无脑 os.replace(sys.executable, ...) 会把用户的安装包搬走，
        # 实测连构建产物都会被吃掉 —— 这里必须按位置区分。
        in_install_dir = bool(self_exe) and os.path.normcase(
            os.path.dirname(os.path.abspath(self_exe))) == os.path.normcase(
            os.path.abspath(install_dir))
        if in_install_dir and os.path.isfile(self_exe):
            try:
                if os.path.exists(tmp_exe):
                    try:
                        os.remove(tmp_exe)
                    except Exception:
                        pass
                os.replace(self_exe, tmp_exe)   # 运行中的 exe 允许改名
                renamed = True
            except Exception:
                renamed = False
        else:
            # 外部入口：安装目录里的「卸载.exe」没在运行，可直接删除
            try:
                stale = os.path.join(install_dir, "卸载.exe")
                if os.path.isfile(stale):
                    os.remove(stale)
            except Exception:
                pass
        bat = os.path.join(install_dir, "_uninst.bat")
        with open(bat, "w", encoding="ascii", errors="ignore", newline="") as f:
            f.write("@echo off\r\n")
            f.write("set /a n=0\r\n")
            f.write(":retry\r\n")
            if renamed:
                f.write('del /f /q "%~dp0uninst_tmp.exe" >nul 2>nul\r\n')
                # onefile 退出时要先清理 _MEI 解包目录，镜像锁可能持续数秒，
                # 单次 del 会撞上共享冲突。改为重试，最多约 40 秒。
                f.write('if not exist "%~dp0uninst_tmp.exe" goto done\r\n')
            else:
                f.write("goto done\r\n")
            f.write("ping -n 2 127.0.0.1 >nul\r\n")
            f.write("set /a n+=1\r\n")
            f.write("if %n% lss 20 goto retry\r\n")
            f.write(":done\r\n")
            f.write('del /f /q "%~f0" >nul 2>nul\r\n')
            f.write('rmdir "%~dp0." >nul 2>nul\r\n')
        subprocess.Popen(["cmd", "/c", bat], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=0x08000000)
        ran = True
    except Exception:
        pass
    try:
        os.rmdir(install_dir)  # 仅当目录已空时才成功，非空则保留用户资料
    except Exception:
        pass
    out("已卸载" if ran else "已卸载（卸载器文件将在几秒后自动清除，也可手动删除）")
    return True


def run_gui():
    import ui_theme as th
    root = tk.Tk()
    header, content = th.setup(root, APP_TITLE + " · 安装",
                               "内嵌 ffmpeg + ffplay · 免联网 · 换机直装  ·  v10.3",
                               size="580x440", minsize=(560, 420))
    th.set_lamp(header, th.CYAN)
    # 安装向导不需要缩放
    root.resizable(False, False)
    v_dir = tk.StringVar(value=DEFAULT_DIR)
    v_log = tk.StringVar(value="准备安装。ffmpeg / ffplay 均已内嵌（约 450MB），无需联网。")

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
        # 内嵌 ffmpeg+ffplay 后安装要写 450MB+，同步执行会把界面卡成「无响应」，
        # 用户容易以为装崩了。放后台线程 + 主线程轮询回填结果。
        target = v_dir.get().strip()
        btn_inst.config(state="disabled")
        v_log.set("正在安装（内嵌 ffmpeg + ffplay 约 450MB，请稍候，勿关闭窗口）…")
        box = {}
        msgs = []          # 后台线程追加，主线程只读最后一条做进度显示

        def work():
            try:
                box["r"] = do_install(target, msgs.append)
            except Exception as e:
                box["r"] = (False, str(e))

        t = threading.Thread(target=work, daemon=True)
        t.start()

        def poll():
            if msgs:                       # 进度：显示后台正在写哪个文件
                v_log.set(str(msgs[-1]))
                del msgs[:-1]
            if t.is_alive():
                root.after(300, poll)
                return
            ok, info = box.get("r", (False, "未知错误"))
            btn_inst.config(state="normal")
            if ok:
                v_log.set("安装完成：" + str(info))
                if messagebox.askyesno(APP_TITLE,
                                       "安装完成！\n\n目录：%s\n\n是否立即启动 AI-VOX3 流媒体服务器？"
                                       % info):
                    try:
                        exe = os.path.join(str(info), TX_EXE)
                        subprocess.Popen([exe], cwd=str(info),
                                         creationflags=0x08000000)
                    except Exception as e:
                        messagebox.showwarning(APP_TITLE, "启动失败：%s\n请用桌面快捷方式启动" % e)
                root.destroy()
            else:
                v_log.set("安装失败：" + str(info))
                messagebox.showerror(APP_TITLE, "安装失败：\n%s" % info)

        root.after(300, poll)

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

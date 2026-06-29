# -*- coding: utf-8 -*-
"""
PNG 转 TTF/OTF 字体库工具
=========================

把一个目录里"一字一图"的 PNG（文件名即该字，如 都.png）批量转换成字体。
- 严格单字：文件名去扩展名后必须正好是 1 个 CJK 汉字才采用。
- 矢量化：取 alpha 通道二值掩码，用 potracer 描成平滑贝塞尔轮廓。
- 同时导出 TTF（glyf，三次转二次）和 OTF（CFF，三次曲线）。
- 没用上的（被忽略的）文件移动到单独目录。
- tkinter GUI。

依赖：potracer, fonttools, Pillow, numpy
    pip install potracer fonttools Pillow numpy

注意：potracer 的 Bitmap 包装类对 0/255 之外的数据有 bug（会把整图当成实心），
所以本工具直接调用底层 bm_to_pathlist/process_path，自己控制位图极性。
"""

import os
import re
import sys
import json
import shutil
import threading
import unicodedata

import numpy as np
from PIL import Image

# ---- potracer 底层（绕开有 bug 的 Bitmap 包装类）----
import potrace.potrace as _pt

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.boundsPen import ControlBoundsPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.t2CharStringPen import T2CharStringPen


# ============================================================
#  纯函数：分类、位图、描边、坐标
# ============================================================

# CJK 码位区间（含扩展区与兼容区）
_CJK_RANGES = (
    (0x3400, 0x4DBF),    # 扩展A
    (0x4E00, 0x9FFF),    # 基本区
    (0xF900, 0xFAFF),    # 兼容区
    (0x20000, 0x2A6DF),  # 扩展B
    (0x2A700, 0x2EBEF),  # 扩展C/D/E/F
    (0x2F800, 0x2FA1F),  # 兼容补充
    (0x30000, 0x3134F),  # 扩展G
)


def is_cjk_char(ch):
    """单个字符是否为 CJK 汉字。"""
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _CJK_RANGES)


def is_single_cjk(s):
    """字符串是否正好是 1 个 CJK 汉字。"""
    return len(s) == 1 and is_cjk_char(s)


def classify_filename(filename):
    """
    严格单字判定。去掉扩展名后若正好是 1 个 CJK 汉字，返回该字；否则返回 None。
    不做任何清洗（前缀/零宽字符/(2) 等一律视为非单字）。
    """
    stem = os.path.splitext(os.path.basename(filename))[0]
    if is_single_cjk(stem):
        return stem
    return None


def load_glyph_bitmap(path, threshold=128):
    """
    读取 PNG，返回二值掩码 ndarray(bool)，True = 笔画（ink）。
    优先用 alpha 通道；若图片无 alpha（全不透明），则用灰度暗色判定。
    """
    im = Image.open(path)
    if "A" in im.getbands():
        a = np.array(im.convert("RGBA"))[:, :, 3]
        return a >= threshold
    g = np.array(im.convert("L"))
    return g <= (255 - threshold)  # 暗像素为笔画


def trace_bitmap(mask, turdsize=2, alphamax=1.0, opttolerance=0.2):
    """
    用 potracer 底层把二值掩码描成轮廓。mask: 2D bool，True=ink。
    返回 potrace.potrace.Path（Curve 列表，含外轮廓与内孔，各自带 sign）。
    绕开 Bitmap 包装类的 bug：直接喂 0/1 位图给 bm_to_pathlist。
    """
    data = mask.astype(np.uint32)
    bm = np.pad(data, [(0, 1), (0, 1)], mode="constant")
    plist = _pt.bm_to_pathlist(
        bm, turdsize=turdsize, turnpolicy=_pt.POTRACE_TURNPOLICY_MINORITY
    )
    _pt.process_path(
        plist, alphamax=alphamax, opticurve=True, opttolerance=opttolerance
    )
    return _pt.Path(plist)


def draw_contours(pen, path, height, scale, descent):
    """
    把 potrace 轮廓画进 fontTools 笔（cubic）。
    坐标变换：font_x = px*scale; font_y = (height - py)*scale - descent。
    （图片 y 向下，字体 y 向上，故翻转；下移 descent 留出下伸部。）
    返回画出的轮廓数。
    """
    def tx(p):
        return (p.x * scale, (height - p.y) * scale - descent)

    drawn = 0
    for curve in path:
        if not len(curve.segments):
            continue
        pen.moveTo(tx(curve.start_point))
        for seg in curve.segments:
            if seg.is_corner:
                pen.lineTo(tx(seg.c))
                pen.lineTo(tx(seg.end_point))
            else:
                pen.curveTo(tx(seg.c1), tx(seg.c2), tx(seg.end_point))
        pen.closePath()
        drawn += 1
    return drawn


# ============================================================
#  字形构建
# ============================================================

UPM = 1000
ASCENT = 880
DESCENT = 120  # 正数；实际写入 hhea 时取负


def glyph_name_for(cp):
    """码位 -> 字形名。"""
    return "uni%04X" % cp if cp <= 0xFFFF else "u%05X" % cp


def sanitize_ps_name(s):
    """PostScript 名不允许空格及 ()<>[]{}/% 等字符，去除之。"""
    s = re.sub(r"[\x00-\x20\x7f()<>\[\]{}/%]", "", s or "")
    return s or "Font"


def build_glyph_records(char_to_path, img_height, log=None):
    """
    把 {字符: potrace.Path} 转成每个字形的 RecordingPen（cubic，已变换坐标）。
    返回 {字符: RecordingPen}；空轮廓的字符会被跳过并记日志。
    """
    scale = UPM / float(img_height)
    records = {}
    for ch, path in char_to_path.items():
        rec = RecordingPen()
        n = draw_contours(rec, path, img_height, scale, DESCENT)
        if n == 0:
            if log:
                log("跳过空白字形：%s" % ch)
            continue
        records[ch] = rec
    return records


def _empty_glyph_tt():
    pen = TTGlyphPen(None)
    return pen.glyph()


def build_fonts(char_to_record, out_dir, base_name, family, ascii_psname,
                version="1.000", make_ttf=True, make_otf=True, log=None):
    """
    用 RecordingPen 记录构建 TTF / OTF。char_to_record: {字符: RecordingPen}。
    返回写出的文件路径列表。
    """
    os.makedirs(out_dir, exist_ok=True)
    chars = sorted(char_to_record.keys(), key=ord)

    ps_clean = sanitize_ps_name(ascii_psname)  # 合法 PostScript 名（无空格）
    ps_display = (ascii_psname or ps_clean).strip()  # 显示用（可含空格）

    glyph_order = [".notdef", "space"] + [glyph_name_for(ord(c)) for c in chars]
    cmap = {0x20: "space"}
    for c in chars:
        cmap[ord(c)] = glyph_name_for(ord(c))

    # 横向度量：全角前进宽度 = UPM
    def lsb_of(rec):
        bp = ControlBoundsPen(None)
        rec.replay(bp)
        return int(bp.bounds[0]) if bp.bounds else 0

    name_strings = dict(
        familyName=family,
        styleName="Regular",
        uniqueFontIdentifier="%s;Regular;%s" % (ps_clean, version),
        fullName=family,
        psName="%s-Regular" % ps_clean,
        version="Version %s" % version,
    )

    written = []

    # ---------- TTF ----------
    if make_ttf:
        if log:
            log("构建 TTF（glyf，三次→二次）…")
        glyphs = {".notdef": _empty_glyph_tt(), "space": _empty_glyph_tt()}
        metrics = {".notdef": (UPM, 0), "space": (UPM, 0)}
        for c in chars:
            rec = char_to_record[c]
            pen = TTGlyphPen(None)
            rec.replay(Cu2QuPen(pen, max_err=1.0, reverse_direction=False))
            name = glyph_name_for(ord(c))
            glyphs[name] = pen.glyph()
            metrics[name] = (UPM, lsb_of(rec))

        fb = FontBuilder(UPM, isTTF=True)
        fb.setupGlyphOrder(glyph_order)
        fb.setupCharacterMap(cmap)
        fb.setupGlyf(glyphs)
        fb.setupHorizontalMetrics(metrics)
        fb.setupHorizontalHeader(ascent=ASCENT, descent=-DESCENT)
        fb.setupNameTable(name_strings)
        fb.setupOS2(sTypoAscender=ASCENT, sTypoDescender=-DESCENT,
                    usWinAscent=ASCENT, usWinDescent=DESCENT)
        fb.setupPost()
        path = os.path.join(out_dir, base_name + ".ttf")
        fb.font.save(path)
        written.append(path)
        if log:
            log("已保存 %s" % path)

    # ---------- OTF ----------
    if make_otf:
        if log:
            log("构建 OTF（CFF，三次曲线）…")
        charstrings = {}
        metrics = {".notdef": (UPM, 0), "space": (UPM, 0)}
        # .notdef / space 空字形
        for nm in (".notdef", "space"):
            p = T2CharStringPen(UPM, None)
            p.moveTo((0, 0))
            p.closePath()
            charstrings[nm] = p.getCharString()
        for c in chars:
            rec = char_to_record[c]
            p = T2CharStringPen(UPM, None)
            rec.replay(p)
            name = glyph_name_for(ord(c))
            charstrings[name] = p.getCharString()
            metrics[name] = (UPM, lsb_of(rec))

        fb = FontBuilder(UPM, isTTF=False)
        fb.setupGlyphOrder(glyph_order)
        fb.setupCharacterMap(cmap)
        fb.setupCFF(
            "%s-Regular" % ps_clean,
            {"FullName": ps_display, "FamilyName": ps_display,
             "Weight": "Regular", "version": version},
            charstrings, {},
        )
        fb.setupHorizontalMetrics(metrics)
        fb.setupHorizontalHeader(ascent=ASCENT, descent=-DESCENT)
        fb.setupNameTable(name_strings)
        fb.setupOS2(sTypoAscender=ASCENT, sTypoDescender=-DESCENT,
                    usWinAscent=ASCENT, usWinDescent=DESCENT)
        fb.setupPost()
        path = os.path.join(out_dir, base_name + ".otf")
        fb.font.save(path)
        written.append(path)
        if log:
            log("已保存 %s" % path)

    return written


# ============================================================
#  高层流程
# ============================================================

def scan_directory(input_dir):
    """扫描目录，返回 (used, ignored)：used=[(字符,路径)], ignored=[路径]。"""
    used, ignored = [], []
    seen = set()
    for fn in sorted(os.listdir(input_dir)):
        full = os.path.join(input_dir, fn)
        if not os.path.isfile(full):
            continue
        if not fn.lower().endswith(".png"):
            ignored.append(full)
            continue
        ch = classify_filename(fn)
        if ch is None:
            ignored.append(full)
        elif ch in seen:
            ignored.append(full)  # 重名：保留先出现的，其余忽略
        else:
            seen.add(ch)
            used.append((ch, full))
    return used, ignored


def move_files(paths, dest_dir, log=None):
    """把文件移动到 dest_dir（重名自动加序号）。返回移动数。"""
    if not paths:
        return 0
    os.makedirs(dest_dir, exist_ok=True)
    moved = 0
    for src in paths:
        base = os.path.basename(src)
        dst = os.path.join(dest_dir, base)
        if os.path.exists(dst):
            stem, ext = os.path.splitext(base)
            i = 1
            while os.path.exists(dst):
                dst = os.path.join(dest_dir, "%s_%d%s" % (stem, i, ext))
                i += 1
        try:
            shutil.move(src, dst)
            moved += 1
        except OSError as e:
            if log:
                log("移动失败 %s：%s" % (base, e))
    return moved


def run_conversion(input_dir, out_dir, base_name, family, ascii_psname,
                   version="1.000", make_ttf=True, make_otf=True,
                   move_unused=True, unused_dir=None,
                   turdsize=2, progress=None, log=None):
    """
    完整流程：扫描 -> 描边 -> 构建字体 -> 移动未使用文件。
    progress(done, total)；log(str)。返回结果 dict。
    """
    def _log(m):
        if log:
            log(m)

    used, ignored = scan_directory(input_dir)
    total = len(used)
    _log("扫描完成：可用单字 %d，忽略 %d。" % (total, len(ignored)))
    if total == 0:
        raise RuntimeError("没有找到任何符合『单字.png』规则的图片。")

    img_height = None
    char_to_path = {}
    for i, (ch, full) in enumerate(used):
        try:
            mask = load_glyph_bitmap(full)
            if img_height is None:
                img_height = mask.shape[0]
            char_to_path[ch] = trace_bitmap(mask, turdsize=turdsize)
        except Exception as e:
            _log("描边失败 %s：%s" % (ch, e))
        if progress:
            progress(i + 1, total)

    records = build_glyph_records(char_to_path, img_height, log=_log)
    _log("有效字形 %d 个，开始组装字体…" % len(records))

    written = build_fonts(records, out_dir, base_name, family, ascii_psname,
                          version=version, make_ttf=make_ttf,
                          make_otf=make_otf, log=_log)

    moved = 0
    if move_unused and ignored:
        if unused_dir is None:
            unused_dir = os.path.join(
                os.path.dirname(os.path.abspath(input_dir)),
                os.path.basename(os.path.abspath(input_dir)) + "_未使用图片",
            )
        moved = move_files(ignored, unused_dir, log=_log)
        _log("已移动未使用文件 %d 个 -> %s" % (moved, unused_dir))

    return dict(used=total, ignored=len(ignored), glyphs=len(records),
                files=written, moved=moved)


# ============================================================
#  配置记忆
# ============================================================

CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".png2font_config.json")
COPYRIGHT_TEXT = "速光网络软件开发  suguang.cc   抖音号：dubaishun12"


def load_config():
    """读取上次使用的设置；失败则返回空字典。"""
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg):
    """保存设置以便下次记忆；失败则静默忽略。"""
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def center_window(win, w, h):
    """把窗口居中到屏幕。"""
    win.update_idletasks()
    sw = win.winfo_screenwidth()
    sh = win.winfo_screenheight()
    x = max(0, (sw - w) // 2)
    y = max(0, (sh - h) // 2)
    win.geometry("%dx%d+%d+%d" % (w, h, x, y))


# ============================================================
#  GUI
# ============================================================

def launch_gui():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, scrolledtext

    cfg = load_config()

    root = tk.Tk()
    root.title("图片PNG 转 TTF/OTF 字体库生成")
    center_window(root, 720, 680)

    pad = dict(padx=8, pady=4)
    frm = ttk.Frame(root, padding=10)
    frm.pack(fill="both", expand=True)

    def row(label, default=""):
        f = ttk.Frame(frm)
        f.pack(fill="x", **pad)
        ttk.Label(f, text=label, width=14).pack(side="left")
        var = tk.StringVar(value=default)
        e = ttk.Entry(f, textvariable=var)
        e.pack(side="left", fill="x", expand=True)
        return f, var, e

    # 默认当前目录；若有记忆则用上次的设置
    cwd = os.getcwd()
    default_in = cfg.get("input_dir") or cwd
    default_out = cfg.get("output_dir") or cwd

    f_in, v_in, _ = row("PNG 输入目录", default_in)
    ttk.Button(f_in, text="浏览",
               command=lambda: _pick_dir(v_in)).pack(side="left", padx=4)

    f_out, v_out, _ = row("输出目录", default_out)
    ttk.Button(f_out, text="浏览",
               command=lambda: _pick_dir(v_out)).pack(side="left", padx=4)

    _, v_base, _ = row("字体文件名", cfg.get("base_name", "都本基字体库"))
    _, v_family, _ = row("字体家族名", cfg.get("family", "都本基字体库"))
    _, v_ps, _ = row("英文PS名(ASCII)", cfg.get("ps_name", "Du Benji Typeface Library"))
    _, v_ver, _ = row("版本号", cfg.get("version", "1.000"))

    opt = ttk.Frame(frm)
    opt.pack(fill="x", **pad)
    v_ttf = tk.BooleanVar(value=True)
    v_otf = tk.BooleanVar(value=True)
    v_move = tk.BooleanVar(value=True)
    ttk.Checkbutton(opt, text="生成 TTF", variable=v_ttf).pack(side="left", padx=6)
    ttk.Checkbutton(opt, text="生成 OTF", variable=v_otf).pack(side="left", padx=6)
    ttk.Checkbutton(opt, text="移动未使用文件", variable=v_move).pack(side="left", padx=6)
    ttk.Label(opt, text="去噪阈值").pack(side="left", padx=(16, 2))
    v_turd = tk.StringVar(value=str(cfg.get("turdsize", "0")))
    ttk.Entry(opt, textvariable=v_turd, width=5).pack(side="left")

    btns = ttk.Frame(frm)
    btns.pack(fill="x", **pad)
    btn_scan = ttk.Button(btns, text="① 扫描预览")
    btn_run = ttk.Button(btns, text="② 开始生成")
    btn_scan.pack(side="left", padx=6)
    btn_run.pack(side="left", padx=6)

    prog = ttk.Progressbar(frm, mode="determinate")
    prog.pack(fill="x", **pad)

    # 版权页脚（固定在底部）
    footer = ttk.Label(frm, text=COPYRIGHT_TEXT, anchor="center",
                       foreground="#888888")
    footer.pack(side="bottom", fill="x", pady=(6, 0))
    ttk.Separator(frm, orient="horizontal").pack(side="bottom", fill="x")

    logbox = scrolledtext.ScrolledText(frm, height=16)
    logbox.pack(fill="both", expand=True, **pad)

    def _pick_dir(var):
        d = filedialog.askdirectory(initialdir=var.get() or cwd)
        if d:
            var.set(d)

    def log(msg):
        logbox.insert("end", msg + "\n")
        logbox.see("end")
        root.update_idletasks()

    def set_busy(b):
        state = "disabled" if b else "normal"
        btn_scan.config(state=state)
        btn_run.config(state=state)

    def on_scan():
        try:
            used, ignored = scan_directory(v_in.get())
            log("=" * 40)
            log("可用单字：%d 个" % len(used))
            log("将忽略：%d 个文件" % len(ignored))
            sample = "，".join(ch for ch, _ in used[:30])
            log("样例：%s …" % sample)
        except Exception as e:
            messagebox.showerror("出错", str(e))

    def worker():
        try:
            def progress(done, total):
                prog["maximum"] = total
                prog["value"] = done
                root.update_idletasks()

            try:
                turd = int(v_turd.get())
            except ValueError:
                turd = 2

            res = run_conversion(
                v_in.get(), v_out.get(), v_base.get().strip(),
                v_family.get().strip(), v_ps.get().strip(),
                version=v_ver.get().strip() or "1.000",
                make_ttf=v_ttf.get(), make_otf=v_otf.get(),
                move_unused=v_move.get(), turdsize=turd,
                progress=progress, log=log,
            )
            log("=" * 40)
            log("完成！有效字形 %d，输出文件：" % res["glyphs"])
            for p in res["files"]:
                log("   " + p)
            messagebox.showinfo("完成", "成功生成 %d 个字形。" % res["glyphs"])
        except Exception as e:
            log("错误：%s" % e)
            messagebox.showerror("出错", str(e))
        finally:
            set_busy(False)

    def remember():
        save_config(dict(
            input_dir=v_in.get(), output_dir=v_out.get(),
            base_name=v_base.get(), family=v_family.get(),
            ps_name=v_ps.get(), version=v_ver.get(),
            turdsize=v_turd.get(),
        ))

    def on_run():
        if not v_ttf.get() and not v_otf.get():
            messagebox.showwarning("提示", "请至少勾选一种输出格式。")
            return
        remember()
        set_busy(True)
        logbox.delete("1.0", "end")
        threading.Thread(target=worker, daemon=True).start()

    btn_scan.config(command=on_scan)
    btn_run.config(command=on_run)

    def on_close():
        remember()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()


def _run_selftest():
    """无界面自检：合成一个带孔字形，构建 TTF/OTF 并读回校验。
    结果写入 %TEMP%/png2font_selftest.txt，退出码 0=成功。"""
    import tempfile
    out = os.path.join(tempfile.gettempdir(), "png2font_selftest.txt")
    try:
        mask = np.zeros((100, 100), dtype=bool)
        mask[20:80, 20:80] = True
        mask[40:60, 40:60] = False  # 内孔
        path = trace_bitmap(mask, turdsize=2)
        recs = build_glyph_records({"口": path}, 100)
        d = tempfile.mkdtemp()
        files = build_fonts(recs, d, "selftest", "自检字体", "SelfTest")
        from fontTools.ttLib import TTFont
        ncurves = len(list(path))
        details = []
        for f in files:
            ft = TTFont(f)
            ok = ord("口") in ft.getBestCmap()
            details.append("%s cmap_ok=%s" % (os.path.basename(f), ok))
        with open(out, "w", encoding="utf-8") as fh:
            fh.write("OK contours=%d files=%d\n%s\n"
                     % (ncurves, len(files), "\n".join(details)))
        sys.exit(0)
    except Exception as e:
        with open(out, "w", encoding="utf-8") as fh:
            fh.write("FAIL: %r\n" % e)
        sys.exit(1)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "selftest":
        _run_selftest()
    else:
        launch_gui()

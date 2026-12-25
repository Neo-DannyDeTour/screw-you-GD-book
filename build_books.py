#!/usr/bin/env python3
"""Multi-format build pipeline for 'Хамский Гейм-Дизайн'.

Generates 10 editions into dist/ from single LaTeX source (main.tex + chapters/*.tex)
without modifying original high-resolution images in pictures/:
  - 6 PDFs via xelatex: A4 Light (hi-res), A4 Dark, A5 Light, A5 Dark,
    A5 Dyslexia Light, A5 Dyslexia Dark
  - 4 Reflowable e-books via HTML5 + Calibre ebook-convert: EPUB, FB2, AZW3, MOBI
"""

from __future__ import annotations

import argparse
import html
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
PICTURES_RAW = ROOT / "pictures"
BUILD_DIR = ROOT / "build"
PICTURES_DIGITAL = BUILD_DIR / "pictures_digital"
EBOOK_WORK = BUILD_DIR / "ebook"
PICTURES_EBOOK = EBOOK_WORK / "pictures_ebook"
STAGE_HIRES = BUILD_DIR / "stage_hires"
STAGE_DIGITAL = BUILD_DIR / "stage_digital"
DIST_DIR = ROOT / "dist"
EPUB_CSS = ROOT / "build_assets" / "epub.css"

BOOK_TITLE = "Хамский Гейм-Дизайн"
BOOK_AUTHOR = "DannyDeTour"
BOOK_LANG = "ru"


@dataclass(frozen=True)
class PdfVariant:
    key: str
    filename: str
    size: str       # a4 | a5
    theme: str      # light | dark
    dyslexia: int   # 0 | 1
    hires: bool     # True -> raw pictures/, False -> build/pictures_digital/


PDF_VARIANTS: list[PdfVariant] = [
    PdfVariant("a4_light", "Hamskiy_GD_A4_Light.pdf", "a4", "light", 0, True),
    PdfVariant("a4_dark", "Hamskiy_GD_A4_Dark.pdf", "a4", "dark", 0, False),
    PdfVariant("a5_light", "Hamskiy_GD_A5_Light.pdf", "a5", "light", 0, False),
    PdfVariant("a5_dark", "Hamskiy_GD_A5_Dark.pdf", "a5", "dark", 0, False),
    PdfVariant("a5_dyslexia_light", "Hamskiy_GD_A5_Dyslexia_Light.pdf", "a5", "light", 1, False),
    PdfVariant("a5_dyslexia_dark", "Hamskiy_GD_A5_Dyslexia_Dark.pdf", "a5", "dark", 1, False),
]

EBOOK_FORMATS = ["epub", "fb2", "azw3", "mobi"]


# ---------------------------------------------------------------------------
# 1. Image Optimization (Non-destructive: pictures/ is strictly read-only)
# ---------------------------------------------------------------------------

def _find_cyrillic_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/truetype/inter/Inter-Italic.ttf",
        "/usr/share/fonts/truetype/inter/Inter-Regular.ttf",
        "/usr/share/fonts/opentype/inter/Inter-Regular.otf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def generate_beat_placeholder(dest: Path) -> None:
    """Create a clean, theme-safe 3-panel storyboard placeholder PNG for e-books."""
    if dest.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    w, h = 900, 230
    img = Image.new("RGB", (w, h), (34, 34, 34))
    draw = ImageDraw.Draw(img)
    border = (145, 138, 126)
    accent = (224, 122, 95)

    draw.rounded_rectangle((4, 4, w - 5, h - 5), radius=8, outline=border, width=2)
    panels = [(26, 20, 276, 175), (325, 20, 575, 175), (624, 20, 874, 175)]
    for box in panels:
        draw.rectangle(box, fill=(46, 46, 46), outline=border, width=2)

    # Arrows between panels
    for x1, x2 in [(284, 317), (583, 616)]:
        y = 97
        draw.line((x1, y, x2, y), fill=accent, width=3)
        draw.polygon([(x2, y), (x2 - 9, y - 6), (x2 - 9, y + 6)], fill=accent)

    font = _find_cyrillic_font(18)
    label = "Иллюстрация в работе (3-кадровая изометрическая раскадровка)"
    bbox = draw.textbbox((0, 0), label, font=font)
    tw = bbox[2] - bbox[0]
    draw.text(((w - tw) // 2, 190), label, fill=(210, 205, 196), font=font)
    img.save(dest, format="PNG", optimize=True)


def prepare_digital_images() -> dict[str, Path]:
    """Create compressed image caches for digital PDFs and e-books.

    Returns mapping from repo-relative image path (e.g. 'pictures/foo.png')
    to optimized ebook image path inside build/pictures_ebook/.
    """
    PICTURES_DIGITAL.mkdir(parents=True, exist_ok=True)
    PICTURES_EBOOK.mkdir(parents=True, exist_ok=True)

    ebook_map: dict[str, Path] = {}
    for src in sorted(PICTURES_RAW.rglob("*")):
        if not src.is_file():
            continue
        ext = src.suffix.lower()
        if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
            continue

        rel = src.relative_to(PICTURES_RAW)
        rel_key = f"pictures/{rel.as_posix()}"

        # A) Digital PDF cache (keeps exact filename & extension for LaTeX)
        dst_pdf = PICTURES_DIGITAL / rel
        dst_pdf.parent.mkdir(parents=True, exist_ok=True)
        if not dst_pdf.exists() or dst_pdf.stat().st_mtime < src.stat().st_mtime:
            with Image.open(src) as im:
                max_w = 1400
                if im.width > max_w:
                    new_h = int(im.height * (max_w / im.width))
                    im = im.resize((max_w, new_h), Image.Resampling.LANCZOS)
                if ext in {".jpg", ".jpeg"}:
                    im.convert("RGB").save(
                        dst_pdf, format="JPEG", quality=82, optimize=True, progressive=True
                    )
                else:
                    # Keep PNG extension; quantize large opaque PNGs to shrink size drastically
                    im_rgb = im.convert("RGB")
                    if src.stat().st_size > 1_000_000 and src.name != "Book_Cover.png":
                        im_q = im_rgb.quantize(colors=256, method=Image.Quantize.FASTOCTREE)
                        im_q.save(dst_pdf, format="PNG", optimize=True)
                    else:
                        im_rgb.save(dst_pdf, format="PNG", optimize=True)

        # B) E-book cache (convert heavy PNGs to JPEG for ultra-light EPUB/FB2/MOBI)
        use_jpg = ext == ".png" and src.name not in {"Book_Cover.png", "bane_head.png"}
        dst_eb = (PICTURES_EBOOK / rel).with_suffix(".jpg" if use_jpg else ext)
        dst_eb.parent.mkdir(parents=True, exist_ok=True)
        if not dst_eb.exists() or dst_eb.stat().st_mtime < src.stat().st_mtime:
            with Image.open(src) as im:
                max_w = 1200 if src.name != "Screw_You_GD_NEW_Cover.jpeg" else 1400
                if im.width > max_w:
                    new_h = int(im.height * (max_w / im.width))
                    im = im.resize((max_w, new_h), Image.Resampling.LANCZOS)
                if use_jpg or ext in {".jpg", ".jpeg"}:
                    im.convert("RGB").save(
                        dst_eb, format="JPEG", quality=80, optimize=True, progressive=True
                    )
                else:
                    im.convert("RGB").save(dst_eb, format="PNG", optimize=True)

        ebook_map[rel_key] = dst_eb

    generate_beat_placeholder(PICTURES_EBOOK / "beat_placeholder.png")
    return ebook_map


# ---------------------------------------------------------------------------
# 2. PDF Builder (XeLaTeX)
# ---------------------------------------------------------------------------

def _ensure_symlink(link_path: Path, target: Path) -> None:
    if link_path.is_symlink():
        if link_path.resolve() == target.resolve():
            return
        link_path.unlink()
    elif link_path.exists():
        shutil.rmtree(link_path) if link_path.is_dir() else link_path.unlink()
    link_path.symlink_to(target.resolve())


def _prepare_stage(stage_dir: Path, pictures_target: Path) -> None:
    stage_dir.mkdir(parents=True, exist_ok=True)
    _ensure_symlink(stage_dir / "main.tex", ROOT / "main.tex")
    _ensure_symlink(stage_dir / "chapters", ROOT / "chapters")
    _ensure_symlink(stage_dir / "pictures", pictures_target)


def build_pdf(variant: PdfVariant) -> Path:
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    stage = STAGE_HIRES if variant.hires else STAGE_DIGITAL
    pic_target = PICTURES_RAW if variant.hires else PICTURES_DIGITAL
    _prepare_stage(stage, pic_target)

    # Separate auxiliary dir per variant so TOC/aux files never collide between A4/A5/Dyslexia
    var_dir = stage / f"work_{variant.key}"
    var_dir.mkdir(parents=True, exist_ok=True)
    _ensure_symlink(var_dir / "main.tex", ROOT / "main.tex")
    _ensure_symlink(var_dir / "chapters", ROOT / "chapters")
    _ensure_symlink(var_dir / "pictures", pic_target)

    tex_cmd = (
        f"\\def\\booksize{{{variant.size}}}"
        f"\\def\\booktheme{{{variant.theme}}}"
        f"\\def\\bookdyslexia{{{variant.dyslexia}}}"
        f"\\input{{main.tex}}"
    )
    jobname = f"book_{variant.key}"
    cmd = [
        "xelatex",
        "-interaction=nonstopmode",
        "-halt-on-error",
        f"-jobname={jobname}",
        tex_cmd,
    ]

    print(f"  [PDF] Building {variant.filename} ...")
    for pass_num in (1, 2):
        res = subprocess.run(
            cmd,
            cwd=var_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if res.returncode != 0:
            log_tail = "\n".join(res.stdout.splitlines()[-40:])
            raise RuntimeError(
                f"xelatex failed on {variant.key} (pass {pass_num}):\n{log_tail}"
            )

    built_pdf = var_dir / f"{jobname}.pdf"
    dest_pdf = DIST_DIR / variant.filename
    shutil.copy2(built_pdf, dest_pdf)
    return dest_pdf


# ---------------------------------------------------------------------------
# 3. Semantic LaTeX -> HTML5 Converter + Calibre E-book Builder
# ---------------------------------------------------------------------------

MATH_MAP = {
    r"\longleftrightarrow": "↔",
    r"\leftrightarrow": "↔",
    r"\rightarrow": "→",
    r"\to": "→",
    r"\uparrow": "↑",
    r"\downarrow": "↓",
    r"\times": "×",
    r"\neq": "≠",
    r"\circ": "°",
    r"\dots": "…",
    r"\alpha": "α",
    r"\beta": "β",
    r"\gamma": "γ",
    r"\delta": "δ",
    r"\varepsilon": "ε",
    r"\zeta": "ζ",
    r"\eta": "η",
    r"\theta": "θ",
}


def _strip_comments(tex: str) -> str:
    out_lines: list[str] = []
    for line in tex.splitlines():
        # Strip unescaped %
        m = re.search(r"(?<!\\)%", line)
        if m:
            line = line[: m.start()]
        out_lines.append(line)
    return "\n".join(out_lines)


def _read_brace_arg(text: str, pos: int) -> tuple[str, int]:
    """Read balanced {...} starting at or after pos. Returns (content, next_pos)."""
    n = len(text)
    while pos < n and text[pos].isspace():
        pos += 1
    if pos >= n or text[pos] != "{":
        return "", pos
    depth = 0
    start = pos + 1
    i = pos
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i], i + 1
        i += 1
    return text[start:], n


def _read_opt_arg(text: str, pos: int) -> tuple[Optional[str], int]:
    n = len(text)
    p = pos
    while p < n and text[p].isspace():
        p += 1
    if p < n and text[p] == "[":
        end = text.find("]", p + 1)
        if end != -1:
            return text[p + 1 : end], end + 1
    return None, pos


def _convert_math(expr: str) -> str:
    s = expr.strip()
    s = s.replace(r"\ ", " ")
    # Unwrap nested \textbf{...}, \mathrm{...}, \mbox{...}
    for _ in range(4):
        prev = s
        s = re.sub(r"\\textbf\{([^{}]*)\}", r"<strong>\1</strong>", s)
        s = re.sub(r"\\mathrm\{([^{}]*)\}", r"\1", s)
        s = re.sub(r"\\mbox\{([^{}]*)\}", r"\1", s)
        if s == prev:
            break
    for k, v in MATH_MAP.items():
        s = re.sub(re.escape(k) + r"(?![a-zA-Z])", v, s)
    s = re.sub(r"\^\{([^}]*)\}", r"<sup>\1</sup>", s)
    s = re.sub(r"\^([A-Za-z0-9°])", r"<sup>\1</sup>", s)
    s = re.sub(r"_\{([^}]*)\}", r"<sub>\1</sub>", s)
    s = re.sub(r"_([A-Za-z0-9])", r"<sub>\1</sub>", s)
    return s


class LatexToHtml:
    def __init__(self, ebook_img_map: dict[str, Path], html_dir: Path) -> None:
        self.img_map = ebook_img_map
        self.html_dir = html_dir
        self.placeholder_rel = "pictures_ebook/beat_placeholder.png"
        self.chapter_num = 0
        self.in_appendix = False
        self.appendix_num = 0
        self.enum_series: dict[str, int] = {}
        self.fig_num = 0
        self.table_num = 0
        self.labels: dict[str, str] = {}

    def _resolve_img(self, raw_path: str) -> str:
        key = raw_path.strip()
        if key in self.img_map:
            rel = self.img_map[key].relative_to(PICTURES_EBOOK)
            return f"pictures_ebook/{rel.as_posix()}"
        return self.placeholder_rel

    def convert_inline(self, text: str) -> str:
        """Convert inline LaTeX markup to HTML."""
        # Protect inline math first
        math_tokens: list[str] = []

        def _math_sub(m: re.Match[str]) -> str:
            math_tokens.append(_convert_math(m.group(1)))
            return f"\x00MATH{len(math_tokens) - 1}\x00"

        text = re.sub(r"(?<!\\)\$(.+?)(?<!\\)\$", _math_sub, text, flags=re.S)

        out: list[str] = []
        i = 0
        n = len(text)
        while i < n:
            ch = text[i]
            if ch == "\\":
                # Escaped single characters
                if i + 1 < n and text[i + 1] in "%&_$#{}":
                    out.append(html.escape(text[i + 1]))
                    i += 2
                    continue
                if i + 1 < n and text[i + 1] == "\\":
                    out.append("<br/>")
                    i += 2
                    continue
                if i + 1 < n and text[i + 1] == " ":
                    out.append(" ")
                    i += 2
                    continue
                m = re.match(r"\\([a-zA-Z]+)\*?", text[i:])
                if m:
                    cmd = m.group(1)
                    end_cmd = i + len(m.group(0))
                    if cmd == "textbf":
                        arg, i = _read_brace_arg(text, end_cmd)
                        out.append(f"<strong>{self.convert_inline(arg)}</strong>")
                        continue
                    if cmd == "textit":
                        arg, i = _read_brace_arg(text, end_cmd)
                        out.append(f"<em>{self.convert_inline(arg)}</em>")
                        continue
                    if cmd == "texttt":
                        arg, i = _read_brace_arg(text, end_cmd)
                        out.append(f"<code>{self.convert_inline(arg)}</code>")
                        continue
                    if cmd == "mbox":
                        arg, i = _read_brace_arg(text, end_cmd)
                        out.append(f"<span style='white-space:nowrap'>{self.convert_inline(arg)}</span>")
                        continue
                    if cmd == "href":
                        url, pos2 = _read_brace_arg(text, end_cmd)
                        label, i = _read_brace_arg(text, pos2)
                        out.append(
                            f'<a href="{html.escape(url, quote=True)}">'
                            f"{self.convert_inline(label)}</a>"
                        )
                        continue
                    if cmd == "ref":
                        key, i = _read_brace_arg(text, end_cmd)
                        out.append(f"\x00REF:{key.strip()}\x00")
                        continue
                    if cmd == "label":
                        key, i = _read_brace_arg(text, end_cmd)
                        out.append(f'<a id="{html.escape(key.strip(), quote=True)}"></a>')
                        continue
                    if cmd == "dots":
                        out.append("…")
                        i = end_cmd
                        continue
                    if cmd in {"small", "noindent", "centering", "hfill", "clearpage", "newpage"}:
                        i = end_cmd
                        continue
                    if cmd == "addcontentsline":
                        _, p1 = _read_brace_arg(text, end_cmd)
                        _, p2 = _read_brace_arg(text, p1)
                        _, i = _read_brace_arg(text, p2)
                        continue
                    # Unknown inline command: skip command name
                    i = end_cmd
                    continue
                out.append(html.escape(ch))
                i += 1
            elif ch == "~":
                out.append("&nbsp;")
                i += 1
            elif ch in "{}":
                # Stray grouping braces
                i += 1
            else:
                out.append(html.escape(ch))
                i += 1

        res = "".join(out)
        # Typography replacements
        res = res.replace("---", "—").replace("--", "–")
        res = res.replace("&lt;&lt;", "«").replace("&gt;&gt;", "»")
        res = res.replace("``", "«").replace("''", "»")
        for idx, math_html in enumerate(math_tokens):
            res = res.replace(f"\x00MATH{idx}\x00", math_html)
        return res

    def _parse_list(self, body: str, ordered: bool) -> str:
        tag = "ol" if ordered else "ul"
        opt_m = re.match(r"^\s*\[([^\]]*)\]", body)
        series_name: Optional[str] = None
        resume_name: Optional[str] = None
        if opt_m:
            opt_str = opt_m.group(1)
            sm = re.search(r"\bseries=([A-Za-z0-9_-]+)", opt_str)
            rm = re.search(r"\bresume\*?=([A-Za-z0-9_-]+)", opt_str)
            if sm:
                series_name = sm.group(1)
            if rm:
                resume_name = rm.group(1)
            body = body[opt_m.end() :]
        # Split on top-level \item
        items: list[str] = []
        depth = 0
        cur_start: Optional[int] = None
        i = 0
        n = len(body)
        while i < n:
            if body.startswith(r"\begin{", i):
                depth += 1
                i += 7
                continue
            if body.startswith(r"\end{", i):
                depth = max(0, depth - 1)
                i += 5
                continue
            if depth == 0 and re.match(r"\\item(?![a-zA-Z])", body[i:]):
                if cur_start is not None:
                    items.append(body[cur_start:i])
                i += 5
                # Optional \item[label]
                opt, i = _read_opt_arg(body, i)
                cur_start = i
                if opt:
                    # Prepend bold label
                    body = body[:cur_start] + f"\\textbf{{{opt}}} " + body[cur_start:]
                    n = len(body)
                continue
            i += 1
        if cur_start is not None:
            items.append(body[cur_start:])

        li_html: list[str] = []
        for item in items:
            item_s = item.strip()
            if not item_s:
                continue
            rendered = self.convert_blocks(item_s, wrap_single_p=False)
            li_html.append(f"<li>{rendered}</li>")
        open_tag = f"<{tag}>"
        if ordered and resume_name:
            start_val = self.enum_series.get(resume_name, 0) + 1
            open_tag = f'<ol start="{start_val}">'
            self.enum_series[resume_name] = start_val + len(li_html) - 1
        elif ordered and series_name:
            self.enum_series[series_name] = len(li_html)
        return f"{open_tag}\n" + "\n".join(li_html) + f"\n</{tag}>"

    def _parse_tabular(self, body: str) -> str:
        # Remove column spec {...}
        _, pos = _read_brace_arg(body, 0)
        content = body[pos:]
        content = re.sub(r"\\(toprule|midrule|bottomrule|addlinespace)\b", "", content)
        rows = [r.strip() for r in re.split(r"\\\\", content) if r.strip()]
        if not rows:
            return ""
        html_rows: list[str] = []
        for r_idx, row in enumerate(rows):
            cells = [c.strip() for c in re.split(r"(?<!\\)&", row)]
            cell_tag = "th" if r_idx == 0 else "td"
            tds = "".join(
                f"<{cell_tag}>{self.convert_inline(c)}</{cell_tag}>" for c in cells
            )
            html_rows.append(f"<tr>{tds}</tr>")
        return "<table>\n" + "\n".join(html_rows) + "\n</table>"

    def _parse_figure(self, body: str) -> str:
        self.fig_num += 1
        imgs: list[str] = []
        for m in re.finditer(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}", body):
            src = self._resolve_img(m.group(1))
            imgs.append(f'<img src="{html.escape(src, quote=True)}" alt="" />')
        cap_m = re.search(r"\\caption", body)
        caption_html = ""
        if cap_m:
            cap_txt, _ = _read_brace_arg(body, cap_m.end())
            caption_html = f"<figcaption>Рис. {self.fig_num}. {self.convert_inline(cap_txt)}</figcaption>"
        lbl_m = re.search(r"\\label\{([^}]+)\}", body)
        anchor = ""
        if lbl_m:
            key = lbl_m.group(1).strip()
            self.labels[key] = str(self.fig_num)
            anchor = f' id="{html.escape(key, quote=True)}"'
        return f"<figure{anchor}>\n" + "\n".join(imgs) + f"\n{caption_html}\n</figure>"

    def _parse_table(self, body: str) -> str:
        self.table_num += 1
        tab_m = re.search(r"\\begin\{tabular\}(.*?)\\end\{tabular\}", body, flags=re.S)
        tbl_html = self._parse_tabular(tab_m.group(1)) if tab_m else ""
        cap_m = re.search(r"\\caption", body)
        cap_html = ""
        if cap_m:
            cap_txt, _ = _read_brace_arg(body, cap_m.end())
            cap_html = f"<figcaption>Табл. {self.table_num}. {self.convert_inline(cap_txt)}</figcaption>"
        lbl_m = re.search(r"\\label\{([^}]+)\}", body)
        anchor = ""
        if lbl_m:
            key = lbl_m.group(1).strip()
            self.labels[key] = str(self.table_num)
            anchor = f' id="{html.escape(key, quote=True)}"'
        return f"<figure{anchor}>\n{cap_html}\n{tbl_html}\n</figure>"

    def _find_env_end(self, text: str, env: str, start: int) -> tuple[str, int]:
        depth = 1
        i = start
        begin_pat = f"\\begin{{{env}}}"
        end_pat = f"\\end{{{env}}}"
        while i < len(text):
            nb = text.find(begin_pat, i)
            ne = text.find(end_pat, i)
            if ne == -1:
                return text[start:], len(text)
            if nb != -1 and nb < ne:
                depth += 1
                i = nb + len(begin_pat)
            else:
                depth -= 1
                if depth == 0:
                    return text[start:ne], ne + len(end_pat)
                i = ne + len(end_pat)
        return text[start:], len(text)

    def convert_blocks(self, tex: str, wrap_single_p: bool = True) -> str:
        blocks: list[str] = []
        buf: list[str] = []

        def flush_buf() -> None:
            raw = "".join(buf).strip()
            buf.clear()
            if not raw:
                return
            paras = [p.strip() for p in re.split(r"\n\s*\n", raw) if p.strip()]
            for p in paras:
                rendered = self.convert_inline(p).strip()
                if not rendered:
                    continue
                if not wrap_single_p and len(paras) == 1 and not blocks:
                    blocks.append(rendered)
                else:
                    blocks.append(f"<p>{rendered}</p>")

        i = 0
        n = len(tex)
        while i < n:
            if tex.startswith(r"\begin{", i):
                m = re.match(r"\\begin\{([a-zA-Z*]+)\}", tex[i:])
                if m:
                    flush_buf()
                    env = m.group(1)
                    body, i = self._find_env_end(tex, env, i + len(m.group(0)))
                    if env == "itemize":
                        blocks.append(self._parse_list(body, ordered=False))
                    elif env == "enumerate":
                        blocks.append(self._parse_list(body, ordered=True))
                    elif env == "quote":
                        blocks.append(f"<blockquote>\n{self.convert_blocks(body)}\n</blockquote>")
                    elif env == "flushright":
                        blocks.append(f'<div class="flushright">{self.convert_inline(body.strip())}</div>')
                    elif env == "figure":
                        blocks.append(self._parse_figure(body))
                    elif env == "table":
                        blocks.append(self._parse_table(body))
                    elif env == "tabular":
                        blocks.append(self._parse_tabular(body))
                    elif env == "center":
                        blocks.append(f'<div style="text-align:center">{self.convert_blocks(body)}</div>')
                    elif env == "minipage":
                        _, p_after = _read_brace_arg(body, 0)
                        blocks.append(self.convert_blocks(body[p_after:]))
                    else:
                        blocks.append(self.convert_blocks(body))
                    continue

            # Headings & block macros
            m_head = re.match(
                r"\\(chapterendimage|chapter|subsubsection|subsection|section|beatfigure)(\*?)(?![a-zA-Z])",
                tex[i:],
            )
            if m_head:
                cmd = m_head.group(1)
                starred = m_head.group(2) == "*"
                end_cmd = i + len(m_head.group(0))
                flush_buf()

                if cmd == "chapter":
                    _, pos = _read_opt_arg(tex, end_cmd)
                    title, i = _read_brace_arg(tex, pos)
                    if starred:
                        blocks.append(f'<h2 class="chapter">{self.convert_inline(title)}</h2>')
                    elif self.in_appendix:
                        self.appendix_num += 1
                        letter = "АБВГДЕЖЗИКЛМНОПРСТУФХЦЧШЩЭЮЯ"[self.appendix_num - 1]
                        blocks.append(
                            f'<h2 class="chapter">Приложение {letter}. '
                            f"{self.convert_inline(title)}</h2>"
                        )
                    else:
                        self.chapter_num += 1
                        blocks.append(
                            f'<h2 class="chapter">Претензия {self.chapter_num}. '
                            f"{self.convert_inline(title)}</h2>"
                        )
                    continue
                if cmd == "section":
                    _, pos = _read_opt_arg(tex, end_cmd)
                    title, i = _read_brace_arg(tex, pos)
                    blocks.append(f"<h3>{self.convert_inline(title)}</h3>")
                    continue
                if cmd == "subsection":
                    _, pos = _read_opt_arg(tex, end_cmd)
                    title, i = _read_brace_arg(tex, pos)
                    blocks.append(f"<h4>{self.convert_inline(title)}</h4>")
                    continue
                if cmd == "subsubsection":
                    _, pos = _read_opt_arg(tex, end_cmd)
                    title, i = _read_brace_arg(tex, pos)
                    blocks.append(f"<h5>{self.convert_inline(title)}</h5>")
                    continue
                if cmd == "beatfigure":
                    _, pos = _read_opt_arg(tex, end_cmd)
                    img_path, pos = _read_brace_arg(tex, pos)
                    caption, pos = _read_brace_arg(tex, pos)
                    label, i = _read_brace_arg(tex, pos)
                    self.fig_num += 1
                    src = self._resolve_img(img_path)
                    lbl_key = label.strip()
                    if lbl_key:
                        self.labels[lbl_key] = str(self.fig_num)
                    anchor = f' id="{html.escape(lbl_key, quote=True)}"' if lbl_key else ""
                    blocks.append(
                        f"<figure{anchor}>\n"
                        f'  <img src="{html.escape(src, quote=True)}" alt="" />\n'
                        f"  <figcaption>Рис. {self.fig_num}. {self.convert_inline(caption)}</figcaption>\n"
                        f"</figure>"
                    )
                    continue
                if cmd == "chapterendimage":
                    img_path, i = _read_brace_arg(tex, end_cmd)
                    src = self._resolve_img(img_path)
                    blocks.append(
                        f'<p class="chapter-end-icon">'
                        f'<img src="{html.escape(src, quote=True)}" alt="" /></p>'
                    )
                    continue

            buf.append(tex[i])
            i += 1

        flush_buf()
        return "\n".join(blocks)

    def resolve_refs(self, html_doc: str) -> str:
        def _repl(m: re.Match[str]) -> str:
            key = m.group(1)
            val = self.labels.get(key, key)
            return f'<a href="#{html.escape(key, quote=True)}">{html.escape(val)}</a>'

        return re.sub(r"\x00REF:([^\x00]+)\x00", _repl, html_doc)


def build_ebook_html(ebook_img_map: dict[str, Path]) -> Path:
    EBOOK_WORK.mkdir(parents=True, exist_ok=True)
    main_tex = _strip_comments((ROOT / "main.tex").read_text(encoding="utf-8"))
    body_m = re.search(r"\\begin\{document\}(.*)\\end\{document\}", main_tex, flags=re.S)
    if not body_m:
        raise RuntimeError("Could not locate document body in main.tex")
    doc_body = body_m.group(1)

    conv = LatexToHtml(ebook_img_map, EBOOK_WORK)
    sections: list[str] = []
    part_num = 0

    for m in re.finditer(r"\\(part|include)\{([^}]+)\}|\\appendix(?![a-zA-Z])", doc_body):
        if m.group(1) is None:
            conv.in_appendix = True
            continue
        kind, arg = m.group(1), m.group(2).strip()
        if kind == "part":
            part_num += 1
            sections.append(f'<h1 class="part">Часть {part_num}. {conv.convert_inline(arg)}</h1>')
        elif kind == "include":
            ch_path = ROOT / (arg if arg.endswith(".tex") else f"{arg}.tex")
            ch_tex = _strip_comments(ch_path.read_text(encoding="utf-8"))
            sections.append(conv.convert_blocks(ch_tex))

    body_html = conv.resolve_refs("\n\n".join(sections))
    full_html = (
        "<!DOCTYPE html>\n"
        f'<html lang="{BOOK_LANG}">\n'
        "<head>\n"
        '  <meta charset="utf-8" />\n'
        f"  <title>{html.escape(BOOK_TITLE)}</title>\n"
        "</head>\n"
        "<body>\n"
        f"{body_html}\n"
        "</body>\n"
        "</html>\n"
    )
    html_path = EBOOK_WORK / "book.html"
    html_path.write_text(full_html, encoding="utf-8")
    return html_path


def _run_calibre(args: list[str], label: str) -> None:
    print(f"  [EBOOK] Building {label} ...")
    res = subprocess.run(
        ["ebook-convert", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if res.returncode != 0:
        tail = "\n".join(res.stdout.splitlines()[-30:])
        raise RuntimeError(f"ebook-convert failed for {label}:\n{tail}")


def build_ebooks(ebook_img_map: dict[str, Path], formats: list[str]) -> list[Path]:
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    html_path = build_ebook_html(ebook_img_map)
    cover_path = ebook_img_map.get("pictures/Screw_You_GD_NEW_Cover.jpeg", PICTURES_RAW / "Screw_You_GD_NEW_Cover.jpeg")
    epub_path = DIST_DIR / "Hamskiy_GD.epub"
    outputs: list[Path] = []

    # Always build EPUB first (master reflowable source for FB2/AZW3/MOBI)
    if "epub" in formats or any(f in formats for f in ("fb2", "azw3", "mobi")):
        _run_calibre(
            [
                str(html_path),
                str(epub_path),
                "--epub-version", "3",
                "--title", BOOK_TITLE,
                "--authors", BOOK_AUTHOR,
                "--language", BOOK_LANG,
                "--cover", str(cover_path),
                "--extra-css", str(EPUB_CSS),
                "--chapter", "//*[name()='h1' or name()='h2']",
                "--page-breaks-before", "//*[name()='h1' or name()='h2']",
                "--level1-toc", "//h:h1",
                "--level2-toc", "//h:h2",
                "--level3-toc", "//h:h3",
                "--max-toc-links", "0",
                "--no-default-epub-cover",
                "--preserve-cover-aspect-ratio",
            ],
            epub_path.name,
        )
        if "epub" in formats:
            outputs.append(epub_path)

    for fmt in ("fb2", "azw3", "mobi"):
        if fmt not in formats:
            continue
        out_path = DIST_DIR / f"Hamskiy_GD.{fmt}"
        extra: list[str] = []
        if fmt == "fb2":
            extra = ["--sectionize", "toc"]
        _run_calibre(
            [
                str(epub_path),
                str(out_path),
                "--title", BOOK_TITLE,
                "--authors", BOOK_AUTHOR,
                "--language", BOOK_LANG,
                "--cover", str(cover_path),
                *extra,
            ],
            out_path.name,
        )
        outputs.append(out_path)

    return outputs


# ---------------------------------------------------------------------------
# 4. Summary & CLI
# ---------------------------------------------------------------------------

def _pdf_pages(pdf_path: Path) -> str:
    try:
        out = subprocess.check_output(["pdfinfo", str(pdf_path)], text=True)
        for line in out.splitlines():
            if line.startswith("Pages:"):
                return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return "-"


def print_summary(files: list[Path]) -> None:
    print("\n=== Build Summary (dist/) ===")
    print(f"{'File':<36} {'Size (MB)':>10} {'Pages':>8}")
    print("-" * 56)
    for f in sorted(files):
        if not f.exists():
            continue
        mb = f.stat().st_size / (1024 * 1024)
        pages = _pdf_pages(f) if f.suffix == ".pdf" else "-"
        print(f"{f.name:<36} {mb:>10.2f} {pages:>8}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build multi-format editions of the book.")
    parser.add_argument("--all", action="store_true", help="Build all 6 PDFs and 4 e-books (default)")
    parser.add_argument("--pdf", action="store_true", help="Build only PDF variants")
    parser.add_argument("--ebooks", action="store_true", help="Build only e-book formats")
    parser.add_argument(
        "--only",
        nargs="+",
        help="Specific targets: a4_light a4_dark a5_light a5_dark a5_dyslexia_light a5_dyslexia_dark epub fb2 azw3 mobi",
    )
    parser.add_argument("--clean", action="store_true", help="Remove build/ and dist/ before building")
    args = parser.parse_args()

    if args.clean:
        shutil.rmtree(BUILD_DIR, ignore_errors=True)
        shutil.rmtree(DIST_DIR, ignore_errors=True)

    run_pdfs: list[PdfVariant] = []
    run_ebooks: list[str] = []

    if args.only:
        pdf_by_key = {v.key: v for v in PDF_VARIANTS}
        for target in args.only:
            if target in pdf_by_key:
                run_pdfs.append(pdf_by_key[target])
            elif target in EBOOK_FORMATS:
                run_ebooks.append(target)
            else:
                print(f"Unknown target: {target}", file=sys.stderr)
                return 2
    elif args.pdf or args.ebooks:
        if args.pdf:
            run_pdfs = list(PDF_VARIANTS)
        if args.ebooks:
            run_ebooks = list(EBOOK_FORMATS)
    else:
        run_pdfs = list(PDF_VARIANTS)
        run_ebooks = list(EBOOK_FORMATS)

    print("[1/3] Preparing digital image caches (pictures/ untouched)...")
    ebook_img_map = prepare_digital_images()

    built: list[Path] = []
    if run_pdfs:
        print(f"[2/3] Building {len(run_pdfs)} PDF edition(s)...")
        for v in run_pdfs:
            built.append(build_pdf(v))

    if run_ebooks:
        print(f"[3/3] Building {len(run_ebooks)} e-book edition(s)...")
        built.extend(build_ebooks(ebook_img_map, run_ebooks))

    print_summary(built)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

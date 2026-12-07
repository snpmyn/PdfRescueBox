from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

# noinspection PyPackageRequirements
import fitz  # PyMuPDF
from PIL import Image, UnidentifiedImageError

ProgressCallback = Callable[[int, int, str], None]

COMPRESS_PRESETS: dict[str, dict[str, int]] = {
    # 清晰优先：保留较高分辨率与画质，适度清理冗余与压缩大图
    "clear": {"max_dpi": 180, "jpeg_quality": 85},
    # 均衡：适合日常传材料、发邮件，兼顾清晰度与体积
    "balanced": {"max_dpi": 135, "jpeg_quality": 72},
    # 极限压小：适合严苛附件大小限制（如扫描件/多图 PDF）
    "compact": {"max_dpi": 96, "jpeg_quality": 55},
}


@dataclass
class PdfInfo:
    path: str
    file_name: str
    page_count: int
    file_size_bytes: int
    is_encrypted: bool


@dataclass
class CompressResult:
    output_path: str
    input_size_bytes: int
    output_size_bytes: int
    saved_bytes: int
    saved_ratio: float


def format_bytes(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    if size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f} MB"
    return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


def _open_pdf(pdf_path: str, password: str | None = None) -> fitz.Document:
    src = Path(pdf_path)
    if not src.is_file():
        raise FileNotFoundError(f"文件不存在：{pdf_path}")

    try:
        doc = fitz.open(str(src))
    except (fitz.FileDataError, RuntimeError, OSError) as exc:
        raise ValueError(f"无法打开 PDF（可能已损坏或非标准格式）：{src.name}") from exc

    if doc.needs_pass:
        if not password:
            doc.close()
            raise PermissionError(f"“{src.name}”已设置密码保护，暂不支持直接处理。")
        if not doc.authenticate(password):
            doc.close()
            raise PermissionError(f"“{src.name}”密码不正确。")

    if doc.page_count <= 0:
        doc.close()
        raise ValueError(f"“{src.name}”没有可用页面。")

    return doc


def inspect_pdf(pdf_path: str, password: str | None = None) -> PdfInfo:
    src = Path(pdf_path)
    size_bytes = src.stat().st_size if src.exists() else 0
    doc = _open_pdf(pdf_path, password=password)
    try:
        return PdfInfo(
            path=str(src.resolve()),
            file_name=src.name,
            page_count=doc.page_count,
            file_size_bytes=size_bytes,
            is_encrypted=bool(doc.is_encrypted),
        )
    finally:
        doc.close()


def parse_page_ranges(range_expr: str, total_pages: int) -> list[int]:
    """
    将 1-based 页码表达式（如 "1-3, 5, 8-10"）解析为有序去重的 0-based 页索引列表。
    若输入为空，默认返回全部页码。
    """
    if total_pages <= 0:
        raise ValueError("PDF 总页数无效。")

    cleaned = (range_expr or "").strip()
    if not cleaned:
        return list(range(total_pages))

    normalized = cleaned.replace("，", ",").replace("～", "-").replace("~", "-").replace("—", "-")
    parts = [p.strip() for p in normalized.split(",") if p.strip()]
    if not parts:
        raise ValueError("页码范围不能为空。")

    indices: list[int] = []
    seen: set[int] = set()

    for part in parts:
        if "-" in part:
            bounds = [b.strip() for b in part.split("-")]
            if len(bounds) != 2 or not re.fullmatch(r"\d+", bounds[0]) or not re.fullmatch(r"\d+", bounds[1]):
                raise ValueError(f"页码范围格式无效：“{part}”（示例：1-3, 5）")
            start_p = int(bounds[0])
            end_p = int(bounds[1])
            if start_p < 1 or end_p < 1 or start_p > total_pages or end_p > total_pages:
                raise ValueError(f"页码“{part}”超出有效范围（1 ~ {total_pages}）。")
            if start_p > end_p:
                raise ValueError(f"页码范围“{part}”起始页不能大于结束页。")
            for p in range(start_p, end_p + 1):
                idx = p - 1
                if idx not in seen:
                    seen.add(idx)
                    indices.append(idx)
        else:
            if not re.fullmatch(r"\d+", part):
                raise ValueError(f"页码“{part}”无效，请输入正整数或范围。")
            p = int(part)
            if p < 1 or p > total_pages:
                raise ValueError(f"页码“{p}”超出有效范围（1 ~ {total_pages}）。")
            idx = p - 1
            if idx not in seen:
                seen.add(idx)
                indices.append(idx)

    if not indices:
        raise ValueError("未解析出任何有效页码。")

    return indices


def split_pdf(
        input_path: str,
        output_path: str,
        page_expr: str = "",
        password: str | None = None,
        progress_cb: ProgressCallback | None = None,
) -> str:
    """按页码范围提取页面并保存为新的 PDF"""
    doc = _open_pdf(input_path, password=password)
    out_doc = fitz.open()
    try:
        page_indices = parse_page_ranges(page_expr, doc.page_count)
        total = len(page_indices)
        for step, page_idx in enumerate(page_indices, start=1):
            out_doc.insert_pdf(doc, from_page=page_idx, to_page=page_idx)
            if progress_cb:
                progress_cb(step, total, f"正在提取第 {page_idx + 1} 页...")

        out_file = Path(output_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_doc.save(str(out_file), garbage=4, deflate=True)
        if progress_cb:
            progress_cb(total, total, "拆分完成")
        return str(out_file.resolve())
    finally:
        out_doc.close()
        doc.close()


def merge_pdfs(
        input_paths: list[str],
        output_path: str,
        passwords: dict[str, str] | None = None,
        progress_cb: ProgressCallback | None = None,
) -> str:
    """将多个 PDF 按顺序合并为一个 PDF"""
    if not input_paths:
        raise ValueError("请至少选择一份 PDF 文件进行合并。")

    passwords = passwords or {}
    merged = fitz.open()
    total = len(input_paths)
    try:
        for idx, path_str in enumerate(input_paths, start=1):
            src_doc = _open_pdf(path_str, password=passwords.get(path_str))
            try:
                merged.insert_pdf(src_doc)
            finally:
                src_doc.close()
            if progress_cb:
                progress_cb(idx, total, f"正在合并第 {idx}/{total} 份文件...")

        out_file = Path(output_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        merged.save(str(out_file), garbage=4, deflate=True)
        if progress_cb:
            progress_cb(total, total, "合并完成")
        return str(out_file.resolve())
    finally:
        merged.close()


def _recompress_image_xref(doc: fitz.Document, xref: int, max_dpi: int, jpeg_quality: int) -> None:
    """对单张嵌入图像做尺寸/质量适度重编码，若结果不比原流更小则跳过"""
    try:
        base_img = doc.extract_image(xref)
    except (fitz.FileDataError, RuntimeError, ValueError):
        return

    if not base_img or not base_img.get("image"):
        return

    raw_bytes: bytes = base_img["image"]
    width = int(base_img.get("width") or 0)
    height = int(base_img.get("height") or 0)
    if width < 64 or height < 64:
        return

    if max_dpi <= 96:
        scale_ratio = 0.65
    elif max_dpi <= 135:
        scale_ratio = 0.80
    else:
        scale_ratio = 0.92

    target_w = max(32, int(round(width * scale_ratio)))
    target_h = max(32, int(round(height * scale_ratio)))

    try:
        with Image.open(io.BytesIO(raw_bytes)) as pil_img:
            if pil_img.mode in ("RGBA", "LA", "P"):
                # 含透明通道的图像转 RGB（白底合成）以便进行 JPEG 压缩
                rgba = pil_img.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                rgb_img = bg
            elif pil_img.mode != "RGB":
                rgb_img = pil_img.convert("RGB")
            else:
                rgb_img = pil_img

            if target_w < rgb_img.width or target_h < rgb_img.height:
                rgb_img = rgb_img.resize((target_w, target_h), Image.Resampling.LANCZOS)

            out_buf = io.BytesIO()
            rgb_img.save(out_buf, format="JPEG", quality=jpeg_quality, optimize=True)
            encoded_bytes = out_buf.getvalue()
    except (OSError, ValueError, UnidentifiedImageError):
        return

    # 仅当新编码明显更小时才替换流，避免纯矢量/已高度压缩图越压越大
    if len(encoded_bytes) < len(raw_bytes) * 0.92:
        try:
            doc.update_stream(xref, encoded_bytes)
            # 同步更新图像字典宽高与颜色空间，避免渲染异常
            doc.xref_set_key(xref, "Subtype", "/Image")
            doc.xref_set_key(xref, "Type", "/XObject")
            doc.xref_set_key(xref, "Width", str(target_w))
            doc.xref_set_key(xref, "Height", str(target_h))
            doc.xref_set_key(xref, "ColorSpace", "/DeviceRGB")
            doc.xref_set_key(xref, "Filter", "/DCTDecode")
            for obsolete_key in ("SMask", "DecodeParms", "BitsPerComponent"):
                try:
                    doc.xref_set_key(xref, obsolete_key, "null")
                except (fitz.FileDataError, RuntimeError, ValueError):
                    pass
        except (fitz.FileDataError, RuntimeError, ValueError):
            pass


def compress_pdf(
        input_path: str,
        output_path: str,
        preset: str = "balanced",
        password: str | None = None,
        progress_cb: ProgressCallback | None = None,
) -> CompressResult:
    """本地压缩 PDF：重编码过大的内嵌图像 + 清理冗余对象 + 流压缩"""
    cfg = COMPRESS_PRESETS.get(preset, COMPRESS_PRESETS["balanced"])
    max_dpi = cfg["max_dpi"]
    jpeg_quality = cfg["jpeg_quality"]

    src_file = Path(input_path)
    input_size = src_file.stat().st_size

    doc = _open_pdf(input_path, password=password)
    try:
        total_pages = doc.page_count
        seen_xrefs: set[int] = set()

        for page_idx in range(total_pages):
            page = doc[page_idx]
            for img_info in page.get_images(full=True):
                xref = int(img_info[0])
                if xref > 0 and xref not in seen_xrefs:
                    seen_xrefs.add(xref)
                    _recompress_image_xref(doc, xref, max_dpi=max_dpi, jpeg_quality=jpeg_quality)

            if progress_cb:
                progress_cb(page_idx + 1, total_pages, f"正在优化第 {page_idx + 1}/{total_pages} 页...")

        out_file = Path(output_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        doc.save(
            str(out_file),
            garbage=4,
            deflate=True,
            clean=True,
        )
    finally:
        doc.close()

    output_size = out_file.stat().st_size if out_file.exists() else input_size
    saved = input_size - output_size
    ratio = (saved / input_size * 100.0) if input_size > 0 else 0.0
    return CompressResult(
        output_path=str(out_file.resolve()),
        input_size_bytes=input_size,
        output_size_bytes=output_size,
        saved_bytes=saved,
        saved_ratio=ratio,
    )


def pdf_to_images(
        input_path: str,
        output_dir: str,
        fmt: str = "png",
        dpi: int = 150,
        page_expr: str = "",
        password: str | None = None,
        progress_cb: ProgressCallback | None = None,
) -> list[str]:
    """将指定页面渲染为图片文件（PNG / JPG），返回生成文件路径列表"""
    img_fmt = fmt.lower().strip()
    if img_fmt not in ("png", "jpg", "jpeg"):
        raise ValueError(f"不支持的图片格式：{fmt}")
    normalized_ext = "jpg" if img_fmt == "jpeg" else img_fmt
    safe_dpi = max(72, min(400, int(dpi)))
    zoom = safe_dpi / 72.0
    matrix = fitz.Matrix(zoom, zoom)

    doc = _open_pdf(input_path, password=password)
    out_folder = Path(output_dir)
    out_folder.mkdir(parents=True, exist_ok=True)
    stem = Path(input_path).stem
    generated: list[str] = []

    try:
        page_indices = parse_page_ranges(page_expr, doc.page_count)
        total = len(page_indices)
        width_pad = max(2, len(str(doc.page_count)))

        for step, page_idx in enumerate(page_indices, start=1):
            page = doc[page_idx]
            pix = page.get_pixmap(matrix=matrix, alpha=False)
            out_name = f"{stem}_p{str(page_idx + 1).zfill(width_pad)}.{normalized_ext}"
            out_path = out_folder / out_name
            if normalized_ext == "jpg":
                pix.save(str(out_path), jpg_quality=88)
            else:
                pix.save(str(out_path))
            generated.append(str(out_path.resolve()))

            if progress_cb:
                progress_cb(step, total, f"正在导出第 {page_idx + 1} 页图片...")

        if progress_cb:
            progress_cb(total, total, f"已导出 {total} 张图片")
        return generated
    finally:
        doc.close()

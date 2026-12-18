from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import threading
import uuid

from aiohttp import web
import numpy as np
import torch

import folder_paths
from server import PromptServer

from .gif_encoder import (
    AUTO_COLOR_CHOICE,
    COLOR_CHOICES,
    DEFAULT_MIN_SHORT_SIDE,
    MIN_SHORT_SIDE_FLOOR,
    encode_gif_within_budget,
)

LOGGER = logging.getLogger(__name__)

DEFAULT_ASSET_PROJECT = "默认项目"
DEFAULT_ASSET_CATEGORY = "GIF"
TE_MAN_DIRECTORY = "TE_MAN"

_PREVIEW_ROUTE = "/gif_size_limit/preview"
_PREVIEW_LIMIT = 1024
_PREVIEWS = {}
_PREVIEWS_LOCK = threading.Lock()
_INVALID_ASSET_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}


def _resolve_save_directory(save_dir: str | None) -> tuple[str, bool]:
    default_root = os.path.abspath(folder_paths.get_output_directory())
    raw = "" if save_dir is None else str(save_dir).strip()
    if not raw:
        return default_root, False
    expanded = os.path.expandvars(os.path.expanduser(raw))
    if not os.path.isabs(expanded):
        raise ValueError(r"GIF Size Limit: save_dir 必须留空或填写绝对路径，例如 D:\GIF成品。")
    save_root = os.path.abspath(expanded)
    if os.path.exists(save_root) and not os.path.isdir(save_root):
        raise ValueError(f"GIF Size Limit: save_dir 不是目录：{save_root}")
    return save_root, True


def _normalize_asset_segment(value: str, label: str) -> str:
    segment = _INVALID_ASSET_CHARS.sub("_", str(value or "").strip()).strip().rstrip(" .")
    if not segment or segment in {".", ".."}:
        raise ValueError(f"GIF Size Limit: {label}不能为空或仅包含非法路径字符。")
    if segment.upper().split(".")[0] in _WINDOWS_RESERVED_NAMES or segment == "__all__":
        segment += "_"
    return segment


def _copy_to_asset_library(
    source_path: str, library_root: str, project: str, category: str
) -> str:
    target_dir = os.path.join(library_root, project, category)
    os.makedirs(target_dir, exist_ok=True)
    basename = os.path.basename(source_path)
    stem, extension = os.path.splitext(basename)
    index = 0
    while True:
        target_name = basename if index == 0 else f"{stem}_{index}{extension}"
        target_path = os.path.join(target_dir, target_name)
        try:
            destination = open(target_path, "xb")
        except FileExistsError:
            index += 1
            continue
        try:
            with destination:
                with open(source_path, "rb") as source:
                    shutil.copyfileobj(source, destination, length=1024 * 1024)
                destination.flush()
                os.fsync(destination.fileno())
        except BaseException:
            try:
                os.remove(target_path)
            except OSError:
                pass
            raise
        return target_path


def _register_gif_preview(path: str) -> str:
    token = f"{secrets.token_urlsafe(18)}.gif"
    with _PREVIEWS_LOCK:
        _PREVIEWS[token] = path
        while len(_PREVIEWS) > _PREVIEW_LIMIT:
            _PREVIEWS.pop(next(iter(_PREVIEWS)))
    return f"{_PREVIEW_ROUTE}/{token}"


@PromptServer.instance.routes.get(f"{_PREVIEW_ROUTE}/{{token}}")
async def _serve_gif_preview(request: web.Request) -> web.StreamResponse:
    token = request.match_info.get("token", "")
    with _PREVIEWS_LOCK:
        path = _PREVIEWS.get(token)
    if path is None or not os.path.isfile(path):
        raise web.HTTPNotFound()
    headers = {
        "Content-Type": "image/gif",
        "Cache-Control": "private, max-age=31536000, immutable",
        "X-Content-Type-Options": "nosniff",
    }
    return web.FileResponse(path, headers=headers)


def _as_uint8_rgb(images: torch.Tensor) -> np.ndarray:
    if not isinstance(images, torch.Tensor) or images.ndim != 4:
        raise ValueError("GIF Size Limit: images must be a tensor shaped [B, H, W, C].")
    count, height, width, channels = images.shape
    if count == 0 or height == 0 or width == 0 or channels < 3:
        raise ValueError("GIF Size Limit: images must contain RGB frames.")
    frames = np.empty((count, height, width, 3), dtype=np.uint8)
    for index in range(count):
        frame = images[index, ..., :3]
        if frame.dtype == torch.uint8:
            array = frame.detach().cpu().numpy()
        else:
            array = (
                frame.detach()
                .to(device="cpu", dtype=torch.float32)
                .clamp(0.0, 1.0)
                .mul(255.0)
                .round()
                .to(torch.uint8)
                .numpy()
            )
        frames[index] = array
    return frames


class SaveGIFSizeLimited:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "images": ("IMAGE",),
                "filename_prefix": (
                    "STRING",
                    {"default": "gif/limited", "tooltip": "GIF 输出路径前缀（相对于保存根目录：save_dir 留空时为 ComfyUI/output，填写后为该目录），可包含子目录"},
                ),
                "fps": (
                    "FLOAT",
                    {
                        "default": 24.0,
                        "min": 1.0,
                        "max": 120.0,
                        "step": 0.01,
                        "tooltip": "输入帧率；与 CreateVideo 的 fps 保持一致",
                    },
                ),
                "max_fps": (
                    "FLOAT",
                    {
                        "default": 12.0,
                        "min": 1.0,
                        "max": 60.0,
                        "step": 0.01,
                        "tooltip": "输出帧率上限：取不超过此值的最高整数抽帧帧率。压缩时锁定该帧率，不会为减小体积继续降帧；输入与上限均为 24 时输出固定 24 fps",
                    },
                ),
                "max_size_mb": (
                    "FLOAT",
                    {
                        "default": 2.0,
                        "min": 0.1,
                        "max": 100.0,
                        "step": 0.1,
                        "tooltip": "文件大小硬上限（MB，1 MB = 1,000,000 字节）",
                    },
                ),
                "colors": (
                    list(COLOR_CHOICES),
                    {
                        "default": AUTO_COLOR_CHOICE,
                        "tooltip": "自动：优先 256 色，只有缩到短边下限仍超过大小上限时才降至 128 色。选择 256 或 128 则固定该颜色数，不再自动降色。GIF 每帧最多 256 色",
                    },
                ),
                "min_short_side": (
                    "INT",
                    {
                        "default": DEFAULT_MIN_SHORT_SIDE,
                        "min": MIN_SHORT_SIDE_FLOOR,
                        "max": 8192,
                        "step": 1,
                        "tooltip": "压缩后短边的硬下限（像素），最低 240，低于 240 按 240 执行。先优先缩尺寸到不低于此值；原图短边不足 240 时放大到 240。装不下时不会降到 240 以下",
                    },
                ),
                "save_dir": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": False,
                        "tooltip": "保存根目录。留空：使用 ComfyUI/output；填写运行 ComfyUI 的机器上的绝对路径（如 H:\\GIF成品）：改用该目录。仍按 filename_prefix 组织子目录和文件名。支持 %USERPROFILE% 等环境变量",
                    },
                ),
                "asset_library": (
                    "BOOLEAN",
                    {
                        "default": True,
                        "label_on": "保存到 TE_MAN 资产库",
                        "label_off": "不保存到资产库",
                        "tooltip": "开启后，GIF 定稿并确认不超过大小上限后，额外复制一份到 TE_MAN 资产库（项目/分类）；原保存位置的文件保留。需要已安装 TE_MAN",
                    },
                ),
                "asset_project": (
                    "STRING",
                    {
                        "default": DEFAULT_ASSET_PROJECT,
                        "multiline": False,
                        "tooltip": "TE_MAN 资产库项目；不存在会自动创建。路径非法字符会替换为下划线",
                    },
                ),
                "asset_category": (
                    "STRING",
                    {
                        "default": DEFAULT_ASSET_CATEGORY,
                        "multiline": False,
                        "tooltip": "TE_MAN 资产库分类；不存在会自动创建。默认放入 GIF 分类，可改为 人物、产品 等已有分类。路径非法字符会替换为下划线",
                    },
                ),
            }
        }

    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("gif_info",)
    FUNCTION = "save_gif"
    CATEGORY = "image/animation"
    OUTPUT_NODE = True

    def save_gif(
        self,
        images,
        filename_prefix: str,
        fps: float,
        max_fps: float,
        max_size_mb: float,
        colors=AUTO_COLOR_CHOICE,
        min_short_side: int = DEFAULT_MIN_SHORT_SIDE,
        save_dir: str = "",
        asset_library: bool = True,
        asset_project: str = DEFAULT_ASSET_PROJECT,
        asset_category: str = DEFAULT_ASSET_CATEGORY,
    ):
        frames = _as_uint8_rgb(images)
        max_bytes = max(1, int(round(max_size_mb * 1_000_000)))
        save_root, custom_save_dir = _resolve_save_directory(save_dir)
        asset_enabled = bool(asset_library)
        asset_project = _normalize_asset_segment(asset_project, "资产库项目")
        asset_category = _normalize_asset_segment(asset_category, "资产库分类")
        asset_root = os.path.abspath(
            os.path.join(folder_paths.get_input_directory(), TE_MAN_DIRECTORY)
        )
        full_output_folder, basename, counter, _, _ = folder_paths.get_save_image_path(
            filename_prefix, save_root, frames.shape[2], frames.shape[1]
        )
        counter = int(counter)
        while True:
            filename = f"{basename}_{counter:05}_.gif"
            final_path = os.path.join(full_output_folder, filename)
            if not os.path.exists(final_path):
                break
            counter += 1
        os.makedirs(full_output_folder, exist_ok=True)
        temp_root = folder_paths.get_temp_directory()
        os.makedirs(temp_root, exist_ok=True)
        work_dir = tempfile.mkdtemp(prefix="gif_size_limit_", dir=temp_root)
        work_path = os.path.join(work_dir, "encoded.gif")
        staging_path = os.path.join(
            full_output_folder, f".{filename}.{uuid.uuid4().hex}.tmp"
        )
        published = False
        try:
            info = encode_gif_within_budget(
                frames,
                fps=float(fps),
                max_fps=float(max_fps),
                max_bytes=max_bytes,
                output_path=work_path,
                colors=colors,
                min_short_side=min_short_side,
            )
            # Windows keeps a moved file's DACL. Publish a fresh file in the output
            # folder so it inherits the folder's read permissions instead of the
            # private temporary directory's permissions.
            with open(work_path, "rb") as source, open(staging_path, "xb") as target:
                shutil.copyfileobj(source, target, 1024 * 1024)
                target.flush()
                os.fsync(target.fileno())
            os.replace(staging_path, final_path)
            published = True
        finally:
            if not published:
                try:
                    os.remove(staging_path)
                except FileNotFoundError:
                    pass
            shutil.rmtree(work_dir, ignore_errors=True)

        asset_path = ""
        asset_error = ""
        if asset_enabled:
            if os.path.isdir(asset_root):
                try:
                    asset_path = _copy_to_asset_library(
                        final_path, asset_root, asset_project, asset_category
                    )
                except OSError as exc:
                    LOGGER.exception("[GIF Size Limit] failed to add %s to TE_MAN asset library", final_path)
                    raise RuntimeError(
                        f"GIF 已保存到 {final_path}，但复制到 TE_MAN 资产库失败：{exc}"
                    ) from exc
            else:
                asset_error = f"未找到 TE_MAN 资产库目录：{asset_root}"
                LOGGER.warning("[GIF Size Limit] %s; GIF saved without adding it to the asset library", asset_error)

        subfolder = os.path.relpath(full_output_folder, save_root).replace(os.sep, "/")
        if subfolder == ".":
            subfolder = ""
        report = dict(info)
        report.update(
            {
                "filename": filename,
                "subfolder": subfolder,
                "fullpath": final_path,
                "save_root": save_root,
                "custom_save_dir": custom_save_dir,
                "asset_library_requested": asset_enabled,
                "asset_saved": bool(asset_path),
                "asset_project": asset_project,
                "asset_category": asset_category,
                "asset_path": asset_path,
                "asset_error": asset_error,
            }
        )
        LOGGER.info(
            "[GIF Size Limit] saved %s | %dx%d | %.3f fps | %d colors | %.3f MB / %.3f MB | %d encode attempts in %.2fs",
            final_path,
            report["width"],
            report["height"],
            report["fps"],
            report["colors"],
            report["size_bytes"] / 1_000_000,
            max_bytes / 1_000_000,
            report["encode_attempts"],
            report["total_seconds"],
        )
        if asset_path:
            LOGGER.info("[GIF Size Limit] added to TE_MAN asset library: %s", asset_path)
        preview_url = _register_gif_preview(final_path)
        preview = {
            "filename": filename,
            "subfolder": subfolder,
            "type": "output",
            "format": "image/gif",
            "frame_rate": report["fps"],
            "fullpath": final_path,
            "width": report["width"],
            "height": report["height"],
            "file_size": report["size_bytes"],
            "colors": report["colors"],
            "url": preview_url,
        }
        return {
            "ui": {"images": [preview]},
            "result": (json.dumps(report, ensure_ascii=False),),
        }


NODE_CLASS_MAPPINGS = {"SaveGIFSizeLimited": SaveGIFSizeLimited}
NODE_DISPLAY_NAME_MAPPINGS = {
    "SaveGIFSizeLimited": "Save GIF (Size Limit / 自动限体积)"
}

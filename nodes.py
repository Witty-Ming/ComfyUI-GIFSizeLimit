from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import uuid

import numpy as np
import torch

import folder_paths

from .gif_encoder import (
    AUTO_COLOR_CHOICE,
    COLOR_CHOICES,
    DEFAULT_MIN_SHORT_SIDE,
    MIN_SHORT_SIDE_FLOOR,
    encode_gif_within_budget,
)

LOGGER = logging.getLogger(__name__)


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
                    {"default": "gif/limited", "tooltip": "GIF 输出路径前缀（相对于 ComfyUI/output）"},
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
    ):
        frames = _as_uint8_rgb(images)
        max_bytes = max(1, int(round(max_size_mb * 1_000_000)))
        output_dir = folder_paths.get_output_directory()
        full_output_folder, basename, counter, _, _ = folder_paths.get_save_image_path(
            filename_prefix, output_dir, frames.shape[2], frames.shape[1]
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

        subfolder = os.path.relpath(full_output_folder, output_dir).replace(os.sep, "/")
        if subfolder == ".":
            subfolder = ""
        report = dict(info)
        report.update(
            {
                "filename": filename,
                "subfolder": subfolder,
                "fullpath": final_path,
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
        }
        return {
            "ui": {"gifs": [preview]},
            "result": (json.dumps(report, ensure_ascii=False),),
        }


NODE_CLASS_MAPPINGS = {"SaveGIFSizeLimited": SaveGIFSizeLimited}
NODE_DISPLAY_NAME_MAPPINGS = {
    "SaveGIFSizeLimited": "Save GIF (Size Limit / 自动限体积)"
}

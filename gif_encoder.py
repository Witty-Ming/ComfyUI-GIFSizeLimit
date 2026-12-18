from __future__ import annotations

import logging
import math
import os
import shutil
import subprocess
import time
from dataclasses import dataclass

import numpy as np

LOGGER = logging.getLogger(__name__)

AUTO_COLOR_CHOICE = "auto（256→128）"
COLOR_CHOICES = (AUTO_COLOR_CHOICE, "256", "128")
MIN_SHORT_SIDE_FLOOR = 240
DEFAULT_MIN_SHORT_SIDE = MIN_SHORT_SIDE_FLOOR


@dataclass(frozen=True)
class PaletteProfile:
    colors: int
    dither: str
    bayer_scale: int | None = None


PALETTE_PROFILES = {
    256: PaletteProfile(256, "none"),
    128: PaletteProfile(128, "bayer", 5),
}


def _resolve_colors(colors) -> tuple[int, tuple[int, ...]]:
    if isinstance(colors, bool):
        raise ValueError("GIF Size Limit: invalid colors option.")
    choice = str(colors).strip()
    if choice == AUTO_COLOR_CHOICE or choice == "auto":
        return 256, (128,)
    if choice in {"256", "128"}:
        count = int(choice)
        return count, ()
    raise ValueError(
        "GIF Size Limit: colors must be auto（256→128）, 256 or 128."
    )


def _find_ffmpeg() -> str:
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.isfile(exe):
            return exe
    except Exception:
        pass
    exe = os.environ.get("FFMPEG_PATH") or shutil.which("ffmpeg")
    if exe and os.path.isfile(exe):
        return exe
    raise RuntimeError("GIF Size Limit: ffmpeg was not found (imageio_ffmpeg is required).")


def _output_height(width: int, src_width: int, src_height: int) -> int:
    height = int(round(width * src_height / src_width / 2.0)) * 2
    return max(2, height)


def _minimum_width(src_width: int, src_height: int, min_short_side: int) -> int:
    def even_up(value: float) -> int:
        number = max(2, int(math.ceil(value)))
        return number + number % 2

    width = max(
        even_up(min_short_side),
        even_up(min_short_side * src_width / src_height),
    )
    while width < min_short_side or _output_height(width, src_width, src_height) < min_short_side:
        width += 2
    return width


def _filter_graph(width: int, height: int, profile: PaletteProfile) -> str:
    palettegen = (
        f"palettegen=max_colors={profile.colors}:stats_mode=full:reserve_transparent=0"
    )
    paletteuse = f"paletteuse=dither={profile.dither}:diff_mode=rectangle:new=0"
    if profile.dither == "bayer":
        paletteuse += f":bayer_scale={profile.bayer_scale}"
    return (
        f"[0:v]scale={width}:{height}:flags=lanczos,split[a][b];"
        f"[a]{palettegen}[p];[b][p]{paletteuse}[out]"
    )


class _BudgetEncoder:
    def __init__(
        self,
        frames: np.ndarray,
        source_fps: float,
        max_fps: float,
        max_bytes: int,
        ffmpeg: str,
        work_path: str,
        color_policy: tuple[int, tuple[int, ...]],
        min_short_side: int,
    ):
        self.frames = frames
        self.source_fps = source_fps
        self.max_bytes = max_bytes
        self.ffmpeg = ffmpeg
        self.work_path = work_path
        self.max_colors, self.fallback_colors = color_policy
        self.min_short_side = min_short_side
        self.frame_count, self.src_height, self.src_width, channels = frames.shape
        if channels != 3:
            raise ValueError("GIF Size Limit: expected RGB frames.")
        minimum_width = _minimum_width(
            self.src_width, self.src_height, self.min_short_side
        )
        # Small sources are upscaled to honour the hard minimum short side.
        self.min_width = minimum_width
        self.max_width = max(self.src_width - (self.src_width % 2), minimum_width)
        self.step = max(1, math.ceil(self.source_fps / max_fps - 1e-9))
        self.fps = self.source_fps / self.step
        self.attempts = 0
        self.encode_seconds = 0.0

    def encode(self, width: int, profile: PaletteProfile) -> int:
        height = _output_height(width, self.src_width, self.src_height)
        args = [
            self.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{self.src_width}x{self.src_height}",
            "-framerate",
            f"{self.fps:.6f}",
            "-i",
            "pipe:0",
            "-filter_complex",
            _filter_graph(width, height, profile),
            "-map",
            "[out]",
            "-an",
            "-loop",
            "0",
            "-f",
            "gif",
            self.work_path,
        ]
        started = time.perf_counter()
        proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        try:
            try:
                for index in range(0, self.frame_count, self.step):
                    proc.stdin.write(memoryview(self.frames[index]))
            except BrokenPipeError:
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            stderr = proc.stderr.read()
            returncode = proc.wait()
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        finally:
            proc.stderr.close()
        self.attempts += 1
        self.encode_seconds += time.perf_counter() - started
        if returncode != 0 or not os.path.isfile(self.work_path):
            detail = stderr.decode("utf-8", "replace").strip()[-1000:]
            raise RuntimeError(f"GIF Size Limit: ffmpeg encoding failed: {detail}")
        size = os.path.getsize(self.work_path)
        LOGGER.debug(
            "[GIF Size Limit] trial fps=%.3f width=%d height=%d colors=%d dither=%s -> %d bytes",
            self.fps,
            width,
            height,
            profile.colors,
            profile.dither,
            size,
        )
        return size

    def _largest_fitting_width(
        self, profile: PaletteProfile
    ) -> tuple[int, int] | None:
        max_size = self.encode(self.max_width, profile)
        if max_size <= self.max_bytes:
            return self.max_width, max_size
        if self.min_width == self.max_width:
            return None
        min_size = self.encode(self.min_width, profile)
        if min_size > self.max_bytes:
            return None
        lo, lo_size = self.min_width, min_size
        hi = self.max_width
        while hi - lo > 2:
            mid = lo + (hi - lo) // 2
            mid -= mid % 2
            if mid <= lo or mid >= hi:
                break
            mid_size = self.encode(mid, profile)
            if mid_size <= self.max_bytes:
                lo, lo_size = mid, mid_size
            else:
                hi = mid
        return lo, lo_size

    def fit(self) -> tuple[int, PaletteProfile, int]:
        primary = PALETTE_PROFILES[self.max_colors]
        found = self._largest_fitting_width(primary)
        if found is not None:
            return found[0], primary, found[1]
        for color_count in self.fallback_colors:
            profile = PALETTE_PROFILES[color_count]
            size = self.encode(self.min_width, profile)
            if size <= self.max_bytes:
                return self.min_width, profile, size
        tried = " -> ".join(
            str(count) for count in (self.max_colors, *self.fallback_colors)
        )
        raise RuntimeError(
            f"GIF Size Limit: cannot fit within {self.max_bytes} bytes while keeping "
            f"{self.fps:g} fps and a minimum short side of {self.min_short_side} px "
            f"(tried {tried} colours). Raise max_size_mb, lower max_fps to "
            "allow frame dropping, or choose a colour policy that fits this budget."
        )


def encode_gif_within_budget(
    frames: np.ndarray,
    fps: float,
    max_bytes: int,
    output_path: str,
    max_fps: float = 12.0,
    colors=AUTO_COLOR_CHOICE,
    min_short_side: int = DEFAULT_MIN_SHORT_SIDE,
) -> dict:
    if not isinstance(frames, np.ndarray) or frames.dtype != np.uint8:
        raise TypeError("GIF Size Limit: frames must be a uint8 numpy array.")
    if frames.ndim != 4 or frames.shape[-1] != 3 or frames.shape[0] == 0:
        raise ValueError("GIF Size Limit: frames must have shape [N, H, W, 3].")
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError("GIF Size Limit: fps must be a positive number.")
    if not math.isfinite(max_fps) or max_fps <= 0:
        raise ValueError("GIF Size Limit: max_fps must be a positive number.")
    if max_bytes <= 0:
        raise ValueError("GIF Size Limit: max_bytes must be positive.")
    if isinstance(min_short_side, bool) or not isinstance(min_short_side, (int, np.integer)):
        raise ValueError("GIF Size Limit: min_short_side must be a positive integer.")
    min_short_side = int(min_short_side)
    if min_short_side < 1:
        raise ValueError("GIF Size Limit: min_short_side must be a positive integer.")
    if min_short_side < MIN_SHORT_SIDE_FLOOR:
        LOGGER.info(
            "[GIF Size Limit] min_short_side %d is below the hard floor; using %d.",
            min_short_side,
            MIN_SHORT_SIDE_FLOOR,
        )
        min_short_side = MIN_SHORT_SIDE_FLOOR
    color_policy = _resolve_colors(colors)
    frames = np.ascontiguousarray(frames)
    started = time.perf_counter()
    ffmpeg = _find_ffmpeg()
    encoder = _BudgetEncoder(
        frames,
        float(fps),
        float(max_fps),
        int(max_bytes),
        ffmpeg,
        output_path,
        color_policy,
        min_short_side,
    )
    width, profile, measured_size = encoder.fit()
    for _ in range(3):
        final_size = encoder.encode(width, profile)
        if final_size <= max_bytes:
            break
        width -= 2
        if width < encoder.min_width:
            raise RuntimeError("GIF Size Limit: unable to stabilize the output size.")
    else:
        raise RuntimeError("GIF Size Limit: unable to stabilize the output size.")
    selected_frames = (encoder.frame_count + encoder.step - 1) // encoder.step
    height = _output_height(width, encoder.src_width, encoder.src_height)
    return {
        "width": width,
        "height": height,
        "fps": round(encoder.fps, 3),
        "fps_locked": True,
        "source_fps": float(fps),
        "frame_step": encoder.step,
        "frames": selected_frames,
        "colors": profile.colors,
        "colors_requested": encoder.max_colors,
        "colors_reduced": profile.colors != encoder.max_colors,
        "dither": profile.dither,
        "dither_scale": profile.bayer_scale,
        "min_short_side": min_short_side,
        "short_side": min(width, height),
        "size_bytes": final_size,
        "max_bytes": int(max_bytes),
        "size_mb": round(final_size / 1_000_000, 3),
        "encode_attempts": encoder.attempts,
        "encode_seconds": round(encoder.encode_seconds, 2),
        "total_seconds": round(time.perf_counter() - started, 2),
    }

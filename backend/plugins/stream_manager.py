"""Shared RTSP -> FFmpeg MJPEG & JPEG snapshot media proxy for DVRs and IP cameras."""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
from collections.abc import AsyncIterator
from functools import lru_cache


@lru_cache(maxsize=1)
def get_ffmpeg_executable() -> str:
    """Resolve FFmpeg binary from PATH or bundled imageio-ffmpeg."""
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe:
            return exe
    except Exception:
        pass
    raise RuntimeError("FFmpeg executable not found. Install ffmpeg or imageio-ffmpeg.")


async def capture_rtsp_snapshot(rtsp_url: str, timeout_s: float = 9.0) -> bytes:
    """Grab a single JPEG frame from an RTSP stream using FFmpeg."""
    ffmpeg = get_ffmpeg_executable()
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-rtsp_transport",
        "tcp",
        "-i",
        rtsp_url,
        "-frames:v",
        "1",
        "-q:v",
        "4",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "pipe:1",
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError("Timed out capturing snapshot from RTSP stream")

    if proc.returncode != 0 or not stdout:
        err_msg = stderr.decode("utf-8", errors="ignore").strip() or f"FFmpeg exited with code {proc.returncode}"
        raise RuntimeError(err_msg)
    return stdout


async def iter_rtsp_jpeg_frames(
    rtsp_url: str,
    *,
    fps: int = 10,
    max_width: int = 960,
    quality: int = 5,
) -> AsyncIterator[bytes]:
    """Spawn FFmpeg and yield individual JPEG frames decoded from an RTSP stream."""
    ffmpeg = get_ffmpeg_executable()
    safe_fps = max(1, min(25, fps))
    safe_width = max(320, min(1920, max_width))
    safe_q = max(2, min(15, quality))

    # Normalize non-square pixel aspect ratio (e.g. PAL D1/CIF sub-streams) before capping width
    vf_filter = f"scale='trunc(iw*sar/2)*2':ih,scale='min({safe_width},iw)':-2,setsar=1"

    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-rtsp_transport",
        "tcp",
        "-fflags",
        "nobuffer",
        "-flags",
        "low_delay",
        "-analyzeduration",
        "5000000",
        "-probesize",
        "5000000",
        "-i",
        rtsp_url,
        "-an",
        "-vf",
        vf_filter,
        "-r",
        str(safe_fps),
        "-q:v",
        str(safe_q),
        "-f",
        "mjpeg",
        "pipe:1",
    ]

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )

    buffer = bytearray()
    soi = b"\xff\xd8"
    eoi = b"\xff\xd9"

    yielded_any = False
    try:
        assert proc.stdout is not None
        while True:
            chunk = await proc.stdout.read(16384)
            if not chunk:
                break
            buffer.extend(chunk)

            while True:
                start = buffer.find(soi)
                if start == -1:
                    if len(buffer) > 262144:
                        buffer.clear()
                    break
                end = buffer.find(eoi, start + 2)
                if end == -1:
                    if start > 0:
                        del buffer[:start]
                    break

                frame = bytes(buffer[start : end + 2])
                del buffer[: end + 2]
                yielded_any = True
                yield frame

        rc = await proc.wait()
        if not yielded_any and rc != 0:
            err_msg = ""
            if proc.stderr is not None:
                err_bytes = await proc.stderr.read()
                err_lines = [ln.strip() for ln in err_bytes.decode("utf-8", errors="ignore").splitlines() if ln.strip()]
                if err_lines:
                    err_msg = re.sub(r"(rtsp://[^:\s/@]+:)[^@\s]+@", r"\1***@", err_lines[-1])
            raise RuntimeError(err_msg or f"FFmpeg exited with code {rc}")
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()


async def stream_rtsp_mjpeg(
    rtsp_url: str,
    *,
    fps: int = 10,
    max_width: int = 960,
    quality: int = 5,
) -> AsyncIterator[bytes]:
    """Transcode an RTSP stream to an infinite multipart MJPEG byte stream."""
    async for frame in iter_rtsp_jpeg_frames(
        rtsp_url, fps=fps, max_width=max_width, quality=quality
    ):
        header = (
            b"--frame\r\n"
            b"Content-Type: image/jpeg\r\n"
            + f"Content-Length: {len(frame)}\r\n\r\n".encode("ascii")
        )
        yield header + frame + b"\r\n"

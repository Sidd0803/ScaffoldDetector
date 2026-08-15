from __future__ import annotations

import json
import re
import shutil
import urllib.request
from pathlib import Path

from .models import Camera


def slug_camera_name(name: str) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9]+", "_", name)).strip("_")


def fetch_dot_cameras(api_url: str, timeout_s: int = 30) -> list[Camera]:
    with urllib.request.urlopen(api_url, timeout=timeout_s) as response:
        raw = json.load(response)
    cameras: list[Camera] = []
    for item in raw:
        try:
            cameras.append(
                Camera(
                    camera_id=str(item["id"]),
                    name=str(item["name"]),
                    latitude=float(item["latitude"]),
                    longitude=float(item["longitude"]),
                    area=str(item.get("area") or ""),
                    is_online=str(item.get("isOnline", "")).lower() == "true",
                    image_url=str(item.get("imageUrl") or ""),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return cameras


def attach_local_snapshots(cameras: list[Camera], frame_dir: Path) -> list[Camera]:
    if not frame_dir.exists():
        return cameras
    by_slug = {path.stem: path for path in frame_dir.glob("*.jpg")}
    attached: list[Camera] = []
    for camera in cameras:
        path = by_slug.get(slug_camera_name(camera.name))
        if path:
            attached.append(Camera(**{**camera.__dict__, "local_image_path": str(path)}))
        else:
            attached.append(camera)
    return attached


def materialize_snapshot(camera: Camera, output_dir: Path, use_live: bool) -> str | None:
    output_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{slug_camera_name(camera.name) or camera.camera_id}.jpg"
    destination = output_dir / filename
    if camera.local_image_path and not use_live:
        shutil.copyfile(camera.local_image_path, destination)
        return str(destination)
    if not camera.image_url or not camera.is_online:
        return None
    try:
        with urllib.request.urlopen(camera.image_url, timeout=20) as response:
            destination.write_bytes(response.read())
        return str(destination)
    except OSError:
        return None


from __future__ import annotations

from pathlib import Path


def is_gs_uri(value: str | Path) -> bool:
    return str(value).startswith("gs://")


def parse_gs_uri(uri: str) -> tuple[str, str]:
    if not uri.startswith("gs://"):
        raise ValueError(f"Not a GCS URI: {uri}")
    bucket, _, blob = uri[5:].partition("/")
    if not bucket or not blob:
        raise ValueError(f"GCS URI must include bucket and object prefix: {uri}")
    return bucket, blob


def _client():
    try:
        from google.cloud import storage
    except ImportError as exc:
        raise RuntimeError("Install google-cloud-storage to use GCS features") from exc
    return storage.Client()


def download_to_path(uri: str, destination: Path) -> Path:
    bucket_name, blob_name = parse_gs_uri(uri)
    destination.parent.mkdir(parents=True, exist_ok=True)
    _client().bucket(bucket_name).blob(blob_name).download_to_filename(destination)
    return destination


def read_text(uri: str) -> str:
    bucket_name, blob_name = parse_gs_uri(uri)
    return _client().bucket(bucket_name).blob(blob_name).download_as_text()


def upload_file(local_path: Path, destination_uri: str) -> str:
    bucket_name, blob_name = parse_gs_uri(destination_uri)
    _client().bucket(bucket_name).blob(blob_name).upload_from_filename(local_path)
    return destination_uri


def upload_directory(local_dir: Path, destination_prefix_uri: str) -> list[str]:
    uploaded: list[str] = []
    prefix = destination_prefix_uri.rstrip("/")
    for path in local_dir.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(local_dir).as_posix()
        uploaded.append(upload_file(path, f"{prefix}/{relative}"))
    return uploaded


def local_to_gs_uri(local_path: Path, run_dir: Path, destination_prefix_uri: str | None) -> str | None:
    if not destination_prefix_uri:
        return None
    try:
        relative = local_path.relative_to(run_dir).as_posix()
    except ValueError:
        return None
    return f"{destination_prefix_uri.rstrip('/')}/{relative}"


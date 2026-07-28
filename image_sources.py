"""یکسان‌سازی منبع تصاویر محلی و Google Drive برای خط پردازش OCR."""

import os
from dataclasses import dataclass
from datetime import datetime

import config
import google_drive
import image_preprocessor


SOURCE_LOCAL = "local"
SOURCE_GOOGLE_DRIVE = "google_drive"
SUPPORTED_SOURCES = {SOURCE_LOCAL, SOURCE_GOOGLE_DRIVE}


class ImageSourceError(RuntimeError):
    """ورودی منبع تصویر معتبر یا قابل دسترس نیست."""


@dataclass(frozen=True)
class SourceImage:
    source_key: str
    filename: str
    local_path: str
    size: int
    modified_time: str
    original_reference: str
    drive_image: object = None


@dataclass(frozen=True)
class SourceListing:
    source_type: str
    reference: str
    display_name: str
    images: tuple


@dataclass(frozen=True)
class SourceWorkspace:
    download_directory: str
    compressed_directory: str


def normalize_source_type(value: str) -> str:
    source_type = str(value or SOURCE_LOCAL).strip().lower()
    if source_type not in SUPPORTED_SOURCES:
        raise ImageSourceError("نوع منبع تصاویر معتبر نیست.")
    return source_type


def list_images(source_type: str, reference: str) -> SourceListing:
    source_type = normalize_source_type(source_type)
    reference = str(reference or "").strip()
    if source_type == SOURCE_LOCAL:
        if not reference or not os.path.isdir(reference):
            raise ImageSourceError("مسیر پوشه محلی معتبر نیست.")
        absolute = os.path.abspath(reference)
        images = []
        for name in sorted(os.listdir(absolute)):
            path = os.path.join(absolute, name)
            if (
                os.path.isfile(path)
                and image_preprocessor.is_supported_image_path(path)
            ):
                try:
                    size = os.path.getsize(path)
                except OSError:
                    size = 0
                images.append(SourceImage(
                    source_key="local:" + name,
                    filename=name,
                    local_path=path,
                    size=size,
                    modified_time="",
                    original_reference=path,
                ))
        return SourceListing(
            source_type=source_type,
            reference=absolute,
            display_name=absolute,
            images=tuple(images),
        )

    try:
        drive_listing = google_drive.list_images(reference)
    except google_drive.GoogleDriveError as exc:
        raise ImageSourceError(str(exc)) from exc
    images = tuple(
        SourceImage(
            source_key="drive:" + item.file_id,
            filename=item.name,
            local_path="",
            size=item.size,
            modified_time=item.modified_time,
            original_reference=(
                item.web_view_link
                or f"https://drive.google.com/file/d/{item.file_id}/view"
            ),
            drive_image=item,
        )
        for item in drive_listing.images
    )
    return SourceListing(
        source_type=source_type,
        reference=drive_listing.folder_id,
        display_name=drive_listing.folder_name,
        images=images,
    )


def duplicate_decision(image: SourceImage, decisions: dict) -> str:
    decisions = decisions if isinstance(decisions, dict) else {}
    return str(
        decisions.get(
            image.source_key,
            decisions.get(image.filename, "reprocess"),
        )
    )


def create_workspace(
    source_type: str,
    source_reference: str,
    job_id: str,
) -> SourceWorkspace:
    source_type = normalize_source_type(source_type)
    job_suffix = (
        f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{job_id[:8]}"
    )
    if source_type == SOURCE_LOCAL:
        compressed = os.path.join(
            os.path.abspath(source_reference),
            "_ai_id_ocr_jpeg",
            job_suffix,
        )
        os.makedirs(compressed, exist_ok=False)
        return SourceWorkspace(
            download_directory="",
            compressed_directory=compressed,
        )

    root = os.path.join(
        config.BASE_DIR, "_ai_id_ocr_drive", job_suffix
    )
    downloads = os.path.join(root, "original")
    compressed = os.path.join(root, "jpeg")
    os.makedirs(downloads, exist_ok=False)
    os.makedirs(compressed, exist_ok=False)
    return SourceWorkspace(
        download_directory=downloads,
        compressed_directory=compressed,
    )


def materialize_image(
    image: SourceImage,
    workspace: SourceWorkspace,
    *,
    sequence: int,
) -> str:
    if image.local_path:
        return image.local_path
    if image.drive_image is None:
        raise ImageSourceError(
            f"اطلاعات دانلود «{image.filename}» کامل نیست."
        )
    try:
        return google_drive.download_image(
            image.drive_image,
            workspace.download_directory,
            sequence=sequence,
        )
    except google_drive.GoogleDriveError as exc:
        raise ImageSourceError(str(exc)) from exc


def created_at_from_source(image: SourceImage) -> str:
    if not image.modified_time:
        return ""
    try:
        parsed = datetime.fromisoformat(
            image.modified_time.replace("Z", "+00:00")
        )
        return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError, OSError):
        return ""

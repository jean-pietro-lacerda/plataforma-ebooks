from datetime import datetime, timezone
from io import BytesIO
from logging import getLogger
from pathlib import Path
from uuid import uuid4
import warnings

import cloudinary
import httpx
from cloudinary import uploader
from cloudinary.exceptions import Error as CloudinaryError
from cloudinary.utils import cloudinary_url
from fastapi import HTTPException, UploadFile
from PIL import Image, UnidentifiedImageError

from app.core.config import settings

logger = getLogger(__name__)
CLOUDINARY_PREFIX = "cloudinary:"
CLOUDINARY_ENABLED = all((
    settings.cloudinary_cloud_name,
    settings.cloudinary_api_key,
    settings.cloudinary_api_secret,
))
if CLOUDINARY_ENABLED:
    cloudinary.config(
        cloud_name=settings.cloudinary_cloud_name,
        api_key=settings.cloudinary_api_key,
        api_secret=settings.cloudinary_api_secret,
        secure=True,
    )

MAX_IMAGE_SIZE = 5 * 1024 * 1024
IMAGE_FORMATS = {"image/jpeg": ("JPEG", ".jpg"), "image/png": ("PNG", ".png"), "image/webp": ("WEBP", ".webp")}


def apply_news_changes(news, values):
    for key, value in values.items():
        setattr(news, key, value)
    if news.publicada and news.data_publicacao is None:
        news.data_publicacao = datetime.now(timezone.utc)


def save_image(upload: UploadFile) -> str:
    expected = IMAGE_FORMATS.get(upload.content_type)
    if expected is None:
        raise HTTPException(415, "Use imagens JPEG, PNG ou WebP")
    data = upload.file.read(MAX_IMAGE_SIZE + 1)
    if len(data) > MAX_IMAGE_SIZE:
        raise HTTPException(413, "A imagem deve ter no máximo 5 MiB")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as image:
                if image.format != expected[0]:
                    raise ValueError("Formato incompatível")
                image.verify()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise HTTPException(415, "Imagem inválida")
    filename = uuid4().hex + expected[1]
    if CLOUDINARY_ENABLED:
        public_id = f"ebooks-news/{Path(filename).stem}"
        try:
            uploader.upload(
                (filename, data), public_id=public_id, resource_type="image",
                type="authenticated", overwrite=False, timeout=15,
            )
        except CloudinaryError as exc:
            raise HTTPException(502, "Não foi possível armazenar a imagem") from exc
        return f"{CLOUDINARY_PREFIX}ebooks-news/{filename}"

    directory = Path(settings.news_upload_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    try:
        path.write_bytes(data)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return filename


def discard_image(reference: str) -> None:
    try:
        if reference.startswith(CLOUDINARY_PREFIX):
            public_id, _ = reference.removeprefix(CLOUDINARY_PREFIX).rsplit(".", 1)
            uploader.destroy(public_id, resource_type="image", type="authenticated", timeout=10)
        else:
            (Path(settings.news_upload_dir) / reference).unlink(missing_ok=True)
    except (CloudinaryError, OSError) as exc:
        logger.warning("Falha ao descartar imagem após rollback (%s)", type(exc).__name__)


def fetch_cloudinary_image(reference: str) -> tuple[bytes, str]:
    if not CLOUDINARY_ENABLED:
        raise HTTPException(503, "Armazenamento de imagens indisponível")
    public_id, extension = reference.removeprefix(CLOUDINARY_PREFIX).rsplit(".", 1)
    url, _ = cloudinary_url(
        public_id, format=extension, resource_type="image", type="authenticated", sign_url=True
    )
    try:
        response = httpx.get(url, timeout=10)
        if response.status_code == 404:
            raise HTTPException(404, "Imagem não encontrada")
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Não foi possível carregar a imagem") from exc

    media_type = response.headers.get("content-type", "").split(";", 1)[0]
    if media_type not in IMAGE_FORMATS:
        raise HTTPException(502, "Não foi possível carregar a imagem")
    return response.content, media_type

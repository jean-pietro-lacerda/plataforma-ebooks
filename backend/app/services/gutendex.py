import re
from asyncio import timeout
from collections import OrderedDict
from logging import getLogger
from time import monotonic
from typing import Any, NoReturn

import httpx
from fastapi import HTTPException, status

from app.core.config import settings
from app.schemas.books import BookListResponse, BookResponse
from app.services.gutenberg_archive import GUTENBERG_MIRROR, fetch_archive_catalog, fetch_mirror_book

logger = getLogger(__name__)

GUTENDEX_BASE_URL = str(settings.gutendex_base_url).rstrip("/")
GUTENDEX_TIMEOUT = httpx.Timeout(60.0, connect=10.0)
BOOK_REQUEST_TIMEOUT = 10.0
CATALOG_TOPIC_RETRY_AFTER = 4.0
CATALOG_CACHE_TTL = 300
CATALOG_CACHE_SIZE = 128
ARCHIVE_FALLBACK_TTL = 600
_archive_fallback_until = 0.0
_catalog_cache: OrderedDict[str, tuple[float, BookListResponse]] = OrderedDict()

INVALID_PAYLOAD_MESSAGE = "O serviço de livros (Gutendex) retornou uma resposta inválida."

_DOWNLOAD_MIME_PREFERENCE = (
    "application/epub+zip",
    "text/html",
    "text/html; charset=utf-8",
)


_FORBIDDEN_HEADER_PATTERNS = {
    "server": r"cloudflare|nginx|apache|cloudfront|gunicorn|uvicorn",
    "content-type": r"application/(?:json|problem\+json|octet-stream)|text/(?:html|plain)",
    "cf-ray": r"[a-f0-9]{16,32}(?:-[a-z]{3})?",
    "cf-mitigated": r"challenge",
    "cf-cache-status": r"HIT|MISS|DYNAMIC|BYPASS|EXPIRED|STALE|REVALIDATED|UPDATING",
    "retry-after": r"[0-9]{1,10}",
}
_FORBIDDEN_BODY_MARKERS = re.compile(
    r"\b(?:sorry, you have been blocked|you are unable to access|attention required|"
    r"just a moment|access denied|request blocked|forbidden|captcha|"
    r"(?:error(?: code)?|code)\s*[:#]?\s*(?:403|1006|1007|1008|1010|1015|1020))\b",
    re.IGNORECASE,
)


def _log_forbidden_response(response: httpx.Response) -> None:
    headers = {}
    for name, pattern in _FORBIDDEN_HEADER_PATTERNS.items():
        value = response.headers.get(name, "").split(";", 1)[0].strip()
        if name == "server":
            value = value.split("/", 1)[0]
        if re.fullmatch(pattern, value, re.IGNORECASE):
            headers[name] = value

    body = response.content[:16384].decode("utf-8", errors="replace")
    text = " ".join(re.sub(r"<[^>]*>", " ", body).split())
    excerpts = dict.fromkeys(_FORBIDDEN_BODY_MARKERS.findall(text))
    snippet = " | ".join(excerpts)[:200] or "sem mensagem de bloqueio reconhecível"
    logger.warning(
        "Gutendex recusou a consulta: status=%s headers=%s corpo=%s",
        response.status_code, headers, snippet,
    )


def _pick_cover_url(formats: dict[str, str]) -> str | None:
    url = formats.get("image/jpeg")
    if url and url.startswith("https://www.gutenberg.org/cache/epub/"):
        return url.replace("https://www.gutenberg.org/", "https://gutenberg.pglaf.org/", 1)
    return url


def _pick_download_url(formats: dict[str, str]) -> str | None:
    for mime in _DOWNLOAD_MIME_PREFERENCE:
        url = formats.get(mime)
        if url:
            return url

    for mime, url in formats.items():
        if mime.startswith("text/html"):
            return url

    return formats.get("text/plain")


def _mirror_file_url(url: str | None, book_id: int) -> str | None:
    if not url:
        return None
    base = f"{GUTENBERG_MIRROR}/{book_id}/pg{book_id}"
    if url.startswith(base + ".") or url.startswith(base + "-"):
        return url
    official = f"https://www.gutenberg.org/ebooks/{book_id}"
    for suffix, mirror_suffix in (
        (".html.images", "-images.html"),
        (".epub3.images", "-images-3.epub"),
        (".epub.images", ".epub"),
        (".epub.noimages", ".epub"),
        (".txt.utf-8", ".txt"),
    ):
        if url == official + suffix:
            return base + mirror_suffix
    generated = f"https://www.gutenberg.org/cache/epub/{book_id}/pg{book_id}"
    if url == generated + "-images.html":
        return base + "-images.html"
    return None


def _normalize_formats(formats: Any) -> dict[str, str]:
    if formats is None:
        formats = {}
    if not isinstance(formats, dict) or any(
        not isinstance(mime, str) or not isinstance(url, str)
        for mime, url in formats.items()
    ):
        raise ValueError("Formatos inválidos na resposta externa")
    return formats


def normalize_book(raw: dict[str, Any]) -> BookResponse:
    if not isinstance(raw, dict) or type(raw.get("id")) is not int or raw["id"] <= 0:
        raise ValueError("Identificador de livro inválido na resposta externa")
    if raw.get("title") is not None and not isinstance(raw["title"], str):
        raise ValueError("Título inválido na resposta externa")
    if raw.get("authors") is not None and not isinstance(raw["authors"], list):
        raise ValueError("Autores inválidos na resposta externa")
    formats = _normalize_formats(raw.get("formats"))
    authors = [
        author.get("name", "").strip()
        for author in (raw.get("authors") or [])
        if author.get("name")
    ]

    summaries = raw.get("summaries")
    descricao = (
        [summary.strip() for summary in summaries if isinstance(summary, str) and summary.strip()]
        if isinstance(summaries, list)
        else []
    )

    book_id = raw["id"]
    download_url = _pick_download_url(formats)
    reading_url = None
    for media_type in ("text/html", "text/plain"):
        for mime, url in formats.items():
            if mime.split(";", 1)[0] == media_type:
                reading_url = _mirror_file_url(url, book_id)
                if reading_url:
                    break
        if reading_url:
            break

    return BookResponse(
        id=book_id,
        titulo=raw.get("title") or "Sem título",
        autores=authors,
        descricao=descricao,
        url_capa=_pick_cover_url(formats),
        link_download=download_url,
        url_pagina_oficial=f"https://www.gutenberg.org/ebooks/{book_id}",
        url_leitura_alternativa=reading_url,
        link_download_alternativo=_mirror_file_url(download_url, book_id),
    )


def normalize_book_list(raw: dict[str, Any]) -> BookListResponse:
    if (
        type(raw.get("count")) is not int
        or raw["count"] < 0
        or not isinstance(raw.get("results"), list)
    ):
        raise ValueError("Listagem inválida na resposta externa")
    return BookListResponse(
        count=raw["count"],
        next=raw.get("next"),
        previous=raw.get("previous"),
        results=[normalize_book(item) for item in (raw.get("results") or [])],
    )


def _raise_service_unavailable(detail: str) -> NoReturn:
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=detail,
    )


async def _get_archive_json(path: str, params: dict[str, Any] | None) -> dict[str, Any]:
    if path == "/books/":
        return await fetch_archive_catalog(params)
    return await fetch_mirror_book(int(path.strip("/").rsplit("/", 1)[1]))


async def _get_json(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        async with timeout(BOOK_REQUEST_TIMEOUT):
            return await _fetch_json(path, params)
    except (TimeoutError, httpx.TimeoutException):
        _raise_service_unavailable(
            "O serviço de livros (Gutendex) demorou demais para responder. "
            "Tente novamente em instantes."
        )


async def _fetch_json(path: str, params: dict[str, Any] | None) -> dict[str, Any]:
    global _archive_fallback_until
    if monotonic() < _archive_fallback_until:
        return await _get_archive_json(path, params)

    url = f"{GUTENDEX_BASE_URL}{path}"

    try:
        async with httpx.AsyncClient(timeout=GUTENDEX_TIMEOUT) as client:
            if path == "/books/" and params and "topic" in params and len(params) > 1:
                try:
                    async with timeout(CATALOG_TOPIC_RETRY_AFTER):
                        response = await client.get(url, params=params)
                except (TimeoutError, httpx.TimeoutException):
                    reordered_params = dict(reversed(tuple(params.items())))
                    response = await client.get(url, params=reordered_params)
            else:
                response = await client.get(url, params=params or None)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("Objeto JSON esperado na resposta externa")
        return data

    except ValueError:
        _raise_service_unavailable(INVALID_PAYLOAD_MESSAGE)

    except httpx.HTTPStatusError as exc:
        upstream_status = exc.response.status_code

        if upstream_status == status.HTTP_403_FORBIDDEN:
            _log_forbidden_response(exc.response)
            if exc.response.headers.get("cf-mitigated", "").lower() == "challenge":
                _archive_fallback_until = monotonic() + ARCHIVE_FALLBACK_TTL
                return await _get_archive_json(path, params)

        if upstream_status == status.HTTP_404_NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=(
                    "Página não encontrada no catálogo externo."
                    if path == "/books/"
                    else "Livro não encontrado no catálogo externo."
                ),
            ) from exc

        if upstream_status == status.HTTP_400_BAD_REQUEST:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Parâmetros inválidos para a consulta ao catálogo externo.",
            ) from exc

        _raise_service_unavailable(
            f"O serviço de livros (Gutendex) retornou erro HTTP {upstream_status}."
        )

    except httpx.TimeoutException:
        raise

    except httpx.RequestError:
        _raise_service_unavailable(
            "Não foi possível contactar o serviço de livros (Gutendex). "
            "Verifique a conectividade ou tente mais tarde."
        )


async def fetch_books(params: dict[str, Any] | None = None) -> BookListResponse:
    query_key = str(httpx.QueryParams(dict(sorted((params or {}).items()))))
    cached = _catalog_cache.get(query_key)
    if cached and cached[0] > monotonic():
        _catalog_cache.move_to_end(query_key)
        return cached[1]

    raw = await _get_json("/books/", params=params)
    try:
        books = normalize_book_list(raw)
    except (KeyError, TypeError, AttributeError, ValueError):
        _raise_service_unavailable(INVALID_PAYLOAD_MESSAGE)

    _catalog_cache[query_key] = (monotonic() + CATALOG_CACHE_TTL, books)
    _catalog_cache.move_to_end(query_key)
    if len(_catalog_cache) > CATALOG_CACHE_SIZE:
        _catalog_cache.popitem(last=False)
    return books


async def fetch_book_by_id(book_id: int) -> BookResponse:
    now = monotonic()
    for expires_at, catalog in reversed(_catalog_cache.values()):
        if expires_at > now:
            for book in catalog.results:
                if book.id == book_id and book.link_download is not None:
                    return book

    raw = await _get_json(f"/books/{book_id}/")
    try:
        return normalize_book(raw)
    except (KeyError, TypeError, AttributeError, ValueError):
        _raise_service_unavailable(INVALID_PAYLOAD_MESSAGE)

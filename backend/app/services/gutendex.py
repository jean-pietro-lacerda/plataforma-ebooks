from asyncio import timeout
from collections import OrderedDict
from time import monotonic
from typing import Any, NoReturn

import httpx
from fastapi import HTTPException, status

from app.schemas.books import BookListResponse, BookResponse

GUTENDEX_BASE_URL = "https://gutendex.com"
GUTENDEX_TIMEOUT = httpx.Timeout(60.0, connect=10.0)
BOOK_REQUEST_TIMEOUT = 10.0
CATALOG_TOPIC_RETRY_AFTER = 4.0
CATALOG_CACHE_TTL = 300
CATALOG_CACHE_SIZE = 128
_catalog_cache: OrderedDict[str, tuple[float, BookListResponse]] = OrderedDict()

INVALID_PAYLOAD_MESSAGE = "O serviço de livros (Gutendex) retornou uma resposta inválida."

_DOWNLOAD_MIME_PREFERENCE = (
    "application/epub+zip",
    "text/html",
    "text/html; charset=utf-8",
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

    return BookResponse(
        id=raw["id"],
        titulo=raw.get("title") or "Sem título",
        autores=authors,
        descricao=descricao,
        url_capa=_pick_cover_url(formats),
        link_download=_pick_download_url(formats),
        url_pagina_oficial=f"https://www.gutenberg.org/ebooks/{raw['id']}",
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


async def _get_json(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"{GUTENDEX_BASE_URL}{path}"

    try:
        async with timeout(BOOK_REQUEST_TIMEOUT):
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

    except (TimeoutError, httpx.TimeoutException):
        _raise_service_unavailable(
            "O serviço de livros (Gutendex) demorou demais para responder. "
            "Tente novamente em instantes."
        )

    except httpx.HTTPStatusError as exc:
        upstream_status = exc.response.status_code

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
                if book.id == book_id:
                    return book

    raw = await _get_json(f"/books/{book_id}/")
    try:
        return normalize_book(raw)
    except (KeyError, TypeError, AttributeError, ValueError):
        _raise_service_unavailable(INVALID_PAYLOAD_MESSAGE)

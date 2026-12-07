from pydantic import BaseModel, Field


class BookResponse(BaseModel):
    id: int = Field(description="Identificador do livro no Gutendex/Project Gutenberg")
    titulo: str = Field(description="Título do livro")
    autores: list[str] = Field(
        default_factory=list,
        description="Lista com os nomes dos autores",
    )
    descricao: list[str] = Field(
        default_factory=list,
        description="Resumos disponíveis no Gutendex",
    )
    url_capa: str | None = Field(
        default=None,
        description="URL da capa em image/jpeg, quando disponível",
    )
    link_download: str | None = Field(
        default=None,
        description="Link de download preferencial (EPUB ou HTML)",
    )
    url_pagina_oficial: str | None = Field(
        default=None,
        description="Página oficial do livro no Project Gutenberg",
    )
    url_leitura_alternativa: str | None = None
    link_download_alternativo: str | None = None


class BookListResponse(BaseModel):
    count: int = Field(description="Total de livros encontrados na consulta")
    next: str | None = Field(
        default=None,
        description="URL da próxima página no Gutendex (se houver)",
    )
    previous: str | None = Field(
        default=None,
        description="URL da página anterior no Gutendex (se houver)",
    )
    results: list[BookResponse] = Field(
        default_factory=list,
        description="Lista de livros já normalizados para o front-end",
    )

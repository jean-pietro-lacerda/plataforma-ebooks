import { useEffect, useState } from 'react';
import { useLocation, useParams, Link } from 'react-router-dom';
import { useApiData } from '../../../hooks/useApiData';
import styles from './LivroDetalhes.module.css';

export function LivroDetalhes() {
  const { id } = useParams();
  const { state } = useLocation();
  const livroNavegado = state?.livro;
  const livroDoCatalogo = livroNavegado && String(livroNavegado.id) === id
    && Array.isArray(livroNavegado.descricao) && Array.isArray(livroNavegado.autores)
    && livroNavegado.link_download
    ? livroNavegado : null;
  const idValido = /^[1-9]\d*$/.test(id);
  const { data, loading, error } = useApiData(
    idValido && !livroDoCatalogo ? `/books/${id}` : null,
    12_000,
  );
  const livro = livroDoCatalogo ?? data;
  const leituraNoEspelho = livro?.url_leitura_alternativa;
  const acesso = leituraNoEspelho ?? livro?.url_pagina_oficial;
  const download = livro?.link_download_alternativo ?? livro?.link_download;
  const downloadEpubNoEspelho = livro?.link_download_alternativo?.endsWith('.epub');
  const erro = idValido ? error : 'Livro não encontrado.';
  const [capaIndisponivel, setCapaIndisponivel] = useState(false);

  useEffect(() => {
    setCapaIndisponivel(false);
  }, [id]);

  return (
    <div className={styles.detalhesContainer}>
      <Link to="/catalogo" className={styles.voltarLink}>
        &lt; voltar
      </Link>

      {loading && <p role="status">Carregando livro...</p>}
      {erro && <p role="alert">{erro}</p>}

      {livro && (
        <div className={styles.conteudoPrincipal}>
          <aside className={styles.colunaEsquerda}>
            {livro.url_capa && !capaIndisponivel ? (
              <img
                src={livro.url_capa}
                alt={`Capa do livro ${livro.titulo}`}
                className={styles.capaLivro}
                onError={() => setCapaIndisponivel(true)}
              />
            ) : <p>Capa indisponível.</p>}

            <div className={styles.autoresBox}>
              <strong>Autores:</strong>
              {livro.autores.length > 0
                ? livro.autores.map((autor, index) => <div key={index}>{autor}</div>)
                : <p>Autoria não informada.</p>}
            </div>

            {acesso && (
              <a href={acesso} className={styles.botaoBaixar} target="_blank" rel="noopener noreferrer">
                {leituraNoEspelho?.endsWith('.html') ? 'Acessar livro (HTML)' : 'Acessar livro'}
              </a>
            )}
            {download && download !== acesso && (
              <a href={download} className={styles.botaoBaixar} target="_blank" rel="noopener noreferrer">
                {downloadEpubNoEspelho ? 'Baixar EPUB' : 'Abrir versão digital'}
              </a>
            )}
            {leituraNoEspelho && livro.url_pagina_oficial && (
              <a href={livro.url_pagina_oficial} target="_blank" rel="noopener noreferrer">
                Página oficial do Project Gutenberg
              </a>
            )}
            {!acesso && !download && <p>Acesso indisponível.</p>}
          </aside>

          <section className={styles.colunaDireita}>
            <h1 className={styles.tituloLivro}>{livro.titulo}</h1>
            <div className={styles.descricao}>
              {livro.descricao?.length
                ? livro.descricao.map((resumo, index) => <p key={index}>{resumo}</p>)
                : <p>Descrição indisponível.</p>}
            </div>
          </section>
        </div>
      )}
    </div>
  );
}

import { useState } from 'react';
import { Link } from 'react-router-dom';
import styles from './LivroCard.module.css';

export function LivroCard({ livro }) {
  const { id, titulo, url_capa: capaUrl } = livro;
  const [failedCover, setFailedCover] = useState(null);
  return (
    <Link to={`/livro/${id}`} state={{ livro }} className={styles.cardContainer}>
      
      {capaUrl && failedCover !== capaUrl ? <img
        src={capaUrl} 
        alt={`Capa do livro ${titulo}`} 
        className={styles.capa} 
        loading="lazy"
        onError={() => setFailedCover(capaUrl)}
      /> : <div className={`${styles.capa} ${styles.semCapa}`}>Capa indisponível</div>}
      
      <div className={styles.info}>
        <h4 className={styles.titulo}>{titulo}</h4>
      </div>
      
    </Link>
  );
}

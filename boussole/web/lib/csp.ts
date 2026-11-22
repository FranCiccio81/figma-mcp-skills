/**
 * Politique de sécurité du contenu — construite PAR REQUÊTE, avec un nonce.
 *
 * **Le défaut que ce module corrige.** La CSP était posée en en-tête statique
 * dans `next.config.ts`, avec `script-src 'self'`. C'est une politique
 * parfaitement raisonnable pour une page classique, et parfaitement fatale
 * pour le routeur App de Next : celui-ci livre la charge utile des composants
 * serveur par des balises `<script>` EN LIGNE (`self.__next_f.push(...)`).
 * Sans `'unsafe-inline'`, sans nonce et sans empreinte, le navigateur les
 * bloque toutes — React ne s'hydrate jamais.
 *
 * Mesuré sur le build de PRODUCTION (`next build` puis `next start`), page
 * `/connexion` ::
 *
 *     formulaires : 0     boutons : []     scripts bloqués : 11
 *
 * Le site répondait 200, servait du HTML, posait ses cookies — et ne
 * réagissait à rien. Ni connexion, ni dépôt de CV, ni bouton. Un déploiement
 * aurait produit une vitrine morte, sans la moindre erreur serveur.
 *
 * Pourquoi la revue précédente ne l'a pas vu : elle a vérifié que l'en-tête
 * était bien POSÉ — ce qui était vrai, et c'était le défaut qu'elle corrigeait
 * — sans jamais charger la page dans un navigateur sous cette politique. Un
 * en-tête présent n'est pas un en-tête juste.
 *
 * **Le correctif.** Un nonce aléatoire par requête, placé à la fois dans la
 * CSP de la réponse et dans l'en-tête de la requête transmise à Next, qui l'y
 * lit et l'appose sur ses propres scripts en ligne. `'unsafe-inline'` reste
 * donc EXCLU : un script injecté depuis le contenu d'un CV ou d'une offre ne
 * connaît pas le nonce du jour et reste bloqué.
 */

/** Longueur du nonce en octets avant encodage — 128 bits, recommandation CSP3. */
const OCTETS_NONCE = 16;

/**
 * Nonce aléatoire pour une requête, en base64.
 *
 * `crypto.getRandomValues` et non `Math.random` : un nonce prévisible est un
 * nonce inutile — un attaquant qui le devine fait exécuter son script.
 */
export function creerNonce(): string {
  const octets = crypto.getRandomValues(new Uint8Array(OCTETS_NONCE));
  return btoa(String.fromCharCode(...octets));
}

/**
 * Valeur complète de l'en-tête `Content-Security-Policy`.
 *
 * @param nonce - Nonce de la requête courante.
 * @param developpement - En `next dev`, le rechargement à chaud compile du
 *   JavaScript à la volée et exige `'unsafe-eval'`. Cette tolérance n'existe
 *   QUE là : elle n'est jamais émise par un build de production.
 */
export function politiqueDeSecurite(nonce: string, developpement: boolean): string {
  const scripts = [
    "'self'",
    `'nonce-${nonce}'`,
    // `'strict-dynamic'` : les morceaux de code que le script d'amorçage
    // charge lui-même héritent de sa confiance. Sans lui, il faudrait
    // énumérer chaque fichier de `/_next/static`, ce qui change à chaque
    // build.
    "'strict-dynamic'",
    ...(developpement ? ["'unsafe-eval'"] : []),
  ];
  return [
    "default-src 'self'",
    `script-src ${scripts.join(" ")}`,
    // Les styles restent en `'unsafe-inline'` : Next les injecte en ligne et
    // ne les nonce pas. Le vecteur qui compte pour du contenu venu de CV et
    // d'offres, c'est le script.
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data:",
    "font-src 'self'",
    // Le navigateur ne parle jamais directement à l'API (D11).
    "connect-src 'self'",
    "frame-ancestors 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "object-src 'none'",
  ].join("; ");
}

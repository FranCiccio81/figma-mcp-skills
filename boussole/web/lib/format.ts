/**
 * Formate une date ISO 8601 pour l'affichage (dates de publication,
 * d'expiration…). Retourne `null` si la chaîne est absente ou invalide —
 * l'appelant décide alors d'omettre l'information (jamais d'estimation, M3-c).
 */
export function formatDate(iso: string | null | undefined, locale: string): string | null {
  if (!iso) return null;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  return new Intl.DateTimeFormat(locale, { dateStyle: "long" }).format(date);
}

/**
 * Formate une date ISO 8601 avec l'heure (frise des événements de candidature,
 * SCR-41). Retourne `null` si absente ou invalide — même contrat que
 * {@link formatDate}.
 */
export function formatDateTime(iso: string | null | undefined, locale: string): string | null {
  if (!iso) return null;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  return new Intl.DateTimeFormat(locale, { dateStyle: "long", timeStyle: "short" }).format(date);
}

/**
 * Formate une taille de fichier pour l'affichage, dans l'unité de la locale.
 *
 * `Intl.NumberFormat` avec `unit: "megabyte"` plutôt qu'une concaténation
 * maison : le séparateur décimal et la position de l'unité ne sont pas les
 * mêmes en français et en anglais, et « 2.4 MB » affiché à un francophone est
 * exactement le genre de détail qui fait douter du reste.
 *
 * En dessous de 0,1 Mo on passe en kilooctets : « 0,0 Mo » pour un fichier de
 * 40 ko n'informe de rien.
 */
export function formatFileSize(octets: number, locale: string): string {
  const mega = octets / (1024 * 1024);
  const [valeur, unite, decimales] =
    mega < 0.1
      ? ([octets / 1024, "kilobyte", 0] as const)
      : ([mega, "megabyte", 1] as const);
  return new Intl.NumberFormat(locale, {
    style: "unit",
    unit: unite,
    unitDisplay: "short",
    maximumFractionDigits: decimales,
  }).format(valeur);
}

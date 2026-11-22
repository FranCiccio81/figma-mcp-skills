import { type NextRequest, NextResponse } from "next/server";
import { SESSION_COOKIE_NAME } from "@/lib/constants";
import { creerNonce, politiqueDeSecurite } from "@/lib/csp";

/**
 * Garde de session (03 §3, SCR-92) **et** politique de sécurité du contenu.
 *
 * La CSP est ici, et non en en-tête statique dans `next.config.ts`, parce
 * qu'elle doit porter un nonce DIFFÉRENT À CHAQUE REQUÊTE — voir
 * `lib/csp.ts` pour le détail et pour la panne que cela corrige (la version
 * statique empêchait purement et simplement React de s'hydrater).
 *
 * Garde de session (03 §3, SCR-92) :
 * - routes (main) sans cookie de session → /connexion, avec conservation de
 *   l'URL cible (`?next=`) pour reprendre après connexion ;
 * - routes (auth) avec cookie de session → /tableau-de-bord.
 *
 * La présence du cookie ne prouve pas sa validité : l'API reste l'autorité
 * (une session expirée produira un 401 → retour SCR-01 côté client).
 */

const PROTECTED_PREFIXES = [
  "/tableau-de-bord",
  "/offres",
  "/candidatures",
  "/profil",
  "/preferences",
  "/parametres",
] as const;

const AUTH_PREFIXES = ["/connexion", "/inscription"] as const;

function matchesPrefix(pathname: string, prefixes: readonly string[]): boolean {
  return prefixes.some((prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`));
}

export function middleware(request: NextRequest): NextResponse {
  const { pathname } = request.nextUrl;
  const hasSession = request.cookies.has(SESSION_COOKIE_NAME);

  if (!hasSession && matchesPrefix(pathname, PROTECTED_PREFIXES)) {
    const loginUrl = new URL("/connexion", request.url);
    loginUrl.searchParams.set("next", pathname);
    return NextResponse.redirect(loginUrl);
  }

  if (hasSession && matchesPrefix(pathname, AUTH_PREFIXES)) {
    return NextResponse.redirect(new URL("/tableau-de-bord", request.url));
  }

  const nonce = creerNonce();
  const politique = politiqueDeSecurite(nonce, process.env.NODE_ENV !== "production");

  // Le nonce doit voyager DANS LA REQUÊTE transmise au rendu : Next le lit
  // sur cet en-tête et l'appose sur les scripts en ligne qu'il émet. Le poser
  // uniquement sur la réponse ne sert à rien — c'est la moitié du dispositif
  // qui manquerait, et la page resterait morte.
  const enTetes = new Headers(request.headers);
  enTetes.set("Content-Security-Policy", politique);
  enTetes.set("x-nonce", nonce);

  const reponse = NextResponse.next({ request: { headers: enTetes } });
  reponse.headers.set("Content-Security-Policy", politique);
  return reponse;
}

export const config = {
  // TOUTES les pages, et plus seulement celles qui portent une garde de
  // session : la CSP doit couvrir chaque document HTML. Sont exclus les
  // fichiers statiques et le proxy d'API, où une CSP n'a aucun effet et où
  // le passage par le middleware ne serait qu'un coût.
  matcher: ["/((?!api/|_next/static|_next/image|favicon.ico|.*\\.(?:svg|png|jpg|jpeg|gif|webp|ico)$).*)"],
};

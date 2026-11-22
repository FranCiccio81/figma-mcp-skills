/**
 * La politique de sécurité ne doit pas empêcher le site de fonctionner.
 *
 * **Le défaut.** La CSP était un en-tête STATIQUE dans `next.config.ts`, avec
 * `script-src 'self'`. Le routeur App de Next livre la charge utile de ses
 * composants serveur par des `<script>` EN LIGNE : le navigateur les a tous
 * bloqués, et React ne s'est jamais hydraté. Mesuré sur un build de
 * production réel (`next build` puis `next start`), page `/connexion` ::
 *
 *     formulaires : 0     boutons : []     scripts bloqués : 11
 *
 * Le serveur répondait 200 et servait du HTML. Le site était une image fixe :
 * aucun bouton, aucun formulaire, aucune connexion, aucun dépôt de CV.
 *
 * **Pourquoi rien ne l'a vu.** La revue qui a posé cette CSP a vérifié que
 * l'en-tête était bien PRÉSENT — il l'était, et c'était justement le défaut
 * qu'elle corrigeait. Personne n'a chargé la page dans un navigateur sous
 * cette politique. Les 48 tests de ce dossier montent des composants React
 * dans jsdom, où aucune CSP ne s'applique : ils ne pouvaient pas le voir non
 * plus, et ne le peuvent toujours pas.
 *
 * Ce fichier vérifie donc la POLITIQUE elle-même, sur la propriété exacte qui
 * manquait : elle doit autoriser les scripts en ligne de Next par un nonce.
 * Le contrôle de bout en bout, lui, demande un vrai navigateur sur un vrai
 * build — `scripts/verifier-hydratation.js`.
 */
import { describe, expect, it } from "vitest";
import { creerNonce, politiqueDeSecurite } from "@/lib/csp";

function directive(politique: string, nom: string): string {
  const trouvee = politique
    .split(";")
    .map((part) => part.trim())
    .find((part) => part.startsWith(`${nom} `));
  if (!trouvee) throw new Error(`directive ${nom} absente de : ${politique}`);
  return trouvee;
}

describe("La politique autorise l'hydratation", () => {
  it("porte le nonce de la requête sur les scripts", () => {
    // SANS cela, les `<script>` en ligne de Next sont bloqués et la page
    // reste inerte. C'est le défaut d'origine, en une assertion.
    const politique = politiqueDeSecurite("ABC123==", false);

    expect(directive(politique, "script-src")).toContain("'nonce-ABC123=='");
  });

  it("n'autorise PAS `script-src 'self'` tout seul", () => {
    // `'self'` ne couvre jamais le code en ligne, quelle que soit l'origine
    // de la page : c'est précisément le malentendu qui a tué le site.
    const scripts = directive(politiqueDeSecurite("n", false), "script-src");

    expect(scripts).not.toBe("script-src 'self'");
  });

  it("hérite la confiance aux morceaux chargés par l'amorçage", () => {
    // Sans `'strict-dynamic'`, il faudrait énumérer chaque fichier de
    // `/_next/static` — une liste qui change à chaque build.
    expect(directive(politiqueDeSecurite("n", false), "script-src")).toContain(
      "'strict-dynamic'",
    );
  });
});

describe("La politique reste une protection, pas une formalité", () => {
  it("n'autorise jamais les scripts en ligne en bloc", () => {
    // `'unsafe-inline'` ferait fonctionner le site aussi — et rendrait la
    // CSP inutile contre un script injecté depuis le texte d'un CV ou d'une
    // offre, qui est exactement la menace que ce produit doit contenir.
    for (const developpement of [true, false]) {
      expect(directive(politiqueDeSecurite("n", developpement), "script-src")).not.toContain(
        "'unsafe-inline'",
      );
    }
  });

  it("ne tolère `unsafe-eval` qu'en développement", () => {
    // Le rechargement à chaud de `next dev` compile du JavaScript à la
    // volée. Un build de production n'en a aucun besoin, et l'y laisser
    // rouvrirait une porte pour rien.
    expect(directive(politiqueDeSecurite("n", true), "script-src")).toContain("'unsafe-eval'");
    expect(directive(politiqueDeSecurite("n", false), "script-src")).not.toContain(
      "'unsafe-eval'",
    );
  });

  it("garde les autres verrous", () => {
    const politique = politiqueDeSecurite("n", false);

    expect(politique).toContain("frame-ancestors 'none'");
    expect(politique).toContain("object-src 'none'");
    expect(politique).toContain("base-uri 'self'");
    expect(politique).toContain("form-action 'self'");
    // Le navigateur ne parle jamais directement à l'API (D11).
    expect(directive(politique, "connect-src")).toBe("connect-src 'self'");
  });
});

describe("Le nonce est un secret par requête", () => {
  it("change à chaque appel", () => {
    // Un nonce réutilisé est un nonce connu, donc inutile.
    const nonces = new Set(Array.from({ length: 200 }, () => creerNonce()));

    expect(nonces.size).toBe(200);
  });

  it("porte assez d'entropie pour ne pas se deviner", () => {
    // 16 octets = 128 bits, recommandation CSP niveau 3.
    expect(atob(creerNonce())).toHaveLength(16);
  });

  it("ne contient rien qui casserait la directive", () => {
    // Une apostrophe ou un point-virgule dans le nonce ferait sortir de la
    // directive — base64 n'en produit pas, et ce test le fige.
    for (let i = 0; i < 200; i += 1) {
      expect(creerNonce()).toMatch(/^[A-Za-z0-9+/]+={0,2}$/);
    }
  });
});

describe("La CSP n'est posée qu'à un seul endroit", () => {
  it("next.config.ts n'en déclare plus", async () => {
    // Vérifié en remettant une CSP statique dans la configuration et en
    // relisant l'en-tête réellement servi : c'est celle du middleware qui
    // arrive, le `set()` remplaçant l'autre. Une CSP laissée dans la
    // configuration est donc SANS EFFET — et c'est pire qu'une erreur
    // bruyante : on peut la durcir en croyant protéger le site, sans que
    // rien ne change. La politique en vigueur doit être celle qu'on lit.
    const fs = await import("node:fs/promises");
    const config = await fs.readFile("next.config.ts", "utf8");

    expect(config).not.toContain("script-src");
  });

  it("le middleware la pose sur la requête ET sur la réponse", async () => {
    // Sur la réponse seule, le navigateur connaîtrait le nonce mais Next ne
    // l'apposerait sur aucun script : moitié du dispositif, page morte.
    const fs = await import("node:fs/promises");
    const middleware = await fs.readFile("middleware.ts", "utf8");

    expect(middleware).toContain('enTetes.set("Content-Security-Policy"');
    expect(middleware).toContain('reponse.headers.set("Content-Security-Policy"');
  });
});

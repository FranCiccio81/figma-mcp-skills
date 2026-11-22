#!/usr/bin/env node
/**
 * Le site est-il VIVANT ? — contrôle dans un vrai navigateur.
 *
 *     node scripts/verifier-hydratation.js https://boussole.exemple.fr
 *
 * Pourquoi ce script existe. Une politique de sécurité du contenu trop
 * stricte bloque les scripts en ligne par lesquels Next livre la charge utile
 * de ses composants serveur. Le serveur répond alors 200, sert du HTML
 * complet, pose ses cookies — et la page ne réagit à rien : aucun bouton,
 * aucun formulaire, aucune connexion possible. C'est arrivé, et aucun test
 * du dépôt ne pouvait le voir : les tests de composants tournent dans jsdom,
 * où aucune CSP ne s'applique, et un `curl` qui vérifie un en-tête vérifie sa
 * PRÉSENCE, pas son effet.
 *
 * Ce contrôle demande donc au navigateur ce que `curl` ne sait pas dire :
 * est-ce que React a pris la main ? Il n'exige rien d'installé dans le
 * projet — Playwright suffit, où qu'il soit résolu.
 *
 * Sortie non nulle si la page est inerte, pour un usage en CI ou après un
 * déploiement.
 */

const BASE = process.argv[2];
if (!BASE) {
  console.error("Usage : node scripts/verifier-hydratation.js <url-du-site>");
  process.exit(2);
}

/** Pages à contrôler : une publique, une protégée (qui redirige). */
const CHEMINS = ["/connexion", "/inscription"];

async function main() {
  let chromium;
  try {
    ({ chromium } = require("playwright"));
  } catch {
    console.error(
      "Playwright introuvable. Ce contrôle demande un vrai navigateur :\n" +
        "  npx playwright install chromium   (ou un Chromium déjà présent)",
    );
    process.exit(2);
  }

  const navigateur = await chromium.launch();
  const page = await (await navigateur.newContext()).newPage();
  let echecs = 0;

  for (const chemin of CHEMINS) {
    const bloques = [];
    const ecoute = (message) => {
      const texte = message.text();
      if (/Content Security Policy/i.test(texte)) bloques.push(texte);
    };
    page.on("console", ecoute);

    await page.goto(`${BASE}${chemin}`, { waitUntil: "networkidle" });
    // L'hydratation est asynchrone : laisser le temps aux morceaux de code.
    await page.waitForTimeout(3000);

    const etat = await page.evaluate(() => {
      const racine = document.querySelector("body > *");
      const hydrate = Object.keys(racine || {}).some((cle) => cle.startsWith("__react"));
      return {
        hydrate,
        interactifs: document.querySelectorAll("button, input, a[href]").length,
      };
    });
    page.off("console", ecoute);

    const vivant = etat.hydrate && etat.interactifs > 0;
    console.log(
      `  ${vivant ? "✓" : "✗"} ${chemin} — React ${etat.hydrate ? "hydraté" : "ABSENT"}, ` +
        `${etat.interactifs} élément(s) interactif(s)` +
        (bloques.length ? `, ${bloques.length} script(s) bloqué(s) par la CSP` : ""),
    );
    if (!vivant) {
      echecs += 1;
      if (bloques.length) {
        console.log(`      ${bloques[0]}`);
        console.log(
          "      La CSP bloque les scripts en ligne de Next. Lire l'en-tête\n" +
            "      réellement servi (curl -D- <url> | grep -i content-security)\n" +
            "      et vérifier qu'il porte bien un 'nonce-...' : c'est\n" +
            "      middleware.ts qui le pose, et son en-tête remplace celui de\n" +
            "      next.config.ts.",
        );
      }
    }
  }

  await navigateur.close();
  if (echecs) {
    console.log(`\n  ${echecs} page(s) INERTE(S) — le site s'affiche mais ne réagit pas.`);
    process.exit(1);
  }
  console.log("\n  Le site est vivant.");
}

main().catch((erreur) => {
  console.error(`Échec du contrôle : ${erreur.message}`);
  process.exit(2);
});

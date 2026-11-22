/**
 * Le tri par défaut de la liste d'offres doit être celui de l'API.
 *
 * **Le défaut.** `GET /jobs` défaut déjà sur `sort=match`, et retombe seul
 * sur la pertinence quand l'utilisateur n'a pas de profil validé. La page
 * d'offres, elle, partait de `relevance` et envoyait TOUJOURS un `sort`
 * explicite : le bon défaut du serveur n'avait donc jamais l'occasion de
 * s'appliquer.
 *
 * Ce que ça donnait à l'écran, après avoir déposé son CV : douze offres sans
 * aucun score, dans un ordre arbitraire, un poste React en tête pour un
 * profil Python. Le classement par compatibilité existait, fonctionnait, et
 * se trouvait derrière un menu déroulant que rien ne désignait. Les deux
 * moitiés du produit marchaient ; c'est leur accord qui manquait.
 *
 * Ce test lit la valeur côté API pour que les deux ne puissent plus diverger
 * en silence — c'est un désaccord entre deux fichiers, pas un bug dans l'un
 * des deux, et seul un test qui regarde les deux peut le voir.
 */
import { readFile } from "node:fs/promises";
import { describe, expect, it } from "vitest";

const ROUTEUR_API = "../api/app/modules/jobs/router.py";
const PAGE_OFFRES = "app/(main)/offres/page.tsx";

async function defautApi(): Promise<string> {
  const source = await readFile(ROUTEUR_API, "utf8");
  const trouve = source.match(/sort:\s*Annotated\[SortMode,\s*Query\(\)\]\s*=\s*"(\w+)"/);
  if (!trouve?.[1]) throw new Error(`défaut de tri introuvable dans ${ROUTEUR_API}`);
  return trouve[1];
}

async function defautFront(): Promise<string> {
  const source = await readFile(PAGE_OFFRES, "utf8");
  const trouve = source.match(/const DEFAULT_SORT:\s*JobSort\s*=\s*"(\w+)"/);
  if (!trouve?.[1]) throw new Error(`DEFAULT_SORT introuvable dans ${PAGE_OFFRES}`);
  return trouve[1];
}

describe("Tri par défaut des offres", () => {
  it("le front et l'API sont d'accord", async () => {
    expect(await defautFront()).toBe(await defautApi());
  });

  it("et ce défaut est bien la compatibilité", async () => {
    // La garde précédente vérifie l'ACCORD ; sans celle-ci, aligner les deux
    // sur `relevance` la laisserait verte tout en remettant le défaut qu'on
    // corrige. C'est la raison d'être du produit qui est en jeu : un CV
    // déposé doit faire remonter les offres proches.
    expect(await defautApi()).toBe("match");
  });

  it("le défaut ne voyage pas dans l'URL", async () => {
    // `?sort=match` sur chaque lien serait une URL bruyante pour rien — et
    // surtout, une valeur figée dans un favori qui survivrait à un
    // changement de défaut.
    const source = await readFile(PAGE_OFFRES, "utf8");

    expect(source).toContain('if (state.sort !== DEFAULT_SORT) search.set("sort"');
  });

  it("l'API retombe sur un autre tri sans profil validé", async () => {
    // C'est ce qui rend ce défaut SÛR : sans score, `match` n'échoue pas, il
    // se dégrade. Sans ce repli, mettre `match` par défaut casserait la page
    // pour tout nouvel inscrit.
    const service = await readFile("../api/app/modules/jobs/service.py", "utf8");

    expect(service).toMatch(/if sort == "match":\s*\n\s*if scored:/);
  });
});

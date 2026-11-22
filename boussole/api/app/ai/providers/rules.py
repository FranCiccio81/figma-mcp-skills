"""Provider ``rules`` — extraction DÉTERMINISTE, sans réseau ni clé.

**Ce qu'il débloque.** Le provider par défaut était ``fake``, et sa sortie
``extract_cv`` est « vide mais valide » : déposer un CV menait à un écran de
revue sans aucune proposition, et donc à un profil vide — sur lequel le
moteur de matching n'a rien à comparer. Tout le parcours du produit tenait
donc à une clé d'API et à la question juridique de la localisation du
traitement (🟡 Q4), alors que l'essentiel de l'extraction d'un CV est un
travail de LECTURE DE MISE EN PAGE, pas de compréhension.

**Ce qu'il garantit, et qu'un modèle ne peut pas garantir.** Il ne rend que
des sous-chaînes du document. Il satisfait donc l'ancrage
(:func:`app.ai.tasks.extract_cv.anchor_check`) par construction, là où la
sortie d'un modèle doit être vérifiée après coup et peut être rejetée. Il est
par nature insensible aux injections : il ne lit pas d'instructions, il
découpe du texte.

**Ce qu'il traite.** Les deux tâches d'EXTRACTION : ``extract_cv``
(:mod:`app.ai.extraction.cv_rules`) et ``extract_job``
(:mod:`app.ai.extraction.job_rules`).

**Ce qu'il ne fait pas, et le dit.** Il ne rédige rien. Une tâche de
génération (lettre, courriel, explication) reçoit une erreur explicite :
produire une lettre de motivation par gabarit serait exactement l'invention
que le produit interdit (08 §7.2). Ce n'est pas une régression — ``fake``
échouait déjà sur ces tâches, en levant un ``ValueError`` moins lisible.
"""

import logging
from collections.abc import Mapping
from typing import Any

from app.ai.extraction.cv_rules import parse_cv
from app.ai.extraction.job_rules import parse_job
from app.ai.providers.base import LLMProviderError

logger = logging.getLogger(__name__)

#: Nom des tâches d'extraction.
TACHE_CV = "extract_cv"
TACHE_OFFRE = "extract_job"

#: Bornes du texte source dans le prompt de chaque tâche. Elles DUPLIQUENT
#: les gabarits de ``app.ai.tasks`` — un test vérifie qu'elles y figurent
#: toujours, car une borne renommée d'un côté sans l'autre donnerait un
#: provider qui ne retrouve plus le document et échoue à l'exécution.
BORNES: dict[str, tuple[str, str]] = {
    TACHE_CV: ("<document>", "</document>"),
    TACHE_OFFRE: ("--- OFFRE (texte sanitisé, étage 0) ---", "--- FIN OFFRE ---"),
}


class DocumentIntrouvable(LLMProviderError):
    """Le prompt ne porte pas de bloc ``<document>`` exploitable."""

    error_code = "provider_error"


class TacheNonDeterministe(LLMProviderError):
    """Tâche qui demande de RÉDIGER : hors du domaine d'un extracteur."""

    error_code = "provider_error"


def extraire_document(prompt: str, task: str) -> str:
    """Texte source du prompt, entre les bornes de la tâche.

    PREMIÈRE borne ouvrante, DERNIÈRE borne fermante — et c'est un choix, pas
    une commodité. Les gabarits insèrent le document brut SANS échappement :
    un CV contenant lui-même « ``</document>`` » couperait une recherche naïve
    en son milieu. Avec ces deux bornes, le texte rendu est exactement celui
    que le gabarit a inséré, quoi que le document contienne.
    """
    ouvrante, fermante = BORNES[task]
    debut = prompt.find(ouvrante)
    fin = prompt.rfind(fermante)
    if debut == -1 or fin == -1 or fin <= debut:
        raise DocumentIntrouvable(
            f"prompt de {task!r} sans bornes {ouvrante!r} … {fermante!r} : le "
            "provider rules ne peut pas retrouver le texte source"
        )
    return prompt[debut + len(ouvrante) : fin].strip("\n")


class RulesProvider:
    """Implémentation de ``LLMProvider`` par règles — aucune sortie inventée."""

    def complete_json(
        self,
        task: str,
        prompt: str,
        schema: Mapping[str, Any],
    ) -> dict[str, Any]:
        if task not in BORNES:
            raise TacheNonDeterministe(
                f"le provider rules ne traite que l'EXTRACTION "
                f"({', '.join(sorted(BORNES))}) : la tâche {task!r} demande de "
                "rédiger un texte, ce qu'un extracteur déterministe ne peut "
                "pas faire sans inventer. Configurer un provider réel "
                "(AI_PROVIDER=anthropic) pour ces fonctions."
            )
        document = extraire_document(prompt, task)
        sortie = parse_cv(document) if task == TACHE_CV else parse_job(document)
        logger.info(
            "rules_extraction task=%s %s warnings=%d",
            task,
            " ".join(
                f"{cle}={len(valeur)}"
                for cle, valeur in sortie.items()
                if cle != "warnings" and isinstance(valeur, list)
            ),
            len(sortie["warnings"]),
        )
        return sortie

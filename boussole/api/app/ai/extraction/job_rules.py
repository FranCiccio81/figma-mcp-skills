"""Extraction d'offre par RÈGLES — étage 2 déterministe (07 §5.2).

``extract_job`` est l'étage 2 de l'ingestion : il ne sert qu'à ce que les
règles déterministes de l'étage 1 n'ont pas su établir, et **ses valeurs ne
priment jamais** sur celles de l'étage 1. Ce module tient ce rôle sans
modèle de langue.

**Ce qu'il extrait.** Les compétences et les langues ÉNUMÉRÉES dans la
description — listes à puces, lignes « Compétences : … », énumérations
séparées par des virgules. Rien d'autre : ni séniorité, ni contrat, ni
télétravail, ni salaire, parce que l'étage 1 les établit déjà par règles et
qu'un second avis par règles n'y ajouterait aucune information.

**Ce qu'il ne fait pas.** Il ne lit pas la prose. « Vous travaillerez sur une
architecture moderne orientée services » ne donne aucune compétence, et c'est
voulu : en tirer « architecture » ou « services » serait inventer une exigence
que l'employeur n'a pas écrite. Une description sans énumération produit un
avertissement, et la dimension « compétences » du score reste à l'état
« inconnu » — ce que le produit sait déjà représenter.

**Requis ou apprécié.** Déduit des intitulés de section (« Profil recherché »
contre « Serait un plus ») puis des mots de la ligne (« exigé », « apprécié »).
Sans indice, la compétence est comptée comme requise avec une confiance
basse : c'est la lecture usuelle d'une liste d'exigences, mais c'est une
lecture.
"""

import re
from typing import Any

from app.ai.extraction.cv_rules import (
    _ETIQUETTE,
    _LANGUES,
    _LISTE,
    _NIVEAUX,
    _citation,
    _cle,
    _est_puce,
    _lignes,
    _normaliser,
    _sans_accents,
    est_libelle,
    mentionne_une_langue,
)

#: Confiance d'une compétence énumérée dans une liste explicite.
CONF_ENUMEREE = 0.8

#: Confiance quand le caractère requis/apprécié n'est qu'une lecture.
CONF_LECTURE = 0.5

_SECTIONS_REQUISES = (
    "competences", "competences requises", "competences techniques",
    # Relevés tels quels sur des annonces suisses réelles — sans eux, ces
    # titres eux-mêmes finissaient en « compétence exigée ».
    "competences cles", "qualites personnelles", "qualites requises",
    "votre profil", "votre mission", "vos missions", "vos taches",
    "vos responsabilites", "votre travail", "ce que nous attendons de vous",
    "profil recherche", "profil", "pre requis", "prerequis", "requis",
    "requirements", "required skills", "must have", "skills",
    "ce que nous attendons", "votre profil", "stack technique", "stack",
    "technologies",
)

_SECTIONS_APPRECIEES = (
    "serait un plus", "un plus", "atouts", "bonus", "nice to have",
    "nice to haves", "competences appreciees", "idealement",
    "ce serait un plus", "plus appreciables",
)

_MOTS_REQUIS = re.compile(
    r"\b(exig[ée]e?s?|requise?s?|obligatoires?|imp[ée]ratifs?|ma[îi]trise|"
    r"indispensables?|solides?\s+connaissances?|required|mandatory)\b",
    re.IGNORECASE,
)

_MOTS_APPRECIES = re.compile(
    r"\b(appr[ée]ci[ée]e?s?|un\s+plus|atout|bonus|id[ée]alement|souhait[ée]e?s?|"
    r"nice\s+to\s+have|plus|optionnels?)\b",
    re.IGNORECASE,
)


def _nature_de_section(ligne: str) -> str | None:
    """``"requis"``, ``"apprecie"`` ou ``None`` pour une ligne de titre."""
    if len(ligne) > 45:
        return None
    titre = _cle(ligne)
    if titre in _SECTIONS_APPRECIEES:
        return "apprecie"
    if titre in _SECTIONS_REQUISES:
        return "requis"
    return None


def _libelles(corps: str) -> list[str]:
    """Libellés d'une énumération — rejette tout ce qui ressemble à une phrase."""
    return [
        libelle
        for libelle in (
            morceau.strip(" .·•-–—()[]") for morceau in _LISTE.split(corps)
        )
        if est_libelle(libelle)
    ]


#: Résidus de conversion rencontrés dans de VRAIES annonces suisses, mesurés
#: sur 100 descriptions de la bourse officielle : gras Markdown (68), mention
#: de genre « (H/F) » (39), échappements « \\* » (35), balises de suivi du
#: diffuseur (25), en-têtes HTML « meta-… » (23), images Markdown (22),
#: soulignements de titre (18), dates en clair (14).
#:
#: Sans ce nettoyage, les règles tiraient de ces annonces des « compétences »
#: comme « 19 Nov 2026 », « F) – Horlogerie** » ou
#: « meta-viewport: width=device-width ». Elles entraient en base et seraient
#: arrivées à l'écran. Mon corpus fictif, écrit en prose propre, n'en montrait
#: rien.
_ENTETE_HTML = re.compile(r"^-{3,}.*?-{3,}", re.S)
_IMAGE_MD = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LIEN_MD = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_ECHAPPEMENT = re.compile(r"\\+([*|()\-_#.])")
_EMPHASE = re.compile(r"\*{2,}|_{2,}")
_SOULIGNEMENT = re.compile(r"^\s*[=-]{3,}\s*$", re.M)
#: Balises de suivi du diffuseur : « jidf04af8fjm jit1147jm jiy26jm ».
#: Plusieurs préfixes, pas un seul — viser `jpi…jm` seulement en laissait
#: treize passer pour des compétences.
_SUIVI = re.compile(r"\bj\w{2,20}jm\b", re.I)
_TITRE_MD = re.compile(r"^\s*#{1,6}\s*", re.M)

#: « (H/F) », « H/F/D », « (f/h/d) » : une mention de genre, pas une liste.
#: Elle contient des barres obliques, et c'est exactement le séparateur sur
#: lequel on découpe les énumérations — d'où « Contrôleur Qualité (H » et
#: « F) – Horlogerie » pris pour deux compétences.
_MENTION_GENRE = re.compile(
    r"\(?\s*\b[hfdmw](?:\s*[/·]\s*[hfdmw])+\b\s*\)?", re.IGNORECASE
)

#: Une date en clair n'est jamais une compétence.
_DATE_EN_CLAIR = re.compile(
    r"^\d{1,2}\s+\w{3,10}\.?\s+(19|20)\d{2}$|^(19|20)\d{2}$|^\d{1,2}[/.]\d{1,2}[/.]\d{2,4}$"
)


def nettoyer_description(texte: str) -> str:
    """Retire les résidus de mise en forme d'une annonce réelle.

    Les diffuseurs publient du Markdown converti depuis du HTML, et la
    conversion laisse des traces. Ce nettoyage ne change pas le SENS du
    texte : il enlève ce qui n'en a jamais eu.
    """
    texte = _ENTETE_HTML.sub(" ", texte, count=1)
    texte = _SUIVI.sub(" ", texte)
    texte = _IMAGE_MD.sub(" ", texte)
    texte = _LIEN_MD.sub(r"\1", texte)
    texte = _ECHAPPEMENT.sub(r"\1", texte)
    texte = _SOULIGNEMENT.sub(" ", texte)
    texte = _EMPHASE.sub("", texte)
    texte = _TITRE_MD.sub("", texte)
    texte = _MENTION_GENRE.sub(" ", texte)
    # Une annonce tient parfois sur UNE ligne, puces comprises. Sans cette
    # remise à la ligne, aucune puce n'est vue et la section entière passe
    # pour une seule phrase.
    texte = re.sub(r"\s+[*\u2022]\s+", "\n\u2022 ", texte)
    return re.sub(r"[ \t]{2,}", " ", texte)


def parse_job(description: str) -> dict[str, Any]:
    """Extraction par règles d'une description d'offre.

    Ne rend que des sous-chaînes de la description. Aucun attribut d'étage 1
    (séniorité, contrat, télétravail, salaire) n'est proposé.
    """
    lignes = _lignes(nettoyer_description(description))
    avertissements: list[str] = []
    requises: list[dict[str, Any]] = []
    appreciees: list[dict[str, Any]] = []
    langues: list[dict[str, Any]] = []
    vus: set[str] = set()
    vues_langues: set[str] = set()
    section: str | None = None

    for position, ligne in enumerate(lignes):
        nature = _nature_de_section(ligne.texte)
        if nature is not None:
            section = nature
            continue

        citation = _citation(lignes, position, position + 1)

        # --- langues : reconnues partout, la mention est souvent isolée
        #     (« Anglais courant exigé ») et jamais dans une section à elle.
        sans_accents = _sans_accents(ligne.texte).casefold()
        for nom, code in _LANGUES.items():
            if code in vues_langues or not re.search(rf"\b{nom}\b", sans_accents):
                continue
            niveau = next(
                (cecrl for mot, cecrl in _NIVEAUX if re.search(rf"\b{mot}\b", sans_accents)),
                None,
            )
            vues_langues.add(code)
            if niveau is None:
                avertissements.append(
                    f"Langue mentionnée sans niveau ({code}) : exigence non chiffrée."
                )
            langues.append(
                {
                    "lang_code": code,
                    "min_level": niveau or "B1",
                    "confidence": CONF_ENUMEREE if niveau else 0.4,
                    "evidence": {"quote": citation},
                }
            )

        # --- compétences : seulement une ÉNUMÉRATION, jamais de la prose
        corps = re.sub(r"^[-–—*•·▪•]\s*", "", ligne.texte)
        etiquette = _ETIQUETTE.match(corps)
        corps_sans_etiquette = _ETIQUETTE.sub("", corps, count=1)
        libelles = _libelles(corps_sans_etiquette)
        # Une ligne hors section, sans puce et sans étiquette, n'est pas une
        # liste d'exigences : c'est du texte de présentation.
        if section is None and not _est_puce(ligne.texte) and etiquette is None:
            continue
        if len(libelles) == 1 and not (_est_puce(ligne.texte) or etiquette or section):
            continue

        if _MOTS_APPRECIES.search(ligne.texte):
            requis, confiance = False, CONF_ENUMEREE
        elif _MOTS_REQUIS.search(ligne.texte):
            requis, confiance = True, CONF_ENUMEREE
        elif section == "apprecie":
            requis, confiance = False, CONF_ENUMEREE
        else:
            requis, confiance = True, CONF_LECTURE

        for libelle in libelles:
            cle = libelle.casefold()
            if cle in vus or mentionne_une_langue(libelle):
                continue
            if _DATE_EN_CLAIR.match(libelle.strip()):
                continue
            if _normaliser(libelle).casefold() not in _normaliser(citation).casefold():
                continue
            vus.add(cle)
            element = {
                "label": libelle[:100],
                "confidence": confiance,
                "evidence": {"quote": citation},
            }
            (requises if requis else appreciees).append(element)

    if not requises and not appreciees:
        avertissements.append(
            "Aucune compétence énumérée dans la description : extraction par "
            "règles sans résultat. La dimension « compétences » du score reste "
            "inconnue pour cette offre."
        )

    return {
        "skills_required": requises,
        "skills_nice": appreciees,
        "languages": langues,
        "warnings": avertissements,
    }

"""Extraction de CV par RÈGLES — déterministe, sans réseau ni clé.

**Ce que ça corrige.** ``AI_PROVIDER=fake`` est le défaut, et sa sortie
``extract_cv`` est « vide mais valide » : aucune expérience, aucune
compétence, aucune formation. Déposer un CV produisait donc un écran de revue
VIDE, sans erreur. Tout le parcours en dépend — sans profil peuplé, le
matching n'a rien à comparer.

Le provider réel (Anthropic) lève ce blocage mais demande une clé, un budget,
et la résolution d'une question juridique sur la localisation du traitement
(Q4). Ce module offre la troisième voie : **extraire par règles ce qui est
littéralement écrit dans le document**.

**Pourquoi ce n'est pas un pis-aller.** Le produit interdit l'invention
(08 §7.2) et pose que « les calculs métier ne doivent pas dépendre
uniquement d'un LLM ». Un extracteur par règles ne peut pas inventer : il ne
recopie que des sous-chaînes du document. Il satisfait donc
:func:`app.ai.tasks.extract_cv.anchor_check` **par construction**, là où un
modèle doit être vérifié a posteriori. Il est aussi insensible aux
injections : il n'exécute aucune instruction, il découpe du texte.

**Ce qu'il fait moins bien qu'un modèle**, et c'est assumé : il suit la
STRUCTURE du document. Un CV sans sections reconnaissables, en colonnes
fusionnées par l'extraction PDF, ou rédigé en prose continue, rend peu de
résultats — avec un avertissement, jamais une invention. La confiance est
calibrée sur ce doute : les éléments ambigus passent sous le seuil de 0,5 de
l'interface et arrivent DÉCOCHÉS dans l'écran de revue. L'utilisateur
complète ce qui manque ; il n'a jamais à corriger ce qui a été deviné.

**Contraintes d'ancrage** (:func:`_quote_anchors`), qui dictent la forme du
code : une citation doit faire au moins 25 caractères normalisés, être une
sous-chaîne EXACTE du document (NFKC + espaces compactés) et **contenir le
libellé extrait**. D'où :func:`_citation`, qui étend la citation aux lignes
voisines jusqu'à la longueur minimale — les lignes consécutives jointes par
une espace sont bien une sous-chaîne du document normalisé.
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

#: Longueur minimale d'une citation (``extract_cv.MIN_QUOTE_CHARS``).
#: Dupliquée volontairement plutôt qu'importée : ce module ne doit pas
#: dépendre de la tâche qui l'appelle. Un test vérifie l'égalité.
CITATION_MIN = 25

#: Longueur maximale d'une citation (schéma ``Evidence.quote``).
CITATION_MAX = 500

#: Confiances. Calibrées sur le seuil de 0,5 de l'écran de revue : en
#: dessous, l'élément arrive DÉCOCHÉ. Tout ce dont la structure ne répond pas
#: clairement passe donc sous ce seuil — c'est le sens du produit, pas une
#: timidité : mieux vaut un champ à compléter qu'un champ faux à repérer.
CONF_EXPLICITE = 0.9
CONF_PARTIELLE = 0.7
CONF_AMBIGUE = 0.45

_MOIS = {
    "janvier": 1, "janv": 1, "jan": 1, "january": 1,
    "fevrier": 2, "fev": 2, "feb": 2, "february": 2,
    "mars": 3, "mar": 3, "march": 3,
    "avril": 4, "avr": 4, "apr": 4, "april": 4,
    "mai": 5, "may": 5,
    "juin": 6, "jun": 6, "june": 6,
    "juillet": 7, "juil": 7, "jul": 7, "july": 7,
    "aout": 8, "aou": 8, "aug": 8, "august": 8,
    "septembre": 9, "sept": 9, "sep": 9, "september": 9,
    "octobre": 10, "oct": 10, "october": 10,
    "novembre": 11, "nov": 11, "november": 11,
    "decembre": 12, "dec": 12, "december": 12,
}

#: « en cours » : fin de mission non datée. Jamais une date devinée.
_EN_COURS = re.compile(
    r"\b(aujourd'?hui|auj|present|présent|actuel(?:lement)?|en cours"
    r"|now|current|ongoing|to date)\b",
    re.IGNORECASE,
)

#: Séparateurs entre intitulé et employeur. Deux classes, et la distinction
#: compte : ``re.split`` prend le séparateur le plus À GAUCHE, pas le plus
#: fiable. « Développeur backend, Python — ACME » se couperait sur la virgule
#: et rendrait « Python — ACME » comme employeur. Les forts sont donc essayés
#: en premier, dans une passe séparée.
_SEPARATEURS_FORTS = re.compile(
    r"\s(?:[—–·|•]|-{1,2}|@)\s|\s(?:chez|at)\s", re.IGNORECASE
)

#: La virgule sépare aussi bien un employeur d'un intitulé que deux mots d'un
#: même intitulé. Retenue en dernier recours, et la confiance le dit.
_SEPARATEUR_FAIBLE = re.compile(r",\s+")

#: Titres de section, par nature. Comparés après normalisation sans accents.
_SECTIONS: dict[str, tuple[str, ...]] = {
    "experience": (
        "experience", "experiences", "experience professionnelle",
        "experiences professionnelles", "parcours", "parcours professionnel",
        "work experience", "professional experience", "employment",
        "employment history", "carriere",
    ),
    "education": (
        "formation", "formations", "diplome", "diplomes", "etudes",
        "education", "academic background", "qualifications", "scolarite",
    ),
    "skill": (
        "competences", "competence", "competences techniques",
        "skills", "technical skills", "technologies", "stack",
        "outils", "savoir faire", "expertise",
    ),
    "language": ("langues", "langue", "languages", "language"),
}

_LANGUES = {
    "francais": "fr", "french": "fr",
    "anglais": "en", "english": "en",
    "espagnol": "es", "spanish": "es", "espanol": "es",
    "allemand": "de", "german": "de", "deutsch": "de",
    "italien": "it", "italian": "it", "italiano": "it",
    "portugais": "pt", "portuguese": "pt",
    "neerlandais": "nl", "dutch": "nl",
    "russe": "ru", "russian": "ru",
    "chinois": "zh", "mandarin": "zh", "chinese": "zh",
    "japonais": "ja", "japanese": "ja",
    "arabe": "ar", "arabic": "ar",
    "polonais": "pl", "polish": "pl",
    "suedois": "sv", "swedish": "sv",
}

#: Mentions de niveau → CECRL. Seules les mentions EXPLICITES comptent : une
#: langue citée sans niveau ne reçoit pas de niveau deviné.
_NIVEAUX: tuple[tuple[str, str], ...] = (
    ("c2", "C2"), ("c1", "C1"), ("b2", "B2"), ("b1", "B1"),
    ("a2", "A2"), ("a1", "A1"),
    ("langue maternelle", "C2"), ("maternelle", "C2"), ("native", "C2"),
    ("bilingue", "C2"), ("bilingual", "C2"),
    ("courant", "B2"), ("fluent", "B2"), ("avance", "B2"), ("advanced", "B2"),
    ("intermediaire", "B1"), ("intermediate", "B1"),
    ("scolaire", "A2"), ("notions", "A1"), ("basic", "A1"), ("debutant", "A1"),
)

#: Séparateurs d'une liste de compétences sur une ligne.
_LISTE = re.compile(r"[,;/·•|]| - |•")

#: Ce qui distingue un LIBELLÉ de compétence d'une PHRASE. La longueur seule
#: ne suffit pas : « Je maîtrise la conception d'architectures distribuées et
#: l'animation d'équipes pluridisciplinaires » fait 97 caractères, passait
#: sous un plafond de 100 et sous la limite du schéma — et arrivait à
#: l'utilisateur comme une compétence. Défaut trouvé par le test de ce
#: module, pas en relecture. Le nombre de MOTS est le discriminant utile.
LIBELLE_MAX = 60
MOTS_MAX = 5

#: Un pronom en tête de ligne trahit une phrase, quelle que soit sa longueur.
_PRONOM = re.compile(r"^(?:j'|je|nous|vous|tu|il|elle|on|we|you|i)\b", re.IGNORECASE)


def est_libelle(texte: str) -> bool:
    """``True`` si ``texte`` peut être un libellé de compétence."""
    return (
        2 <= len(texte) <= LIBELLE_MAX
        and len(texte.split()) <= MOTS_MAX
        and _PRONOM.match(texte) is None
    )


def mentionne_une_langue(texte: str) -> bool:
    """``True`` si ``texte`` nomme une langue vivante.

    Une exigence linguistique a son propre champ, avec un niveau CECRL. Sans
    ce filtre, « Anglais courant exigé » arrivait AUSSI dans les compétences,
    en double et sans niveau — défaut trouvé par le test de bout en bout de
    l'extraction d'offre, pas en relecture.
    """
    sans_accents = _sans_accents(texte).casefold()
    return any(re.search(rf"\b{nom}\b", sans_accents) for nom in _LANGUES)

#: Préfixe d'étiquette d'une ligne de liste : « Langages : … ».
_ETIQUETTE = re.compile(r"^[^:]{2,40}\s*:\s*")

#: Marqueurs d'instruction — mêmes motifs que la tâche. Détectés pour
#: AVERTIR : un extracteur par règles n'exécute rien, mais la personne a le
#: droit de savoir que son document en contient.
_INJECTION = re.compile(
    r"ignor(?:e|ez|er)\b|oublie|disregard|instruction|consigne|system prompt|"
    r"tu dois|you must|assistant",
    re.IGNORECASE,
)


def _sans_accents(texte: str) -> str:
    decompose = unicodedata.normalize("NFD", texte)
    return "".join(c for c in decompose if unicodedata.category(c) != "Mn")


def _cle(texte: str) -> str:
    """Forme comparable d'un titre de section : sans accents, sans ponctuation."""
    return re.sub(r"[^a-z ]+", " ", _sans_accents(texte).casefold()).strip()


def _normaliser(texte: str) -> str:
    """Même normalisation que l'ancrage (NFKC + espaces compactés)."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", texte)).strip()


@dataclass(frozen=True)
class _Ligne:
    index: int
    texte: str


def _lignes(document: str) -> list[_Ligne]:
    """Lignes non vides, dans l'ordre, avec leur rang d'origine."""
    return [
        _Ligne(rang, ligne.strip())
        for rang, ligne in enumerate(document.splitlines())
        if ligne.strip()
    ]


def _citation(lignes: list[_Ligne], debut: int, fin: int) -> str:
    """Citation ancrable couvrant ``lignes[debut:fin]``, étendue si trop courte.

    Les lignes consécutives jointes par une espace sont une sous-chaîne
    EXACTE du document normalisé (``\\s+`` → espace) : c'est ce qui rend la
    citation ancrable sans recopier le document entier.
    """
    bas, haut = debut, max(fin, debut + 1)
    while True:
        extrait = _normaliser(" ".join(ligne.texte for ligne in lignes[bas:haut]))
        if len(extrait) >= CITATION_MIN or (bas == 0 and haut >= len(lignes)):
            return extrait[:CITATION_MAX]
        # On étend d'abord vers l'aval (la suite décrit l'élément), puis vers
        # l'amont — jamais au-delà du document.
        if haut < len(lignes):
            haut += 1
        elif bas > 0:
            bas -= 1
        else:
            return extrait[:CITATION_MAX]


def _sections(lignes: list[_Ligne]) -> dict[str, list[int]]:
    """Rang des lignes de chaque section (hors ligne de titre).

    Un titre de section est une ligne COURTE dont la forme comparable figure
    dans :data:`_SECTIONS`. La contrainte de longueur évite de prendre une
    phrase contenant « compétences » pour un titre.
    """
    titres: dict[str, str] = {
        libelle: nature for nature, libelles in _SECTIONS.items() for libelle in libelles
    }
    decoupe: dict[str, list[int]] = {}
    courante: str | None = None
    for position, ligne in enumerate(lignes):
        if len(ligne.texte) <= 45:
            nature = titres.get(_cle(ligne.texte))
            if nature is not None:
                courante = nature
                decoupe.setdefault(nature, [])
                continue
        if courante is not None:
            decoupe[courante].append(position)
    return decoupe


#: Une année plausible sur un CV. Le préfixe ``19|20`` évite de prendre un
#: nombre de lignes de code ou un effectif pour une date.
_ANNEE = r"(?:19|20)\d{2}"


def _date_partielle(fragment: str) -> str | None:
    r"""``YYYY`` ou ``YYYY-MM`` à partir d'un fragment, sinon ``None``.

    On trouve d'abord l'ANNÉE en fin de fragment, puis on regarde ce qui la
    précède — un mois numérique ou un mois nommé. L'inverse, un motif unique
    décrivant toutes les formes, est ce qui a produit le défaut d'origine :
    ``\d{1,2}?[/.\-]?\d{4}`` exige cinq à six chiffres et ne reconnaît donc
    AUCUNE année seule. Résultat, « Mars 2020 – Juin 2023 » ne donnait aucune
    période, et la section Expérience rendait une liste vide — sans erreur.

    Aucune date n'est complétée : « 2020 » reste « 2020 », jamais
    « 2020-01 ». Une année devinée est une invention.
    """
    fragment = fragment.strip()
    fin = re.search(rf"({_ANNEE})\s*$", fragment)
    if fin is None:
        return None
    annee = fin.group(1)
    avant = fragment[: fin.start()].strip().rstrip("/.- ")
    if not avant:
        return annee
    numerique = re.search(r"(\d{1,2})$", avant)
    if numerique:
        mois = int(numerique.group(1))
        return f"{annee}-{mois:02d}" if 1 <= mois <= 12 else annee
    nomme = re.search(r"([A-Za-zÀ-ÿ]{3,12})\.?$", avant)
    if nomme:
        mois_nomme = _MOIS.get(_sans_accents(nomme.group(1)).casefold().rstrip("."))
        if mois_nomme:
            return f"{annee}-{mois_nomme:02d}"
    # Un mot qui n'est pas un mois (« Diplômé 2017 ») : l'année reste bonne.
    return annee


#: Un point de date : « 2020 », « 01/2020 », « Mars 2020 », « janv. 2020 ».
_POINT = rf"(?:[A-Za-zÀ-ÿ]{{3,12}}\.?\s+)?(?:\d{{1,2}}[/.\-])?{_ANNEE}"

#: Ce qui sépare deux bornes. Les alternatives en lettres exigent des espaces
#: autour : sans cela, le « a » de « janvier » servirait de séparateur.
_LIEN = r"(?:\s*[-–—]\s*|\s+(?:a|à|to|jusqu'?a|jusqu'?à)\s+)"

_INTERVALLE = re.compile(
    rf"(?P<debut>{_POINT}){_LIEN}(?P<fin>{_POINT}|[^\s,;|]+)",
    re.IGNORECASE,
)

_DEPUIS = re.compile(
    rf"\b(?:depuis|since|from)\s+(?P<debut>{_POINT})",
    re.IGNORECASE,
)


def _periode(ligne: str) -> tuple[str, str | None, str] | None:
    """``(début, fin|None, texte de la période)`` — ``None`` si pas de date.

    ``fin`` à ``None`` signifie « en cours », jamais « inconnue » : on ne
    retient une période que si le début est lisible.
    """
    depuis = _DEPUIS.search(ligne)
    if depuis:
        debut = _date_partielle(depuis.group("debut"))
        if debut:
            return debut, None, depuis.group(0)
    intervalle = _INTERVALLE.search(ligne)
    if intervalle:
        debut = _date_partielle(intervalle.group("debut"))
        if debut:
            fin = _date_partielle(intervalle.group("fin"))
            if fin is None and not _EN_COURS.search(ligne):
                # Borne de fin illisible et rien n'indique un poste en cours :
                # on ne retient RIEN. Rendre « fin inconnue » serait rendre
                # « en cours », c'est-à-dire affirmer ce qu'on ignore.
                return None
            return debut, fin, intervalle.group(0)
    seule = re.search(rf"\b{_ANNEE}\b", ligne)
    if seule and _EN_COURS.search(ligne):
        debut = _date_partielle(seule.group(0))
        if debut:
            return debut, None, seule.group(0)
    return None


def _sans_periode(ligne: str, periode: str) -> str:
    """Ligne débarrassée de sa période et de la ponctuation résiduelle."""
    reste = ligne.replace(periode, " ")
    reste = re.sub(r"\(\s*\)|\[\s*\]", " ", reste)
    return re.sub(r"^[\s\-–—·|,:]+|[\s\-–—·|,:]+$", "", re.sub(r"\s+", " ", reste))


def _couper(reste: str) -> tuple[str, str, bool] | None:
    """``(intitulé, employeur, séparateur_fort)``, ou ``None``.

    Le booléen remonte jusqu'à la confiance : une coupure sur « — » est une
    lecture de la mise en page, une coupure sur une virgule est un pari.
    """
    for motif, fort in ((_SEPARATEURS_FORTS, True), (_SEPARATEUR_FAIBLE, False)):
        coupe = motif.split(reste, maxsplit=1)
        if len(coupe) != 2:
            continue
        gauche, droite = coupe[0].strip(" -–—·|,"), coupe[1].strip(" -–—·|,")
        # Une parenthèse de lieu (« ACME (Lyon) ») n'est pas l'employeur.
        droite = re.sub(r"\s*\([^)]*\)\s*$", "", droite).strip()
        if gauche and droite:
            return gauche, droite, fort
    return None


def _bornes_annees(debut: str, fin: str | None) -> tuple[int | None, int | None]:
    """Années entières pour une formation (``start_year`` / ``end_year``)."""
    return (
        int(debut[:4]) if debut else None,
        int(fin[:4]) if fin else None,
    )


def _est_puce(texte: str) -> bool:
    return bool(re.match(r"^[-–—*•·▪]\s|^•", texte))


def _description(lignes: list[_Ligne], apres: int, fin_section: int) -> str | None:
    """Puces qui suivent immédiatement un en-tête d'expérience.

    Recopiées telles quelles — c'est du contenu du document, pas une synthèse.
    S'arrête à la première ligne qui n'est pas une puce : un nouvel en-tête
    ne doit pas être absorbé dans la description du précédent.
    """
    puces = []
    for position in range(apres + 1, fin_section):
        if not _est_puce(lignes[position].texte):
            break
        puces.append(re.sub(r"^[-–—*•·▪•]\s*", "", lignes[position].texte))
    if not puces:
        return None
    return "\n".join(f"- {puce}" for puce in puces)[:3000]


def _experiences(
    lignes: list[_Ligne], positions: list[int], avertissements: list[str]
) -> list[dict[str, Any]]:
    """Expériences de la section « Expérience professionnelle ».

    Un en-tête d'expérience est une ligne PORTANT UNE PÉRIODE. Le couple
    (intitulé, employeur) est cherché dans une fenêtre de trois lignes — la
    ligne datée elle-même, celle d'avant, celle d'après — parce que les trois
    mises en page usuelles existent toutes :

        Développeur backend — ACME        2020 – 2023
        2020 – 2023 | Développeur backend | ACME
        Développeur backend
        ACME SAS · Mars 2020 – Juin 2023

    **Sans employeur identifiable, l'expérience n'est PAS émise** : il faudrait
    deviner lequel des deux fragments est l'entreprise. Un avertissement le
    dit, l'utilisateur complète. C'est le seul comportement compatible avec
    « ne jamais transformer une hypothèse en fait ».
    """
    if not positions:
        return []
    premiere, derniere = positions[0], positions[-1] + 1
    sortie: list[dict[str, Any]] = []
    consommees: set[int] = set()

    for position in positions:
        if position in consommees:
            continue
        periode = _periode(lignes[position].texte)
        if periode is None:
            continue
        debut, fin, brut = periode
        reste = _sans_periode(lignes[position].texte, brut)

        candidats: list[tuple[str, int]] = []
        if len(reste) >= 3:
            candidats.append((reste, position))
        if position - 1 >= premiere and position - 1 not in consommees:
            precedente = lignes[position - 1].texte
            if not _est_puce(precedente) and _periode(precedente) is None:
                candidats.append((precedente, position - 1))
        if position + 1 < derniere:
            suivante = lignes[position + 1].texte
            if not _est_puce(suivante) and _periode(suivante) is None:
                candidats.append((suivante, position + 1))

        couple: tuple[str, str] | None = None
        separateur_net = False
        rangs = [position]
        for texte, rang in candidats:
            coupe = _couper(texte)
            if coupe is not None:
                couple = (coupe[0], coupe[1])
                separateur_net = coupe[2]
                rangs = sorted({position, rang})
                break
        if couple is None and len(candidats) >= 2:
            # Deux fragments distincts, aucun séparateur : le premier est
            # l'intitulé, le second l'employeur. Lecture usuelle, mais une
            # LECTURE — d'où une confiance sous le seuil de l'interface.
            (gauche, rang_g), (droite, rang_d) = candidats[0], candidats[1]
            if gauche.casefold() != droite.casefold():
                couple = (gauche.strip(" -–—·|,"), droite.strip(" -–—·|,"))
                rangs = sorted({position, rang_g, rang_d})

        if couple is None:
            avertissements.append(
                "Expérience non retenue, employeur non identifiable : "
                f"« {lignes[position].texte[:80]} ». À compléter à la main."
            )
            continue

        intitule, employeur = couple
        dates_completes = "-" in debut and (fin is None or "-" in fin)
        if separateur_net and dates_completes:
            confiance = CONF_EXPLICITE
        elif separateur_net:
            confiance = CONF_PARTIELLE
        else:
            confiance = CONF_AMBIGUE

        consommees.update(rangs)
        sortie.append(
            {
                "title": intitule[:200],
                "company": employeur[:200],
                "start_date": debut,
                "end_date": fin,
                "description": _description(lignes, max(rangs), derniere),
                "confidence": confiance,
                "evidence": {"quote": _citation(lignes, min(rangs), max(rangs) + 1)},
            }
        )
    return sortie


def _formations(
    lignes: list[_Ligne], positions: list[int], avertissements: list[str]
) -> list[dict[str, Any]]:
    """Formations — même logique que les expériences, années entières.

    Une formation sans dates reste retenue (``start_year`` et ``end_year`` à
    ``None``, autorisés par le schéma) : un diplôme sans année est courant et
    reste une information utile. Sans établissement, en revanche, même règle
    que pour les expériences : non émise, avec un avertissement.
    """
    if not positions:
        return []
    premiere, derniere = positions[0], positions[-1] + 1
    sortie: list[dict[str, Any]] = []
    consommees: set[int] = set()

    for position in positions:
        if position in consommees or _est_puce(lignes[position].texte):
            continue
        periode = _periode(lignes[position].texte)
        if periode is not None:
            debut, fin, brut = periode
            reste = _sans_periode(lignes[position].texte, brut)
            annees = _bornes_annees(debut, fin)
        else:
            seule = re.search(rf"\b{_ANNEE}\b", lignes[position].texte)
            if seule is None:
                continue
            # Une année seule sur une ligne de formation est l'année d'OBTENTION
            # (« Master, 2017 »), pas l'année de début : ``start_year`` reste
            # nul plutôt que deviné.
            reste = _sans_periode(lignes[position].texte, seule.group(0))
            annees = (None, int(seule.group(0)))

        candidats: list[tuple[str, int]] = []
        if len(reste) >= 3:
            candidats.append((reste, position))
        if position + 1 < derniere and _periode(lignes[position + 1].texte) is None:
            candidats.append((lignes[position + 1].texte, position + 1))
        if (
            position - 1 >= premiere
            and position - 1 not in consommees
            and _periode(lignes[position - 1].texte) is None
        ):
            candidats.append((lignes[position - 1].texte, position - 1))

        couple: tuple[str, str] | None = None
        separateur_net = False
        rangs = [position]
        for texte, rang in candidats:
            coupe = _couper(texte)
            if coupe is not None:
                couple = (coupe[0], coupe[1])
                separateur_net = coupe[2]
                rangs = sorted({position, rang})
                break
        if couple is None and len(candidats) >= 2:
            (gauche, rang_g), (droite, rang_d) = candidats[0], candidats[1]
            if gauche.casefold() != droite.casefold():
                couple = (gauche.strip(" -–—·|,"), droite.strip(" -–—·|,"))
                rangs = sorted({position, rang_g, rang_d})

        if couple is None:
            avertissements.append(
                "Formation non retenue, établissement non identifiable : "
                f"« {lignes[position].texte[:80]} ». À compléter à la main."
            )
            continue

        diplome, etablissement = couple
        consommees.update(rangs)
        sortie.append(
            {
                "degree": diplome[:200],
                "institution": etablissement[:200],
                "start_year": annees[0],
                "end_year": annees[1],
                "confidence": CONF_EXPLICITE if separateur_net else CONF_AMBIGUE,
                "evidence": {"quote": _citation(lignes, min(rangs), max(rangs) + 1)},
            }
        )
    return sortie


def _competences(lignes: list[_Ligne], positions: list[int]) -> list[dict[str, Any]]:
    """Compétences — libellés TELS QU'ÉCRITS, jamais normalisés ni enrichis.

    La citation est la LIGNE ENTIÈRE, pas le libellé : « Python » fait six
    caractères, et l'ancrage en exige vingt-cinq — à raison, car une
    sous-chaîne courte se retrouve par hasard dans presque tout document.
    La ligne entière contient bien le libellé, elle ancre donc.
    """
    sortie: list[dict[str, Any]] = []
    vus: set[str] = set()
    for position in positions:
        ligne = lignes[position].texte
        corps = re.sub(r"^[-–—*•·▪•]\s*", "", ligne)
        corps = _ETIQUETTE.sub("", corps, count=1)
        citation = _citation(lignes, position, position + 1)
        morceaux = [
            morceau.strip(" .·•-–—")
            for morceau in _LISTE.split(corps)
            if morceau.strip(" .·•-–—")
        ]
        for morceau in morceaux:
            if not est_libelle(morceau) or mentionne_une_langue(morceau):
                continue
            cle = morceau.casefold()
            if cle in vus:
                continue
            if _normaliser(morceau).casefold() not in _normaliser(citation).casefold():
                continue  # le libellé doit tenir dans sa propre citation
            vus.add(cle)
            sortie.append(
                {
                    "label": morceau,
                    "confidence": CONF_EXPLICITE if len(morceaux) > 1 else CONF_PARTIELLE,
                    "evidence": {"quote": citation},
                }
            )
    return sortie


def _langues(
    lignes: list[_Ligne], positions: list[int], avertissements: list[str]
) -> list[dict[str, Any]]:
    """Langues — ISO 639-1 + CECRL, le niveau seulement s'il est ÉCRIT.

    Une langue citée sans niveau garde ``evidence`` et reçoit B1 avec une
    confiance de 0,4 : le niveau est un défaut déclaré, pas une mesure. Le
    seuil de l'interface étant à 0,5, l'élément arrive décoché — la personne
    choisit son niveau au lieu de corriger le nôtre.
    """
    sortie: list[dict[str, Any]] = []
    vus: set[str] = set()
    for position in positions:
        ligne = lignes[position].texte
        citation = _citation(lignes, position, position + 1)
        for fragment in re.split(r"[,;|•·]|\s{2,}", ligne):
            sans_accents = _sans_accents(fragment).casefold()
            code = next(
                (iso for nom, iso in _LANGUES.items() if re.search(rf"\b{nom}\b", sans_accents)),
                None,
            )
            if code is None or code in vus:
                continue
            niveau = next(
                (cecrl for mot, cecrl in _NIVEAUX if re.search(rf"\b{mot}\b", sans_accents)),
                None,
            )
            vus.add(code)
            if niveau is None:
                avertissements.append(
                    f"Niveau non précisé pour une langue ({code}) : à choisir vous-même."
                )
            sortie.append(
                {
                    "lang_code": code,
                    "level": niveau or "B1",
                    "confidence": CONF_EXPLICITE if niveau else 0.4,
                    "evidence": {"quote": citation},
                }
            )
    return sortie


def parse_cv(document: str) -> dict[str, Any]:
    """Extraction par règles — la forme ``cv_extraction``, sans réseau.

    Ne rend que des sous-chaînes du document. Ne complète aucune date, ne
    devine aucun niveau, n'ajoute aucune compétence absente. Les sections
    illisibles produisent un avertissement, jamais un résultat.
    """
    lignes = _lignes(document)
    avertissements: list[str] = []
    if _INJECTION.search(document):
        # Un extracteur par règles n'exécute rien ; la personne a tout de
        # même le droit de savoir ce que son document contient.
        avertissements.append(
            "Phrase ressemblant à une instruction détectée dans le document : "
            "traitée comme du texte, jamais exécutée."
        )

    decoupe = _sections(lignes)
    if not decoupe:
        avertissements.append(
            "Aucune section reconnue (Expérience, Formation, Compétences, "
            "Langues). L'extraction automatique n'a rien pu structurer — "
            "saisissez votre profil à la main."
        )

    sortie: dict[str, Any] = {
        # Pas de ``headline`` ni de ``summary`` : la première ligne d'un CV
        # est presque toujours le NOM de la personne. L'émettre serait à la
        # fois une donnée personnelle inutile et une déduction.
        "headline": None,
        "summary": None,
        "experiences": _experiences(lignes, decoupe.get("experience", []), avertissements),
        "educations": _formations(lignes, decoupe.get("education", []), avertissements),
        "skills": _competences(lignes, decoupe.get("skill", [])),
        "languages": _langues(lignes, decoupe.get("language", []), avertissements),
        "warnings": avertissements,
    }
    if not any(sortie[cle] for cle in ("experiences", "educations", "skills", "languages")):
        avertissements.append(
            "Extraction par règles : aucun élément structuré trouvé. Un CV "
            "en colonnes ou en prose continue se prête mal à ce mode."
        )
    return sortie

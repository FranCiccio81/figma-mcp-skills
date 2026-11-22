"""Connecteur Job-Room — bourse officielle de l'emploi du SECO (Suisse).

Source : ``www.job-room.ch``, exploitée par le Secrétariat d'État à
l'économie (SECO), Direction du travail. C'est la bourse publique de l'emploi
de la Confédération : elle agrège les postes annoncés par les employeurs, ceux
soumis à l'obligation d'annonce, et des annonces de sites partenaires.

⚠️ **BASE LÉGALE — À LIRE AVANT D'ACTIVER CE CONNECTEUR.**

Les informations juridiques du SECO, auxquelles le pied de page de
job-room.ch renvoie sous l'intitulé « Droits d'usage », disent ceci, mot pour
mot (https://www.arbeit.swiss/fr/informations-juridiques, consulté le
2026-11-22) :

    « Les droits d'auteur et tous les autres droits liés aux contenus,
    postes vacants, illustrations, photographies et autres fichiers présents
    sur le site www.travail.swiss sont propriété exclusive du SECO […]. La
    reproduction de chacun de ces éléments requiert préalablement une
    autorisation écrite des détenteurs des droits d'auteur. »

et, deux phrases plus loin :

    « L'intégration (montage) de pages ou d'éléments de pages issues de
    www.travail.swiss sur d'autres sites Internet est également soumise à
    autorisation. La mention d'hyperliens vers www.travail.swiss n'est pas
    considérée comme une intégration. »

Ce qu'il faut en retenir, sans interprétation de notre part :

- **renvoyer vers une offre par un hyperlien est explicitement permis** ;
- **reproduire le contenu des postes vacants demande une autorisation écrite
  préalable** — et ingérer des annonces dans une base pour les réafficher est
  une reproduction.

Le ``robots.txt`` du site dit par ailleurs « Do not crawl Job Adverts » et
interdit ``/job-search/``. Le chemin de cette API n'y figure pas, mais
l'intention est claire et nous ne la contournons pas : ce connecteur ne
s'active pas tout seul.

**C'est pourquoi** :func:`build_job_room_connector` **refuse de se construire
tant qu'aucune référence d'autorisation n'est enregistrée** (variable
``INGESTION_JOB_ROOM_AUTORISATION``). Le drapeau ``FEATURE_SOURCE_JOB_ROOM``
ne suffit pas : il dit « nous avons tranché », la référence dit « voici la
preuve ». Le SECO gère des comptes d'accès API — son portail d'administration
comporte un écran « Gérer les utilisateurs API » avec un contact technique —
c'est la porte à laquelle frapper.

**Ce que la source publie, et ce qu'elle ne publie pas.** Vérifié sur un
échantillon de 100 offres réelles des cantons de Vaud et Genève :

- lien d'origine : présent sur 100/100 ;
- employeur nommé, commune, code postal, canton, coordonnées : 100/100 ;
- durée du contrat (``permanent``) : structurée, 79 durables / 21 limitées ;
- **télétravail : jamais renseigné** (``workForms`` vide sur 100/100) ;
- **expérience exigée : jamais renseignée** (``workExperience`` nul) ;
- **niveaux de langue : jamais renseignés** — les exigences linguistiques
  existent (52 occurrences) mais toujours sans niveau parlé ni écrit.

Ce dernier point dicte un choix : **aucune langue n'est émise**. La
structure ``RawJob`` exige un niveau CECRL, et en inventer un ferait
pénaliser un candidat au nom d'une exigence que l'employeur n'a jamais
formulée. La dimension « langues » reste donc inconnue pour cette source —
ce qui est la vérité — plutôt que fausse.
"""

import logging
import time
from datetime import UTC, datetime
from typing import Any

import httpx

from app.modules.ingestion.connectors.base import (
    DEFAULT_TIMEOUT,
    FetchResult,
    RawJob,
    RawLocation,
    post_with_retry,
)

logger = logging.getLogger(__name__)

SLUG = "job-room"
SEARCH_URL = "https://www.job-room.ch/jobadservice/api/jobAdvertisements/_search"

#: Taille de page vérifiée contre l'API réelle (100 offres rendues en une
#: requête, 509 ko). Au-delà, l'API renvoie une erreur de validation.
PAGE_SIZE = 100

#: Garde-fou de pagination. 50 pages = 5 000 offres par cycle et par
#: configuration de cantons — au-delà, le cycle est déclaré TRONQUÉ plutôt
#: que de tourner sans fin.
MAX_PAGES = 50

#: Fenêtre de publication demandée, en JOURS. L'API ne sait pas filtrer sur un
#: horodatage : son seul paramètre temporel est « en ligne depuis N jours ».
#: Le premier cycle ratisse large, les suivants se contentent d'une fenêtre
#: courte — avec chevauchement volontaire, l'idempotence de l'ingestion
#: absorbant les doublons (07 §4.3).
FENETRE_PREMIER_CYCLE = 30
FENETRE_CYCLE_SUIVANT = 7

#: Pause entre deux pages — politesse envers un service public. La même que
#: celle des connecteurs ATS.
INTERVALLE_MINIMAL = 1.0

#: ``employment.permanent`` est un booléen structuré : durable ou limité.
#: Aucune troisième valeur n'existe, d'où la confiance de 1,0.
_CONTRAT = {True: "permanent", False: "fixed_term"}


class JobRoomIndisponible(RuntimeError):
    """Le connecteur est demandé sans la base légale qu'il exige."""


def _lien(contenu: dict[str, Any], identifiant: str) -> str:
    """Lien d'ORIGINE de l'annonce, jamais une page à nous.

    Priorité au lien externe publié par la source, puis au formulaire de
    candidature, puis à la fiche sur job-room. La personne doit pouvoir
    vérifier l'annonce chez celui qui l'a écrite — c'est aussi la seule
    forme de reprise que les droits d'usage du SECO autorisent sans réserve.
    """
    externe = contenu.get("externalUrl")
    if externe:
        return str(externe)
    formulaire = (contenu.get("applyChannel") or {}).get("formUrl")
    if formulaire:
        return str(formulaire)
    return f"https://www.job-room.ch/job-search/{identifiant}"


def _description(contenu: dict[str, Any], langue_voulue: str | None) -> tuple[str, str, str | None]:
    """``(intitulé, description, langue)`` — la version demandée, sinon la première.

    Une annonce suisse est souvent publiée en plusieurs langues. On prend
    celle que l'utilisateur lira, quand elle existe ; sinon la première, en
    conservant son code de langue pour que l'aval sache à quoi il a affaire.
    """
    versions = contenu.get("jobDescriptions") or []
    if not versions:
        return "", "", None
    choisie = next(
        (v for v in versions if v.get("languageIsoCode") == langue_voulue), versions[0]
    )
    return (
        str(choisie.get("title") or ""),
        str(choisie.get("description") or ""),
        choisie.get("languageIsoCode"),
    )


def parse_offer(enveloppe: dict[str, Any], *, langue: str | None = "fr") -> RawJob:
    """Mappe une annonce Job-Room vers :class:`RawJob` (07 §5.1)."""
    # L'API enveloppe chaque annonce dans `jobAdvertisement` ; accepter aussi
    # l'annonce nue rend la fonction testable sur un extrait de payload.
    annonce = enveloppe.get("jobAdvertisement", enveloppe)
    contenu = annonce["jobContent"]
    identifiant = str(annonce["id"])

    titre, description, langue_annonce = _description(contenu, langue)

    entreprise = contenu.get("company") or {}
    lieu = contenu.get("location") or {}
    coordonnees = lieu.get("coordinates") or {}

    emplacements: list[RawLocation] = []
    if lieu.get("city"):
        emplacements.append(
            RawLocation(
                label=str(lieu["city"]),
                # L'API rend les coordonnées en CHAÎNES ("6.116"), pas en
                # nombres : les convertir ici plutôt que de laisser un
                # `"6.116"` traverser la chaîne jusqu'à une comparaison
                # géographique silencieusement fausse.
                lat=float(coordonnees["lat"]) if coordonnees.get("lat") else None,
                lon=float(coordonnees["lon"]) if coordonnees.get("lon") else None,
                country_code=lieu.get("countryIsoCode") or "CH",
            )
        )

    emploi = contenu.get("employment") or {}
    durable = emploi.get("permanent")
    contrat = _CONTRAT.get(durable) if isinstance(durable, bool) else None

    publication = annonce.get("publication") or {}
    publie_le = _date(publication.get("startDate"))
    expire_le = _date(publication.get("endDate"))

    return RawJob(
        external_ref=identifiant,
        # La source ne publie pas d'identifiant d'employeur stable : le champ
        # `company` est parfois un « surrogate » (17 sur 100), c'est-à-dire un
        # enregistrement de substitution. La déduplication inter-sources se
        # fait donc à l'étage 2 (D13).
        employer_ref=None,
        title=titre,
        company=str(entreprise.get("name") or "Employeur non précisé"),
        description=description,
        url=_lien(contenu, identifiant),
        payload=annonce,
        locations=emplacements,
        posted_at=publie_le,
        expires_at=expire_le,
        contract=contrat,
        contract_conf=1.0 if contrat else None,
        # Télétravail, expérience, salaire et niveaux de langue : non publiés
        # par cette source (vérifié sur 100 offres). Laissés inconnus — voir
        # la docstring du module.
        language=langue_annonce,
    )


def _date(valeur: Any) -> datetime | None:
    """``"2026-11-22"`` → datetime UTC ; ``None`` sur une valeur illisible."""
    if not valeur:
        return None
    try:
        return datetime.fromisoformat(str(valeur)).replace(tzinfo=UTC)
    except ValueError:
        logger.warning("job_room_date_illisible valeur=%r", valeur)
        return None


class JobRoomConnector:
    """Connecteur de la bourse officielle suisse (kind=public_api).

    Recherche par CANTONS : c'est la maille que l'API expose et celle qui
    correspond à la façon dont on cherche un emploi en Suisse. Pas de
    découverte automatique — les cantons sont déclarés explicitement, comme
    les boards ATS (07 §2).
    """

    slug = SLUG

    def __init__(
        self,
        cantons: list[str],
        *,
        langue: str = "fr",
        http_client: httpx.Client | None = None,
        min_interval_seconds: float = INTERVALLE_MINIMAL,
    ) -> None:
        self._cantons = cantons
        self._langue = langue
        self._http = http_client or httpx.Client(
            timeout=DEFAULT_TIMEOUT,
            headers={"User-Agent": "Boussole/0.1 (connecteur offres emploi)"},
        )
        self._min_interval = min_interval_seconds

    def fetch(self, state: str | None) -> FetchResult:
        """Un cycle complet, paginé, sur les cantons déclarés.

        Le curseur est l'horodatage du dernier cycle réussi. Il ne sert PAS à
        filtrer côté API — celle-ci ne sait filtrer que sur « en ligne depuis
        N jours » — mais à choisir la largeur de la fenêtre : large au
        premier passage, courte ensuite.
        """
        maintenant = datetime.now(UTC)
        fenetre = FENETRE_PREMIER_CYCLE if state is None else FENETRE_CYCLE_SUIVANT
        criteres = {
            "permanent": None,
            "workloadPercentageMin": 0,
            "workloadPercentageMax": 100,
            "onlineSince": fenetre,
            "displayRestricted": False,
            "euresDisplay": False,
            "keywords": [],
            "professionCodes": [],
            "communalCodes": [],
            "cantonCodes": self._cantons,
        }

        offres: list[RawJob] = []
        erreurs = 0
        complet = True
        for page in range(MAX_PAGES):
            if page:
                time.sleep(self._min_interval)
            reponse = post_with_retry(
                self._http,
                SEARCH_URL,
                json_body=criteres,
                params={"page": page, "size": PAGE_SIZE, "sort": "date_desc"},
            )
            lot = reponse.json()
            if not lot:
                break
            for enveloppe in lot:
                try:
                    offres.append(parse_offer(enveloppe, langue=self._langue))
                except Exception:
                    erreurs += 1
                    logger.exception("job_room_offre_illisible")
            if len(lot) < PAGE_SIZE:
                break
        else:
            complet = False
            logger.warning("job_room_max_pages_atteint pages=%d", MAX_PAGES)

        logger.info(
            "job_room_cycle cantons=%s fenetre_jours=%d offres=%d erreurs=%d complet=%s",
            ",".join(self._cantons), fenetre, len(offres), erreurs, complet,
        )
        return FetchResult(
            jobs=offres,
            cursor=maintenant.isoformat(),
            complete=complet,
            parse_errors=erreurs,
        )

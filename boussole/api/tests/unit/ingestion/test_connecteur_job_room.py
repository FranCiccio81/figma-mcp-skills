"""Connecteur de la bourse officielle suisse (SECO) — mapping et garde légale.

La charge utile de ce fichier reproduit la STRUCTURE vérifiée contre l'API
réelle le 2026-11-22, sur un échantillon de 100 annonces des cantons de Vaud
et Genève : lien externe présent sur 100/100, employeur et coordonnées sur
100/100, durée de contrat structurée, et — ce qui compte autant — télétravail,
expérience et niveaux de langue JAMAIS renseignés. Les valeurs sont inventées,
la forme ne l'est pas.

Deux pièges du terrain sont figés ici :

- l'API rend les coordonnées en CHAÎNES (``"6.116"``), pas en nombres. Laisser
  passer une chaîne jusqu'à une comparaison géographique donnerait une
  distance silencieusement fausse ;
- les exigences linguistiques existent sans niveau. En inventer un ferait
  pénaliser un candidat au nom d'une exigence que l'employeur n'a jamais
  formulée.
"""

import json

import httpx
import pytest

from app.modules.ingestion.connectors.job_room import (
    PAGE_SIZE,
    JobRoomConnector,
    parse_offer,
)
from app.modules.ingestion.settings import IngestionSettings


def annonce(**ecrasements) -> dict:
    """Une annonce à la forme exacte de l'API, personnalisable par champ."""
    base = {
        "jobAdvertisement": {
            "id": "d350eb66-6fc2-4c38-a910-51a8c48a0b1f",
            "stellennummerEgov": "242924963",
            "status": "PUBLISHED_PUBLIC",
            "sourceSystem": "API",
            "jobContent": {
                "externalUrl": "https://exemple-emploi.ch/annonce/1",
                "jobDescriptions": [
                    {
                        "languageIsoCode": "fr",
                        "title": "Chargé·e de projets assurance",
                        "description": "Pilotage de projets produits d'assurance.",
                    },
                    {
                        "languageIsoCode": "de",
                        "title": "Projektleiter Versicherung",
                        "description": "Leitung von Versicherungsprojekten.",
                    },
                ],
                "company": {
                    "name": "Banque Exemple SA",
                    "postalCode": "1003",
                    "city": "Lausanne",
                    "countryIsoCode": "CH",
                    "surrogate": False,
                },
                "employment": {
                    "permanent": True,
                    "workloadPercentageMin": "80",
                    "workloadPercentageMax": "100",
                    "workForms": [],
                },
                "location": {
                    "city": "Lausanne",
                    "postalCode": "1003",
                    "cantonCode": "VD",
                    "countryIsoCode": "CH",
                    # CHAÎNES, comme l'API réelle.
                    "coordinates": {"lon": "6.633", "lat": "46.519"},
                },
                "occupations": [{"avamOccupationCode": "102152", "workExperience": None}],
                "languageSkills": [
                    {"languageIsoCode": "fr", "spokenLevel": None, "writtenLevel": None}
                ],
                "applyChannel": {"formUrl": "https://exemple-emploi.ch/postuler/1"},
            },
            "publication": {
                "startDate": "2026-11-20",
                "endDate": "2026-12-20",
                "publicDisplay": True,
            },
        }
    }
    base["jobAdvertisement"]["jobContent"].update(ecrasements.pop("jobContent", {}))
    base["jobAdvertisement"].update(ecrasements)
    return base


class TestLeMappingDesChampsPublies:
    def test_les_champs_essentiels(self) -> None:
        offre = parse_offer(annonce())

        assert offre.external_ref == "d350eb66-6fc2-4c38-a910-51a8c48a0b1f"
        assert offre.title == "Chargé·e de projets assurance"
        assert offre.company == "Banque Exemple SA"
        assert offre.contract == "permanent"
        assert offre.contract_conf == 1.0

    def test_les_coordonnees_deviennent_des_nombres(self) -> None:
        """L'API les rend en chaînes. Une chaîne qui traverse la chaîne de
        traitement jusqu'à un calcul de distance ne lève pas d'erreur : elle
        donne un mauvais résultat."""
        lieu = parse_offer(annonce()).locations[0]

        assert lieu.lat == pytest.approx(46.519)
        assert lieu.lon == pytest.approx(6.633)
        assert isinstance(lieu.lat, float) and isinstance(lieu.lon, float)
        assert lieu.label == "Lausanne"
        assert lieu.country_code == "CH"

    def test_un_contrat_limite_est_distingue(self) -> None:
        offre = parse_offer(annonce(jobContent={"employment": {"permanent": False}}))

        assert offre.contract == "fixed_term"

    def test_une_duree_non_booleenne_reste_inconnue(self) -> None:
        offre = parse_offer(annonce(jobContent={"employment": {"permanent": None}}))

        assert offre.contract is None and offre.contract_conf is None

    def test_les_dates_de_publication(self) -> None:
        offre = parse_offer(annonce())

        assert offre.posted_at is not None and offre.posted_at.year == 2026
        assert offre.expires_at is not None and offre.expires_at.month == 12

    def test_une_date_illisible_ne_fait_pas_tomber_loffre(self) -> None:
        offre = parse_offer(annonce(publication={"startDate": "jamais", "endDate": None}))

        assert offre.posted_at is None
        assert offre.title  # le reste de l'annonce est bien là


class TestCeQueLeConnecteurRefuseDinventer:
    """La source ne publie ni télétravail, ni expérience, ni niveau de langue.
    Combler ces trous ferait noter un candidat contre des exigences que
    l'employeur n'a jamais écrites."""

    def test_aucun_teletravail_nest_suppose(self) -> None:
        assert parse_offer(annonce()).remote is None

    def test_aucune_experience_nest_supposee(self) -> None:
        offre = parse_offer(annonce())

        assert offre.experience_min is None and offre.experience_max is None

    def test_aucune_langue_nest_emise_sans_niveau(self) -> None:
        """L'annonce EXIGE le français, mais sans niveau. Émettre « fr, B2 »
        inventerait l'exigence ; émettre « fr, A1 » rendrait la dimension
        « connue » et gonflerait la confiance sur du vide."""
        assert parse_offer(annonce()).languages == []

    def test_aucun_salaire_nest_suppose(self) -> None:
        offre = parse_offer(annonce())

        assert offre.salary_min is None and offre.salary_max is None


class TestLeLienRenvoieToujoursALoriginal:
    """Les droits d'usage du SECO permettent explicitement l'hyperlien. La
    personne doit pouvoir vérifier l'annonce chez celui qui l'a écrite."""

    def test_le_lien_externe_est_prioritaire(self) -> None:
        assert parse_offer(annonce()).url == "https://exemple-emploi.ch/annonce/1"

    def test_a_defaut_le_formulaire_de_candidature(self) -> None:
        offre = parse_offer(annonce(jobContent={"externalUrl": None}))

        assert offre.url == "https://exemple-emploi.ch/postuler/1"

    def test_en_dernier_recours_la_fiche_job_room(self) -> None:
        offre = parse_offer(
            annonce(jobContent={"externalUrl": None, "applyChannel": {"formUrl": None}})
        )

        assert offre.url.startswith("https://www.job-room.ch/job-search/")
        assert offre.external_ref in offre.url


class TestUneAnnonceMultilingue:
    def test_la_langue_demandee_est_choisie(self) -> None:
        offre = parse_offer(annonce(), langue="de")

        assert offre.title == "Projektleiter Versicherung"
        assert offre.language == "de"

    def test_a_defaut_la_premiere_version(self) -> None:
        """Une annonce publiée uniquement en allemand ne doit pas disparaître
        parce qu'on préférait le français."""
        offre = parse_offer(annonce(), langue="it")

        assert offre.title == "Chargé·e de projets assurance"
        assert offre.language == "fr"

    def test_une_annonce_sans_description_ne_casse_rien(self) -> None:
        offre = parse_offer(annonce(jobContent={"jobDescriptions": []}))

        assert offre.title == "" and offre.description == ""


def _client(pages: list[list[dict]]) -> tuple[httpx.Client, list[httpx.Request]]:
    """Client simulé rendant ``pages`` successives — aucun réseau."""
    recues: list[httpx.Request] = []

    def transport(requete: httpx.Request) -> httpx.Response:
        recues.append(requete)
        numero = int(requete.url.params.get("page", 0))
        lot = pages[numero] if numero < len(pages) else []
        return httpx.Response(200, json=lot)

    return httpx.Client(transport=httpx.MockTransport(transport)), recues


class TestLeCycleDeCollecte:
    def test_la_pagination_sarrete_sur_une_page_incomplete(self) -> None:
        client, recues = _client([[annonce()] * PAGE_SIZE, [annonce()] * 3])

        resultat = JobRoomConnector(["VD"], http_client=client, min_interval_seconds=0).fetch(None)

        assert len(resultat.jobs) == PAGE_SIZE + 3
        assert len(recues) == 2
        assert resultat.complete is True

    def test_le_curseur_avance_apres_un_cycle_reussi(self) -> None:
        client, _ = _client([[]])

        resultat = JobRoomConnector(["VD"], http_client=client, min_interval_seconds=0).fetch(None)

        assert resultat.cursor is not None

    def test_la_fenetre_est_large_au_premier_cycle_puis_courte(self) -> None:
        """L'API ne sait filtrer que sur « en ligne depuis N jours ». Le
        curseur ne filtre donc pas : il choisit la largeur de la fenêtre."""
        client, recues = _client([[]])
        connecteur = JobRoomConnector(["VD"], http_client=client, min_interval_seconds=0)

        connecteur.fetch(None)
        connecteur.fetch("2026-11-20T10:00:00+00:00")

        premier = json.loads(recues[0].content)["onlineSince"]
        second = json.loads(recues[1].content)["onlineSince"]
        assert premier > second

    def test_les_cantons_demandes_sont_transmis(self) -> None:
        client, recues = _client([[]])

        JobRoomConnector(["VD", "GE"], http_client=client, min_interval_seconds=0).fetch(None)

        assert json.loads(recues[0].content)["cantonCodes"] == ["VD", "GE"]

    def test_une_annonce_illisible_est_comptee_sans_arreter_le_cycle(self) -> None:
        client, _ = _client([[annonce(), {"jobAdvertisement": {"id": "x"}}]])

        resultat = JobRoomConnector(["VD"], http_client=client, min_interval_seconds=0).fetch(None)

        assert len(resultat.jobs) == 1
        assert resultat.parse_errors == 1


class TestLesCantonsSeNormalisent:
    @pytest.mark.parametrize(
        ("brut", "attendu"),
        [("VD,GE", ["VD", "GE"]), (" vd , ge ", ["VD", "GE"]), ("", []), ("VD,,GE", ["VD", "GE"])],
    )
    def test_la_liste_de_cantons(self, brut: str, attendu: list[str]) -> None:
        assert IngestionSettings(job_room_cantons=brut).job_room_canton_list == attendu

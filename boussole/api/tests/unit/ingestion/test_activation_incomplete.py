"""Une source activée sans ses identifiants doit refuser, pas se taire.

Le drapeau ``FEATURE_SOURCE_*`` répond à une question juridique : « a-t-on
le droit d'exploiter cette source ? ». Il ne dit rien des identifiants. Les
deux se posent dans le même fichier d'environnement, et l'un sans l'autre
donnait, avant ces gardes :

- **France Travail** : une demande de jeton OAuth avec un ``client_id``
  vide, un 400 renvoyé par le serveur de France Travail, et ce message de
  tiers au fond d'un journal de worker — rien n'y désignait la variable
  oubliée ;
- **Greenhouse et Lever** : un parcours de liste VIDE, zéro offre ingérée,
  et **aucune erreur**. L'ingestion se déclarait réussie. L'exploitant
  voyait un produit sans offres et accusait le moteur.

Le second cas est le même silence que celui du provider factice, à l'autre
bout de la chaîne : une configuration incomplète qui produit un résultat
vide présenté comme un succès. C'est la forme de panne la plus coûteuse de
ce projet, et ces tests la refusent à l'endroit exact où elle naissait.
"""

import pytest

from app.modules.ingestion import settings as module_settings
from app.workers import ingestion_tasks
from app.workers.ingestion_tasks import SourceMalConfiguree, _build_connector


@pytest.fixture(autouse=True)
def _vider_le_cache():
    """``get_ingestion_settings`` est mémoïsé — sans ça, le premier test
    figerait la configuration pour tous les suivants."""
    module_settings.get_ingestion_settings.cache_clear()
    yield
    module_settings.get_ingestion_settings.cache_clear()


def _configurer(monkeypatch: pytest.MonkeyPatch, **valeurs: str) -> None:
    for nom in (
        "INGESTION_FRANCE_TRAVAIL_CLIENT_ID",
        "INGESTION_FRANCE_TRAVAIL_CLIENT_SECRET",
        "INGESTION_GREENHOUSE_BOARDS",
        "INGESTION_LEVER_SITES",
        "INGESTION_JOB_ROOM_CANTONS",
        "INGESTION_JOB_ROOM_AUTORISATION",
    ):
        monkeypatch.delenv(nom, raising=False)
    for nom, valeur in valeurs.items():
        monkeypatch.setenv(nom, valeur)
    module_settings.get_ingestion_settings.cache_clear()
    monkeypatch.setattr(
        ingestion_tasks, "get_ingestion_settings", module_settings.IngestionSettings
    )


class TestFranceTravail:
    def test_sans_identifiants_la_construction_refuse(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _configurer(monkeypatch)

        with pytest.raises(SourceMalConfiguree) as echec:
            _build_connector("france-travail")

        # Le message doit NOMMER les variables : c'est tout ce que
        # l'exploitant aura pour comprendre.
        assert "INGESTION_FRANCE_TRAVAIL_CLIENT_ID" in str(echec.value)
        assert "INGESTION_FRANCE_TRAVAIL_CLIENT_SECRET" in str(echec.value)

    def test_un_identifiant_sur_deux_ne_suffit_pas(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Le cas le plus traître : une moitié posée donne l'impression que
        c'est fait."""
        _configurer(monkeypatch, INGESTION_FRANCE_TRAVAIL_CLIENT_ID="abc")

        with pytest.raises(SourceMalConfiguree):
            _build_connector("france-travail")

    def test_avec_les_deux_le_connecteur_se_construit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """La contrepartie : la garde ne doit pas bloquer une configuration
        complète — sans quoi elle ne protégerait rien, elle casserait tout."""
        _configurer(
            monkeypatch,
            INGESTION_FRANCE_TRAVAIL_CLIENT_ID="abc",
            INGESTION_FRANCE_TRAVAIL_CLIENT_SECRET="secret",
        )

        connecteur = _build_connector("france-travail")

        assert connecteur.slug == "france-travail"


class TestLesBoardsAts:
    """Le silence le plus dangereux : aucune erreur, zéro offre."""

    @pytest.mark.parametrize(
        ("slug", "variable"),
        [
            ("greenhouse", "INGESTION_GREENHOUSE_BOARDS"),
            ("lever", "INGESTION_LEVER_SITES"),
        ],
    )
    def test_sans_board_la_construction_refuse(
        self, monkeypatch: pytest.MonkeyPatch, slug: str, variable: str
    ) -> None:
        _configurer(monkeypatch)

        with pytest.raises(SourceMalConfiguree) as echec:
            _build_connector(slug)

        assert variable in str(echec.value)

    @pytest.mark.parametrize(
        ("slug", "variable", "valeur"),
        [
            ("greenhouse", "INGESTION_GREENHOUSE_BOARDS", "acme:ACME Corp"),
            ("lever", "INGESTION_LEVER_SITES", "globex:Globex"),
        ],
    )
    def test_avec_un_board_le_connecteur_se_construit(
        self, monkeypatch: pytest.MonkeyPatch, slug: str, variable: str, valeur: str
    ) -> None:
        _configurer(monkeypatch, **{variable: valeur})

        assert _build_connector(slug).slug == slug


class TestLeMessageDitQuoiFaire:
    """Une erreur qui ne dit pas quoi faire oblige à lire le code source."""

    def test_france_travail_indique_ou_sinscrire(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _configurer(monkeypatch)

        with pytest.raises(SourceMalConfiguree) as echec:
            _build_connector("france-travail")

        assert "francetravail.io" in str(echec.value)

    @pytest.mark.parametrize("slug", ["greenhouse", "lever"])
    def test_les_ats_rappellent_labsence_de_decouverte_automatique(
        self, monkeypatch: pytest.MonkeyPatch, slug: str
    ) -> None:
        """Sans cette phrase, on attend que des boards apparaissent seuls."""
        _configurer(monkeypatch)

        with pytest.raises(SourceMalConfiguree) as echec:
            _build_connector(slug)

        assert "découverte automatique" in str(echec.value)


class TestLaBourseOfficielleSuisseExigeUneAutorisation:
    """Le cas le plus important de ce fichier, parce qu'il ne protège pas
    d'une erreur de configuration mais d'une faute.

    Les droits d'usage du SECO sont explicites : « La reproduction de chacun
    de ces éléments requiert préalablement une autorisation écrite des
    détenteurs des droits d'auteur », et « postes vacants » y est nommé. Le
    drapeau ``FEATURE_SOURCE_JOB_ROOM`` dit « nous avons tranché la
    question » ; il ne dit pas « nous avons l'autorisation ». La référence de
    l'autorisation est donc une PRÉCONDITION TECHNIQUE : sans elle, le
    connecteur ne se construit pas, drapeau levé ou non.
    """

    def test_sans_reference_dautorisation_le_connecteur_refuse(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _configurer(monkeypatch, INGESTION_JOB_ROOM_CANTONS="VD,GE")

        with pytest.raises(SourceMalConfiguree) as echec:
            _build_connector("job-room")

        assert "INGESTION_JOB_ROOM_AUTORISATION" in str(echec.value)

    def test_le_message_dit_ce_quexige_le_seco(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Une erreur qui dit seulement « variable manquante » invite à la
        remplir avec n'importe quoi. Celle-ci dit POURQUOI."""
        _configurer(monkeypatch, INGESTION_JOB_ROOM_CANTONS="VD")

        with pytest.raises(SourceMalConfiguree) as echec:
            _build_connector("job-room")

        message = str(echec.value)
        assert "AUTORISATION ÉCRITE PRÉALABLE" in message
        assert "hyperliens" in message  # ce qui, lui, reste permis

    def test_une_autorisation_blanche_ne_compte_pas(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Des espaces dans la variable sont une case cochée, pas une preuve."""
        _configurer(
            monkeypatch,
            INGESTION_JOB_ROOM_CANTONS="VD",
            INGESTION_JOB_ROOM_AUTORISATION="   ",
        )

        with pytest.raises(SourceMalConfiguree):
            _build_connector("job-room")

    def test_sans_canton_le_connecteur_refuse_aussi(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _configurer(monkeypatch, INGESTION_JOB_ROOM_AUTORISATION="SECO-2026-001")

        with pytest.raises(SourceMalConfiguree) as echec:
            _build_connector("job-room")

        assert "INGESTION_JOB_ROOM_CANTONS" in str(echec.value)

    def test_avec_les_deux_le_connecteur_se_construit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """La contrepartie : la garde ne doit pas bloquer une activation
        complète et autorisée."""
        _configurer(
            monkeypatch,
            INGESTION_JOB_ROOM_CANTONS="VD,GE",
            INGESTION_JOB_ROOM_AUTORISATION="SECO, courriel du 2026-11-22",
        )

        connecteur = _build_connector("job-room")

        assert connecteur.slug == "job-room"

    def test_le_drapeau_est_a_false_par_defaut(self) -> None:
        from app.core.config import Settings

        assert Settings().feature_source_job_room is False


class TestLaBaseLegaleEstEcriteDansLeCode:
    """Une base légale qui vit dans la tête de celui qui a écrit le
    connecteur disparaît avec lui. Ces citations sont la seule trace que
    la prochaine personne lira."""

    @staticmethod
    def _source() -> str:
        from pathlib import Path

        import app.modules.ingestion.connectors.job_room as module

        return Path(module.__file__).read_text(encoding="utf-8")

    def test_le_module_cite_les_droits_dusage(self) -> None:
        source = self._source()

        assert "autorisation écrite" in source
        assert "hyperliens" in source

    def test_le_module_dit_ou_il_a_lu_ces_termes(self) -> None:
        """Une citation sans source ne se vérifie pas."""
        assert "arbeit.swiss/fr/informations-juridiques" in self._source()

    def test_le_module_signale_le_robots_txt(self) -> None:
        """« Do not crawl Job Adverts » : le chemin de l'API n'y figure pas,
        mais taire l'existence de cette ligne serait la contourner."""
        assert "robots.txt" in self._source()

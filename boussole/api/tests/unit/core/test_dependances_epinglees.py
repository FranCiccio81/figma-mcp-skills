"""Deux constructions de la même révision donnent la même image.

**Le défaut, trouvé en reconstruisant l'environnement à neuf.**
``pyproject.toml`` ne déclarait que des PLANCHERS — ``fastapi>=0.115``,
``anthropic>=0.77``, et ainsi de suite. Chaque ``pip install`` prenait donc le
dernier état de PyPI, et ``infra/Dockerfile.api`` fait exactement ce
``pip install`` au moment du build. Autrement dit, l'image de production
n'était pas déterminée par le contenu du dépôt.

Ce n'est pas une inquiétude de principe. Le conteneur de travail a été
recréé, ``make venv`` a réinstallé les dépendances, et ``anthropic`` est passé
de 0.x à 2.12 — version qui a remplacé ``httpx`` par ``httpx2`` et refuse
désormais le client HTTP que le provider lui passe ::

    TypeError: Invalid `http_client` argument; `httpx.Client` is from the
    `httpx` package, but this SDK uses `httpx2`.

24 tests du provider sont tombés d'un coup. Aucune ligne du dépôt n'avait
changé. Et surtout : le build de l'image aurait installé la MÊME version, sans
qu'aucun test ne tourne à ce moment-là — l'API aurait démarré, puis échoué au
premier appel au modèle.

**Ce que ces tests garantissent.** Que le fichier de contraintes existe, qu'il
couvre toutes les dépendances directes, qu'il est utilisé AUX DEUX ENDROITS
qui installent (le Makefile et l'image), et que les versions avec lesquelles
cette suite tourne sont précisément celles que l'image installera. Sans ce
dernier point, le fichier serait un document, pas une garantie.
"""

import re
import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import pytest

API = Path(__file__).resolve().parents[3]
RACINE = API.parent
PYPROJECT = API / "pyproject.toml"
CONTRAINTES = API / "constraints.txt"
DOCKERFILE = RACINE / "infra" / "Dockerfile.api"
MAKEFILE = RACINE / "Makefile"


def _normaliser(nom: str) -> str:
    """Nom de paquet normalisé (PEP 503)."""
    return re.sub(r"[-_.]+", "-", nom).lower()


def _nom_et_specificateur(exigence: str) -> tuple[str, str]:
    """``("uvicorn", ">=0.30")`` à partir de ``"uvicorn[standard]>=0.30"``."""
    sans_extra = re.sub(r"\[[^\]]*\]", "", exigence.strip())
    coupe = re.split(r"(?=[<>=!~])", sans_extra, maxsplit=1)
    nom = coupe[0].strip()
    return _normaliser(nom), (coupe[1].strip() if len(coupe) > 1 else "")


def _exigences_directes() -> dict[str, str]:
    donnees = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    brutes = list(donnees["project"]["dependencies"])
    for extra in donnees["project"].get("optional-dependencies", {}).values():
        brutes.extend(extra)
    return dict(_nom_et_specificateur(exigence) for exigence in brutes)


def _versions_epinglees() -> dict[str, str]:
    epingles = {}
    for ligne in CONTRAINTES.read_text(encoding="utf-8").splitlines():
        ligne = ligne.strip()
        if not ligne or ligne.startswith("#") or "==" not in ligne:
            continue
        nom, _, valeur = ligne.partition("==")
        epingles[_normaliser(nom)] = valeur.strip()
    return epingles


class TestLeFichierDeContraintesExisteEtEstComplet:
    def test_il_existe(self) -> None:
        assert CONTRAINTES.is_file(), (
            "api/constraints.txt absent : l'image s'installerait depuis le "
            "dernier état de PyPI. Le régénérer avec `make geler-dependances`."
        )

    def test_toute_dependance_directe_y_est_epinglee(self) -> None:
        manquantes = sorted(set(_exigences_directes()) - set(_versions_epinglees()))
        assert not manquantes, (
            f"dépendances déclarées mais non épinglées : {manquantes}. "
            "Lancer `make geler-dependances` après une suite verte."
        )

    def test_toutes_les_lignes_sont_des_epinglages_exacts(self) -> None:
        """``>=`` dans un fichier de contraintes ne contraint rien."""
        for ligne in CONTRAINTES.read_text(encoding="utf-8").splitlines():
            ligne = ligne.strip()
            if not ligne or ligne.startswith("#"):
                continue
            assert "==" in ligne, f"contrainte non exacte : {ligne!r}"


class TestLesDeuxCheminsDinstallationUtilisentLeMemeFichier:
    """Un fichier de contraintes utilisé d'un seul côté laisse l'autre
    dériver — et c'est le côté image qui compte en production."""

    def test_limage_installe_sous_contraintes(self) -> None:
        contenu = DOCKERFILE.read_text(encoding="utf-8")
        installations = [
            ligne
            for ligne in contenu.splitlines()
            if re.match(r"\s*RUN\s+pip\s+install", ligne)
        ]
        assert installations, "aucun `RUN pip install` trouvé dans l'image"
        for ligne in installations:
            assert "-c constraints.txt" in ligne, (
                f"installation non contrainte dans l'image : {ligne.strip()!r}"
            )

    def test_limage_copie_bien_le_fichier(self) -> None:
        """``-c constraints.txt`` sans le fichier dans le contexte fait
        échouer le build — ce qui est préférable à une dérive silencieuse,
        mais autant ne pas livrer un Dockerfile qui ne construit pas."""
        contenu = DOCKERFILE.read_text(encoding="utf-8")
        copies = [ligne for ligne in contenu.splitlines() if ligne.startswith("COPY")]
        assert any("constraints.txt" in copie for copie in copies), (
            "constraints.txt n'est jamais copié dans l'image"
        )

    def test_le_makefile_installe_sous_contraintes(self) -> None:
        contenu = MAKEFILE.read_text(encoding="utf-8")
        installations = [
            ligne
            for ligne in contenu.splitlines()
            if "pip install" in ligne and "--upgrade pip" not in ligne
        ]
        assert installations, "aucune installation trouvée dans le Makefile"
        for ligne in installations:
            assert "-c constraints.txt" in ligne, (
                f"installation non contrainte : {ligne.strip()!r}"
            )

    def test_la_cible_de_regeneration_existe(self) -> None:
        """Sans commande pour le régénérer, le fichier se périme ou se
        modifie à la main — et un épinglage faux est pire qu'absent."""
        contenu = MAKEFILE.read_text(encoding="utf-8")
        assert re.search(r"^geler-dependances:", contenu, re.MULTILINE)
        assert "geler-dependances" in re.search(r"^\.PHONY:.*$", contenu, re.MULTILINE).group(0)


class TestLaSuiteTourneSurLesVersionsQueLimageInstallera:
    """LE test qui donne sa valeur au fichier. Sans lui, les contraintes
    pourraient décrire un ensemble que personne n'a jamais essayé."""

    @pytest.mark.parametrize("paquet", sorted(_exigences_directes()))
    def test_la_version_installee_est_la_version_epinglee(self, paquet: str) -> None:
        epingles = _versions_epinglees()
        try:
            installee = version(paquet)
        except PackageNotFoundError:  # pragma: no cover - environnement partiel
            pytest.skip(f"{paquet} absent de cet environnement")
        assert installee == epingles[paquet], (
            f"{paquet} : la suite tourne en {installee}, l'image installera "
            f"{epingles[paquet]}. Les tests ne mesurent pas ce qui sera livré."
        )


class TestLaLeconDuSdkEstInscriteDansLesBornes:
    """Un plafond pour une incompatibilité CONNUE n'est pas une précaution,
    c'est une contrainte de code. Sans lui, `make geler-dependances` relancé
    un jour sans lire la suite ré-installerait la version cassée."""

    def test_le_sdk_anthropic_a_un_plafond(self) -> None:
        specificateur = _exigences_directes()["anthropic"]
        assert "<" in specificateur, (
            "anthropic sans plafond : la 1.0 est passée de `httpx` à `httpx2` "
            "et refuse le client HTTP que le provider lui passe"
        )

    def test_la_version_epinglee_respecte_ce_plafond(self) -> None:
        majeure = int(_versions_epinglees()["anthropic"].split(".")[0])
        assert majeure < 1, "le SDK épinglé utilise httpx2, incompatible avec le provider"

    def test_cest_le_harnais_de_test_qui_impose_le_plafond(self) -> None:
        """La raison du plafond, vérifiée dans le code et non en commentaire.

        Et ce n'est pas celle qu'on croit : le PROVIDER construit son client
        sans toucher au transport, et tournerait avec un SDK 2.x. C'est le
        harnais qui injecte un transport ``httpx`` simulé pour ne jamais
        atteindre le réseau. Le jour où il sera porté sur ``httpx2``, le
        plafond pourra tomber — et ce test, écrit sur la mauvaise prémisse,
        est ce qui l'a mis au jour.
        """
        harnais = (API / "tests" / "unit" / "ai" / "conftest.py").read_text(
            encoding="utf-8"
        )
        assert "http_client=httpx.Client" in harnais

        provider = (API / "app" / "ai" / "providers" / "anthropic.py").read_text(
            encoding="utf-8"
        )
        assert "http_client" not in provider, (
            "le provider passe désormais un client : relire le plafond du SDK"
        )

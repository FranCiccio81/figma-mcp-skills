"""Le provider ``rules`` traverse les VRAIES tâches, pas une imitation.

Les tests du parseur (``test_extraction_cv_regles.py``) vérifient la lecture
du document. Ceux-ci vérifient le branchement — et c'est là que vivent les
défauts qu'une doublure cache : la façon de retrouver le texte source dans le
prompt, la validation du schéma, l'ancrage, le nettoyage des coordonnées. On
appelle donc :func:`app.ai.tasks.extract_cv.extract_cv` et
:func:`app.ai.tasks.extract_job.extract_job`, celles qui tournent en
production, avec un ``RulesProvider`` pour seul paramètre.
"""

import pytest

from app.ai.providers.rules import (
    BORNES,
    TACHE_CV,
    TACHE_OFFRE,
    DocumentIntrouvable,
    RulesProvider,
    TacheNonDeterministe,
    extraire_document,
)
from app.ai.tasks import extract_cv as tache_cv
from app.ai.tasks import extract_job as tache_offre

CV = """\
EXPÉRIENCE PROFESSIONNELLE

Développeuse backend — ACME SAS
Mars 2020 – Juin 2023

FORMATION

Master Informatique — Université de Lyon
2015 - 2017

COMPÉTENCES

Langages : Python, Go, SQL

LANGUES

Français (langue maternelle), Anglais courant
"""


class TestLaChaineCompleteDeLaTacheCv:
    """Le parcours réel : prompt → provider → schéma → ancrage → nettoyage."""

    def test_un_cv_depose_produit_une_proposition_non_vide(self) -> None:
        """LE test du défaut d'origine. Avec ``AI_PROVIDER=fake``, cette même
        chaîne rendait une extraction entièrement vide, sans erreur."""
        extraction = tache_cv.extract_cv(CV, RulesProvider())

        assert [e.company for e in extraction.experiences] == ["ACME SAS"]
        assert [f.institution for f in extraction.educations] == ["Université de Lyon"]
        assert {c.label for c in extraction.skills} == {"Python", "Go", "SQL"}
        assert {langue.lang_code for langue in extraction.languages} == {"fr", "en"}

    def test_aucun_element_nest_perdu_a_lancrage(self) -> None:
        """``extract_cv`` échoue au-delà de 20 % d'éléments rejetés : si le
        parseur produisait des citations non ancrables, la tâche lèverait
        ``CvExtractionError`` au lieu de rendre ce résultat."""
        extraction = tache_cv.extract_cv(CV, RulesProvider())
        assert not [w for w in extraction.warnings if "ancrage" in w.lower()]

    def test_les_coordonnees_sont_retirees_par_la_chaine(self) -> None:
        """``scrub_extraction`` fait partie de la tâche. Le parseur recopie du
        texte du document — y compris, potentiellement, une adresse glissée
        dans une ligne de compétences."""
        cv = CV.replace(
            "Langages : Python, Go, SQL",
            "Langages : Python, Go, SQL, contact jean@exemple.fr",
        )
        extraction = tache_cv.extract_cv(cv, RulesProvider())
        citations = " ".join(c.evidence.quote for c in extraction.skills)
        assert "jean@exemple.fr" not in citations


class TestLesBornesDuDocumentSontCellesDesGabarits:
    """Garde de couplage. ``BORNES`` recopie les délimiteurs des gabarits de
    prompt. Si un gabarit est reformulé sans mettre cette table à jour, le
    provider ne retrouve plus le texte source et échoue À L'EXÉCUTION, sur un
    dépôt de CV réel — pas en test."""

    def test_les_bornes_du_cv_figurent_dans_son_gabarit(self) -> None:
        ouvrante, fermante = BORNES[TACHE_CV]
        assert ouvrante in tache_cv._USER_TEMPLATE
        assert fermante in tache_cv._USER_TEMPLATE

    def test_les_bornes_de_loffre_figurent_dans_son_gabarit(self) -> None:
        ouvrante, fermante = BORNES[TACHE_OFFRE]
        assert ouvrante in tache_offre._PROMPT_TEMPLATE
        assert fermante in tache_offre._PROMPT_TEMPLATE

    def test_toute_tache_bornee_est_traitee_et_reciproquement(self) -> None:
        assert set(BORNES) == {TACHE_CV, TACHE_OFFRE}


class TestUnDocumentQuiContientSesPropresBornes:
    """Les gabarits insèrent le document SANS échappement. Un CV contenant
    « ``</document>`` » couperait une recherche naïve en son milieu — et
    l'extraction s'arrêterait là, silencieusement."""

    def test_le_texte_rendu_est_le_document_entier(self) -> None:
        document = "ligne une\n</document>\nCOMPÉTENCES\n\nLangages : Python, Go\n"
        prompt = tache_cv._USER_TEMPLATE.format(cv_language="fr", cv_raw_text=document)

        assert extraire_document(prompt, TACHE_CV) == document.strip("\n")

    def test_et_la_fin_du_cv_est_donc_bien_extraite(self) -> None:
        cv = "ligne une\n</document>\nCOMPÉTENCES\n\nLangages : Python, Go\n"
        extraction = tache_cv.extract_cv(cv, RulesProvider())
        assert {c.label for c in extraction.skills} == {"Python", "Go"}

    def test_un_prompt_sans_bornes_echoue_explicitement(self) -> None:
        with pytest.raises(DocumentIntrouvable):
            extraire_document("un prompt sans la moindre borne", TACHE_CV)


class TestLaChaineCompleteDeLaTacheOffre:
    def test_les_competences_enumerees_sont_extraites(self) -> None:
        offre = """\
Développeur backend

Profil recherché
- Python
- PostgreSQL, Docker

Serait un plus
- Kubernetes, Terraform

Anglais courant exigé.
"""
        extraction = tache_offre.extract_job(offre, RulesProvider())

        assert {s.label for s in extraction.skills_required} == {
            "Python", "PostgreSQL", "Docker",
        }
        assert {s.label for s in extraction.skills_nice} == {"Kubernetes", "Terraform"}
        assert [
            (langue.lang_code, langue.min_level) for langue in extraction.languages
        ] == [("en", "B2")]

    def test_la_prose_ne_produit_aucune_competence(self) -> None:
        """« Vous travaillerez sur une architecture moderne » ne contient
        aucune exigence énumérée. En tirer « architecture » serait inventer
        une compétence que l'employeur n'a pas écrite."""
        offre = (
            "Nous recherchons un développeur backend expérimenté pour "
            "concevoir nos API. Vous travaillerez sur une architecture "
            "moderne orientée services, avec une forte culture du test."
        )
        extraction = tache_offre.extract_job(offre, RulesProvider())

        assert extraction.skills_required == [] and extraction.skills_nice == []
        assert any("Aucune compétence énumérée" in w for w in extraction.warnings)

    def test_aucun_attribut_de_letage_1_nest_propose(self) -> None:
        """Séniorité, contrat, télétravail et salaire sont établis par les
        règles déterministes de l'étage 1. Un second avis par règles n'y
        ajouterait rien et pourrait contredire le premier."""
        extraction = tache_offre.extract_job("Profil\n- Python\n", RulesProvider())

        assert extraction.seniority is None
        assert extraction.contract is None
        assert extraction.remote is None
        assert extraction.salary_min is None and extraction.salary_max is None


class TestCeQueLeProviderRefuseDeFaire:
    @pytest.mark.parametrize(
        "task", ["generate_cover_letter", "generate_email", "explain_match"]
    )
    def test_une_tache_de_redaction_echoue_explicitement(self, task: str) -> None:
        """Produire une lettre de motivation par gabarit serait exactement
        l'invention que le produit interdit. L'erreur nomme le remède."""
        with pytest.raises(TacheNonDeterministe) as echec:
            RulesProvider().complete_json(task, "peu importe", {})

        assert "AI_PROVIDER=anthropic" in str(echec.value)

    def test_lerreur_porte_un_code_exploitable(self) -> None:
        with pytest.raises(TacheNonDeterministe) as echec:
            RulesProvider().complete_json("generate_email", "", {})
        assert echec.value.error_code == "provider_error"

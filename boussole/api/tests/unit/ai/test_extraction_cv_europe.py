"""L'extracteur lit un CV européen, pas seulement un CV français.

**Ce qui a révélé le trou.** Un vrai CV italien, déposé pour éprouver la
pertinence du matching. Document parfaitement structuré — sections, dates,
puces, langues — et l'extraction a rendu **zéro élément**, avec pour seul
résultat deux avertissements. Elle n'a rien inventé, ce qui est le
comportement voulu ; elle n'a rien lu non plus, ce qui ne l'est pas, pour un
produit dont la contrainte première est « marché européen d'abord ».

Quatre causes, toutes vérifiées sur le document réel :

1. les titres de section (« ESPERIENZA PROFESSIONALE », « FORMAZIONE »,
   « LINGUE ») n'étaient pas dans la table — seuls le français et l'anglais
   y figuraient ;
2. les mois italiens non plus : « Gennaio 2016 » perdait son mois, et
   « Maggio 2018 – Presente » ne donnait aucune période du tout, faute de
   reconnaître « Presente » comme un poste en cours ;
3. les puces de ce PDF étaient le caractère ``\\x7f`` — le résidu d'une puce
   Wingdings convertie en texte. Lues comme des lignes ordinaires, elles
   faisaient disparaître la description de chaque poste ;
4. la mise en page « intitulé au-dessus, employeur avec les dates », la plus
   courante en Europe, donnait l'employeur pour intitulé et le LIEU pour
   employeur.

Le CV de ce fichier est SYNTHÉTIQUE : même mise en page, personne inventée.
Un document réel n'a pas sa place dans un dépôt de code.
"""

import pytest

from app.ai.extraction.cv_rules import parse_cv
from app.ai.tasks.extract_cv import CvExtraction, anchor_check

#: Mise en page relevée sur un CV italien réel : intitulé seul, puis
#: « Employeur — Ville, Pays | Mois Année – Mois Année », puis des puces
#: ``\x7f``. La ligne de compétences techniques est coupée en plein milieu,
#: comme le fait tout extracteur de PDF sur une ligne trop longue.
CV_IT = """\
ROSSI GIULIA
Professionista Banking & Insurance | Project Management

PROFILO PROFESSIONALE
Professionista del settore bancario con esperienza in project management.

COMPETENZE CHIAVE
\x7f Project Management e coordinamento progetti
\x7f Gestione prodotti bancassicurativi
\x7f Collaborazione interfunzionale

ESPERIENZA PROFESSIONALE
Project Manager - Assicurazioni bancarie
Banca Esempio - Milano, Italia | Maggio 2018 - Presente
\x7f Gestione di progetti relativi a prodotti assicurativi non vita.
\x7f Coordinamento di attivita interfunzionali e supporto ai colleghi.
Specialista Help Desk bancario
Banca Esempio - Milano, Italia | Aprile 2010 - Dicembre 2015
\x7f Supporto help desk ai colleghi delle filiali.

FORMAZIONE
Diploma di Liceo Scientifico
Liceo Esempio - Bari, Italia | Settembre 2005 - Giugno 2008

COMPETENZE TECNICHE
MS Office: Excel (Avanzato), Word, PowerPoint | Project & Collaboration: Jira, Strumenti
aziendali: sistemi di ticketing, CRM

LINGUE
Italiano: Madrelingua
Inglese: B1 - Intermedio
Francese: A1 - Comprensione di base

PUNTI DI FORZA PROFESSIONALI
\x7f Orientamento al cliente
\x7f Problem solving
"""


@pytest.fixture
def extraction() -> CvExtraction:
    return CvExtraction.model_validate(parse_cv(CV_IT))


class TestUnCvItalienEstLu:
    """Avant les tables européennes, chacune de ces assertions valait zéro."""

    def test_les_experiences_sont_extraites(self, extraction: CvExtraction) -> None:
        assert len(extraction.experiences) == 2

    def test_lintitule_vient_de_la_ligne_du_dessus(
        self, extraction: CvExtraction
    ) -> None:
        """LE correctif de mise en page. Avant, l'intitulé valait « Banca
        Esempio » — l'employeur — et l'employeur valait « Milano, Italia »."""
        premiere = extraction.experiences[0]

        assert premiere.title == "Project Manager - Assicurazioni bancarie"
        assert premiere.company == "Banca Esempio"

    def test_le_lieu_nest_jamais_pris_pour_lemployeur(
        self, extraction: CvExtraction
    ) -> None:
        for experience in extraction.experiences:
            assert "Milano" not in experience.company
            assert "Italia" not in experience.company

    def test_les_mois_italiens_sont_compris(self, extraction: CvExtraction) -> None:
        premiere, seconde = extraction.experiences
        assert premiere.start_date == "2018-05"  # Maggio
        assert seconde.start_date == "2010-04"  # Aprile
        assert seconde.end_date == "2015-12"  # Dicembre

    def test_presente_signifie_poste_en_cours(self, extraction: CvExtraction) -> None:
        """Sans cela, la période entière était perdue : pas de date de début
        non plus, donc pas d'expérience du tout."""
        assert extraction.experiences[0].end_date is None

    def test_la_formation_distingue_diplome_et_etablissement(
        self, extraction: CvExtraction
    ) -> None:
        formation = extraction.educations[0]

        assert formation.degree == "Diploma di Liceo Scientifico"
        assert formation.institution == "Liceo Esempio"
        assert (formation.start_year, formation.end_year) == (2005, 2008)

    def test_les_langues_et_leurs_niveaux(self, extraction: CvExtraction) -> None:
        niveaux = {langue.lang_code: langue.level for langue in extraction.languages}

        assert niveaux == {"it": "C2", "en": "B1", "fr": "A1"}


class TestLesPucesDunPdfReel:
    """``\\x7f`` n'est pas une puce typographique : c'est ce que laisse la
    conversion d'une puce Wingdings. Non reconnue, elle emportait avec elle
    toute la description des postes."""

    def test_les_puces_deviennent_la_description(
        self, extraction: CvExtraction
    ) -> None:
        description = extraction.experiences[0].description

        assert description is not None
        assert "prodotti assicurativi non vita" in description

    def test_une_puce_nest_jamais_prise_pour_un_intitule(
        self, extraction: CvExtraction
    ) -> None:
        for experience in extraction.experiences:
            assert not experience.title.startswith("Gestione di progetti")
            assert not experience.title.startswith("Supporto help desk")


class TestLesSectionsInconnuesFermentLaPrecedente:
    def test_les_points_forts_ne_deviennent_pas_des_langues(
        self, extraction: CvExtraction
    ) -> None:
        """« PUNTI DI FORZA PROFESSIONALI » suit « LINGUE ». Sans fermeture de
        section, ses lignes étaient lues comme des langues — et une langue
        inventée est pire qu'une langue manquante."""
        assert {langue.lang_code for langue in extraction.languages} == {"it", "en", "fr"}

    def test_mais_leur_contenu_est_bien_retenu_en_competences(
        self, extraction: CvExtraction
    ) -> None:
        libelles = {competence.label for competence in extraction.skills}

        assert "Problem solving" in libelles
        assert "Orientamento al cliente" in libelles

    def test_le_profil_en_prose_ne_pollue_rien(self, extraction: CvExtraction) -> None:
        """« PROFILO PROFESSIONALE » précède « COMPETENZE CHIAVE » : sa phrase
        ne doit pas se retrouver en compétence."""
        for competence in extraction.skills:
            assert "Professionista del settore" not in competence.label


class TestUneLigneCoupeeParLePdf:
    """Un extracteur de PDF rend la mise en page, pas la structure : une
    ligne trop longue est coupée là où elle dépasse la colonne."""

    def test_le_fragment_de_fin_de_ligne_nest_pas_une_competence(
        self, extraction: CvExtraction
    ) -> None:
        # « … | Strumenti » / « aziendali: sistemi di ticketing, CRM »
        assert "Strumenti" not in {c.label for c in extraction.skills}

    def test_et_la_suite_retrouve_son_etiquette(
        self, extraction: CvExtraction
    ) -> None:
        libelles = {competence.label for competence in extraction.skills}

        assert "sistemi di ticketing" in libelles
        assert "CRM" in libelles

    def test_les_etiquettes_de_segment_sont_retirees(
        self, extraction: CvExtraction
    ) -> None:
        """« Project & Collaboration: Jira » est une étiquette suivie d'un
        outil, pas un outil nommé « Project & Collaboration: Jira »."""
        libelles = {competence.label for competence in extraction.skills}

        assert "Jira" in libelles
        assert not any(":" in libelle for libelle in libelles)


class TestLesGarantiesTiennentDansUneAutreLangue:
    """Les propriétés vérifiées sur le CV français doivent valoir ici aussi —
    sans quoi le support européen serait un support au rabais."""

    def test_tout_passe_lancrage_reel(self, extraction: CvExtraction) -> None:
        _, rejetes = anchor_check(extraction, CV_IT)

        assert rejetes == 0

    def test_chaque_libelle_figure_dans_le_document(
        self, extraction: CvExtraction
    ) -> None:
        from app.ai.extraction.cv_rules import _normaliser

        source = _normaliser(CV_IT).casefold()
        libelles = (
            [e.title for e in extraction.experiences]
            + [e.company for e in extraction.experiences]
            + [f.degree for f in extraction.educations]
            + [c.label for c in extraction.skills]
        )
        for libelle in libelles:
            assert _normaliser(libelle).casefold() in source, libelle

    def test_aucun_titre_ni_resume_nest_fabrique(
        self, extraction: CvExtraction
    ) -> None:
        assert extraction.headline is None and extraction.summary is None


class TestLesAutresLanguesDuMarcheVise:
    """Le produit vise l'Europe. Un CV espagnol ou allemand doit être lu, et
    ces quelques cas gardent les tables de dégénérer en table française."""

    @pytest.mark.parametrize(
        ("document", "entreprise", "debut"),
        [
            (
                "EXPERIENCIA PROFESIONAL\nGestor de proyectos\n"
                "Empresa Ejemplo - Madrid | Enero 2020 - Actualidad\n",
                "Empresa Ejemplo",
                "2020-01",
            ),
            (
                "BERUFSERFAHRUNG\nProjektleiter\n"
                "Beispiel GmbH - Berlin | Januar 2019 - heute\n",
                "Beispiel GmbH",
                "2019-01",
            ),
        ],
    )
    def test_un_poste_en_cours_dans_une_autre_langue(
        self, document: str, entreprise: str, debut: str
    ) -> None:
        extraction = CvExtraction.model_validate(parse_cv(document))

        assert len(extraction.experiences) == 1
        assert extraction.experiences[0].company == entreprise
        assert extraction.experiences[0].start_date == debut
        assert extraction.experiences[0].end_date is None

    @pytest.mark.parametrize(
        ("document", "attendu"),
        [
            ("IDIOMAS\nIngles: C1\nAleman: Lengua materna\n", {"en": "C1", "de": "C2"}),
            ("SPRACHEN\nEnglisch: B2\nFranzosisch: Grundkenntnisse\n",
             {"en": "B2", "fr": "A1"}),
            ("LINGUE\nTedesco: Madrelingua\nSpagnolo: Avanzato\n",
             {"de": "C2", "es": "B2"}),
        ],
    )
    def test_les_langues_se_lisent_dans_plusieurs_langues(
        self, document: str, attendu: dict[str, str]
    ) -> None:
        extraction = CvExtraction.model_validate(parse_cv(document))

        assert {
            langue.lang_code: langue.level for langue in extraction.languages
        } == attendu

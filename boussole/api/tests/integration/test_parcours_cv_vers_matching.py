"""Le parcours du produit, de bout en bout, sur PostgreSQL réel.

C'est le test qui manquait. Les 92 autres tests d'intégration vérifient
chacun une pièce — contraintes SQL, recherche plein texte, purge RGPD,
migrations sous contention — et tous étaient au vert pendant que le parcours
CENTRAL du produit ne fonctionnait pas : ``AI_PROVIDER=fake`` étant le
défaut, déposer un CV rendait une extraction vide, donc un profil vide, donc
un matching sans rien à comparer. Aucune pièce n'était cassée ; c'est
l'enchaînement qui ne menait nulle part.

Ce fichier parcourt donc ce que fait une personne réelle, dans l'ordre, par
l'API et rien d'autre :

1. inscription ;
2. dépôt d'un vrai fichier DOCX ;
3. extraction par le worker (la MÊME coroutine que Celery exécute) ;
4. relecture de la proposition ;
5. application au profil ;
6. validation du profil ;
7. ``GET /matches`` — et l'offre pertinente doit passer devant l'autre.

Le point 7 est l'assertion qui compte : un score plus élevé sur l'offre
proche que sur l'offre lointaine prouve que les compétences extraites du CV
sont bien arrivées jusqu'au moteur. Mesuré, sur le CV de ce fichier ::

    Développeur backend Python   97/100
    Infirmier service de nuit    48/100   (écart +49)

**Contre-épreuve, et ce qu'elle apprend.** En remettant le provider factice
dans la chaîne, 9 des 10 tests de ce fichier tombent. Le dixième —
« le document passe à ``parsed`` » — reste VERT : le document est bien
analysé, sans erreur, avec une proposition vide. C'est exactement la forme du
défaut d'origine, et c'est pourquoi aucun test d'état ne pouvait le voir. Un
parcours ne se vérifie qu'en le parcourant.
"""

import io
import uuid

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.providers.rules import RulesProvider
from app.modules.jobs.models import JobPosting, JobSkill
from app.workers.cv_tasks import _parse_cv_cycle
from tests.integration.factories import make_job_source, make_posting, make_source

pytestmark = pytest.mark.integration

CV_TEXTE = [
    "Camille Martin",
    "",
    "EXPÉRIENCE PROFESSIONNELLE",
    "",
    "Développeuse backend senior — ACME SAS",
    "Mars 2020 – Juin 2023",
    "- Conception et exploitation d'une API de facturation",
    "- Migration PostgreSQL sans interruption de service",
    "",
    "Ingénieure logicielle | Globex",
    "Depuis 2023",
    "",
    "FORMATION",
    "",
    "Master Informatique — Université de Lyon",
    "2015 - 2017",
    "",
    "COMPÉTENCES",
    "",
    "Langages : Python, SQL, Go",
    "Outils : PostgreSQL, Docker, FastAPI",
    "",
    "LANGUES",
    "",
    "Français (langue maternelle), Anglais courant",
]


def _csrf(client: httpx.AsyncClient) -> dict[str, str]:
    """En-tête CSRF en double-soumission — le cookie est lisible, l'en-tête
    doit le recopier. Toute écriture par l'API en passe par là."""
    return {"X-CSRF-Token": client.cookies["boussole_csrf"]}


def _docx() -> bytes:
    """Un vrai DOCX, pas un octet-stream nommé ``.docx``.

    Le produit extrait le texte avec ``python-docx`` : un faux fichier
    passerait les contrôles d'extension côté client et échouerait à
    l'extraction, ce qui ne prouverait rien du parcours.
    """
    from docx import Document

    document = Document()
    for ligne in CV_TEXTE:
        document.add_paragraph(ligne)
    tampon = io.BytesIO()
    document.save(tampon)
    return tampon.getvalue()


async def _deposer_et_extraire(
    client: httpx.AsyncClient, storage: object
) -> tuple[str, dict]:
    """Dépose le CV puis exécute l'extraction, et rend le document relu."""
    reponse = await client.post(
        "/api/v1/cv-documents",
        headers=_csrf(client),
        files={
            "file": (
                "cv-camille.docx",
                _docx(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert reponse.status_code == 202, reponse.text
    document_id = reponse.json()["id"]

    # La MÊME coroutine que la tâche Celery exécute — pas une réimplémentation.
    rapport = await _parse_cv_cycle(
        document_id, storage=storage, provider=RulesProvider()
    )
    assert rapport.get("status") != "missing", rapport

    relu = await client.get(f"/api/v1/cv-documents/{document_id}")
    assert relu.status_code == 200, relu.text
    return document_id, relu.json()


class TestLeDepotDunCvProduitUneProposition:
    async def test_le_document_passe_a_parsed(
        self, api_client: httpx.AsyncClient, authenticated_user: uuid.UUID, object_storage
    ) -> None:
        _, document = await _deposer_et_extraire(api_client, object_storage)

        assert document["status"] == "parsed", document.get("error_code")

    async def test_la_proposition_nest_pas_vide(
        self, api_client: httpx.AsyncClient, authenticated_user: uuid.UUID, object_storage
    ) -> None:
        """LE test du défaut d'origine : avec le provider factice, cette même
        requête rendait une proposition entièrement vide, et un 200."""
        _, document = await _deposer_et_extraire(api_client, object_storage)
        proposition = document["proposal"]

        assert len(proposition["experiences"]) >= 2
        assert len(proposition["educations"]) >= 1
        assert len(proposition["skills"]) >= 5
        assert len(proposition["languages"]) == 2

    async def test_chaque_element_porte_sa_citation_et_sa_confiance(
        self, api_client: httpx.AsyncClient, authenticated_user: uuid.UUID, object_storage
    ) -> None:
        """La transparence promise par le produit : rien n'est présenté sans
        sa source dans le document."""
        _, document = await _deposer_et_extraire(api_client, object_storage)
        proposition = document["proposal"]

        elements = (
            proposition["experiences"]
            + proposition["educations"]
            + proposition["skills"]
        )
        assert elements
        for element in elements:
            assert element["evidence_quote"], element
            assert element["provenance"]["source"] == "cv_extraction", element
            assert 0 < element["provenance"]["confidence"] <= 1, element


class TestLApplicationPeupleLeProfil:
    async def test_les_experiences_et_competences_arrivent_dans_le_profil(
        self, api_client: httpx.AsyncClient, authenticated_user: uuid.UUID, object_storage
    ) -> None:
        document_id, document = await _deposer_et_extraire(api_client, object_storage)
        proposition = document["proposal"]
        identifiants = [
            element["item_id"]
            for groupe in ("experiences", "educations", "skills", "languages")
            for element in proposition[groupe]
        ]

        applique = await api_client.post(
            f"/api/v1/cv-documents/{document_id}/apply",
            headers=_csrf(api_client),
            json={
                "item_ids": identifiants,
                "include_headline": False,
                "include_summary": False,
            },
        )
        assert applique.status_code == 200, applique.text

        profil = (await api_client.get("/api/v1/profile")).json()
        assert {e["company"] for e in profil["experiences"]} == {"ACME SAS", "Globex"}
        assert "Python" in {c["label"] for c in profil["skills"]}
        assert {langue["lang_code"] for langue in profil["languages"]} == {"fr", "en"}

    async def test_la_provenance_cv_est_conservee(
        self, api_client: httpx.AsyncClient, authenticated_user: uuid.UUID, object_storage
    ) -> None:
        """« Conserver la provenance des informations extraites » : la personne
        doit pouvoir distinguer ce qu'elle a saisi de ce qui vient du CV."""
        document_id, document = await _deposer_et_extraire(api_client, object_storage)
        identifiants = [e["item_id"] for e in document["proposal"]["experiences"]]

        await api_client.post(
            f"/api/v1/cv-documents/{document_id}/apply",
            headers=_csrf(api_client),
            json={"item_ids": identifiants},
        )

        profil = (await api_client.get("/api/v1/profile")).json()
        assert profil["experiences"]
        for experience in profil["experiences"]:
            assert experience["provenance"]["source"] == "cv_extraction", experience


class TestLeMatchingDistingueLesOffresPertinentes:
    """Le bout de la chaîne, et la raison d'être du produit : un CV déposé
    doit faire remonter les offres proches avant les autres."""

    @staticmethod
    async def _deux_offres(session: AsyncSession) -> tuple[JobPosting, JobPosting]:
        proche = await make_posting(
            session,
            title="Développeur backend Python",
            company_name="Fictis Technologies",
            description_text="API FastAPI et PostgreSQL, culture du test.",
            commit=False,
        )
        lointaine = await make_posting(
            session,
            title="Infirmier en service de nuit",
            company_name="Clinique du Parc",
            description_text="Soins, surveillance, dossiers patients.",
            commit=False,
        )
        await session.flush()
        # Une source et un lien d'origine par offre : le schéma de lecture
        # exige au moins une source (« les offres conservent leur source et
        # leur lien d'origine »), et une offre sans source est donc invalide
        # à la lecture — pas seulement incomplète.
        source = await make_source(session, slug="france-travail", commit=False)
        await session.flush()
        for index, offre in enumerate((proche, lointaine), start=1):
            await make_job_source(
                session,
                posting=offre,
                source=source,
                external_ref=f"ext-parcours-{index}",
                original_url=f"https://ft.example.eu/offre/{index}",
                commit=False,
            )
        # Des compétences côté OFFRE, sans quoi la dimension correspondante
        # reste « inconnue » et les deux offres se valent sur ce point.
        for offre, libelles in (
            (proche, ("Python", "PostgreSQL", "FastAPI")),
            (lointaine, ("Soins infirmiers", "Dossier patient")),
        ):
            for libelle in libelles:
                session.add(
                    JobSkill(
                        id=uuid.uuid4(),
                        job_posting_id=offre.id,
                        label_raw=libelle,
                        required=True,
                        confidence=0.9,
                    )
                )
        await session.commit()
        return proche, lointaine

    async def _parcours_complet(
        self,
        api_client: httpx.AsyncClient,
        db_session: AsyncSession,
        object_storage: object,
    ) -> list[dict]:
        document_id, document = await _deposer_et_extraire(api_client, object_storage)
        identifiants = [
            element["item_id"]
            for groupe in ("experiences", "educations", "skills", "languages")
            for element in document["proposal"][groupe]
        ]
        await api_client.post(
            f"/api/v1/cv-documents/{document_id}/apply",
            headers=_csrf(api_client),
            json={"item_ids": identifiants},
        )
        reponse = await api_client.put(
            "/api/v1/preferences",
            headers=_csrf(api_client),
            json={
                "remote_pref": "preferred",
                "contract_types": ["permanent"],
                # Lyon, et les offres de `make_posting` y sont : sans
                # coordonnées, la dimension géographique reste inconnue et
                # les deux offres se valent sur ce point.
                "locations": [{"label": "Lyon", "lat": 45.75, "lon": 4.85}],
                "target_titles": ["Développeur backend"],
            },
        )
        assert reponse.status_code in (200, 201), reponse.text
        validation = await api_client.post(
            "/api/v1/profile/validate", headers=_csrf(api_client)
        )
        assert validation.status_code == 200, validation.text

        await self._deux_offres(db_session)

        matches = await api_client.get("/api/v1/matches")
        assert matches.status_code == 200, matches.text
        return matches.json()["items"]

    async def test_loffre_proche_passe_devant_loffre_lointaine(
        self,
        api_client: httpx.AsyncClient,
        authenticated_user: uuid.UUID,
        db_session: AsyncSession,
        object_storage,
        capsys: pytest.CaptureFixture,
    ) -> None:
        items = await self._parcours_complet(api_client, db_session, object_storage)

        scores = {item["title"]: item["match"]["score"] for item in items}
        assert "Développeur backend Python" in scores, scores
        assert "Infirmier en service de nuit" in scores, scores

        proche = scores["Développeur backend Python"]
        lointaine = scores["Infirmier en service de nuit"]
        with capsys.disabled():
            print(
                f"\n  CV déposé → Développeur backend Python  {proche:3d}/100"
                f"\n  CV déposé → Infirmier service de nuit   {lointaine:3d}/100"
                f"   (écart {proche - lointaine:+d})"
            )

        assert proche > lointaine, f"le CV ne départage pas les offres : {scores}"
        # Un écart d'un point ne serait pas un classement, ce serait du bruit.
        assert proche - lointaine >= 10, (
            f"écart de {proche - lointaine} point(s) seulement : les compétences "
            "extraites du CV ne pèsent presque rien dans le score"
        )

    async def test_le_score_et_lindice_de_confiance_sont_renseignes(
        self,
        api_client: httpx.AsyncClient,
        authenticated_user: uuid.UUID,
        db_session: AsyncSession,
        object_storage,
    ) -> None:
        """Score ET confiance : le produit sépare « à quel point ça
        correspond » de « à quel point nous en sommes sûrs »."""
        items = await self._parcours_complet(api_client, db_session, object_storage)
        proche = next(i for i in items if i["title"] == "Développeur backend Python")

        assert 0 < proche["match"]["score"] <= 100
        assert 0 < proche["match"]["confidence"] <= 100

    async def test_les_raisons_du_score_sont_explicitees(
        self,
        api_client: httpx.AsyncClient,
        authenticated_user: uuid.UUID,
        db_session: AsyncSession,
        object_storage,
    ) -> None:
        """« Chaque décision importante doit être explicable » : un score nu
        ne vaut rien pour la personne qui doit décider de candidater.

        Le détail est sur ``GET /jobs/{id}/match`` et non dans la liste — la
        liste porte le score, le détail porte les dimensions. On vérifie donc
        que le détail est bien atteignable depuis un résultat de liste.
        """
        items = await self._parcours_complet(api_client, db_session, object_storage)
        proche = next(i for i in items if i["title"] == "Développeur backend Python")

        detail = await api_client.get(f"/api/v1/jobs/{proche['id']}/match")
        assert detail.status_code == 200, detail.text
        resultat = detail.json()

        assert resultat["dimensions"], resultat
        # Chaque dimension doit porter son poids et son apport : « ça
        # correspond à 78 % » sans ventilation n'est pas une explication.
        for dimension in resultat["dimensions"]:
            assert "weight" in dimension or "weight_pct" in dimension, dimension

    async def test_les_dimensions_inconnues_sont_nommees(
        self,
        api_client: httpx.AsyncClient,
        authenticated_user: uuid.UUID,
        db_session: AsyncSession,
        object_storage,
    ) -> None:
        """« Les données incertaines sont marquées comme incertaines. » Une
        dimension sans information ne doit pas être comptée comme un zéro,
        elle doit être déclarée inconnue."""
        items = await self._parcours_complet(api_client, db_session, object_storage)
        proche = next(i for i in items if i["title"] == "Développeur backend Python")

        resultat = (await api_client.get(f"/api/v1/jobs/{proche['id']}/match")).json()
        assert isinstance(resultat["unknown_dimensions"], list)
        assert resultat["confidence"] <= 100

    async def test_loffre_garde_sa_source_et_son_lien(
        self,
        api_client: httpx.AsyncClient,
        authenticated_user: uuid.UUID,
        db_session: AsyncSession,
        object_storage,
    ) -> None:
        """« Les offres conservent leur source et leur lien d'origine. »"""
        items = await self._parcours_complet(api_client, db_session, object_storage)
        assert items
        for item in items:
            offre = (await api_client.get(f"/api/v1/jobs/{item['id']}")).json()
            assert offre["sources"], offre
            for source in offre["sources"]:
                # Le lien d'ORIGINE, pas une page interne : la personne doit
                # pouvoir candidater chez l'employeur, et vérifier l'annonce.
                assert source["original_url"].startswith("https://"), source
                assert source["name"], source

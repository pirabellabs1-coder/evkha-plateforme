"""Le fichier de contrôle : ce qui sort du document client va à la gérante.

Business plan GramGold `e24f20dd` (30/11/2026) : « les points à vérifier
doivent sortir dans un fichier séparé pour moi ». Les réserves du porteur
et le suivi des demandes ont quitté le livrable ; ils se retrouvent ici, et
nulle part où le client pourrait les voir.
"""

from __future__ import annotations

import io
from typing import Any

import pytest


@pytest.fixture
def dossier() -> Any:
    from catalog.models import DeliverableType, Offer
    from customers.models import Customer
    from generation.models import DocumentClientLu, GenerationJob, StatutLecture
    from generation.repartition import CLE
    from intake.models import IntakeSource, IntakeStatus, IntakeSubmission
    from orders.models import Order

    offre = Offer.objects.create(
        name="BP", slug="test-controle", deliverable_type=DeliverableType.BUSINESS_PLAN,
    )
    client = Customer.objects.create(email="porteur@test.local")
    commande = Order.objects.create(systeme_order_id="cmd-ctrl", customer=client, offer=offre)
    IntakeSubmission.objects.create(
        order=commande,
        source=IntakeSource.TALLY,
        status=IntakeStatus.NORMALIZED,
        normalized_variables={
            "PROJET": "GramGold",
            "APPORT": "Apport : environ 101 750 € (à confirmer avec l'expert-comptable).",
            "PARCOURS_PORTEUR": "Tranche d'âge : 40-50 ans (à confirmer).",
        },
        raw_payload={},
        missing_fields=[],
    )
    job = GenerationJob.objects.create(
        order=commande,
        deliverable_type=DeliverableType.BUSINESS_PLAN,
        memoire_etude={CLE: {"demandes": [
            {"chapitre": 2, "texte": "Faire figurer la photo de Mikaël", "attendu": ""},
        ]}},
        controle_final={
            "restantes": ["ch. 13 · chiffres_hors_socle : « 15 % » n'a pas d'équivalent."],
        },
    )
    DocumentClientLu.objects.create(
        job=job, nom="Previsionnel.xlsx", statut=StatutLecture.TRONQUE,
        motif="26 cellule(s) calculée(s) sans valeur enregistrée",
    )
    DocumentClientLu.objects.create(job=job, nom="Etude.pdf", statut=StatutLecture.LU)
    from generation.models import ChapterGeneration, ChapterStatus

    ChapterGeneration.objects.create(
        job=job, chapter_number=4, chapter_title="Présentation de l'activité",
        status=ChapterStatus.DONE, content="Nous vendons des jetons d'or.",
    )
    ChapterGeneration.objects.create(
        job=job, chapter_number=10, chapter_title="Stratégie commerciale",
        status=ChapterStatus.DONE,
        content=(
            "Le jeton est notre avantage, comme le montre le chapitre 4. "
            "Le réseau est animé par Rony."
        ),
    )
    return job


def _texte(contenu: bytes) -> str:
    from docx import Document

    document = Document(io.BytesIO(contenu))
    morceaux = [p.text for p in document.paragraphs]
    for tableau in document.tables:
        for ligne in tableau.rows:
            morceaux.append(" | ".join(c.text for c in ligne.cells))
    morceaux.append(document.sections[0].header.paragraphs[0].text)
    return "\n".join(morceaux)


@pytest.mark.django_db
def test_le_fichier_rassemble_ce_qui_a_quitte_le_livrable(
    client_admin: Any, dossier: Any,
) -> None:
    reponse = client_admin.get(f"/api/dashboard/jobs/{dossier.id}/controle/")

    assert reponse.status_code == 200
    assert reponse["Content-Disposition"].startswith("attachment;")
    texte = _texte(reponse.content)
    assert "à ne pas transmettre au client" in texte
    # Les réserves du porteur, avec leur ligne d'origine.
    assert "Apport : environ 101 750 € (à confirmer avec l'expert-comptable)." in texte
    assert "Tranche d'âge : 40-50 ans (à confirmer)." in texte
    # Le suivi des demandes, sorti de l'annexe du document client.
    assert "Faire figurer la photo de Mikaël" in texte
    # La pièce lue en partie, avec son motif ; la pièce lue en entier n'y est pas.
    assert "Previsionnel.xlsx | Lu en partie | 26 cellule(s)" in texte
    assert "Etude.pdf" not in texte
    # Ce que la relecture finale a laissé.
    assert "chiffres_hors_socle" in texte
    # Chaque renvoi, face au titre du chapitre visé.
    assert "10 | 4 — Présentation de l'activité | Le jeton est notre avantage" in texte
    # Un nom que le dossier ne contient pas.
    assert "10 | Rony | Le réseau est animé par Rony." in texte


@pytest.mark.django_db
def test_le_fichier_ne_devient_jamais_un_fichier_du_dossier(
    client_admin: Any, dossier: Any,
) -> None:
    """Les fichiers du dossier partent dans le courriel et l'espace du client."""
    client_admin.get(f"/api/dashboard/jobs/{dossier.id}/controle/")

    assert dossier.artifacts.count() == 0


@pytest.mark.django_db
def test_seule_l_administration_le_telecharge(dossier: Any) -> None:
    from django.test import Client

    reponse = Client().get(f"/api/dashboard/jobs/{dossier.id}/controle/")

    assert reponse.status_code in (401, 403)

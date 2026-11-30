"""La photo du porteur, jointe au dossier, est posée dans son chapitre.

Business plan GramGold `e24f20dd` (30/11/2026), la gérante : « ni logo ni
photo du porteur, alors qu'on les a donnés ». Le brief disait « à faire
figurer : la photo de Mikaël » ; la photo était jointe ; rien ne la posait.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from django.core.files.base import ContentFile
from django.test import override_settings

from catalog.models import DeliverableType, Offer
from generation.models import DocumentClientLu, GenerationJob, StatutLecture
from intake.models import IntakeSource, IntakeStatus, IntakeSubmission
from orders.models import Order
from organisations.models import PieceJointe
from tests.test_lot4_espace_client import Agence

pytestmark = pytest.mark.django_db


def _png() -> bytes:
    from PIL import Image

    sortie = io.BytesIO()
    Image.new("RGB", (60, 80), (200, 160, 90)).save(sortie, format="PNG")
    return sortie.getvalue()


@pytest.fixture(autouse=True)
def _medias(tmp_path: Path) -> Any:
    with override_settings(MEDIA_ROOT=tmp_path):
        yield


def _dossier(
    type_livrable: str, brief: dict[str, str], *images: str, categorie: str = "document",
) -> GenerationJob:
    agence = Agence("GramGold", f"porteur-{type_livrable}@exemple.fr")
    offre, _ = Offer.objects.get_or_create(
        slug=f"photo-{type_livrable}", defaults={"name": "BP", "deliverable_type": type_livrable},
    )
    commande = Order.objects.create(
        systeme_order_id=f"cmd-photo-{type_livrable}", customer=agence.contact, offer=offre,
    )
    IntakeSubmission.objects.create(
        order=commande, source=IntakeSource.TALLY, status=IntakeStatus.NORMALIZED,
        normalized_variables={"PROJET": "GramGold", **brief}, raw_payload={}, missing_fields=[],
    )
    job = GenerationJob.objects.create(order=commande, deliverable_type=type_livrable)
    for rang, nom in enumerate(images):
        piece = PieceJointe(
            organisation=agence.organisation, categorie=categorie,
            nom_original=nom, type_mime="image/png", taille_octets=10,
            depose_par=agence.contact,
        )
        piece.fichier.save(nom, ContentFile(_png()), save=False)
        piece.save()
        DocumentClientLu.objects.create(
            job=job, piece=piece, ordre=rang, nom=nom, statut=StatutLecture.NON_LU,
            motif="image : son contenu n'est pas lu",
        )
    return job


def test_la_photo_demandee_par_le_brief_est_posee_sous_le_bandeau() -> None:
    from generation.portrait import portrait_du_porteur, poser_dans_l_etude

    job = _dossier(
        DeliverableType.BUSINESS_PLAN,
        {"ELEMENTS": "À faire figurer : la photo de Mikaël."},
        "WhatsApp Image 2026-11-25.png",
    )
    photo = portrait_du_porteur(job)
    assert photo.octets is not None and photo.demandee

    etude: dict[str, Any] = {"chapitres": [
        {"numero": 1, "blocs": [{"type": "bandeau"}]},
        {"numero": 2, "blocs": [{"type": "bandeau"}, {"type": "paragraphe"}]},
    ]}
    assert poser_dans_l_etude(etude, photo)
    assert [b["type"] for b in etude["chapitres"][1]["blocs"]] == [
        "bandeau", "portrait", "paragraphe",
    ]
    assert [b["type"] for b in etude["chapitres"][0]["blocs"]] == ["bandeau"]


def test_le_rendu_word_pose_l_image() -> None:
    """Le câble, pas seulement la fonction : le bloc passe par le rendu."""
    from docx import Document

    from generation.rendu_word.depuis_json import _rendre_bloc

    document = Document()
    # Le portrait n'emploie aucune couleur : la palette ne le concerne pas.
    _rendre_bloc(document, None, {"type": "portrait", "octets": _png()})  # type: ignore[arg-type]
    assert len(document.inline_shapes) == 1


def test_une_image_que_rien_ne_designe_comme_photo_n_est_pas_posee() -> None:
    """Contre-épreuve : une image de produit ne remplace pas le porteur."""
    from generation.portrait import portrait_du_porteur

    job = _dossier(DeliverableType.BUSINESS_PLAN, {"OFFRE": "Des jetons d'or."}, "jeton.png")

    photo = portrait_du_porteur(job)
    assert photo.octets is None and not photo.demandee


def test_hors_business_plan_rien_n_est_pose() -> None:
    from generation.portrait import portrait_du_porteur

    job = _dossier(
        DeliverableType.MARKET_STUDY, {"ELEMENTS": "la photo de Mikaël"}, "photo.png",
    )
    assert portrait_du_porteur(job).octets is None


def test_le_logo_d_un_client_n_est_jamais_pris_pour_la_photo() -> None:
    """Le parcours « ajouter un client » : le logo de la fiche client est une
    image du dossier ; même nommée « photo », ce n'est pas le porteur."""
    from generation.portrait import portrait_du_porteur

    job = _dossier(
        DeliverableType.BUSINESS_PLAN, {"ELEMENTS": "la photo de Mikaël"},
        "photo-logo.png", categorie="logo_client",
    )
    assert portrait_du_porteur(job).octets is None


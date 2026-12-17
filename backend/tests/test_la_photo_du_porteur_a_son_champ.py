"""La photo du porteur se dépose dans un champ à elle, et le dossier la pose.

Demande du gérant, 15/12/2026 : « lorsque la personne ajoute sa photo dans la
pièce jointe, ça ne passe pas. Il faut un champ qui va permettre à la personne
d'uploader directement sa photo. »

Jusque-là une photo n'était qu'une image parmi les documents : le rendu devait
DEVINER que c'en était une (le brief dit « photo », ou le nom du fichier), un
cliché de téléphone gardait son orientation dans des métadonnées que Word ne
lit pas, et un format autre que PNG ou JPEG était refusé au dépôt.
"""

from __future__ import annotations

import io
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.utils import timezone
from PIL import Image

from catalog.models import DeliverableType, Offer
from generation.models import GenerationJob
from generation.portrait import portrait_du_porteur
from intake.models import IntakeSource, IntakeStatus, IntakeSubmission
from orders.models import Order
from organisations import commandes, fichiers, purge
from organisations.models import CategorieFichier, PieceJointe
from tests.test_lot4_espace_client import Agence

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _medias(tmp_path: Path) -> Any:
    with override_settings(MEDIA_ROOT=tmp_path):
        yield


def _image(format_image: str, taille: tuple[int, int] = (60, 80), **plus: Any) -> bytes:
    sortie = io.BytesIO()
    Image.new("RGB", taille, (200, 160, 90)).save(sortie, format=format_image, **plus)
    return sortie.getvalue()


def _deposer(agence: Agence, contenu: bytes, nom: str = "moi.jpg", categorie: str = "photo") -> Any:
    return Client().post(
        "/api/espace/fichiers/",
        data={"fichier": SimpleUploadedFile(nom, contenu), "categorie": categorie},
        headers=agence.entetes,
    )


def _job(agence: Agence, type_livrable: str = DeliverableType.BUSINESS_PLAN) -> GenerationJob:
    offre, _ = Offer.objects.get_or_create(
        slug=f"champ-photo-{type_livrable}",
        defaults={"name": "BP", "deliverable_type": type_livrable},
    )
    numero = Order.objects.count()
    commande = Order.objects.create(
        systeme_order_id=f"cmd-champ-photo-{numero}", customer=agence.contact, offer=offre,
        organisation=agence.organisation,
    )
    IntakeSubmission.objects.create(
        order=commande, source=IntakeSource.TALLY, status=IntakeStatus.NORMALIZED,
        # Un brief qui ne dit PAS « photo » : rien à deviner.
        normalized_variables={"PROJET": "GramGold", "OFFRE": "Des jetons d'or."},
        raw_payload={}, missing_fields=[],
    )
    return GenerationJob.objects.create(order=commande, deliverable_type=type_livrable)


def _commander(
    monkeypatch: pytest.MonkeyPatch, agence: Agence, job: GenerationJob, **corps: Any,
) -> Any:
    """La vue de commande, sans le moteur : on juge le rattachement de la photo."""
    monkeypatch.setattr(commandes, "creer_commande", lambda *_a, **_k: job)
    monkeypatch.setattr(commandes, "lancer", lambda _job: None)
    return Client().post(
        "/api/espace/commander/",
        data=json.dumps({"type": "business_plan", "saisie": {}, **corps}),
        content_type="application/json", headers=agence.entetes,
    )


# ── Le dépôt ─────────────────────────────────────────────────────────────────


def test_le_champ_photo_accepte_une_photo_et_la_range_a_part() -> None:
    agence = Agence("GramGold", "champ-1@exemple.fr")

    reponse = _deposer(agence, _image("JPEG"))

    assert reponse.status_code == 201, reponse.content
    piece = PieceJointe.objects.get(id=reponse.json()["id"])
    assert piece.categorie == CategorieFichier.PHOTO
    assert piece.type_mime == "image/jpeg"


def test_un_format_que_le_document_ne_sait_pas_poser_est_converti() -> None:
    """WebP : refusé parmi les documents, lisible par personne dans Word."""
    agence = Agence("GramGold", "champ-2@exemple.fr")
    webp = _image("WEBP")
    assert _deposer(agence, webp, "moi.webp", categorie="document").status_code == 400

    reponse = _deposer(agence, webp, "moi.webp")

    assert reponse.status_code == 201, reponse.content
    piece = PieceJointe.objects.get(id=reponse.json()["id"])
    with piece.fichier.open("rb") as flux:
        assert flux.read(3) == b"\xff\xd8\xff"
    assert piece.fichier.name.endswith(".jpg")


def test_une_photo_de_telephone_sort_droite_et_sans_metadonnees() -> None:
    """Orientation 6 : l'appareil a tourné, les pixels non. Word ne le sait pas."""
    exif = Image.Exif()
    exif[0x0112] = 6
    couchee = _image("JPEG", (80, 40), exif=exif)

    octets, format_trouve = fichiers.preparer_photo(couchee, "IMG_0001.jpg")

    with Image.open(io.BytesIO(octets)) as image:
        assert image.size == (40, 80)
        assert not image.getexif()
    assert format_trouve.nom == "JPEG"


def test_une_grande_photo_est_ramenee_a_une_taille_de_document() -> None:
    octets, _ = fichiers.preparer_photo(_image("JPEG", (4000, 3000)), "grande.jpg")

    with Image.open(io.BytesIO(octets)) as image:
        assert max(image.size) == fichiers.COTE_MAX_PHOTO


def test_un_fond_transparent_ne_devient_pas_noir() -> None:
    sortie = io.BytesIO()
    Image.new("RGBA", (20, 20), (0, 0, 0, 0)).save(sortie, format="PNG")

    octets, _ = fichiers.preparer_photo(sortie.getvalue(), "detouree.png")

    with Image.open(io.BytesIO(octets)) as image:
        pixel = image.convert("RGB").getpixel((10, 10))
        assert isinstance(pixel, tuple) and min(pixel) > 240


@pytest.mark.parametrize("contenu", [b"", b"%PDF-1.7 pas une image", b"\xff\xd8\xff tronque"])
def test_ce_qui_n_est_pas_une_image_est_refuse_avec_une_raison(contenu: bytes) -> None:
    agence = Agence("GramGold", "champ-3@exemple.fr")

    reponse = _deposer(agence, contenu)

    assert reponse.status_code == 400
    assert reponse.json()["error"]
    assert not PieceJointe.objects.filter(categorie=CategorieFichier.PHOTO).exists()


# ── La commande la prend, et le dossier la pose ──────────────────────────────


def test_la_photo_du_champ_est_posee_sans_que_le_brief_en_parle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agence = Agence("GramGold", "champ-4@exemple.fr")
    job = _job(agence)
    photo = _deposer(agence, _image("PNG"), "IMG_4471.png").json()["id"]
    assert portrait_du_porteur(job).octets is None

    reponse = _commander(monkeypatch, agence, job, photo=photo)

    assert reponse.status_code == 202, reponse.content
    portrait = portrait_du_porteur(job)
    assert portrait.octets is not None and portrait.demandee
    assert portrait.octets[:3] == b"\xff\xd8\xff"


def test_la_photo_d_un_projet_ne_parait_pas_dans_le_dossier_d_un_autre(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Une abonnée porte plusieurs projets, donc plusieurs porteurs."""
    agence = Agence("Cabinet", "champ-5@exemple.fr")
    premier, second = _job(agence), _job(agence)
    photo = _deposer(agence, _image("JPEG")).json()["id"]
    _commander(monkeypatch, agence, premier, photo=photo)

    assert portrait_du_porteur(premier).octets is not None
    assert portrait_du_porteur(second).octets is None


def test_la_photo_d_une_autre_organisation_est_refusee_avant_la_commande(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agence = Agence("GramGold", "champ-6@exemple.fr")
    voisine = Agence("Voisine", "champ-7@exemple.fr")
    photo = _deposer(voisine, _image("JPEG")).json()["id"]
    cree: list[int] = []
    monkeypatch.setattr(commandes, "creer_commande", lambda *_a, **_k: cree.append(1))

    reponse = Client().post(
        "/api/espace/commander/",
        data=json.dumps({"type": "business_plan", "saisie": {}, "photo": photo}),
        content_type="application/json", headers=agence.entetes,
    )

    assert reponse.status_code == 400
    assert reponse.json()["code"] == "photo_introuvable"
    assert not cree, "la commande ne doit pas être créée sans la photo annoncée"
    assert PieceJointe.objects.get(id=photo).commande_id is None


def test_une_photo_deja_jointe_a_un_dossier_ne_lui_est_pas_retiree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La reprendre pour une autre commande la retirerait du premier dossier."""
    agence = Agence("Cabinet", "champ-13@exemple.fr")
    premier, second = _job(agence), _job(agence)
    photo = _deposer(agence, _image("JPEG")).json()["id"]
    assert _commander(monkeypatch, agence, premier, photo=photo).status_code == 202

    reponse = _commander(monkeypatch, agence, second, photo=photo)

    assert reponse.status_code == 202
    assert PieceJointe.objects.get(id=photo).commande_id == premier.order_id
    assert portrait_du_porteur(premier).octets is not None
    assert portrait_du_porteur(second).octets == portrait_du_porteur(premier).octets
    # Deux fichiers, pas un partagé : supprimer l'un n'emporte pas l'autre.
    PieceJointe.objects.get(id=photo).delete()
    assert portrait_du_porteur(second).octets is not None


def test_apres_un_demarrage_en_panne_le_nouvel_envoi_passe_avec_sa_photo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L'écran dit « réessayez » : la photo du premier envoi ne doit pas s'y opposer."""
    agence = Agence("GramGold", "champ-16@exemple.fr")
    job = _job(agence)
    photo = _deposer(agence, _image("JPEG")).json()["id"]
    corps = json.dumps({"type": "business_plan", "saisie": {}, "photo": photo})

    def en_panne(_job: GenerationJob) -> None:
        raise ConnectionError("file injoignable")

    monkeypatch.setattr(commandes, "creer_commande", lambda *_a, **_k: job)
    monkeypatch.setattr(commandes, "signaler_la_file_injoignable", lambda _job: None)
    monkeypatch.setattr(commandes, "lancer", en_panne)
    premier = Client().post(
        "/api/espace/commander/", data=corps,
        content_type="application/json", headers=agence.entetes,
    )
    assert premier.status_code == 503

    second = _commander(monkeypatch, agence, job, photo=photo)

    assert second.status_code == 202
    assert PieceJointe.objects.filter(categorie=CategorieFichier.PHOTO).count() == 1
    assert portrait_du_porteur(job).octets is not None


def test_une_photo_dont_le_fichier_a_disparu_est_refusee_avant_la_commande(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agence = Agence("GramGold", "champ-17@exemple.fr")
    photo = _deposer(agence, _image("JPEG")).json()["id"]
    piece = PieceJointe.objects.get(id=photo)
    piece.fichier.storage.delete(piece.fichier.name)

    reponse = _commander(monkeypatch, agence, _job(agence), photo=photo)

    assert reponse.status_code == 400
    assert reponse.json()["code"] == "photo_introuvable"


def test_une_photo_designee_mais_disparue_se_dit_et_ne_se_remplace_pas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pas de repli sur une autre image : la cliente a désigné CELLE-LÀ."""
    agence = Agence("GramGold", "champ-14@exemple.fr")
    job = _job(agence)
    photo = _deposer(agence, _image("JPEG")).json()["id"]
    _deposer(agence, _image("PNG"), "photo-portrait.png", categorie="document")
    _commander(monkeypatch, agence, job, photo=photo)
    piece = PieceJointe.objects.get(id=photo)
    piece.fichier.storage.delete(piece.fichier.name)

    portrait = portrait_du_porteur(job)

    assert portrait.octets is None
    assert portrait.demandee
    assert portrait.motif


def test_une_image_geante_est_refusee_sans_etre_ouverte() -> None:
    """Un PNG uni de 9 000 × 9 000 pèse quelques kilo-octets et 240 Mo ouvert."""
    sortie = io.BytesIO()
    Image.new("L", (9000, 9000), 255).save(sortie, format="PNG")
    assert len(sortie.getvalue()) < fichiers.TAILLE_MAX_DOCUMENT

    with pytest.raises(fichiers.FichierRefuseError, match="trop grande"):
        fichiers.preparer_photo(sortie.getvalue(), "immense.png")


def test_un_png_abime_est_un_refus_pas_une_erreur() -> None:
    """Le décodeur a plus de façons d'échouer qu'une liste n'en nomme."""
    sain = _image("PNG")
    for coupe in range(20, len(sain), 7):
        abime = sain[:coupe] + bytes(reversed(sain[coupe:]))
        try:
            fichiers.preparer_photo(abime, "abime.png")
        except fichiers.FichierRefuseError:
            continue


def test_un_format_hors_liste_est_refuse() -> None:
    with pytest.raises(fichiers.FichierRefuseError):
        fichiers.preparer_photo(_image("BMP"), "moi.bmp")


def test_la_purge_emporte_la_photo_abandonnee_et_garde_celle_d_un_dossier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agence = Agence("GramGold", "champ-15@exemple.fr")
    job = _job(agence)
    jointe = _deposer(agence, _image("JPEG")).json()["id"]
    abandonnee = _deposer(agence, _image("JPEG"), "essai.jpg").json()["id"]
    _commander(monkeypatch, agence, job, photo=jointe)
    plus_tard = timezone.now() + timedelta(days=3650)

    purge.purger_les_pieces_jointes(maintenant=plus_tard)

    assert not PieceJointe.objects.filter(id=abandonnee).exists()
    assert PieceJointe.objects.filter(id=jointe).exists()


@pytest.mark.parametrize("reference", ["pas-un-uuid", "00000000-0000-0000-0000-000000000000"])
def test_une_reference_de_photo_qui_ne_designe_rien_est_refusee(
    monkeypatch: pytest.MonkeyPatch, reference: str,
) -> None:
    agence = Agence("GramGold", "champ-8@exemple.fr")

    reponse = _commander(monkeypatch, agence, _job(agence), photo=reference)

    assert reponse.status_code == 400


def test_un_document_ne_passe_pas_pour_une_photo(monkeypatch: pytest.MonkeyPatch) -> None:
    """La référence doit désigner un dépôt du champ PHOTO, pas n'importe quel fichier."""
    agence = Agence("GramGold", "champ-9@exemple.fr")
    document = _deposer(agence, _image("PNG"), "bilan.png", categorie="document").json()["id"]

    reponse = _commander(monkeypatch, agence, _job(agence), photo=document)

    assert reponse.status_code == 400


def test_contre_epreuve_une_commande_sans_photo_part_comme_avant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agence = Agence("GramGold", "champ-10@exemple.fr")
    job = _job(agence)

    assert _commander(monkeypatch, agence, job).status_code == 202
    assert portrait_du_porteur(job).octets is None


def test_hors_business_plan_la_photo_du_champ_n_est_pas_posee(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agence = Agence("GramGold", "champ-11@exemple.fr")
    job = _job(agence, DeliverableType.MARKET_STUDY)
    photo = _deposer(agence, _image("JPEG")).json()["id"]
    monkeypatch.setattr(commandes, "creer_commande", lambda *_a, **_k: job)
    monkeypatch.setattr(commandes, "lancer", lambda _job: None)
    Client().post(
        "/api/espace/commander/",
        data=json.dumps({"type": "market_study", "saisie": {}, "photo": photo}),
        content_type="application/json", headers=agence.entetes,
    )

    assert portrait_du_porteur(job).octets is None
    # Elle n'est pas rattachée à un dossier qui ne la posera jamais.
    assert PieceJointe.objects.get(id=photo).commande_id is None


def test_la_photo_n_est_pas_lue_comme_un_document(monkeypatch: pytest.MonkeyPatch) -> None:
    """Elle n'entre pas dans la bibliothèque que le moteur lit au démarrage."""
    from generation.documents_client import lire_les_documents

    agence = Agence("GramGold", "champ-12@exemple.fr")
    job = _job(agence)
    photo = _deposer(agence, _image("JPEG")).json()["id"]
    _commander(monkeypatch, agence, job, photo=photo)

    # Un vrai document à côté : sans lui la lecture ne lirait rien, et le test
    # passerait sans rien juger.
    bilan = _deposer(agence, _image("PNG"), "bilan.png", categorie="document").json()["id"]

    lire_les_documents(job)

    assert job.documents_client.filter(piece_id=bilan).exists()
    assert not job.documents_client.filter(piece_id=photo).exists()

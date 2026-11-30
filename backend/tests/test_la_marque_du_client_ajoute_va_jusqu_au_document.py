"""Un client ajouté depuis l'espace habille SON document : logo et couleurs.

Demande du 01/12/2026 : « lorsqu'elle va ajouter un client depuis son espace,
il faut que ça prenne en compte les informations de la marque, que ce soit le
logo ou bien les couleurs ». Les tests voisins jugent chaque maillon (la fiche,
le brief, `extract_branding`) ; celui-ci suit le chemin ENTIER que suit
l'écran, par les mêmes routes, jusqu'au `.docx` que le client ouvrira
(règle 3 : vérifier ce que le lecteur va lire). Ces deux premiers tests
passaient déjà sur le code d'avant : ils PROUVENT le chemin, ils ne verrouillent
pas un correctif.

Ce que le même jour a corrigé : l'organisation dont la marque vient de chaque
fiche (`marque_par_fiche_client`) n'a plus d'écran « Ma marque », mais une
commande sans fiche — ou un ancien dossier relancé ou re-rendu — imprimait
encore ce qui y restait, la charte d'un ancien client.
"""
from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

import pytest
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from generation.models import ChapterGeneration, ChapterStatus, SocleDonnees, SocleStatut
from generation.rendu_word.services import produire_docx
from organisations.models import CategorieFichier, ClientFinal, PieceJointe, Projet
from tests.test_le_document_porte_l_identite_de_son_client import PNG
from tests.test_lot3_livrable import _chapitre, _socle
from tests.test_lot4_commander import SAISIE_EM, Abonne
from tests.test_un_projet_par_client import _commande

pytestmark = pytest.mark.django_db


def _png(couleur: tuple[int, int, int]) -> bytes:
    from PIL import Image  # noqa: PLC0415

    sortie = io.BytesIO()
    Image.new("RGB", (4, 4), couleur).save(sortie, format="PNG")
    return sortie.getvalue()


#: Le logo resté dans « Ma marque » : d'autres OCTETS que celui du client,
#: pour que l'image trouvée dans le document dise lequel des deux s'imprime.
PNG_MA_MARQUE = _png((27, 58, 140))


@pytest.fixture
def abonnee(settings: Any, tmp_path: Path) -> Abonne:
    """« Ma marque » porte une AUTRE charte, qui ne doit apparaître nulle part."""
    settings.MEDIA_ROOT = str(tmp_path / "media")
    abonnee = Abonne("Cabinet Evangéline", "marque-client@example.com")
    organisation = abonnee.organisation
    organisation.couleur_principale = "#1B3A8C"
    organisation.couleur_secondaire = "#D7262E"
    organisation.couleur_fond = "#EFE6D2"
    piece = PieceJointe(
        organisation=organisation, categorie=CategorieFichier.LOGO,
        nom_original="ancien.png", type_mime="image/png", taille_octets=len(PNG_MA_MARQUE),
    )
    piece.fichier.save("ancien.png", ContentFile(PNG_MA_MARQUE), save=False)
    piece.save()
    organisation.logo_url = piece.fichier.url
    organisation.save()
    return abonnee


MA_MARQUE = "1B3A8C|D7262E|EFE6D2"


def _ajouter_le_client_comme_l_ecran(abonnee: Abonne) -> ClientFinal:
    """`Clients.tsx` : création avec couleurs, PUIS dépôt du logo."""
    api = Client()
    cree = api.post(
        "/api/espace/clients-finaux/",
        data=json.dumps({
            "raison_sociale": "Dibitek",
            "secteur": "Forge",
            "pays": "France",
            "ville": "Lyon",
            "couleur_principale": "#0A7D5A",
            "couleur_secondaire": "#F2B705",
        }),
        content_type="application/json",
        headers=abonnee.entetes,
    )
    assert cree.status_code == 201, cree.content
    identifiant = cree.json()["id"]
    logo = api.post(
        f"/api/espace/clients-finaux/{identifiant}/logo/",
        data={"fichier": SimpleUploadedFile("dibitek.png", PNG, content_type="image/png")},
        headers=abonnee.entetes,
    )
    assert logo.status_code == 201, logo.content
    return ClientFinal.objects.get(pk=identifiant)


def _rendre(job: Any, tmp_path: Path) -> Path:
    SocleDonnees.objects.create(
        job=job, statut=SocleStatut.VALIDE, contenu=_socle().model_dump(mode="json"),
    )
    ChapterGeneration.objects.filter(job=job, chapter_number=1).update(
        status=ChapterStatus.DONE, payload=_chapitre(1).model_dump(mode="json"),
    )
    return produire_docx(job, destination=tmp_path / "livrable.docx").chemin


def _parties(chemin: Path) -> tuple[str, list[bytes]]:
    """(tout le XML du document, les images qu'il embarque)."""
    with zipfile.ZipFile(chemin) as archive:
        xml = " ".join(
            archive.read(nom).decode("utf-8", "replace")
            for nom in archive.namelist() if nom.endswith(".xml")
        )
        images = [archive.read(nom) for nom in archive.namelist() if nom.startswith("word/media/")]
    return xml.upper(), images


def test_le_client_ajoute_habille_son_document(abonnee: Abonne, tmp_path: Path) -> None:
    client = _ajouter_le_client_comme_l_ecran(abonnee)
    assert (client.couleur_principale.upper(), client.couleur_secondaire.upper()) == (
        "#0A7D5A", "#F2B705",
    )
    assert client.logo_url, "le logo déposé est posé sur la fiche"
    projet = Projet.objects.create(client=client, nom="Dibitek Forge")

    job = _commande(abonnee, "market_study", SAISIE_EM, projet)
    xml, images = _parties(_rendre(job, tmp_path))

    assert PNG in images, "le logo de la fiche est imprimé dans le document"
    assert "0A7D5A" in xml, "la couleur principale de la fiche habille le document"
    assert "F2B705" in xml, "la couleur secondaire de la fiche habille le document"
    assert not re.search(MA_MARQUE, xml), "aucune couleur de « Ma marque »"
    assert PNG_MA_MARQUE not in images, "ni son logo"
    assert "DIBITEK" in xml


def test_contre_epreuve_une_fiche_sans_charte_reste_neutre(
    abonnee: Abonne, tmp_path: Path
) -> None:
    """Sans logo ni couleurs sur la fiche : ni ceux de « Ma marque », ni image."""
    client = ClientFinal.objects.create(organisation=abonnee.organisation, raison_sociale="Neutre")
    projet = Projet.objects.create(client=client, nom="Projet neutre")

    job = _commande(abonnee, "market_study", SAISIE_EM, projet)
    xml, images = _parties(_rendre(job, tmp_path))

    assert not re.search(MA_MARQUE, xml)
    assert PNG_MA_MARQUE not in images


def test_sans_fiche_l_organisation_marquee_par_client_reste_neutre(
    abonnee: Abonne, tmp_path: Path
) -> None:
    """Evangéline ne voit plus « Ma marque » : ce qui y reste ne s'imprime pas."""
    abonnee.organisation.marque_par_fiche_client = True
    abonnee.organisation.save()

    job = _commande(abonnee, "market_study", SAISIE_EM, None)
    xml, images = _parties(_rendre(job, tmp_path))

    assert not re.search(MA_MARQUE, xml)
    assert PNG_MA_MARQUE not in images


def test_un_ancien_dossier_relance_ou_rerendu_reste_neutre(
    abonnee: Abonne, tmp_path: Path
) -> None:
    """Commandé AVANT le drapeau : son brief garde une copie de « Ma marque ».

    La relance recopie ce brief (`dashboard.views`), le re-rendu le relit : la
    règle se juge au rendu, sinon la charte d'un ancien client revient.
    """
    job = _commande(abonnee, "market_study", SAISIE_EM, None)
    assert job.order.intake_submission.normalized_variables["COULEUR_PRINCIPALE"] == "#1B3A8C"
    abonnee.organisation.marque_par_fiche_client = True
    abonnee.organisation.save()

    xml, images = _parties(_rendre(job, tmp_path))

    assert not re.search(MA_MARQUE, xml)
    assert PNG_MA_MARQUE not in images


def test_contre_epreuve_un_abonne_ordinaire_garde_ma_marque(
    abonnee: Abonne, tmp_path: Path
) -> None:

    job = _commande(abonnee, "market_study", SAISIE_EM, None)
    xml, images = _parties(_rendre(job, tmp_path))

    assert "1B3A8C" in xml
    assert PNG_MA_MARQUE in images

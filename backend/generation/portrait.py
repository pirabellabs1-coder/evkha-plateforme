"""La photo du porteur, posée dans le chapitre qui le présente.

## Le défaut, relevé par la gérante

Business plan GramGold `e24f20dd` (30/11/2026) : « ni logo ni photo du
porteur, alors qu'on les a donnés ». Le brief disait en toutes lettres « à
faire figurer : la photo de Mikaël », et la photo était jointe au dossier.
Mais une image déposée n'était qu'un document « non lu »
(`documents_client`, « image : son contenu n'est pas lu ») : le rendu n'avait
aucun chemin pour la poser, seul le logo en avait un.

## La règle

Business plan seulement — c'est le livrable qui a un chapitre « Présentation
du porteur de projet ». La photo est une image jointe au dossier, qui n'est
pas le logo, et qu'on a une raison de prendre pour une photo du porteur : le
brief parle de photo, ou le nom du fichier le dit. Sans cette raison, une
image de produit se retrouverait à la place du porteur — pire qu'aucune.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

_log = logging.getLogger(__name__)

#: La clé du chapitre qui présente le porteur (`blueprints`).
CLE_CHAPITRE_PORTEUR = "bp.02.porteur_projet"

_IMAGES = (".png", ".jpg", ".jpeg")
_PHOTO_DANS_LE_BRIEF = re.compile(r"\bphoto(?:graphie)?s?\b|\bportrait\b", re.IGNORECASE)
_PHOTO_DANS_LE_NOM = re.compile(r"photo|portrait|porteur|profil|whatsapp", re.IGNORECASE)


@dataclass(frozen=True)
class Portrait:
    """La photo retenue, ou pourquoi aucune ne l'a été."""

    octets: bytes | None
    nom: str = ""
    #: Vrai quand le brief DEMANDE une photo : son absence est alors un manque
    #: à signaler, pas un choix.
    demandee: bool = False
    motif: str = ""


def _brief(job: Any) -> str:
    from .chapitres.services import variables_du_job  # noqa: PLC0415

    return " ".join(str(v) for v in variables_du_job(job).values() if v)


def portrait_du_porteur(job: Any, logo_reference: str = "") -> Portrait:
    """La photo du porteur pour ce dossier — jamais une exception."""
    from catalog.models import DeliverableType  # noqa: PLC0415

    if str(job.deliverable_type) != DeliverableType.BUSINESS_PLAN:
        return Portrait(None, motif="livrable sans chapitre du porteur")
    try:
        demandee = bool(_PHOTO_DANS_LE_BRIEF.search(_brief(job)))
    except Exception:  # noqa: BLE001 — un brief illisible ne tue pas le rendu
        demandee = False

    # La photo DÉSIGNÉE d'abord : déposée dans le champ dédié de la commande,
    # elle n'a pas à être devinée. Lue sur la commande et non sur les documents
    # lus au démarrage — ceux-ci sont figés avant le socle.
    designee = _photo_designee(job)
    if designee is not None:
        return designee

    candidates = []
    for document in job.documents_client.select_related("piece"):
        piece = document.piece
        if piece is None or not str(document.nom).casefold().endswith(_IMAGES):
            continue
        # Un logo n'est jamais la photo du porteur : ni celui de la marque de
        # l'abonnée (« Ma marque »), ni celui d'un client de sa fiche.
        if str(getattr(piece, "categorie", "")) in {"logo", "logo_client"}:
            continue
        try:
            url = piece.fichier.url
        except Exception:  # noqa: BLE001 — fichier purgé
            continue
        if logo_reference and url == logo_reference:
            continue
        candidates.append((document.nom, url))

    if not candidates:
        return Portrait(None, demandee=demandee, motif="aucune image jointe au dossier")
    nommees = [c for c in candidates if _PHOTO_DANS_LE_NOM.search(c[0])]
    if not demandee and not nommees:
        return Portrait(
            None, motif="image jointe, mais rien ne dit que c'est la photo du porteur"
        )
    nom, url = (nommees or candidates)[0]

    from .rendu_word.logo import charger_logo  # noqa: PLC0415

    octets = charger_logo(url)
    if octets is None:
        _log.warning("Job %s : photo du porteur illisible (%s).", job.id, nom)
        return Portrait(None, nom=nom, demandee=demandee, motif="image illisible")
    return Portrait(octets, nom=nom, demandee=demandee)


def _photo_designee(job: Any) -> Portrait | None:
    """La photo du champ dédié de cette commande, ou `None` s'il n'y en a pas.

    Désignée et illisible : c'est un manque à signaler (`demandee=True`), pas
    une invitation à prendre une autre image du dossier à sa place.
    """
    from organisations.models import CategorieFichier, PieceJointe  # noqa: PLC0415

    piece = (
        PieceJointe.objects
        .filter(commande_id=job.order_id, categorie=CategorieFichier.PHOTO)
        .order_by("-created_at")
        .first()
    )
    if piece is None:
        return None
    from .rendu_word.logo import charger_logo  # noqa: PLC0415

    try:
        octets = charger_logo(piece.fichier.url)
    except Exception:  # noqa: BLE001 — fichier purgé
        octets = None
    if octets is None:
        _log.warning("Job %s : photo du porteur désignée mais illisible.", job.id)
        return Portrait(
            None, nom=piece.nom_original, demandee=True,
            motif="photo déposée dans le champ dédié, mais illisible",
        )
    return Portrait(octets, nom=piece.nom_original, demandee=True)


def numero_du_chapitre_porteur() -> int | None:
    from .blueprints import BUSINESS_PLAN_CHAPTERS  # noqa: PLC0415

    for chapitre in BUSINESS_PLAN_CHAPTERS:
        if chapitre.prompt_key == CLE_CHAPITRE_PORTEUR:
            return int(chapitre.number)
    return None


def poser_dans_l_etude(etude: dict[str, Any], portrait: Portrait) -> bool:
    """Pose le portrait juste après le bandeau du chapitre du porteur."""
    numero = numero_du_chapitre_porteur()
    if portrait.octets is None or numero is None:
        return False
    for chapitre in etude.get("chapitres") or []:
        if chapitre.get("numero") != numero:
            continue
        blocs = chapitre.setdefault("blocs", [])
        rang = 1 if blocs and blocs[0].get("type") == "bandeau" else 0
        blocs.insert(rang, {"type": "portrait", "octets": portrait.octets})
        return True
    return False

"""Ce que deviennent les lettres une fois parties : ouvertures, clics,
désinscriptions, rebonds, plaintes (demande de la gérante du 01/12/2026 :
« comme sur Systeme.io »).

## D'où vient chaque mesure

- OUVERTURE : une image d'un pixel, propre à chaque message
  (`/l/o/<jeton>/`). Ordre de grandeur seulement : une messagerie qui bloque
  les images n'en signale aucune, celle d'Apple les charge toutes d'avance.
  Un CLIC vaut aussi ouverture — on ne clique pas dans un message fermé.
- CLIC : chaque lien du corps est réécrit, à l'envoi, vers `/l/c/<jeton>/`,
  qui note le clic puis redirige. Le jeton est SIGNÉ et porte l'adresse de
  destination : la redirection ne mène qu'à un lien que la lettre contenait
  (pas de redirection ouverte), et personne ne peut fabriquer un clic au nom
  d'un autre message.
- DÉSINSCRIPTION : le lien de sortie porte l'envoi (`?e=`) ; seul le geste
  confirmé (POST) est compté.
- REBOND, PLAINTE : signalés par le prestataire (webhook Resend, partagé avec
  la prospection). Un rebond définitif rend l'adresse injoignable
  (`Contact.rebond_le`) ; une plainte vaut désinscription.

Une seule écriture pour tout cela : `noter`. Une seule lecture :
`statistiques` — la liste des lettres, la fiche et les automatisations
comptent de la même façon (règle 5).
"""
from __future__ import annotations

import html
import logging
import re
import uuid
from typing import Any
from urllib.parse import urlsplit

from django.core import signing
from django.db import IntegrityError, transaction
from django.db.models import Count, F, QuerySet, Sum
from django.urls import reverse
from django.utils import timezone

from audience.models import Contact

from .gabarit import adresse_publique as _base
from .models import Envoi, StatutEnvoi, Suivi, TypeSuivi

_log = logging.getLogger(__name__)

_SEL_OUVERTURE = "lettre.suivi.ouverture"
_SEL_CLIC = "lettre.suivi.clic"

#: Un lien plus long n'est pas suivi (il reste tel quel dans le message) :
#: la colonne `Suivi.url` le borne, et une adresse de cette taille est
#: presque toujours un lien de pistage d'un tiers.
LONGUEUR_MAX_URL = 2000


# --- Jetons -----------------------------------------------------------------


def jeton_d_ouverture(envoi_id: uuid.UUID | str) -> str:
    return signing.dumps({"e": str(envoi_id)}, salt=_SEL_OUVERTURE)


def jeton_de_clic(envoi_id: uuid.UUID | str, url: str) -> str:
    return signing.dumps({"e": str(envoi_id), "u": url}, salt=_SEL_CLIC, compress=True)


def _lire(jeton: str, sel: str) -> dict[str, Any] | None:
    try:
        charge = signing.loads(jeton, salt=sel)
    except signing.BadSignature:
        return None
    return charge if isinstance(charge, dict) and isinstance(charge.get("e"), str) else None


def lire_l_ouverture(jeton: str) -> str | None:
    """L'envoi désigné par un jeton d'ouverture, ou None s'il est faux."""
    charge = _lire(jeton, _SEL_OUVERTURE)
    return charge["e"] if charge else None


def lire_le_clic(jeton: str) -> tuple[str, str] | None:
    """(envoi, lien) d'un jeton de clic, ou None s'il est faux ou si le lien
    n'est pas une adresse web."""
    charge = _lire(jeton, _SEL_CLIC)
    if charge is None:
        return None
    url = charge.get("u")
    if not isinstance(url, str) or not suivable(url):
        return None
    return charge["e"], url


def suivable(url: str) -> bool:
    """Seules les adresses web absolues sont suivies : `mailto:`, `tel:` et
    les ancres restent tels quels."""
    # En OCTETS : l'index unique de `Suivi` est borné en octets par
    # PostgreSQL, et une adresse accentuée pèse plus que ses caractères.
    if not url or len(url.encode("utf-8")) > LONGUEUR_MAX_URL:
        return False
    try:
        morceaux = urlsplit(url)
    except ValueError:
        return False
    return morceaux.scheme in ("http", "https") and bool(morceaux.netloc)


# --- À l'envoi --------------------------------------------------------------


def lien_d_ouverture(envoi_id: uuid.UUID | str) -> str:
    return _base() + reverse("lettre-ouverture", kwargs={"jeton": jeton_d_ouverture(envoi_id)})


def lien_de_clic(envoi_id: uuid.UUID | str, url: str) -> str:
    return _base() + reverse("lettre-clic", kwargs={"jeton": jeton_de_clic(envoi_id, url)})


#: `nettoyage.nettoyer` (nh3) écrit TOUJOURS ses attributs entre guillemets
#: doubles, entités échappées : c'est la forme que lit cette expression. Un
#: corps qui ne serait pas passé par lui n'est pas envoyé (règle du module
#: `dashboard.lettre`).
_HREF = re.compile(r'(<a\b[^>]*?\bhref=")([^"]*)(")', re.IGNORECASE)


def marquer_les_liens(corps_html: str, envoi_id: uuid.UUID | str) -> str:
    """Le corps, chaque lien web remplacé par son lien de suivi."""

    def remplacer(trouve: re.Match[str]) -> str:
        url = html.unescape(trouve.group(2)).strip()
        if not suivable(url):
            return trouve.group(0)
        return trouve.group(1) + html.escape(lien_de_clic(envoi_id, url)) + trouve.group(3)

    return _HREF.sub(remplacer, corps_html)


# --- Noter ------------------------------------------------------------------


def noter(
    envoi_id: uuid.UUID | str, type_suivi: str, url: str = "", *, cumuler: bool = True
) -> bool:
    """Note un événement sur un envoi. Rend False si l'envoi n'existe pas.

    `cumuler=False` : noté une fois, jamais incrémenté (l'ouverture déduite
    d'un clic ne doit pas gonfler le total des ouvertures).
    """
    maintenant = timezone.now()
    if not Envoi.objects.filter(pk=envoi_id).exists():
        return False
    existant = Suivi.objects.filter(envoi_id=envoi_id, type=type_suivi, url=url)
    if existant.exists():
        if cumuler:
            existant.update(nombre=F("nombre") + 1, dernier_le=maintenant, updated_at=maintenant)
        return True
    try:
        with transaction.atomic():
            Suivi.objects.create(
                envoi_id=envoi_id,
                type=type_suivi,
                url=url,
                premier_le=maintenant,
                dernier_le=maintenant,
            )
    except IntegrityError:
        # Deux chargements simultanés : l'autre a créé la ligne.
        if cumuler:
            existant.update(nombre=F("nombre") + 1, dernier_le=maintenant, updated_at=maintenant)
    return True


def _uuid(brut: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(brut))
    except ValueError:
        return None


def noter_la_desinscription(contact: Contact, envoi_brut: str) -> None:
    """Rattache une désinscription confirmée au message d'où elle vient —
    s'il a bien été adressé à cette personne (le paramètre `e` de l'adresse
    se recopie à la main)."""
    cle = _uuid(envoi_brut)
    if cle is None:
        return
    if Envoi.objects.filter(pk=cle, contact=contact).exists():
        noter(cle, TypeSuivi.DESINSCRIPTION, cumuler=False)


# --- Le prestataire ---------------------------------------------------------


def enregistrer_evenement_resend(payload: dict[str, Any]) -> Suivi | None:
    """Un rebond ou une plainte Resend sur un message de la LETTRE.

    Appelé par le webhook Resend quand l'événement ne désigne aucun message
    de prospection. Défensif comme lui : inconnu ou introuvable rendent None.
    Ouvertures et clics de Resend sont ignorés : la lettre les mesure
    elle-même, et les compter deux fois fausserait les taux.
    """
    from prospection.webhooks import nature_du_rebond_resend  # noqa: PLC0415

    if not isinstance(payload, dict):
        return None
    nom = str(payload.get("type", "")).strip().lower()
    if nom not in ("email.bounced", "email.complained"):
        return None
    donnee = payload.get("data")
    if not isinstance(donnee, dict):
        return None
    identifiant = str(donnee.get("email_id") or donnee.get("id") or "").strip().strip("<>")
    if not identifiant:
        return None
    envoi = (
        Envoi.objects.select_related("contact")
        .filter(message_id__in=(identifiant, f"<{identifiant}>"))
        .first()
    )
    if envoi is None:
        return None
    maintenant = timezone.now()
    if nom == "email.bounced":
        # Seul le rebond DÉFINITIF compte : un rebond transitoire ou
        # indéterminé laisse l'adresse recevoir la suite, il ne peut donc ni
        # figurer parmi les « adresses en rebond », ni retrancher le message
        # des délivrés.
        if nature_du_rebond_resend(donnee) != "definitif":
            return None
        noter(envoi.pk, TypeSuivi.REBOND, cumuler=False)
        Contact.objects.filter(pk=envoi.contact_id, rebond_le__isnull=True).update(
            rebond_le=maintenant, updated_at=maintenant
        )
    elif nom == "email.complained":
        noter(envoi.pk, TypeSuivi.PLAINTE, cumuler=False)
        with transaction.atomic():
            contact = Contact.objects.select_for_update().get(pk=envoi.contact_id)
            contact.desinscrire(maintenant)
    else:
        return None
    return Suivi.objects.filter(envoi=envoi, type__in=[TypeSuivi.REBOND, TypeSuivi.PLAINTE]).first()


# --- Lire -------------------------------------------------------------------


def _taux(partie: int, base: int) -> float | None:
    return round(100 * partie / base, 1) if base else None


def statistiques(envois: QuerySet[Envoi]) -> dict[str, Any]:
    """Les chiffres d'un ensemble d'envois (une lettre, une étape…).

    Les taux se rapportent aux messages DÉLIVRÉS (partis, moins les rebonds),
    comme chez les outils d'envoi courants. `None` quand rien n'est parti :
    un taux sur zéro message n'est pas 0 %.
    """
    envoyes = envois.filter(statut=StatutEnvoi.ENVOYE).count()
    lignes = {
        ligne["type"]: ligne
        for ligne in Suivi.objects.filter(envoi__in=envois)
        .values("type")
        .annotate(total=Sum("nombre"), personnes=Count("envoi", distinct=True))
    }

    def personnes(type_suivi: str) -> int:
        return int(lignes.get(type_suivi, {}).get("personnes") or 0)

    def total(type_suivi: str) -> int:
        return int(lignes.get(type_suivi, {}).get("total") or 0)

    rebonds = personnes(TypeSuivi.REBOND)
    delivres = max(envoyes - rebonds, 0)
    ouvertures = personnes(TypeSuivi.OUVERTURE)
    clics = personnes(TypeSuivi.CLIC)
    return {
        "envoyes": envoyes,
        "delivres": delivres,
        "ouvertures_uniques": ouvertures,
        "ouvertures": total(TypeSuivi.OUVERTURE),
        "taux_ouverture": _taux(ouvertures, delivres),
        "clics_uniques": clics,
        "clics": total(TypeSuivi.CLIC),
        "taux_clic": _taux(clics, delivres),
        "desinscriptions": personnes(TypeSuivi.DESINSCRIPTION),
        "taux_desinscription": _taux(personnes(TypeSuivi.DESINSCRIPTION), delivres),
        "rebonds": rebonds,
        "plaintes": personnes(TypeSuivi.PLAINTE),
    }


#: Au-delà, la liste des personnes d'un lien est tronquée (le total reste juste).
PERSONNES_MAX = 500


def detail(envois: QuerySet[Envoi]) -> dict[str, Any]:
    """Qui a cliqué sur quel lien, et qui est parti ou a rebondi."""
    liens: dict[str, dict[str, Any]] = {}
    clics = (
        Suivi.objects.filter(envoi__in=envois, type=TypeSuivi.CLIC)
        .select_related("envoi__contact")
        .order_by("url", "premier_le")
    )
    for suivi in clics.iterator():
        lien = liens.setdefault(
            suivi.url, {"url": suivi.url, "clics": 0, "clics_uniques": 0, "personnes": []}
        )
        lien["clics"] += suivi.nombre
        # Une ligne par (envoi, lien) : une ligne = une personne.
        lien["clics_uniques"] += 1
        if len(lien["personnes"]) < PERSONNES_MAX:
            lien["personnes"].append(
                {
                    "email": suivi.envoi.contact.email,
                    "clics": suivi.nombre,
                    "premier_le": suivi.premier_le.isoformat(),
                }
            )

    def qui(type_suivi: str) -> list[dict[str, str]]:
        return [
            {"email": s.envoi.contact.email, "le": s.premier_le.isoformat()}
            for s in Suivi.objects.filter(envoi__in=envois, type=type_suivi)
            .select_related("envoi__contact")
            .order_by("premier_le")[:PERSONNES_MAX]
        ]

    return {
        "liens": sorted(liens.values(), key=lambda lien: (-lien["clics_uniques"], lien["url"])),
        "desinscriptions": qui(TypeSuivi.DESINSCRIPTION),
        "rebonds": qui(TypeSuivi.REBOND),
        "plaintes": qui(TypeSuivi.PLAINTE),
    }

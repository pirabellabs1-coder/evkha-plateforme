"""L'audience du site, pour la gérante : qui a pris quelle ressource, qui
est inscrit à la lettre — à l'écran et en fichier pour un tableur.

Ces réponses portent des adresses e-mail : ni cache, ni copie. La protection
est celle de tout `/api/dashboard/` (le jeton de l'administration).
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re
import uuid
from datetime import datetime
from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import Count, Prefetch
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from audience.adresses import empreinte, lire_les_adresses
from audience.models import Contact, Demande, Opposition, Origine, Tag, destinataires_q
from catalog.suivi import cellule_sure

_log = logging.getLogger(__name__)

_LIBELLES = dict(Origine.choices)


def _sans_cache(reponse: HttpResponse) -> HttpResponse:
    reponse["Cache-Control"] = "no-store"
    return reponse


def _contacts() -> list[Contact]:
    return list(
        Contact.objects.prefetch_related(
            Prefetch("demandes", queryset=Demande.objects.order_by("created_at")),
            "tags",
        )
    )


def _vue(contact: Contact) -> dict[str, Any]:
    demandes = list(contact.demandes.all())
    origines = list(dict.fromkeys(d.origine for d in demandes))
    return {
        "id": str(contact.id),
        "email": contact.email,
        "premiere_demande_le": contact.created_at.isoformat(),
        "derniere_demande_le": (
            demandes[-1].created_at.isoformat() if demandes else contact.created_at.isoformat()
        ),
        "demandes": [_LIBELLES.get(o, o) for o in origines],
        "provenances": [d.provenance for d in demandes if d.provenance],
        "inscrit_a_la_lettre": contact.inscrit_a_la_lettre,
        "lettre_le": contact.lettre_le.isoformat() if contact.lettre_le else None,
        "desinscrit_le": contact.desinscrit_le.isoformat() if contact.desinscrit_le else None,
        "rebond_le": contact.rebond_le.isoformat() if contact.rebond_le else None,
        "tags": [{"id": str(t.id), "nom": t.nom} for t in contact.tags.all()],
    }


@require_http_methods(["GET"])
def liste(request: HttpRequest) -> HttpResponse:
    contacts = [_vue(c) for c in _contacts()]
    return _sans_cache(
        JsonResponse(
            {
                "contacts": contacts,
                "total": len(contacts),
                "inscrits_a_la_lettre": sum(1 for c in contacts if c["inscrit_a_la_lettre"]),
            }
        )
    )


_COLONNES = [
    "Adresse e-mail",
    "Tags",
    "Ressources et inscriptions",
    "Inscrit à la newsletter",
    "Inscription à la newsletter le",
    "Provenance (ajout par l'administration)",
    "Première demande",
    "Dernière demande",
]


def _jour(valeur: str | None) -> str:
    """La date à l'heure de Paris : une demande faite à 00:30 n'est pas de la
    veille (même choix que `catalog.suivi`)."""
    if not valeur:
        return ""
    return timezone.localtime(datetime.fromisoformat(valeur)).date().isoformat()


@require_http_methods(["GET"])
def liste_csv(request: HttpRequest) -> HttpResponse:
    """UTF-8 avec indicateur d'ordre des octets et `;` : ce qu'un Excel réglé
    en français ouvre sans retouche (même choix que `catalog.suivi.en_csv`).
    Chaque cellule passe par `cellule_sure` : une adresse commençant par `=`
    ne devient pas une formule.

    `?lettre=1` : les SEULS inscrits à la lettre — le fichier à importer dans
    l'outil d'envoi. Sans lui, l'export complet, téléchargeurs compris, qui
    n'ont pas consenti à recevoir la lettre."""
    seulement_la_lettre = request.GET.get("lettre") == "1"
    tampon = io.StringIO()
    ecrivain = csv.writer(tampon, delimiter=";", lineterminator="\r\n")
    ecrivain.writerow(_COLONNES)
    contacts = [_vue(c) for c in _contacts()]
    if seulement_la_lettre:
        contacts = [c for c in contacts if c["inscrit_a_la_lettre"]]
    for c in contacts:
        ecrivain.writerow(
            [
                cellule_sure(c["email"]),
                cellule_sure(", ".join(t["nom"] for t in c["tags"])),
                cellule_sure(", ".join(c["demandes"])),
                "oui" if c["inscrit_a_la_lettre"] else "non",
                _jour(c["lettre_le"]),
                cellule_sure(" ; ".join(c["provenances"])),
                _jour(c["premiere_demande_le"]),
                _jour(c["derniere_demande_le"]),
            ]
        )
    reponse = HttpResponse(
        ("﻿" + tampon.getvalue()).encode("utf-8"),
        content_type="text/csv; charset=utf-8",
    )
    nom = "newsletter-evkha-inscrits.csv" if seulement_la_lettre else "audience-evkha.csv"
    reponse["Content-Disposition"] = f'attachment; filename="{nom}"'
    _log.info("Audience exportée (%d contacts).", len(contacts))
    return _sans_cache(reponse)


@csrf_exempt
@require_http_methods(["POST"])
def desinscrire(request: HttpRequest, contact_id: str) -> HttpResponse:
    """Retire un contact de la lettre (à sa demande, transmise à la gérante).
    L'historique des demandes reste : il ne s'efface pas."""
    contact = Contact.objects.filter(pk=contact_id).first() if _uuid(contact_id) else None
    if contact is None:
        return JsonResponse({"erreur": "Contact introuvable.", "code": "introuvable"}, status=404)
    contact.desinscrire(timezone.now())
    return _sans_cache(JsonResponse({"contact": _vue(contact)}))


# --- Tags -------------------------------------------------------------------

_CONTROLES = re.compile(r"[\x00-\x1f\x7f]+")
NOM_MAX = 60
#: Au-delà, la gérante a sans doute collé autre chose qu'une liste de tags.
TAGS_MAX = 200


def _corps(request: HttpRequest) -> dict[str, Any]:
    try:
        charge = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
        return {}
    return charge if isinstance(charge, dict) else {}


def _refus(message: str, code: str, statut: int = 400) -> HttpResponse:
    return JsonResponse({"erreur": message, "code": code}, status=statut)


def nom_de_tag(brut: object) -> str:
    """Un nom propre : une ligne, sans espaces doublés, borné."""
    if not isinstance(brut, str):
        return ""
    return " ".join(_CONTROLES.sub(" ", brut).split())[:NOM_MAX]


def tags_nommes(noms: list[str]) -> list[Tag]:
    """Les tags de ces noms, créés s'ils n'existent pas. La casse ne sépare
    pas deux tags : « Formation » retrouve « formation »."""
    trouves: dict[str, Tag] = {}
    for nom in noms:
        propre = nom_de_tag(nom)
        if not propre or propre.lower() in trouves:
            continue
        existant = Tag.objects.filter(nom__iexact=propre).first()
        if existant is None:
            try:
                with transaction.atomic():
                    existant = Tag.objects.create(nom=propre)
            except IntegrityError:
                existant = Tag.objects.get(nom__iexact=propre)
        trouves[propre.lower()] = existant
    return list(trouves.values())


def _vue_tag(cible: Tag, contacts: int = 0, inscrits: int = 0) -> dict[str, Any]:
    return {"id": str(cible.id), "nom": cible.nom, "contacts": contacts, "inscrits": inscrits}


def _tags_comptes() -> list[dict[str, Any]]:
    """Chaque tag avec ses contacts, et ceux qui recevraient une lettre."""
    inscrits = dict(
        Tag.objects.filter(contacts__in=Contact.objects.filter(destinataires_q()))
        .annotate(n=Count("contacts", distinct=True))
        .values_list("pk", "n")
    )
    return [
        _vue_tag(t, t.n_contacts, inscrits.get(t.pk, 0))
        for t in Tag.objects.annotate(n_contacts=Count("contacts", distinct=True)).order_by("nom")
    ]


@csrf_exempt
@require_http_methods(["GET", "POST"])
def tags(request: HttpRequest) -> HttpResponse:
    """GET : les tags, avec leurs contacts et leurs inscrits joignables.
    POST `{"nom"}` : en crée un (ou rend celui qui porte déjà ce nom)."""
    if request.method == "POST":
        nom = nom_de_tag(_corps(request).get("nom"))
        if not nom:
            return _refus("Donnez un nom au tag.", "nom_manquant")
        if Tag.objects.count() >= TAGS_MAX and not Tag.objects.filter(nom__iexact=nom).exists():
            return _refus(f"{TAGS_MAX} tags au plus.", "trop_de_tags")
        (cree,) = tags_nommes([nom])
        return JsonResponse(_vue_tag(cree), status=201)
    return _sans_cache(JsonResponse({"tags": _tags_comptes()}))


@csrf_exempt
@require_http_methods(["PUT", "DELETE"])
def tag(request: HttpRequest, tag_id: str) -> HttpResponse:
    """PUT `{"nom"}` : renomme. DELETE : supprime le tag — les contacts
    restent, ils perdent seulement cette étiquette."""
    cible = Tag.objects.filter(pk=tag_id).first() if _uuid(tag_id) else None
    if cible is None:
        return _refus("Tag introuvable.", "introuvable", 404)
    if request.method == "DELETE":
        # Une lettre sans tag part à TOUTE la liste : supprimer le tag d'une
        # lettre pas encore partie l'élargirait en silence.
        from lettre.models import StatutLettre  # noqa: PLC0415 — `lettre` importe `audience`

        engagees = list(
            cible.lettres.filter(
                statut__in=[StatutLettre.BROUILLON, StatutLettre.PROGRAMMEE, StatutLettre.EN_COURS]
            ).values_list("objet", flat=True)[:5]
        )
        if engagees:
            return _refus(
                "Ce tag est visé par une newsletter pas encore partie ("
                + ", ".join(f"« {o} »" for o in engagees)
                + ") : retirez-le de la newsletter d'abord.",
                "tag_vise",
                409,
            )
        cible.delete()
        return JsonResponse({"supprime": True})
    nom = nom_de_tag(_corps(request).get("nom"))
    if not nom:
        return _refus("Donnez un nom au tag.", "nom_manquant")
    if Tag.objects.filter(nom__iexact=nom).exclude(pk=cible.pk).exists():
        return _refus("Un autre tag porte déjà ce nom.", "nom_pris", 409)
    cible.nom = nom
    cible.save(update_fields=["nom", "updated_at"])
    return JsonResponse(_vue_tag(cible))


@csrf_exempt
@require_http_methods(["POST"])
def tag_adresses(request: HttpRequest, tag_id: str) -> HttpResponse:
    """`{"texte", "retirer": false}` : pose (ou retire) ce tag sur les
    contacts dont l'adresse figure dans le texte collé. N'inscrit personne :
    une adresse inconnue est seulement comptée."""
    cible = Tag.objects.filter(pk=tag_id).first() if _uuid(tag_id) else None
    if cible is None:
        return _refus("Tag introuvable.", "introuvable", 404)
    charge = _corps(request)
    texte = charge.get("texte")
    if not isinstance(texte, str) or "@" not in texte:
        return _refus("Collez au moins une adresse e-mail.", "aucune_adresse")
    lecture = lire_les_adresses(texte)
    contacts = list(Contact.objects.filter(email__in=lecture.valides))
    if charge.get("retirer") is True:
        cible.contacts.remove(*contacts)
    else:
        cible.contacts.add(*contacts)
    connues = {c.email for c in contacts}
    return JsonResponse(
        {
            "contacts": len(contacts),
            "inconnues": len([a for a in lecture.valides if a not in connues]),
            "invalides_total": len(lecture.invalides),
        }
    )


@csrf_exempt
@require_http_methods(["PUT"])
def contact_tags(request: HttpRequest, contact_id: str) -> HttpResponse:
    """`{"tags": ["<id>", …]}` : les tags de ce contact, en entier."""
    contact = Contact.objects.filter(pk=contact_id).first() if _uuid(contact_id) else None
    if contact is None:
        return _refus("Contact introuvable.", "introuvable", 404)
    brut = _corps(request).get("tags")
    if not isinstance(brut, list) or not all(isinstance(t, str) and _uuid(t) for t in brut):
        return _refus("Liste de tags illisible.", "tags_invalides")
    choisis = list(Tag.objects.filter(pk__in=brut))
    if len(choisis) != len(set(brut)):
        return _refus("Un de ces tags n'existe plus.", "tag_introuvable", 409)
    contact.tags.set(choisis)
    relu = Contact.objects.prefetch_related("demandes", "tags").get(pk=contact.pk)
    return _sans_cache(JsonResponse({"contact": _vue(relu)}))



@csrf_exempt
@require_http_methods(["POST"])
def supprimer(request: HttpRequest, contact_id: str) -> HttpResponse:
    """Efface un contact ET ses demandes, à sa demande (RGPD, art. 17).
    Irréversible : l'écran demande confirmation. Rien n'est journalisé de
    l'adresse."""
    contact = Contact.objects.filter(pk=contact_id).first() if _uuid(contact_id) else None
    if contact is None:
        return JsonResponse({"erreur": "Contact introuvable.", "code": "introuvable"}, status=404)
    with transaction.atomic():
        Opposition.objects.get_or_create(empreinte=empreinte(contact.email))
        contact.delete()
    _log.info("Contact de l'audience effacé à sa demande.")
    return _sans_cache(JsonResponse({"supprime": True}))


def _uuid(valeur: str) -> bool:
    try:
        uuid.UUID(valeur)
    except ValueError:
        return False
    return True

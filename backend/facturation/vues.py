"""Les factures vues de trois endroits : le client (lien signé et espace
client), et l'administration (réglages, liste, émission, renvoi).

L'administration passe par `/api/dashboard/` (jeton de l'administration) ;
l'espace client par le décorateur `espace` (cloisonnement par organisation) ;
le lien du courriel par un jeton signé, valable un an.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from organisations.models import Encaissement, MembreOrganisation, Organisation
from organisations.vues_espace import espace

from . import services
from .models import Facture, RegimeTva


def _pdf(facture: Facture) -> HttpResponse:
    reponse = HttpResponse(services.pdf_de(facture), content_type="application/pdf")
    reponse["Content-Disposition"] = f'inline; filename="Facture-{facture.numero}.pdf"'
    reponse["Cache-Control"] = "private, no-store"
    reponse["X-Robots-Tag"] = "noindex"
    reponse["Referrer-Policy"] = "no-referrer"
    return reponse


def _vue(f: Facture) -> dict[str, Any]:
    return {
        "id": str(f.id),
        "numero": f.numero,
        "emise_le": f.emise_le.isoformat(),
        "client": f.client.get("nom", ""),
        "email": f.client.get("email", ""),
        "designation": (f.lignes[0] or {}).get("designation", "") if f.lignes else "",
        "total_ttc_cents": f.total_ttc_cents,
        "total_tva_cents": f.total_tva_cents,
        "devise": f.devise,
        "envoyee_le": f.envoyee_le and f.envoyee_le.isoformat(),
        "erreur_envoi": f.erreur_envoi,
    }


def _uuid(brut: str) -> bool:
    try:
        uuid.UUID(str(brut))
    except ValueError:
        return False
    return True


# --- Public : le lien du courriel -------------------------------------------


@require_http_methods(["GET"])
def facture_publique(request: HttpRequest, jeton: str, nom: str = "") -> HttpResponse:
    facture = services.facture_du_jeton(jeton)
    if facture is None:
        return HttpResponse("Lien de facture invalide ou expiré.", status=404)
    return _pdf(facture)


# --- Espace client ----------------------------------------------------------


@require_http_methods(["GET"])
@espace("consulter_livrables")
def factures_espace(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    return JsonResponse(
        {"factures": [_vue(f) for f in Facture.objects.filter(organisation=organisation)]}
    )


@require_http_methods(["GET"])
@espace("consulter_livrables")
def facture_espace_pdf(
    request: HttpRequest,
    membre: MembreOrganisation,
    organisation: Organisation,
    facture_id: str,
) -> HttpResponse:
    facture = (
        Facture.objects.filter(pk=facture_id, organisation=organisation).first()
        if _uuid(facture_id)
        else None
    )
    if facture is None:
        return JsonResponse({"erreur": "Facture introuvable.", "code": "introuvable"}, status=404)
    return _pdf(facture)


# --- Administration ---------------------------------------------------------

#: Les longueurs des champs de `ReglagesFacturation` (le reste : texte libre).
_LIMITES = {"raison_sociale": 200, "forme_juridique": 120, "siret": 20, "rcs": 120,
            "numero_tva": 20, "email": 254}
_CHAMPS_TEXTE = ("raison_sociale", "forme_juridique", "adresse", "siret", "rcs", "numero_tva",
                 "email", "mentions")


def _vue_reglages() -> dict[str, Any]:
    r = services.reglages()
    return {
        **{c: getattr(r, c) for c in _CHAMPS_TEXTE},
        "regime_etudes": r.regime_etudes,
        "regime_formations": r.regime_formations,
        "active": r.active,
        "active_le": r.active_le and r.active_le.isoformat(),
        "manques": services.manques(r),
        "regimes": [{"valeur": v, "libelle": nom} for v, nom in RegimeTva.choices],
    }


def _corps(request: HttpRequest) -> dict[str, Any]:
    try:
        charge = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return charge if isinstance(charge, dict) else {}


@csrf_exempt
@require_http_methods(["GET", "PUT"])
def reglages(request: HttpRequest) -> HttpResponse:
    """GET : les réglages et ce qui manque. PUT : les modifier ; `active`
    n'est accepté à vrai que si rien ne manque."""
    if request.method == "GET":
        return JsonResponse(_vue_reglages())
    r = services.reglages()
    charge = _corps(request)
    for champ in _CHAMPS_TEXTE:
        if isinstance(charge.get(champ), str):
            setattr(r, champ, charge[champ].strip()[: _LIMITES.get(champ, 4000)])
    for champ in ("regime_etudes", "regime_formations"):
        valeur = charge.get(champ)
        if valeur in (*RegimeTva.values, ""):
            setattr(r, champ, valeur)
    if charge.get("active") is True:
        manque = services.manques(r)
        if manque:
            return JsonResponse(
                {"erreur": "À compléter avant d'activer : " + ", ".join(manque) + ".",
                 "code": "reglages_incomplets"},
                status=409,
            )
        if not r.active:
            r.active_le = timezone.now()
        r.active = True
    elif charge.get("active") is False:
        r.active = False
    r.save()
    return JsonResponse(_vue_reglages())


@require_http_methods(["GET"])
def factures_admin(request: HttpRequest) -> HttpResponse:
    """Les factures émises, et les paiements qui n'en ont pas encore."""
    sans = (
        Encaissement.objects.filter(facture__isnull=True)
        .select_related("organisation")
        .order_by("-paye_le")[:100]
    )
    return JsonResponse({
        "factures": [_vue(f) for f in Facture.objects.all()[:500]],
        "sans_facture": [
            {
                "id": str(e.id),
                "client": e.organisation.raison_sociale,
                "objet": getattr(services.ce_qui_a_ete_vendu(e), "designation", e.formule_code),
                "montant_cents": e.montant_cents,
                "devise": e.devise,
                "paye_le": e.paye_le.isoformat(),
            }
            for e in sans
        ],
        "reglages_actifs": services.reglages().active,
    })


@require_http_methods(["GET"])
def facture_admin_pdf(request: HttpRequest, facture_id: str) -> HttpResponse:
    facture = Facture.objects.filter(pk=facture_id).first() if _uuid(facture_id) else None
    if facture is None:
        return JsonResponse({"erreur": "Facture introuvable."}, status=404)
    return _pdf(facture)


@csrf_exempt
@require_http_methods(["POST"])
def emettre_admin(request: HttpRequest, encaissement_id: str) -> HttpResponse:
    """Émet (et envoie) la facture d'un paiement qui n'en a pas."""
    encaissement = (
        Encaissement.objects.filter(pk=encaissement_id).first() if _uuid(encaissement_id) else None
    )
    if encaissement is None:
        return JsonResponse({"erreur": "Paiement introuvable."}, status=404)
    try:
        facture = services.emettre(encaissement, forcer=_corps(request).get("forcer") is True)
    except services.FacturationInactive as exc:
        return JsonResponse({"erreur": str(exc), "code": "facturation_inactive"}, status=409)
    except services.EmissionRefusee as exc:
        return JsonResponse({"erreur": str(exc), "code": exc.code}, status=409)
    if _corps(request).get("envoyer") is not False and facture.envoyee_le is None:
        services.envoyer(facture)
        facture.refresh_from_db()
    return JsonResponse(_vue(facture), status=201)


@csrf_exempt
@require_http_methods(["POST"])
def renvoyer_admin(request: HttpRequest, facture_id: str) -> HttpResponse:
    facture = Facture.objects.filter(pk=facture_id).first() if _uuid(facture_id) else None
    if facture is None:
        return JsonResponse({"erreur": "Facture introuvable."}, status=404)
    services.envoyer(facture, renvoi=True)
    facture.refresh_from_db()
    return JsonResponse(_vue(facture))

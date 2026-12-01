"""Les deux points d'entrée PUBLICS de la prospection.

Ni l'un ni l'autre ne passe par le jeton admin : Brevo et les destinataires ne
l'ont pas. Le webhook est authentifié par un secret partagé (comme les autres
webhooks du projet) ; la désinscription par un jeton opaque propre au prospect.

Montés sous `/webhooks/brevo/` et `/p/desinscription/<jeton>/` (hors `/api/`),
à côté des webhooks Systeme/Tally/Stripe.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils.html import escape
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from lettre import suivi as suivi_de_la_lettre

from integrations.models import IntegrationProvider
from integrations.views import _extract_token
from integrations.webhooks import is_webhook_authorized, record_webhook_event, stable_payload_hash

from . import services
from .models import Prospect
from .webhooks import enregistrer_evenement_brevo, enregistrer_evenement_resend


def _evenements_du_corps(parse: Any) -> list[dict[str, Any]]:
    """Brevo poste soit un événement, soit un lot : on rend toujours une liste."""
    if isinstance(parse, list):
        return [e for e in parse if isinstance(e, dict)]
    if isinstance(parse, dict):
        lot = parse.get("events")
        if isinstance(lot, list):
            return [e for e in lot if isinstance(e, dict)]
        return [parse]
    return []


@csrf_exempt
@require_http_methods(["POST"])
def webhook_brevo(request: HttpRequest) -> JsonResponse:
    """Reçoit les événements d'e-mail Brevo et les trace en `Evenement`."""
    if not is_webhook_authorized(IntegrationProvider.BREVO, _extract_token(request)):
        return JsonResponse({"accepted": False, "error": "unauthorized"}, status=401)
    try:
        parse = json.loads(request.body.decode("utf-8") or "null")
    except (json.JSONDecodeError, ValueError) as exc:
        return JsonResponse({"accepted": False, "error": str(exc)}, status=400)

    evenements = _evenements_du_corps(parse)
    # Trace d'audit du POST entier (dédoublonné), comme les autres webhooks.
    charge_audit = parse if isinstance(parse, dict) else {"events": evenements}
    record_webhook_event(
        provider=IntegrationProvider.BREVO,
        event_id=f"brevo:{stable_payload_hash(charge_audit)}",
        payload=charge_audit,
    )
    traces = sum(1 for e in evenements if enregistrer_evenement_brevo(e) is not None)
    return JsonResponse({"accepted": True, "traces": traces, "recus": len(evenements)}, status=202)


def _signature_svix_valide(request: HttpRequest, corps_brut: bytes) -> bool:
    """Vérifie la signature Svix d'un webhook Resend (son mécanisme natif).

    Fail-open tant que `RESEND_WEBHOOK_SECRET` n'est pas posé (dev/CI, et mise
    en route immédiate), fail-closed ensuite — même règle que les autres
    webhooks du projet. Le secret (`whsec_…`) est celui que Resend affiche à la
    création du webhook : il se colle dans Coolify, il ne transite jamais par le
    code ni par une URL.
    """
    secret = str(getattr(settings, "RESEND_WEBHOOK_SECRET", "") or "")
    if not secret:
        return True
    svix_id = request.headers.get("svix-id", "")
    svix_ts = request.headers.get("svix-timestamp", "")
    svix_sig = request.headers.get("svix-signature", "")
    if not (svix_id and svix_ts and svix_sig):
        return False
    try:
        cle = base64.b64decode(secret.split("_", 1)[1] if "_" in secret else secret)
    except (ValueError, IndexError):
        return False
    signe = f"{svix_id}.{svix_ts}.{corps_brut.decode('utf-8')}".encode()
    attendue = base64.b64encode(hmac.new(cle, signe, hashlib.sha256).digest()).decode()
    # L'en-tête porte une liste « v1,<sig> v1,<sig> » : on accepte si l'une colle.
    for morceau in svix_sig.split():
        _, _, sig = morceau.partition(",")
        if sig and hmac.compare_digest(sig, attendue):
            return True
    return False


def _evenements_resend(parse: Any) -> list[dict[str, Any]]:
    if isinstance(parse, list):
        return [e for e in parse if isinstance(e, dict)]
    return [parse] if isinstance(parse, dict) else []


@csrf_exempt
@require_http_methods(["POST"])
def webhook_resend(request: HttpRequest) -> JsonResponse:
    """Reçoit les événements d'e-mail Resend (le fournisseur actif) et les trace."""
    if not _signature_svix_valide(request, request.body):
        return JsonResponse({"accepted": False, "error": "signature"}, status=401)
    try:
        parse = json.loads(request.body.decode("utf-8") or "null")
    except (json.JSONDecodeError, ValueError) as exc:
        return JsonResponse({"accepted": False, "error": str(exc)}, status=400)
    evenements = _evenements_resend(parse)
    charge_audit = parse if isinstance(parse, dict) else {"events": evenements}
    record_webhook_event(
        provider=IntegrationProvider.RESEND,
        event_id=f"resend:{stable_payload_hash(charge_audit)}",
        payload=charge_audit,
    )
    # Resend n'a qu'UN point d'arrivée pour tout le compte : un événement qui
    # ne désigne aucun message de prospection peut venir de la lettre.
    traces = sum(
        1
        for e in evenements
        if enregistrer_evenement_resend(e) is not None
        or suivi_de_la_lettre.enregistrer_evenement_resend(e) is not None
    )
    return JsonResponse({"accepted": True, "traces": traces, "recus": len(evenements)}, status=202)


_PAGE = (
    "<!doctype html><html lang=fr><head><meta charset=utf-8>"
    "<meta name=viewport content='width=device-width, initial-scale=1'>"
    "<title>Désinscription</title></head>"
    "<body style='font-family:system-ui,sans-serif;max-width:40rem;margin:4rem auto;"
    "padding:0 1rem;line-height:1.6'>{corps}</body></html>"
)


def _page(corps_html: str, status: int = 200) -> HttpResponse:
    return HttpResponse(_PAGE.format(corps=corps_html), status=status, content_type="text/html")


_BOUTON = (
    "display:inline-block;padding:.7rem 1.4rem;border:0;border-radius:8px;"
    "background:#1a1a1a;color:#fff;font:inherit;font-weight:600;cursor:pointer"
)


@csrf_exempt
@require_http_methods(["GET", "POST"])
def desinscription(request: HttpRequest, jeton: str) -> HttpResponse:
    """Lien public de désinscription : la page DEMANDE, le bouton EXÉCUTE.

    Audit du 19/11/2026 : la désinscription partait dès la visite du lien (GET).
    Or les passerelles de messagerie d'entreprise — et les antivirus, les
    aperçus de lien — VISITENT les liens d'un e-mail à sa réception, pour les
    analyser. Un prospect était donc désinscrit sans avoir rien fait, parfois
    avant d'avoir lu le message. Un GET est une lecture : il n'écrit rien.

    - GET : une page qui nomme le destinataire et porte un bouton de
      confirmation ;
    - POST : la désinscription elle-même — le bouton de la page. (C'est aussi
      la forme qu'attend le « one-click » des messageries, RFC 8058 ; mais
      l'envoi ne pose AUJOURD'HUI aucun en-tête `List-Unsubscribe` : rien
      d'autre que ce bouton ne poste ici.)

    Le routeur contraint `jeton` à un UUID (`<uuid:…>`), donc un lien mal formé
    rend un 404 propre avant d'entrer ici. Jeton inconnu : page polie. Déjà
    désinscrit : on le dit sans se plaindre (idempotent). La confidentialité
    tient : le jeton ne porte aucune donnée personnelle, et la page n'en montre
    aucune au-delà de la raison sociale du destinataire lui-même.

    Pas de jeton CSRF : la page est publique, sans session ni cookie — il n'y a
    aucune autorité ambiante qu'un site tiers pourrait détourner, et le jeton
    opaque du lien est déjà le secret qui autorise l'acte.
    """
    prospect = Prospect.objects.filter(jeton_desinscription=jeton).first()
    if prospect is None:
        return _page(
            "<h1>Lien introuvable</h1><p>Ce lien de désinscription n'est plus valide. "
            "Si vous recevez encore nos messages, répondez simplement « STOP ».</p>",
            status=404,
        )
    nom = escape(prospect.raison_sociale)
    if request.method == "POST":
        services.desinscrire(prospect)
        return _page(
            f"<h1>Vous êtes désinscrit·e</h1><p>{nom} ne recevra plus de message de notre "
            "part. Aucune autre démarche n'est nécessaire. Merci.</p>"
        )
    if prospect.consentement_retire:
        return _page(
            f"<h1>Vous êtes déjà désinscrit·e</h1><p>{nom} ne reçoit plus de message de "
            "notre part. Aucune autre démarche n'est nécessaire.</p>"
        )
    return _page(
        "<h1>Confirmez votre désinscription</h1>"
        f"<p>{nom} ne recevra plus aucun message de prospection de notre part.</p>"
        "<form method='post'>"
        f"<button type='submit' style='{_BOUTON}'>Confirmer ma désinscription</button>"
        "</form>"
        "<p style='color:#666;font-size:.9rem'>Tant que vous n'avez pas confirmé, rien "
        "n'est modifié.</p>"
    )

"""Le lien « ne plus recevoir ces propositions » des courriels de `orders.suites`.

Monté hors `/api/` (`/s/arret/<jeton>/`), comme la désinscription de la
newsletter, et sur le même principe : la page DEMANDE, le bouton (POST)
EXÉCUTE. Un GET qui refuserait tout d'office serait déclenché par les
antivirus de messagerie qui ouvrent chaque lien d'un courriel.
"""
from __future__ import annotations

from uuid import UUID

from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from lettre.vues_publiques import _formulaire, _introuvable, _page

from .models import RefusDesSuggestions, SuiteProposee


@csrf_exempt
@require_http_methods(["GET", "POST"])
def arret(request: HttpRequest, jeton: UUID) -> HttpResponse:
    from audience.adresses import adresse_normalisee, empreinte  # noqa: PLC0415

    suite = SuiteProposee.objects.filter(jeton=jeton).first()
    adresse = adresse_normalisee(suite.destinataire) if suite is not None else None
    if suite is None or adresse is None:
        return _introuvable()
    if request.method == "POST":
        RefusDesSuggestions.objects.get_or_create(empreinte=empreinte(adresse))
        return _page(
            "C'est noté",
            "<h1>C'est noté</h1><p>Vous ne recevrez plus de proposition de "
            "livrable de la part d'EVKHA. Vos documents et votre espace ne "
            "changent pas.</p>",
        )
    return _page(
        "Ne plus recevoir ces propositions",
        "<h1>Ne plus recevoir ces propositions ?</h1><p>EVKHA ne vous "
        "proposera plus le livrable suivant après une livraison.</p>"
        + _formulaire("Ne plus recevoir ces propositions")
        + "<p style='color:#666;font-size:.9rem'>Tant que vous n'avez pas "
        "confirmé, rien n'est modifié.</p>",
    )

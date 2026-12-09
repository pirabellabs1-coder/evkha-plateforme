from __future__ import annotations

import logging

from celery import shared_task

from organisations.models import Encaissement

from . import services

_log = logging.getLogger(__name__)


def _incident(encaissement: Encaissement, motif: str) -> None:
    from monitoring.models import IncidentSeverity, OperationalIncident  # noqa: PLC0415

    OperationalIncident.objects.create(
        title=f"Facture non émise ({encaissement.organisation.raison_sociale})"[:200],
        severity=IncidentSeverity.MEDIUM,
        details={
            "type": "facture_non_emise",
            "encaissement": str(encaissement.pk),
            "motif": motif,
            "a_faire": "Transactions › Paiements sans facture : facturer ce paiement.",
        },
    )


@shared_task(name="facturation.facturer")  # type: ignore[untyped-decorator]
def facturer(encaissement_id: str) -> str:
    """Émet puis envoie la facture d'un encaissement. Facturation inactive :
    rien n'est émis (le paiement reste dans « sans facture » de l'écran)."""
    encaissement = Encaissement.objects.filter(pk=encaissement_id).first()
    if encaissement is None:
        return "encaissement introuvable"
    try:
        facture = services.emettre(encaissement)
    except services.FacturationInactive:
        return "facturation inactive"
    except services.EmissionRefusee as exc:
        _incident(encaissement, str(exc))
        return exc.code
    except Exception as exc:  # noqa: BLE001 — une facture qui manque se VOIT
        _log.exception("Facture de l'encaissement %s non émise", encaissement_id)
        _incident(encaissement, f"{type(exc).__name__} : {exc}")
        return "echec"
    if facture.envoyee_le is None:
        services.envoyer(facture)
    return facture.numero

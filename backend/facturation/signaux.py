"""Une facture après chaque encaissement, quel que soit le produit vendu.

Les trois chemins de paiement (`paiement.abonnements`, `paiement.achats`,
`paiement.boutique` — que les formations empruntent) écrivent tous un
`Encaissement`. Se brancher ICI, et non dans chacun d'eux, garantit qu'un
quatrième chemin ajouté demain facture aussi (règle 4).

L'émission part APRÈS la validation de la transaction du paiement, dans la
file des tâches : un webhook ne doit ni échouer ni attendre parce qu'un PDF ou
un courriel tarde.
"""
from __future__ import annotations

import logging
from typing import Any

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from organisations.models import Encaissement

_log = logging.getLogger(__name__)


@receiver(post_save, sender=Encaissement, dispatch_uid="facturation.apres_encaissement")
def apres_encaissement(sender: Any, instance: Encaissement, created: bool, **_: Any) -> None:
    if not created:
        return
    from .tasks import facturer  # noqa: PLC0415 — `tasks` importe les services

    identifiant = str(instance.pk)

    def mettre_en_file() -> None:
        # Une file indisponible (Redis en panne) ne doit JAMAIS faire échouer
        # la livraison d'un achat déjà payé : le paiement reste alors dans
        # « Paiements sans facture », d'où il se facture d'un clic.
        try:
            facturer.delay(identifiant)
        except Exception:  # noqa: BLE001
            _log.exception("Facture de l'encaissement %s non mise en file", identifiant)

    transaction.on_commit(mettre_en_file, robust=True)

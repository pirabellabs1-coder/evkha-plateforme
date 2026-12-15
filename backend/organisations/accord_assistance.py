"""L'accord d'une organisation pour que l'équipe EVKHA entre dans son espace.

## Pourquoi il existe (15/12/2026)

La console d'administration savait déjà ouvrir l'espace d'un client
(`dashboard.signalements.ouvrir_assistance`) : une vraie session, sur ses
documents et ses pièces jointes. Le client en était prévenu par courriel —
APRÈS coup, et sans qu'on lui ait jamais demandé. Demande du gérant : « pour
accéder à l'espace de la personne, il faut avertir la personne ».

L'accord est donc recueilli AVANT, par une case que la personne coche
elle-même — à l'inscription, dans « Mon compte », ou en signalant un problème
— et l'ouverture d'une assistance est refusée sans lui.

## Ce qu'il n'est pas

Une case pré-cochée, ni une condition pour ouvrir un compte : un accord qu'on
ne peut pas refuser n'en est pas un. Il se retire comme il se donne, et son
retrait ferme les sessions d'assistance ouvertes.

On garde QUI l'a donné et QUAND : c'est ce qu'on devra montrer le jour où
quelqu'un demandera de quel droit son espace a été ouvert.
"""

from __future__ import annotations

import logging

from django.utils import timezone

from .models import JetonAcces, Organisation

_log = logging.getLogger(__name__)

_CHAMPS = ["acces_assistance_accorde_le", "acces_assistance_accorde_par", "updated_at"]


def est_accorde(organisation: Organisation) -> bool:
    return organisation.acces_assistance_accorde_le is not None


def accorder(organisation: Organisation, *, par: str) -> None:
    """Enregistre l'accord. Le redonner ne réécrit pas la date du premier."""
    if est_accorde(organisation):
        return
    organisation.acces_assistance_accorde_le = timezone.now()
    organisation.acces_assistance_accorde_par = par[:254]
    organisation.save(update_fields=_CHAMPS)
    _log.info("Accès d'assistance accordé sur %s par %s", organisation.pk, par)


def retirer(organisation: Organisation, *, par: str) -> int:
    """Retire l'accord et ferme les assistances ouvertes. Rend leur nombre."""
    organisation.acces_assistance_accorde_le = None
    organisation.acces_assistance_accorde_par = ""
    organisation.save(update_fields=_CHAMPS)
    # Un accord retiré pendant qu'un agent est dans l'espace : la session se
    # ferme MAINTENANT. La laisser courir jusqu'à son expiration ferait du
    # retrait une promesse tenue quatre heures plus tard.
    fermees = JetonAcces.objects.filter(
        assistance=True,
        revoque_le__isnull=True,
        compte__customer__appartenances__organisation=organisation,
        compte__customer__appartenances__revoque_le__isnull=True,
    ).update(revoque_le=timezone.now())
    _log.info(
        "Accès d'assistance retiré sur %s par %s (%s session(s) fermée(s))",
        organisation.pk, par, fermees,
    )
    return fermees


def en_dict(organisation: Organisation, *, avec_auteur: bool) -> dict[str, object]:
    """L'état de l'accord. L'adresse de qui l'a donné ne va qu'à qui gère les accès."""
    le = organisation.acces_assistance_accorde_le
    return {
        "accorde": le is not None,
        "accorde_le": le.isoformat() if le else "",
        "accorde_par": organisation.acces_assistance_accorde_par if avec_auteur else "",
    }

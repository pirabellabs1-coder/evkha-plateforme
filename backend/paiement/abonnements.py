"""Traduit un evenement de paiement Stripe en souscription EVKHA.

## Le probleme central de ce fichier : ne pas doter deux fois

`services.souscrire` cree un NOUVEL abonnement a chaque appel et resilie le
precedent. C'est le bon comportement pour un changement de formule, et c'est un
piege ici : l'idempotence des credits repose sur la cle
`f"{abonnement_id}:{periode}"` (`credits.reference_de_dotation`). Deux appels a
`souscrire` produisent deux identifiants d'abonnement, donc deux cles
differentes, donc **deux dotations pour un seul paiement**.

La deduplication par identifiant d'evenement (`record_webhook_event`) ne suffit
pas a l'empecher : elle protege du rejeu du MEME evenement, pas de deux
evenements differents qui disent la meme chose. Or Stripe en envoie justement
deux pour une premiere souscription — `checkout.session.completed` et
`invoice.paid` — sans garantir leur ordre d'arrivee.

D'ou `assurer_abonnement`, seul chemin de creation : il refuse de recreer un
abonnement deja rattache au meme abonnement Stripe. Les deux evenements y
passent, dans n'importe quel ordre, et le second ne fait rien.

## Ce que ce module ne fait pas

Il ne suspend personne sur un prelevement refuse. Stripe retente pendant
plusieurs jours avant d'abandonner ; couper l'acces au premier refus punirait
une carte momentanement declinee. L'echec ouvre un incident — quelqu'un doit le
savoir — et c'est la resiliation prononcee par Stripe qui ferme l'acces.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from django.db import transaction
from facturation.client import client_depuis_stripe

from monitoring.models import IncidentSeverity, OperationalIncident
from organisations import services
from organisations.models import (
    AbonnementOrganisation,
    Formule,
    Organisation,
    StatutAbonnement,
)

_log = logging.getLogger(__name__)


class EvenementInexploitable(ValueError):
    """L'evenement est authentique mais on ne sait pas quoi en faire.

    Distinct d'une signature invalide, qui est un refus. Ici Stripe a bien
    parle, mais il manque de quoi agir : une organisation introuvable, une
    formule supprimee. Cela ne doit pas faire echouer la reponse HTTP — Stripe
    retenterait indefiniment un evenement qui ne passera jamais — mais cela doit
    laisser une trace que quelqu'un lit.
    """


def _metadonnees(objet: dict[str, Any]) -> dict[str, str]:
    """Les métadonnées posées par nous, où que Stripe les range sur cet objet.

    Une FACTURE ne porte pas les métadonnées de l'abonnement dans son propre
    `metadata` — qui est vide — mais dans `subscription_details.metadata`, et
    depuis 2025 dans `parent.subscription_details.metadata`. `_identite` disait
    « les métadonnées suivent les factures des mois suivants » et ne lisait que
    le premier endroit : sur une facture, elle ne trouvait donc jamais rien, et
    ne s'en sortait que si l'abonnement était déjà connu d'EVKHA. La première
    facture, qui peut précéder la session terminée, était rejetée comme
    « sans organisation identifiable » (audit du 19/11/2026).

    Les métadonnées propres de l'objet priment : ce sont les plus proches.
    """
    lues: dict[str, str] = {}
    parent = objet.get("parent") if isinstance(objet.get("parent"), dict) else {}
    for porteur in (parent, objet):
        details = porteur.get("subscription_details") if isinstance(porteur, dict) else None
        if isinstance(details, dict) and isinstance(details.get("metadata"), dict):
            lues.update({str(c): str(v) for c, v in details["metadata"].items()})
    brut = objet.get("metadata") or {}
    lues.update({str(cle): str(valeur) for cle, valeur in brut.items()})
    return lues


def _organisation(identifiant: str) -> Organisation:
    try:
        cle = UUID(str(identifiant))
    except (ValueError, AttributeError, TypeError) as exc:
        raise EvenementInexploitable(
            f"Identifiant d'organisation illisible : {identifiant!r}"
        ) from exc
    organisation = Organisation.objects.filter(id=cle).first()
    if organisation is None:
        raise EvenementInexploitable(
            f"Aucune organisation {identifiant} : paiement recu pour un compte "
            "qui n'existe pas (ou plus)."
        )
    return organisation


def _formule(code: str) -> Formule:
    formule = Formule.objects.filter(code=str(code)).first()
    if formule is None:
        raise EvenementInexploitable(
            f"Aucune formule « {code} » : paiement recu pour une offre retiree "
            "du catalogue."
        )
    return formule


def _incident(titre: str, gravite: str, **details: Any) -> None:
    OperationalIncident.objects.create(
        title=titre, severity=gravite, details={k: str(v) for k, v in details.items()}
    )


@transaction.atomic
def assurer_abonnement(
    *, organisation_id: str, formule_code: str, reference_stripe: str
) -> tuple[AbonnementOrganisation, bool]:
    """Rend l'abonnement correspondant a cet abonnement Stripe, en le creant au besoin.

    Retourne `(abonnement, cree)`. C'est le SEUL endroit qui appelle
    `services.souscrire` depuis un paiement : concentrer la creation en un point
    est ce qui rend la garde ci-dessous efficace. Un second appelant qui
    souscrirait « juste ici, c'est plus simple » rouvrirait la double dotation.

    `select_for_update` sur l'organisation, et pas seulement une lecture : deux
    evenements Stripe peuvent arriver en parallele sur deux processus gunicorn.
    Sans le verrou, les deux liraient « aucun abonnement » avant que l'un des
    deux n'ecrive, et tous deux doteraient.
    """
    organisation = _organisation(organisation_id)
    Organisation.objects.select_for_update().filter(pk=organisation.pk).first()

    reference = str(reference_stripe or "").strip()
    if not reference:
        raise EvenementInexploitable(
            "Evenement de paiement sans identifiant d'abonnement Stripe : "
            "impossible de garantir qu'il ne sera pas rejoue."
        )

    existant = AbonnementOrganisation.objects.filter(
        organisation=organisation,
        reference_paiement=reference,
        statut=StatutAbonnement.ACTIF,
    ).select_related("formule").first()
    if existant is not None:
        return existant, False

    # UN ABONNEMENT RÉSILIÉ NE SE ROUVRE PAS SUR UN PRÉLÈVEMENT.
    #
    # Audit du 19/11/2026 : faute d'abonnement ACTIF pour cette référence, le
    # code d'avant en souscrivait un neuf — y compris quand la référence était
    # celle d'un abonnement que l'administratrice avait RÉSILIÉ. Stripe
    # prélevait encore (voir `services.resilier`), et chaque facture
    # réabonnait et redotait la cliente partie. La résiliation arrête
    # désormais le prélèvement ; si une facture arrive quand même, elle ne
    # rouvre rien : elle devient un incident, parce que c'est de l'argent pris
    # à quelqu'un qui est parti, et que quelqu'un doit le rendre.
    resilie = AbonnementOrganisation.objects.filter(
        organisation=organisation,
        reference_paiement=reference,
        statut=StatutAbonnement.RESILIE,
    ).first()
    if resilie is not None:
        raise EvenementInexploitable(
            f"Prélèvement reçu pour un abonnement RÉSILIÉ (organisation "
            f"{organisation.id}, abonnement Stripe {reference}). Aucun abonnement "
            "n'a été rouvert. À faire dans Stripe : annuler cet abonnement et "
            "rembourser ce prélèvement."
        )

    formule = _formule(formule_code)
    abonnement = services.souscrire(organisation, formule)
    abonnement.reference_paiement = reference
    abonnement.save(update_fields=["reference_paiement", "updated_at"])

    _log.info(
        "Abonnement ouvert par paiement : organisation=%s formule=%s stripe=%s",
        organisation.id, formule.code, reference,
    )
    return abonnement, True


def _identite(objet: dict[str, Any], abonnement_stripe: str) -> tuple[str, str]:
    """Retrouve (organisation, formule) dans un objet Stripe.

    Les metadonnees d'abord — c'est nous qui les avons posees, sur la session ET
    sur l'abonnement Stripe, donc elles suivent les factures des mois suivants.
    A defaut, l'abonnement EVKHA deja rattache : une facture de renouvellement
    peut arriver depuis un abonnement cree avant que ces metadonnees n'existent.
    """
    meta = _metadonnees(objet)
    organisation_id = meta.get("organisation_id", "") or str(
        objet.get("client_reference_id") or ""
    )
    formule_code = meta.get("formule_code", "")
    if organisation_id and formule_code:
        return organisation_id, formule_code

    connu = AbonnementOrganisation.objects.filter(
        reference_paiement=abonnement_stripe
    ).select_related("organisation", "formule").order_by("-created_at").first()
    if connu is not None:
        return str(connu.organisation_id), connu.formule.code

    raise EvenementInexploitable(
        "Evenement de paiement sans organisation identifiable : ni metadonnees "
        f"ni abonnement connu pour {abonnement_stripe!r}."
    )


def _abonnement_stripe_de_la_facture(facture: dict[str, Any]) -> str:
    """L'identifiant d'abonnement porte par une facture.

    Stripe l'expose tantot comme une chaine, tantot comme l'objet complet selon
    l'expansion demandee et la version d'API du point de terminaison. Lire les
    deux formes coute trois lignes ; ne lire que la premiere donne un webhook
    qui marche en recette et se tait en production.
    """
    brut = facture.get("subscription")
    if isinstance(brut, dict):
        return str(brut.get("id") or "")
    if brut:
        return str(brut)
    # Stripe 2025+ deplace le lien dans les lignes de facture.
    for ligne in (facture.get("lines") or {}).get("data") or []:
        parent = (ligne or {}).get("parent") or {}
        details = parent.get("subscription_item_details") or {}
        if details.get("subscription"):
            return str(details["subscription"])
    return ""


def sur_session_terminee(session: dict[str, Any]) -> str:
    """`checkout.session.completed` — la personne vient de payer.

    On ne se fie pas a `payment_status` seul : une session en mode abonnement
    peut se terminer sans encaissement immediat (essai gratuit). C'est
    `status == "complete"` qui dit que Stripe considere la souscription faite.
    """
    if str(session.get("status") or "") != "complete":
        return "session non terminee, ignoree"

    # UN ACHAT N'EST VERSÉ QU'ENCAISSÉ.
    #
    # Audit du 19/11/2026. « Terminée » dit que le formulaire est allé au
    # bout ; pour un paiement unique, seul `payment_status: paid` dit que
    # l'argent est là. Un prélèvement SEPA ou un virement termine la session
    # « unpaid », et se confirme — ou échoue — des jours plus tard. L'achat de
    # crédits versait dès la session terminée : des crédits pérennes pour un
    # prélèvement qui pouvait être rejeté. Les deux autres achats refusaient,
    # eux, mais en ouvrant un incident « inexploitable » sur un paiement
    # simplement en cours, et personne n'écoutait la confirmation.
    #
    # La garde est ici, avant l'aiguillage, pour TOUS les achats à la fois —
    # crédits, étude, boutique, formation (règle 4) ; la confirmation
    # différée repasse par cette même fonction
    # (`checkout.session.async_payment_succeeded`, voir `_TRAITEMENTS`). Une
    # souscription n'est pas concernée : elle peut légitimement s'ouvrir sans
    # encaissement immédiat, et c'est `invoice.paid` qui la dote.
    achat = str((session.get("metadata") or {}).get("achat") or "")
    from . import achats  # noqa: PLC0415 — évite un cycle à l'import

    if achat and achats.est_une_commande_gratuite(session):
        # Un code promo à 100 %, ou une remise fixe plus forte que le prix :
        # rien n'est encaissé, et rien ne le sera. La plateforme ne livre pas
        # d'elle-même une étude gratuite — la produire coûte —, elle le dit.
        # Le panier se ferme quand même : la personne est allée au bout, il
        # n'y a personne à relancer.
        _marquer_la_tentative_payee(session)
        metadonnees = session.get("metadata") or {}
        _incident(
            "Commande gratuite à traiter (code promo)",
            IncidentSeverity.HIGH,
            session=achats.reference_abregee(session.get("id")),
            client_stripe=session.get("customer") or "",
            achat=achat,
            offre=metadonnees.get("offre_slug") or "",
            motif=(
                "Un code promo a ramené cette commande à 0 € : rien n'a été "
                "encaissé ni livré. La personne est dans Stripe, rubrique des "
                "commandes gratuites. Pour la servir : ouvrir ou retrouver son "
                "espace, puis lui offrir un crédit."
            ),
        )
        return "commande gratuite, rien n'est verse"
    if achat and str(session.get("payment_status") or "") != "paid":
        return "paiement en attente de confirmation, rien n'est verse"

    _marquer_la_tentative_payee(session)

    # Un achat de credits passe par le MEME evenement qu'une souscription. Sans
    # cet aiguillage, il serait traite comme un abonnement : `_identite` ne
    # trouverait aucun abonnement Stripe, ouvrirait un incident, et le client
    # aurait paye sans rien recevoir.
    if str((session.get("metadata") or {}).get("achat") or "") == "credits":
        return _crediter_l_achat(session)

    # Un produit de boutique n'est pas un livrable a produire : il ouvre un
    # ACCES a un fichier deja ecrit. Le traitement est donc distinct, et non
    # une branche de plus dans la livraison d'un livrable.
    if str((session.get("metadata") or {}).get("achat") or "") == "produit":
        return _livrer_un_produit_de_boutique(session)

    # Une formation ouvre la LECTURE d'un programme dans l'espace : ni crédit,
    # ni fichier. Sans cet aiguillage, elle tomberait dans la souscription
    # ci-dessous, qui ouvrirait un incident sur un paiement valide — et
    # l'acheteur aurait payé sans rien recevoir.
    if str((session.get("metadata") or {}).get("achat") or "") == "formation":
        return _livrer_une_formation(session)

    # Un achat A L'UNITE emprunte lui aussi cet evenement, et il n'a NI
    # organisation NI formule : tout est a creer. Sans cet aiguillage,
    # `_identite` chercherait une organisation qui n'existe pas encore et
    # ouvrirait un incident sur un paiement pourtant parfaitement valide.
    if str((session.get("metadata") or {}).get("achat") or "") == "livrable":
        return _livrer_un_achat_a_l_unite(session)

    abonnement_stripe = str(session.get("subscription") or "")
    organisation_id, formule_code = _identite(session, abonnement_stripe)
    _, cree = assurer_abonnement(
        organisation_id=organisation_id,
        formule_code=formule_code,
        reference_stripe=abonnement_stripe,
    )
    return "abonnement ouvert" if cree else "abonnement deja ouvert"


def _marquer_la_tentative_payee(session: dict[str, Any]) -> None:
    """Ferme la tentative ouverte a l'entree du paiement.

    Sans cela, une souscription reussie resterait affichee comme panier
    abandonne dans l'administration — et la cliente relancerait un client qui a
    deja paye. Un suivi qui se trompe est pire qu'un suivi absent (regle 2).

    Ne leve jamais : le versement des credits ne doit pas dependre de la bonne
    tenue d'un tableau de bord.
    """
    reference = str(session.get("id") or "")
    if not reference:
        return
    try:
        from django.utils import timezone  # noqa: PLC0415

        from organisations.models import (  # noqa: PLC0415
            EtatTentative,
            TentativePaiement,
        )

        from .achats import remise_de_la_session  # noqa: PLC0415

        TentativePaiement.objects.filter(reference_session=reference).update(
            etat=EtatTentative.PAYEE,
            payee_le=timezone.now(),
            remise_cents=remise_de_la_session(session),
        )
    except Exception:  # noqa: BLE001
        from .achats import reference_abregee  # noqa: PLC0415

        _log.exception(
            "Tentative de paiement non marquee payee (%s)",
            reference_abregee(reference),
        )


def _livrer_un_achat_a_l_unite(session: dict[str, Any]) -> str:
    """Ouvre l'espace de l'acheteur direct et lui verse son crédit.

    Le courriel part APRES la transaction, jamais dedans : un envoi suivi d'un
    retour arriere donnerait a quelqu'un le lien d'un espace qui n'existe pas.

    Un echec ici est un incident de gravite haute, et le mot n'est pas trop
    fort : l'argent a ete pris. La page de retour rattrapera peut-etre — elle
    appelle le meme code — mais on ne parie pas la-dessus pour dormir.
    """
    from . import achats, formations  # noqa: PLC0415 — evite un cycle a l'import

    try:
        achat = achats.livrer_l_achat(session)
    except achats.AchatInexploitable as exc:
        _incident(
            "Achat a l'unite inexploitable",
            IncidentSeverity.HIGH,
            # Abregee : entiere, elle ouvre la premiere session du compte
            # ne du paiement (`achats.reference_abregee`). L'intention
            # de paiement, elle, retrouve le paiement chez Stripe.
            session=achats.reference_abregee(session.get("id")),
            paiement=formations.intention_de_paiement(session),
            motif=str(exc),
        )
        return "achat a l'unite inexploitable"

    if achat.nouveau:
        achats.prevenir_l_acheteur(achat)
        return f"achat a l'unite livre ({achat.offre.slug})"
    return "achat a l'unite deja livre"


def _livrer_un_produit_de_boutique(session: dict[str, Any]) -> str:
    """Ouvre l'acces au fichier achete, et l'espace s'il n'existe pas encore.

    Le courriel part APRES la transaction, jamais dedans : un envoi suivi d'un
    retour arriere donnerait a quelqu'un le lien d'un achat qui n'existe pas.

    Un echec ici est un incident de gravite haute — l'argent a ete pris. La
    page de retour appelle le meme code et rattrapera peut-etre, mais on ne
    parie pas la-dessus.
    """
    from . import achats, boutique, formations  # noqa: PLC0415 — evite un cycle

    try:
        resultat = boutique.livrer_le_produit(session)
    except boutique.AchatInexploitable as exc:
        _incident(
            "Achat de boutique inexploitable",
            IncidentSeverity.HIGH,
            # Abregee : entiere, elle ouvre la premiere session du compte
            # ne du paiement (`achats.reference_abregee`). L'intention
            # de paiement, elle, retrouve le paiement chez Stripe.
            session=achats.reference_abregee(session.get("id")),
            paiement=formations.intention_de_paiement(session),
            motif=str(exc),
        )
        return "achat de boutique inexploitable"

    if resultat.nouveau:
        boutique.prevenir_l_acheteur(resultat)
        return f"produit de boutique livre ({resultat.produit.slug})"
    return "produit de boutique deja livre"


def _livrer_une_formation(session: dict[str, Any]) -> str:
    """Ouvre l'accès à la formation payée, et l'espace s'il n'existe pas encore.

    Même contrat que `_livrer_un_produit_de_boutique` : le courriel part APRÈS
    la transaction, une seule fois (achat nouveau) ; un échec est un incident
    de gravité haute, parce que l'argent a été pris.

    Un paiement EN DOUBLE n'est pas un échec : il est livré (l'accès existe
    déjà), et `formations.livrer_la_formation` a ouvert son propre incident
    pour le remboursement.
    """
    from . import achats, formations  # noqa: PLC0415 — évite un cycle à l'import

    try:
        resultat = formations.livrer_la_formation(session)
    except formations.AchatInexploitable as exc:
        # La session est ABRÉGÉE — entière, elle ouvre la première session du
        # compte né du paiement (`achats.reference_abregee`). C'est par
        # l'intention de paiement, écrite entière, que la gérante retrouve le
        # paiement chez Stripe. Le motif est écrit par nous, sans adresse.
        _incident(
            "Achat de formation inexploitable",
            IncidentSeverity.HIGH,
            session=achats.reference_abregee(session.get("id")),
            paiement=formations.intention_de_paiement(session),
            motif=str(exc),
        )
        return "achat de formation inexploitable"

    if resultat.nouveau:
        formations.prevenir_l_acheteur(resultat)
        return f"formation livree ({resultat.formation.slug})"
    if resultat.en_double:
        return f"formation payee deux fois ({resultat.formation.slug})"
    return "formation deja livree"


def _crediter_l_achat(session: dict[str, Any]) -> str:
    """Verse les credits supplementaires payes a l'unite.

    La quantite vient des METADONNEES, pas du montant : la relire par division
    serait une occasion de se tromper d'un credit le jour ou une remise ou un
    arrondi s'en mele.

    Le type `ACHAT` n'est pas cosmetique. `credits.ENTREES_PERENNES` le
    distingue de la dotation mensuelle : ces credits-la NE PERIMENT PAS. Les
    verser en `DOTATION` les ferait expirer a la fin du mois — le client aurait
    paye 59 EUR pour un credit qui disparait le 31.

    La reference de session sert de garde : Stripe rejoue ses evenements
    pendant trois jours, et un second versement doublerait les credits d'un
    paiement unique. Le journal des webhooks assure deja cette idempotence, mais
    les deux verrous ne jugent pas sur la meme evidence (regle 9).
    """
    from organisations import credits as credits_service  # noqa: PLC0415

    from . import achats, formations  # noqa: PLC0415 — evite un cycle a l'import

    metadonnees = session.get("metadata") or {}
    reference = str(session.get("id") or "").strip()
    organisation_id = str(
        metadonnees.get("organisation_id") or session.get("client_reference_id") or ""
    ).strip()

    try:
        quantite = int(metadonnees.get("quantite") or 0)
    except (TypeError, ValueError):
        quantite = 0

    if not organisation_id or quantite <= 0:
        _incident(
            "Achat de credits inexploitable",
            IncidentSeverity.HIGH,
            session=achats.reference_abregee(reference),
            paiement=formations.intention_de_paiement(session),
            motif=(
                "Paiement de credits sans organisation ou sans quantite "
                f"lisible : organisation={organisation_id!r}, "
                f"quantite={metadonnees.get('quantite')!r}."
            ),
        )
        return "achat de credits inexploitable"

    if not reference:
        _incident(
            "Achat de credits inexploitable",
            IncidentSeverity.HIGH,
            session=achats.reference_abregee(reference),
            paiement=formations.intention_de_paiement(session),
            motif="Paiement de credits sans identifiant de session : impossible "
            "de garantir qu'il ne sera verse qu'une fois.",
        )
        return "achat de credits inexploitable"

    organisation = Organisation.objects.filter(id=organisation_id).first()
    if organisation is None:
        _incident(
            "Achat de credits sans organisation connue",
            IncidentSeverity.HIGH,
            session=achats.reference_abregee(reference),
            paiement=formations.intention_de_paiement(session),
            motif=f"Organisation {organisation_id} introuvable.",
        )
        return "organisation inconnue"

    # L'IDEMPOTENCE D'ABORD, PUIS CE QUI A ETE OUVERT (audit du 20/11/2026).
    #
    # C'etait le seul des quatre achats a verser sans regarder ni le mode, ni
    # le montant, ni la devise : la quantite des metadonnees suffisait. Les
    # metadonnees sont posees par nous, mais une session creee a la main chez
    # le prestataire, ou un code de reduction ajoute un jour, aurait verse la
    # quantite annoncee quel que soit le montant (regle 4 : la classe).
    #
    # Le rejeu d'un achat deja verse sort AVANT la comparaison : le tarif du
    # credit a pu changer depuis, et un evenement rejoue ne doit pas ouvrir
    # un incident sur un paiement en regle.
    from organisations.models import MouvementCredit, TypeMouvement  # noqa: PLC0415
    from organisations.vues_espace import abonnement_actif  # noqa: PLC0415

    if MouvementCredit.objects.filter(
        reference=reference, type=TypeMouvement.ACHAT
    ).exists():
        return "achat deja credite"

    abonnement = abonnement_actif(organisation)
    tarif = abonnement.formule if abonnement is not None else None
    try:
        achats.exiger_ce_qui_a_ete_ouvert(
            session,
            reference=reference,
            # Le repli quand le panier manque : sans abonnement actif il n'y a
            # aucun tarif, donc aucun montant de reference — et on refuse.
            prix_cents=(
                int(tarif.prix_credit_supplementaire_cents or 0) * quantite
                if tarif is not None
                else 0
            ),
            devise=str(tarif.devise) if tarif is not None else "",
        )
    except achats.AchatInexploitable as exc:
        _incident(
            "Achat de credits inexploitable",
            IncidentSeverity.HIGH,
            session=achats.reference_abregee(reference),
            paiement=formations.intention_de_paiement(session),
            motif=str(exc),
        )
        return "achat de credits inexploitable"

    verse = credits_service.verser_un_achat(
        organisation,
        quantite,
        motif=f"Achat de {quantite} credit(s) supplementaire(s)",
        reference=reference,
        auteur="stripe",
    )
    if verse is None:
        return "achat deja credite"
    # Une recette, comme les trois autres achats : sans elle, cette vente
    # n'avait ni place au chiffre d'affaires ni facture (relecture du
    # 09/12/2026).
    from django.utils import timezone  # noqa: PLC0415

    from organisations.models import Encaissement  # noqa: PLC0415

    montant = int(session.get("amount_total") or 0)
    if montant > 0:
        Encaissement.objects.get_or_create(
            reference_facture=reference,
            defaults={
                "organisation": organisation,
                "formule_code": f"credits:{quantite}",
                "montant_cents": montant,
                "devise": str(session.get("currency") or "eur").upper()[:3],
                "paye_le": timezone.now(),
                "client_facturation": client_depuis_stripe(session),
            },
        )
    return f"{quantite} credits achetes"


def sur_facture_payee(facture: dict[str, Any]) -> str:
    """`invoice.paid` — premiere echeance ou renouvellement mensuel.

    La premiere facture arrive en meme temps que la session terminee, sans
    ordre garanti. Les deux passent donc par `assurer_abonnement`, et seule
    celle qui n'a rien cree applique une echeance — que
    `services.appliquer_echeance` ignorera de toute facon si la periode est deja
    dotee. Deux verrous pour la meme faute : ils ne coutent rien et ne jugent
    pas sur la meme evidence (regle 9).
    """
    abonnement_stripe = _abonnement_stripe_de_la_facture(facture)
    if not abonnement_stripe:
        return "facture hors abonnement, ignoree"

    organisation_id, formule_code = _identite(facture, abonnement_stripe)
    abonnement, cree = assurer_abonnement(
        organisation_id=organisation_id,
        formule_code=formule_code,
        reference_stripe=abonnement_stripe,
    )
    if cree:
        _enregistrer_l_encaissement(facture, abonnement)
        return "abonnement ouvert"

    _enregistrer_l_encaissement(facture, abonnement)
    ajoutes = services.appliquer_echeance(abonnement)
    return f"echeance appliquee ({ajoutes} credits)" if ajoutes else "periode deja dotee"


def _remise_de_la_facture(facture: dict[str, Any]) -> int:
    """Les codes promo déduits de cette facture d'abonnement, en centimes."""
    total = 0
    for remise in facture.get("total_discount_amounts") or []:
        montant = remise.get("amount") if isinstance(remise, dict) else None
        if isinstance(montant, int) and not isinstance(montant, bool) and montant > 0:
            total += montant
    return total


def _enregistrer_l_encaissement(facture: dict[str, Any], abonnement: Any) -> None:
    """Garde la trace de ce qui est REELLEMENT rentre.

    Le tableau de bord ne savait afficher qu'un revenu contractuel — la somme
    des abonnements actifs — faute de quoi que ce soit d'encaisse a montrer.
    Cette ligne est la seule source d'un chiffre d'affaires realise.

    `get_or_create` sur la reference de facture, et une contrainte d'unicite en
    base derriere : Stripe rejoue ses evenements pendant trois jours en cas
    d'erreur, et compter deux fois un meme paiement gonflerait la recette sans
    que rien ne le signale. Deux verrous pour la meme faute, qui ne jugent pas
    sur la meme evidence (regle 9).

    Ne leve jamais : un defaut de comptabilite ne doit pas empecher un client
    d'etre dote de ses credits. L'echec ouvre un incident, il ne se tait pas.
    """
    reference = str(facture.get("id") or "").strip()
    montant = int(facture.get("amount_paid") or 0)
    if not reference or montant <= 0:
        return

    from django.utils import timezone  # noqa: PLC0415

    from organisations.models import Encaissement  # noqa: PLC0415

    transitions = facture.get("status_transitions") or {}
    horodatage = transitions.get("paid_at") or facture.get("created")
    paye_le = (
        datetime.fromtimestamp(int(horodatage), tz=UTC)
        if horodatage
        else timezone.now()
    )

    try:
        Encaissement.objects.get_or_create(
            reference_facture=reference,
            defaults={
                "organisation": abonnement.organisation,
                "formule_code": getattr(abonnement.formule, "code", ""),
                "montant_cents": montant,
                "remise_cents": _remise_de_la_facture(facture),
                "devise": str(facture.get("currency") or "eur").upper()[:3],
                "reference_abonnement": _abonnement_stripe_de_la_facture(facture),
                "paye_le": paye_le,
            "client_facturation": client_depuis_stripe(facture),
            },
        )
    except Exception as erreur:  # noqa: BLE001
        _incident(
            "Encaissement non enregistre",
            IncidentSeverity.MEDIUM,
            facture=reference,
            montant_cents=montant,
            motif=f"{type(erreur).__name__} : {erreur}",
        )


def sur_abonnement_supprime(abonnement_stripe: dict[str, Any]) -> str:
    """`customer.subscription.deleted` — Stripe a mis fin a l'abonnement.

    Fin d'engagement voulue par le client, ou echec de prelevement que Stripe a
    fini par abandonner : dans les deux cas l'argent ne rentre plus, donc la
    dotation mensuelle doit s'arreter. `services.resilier` suffit pour cela —
    la tache `appliquer_echeances` ne regarde que les abonnements ACTIF.

    Le solde deja acquis n'est pas efface ici. Il expirera a la bascule de
    periode par le chemin normal (`tasks._expirer_les_reserves_resiliees`), et
    les credits ACHETES survivent, comme partout ailleurs.
    """
    reference = str(abonnement_stripe.get("id") or "")
    concerne = AbonnementOrganisation.objects.filter(
        reference_paiement=reference, statut=StatutAbonnement.ACTIF
    ).select_related("organisation").first()
    if concerne is None:
        return "aucun abonnement actif pour cette reference, ignore"

    services.resilier(
        concerne.organisation,
        motif="Resiliation prononcee par Stripe.",
        prononcee_par_le_prestataire=True,
    )
    _log.info("Abonnement resilie par Stripe : %s", reference)
    return "abonnement resilie"


def sur_prelevement_refuse(facture: dict[str, Any]) -> str:
    """`invoice.payment_failed` — on ouvre un incident, on ne coupe rien.

    Couper au premier refus punirait une carte momentanement declinee, alors que
    Stripe va retenter plusieurs jours. Mais se taire ferait decouvrir la perte
    d'un abonne au moment ou il se plaint. L'incident est le juste milieu : la
    supervision le voit, l'acces reste ouvert, et c'est la resiliation
    prononcee par Stripe qui tranchera.
    """
    reference = _abonnement_stripe_de_la_facture(facture)
    _incident(
        "Prelevement Stripe refuse",
        IncidentSeverity.MEDIUM,
        abonnement_stripe=reference,
        facture=facture.get("id") or "",
        montant_du=facture.get("amount_due") or 0,
        tentative=facture.get("attempt_count") or 0,
    )
    return "incident ouvert"


def sur_abonnement_modifie(abonnement_stripe: dict[str, Any]) -> str:
    """`customer.subscription.updated` — Stripe est l'autorite sur ces deux etats.

    Il ne dote RIEN, et c'est deliberement etroit : cet evenement part a chaque
    changement de carte, chaque relance, chaque modification de metadonnee. Le
    traiter largement suffirait a crediter a chaque fois.

    Il recopie deux choses, et rien d'autre :

    - `cancel_at_period_end`, parce qu'une resiliation peut etre prononcee
      AILLEURS QUE CHEZ NOUS — depuis le tableau de bord Stripe, ou par Stripe
      lui-meme apres une serie d'impayes. Sans cet evenement, notre ecran
      continuerait d'annoncer « se reconduit chaque mois » a quelqu'un dont le
      prelevement est deja arrete ;
    - le terme de la periode, qui bouge a chaque echeance et dont nous n'avons
      aucun moyen de deduire la valeur.
    """
    reference = str(abonnement_stripe.get("id") or "")
    concerne = AbonnementOrganisation.objects.filter(
        reference_paiement=reference, statut=StatutAbonnement.ACTIF
    ).first()
    if concerne is None:
        return "aucun abonnement actif pour cette reference, ignore"

    arrete = bool(abonnement_stripe.get("cancel_at_period_end"))
    concerne.renouvellement_actif = not arrete

    champs = ["renouvellement_actif", "updated_at"]
    fin = _fin_de_periode(abonnement_stripe)
    if fin is not None:
        concerne.fin_de_periode_le = fin
        champs.insert(1, "fin_de_periode_le")
    concerne.save(update_fields=champs)

    return "renouvellement arrete" if arrete else "renouvellement actif"


def _fin_de_periode(abonnement_stripe: dict[str, Any]) -> datetime | None:
    """Le terme de la periode en cours, ou None si Stripe ne le donne pas.

    None et non « maintenant » : une date inventee serait affichee au client
    comme la date jusqu'a laquelle il garde son acces (regle 1 — on n'ecrit pas
    une valeur qu'on n'a pas).

    Stripe l'expose au niveau de l'abonnement dans les versions anciennes, et au
    niveau de la ligne de facturation depuis 2025.
    """
    horodatage = abonnement_stripe.get("current_period_end")
    if not horodatage:
        for ligne in (abonnement_stripe.get("items") or {}).get("data") or []:
            if ligne.get("current_period_end"):
                horodatage = ligne["current_period_end"]
                break
    if not horodatage:
        return None
    try:
        return datetime.fromtimestamp(int(horodatage), tz=UTC)
    except (ValueError, OSError, TypeError):
        return None


def _montant(valeur: object) -> int:
    """Un montant en centimes, ou zéro s'il est illisible.

    Zéro et non une erreur : ces événements ne font qu'ouvrir un incident, et
    un montant mal formé ne doit pas faire échouer le webhook — Stripe le
    rejouerait trois jours pour un incident qui n'arriverait jamais.
    """
    if isinstance(valeur, bool) or not isinstance(valeur, int | float | str):
        return 0
    try:
        return int(valeur)
    except (ValueError, OverflowError):
        return 0


#: Ce que l'incident d'un paiement repris dit de l'accès. Une entrée par
#: état de `catalog.models.EtatDeLAcces` : un état ajouté demain sans phrase
#: ici lève, au lieu d'être rangé avec « toujours ouvert » (règle 1).
_ETATS_D_ACCES_DITS = {
    "ouvert": "toujours ouvert",
    "echu": "échu (la durée d'accès est passée)",
    "retire": "déjà retiré",
}


def _signaler_un_paiement_repris(
    objet: dict[str, Any], *, titre: str, gravite: str, type_incident: str, **propres: Any
) -> str:
    """L'incident d'un paiement REMBOURSÉ ou CONTESTÉ. Ne retire aucun accès.

    ## Pourquoi ces événements, et pourquoi un incident seulement

    Audit de sécurité du 20/11/2026 : ni `charge.refunded` ni
    `charge.dispute.created` n'étaient écoutés. Un acheteur remboursé — ou
    qui faisait opposition auprès de sa banque — gardait son accès, et
    personne ne l'apprenait.

    **AUCUNE révocation automatique, et c'est délibéré.** Retirer un accès
    est une décision humaine : un remboursement partiel, un geste commercial
    ou une erreur de montant corrigée ne retirent pas forcément la formation,
    et une contestation peut être gagnée. L'incident dit à la gérante ce qui
    s'est passé ; c'est ELLE qui retire l'accès, depuis l'administration
    (`dashboard.formations.achat`), et elle peut le rétablir.

    ## Ce que l'événement permet de retrouver, et ce qu'il ne permet pas

    Un prélèvement et un litige citent l'INTENTION de paiement (`pi_…`),
    jamais la session Checkout qui sert de référence à nos achats. Remonter
    de l'une à l'autre demande d'interroger le prestataire, ce que ce
    traitement ne fait pas : un webhook qui dépend d'un second appel réseau
    échoue quand le prestataire tousse, et Stripe le rejouerait en boucle.

    Un achat de FORMATION note son intention de paiement à la livraison
    (`AchatFormation.intention_de_paiement`) : il est retrouvé, et l'incident
    nomme l'achat, la formation et l'organisation. Pour tout le reste — un
    abonnement, une étude à l'unité, une étude de boutique, un achat d'avant
    ce champ —, l'incident porte ce que l'événement donne, et le DIT
    (`rattachement`) plutôt que de se taire (règle 1).

    Sans adresse en clair : l'événement porte celle du payeur, l'incident ne
    la recopie pas. L'intention de paiement, elle, est écrite entière : c'est
    par elle que l'on retrouve le paiement chez le prestataire, et elle
    n'ouvre rien chez nous.
    """
    from . import formations  # noqa: PLC0415 — évite un cycle à l'import

    intention = formations.intention_de_paiement(objet)
    details: dict[str, Any] = {
        "type": type_incident,
        "paiement": intention,
        "montant_cents": _montant(objet.get("amount")),
        "devise": str(objet.get("currency") or "").upper()[:3],
        **propres,
    }

    achat = formations.achat_de_l_intention(intention)
    from organisations.models import Encaissement  # noqa: PLC0415

    reference_facturee = (
        achat.reference_paiement if achat is not None else str(objet.get("invoice") or "")
    )
    facturee = (
        Encaissement.objects.filter(reference_facture=reference_facturee)
        .select_related("facture")
        .first()
        if reference_facturee
        else None
    )
    numero = getattr(getattr(facturee, "facture", None), "numero", "") if facturee else ""
    if numero:
        details["facture"] = numero
        details["avoir"] = (
            f"La facture {numero} a été émise pour ce paiement : établissez un avoir "
            "qui l'annule (une facture émise ne se supprime pas)."
        )
    if achat is not None:
        details.update(
            achat=achat.id,
            formation=achat.formation.slug,
            organisation=achat.organisation_id,
            # Le VERDICT de l'achat, pas la seule date de retrait : un accès
            # échu n'est pas « toujours ouvert », et le dire enverrait la
            # gérante retirer un accès qui est déjà fermé.
            acces=_ETATS_D_ACCES_DITS[achat.etat_de_l_acces],
            a_faire=(
                "Ce paiement est celui d'une formation. Rien n'a été retiré "
                "automatiquement : si l'accès doit l'être, retirez-le depuis "
                "l'administration (Formations, achats de la formation)."
            ),
        )
    else:
        details.update(
            rattachement=(
                "L'achat n'a pas été retrouvé automatiquement : l'événement ne "
                "cite que l'intention de paiement, et seuls les achats de "
                "formation la conservent."
            ),
            a_faire=(
                "Retrouvez ce paiement dans Stripe par son intention de "
                "paiement, puis décidez s'il faut retirer un accès ou des "
                "crédits. Rien n'a été retiré automatiquement."
            ),
        )

    _incident(titre, gravite, **details)
    return "incident ouvert, achat de formation retrouve" if achat else "incident ouvert"


def sur_remboursement(prelevement: dict[str, Any]) -> str:
    """`charge.refunded` — un paiement a été remboursé, en tout ou partie.

    L'objet est le PRÉLÈVEMENT (`ch_…`). Voir `_signaler_un_paiement_repris`.
    """
    rembourse = _montant(prelevement.get("amount_refunded"))
    return _signaler_un_paiement_repris(
        prelevement,
        titre="Paiement remboursé",
        # Moyenne : l'argent est déjà rendu, rien ne presse — mais un accès
        # est peut-être à retirer.
        gravite=IncidentSeverity.MEDIUM,
        type_incident="paiement_rembourse",
        prelevement=prelevement.get("id") or "",
        rembourse_cents=rembourse,
        remboursement_total="oui" if prelevement.get("refunded") else "non",
    )


def sur_paiement_differe_refuse(session: dict[str, Any]) -> str:
    """`checkout.session.async_payment_failed` — la banque a refusé.

    ## Le défaut, relevé aux relectures du 20/11/2026

    Un prélèvement ou un virement termine la session « non payée » et se
    confirme, ou ÉCHOUE, des jours plus tard. On écoutait la confirmation, pas
    l'échec : la gérante n'en savait rien, et l'acheteur revenu sur sa page de
    retour lisait indéfiniment « votre banque doit encore le confirmer ».

    ## Ce que fait le traitement

    - il note l'échec sur le panier (`ABANDONNEE`), que la page de retour lit
      (`retours._refuse_par_la_banque`) — jamais sur un panier déjà PAYÉ : un
      événement tardif ou rejoué ne défait pas un encaissement ;
    - il ouvre un incident, pour que quelqu'un puisse reprendre contact.

    Si le panier n'a pas été noté à l'ouverture (son enregistrement ne lève
    jamais, il peut donc manquer), seul l'incident le dit : la page de retour
    reste alors sur « en attente », qui invite à écrire.

    Rien n'est à reprendre : rien n'a été livré ni versé pour une session non
    encaissée (`sur_session_terminee`). Le journal des webhooks écarte déjà le
    rejeu du même événement.
    """
    from organisations.models import EtatTentative, TentativePaiement  # noqa: PLC0415

    from . import achats, formations  # noqa: PLC0415 — evite un cycle a l'import

    achat = str((session.get("metadata") or {}).get("achat") or "")
    if not achat:
        # Une souscription a sa propre annonce d'échec (`invoice.payment_failed`).
        return "paiement differe refuse hors achat, ignore"

    reference = str(session.get("id") or "").strip()
    if reference:
        TentativePaiement.objects.filter(reference_session=reference).exclude(
            etat=EtatTentative.PAYEE
        ).update(etat=EtatTentative.ABANDONNEE)

    _incident(
        "Paiement differe refuse par la banque",
        IncidentSeverity.MEDIUM,
        session=achats.reference_abregee(reference),
        paiement=formations.intention_de_paiement(session),
        achat=achat[:40],
        suite=(
            "Rien n'a ete livre ni verse. L'acheteur peut reprendre son achat "
            "avec un autre moyen de paiement."
        ),
    )
    return f"paiement differe refuse ({achat[:40]})"


def sur_contestation(litige: dict[str, Any]) -> str:
    """`charge.dispute.created` — le payeur a fait opposition auprès de sa banque.

    L'objet est le LITIGE (`dp_…`), qui cite son prélèvement et l'intention de
    paiement. Voir `_signaler_un_paiement_repris`.
    """
    brut = litige.get("charge")
    prelevement = brut.get("id") if isinstance(brut, dict) else brut
    return _signaler_un_paiement_repris(
        litige,
        titre="Paiement contesté",
        # Haute : la réponse au prestataire a une échéance, et la somme est
        # reprise si personne ne répond.
        gravite=IncidentSeverity.HIGH,
        type_incident="paiement_conteste",
        litige=litige.get("id") or "",
        prelevement=prelevement or "",
        motif_du_litige=litige.get("reason") or "",
        etat_du_litige=litige.get("status") or "",
    )


#: Evenements traites, et eux seuls. Une liste fermee plutot qu'un `else` qui
#: tenterait sa chance : Stripe en envoie des dizaines par defaut, et un
#: traitement approximatif de `customer.subscription.updated` suffirait a doter
#: a chaque changement de carte bancaire.
_TRAITEMENTS = {
    "checkout.session.completed": sur_session_terminee,
    # Un moyen de paiement différé (prélèvement, virement) confirme PLUS TARD :
    # c'est cet événement qui porte alors `payment_status: paid`. Même
    # traitement, il est rejouable sans effet.
    "checkout.session.async_payment_succeeded": sur_session_terminee,
    # ... ou échoue : sans cet événement, personne ne l'apprenait.
    "checkout.session.async_payment_failed": sur_paiement_differe_refuse,
    "invoice.paid": sur_facture_payee,
    "invoice.payment_failed": sur_prelevement_refuse,
    "customer.subscription.updated": sur_abonnement_modifie,
    "customer.subscription.deleted": sur_abonnement_supprime,
    # Un paiement remboursé, un paiement contesté : un INCIDENT, jamais une
    # révocation automatique (voir `_signaler_un_paiement_repris`). La liste
    # reste fermée : tout autre événement est rendu « non traité », sans
    # erreur.
    "charge.refunded": sur_remboursement,
    "charge.dispute.created": sur_contestation,
}


def traiter(evenement: dict[str, Any]) -> str:
    """Aiguille un evenement Stripe verifie. Retourne un verdict pour le journal."""
    type_evenement = str(evenement.get("type") or "")
    traitement = _TRAITEMENTS.get(type_evenement)
    if traitement is None:
        return f"type « {type_evenement} » non traite"

    objet = ((evenement.get("data") or {}).get("object")) or {}
    if not isinstance(objet, dict):
        raise EvenementInexploitable(
            f"Evenement {type_evenement} sans objet exploitable."
        )
    return traitement(objet)

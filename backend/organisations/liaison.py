"""Liaison entre une génération et le portefeuille de son organisation (lot 4).

Le cahier des charges (§11) pose deux règles :

- **débit au lancement de la génération** ;
- **remboursement automatique en cas d'échec définitif**.

Le mot « définitif » n'est pas décoratif. Dans ce dépôt, `JobStatus.FAILED` est
un état **rattrapable** : l'administrateur relance un chapitre ou l'étude
entière depuis le tableau de bord, et le §13 décrit précisément ce parcours.
Rembourser à chaque passage en `FAILED` offrirait donc l'étude à quiconque
échoue une fois puis relance. Le remboursement est ici un acte explicite —
l'abandon —, jamais un effet de bord d'un statut.

## Coexistence avec le flux en service

Le flux Systeme.io actuel ne connaît pas les organisations : un crédit y est un
`Order` pré-créé porteur d'un lien Tally, déjà payé. Une commande sans
organisation ne doit donc **rien** débiter, et surtout pas échouer : ce serait
casser la production pour un module qui n'y est pas encore branché.

Le rattachement est explicite sur la commande, avec repli sur l'organisation du
client. Aucune devinette : si le rattachement est ambigu — un client membre de
deux organisations sans commande rattachée —, on ne choisit pas, on s'abstient
et on le trace.
"""
from __future__ import annotations

import logging
from datetime import datetime

from django.core.exceptions import ValidationError

from generation.models import GenerationJob

from . import credits
from .models import (
    MembreOrganisation,
    Organisation,
    StatutOrganisation,
    TypeMouvement,
)

_log = logging.getLogger(__name__)


def organisation_du_job(job: GenerationJob) -> Organisation | None:
    """Organisation à débiter, ou None si la commande n'en dépend pas.

    Trois sources, dans cet ordre :

    1. le rattachement explicite porté par la commande ;
    2. l'organisation dont le client est le contact ;
    3. l'unique organisation active dont il est membre.

    Une ambiguïté ne se résout pas au hasard : plusieurs organisations
    candidates rendent None, avec une trace. Débiter le mauvais portefeuille
    serait pire qu'un débit manquant, parce que personne ne le verrait.
    """
    rattachement = getattr(job.order, "organisation", None)
    if rattachement is not None:
        return rattachement  # type: ignore[no-any-return]

    client = job.order.customer
    par_contact = list(Organisation.objects.filter(contact=client)[:2])
    if len(par_contact) == 1:
        return par_contact[0]
    if len(par_contact) > 1:
        _log.warning(
            "Job %s : le client %s est contact de plusieurs organisations. "
            "Aucun débit : rattacher la commande explicitement.",
            job.id, client.email,
        )
        return None

    appartenances = list(
        MembreOrganisation.objects.filter(
            customer=client,
            revoque_le__isnull=True,
            organisation__statut=StatutOrganisation.ACTIVE,
        ).select_related("organisation")[:2]
    )
    if len(appartenances) == 1:
        return appartenances[0].organisation
    if len(appartenances) > 1:
        _log.warning(
            "Job %s : le client %s appartient à plusieurs organisations. "
            "Aucun débit : rattacher la commande explicitement.",
            job.id, client.email,
        )
    return None


def cout_en_credits(job: GenerationJob) -> int:
    """Coût de la génération, en crédits.

    Un livrable vaut un crédit dans l'offre actuelle : la page publique annonce
    « 2 crédits inclus » pour deux livrables. Le coût est néanmoins lu sur
    l'offre quand celle-ci le précise, parce que le cahier des charges exige
    qu'il soit « paramétrable par type de document, modifiable sans
    déploiement ».
    """
    cout = getattr(job.order.offer, "cout_en_credits", None)
    if isinstance(cout, int) and cout > 0:
        return cout
    return 1


#: La fiche qui porte les reprises d'épreuve (`job_regenerer`, `hors_espace`).
#: `.test` est un domaine réservé : aucune boîte n'existe derrière, et aucun
#: compte client ne peut s'y ouvrir.
ADRESSE_DES_ESSAIS_INTERNES = "essais-internes@evkha.test"


def est_un_essai_interne(job: GenerationJob) -> bool:
    """Le dossier appartient à la fiche des essais : il n'a aucun lecteur à qui écrire."""
    return str(job.order.customer.email).lower() == ADRESSE_DES_ESSAIS_INTERNES


def est_une_reprise_a_nos_frais(job: GenerationJob) -> bool:
    """La commande a-t-elle été créée par `job_regenerer` ?

    Ni l'identifiant préfixé `reprise-` ni la clé `reprise_de` ne prouvent
    rien seuls : une commande Systeme.io reçoit son identifiant ET son
    `raw_payload` du webhook, qui pourrait porter les deux (audit du
    11/09/2026). On exige donc un fait que la base seule peut confirmer : le
    dossier d'origine EXISTE et appartient au même client. L'identifiant de
    ce dossier n'est pas secret — le client le voit dans l'adresse de ses
    livrables. Ce qui protège, c'est qu'il faudrait en plus maîtriser le
    contenu d'un webhook Systeme.io, authentifié par son secret ; et l'enjeu
    se borne alors à une génération à nos frais pour ce même client.
    """
    commande = job.order
    brut = commande.raw_payload if isinstance(commande.raw_payload, dict) else {}
    origine = str(brut.get("reprise_de") or "")
    if not origine or not str(commande.systeme_order_id).startswith(
        f"reprise-{origine[:8]}-"
    ):
        return False
    try:
        return (
            GenerationJob.objects.filter(id=origine, order__customer_id=commande.customer_id)
            .exclude(order=commande)
            .exists()
        )
    except (ValueError, ValidationError):
        return False


def reference_de_debit(job: GenerationJob) -> str:
    """Clé d'idempotence d'un débit. Stable sur toute la vie du job."""
    return f"job:{job.id}"


def reference_de_retablissement(job: GenerationJob) -> str:
    """Clé du débit qui REPREND un crédit restitué par erreur (`retablir_job`)."""
    return f"{reference_de_debit(job)}:retabli"


def _reference_en_vigueur(job: GenerationJob, organisation: Organisation) -> str:
    """La référence du débit qui paie AUJOURD'HUI cette étude.

    Celle du débit d'origine, sauf après un rétablissement : c'est alors le
    débit de reprise qui paie l'étude, et c'est lui qu'un remboursement
    ultérieur doit viser. Sans cette distinction, une seconde annulation
    butait sur le remboursement déjà écrit pour la référence d'origine et ne
    rendait rien — le client aurait payé une étude annulée.
    """
    reprise = reference_de_retablissement(job)
    if credits.portefeuille_de(organisation).mouvements.filter(
        type=TypeMouvement.DEBIT, reference=reprise
    ).exists():
        return reprise
    return reference_de_debit(job)


def debiter_pour_job(job: GenerationJob) -> tuple[bool, str]:
    """Débite le portefeuille au lancement. Retourne (autorise, raison).

    Trois issues, et il faut les distinguer :

    - **pas d'organisation** → autorisé sans débit. C'est le flux Systeme.io en
      service, déjà payé autrement ;
    - **déjà débité** → autorisé. Une relance d'étude ne repaie pas. C'est le
      point le plus facile à rater : traiter le refus d'un double débit comme
      un échec bloquerait toute reprise sur incident, alors que la reprise est
      précisément ce que le §13 demande ;
    - **solde insuffisant ou organisation suspendue** → refusé. « Commande
      bloquée, aucun découvert. »
    """
    # Une reprise « à l'identique » lancée depuis la console est À NOS FRAIS :
    # c'est ce que `job_regenerer` promet. Mais sa commande n'a pas
    # d'organisation, et `organisation_du_job` la retrouve par le CONTACT — si
    # bien que refaire le dossier d'une cliente lui aurait débité un crédit
    # (constaté le 11/09/2026, en préparant la reprise du dossier `f7f2fad9`).
    # Le garde-fou est ici, dans la couche qui tient l'argent : c'est elle qui
    # débite, quelle que soit la porte d'appel (règle 4).
    if est_une_reprise_a_nos_frais(job):
        return True, "Reprise à nos frais : aucun crédit débité."

    organisation = organisation_du_job(job)
    if organisation is None:
        return True, "Commande sans organisation : aucun crédit débité."

    # Le remboursement CLÔT l'étude. Sans ce garde-fou, la suite du code
    # rencontrerait la ligne de débit d'origine — toujours présente — et
    # conclurait « déjà débité, on relance sans repayer », alors que les
    # crédits sont retournés au client : l'étude serait produite gratuitement.
    #
    # Le contrôle est ici, dans la couche qui tient l'argent, et non dans la
    # vue de relance : une seconde porte d'appel apparaîtrait un jour, et elle
    # n'y penserait pas (règle 4).
    if credits_restitues(job):
        return False, (
            "Les crédits de cette étude ont été restitués : elle ne peut plus "
            "être relancée. Passez une nouvelle commande."
        )

    # Le droit se verifie AVANT le debit, et dans la couche qui tient l'argent
    # — pas dans la vue de commande. Une seconde porte d'appel apparaitra un
    # jour, et elle n'y penserait pas (regle 4).
    #
    # Mais seulement pour un débit NEUF. Une étude déjà payée ne se juge pas
    # sur les crédits qu'il reste : une acheteuse à l'unité d'un business plan
    # et d'une étude de concurrence voyait la relance de son business plan
    # refusée — « Le crédit qu'il vous reste ne couvre pas cette étude » —
    # parce que le seul droit restant était celui de l'autre étude (revue du
    # 29/09/2026). Même principe que `credits.debiter` : l'idempotence se
    # constate avant le solde.
    deja_payee = credits.portefeuille_de(organisation).mouvements.filter(
        type=TypeMouvement.DEBIT, reference=reference_de_debit(job)
    ).exists()
    if not deja_payee:
        autorise, motif = credits.peut_commander_ce_livrable(
            organisation, str(job.deliverable_type)
        )
        if not autorise:
            return False, motif

    cout = cout_en_credits(job)
    try:
        credits.debiter(
            organisation, cout,
            reference=reference_de_debit(job),
            motif=f"Génération {job.deliverable_type} · commande {job.order.systeme_order_id}",
            # Le debit porte le meme marquage que l'achat : c'est ce qui rend
            # la soustraction possible etude par etude. Un debit anonyme
            # laisserait le droit intact et permettrait d'en commander une
            # seconde avec le meme credit.
            livrable=str(job.deliverable_type),
        )
    except credits.MouvementDejaEnregistreError:
        return True, "Débit déjà passé pour cette étude : relance sans nouveau débit."
    except credits.SoldeInsuffisantError as refus:
        return False, str(refus)
    except credits.OrganisationSuspendueError as refus:
        return False, str(refus)

    return True, f"{cout} crédit(s) débité(s), solde restant {credits.solde(organisation)}."


def credits_restitues(job: GenerationJob) -> bool:
    """Les crédits de cette étude ont-ils déjà été rendus ?

    Lu dans le journal, jamais mémorisé sur le job : un second champ pourrait
    dire l'inverse du journal, et c'est le journal qui fait foi sur le solde
    (règle 5).

    Cette question n'existait pas, et son absence ouvrait un trou de caisse.
    `debiter_pour_job` traite une référence déjà consommée comme « autorisé,
    pas de nouveau débit » — ce qui est juste pour une relance ordinaire. Mais
    après un remboursement, la ligne de débit existe toujours : la relance
    passait donc le contrôle et produisait l'étude **gratuitement**. C'est
    exactement le risque que la docstring ci-dessous nommait, sans que rien ne
    l'empêche.
    """
    organisation = organisation_du_job(job)
    if organisation is None:
        return False
    return (
        credits.portefeuille_de(organisation)
        .mouvements.filter(
            type=TypeMouvement.REMBOURSEMENT,
            reference=_reference_en_vigueur(job, organisation),
        )
        .exists()
    )


def rembourser_job(job: GenerationJob, *, motif: str) -> bool:
    """Restitue les crédits d'une étude **définitivement** abandonnée.

    À n'appeler que sur un abandon explicite, jamais depuis la bascule en
    `FAILED` : un job en échec est rattrapable, et rembourser à ce moment-là
    offrirait l'étude à qui échoue puis relance.

    Cette fonction existait, était testée, et **n'était appelée par aucun
    chemin du produit** — seulement par ses propres tests. Le module `credits`
    annonce en tête « Aucun crédit perdu sur échec » : la garantie était écrite
    deux fois et tenue zéro fois (règles 1 et 8). Un abonné payait un crédit
    pour un document qu'il ne recevait pas.

    Retourne Vrai si un remboursement a été écrit.
    """
    organisation = organisation_du_job(job)
    if organisation is None:
        return False
    try:
        credits.rembourser(
            organisation, reference=_reference_en_vigueur(job, organisation), motif=motif
        )
    except credits.MouvementDejaEnregistreError as raison:
        # Soit rien n'a été débité, soit le remboursement est déjà passé. Dans
        # les deux cas il n'y a rien à faire, et ce n'est pas une erreur.
        _log.info("Job %s : aucun remboursement à écrire — %s", job.id, raison)
        return False
    _log.info("Job %s : crédits restitués à %s.", job.id, organisation)
    return True


def retablir_job(job: GenerationJob, *, auteur: str) -> tuple[bool, str]:
    """Défait l'annulation d'une étude annulée PAR ERREUR. Retourne (fait, message).

    ## Le cas qui l'a rendue nécessaire

    29/09/2026, business plan `cb59cede` : tombé en échec au socle, il
    attendait sa relance une fois le défaut corrigé. Il a été annulé par
    erreur ; l'annulation a rendu le crédit, et une étude remboursée ne se
    relance plus (`debiter_pour_job`). Le seul recours restant était de
    repasser commande — questionnaire et pièces jointes à refaire — ou une
    reprise à nos frais, invisible dans l'espace de la cliente.

    ## Ce que fait le rétablissement

    Il REPREND le crédit rendu, par une écriture de plus : le journal ne se
    corrige pas, il s'allonge. Le débit de reprise porte sa propre référence
    (`reference_de_retablissement`) et reflète exactement le remboursement —
    même quantité, même marquage, relus sur le journal, jamais fournis par
    l'appelant. La relance redevient possible, et ne débite rien de plus : le
    débit d'origine est toujours là.

    ## Ce qu'il ne fait PAS : toucher au statut

    Le runner ne s'arrête que sur `CANCELLED`. Rouvrir le dossier en `FAILED`
    laisserait une tâche encore active — celle qui finit son chapitre après
    l'annulation — reprendre sa route, et la relance en lancerait une seconde
    (revue du 29/09/2026). L'état se décide donc sur le JOURNAL, pas sur
    l'étiquette : un dossier annulé, ou repassé en échec par sa tâche après
    l'annulation, se rétablit dès qu'un remboursement existe.

    Refusé si le dossier a produit récemment (une tâche peut encore tourner),
    si le crédit rendu a déjà été dépensé (aucun découvert, §11), si rien n'a
    été rendu, ou si l'étude a déjà été rétablie une fois.
    """
    from django.utils import timezone  # noqa: PLC0415

    from generation.models import JobStatus  # noqa: PLC0415
    from generation.services import DELAI_SANS_PROGRESSION  # noqa: PLC0415

    if job.status not in (JobStatus.CANCELLED, JobStatus.FAILED):
        return False, "Seule une étude annulée ou en échec peut être rétablie."

    organisation = organisation_du_job(job)
    if organisation is None:
        return False, "Cette étude ne dépend d'aucune organisation : aucun crédit à reprendre."

    reprise = reference_de_retablissement(job)
    portefeuille = credits.portefeuille_de(organisation)
    if portefeuille.mouvements.filter(type=TypeMouvement.DEBIT, reference=reprise).exists():
        return False, "Cette étude a déjà été rétablie une fois : repassez commande."

    remboursement = portefeuille.mouvements.filter(
        type=TypeMouvement.REMBOURSEMENT, reference=reference_de_debit(job)
    ).first()
    if remboursement is None:
        return False, "Aucun crédit n'a été restitué pour cette étude : rien à rétablir."

    derniere = _derniere_activite(job)
    if derniere is not None and timezone.now() - derniere < DELAI_SANS_PROGRESSION:
        minutes = int(DELAI_SANS_PROGRESSION.total_seconds() // 60)
        return False, (
            "Cette étude a travaillé il y a moins de "
            f"{minutes} minutes : une tâche peut encore tourner. Réessayez plus tard."
        )

    try:
        credits.debiter(
            organisation,
            remboursement.quantite,
            reference=reprise,
            motif=f"Annulation par erreur rétablie · étude {str(job.id)[:8]}",
            # Le reflet exact du remboursement, marquage compris : un
            # crédit rendu fongible se reprend fongible.
            livrable=remboursement.livrable,
            auteur=auteur,
        )
    except credits.MouvementDejaEnregistreError:
        # Deux clics simultanés : le second arrive après le premier débit.
        return False, "Cette étude a déjà été rétablie une fois : repassez commande."
    except credits.SoldeInsuffisantError:
        return False, (
            "Le crédit restitué a déjà été utilisé pour une autre étude : "
            "impossible de le reprendre sans découvert."
        )
    except credits.OrganisationSuspendueError as refus:
        return False, str(refus)

    _log.info("Job %s : annulation rétablie par %s.", job.id, auteur or "?")
    return True, (
        f"Étude rétablie : {remboursement.quantite} crédit(s) repris (remboursement "
        f"« {remboursement.motif} » annulé), solde {credits.solde(organisation)}. "
        "Elle peut être relancée."
    )


def rendre_visible(job: GenerationJob) -> tuple[bool, str]:
    """Range une reprise terminée dans l'espace de l'organisation d'origine.

    ## Le cas qui l'a rendue nécessaire

    30/09/2026, business plan ÉCLORE `28a257bf` : une reprise « sans envoi »
    de `cb59cede`, faite à nos frais depuis la console. Le document était prêt
    mais introuvable dans l'espace de la cliente : la bibliothèque ne liste que
    les commandes RATTACHÉES à l'organisation (`order__organisation`), et
    `job_regenerer` crée une commande neuve sans rattachement. Même
    « Renvoyer » aurait envoyé le courriel sans que le document y apparaisse.

    ## Ce que fait le rattachement

    Il donne à la commande de la reprise l'organisation de la commande
    d'origine — et rien d'autre : aucune génération, aucun courriel, aucun
    crédit (la reprise reste à nos frais). L'envoi est une décision distincte.
    Seule une reprise prouvée (`est_une_reprise_a_nos_frais`), terminée, dont
    la commande d'origine est rattachée, peut être rangée : une organisation
    devinée montrerait le document d'un client à un autre.
    """
    from generation.models import JobStatus  # noqa: PLC0415

    commande = job.order
    if getattr(commande, "organisation_id", None) is not None:
        return True, "Déjà visible dans l'espace de son organisation."
    if not est_une_reprise_a_nos_frais(job):
        return False, "Ce dossier n'est pas une reprise faite depuis la console."
    if job.status != JobStatus.DONE:
        return False, f"Seule une reprise terminée se range (statut : {job.status})."
    brut = commande.raw_payload if isinstance(commande.raw_payload, dict) else {}
    origine = (
        GenerationJob.objects.select_related("order__organisation")
        .filter(id=str(brut.get("reprise_de") or ""), order__customer_id=commande.customer_id)
        .first()
    )
    organisation = getattr(origine.order, "organisation", None) if origine else None
    if organisation is None:
        return False, (
            "La commande d'origine n'est rattachée à aucune organisation : rien à deviner."
        )
    type(commande).objects.filter(pk=commande.pk).update(organisation=organisation)
    commande.organisation = organisation
    _log.info("Job %s : reprise rangée dans l'espace de %s.", job.id, organisation)
    return True, "Reprise rangée dans l'espace de l'organisation d'origine."


def _derniere_activite(job: GenerationJob) -> datetime | None:
    """Le dernier signe de vie du dossier : un chapitre touché, ou son lancement."""
    dernier = (
        job.chapters.order_by("-updated_at").values_list("updated_at", flat=True).first()
    )
    reperes = [d for d in (dernier, job.started_at) if d is not None]
    return max(reperes) if reperes else None

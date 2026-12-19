from __future__ import annotations

import json
import uuid as _uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.db.models import Sum
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

from catalog.models import DeliverableType, Offer
from customers.models import Customer, CustomerType, Subscription, SubscriptionStatus
from generation.models import ChapterStatus, GenerationJob, JobStatus
from generation.rendering import VARIABLES_DE_MARQUE
from generation.services import bootstrap_generation_job, relaunch_generation_job
from generation.tasks import run_generation_job_task
from intake.models import IntakeSource, IntakeStatus, IntakeSubmission
from monitoring.models import IncidentSeverity, IncidentStatus, OperationalIncident
from orders.models import Order, OrderStatus
from organisations.liaison import ADRESSE_DES_ESSAIS_INTERNES

_MANUAL_OFFER_NAMES: dict[str, str] = {
    DeliverableType.MARKET_STUDY:      "Manuel — Étude de marché",
    DeliverableType.COMPETITOR_STUDY:  "Manuel — Étude de concurrence",
    DeliverableType.BUSINESS_PLAN:     "Manuel — Business Plan",
    DeliverableType.BUSINESS_STRATEGY: "Manuel — Stratégie Business",
}

_REQUIRED_VARS = ("SECTEUR", "PAYS", "PROJET", "ZONE")
_OPTIONAL_VARS = (
    "POSITIONNEMENT", "CLIENTELE_CIBLE", "MODELE_ECONOMIQUE",
    "ELEMENTS_A_RETENIR", "DEMANDES_SPECIFIQUES", "CONCURRENTS",
    "CAPITAL_INITIAL", "FORME_JURIDIQUE", "MODELE_REVENUS", "EQUIPE",
    "OBJECTIF_STRATEGIQUE", "HORIZON_PLANIFICATION",
    # Les variables de CHARTE viennent d'une liste unique : les recopier ici
    # les faisait diverger, et deux d'entre elles manquaient (regle 5).
    *VARIABLES_DE_MARQUE,
    "PHOTO_1", "PHOTO_2", "PHOTO_3",
    # Etat chiffre client (Brique 1) + verticales (check completude du gate)
    "INVESTISSEMENT_TOTAL", "APPORT", "EMPRUNT", "SUBVENTIONS",
    "CA_PREVISIONNEL", "EBE_PREVISIONNEL", "RESULTAT_NET_PREVISIONNEL",
    "TAUX_OCCUPATION", "SEUIL_RENTABILITE", "VERTICALES",
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _decimal_default(obj: object) -> str:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, UUID):
        return str(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _json(data: Any, status: int = 200) -> JsonResponse:
    return JsonResponse(
        json.loads(json.dumps(data, default=_decimal_default)),
        status=status,
        safe=False,
    )


def _phase0_plan_observability(job: GenerationJob) -> dict[str, Any]:
    plan = job.phase0_plan or ""
    return {
        "exists": bool(plan.strip()),
        "chars": len(plan),
        "preview": plan[:500] if plan else "",
    }


def _job_summary(
    job: GenerationJob,
    *,
    pdf_download_url: str | None = None,
    delivery_status: str | None = None,
) -> dict[str, Any]:
    from generation.services import (  # noqa: PLC0415
        duree_sans_progression,
        generation_interrompue,
    )

    chapters_qs = list(job.chapters.all())
    done = sum(1 for c in chapters_qs if c.status == ChapterStatus.DONE)
    # `interrompue` est CALCULEE ICI et non deduite par le front. La regle « un
    # dossier sans progression depuis vingt minutes n'est plus en cours » vit
    # dans `generation.services` ; la recalculer en TypeScript ferait deux
    # sources pour la meme verite, et elles auraient diverge (regle 5).
    #
    # C'est deja arrive sur ce meme bouton : le front decidait `failed ||
    # cancelled` pendant que le backend acceptait davantage, et le bouton etait
    # donc cache exactement dans le cas qui l'a fait ecrire — la generation
    # d'une cliente tuee par un deploiement le 09/08/2026, restee « en cours »
    # soixante-seize minutes.
    silence = duree_sans_progression(job)
    # Les compteurs de cache existaient sur `ChapterGeneration` depuis la
    # migration 0014 et n'etaient lisibles que dans l'admin Django. Une
    # affirmation sur le cache — « il marche », « il reste 40 % a gagner » —
    # n'etait donc pas verifiable depuis l'exterieur, et c'est exactement le
    # chemin par lequel une entree de journal de 2026-08 a fait conclure a un
    # gain deja acquis (regle 8 : une conclusion tiree du mauvais artefact est
    # pire qu'un silence).
    #
    # La somme ne coute aucune requete : `chapters_qs` est deja materialise.
    # `part_lue` est le rapport qui tranche : le socle, la base concurrents et
    # la consigne de livrable sont identiques pour tous les chapitres d'un
    # dossier, donc un dossier sain lit beaucoup et n'ecrit qu'une fois.
    cache_lu = sum(c.cache_read_tokens for c in chapters_qs)
    cache_ecrit = sum(c.cache_write_tokens for c in chapters_qs)
    return {
        "id": str(job.id),
        "deliverable_type": job.deliverable_type,
        "interrompue": generation_interrompue(job),
        "minutes_sans_progression": (
            int(silence.total_seconds() // 60) if silence is not None else None
        ),
        "status": job.status,
        # "blocked" = gate qualite KO : le document n'est PAS parti chez le
        # client ; livraison manuelle possible via redeliver (decision admin).
        "qa_status": job.qa_status,
        "total_cost_eur": str(job.total_cost_eur),
        "budget_eur": str(job.budget_eur),
        "chapters_done": done,
        "chapters_total": len(chapters_qs),
        "cache_read_tokens": cache_lu,
        "cache_write_tokens": cache_ecrit,
        "cache_part_lue": (
            round(cache_lu / (cache_lu + cache_ecrit), 3)
            if (cache_lu + cache_ecrit)
            else None
        ),
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
        "order_id": str(job.order_id),
        "error_message": job.error_message or None,
        "phase0_plan": _phase0_plan_observability(job),
        "pdf_download_url": pdf_download_url,
        "delivery_status": delivery_status,
    }


def _order_summary(order: Order) -> dict[str, Any]:
    return {
        "id": str(order.id),
        "systeme_order_id": order.systeme_order_id,
        "status": order.status,
        "offer_name": order.offer.name,
        "offer_slug": order.offer.slug,
        "deliverable_type": order.offer.deliverable_type,
        "is_subscription": order.offer.is_subscription,
        "is_extra_credit": order.offer.is_extra_credit,
        "parent_order_id": str(order.parent_order_id) if order.parent_order_id else None,
        "period_year_month": order.period_year_month,
        "customer_email": order.customer.email,
        "customer_id": str(order.customer_id),
        "purchased_at": order.purchased_at.isoformat() if order.purchased_at else None,
        "created_at": order.created_at.isoformat(),
    }


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------


@require_GET
@csrf_exempt
def overview(request: HttpRequest) -> JsonResponse:
    """Vue d'ensemble : metriques du jour + totaux."""
    now = timezone.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    last_30 = now - timedelta(days=30)

    jobs_total = GenerationJob.objects.count()
    jobs_today = GenerationJob.objects.filter(created_at__gte=today_start).count()
    jobs_running = GenerationJob.objects.filter(status=JobStatus.RUNNING).count()
    jobs_failed = GenerationJob.objects.filter(status=JobStatus.FAILED).count()

    # Aggregation SQL native — evite de tirer N rows en memoire pour faire la somme.
    cost_agg = GenerationJob.objects.filter(created_at__gte=last_30).aggregate(
        total=Sum("total_cost_eur")
    )
    cost_30d: Decimal = cost_agg["total"] or Decimal("0")

    incidents_open = OperationalIncident.objects.filter(status=IncidentStatus.OPEN).count()
    incidents_critical = OperationalIncident.objects.filter(
        status=IncidentStatus.OPEN,
        severity__in=[IncidentSeverity.HIGH, IncidentSeverity.CRITICAL],
    ).count()

    customers_total = Customer.objects.count()
    subscriptions_active = Subscription.objects.filter(status=SubscriptionStatus.ACTIVE).count()
    orders_waiting = Order.objects.filter(status=OrderStatus.WAITING_INTAKE).count()

    return _json(
        {
            "jobs": {
                "total": jobs_total,
                "today": jobs_today,
                "running": jobs_running,
                "failed": jobs_failed,
            },
            "cost_30d_eur": str(cost_30d),
            "incidents": {"open": incidents_open, "critical_or_high": incidents_critical},
            "customers": {"total": customers_total},
            "subscriptions": {"active": subscriptions_active},
            "orders": {"waiting_intake": orders_waiting},
        }
    )


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------


@require_GET
@csrf_exempt
def jobs_list(request: HttpRequest) -> JsonResponse:
    """Liste des jobs recents (50 max), filtrable par ?status=."""
    from delivery.models import DeliveryBatch  # noqa: PLC0415
    from documents.models import ArtifactKind, ArtifactStatus, DocumentArtifact  # noqa: PLC0415

    status_filter = request.GET.get("status")
    # `prefetch_related("chapters")` : `_job_summary` materialise les chapitres
    # de chaque dossier (compte des chapitres faits, compteurs de cache). Sans
    # ce prefetch, la liste faisait une requete par dossier affiche — cinquante
    # requetes pour un ecran. Le prefetch en fait une pour les cinquante.
    qs = (
        GenerationJob.objects.select_related("order__offer", "order__customer")
        .prefetch_related("chapters")
        .order_by("-created_at")
    )
    if status_filter:
        qs = qs.filter(status=status_filter)
    jobs = list(qs[:50])

    job_ids = [j.id for j in jobs]
    order_ids = [j.order_id for j in jobs]

    # Un seul SELECT pour tous les PDFs prêts (order asc → la dernière URL par job_id gagne)
    pdf_urls: dict[UUID, str] = {
        a.job_id: a.download_url
        for a in DocumentArtifact.objects.filter(
            job_id__in=job_ids,
            kind__in=(ArtifactKind.PDF, ArtifactKind.GAMMA_PDF),
            status=ArtifactStatus.READY,
        ).exclude(download_url="").order_by("created_at")
    }
    # Un seul SELECT pour le dernier batch de livraison par commande
    delivery_statuses: dict[UUID, str] = {
        b.order_id: b.status
        for b in DeliveryBatch.objects.filter(order_id__in=order_ids).order_by("created_at")
    }

    items = [
        _job_summary(
            j,
            pdf_download_url=pdf_urls.get(j.id),
            delivery_status=delivery_statuses.get(j.order_id),
        )
        for j in jobs
    ]
    return _json(items)


@require_http_methods(["POST"])
@csrf_exempt
def job_assembler(request: HttpRequest, job_id: str) -> JsonResponse:
    """Assemble le document d'un dossier DEJA en echec, sans rien regenerer.

    Depuis le 13/08/2026, un dossier qui s'arrete assemble ce qu'il a ecrit,
    au moment ou il s'arrete. Les dossiers tombes AVANT ce correctif n'ont
    jamais eu ce moment : leurs chapitres sont en base, payes, et sans
    document.

    Cette route rattrape ces cas-la, et servira a chaque fois qu'un assemblage
    aura echoue pour une raison qui lui est propre — disque plein, gabarit
    momentanement illisible. Elle ne coute RIEN au modele : c'est de la mise en
    page sur du texte deja produit.

    Aucun email : le document devient telechargeable, son envoi reste une
    decision.
    """
    from generation.tasks import _assembler_ce_qui_est_ecrit  # noqa: PLC0415

    try:
        job = GenerationJob.objects.select_related("order").get(id=job_id)
    except GenerationJob.DoesNotExist:
        return _json({"error": "Job not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid job id."}, status=400)

    ecrits = job.chapters.filter(status=ChapterStatus.DONE).count()
    if not ecrits:
        return _json(
            {
                "error": (
                    "Ce dossier n'a aucun chapitre ecrit : il n'y a rien a "
                    "assembler. Un document de couverture seule ferait croire "
                    "a un livrable."
                ),
                "job_id": str(job.id),
            },
            status=409,
        )

    _assembler_ce_qui_est_ecrit(job)

    from documents.models import ArtifactStatus  # noqa: PLC0415

    pret = job.artifacts.filter(status=ArtifactStatus.READY).count()
    return _json({
        "job_id": str(job.id),
        "chapitres_assembles": ecrits,
        "artefacts_prets": pret,
    })


@require_http_methods(["POST"])
@csrf_exempt
def job_supprimer(request: HttpRequest, job_id: str) -> JsonResponse:
    """Efface un dossier RATÉ, et écrit dans le journal ce qu'il emporte.

    ## Ce que la suppression touche, et ce qu'elle ne touche pas

    Partent avec le dossier : ses chapitres, son socle, ses faits de cohérence,
    ses documents. Restent : la COMMANDE et le BRIEF du client — ils ne
    dépendent pas du dossier, c'est lui qui pointe vers eux — ainsi que les
    incidents, qui se détachent au lieu de disparaître. Un dossier supprimé ne
    fait donc perdre ni les réponses du client ni la trace de ce qui a échoué.

    ## Pourquoi seulement les dossiers ratés

    Un dossier abouti porte le livrable payé par un client. Cette route refuse
    donc tout ce qui n'est pas en échec : la commodité de faire le ménage ne
    justifie pas de pouvoir effacer une commande honorée d'un appel.

    ## Le coût part au journal AVANT de disparaître

    `total_cost_eur` EST la comptabilité de ce projet — il n'existe aucun
    registre séparé. Supprimer un dossier qui a dépensé 4,29 € fait donc
    disparaître ces 4,29 € de partout. On les écrit en WARNING avant l'effacement :
    la dépense a eu lieu, elle doit rester lisible quelque part.
    """
    try:
        job = GenerationJob.objects.select_related("order__customer").get(id=job_id)
    except GenerationJob.DoesNotExist:
        return _json({"error": "Job not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid job id."}, status=400)

    if job.status != JobStatus.FAILED:
        return _json(
            {
                "error": (
                    "Seul un dossier en échec peut être supprimé. Celui-ci est "
                    f"« {job.status} » : annulez-le d'abord si c'est voulu."
                ),
                "status": str(job.status),
            },
            status=409,
        )

    trace = {
        "job_id": str(job.id),
        "deliverable_type": str(job.deliverable_type),
        "customer_email": job.order.customer.email,
        "total_cost_eur": str(job.total_cost_eur),
        "chapitres": job.chapters.count(),
        "error_message": (job.error_message or "")[:300],
    }

    import logging  # noqa: PLC0415

    logging.getLogger(__name__).warning(
        "SUPPRESSION dossier %s (%s, client %s) : %s EUR reellement depenses "
        "sortent du grand livre, %s chapitre(s) effaces. Motif d'echec : %s",
        trace["job_id"], trace["deliverable_type"], trace["customer_email"],
        trace["total_cost_eur"], trace["chapitres"], trace["error_message"],
    )

    trace["fichiers_effaces"] = _effacer_les_fichiers(job)
    job.delete()
    return _json({"supprime": trace}, status=200)


def _effacer_les_fichiers(job: GenerationJob) -> int:
    """Efface du DISQUE les documents du dossier. Retourne le nombre effacé.

    ## Pourquoi ce n'est pas automatique

    Supprimer un `GenerationJob` efface en cascade la LIGNE de chaque
    `DocumentArtifact`, pas le fichier qu'elle décrit : Django ne touche jamais
    au disque. Le `.docx` et le `.pdf` restaient donc sous
    `MEDIA_ROOT/livrables/`, et leur lien signé continuait de répondre jusqu'à
    son échéance.

    Signalé par la cliente le 12/08/2026, sur les dossiers effacés le matin
    même : « les anciens docs téléchargés restaient encore intègres alors que
    cela correspondait à d'anciens livrables ». Un document qu'on croit
    supprimé et qui se télécharge encore n'est pas un détail de ménage — c'est
    la promesse de la suppression qui est fausse.

    ## Pourquoi un échec d'effacement ne fait pas échouer la suppression

    Le dossier DOIT disparaître, même si un fichier est verrouillé par un autre
    processus ou déjà absent. On journalise et on continue : laisser le dossier
    en base au motif qu'un fichier résiste rendrait la suppression impossible
    au moment précis où elle est demandée.
    """
    import logging  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    from django.conf import settings  # noqa: PLC0415

    racine = Path(str(getattr(settings, "MEDIA_ROOT", "") or "media"))
    journal = logging.getLogger(__name__)
    effaces = 0

    for artefact in job.artifacts.all():
        cle = (artefact.storage_key or "").strip()
        if not cle:
            continue
        chemin = racine / cle
        try:
            chemin.unlink(missing_ok=True)
            effaces += 1
        except OSError:
            journal.warning(
                "Suppression %s : fichier %s non efface (il reste sur le disque).",
                job.id, chemin, exc_info=True,
            )
    return effaces


@require_http_methods(["POST"])
@csrf_exempt
def job_regenerer(request: HttpRequest, job_id: str) -> JsonResponse:
    """Refait un dossier À L'IDENTIQUE : même brief, socle neuf, budget neuf.

    ## Pourquoi la relance ordinaire ne suffisait pas

    `job_relaunch` réécrit les chapitres en échec d'un dossier EXISTANT. Elle
    ne reconstruit jamais le socle, et elle ne recale le budget que si aucun
    chapitre n'est terminé. Un dossier qui a consommé son plafond sur un socle
    défectueux est donc définitivement clos : le plafond appliqué est
    `min(budget du dossier, table du livrable)`, un minimum qu'aucune valeur
    saisie ne franchit.

    Mesuré le 12/08/2026 sur le business plan `2a8872d0` : socle sans
    concurrents, chapitre 7 mort cinq fois, 4,19 € dépensés sur 5,50 €.

    ## Pourquoi pas `create_generation`

    Elle FILTRE le brief sur `_REQUIRED_VARS + _OPTIONAL_VARS`. Sur le brief
    réel de ce dossier, dix variables sur vingt-huit disparaissaient — près de
    6 600 signes de réponses client, dont `RESUME_EXECUTIF`,
    `PARCOURS_PORTEUR` et `OFFRE`. Pour un business plan dont le chapitre 1
    s'appelle « Résumé exécutif » et le chapitre 2 « Présentation du porteur de
    projet », c'est rédhibitoire — et le filtre est SILENCIEUX : on aurait payé
    une génération pour un document plus pauvre que celui qu'on répare.

    Les deux listes ont divergé parce qu'aucun chemin ne les confrontait : le
    questionnaire de l'espace client est bien plus riche que ce que la
    génération manuelle accepte. On ne les réconcilie pas ici — on RECOPIE le
    brief tel quel, ce qui rend la question sans objet (règle 5 : la
    soumission d'origine est la seule source de ce que la cliente a répondu).

    ## Ce que la reprise ne fait pas

    Elle ne touche NI au dossier d'origine, ni aux crédits du client : la
    reprise passe par l'offre manuelle, comme toute reprise à nos frais. Le
    coût déjà engagé reste inscrit là où il a eu lieu — c'est la vérité
    comptable, et le nouveau dossier repart de zéro avec le plafond de son
    livrable.
    """
    try:
        job = GenerationJob.objects.select_related(
            "order__customer", "order__projet__client"
        ).get(id=job_id)
    except GenerationJob.DoesNotExist:
        return _json({"error": "Job not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid job id."}, status=400)

    from generation.services import generation_interrompue  # noqa: PLC0415

    # Un dossier qui travaille VRAIMENT ne se refait pas : on paierait deux
    # générations pour le même client. L'exception se MESURE — un dossier tué
    # par un déploiement reste « en cours » sans que rien ne le fabrique.
    if job.status == JobStatus.RUNNING and not generation_interrompue(job):
        return _json(
            {"error": "Ce dossier tourne encore. Annulez-le avant de le refaire."},
            status=409,
        )

    soumission = IntakeSubmission.objects.filter(order=job.order).first()
    if soumission is None or not soumission.normalized_variables:
        # Sans brief, une reprise « à l'identique » n'a aucun sens : elle
        # produirait un document sur des réponses vides en le présentant comme
        # une reprise. Règle 1 — on refuse bruyamment.
        return _json(
            {
                "error": (
                    "Aucun brief exploitable pour ce dossier : impossible de le "
                    "refaire à l'identique."
                ),
                "job_id": str(job.id),
            },
            status=409,
        )

    offre, _ = Offer.objects.get_or_create(
        slug=f"manuel-{job.deliverable_type.replace('_', '-')}",
        defaults={
            "name": _MANUAL_OFFER_NAMES[str(job.deliverable_type)],
            "deliverable_type": job.deliverable_type,
            "is_active": True,
        },
    )

    # `{"sans_envoi": true}` : le document est assemblé et téléchargeable,
    # mais AUCUN courriel ne part. Pour une reprise de validation, dont on veut
    # lire le résultat avant que le client le reçoive — l'envoi se fait ensuite
    # par « Renvoyer », qui est une décision. Sans ce drapeau, la reprise livre
    # comme n'importe quel dossier : c'est le comportement d'avant.
    try:
        corps_requete = json.loads(request.body.decode("utf-8") or "{}")
    except (json.JSONDecodeError, ValueError):
        corps_requete = {}
    sans_envoi = isinstance(corps_requete, dict) and corps_requete.get("sans_envoi") is True
    # `{"hors_espace": true}` : la reprise est une ÉPREUVE, pas un document du
    # client. Elle part sur la fiche des essais internes, sans projet : elle
    # n'apparaît donc dans aucun espace client, et aucun courriel ne part —
    # il n'y a personne à qui écrire. Demandé le 11/12/2026, pour rejouer le
    # brief du premier bêta-testeur (`8d7c66a6`) après correction des
    # consignes et comparer les deux documents, sans rien poser chez lui.
    hors_espace = isinstance(corps_requete, dict) and corps_requete.get("hors_espace") is True
    if hors_espace:
        sans_envoi = True
    # `{"memoire": true}` : la reprise passe par la mémoire de l'étude
    # (`generation/memoire/`), même quand le réglage global est coupé. C'est
    # l'épreuve réelle de la mémoire sur UN dossier, à nos frais, avant de
    # l'ouvrir aux commandes des clients (29/09/2026).
    avec_memoire = isinstance(corps_requete, dict) and corps_requete.get("memoire") is True

    # La reprise garde la FICHE CLIENT de la commande d'origine, et la charte
    # ACTUELLE de cette fiche. Avant le 14/11/2026, elle perdait le projet et
    # recopiait une marque figée dans le brief : reprendre la stratégie
    # Dibitek `d319a9e5` aurait réimprimé le nom et le logo d'un autre client,
    # alors même que le correctif d'identité était en ligne.
    projet = None if hors_espace else job.order.projet
    variables = dict(soumission.normalized_variables)
    if hors_espace:
        destinataire, _ = Customer.objects.get_or_create(
            email=ADRESSE_DES_ESSAIS_INTERNES,
            defaults={"company_name": "Essais internes EVKHA", "customer_type": CustomerType.B2B},
        )
    else:
        destinataire = job.order.customer
    if projet is not None:
        from organisations.commandes import appliquer_charte_du_projet  # noqa: PLC0415

        variables = appliquer_charte_du_projet(variables, projet)

    commande = Order.objects.create(
        customer=destinataire,
        offer=offre,
        projet=projet,
        # L'identifiant PORTE la filiation : sans elle, un dossier repris est
        # indiscernable d'une commande manuelle ordinaire, et personne ne
        # saura dans six mois pourquoi ce client a deux business plans.
        systeme_order_id=f"reprise-{str(job.id)[:8]}-{_uuid.uuid4().hex[:8]}",
        status=OrderStatus.WAITING_INTAKE,
        raw_payload={
            "reprise_de": str(job.id),
            **({"sans_envoi": True} if sans_envoi else {}),
            **({"hors_espace": True} if hors_espace else {}),
        },
    )

    reprise = IntakeSubmission.objects.create(
        order=commande,
        source=IntakeSource.MANUAL,
        status=IntakeStatus.NORMALIZED,
        raw_payload={"reprise_de": str(job.id)},
        # VERBATIM. Aucun filtre, aucune normalisation, aucune valeur par
        # défaut : ce que la cliente a répondu, et rien d'autre.
        normalized_variables=variables,
        missing_fields=list(soumission.missing_fields or []),
    )

    try:
        nouveau = bootstrap_generation_job(reprise)
        if avec_memoire and not nouveau.memoire_active:
            GenerationJob.objects.filter(pk=nouveau.pk).update(memoire_active=True)
            nouveau.memoire_active = True
        run_generation_job_task.delay(str(nouveau.id))
    except Exception:
        import logging  # noqa: PLC0415
        logging.getLogger(__name__).exception("job_regenerer failed")
        return _json(
            {"error": "Erreur interne lors du bootstrap de la reprise."}, status=500
        )

    return _json(
        {
            "job_id": str(nouveau.id),
            "reprise_de": str(job.id),
            "status": nouveau.status,
            "budget_eur": str(nouveau.budget_eur),
            "variables_reprises": len(reprise.normalized_variables),
            "sans_envoi": sans_envoi,
            "memoire": nouveau.memoire_active,
        },
        status=202,
    )


@require_GET
@csrf_exempt
def job_mesure(request: HttpRequest, job_id: str) -> JsonResponse:
    """Les trois nombres du livrable : figures, sources, chiffres hors socle.

    ## Pourquoi cette route existe

    « On doit atteindre le score de dix sur dix partout » (12/09/2026). Une
    promesse ne se vérifie pas ; trois nombres, si. Le comptage existait déjà
    en commande de gestion — mais une commande tourne sur la machine du
    développeur, et les dossiers du client vivent ICI. Une mesure qu'on ne
    peut pas prendre là où sont les documents ne sert à rien.

    ## Ce qu'elle coûte

    Rien en appels d'IA : elle re-rend le `.docx` depuis les chapitres déjà
    payés, le relit, et compte. Elle consomme en revanche du CPU pendant
    quelques secondes — c'est pourquoi elle est appelée à la demande, dossier
    par dossier, et jamais depuis une liste.

    ## Ce qu'elle n'écrit pas

    Rien. Ni artefact, ni verdict, ni incident : `verifier_livrable` est
    appelé avec `ouvrir_incident=False`. Mesurer ne doit pas changer ce qu'on
    mesure.
    """
    try:
        job = GenerationJob.objects.get(id=job_id)
    except GenerationJob.DoesNotExist:
        return _json({"error": "Job not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid job id."}, status=400)

    from generation.mesure import mesurer

    mesure = mesurer(job)
    return _json({
        "job_id": str(job.id),
        "deliverable_type": job.deliverable_type,
        **mesure.en_dict(),
    })


@require_GET
@csrf_exempt
def job_brief(request: HttpRequest, job_id: str) -> JsonResponse:
    """Le BRIEF client d'un dossier — les réponses qui ont produit le livrable.

    ## Pourquoi cette route existe

    Le 12/08/2026, le business plan `2a8872d0` s'est terminé sans son analyse
    concurrentielle. Le refaire proprement demandait un dossier neuf, et un
    dossier neuf demande le brief. Or les réponses vivent dans
    `IntakeSubmission.normalized_variables`, qu'AUCUNE route n'exposait : le
    seul recours était de les recopier à la main depuis l'administration
    Django, une vingtaine de champs, avec le risque de ne pas reproduire à
    l'identique le brief d'une cliente.

    Refaire un livrable est une opération normale — un défaut corrigé, un
    dossier à reprendre. Elle ne doit pas dépendre d'un copier-coller.

    ## Ce qu'elle ne fait pas

    Elle ne rend PAS `raw_payload` : la charge brute du formulaire porte des
    métadonnées de collecte (identifiants de champs, horodatages, parfois
    l'adresse de l'envoyeur) dont personne n'a besoin pour relancer une
    génération. On expose ce qui sert, pas tout ce qu'on a.
    """
    try:
        job = GenerationJob.objects.select_related("order").get(id=job_id)
    except GenerationJob.DoesNotExist:
        return _json({"error": "Job not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid job id."}, status=400)

    soumission = IntakeSubmission.objects.filter(order=job.order).first()
    if soumission is None:
        # Règle 1 : on ne rend pas un brief vide en faisant croire qu'il l'est.
        # Un dossier sans soumission existe (génération manuelle d'avant la
        # traçabilité) et le dire est plus utile qu'un `{}`.
        return _json(
            {
                "error": "Aucune soumission d'intake pour ce dossier.",
                "job_id": str(job.id),
            },
            status=404,
        )

    return _json({
        "job_id": str(job.id),
        "deliverable_type": job.deliverable_type,
        "customer_email": job.order.customer.email,
        "source": soumission.source,
        "status": soumission.status,
        "submitted_at": (
            soumission.submitted_at.isoformat() if soumission.submitted_at else None
        ),
        "missing_fields": list(soumission.missing_fields or []),
        "variables": dict(soumission.normalized_variables or {}),
    })


@require_GET
@csrf_exempt
def job_detail(request: HttpRequest, job_id: str) -> JsonResponse:
    """Detail d'un job : infos + chapitres + document."""
    try:
        job = GenerationJob.objects.select_related("order__offer", "order__customer").get(
            id=job_id
        )
    except GenerationJob.DoesNotExist:
        return _json({"error": "Job not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid job id."}, status=400)

    chapters = [
        {
            "number": c.chapter_number,
            "title": c.chapter_title,
            "prompt_key": c.prompt_key,
            "status": c.status,
            "cost_eur": str(c.cost_eur),
            # Ce que les tentatives REFUSÉES de ce chapitre ont coûté : en
            # base depuis le 08/08/2026, jamais montré. Le total du dossier le
            # compte ; sans cette ligne, l'écart entre le total et la somme
            # des chapitres ne s'expliquait pas.
            "cost_perdu_eur": str(c.cost_perdu_eur),
            "input_tokens": c.input_tokens,
            "output_tokens": c.output_tokens,
            "retry_count": c.retry_count,
            "error_message": c.error_message or None,
        }
        for c in job.chapters.order_by("chapter_number")
    ]

    # Artéfacts (PDF, DOCX…)
    artifacts = [
        {
            "id": str(a.id),
            "kind": a.kind,
            "status": a.status,
            "download_url": a.download_url,
        }
        for a in job.artifacts.all()
    ]

    # Statut de livraison (DeliveryBatch)
    from delivery.models import DeliveryBatch  # noqa: PLC0415
    delivery_batch = DeliveryBatch.objects.filter(order=job.order).order_by("-created_at").first()
    delivery_data = {
        "status": delivery_batch.status,
        "sent_at": delivery_batch.sent_at.isoformat() if delivery_batch.sent_at else None,
    } if delivery_batch else None

    pdf_artifact_url: str | None = next(
        (
            a["download_url"]
            for a in artifacts
            if a["kind"] in ("pdf", "gamma_pdf") and a["status"] == "ready" and a["download_url"]
        ),
        None,
    )

    data = _job_summary(
        job,
        pdf_download_url=pdf_artifact_url,
        delivery_status=delivery_batch.status if delivery_batch else None,
    )
    data["chapters"] = chapters
    data["artifacts"] = artifacts
    data["customer_email"] = job.order.customer.email
    data["customer_id"] = str(job.order.customer_id)
    data["offer_name"] = job.order.offer.name
    data["delivery"] = delivery_data
    data["phase0_plan"]["content"] = job.phase0_plan or ""
    data["qa_motifs"] = _motifs_du_dernier_controle(job)
    # Ce que la relecture finale a lu dans le document assemblé et fait
    # réécrire. L'étape existait dans le pipeline sans exister à l'écran :
    # « on doit voir l'agent contrôleur ici » (12/09/2026).
    data["controle_final"] = job.controle_final or None
    # Où l'argent est parti. `depense_non_ventilee` dit ce qu'aucun poste ne
    # porte : le coût entier pour un dossier d'avant la ventilation, zéro
    # depuis — un écart qui se lit, au lieu d'une ventilation supposée
    # complète (règle 1).
    from generation.cost import depense_non_ventilee  # noqa: PLC0415
    from generation.models import SocleDonnees  # noqa: PLC0415

    data["depenses_par_poste"] = job.depenses_par_poste or {}
    data["depense_non_ventilee_eur"] = str(depense_non_ventilee(job))
    data["socle_cost_eur"] = str(
        SocleDonnees.objects.filter(job=job).values_list("cost_eur", flat=True).first()
        or 0
    )
    # Ce que la génération a lu des documents déposés — et ce qu'elle n'a pas
    # lu, avec la raison. Le texte lui-même ne sort pas : l'écran dit QUOI a
    # été lu, pas le bilan du client.
    data["documents_client"] = [
        {
            "nom": d.nom,
            "statut": d.statut,
            "statut_libelle": d.get_statut_display(),
            "caracteres_extraits": d.caracteres_extraits,
            "caracteres_retenus": d.caracteres_retenus,
            "motif": d.motif,
            "depose_le": d.depose_le.isoformat() if d.depose_le else None,
            "texte_efface": d.texte_efface_le is not None,
        }
        for d in job.documents_client.defer("texte")
    ]
    # Le crédit de cette étude a-t-il été rendu ? Lu dans le JOURNAL, jamais
    # déduit du statut : un dossier annulé en file d'attente peut repasser en
    # échec quand sa tâche démarre, et rester remboursé. C'est ce fait qui
    # décide à l'écran entre « Rétablir » et « Relancer » — une relance après
    # remboursement serait refusée au premier débit.
    from organisations.liaison import credits_restitues  # noqa: PLC0415

    data["credits_restitues"] = credits_restitues(job)
    return _json(data)


def _motifs_du_dernier_controle(job: GenerationJob) -> list[dict[str, Any]]:
    """Ce que le dernier contrôle qualité a REPROCHÉ au document.

    ## Pourquoi le statut ne suffisait pas

    L'écran affichait « En attente de relecture » et rien d'autre. Cliente,
    12/08/2026 : « ça dit en attente de relecture pourtant rien ne se passe ».
    Elle avait doublement raison — aucune relecture n'était programmée, et
    surtout aucun écran ne disait POURQUOI le document était retenu. Pour lire
    les neuf motifs de son business plan, il a fallu interroger un incident
    par l'API.

    Un statut sans raison ne se corrige pas. C'est la règle 2 du dépôt vue de
    l'autre côté : un motif que le lecteur ne peut pas trouver ne vaut pas
    mieux qu'un silence — ici il n'y avait même pas de motif à trouver.

    On relit l'incident du dernier contrôle plutôt que de rejouer le gate :
    rejouer coûterait un rendu complet du document à chaque ouverture de la
    page, pour un verdict déjà calculé.
    """
    incident = (
        OperationalIncident.objects.filter(job=job, details__has_key="failures")
        .order_by("-created_at")
        .first()
    )
    if incident is None:
        return []

    echecs = incident.details.get("failures") or []
    return [
        {
            "check": str(echec.get("check", "")),
            "chapitre": echec.get("chapitre"),
            "detail": str(echec.get("detail", "")),
        }
        for echec in echecs
        if isinstance(echec, dict)
    ]


@csrf_exempt
@require_http_methods(["POST"])
def job_reverifier(request: HttpRequest, job_id: str) -> JsonResponse:
    """Rejoue le gate de livraison et met le verdict à jour. Zéro appel IA.

    ## Pourquoi ce recontrôle existe

    Le 10/08/2026, le dossier `026fecea` — dix chapitres propres, 1,94 € — a
    été bloqué par TROIS contrôles qui jugeaient le contrat structuré avec
    les yeux de l'ancien moteur : un chapitre fermé sur sa figure compté
    « tronqué », les cardinaux de concurrents ADDITIONNÉS entre chapitres
    (« 20 trouvés » que personne n'avait écrits), des annexes titrées dans la
    numérotation du contrat comptées zéro. Les contrôles ont été réparés —
    mais le verdict, lui, restait écrit en base, et le tableau de bord
    continuait d'afficher un blocage que plus rien ne justifiait.

    Un verdict doit pouvoir être rejoué quand le JUGE a changé : c'est la
    seule issue honnête entre livrer sous dérogation (assumer un blocage
    faux) et repayer une génération entière (3,50 €) pour un document déjà
    produit. Lecture seule sur le document ; seule l'étiquette change, dans
    les deux sens — un recontrôle peut aussi CONFIRMER un blocage, avec des
    motifs frais.
    """
    try:
        job = GenerationJob.objects.get(id=job_id)
    except GenerationJob.DoesNotExist:
        return _json({"error": "Job not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid job id."}, status=400)

    if job.status != JobStatus.DONE:
        return _json(
            {"error": f"Recontrôle impossible : job {job.status}, DONE attendu."},
            status=400,
        )

    from generation.gate import run_delivery_gate  # noqa: PLC0415
    from generation.models import QAStatus  # noqa: PLC0415

    rapport = run_delivery_gate(job)

    # `{"corriger": true}` : si le gate échoue encore, la boucle de correction
    # part en TÂCHE DE FOND — les chapitres fautifs se régénèrent avec leurs
    # motifs, sous le plafond du dossier, et le verdict s'écrit à la fin.
    # JAMAIS dans la requête : la première version y a laissé un 500 et un
    # chapitre fantôme en `running` quand le serveur a tué le worker à son
    # délai de garde (10/08/2026, `026fecea`). Une régénération est une
    # génération : elle vit là où vivent les générations.
    if not rapport.passed:
        corriger = False
        try:
            corps = json.loads(request.body.decode("utf-8") or "{}")
            corriger = bool(corps.get("corriger"))
        except (json.JSONDecodeError, ValueError):
            corriger = False
        if corriger:
            from generation.tasks import (  # noqa: PLC0415
                correction_en_cours,
                recontroler_et_corriger_task,
            )

            if correction_en_cours(str(job.id)):
                # Un second clic pendant la boucle en lançait une seconde,
                # payée elle aussi (audit du 26/09/2026).
                return _json(
                    {"job_id": str(job.id), "statut": "correction_deja_en_cours"},
                    status=409,
                )
            recontroler_et_corriger_task.delay(str(job.id))
            return _json(
                {"job_id": str(job.id), "statut": "correction_en_fond",
                 "echecs_avant": len(getattr(rapport, "failures", ()) or ())},
                status=202,
            )

    verdict = QAStatus.PASSED if rapport.passed else QAStatus.BLOCKED
    GenerationJob.objects.filter(pk=job.pk).update(qa_status=verdict)

    if not rapport.passed:
        # Motifs FRAIS : laisser l'ancien incident raconter d'anciens échecs
        # ferait relire un blocage périmé (règle 2 — un motif doit être
        # trouvable dans le document tel qu'il est).
        OperationalIncident.objects.create(
            title=f"Gate qualité (recontrôle) : toujours bloqué (job {job.id})",
            severity=IncidentSeverity.HIGH,
            job=job,
            order=job.order,
            details=rapport.as_details(),
        )

    return _json({
        "job_id": str(job.id),
        "qa_status": str(verdict),
        "passed": rapport.passed,
        "echecs": len(getattr(rapport, "failures", ()) or ()),
    })


@csrf_exempt
@require_http_methods(["POST"])
def job_redeliver(request: HttpRequest, job_id: str) -> JsonResponse:
    """Relance la livraison depuis le dashboard.

    - Job DONE  → PDF + email client (livraison complète). C'est aussi le
      chemin de FORÇAGE manuel quand le gate qualité a bloqué la livraison
      (qa_status="blocked") : l'admin assume la décision après relecture.
    - Job FAILED → PDF uniquement (admin), sans email au client.
      Cas typique : budget dépassé en fin de génération, document complet ou quasi-complet.
    """
    try:
        job = GenerationJob.objects.get(id=job_id)
    except GenerationJob.DoesNotExist:
        return _json({"error": "Job not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid job id."}, status=400)

    if job.status == JobStatus.DONE:
        from delivery.tasks import deliver_job_task  # noqa: PLC0415

        # C'est une DÉCISION, prise à l'écran après accord : le courriel repart
        # même si le dossier a déjà été livré. Les chemins automatiques, eux,
        # ne renvoient rien (`deliver_job`).
        deliver_job_task.delay(str(job.id), renvoi_voulu=True)
        return _json({"job_id": str(job.id), "status": "delivery_queued"}, status=202)

    if job.status == JobStatus.FAILED:
        has_chapters = job.chapters.filter(status=ChapterStatus.DONE).exists()
        if not has_chapters:
            return _json(
                {"error": "Aucun chapitre généré, impossible de produire le PDF."},
                status=400,
            )
        from delivery.tasks import generate_pdf_for_failed_job_task  # noqa: PLC0415
        generate_pdf_for_failed_job_task.delay(str(job.id))
        return _json({"job_id": str(job.id), "status": "pdf_queued"}, status=202)

    return _json(
        {"error": f"Statut non supporté pour cette action : {job.status}."},
        status=400,
    )


@csrf_exempt
@require_http_methods(["POST"])
def job_send_email(request: HttpRequest, job_id: str) -> JsonResponse:
    """Envoie l'email de livraison avec les artefacts existants (sans regenerer le PDF)."""
    try:
        job = GenerationJob.objects.get(id=job_id)
    except GenerationJob.DoesNotExist:
        return _json({"error": "Job not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid job id."}, status=400)

    if job.status != JobStatus.DONE:
        return _json(
            {"error": f"Job pas termine (statut : {job.status})."},
            status=400,
        )

    from documents.models import ArtifactKind, ArtifactStatus, DocumentArtifact  # noqa: PLC0415

    has_pdf = DocumentArtifact.objects.filter(
        job=job,
        kind__in=(ArtifactKind.PDF, ArtifactKind.GAMMA_PDF),
        status=ArtifactStatus.READY,
    ).exclude(download_url="").exists()
    if not has_pdf:
        return _json(
            {"error": "Aucun PDF prêt. Générez d'abord le document."},
            status=400,
        )

    from delivery.tasks import send_email_for_job_task  # noqa: PLC0415
    send_email_for_job_task.delay(str(job.id))
    return _json({"job_id": str(job.id), "status": "email_queued"}, status=202)


@csrf_exempt
@require_http_methods(["POST"])
def job_relaunch(request: HttpRequest, job_id: str) -> JsonResponse:
    """Relance un job échoué depuis le dashboard."""
    try:
        job = GenerationJob.objects.get(id=job_id)
    except GenerationJob.DoesNotExist:
        return _json({"error": "Job not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid job id."}, status=400)

    # Un dossier `running` est relançable À UNE CONDITION : qu'il ne progresse
    # plus. C'est le cas qu'aucun état ne couvrait, et c'est celui qui est
    # arrive le 09/08/2026 — une generation tuee par un deploiement, laissee
    # « en cours » soixante-seize minutes, avec la cliente qui rafraichit sa
    # page devant un document que plus rien ne fabrique.
    #
    # La condition n'est pas decorative : relancer un dossier qui travaille
    # VRAIMENT ferait tourner deux generations sur le meme job, donc payer deux
    # fois et ecrire deux fois les memes chapitres. Le refus reste donc la
    # regle, et l'exception se mesure (`generation_interrompue`) au lieu de se
    # decreter.
    #
    # Un dossier TERMINÉ avec un chapitre en échec est relançable, lui aussi.
    #
    # `run_generation_job` ne marque plus FAILED un dossier dont un chapitre a
    # coincé : il livre le reste avec un trou nommé, ce qui vaut infiniment
    # mieux que de perdre vingt-deux chapitres corrects. Mais la relance, elle,
    # n'a jamais appris cette nuance : elle n'acceptait que `failed` et
    # `cancelled`, si bien que le trou devenait DÉFINITIF.
    #
    # Mesuré sur la stratégie `0f9fb13a` (11/08/2026, cliente) : chapitre 0 —
    # la fiche projet — perdu sur un encadré d'une ligne de trop, vingt
    # chapitres livrés, et aucun moyen de récupérer le vingt-et-unième.
    #
    # La relance ne réécrit QUE les chapitres FAILED ou SKIPPED
    # (`relaunch_generation_job`) : les vingt autres sont conservés, et la
    # dépense se limite au trou.
    #
    # Avant de décider, on NORMALISE. Un chapitre resté « en cours » sur un
    # dossier terminé n'est ni fini ni en échec : il n'est rien, et le trou
    # devenait invisible ET définitif — la condition ci-dessous ne regarde que
    # les chapitres FAILED.
    #
    # Mesuré sur le business plan `2a8872d0` (12/08/2026) : chapitre 6 laissé
    # `running` par une boucle de correction qui n'est pas allée au bout,
    # dossier « terminé » à 20/22, et pour seul recours repayer 3,27 €.
    # `run_generation_job` ferme désormais ces états à la fin d'une génération ;
    # on le refait ici pour les dossiers DÉJÀ terminés avant le correctif, et
    # pour tout chemin qui aboutirait au même trou (règle 4 : la classe, pas le
    # cas). Sans effet sur un dossier sain.
    from generation.runner import fermer_les_chapitres_inacheves  # noqa: PLC0415
    from generation.services import (  # noqa: PLC0415
        DELAI_SANS_PROGRESSION,
        duree_sans_progression,
        generation_interrompue,
    )

    if job.status == JobStatus.DONE:
        fermer_les_chapitres_inacheves(job)

    # « Intervention requise » AVEC un chapitre en échec est le même trou, sous
    # un autre nom. Business plan de test `db3aa88d` (16/11/2026) : chapitre 5
    # mort sur une erreur de format, vingt et un chapitres écrits, et le
    # dossier — passé de `done` à `intervention_requise` à l'assemblage —
    # refusait la relance. Le correctif était en ligne, et le seul recours
    # restait de repayer une génération entière : exactement ce que ce bloc
    # existe pour éviter (règle 4, la classe et pas le statut).
    trou_a_combler = (
        job.status in (JobStatus.DONE, JobStatus.INTERVENTION_REQUISE)
        and job.chapters.filter(status=ChapterStatus.FAILED).exists()
    )
    relancable = (JobStatus.FAILED, JobStatus.CANCELLED)
    if (
        job.status not in relancable
        and not trou_a_combler
        and not generation_interrompue(job)
    ):
        silence = duree_sans_progression(job)
        if job.status == JobStatus.RUNNING and silence is not None:
            msg = (
                f"Ce dossier progresse encore (dernier chapitre il y a "
                f"{int(silence.total_seconds() // 60)} min). Le relancer ferait "
                "tourner deux générations sur le même dossier. Seuil "
                f"d'interruption : {int(DELAI_SANS_PROGRESSION.total_seconds() // 60)} min."
            )
        else:
            msg = (
                "Seuls les dossiers échoués, annulés, interrompus, ou terminés "
                "avec un chapitre en échec peuvent être relancés "
                f"(statut : {job.status})."
            )
        return _json({"error": msg}, status=400)

    # Une annulation REMBOURSE, et un job rembourse ne repart pas : le debit
    # est refuse au lancement. Sans ce controle, l'operateur voyait « relance
    # acceptee » puis un echec « credits restitues » plusieurs minutes plus
    # tard — le parcours « annuler puis relancer » etait casse sans le dire.
    from organisations.liaison import credits_restitues  # noqa: PLC0415

    if credits_restitues(job):
        return _json(
            {
                "error": (
                    "Les crédits de cette étude ont été restitués au client : "
                    "elle ne peut plus être relancée. Le client doit passer "
                    "une nouvelle commande."
                ),
                "code": "credits_restitues",
            },
            status=409,
        )

    relaunch_generation_job(job)
    run_generation_job_task.delay(str(job.id))
    return _json({"job_id": str(job.id), "status": job.status}, status=202)


@csrf_exempt
@require_http_methods(["POST"])
def job_cancel(request: HttpRequest, job_id: str) -> JsonResponse:
    """Annule un job en cours ou en attente depuis le dashboard.

    Le statut passe à CANCELLED immédiatement. Si un worker Celery traite
    encore le job, il s'arrêtera proprement après le chapitre en cours
    (le runner vérifie le statut avant chaque nouveau chapitre).
    Les chapitres non commencés (PENDING) sont marqués FAILED.
    """
    try:
        job = GenerationJob.objects.get(id=job_id)
    except GenerationJob.DoesNotExist:
        return _json({"error": "Job not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid job id."}, status=400)

    cancellable = (JobStatus.PENDING, JobStatus.RUNNING)
    if job.status not in cancellable:
        return _json(
            {"error": f"Ce job ne peut pas être annulé (statut : {job.status})."},
            status=400,
        )

    GenerationJob.objects.filter(pk=job.pk).update(status=JobStatus.CANCELLED)
    job.chapters.filter(status=ChapterStatus.PENDING).update(
        status=ChapterStatus.FAILED,
        error_message="Job annulé manuellement.",
    )

    # L'annulation est l'abandon EXPLICITE que `rembourser_job` attendait — et
    # que personne ne prononçait. La fonction existait, était testée, et n'était
    # appelée par aucun chemin du produit : l'abonné payait un crédit pour un
    # document qu'il ne recevait pas (règle 8).
    from organisations.liaison import rembourser_job  # noqa: PLC0415

    job.refresh_from_db(fields=["status"])
    restitue = rembourser_job(job, motif="Étude annulée avant livraison")

    return _json({
        "job_id": str(job.id),
        "status": "cancelled",
        "credits_restitues": restitue,
    })


@csrf_exempt
@require_http_methods(["POST"])
def job_retablir(request: HttpRequest, job_id: str) -> JsonResponse:
    """Défait une annulation faite PAR ERREUR : le crédit rendu est repris.

    L'annulation rend le crédit, et une étude remboursée ne se relance plus.
    Le 29/09/2026, un business plan en attente de relance a été annulé par
    erreur ; il ne restait qu'à tout recommander. Le rétablissement reprend le
    crédit (une écriture de plus au journal, rien d'effacé) et remet le dossier
    en échec : « Relancer » redevient possible, sans nouveau débit. La règle
    d'argent vit dans `liaison.retablir_job`, pas ici (règle 4).
    """
    try:
        job = GenerationJob.objects.select_related("order").get(id=job_id)
    except GenerationJob.DoesNotExist:
        return _json({"error": "Job not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid job id."}, status=400)

    from organisations.liaison import retablir_job  # noqa: PLC0415

    fait, message = retablir_job(job, auteur="console")
    if not fait:
        return _json({"error": message, "job_id": str(job.id)}, status=409)
    return _json({"job_id": str(job.id), "status": job.status, "message": message})


@require_GET
@csrf_exempt
def job_controle(request: HttpRequest, job_id: str) -> HttpResponse | JsonResponse:
    """Le fichier de contrôle du dossier, en Word — pour la gérante seule.

    Ce qui a été retiré du document client (réserves du porteur, suivi des
    demandes) et ce qui reste à vérifier. Construit à la demande, jamais
    rangé parmi les fichiers du dossier : il ne peut pas partir chez le
    client (`dashboard.fichier_de_controle`).
    """
    from .fichier_de_controle import construire  # noqa: PLC0415

    try:
        job = GenerationJob.objects.select_related("order").get(id=job_id)
    except GenerationJob.DoesNotExist:
        return _json({"error": "Job not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid job id."}, status=400)

    reponse = HttpResponse(
        construire(job),
        content_type=(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ),
    )
    reponse["Content-Disposition"] = (
        f'attachment; filename="controle-{str(job.id)[:8]}.docx"'
    )
    return reponse


@require_GET
@csrf_exempt
def job_logo(request: HttpRequest, job_id: str) -> JsonResponse:
    """Le logo que le rendu de ce dossier imprimera, et pourquoi — lecture seule.

    30/09/2026, business plan ÉCLORE `28a257bf` : livré sans logo, et rien ne
    permettait de dire pourquoi sans accès au serveur. La commande garde une
    copie du chemin du logo ; `rendering.logo_du_job` retombe sur le logo
    actuel de l'organisation quand ce fichier a disparu. Cette route dit
    lequel est retenu, et si chacun se lit.
    """
    try:
        job = GenerationJob.objects.select_related("order").get(id=job_id)
    except GenerationJob.DoesNotExist:
        return _json({"error": "Job not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid job id."}, status=400)

    from generation.rendering import (  # noqa: PLC0415
        _depouiller_url_tally,
        _fichier_local_lisible,
        logo_du_job,
    )
    from organisations.liaison import organisation_du_job  # noqa: PLC0415

    try:
        variables = dict(job.order.intake_submission.normalized_variables or {})
    except Exception:  # noqa: BLE001 — une commande sans questionnaire n'a pas de logo
        variables = {}
    de_la_commande = _depouiller_url_tally(str(variables.get("LOGO_URL") or ""))
    organisation = organisation_du_job(job)
    actuel = str(getattr(organisation, "logo_url", "") or "")
    retenu, source = logo_du_job(job, de_la_commande)

    def _etat(reference: str) -> dict[str, Any]:
        externe = reference.startswith(("http://", "https://"))
        return {
            "reference": reference,
            "lisible": None if externe or not reference else _fichier_local_lisible(reference),
        }

    return _json({
        "job_id": str(job.id),
        "commande": _etat(de_la_commande),
        "organisation": _etat(actuel),
        "retenu": {"reference": retenu, "source": source,
                   "lisible": _etat(retenu)["lisible"]},
    })


@csrf_exempt
@require_http_methods(["POST"])
def job_rendre_visible(request: HttpRequest, job_id: str) -> JsonResponse:
    """Range une reprise terminée dans l'espace client de l'organisation d'origine.

    30/09/2026, business plan ÉCLORE `28a257bf` : une reprise faite depuis la
    console n'apparaissait pas dans l'espace de la cliente. Aucun courriel ne
    part d'ici — l'envoi reste « Envoyer l'email ». La règle vit dans
    `liaison.rendre_visible` (règle 4).
    """
    try:
        job = GenerationJob.objects.select_related("order").get(id=job_id)
    except GenerationJob.DoesNotExist:
        return _json({"error": "Job not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid job id."}, status=400)

    from organisations.liaison import rendre_visible  # noqa: PLC0415

    fait, message = rendre_visible(job)
    if not fait:
        return _json({"error": message, "job_id": str(job.id)}, status=409)
    return _json({"job_id": str(job.id), "visible": True, "message": message})


# ---------------------------------------------------------------------------
# Incidents
# ---------------------------------------------------------------------------


@require_GET
@csrf_exempt
def incidents_list(request: HttpRequest) -> JsonResponse:
    """50 incidents les plus recents."""
    qs = OperationalIncident.objects.select_related("order", "job").order_by("-created_at")[:50]
    items = [
        {
            "id": str(inc.id),
            "title": inc.title,
            "severity": inc.severity,
            "status": inc.status,
            "created_at": inc.created_at.isoformat(),
            "resolved_at": inc.resolved_at.isoformat() if inc.resolved_at else None,
            "job_id": str(inc.job_id) if inc.job_id else None,
            "order_id": str(inc.order_id) if inc.order_id else None,
            "details": inc.details,
        }
        for inc in qs
    ]
    return _json(items)


@csrf_exempt
@require_http_methods(["POST"])
def incident_resolve(request: HttpRequest, incident_id: str) -> JsonResponse:
    """Marque un incident comme résolu."""
    try:
        incident = OperationalIncident.objects.get(id=incident_id)
    except OperationalIncident.DoesNotExist:
        return _json({"error": "Incident not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid incident id."}, status=400)

    if incident.status == IncidentStatus.RESOLVED:
        return _json({"error": "Incident déjà résolu."}, status=400)

    incident.status = IncidentStatus.RESOLVED
    incident.resolved_at = timezone.now()
    incident.save(update_fields=["status", "resolved_at"])
    return _json({"id": str(incident.id), "status": incident.status})


@csrf_exempt
@require_http_methods(["POST"])
def incidents_resoudre_tout(request: HttpRequest) -> JsonResponse:
    """Résout d'un coup tout ce qui n'est pas résolu — sauf un verrou de livraison.

    ## Pourquoi

    Le 26/09/2026, le tableau de bord comptait 477 incidents ouverts, dont 195
    graves : pour l'essentiel les traces des rejeux de contrôle
    (`reverifier/`) et d'anciennes générations. Un compteur qui ne descend
    jamais ne signale plus rien — un vrai incident s'y noie. La résolution
    unitaire ne suffisait pas : la liste ne montre que les 50 derniers.

    ## Ce qu'il ne touche PAS

    Un incident `check_bloc_non_resolu` OUVERT bloque la livraison de son
    dossier (`gate._check_blocs_evangeline`) ; le résoudre, c'est AUTORISER
    cette livraison. Il est donc conservé tant que la commande du dossier n'a
    pas de livraison envoyée. Sur un dossier déjà livré, il ne verrouille plus
    rien : il est résolu comme les autres.

    ## Réversible

    Rien n'est effacé : statut `resolved` et `resolved_at` posés, historique
    intact. La réponse rend la liste des identifiants résolus, de quoi
    rouvrir exactement ce lot si besoin. `{"simulation": true}` compte sans
    rien écrire.
    """
    from delivery.models import DeliveryBatch, DeliveryStatus  # noqa: PLC0415
    from generation.checks_blocs import INCIDENT_TYPE_CHECK_BLOC  # noqa: PLC0415

    try:
        corps = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return _json({"error": "Corps JSON invalide."}, status=400)
    # Un corps qui n'est pas un objet (`[]`, `null`, `123`) est une erreur de
    # l'appelant, pas une demande de solde réel : le refuser plutôt que
    # d'écrire en production sur un malentendu.
    if not isinstance(corps, dict):
        return _json({"error": "Corps JSON attendu : un objet."}, status=400)
    simulation = bool(corps.get("simulation"))

    non_resolus = OperationalIncident.objects.filter(
        status__in=[IncidentStatus.OPEN, IncidentStatus.ACKNOWLEDGED]
    )
    commandes_livrees = DeliveryBatch.objects.filter(
        status=DeliveryStatus.SENT
    ).values("order_id")
    # Un verrou n'existe que sur un dossier : le gate filtre `job=job`. Un
    # incident dont le dossier a été supprimé (`job` nul) ne verrouille plus
    # rien — le garder ferait mentir le compteur.
    verrous = (
        non_resolus.filter(
            status=IncidentStatus.OPEN,
            details__type=INCIDENT_TYPE_CHECK_BLOC,
            job__isnull=False,
        )
        .exclude(job__order_id__in=commandes_livrees)
        .select_related("job")
    )
    a_resoudre = non_resolus.exclude(id__in=verrous.values("id"))

    par_gravite: dict[str, int] = {}
    for gravite in a_resoudre.values_list("severity", flat=True):
        par_gravite[gravite] = par_gravite.get(gravite, 0) + 1
    identifiants = [str(i) for i in a_resoudre.values_list("id", flat=True)]

    resolus = 0
    if not simulation and identifiants:
        resolus = OperationalIncident.objects.filter(id__in=identifiants).update(
            status=IncidentStatus.RESOLVED,
            resolved_at=timezone.now(),
        )

    return _json({
        "simulation": simulation,
        "a_resoudre": len(identifiants),
        "resolus": resolus,
        "par_gravite": par_gravite,
        "verrous_conserves": [
            {
                "id": str(v.id),
                "job_id": str(v.job_id) if v.job_id else None,
                "titre": v.title,
            }
            for v in verrous
        ],
        "identifiants": identifiants,
    })


# ---------------------------------------------------------------------------
# Clients (Customers)
# ---------------------------------------------------------------------------


@require_GET
@csrf_exempt
def customers_list(request: HttpRequest) -> JsonResponse:
    """Liste des clients (100 max), filtrable par ?type=b2c|b2b."""
    type_filter = request.GET.get("type")
    qs = Customer.objects.prefetch_related("subscriptions").order_by("-created_at")
    if type_filter in ("b2c", "b2b"):
        qs = qs.filter(customer_type=type_filter)

    customers = list(qs[:100])  # évaluation + prefetch subscriptions en 2 requêtes SQL
    items = []
    for c in customers:
        active_sub = next(
            (s for s in c.subscriptions.all() if s.status == SubscriptionStatus.ACTIVE),
            None,
        )
        items.append({
            "id": str(c.id),
            "email": c.email,
            "first_name": c.first_name,
            "last_name": c.last_name,
            "company_name": c.company_name,
            "customer_type": c.customer_type,
            "created_at": c.created_at.isoformat(),
            "active_subscription": {
                "tier": active_sub.tier,
                "status": active_sub.status,
                "systeme_subscription_id": active_sub.systeme_subscription_id,
            } if active_sub else None,
        })
    return _json(items)


@require_GET
@csrf_exempt
def customer_detail(request: HttpRequest, customer_id: str) -> JsonResponse:
    """Détail d'un client : abonnements + commandes + tickets de crédit."""
    try:
        customer = Customer.objects.get(id=customer_id)
    except Customer.DoesNotExist:
        return _json({"error": "Client not found."}, status=404)
    except Exception:
        return _json({"error": "Invalid customer id."}, status=400)

    subscriptions = [
        {
            "id": str(s.id),
            "tier": s.tier,
            "status": s.status,
            "systeme_subscription_id": s.systeme_subscription_id,
            "starts_at": s.starts_at.isoformat() if s.starts_at else None,
            "ends_at": s.ends_at.isoformat() if s.ends_at else None,
            "created_at": s.created_at.isoformat(),
        }
        for s in customer.subscriptions.order_by("-created_at")
    ]

    orders_qs = Order.objects.filter(customer=customer).select_related(
        "offer", "parent_order__offer", "customer"
    ).order_by("-created_at")[:50]

    orders = [_order_summary(o) for o in orders_qs]

    # Crédits disponibles calculés depuis les orders déjà chargés (cohérent avec l'affichage)
    credits_available = sum(
        1 for o in orders
        if o["parent_order_id"] and o["status"] == OrderStatus.WAITING_INTAKE
    )

    return _json({
        "id": str(customer.id),
        "email": customer.email,
        "first_name": customer.first_name,
        "last_name": customer.last_name,
        "company_name": customer.company_name,
        "customer_type": customer.customer_type,
        "created_at": customer.created_at.isoformat(),
        "subscriptions": subscriptions,
        "orders": orders,
        "credits_available": credits_available,
        "organisation": _organisation_du_contact(customer),
    })


def _organisation_du_contact(customer: Customer) -> dict[str, Any] | None:
    """Abonnement et solde B2B du contact, s'il appartient à une organisation.

    Deux systèmes de crédits coexistent sur ce projet : les **tickets** de
    l'ancien flux Systeme.io, et le **portefeuille** d'organisation du lot 4.
    Cette vue ne connaissait que le premier. Un abonné B2B disposant d'une
    formule Structure et de dix crédits s'affichait donc « Aucun abonnement
    actif · 0 crédit disponible » — un chiffre faux, dans le sens le plus
    dangereux : un exploitant en conclut que le client n'a rien payé.

    Les deux systèmes restent séparés — les réunir est un chantier à part. Mais
    l'écran, lui, doit dire la vérité sur les deux.
    """
    from organisations import credits as credits_b2b  # noqa: PLC0415
    from organisations.models import MembreOrganisation, StatutAbonnement  # noqa: PLC0415

    membre = (
        MembreOrganisation.objects.select_related("organisation")
        .filter(customer=customer, revoque_le__isnull=True)
        .first()
    )
    if membre is None:
        return None

    organisation = membre.organisation
    abonnement = (
        organisation.abonnements.select_related("formule")
        .filter(statut=StatutAbonnement.ACTIF)
        .first()
    )
    detail = credits_b2b.detail_solde(organisation)
    return {
        "id": str(organisation.id),
        "raison_sociale": organisation.raison_sociale,
        "statut": organisation.statut,
        "role": membre.role,
        "formule": abonnement.formule.libelle if abonnement else None,
        "credits_par_echeance": (
            abonnement.formule.credits_par_echeance if abonnement else 0
        ),
        "solde": detail.total,
        "solde_abonnement": detail.expirables,
        "solde_achete": detail.perennes,
    }


# ---------------------------------------------------------------------------
# Commandes (Orders)
# ---------------------------------------------------------------------------


@require_GET
@csrf_exempt
def orders_list(request: HttpRequest) -> JsonResponse:
    """Liste des commandes (100 max), filtrable par ?status= ou ?kind=parent|ticket|b2c."""
    status_filter = request.GET.get("status")
    kind_filter = request.GET.get("kind")  # parent | ticket | b2c

    qs = Order.objects.select_related("offer", "customer", "parent_order").order_by("-created_at")

    if status_filter:
        qs = qs.filter(status=status_filter)

    if kind_filter == "parent":
        qs = qs.filter(offer__is_subscription=True, parent_order__isnull=True)
    elif kind_filter == "ticket":
        qs = qs.filter(parent_order__isnull=False)
    elif kind_filter == "b2c":
        qs = qs.filter(
            offer__is_subscription=False, offer__is_extra_credit=False, parent_order__isnull=True
        )

    items = [_order_summary(o) for o in qs[:100]]
    return _json(items)


# ---------------------------------------------------------------------------
# System
# ---------------------------------------------------------------------------


@require_GET
@csrf_exempt
def system_recherche(request: HttpRequest) -> JsonResponse:
    """Lance UNE requête de recherche web depuis la production, et dit ce qui revient.

    ## Pourquoi cette route existe

    Du 17/08 au 12/09/2026, la recherche web s'est éteinte en production sans
    que rien ne le dise : zéro adresse sur six dossiers de suite, pendant que
    les mêmes requêtes trouvaient cinq résultats chacune depuis un poste de
    travail. Savoir si elle fonctionne coûtait donc une génération entière —
    plusieurs euros et une heure — pour lire un nombre à la fin.

    Cette route répond en quelques secondes et ne coûte rien : le fournisseur
    par défaut est gratuit, et elle ne lance qu'une requête. Elle n'écrit rien.

    `?q=` permet de rejouer la requête exacte d'un dossier ; par défaut, une
    requête neutre et publique.
    """
    import time as _time  # noqa: PLC0415

    from integrations.search import get_search_client  # noqa: PLC0415

    requete = (request.GET.get("q") or "").strip()[:200] or (
        "Insee nombre d'entreprises en France"
    )
    client = get_search_client()
    debut = _time.monotonic()
    try:
        reponse = client.search(query=requete, max_results=5)
    except Exception as erreur:  # noqa: BLE001 — le diagnostic EST l'erreur
        return _json({
            "fournisseur": type(client).__name__,
            "requete": requete,
            "resultats": 0,
            "erreur": f"{type(erreur).__name__} : {str(erreur)[:300]}",
            "duree_s": round(_time.monotonic() - debut, 2),
        })
    return _json({
        "fournisseur": type(client).__name__,
        "requete": requete,
        "resultats": len(reponse.results),
        "adresses": [r.url for r in reponse.results][:5],
        "erreur": "",
        "duree_s": round(_time.monotonic() - debut, 2),
    })


@require_GET
@csrf_exempt
def system_status(request: HttpRequest) -> JsonResponse:
    """Etat de la configuration : stubs actifs, intégrations."""
    from django.conf import settings  # noqa: PLC0415

    from monitoring.sauvegardes import etat_des_sauvegardes  # noqa: PLC0415

    return _json(
        {
            "api": "ok",
            "email_stub": bool(getattr(settings, "EVKHA_USE_STUB_EMAIL", True)),
            "ai_stub": bool(getattr(settings, "EVKHA_USE_STUB_AI", True)),
            **_etat_de_la_file(),
            # L'âge de la dernière copie de la base, lu sur le disque à
            # l'instant : la preuve qu'une sauvegarde existe, pas la promesse.
            "sauvegarde": etat_des_sauvegardes(),
            "webhooks_stripe_non_expurges": _webhooks_stripe_non_expurges(),
        }
    )


def _webhooks_stripe_non_expurges() -> int | str:
    """Combien d'événements Stripe gardent encore leur charge ENTIÈRE.

    Zéro attendu depuis la migration `integrations.0008` : un événement entier
    porte l'identifiant de session complet et les coordonnées de l'acheteur
    (`paiement.vues.charge_a_conserver`). Ce compteur est la preuve, lisible
    en production, que l'expurgation a bien eu lieu — et le signal si une
    écriture se remettait un jour à enregistrer l'événement brut.

    Compté sur la marque et non sur l'absence d'un champ : une ligne dont on
    ne sait rien compte comme NON expurgée (règle 1).
    """
    from integrations.models import IntegrationProvider, WebhookEvent  # noqa: PLC0415

    try:
        # Le total MOINS les marquées, et non un `exclude` sur la marque : en
        # SQL, une clé absente ne vaut ni vrai ni faux, et les lignes sans
        # marque — celles-là mêmes qu'on cherche — sortaient du compte.
        stripe = WebhookEvent.objects.filter(provider=IntegrationProvider.STRIPE)
        return stripe.count() - stripe.filter(raw_payload__expurge=True).count()
    except Exception as erreur:  # noqa: BLE001 — on DIT la panne, on ne la lève pas
        return f"inconnu : {type(erreur).__name__}"


def _etat_de_la_file() -> dict[str, Any]:
    """La file de tâches répond-elle, et qui la consomme ? Lecture seule.

    Le 03/11/2026, la pile tournait en `restarting`, chaque commande finissait
    en « Erreur 500 » à la mise en file, et rien ne permettait de dire QUEL
    service tombait : l'API de Coolify ne rend pas les journaux par conteneur.
    `api: ok` disait vrai et ne disait rien.
    """
    from evkha.celery import app  # noqa: PLC0415

    etat: dict[str, Any] = {}
    try:
        with app.connection_for_write() as connexion:
            connexion.ensure_connection(max_retries=1, timeout=3)
        etat["file"] = "ok"
    except Exception as erreur:  # noqa: BLE001 — on DIT la panne, on ne la lève pas
        etat["file"] = f"injoignable : {type(erreur).__name__}: {erreur}"[:300]
        return etat
    try:
        reponses = app.control.ping(timeout=2.0) or []
        etat["ouvriers"] = sorted(nom for reponse in reponses for nom in reponse)
    except Exception as erreur:  # noqa: BLE001
        etat["ouvriers"] = f"inconnu : {type(erreur).__name__}"[:300]
    return etat


# ---------------------------------------------------------------------------
# Génération manuelle
# ---------------------------------------------------------------------------


@csrf_exempt
@require_http_methods(["POST"])
def create_generation(request: HttpRequest) -> JsonResponse:
    """Génération manuelle depuis le dashboard (ComeUp, tests, etc.)."""
    try:
        body: dict[str, Any] = json.loads(request.body.decode("utf-8"))
    except (json.JSONDecodeError, ValueError):
        return _json({"error": "JSON invalide."}, status=400)

    deliverable_type = (body.get("deliverable_type") or "").strip()
    if deliverable_type not in DeliverableType.values:
        return _json(
            {"error": f"Type invalide. Valeurs : {', '.join(DeliverableType.values)}"},
            status=400,
        )

    customer_email = (body.get("customer_email") or "").strip().lower()
    if not customer_email:
        return _json({"error": "customer_email requis."}, status=400)

    variables: dict[str, str] = {}
    for key in _REQUIRED_VARS + _OPTIONAL_VARS:
        val = (body.get(key) or body.get(key.lower()) or "").strip()
        if val:
            variables[key] = val

    missing = [k for k in _REQUIRED_VARS if not variables.get(k)]
    if missing:
        return _json({"error": f"Champs requis manquants : {', '.join(missing)}"}, status=400)

    offer, _ = Offer.objects.get_or_create(
        slug=f"manuel-{deliverable_type.replace('_', '-')}",
        defaults={
            "name": _MANUAL_OFFER_NAMES[deliverable_type],
            "deliverable_type": deliverable_type,
            "is_active": True,
        },
    )

    customer, _ = Customer.objects.update_or_create(
        email=customer_email,
        defaults={
            "first_name":    (body.get("first_name") or "").strip(),
            "last_name":     (body.get("last_name") or "").strip(),
            "company_name":  (body.get("company_name") or "").strip(),
            "customer_type": CustomerType.B2B,
        },
    )

    order = Order.objects.create(
        customer=customer,
        offer=offer,
        systeme_order_id=f"manuel-{_uuid.uuid4().hex[:12]}",
        status=OrderStatus.WAITING_INTAKE,
        raw_payload=body,
    )

    submission = IntakeSubmission.objects.create(
        order=order,
        source=IntakeSource.MANUAL,
        status=IntakeStatus.NORMALIZED,
        raw_payload=body,
        normalized_variables=variables,
        missing_fields=[],
    )

    try:
        job = bootstrap_generation_job(submission)
        run_generation_job_task.delay(str(job.id))
    except Exception:
        import logging  # noqa: PLC0415
        logging.getLogger(__name__).exception("create_generation failed")
        return _json({"error": "Erreur interne lors du bootstrap de la génération."}, status=500)

    # Email de confirmation de lancement (non bloquant)
    try:
        from delivery.services import notify_generation_started  # noqa: PLC0415
        notify_generation_started(job)
    except Exception:  # noqa: BLE001
        import logging  # noqa: PLC0415
        logging.getLogger(__name__).warning("notify_generation_started failed for job %s", job.id)

    return _json({"job_id": str(job.id), "status": job.status}, status=202)

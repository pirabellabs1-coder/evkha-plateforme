from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from celery import shared_task
from django.core.cache import cache
from django.utils import timezone

from delivery.models import DeliveryBatch
from monitoring.models import IncidentSeverity, OperationalIncident

from .echecs import marquer_echec
from .models import GenerationJob, JobStatus, QAStatus
from .runner import run_generation_job

_log = logging.getLogger(__name__)

# Un job RUNNING depuis plus de 2h est considere bloque (crash worker, timeout reseau).
_STUCK_JOB_TIMEOUT_HOURS = 2


@shared_task(name="generation.reset_stuck_generation_jobs")  # type: ignore[untyped-decorator]
def reset_stuck_generation_jobs() -> int:
    """Risque 6 — detecte et reset les jobs bloques en RUNNING depuis trop longtemps.

    Cree un incident HIGH pour chaque job concerne afin que l'admin puisse
    relancer manuellement depuis le dashboard.
    """
    cutoff = timezone.now() - timedelta(hours=_STUCK_JOB_TIMEOUT_HOURS)
    stuck_jobs = list(
        GenerationJob.objects.filter(status=JobStatus.RUNNING, updated_at__lt=cutoff)
        .select_related("order")
    )
    for job in stuck_jobs:
        GenerationJob.objects.filter(pk=job.pk).update(
            status=JobStatus.FAILED,
            error_message=(
                f"Job bloque detecte par le gardien automatique "
                f"(aucune activite depuis >{_STUCK_JOB_TIMEOUT_HOURS}h)."
            ),
        )
        OperationalIncident.objects.create(
            title=f"Job IA bloque — reset automatique (job {job.id})",
            severity=IncidentSeverity.HIGH,
            job=job,
            order=job.order,
            details={
                "stuck_since": str(job.updated_at),
                "deliverable_type": job.deliverable_type,
                "hint": "Relancer manuellement depuis le dashboard admin.",
            },
        )
    return len(stuck_jobs)


#: Passé ce délai, un dossier « en attente » qui n'a rien produit n'attend plus
#: son tour : soit sa tâche est perdue, soit la file est longue — et la remettre
#: en file ne coûte rien dans le second cas (voir `prendre_le_dossier`).
_ATTENTE_SANS_TACHE_MINUTES = 15

#: Au-delà, le gardien ne relance plus de lui-même : la personne a pu renoncer,
#: recommander, être remboursée. Produire seize jours plus tard une étude que
#: plus personne n'attend dépenserait de l'argent pour un document sans lecteur.
_ATTENTE_RELANCABLE_HEURES = 24

#: Une remise en file par heure et par dossier, pas une toutes les dix minutes.
_PAUSE_ENTRE_DEUX_REPRISES_S = 3600


def _cle_de_reprise(job_id: object) -> str:
    return f"evkha:reprise-attente:{job_id}"


@shared_task(name="generation.reprendre_les_dossiers_en_attente")  # type: ignore[untyped-decorator]
def reprendre_les_dossiers_en_attente() -> int:
    """Remet en file les dossiers dont la tâche s'est perdue. Rend leur nombre.

    ## Le défaut, mesuré le 19/11/2026

    Le dossier `b57a4284` est « en attente » depuis le 03/11 — le jour où la
    file de tâches est tombée (`kombu`). Sa tâche est partie avec Redis ; sa
    ligne, elle, est restée. Seize jours plus tard elle attendait encore : les
    deux gardiens ne regardent que `running`, et un dossier en attente qui n'a
    rien produit n'est « interrompu » aux yeux de personne.

    Trois chemins y mènent : une file injoignable au moment de la commande
    (`commandes.signaler_la_file_injoignable` ouvre un incident, puis plus
    rien), une file vidée par un redémarrage, une tâche tuée avant sa première
    ligne.

    ## Pourquoi remettre en file est sans danger

    `prendre_le_dossier` : une tâche ne produit que le dossier qu'elle a PRIS,
    par une mise à jour conditionnelle. Si la tâche d'origine attend encore dans
    une file simplement longue, la première des deux qui passe prend le
    dossier, l'autre sort sans rien écrire ni débiter.

    ## Ce que le gardien ne fait pas

    Il ne relance pas un dossier qui attend depuis plus d'un jour : il ouvre un
    incident, une fois, et laisse la décision à quelqu'un. Et il ne touche pas
    un dossier « en attente » qui a déjà produit — celui-là travaille sous une
    étiquette fausse, et `generation_interrompue` s'en occupe.
    """
    from .services import production_engagee  # noqa: PLC0415

    maintenant = timezone.now()
    seuil = maintenant - timedelta(minutes=_ATTENTE_SANS_TACHE_MINUTES)
    limite = maintenant - timedelta(hours=_ATTENTE_RELANCABLE_HEURES)
    repris = 0
    en_attente = GenerationJob.objects.filter(
        status=JobStatus.PENDING, updated_at__lt=seuil
    ).select_related("order")
    for job in en_attente:
        if production_engagee(job):
            continue
        if job.updated_at < limite:
            _signaler_une_attente_ancienne(job)
            continue
        if not cache.add(_cle_de_reprise(job.id), 1, timeout=_PAUSE_ENTRE_DEUX_REPRISES_S):
            continue
        try:
            run_generation_job_task.delay(str(job.id))
        except Exception:  # noqa: BLE001 — la file peut être encore injoignable
            _log.exception(
                "Job %s : remise en file impossible, nouvel essai au prochain passage.",
                job.id,
            )
            cache.delete(_cle_de_reprise(job.id))
            continue
        attente = int((maintenant - job.updated_at).total_seconds() // 60)
        _log.warning("Job %s : en attente depuis %s min, remis en file.", job.id, attente)
        OperationalIncident.objects.create(
            title=f"Dossier resté en attente, remis en file par le gardien (job {job.id})",
            severity=IncidentSeverity.MEDIUM,
            job=job,
            order=job.order,
            details={
                "type": "attente_sans_tache",
                "minutes_d_attente": attente,
                "consigne": (
                    "Rien à faire si le dossier démarre. S'il revient ici d'heure "
                    "en heure, l'ouvrier ne consomme plus la file : lire "
                    "« Système » dans la console."
                ),
            },
        )
        repris += 1
    return repris


def _signaler_une_attente_ancienne(job: GenerationJob) -> None:
    """Un incident, un seul par dossier : il attend depuis trop longtemps pour
    être relancé sans qu'on le décide."""
    deja = OperationalIncident.objects.filter(
        job=job, details__type="attente_ancienne"
    ).exists()
    if deja:
        return
    jours = (timezone.now() - job.updated_at).days
    OperationalIncident.objects.create(
        title=f"Dossier en attente depuis {jours} jour(s), jamais produit (job {job.id})",
        severity=IncidentSeverity.HIGH,
        job=job,
        order=job.order,
        details={
            "type": "attente_ancienne",
            "jours_d_attente": jours,
            "consigne": (
                "Sa tâche s'est perdue et il est trop ancien pour être relancé "
                "d'office. Le relancer depuis la console si la personne l'attend "
                "encore, sinon l'annuler pour lui rendre son crédit."
            ),
        },
    )


#: Au-dela, un controle final « en cours » ne l'est plus : il est mort.
#: L'assemblage le plus lourd mesure quelques minutes ; vingt, c'est un
#: processus tue.
_CONTROLE_FINAL_PERDU_MINUTES = 20


@shared_task(name="generation.livrer_les_dossiers_oublies")  # type: ignore[untyped-decorator]
def livrer_les_dossiers_oublies() -> int:
    """Livre les dossiers qu'un controle final mort a laisses en plan.

    ## Pourquoi ce gardien existe

    Le 12/09/2026, la tache de controle final a ete TUEE deux fois sur un
    dossier de deux cents pages — sans exception, donc sans incident. Le
    document etait pret, paye, et personne ne l'envoyait : le dossier gardait
    seulement une trace « en cours ».

    Sortir le controle dans sa propre tache reduit le risque ; il ne le
    supprime pas, puisqu'un processus tue n'execute aucun `except`. Ce gardien
    est le filet : ce qui meurt en silence finit par se voir et par partir
    (regle 1).
    """
    echeance = timezone.now() - timedelta(minutes=_CONTROLE_FINAL_PERDU_MINUTES)
    oublies = [
        job
        for job in GenerationJob.objects.filter(
            status=JobStatus.DONE, updated_at__lt=echeance
        ).select_related("order")
        if (job.controle_final or {}).get("motif_d_arret") == "en cours"
        and not DeliveryBatch.objects.filter(order=job.order).exists()
    ]
    for job in oublies:
        OperationalIncident.objects.create(
            title=f"Controle final interrompu, document livre par le gardien (job {job.id})",
            severity=IncidentSeverity.HIGH,
            job=job,
            order=job.order,
            details={
                "type": "controle_final",
                "consigne": (
                    "Le controle du document assemble ne s'est jamais termine "
                    "(processus interrompu). Le document part tel qu'il est : "
                    "le relire avant de le remettre au client final."
                ),
            },
        )
        # Le verdict du gate n'est plus rendu par la génération : sans cette
        # ligne, un dossier dont le contrôle a été tué partirait sans verdict
        # du tout, `qa_status` resté à sa valeur initiale.
        # La trace se CLÔT : restée « en cours », elle faisait reprendre le même
        # dossier toutes les dix minutes — une reprise « sans envoi » n'ouvre
        # aucun lot de livraison, donc rien d'autre ne l'arrêtait — et gardait
        # ses fichiers cachés à l'espace client (`suivi.relecture_en_cours`).
        GenerationJob.objects.filter(pk=job.pk).update(
            controle_final={
                **(job.controle_final or {}),
                "motif_d_arret": "interrompu — document repris par le gardien",
            }
        )
        _livrer(job)
        _verdict_sans_risque(job)
    return len(oublies)


def _compter_la_couverture(job: GenerationJob, rapport: Any) -> None:
    """Inscrit au dossier ce que le contrôle de couverture a coûté.

    Le contrôle relit l'étude entière : sur une étude de marché, c'est l'un
    des plus gros appels du dossier. Il n'était compté nulle part — ni au
    total, ni sous le plafond (mesure du 19/12/2026). Rattaché au DERNIER
    chapitre, parce que le total du dossier se calcule depuis les chapitres.
    """
    from .cost import POSTE_COUVERTURE, record_additional_cost  # noqa: PLC0415

    porteur = job.chapters.order_by("-chapter_number").first()
    if porteur is None:
        return
    record_additional_cost(
        chapter=porteur,
        input_tokens=int(getattr(rapport, "input_tokens", 0) or 0),
        output_tokens=int(getattr(rapport, "output_tokens", 0) or 0),
        model=str(getattr(rapport, "modele", "") or "") or None,
        poste=POSTE_COUVERTURE,
    )


def _controler_les_demandes_du_client(job: GenerationJob) -> None:
    """Relit le brief du client et dit ce qui n'a pas reçu de réponse.

    Ne lève jamais : une panne de ce contrôle ne rend pas l'étude fausse, elle
    rend sa couverture inconnue. Faire mourir un dossier de vingt-trois
    chapitres sur ce point coûterait bien plus que ce qu'il rapporte.

    Mais l'incident, lui, se voit — et il porte chaque question insuffisamment
    traitée avec ce qui lui manque, en toutes lettres. C'est l'information que
    la cliente relira avant de remettre l'étude à SON client.
    """
    from integrations.claude import get_claude_client  # noqa: PLC0415

    from .couverture import controler_la_couverture  # noqa: PLC0415

    try:
        soumission = job.order.intake_submission
        variables = soumission.normalized_variables
        texte = "\n\n".join(
            c.content for c in job.chapters.order_by("chapter_number") if c.content
        )
        # D'ABORD le constat qui ne se trompe pas : un mot de la demande
        # absent de toute l'étude. Il ne coûte rien, il ne juge rien, et il
        # tient même si l'appel au modèle échoue juste après — un contrôle et
        # sa réparation ne jugent pas sur la même évidence (règle 9).
        _signaler_les_demandes_absentes(job, variables, texte)
        rapport = controler_la_couverture(
            client=get_claude_client(), variables=variables, document=texte
        )
        # Compté à part : une panne du COMPTE ne doit pas faire perdre le
        # rapport de couverture, dont l'appel a abouti et qui se lit plus bas.
        try:
            _compter_la_couverture(job, rapport)
        except Exception:  # noqa: BLE001
            import logging  # noqa: PLC0415
            logging.getLogger(__name__).exception(
                "Coût du contrôle de couverture non inscrit pour le job %s", job.id
            )
    except Exception:  # noqa: BLE001 — un contrôle ne fait pas échouer l'étude
        import logging  # noqa: PLC0415
        logging.getLogger(__name__).exception(
            "Contrôle de couverture impossible pour le job %s", job.id
        )
        return

    if not rapport.passe_executee:
        OperationalIncident.objects.create(
            title=f"Couverture des demandes NON contrôlée (job {job.id})",
            severity=IncidentSeverity.MEDIUM,
            job=job,
            order=job.order,
            details=rapport.as_details(),
        )
        return

    if rapport.insuffisantes or rapport.non_examinees:
        # Deux comptes, jamais additionnés. Sur le dossier `f7f2fad9`, 87 passages que le
        # contrôle n'avait pas lus sortaient titrés « demandes insuffisamment
        # traitées » : un verdict sur le document que personne n'avait rendu.
        titre = f"{len(rapport.insuffisantes)} demande(s) client insuffisamment traitée(s)"
        if rapport.non_examinees:
            titre += f", {len(rapport.non_examinees)} passage(s) non examiné(s)"
        OperationalIncident.objects.create(
            title=f"{titre} (job {job.id})",
            severity=IncidentSeverity.MEDIUM,
            job=job,
            order=job.order,
            details=rapport.as_details(),
        )


def _signaler_les_demandes_absentes(
    job: GenerationJob, variables: object, texte: str,
) -> None:
    """Les demandes dont deux mots distinctifs ne figurent NULLE PART dans l'étude.

    Étude de marché à l'export, cliente, 26/10/2026 : « la demande prioritaire
    du client — les langues et dialectes parlés dans chaque pays — n'est pas
    traitée ; le FOCUS parle des conditions d'entrée ». Le contrôle de
    couverture tournait ; il interroge un modèle, et le modèle avait jugé la
    demande couverte.

    Celui-ci ne juge rien : il constate qu'AUCUN des mots par lesquels le client
    a dit ce qu'il voulait ne figure dans l'étude. Une recherche dans le
    document le vérifie en dix secondes.

    Classé FAIBLE, et c'est mesuré : la revue du 27/10/2026 a montré qu'une
    étude peut répondre à une demande sans employer ses mots — « règlement à
    45 jours » répond aux « délais moyens de paiement ». Un signal lexical ne
    peut donc pas commander ; il indique où regarder.

    Ne lève jamais : un contrôle en panne ne fait pas échouer une étude.
    """
    from .couverture import demandes_absentes  # noqa: PLC0415

    # Règle 1 : un contrôle qui n'a rien à lire ne se tait pas. `texte` est le
    # texte assemblé des chapitres ; vide, le contrôle rendait `[]`, ce qui se
    # lit « aucune demande absente » — exactement le `continue` silencieux que
    # la règle interdit (revue du 27/10/2026).
    if not (texte or "").strip():
        OperationalIncident.objects.update_or_create(
            job=job,
            title=f"Contrôle lexical des demandes NON exécuté (job {job.id})",
            defaults={
                "severity": IncidentSeverity.LOW,
                "order": job.order,
                "details": {"motif": "aucun texte de chapitre à relire"},
            },
        )
        return

    try:
        absentes = demandes_absentes(variables, texte)
    except Exception:  # noqa: BLE001 — un contrôle ne fait pas échouer l'étude
        logging.getLogger(__name__).exception(
            "Recherche des demandes absentes impossible pour le job %s", job.id
        )
        return
    if not absentes:
        return
    # Le compte sort du TITRE : il servait de clé à `update_or_create`, donc un
    # second passage avec un compte différent créait un second incident au lieu
    # de corriger le premier (revue du 27/10/2026).
    OperationalIncident.objects.update_or_create(
        job=job,
        title=f"Sujets du brief absents du texte — contrôle lexical (job {job.id})",
        defaults={
            "severity": IncidentSeverity.LOW,
            "order": job.order,
            "details": {
                "demandes_concernees": len(absentes),
                "constat": (
                    "Pour chaque demande listée, AUCUN des mots par lesquels le "
                    "client a dit ce qu'il voulait ne figure dans l'étude. "
                    "Vérifiable par une recherche dans le document — mais une "
                    "étude peut répondre sans employer les mots du brief : ce "
                    "signal dit où regarder, pas ce qui manque."
                ),
                "demandes": [a.ligne() for a in absentes],
            },
        },
    )


def _assembler_ce_qui_est_ecrit(job: GenerationJob) -> None:
    """Assemble le document d'un dossier EN ÉCHEC, s'il a écrit des chapitres.

    ## Pourquoi

    Demande de la cliente, 13/08/2026 : « il faut que les documents qui ont
    été en échec soient utilisables aussi ». Un dossier arrêté au dernier
    chapitre en a produit vingt-et-un : ils sont écrits, contrôlés, PAYÉS. Les
    perdre parce que le vingt-deuxième a échoué revient à jeter l'essentiel
    pour un accident de fin de course.

    ## Ce que cela coûte

    RIEN au modèle. L'assemblage est de la mise en page sur du texte déjà
    produit : aucun appel, aucun jeton, aucun centime. C'est la raison pour
    laquelle il n'y a pas d'arbitrage à faire — le seul choix était entre
    « disponible » et « perdu ».

    ## Ce que cela ne fait pas

    Aucun email. Le document existe et se télécharge, chez l'administrateur
    comme dans l'espace du client — qui liste tout artefact prêt, quel que soit
    le statut du dossier. Mais un dossier en échec ne s'envoie pas tout seul :
    c'est un document incomplet, et son envoi reste une décision.

    Ne lève jamais : un échec d'assemblage ne doit pas masquer l'échec
    d'origine, qui est celui qu'on veut voir remonter.
    """
    from .models import ChapterStatus  # noqa: PLC0415

    if not job.chapters.filter(status=ChapterStatus.DONE).exists():
        return

    import logging  # noqa: PLC0415

    try:
        from documents.livrable_word import (  # noqa: PLC0415
            assembler_livrable_word,
            chaine_word_active,
        )
        if chaine_word_active(job):
            assembler_livrable_word(job)
        else:
            from documents.services import assemble_document  # noqa: PLC0415
            assemble_document(job)
    except Exception:  # noqa: BLE001 — ne masque jamais l'échec d'origine
        logging.getLogger(__name__).exception(
            "Assemblage impossible pour le dossier en échec %s", job.id
        )
    else:
        logging.getLogger(__name__).info(
            "Dossier %s en échec : document assemblé avec les %s chapitre(s) "
            "écrits, téléchargeable sans nouvel appel au modèle.",
            job.id, job.chapters.filter(status=ChapterStatus.DONE).count(),
        )


def prendre_le_dossier(job_id: str) -> bool:
    """Une seule tâche produit un dossier : celle qui le PREND. Les autres sortent.

    ## Le défaut, trouvé à l'audit du 19/11/2026 par quatre portes

    `run_generation_job` écrivait `RUNNING` sans lire l'état d'avant, et rien
    ne verrouillait le dossier. Toute tâche arrivée sur lui le produisait :

    - la cliente dont la réponse du serveur s'est perdue reclique « Lancer la
      génération » : `creer_commande` rend le même dossier, `lancer` l'enfile
      une seconde fois, et les deux créneaux de l'ouvrier écrivent les mêmes
      chapitres — coût doublé, plafond atteint à mi-course ;
    - l'administratrice annule un dossier encore en file : quand un créneau se
      libère, la tâche débite le crédit, écrit `RUNNING` par-dessus `CANCELLED`,
      génère et livre ;
    - la file Redis remet en circulation une tâche réservée depuis plus d'une
      heure (`visibility_timeout`) : l'original ET la copie s'exécutent ;
    - un second clic sur « Relancer », ou un questionnaire soumis deux fois.

    ## La règle

    Tous les lancements légitimes passent par `PENDING` : création
    (`bootstrap_generation_job`) et relance (`relaunch_generation_job`). La
    prise est donc une mise à jour CONDITIONNELLE — une seule requête, que la
    base arbitre : celle qui change la ligne a le dossier. Zéro ligne changée :
    il est déjà pris, terminé ou annulé, et la tâche sort en le disant, sans
    rien débiter ni écrire.
    """
    pris = GenerationJob.objects.filter(pk=job_id, status=JobStatus.PENDING).update(
        status=JobStatus.RUNNING
    )
    if pris:
        return True
    etat = GenerationJob.objects.filter(pk=job_id).values_list("status", flat=True).first()
    _log.warning(
        "Job %s : tâche de génération ignorée — le dossier n'est pas en attente "
        "(statut : %s). Une autre tâche l'a pris, ou il a été terminé ou annulé.",
        job_id, etat or "introuvable",
    )
    return False


@shared_task(name="generation.run_generation_job")  # type: ignore[untyped-decorator]
def run_generation_job_task(job_id: str) -> str:
    """Lance la generation complete d'un job (chapitres + QA + gate + livraison).

    Pipeline :
    1. Génération de tous les chapitres (runner)
    2. Passe QA post-génération (correction code fence, tables coupées,
       complétion IA des troncatures sévères)
    3. Contrôle de couverture des demandes du client (il nomme, il ne corrige
       pas).
    4. `controler_puis_livrer_task`, dans sa propre tâche : le contrôleur final
       — UN SEUL agent correcteur depuis le 13/09/2026, qui lit le fichier Word
       ET les motifs du gate —, puis la livraison, TOUJOURS, puis le verdict du
       gate sur le document qui est parti. Le verdict n'arrête pas l'envoi :
       décision cliente du 13/08/2026, « l'envoi du document doit être auto et
       sans aucune action de ma part ».

    Exception : un dossier HORS chaîne Word n'a pas de contrôleur final ; la
    boucle de correction du gate reste son seul correcteur.
    """
    if not prendre_le_dossier(job_id):
        return job_id
    job = GenerationJob.objects.get(id=job_id)
    try:
        run_generation_job(job)
    except Exception as erreur:  # noqa: BLE001 — dernier filet, voir `echecs`
        # Sans ce filet, une exception qui traverse le pipeline laisse le job
        # affiche `running` jusqu'a ce que le gardien des jobs bloques passe
        # — deux heures plus tard. Vecu le 31/07/2026 : refus de l'API en 0,9
        # seconde, job « en cours » pendant quatorze minutes (regle 1).
        #
        # On attrape `Exception` et non une liste de types : une liste fermee
        # serait incomplete par construction, et c'est precisement le cas non
        # prevu qui produit le silence (regle 4).
        marquer_echec(job, erreur, etape="generation")
        _assembler_ce_qui_est_ecrit(job)
        _effacer_les_textes_orphelins()
        raise

    if job.status == JobStatus.DONE:
        # ── Passe QA (corrective) ───────────────────────────────────────────
        #
        # AUCUNE ETAPE D'AMELIORATION NE DOIT EMPORTER LA LIVRAISON.
        #
        # Business plan `b8da2640`, 13/08/2026 : 21 chapitres sur 22, 3,55 €
        # payes, `qa_status` reste a `failed` — et aucun document, aucun email.
        # Une exception levee ENTRE la passe QA et le gate faisait sortir toute
        # la fin du pipeline, assemblage compris.
        #
        # Le correctif precedent protegeait la seule boucle de correction. Le
        # principe etait juste, applique un cran trop bas : c'est la SEQUENCE
        # entiere d'amelioration — QA, controle de couverture —
        # qui doit pouvoir echouer sans detruire ce qui est ecrit.
        #
        # Chaque etape journalise son echec ; aucune ne decide plus si le
        # document existe.
        import logging  # noqa: PLC0415

        _journal = logging.getLogger(__name__)

        from .qa import run_qa_pass  # noqa: PLC0415
        try:
            run_qa_pass(job)
        except Exception:  # noqa: BLE001 — la QA n'est pas la livraison
            _journal.exception(
                "Passe QA interrompue pour le job %s : la suite continue.", job.id
            )

        # ── Les questions du client ont-elles reçu une réponse ? ────────────
        #
        # Angle mort exact, signalé par la cliente le 09/08/2026 : « éviter
        # d'avoir une étude très complète en apparence mais qui laisse
        # certaines questions initiales insuffisamment traitées ». Le gate
        # regarde la troncature et la cohérence, la conformité regarde la
        # forme, la vérification regarde les chiffres — personne ne relisait le
        # brief pour se demander si on y avait répondu (règle 9).
        #
        # Le résultat ne BLOQUE pas : il nomme. Un approfondissement
        # automatique réécrirait des chapitres, donc dépenserait, et ce projet
        # a appris quatre fois qu'on règle mal ce qu'on n'a pas d'abord mesuré.
        try:
            _controler_les_demandes_du_client(job)
        except Exception:  # noqa: BLE001 — un controle n'est pas la livraison
            _journal.exception(
                "Controle de couverture interrompu pour le job %s.", job.id
            )

        # Hors chaîne Word, pas de contrôleur final : la boucle du gate reste
        # le SEUL correcteur de ces dossiers. La supprimer pour eux aussi les
        # laissait partir sans qu'aucun motif ait été retenté (relecture du
        # 13/09/2026). Elle ne double rien : le contrôleur sort aussitôt.
        try:
            from documents.livrable_word import chaine_word_active  # noqa: PLC0415

            if not chaine_word_active(job):
                from .correction import run_correction_loop  # noqa: PLC0415

                run_correction_loop(job, inclure_les_checks=True)
        except Exception:  # noqa: BLE001 — la correction n'est pas la livraison
            _journal.exception(
                "Correction hors chaîne Word interrompue pour le job %s.", job.id
            )

        # PLUS DE BOUCLE DE CORRECTION ICI pour la chaîne Word, et plus de
        # verdict du gate non plus.
        #
        # Jusqu'au 13/09/2026, cette tâche réécrivait les chapitres fautifs aux
        # yeux du gate, puis confiait le document à la relecture finale, qui
        # réécrivait ceux qui l'étaient aux siens. Deux correcteurs en série :
        # sur la stratégie `a678b10a`, le premier a dépensé près de deux euros
        # sans fermer ses motifs, et le second a trouvé le budget vide. Le
        # contrôleur final lit désormais les motifs du gate lui-même.
        #
        # Le VERDICT du gate — `qa_status` et l'incident — est rendu après la
        # correction, sur le document qui part (`_rendre_le_verdict_du_gate`).
        # Le rendre ici annonçait des points « non résolus » qu'on n'avait pas
        # encore essayé de résoudre (règle 2 : un motif doit être vrai du
        # document que le lecteur reçoit).

        # Mémorise les faits de marché validés pour les futurs runs
        # sur le même secteur/pays (fact store inter-runs).
        try:
            from .fact_store import export_facts  # noqa: PLC0415
            export_facts(job)
        except Exception:  # noqa: BLE001
            import logging  # noqa: PLC0415
            logging.getLogger(__name__).exception(
                "fact_store: export non bloquant échoué pour le job %s", job.id
            )

        # ── Relecture FINALE, sur le fichier lui-même ───────────────────
        #
        # Tout ce qui precede juge la MATIERE du document : chapitres valides,
        # markdown rendu. Le `.docx` que le client ouvre n'etait relu par
        # personne avant l'envoi, et ses reserves partaient avec lui.
        #
        # Ici, le document est assemble, RELU, ses chapitres fautifs reecrits,
        # puis refait — et c'est le document relu qui part.
        #
        # Elle tourne dans SA PROPRE TACHE, et c'est la lecon du 12/09/2026 :
        # lancee ici, dans le processus qui vient d'ecrire vingt-et-un
        # chapitres, elle a ete TUEE deux fois sur un dossier de deux cents
        # pages — sans exception, donc sans incident, sans trace et sans
        # document envoye. Elle refait l'assemblage complet alors que la
        # memoire de la generation est encore occupee.
        #
        # Une tache separee repart sur une memoire liberee, et surtout la
        # livraison ne depend plus de sa survie.
        controler_puis_livrer_task.delay(job_id)

    _effacer_les_textes_orphelins()
    return str(job.id)


def _rendre_le_verdict_du_gate(job: GenerationJob) -> None:
    """Le gate juge le document TEL QU'IL PART : après la correction.

    LE DOCUMENT PART QUAND MÊME. Décision cliente du 13/08/2026 : « l'envoi du
    document doit être auto et sans aucune action de ma part ». Sur les quatre
    motifs qu'elle avait relevés ce jour-là, trois étaient faux — retenir un
    livrable payé sur des motifs que nous inventons revenait à lui faire porter
    nos défauts.

    L'incident RESTE, en HIGH : ce que la correction n'a pas pu fermer doit se
    voir. Ce qui disparaît, c'est l'attente — pas la trace.
    """
    from .gate import run_delivery_gate  # noqa: PLC0415

    job.refresh_from_db()
    report = run_delivery_gate(job)
    if report.passed:
        # Sans effacer un `failed` posé par la passe QA : le gate ne juge pas
        # ce qu'elle a jugé, et son vert ne vaut pas pour elle.
        GenerationJob.objects.filter(pk=job.pk).exclude(
            qa_status=QAStatus.FAILED
        ).update(qa_status=QAStatus.PASSED)
        return
    GenerationJob.objects.filter(pk=job.pk).update(qa_status=QAStatus.BLOCKED)
    # Le compte annoncé est celui des REMARQUES DISTINCTES, pas celui des
    # lignes d'échec.
    #
    # Mesuré sur les deux études de marché de la cliente du 28/10/2026 : « 22
    # point(s) non résolu(s) » et « 24 », alors que le relecteur n'avait écrit
    # que DIX remarques — chacune portant sur plusieurs chapitres, et répétée
    # une fois par chapitre nommé. Le compte triplait le problème.
    #
    # Ce n'est pas cosmétique. Un chiffre faux fait prendre des décisions : la
    # veille, 22 incidents m'ont fait conclure que le correctif du taux de
    # capture avait échoué, alors que le document, lui, l'appliquait
    # correctement. Un motif doit être vrai de ce que le lecteur constatera
    # (règle 2), et un COMPTE est un motif.
    #
    # Les lignes d'échec restent entières dans `details` : c'est leur
    # `chapter_number` qui dit à la boucle de correction quoi réécrire, et les
    # dédoublonner priverait des chapitres de leur réparation.
    distinctes = len({echec.detail for echec in report.failures})
    sur_chapitres = (
        f" sur {len(report.failures)} chapitres"
        if len(report.failures) > distinctes
        else ""
    )
    OperationalIncident.objects.create(
        title=(
            f"Gate qualité : {distinctes} remarque(s) non résolue(s)"
            f"{sur_chapitres}, document livré quand même (job {job.id})"
        ),
        severity=IncidentSeverity.HIGH,
        job=job,
        order=job.order,
        details=report.as_details(),
    )


def _verdict_sans_risque(job: GenerationJob) -> None:
    """Le verdict ne doit jamais emporter la livraison — ni se taire en panne.

    Un gate qui plante laissait `qa_status` à la valeur de la passe QA, souvent
    « passed », et aucun incident : un document parti sans juge ressemblait à
    un document jugé sain (règle 1, relecture du 13/09/2026).
    """
    try:
        _rendre_le_verdict_du_gate(job)
    except Exception as erreur:  # noqa: BLE001 — un verdict n'est pas la livraison
        import logging  # noqa: PLC0415

        logging.getLogger(__name__).exception(
            "Verdict du gate impossible pour le job %s : le document part tel quel.",
            job.id,
        )
        GenerationJob.objects.filter(pk=job.pk).update(qa_status=QAStatus.BLOCKED)
        OperationalIncident.objects.create(
            title=f"Verdict du gate impossible, document livré sans verdict (job {job.id})",
            severity=IncidentSeverity.HIGH,
            job=job,
            order=job.order,
            details={"type": "verdict_gate", "erreur": f"{type(erreur).__name__} : {erreur}"},
        )


@shared_task(name="generation.controler_puis_livrer")  # type: ignore[untyped-decorator]
def controler_puis_livrer_task(job_id: str) -> str:
    """Relit le document assemble, le fait corriger, PUIS le livre.

    La livraison ne depend jamais de la relecture : une panne devient un
    incident et le document part tel quel. Le client a paye un document ; un
    perfectionnement qui l'emporte est pire que son absence.
    """
    job = GenerationJob.objects.get(id=job_id)
    try:
        from .controle_final import relire_avant_envoi  # noqa: PLC0415

        relire_avant_envoi(job)
    except Exception as exc:  # noqa: BLE001 — la livraison prime toujours
        import logging  # noqa: PLC0415

        logging.getLogger(__name__).exception(
            "Controle final impossible pour le job %s : le document part tel quel",
            job.id,
        )
        OperationalIncident.objects.create(
            title=f"Controle final du document impossible (job {job.id})",
            severity=IncidentSeverity.HIGH,
            job=job,
            order=job.order,
            details={
                "type": "controle_final",
                "erreur": f"{type(exc).__name__} : {exc}",
                "consigne": (
                    "Le document est parti sans cette relecture. "
                    "Le relire avant de le remettre au client final."
                ),
            },
        )

    # La relecture finale REMET des chapitres en réécriture, et une réécriture
    # qui échoue laissait le chapitre dans l'état où l'échec l'avait mis.
    #
    # ATTENTION À CE QUI A MOTIVÉ CECI, ET À CE QUI NE L'A PAS MOTIVÉ.
    # Le 28/10/2026 j'ai relevé le chapitre 12 du business plan `578c7024`
    # « en cours » sur un dossier `done`, et j'en ai conclu qu'il était bloqué.
    # C'ÉTAIT FAUX : cette tâche-ci tourne APRÈS le passage en `done`, donc un
    # chapitre en réécriture y est normal. Les deux dossiers se sont terminés
    # 22/22, sans intervention. Le défaut observé n'existait pas.
    #
    # Ce qui reste vrai, et qui ne dépend pas de cette observation :
    # `payloads_du_job` n'assemble que les chapitres `DONE`, donc un chapitre
    # qu'une réécriture échouée laisse non refermé QUITTERAIT le document sans
    # erreur et avec un gate au vert. C'est un filet, pas la réparation d'un
    # défaut mesuré — et il est posé avant la livraison parce que c'est le seul
    # endroit où il sert (règle 3).
    #
    # `fermer_les_chapitres_inacheves` rend sa version précédente au lecteur
    # quand elle est encore rendable, et ne déclare un trou que s'il y en a un.
    try:
        from .runner import fermer_les_chapitres_inacheves  # noqa: PLC0415

        fermer_les_chapitres_inacheves(job)
    except Exception:  # noqa: BLE001 — la livraison prime toujours
        import logging  # noqa: PLC0415

        logging.getLogger(__name__).exception(
            "Fermeture des chapitres inacheves impossible pour le job %s.", job.id
        )

    job.refresh_from_db()
    # L'envoi AVANT le verdict. Une fois la relecture terminée, le gardien ne
    # rattrape plus ce dossier : un worker tué pendant le rendu du gate — deux
    # cents pages — le priverait de son envoi pour de bon. Le verdict, lui,
    # n'est qu'une étiquette et un incident (relecture du 13/09/2026).
    _livrer(job)
    _verdict_sans_risque(job)
    _effacer_les_textes_orphelins()
    return str(job.id)


def _effacer_les_textes_orphelins() -> None:
    """Le dossier a fini : le texte des pièces retirées pendant qu'il tournait part.

    Ne lève jamais — c'est du ménage de rétention, pas une étape du dossier ;
    la purge des pièces jointes le refait de toute façon.
    """
    try:
        from .documents_client import effacer_les_textes_orphelins  # noqa: PLC0415

        effacer_les_textes_orphelins()
    except Exception:  # noqa: BLE001
        import logging  # noqa: PLC0415

        logging.getLogger(__name__).exception("Effacement des textes orphelins impossible")


def _livrer(job: GenerationJob) -> None:
    """Envoie le document terminé — sauf reprise de validation « sans envoi ».

    Une reprise lancée avec `sans_envoi` (`job_regenerer`) s'assemble et
    devient téléchargeable dans la console, mais aucun courriel ne part :
    on la lit avant que le client la reçoive, et l'envoi se fait ensuite par
    « Renvoyer ». Tout autre dossier livre comme avant.

    Le drapeau ne vaut QUE sur une reprise prouvée : le `raw_payload` d'une
    commande Systeme.io est le webhook brut, et une clé `sans_envoi` venue de
    là suffirait sinon à priver un client de son document (audit du
    11/09/2026).
    """
    from organisations.liaison import (  # noqa: PLC0415
        est_un_essai_interne,
        est_une_reprise_a_nos_frais,
    )

    brut = job.order.raw_payload if isinstance(job.order.raw_payload, dict) else {}
    # Un essai interne (`hors_espace`) change de fiche : la preuve « même
    # client » ne peut pas tenir, et il n'y a de toute façon personne à qui
    # écrire. Il s'assemble, jamais il ne s'envoie.
    if est_un_essai_interne(job) or (
        brut.get("sans_envoi") is True and est_une_reprise_a_nos_frais(job)
    ):
        from delivery.services import assembler_sans_envoyer  # noqa: PLC0415

        assembler_sans_envoyer(job)
        return

    from delivery.tasks import deliver_job_task  # noqa: PLC0415

    deliver_job_task.delay(str(job.id))


#: Deux heures : au-delà, une boucle de correction est morte avec son worker,
#: et le verrou ne doit pas empêcher la suivante pour toujours.
_VERROU_CORRECTION_S = 2 * 3600


def _cle_de_verrou(job_id: str) -> str:
    return f"evkha:correction:{job_id}"


def verrou_de_correction(job_id: str) -> bool:
    """Vrai si CETTE boucle de correction obtient le dossier, faux si une autre l'a.

    Rien ne l'empêchait : deux clics sur « corriger » lançaient deux boucles
    sur le même dossier, chacune sous le plafond, chacune payée (audit du
    26/09/2026). `cache.add` est atomique sur Redis — le cache de production —
    comme sur le cache local des tests.
    """
    return bool(cache.add(_cle_de_verrou(job_id), 1, _VERROU_CORRECTION_S))


def liberer_verrou_de_correction(job_id: str) -> None:
    cache.delete(_cle_de_verrou(job_id))


def correction_en_cours(job_id: str) -> bool:
    return cache.get(_cle_de_verrou(job_id)) is not None


@shared_task(name="generation.recontroler_et_corriger")  # type: ignore[untyped-decorator]
def recontroler_et_corriger_task(job_id: str) -> str:
    """Boucle de correction en TACHE DE FOND, puis verdict — jamais en requête.

    La première version du recontrôle « corriger » tournait dans la requête
    HTTP (10/08/2026, job `026fecea`) : le serveur web a tué le worker à son
    délai de garde, la réponse a été un 500, et le chapitre en cours de
    régénération est resté fantôme en `running` — le motif du dossier de la
    cliente du 09/08, reproduit en miniature par l'outil censé réparer.

    Une régénération est une génération : elle vit là où vivent les
    générations. Le Cost Engine borne la dépense au plafond du dossier,
    comme pendant la production. Aucune livraison ici — seule l'étiquette
    change, et l'incident porte les motifs frais si le blocage tient.
    """
    job = GenerationJob.objects.select_related("order").get(id=job_id)
    if not verrou_de_correction(job_id):
        _log.warning("Job %s : une correction est déjà en cours, appel ignoré.", job_id)
        return f"{job.id}:deja_en_cours"
    try:
        return _corriger_et_juger(job)
    except Exception as erreur:
        # Sans ceci, un plantage laissait l'ancien `qa_status` en place et
        # aucune trace : le tableau de bord montrait un dossier « en
        # correction » qui ne l'était plus (audit du 26/09/2026).
        OperationalIncident.objects.create(
            title=f"Correction interrompue par une erreur (job {job.id})",
            severity=IncidentSeverity.HIGH,
            job=job,
            order=job.order,
            details={"erreur": f"{type(erreur).__name__} : {str(erreur)[:400]}"},
        )
        raise
    finally:
        liberer_verrou_de_correction(job_id)


def _corriger_et_juger(job: GenerationJob) -> str:
    """La boucle de correction puis le verdict — le corps de la tâche ci-dessus."""
    from .checks_blocs import rejouer_les_checks_ouverts  # noqa: PLC0415
    from .correction import run_correction_loop  # noqa: PLC0415
    from .gate import run_delivery_gate  # noqa: PLC0415

    # `inclure_les_checks` : cette tâche N'EST lancée que par le bouton
    # « corriger » du recontrôle — donc par une décision humaine, celle-là même
    # que le manuel exige avant de rejouer un CHECK de bloc.
    rapport = run_correction_loop(job, inclure_les_checks=True)

    # LA RÉGÉNÉRATION SEULE NE DÉBLOQUE RIEN.
    #
    # Le gate lit les incidents CHECK encore OUVERTS. Réécrire les chapitres
    # ne rejoue pas le CHECK et ne ferme pas l'incident : le dossier reste
    # bloqué sur un verdict rendu avant la correction. Mesuré sur `cc0dfe14`
    # (11/08/2026) : dix-sept chapitres régénérés pour 0,74 €, dix-neuf motifs
    # avant, vingt-et-un après — la boucle ne pouvait pas converger.
    #
    # C'est le défaut de la règle 9 dans sa forme la plus coûteuse : une
    # réparation qui n'atteint pas ce qui juge. On rejoue donc les CHECK dont
    # les chapitres viennent d'être réécrits, et on ferme les incidents que le
    # document ne justifie plus.
    rejoues = rejouer_les_checks_ouverts(job)
    if rejoues:
        rapport = run_delivery_gate(job)

    verdict = QAStatus.PASSED if rapport.passed else QAStatus.BLOCKED
    GenerationJob.objects.filter(pk=job.pk).update(qa_status=verdict)

    # Ce que le client télécharge doit être le document CORRIGÉ. Les chapitres
    # réécrits ne réassemblaient pas les artefacts : l'espace client servait
    # l'ancien Word et l'ancien PDF sous un verdict vert (règle 3 — ce qui est
    # refait après le contrôle se contrôle ; audit du 26/09/2026). Même
    # assemblage et même contrôle du fichier que la livraison, sans courriel :
    # « Renvoyer » reste une décision humaine.
    from delivery.services import assembler_sans_envoyer  # noqa: PLC0415

    assembler_sans_envoyer(job)

    if not rapport.passed:
        OperationalIncident.objects.create(
            title=f"Gate qualité (correction) : toujours bloqué (job {job.id})",
            severity=IncidentSeverity.HIGH,
            job=job,
            order=job.order,
            details=rapport.as_details(),
        )
    return f"{job.id}:{verdict}"

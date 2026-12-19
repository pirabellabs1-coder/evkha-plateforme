from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from django.utils import timezone

from catalog.models import DeliverableType
from intake.models import IntakeSubmission
from integrations.claude import _DEFAULT_MAX_TOKENS, ClaudeClient, get_claude_client
from monitoring.models import IncidentSeverity, OperationalIncident
from organisations.liaison import debiter_pour_job

from .blueprints import chapters_for_deliverable, get_blueprint
from .chapitres.configuration import est_declare
from .checks_blocs import (
    BLOCS_PAR_IDENTIFIANT,
    INCIDENT_TYPE_CHECK_BLOC,
    BlocDefinition,
    CheckResult,
    bloc_pour_chapitre,
    check_bloc,
)
from .coherence import (
    CoherenceConflictError,
    extract_and_lock_chiffres_cles,
    extract_and_lock_numeric_facts,
    seed_locked_facts_from_variables,
)
from .cost import (
    CostBudgetExceededError,
    max_tokens_for_job,
    record_chapter_cost,
    tokens_pour_cible,
)
from .models import ChapterGeneration, ChapterStatus, GenerationJob, JobStatus
from .prompts import build_chapter_prompt, build_section_prompt, build_system_prompt
from .qa import detect_violations, repair_rule_based
from .socle import (
    SocleGenerationError,
    etablir_socle,
    livrable_supporte,
    socle_actif,
    socle_verrouille,
)

# QC Evangeline #1 : porte le resume operationnel a 1200 chars et priorise les
# phrases chiffrees/sourcees. En dessous, tous les chiffres cles fuyaient d'un
# chapitre a l'autre => 6 valeurs differentes pour un meme indicateur.
_SUMMARY_MAX_CHARS = 1200
_SOURCES_SPLIT = re.compile(r"\n\s*sources\b", re.IGNORECASE)
_NUMERIC_HINT = re.compile(r"\d|%|€|\$|CFA|EUR|USD|M€|Md€|Mds|millions?|milliards?", re.IGNORECASE)
_MAX_VALIDATION_RETRIES = 1

# Em-dash et en-dash sont des signatures IA immediatement reperees par les
# lecteurs professionnels. La consigne prompt (TYPOGRAPHIE) demande a Claude
# de les eviter dans la prose, mais il en glisse regulierement. Ce regex les
# elimine en post-processing : remplace " — " et " – " par ", ". Le tiret
# court "-" reste intact pour les mots composes (self-stockage...).
# EXCEPTION (Bloc 1 Consignes) : les titres/sous-titres au format
# « X.Y — Titre » conservent leur tiret cadratin — c'est le format IMPOSE
# par les consignes d'ecriture. Le strip est donc applique ligne par ligne
# en sautant les lignes de titre.
_AI_TELL_DASHES = re.compile(r"\s*[—–]\s*")
_HEADING_LINE = re.compile(r"^\s*(?:#{1,6}\s|\*\*?\d+\.\d+\s*[—–]|\d+\.\d+\s*[—–])")


def _remplacer_tiret(match: re.Match[str]) -> str:
    """Choisit le remplacement d'un tiret cadratin selon son contexte.

    Deux contextes ou la virgule detruit l'information (constate sur le run
    reel 010e3bf2, chapitre 2) :
      - fourchette chiffree : « 100 — 120 kEUR » devenait « 100, 120 kEUR »,
        illisible dans un tableau financier et lu comme une erreur de calcul ;
      - cellule de tableau ne contenant que le tiret (« sans objet ») :
        « <td>—</td> » devenait « <td>,</td> », cellule videe de son sens.
    """
    ligne = match.string
    avant = ligne[: match.start()].rstrip()
    apres = ligne[match.end() :].lstrip()
    # Cellule de tableau reduite au seul tiret : convention « sans objet ».
    if avant.endswith((">", "|")) and apres[:1] in ("<", "|"):
        return match.group(0)
    # Fourchette chiffree : on ecrit la borne en clair.
    if avant[-1:].isdigit() and apres[:1].isdigit():
        return " à "
    return ", "


def _strip_ai_tell_dashes(content: str) -> str:
    """Retire les em-dashes / en-dashes de la prose, en preservant les titres.

    Ceinture-bretelles avec la regle typographique injectee dans le system
    prompt : garantit la couverture meme si Claude ignore la consigne.
    Les lignes de titre (markdown '#', ou sous-titre numerote 'X.Y — Titre')
    gardent leur tiret cadratin, exige par le Bloc 1 des Consignes EVKHA.
    Les fourchettes chiffrees et les cellules « sans objet » sont preservees
    par _remplacer_tiret : la virgule y detruirait la donnee.
    """
    lines = content.split("\n")
    out = [
        line if _HEADING_LINE.match(line) else _AI_TELL_DASHES.sub(_remplacer_tiret, line)
        for line in lines
    ]
    return "\n".join(out)


def _plafonner_sur_cible(
    job: GenerationJob,
    chapter: ChapterGeneration,
    max_tokens: int,
    *,
    sections: tuple[str, ...],
) -> int:
    """Borne la sortie sur la cible editoriale du chapitre (ou de la section).

    `max_words` du blueprint s'entend PAR SECTION quand le chapitre est
    decoupe (cf. son docstring) : on applique donc la meme cible que celle
    annoncee au modele par `build_section_prompt`, sans quoi la borne dure et
    la consigne du prompt se contrediraient.

    Sans ce plafond, la consigne de concision restait un voeu : le modele
    disposait de 8 192 tokens par appel, soit ~5 100 mots pour une cible de
    900.
    """
    from .blueprints import SECTION_MAX_WORDS, get_blueprint  # noqa: PLC0415

    blueprint = get_blueprint(job.deliverable_type, chapter.chapter_number)
    if blueprint is None or not blueprint.max_words:
        return max_tokens
    if sections:
        # Une seule valeur pour toutes les sections du chapitre : on retient la
        # plus large des surcharges, la borne reste correcte pour les autres.
        cibles = [SECTION_MAX_WORDS.get(s, blueprint.max_words) for s in sections]
        cible = max(cibles) if cibles else blueprint.max_words
    else:
        cible = blueprint.max_words
    plafond = tokens_pour_cible(cible)
    return min(max_tokens, plafond) if plafond else max_tokens


def _resolve_tokens(content: str, job: GenerationJob) -> str:
    """Brique 1 : remplace les tokens client par la valeur exacte du brief.

    Applique AVANT la validation : sinon un token legitime `{{emprunt}}` serait
    signale comme placeholder non resolu et declencherait un retry inutile.
    Un token INCONNU est laisse en place — la validation le detecte alors et le
    retry demande au modele de le corriger.
    """
    from .substitution import resolve_client_fact_tokens  # noqa: PLC0415

    resolved, _unresolved = resolve_client_fact_tokens(content, job)
    return resolved


_log = logging.getLogger(__name__)

class GenerationRunError(RuntimeError):
    """Echec irrecuperable d'un cycle de generation (au moins un chapitre KO)."""


class CreditsInsuffisantsError(GenerationRunError):
    """Le portefeuille de l'organisation ne couvre pas cette generation.

    « Commande bloquee avec proposition d'achat de credits additionnels. Aucun
    decouvert. » (§11) — le job est marque FAILED sans qu'aucun appel facture
    n'ait ete emis.
    """


class CheckInitialBlockedError(GenerationRunError):
    """Le CHECK INITIAL a echoue : la fiche projet n'est pas prete.

    Manuel EVKHA p.3 : « Si la fiche projet est complete, coherente et fidele
    a la demande, commencer le chapitre 1. Sinon, corriger la fiche ou demander
    la precision necessaire AVANT TOUTE REDACTION. » Et p.2 : « On ne continue
    jamais par automatisme. » On stoppe donc la generation avant le chapitre 1 :
    l'admin doit corriger le brief / la fiche puis relancer.
    """


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text)
    return [p.strip() for p in parts if p.strip()]


def _operational_summary(content: str) -> str:
    """Resume operationnel : phrases chiffrees/sourcees priorisees, cap 1200 chars.

    On retire le bloc Sources puis on selectionne d'abord toutes les phrases
    contenant un chiffre ou une unite monetaire (celles qui doivent absolument
    fuir vers les chapitres suivants pour eviter les incoherences chiffrees).
    Les autres phrases completent jusqu'a la cap.
    """
    body = _SOURCES_SPLIT.split(content, maxsplit=1)[0].strip()
    if not body:
        return ""
    body = " ".join(body.split())
    if len(body) <= _SUMMARY_MAX_CHARS:
        return body

    sentences = _split_sentences(body)
    numeric = [s for s in sentences if _NUMERIC_HINT.search(s)]
    others = [s for s in sentences if not _NUMERIC_HINT.search(s)]

    kept: list[str] = []
    used = 0
    for group in (numeric, others):
        for sentence in group:
            if used + len(sentence) + 1 > _SUMMARY_MAX_CHARS:
                continue
            kept.append(sentence)
            used += len(sentence) + 1

    if not kept:
        return body[:_SUMMARY_MAX_CHARS].rstrip() + "..."
    return " ".join(kept)


def _variables_for(job: GenerationJob) -> dict[str, object]:
    submission = IntakeSubmission.objects.filter(order=job.order).first()
    return submission.normalized_variables if submission else {}


def _build_phase0_plan(job: GenerationJob, variables: dict[str, object]) -> str:
    """Plan pré-génération déterministe, sans recopier le brief client.

    Historique : ce plan listait auparavant tous les concurrents, exigences et
    sous-sections avec des "RÈGLE ABSOLUE". Deux problèmes majeurs identifiés :
    1. Duplication : VARIABLES_PROJET (context.py) sérialise déjà tout le brief
       dans le user prompt. Ré-émettre dans le system prompt coûte ~1500 tok/appel
       × 30 appels = ~45k tok/job = ~€0.12/job pour zéro info nouvelle.
    2. Contradiction : "traiter les N concurrents dans l'ordre exact" écrasait
       `ec.01.identification` qui dit "sélectionne les 8 plus pertinents". Prompts
       contradictoires → Claude sur-focalise sur les concurrents et zappe
       d'autres sous-parties (ex. chap 6.2 EC absent).

    Fix : bloc court (~350 chars, cachable) qui rappelle l'importance du brief
    SANS lister ni contraindre l'ordre. La sélection/priorisation reste
    gouvernée par les prompts individuels du prompt_library.
    """
    if not chapters_for_deliverable(job.deliverable_type):
        return ""

    has_brief = any(
        _var(variables, k) for k in ("CONCURRENTS", "DEMANDES_SPECIFIQUES", "ELEMENTS_A_RETENIR")
    )
    if not has_brief:
        return ""

    return (
        "PLAN VERROUILLÉ — CONTRAINTES DE GÉNÉRATION\n"
        "- Le brief client (CONCURRENTS, DEMANDES_SPECIFIQUES, ELEMENTS_A_RETENIR) "
        "est transmis une seule fois via VARIABLES_PROJET dans le user prompt.\n"
        "- Pour les concurrents, applique la consigne du chapitre cible : "
        "sélectionner, compléter ou ordonner selon ce que demande CE chapitre.\n"
        "- Pour les chapitres découpés, traite intégralement la SECTION_A_GENERER "
        "courante ; les autres sections sont pilotées par leurs appels dédiés.\n"
        "- Ne survole aucune demande spécifique du brief."
    )


def _repartir_les_demandes(
    job: GenerationJob, *, client: Any, variables: Mapping[str, object]
) -> None:
    """Confie les demandes du brief aux chapitres, une fois par dossier.

    Idempotent : une relance garde une répartition RÉUSSIE — les chapitres
    écrits l'ont lue, ceux qui restent doivent lire la même. Une répartition
    en échec se refait tant qu'aucun chapitre de fond n'est écrit : personne
    ne l'a encore lue.

    Ne lève jamais ; un échec se dit dans un incident, et les chapitres
    retombent sur le brief brut (règle 1 : ne pas se taire, mais ne pas tuer
    l'étude).
    """
    try:
        _repartir_ou_dire_pourquoi(job, client=client, variables=variables)
    except Exception:  # noqa: BLE001 — la répartition ne tue jamais l'étude
        _log.exception("Répartition des demandes impossible (job %s)", job.id)


def _repartir_ou_dire_pourquoi(
    job: GenerationJob, *, client: Any, variables: Mapping[str, object]
) -> None:
    from .repartition import CLE, repartir_les_demandes  # noqa: PLC0415

    deja = (job.memoire_etude or {}).get(CLE)
    if deja is not None and (
        deja.get("executee")
        or job.chapters.filter(chapter_number__gt=0, status=ChapterStatus.DONE).exists()
    ):
        return
    repartition = repartir_les_demandes(
        client=client,
        variables=variables,
        plan=chapters_for_deliverable(str(job.deliverable_type)),
    )

    # La trace AVANT le coût : si l'écriture du coût échouait, la répartition
    # payée resterait au moins lue par les chapitres.
    trace = {**(job.memoire_etude or {}), CLE: repartition.en_dict()}
    job.memoire_etude = trace
    GenerationJob.objects.filter(pk=job.pk).update(memoire_etude=trace)

    # Comptée sur la fiche projet, comme le CHECK initial : c'est un appel du
    # dossier, pas d'un chapitre. Tous les essais, réussis ou non.
    porteur = job.chapters.order_by("chapter_number").first()
    if porteur is not None:
        from .cost import POSTE_REPARTITION, record_additional_cost  # noqa: PLC0415

        record_additional_cost(
            chapter=porteur,
            input_tokens=repartition.input_tokens,
            output_tokens=repartition.output_tokens,
            model=repartition.modele or None,
            poste=POSTE_REPARTITION,
        )

    if not repartition.executee:
        OperationalIncident.objects.create(
            title=f"Demandes du client NON réparties entre les chapitres (job {job.id})",
            severity=IncidentSeverity.MEDIUM,
            job=job,
            order=job.order,
            details={
                "type": "repartition_des_demandes",
                **repartition.en_dict(),
                "consequence": (
                    "Les demandes sans chapitre ne sont confiées à personne : "
                    "elles ne reçoivent que le brief brut, comme avant le "
                    "02/11/2026. Relire la couverture des demandes à la "
                    "livraison."
                ),
            },
        )


def _var(v: dict[str, object], k: str) -> str:
    """Lit une variable normalisée en gérant les valeurs list-valued de Tally.

    Tally peut envoyer un champ multi-select comme list ; intake/services.py
    stocke la valeur brute sans coercion. str([...]) produit du charabia
    (crochets + quotes) — on rejoint proprement avec ', ' à la place.
    """
    raw = v.get(k)
    if raw is None:
        return ""
    if isinstance(raw, list):
        return ", ".join(str(x).strip() for x in raw if str(x).strip())
    return str(raw).strip()


#: Motifs qui ne valent pas la peine d'etre rejoues.
#:
#: Rejouer un budget depasse ou une annulation ne ferait que depenser
#: davantage pour le meme refus. Liste FERMEE de ce qu'on ne rejoue pas — on
#: rejoue tout le reste, y compris les erreurs qu'on n'a pas prevues, parce que
#: c'est precisement celles-la qui coutent le plus cher (regle 4).
ERREURS_SANS_REPRISE = (CostBudgetExceededError, CheckInitialBlockedError)


def _moteur_structure(job: GenerationJob) -> bool:
    """Le job passe-t-il par le moteur structure (socle + payload) ?

    Une seule source pour cette verite (regle 5). Elle gouverne DEUX decisions
    qui doivent rester d'accord : par quel chemin un chapitre est ecrit, et par
    quel chemin il est REecrit. Les laisser diverger, c'est reparer une
    representation du chapitre pendant que le document en rend une autre.
    """
    return (
        socle_actif()
        and livrable_supporte(job)
        and est_declare(str(job.deliverable_type))
    )


def _produire_avec_reprises(
    job: GenerationJob, chapter: Any, *, client: Any, socle: Any
) -> None:
    """Produit un chapitre, en REESSAYANT — ce que ce runner ne faisait pas.

    ## Pourquoi cette fonction existe

    Trois generations reelles, trois morts, une seule cause structurelle.

    Ce runner appelait `produire_chapitre` UNE fois et laissait l'exception
    remonter. Or il est le chemin de production : la tache Celery par chapitre,
    qui porte une boucle de reprise complete avec temporisation exponentielle,
    n'est employee par rien.

    - Run nº1 : mort au chapitre 1 sur un ecart de volume de 20 %.
    - Run nº2 : mort au chapitre 5 sur un resume de 254 mots pour 250.
    - Run nº3 : mort au chapitre 20 sur `blocs : Field required` — une reponse
      de modele incomplete, c'est-a-dire l'incident TRANSITOIRE par excellence.
      Dix-neuf chapitres ecrits, 1,21 EUR, perdus.

    J'ai corrige les deux premiers en rendant les regles concernees tolerantes.
    C'etait traiter deux instances d'un defaut dont la classe est ici : un
    chemin sans reprise transforme le moindre alea en perte totale (regle 4).

    ## Ce que la reprise coute, et ce qu'elle evite

    Une tentative supplementaire coute un appel — de l'ordre de six centimes.
    L'absence de reprise a coute 1,21 EUR et vingt minutes, trois fois. Le
    plafond vient de `tentatives_max` (3), la meme valeur que la tache Celery
    utilise deja : une seule source pour cette verite (regle 5).

    ## Pourquoi la derniere tentative se declare

    L'arbitrage de conformite accepte les ecarts de forme sur la DERNIERE
    tentative seulement. Il ne peut pas le deviner : `retry_count` n'est
    incremente que par le chemin d'echec, et le deduire ici recreerait le
    defaut du run nº1. On le lui dit.

    ## Ou vit desormais la boucle

    Dans `chapitres.services`, avec le cycle de vie du chapitre — parce qu'elle
    doit servir a la REPARATION autant qu'a la premiere ecriture. Ecrite ici,
    elle ne couvrait que la premiere : le run `4c8cfa53` du 05/08/2026 est mort
    a la reparation du chapitre 3, en une seule tentative. Ce qui ecrit un
    chapitre et ce qui le REECRIT doivent avoir les memes droits a l'erreur
    (regle 4), et cette verite n'a qu'une source (regle 5).
    """
    from .chapitres.services import produire_avec_reprises  # noqa: PLC0415

    produire_avec_reprises(
        job, chapter.chapter_number, client=client, socle=socle,
        sans_reprise=ERREURS_SANS_REPRISE,
    )


def run_generation_job(
    job: GenerationJob,
    *,
    client: ClaudeClient | None = None,
) -> GenerationJob:
    """Genere tous les chapitres d'un job dans l'ordre.

    Resumable : les chapitres deja DONE sont ignores. Garde-fous : budget cout
    (regle d'or #1) et coherence (faits verrouilles). Tout echec marque le job
    FAILED, ouvre un incident operationnel et leve une exception — sauf un
    plafond franchi quand ce run n'a plus aucun chapitre a ecrire : le dossier
    suit alors la fin normale, l'incident budget restant ouvert.
    """
    client = client or get_claude_client()

    # Lot 4 — debit des credits AU LANCEMENT (cahier des charges §11), avant le
    # premier appel facture. Sans organisation rattachee, aucun debit : c'est le
    # flux Systeme.io en service, deja paye autrement. Une relance ne repaie pas
    # (idempotence par reference de job).
    autorise, raison = debiter_pour_job(job)
    if not autorise:
        GenerationJob.objects.filter(pk=job.pk).update(
            status=JobStatus.FAILED,
            error_message=f"Credits insuffisants : {raison}"[:2000],
        )
        msg = f"Generation refusee pour le job {job.id} : {raison}"
        raise CreditsInsuffisantsError(msg)

    job.status = JobStatus.RUNNING
    if job.started_at is None:
        job.started_at = timezone.now()
    job.error_message = ""
    job.save(update_fields=["status", "started_at", "error_message", "updated_at"])

    variables = _variables_for(job)
    seed_locked_facts_from_variables(job, variables)
    country = str(variables.get("PAYS", "")).strip()

    # Recherche web collectée UNE fois au démarrage (ancrage anti-hallucination
    # §6). Idempotent sur relance : si le brief existe déjà, on ne relance pas
    # les requêtes (coût + cohérence entre chapitres restants). Vide en mode
    # stub — le pipeline continue sans ancrage, comme avant.
    if not job.research_brief:
        from .research import ResultatRecherche, collecter_la_recherche  # noqa: PLC0415

        try:
            recherche = collecter_la_recherche(job.deliverable_type, variables)
        except Exception as erreur:  # noqa: BLE001 — la recherche ne doit jamais bloquer un job
            recherche = ResultatRecherche(
                requetes=1, echecs=1, fournisseur="(inconnu)",
                erreurs=[f"{type(erreur).__name__} : {str(erreur)[:160]}"],
            )
        brief = recherche.brief
        if recherche.recherches_facturees or recherche.input_tokens:
            from .cost import record_recherche_web  # noqa: PLC0415

            record_recherche_web(
                job,
                input_tokens=recherche.input_tokens,
                output_tokens=recherche.output_tokens,
                recherches=recherche.recherches_facturees,
                model=recherche.modele or None,
            )
        if recherche.muette:
            # Le dossier continue — mais il part SANS aucune source web, et ses
            # chapitres ne pourront citer aucune adresse vérifiable. Quatre
            # semaines de dossiers sont partis ainsi sans que rien ne le dise
            # (17/08 → 12/09/2026). Voir `ResultatRecherche`.
            OperationalIncident.objects.create(
                title=(
                    f"Recherche web VIDE : {recherche.requetes} requête(s), "
                    f"aucune source rapportée (job {job.id})"
                ),
                severity=IncidentSeverity.HIGH,
                job=job,
                order=job.order,
                details={
                    "type": "recherche_web_muette",
                    "fournisseur": recherche.fournisseur,
                    "requetes": recherche.requetes,
                    "echecs": recherche.echecs,
                    "erreurs": recherche.erreurs,
                    "consequence": (
                        "Aucune adresse web ne sera fournie aux chapitres : le "
                        "document ne pourra citer aucune source vérifiable."
                    ),
                },
            )
        if brief:
            job.research_brief = brief
            job.save(update_fields=["research_brief", "updated_at"])

    # Documents déposés par le client, lus AVANT le socle, qui en tire ses
    # chiffres. Jusqu'au 11/09/2026 aucun livrable ne les lisait (dossier
    # `f7f2fad9` : un prévisionnel et une étude régionale jamais vus, un marché
    # national sans source à leur place). Une panne de lecture ne tue pas le
    # dossier — mais elle ne se tait pas non plus : un incident la nomme.
    #
    # Seul le moteur structuré transmet ce texte au modèle. Lire les documents
    # sous l'ancien moteur les afficherait « lus » dans la console sans
    # qu'aucun prompt ne les reçoive.
    try:
        from .documents_client import lire_les_documents  # noqa: PLC0415

        if _moteur_structure(job):
            lire_les_documents(job)
    except Exception as exc:  # noqa: BLE001
        _log.exception("Lecture des documents du client impossible (job %s)", job.id)
        OperationalIncident.objects.create(
            title=f"Documents du client non lus : lecture en échec (job {job.id})",
            severity=IncidentSeverity.HIGH,
            job=job,
            order=job.order,
            details={"type": "documents_client", "erreur": f"{type(exc).__name__} : {exc}"},
        )
    from .documents_client import bloc_documents  # noqa: PLC0415

    documents_du_client = bloc_documents(job)

    # ── Socle verrouillé (lot 1) ─────────────────────────────────────────────
    #
    # `etablir_socle` existait depuis le lot 1 et n'était appelée QUE par une
    # action de l'administration Django. Le moteur en service n'en établissait
    # aucun. Consequence : le rendu Word du lot 3 refusait de produire le
    # livrable — « aucun socle verrouillé, ses graphiques n'auraient rien à
    # citer » — et tout le nouveau moteur restait hors circuit.
    #
    # Ici, et pas ailleurs : APRÈS la recherche web, qui l'alimente, et AVANT le
    # premier chapitre, qui le cite. Idempotent — une relance ne le repaie pas.
    #
    # Un socle en échec fait échouer le job. Continuer produirait des chapitres
    # sans référence commune, c'est-à-dire un document qui a l'air complet et
    # dont aucun chiffre n'est ancré (règle 1 : échouer bruyamment).
    # Un SEUL interrupteur pour tout le nouveau moteur. Les chapitres
    # structurés exigent le socle : deux drapeaux distincts autoriseraient la
    # combinaison « chapitres sans socle », qui ne produit que des échecs.
    moteur_structure = _moteur_structure(job)

    if moteur_structure:
        try:
            etablir_socle(
                job,
                client=client,
                variables=variables,
                brief_recherche=job.research_brief or "",
                documents_client=documents_du_client,
            )
        except SocleGenerationError as exc:
            GenerationJob.objects.filter(pk=job.pk).update(
                status=JobStatus.FAILED,
                error_message=f"Socle non établi : {exc}"[:2000],
            )
            OperationalIncident.objects.create(
                title=f"Socle non établi (job {job.id})",
                severity=IncidentSeverity.HIGH,
                job=job,
                order=job.order,
                details={"motifs": list(getattr(exc, "motifs", [])),
                         "tentatives": getattr(exc, "tentatives", 0)},
            )
            raise

        # Chaque demande du client reçoit un chapitre qui en a la charge,
        # AVANT le premier chapitre : c'est lui qui la lira. Voir
        # `generation.repartition` (étude `a6947890`, 48 demandes sur 54
        # insuffisamment traitées).
        _repartir_les_demandes(job, client=client, variables=variables)

    # Phase 0 : rappel court des exigences client. Garde `if not job.phase0_plan` :
    # sur une relance avec chapitres partiellement DONE, on préserve le plan
    # initial pour ne pas générer les chapitres restants avec un plan divergent
    # (ex. brief édité entre deux runs).
    if not job.phase0_plan:
        phase0_plan = _build_phase0_plan(job, variables)
        if phase0_plan:
            job.phase0_plan = phase0_plan
            job.save(update_fields=["phase0_plan", "updated_at"])
    else:
        phase0_plan = job.phase0_plan

    system_prompt = build_system_prompt(
        job.deliverable_type, country=country, plan=phase0_plan
    )

    # Relu UNE fois : le socle est identique pour tous les chapitres du run, et
    # le relire à chaque tour multiplierait les requêtes sans rien changer.
    socle_du_run = socle_verrouille(job) if moteur_structure else None

    chapters = list(
        job.chapters.exclude(status=ChapterStatus.DONE).order_by("chapter_number")
    )
    for rang, chapter in enumerate(chapters):
        controle_du_bloc_lance = False
        # Vérification annulation entre chaque chapitre (check DB allégé)
        job.refresh_from_db(fields=["status"])
        if job.status == JobStatus.CANCELLED:
            return job
        # ── Un dossier qui écrit le DIT, à chaque chapitre ──────────────────
        #
        # Le statut n'était posé qu'UNE fois, au lancement. Tout ce qui réécrit
        # la ligne ensuite — la relance du tableau de bord remet `pending` et
        # efface `started_at` — le fait sous les pieds de la tâche qui produit,
        # et plus rien ne le rétablit : le dossier écrit ses vingt-deux
        # chapitres en se déclarant « en attente ».
        #
        # Business plan `256e63d8`, 17/08/2026 : `pending`, `started_at` vide,
        # et dix-sept chapitres écrits pour 2,24 € pendant que la cliente lisait
        # « votre étude est dans la file de production, elle démarre dans
        # quelques instants ».
        #
        # Le coût de cette assurance est d'un UPDATE par chapitre, et seulement
        # quand la ligne a menti. Le bénéfice ne s'arrête pas à l'affichage :
        # `duree_sans_progression` et le gardien des dossiers bloqués ne
        # regardent QUE les dossiers `running`. Un dossier coincé dans cet état
        # était invisible aux deux — c'est le silence de la règle 1, et il a
        # déjà coûté soixante-seize minutes à une cliente le 09/08/2026.
        from .services import reaffirmer_en_cours  # noqa: PLC0415 — cycle d'import

        statut_annonce = job.status
        if reaffirmer_en_cours(job):
            _log.warning(
                "Job %s : la ligne disait « %s » alors que la génération "
                "travaille — statut rétabli.", job.id, statut_annonce,
            )

        try:
            if moteur_structure:
                # Sortie STRUCTURÉE (lot 2) : le chapitre cite les identifiants
                # du socle et demande ses graphiques. `enregistrer_chapitre`
                # écrit aussi le markdown, de sorte que l'ancienne chaîne de
                # rendu reste servie par le même chapitre.
                #
                # `_inline_qa_repair` reste ÉCARTÉ : il réécrit le MARKDOWN seul,
                # or c'est le `payload` que le rendu Word emploie. Sa réparation
                # n'atteindrait pas le document livré (règle 3) et ferait diverger
                # deux versions du même chapitre (règle 5). La vérification du
                # lot 4, elle, porte sur le `.docx` produit.
                #
                # `_after_chapter_hook` est RÉTABLI. Il avait été écarté avec lui,
                # alors qu'il ne partage pas son défaut : il DÉTECTE — le CHECK lit
                # le markdown, rendu fidèlement depuis le payload par
                # `enregistrer_chapitre` — et sa réparation passe par
                # `regenerate_chapter`, qui suit désormais le moteur actif.
                #
                # Sans cet appel, AUCUN CHECK ne s'exécutait en production
                # (EVKHA_SOCLE_ENABLED=true). Trois conséquences, pas une : le gate
                # cherchait des incidents `check_bloc_non_resolu` qui ne pouvaient
                # pas exister et concluait au succès (règle 1) ; le CHECK INITIAL,
                # que le manuel veut bloquant avant toute rédaction, ne se
                # déclenchait jamais — un brief défaillant produisait une étude
                # entière ; et `enrichir_fiche_apres_check` ne tournait plus, donc
                # la fiche projet cessait de s'enrichir entre les blocs.
                _produire_avec_reprises(
                    job, chapter, client=client, socle=socle_du_run
                )
                controle_du_bloc_lance = True
                _after_chapter_hook(job, chapter, client=client)
            else:
                _generate_chapter(
                    job, chapter, client=client, system_prompt=system_prompt
                )
                # QA rule-based immédiate : corrections automatiques sans appel IA.
                # Les violations critiques restantes sont traitées par le QA final (IA).
                _inline_qa_repair(chapter)
                # CHECK inter-bloc (manuel Evangeline §6) : uniquement pour
                # l'EM, apres chaque dernier chapitre d'un bloc. Silencieux pour
                # BP/EC/STR (blueprints non couverts par le manuel).
                _after_chapter_hook(job, chapter, client=client)
        except CheckInitialBlockedError as exc:
            # CHECK INITIAL bloquant : la fiche projet (chapitre 0) est valide
            # et DONE — on ne la marque PAS FAILED. L'incident HIGH est deja
            # ouvert par _executer_check_avec_retry. On stoppe juste le job.
            GenerationJob.objects.filter(pk=job.pk).update(
                status=JobStatus.FAILED,
                error_message=(
                    "CHECK INITIAL echoue : fiche projet a corriger avant "
                    f"toute redaction. {exc}"
                )[:2000],
            )
            raise
        except CostBudgetExceededError as exc:
            # LE PLAFOND ARRÊTE LA DÉPENSE, PAS UN DOCUMENT DÉJÀ ÉCRIT.
            #
            # Étude `5438a832` (02/11/2026) : 23 chapitres sur 23 écrits à
            # 7,82 €, puis la reprise d'un CHECK de bloc franchit les 8 €. Le
            # dossier passait `failed` : ni relecture finale, ni contrôle de
            # couverture, ni envoi — alors qu'il ne manquait rien. Quand tous
            # les chapitres sont rendables, on sort de la boucle et le dossier
            # suit la fin normale ; la relecture finale s'arrête d'elle-même
            # sur un budget vide (`controle_final`). L'incident HIGH du Cost
            # Engine reste ouvert : le dépassement se voit.
            #
            # « Rien à écrire » se juge sur la file de CE run, pas sur l'état
            # des chapitres : après `regenerer_socle`, des chapitres PENDING
            # gardent le payload d'un socle invalidé, et les dire « rendables »
            # enverrait ce document-là (relecture du 03/11/2026).
            if not chapters[rang + 1:] and _tous_les_chapitres_sont_rendables(job):
                if not controle_du_bloc_lance:
                    # Le plafond est tombé pendant l'écriture même du dernier
                    # chapitre : le CHECK de son bloc n'a pas eu lieu. Un
                    # contrôle sauté ne se tait pas (règle 1).
                    _signaler_le_controle_non_execute(job, chapter)
                _log.warning(
                    "Job %s : plafond atteint sur le dernier chapitre du run "
                    "(%s). Plus rien à écrire : le dossier suit la fin normale.",
                    job.id, exc,
                )
                break
            # IL RESTE PEU À ÉCRIRE : LA RELECTURE FINALE L'ÉCRIRA.
            #
            # Étude `f104f4d0` (12/12/2026) : le plafond tombe au chapitre 21
            # sur 22, et le dossier passait `failed` — 9,69 € dépensés, vingt-
            # deux chapitres écrits, aucun document. La relecture finale sait
            # rattraper un chapitre en échec, sur son enveloppe ; elle n'était
            # jamais atteinte. Quand cette enveloppe couvre ce qui reste, les
            # chapitres non écrits deviennent des trous NOMMÉS et le dossier
            # suit la fin normale. Au-delà, il s'arrête comme avant.
            non_ecrits = _chapitres_non_ecrits(chapter, chapters[rang + 1:])
            if _confier_la_fin_a_la_relecture(job, non_ecrits):
                if not controle_du_bloc_lance:
                    _signaler_le_controle_non_execute(job, chapter)
                _log.warning(
                    "Job %s : plafond atteint (%s), %s chapitre(s) non écrit(s) "
                    "%s — confiés à la relecture finale, sur son enveloppe.",
                    job.id, exc, len(non_ecrits),
                    [c.chapter_number for c in non_ecrits],
                )
                break
            # L'incident budget est deja ouvert par le Cost Engine ; le chapitre
            # courant a un contenu valide. On stoppe juste le job proprement.
            GenerationJob.objects.filter(pk=job.pk).update(
                status=JobStatus.FAILED,
                error_message=str(exc),
            )
            raise
        except Exception as exc:  # noqa: BLE001 - tout echec doit etre trace + incident
            # UN CHAPITRE QUI COINCE NE TUE PLUS L'ETUDE.
            #
            # Jusqu'ici cette ligne levait, et le dossier entier mourait. Le
            # 09/08/2026, l'etude concurrentielle `5892daa5` est morte deux fois
            # de suite — une fois sur une cellule de tableau manquante, une fois
            # sur un controle trop large — apres avoir ecrit ses premiers
            # chapitres et depense 2,07 EUR. La cliente n'a rien recu.
            #
            # Le calcul est sans appel : perdre vingt-deux chapitres corrects
            # parce que le vingt-troisieme resiste coute infiniment plus cher que
            # de livrer un document avec un trou nomme. Un chapitre manquant se
            # regenere seul (`regenerate_chapter`) ; une etude morte se
            # recommande.
            #
            # On NE SE TAIT PAS pour autant : le chapitre reste FAILED, son
            # motif est enregistre, l'incident HIGH est ouvert par `_fail`, et
            # le gate de livraison verra le trou. C'est la difference entre
            # « continuer » et « ignorer » (regle 1).
            _fail(job, chapter, exc, title=f"Echec generation chapitre {chapter.chapter_number}")
            _log.warning(
                "Job %s : chapitre %s abandonne (%s). L'etude CONTINUE.",
                job.id, chapter.chapter_number, exc,
            )
            continue

    # Ne pas écraser une annulation demandée pendant la dernière génération
    job.refresh_from_db(fields=["status"])
    if job.status == JobStatus.CANCELLED:
        return job

    # Un dossier dont AUCUN chapitre n'aboutit n'est pas un dossier avec un
    # trou : c'est un echec. Le distinguer evite de livrer une coquille vide en
    # la declarant terminee (regle 1).
    ecrits = job.chapters.filter(status=ChapterStatus.DONE).count()
    if not ecrits:
        GenerationJob.objects.filter(pk=job.pk).update(
            status=JobStatus.FAILED,
            error_message="Aucun chapitre n'a pu etre produit."[:2000],
        )
        msg = f"Generation failed: aucun chapitre produit (job {job.id})."
        raise GenerationRunError(msg)

    fermer_les_chapitres_inacheves(job)

    job.status = JobStatus.DONE
    job.completed_at = timezone.now()
    job.save(update_fields=["status", "completed_at", "updated_at"])
    return job


def _le_rendu_sait_encore_le_lire(job: GenerationJob, chapitre: ChapterGeneration) -> bool:
    """Le lecteur recevrait-il ce chapitre si le document etait assemble maintenant ?

    La question n'est pas « ce chapitre a-t-il du texte » mais « le chemin de
    rendu ACTIF en voit-il quelque chose » — moteur structure, `rendu_word`
    n'assemble que `payload` et ignore `content` ; ancien moteur, l'inverse.
    Juger sur l'autre representation, c'est juger sur une evidence que le
    lecteur ne recoit pas (regle 9).
    """
    if _moteur_structure(job):
        return bool(chapitre.payload)
    return bool((chapitre.content or "").strip())


#: Motif posé sur un chapitre que le plafond a empêché d'écrire.
MOTIF_NON_ECRIT_PLAFOND = (
    "Non écrit : plafond de dépense atteint pendant la rédaction. "
    "À rattraper par la relecture finale, sur son enveloppe."
)


def _chapitres_non_ecrits(
    courant: ChapterGeneration, suivants: list[ChapterGeneration]
) -> list[ChapterGeneration]:
    """Ce que CE run n'a pas écrit quand le plafond tombe.

    Le chapitre courant en fait partie s'il n'est pas terminé. On le juge sur
    son STATUT, pas sur « a-t-il un payload » : après `regenerer_socle`, un
    chapitre en attente garde le payload d'un socle invalidé, et le dire écrit
    enverrait ce texte-là (relecture du 03/11/2026).
    """
    courant.refresh_from_db(fields=["status"])
    en_tete = [] if courant.status == ChapterStatus.DONE else [courant]
    return en_tete + list(suivants)


def _confier_la_fin_a_la_relecture(
    job: GenerationJob, non_ecrits: list[ChapterGeneration]
) -> bool:
    """Passe les chapitres non écrits en ÉCHEC nommé si l'enveloppe les couvre.

    Rend False sans rien toucher quand il en reste trop : le dossier s'arrête
    alors comme avant. En ÉCHEC, et non en attente : c'est le seul état que le
    rattrapage reconnaît, et celui que le rendu n'assemble pas — un payload
    périmé ne part donc pas à leur place. Les CHECK de bloc qu'ils auraient
    fermés n'ont pas eu lieu : on le dit (règle 1).
    """
    from .cost import enveloppe_couvre_les_chapitres  # noqa: PLC0415

    if not enveloppe_couvre_les_chapitres(job, len(non_ecrits)):
        return False
    ChapterGeneration.objects.filter(pk__in=[c.pk for c in non_ecrits]).update(
        status=ChapterStatus.FAILED, error_message=MOTIF_NON_ECRIT_PLAFOND,
    )
    for chapitre in non_ecrits:
        _signaler_le_controle_non_execute(job, chapitre)
    return True


def _tous_les_chapitres_sont_rendables(job: GenerationJob) -> bool:
    """Plus rien à écrire : chaque chapitre est fini, en échec nommé, ou lisible.

    Un chapitre en échec reste un trou nommé, comme sans dépassement ; un
    chapitre resté intermédiaire mais lisible sera refermé par
    `fermer_les_chapitres_inacheves`. Seul un chapitre JAMAIS écrit rend le
    document incomplet.
    """
    for chapitre in job.chapters.all():
        if chapitre.status in (ChapterStatus.DONE, ChapterStatus.FAILED):
            continue
        if not _le_rendu_sait_encore_le_lire(job, chapitre):
            return False
    return True


def fermer_le_chapitre_inacheve(
    job: GenerationJob, chapitre: ChapterGeneration
) -> bool:
    """Referme UN chapitre resté dans un état intermédiaire. Rend True s'il part.

    Source unique de la règle (règle 5) : deux appelants la suivent — la fin de
    la génération, par `fermer_les_chapitres_inacheves`, et l'échec d'une
    réécriture dans la relecture finale. Les laisser décider séparément, c'est
    la façon dont un chapitre non refermé quitterait le document sans erreur.

    Le motif EXISTANT est conservé et préfixé, jamais remplacé : il porte la
    CAUSE, et l'écraser signalerait l'effet en effaçant la raison.
    """
    ancien = (chapitre.error_message or "").strip()
    if _le_rendu_sait_encore_le_lire(job, chapitre):
        chapitre.status = ChapterStatus.DONE
        chapitre.error_message = (
            "Réécriture inachevée : c'est la version précédente de ce "
            f"chapitre qui part. {ancien}".strip()[:2000]
        )
        rendable = True
    else:
        chapitre.status = ChapterStatus.FAILED
        chapitre.error_message = (
            f"Chapitre inachevé à la fin de la génération. {ancien}".strip()[:2000]
        )
        rendable = False
    chapitre.save(update_fields=["status", "error_message", "updated_at"])
    return rendable


def fermer_les_chapitres_inacheves(job: GenerationJob) -> list[int]:
    """Passe en ÉCHEC tout chapitre resté en attente ou en cours. Rend leurs numéros.

    ## Le défaut mesuré

    Business plan `2a8872d0` (12/08/2026) : le chapitre 6 est resté « en cours »
    sur un dossier « terminé » à 20 chapitres sur 22. Deux conséquences, et la
    seconde est la pire :

    - le tableau de bord affiche 20/22 indéfiniment, sans que rien n'explique
      ce qui manque ;
    - le rattrapage (`job_relaunch`, mode `trou_a_combler`) ne reconnaît que
      les chapitres en ÉCHEC. Le seul recours était donc de repayer le dossier
      entier — 3,27 € pour deux chapitres manquants.

    Un état intermédiaire qui survit à la fin du traitement n'est pas un état :
    c'est un échec qui ne dit pas son nom (règle 1).

    Le motif EXISTANT est conservé et préfixé, jamais remplacé : sur
    `2a8872d0`, le chapitre 6 portait le retour du contrôle qualité, la seule
    explication du trou. L'écraser aurait effacé la cause en signalant l'effet.

    ## Pourquoi ÉCHEC n'est pas toujours la bonne fermeture (28/10/2026)

    `payloads_du_job` n'assemble que les chapitres `DONE`. Marquer en échec un
    chapitre dont le payload est encore rendable le ferait donc **disparaître
    du prochain assemblage** : le trou serait creusé par la réparation qui
    prétend le signaler. C'est la règle 2 — un motif faux est pire qu'absent —
    appliquée à un statut.

    NE PAS CROIRE CE QUE J'AI D'ABORD ÉCRIT ICI. J'avais motivé ce passage par
    le chapitre 12 du business plan `578c7024`, relevé « en cours » sur un
    dossier `done`, et présenté comme bloqué. C'ÉTAIT FAUX : la relecture
    finale tourne dans sa propre tâche APRÈS le passage en `done`, donc un
    chapitre en réécriture y est normal. `578c7024` et `7f737b7b` se sont tous
    deux terminés 22/22, sans intervention.

    Ce qui justifie cette distinction n'est donc pas un défaut mesuré, mais la
    forme du risque : une réécriture qui échoue VRAIMENT laisse un chapitre
    non refermé, et le document suivant part sans lui, sans erreur.

    Donc la fermeture suit ce que le LECTEUR recevrait :

    - payload encore rendable → `DONE`, motif conservé : sa réécriture a
      échoué, et c'est sa version précédente qui part. Le défaut que la
      réécriture visait reste, mais le gate le reverra sur le document qui
      part, et l'incident porte la trace ;
    - rien à rendre → `FAILED` : un vrai trou, et `trou_a_combler` le
      rattrape.
    """
    inacheves = list(job.chapters.filter(
        status__in=[ChapterStatus.PENDING, ChapterStatus.RUNNING]
    ))
    rendables = [
        chapitre.chapter_number
        for chapitre in inacheves
        if fermer_le_chapitre_inacheve(job, chapitre)
    ]

    if rendables:
        _log.warning(
            "Job %s : %s chapitre(s) rendus dans leur version precedente apres "
            "une reecriture inachevee : %s. Le defaut vise par la reecriture "
            "n'est PAS corrige.",
            job.id, len(rendables), ", ".join(str(n) for n in rendables),
        )

    numeros = [c.chapter_number for c in inacheves if c.status == ChapterStatus.FAILED]
    if numeros:
        _log.warning(
            "Job %s termine avec %s chapitre(s) inacheve(s) : %s. Marques en "
            "echec pour rester rattrapables.",
            job.id, len(numeros), ", ".join(str(n) for n in numeros),
        )
    return numeros


def regenerate_chapter(
    job: GenerationJob,
    chapter: ChapterGeneration,
    *,
    corrective_note: str,
    client: ClaudeClient | None = None,
) -> None:
    """Régénère UN chapitre en corrigeant les défauts détectés.

    Deux appelants : la boucle d'auto-correction post-gate
    (generation/correction.py) et la réparation des CHECKs inter-blocs. On
    reprend le chapitre avec la liste exacte des problèmes en consigne
    prioritaire. Respecte le budget (le Cost Engine peut lever
    CostBudgetExceededError, propagée à l'appelant qui décide d'arrêter).

    ## Régénérer par le chemin que le document lit réellement

    Cette fonction passait inconditionnellement par `_generate_chapter`, qui
    n'écrit que `chapter.content`. Or, moteur structuré actif — c'est le cas
    en production —, le `.docx` est rendu depuis `payloads_du_job`,
    c'est-à-dire `chapter.payload`, que ce chemin ne touche jamais.

    La boucle d'auto-correction réécrivait donc le markdown, revalidait le
    markdown, se déclarait satisfaite, et livrait un document INCHANGÉ : le
    contrôle et sa réparation jugeaient sur une évidence que le lecteur ne
    reçoit pas (règles 3 et 9). On suit désormais le moteur actif, une seule
    fois et pour tous les appelants — plutôt que de corriger chaque appelant
    séparément (règle 4).
    """
    client = client or get_claude_client()

    # QUATRE appelants réécrivent un chapitre : la relecture finale, la boucle
    # d'auto-correction, et deux fois la réparation des CHECK inter-blocs.
    # Chacun laissait le chapitre dans l'état où l'échec l'avait mis — « en
    # cours » — et `payloads_du_job` n'assemble que les chapitres `DONE` : le
    # chapitre disparaît alors du document SANS erreur.
    #
    # La garantie vit ICI, une fois, pour les quatre (règle 5) — et non chez
    # l'appelant observé. Le 28/10/2026 j'ai d'abord réparé la relecture
    # finale, parce que c'est là que j'avais vu un chapitre « en cours » ; le
    # chapitre suivant à l'être relevait d'un autre appelant. Réparer ce qu'on
    # observe au lieu de la classe, c'est la règle 4.
    #
    # (Aucun de ces deux chapitres n'était réellement bloqué : ils étaient en
    # cours de réécriture dans la tâche qui suit le passage en `done`, et les
    # deux dossiers ont fini 22/22. Ce `finally` est un filet pour l'échec
    # vrai, pas la réparation d'un défaut mesuré.)
    try:
        if _moteur_structure(job):
            # Import tardif : `chapitres.services` remonte vers
            # `generation.cost`, le cycle se referme si on le charge au niveau
            # module.
            from .chapitres.services import regenerer_chapitre  # noqa: PLC0415

            regenerer_chapitre(
                job,
                chapter.chapter_number,
                client=client,
                note_corrective=corrective_note,
            )
            chapter.refresh_from_db()
            return

        variables = _variables_for(job)
        country = str(variables.get("PAYS", "")).strip()
        system_prompt = build_system_prompt(
            job.deliverable_type, country=country, plan=job.phase0_plan
        )
        _generate_chapter(
            job, chapter, client=client, system_prompt=system_prompt,
            corrective_note=corrective_note,
        )
        _inline_qa_repair(chapter)
    finally:
        # Une réécriture réussie a déjà posé `DONE` : on ne touche que ce qui
        # est resté intermédiaire. Et on relit la base, parce que la réécriture
        # écrit par un autre chemin que cet objet-ci.
        chapter.refresh_from_db()
        if chapter.status in (ChapterStatus.PENDING, ChapterStatus.RUNNING):
            fermer_le_chapitre_inacheve(job, chapter)


def _inline_qa_repair(chapter: ChapterGeneration) -> bool:
    """QA rule-based immediate apres generation d'un chapitre.

    Applique les corrections automatiques (code fences, balises orphelines,
    marqueurs pipeline...) directement apres la generation, sans appel IA.
    Retourne True si des violations critiques persistent apres correction
    (signal pour le QA final qui pourra tenter une reparation IA).
    """
    content = chapter.content
    if not content or not content.strip():
        return True

    violations = detect_violations(content, chapter.prompt_key, chapter.chapter_number)
    if not violations:
        return False

    repaired, _fixes = repair_rule_based(content, chapter.prompt_key, chapter.chapter_number)
    if repaired != content:
        chapter.content = repaired
        chapter.save(update_fields=["content", "updated_at"])
        # Re-détection sur le contenu réparé pour savoir si des critiques subsistent
        violations = detect_violations(repaired, chapter.prompt_key, chapter.chapter_number)

    return any(v.severity == "critical" for v in violations)


def _generate_chunked(
    job: GenerationJob,
    chapter: ChapterGeneration,
    sections: tuple[str, ...],
    *,
    client: ClaudeClient,
    system_prompt: str,
    chapter_model: str | None = None,
    corrective_note: str = "",
) -> tuple[str, int, int, str | None]:
    """Genere un chapitre section par section et fusionne le contenu.

    Retourne (content, total_input_tokens, total_output_tokens, model).
    Les tokens sont accumules sur l'ensemble des sections pour que le
    Cost Engine dispose du cout reel complet du chapitre. Le budget restant
    (regle d'or #1 durcie) est reparti sur les sections de CE chapitre.
    """
    from .validation import (  # noqa: PLC0415 — eviter un cycle d'import
        format_issues_for_retry,
        has_blocking_issues,
        validate_chapter_content,
    )

    parts: list[str] = []
    total_input = 0
    total_output = 0
    last_model: str | None = None
    max_tokens = max_tokens_for_job(
        job,
        default_max_tokens=_DEFAULT_MAX_TOKENS,
        call_count=len(sections),
        # Le retry cible ci-dessous peut doubler les appels de chaque section :
        # le planificateur doit le savoir AVANT (audit F4).
        validation_retries=_MAX_VALIDATION_RETRIES,
    )
    # Plafond issu de la CIBLE editoriale, appliqué APRES le calcul budgetaire :
    # il ne doit pas etre releve par le plancher `_MIN_MAX_TOKENS`, qui protege
    # d'une penurie de budget, pas d'une consigne de concision.
    max_tokens = _plafonner_sur_cible(job, chapter, max_tokens, sections=sections)

    for section_key in sections:
        # Contexte accumulé des sections déjà générées dans ce chapitre.
        # Aide Claude à ne pas répéter et à rester cohérent entre sections.
        previous_context = "\n\n".join(parts) if parts else ""
        prompt = build_section_prompt(
            chapter, section_key,
            previous_context=previous_context, corrective_note=corrective_note,
        )
        result = client.complete(
            system=system_prompt, prompt=prompt, max_tokens=max_tokens, model=chapter_model
        )
        total_input += result.input_tokens
        total_output += result.output_tokens

        # Retry CIBLE sur la section fautive (audit juillet 2026, point 8).
        # Auparavant les chapitres decoupes n'avaient aucun retry : or ce sont
        # les plus denses (EC 2/3, EM 1/2/10/14/19, BP 14/15) et donc les plus
        # exposes aux tableaux vides et aux troncatures. Regenerer LA section
        # en defaut coute une fraction d'un retry de chapitre entier et ne
        # detruit pas les sections deja correctes.
        attempts = 0
        section_content = _resolve_tokens(result.content, job)
        issues = validate_chapter_content(section_content)
        while has_blocking_issues(issues) and attempts < _MAX_VALIDATION_RETRIES:
            attempts += 1
            retry_prompt = f"{prompt}\n\n{format_issues_for_retry(issues)}"
            result = client.complete(
                system=system_prompt,
                prompt=retry_prompt,
                max_tokens=max_tokens,
                model=chapter_model,
            )
            total_input += result.input_tokens
            total_output += result.output_tokens
            section_content = _resolve_tokens(result.content, job)
            issues = validate_chapter_content(section_content)

        parts.append(section_content)
        last_model = result.model

    return "\n\n".join(parts), total_input, total_output, last_model


def _generate_chapter(
    job: GenerationJob,
    chapter: ChapterGeneration,
    *,
    client: ClaudeClient,
    system_prompt: str,
    corrective_note: str = "",
) -> None:
    from .validation import (
        ChapterValidationIssue,
        format_issues_for_retry,
        has_blocking_issues,
        validate_chapter_content,
    )

    chapter.status = ChapterStatus.RUNNING
    chapter.error_message = ""
    chapter.save(update_fields=["status", "error_message", "updated_at"])

    blueprint = get_blueprint(job.deliverable_type, chapter.chapter_number)
    sections = blueprint.sections if blueprint else ()
    # Modele specifique au chapitre (None = herite de EVKHA_CLAUDE_MODEL).
    # Depuis le 25/07/2026 tous les blueprints ont model=None : pipeline
    # homogene sur claude-sonnet-4-6.
    chapter_model = blueprint.model if blueprint else None
    # Outil d'execution de code : declare par le blueprint, aujourd'hui le seul
    # chapitre 2 EM (calcul TAM/SAM/SOM). Il n'est cable que sur la branche a
    # UN appel : un chapitre decoupe en sections re-ecrirait son prefixe de
    # cache a chaque section, et surtout un calcul emboite ne se decoupe pas —
    # c'est precisement pourquoi le chapitre 2 a perdu ses sections (tache #9).
    # `test_aucun_blueprint_ne_combine_sections_et_execution_de_code`
    # (test_code_execution_chapitre2.py) interdit la combinaison des deux, pour
    # que le drapeau ne puisse pas etre ignore en silence. Cette ligne citait un
    # `test_blueprints_code_execution` qui n'existe pas : une garantie nommee
    # mais introuvable ne se verifie pas, et ne protege donc personne.
    code_execution = bool(blueprint.code_execution) if blueprint else False

    issues: list[ChapterValidationIssue] = []
    attempts = 0
    if sections:
        content, total_input, total_output, model = _generate_chunked(
            job, chapter, sections, client=client, system_prompt=system_prompt,
            chapter_model=chapter_model, corrective_note=corrective_note,
        )
        # Chaque section a deja subi sa propre validation + retry cible dans
        # `_generate_chunked`. On revalide ici le contenu FUSIONNE : un defaut
        # peut naitre de la jonction entre deux sections (tableau ouvert dans
        # l'une, referme dans l'autre). Ce qui subsiste est trace puis repris
        # par la QA finale et le gate de livraison.
        issues = validate_chapter_content(content)
    else:
        prompt = build_chapter_prompt(chapter, corrective_note=corrective_note)
        max_tokens = max_tokens_for_job(
            job,
            default_max_tokens=_DEFAULT_MAX_TOKENS,
            validation_retries=_MAX_VALIDATION_RETRIES,
        )
        max_tokens = _plafonner_sur_cible(job, chapter, max_tokens, sections=())
        result = client.complete(
            system=system_prompt,
            prompt=prompt,
            max_tokens=max_tokens,
            model=chapter_model,
            code_execution=code_execution,
        )
        # Suivi des couts (§4 cadrage) : TOUS les appels comptent, y compris
        # les tentatives invalidees. total_* accumule chaque appel ; ne jamais
        # repartir du dernier result seul (sous-comptage constate a l'audit).
        total_input = result.input_tokens
        total_output = result.output_tokens
        # QC Evangeline #3 : validation post-gen + retry 1x si defauts bloquants.
        content = _resolve_tokens(result.content, job)
        issues = validate_chapter_content(content)
        while has_blocking_issues(issues) and attempts < _MAX_VALIDATION_RETRIES:
            attempts += 1
            corrective = format_issues_for_retry(issues)
            retry_prompt = f"{prompt}\n\n{corrective}"
            result = client.complete(
                system=system_prompt,
                prompt=retry_prompt,
                max_tokens=max_tokens,
                model=chapter_model,
                # Le retry garde l'outil : c'est le meme calcul a refaire, et
                # retirer l'outil re-ecrirait le prefixe de cache pour rien.
                code_execution=code_execution,
            )
            total_input += result.input_tokens
            total_output += result.output_tokens
            content = _resolve_tokens(result.content, job)
            issues = validate_chapter_content(content)
        model = result.model

    content = _strip_ai_tell_dashes(content)
    chapter.content = content
    chapter.operational_summary = _operational_summary(content)
    chapter.retry_count = attempts
    if issues:
        # On garde le contenu (mieux que rien) mais on trace les defauts pour QC.
        chapter.error_message = "; ".join(
            f"[{issue.severity}] {issue.code}: {issue.message}" for issue in issues
        )[:2000]
    chapter.status = ChapterStatus.DONE
    chapter.save(
        update_fields=[
            "content", "operational_summary", "retry_count",
            "error_message", "status", "updated_at",
        ]
    )

    # QC Evangeline #2 : verrouille les chiffres cles pour les chapitres suivants.
    try:
        extract_and_lock_numeric_facts(chapter)
    except CoherenceConflictError:
        # Un conflit numerique est un warning non bloquant : on l'ecrit dans
        # error_message sans FAILED (le contenu reste utilisable, mais on veut
        # etre au courant pour investiguer les prompts).
        ChapterGeneration.objects.filter(pk=chapter.pk).update(
            error_message=(chapter.error_message + " [numeric_conflict]")[:2000],
        )

    # §5 cadrage : verrouille TCAC + taille de marche au passage. Les conflits
    # sont traites comme incidents MEDIUM (non-fatals) par upsert_locked_fact.
    extract_and_lock_chiffres_cles(job, chapter.chapter_number, content)

    record_chapter_cost(
        chapter=chapter,
        input_tokens=total_input,
        output_tokens=total_output,
        model=model,
    )


# ── Hook CHECK inter-bloc (manuel Evangeline §6) ────────────────────────────
#
# Le manuel decrit une methode iterative : rediger 1-3 chapitres, lancer un
# CHECK (5 questions verbatim), et si un defaut est signale, corriger AVANT
# de continuer. On reproduit ce va-et-vient ici sans casser la boucle par
# chapitre existante : apres chaque _generate_chapter, on evalue si le
# chapitre courant termine un bloc EM, et dans ce cas on lance le CHECK
# correspondant. Si le CHECK echoue, le correcteur cible applique la note
# phrase par phrase (`_retoucher_le_bloc`) et le CHECK est rejoue ; seuls les
# chapitres que la note vise et que la retouche n'a pas su corriger sont
# reecrits, UNE fois. Un echec persistant ouvre un incident que le gate lit :
# le document est livre, et son verdict reste « bloque ».

# Un seul retry par bloc — deuxieme regeneration + re-CHECK. Au-dela, la
# probabilite de succes chute rapidement et le cout grimpe. Comme la
# validation, on prefere loguer et continuer.
_MAX_CHECK_RETRIES = 1

#: L'issue que le relecteur laisse implicite, et sans laquelle sa demande est
#: impossible à satisfaire.
#:
#: Business plan `2b6cc7d6` (12/08/2026) : le relecteur refuse la fiche parce
#: qu'elle avance 65 000 €, 1 400 € et 62 000 € absents du brief, et demande
#: « soit retirer les montants, soit ajouter le détail du calcul ». Le rédacteur
#: a tenté la seconde voie — la seule qui ne le fasse pas revenir les mains
#: vides — et il ne pouvait pas : on ne justifie pas un chiffre qu'on n'a pas.
#:
#: On lui dit donc explicitement que retirer est une réponse VALIDE, et même la
#: bonne. Une fiche qui nomme ce qui manque est utilisable ; une fiche qui
#: invente un calcul pour tenir debout ne l'est pas — elle contamine ensuite
#: chaque chapitre qui s'appuie dessus.
_ISSUE_DU_CHIFFRE_ABSENT = (
    "\n\nSI UN MONTANT NE PEUT PAS ÊTRE JUSTIFIÉ à partir du dossier client : "
    "RETIRE-le. N'invente jamais le calcul qui le rendrait acceptable. Écris à "
    "la place, en une ligne, quelle donnée manque et à qui la demander — "
    "« chiffre d'affaires prévisionnel non fourni par le client ». Une fiche "
    "qui nomme ce qui manque est exploitable ; une fiche qui habille un chiffre "
    "inventé contamine tous les chapitres qui s'appuieront dessus."
)


def _after_chapter_hook(
    job: GenerationJob,
    chapter: ChapterGeneration,
    *,
    client: ClaudeClient,
) -> None:
    """Declenche le CHECK inter-bloc apres un chapitre, si applicable.

    Cas geres :
      - Chapitre 0 (fiche projet), TOUS livrables -> CHECK INITIAL.
      - Dernier chapitre d'un bloc A-J EM -> CHECK correspondant.
      - Autre cas -> ne fait rien.
    """
    # Cas 1 : fiche projet (chapitre 0) -> CHECK INITIAL, sur la fiche seule.
    # Le manuel p.3 fait porter le controle sur la fiche REDIGEE : on la passe
    # donc au relecteur comme document a valider. Sans elle, il ne voyait que
    # le brief brut et reclamait des elements deja presents dans la fiche.
    #
    # TOUS les livrables, et plus seulement l'EM : les quatre plans ouvrent sur
    # une fiche projet (bp.00, str.00, ec.00), et les six questions du CHECK —
    # devise, lecteur final, perimetre, points non specifies — valent pour un
    # business plan autant que pour une etude. Le court-circuit `!= EM` datait
    # du temps ou seuls les CHECKs de blocs existaient ; il privait les trois
    # autres livrables du seul controle qui attrape une fiche muette AVANT que
    # vingt chapitres ne soient payes sur elle (lecon 07745d4a).
    if chapter.chapter_number == 0:
        bloc = BLOCS_PAR_IDENTIFIANT.get("INITIAL")
        if bloc is not None:
            _executer_check_avec_retry(
                job, bloc, chapitres=[chapter], client=client,
            )
        return

    # Les CHECKs de blocs A-J, eux, restent propres a l'etude de marche :
    # leurs numeros de chapitres sont ceux du plan EM (`checks_blocs`), et les
    # appliquer a un business plan comparerait des chapitres qui n'existent pas.
    if job.deliverable_type != DeliverableType.MARKET_STUDY:
        return

    # Cas 2 : dernier chapitre d'un bloc A-J -> CHECK.
    bloc = bloc_pour_chapitre(chapter.chapter_number)
    if bloc is None or not bloc.chapitres:
        return
    if chapter.chapter_number != max(bloc.chapitres):
        return  # bloc encore en cours, attendre le dernier chapitre

    # Vérifier que TOUS les chapitres du bloc sont DONE avant de lancer le
    # CHECK (situation normale, mais defensif : si un retry precedent a laisse
    # un chapitre FAILED, on n'evalue pas un bloc partiel).
    chapitres_bloc = list(
        job.chapters.filter(
            chapter_number__in=bloc.chapitres, status=ChapterStatus.DONE,
        ).order_by("chapter_number")
    )
    if len(chapitres_bloc) != len(bloc.chapitres):
        return

    _executer_check_avec_retry(
        job, bloc, chapitres=chapitres_bloc, client=client,
    )


def _executer_check_avec_retry(
    job: GenerationJob,
    bloc: BlocDefinition,
    *,
    chapitres: list[ChapterGeneration],
    client: ClaudeClient,
) -> None:
    """Lance le CHECK, regenere une fois si fix, log un incident si echec persistant.

    Cas particulier du CHECK INITIAL : il est BLOQUANT.
    Manuel EVKHA p.3 (« corriger la fiche ou demander la precision necessaire
    AVANT TOUTE REDACTION ») et p.2 (« On ne continue jamais par automatisme »).
    On leve donc CheckInitialBlockedError pour stopper la generation avant le
    chapitre 1, au lieu de loguer un incident non bloquant et de continuer.
    """
    result = check_bloc(job, bloc, chapitres, client=client)
    reponse_illisible: dict[str, Any] | None = None

    if result.est_ok:
        return

    if result.non_juge:
        # Aucun verdict exploitable, meme rejoue : personne n'a constate de
        # defaut, donc rien ne se reecrit. Le bloc reste bloque, marque comme
        # jamais juge ; la relecture finale le fait juger avant de corriger.
        _signaler_le_bloc_non_juge(job, bloc, result)
        return

    # Echec 1er passage : regenere chaque chapitre du bloc avec la note.
    #
    # Le CHECK INITIAL suit la MEME regle, et c'est un correctif du 05/08/2026.
    # Le code d'avant bloquait sans avoir rien tente, au motif que « c'est la
    # fiche projet — donc le brief du client — qui est en cause ». Ce motif est
    # faux dans le cas general, et la premiere generation reelle de l'espace
    # client l'a montre (job 07745d4a, 0,01 EUR, aucun document) : la note du
    # relecteur disait « Rediger integralement la fiche projet », et reclamait
    # la devise, le lecteur final et une section signalant les points non
    # specifies. Trois elements que le prompt de la fiche ne demandait pas —
    # donc qu'AUCUNE correction du brief par l'administrateur n'aurait produits.
    # Le gate etait une impasse : il exigeait d'un humain une action qui n'avait
    # aucun effet sur la cause.
    #
    # Le manuel p.3 ouvre deux voies — « corriger la fiche OU demander la
    # precision necessaire » — et le code n'avait retenu que la seconde. On
    # tente donc la premiere, UNE fois, avec la note du relecteur en consigne,
    # avant de rendre la main. « On ne continue jamais par automatisme » (p.2)
    # interdit de poursuivre SANS corriger, pas de corriger.
    #
    # C'est la classe de defaut deja corrigee pour les chapitres le 02/08/2026
    # — trois etudes mortes faute de reprise — appliquee a la fiche, qui n'en
    # avait jamais eu (regle 4).
    if bloc.identifiant == "INITIAL":
        fiche = chapitres[0] if chapitres else None
        if fiche is not None:
            for _ in range(_MAX_CHECK_RETRIES):
                regenerate_chapter(
                    job, fiche,
                    corrective_note=result.note_corrective + _ISSUE_DU_CHIFFRE_ABSENT,
                    client=client,
                )
                fiche.refresh_from_db()
                # Le rejeu juge la fiche CORRIGÉE sur ce qu'on lui a demandé de
                # corriger (`note_precedente`) : rejugée à neuf, elle recevait
                # une autre note, et aucune reprise ne pouvait converger.
                rejeu = check_bloc(
                    job, bloc, [fiche], client=client,
                    note_precedente=result.note_corrective,
                )
                if rejeu.est_ok:
                    return
                if rejeu.non_juge:
                    # Le rejeu ne dit rien : le defaut nomme avant lui reste le
                    # seul constat ecrit. On sort avec CETTE note, pas avec la
                    # phrase « non juge » qui l'effacerait.
                    reponse_illisible = _diagnostic_de_la_reponse(rejeu)
                    break
                result = rejeu
        # LA FICHE REFUSEE NE TUE PLUS L'ETUDE.
        #
        # Decision cliente du 12/08/2026 : « quand il s'agit d'une incoherence,
        # au lieu de mettre en echec, il faut plutot corriger et mettre de la
        # logique dedans ».
        #
        # Mesure qui la motive — business plan `2b6cc7d6` : le relecteur refuse
        # la fiche parce qu'elle avance 65 000 €, 1 400 € et 62 000 € que le
        # brief ne contient pas. Il a raison. Mais la correction qu'il reclame
        # est IMPOSSIBLE : on ne justifie pas un chiffre absent du brief. La
        # generation s'arretait donc a 10 centimes, et la cliente n'avait RIEN
        # — ni document, ni diagnostic exploitable.
        #
        # C'est la classe de defaut deja corrigee deux fois sur ce depot : « un
        # chapitre qui coince ne tue plus l'etude » (02/08), puis la fiche qui
        # gagne une reprise (05/08). Le refus FINAL, lui, restait fatal.
        #
        # Tension assumee avec le manuel p.2 — « on ne continue jamais par
        # automatisme ». On ne continue pas par automatisme : on continue apres
        # avoir tente la correction, en laissant une trace HIGH, et le document
        # reste juge par le gate a la fin. Un dossier livre avec un defaut nomme
        # vaut mieux qu'un dossier inexistant : le premier se corrige, le second
        # ne s'analyse meme pas.
        _log_incident_check(
            job, bloc, result.note_corrective,
            titre=(
                "CHECK INITIAL non resolu (fiche projet) — redaction poursuivie, "
                "gate a la fin"
            ),
            severity=IncidentSeverity.HIGH,
            diagnostic=reponse_illisible,
        )
        _log.warning(
            "Job %s : CHECK INITIAL non resolu apres %s reprise(s). La redaction "
            "continue ; le gate tranchera sur le document. Note : %s",
            job.id, _MAX_CHECK_RETRIES, result.note_corrective[:300],
        )
        return

    # UNE REPRISE DE BLOC SE PAIE SUR LE SURPLUS, COMME UNE REPRISE DE CHAPITRE.
    #
    # Étude `f104f4d0` (12/12/2026) : les blocs H et I sont réécrits — six
    # chapitres — sans que rien ne demande s'il resterait de quoi écrire la
    # suite, et le plafond coupe le dossier à un chapitre de la fin. La règle
    # existait pour la reprise d'un chapitre (`reprise_financable`, 29/09/2026)
    # et pas pour celle d'un bloc, qui en réécrit jusqu'à trois. Sans surplus,
    # la note reste un incident ouvert : la relecture finale la lit, et la
    # corrige sur son enveloppe.
    # LA RETOUCHE D'ABORD, LA RÉÉCRITURE ENSUITE.
    #
    # Mesure du 18/12/2026 sur les douze derniers dossiers de production : dix
    # sont bloqués par une note que personne n'a appliquée. « Supprimer la
    # répétition de 3,5 % », « 1 ans → 1 an », « 8,2 % n'est pas supérieur à
    # 9,5 % » : une phrase à chaque fois. La reprise réécrivait pourtant TOUS
    # les chapitres du bloc avec la note entière, et le relecteur répondait au
    # tour suivant « le défaut n'a pas été corrigé, seulement reformulé ». Le
    # correcteur ciblé existait (`retouche`), branché sur la seule relecture
    # finale — celle qui arrive quand le budget est dépensé.
    retouche = _retoucher_le_bloc(job, bloc, result, chapitres, client=client)
    result = retouche.result
    reponse_illisible = retouche.reponse_illisible
    trace_de_retouche = retouche.trace
    if result.est_ok:
        return
    numeros_du_bloc = [c.chapter_number for c in chapitres]
    cibles = [c for c in chapitres if c.chapter_number in retouche.a_reecrire]

    from .cost import reprise_financable  # noqa: PLC0415

    if cibles and not reprise_financable(job, reprises=len(cibles)):
        _log_incident_check(
            job, bloc, result.note_corrective,
            titre=(
                f"CHECK {bloc.check_numero} (bloc {bloc.identifiant}) non repris "
                "- budget reserve aux chapitres restants"
            ),
            retouche=trace_de_retouche,
        )
        _log.warning(
            "Job %s : CHECK %s (bloc %s) refusé, reprise non financée — le "
            "budget restant est réservé aux chapitres à écrire.",
            job.id, bloc.check_numero, bloc.identifiant,
        )
        return

    retries = 0
    while cibles and retries < _MAX_CHECK_RETRIES and not result.est_ok:
        retries += 1
        for chap in cibles:
            try:
                regenerate_chapter(
                    job, chap, corrective_note=result.note_corrective, client=client,
                )
            except CostBudgetExceededError:
                # Le dossier peut désormais FINIR après ce plafond (voir la
                # boucle de `run_generation_job`) : le défaut que ce CHECK a
                # constaté doit rester visible au gate et à la relecture
                # finale, qui ne lisent que ces incidents.
                _log_incident_check(
                    job, bloc, result.note_corrective,
                    titre=(
                        f"CHECK {bloc.check_numero} (bloc {bloc.identifiant}) "
                        "interrompu par le plafond de depense"
                    ),
                )
                raise
            except ERREURS_SANS_REPRISE:
                raise
            except Exception as erreur:  # noqa: BLE001 — voir ci-dessous
                # Une REPARATION qui echoue ne doit pas tuer l'etude. Ce module
                # le dit deja de lui-meme, quelques lignes plus haut : « un
                # echec persistant apres retry ouvre un incident MEDIUM (non
                # bloquant) : le contenu reste livre au client ». L'exception
                # n'etait simplement pas retenue, et remontait jusqu'au filet
                # generique de `run_generation_job`, qui arrete tout.
                #
                # Mesure du 05/08/2026, run `4c8cfa53` : trois chapitres ecrits,
                # le CHECK du bloc B demande une correction du chapitre 3, la
                # correction depasse le volume de reference de 22 % pour une
                # tolerance de 15 %, et l'etude entiere meurt — 0,43 EUR, aucun
                # document. Le chapitre 3 avait pourtant une version acceptee.
                #
                # Le chapitre garde donc sa version d'avant (voir
                # `regenerer_chapitre`), l'incident dit ce qui n'a pas pu etre
                # corrige, et la generation continue.
                _log.warning(
                    "Job %s chapitre %s : reparation du CHECK %s impossible (%s). "
                    "Version precedente conservee.",
                    job.id, chap.chapter_number, bloc.check_numero, erreur,
                )
        # Relire depuis la DB : `regenerate_chapter` a ecrit dans chapter.content.
        chapitres = list(
            job.chapters.filter(
                chapter_number__in=numeros_du_bloc,
                status=ChapterStatus.DONE,
            ).order_by("chapter_number")
        )
        if not chapitres:
            # Plus rien a relire : le CHECK n'aurait aucune evidence a juger, et
            # un controle qui n'a rien a comparer est un echec, pas un succes
            # (regle 1). On sort par l'incident, sans rejouer a vide.
            break
        rejeu = check_bloc(
            job, bloc, chapitres, client=client, note_precedente=result.note_corrective,
        )
        if rejeu.non_juge:
            # Meme regle que `rejouer_les_checks_ouverts` : un rejeu qui ne dit
            # rien ne remplace pas le seul defaut que quelqu'un ait nomme.
            reponse_illisible = _diagnostic_de_la_reponse(rejeu)
            break
        result = rejeu

    if not result.est_ok:
        _log_incident_check(
            job, bloc, result.note_corrective,
            titre=(
                f"CHECK {bloc.check_numero} (bloc {bloc.identifiant}) "
                + ("echoue apres retry" if retries else "non resolu par la retouche")
            ),
            diagnostic=reponse_illisible,
            retouche=trace_de_retouche,
        )


#: Tours de retouche avant de passer la main à la réécriture. Le second sert
#: la note que le relecteur rend après le premier : un défaut levé en découvre
#: parfois un autre, et il tient lui aussi en une phrase.
_MAX_RETOUCHES_DE_BLOC = 2


@dataclass(frozen=True)
class _RetoucheDeBloc:
    """Où en est le bloc après le correcteur ciblé.

    `a_reecrire` : les chapitres que la note COURANTE vise et pour lesquels le
    correcteur dit qu'une phrase ne suffit pas. Un chapitre « hors sujet » n'y
    est jamais (étude `f104f4d0`). Vide quand le relecteur a refusé une
    retouche au dernier tour : sa nouvelle note n'a été lue par aucun
    correcteur, et réécrire sur l'avis rendu pour l'ancienne viserait au
    hasard. Elle reste ouverte, et la relecture finale la reprend.
    """

    result: CheckResult
    a_reecrire: tuple[int, ...]
    reponse_illisible: dict[str, Any] | None = None
    #: Ce que le correcteur a fait, tour par tour, et pourquoi il s'est arrêté.
    #: Étude `a9a5b565` (18/12/2026) : une note restait ouverte « non résolue
    #: par la retouche » sans que rien ne dise si le correcteur avait été
    #: appelé deux fois, refusé par le budget, ou contredit par le relecteur.
    trace: dict[str, Any] = field(default_factory=dict)


def _retoucher_le_bloc(
    job: GenerationJob,
    bloc: BlocDefinition,
    result: CheckResult,
    chapitres: list[ChapterGeneration],
    *,
    client: ClaudeClient,
) -> _RetoucheDeBloc:
    """Applique la note du relecteur phrase par phrase, puis fait rejuger.

    Rien n'est déclaré corrigé ici : c'est le rejeu du CHECK, sur le texte
    retouché, qui rend le verdict (règle 3). Une retouche se paie, comme une
    reprise, sur ce qui reste une fois réservés les chapitres à écrire.
    """
    from .cost import retouche_financable  # noqa: PLC0415
    from .retouche import Retouche, juger_et_retoucher  # noqa: PLC0415

    client = client or get_claude_client()
    numeros = [c.chapter_number for c in chapitres]
    tours: list[dict[str, Any]] = []

    def _rendre(
        verdict: CheckResult, a_reecrire: tuple[int, ...], arret: str,
        illisible: dict[str, Any] | None = None,
    ) -> _RetoucheDeBloc:
        return _RetoucheDeBloc(
            verdict, a_reecrire, illisible, {"tours": tours, "arret": arret},
        )

    for tour in range(_MAX_RETOUCHES_DE_BLOC):
        if not retouche_financable(job, retouches=len(chapitres)):
            # Sans retouche possible au PREMIER tour, la question « réécrire ? »
            # se pose pour tout le bloc, comme avant ce correcteur. Au second,
            # la note vient de changer et aucun correcteur ne l'a lue : elle
            # reste ouverte pour la relecture finale.
            return _rendre(result, () if tour else tuple(numeros), "budget")
        retouches: list[int] = []
        vises: list[int] = []
        hors_sujet: list[int] = []
        for chap in chapitres:
            try:
                faite = juger_et_retoucher(
                    job, chap, [result.note_corrective], client=client,
                )
            except ERREURS_SANS_REPRISE:
                raise
            except Exception:  # noqa: BLE001 — la réécriture prend le relais
                _log.exception(
                    "Job %s chapitre %s : retouche du CHECK %s impossible.",
                    job.id, chap.chapter_number, bloc.check_numero,
                )
                faite = Retouche()
            if faite.appliques:
                retouches.append(chap.chapter_number)
            elif faite.hors_sujet:
                hors_sujet.append(chap.chapter_number)
            else:
                vises.append(chap.chapter_number)
        tours.append({"retouches": retouches, "a_refaire": vises, "hors_sujet": hors_sujet})
        if not retouches:
            # Le correcteur a lu la note COURANTE et dit, chapitre par
            # chapitre, lesquels elle vise sans qu'une phrase y suffise.
            return _rendre(result, tuple(vises), "aucune retouche appliquee")
        chapitres = list(
            job.chapters.filter(
                chapter_number__in=numeros, status=ChapterStatus.DONE,
            ).order_by("chapter_number")
        )
        if not chapitres:
            return _rendre(result, (), "plus aucun chapitre a relire")
        try:
            rejeu = check_bloc(
                job, bloc, chapitres, client=client,
                note_precedente=result.note_corrective,
            )
        except ERREURS_SANS_REPRISE:
            raise
        except Exception:  # noqa: BLE001 — un texte retouché et pas rejugé reste signalé
            # Sans ce filet l'exception tuait le dernier chapitre du bloc,
            # valide, et aucun incident ne disait qu'un défaut restait ouvert.
            _log.exception(
                "Job %s : rejeu du CHECK %s impossible après retouche.",
                job.id, bloc.check_numero,
            )
            return _rendre(result, (), "rejeu en panne")
        if rejeu.non_juge:
            # Un rejeu muet ne remplace pas le seul défaut que quelqu'un ait
            # nommé, et ne justifie aucune réécriture.
            return _rendre(result, (), "rejeu illisible", _diagnostic_de_la_reponse(rejeu))
        result = rejeu
        if result.est_ok:
            return _rendre(result, (), "leve")
    # Refusée au dernier tour : la nouvelle note n'a été lue par aucun
    # correcteur, et réécrire sur l'avis rendu pour l'ancienne viserait au
    # hasard. Elle reste ouverte pour la relecture finale.
    return _rendre(result, (), "refusee au dernier tour")


def _diagnostic_de_la_reponse(result: CheckResult) -> dict[str, Any]:
    """De quoi comprendre pourquoi une reponse du relecteur ne se lisait pas."""
    brut = result.raw_response or ""
    return {
        "tokens_de_sortie": result.output_tokens,
        "longueur": len(brut),
        "debut": brut[:400],
        "fin": brut[-400:] if len(brut) > 400 else "",
    }


def _signaler_le_bloc_non_juge(
    job: GenerationJob, bloc: BlocDefinition, result: CheckResult
) -> None:
    """Le relecteur n'a rendu aucun verdict exploitable : on le dit, sans consigne.

    L'incident garde de quoi comprendre POURQUOI la reponse ne se lisait pas —
    sa longueur, son debut et sa fin. Sur `f104f4d0` (14/12/2026) il ne restait
    que la phrase fabriquee a sa place, et plus aucun moyen de dire si la
    reponse etait coupee, vide ou hors format.
    """
    _log_incident_check(
        job, bloc, result.note_corrective,
        titre=(
            f"CHECK {bloc.check_numero} (bloc {bloc.identifiant}) non juge "
            "- reponse du relecteur inexploitable"
        ),
        severity=(
            IncidentSeverity.HIGH if bloc.identifiant == "INITIAL"
            else IncidentSeverity.MEDIUM
        ),
        jamais_juge=True,
        diagnostic=_diagnostic_de_la_reponse(result),
    )
    _log.warning(
        "Job %s : CHECK %s (bloc %s) sans verdict exploitable (%s tokens de "
        "sortie) — bloc non juge, aucun chapitre reecrit.",
        job.id, bloc.check_numero, bloc.identifiant, result.output_tokens,
    )


def _signaler_le_controle_non_execute(
    job: GenerationJob, chapter: ChapterGeneration
) -> None:
    """Le CHECK du bloc qu'aurait fermé `chapter` n'a pas eu lieu : on le dit."""
    if job.deliverable_type != DeliverableType.MARKET_STUDY:
        return
    bloc = bloc_pour_chapitre(chapter.chapter_number)
    if bloc is None or not bloc.chapitres or chapter.chapter_number != max(bloc.chapitres):
        return
    premier, dernier = min(bloc.chapitres), max(bloc.chapitres)
    _log_incident_check(
        job, bloc,
        (
            f"Le CHECK de ce bloc n'a pas pu etre execute : plafond de depense "
            f"atteint pendant l'ecriture du chapitre {chapter.chapter_number}. "
            f"Relire la coherence des chapitres {premier} a {dernier} "
            f"({bloc.intitule})."
        ),
        titre=(
            f"CHECK {bloc.check_numero} (bloc {bloc.identifiant}) non execute "
            "- plafond de depense"
        ),
        jamais_juge=True,
    )


def _log_incident_check(
    job: GenerationJob,
    bloc: BlocDefinition,
    note: str,
    *,
    titre: str,
    severity: str = IncidentSeverity.MEDIUM,
    jamais_juge: bool = False,
    diagnostic: dict[str, Any] | None = None,
    retouche: dict[str, Any] | None = None,
) -> None:
    """Ouvre un incident (MEDIUM par defaut).

    `jamais_juge` : aucun relecteur n'a lu ce bloc, la note dit seulement
    pourquoi. La relecture finale le fait juger avant de corriger quoi que ce
    soit (`controle_final._juger_les_blocs_jamais_juges`).

    Pour les CHECKs inter-bloc A-J : MEDIUM, le contenu reste livre (le gate
    final decide). Pour le CHECK INITIAL bloquant : HIGH (voir appelant).
    """
    OperationalIncident.objects.create(
        title=titre[:200],
        severity=severity,
        job=job,
        order=job.order,
        details={
            # Marqueur lu par le gate de livraison : tant que cet incident est
            # OPEN, le document ne part pas (manuel p.17 « Livraison autorisee »).
            "type": INCIDENT_TYPE_CHECK_BLOC,
            "bloc": bloc.identifiant,
            "check": bloc.check_numero,
            "intitule": bloc.intitule,
            "chapitres": list(bloc.chapitres),
            # Entière : c'est la consigne que la relecture finale transmet au
            # rédacteur. Coupée à 2 000 caractères, elle perdait les derniers
            # chapitres du bloc (`bc694571`, notes jusqu'à 3 070 caractères).
            "note_corrective": note,
            **({"jamais_juge": True} if jamais_juge else {}),
            **({"reponse_inexploitable": diagnostic} if diagnostic else {}),
            **({"retouche": retouche} if retouche else {}),
        },
    )


def _fail(
    job: GenerationJob,
    chapter: ChapterGeneration,
    exc: Exception,
    *,
    title: str,
) -> None:
    ChapterGeneration.objects.filter(pk=chapter.pk).update(
        status=ChapterStatus.FAILED,
        error_message=str(exc),
    )
    # LE JOB N'EST PAS MARQUE FAILED ICI.
    #
    # Il l'etait, et c'etait le reliquat du temps ou un chapitre rate tuait
    # l'etude. L'appelant `continue` desormais : le dossier travaille encore, et
    # seule la fin de boucle sait s'il a produit quelque chose. Ecrire FAILED au
    # milieu, c'est affirmer une chose fausse sur un dossier vivant — le contraire
    # de la regle 1, qui refuse les etats qui ne correspondent a rien.
    #
    # Mesure du 10/08/2026 sur `d326557e`, et les trois consequences se sont
    # enchainees : le tableau de bord annonçait « echec » pendant que les
    # chapitres s'ecrivaient ; le suivi l'a cru et s'est arrete ; et surtout
    # `job_cancel` a REFUSE d'agir — « ce job ne peut pas etre annule (statut :
    # failed) » — sur une generation qui tournait vraiment. Un statut faux ne
    # trompe pas seulement le lecteur : il desarme les commandes.
    #
    # Le motif n'est pas perdu pour autant : il vit sur le chapitre, dans
    # l'incident HIGH ci-dessous, et le gate de livraison verra le trou.
    OperationalIncident.objects.create(
        title=title,
        severity=IncidentSeverity.HIGH,
        job=job,
        order=job.order,
        details={"chapter_number": chapter.chapter_number, "error": str(exc)},
    )

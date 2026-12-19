"""La relecture FINALE : le document assemblé est relu, corrigé, puis refait.

## Ce qui manquait

Tout ce que ce dépôt contrôlait avant l'envoi jugeait la MATIÈRE du document —
les chapitres validés, le markdown rendu — jamais le fichier que le client
ouvre. La seule passe qui lisait le `.docx` (`generation/verification`) tournait
à l'intérieur de l'assemblage, ne servait qu'à retenir l'envoi, et ne
déclenchait aucune correction : ses réserves partaient telles quelles chez le
client, à charge pour lui de les voir.

Demande du 12/09/2026 : « une fois que le document est terminé, l'agent prend
le document, il valide, et s'il y a des zéros ou des incohérences dedans, il
corrige ; le document ressort ensuite en PDF, vraiment propre ».

## Comment cette boucle s'y prend

    assembler → LIRE LE FICHIER → corriger les chapitres fautifs → réassembler
                                                                 → relire

Elle s'arrête quand la lecture ne trouve plus rien à réparer, quand le budget
du dossier ne permet plus une réécriture, ou au plafond de passes. **Le fichier
livré est toujours celui de la DERNIÈRE lecture** : la boucle relit avant de
décider, jamais après avoir corrigé — sinon elle livrerait un document que rien
n'a vu (règle 3, et c'est le défaut qu'elle répare).

## Ce qu'elle ne prétend pas faire

Elle ne réécrit pas le document : elle fait réécrire les CHAPITRES dont une
anomalie porte le numéro, et laisse l'assemblage refaire le reste. Une anomalie
sans chapitre — un défaut de rendu, un manque de figures — n'est pas de son
ressort : elle la nomme dans son rapport et ne fait semblant de rien.

Elle ne juge pas non plus sur ce qu'elle a produit : la correction est demandée
au modèle, la vérification suivante relit le FICHIER (règle 9 — un contrôle et
sa réparation ne jugent pas sur la même évidence).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .models import GenerationJob
    from .verification.rapport import Anomalie

_log = logging.getLogger(__name__)

#: Les contrôles qu'une RÉÉCRITURE DE CHAPITRE peut fermer. Les autres —
#: intégrité du fichier, figures manquantes — viennent de l'assemblage ou du
#: socle : les envoyer à la correction ferait repayer un chapitre sans rien
#: changer, et ferait croire que le défaut est traité.
REPARABLES_PAR_CHAPITRE = frozenset({
    # `chiffres_hors_socle` n'y est PLUS (14/09/2026). Mesuré sur le corpus de
    # production : 883 signalements sur 37 dossiers, dont l'écrasante majorité
    # des calculs posés, des chiffres sourcés, des estimations déclarées ou des
    # valeurs de tableau que le socle n'a pas à porter. Même corrigé, le
    # contrôle reste trop peu précis en BP et en EC pour que son seul avis
    # fasse réécrire — et payer — un chapitre. Il continue de SIGNALER ; la
    # réécriture est réservée aux défauts qu'on sait juger.
    "calcul_faux",
    "meta_discours",
    "reserve_de_travail",
    "valeur_nulle",
    "couverture_socle",
    "hierarchie_marches",
    # La densité en fait partie depuis que le constat nomme SES chapitres : la
    # cliente a refusé une livraison entière pour cette raison seule, un mur de
    # texte là où elle attendait des tableaux reliés par de la prose courte.
    "densite",
    # Le même chiffre sur une autre population (« 26 % des TPE-PME » devenu
    # « des TPE ») : l'erreur que la cliente décrit, triée sur le corpus le
    # 31/10/2026 — 2 signalés sur 24 documents, 2 vrais.
    "glissement_de_population",
})

#: Trois lectures : deux qui corrigent, la dernière qui VÉRIFIE.
#:
#: Il y en avait deux, et la seconde ne faisait que constater : une seule passe
#: corrigeait, au plus `MAX_CHAPITRES_PAR_PASSE` chapitres pris dans l'ordre
#: des numéros. Mesuré sur l'étude IA `03ba4f93` (30/10/2026) : chapitres 1 à 8
#: réécrits, les chapitres 9 à 22 jamais — l'entonnoir faux du chapitre 9, le
#: revenu des années 1 à 3 du chapitre 22 sont partis tels quels.
#:
#: Ce qui revient à l'IDENTIQUE ne repart pas pour autant au deuxième essai
#: (voir `relire_et_corriger`) : l'expérience de la boucle de correction est
#: nette, un même motif ne part pas au troisième essai, il coûte seulement une
#: génération de plus.
MAX_PASSES = 3

#: Chapitres réécrits par passe. Le même plafond que la boucle de correction :
#: au-delà, ce n'est plus une correction, c'est une régénération déguisée.
MAX_CHAPITRES_PAR_PASSE = 8

#: En dessous, on ne lance plus une réécriture : elle serait interrompue en
#: cours par le plafond, et le chapitre resterait à moitié refait.
MARGE_DE_BUDGET = Decimal("0.30")

#: Ce qu'il faut garder pour retoucher une phrase : un appel court, sans
#: commune mesure avec une réécriture. Rejeu `770e44df` (12/12/2026) : la
#: relecture s'est arrêtée à 0,66 € du plafond, sous le seuil d'une réécriture,
#: devant trois phrases à corriger.
from .cost import MARGE_DE_RETOUCHE  # noqa: E402 — une seule source (règle 5)

#: Ce qu'une réécriture laisse toujours au REJEU des blocs qu'elle a touchés.
#: Le rejeu (un relecteur Sonnet par bloc, quelques centimes) est ce qui ferme
#: un blocage : sans réserve, les réécritures Opus consommaient tout le solde
#: et la passe se terminait sans rejuger — le défaut que ce rejeu répare,
#: reproduit sur la dernière passe (relecture du 30/10/2026).
RESERVE_DU_REJEU = Decimal("0.50")

#: Ce que le contrôle de cohérence entre chapitres peut prendre à l'enveloppe.
#: Il passe AVANT les motifs du gate, qui bloquent la livraison : sans borne,
#: quelques retouches suffisaient à faire dire « budget épuisé » à la boucle
#: sur une étude de concurrence (enveloppe la plus mince).
PART_DE_LA_COHERENCE = Decimal("0.25")

#: En dessous, plus aucun relecteur n'est appelé, même pour rejuger.
SOLDE_MINIMUM_DU_REJEU = Decimal("0.05")


@dataclass
class RapportRelecture:
    """Ce que la relecture a lu, fait réécrire, et ce qu'elle laisse."""

    passes: int = 0
    anomalies_au_depart: int = 0
    anomalies_restantes: int = 0
    chapitres_reecrits: list[int] = field(default_factory=list)
    #: Chapitres ABSENTS du livrable qu'on a refaits avant de relire. Comptés à
    #: part des réécritures : un chapitre rattrapé et un chapitre corrigé ne
    #: disent pas la même chose de la génération qui précède.
    chapitres_rattrapes: list[int] = field(default_factory=list)
    #: Ceux qui ont résisté. Le document partira amputé, et le dire est le
    #: minimum (règle 1) : un rattrapage silencieusement raté ressemblerait à
    #: un dossier qui n'en a jamais eu besoin.
    chapitres_perdus: list[int] = field(default_factory=list)
    #: Corrigés par remplacement de passages, sans réécriture (`retouche`).
    chapitres_retouches: list[int] = field(default_factory=list)
    #: Corrections ANNULÉES : le chapitre corrigé portait plus de défauts que
    #: celui d'avant, on a remis celui d'avant.
    corrections_refusees: list[int] = field(default_factory=list)
    #: Ce qui reste, dit en clair : un humain doit pouvoir le retrouver dans le
    #: document (règle 2).
    restantes: list[str] = field(default_factory=list)
    #: Ce que le contrôle de cohérence entre chapitres a lu, corrigé et laissé
    #: (`coherence_chapitres.RapportCoherence.as_details`). Vide tant qu'il n'a
    #: pas tourné — et `juge: False` quand il a tourné sans pouvoir juger.
    coherence: dict[str, Any] = field(default_factory=dict)
    motif_d_arret: str = ""

    @property
    def a_corrige(self) -> bool:
        return bool(
            self.chapitres_reecrits or self.chapitres_rattrapes or self.chapitres_retouches
            or self.coherence.get("chapitres_retouches")
        )

    def as_details(self) -> dict[str, Any]:
        return {
            "type": "relecture_finale",
            "passes": self.passes,
            "anomalies_au_depart": self.anomalies_au_depart,
            "anomalies_restantes": self.anomalies_restantes,
            "chapitres_reecrits": self.chapitres_reecrits,
            "chapitres_rattrapes": self.chapitres_rattrapes,
            "chapitres_perdus": self.chapitres_perdus,
            "chapitres_retouches": self.chapitres_retouches,
            "corrections_refusees": self.corrections_refusees,
            "restantes": self.restantes[:40],
            "coherence": self.coherence,
            "motif_d_arret": self.motif_d_arret,
        }

    def resume(self) -> str:
        if not self.passes:
            return f"Relecture finale non exécutée : {self.motif_d_arret}."
        return (
            f"Relecture finale : {self.anomalies_au_depart} anomalie(s) au départ, "
            f"{len(self.chapitres_reecrits)} chapitre(s) réécrit(s), "
            f"{self.anomalies_restantes} restante(s) — {self.motif_d_arret}."
        )


def _reparables(anomalies: list[Anomalie]) -> list[Anomalie]:
    return [
        anomalie
        for anomalie in anomalies
        if anomalie.controle in REPARABLES_PAR_CHAPITRE and anomalie.chapitre
    ]


def _motifs_par_chapitre(anomalies: list[Anomalie]) -> dict[int, list[str]]:
    """Ce qu'on reproche à chaque chapitre, dans SON texte, avec l'extrait.

    L'extrait est ce qui rend le motif trouvable par celui qui doit corriger —
    le modèle comme l'humain (règle 2).
    """
    par_chapitre: dict[int, list[str]] = {}
    for anomalie in anomalies:
        numero = int(anomalie.chapitre or 0)
        if not numero:
            continue
        motif = anomalie.detail
        if anomalie.extrait:
            motif += f" Passage concerné : « {anomalie.extrait.strip()} »."
        par_chapitre.setdefault(numero, []).append(motif)
    return par_chapitre


def _defauts_par_chapitre(job: GenerationJob) -> dict[int, int] | None:
    """Combien de défauts MESURÉS chaque chapitre porte — sans appel d'IA.

    Les CHECK de bloc n'y sont pas : leur verdict date d'avant la correction et
    ne change qu'au rejeu. `None` quand le gate ne peut pas juger : on ne
    refuse pas une correction sur une mesure qu'on n'a pas (règle 1).
    """
    from .checks_blocs import INCIDENT_TYPE_CHECK_BLOC  # noqa: PLC0415
    from .gate import run_delivery_gate  # noqa: PLC0415

    try:
        echecs = run_delivery_gate(job).failures
    except Exception:  # noqa: BLE001 — sans mesure, pas de refus
        return None
    compte: dict[int, int] = {}
    for echec in echecs:
        if echec.check == INCIDENT_TYPE_CHECK_BLOC or echec.chapter_number is None:
            continue
        compte[echec.chapter_number] = compte.get(echec.chapter_number, 0) + 1
    return compte


_CHAMPS_D_UNE_VERSION = ("payload", "content", "operational_summary")


def _retoucher(job: GenerationJob, chapitre: Any, motifs: list[str], *, client: Any) -> Any:
    """La retouche, qui ne lève jamais : une panne vaut « rien retouché »."""
    from .retouche import Retouche, juger_et_retoucher  # noqa: PLC0415

    try:
        return juger_et_retoucher(job, chapitre, motifs, client=client)
    except Exception:  # noqa: BLE001 — la réécriture prend le relais
        _log.exception(
            "Relecture finale : retouche impossible (job %s, chapitre %s)",
            job.id, chapitre.chapter_number,
        )
        return Retouche()


def _retoucher_la_fiche(job: GenerationJob, rapport: RapportRelecture, *, client: Any) -> None:
    """Lève la note du CHECK INITIAL en retouchant la fiche projet, puis la rejuge.

    La fiche n'est jamais RÉÉCRITE ici : vingt chapitres en sont partis, et une
    fiche refaite à la fin ne les referait pas. Une retouche lui ajoute ce que
    le relecteur réclame ; le rejeu dit s'il s'en satisfait.
    """
    from monitoring.models import IncidentStatus, OperationalIncident  # noqa: PLC0415

    from .checks_blocs import INCIDENT_TYPE_CHECK_BLOC  # noqa: PLC0415
    from .cost import budget_restant  # noqa: PLC0415

    incident = OperationalIncident.objects.filter(
        job=job, status=IncidentStatus.OPEN,
        details__type=INCIDENT_TYPE_CHECK_BLOC, details__bloc="INITIAL",
    ).first()
    fiche = job.chapters.filter(chapter_number=0).first()
    if incident is None or fiche is None:
        return
    if (incident.details or {}).get("jamais_juge") is True:
        # Personne n'a jugé la fiche : sa note n'est pas un reproche, et il n'y
        # a rien à retoucher (`_juger_les_blocs_jamais_juges` vient d'essayer).
        return
    if budget_restant(job) < MARGE_DE_RETOUCHE + RESERVE_DU_REJEU:
        return
    note = str((incident.details or {}).get("note_corrective", ""))
    battement(job)
    if note and _retoucher(job, fiche, [note], client=client).appliques:
        rapport.chapitres_retouches.append(0)
        _rejuger_les_blocs(job, [0], client=client)


def _confronter_les_chapitres(
    job: GenerationJob, rapport: RapportRelecture, *, client: Any,
) -> None:
    """Fait relire le document D'UN CHAPITRE À L'AUTRE, et corriger ce qui se contredit.

    Étude `a9a5b565` (18/12/2026) : « 8,2 % par an, un rythme supérieur à
    9,5 % » aux chapitres 2 et 3, l'inverse au chapitre 7. Chaque relecteur de
    bloc ne lit que son bloc ; personne ne lisait le document d'une traite.

    AVANT les passes, pour deux raisons : les retouches coûtent quelques
    centimes et passent devant des réécritures qui videraient l'enveloppe ; et
    la première passe mesure ensuite le document retouché avec le gate, puis
    les blocs touchés sont rejugés par leur relecteur (règle 3).

    Les mêmes garde-fous que la boucle : une retouche qui laisse le chapitre
    avec PLUS de défauts mesurés est annulée, et l'étape ne prend jamais plus
    que `PART_DE_LA_COHERENCE` de l'enveloppe — les motifs du gate, qui
    bloquent la livraison, passent après elle et doivent garder de quoi.

    Les chapitres retouchés ici ne rejoignent PAS `chapitres_retouches` : cette
    liste dit à la boucle qu'un chapitre a déjà eu sa retouche pour les motifs
    du gate, et l'y inscrire le ferait réécrire au premier motif venu.
    """
    from .coherence_chapitres import corriger  # noqa: PLC0415
    from .cost import (  # noqa: PLC0415
        ENVELOPPE_DE_CORRECTION,
        budget_restant,
        current_job_cost_eur,
    )

    depart = current_job_cost_eur(job)
    part = (
        ENVELOPPE_DE_CORRECTION.get(str(job.deliverable_type), Decimal("0"))
        * PART_DE_LA_COHERENCE
    )

    def _peut_payer() -> bool:
        return (
            budget_restant(job) >= MARGE_DE_RETOUCHE + RESERVE_DU_REJEU
            and current_job_cost_eur(job) - depart < part
        )

    def _retouche(chapitre: Any, motifs: list[str]) -> int:
        battement(job)
        numero = chapitre.chapter_number
        avant = {champ: getattr(chapitre, champ) for champ in _CHAMPS_D_UNE_VERSION}
        defauts = _defauts_par_chapitre(job)
        appliques = int(_retoucher(job, chapitre, motifs, client=client).appliques)
        if not appliques:
            return 0
        apres = _defauts_par_chapitre(job)
        if (
            defauts is not None and apres is not None
            and apres.get(numero, 0) > defauts.get(numero, 0)
        ):
            type(chapitre).objects.filter(pk=chapitre.pk).update(**avant)
            rapport.corrections_refusees.append(numero)
            return 0
        return appliques

    battement(job)
    coherence = corriger(job, client=client, retoucher=_retouche, peut_payer=_peut_payer)
    _rejuger_les_blocs(job, list(coherence.chapitres_retouches), client=client)
    rapport.coherence = coherence.as_details()
    _inscrire(job, {**rapport.as_details(), "motif_d_arret": "en cours"})


def _echecs_du_gate(job: GenerationJob) -> tuple[Any, ...] | None:
    """Les échecs du gate de livraison — lecture seule, aucun appel d'IA.

    `None` quand le gate n'a PAS PU juger, et non une liste vide : « rien à
    réparer » et « impossible de savoir » ne sont pas le même constat, et les
    confondre ferait conclure le contrôleur sans juge (règle 1).
    """
    from .gate import run_delivery_gate  # noqa: PLC0415

    try:
        return tuple(run_delivery_gate(job).failures)
    except Exception:  # noqa: BLE001 — le gate n'est pas la relecture
        _log.exception("Relecture finale : gate illisible (job %s)", job.id)
        return None


def _priorites_du_gate(echecs: tuple[Any, ...]) -> dict[int, int]:
    """La gravité du motif le plus urgent de chaque chapitre, selon le gate.

    Le plafond de chapitres par passe doit couper par GRAVITÉ, jamais par
    numéro : trié par numéro, une densité au chapitre 3 passait devant une
    incohérence chiffrée au chapitre 18, et les derniers chapitres — la
    feuille de route, les sources — n'étaient jamais réécrits. Relecture du
    13/09/2026 ; l'ordre est celui de `correction._CHECK_PRIORITY`, importé.
    """
    from .correction import _motifs_par_chapitre as repartir  # noqa: PLC0415
    from .correction import _priorite_check  # noqa: PLC0415

    return {
        numero: min(_priorite_check(e.check) for e in liste)
        for numero, liste in repartir(echecs, inclure_les_checks=True).items()
    }


def _motifs_du_gate(echecs: tuple[Any, ...]) -> dict[int, list[str]]:
    """Ce que le gate reproche à chaque chapitre, rédigé comme une exigence.

    ## Pourquoi le contrôleur les prend

    Jusqu'au 13/09/2026, DEUX correcteurs se suivaient. La boucle de
    correction du gate réécrivait d'abord les chapitres fautifs à ses yeux ;
    la relecture finale réécrivait ensuite les chapitres fautifs aux siens.

    Mesuré sur la stratégie Zenitek `a678b10a` : la boucle du gate a réécrit
    les chapitres 8, 10, 13, 19 et 20 pendant dix-huit minutes, pour près de
    deux euros — sans fermer ses trois motifs (la fourchette « 60-75 € » était
    toujours là). La relecture finale a trouvé ensuite le budget vide et s'est
    arrêtée sans rien corriger : trente anomalies laissées.

    Deux agents pour une même tâche, et le premier affamait le second — la
    règle 5 du dépôt. Il n'y a désormais qu'un correcteur : il lit les deux
    listes, et réécrit chaque chapitre UNE fois avec tous ses motifs.

    La répartition par chapitre est celle de la boucle du gate, importée et
    non recopiée : ce qu'elle jugeait réparable reste réparable, et ce
    qu'elle écartait (échecs sans chapitre) reste écarté.
    """
    from .correction import _CHECK_LABELS  # noqa: PLC0415
    from .correction import _motifs_par_chapitre as repartir  # noqa: PLC0415

    return {
        numero: [f"{_CHECK_LABELS.get(e.check, e.check)} : {e.detail}" for e in liste]
        for numero, liste in repartir(echecs, inclure_les_checks=True).items()
    }


def les_sources_en_dernier(numeros: list[int], cles: dict[int, str]) -> list[int]:
    """Dans une passe, le chapitre des sources se réécrit APRÈS les autres.

    Business plan de test `9e38eb81` (18/11/2026) : huit chapitres réécrits
    dans l'ordre 12, 21, 3, 13, 15, 18, 6, 19 — le chapitre des sources (21) en
    deuxième. Il a listé les sources que citaient les versions d'AVANT des six
    chapitres suivants : huit constats « listée au chapitre des sources mais le
    texte ne la cite nulle part ». Ce chapitre reçoit la liste des sources
    citées par les autres (`chapitres.runner._bloc_sources_citees`) : elle
    n'est juste que si les autres sont écrits.

    L'ordre de gravité des autres chapitres est conservé.
    """
    from .chapitres.runner import _CHAPITRE_DES_SOURCES  # noqa: PLC0415

    def est_des_sources(numero: int) -> bool:
        return bool(_CHAPITRE_DES_SOURCES.match(cles.get(numero) or ""))

    return sorted(numeros, key=est_des_sources)


def _refaire_les_chapitres_manquants(
    job: GenerationJob, rapport: RapportRelecture, *, client: Any = None,
) -> None:
    """Produit les chapitres qui ne sont pas terminés. Ne lève jamais.

    ## Le défaut mesuré

    12/09/2026, reprise Zenitek `db0d9508` : deux chapitres meurent en cours de
    génération, le livrable part donc sans eux, le contrôle d'intégrité le
    retient, et le dossier s'arrête en « intervention requise ». La cliente :
    « je ne sais pas pourquoi ça, alors qu'on ne peut rien faire sur le
    document, nous ». Elle a raison — personne ne réécrit un chapitre à la
    main, et le dossier attendait donc indéfiniment.

    ## Pourquoi ici, et pas à la génération

    La génération a déjà retenté ce chapitre autant de fois qu'elle le devait,
    et a renoncé. Ce qui change ICI, c'est le temps : une cause transitoire —
    une réponse tronquée, un contrôle qui a mordu sur une tournure — ne se
    reproduit pas forcément à la tentative suivante. Un essai de plus coûte un
    chapitre ; un document amputé coûte le dossier entier.

    ## Ce qu'elle ne fait pas

    Elle n'insiste pas. Un seul essai par chapitre, et le budget garde la main :
    un dossier qui a brûlé son plafond ne le dépasse pas pour un rattrapage.
    Ce qui reste perdu est NOMMÉ dans le rapport — un rattrapage raté en
    silence ressemblerait à un dossier qui n'en avait pas besoin.
    """
    from .chapitres import produire_chapitre  # noqa: PLC0415
    from .cost import budget_restant  # noqa: PLC0415
    from .models import ChapterStatus  # noqa: PLC0415

    manquants = list(
        job.chapters.exclude(status=ChapterStatus.DONE)
        .order_by("chapter_number")
        .values_list("chapter_number", flat=True)
    )
    for numero in manquants[:MAX_CHAPITRES_PAR_PASSE]:
        if budget_restant(job) < MARGE_DE_BUDGET:
            rapport.chapitres_perdus.append(numero)
            continue
        battement(job)
        try:
            # UN seul essai : c'est donc le dernier, et la validation doit le
            # savoir (résumé un peu court gardé, identifiant hors socle
            # abandonné). Sans quoi le chapitre rattrapé meurt sur une
            # métadonnée — le cas du chapitre 3 de `bf98827c` (revue du
            # 29/09/2026).
            produire_chapitre(job, numero, client=client, derniere_tentative=True)
        except Exception:  # noqa: BLE001 — un chapitre qui résiste n'arrête pas la relecture
            _log.exception(
                "Relecture finale : chapitre %s non rattrapé (job %s)", numero, job.id
            )
            rapport.chapitres_perdus.append(numero)
            continue
        rapport.chapitres_rattrapes.append(numero)
    # Ceux qu'on n'a même pas tentés, faute de place dans la passe.
    rapport.chapitres_perdus.extend(manquants[MAX_CHAPITRES_PAR_PASSE:])


def relire_et_corriger(
    job: GenerationJob,
    *,
    client: Any = None,
    max_passes: int = MAX_PASSES,
) -> RapportRelecture:
    """Relit le livrable assemblé, fait corriger, et le refait. Ne lève jamais.

    Une panne de relecture ne doit pas priver le client d'un document payé :
    l'échec devient un rapport et un incident, et la livraison suit son cours
    avec le document tel qu'il est.

    Elle dépense sur SON enveloppe (`cost.ENVELOPPE_DE_CORRECTION`) : quatre
    dossiers de suite, les 11 et 12/12/2026, sont arrivés ici le plafond déjà
    atteint, et aucun chapitre n'a été réécrit.
    """
    from .cost import enveloppe_de_correction  # noqa: PLC0415

    with enveloppe_de_correction(job):
        return _relire_et_corriger(job, client=client, max_passes=max_passes)


def _relire_et_corriger(
    job: GenerationJob,
    *,
    client: Any,
    max_passes: int,
) -> RapportRelecture:
    from documents.livrable_word import chaine_word_active  # noqa: PLC0415

    # Le client du modèle se résout ICI, une fois, pour tout ce qui suit.
    #
    # Audit du 19/11/2026. La chaîne de production appelle `relire_avant_envoi(job)`
    # sans client (`tasks.controler_puis_livrer_task`). Les RÉÉCRITURES s'en
    # sortaient — `regenerate_chapter` fait `client or get_claude_client()` —,
    # mais le RATTRAPAGE d'un chapitre manquant passait `None` jusqu'à
    # `client.complete_structured(...)` : `AttributeError`, avalée par son
    # `except Exception`, et le chapitre était noté « perdu » sans avoir été
    # tenté. Business plan de test `9e38eb81` (18/11) : `chapitres_perdus: [14]`,
    # `chapitres_rattrapes: []`, document livré amputé. Le rattrapage n'avait
    # jamais pu marcher en production ; ses tests passaient tous un client.
    if client is None:
        from integrations.claude import get_claude_client  # noqa: PLC0415

        client = get_claude_client()

    from .cost import budget_restant  # noqa: PLC0415
    from .meta_discours import consigne_de_correction  # noqa: PLC0415
    from .runner import regenerate_chapter  # noqa: PLC0415

    rapport = RapportRelecture()
    # La trace s'ouvre AVANT la première passe. Si le processus meurt en cours
    # — worker tué, mémoire épuisée —, le dossier garde la preuve qu'une
    # relecture avait commencé, au lieu de ressembler à un dossier jamais relu
    # (règle 1 : ce qui échoue ne doit pas se taire). Mesuré le 12/09/2026 :
    # une tâche morte pendant cette étape ne laissait ni trace, ni incident,
    # ni document envoyé.
    _inscrire(job, {**rapport.as_details(), "motif_d_arret": "en cours"})
    if not chaine_word_active(job):
        rapport.motif_d_arret = "ce dossier n'est pas produit par la chaîne Word"
        return rapport

    # Un chapitre MANQUANT se refait ; il ne s'attend pas.
    #
    # Jusqu'ici, un chapitre mort en cours de génération amputait le livrable,
    # le contrôle d'intégrité le retenait, et le dossier passait en
    # « intervention requise » — c'est-à-dire qu'il attendait une main qui ne
    # pouvait rien : personne ne réécrit un chapitre à la main, et la cliente
    # l'a dit en ces termes le 12/09/2026 (« on ne peut rien faire sur le
    # document, nous »).
    #
    # Or la boucle ci-dessous sait déjà réécrire des chapitres. Elle ne
    # s'appliquait qu'aux chapitres PRÉSENTS et fautifs — le cas le plus grave,
    # celui du chapitre absent, était le seul qu'elle ne traitait pas
    # (règle 9 : le contrôle et sa réparation ne regardaient pas la même chose).
    _refaire_les_chapitres_manquants(job, rapport, client=client)
    _juger_les_blocs_jamais_juges(job, client=client)
    _retoucher_la_fiche(job, rapport, client=client)
    _confronter_les_chapitres(job, rapport, client=client)

    #: La consigne donnée à chaque chapitre réécrit, pour ne pas la redonner.
    consignes_donnees: dict[int, list[str]] = {}
    #: Les chapitres dont la retouche a déjà été tentée dans cette relecture.
    retouches_tentees: set[int] = set()
    for passe in range(1, max_passes + 1):
        battement(job)
        try:
            # AUCUN incident de réserves ici. La livraison assemble le même
            # document juste après et ouvre le sien, sur le fichier qui part
            # vraiment ; en ouvrir un par passe donnerait trois incidents pour
            # un seul document, dont deux décrivant des fichiers qui n'existent
            # plus. Ce que la relecture a FAIT, elle le consigne à part.
            # Sans conversion PDF : ces passes vérifient le CONTENU du
            # fichier. Faire tourner LibreOffice sur deux cents pages à chaque
            # passe coûtait des minutes et de la mémoire dans le worker
            # partagé — et le 12/09/2026 la tâche est morte là, sans rien
            # livrer ni rien laisser. La livraison convertit, elle.
            anomalies, echecs_du_gate, gate_illisible = _mesurer(job, rapport)
        except Exception as erreur:  # noqa: BLE001 — un assemblage raté n'est pas une panne de relecture
            _log.exception("Relecture finale : assemblage impossible (job %s)", job.id)
            rapport.motif_d_arret = f"assemblage impossible ({type(erreur).__name__})"
            return rapport
        if passe == 1:
            rapport.anomalies_au_depart = rapport.anomalies_restantes
        rapport.passes = passe

        par_chapitre = _motifs_par_chapitre(_reparables(anomalies))
        for numero, motifs in _motifs_du_gate(echecs_du_gate).items():
            par_chapitre.setdefault(numero, []).extend(motifs)
        # Un chapitre dont TOUS les motifs figuraient déjà dans sa consigne
        # précédente ne repart pas : le même reproche à la même version ne
        # donne pas un autre texte. Un motif NOUVEAU ou RAFRAÎCHI (le
        # relecteur rejugé à la passe d'avant) le relance — c'est une nouvelle
        # consigne.
        a_retenter = {
            numero: motifs
            for numero, motifs in par_chapitre.items()
            if not set(motifs) <= set(consignes_donnees.get(numero, ()))
        }
        if par_chapitre and not a_retenter:
            rapport.motif_d_arret = (
                "les motifs restants ont déjà été tentés à l'identique"
            )
            return rapport
        par_chapitre = a_retenter
        if not par_chapitre:
            rapport.motif_d_arret = (
                "gate illisible — aucune anomalie réparable parmi celles lues"
                if gate_illisible
                else "aucune anomalie réparable par une réécriture de chapitre"
            )
            return rapport
        if passe == max_passes:
            rapport.motif_d_arret = f"plafond de {max_passes} passes atteint"
            return rapport
        if budget_restant(job) < MARGE_DE_RETOUCHE + RESERVE_DU_REJEU:
            rapport.motif_d_arret = "budget du dossier épuisé"
            return rapport

        # Par GRAVITÉ, puis par numéro : les chapitres désignés par le gate
        # passent dans l'ordre de `_CHECK_PRIORITY`, avant ceux que seule la
        # lecture du fichier désigne. Voir `_priorites_du_gate`.
        #
        # À gravité égale, un chapitre JAMAIS réécrit passe devant un chapitre
        # déjà repris : sans cela, la seconde passe reprenait les mêmes huit
        # premiers numéros, et la fin du document — les conclusions chiffrées —
        # n'était jamais corrigée (`03ba4f93`).
        priorites = _priorites_du_gate(echecs_du_gate)
        ordre = sorted(
            par_chapitre,
            key=lambda n: (priorites.get(n, 10_000), n in consignes_donnees, n),
        )
        reecrits_cette_passe: list[int] = []
        budget_epuise = False
        cles = dict(job.chapters.values_list("chapter_number", "prompt_key"))
        defauts = _defauts_par_chapitre(job)
        # Le plafond compte les chapitres CORRIGÉS, pas ceux qu'on examine :
        # un chapitre que la note ne vise pas ne prend la place de personne.
        for numero in les_sources_en_dernier(ordre, cles):
            if len(reecrits_cette_passe) >= MAX_CHAPITRES_PAR_PASSE:
                break
            solde = budget_restant(job)
            if solde < MARGE_DE_RETOUCHE + RESERVE_DU_REJEU:
                # On sort de la boucle, pas de la relecture : ce qui vient
                # d'être réécrit doit encore être rejugé.
                budget_epuise = True
                break
            chapitre = job.chapters.filter(chapter_number=numero).first()
            if chapitre is None:
                continue
            battement(job)
            avant = {champ: getattr(chapitre, champ) for champ in _CHAMPS_D_UNE_VERSION}
            # LA RETOUCHE D'ABORD, une fois par chapitre : remplacer la phrase
            # fautive coûte vingt fois moins qu'une réécriture et ne touche pas
            # aux paragraphes justes. Un chapitre déjà retouché dont les motifs
            # reviennent est réécrit — la retouche n'a pas suffi.
            retouche = False
            if numero not in rapport.chapitres_retouches and numero not in retouches_tentees:
                essai = _retoucher(job, chapitre, par_chapitre[numero], client=client)
                if essai.hors_sujet and not essai.appliques:
                    # Rien ne lui est reproché : ni réécriture, ni nouvel
                    # examen tant que la note ne change pas.
                    consignes_donnees[numero] = par_chapitre[numero]
                    continue
                # APRÈS le hors-sujet : un chapitre que la note ne vise pas
                # doit repasser devant le juge si la note change, pas partir
                # droit en réécriture (`f104f4d0`).
                retouches_tentees.add(numero)
                retouche = bool(essai.appliques)
            if not retouche and solde < MARGE_DE_BUDGET + RESERVE_DU_REJEU:
                # Plus de quoi réécrire : on continue, un autre chapitre peut
                # encore se retoucher.
                budget_epuise = True
                continue
            try:
                if not retouche:
                    regenerate_chapter(
                        job,
                        chapitre,
                        client=client,
                        corrective_note=consigne_de_correction(par_chapitre[numero]),
                    )
            except Exception:  # noqa: BLE001 — un chapitre qui résiste n'arrête pas la relecture
                _log.exception(
                    "Relecture finale : chapitre %s non réécrit (job %s)", numero, job.id
                )
                # Le chapitre est déjà refermé : `regenerate_chapter` garantit
                # dans son `finally` qu'aucun appelant ne le laisse « en
                # cours », parce que `payloads_du_job` n'assemble que les
                # chapitres `DONE` et qu'un chapitre non refermé quitte le
                # document sans erreur. Réparer ici, chez l'appelant observé,
                # était la version incomplète du correctif (règle 4) : trois
                # autres appelants réécrivent aussi.
                continue
            # Seule une RÉÉCRITURE épuise une consigne. Une retouche change
            # quelques phrases : si un motif lui survit, il n'a pas été « tenté
            # à l'identique », il n'a pas été traité — et le chapitre doit
            # repartir en réécriture à la passe suivante. Étude de la
            # concurrence `a5478349` (19/12/2026) : le chapitre 6 retouché
            # gardait ses trois plages, la passe suivante les a jugées « déjà
            # tentées », et le document est resté bloqué avec 1,50 € de budget
            # de correction intact.
            if not retouche:
                consignes_donnees[numero] = par_chapitre[numero]
            # UNE CORRECTION QUI DÉGRADE EST ANNULÉE. Rejeu `770e44df` : 24
            # anomalies avant la relecture, 26 après — deux des notes restantes
            # venaient de chapitres qu'elle venait de réécrire.
            apres = _defauts_par_chapitre(job)
            if (
                defauts is not None and apres is not None
                and apres.get(numero, 0) > defauts.get(numero, 0)
            ):
                type(chapitre).objects.filter(pk=chapitre.pk).update(**avant)
                rapport.corrections_refusees.append(numero)
                # Une correction annulée épuise sa consigne, retouche comprise :
                # c'est le comportement d'avant, gardé tel quel — une retouche
                # qui dégrade n'ouvre pas une réécriture payée de plus, tant que
                # la note reste la même.
                consignes_donnees[numero] = par_chapitre[numero]
                continue
            defauts = apres if apres is not None else defauts
            reecrits_cette_passe.append(numero)
            cible = rapport.chapitres_retouches if retouche else rapport.chapitres_reecrits
            if numero not in cible:
                cible.append(numero)

        _rejuger_les_blocs(job, reecrits_cette_passe, client=client)
        if budget_epuise or not reecrits_cette_passe:
            rapport.motif_d_arret = (
                "budget du dossier épuisé" if budget_epuise
                else "aucun chapitre n'a pu être réécrit"
            )
            if reecrits_cette_passe:
                _mesurer_a_la_sortie(job, rapport)
            return rapport

    return rapport


def _mesurer(
    job: GenerationJob, rapport: RapportRelecture,
) -> tuple[list[Anomalie], tuple[Any, ...], bool]:
    """Assemble, relit le gate, et écrit au rapport ce qui RESTE. Aucun appel d'IA.

    Rend les anomalies du fichier, les échecs du gate, et si le gate était
    illisible. Lève si l'assemblage échoue : l'appelant décide.
    """
    from documents.livrable_word import assembler_livrable_word  # noqa: PLC0415

    livrable = assembler_livrable_word(job, ouvrir_incident=False, convertir=False)
    anomalies = list(livrable.controle.anomalies) if livrable.controle else []
    # Le gate de livraison est relu ICI, à chaque passe, et non plus par une
    # boucle à part. Voir `_motifs_du_gate`.
    lus = _echecs_du_gate(job)
    echecs: tuple[Any, ...] = lus or ()
    rapport.anomalies_restantes = len(anomalies) + len(echecs)
    rapport.restantes = [
        f"ch. {a.chapitre or '—'} · {a.controle} : {a.detail}" for a in anomalies
    ] + [
        f"ch. {e.chapter_number or '—'} · {e.check} : {e.detail}" for e in echecs
    ]
    if lus is None:
        rapport.restantes.append(
            "gate illisible : ses motifs n'ont pas pu être lus à cette passe"
        )
    return anomalies, echecs, lus is None


def _mesurer_a_la_sortie(job: GenerationJob, rapport: RapportRelecture) -> None:
    """Le compte qu'on laisse est celui du document qui PART. Ne lève jamais.

    `f104f4d0` (13/12/2026) : la trace disait « 31 au départ, 31 restantes ».
    Le second 31 datait du DÉBUT de la deuxième passe ; cinq chapitres avaient
    été corrigés depuis, et personne n'avait recompté. Une mesure prise avant
    la correction ne dit rien de la correction (règle 1).
    """
    try:
        _mesurer(job, rapport)
    except Exception:  # noqa: BLE001 — la trace le dit, la livraison suit
        _log.exception("Relecture finale : mesure de sortie impossible (job %s)", job.id)
        rapport.restantes.append(
            "mesure de sortie impossible : ce compte date d'avant les dernières corrections"
        )


def _juger_les_blocs_jamais_juges(job: GenerationJob, *, client: Any) -> None:
    """Fait juger les blocs dont le CHECK n'a jamais tourné, AVANT de corriger.

    `f104f4d0` : le plafond coupe l'écriture du chapitre 22, le bloc J reçoit
    un incident « CHECK non exécuté », la reprise écrit le chapitre — et la
    relecture transmet au rédacteur, comme consigne de réécriture, une phrase
    qui dit seulement qu'aucun relecteur n'a lu. Une absence de jugement n'est
    pas un reproche (règle 2) : on juge d'abord.
    """
    from monitoring.models import IncidentStatus, OperationalIncident  # noqa: PLC0415

    from .checks_blocs import INCIDENT_TYPE_CHECK_BLOC  # noqa: PLC0415

    numeros: list[int] = []
    for incident in OperationalIncident.objects.filter(
        job=job, status=IncidentStatus.OPEN,
        details__type=INCIDENT_TYPE_CHECK_BLOC, details__jamais_juge=True,
    ):
        # Le CHECK INITIAL n'a pas de chapitre publié : il juge la fiche, le 0.
        numeros.extend(
            int(n) for n in ((incident.details or {}).get("chapitres") or [0])
        )
    if numeros:
        battement(job)
        _rejuger_les_blocs(job, numeros, client=client)


def _rejuger_les_blocs(job: GenerationJob, chapitres: list[int], *, client: Any) -> None:
    """Rejoue le CHECK des blocs dont un chapitre vient d'être réécrit.

    Le gate lit les incidents CHECK OUVERTS. Sans ce rejeu, un bloc corrigé
    restait bloqué sur son verdict d'avant : sur `03ba4f93` (30/10/2026), les
    phrases reprochées au bloc E avaient quitté le document, et le bloc
    comptait toujours parmi les 22 motifs de blocage. Le rejeu existait — mais
    derrière le seul bouton « corriger » (`tasks._corriger_et_juger`), le
    défaut que `cc0dfe14` avait mesuré le 11/08 (règle 9 : une réparation qui
    n'atteint pas ce qui juge).

    Un CHECK qui échoue encore rafraîchit sa note : la passe suivante corrige
    sur ce que le relecteur voit MAINTENANT. Une panne ici ne coûte qu'un
    blocage conservé — jamais la livraison.
    """
    if not chapitres:
        return
    from .checks_blocs import rejouer_les_checks_ouverts  # noqa: PLC0415
    from .cost import budget_restant  # noqa: PLC0415

    if budget_restant(job) < SOLDE_MINIMUM_DU_REJEU:
        return
    try:
        rejouer_les_checks_ouverts(
            job,
            client=client,
            chapitres_reecrits=chapitres,
            budget_minimum=SOLDE_MINIMUM_DU_REJEU,
            ferme_par="relecture finale (automatique)",
        )
    except Exception:  # noqa: BLE001 — un rejeu raté garde l'incident ouvert, rien de plus
        _log.exception("Relecture finale : rejeu des CHECK impossible (job %s)", job.id)


def relire_avant_envoi(job: GenerationJob, *, client: Any = None) -> RapportRelecture:
    """Le point d'entrée du pipeline : relit, corrige, et laisse une trace.

    L'incident n'est ouvert que si la relecture a FAIT quelque chose ou n'a pas
    pu s'exécuter. Une relecture qui ne trouve rien ne doit rien écrire : un
    journal qui parle à chaque dossier ne se lit plus.
    """
    from monitoring.models import IncidentSeverity, OperationalIncident  # noqa: PLC0415

    try:
        rapport = relire_et_corriger(job, client=client)
    except Exception as erreur:  # noqa: BLE001 — la livraison prime
        _log.exception("Relecture finale impossible (job %s)", job.id)
        rapport = RapportRelecture(
            motif_d_arret=f"relecture impossible ({type(erreur).__name__} : {erreur})"
        )

    _inscrire(job, rapport.as_details())

    if rapport.a_corrige or not rapport.passes:
        OperationalIncident.objects.create(
            title=f"Relecture finale du livrable (job {job.id})",
            severity=IncidentSeverity.MEDIUM if rapport.passes else IncidentSeverity.HIGH,
            job=job,
            order=job.order,
            details=rapport.as_details(),
        )
    _log.info("Job %s — %s", job.id, rapport.resume())
    return rapport


def battement(job: GenerationJob) -> None:
    """Dit au gardien que cette relecture est VIVANTE. Ne lève jamais.

    Audit du 19/11/2026. `tasks.livrer_les_dossiers_oublies` tient une relecture
    pour morte quand le dossier n'a pas bougé depuis vingt minutes — mais il
    lisait `updated_at`, que plus rien n'écrit après le passage en `done` : les
    écritures de la relecture passent par `QuerySet.update()`, qui ne le touche
    pas. L'horloge démarrait donc à `done` et ne se remettait jamais à zéro. Or
    une relecture réécrit jusqu'à huit chapitres par passe : au-delà de vingt
    minutes, encore au travail, elle était déclarée morte, un incident de
    gravité haute s'ouvrait, et le document partait chez le client AVANT la fin
    de sa correction — puis une seconde fois à la fin.

    Un battement avant chaque étape longue : le gardien mesure alors ce qu'il
    prétend mesurer, l'inactivité.
    """
    from django.utils import timezone  # noqa: PLC0415

    from .models import GenerationJob as Dossier  # noqa: PLC0415

    try:
        Dossier.objects.filter(pk=job.pk).update(updated_at=timezone.now())
    except Exception:  # noqa: BLE001 — un battement manqué ne retient pas un livrable
        _log.exception("Battement de la relecture non écrit (job %s)", job.id)


def _inscrire(job: GenerationJob, details: dict[str, Any]) -> None:
    """Écrit la trace sur le dossier. Ne lève jamais — c'est une trace.

    La trace vit sur le DOSSIER, pas seulement dans un incident : c'est elle
    que le tableau de bord affiche entre l'assemblage et l'envoi. Une étape qui
    n'existe que dans le code n'existe pas pour qui regarde le dossier.
    """
    from .models import GenerationJob as Dossier  # noqa: PLC0415

    try:
        Dossier.objects.filter(pk=job.pk).update(controle_final=details)
    except Exception:  # noqa: BLE001 — une trace manquante ne retient pas un livrable
        _log.exception("Trace du contrôle final non écrite (job %s)", job.id)

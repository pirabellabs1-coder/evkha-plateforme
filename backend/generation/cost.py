from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import ROUND_CEILING, Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from catalog.models import DeliverableType
from integrations.claude import (
    _ANTHROPIC_MODEL_IDS,
    _MAX_CONTINUATIONS,
    _provision_reflexion,
    _resolve_anthropic_model_id,
)
from monitoring.models import IncidentSeverity, OperationalIncident

from .models import ChapterGeneration, ChapterStatus, GenerationJob, SocleDonnees

#: Tarifs publics d'Anthropic, en USD par million de jetons (entrée, sortie),
#: relevés sur https://platform.claude.com/docs/en/about-claude/pricing le
#: 29/09/2026. LA SEULE TABLE : les tarifs en euros en dérivent.
#:
#: Elle ne connaissait que deux FAMILLES, « sonnet » à 3 $ / 15 $ et « opus » à
#: 15 $ / 75 $ (le tarif d'Opus 4.1). Or la production tourne sur
#: `claude-sonnet-5`, facturé 2 $ / 10 $ — tarif désormais définitif, la hausse
#: annoncée au 01/09/2026 n'a pas eu lieu. Chaque dossier était donc compté
#: 50 % au-dessus de sa facture, et le plafond coupait sur ce compte : la
#: reprise ÉCLORE `bf98827c` s'est arrêtée à « 8,12 € » pour une dépense
#: réelle d'environ 5,41 €. Un modèle Haiku, lui, faisait planter le calcul.
_TARIFS_USD_PAR_MTOK: dict[str, tuple[Decimal, Decimal]] = {
    "claude-sonnet-5-5": (Decimal("2"), Decimal("10")),
    "claude-sonnet-5": (Decimal("2"), Decimal("10")),
    "claude-sonnet-4-6": (Decimal("3"), Decimal("15")),
    "claude-sonnet-4-5": (Decimal("3"), Decimal("15")),
    "claude-opus-5-5": (Decimal("4"), Decimal("20")),
    "claude-opus-5": (Decimal("5"), Decimal("25")),
    "claude-opus-4-8": (Decimal("5"), Decimal("25")),
    "claude-opus-4-7": (Decimal("5"), Decimal("25")),
    "claude-opus-4-6": (Decimal("5"), Decimal("25")),
    "claude-opus-4-5": (Decimal("5"), Decimal("25")),
    "claude-haiku-4-5": (Decimal("1"), Decimal("5")),
}
#: Conversion retenue par le projet depuis juillet 2026 (2,70 € pour 3 $) : les
#: plafonds sont en euros, la facture d'Anthropic en dollars.
EUR_PAR_USD = Decimal("0.90")

#: Tarifs en EUR PAR JETON (entrée, sortie), par identifiant de modèle.
MODEL_PRICING_EUR: dict[str, tuple[Decimal, Decimal]] = {
    modele: (entree * EUR_PAR_USD / 1_000_000, sortie * EUR_PAR_USD / 1_000_000)
    for modele, (entree, sortie) in _TARIFS_USD_PAR_MTOK.items()
}
_FALLBACK_MODEL = "claude-sonnet"

# Regle d'or #1 — BUDGET STRICT, FAIL-FAST :
#   - Throttle actif des le premier chapitre (seuil = 0 EUR) : chaque appel
#     Claude ne peut consommer qu'une fraction equitable du budget restant.
#   - Des que total_cost > budget_eur : arret immediat, CostBudgetExceededError.
#     Le chapitre en cours est sauvegarde tel quel (le cout a deja ete engage
#     cote Anthropic), mais aucun chapitre suivant ne demarre.
_SOFT_THROTTLE_THRESHOLD_EUR = Decimal("0")  # throttle actif des le 1er chapitre
_HARD_CAP_SAFETY_MARGIN_EUR = Decimal("0.02")
# _MIN_MAX_TOKENS : plancher garanti pour chaque appel Claude, meme sous
# pression budgetaire. Historique : 400 tokens → provoquait des chapitres
# etrangles (SWOT/risques/conclusion a 1200 tokens output = min × 3 rounds
# de continuation). Ces chapitres sortaient "termines" mais structurellement
# incomplets — le client voyait un SWOT avec 2 quadrants sur 4.
# Correctif : plancher a 2500 tokens = ~1875 mots = un chapitre substantiel
# minimum. Si le budget ne peut pas absorber ce plancher, `enforce_budget`
# leve CostBudgetExceededError et le job passe FAILED proprement (fail-fast)
# plutot que de generer du contenu mutile.
_MIN_MAX_TOKENS = 2500


class CostBudgetExceededError(RuntimeError):
    """Raised when a job's cumulative cost passes its EUR budget (regle d'or #1)."""


def _pricing(model: str | None) -> tuple[Decimal, Decimal]:
    """Tarif du modele, resolu par FAMILLE et non par egalite stricte de cle.

    Piege desamorce (audit juillet 2026) : le cout etait indexe sur l'alias
    EVKHA_CLAUDE_MODEL tandis que l'appel reel peut etre surcharge vers un
    identifiant complet via EVKHA_ANTHROPIC_MODEL_ID. Une bascule vers Opus
    sans changer l'alias facturait Opus et affichait du Sonnet — soit un cout
    reel 5x superieur a celui du dashboard, sur le point que la cliente juge
    "tres important". On reconnait donc la famille dans l'identifiant, quelle
    que soit sa forme ("claude-opus", "claude-opus-4-6", "claude-3-opus-...").
    """
    key = str(
        model
        or getattr(settings, "EVKHA_ANTHROPIC_MODEL_ID", "")
        or getattr(settings, "EVKHA_CLAUDE_MODEL", _FALLBACK_MODEL)
    ).lower()
    # L'identifiant exact, ou suivi d'une date (« claude-sonnet-5-20260801 ») :
    # le plus long connu d'abord, pour que `claude-sonnet-5-5` ne soit pas lu
    # comme `claude-sonnet-5`.
    for modele in sorted(MODEL_PRICING_EUR, key=len, reverse=True):
        if key == modele or key.startswith(modele + "-"):
            return MODEL_PRICING_EUR[modele]
    # Un ALIAS que le client connaît (« claude-sonnet ») : le tarif du modèle
    # qu'il APPELLE sous ce nom, résolu par la fonction même qui fait l'appel
    # (règle 5). Le client rend l'alias dans `resultat.model` ; le lire comme
    # « version inconnue » comptait retouches, CHECK de bloc, répartition et
    # recherche au tarif le plus cher de la famille — 3 $/15 $ pour un appel
    # facturé 2 $/10 $ (relecture du 19/12/2026).
    if key in _ANTHROPIC_MODEL_IDS:
        appele = _resolve_anthropic_model_id(key).lower()
        for modele in sorted(MODEL_PRICING_EUR, key=len, reverse=True):
            if appele == modele or appele.startswith(modele + "-"):
                return MODEL_PRICING_EUR[modele]
    # Version inconnue : le tarif le PLUS CHER de la famille, pour ne jamais
    # sous-estimer le cout reel.
    for family in ("opus", "sonnet", "haiku"):
        if family in key:
            return max(t for m, t in MODEL_PRICING_EUR.items() if family in m)
    return max(MODEL_PRICING_EUR.values())


def estimate_call_cost_eur(
    input_tokens: int,
    output_tokens: int,
    model: str | None = None,
) -> Decimal:
    input_eur, output_eur = _pricing(model)
    cost = (Decimal(input_tokens) * input_eur) + (Decimal(output_tokens) * output_eur)
    return cost.quantize(Decimal("0.0001"))


#: LES POSTES DE DÉPENSE d'un dossier — où part l'argent, et non seulement
#: combien.
#:
#: ## Le défaut, mesuré le 19/12/2026
#:
#: Dix études de marché de suite ont fini « budget du dossier épuisé », et rien
#: ne disait sur quoi. Le coût n'existait que rangé par CHAPITRE, où se mêlent
#: la rédaction, les CHECK du bloc, les retouches et les réécritures de la
#: relecture finale ; la recherche web était fondue dans la fiche projet ; le
#: socle et les tentatives refusées n'apparaissaient que par soustraction.
#: Chercher le poste qui coûte revenait à deviner — et en cherchant, on a
#: trouvé deux appels payants que rien ne comptait (vérification du socle,
#: couverture des demandes) : un grand livre sans postes ne voit pas ce qui lui
#: manque.
#:
#: Chaque coût inscrit porte désormais son poste (`inscrire_au_poste`). La
#: somme des postes EST le coût du dossier ; l'écart éventuel se lit
#: (`depense_non_ventilee`) au lieu de se supposer nul (règle 1).
POSTE_RECHERCHE = "recherche_web"
POSTE_SOCLE = "socle"
POSTE_VERIFICATION_DU_SOCLE = "verification_du_socle"
POSTE_REPARTITION = "repartition_des_demandes"
POSTE_REDACTION = "redaction"
POSTE_TENTATIVE_REFUSEE = "tentatives_refusees"
POSTE_CHECK_DE_BLOC = "check_de_bloc"
POSTE_RETOUCHE = "retouche"
POSTE_COHERENCE = "coherence_entre_chapitres"
POSTE_COUVERTURE = "couverture_des_demandes"
POSTE_REPARATION_QA = "reparation_qa"
POSTE_AUTRE = "autre_controle"
#: Ce qui est dépensé pendant la relecture finale, sur son enveloppe : le même
#: poste, rangé à part. « La rédaction a-t-elle tenu sous son plafond ? » se
#: lit alors d'un coup d'œil.
PREFIXE_RELECTURE_FINALE = "relecture_finale/"


def inscrire_au_poste(job: GenerationJob, poste: str, montant: Decimal) -> None:
    """Ajoute `montant` au poste, dans la ventilation du dossier."""
    if montant <= 0:
        return
    cle = (
        PREFIXE_RELECTURE_FINALE + poste
        if _CORRECTION_EN_COURS.get() == str(job.id)
        else poste
    )
    with transaction.atomic():
        ligne = (
            GenerationJob.objects.select_for_update()
            .filter(pk=job.pk)
            .values_list("depenses_par_poste", flat=True)
            .first()
        )
        ventilation = dict(ligne) if isinstance(ligne, dict) else {}
        ventilation[cle] = str(_montant_lu(ventilation.get(cle)) + montant)
        GenerationJob.objects.filter(pk=job.pk).update(depenses_par_poste=ventilation)


def _montant_lu(valeur: object) -> Decimal:
    """Un montant de la ventilation, ou zéro s'il est illisible.

    La ventilation est un compte RENDU : une valeur abîmée ne doit pas faire
    tomber l'inscription d'un coût déjà facturé — dans la transaction d'un
    chapitre, elle annulerait le chapitre, qui serait réécrit et repayé. La
    valeur illisible repart de zéro, et l'écart se lit dans
    `depense_non_ventilee`.
    """
    try:
        montant = Decimal(str(valeur))
    except ArithmeticError:
        return Decimal("0")
    return montant if montant.is_finite() else Decimal("0")


def depense_non_ventilee(job: GenerationJob) -> Decimal:
    """Ce que le dossier a coûté et qu'aucun poste ne porte.

    Zéro pour un dossier produit depuis la ventilation. Le coût entier pour un
    dossier antérieur — dit tel quel, jamais présenté comme une ventilation
    vide.
    """
    ventilation = (
        GenerationJob.objects.filter(pk=job.pk)
        .values_list("depenses_par_poste", flat=True)
        .first()
    )
    if not isinstance(ventilation, dict):
        ventilation = {}
    ventile = sum((_montant_lu(v) for v in ventilation.values()), Decimal("0"))
    return current_job_cost_eur(job) - ventile


_CHAMPS_DE_COUT = (
    "cost_eur", "cost_perdu_eur", "input_tokens", "output_tokens",
    "cache_write_tokens", "cache_read_tokens", "updated_at",
)


def _ajouter_au_chapitre(
    chapter: ChapterGeneration,
    *,
    cout: Decimal = Decimal("0"),
    perdu: Decimal = Decimal("0"),
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_write_tokens: int = 0,
    cache_read_tokens: int = 0,
) -> None:
    """Ajoute au chapitre EN BASE, jamais à la copie que l'appelant tient.

    ## Le défaut, trouvé par le rapprochement des postes (19/12/2026)

    Les quatre fonctions d'inscription lisaient `chapter.cost_eur` sur
    l'instance reçue, ajoutaient, puis enregistraient. Une instance chargée
    AVANT qu'un autre appel n'inscrive un coût sur le même chapitre écrasait
    donc ce coût : le CHECK INITIAL, inscrit sur la fiche projet depuis une
    copie d'avant sa rédaction, effaçait du grand livre ce que la rédaction de
    la fiche venait de coûter. Le total du dossier — et le plafond avec lui —
    perdait de l'argent en route, sans erreur ni incident.

    L'addition se fait désormais dans la base (`F`), et la copie de l'appelant
    est rafraîchie : ce qu'il lira ensuite est ce qui est écrit.
    """
    ChapterGeneration.objects.filter(pk=chapter.pk).update(
        cost_eur=F("cost_eur") + cout,
        cost_perdu_eur=F("cost_perdu_eur") + perdu,
        input_tokens=F("input_tokens") + input_tokens,
        output_tokens=F("output_tokens") + output_tokens,
        cache_write_tokens=F("cache_write_tokens") + cache_write_tokens,
        cache_read_tokens=F("cache_read_tokens") + cache_read_tokens,
        updated_at=timezone.now(),
    )
    chapter.refresh_from_db(fields=list(_CHAMPS_DE_COUT))


def current_job_cost_eur(job: GenerationJob) -> Decimal:
    """Cout cumule reel du job, recalcule depuis les chapitres en base.

    Ne jamais lire job.total_cost_eur directement pour une decision en cours
    de generation : ce champ n'est mis a jour qu'en base (queryset.update),
    l'instance Python en memoire peut etre perimee au sein d'une meme boucle.

    **Inclut les tentatives PERDUES.** Anthropic les facture ; un total qui les
    ignore n'est pas le cout du dossier, c'est le cout de ce qu'on en a garde.
    Le plafond doit porter sur la facture, pas sur le resultat — sinon un
    dossier qui echoue beaucoup depasse son plafond sans que rien ne le dise,
    ce qui est exactement ce qui s'est produit sur `b561c2d6`.

    **Inclut le socle.** `etablir_socle` ajoutait son coût à `total_cost_eur`,
    puis le premier `record_chapter_cost` ÉCRASAIT ce total par la somme des
    seuls chapitres : le socle — le plus gros appel du dossier — sortait de la
    facture et du plafond dès le premier chapitre (relecture du 26/09/2026).
    """
    chapitres = sum(
        (item.cost_eur + item.cost_perdu_eur for item in job.chapters.all()),
        Decimal("0"),
    )
    socle = (
        SocleDonnees.objects.filter(job=job).values_list("cost_eur", flat=True).first()
    )
    return chapitres + (socle or Decimal("0"))


def record_tentative_perdue(
    *,
    chapter: ChapterGeneration,
    input_tokens: int,
    output_tokens: int,
    model: str | None = None,
) -> Decimal:
    """Enregistre le cout d'une tentative REFUSEE. Toujours cumulatif.

    Anthropic facture un appel dont la reponse est rejetee — schema invalide,
    troncature, refus de conformite — exactement comme un appel reussi. Ce cout
    n'etait compte nulle part : le chapitre 19 du dossier reel `b561c2d6` a
    consomme six appels de ce genre, tous absents du grand livre.

    ## Pourquoi un champ SEPARE et non un ajout a `cost_eur`

    Les deux chiffres repondent a deux questions differentes. `cost_eur` dit ce
    que le travail RETENU a coute — c'est lui qu'on compare au prix de vente.
    `cost_perdu_eur` dit ce que les reprises ont coute, et c'est la mesure qui
    dira si une consigne s'ameliore. Fondus dans un seul champ, on perdrait la
    seconde sans jamais s'en apercevoir.

    ## Le plafond, lui, porte sur la SOMME

    `enforce_budget` est appele ici aussi, sur le total des deux. Un dossier qui
    brulerait son budget en tentatives refusees doit s'arreter — c'est
    exactement le cas que l'ancien comptage laissait filer, puisqu'il ne voyait
    pas la depense.
    """
    if input_tokens <= 0 and output_tokens <= 0:
        return Decimal("0")

    perdu = estimate_call_cost_eur(input_tokens, output_tokens, model)
    _ajouter_au_chapitre(chapter, perdu=perdu)

    job = chapter.job
    inscrire_au_poste(job, POSTE_TENTATIVE_REFUSEE, perdu)
    total = current_job_cost_eur(job)
    GenerationJob.objects.filter(pk=job.pk).update(total_cost_eur=total)

    enforce_budget(job, current_total=total)
    return perdu


def record_chapter_cost(
    *,
    chapter: ChapterGeneration,
    input_tokens: int,
    output_tokens: int,
    model: str | None = None,
    cache_write_tokens: int = 0,
    cache_read_tokens: int = 0,
    enforce: bool = True,
    poste: str = POSTE_REDACTION,
) -> Decimal:
    """Enregistre le cout d'une passe de generation. **Cumulatif.**

    `enforce=False` : l'appelant tient une transaction ouverte et appliquera
    le plafond APRES l'avoir validee. Lever ici, DANS sa transaction, annulait
    le chapitre, son cout et l'incident d'un seul coup (voir
    `chapitres/services.enregistrer_chapitre`).

    Cette fonction ECRASAIT `chapter.cost_eur`. Une regeneration — CHECK de
    bloc, boucle de correction — repasse par `_generate_chapter`, donc par ici :
    la premiere tentative disparaissait du total alors qu'Anthropic l'avait bel
    et bien facturee.

    Consequence, et c'est le defaut qui compte : `enforce_budget` comparait la
    depense a un chiffre qui OUBLIE les reprises. Le plafond du dossier ne
    portait donc pas sur l'argent reellement depense, et il echouait en
    silence — ni erreur, ni incident, seulement un total sous-estime. Un
    dossier dont six chapitres sont regeneres pouvait depasser son plafond sans
    que rien ne le dise.

    On additionne desormais TOUJOURS, et en base (voir `_ajouter_au_chapitre`).
    L'effet visible est que certains dossiers atteindront leur plafond plus
    tot : non parce qu'ils coutent plus cher qu'avant, mais parce qu'on cesse
    de sous-compter.
    """
    cost = estimate_call_cost_eur(input_tokens, output_tokens, model)
    # Toujours une ADDITION, faite en base. Un chapitre neuf y vaut zéro : y
    # ajouter revient à poser. Les compteurs de cache suivent la même règle
    # que les jetons qu'ils accompagnent — les écrire en absolu ferait mentir
    # le taux de succès dès qu'un chapitre est repris.
    _ajouter_au_chapitre(
        chapter, cout=cost, input_tokens=input_tokens, output_tokens=output_tokens,
        cache_write_tokens=cache_write_tokens, cache_read_tokens=cache_read_tokens,
    )

    job = chapter.job
    inscrire_au_poste(job, poste, cost)
    total = current_job_cost_eur(job)
    GenerationJob.objects.filter(pk=job.pk).update(total_cost_eur=total)

    if enforce:
        enforce_budget(job, current_total=total)
    return cost


def record_additional_cost(
    *,
    chapter: ChapterGeneration,
    input_tokens: int,
    output_tokens: int,
    model: str | None = None,
    poste: str = POSTE_AUTRE,
) -> Decimal:
    """Ajoute au chapitre le cout d'appels IA supplementaires, ranges a leur poste.

    §4 cadrage (suivi des couts) : TOUS les appels Claude doivent etre
    comptabilises, y compris ceux de la passe QA post-generation qui
    n'etaient pas traces (audit juillet 2026 : cout dashboard sous-estime).
    N'applique PAS enforce_budget : la QA intervient sur un job deja DONE,
    la borne budgetaire de la QA est geree en amont (desactivation IA a 85%).
    """
    if input_tokens <= 0 and output_tokens <= 0:
        return Decimal("0")
    extra = estimate_call_cost_eur(input_tokens, output_tokens, model)
    _ajouter_au_chapitre(
        chapter, cout=extra, input_tokens=input_tokens, output_tokens=output_tokens,
    )

    job = chapter.job
    inscrire_au_poste(job, poste, extra)
    GenerationJob.objects.filter(pk=job.pk).update(
        total_cost_eur=current_job_cost_eur(job)
    )
    return extra


#: Une recherche de l'outil `web_search` de Claude : 10 $ les 1 000, convertis
#: au meme taux que `MODEL_PRICING_EUR` (0,90 EUR le dollar).
COUT_RECHERCHE_WEB_EUR = Decimal("0.009")


def record_recherche_web(
    job: GenerationJob,
    *,
    input_tokens: int,
    output_tokens: int,
    recherches: int,
    model: str | None = None,
) -> Decimal:
    """Inscrit au dossier le cout de la recherche web, quand elle est payante.

    La recherche precede l'ecriture : aucun chapitre n'a encore de cout. Elle
    est rattachee au PREMIER chapitre, parce que le total du dossier se calcule
    depuis les chapitres (`current_job_cost_eur`) — un cout range ailleurs
    serait un cout que le plafond ne voit pas.

    Pas de `enforce_budget` ici : quelques centimes, au lancement, ne doivent
    pas arreter un dossier qui n'a encore rien ecrit.
    """
    if input_tokens <= 0 and output_tokens <= 0 and recherches <= 0:
        return Decimal("0")
    premier = job.chapters.order_by("chapter_number").first()
    if premier is None:
        return Decimal("0")
    montant = estimate_call_cost_eur(input_tokens, output_tokens, model) + (
        COUT_RECHERCHE_WEB_EUR * recherches
    )
    _ajouter_au_chapitre(
        premier, cout=montant, input_tokens=input_tokens, output_tokens=output_tokens,
    )
    inscrire_au_poste(job, POSTE_RECHERCHE, montant)
    GenerationJob.objects.filter(pk=job.pk).update(
        total_cost_eur=current_job_cost_eur(job)
    )
    return montant


# Un mot francais coute ~1,6 token. La marge absorbe le balisage (tableaux
# HTML, titres) qui consomme des tokens sans etre du texte lisible.
_TOKENS_PAR_MOT = 1.6
_MARGE_BALISAGE = 1.45
# Plancher : en dessous, meme un texte court serait coupe en pleine phrase, et
# une troncature declenche un retry — donc coute plus cher que la place gagnee.
_PLANCHER_CIBLE_TOKENS = 900


def tokens_pour_cible(max_words: int) -> int:
    """Plafond de sortie derive de la cible editoriale, en tokens.

    Le prompt demandait deja de tenir un budget de mots, mais rien ne l'y
    obligeait : le modele disposait de 8 192 tokens par appel (~5 100 mots) et
    jusqu'a 3 appels enchaines par section. Une consigne sans contrainte
    physique est un voeu — le prevesionnel visait 2 800 mots et en a produit
    5 639.

    Ce plafond rend le depassement IMPOSSIBLE, au lieu de le deconseiller.
    Retourne 0 si aucune cible n'est definie (pas de contrainte).
    """
    if max_words <= 0:
        return 0
    return max(_PLANCHER_CIBLE_TOKENS, int(max_words * _TOKENS_PAR_MOT * _MARGE_BALISAGE))


def max_tokens_for_job(
    job: GenerationJob,
    *,
    default_max_tokens: int,
    call_count: int = 1,
    model: str | None = None,
    validation_retries: int = 0,
) -> int:
    """Max_tokens a utiliser pour le(s) prochain(s) appel(s) Claude du job.

    Le budget restant (budget_eur - cout_cumule - marge) est reparti sur la
    totalite des appels restants en pire cas (chaque appel consomme tout son
    max_tokens en sortie). Le resultat est toujours borne par _MIN_MAX_TOKENS
    en bas et default_max_tokens en haut.

    Calcul du nombre total de slots restants :
      - Ce chapitre : call_count sections × worst_case_calls_per_prompt
      - Autres chapitres en attente : (pending - 1) × 1 × worst_case_calls_per_prompt
        (on suppose conservativement qu'ils n'ont qu'une seule section chacun)

    Cette formule — vs l'ancienne (pending × call_count × worst_case) — evite
    de surpenaliser les chapitres decoupe en sections : seul LE chapitre courant
    voit son call_count reel ; les autres sont comptes a 1 section.

    ClaudeClient.complete() peut relancer jusqu'a _MAX_CONTINUATIONS appels
    supplementaires (worst_case_calls_per_prompt = k+1).
    Taux effectif reel par token = output_eur + k/2 × input_eur
    (la continuation renvoie l'output precedent en input).
    """
    total = current_job_cost_eur(job)
    if total < _SOFT_THROTTLE_THRESHOLD_EUR:
        return default_max_tokens

    input_eur, output_eur = _pricing(model)
    remaining = job.budget_eur - total - _HARD_CAP_SAFETY_MARGIN_EUR
    if remaining <= 0:
        return _MIN_MAX_TOKENS

    pending_chapters = max(
        1,
        job.chapters.filter(
            status__in=[ChapterStatus.PENDING, ChapterStatus.RUNNING]
        ).count(),
    )

    k = _MAX_CONTINUATIONS
    worst_case_calls_per_prompt = k + 1
    effective_rate = output_eur + Decimal(k) * input_eur / 2

    # Slots : sections du chapitre courant + 1 slot par chapitre restant.
    # `validation_retries` (audit F4) : chaque section peut etre regeneree en
    # cas de defaut bloquant, ce que la formule ignorait. Le budget etait donc
    # sous-provisionne sur les chapitres decoupes — les plus denses, donc les
    # plus sujets au retry. Le plafond strict ne surfacturait pas (il leve
    # CostBudgetExceededError), mais faisait ECHOUER le job : c'est le taux
    # d'aboutissement qui payait le retry non anticipe.
    attempts_per_call = 1 + max(validation_retries, 0)
    this_chapter_slots = max(call_count, 1) * worst_case_calls_per_prompt * attempts_per_call
    other_chapters_slots = (
        (pending_chapters - 1) * worst_case_calls_per_prompt * attempts_per_call
    )
    total_slots = this_chapter_slots + other_chapters_slots

    per_call_budget = remaining / max(total_slots, 1)

    # Reflexion adaptative : les tokens de reflexion sont factures au tarif
    # OUTPUT et `AnthropicClaudeClient.complete` releve max_tokens de la
    # provision pour que la place laissee au contenu reste celle demandee. Ce
    # cout est donc engage a chaque appel EN PLUS du contenu — il doit sortir du
    # budget par appel avant le calcul, sinon le throttle autorise des chapitres
    # qu'il ne peut pas payer et le job meurt sur CostBudgetExceededError vers
    # 90 %.
    #
    # En adaptatif, la depense reelle de reflexion n'est plus connue d'avance :
    # le modele la choisit. La provision reste donc une ESTIMATION — mais elle
    # n'est pas le seul garde-fou : `max_tokens` borne la reflexion et le texte
    # ensemble, et `enforce_budget` coupe net au depassement. Une provision trop
    # basse rogne le texte, elle ne laisse pas filer la facture.
    cout_reflexion = Decimal(_provision_reflexion()) * output_eur
    per_call_budget -= cout_reflexion
    if per_call_budget <= 0:
        return _MIN_MAX_TOKENS

    allowed = int(per_call_budget / effective_rate)
    return max(_MIN_MAX_TOKENS, min(default_max_tokens, allowed))


#: Ce qu'une generation ne doit JAMAIS depasser. **Decision de la cliente du
#: 08/08/2026**, qui remplace le plafond unique de 3,10 EUR arrete le 05/08 :
#: le prix d'un livrable depend de ce qu'il demande, et un plafond unique
#: rationnait l'etude de marche pour rien pendant qu'il laissait de l'air a
#: l'etude concurrentielle.
#:
#: C'EST LA SEULE TABLE. `services._BUDGET_EUR_BY_TYPE` la relit au lieu de la
#: recopier : deux tables aux memes nombres auraient diverge, et c'est
#: exactement ce que la regle 5 condamne.
#:
#: Le rythme et le plafond valent desormais LA MEME valeur, et ce n'est pas une
#: economie de ligne. `budget_eur` sert de denominateur au throttle : il
#: repartit le restant sur les appels a venir. Quand il depassait le plafond —
#: 4,00 contre 3,10 jusqu'a aujourd'hui — le throttle cadencait vers un montant
#: que le frein n'autorisait pas : il allouait genereusement, puis le dossier
#: etait coupe net avant la fin. Les egaliser supprime cette contradiction.
#:
#: Baisser ces nombres ne fait PAS baisser la depense : cela retrecit chaque
#: chapitre. Mesure le 05/08/2026 : sous 3,80 EUR, chaque appel d'une etude de
#: marche est deja borne au plancher. Confondre les deux revient a croire qu'on
#: plafonne une facture alors qu'on rabote un document.
#: L'etude de marche est passee de 6,00 a 8,00 le 08/08/2026, sur mesure et non
#: sur estimation : le dossier reel `b561c2d6` a ete COUPE par ce garde-fou a
#: 22 chapitres sur 23, pour 5,94 EUR. Le plafond a fonctionne — il a stoppe
#: net plutot que de depasser — mais il etait pose trop bas d'un chapitre.
#:
#: Ce chiffre de 5,94 n'est PAS le prix d'une etude de marche, et il ne faut pas
#: le lire ainsi : ce dossier a paye deux changements de regime en cours de
#: route (le controle de ressemblance rendu consultatif) et six appels tronques
#: sur le chapitre 19, avant que la borne de sortie ne soit corrigee. Une etude
#: produite d'un trait sous les regles actuelles coutera moins. Le prochain run
#: complet donnera ce chiffre-la, et c'est lui qu'il faudra inscrire ici.
#:
#: 8,00 laisse donc la marge d'un dossier difficile sans pretendre mesurer un
#: dossier normal.
#: RELEVES LE 13/08/2026, sur decision cliente et sur trois mesures reelles.
#:
#: Deux dossiers se sont arretes a UN chapitre de la fin, apres avoir engage le
#: cout de ce chapitre :
#:
#:   etude concurrentielle `1489271e` : 3,63 € > 3,50 €  (9 chapitres sur 10)
#:   business plan        `6efaf48b` : 5,58 € > 5,50 €  (21 sur 22)
#:   strategie            `d667fbb4` : 5,45 € sur 5,50 € (21 sur 21, au ras)
#:
#: Les plafonds dataient de livrables plus legers. Depuis, un socle porte douze
#: acteurs avec grille de notation, et trois passes de correction tournent
#: (12/08). Un plafond sous le cout reel ne protege de rien : il sacrifie le
#: DERNIER chapitre — celui qui conclut — apres avoir paye la tentative.
#:
#: Marge d'environ 15 % au-dessus du cout observe : assez pour les passes de
#: correction, pas assez pour qu'une derive passe inapercue. L'etude de marche
#: garde 8,00 € : la seule mesuree tres en dessous de sa borne (7,44 €).
#: DOUBLÉS LE 26/10/2026, avec le passage de la génération en Opus.
#:
#: Ces plafonds étaient calibrés sur `claude-sonnet-5` (2 $ / 10 $ par Mtok).
#: Opus 5.5 est facturé 4 $ / 20 $ : EXACTEMENT le double, sur l'entrée comme
#: sur la sortie. À jetons égaux, chaque dossier coûte donc deux fois plus.
#:
#: Relevé le 26/10/2026 sur les jobs terminés du tableau de bord de
#: production, c'est-à-dire sur des factures et non sur des estimations :
#:
#:   étude de marché      n=7   médian 7,30 €   max 7,72 €   (plafond 8,00)
#:   business plan        n=12  médian 5,65 €   max 7,93 €   (plafond 8,00)
#:   stratégie            n=12  médian 4,85 €   max 6,52 €   (plafond 6,50)
#:   étude concurrence    n=9   médian 2,26 €   max 3,16 €   (plafond 4,50)
#:
#: Doubler les plafonds reconduit la marge que la cliente avait validée — en
#: gros 15 % au-dessus du coût observé — au nouveau tarif. Les augmenter de
#: +5 € avait été envisagé : l'étude de marché serait passée à 13,00 € pour un
#: coût réel attendu d'environ 14,60 €, et aurait été coupée vers le 20e
#: chapitre sur 23, APRÈS avoir engagé la dépense. C'est le défaut que les
#: deux paragraphes ci-dessus racontent déjà deux fois ; on ne le refait pas.
#:
#: Ce que ces nombres ne disent pas : ils ne sont PAS une mesure d'Opus. Aucune
#: génération réelle n'a encore tourné à ce tarif. Ce sont des coûts Sonnet
#: mesurés, multipliés par un rapport de prix connu. Le premier dossier produit
#: en Opus donnera les vrais chiffres, et c'est EUX qu'il faudra inscrire ici.
#:
#: ## Pourquoi PLUS que le double
#:
#: Doubler les plafonds a d'abord été posé tel quel : 16 / 16 / 13 / 9. Le
#: contrôle `plafonds_sous_calibres`, écrit dans le même commit, l'a refusé sur
#: la stratégie — 13,00 € de plafond pour 13,04 € attendus. Un centime, et le
#: dernier chapitre avec.
#:
#: Ce refus a montré que les anciens plafonds n'avaient PAS la marge de 15 %
#: que leur commentaire annonce : l'étude de marché tenait 8,00 € pour 7,72 €
#: observés, soit 3 %, et le business plan 8,00 € pour 7,93 €, soit 0,9 %. Les
#: doubler aurait donc reconduit une marge d'un centime, pas une marge.
#:
#: Pire : le « max observé » est lui-même TRONQUÉ par l'ancien plafond. Un
#: dossier qui aurait coûté davantage a été coupé à 8,00 € et compte pour
#: 7,93 €. Le vrai maximum n'est pas connu — il est seulement minoré.
#:
#: Les plafonds portent donc 15 % au-dessus du coût attendu.
#:
#: ## Ce qu'un plafond plus haut change VRAIMENT sur la dépense
#:
#: Ce commentaire a d'abord affirmé qu'un relèvement « ne fait pas dépenser un
#: centime de plus ». C'est FAUX dans ce code, et la relecture du 26/10/2026
#: l'a montré : `services._BUDGET_EUR_BY_TYPE` est cette table, `budget_eur`
#: est écrit depuis elle à la création du dossier, et `max_tokens_for_job`
#: s'en sert comme DÉNOMINATEUR — `per_call_budget = (budget − dépensé −
#: marge) / appels restants`. Un budget plus large desserre donc le rythme :
#: chaque appel reçoit plus de jetons, les chapitres s'allongent jusqu'au
#: plafond de sortie, et la dépense réelle monte.
#:
#: Conséquence sur les chiffres ci-dessus : `COUT_OBSERVE_MAX_EUR` a été
#: mesuré SOUS l'ancien rythme. Multiplier par le rapport de tarif donne donc
#: un MINORANT, pas une prévision. Le premier dossier produit en Opus dira le
#: vrai coût, et c'est lui qu'il faudra inscrire ici.
#:
#: Ce desserrement est voulu — le commentaire de `claude.py` chiffre lui-même
#: l'étranglement de l'ancien rythme à « ~5111 jetons dès le 1er appel », et
#: des chapitres étranglés sont exactement ce que la cliente reproche au
#: livrable. Mais il se dit, au lieu de se présenter comme gratuit.
#: ## Retour aux plafonds d'avant Opus (02/11/2026)
#:
#: Décision de la cliente, après cinq études produites en Opus 5.5 : « il n'y
#: a pas eu de changement de résultats […] il faut revenir au prix précédent
#: […] complètement ». Mesuré : l'étude de marché coûtait 7,30 € de médiane en
#: Sonnet 5 ; en Opus, 14,95 €, 16,32 €, 17,83 € — plus du double, pour un
#: document qu'elle juge pas meilleur. Le modèle revient à `claude-sonnet-5`
#: (variable `EVKHA_ANTHROPIC_MODEL_ID` de Coolify) et les plafonds à leurs
#: valeurs du 25/10/2026 — sauf la stratégie, posée à 6,60 € au lieu de
#: 6,50 € : un dossier réel a coûté 6,52 € en Sonnet 5, et
#: `plafonds_sous_calibres` le couperait avant la fin.
#:
#: ## Relevés du montant qui n'était pas compté (19/12/2026)
#:
#: Décision de l'exploitant. Depuis `95e1bfb` le coût d'un dossier compte le
#: cache des appels structurés, la vérification du socle et le contrôle de
#: couverture. La DÉPENSE réelle n'a pas changé ; le compteur, si. Laisser les
#: plafonds tels quels aurait coupé chaque dossier plus tôt qu'avant, pour la
#: même facture. Chaque plafond monte donc de l'oubli mesuré sur son livrable
#: (médian, 26 dossiers) : étude de marché 9,50 → 10,00 €, business plan
#: 8,00 → 9,60 €, stratégie 6,60 → 7,20 €, concurrence 4,50 → 5,15 €.
#: `COUT_OBSERVE_MAX_EUR` reste mesuré à l'ANCIEN compteur : c'est un
#: minorant tant qu'un dossier réel n'a pas été lu au nouveau.
PLAFOND_PAR_LIVRABLE: dict[str, Decimal] = {
    DeliverableType.MARKET_STUDY:      Decimal("10.0000"),
    # Relevé de 8,00 à 9,50 € le 01/12/2026, sur décision de l'exploitant.
    #
    # Les DEUX études de marché lancées après le retour à Sonnet 5 ont été
    # coupées au plafond de 8,00 € à un chapitre de la fin : `5438a832`
    # (02/11, 8,19 €) et `b41aaad4` (30/11, 8,10 €, 22 chapitres sur 23). Il
    # leur manquait « Réponses essentielles au client » (~0,53 €), puis la
    # relecture. Le coût a monté depuis le 23/10 (6,70 € pour `dd30db73`) avec
    # les consignes ajoutées fin octobre : la fiche projet seule est passée de
    # 0,60 € à 0,96 €.
    #
    # Relevé de 6,50 à 8,00 € le 18/08/2026, sur décision de la cliente.
    #
    # Le business plan `256e63d8` s'est arrêté à 21 chapitres sur 22 : le
    # chapitre 02 n'a jamais été écrit, et le sommaire livré passe de « 01
    # Résumé exécutif » à « 03 Genèse du projet ». Le plafond n'a pas failli —
    # il a fait exactement son travail, au centime près. C'est sa VALEUR qui
    # était en dessous de ce que ce livrable coûte réellement.
    #
    # Un plafond trop bas ne fait pas économiser : il livre un document
    # amputé, déjà payé, que personne ne peut vendre. Le montant reste la
    # décision de la cliente et de personne d'autre — ce fichier ne fait que
    # l'appliquer.
    DeliverableType.BUSINESS_PLAN:     Decimal("9.6000"),
    DeliverableType.BUSINESS_STRATEGY: Decimal("7.2000"),
    DeliverableType.COMPETITOR_STUDY:  Decimal("5.1500"),
}

#: Le modèle sur lequel les plafonds ci-dessus ont été calibrés, et le coût le
#: plus élevé réellement observé par livrable à ce tarif.
#:
#: ## Pourquoi ces deux constantes existent
#:
#: L'historique de ce fichier est celui d'un plafond qui court après son coût :
#: relevé le 08/08, le 13/08, le 18/08, chaque fois APRÈS qu'un dossier réel se
#: soit fait couper à un chapitre de la fin. Chaque fois, la cause était la
#: même — le coût avait bougé, le plafond non — et chaque fois le défaut a été
#: découvert en payant un livrable amputé.
#:
#: Le 26/10/2026, le changement de modèle aurait rejoué ce film sur les quatre
#: livrables d'un coup, en silence : rien dans le code ne reliait un plafond au
#: tarif pour lequel il avait été posé. C'est la règle 4 — viser la CLASSE,
#: pas l'exemple. Les plafonds ne se contentent plus d'être des nombres : ils
#: déclarent sur quoi ils ont été mesurés, ce qui rend l'écart CALCULABLE.
COUT_OBSERVE_MAX_EUR: dict[str, Decimal] = {
    # 8,19 € : `5438a832`, coupé AVANT la fin — c'est un minorant, le coût
    # complet est plus haut (01/12/2026).
    DeliverableType.MARKET_STUDY:      Decimal("8.1900"),
    DeliverableType.BUSINESS_PLAN:     Decimal("7.9300"),
    DeliverableType.BUSINESS_STRATEGY: Decimal("6.5200"),
    DeliverableType.COMPETITOR_STUDY:  Decimal("3.1600"),
}
MODELE_DE_CALIBRAGE = "claude-sonnet-5"


def plafonds_sous_calibres(modele: str | None = None) -> list[str]:
    """Les livrables dont le plafond ne couvre plus le coût au tarif de `modele`.

    Rend une liste de motifs lisibles ; liste vide = tous les plafonds tiennent.

    Le coût attendu est le coût OBSERVÉ sur le modèle de calibrage, multiplié
    par le rapport des tarifs. Le rapport se prend sur la sortie : c'est elle
    qui domine la facture d'un livrable rédigé (dix fois le prix de l'entrée
    chez tous les modèles de la table).

    Un modèle inconnu de la table de tarifs se fait prêter le tarif le plus
    cher de sa famille par `_pricing` — donc ce contrôle le juge au pire, et ne
    peut pas rassurer à tort. C'est la règle 1 : quand on ne peut pas trancher,
    on échoue bruyamment plutôt que de se taire.
    """
    _, sortie_calibrage = _pricing(MODELE_DE_CALIBRAGE)
    _, sortie_actuelle = _pricing(modele)
    if sortie_calibrage <= 0:
        return []
    rapport = sortie_actuelle / sortie_calibrage
    motifs: list[str] = []
    for livrable, observe in COUT_OBSERVE_MAX_EUR.items():
        attendu = (observe * rapport).quantize(Decimal("0.01"))
        plafond = PLAFOND_PAR_LIVRABLE.get(livrable)
        if plafond is None or plafond >= attendu:
            continue
        motifs.append(
            f"{livrable} : plafond {plafond:.2f} € alors que le coût attendu "
            f"est {attendu:.2f} € (max observé {observe:.2f} € sur "
            f"{MODELE_DE_CALIBRAGE}, tarif × {rapport:.2f}). Le dossier sera "
            f"coupé avant la fin, après avoir engagé la dépense."
        )
    return motifs

#: Repli pour un type de livrable inconnu de la table — le plus BAS, jamais le
#: plus haut. Un livrable qu'on n'a pas budgete ne doit pas heriter du plafond
#: le plus genereux : il s'arretera tot, ouvrira un incident, et le manque se
#: verra. L'inverse depenserait en silence.
PLAFOND_REPLI_EUR = min(PLAFOND_PAR_LIVRABLE.values())

#: Ce que la CORRECTION FINALE peut dépenser en plus du plafond de rédaction.
#:
#: ## Le défaut, mesuré sur quatre dossiers de suite
#:
#: Rejeux `ea8270b1`, `43f32a49`, `3253093a` et `5b788e2e` du même brief
#: (11 et 12/12/2026) : 9,28 €, 9,75 €, 9,64 € et 9,57 € pour un plafond de
#: 9,50 €. Les quatre rapports de relecture finale disent la même chose —
#: `passes: 1`, `chapitres_reecrits: []`, « budget du dossier épuisé ». La
#: relecture sait corriger en trois passes et rejuger chaque bloc ; elle n'a
#: réécrit AUCUN chapitre, sur aucun des quatre, parce que la rédaction avait
#: déjà tout dépensé. Les quatre documents sont restés bloqués sur des notes
#: que personne n'a jamais tenté de lever.
#:
#: Un plafond unique met en concurrence écrire et corriger, et écrire passe
#: toujours d'abord. La correction a donc sa propre enveloppe, que la
#: rédaction ne peut pas entamer (`enveloppe_de_correction`).
#:
#: Étude de marché : 2,50 €, décision de l'exploitant du 12/12/2026. Les trois
#: autres livrables reçoivent la même proportion de leur plafond (26 %), en
#: attendant sa décision sur chacun.
ENVELOPPE_DE_CORRECTION: dict[str, Decimal] = {
    DeliverableType.MARKET_STUDY:      Decimal("2.5000"),
    DeliverableType.BUSINESS_PLAN:     Decimal("2.1000"),
    DeliverableType.BUSINESS_STRATEGY: Decimal("1.7500"),
    DeliverableType.COMPETITOR_STUDY:  Decimal("1.2000"),
}

#: Le dossier dont la correction finale est en cours, dans CE fil d'exécution.
_CORRECTION_EN_COURS: ContextVar[str | None] = ContextVar(
    "evkha_correction_finale_en_cours", default=None
)


@contextmanager
def enveloppe_de_correction(job: GenerationJob) -> Iterator[None]:
    """Ouvre l'enveloppe de correction de CE dossier, le temps du bloc.

    Hors de ce bloc, le plafond est celui de la rédaction : un chapitre écrit
    ou repris pendant la génération ne peut pas dépenser ce qui revient à la
    correction finale.
    """
    jeton = _CORRECTION_EN_COURS.set(str(job.id))
    try:
        yield
    finally:
        _CORRECTION_EN_COURS.reset(jeton)


def enveloppe_ouverte(job: GenerationJob) -> Decimal:
    """Ce que l'enveloppe ajoute au plafond MAINTENANT : zéro hors correction."""
    if _CORRECTION_EN_COURS.get() != str(job.id):
        return Decimal("0")
    return ENVELOPPE_DE_CORRECTION.get(str(job.deliverable_type), Decimal("0"))


def plafond_de_depense(job: GenerationJob) -> Decimal:
    """Le plus contraignant : le rythme du job, ou le plafond de son livrable.

    `EVKHA_PLAFOND_DEPENSE_EUR` reste un frein d'urgence GLOBAL, reglable sans
    redeploiement : pose, il s'applique a tous les livrables. C'est ce qu'on
    veut d'un frein — on le tire sans se demander quel type de dossier tourne.
    """
    # `str(...).strip()` et non `is not None` : le reglage vient de
    # l'environnement, ou « absent » s'ecrit chaine vide. Tester la non-nullite
    # laissait le frein serre en permanence sur sa valeur par defaut, et la
    # table par livrable n'etait jamais atteinte.
    surcharge = str(getattr(settings, "EVKHA_PLAFOND_DEPENSE_EUR", "") or "").strip()
    if surcharge:
        # Le frein d'urgence ne s'élargit pas : on le tire pour arrêter.
        return min(job.budget_eur, Decimal(surcharge))
    absolu = PLAFOND_PAR_LIVRABLE.get(str(job.deliverable_type), PLAFOND_REPLI_EUR)
    return min(job.budget_eur, absolu) + enveloppe_ouverte(job)


def budget_restant(job: GenerationJob) -> Decimal:
    """Ce qu'il reste a depenser sur ce dossier, plafond du livrable compris.

    Une seule source pour la question « peut-on encore payer une reecriture ? »
    (regle 5) : la relecture finale la pose autant que la boucle de correction,
    et deux expressions differentes du meme calcul auraient diverge.
    """
    return plafond_de_depense(job) - current_job_cost_eur(job)


#: Un chapitre type, quand aucun n'est encore écrit : ~25 000 jetons lus,
#: ~8 000 écrits. Mesuré sur ÉCLORE (29/09/2026) : 13 000 à 23 000 lus et
#: 4 000 à 6 500 écrits par chapitre — l'estimation est prise large.
_CHAPITRE_TYPE_TOKENS = (25_000, 8_000)
#: Un chapitre financier coûte plus que la moyenne des chapitres déjà écrits.
_MARGE_SUR_LE_CHAPITRE = Decimal("1.5")


def cout_estime_d_un_chapitre(job: GenerationJob) -> Decimal:
    """Ce qu'un chapitre de ce dossier coûtera, d'après ceux qui sont déjà écrits.

    Le chapitre 0 est écarté : il porte la recherche web, sans commune mesure
    avec un chapitre rédigé.
    """
    ecrits = list(
        job.chapters.filter(status=ChapterStatus.DONE, chapter_number__gt=0)
        .values_list("cost_eur", flat=True)
    )
    if ecrits:
        moyenne = sum(ecrits, Decimal("0")) / len(ecrits)
    else:
        moyenne = estimate_call_cost_eur(*_CHAPITRE_TYPE_TOKENS)
    return moyenne * _MARGE_SUR_LE_CHAPITRE


def reprise_financable(job: GenerationJob, *, reprises: int = 1) -> bool:
    """Une reprise se paie-t-elle sur le SURPLUS du budget ?

    `reprises` : le nombre de chapitres que la reprise réécrit. Un CHECK de
    bloc en réécrit jusqu'à trois d'un coup ; le compter pour un seul, c'est
    laisser passer une dépense trois fois plus grande que celle qu'on a jugée.

    Reprise ÉCLORE `bf98827c` (29/09/2026) : 32 reprises ont été payées sans
    que rien ne demande s'il resterait de quoi écrire la suite, et le plafond a
    coupé le dossier au chapitre 16 sur 22. Une reprise améliore un chapitre ;
    un chapitre manquant ampute le document. La seconde passe donc avant.

    Le surplus, c'est ce qui reste une fois réservé chaque chapitre encore à
    écrire (le chapitre en cours compris) ET la reprise elle-même. Sans
    surplus, l'essai en cours est déclaré DERNIER : le chapitre est accepté
    avec ses replis au lieu d'être réécrit, et le dossier va au bout sous son
    plafond.
    """
    a_ecrire = job.chapters.exclude(status=ChapterStatus.DONE).count()
    reserve = cout_estime_d_un_chapitre(job) * (a_ecrire + max(reprises, 1))
    return budget_restant(job) >= reserve


#: Ce qu'une retouche peut coûter : le chapitre relu, quelques phrases rendues.
MARGE_DE_RETOUCHE = Decimal("0.10")
#: Le rejeu d'un CHECK sur les chapitres entiers, second essai compris.
PROVISION_DU_REJEU = Decimal("0.20")
#: Ce que chaque chapitre encore à écrire coûtera EN PLUS de sa rédaction : le
#: CHECK du bloc qu'il ferme, rapporté au chapitre (un CHECK de 0,08 à 0,15 €
#: pour deux à trois chapitres). Sans cette part, une retouche acceptée au
#: milieu du dossier laissait de quoi écrire la suite mais pas de quoi la
#: faire relire, et le plafond tombait à un chapitre de la fin.
PROVISION_DE_CHECK_PAR_CHAPITRE = Decimal("0.05")


def retouche_financable(job: GenerationJob, *, retouches: int) -> bool:
    """Reste-t-il de quoi retoucher `retouches` chapitres et faire rejuger le bloc ?

    Une retouche est de la CORRECTION. Elle se paie donc, comme la relecture
    finale, sur ce qui revient à la correction : la part de l'enveloppe que
    `enveloppe_couvre_les_chapitres` accepte déjà de voir écrire les derniers
    chapitres. Corriger une phrase quand le défaut vient d'être constaté coûte
    quelques centimes ; le laisser ouvert jusqu'à la relecture finale fait
    réécrire le chapitre.

    Étude `a9a5b565` (18/12/2026) : au bloc A, après deux chapitres, la garde
    réservait les vingt chapitres restants sur le seul plafond de rédaction et
    refusait la retouche pour dix centimes. La note est restée ouverte.

    Les chapitres encore à écrire sont réservés à leur coût MOYEN, sans la
    marge de `reprise_financable`, qui couvre une réécriture.

    Ce qui MANQUE au plafond de rédaction est converti en chapitres, et c'est
    `enveloppe_couvre_les_chapitres` qui dit si l'enveloppe les écrira — la
    même question, posée par la même fonction, que celle que le dossier se
    posera quand le plafond tombera (règle 5). Deux calculs gageaient la même
    moitié d'enveloppe à deux prix : la retouche en admettait trois chapitres,
    le rattrapage n'en acceptait que deux, et le troisième rendait un dossier
    `failed` sans document — le scénario `f104f4d0`.
    """
    a_ecrire = job.chapters.exclude(status=ChapterStatus.DONE).count()
    moyenne = cout_estime_d_un_chapitre(job) / _MARGE_SUR_LE_CHAPITRE
    provision = MARGE_DE_RETOUCHE * max(retouches, 1) + PROVISION_DU_REJEU
    solde = budget_restant(job)
    if solde < provision:
        # Le plafond du moment ne se franchit pas : on ne dépense pas ce qu'on
        # n'a pas, même pour corriger.
        return False
    par_chapitre = moyenne + PROVISION_DE_CHECK_PAR_CHAPITRE
    manque = par_chapitre * a_ecrire + provision - solde
    if manque <= 0:
        return True
    if par_chapitre <= 0:
        return False
    hors_plafond = int((manque / par_chapitre).to_integral_value(rounding=ROUND_CEILING))
    # Un chapitre de marge : le manque est une ESTIMATION, tirée d'une moyenne.
    # Engager toute la capacité de rattrapage sur elle, c'est qu'un dixième
    # d'écart sur les chapitres restants rende un dossier sans document.
    return enveloppe_couvre_les_chapitres(job, hors_plafond + 1)


#: Ce que l'écriture des chapitres manquants peut prendre à l'enveloppe. Le
#: reste demeure à la correction, qui est sa raison d'être : une enveloppe
#: entièrement passée à écrire rendrait un document complet et jamais relu.
_PART_DE_L_ENVELOPPE_POUR_ECRIRE = Decimal("0.5")


def enveloppe_couvre_les_chapitres(job: GenerationJob, nombre: int) -> bool:
    """L'enveloppe de correction suffit-elle à écrire `nombre` chapitres ?

    Étude `f104f4d0` (12/12/2026) : 22 chapitres sur 23 écrits, le plafond de
    rédaction tombe, et le dossier finit `failed` — 9,69 € dépensés, aucun
    document. La relecture finale sait pourtant écrire un chapitre manquant
    (`controle_final._refaire_les_chapitres_manquants`), sur son enveloppe.
    Elle n'était jamais atteinte : un dossier `failed` ne se relit pas.

    La borne est une part de l'enveloppe du livrable, et rien de plus : au-delà,
    le dossier s'arrête comme avant. Un document auquel il manque la moitié
    de ses chapitres n'est pas « presque fini », et l'enveloppe ne l'écrirait
    pas.
    """
    if nombre <= 0:
        return False
    enveloppe = ENVELOPPE_DE_CORRECTION.get(str(job.deliverable_type), Decimal("0"))
    # Jamais moins qu'un chapitre type : une moyenne tirée de chapitres peu
    # coûteux ferait passer n'importe quel nombre de chapitres pour finançable.
    par_chapitre = max(
        cout_estime_d_un_chapitre(job),
        estimate_call_cost_eur(*_CHAPITRE_TYPE_TOKENS) * _MARGE_SUR_LE_CHAPITRE,
    )
    return par_chapitre * nombre <= enveloppe * _PART_DE_L_ENVELOPPE_POUR_ECRIRE


def enforce_budget(job: GenerationJob, *, current_total: Decimal | None = None) -> None:
    """Arret immediat des que la depense passe le plafond. STRICT, SANS TOLERANCE.

    Le chapitre qui a declenche le depassement est deja sauvegarde (le cout a ete
    engage cote Anthropic) mais aucun chapitre suivant ne demarre.

    Le plafond n'est plus `budget_eur` seul : c'est le plus contraignant du
    rythme du job et du plafond commercial (voir `PLAFOND_DEPENSE_EUR`).
    """
    total = current_total if current_total is not None else job.total_cost_eur
    if total <= plafond_de_depense(job):
        return

    # Un seul incident par job — pas de spam.
    if not OperationalIncident.objects.filter(
        title__startswith="Budget IA depasse",
        job=job,
    ).exists():
        OperationalIncident.objects.create(
            title=f"Budget IA depasse pour le job {job.id}",
            severity=IncidentSeverity.HIGH,
            job=job,
            order=job.order,
            details={
                "total_cost_eur": str(total),
                "budget_eur": str(job.budget_eur),
                "plafond_depense_eur": str(plafond_de_depense(job)),
            },
        )

    msg = (
        f"Plafond de depense atteint : {total} EUR > "
        f"{plafond_de_depense(job)} EUR (job {job.id}). "
        "Generation stoppee immediatement."
    )
    raise CostBudgetExceededError(msg)

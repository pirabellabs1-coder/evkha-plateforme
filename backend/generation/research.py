"""Collecte du brief de recherche web (ancrage anti-hallucination, §6 cadrage).

Au démarrage d'un job, on lance des requêtes ciblées, dérivées d'AXES d'analyse
(technique inspirée de STORM, Stanford : le questionnement multi-perspectives
donne un brief plus large et plus profond qu'une poignée d'axes génériques). On
stocke les VRAIS résultats sur le job. Ce brief est réinjecté dans le contexte
des chapitres : les chiffres s'appuient sur des sources réelles et datées, et la
section Sources liste de vraies URLs au lieu d'en inventer.

Coût maîtrisé : la recherche est faite UNE fois par job (pas par chapitre) et le
fournisseur par défaut est GRATUIT (DuckDuckGo). AUCUN appel LLM ici : les axes
sont curés, pas générés. En mode stub (défaut), aucun réseau : le brief reste
vide et le pipeline fonctionne comme avant.

## Ce que la version précédente produisait, mesuré

Sept requêtes, quatre résultats chacune : **vingt-huit extraits au maximum**,
collectés une fois, puis **le même bloc injecté dans les vingt-et-un
chapitres**. Le chapitre 6, sur la réglementation, recevait exactement les
extraits du chapitre 11, sur les personas.

Deux conséquences, toutes deux visibles sur le premier livrable réel :

1. Le manuel EM exige « 35 à 60 sources distinctes » réparties en six familles.
   Le plafond était à vingt-huit avant dédoublonnage — la cible était hors
   d'atteinte par construction, quelle que soit la qualité de la rédaction.
2. Vingt-et-un chapitres nourris des mêmes vingt-huit paragraphes n'ont rien de
   neuf à dire à partir du troisième. C'est l'explication mécanique des redites
   relevées par la cliente : ce n'est pas le modèle qui se répète, c'est la
   matière qui manque.

Les axes portent donc désormais les CHAPITRES qu'ils servent, et le contexte
n'injecte que ce qui concerne le chapitre en cours (voir `context.py`).

## Pourquoi les échecs de requête sont comptés

`ddgs` limite le débit et lève. L'ancienne boucle faisait `continue` en silence :
un brief de six sources sur soixante avait exactement la même apparence qu'un
brief complet. On enregistre donc le nombre de requêtes tombées dans l'en-tête
du brief — un brief amputé doit se voir (règle 1).
"""
from __future__ import annotations

import html
import logging
import re
import time
from dataclasses import dataclass, field

from django.utils import timezone

from catalog.models import DeliverableType
from integrations.search import (
    SearchResult,
    StubWebSearchClient,
    WebSearchClient,
    get_search_client,
)

_log = logging.getLogger(__name__)

#: Résultats demandés par requête. Cinq plutôt que quatre : après
#: dédoublonnage inter-requêtes, le rendement réel tourne autour de trois.
_RESULTS_PER_QUERY = 5

#: Score minimal pour retenir un résultat (Tavily uniquement ; DuckDuckGo
#: renvoie score=0, jamais filtré).
_MIN_SCORE = 0.4

#: Pause entre deux requêtes. DuckDuckGo est gratuit et sans clé, mais il
#: limite le débit : enchaîner vingt requêtes sans respirer fait tomber la
#: moitié d'entre elles. Une seconde suffit en pratique, et vingt secondes de
#: plus sur un job qui dure des minutes ne se remarquent pas.
_PAUSE_ENTRE_REQUETES_S = 1.0

#: Plafond de sécurité, pas une cible. Il borne le temps passé si un jour
#: quelqu'un déclare cinquante axes ; la cible réelle est le nombre d'axes du
#: livrable.
_MAX_QUERIES = 24


@dataclass(frozen=True)
class Axe:
    """Un angle de recherche, et les chapitres qu'il nourrit.

    `chapitres` vide signifie « tous » : c'est le cas des axes de fondation
    (taille du marché, croissance), qui servent partout parce que tout le
    document y revient.
    """

    cle: str
    requete: str
    chapitres: tuple[int, ...] = field(default_factory=tuple)


# ── Axes communs à tous les livrables ────────────────────────────────────────
#
# Ils décrivent le marché lui-même. Aucun chapitre n'est déclaré : ces sources
# valent pour l'ensemble du document.
_AXES_COMMUNS: tuple[Axe, ...] = (
    Axe("taille_marche", "taille du marché chiffres"),
    Axe("croissance", "taux de croissance TCAC prévisions"),
    Axe("segments", "segments de clientèle besoins comportement d'achat"),
    # « Nouvelle » et « entrée en vigueur », ajoutés le 03/11/2026. Retour de la
    # cliente sur `a6947890` : « depuis juin 2026 ils ont mis en place de
    # nouvelles normes, et l'étude n'en parle pas du tout ». L'indice d'année
    # datait déjà la requête, mais elle cherchait LE CADRE, pas CE QUI CHANGE :
    # un moteur rend d'abord la page de synthèse, rarement le texte du mois.
    # Même nombre de requêtes : l'étude de marché est à son plafond.
    Axe("reglementation", "nouvelle réglementation normes entrée en vigueur cadre légal"),
    Axe("tendances", "tendances récentes innovation"),
)


# ── Axes propres à l'étude de marché ─────────────────────────────────────────
#
# Un axe par bloc du manuel (§6, pp. 11-31), plus les familles de sources qu'il
# réclame nommément : statistiques publiques, organismes officiels, institutions
# internationales, fédérations professionnelles, observatoires, travaux
# académiques et cabinets reconnus.
#
# Les numéros de chapitre suivent `blueprints.MARKET_STUDY_CHAPTERS`. Le
# chapitre 21 n'apparaît nulle part : il recense TOUTES les sources, et reçoit
# donc le brief entier.
_AXES_ETUDE_DE_MARCHE: tuple[Axe, ...] = (
    # Bloc A — fondations chiffrées (ch. 1-2)
    Axe("marche_mondial", "marché mondial taille valeur milliards", (1,)),
    Axe("marche_national", "marché national chiffre d'affaires statistiques", (1, 2)),
    Axe("donnees_locales", "population revenus densité données locales INSEE", (2, 17)),
    # Bloc B — segmentation (ch. 3)
    Axe("typologie_clients", "typologie clientèle profils dépense moyenne", (3, 10, 11)),
    # Bloc C — présent et futur (ch. 4-5)
    Axe("barrieres_entree", "barrières à l'entrée coûts de démarrage secteur", (4,)),
    Axe("opportunites_2030", "opportunités croissance secteur 2026 2030", (5, 8)),
    # Bloc D — réglementation (ch. 6)
    Axe("licences", "licence agrément autorisation obligations légales activité", (6,)),
    # Les BARRIÈRES COMMERCIALES, ajoutées le 26/10/2026.
    #
    # Retour de la cliente sur une étude à l'export : « les différends
    # commerciaux en cours sur le produit ou le pays — antidumping, enquêtes —
    # ne sont pas mentionnés, alors qu'ils touchent directement l'offre du
    # client ».
    #
    # L'axe `reglementation` cherche le cadre légal du pays ; il ne cherche
    # pas ce qui se passe À LA FRONTIÈRE. Un droit antidumping ou un quota
    # décide de la faisabilité d'un projet avant toute tendance de
    # consommation, et aucune requête ne pouvait le ramener.
    #
    # Une requête de plus par étude, y compris pour un projet qui ne vend que
    # chez lui : le tri des résultats écartera ce qui ne s'applique pas, et le
    # coût d'une recherche est sans commune mesure avec celui d'une étude qui
    # ignore un droit de douane.
    Axe(
        "barrieres_commerciales",
        "droits de douane antidumping restriction importation quota "
        "réglementation e-commerce transfrontalier",
        (4, 6, 12),
    ),
    Axe("fiscalite", "fiscalité TVA charges statut juridique activité", (6,)),
    # Bloc E — horizons (ch. 7-8)
    Axe("tendances_2026", "tendances 2026 2027 évolution des usages", (7,)),
    Axe("prospective", "prospective scénarios secteur horizon 2030", (8,)),
    # Bloc F — chiffres, clients, usages (ch. 9-11)
    Axe("prix_pratiques", "prix moyen tarifs pratiqués fourchette", (9, 10, 16)),
    Axe("frequence_achat", "fréquence d'achat panier moyen habitudes consommateurs", (10, 11)),
    # Bloc G — risques et viabilité (ch. 12-14)
    Axe("risques_secteur", "risques défaillances entreprises secteur", (12, 13)),
    Axe("rentabilite", "marge rentabilité taux de survie entreprises secteur", (14,)),
    # Bloc H — offre, demande, géographie (ch. 15-17)
    Axe("offre_existante", "nombre d'établissements densité de l'offre", (16, 17)),
    Axe("acteurs", "principaux acteurs parts de marché", (16,)),
    # Familles de sources exigées par le manuel, tous chapitres
    Axe("federation", "fédération professionnelle syndicat rapport annuel secteur"),
    Axe("observatoire", "observatoire étude sectorielle rapport"),
)


# ── Axes du business plan ────────────────────────────────────────────────────
#
# Cibles par chapitre, sur le modèle des dix-huit axes EM. Les trois axes non
# ciblés d'avant arrosaient les vingt-deux chapitres des mêmes extraits — la
# cause mécanique des redites, mesurée sur l'EM avant son propre ciblage.
# Numéros : `blueprints`, section business plan (6 marché, 7 concurrence,
# 8 offre, 9 modèle, 10-11 commercial, 12 organisation, 13 juridique,
# 14 investissements, 15 financement, 16 prévisionnel, 17 risques, 18 salaires).
_AXES_BUSINESS_PLAN: tuple[Axe, ...] = (
    Axe("marche_national", "marché national taille croissance statistiques", (6,)),
    Axe("typologie_clients", "typologie clientèle profils dépense moyenne", (6, 10)),
    Axe("concurrents", "principaux concurrents positionnement parts de marché", (7,)),
    Axe("prix_pratiques", "prix moyen tarifs pratiqués fourchette secteur", (8, 9, 16)),
    Axe("modeles_economiques", "modèle économique marges structure de coûts secteur", (9, 16)),
    Axe("canaux_acquisition", "canaux de vente marketing coût d'acquisition", (10, 11)),
    Axe("charges_salariales", "salaires charges sociales conventions collectives",
        (12, 16, 18)),
    Axe("statut_reglementation", "statut juridique obligations réglementaires activité", (13,)),
    Axe("couts_demarrage", "coûts d'investissement démarrage équipement local", (14,)),
    Axe("aides_subventions", "aides subventions dispositifs création d'entreprise", (15,)),
    Axe("conditions_bancaires", "conditions emprunt bancaire taux apport exigé création", (15,)),
    Axe("ratios_sectoriels", "ratios financiers rentabilité marge EBE secteur", (16, 17)),
    Axe("risques_secteur", "risques défaillances taux de survie entreprises secteur", (17,)),
    # Familles de sources exigées par le manuel, tous chapitres.
    Axe("federation", "fédération professionnelle syndicat rapport annuel secteur"),
    Axe("observatoire", "observatoire étude sectorielle rapport"),
)

# ── Axes de la stratégie ─────────────────────────────────────────────────────
# Numéros : 2 lecture du projet, 3 positionnement actuel, 5 fragilités,
# 6 enjeux, 7 verticales, 8 différenciation, 10-11 offre et gamme,
# 12-13 canaux, 14 économie du modèle, 15 arbitrages, 16 pilotage.
_AXES_STRATEGIE: tuple[Axe, ...] = (
    Axe("tendances_marche", "tendances marché évolution demande secteur", (2, 6)),
    Axe("positionnement_acteurs", "positionnement des acteurs niveaux de gamme", (3, 8)),
    Axe("attentes_clients", "attentes clients critères de choix segments", (7, 8)),
    Axe("pricing_gamme", "prix premium montée en gamme valeur perçue secteur", (10, 11)),
    Axe("canaux_efficaces", "canaux d'acquisition efficacité conversion secteur", (12, 13)),
    Axe("couts_acquisition", "coût d'acquisition client benchmarks marketing", (12, 13, 14)),
    Axe("modeles_rentables", "modèles économiques rentables marges récurrence", (14,)),
    Axe("indicateurs_pilotage", "indicateurs de pilotage KPI tableaux de bord métier", (16,)),
    Axe("risques_barrieres", "risques barrières à l'entrée dépendances secteur", (5, 15)),
    Axe("federation", "fédération professionnelle syndicat rapport annuel secteur"),
    Axe("observatoire", "observatoire étude sectorielle rapport"),
)

_AXES_PAR_TYPE: dict[str, tuple[Axe, ...]] = {
    DeliverableType.MARKET_STUDY: _AXES_ETUDE_DE_MARCHE,
    DeliverableType.COMPETITOR_STUDY: (
        Axe("concurrents", "principaux concurrents directs et indirects", (1, 2)),
        Axe("positionnement", "positionnement prix et offres des acteurs", (2, 4, 5)),
        Axe("reputation", "avis clients réputation des acteurs", (3, 7)),
        Axe("tarifs_publies", "tarifs prix publiés grille tarifaire catalogue", (2, 3, 4)),
        Axe("avis_notes", "avis Google Trustpilot note moyenne témoignages clients nombre", (3, 7)),
        Axe("parts_marche", "parts de marché chiffre d'affaires revenus effectifs", (5, 6)),
        Axe(
            "forces_faiblesses",
            "forces faiblesses avantages concurrentiels différenciation",
            (3, 4, 7),
        ),
        Axe("presence_digitale", "site web réseaux sociaux présence en ligne e-commerce", (1, 3)),
    ),
    DeliverableType.BUSINESS_PLAN: _AXES_BUSINESS_PLAN,
    DeliverableType.BUSINESS_STRATEGY: _AXES_STRATEGIE,
}


#: Marqueur de section dans le brief. `chapitres.runner` et `context.py` s'en
#: servent pour ne réinjecter que les sections utiles au chapitre en cours. Le
#: format est lu par une regex : le modifier des deux côtés, ou pas du tout
#: (règle 5).
PREFIXE_SECTION = "### AXE "


def axes_pour(deliverable_type: str) -> list[Axe]:
    """Axes du livrable, spécifiques d'abord, puis communs, dédupliqués."""
    ordonnes = [*_AXES_PAR_TYPE.get(deliverable_type, ()), *_AXES_COMMUNS]
    vus: set[str] = set()
    retenus: list[Axe] = []
    for axe in ordonnes:
        if axe.cle not in vus:
            vus.add(axe.cle)
            retenus.append(axe)
    if len(retenus) > _MAX_QUERIES:
        # Les axes COMMUNS sont en queue : une troncature silencieuse ôterait
        # d'abord la matière que TOUS les chapitres reçoivent, et les chapitres
        # de synthèse se retrouveraient sans rien. On le dit (règle 1) ; un test
        # garde l'invariant à la déclaration.
        _log.warning(
            "%s déclare %s axes pour un plafond de %s : %s ne seront pas cherchés.",
            deliverable_type, len(retenus), _MAX_QUERIES,
            [a.cle for a in retenus[_MAX_QUERIES:]],
        )
    return retenus[:_MAX_QUERIES]


def _recency_hint() -> str:
    """Indice d'année. Le manuel exige de privilégier 2024-2026 pour décrire la
    situation actuelle, et la dernière année réellement disponible sinon."""
    year = timezone.now().year
    return f"{year - 1} {year}"


def build_queries(variables: dict[str, object]) -> list[str]:
    """Requêtes du job, dans l'ordre des axes.

    Conservée pour l'appelant historique et les tests : c'est la projection
    textuelle de `axes_et_requetes`.
    """
    return [requete for _, requete in axes_et_requetes(variables)]


def axes_et_requetes(variables: dict[str, object]) -> list[tuple[Axe, str]]:
    """Chaque axe avec la requête qu'il produit pour ce projet."""
    secteur = str(variables.get("SECTEUR", "")).strip()
    pays = str(variables.get("PAYS", "")).strip()
    if not secteur:
        return []

    zone = f"{secteur} {pays}".strip()
    recency = _recency_hint()
    couples: list[tuple[Axe, str]] = []
    vues: set[str] = set()
    for axe in axes_pour(str(variables.get("DELIVERABLE_TYPE", ""))):
        requete = f"{zone} {axe.requete} {recency}".strip()
        cle = requete.lower()
        if cle not in vues:
            vues.add(cle)
            couples.append((axe, requete))
    return couples


# ── Ce que le client NOMME se cherche nommément ────────────────────────────
#
# Bêta-testeur, 11/12/2026 (étude de marché `8d7c66a6`, notée 4/10) : son brief
# nommait dix-sept acteurs et quatre pays. Les axes ci-dessus cherchent le
# SECTEUR ; aucun ne cherchait LexisNexis, Lovdata ou la Suède. Dix acteurs sur
# dix-sept n'apparaissent nulle part dans le document, et aucune consigne de
# rédaction ne peut faire écrire ce que personne n'a cherché.

#: Plafonds : une requête coûte une dizaine de secondes et une recherche
#: facturée. Au-delà, les premiers nommés sont cherchés et l'en-tête le dit.
_MAX_ACTEURS = 20
_MAX_LIEUX = 6

#: Les réponses du questionnaire où le client nomme des acteurs ou des lieux.
_CHAMPS_DE_LA_DEMANDE = (
    "CONCURRENTS", "PAYS", "ZONE", "ZONE_CIBLE", "PROJET",
    "DEMANDES_SPECIFIQUES", "RESULTATS_ATTENDUS", "ELEMENTS_A_RETENIR",
)

#: Les axes dont les chapitres traitent des acteurs, puis des territoires.
_AXES_DES_ACTEURS = ("acteurs", "concurrents")
_AXES_DES_LIEUX = ("marche_national", "donnees_locales")

ENTETE_ACTEURS = "ACTEURS QUE LE CLIENT NOMME"
ENTETE_LIEUX = "PAYS ET ZONES QUE LE CLIENT NOMME"

# ── La fiche du besoin : UNE lecture de la demande, pour tout le dossier ────
#
# Décision de l'exploitant, 12/12/2026, après quatre rejeux bloqués du même
# brief : chaque chapitre et chaque relecteur relisait la demande à sa façon —
# l'un y voyait un projet à lancer, l'autre une lecture de marché —, et le
# relecteur reprochait au rédacteur une interprétation qu'aucun des deux ne
# tenait d'une source commune. La demande est donc lue UNE fois, et cette
# lecture est ce dont tout le monde part (règle 5 : une seule source).
ENTETE_BESOIN = "BESOIN DU CLIENT"
ENTETE_NATURE = "Nature de la demande"
ENTETE_DEMANDES = "Ce qu'il demande, dans ses mots"
ENTETE_NON_FOURNI = "Ce que sa demande ne donne pas"

_NATURES = {
    "lecture": (
        "une LECTURE DE MARCHÉ. Le client n'annonce aucun projet à lui : ne "
        "lui prête ni produit, ni lancement, ni objectif, ni calendrier. Tout "
        "chiffre d'affaires visé est un repère illustratif pour un nouvel "
        "entrant, jamais « l'objectif », et aucune décision ne s'y adosse"
    ),
    "projet": (
        "un PROJET que le client porte. L'étude sert ce projet : ce qu'il en "
        "dit (offre, prix, cible, objectifs) vient de lui et se reprend tel quel"
    ),
}
#: Liste FERMÉE : le lecteur coche, il n'invente pas un manque.
_NON_FOURNI_ADMIS = ("offre", "prix", "objectif chiffré", "date de lancement", "budget")
_MAX_DEMANDES = 8
_MAX_SIGNES_PAR_DEMANDE = 240


@dataclass(frozen=True)
class ElementsNommes:
    """Ce que la demande dit, chaque élément RETROUVÉ dans son texte."""

    acteurs: tuple[str, ...] = ()
    lieux: tuple[str, ...] = ()
    #: `lecture`, `projet`, ou vide quand le lecteur ne tranche pas.
    nature: str = ""
    #: Ses demandes, COPIÉES : une reformulation ne se retrouve pas, et tombe.
    demandes: tuple[str, ...] = ()
    non_fourni: tuple[str, ...] = ()


def _plat(texte: str) -> str:
    from .geography import _strip_accents  # noqa: PLC0415

    return re.sub(r"[\s '’]+", " ", _strip_accents(texte).lower()).strip()


def texte_de_la_demande(variables: dict[str, object]) -> str:
    return "\n".join(
        f"{champ} : {str(variables[champ]).strip()}"
        for champ in _CHAMPS_DE_LA_DEMANDE
        if str(variables.get(champ, "") or "").strip()
    )


def elements_nommes(
    variables: dict[str, object], client: object
) -> ElementsNommes | None:
    """Les acteurs et lieux nommés, ou `None` si ce fournisseur ne sait pas lire.

    Un nom que le lecteur ne retrouve pas dans la demande est écarté : la
    lecture est faite par un modèle, et un acteur qu'il aurait ajouté de
    lui-même deviendrait une exigence que le client n'a jamais posée (règle 2).
    """
    lire = getattr(client, "elements_nommes", None)
    if lire is None:
        return None
    texte = texte_de_la_demande(variables)
    if not texte:
        return ElementsNommes()
    brut = lire(texte)
    reference = _plat(texte)

    def retenus(cle: str, plafond: int) -> tuple[str, ...]:
        vus: set[str] = set()
        gardes: list[str] = []
        valeurs = brut.get(cle) if isinstance(brut, dict) else None
        for valeur in valeurs if isinstance(valeurs, list) else []:
            nom = str(valeur).strip()
            cle_plate = _plat(nom)
            if len(cle_plate) < 2 or cle_plate in vus or cle_plate not in reference:
                continue
            vus.add(cle_plate)
            gardes.append(nom)
        return tuple(gardes[:plafond])

    brut_sur = brut if isinstance(brut, dict) else {}
    nature = str(brut_sur.get("nature", "")).strip().lower()
    manques = brut_sur.get("non_fourni")
    return ElementsNommes(
        acteurs=retenus("acteurs", _MAX_ACTEURS), lieux=retenus("lieux", _MAX_LIEUX),
        nature=nature if nature in _NATURES else "",
        demandes=tuple(
            d for d in retenus("demandes", _MAX_DEMANDES)
            if len(d) <= _MAX_SIGNES_PAR_DEMANDE
        ),
        non_fourni=tuple(
            m for m in _NON_FOURNI_ADMIS
            if isinstance(manques, list) and m in {str(x).strip().lower() for x in manques}
        ),
    )


def _chapitres_des_axes(deliverable_type: str, cles: tuple[str, ...]) -> tuple[int, ...]:
    """Les chapitres que servent ces axes ; vide = tous, comme pour `Axe`."""
    numeros: set[int] = set()
    for axe in axes_pour(deliverable_type):
        if axe.cle in cles:
            if not axe.chapitres:
                return ()
            numeros.update(axe.chapitres)
    return tuple(sorted(numeros))


def _cle_d_axe(prefixe: str, nom: str) -> str:
    return f"{prefixe}_" + (re.sub(r"[^a-z0-9]+", "_", _plat(nom)).strip("_") or "x")


def requetes_des_elements_nommes(
    nommes: ElementsNommes, variables: dict[str, object]
) -> list[tuple[Axe, str]]:
    """Une requête par acteur et par lieu nommé, après celles des axes."""
    secteur = str(variables.get("SECTEUR", "")).strip()
    pays = _plat(str(variables.get("PAYS", "")))
    type_livrable = str(variables.get("DELIVERABLE_TYPE", ""))
    recency = _recency_hint()
    chapitres_acteurs = _chapitres_des_axes(type_livrable, _AXES_DES_ACTEURS)
    chapitres_lieux = _chapitres_des_axes(type_livrable, _AXES_DES_LIEUX)
    couples: list[tuple[Axe, str]] = []
    for acteur in nommes.acteurs:
        requete = f"{acteur} {secteur} chiffre d'affaires clients offre {recency}"
        couples.append(
            (Axe(_cle_d_axe("acteur", acteur), requete, chapitres_acteurs), requete)
        )
    for lieu in nommes.lieux:
        if _plat(lieu) == pays:
            # Le pays de l'étude est déjà celui de TOUTES les requêtes d'axe.
            continue
        requete = f"{secteur} {lieu} taille du marché principaux acteurs {recency}"
        couples.append(
            (Axe(_cle_d_axe("lieu", lieu), requete, chapitres_lieux), requete)
        )
    return couples


_LIGNES_DE_LA_FICHE = (
    ENTETE_BESOIN, ENTETE_NATURE, ENTETE_DEMANDES, ENTETE_NON_FOURNI,
    ENTETE_ACTEURS, ENTETE_LIEUX,
)


def lignes_nommees_du_brief(brief: str) -> str:
    """La fiche du besoin telle que le brief stocké la porte, ou rien.

    Lue dans l'en-tête seulement : un extrait de source qui commencerait par
    les mêmes mots n'est pas la fiche (règle 2).
    """
    tete = (brief or "").partition(PREFIXE_SECTION)[0]
    return "\n".join(
        ligne.strip() for ligne in tete.splitlines()
        if ligne.startswith(_LIGNES_DE_LA_FICHE)
    )


def _lignes_des_elements_nommes(nommes: ElementsNommes | None, lecture_tombee: bool) -> str:
    """Ce que TOUT chapitre lit en tête du brief : la liste à honorer."""
    if lecture_tombee:
        return (
            "La liste des acteurs et lieux nommés par le client n'a pas pu être "
            "établie : relis toi-même sa demande, et traite chacun.\n"
        )
    if nommes is None:
        return ""
    lignes = ""
    if nommes.nature or nommes.demandes or nommes.non_fourni:
        lignes += (
            f"{ENTETE_BESOIN} — fiche unique, lue par chaque chapitre et par "
            "chaque relecteur. Elle prime sur toute autre lecture de la demande.\n"
        )
    if nommes.nature:
        lignes += f"{ENTETE_NATURE} : {_NATURES[nommes.nature]}.\n"
    if nommes.demandes:
        lignes += (
            f"{ENTETE_DEMANDES} — chacune reçoit une réponse dans le document : "
            + " ; ".join(f"« {d} »" for d in nommes.demandes) + ".\n"
        )
    if nommes.non_fourni:
        lignes += (
            f"{ENTETE_NON_FOURNI} : {' ; '.join(nommes.non_fourni)}. Rien de "
            "cela ne lui est attribué ; ce que l'étude pose à sa place est une "
            "hypothèse de l'étude, dite comme telle.\n"
        )
    if nommes.acteurs:
        lignes += (
            f"{ENTETE_ACTEURS} — chacun apparaît dans le document, avec ce que "
            f"ses sources établissent : {' ; '.join(nommes.acteurs)}.\n"
        )
    if nommes.lieux:
        lignes += f"{ENTETE_LIEUX} — chacun est traité : {' ; '.join(nommes.lieux)}.\n"
    return lignes


#: Mots qui trahissent un périmètre PLUS LARGE que le pays étudié.
#:
#: Ils ne disqualifient pas une source : un chiffre mondial a sa place dans une
#: étude, à condition qu'on sache que c'est un chiffre mondial. Ce qu'on refuse,
#: c'est qu'il devienne le chiffre national sans que personne ne l'ait décidé.
_PERIMETRE_PLUS_LARGE = (
    ("mondial", "monde entier"),
    ("worldwide", "monde entier"),
    ("global market", "monde entier"),
    ("global", "monde entier"),
    ("international", "plusieurs pays"),
    ("européen", "Europe"),
    ("europe", "Europe"),
    ("union européenne", "Europe"),
)


def _perimetre_apparent(result: SearchResult, pays: str) -> str:
    """Ce que la source semble couvrir, quand ce n'est visiblement pas le pays.

    ## Pourquoi cette fonction existe

    Retour de la cliente, 09/08/2026 : « l'IA ne doit pas chercher des infos qui
    ne correspondent pas, c'est grave et une perte de temps — surtout quand il y
    aura plus d'utilisateurs. »

    Elle a raison, et la chaîne le montrait : la requête ciblait bien
    « e-commerce animalier **France** », mais rien ne vérifiait que le RÉSULTAT
    parlait de la France. Sur le dossier réel `451f955b`, une source sur le
    marché **mondial** des « pet products » est entrée dans le brief, le socle
    l'a exploitée, l'appel a été payé — et la vérification l'a déclassée ensuite.
    Trois dépenses pour une source qu'il fallait écarter au départ. À dix
    utilisateurs, c'est dix fois ce gaspillage.

    ## Pourquoi on MARQUE au lieu de JETER

    Un filtre lexical qui supprime se trompe dans les deux sens : une page de la
    Fevad sur le marché français n'écrit pas forcément « France », et un article
    « mondial » peut porter le seul chiffre disponible. Supprimer sur cette base
    ferait disparaître des sources utiles sans que personne ne le sache — le
    silence que ce dépôt combat (règle 1).

    Marquer donne au modèle l'information AU MOMENT où il choisit, exactement
    comme la nature des identifiants du socle donnée entre crochets. C'est la
    leçon de cette semaine : une aide arrive là où la décision se prend.

    ## Ce qui déclenche la marque

    Un mot de périmètre plus large — mondial, worldwide, européen — ET l'absence
    du pays étudié dans le titre ou l'extrait. Les deux ensemble : un article
    intitulé « le marché mondial, et la France en particulier » n'est pas hors
    périmètre.
    """
    if not pays.strip():
        return ""
    texte = f"{result.title} {result.content}".casefold()
    if pays.casefold() in texte:
        return ""
    for marqueur, portee in _PERIMETRE_PLUS_LARGE:
        if marqueur in texte:
            return portee
    return ""


def _format_result(result: SearchResult, pays: str = "") -> str:
    date = f" ({result.published_date})" if result.published_date else ""
    # Les extraits et les titres viennent du code source des pages : les
    # entités HTML y restent (« d&#x27;une », mesuré le 30/09/2026 sur une
    # recherche réelle). Décodées ICI, là où passent tous les fournisseurs,
    # elles n'arrivent jamais dans le brief que lisent les chapitres.
    titre = html.unescape(result.title)
    extrait = html.unescape(result.content).strip().replace("\n", " ")
    if len(extrait) > 320:
        extrait = extrait[:320].rstrip() + "…"
    ligne = f"- {titre}{date}\n  URL : {result.url}\n  Extrait : {extrait}"
    portee = _perimetre_apparent(result, pays)
    if portee:
        ligne += (
            f"\n  ⚠ PÉRIMÈTRE APPARENT : {portee} — l'étude porte sur "
            f"{pays}. Un chiffre pris ici ne peut PAS être déclaré `observee` "
            "sur le périmètre national : soit tu trouves la donnée française, "
            "soit tu la transposes en `estimee` avec la méthode écrite."
        )
    return ligne


@dataclass
class ResultatRecherche:
    """Le brief ET ce qu'il a coûté d'obtenir — y compris quand il est vide.

    ## Pourquoi cet objet existe

    Du 17/08 au 12/09/2026, la recherche web de la production s'est éteinte
    progressivement : 6 à 70 adresses par dossier jusqu'au 17 août, puis 0 à
    22, puis ZÉRO sur les six stratégies Zenitek des 11 et 12 septembre. Les
    mêmes seize requêtes, rejouées depuis un poste de travail, trouvaient cinq
    résultats chacune : le serveur était bloqué, pas les requêtes.

    Personne ne l'a su pendant quatre semaines. Les échecs étaient pourtant
    comptés — mais écrits dans l'EN-TÊTE du brief, et quand toutes les
    requêtes tombaient il n'y avait plus de brief, donc plus d'en-tête. Le cas
    partiel parlait ; le cas total, le seul grave, se taisait (règles 1 et 9).

    `collect_research_brief` garde sa signature — elle rend le texte. Qui doit
    savoir POURQUOI le texte est vide lit cet objet.
    """

    brief: str = ""
    requetes: int = 0
    echecs: int = 0
    retenues: int = 0
    fournisseur: str = ""
    #: Les premières erreurs DISTINCTES, type et message : c'est ce qui dit si
    #: le fournisseur limite le débit, bloque l'adresse, ou n'est pas installé.
    erreurs: list[str] = field(default_factory=list)
    #: Ce que la recherche a consommé quand son fournisseur est PAYANT. Zéro
    #: pour les fournisseurs gratuits ; l'appelant l'inscrit au budget.
    input_tokens: int = 0
    output_tokens: int = 0
    recherches_facturees: int = 0
    modele: str = ""

    @property
    def muette(self) -> bool:
        """Des requêtes sont parties, et rien n'est revenu — hors doublure."""
        return (
            self.requetes > 0
            and self.retenues == 0
            and self.fournisseur != StubWebSearchClient.__name__
        )


def collect_research_brief(
    deliverable_type: str,
    variables: dict[str, object],
    *,
    client: WebSearchClient | None = None,
    pause_s: float | None = None,
) -> str:
    """Le texte du brief (voir `collecter_la_recherche` pour le diagnostic)."""
    return collecter_la_recherche(
        deliverable_type, variables, client=client, pause_s=pause_s
    ).brief


def collecter_la_recherche(
    deliverable_type: str,
    variables: dict[str, object],
    *,
    client: WebSearchClient | None = None,
    pause_s: float | None = None,
) -> ResultatRecherche:
    """Lance les recherches et renvoie un brief textuel prêt à injecter.

    Renvoie "" si la recherche est désactivée (stub sans résultats réels), si le
    secteur manque, ou si aucun résultat pertinent n'est trouvé — dans ce cas le
    pipeline continue sans ancrage web (comportement historique).

    La pause entre requêtes ne s'applique QU'À un client qui sort réellement sur
    le réseau. Le stub n'a aucune limite de débit : le faire attendre une
    seconde par axe ajoutait vingt-trois secondes à CHAQUE test qui lance un
    job, puisque `runner.py` appelle cette fonction sans client injecté. Décider
    d'après « le client a-t-il été injecté ? » regardait la mauvaise chose.
    """
    client = client or get_search_client()
    if pause_s is None:
        pause_s = 0.0 if isinstance(client, StubWebSearchClient) else _PAUSE_ENTRE_REQUETES_S
    variables = {**variables, "DELIVERABLE_TYPE": deliverable_type}
    couples = axes_et_requetes(variables)
    nommes: ElementsNommes | None = None
    lecture_tombee = False
    erreur_de_lecture = ""
    if couples:
        try:
            nommes = elements_nommes(variables, client)
        except Exception as erreur:  # noqa: BLE001 — la recherche ne doit jamais casser le job
            lecture_tombee = True
            erreur_de_lecture = f"{type(erreur).__name__} : {str(erreur)[:160]}"
            _log.warning("Lecture des acteurs nommés tombée : %s", erreur_de_lecture)
        if nommes is not None:
            couples = [*couples, *requetes_des_elements_nommes(nommes, variables)]
    resultat = ResultatRecherche(
        requetes=len(couples), fournisseur=type(client).__name__
    )
    if erreur_de_lecture:
        resultat.erreurs.append(erreur_de_lecture)
    if not couples:
        return resultat

    # Le pays de l'étude sert à MARQUER les sources d'un périmètre plus large :
    # une source mondiale n'est pas écartée, elle est signalée comme telle au
    # moment où le socle la lit. Voir `_perimetre_apparent`.
    pays_du_job = str(variables.get("PAYS", "")).strip()
    sections: list[str] = []
    urls_vues: set[str] = set()
    retenues = 0
    echecs = 0
    for rang, (axe, requete) in enumerate(couples):
        if rang and pause_s > 0:
            time.sleep(pause_s)
        try:
            response = client.search(
                query=requete, max_results=_RESULTS_PER_QUERY, topic="general"
            )
        except Exception as erreur:  # noqa: BLE001 — la recherche ne doit jamais casser le job
            echecs += 1
            _log.warning("Recherche tombée pour l'axe %s : %s", axe.cle, requete)
            trace = f"{type(erreur).__name__} : {str(erreur)[:160]}"
            if trace not in resultat.erreurs and len(resultat.erreurs) < 3:
                resultat.erreurs.append(trace)
            continue
        gardees: list[str] = []
        for result in response.results:
            if not result.url or result.url in urls_vues:
                continue
            if result.score and result.score < _MIN_SCORE:
                continue
            # Le stub marque ses URLs .evkha.local : on ne les injecte jamais
            # comme si c'étaient de vraies sources.
            if result.url.endswith(".evkha.local") or ".evkha.local/" in result.url:
                continue
            urls_vues.add(result.url)
            gardees.append(_format_result(result, pays_du_job))
        if gardees:
            retenues += len(gardees)
            # Les chapitres servis sont écrits DANS la section : c'est ce que
            # `context.py` lit pour n'injecter que l'utile.
            portee = (
                ",".join(str(n) for n in axe.chapitres) if axe.chapitres else "tous"
            )
            sections.append(
                f"{PREFIXE_SECTION}{axe.cle} [chapitres: {portee}] — {requete}\n"
                + "\n".join(gardees)
            )

    resultat.echecs = echecs
    resultat.retenues = retenues
    resultat.input_tokens = int(getattr(client, "input_tokens", 0) or 0)
    resultat.output_tokens = int(getattr(client, "output_tokens", 0) or 0)
    resultat.recherches_facturees = int(getattr(client, "recherches", 0) or 0)
    if resultat.recherches_facturees or resultat.input_tokens:
        resultat.modele = str(getattr(client, "modele", "") or "")
    if not sections:
        return resultat

    # Un brief amputé doit se voir. La cible du manuel est écrite ici pour que
    # le modèle sache ce qui lui manque, plutôt que de combler au jugé.
    etat = f"{retenues} sources distinctes collectées sur {len(couples)} axes"
    if echecs:
        etat += (
            f" ; {echecs} recherche(s) n'ont rien renvoyé (limitation du "
            "fournisseur). Le brief est incomplet : ne comble aucun manque par "
            "une URL inventée"
        )
    header = (
        f"SOURCES WEB COLLECTÉES — {etat}.\n"
        "Données réelles datées : ancre les chiffres dessus et construis la "
        "section Sources à partir d'elles. Ne cite JAMAIS une URL absente de "
        "cette liste.\n"
        + _lignes_des_elements_nommes(nommes, lecture_tombee)
        + "\n"
    )
    resultat.brief = header + "\n\n".join(sections)
    return resultat


def _chapitre_des_sources(deliverable_type: str) -> int | None:
    """Chapitre qui recense les sources : il reçoit le brief ENTIER.

    Le manuel l'exige — « faire apparaître toutes les sources réellement
    utilisées, même celles qui ont servi à confirmer ou nuancer ».

    Dérivé du blueprint et non écrit en dur : la constante valait `21`, juste
    pour l'étude de marché, juste par coïncidence pour le business plan — et
    fausse pour la stratégie (20) comme pour l'étude concurrentielle (9). Sur
    ces deux-là, le chapitre des sources recevait un brief FILTRÉ, donc amputé
    des axes qui n'avaient pas de section dédiée : la bibliographie taisait
    des sources réellement employées. Le numéro appartient au plan ; le lire
    ailleurs, c'est deux vérités (règles 4 et 5).
    """
    from .blueprints import SectionKind, chapters_for_deliverable  # noqa: PLC0415

    for chapitre in chapters_for_deliverable(deliverable_type):
        if chapitre.section_kind == SectionKind.SOURCES:
            return chapitre.number
    return None

_ENTETE_SECTION = re.compile(
    re.escape(PREFIXE_SECTION) + r"\S+ \[chapitres: ([^\]]+)\]"
)


def brief_pour_chapitre(
    brief: str, numero: int, deliverable_type: str = ""
) -> str:
    """Ne garde du brief que les axes qui nourrissent CE chapitre.

    Vingt-et-un chapitres alimentés des mêmes extraits n'ont plus rien de neuf à
    dire passé le troisième. Chaque chapitre reçoit donc les axes qui le
    concernent, plus ceux marqués « tous » — la matière commune sur laquelle
    tout le document s'accorde.

    Un brief SANS marqueur de section est rendu tel quel : c'est le cas des
    briefs déjà stockés sur les jobs en cours et de ceux que les tests posent à
    la main. Les filtrer les ferait disparaître en silence (règle 1).

    `deliverable_type` désigne le plan dont on lit le chapitre des sources. Le
    défaut vide retombe sur l'étude de marché — le comportement historique des
    appels qui ne le passaient pas encore.
    """
    if not brief or PREFIXE_SECTION not in brief:
        return brief
    sources = _chapitre_des_sources(
        deliverable_type or DeliverableType.MARKET_STUDY
    )
    if sources is not None and numero == sources:
        return brief

    tete, _, corps = brief.partition(PREFIXE_SECTION)
    gardees: list[str] = []
    for section in (PREFIXE_SECTION + corps).split(PREFIXE_SECTION):
        if not section.strip():
            continue
        entete = _ENTETE_SECTION.match(PREFIXE_SECTION + section)
        if entete is None:
            # Section au format inattendu : on la garde. Perdre une source
            # utile coûte plus cher qu'en injecter une de trop.
            gardees.append(PREFIXE_SECTION + section.rstrip())
            continue
        portee = entete.group(1).strip()
        concerne = portee == "tous" or str(numero) in {
            part.strip() for part in portee.split(",")
        }
        if concerne:
            gardees.append(PREFIXE_SECTION + section.rstrip())

    if not gardees:
        # Aucun axe dédié : le chapitre est de synthèse (18 à 20). Il travaille
        # sur les chapitres précédents, pas sur de la matière neuve — mais on ne
        # lui rend pas un bloc vide, qui l'inviterait à inventer.
        return (
            tete.rstrip()
            + "\n\nAucun axe de recherche propre à ce chapitre : il fait la "
            "synthèse des chapitres précédents. N'introduis aucune source ni "
            "aucun chiffre nouveau."
        )
    return tete.rstrip() + "\n\n" + "\n\n".join(gardees)

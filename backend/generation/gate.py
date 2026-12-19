"""Gate de livraison — Brique 3 du brief client (juillet 2026).

Couche de relecture automatique exécutée APRÈS la passe QA et AVANT toute
livraison. Contrairement à la QA (qui corrige ce qu'elle peut et trace le
reste), le gate est BLOQUANT : si un seul check critique échoue, le document
ne part pas chez le client. La livraison ne peut alors être déclenchée que
manuellement depuis le dashboard admin (décision humaine assumée).

Les quatre checks (brief client, verbatim) :
1. Contamination pipeline — aucun token interne (FAITS_VERROUILLES,
   VARIABLES_PROJET, marqueurs [[...]], placeholders) dans le texte final.
2. Cohérence chiffrée — les nombres clés extraits du document sont comparés
   à l'état chiffré verrouillé du brief client, tolérance zéro.
3. Complétude verticales — chaque verticale d'activité listée dans le brief
   doit apparaître dans le livrable.
4. Troncature — aucun chapitre ne se termine en pleine phrase ou dans une
   structure HTML ouverte.

Le check de contamination opère à DEUX niveaux (audit juillet 2026, cause 4) :
- sur le contenu BRUT du chapitre, pour détecter que le modèle a confondu
  contexte interne et rédaction — même si le Rendering Engine neutralise
  ensuite le token, le défaut doit être vu et régénéré ;
- sur le HTML RENDU, filet de sécurité sur ce que le client verra vraiment.

Auparavant seul le rendu était scanné, avec la même liste de tokens que le
nettoyeur qui venait de les effacer : le check ne pouvait mathématiquement
jamais échouer.

RÈGLE FONDAMENTALE (audit juillet 2026, cause 2) : un check qui n'a rien à
comparer est un ÉCHEC, jamais un succès. Un gate sans état chiffré client
donnait `passed: True` sur un document truffé d'incohérences.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from typing import Any

from catalog.models import DeliverableType
from core.numbers import (
    CURRENCY_ALTERNATION,
    MAGNITUDE_WORDS,
    MONEY,
    MONEY_CAPTURED,
    NUMBER_BODY,
    SPACE_CLASS,
    amounts_in,
    parse_amount,
    parse_number,
)

from .internal_labels import (
    callout_alternation,
    forbidden_words_alternation,
    placeholder_phrases_alternation,
)
from .models import ChapterStatus, FactProvenance, GenerationJob
from .rendering import RenderedSection, render_client_document

# ── Check 1 : contamination pipeline ─────────────────────────────────────────
# Tokens interdits dans le texte final (brief client : "grep des tokens
# interdits... Si un seul apparaît → rejet").
# Les listes sont derivees de `internal_labels.py` (source UNIQUE). Elles
# etaient auparavant recopiees ici et dans rendering.py : trois copies a
# synchroniser a la main, donc un oubli garanti — c'est exactement ce qui est
# arrive au label CHIFFRES_A_CITER, qui a rouvert le defaut de fuite.
_FORBIDDEN_TOKEN_RE = re.compile(
    r"\b(?:" + forbidden_words_alternation() + r")\b"
    r"|\[\[/?(?:" + callout_alternation() + r")\]\]"
    r"|\{\{\s*[a-zA-Z_][a-zA-Z0-9_]*\s*\}\}"
    r"|(?i:" + placeholder_phrases_alternation() + r")"
)

# Variante appliquee au contenu BRUT : les marqueurs [[UNDERSTAND]] y sont
# legitimes (le convertisseur les transforme en encadres mentor), donc on n'y
# cherche que les labels internes et les placeholders non resolus.
_INTERNAL_LABEL_ONLY_RE = re.compile(
    r"\b(?:" + forbidden_words_alternation() + r")\b"
    r"|\{\{\s*[a-zA-Z_][a-zA-Z0-9_]*\s*\}\}"
    r"|(?i:" + placeholder_phrases_alternation() + r")"
)

# ── Check 2 : cohérence chiffrée vs état client ──────────────────────────────
# Chaque clé de fait client est associée aux motifs qui repèrent sa valeur
# dans le texte généré. Tolérance zéro : toute valeur extraite qui ne
# correspond à aucun nombre du fait client est bloquante.
# `_MONEY` capture le nombre (groupe 1) ET son unite (groupe 2). Sans l'unite,
# le gate lisait « 1,25 » la ou le brief dit « 1,25 M€ » et le comparait a
# « 1 250 000 » ecrit par le modele : meme montant, blocage, motif mensonger.
# La devise vient de `core.numbers` : elle couvre la zone franc (XOF/XAF/FCFA),
# que l'extraction acceptait deja mais qu'aucun motif du gate ne reconnaissait
# — l'etat chiffre etait alors verrouille puis jamais compare.
_MONEY = MONEY_CAPTURED

# « Résultat net 2029 : 23 835,86 € », « EBE de l'exercice 2029 : … », « CA en
# 2029 de … » : l'année civile entre le libellé et le montant.
#
# 29/09/2026, business plan `cb59cede` (ÉCLORE) : le document datait ses
# exercices en années civiles, et aucun motif ci-dessous n'admettait une année
# entre le libellé et le montant — « Résultat net 2029 : 23 835,86 € » (la CAF
# imprimée à la place du résultat net) n'était pas même LU par le gate.
_ANNEE_CIVILE_ENTRE = (
    r"(?:(?:en|de|pour|sur)\s+)?(?:l['’]\s*(?:ann[ée]e|exercice)\s+)?"
    r"\(?(?:19|20)\d{2}\)?"
)

_CLIENT_FACT_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "investissement_total": (
        re.compile(
            r"investissement\s+(?:total|initial|global|de\s+d[ée]part)\s*"
            r"(?:de\s+|estim[ée]\s+[àa]\s+|s'[ée]l[èe]ve\s+[àa]\s+|:\s*)?"
            + _MONEY,
            re.IGNORECASE,
        ),
    ),
    "emprunt": (
        re.compile(
            r"(?:emprunt|pr[êe]t\s+bancaire)\s*"
            r"(?:de\s+|d'un\s+montant\s+de\s+|:\s*)?"
            + _MONEY,
            re.IGNORECASE,
        ),
    ),
    "apport": (
        re.compile(
            r"apport\s+(?:personnel|propre|en\s+capital)?\s*"
            r"(?:de\s+|:\s*)?"
            + _MONEY,
            re.IGNORECASE,
        ),
    ),
    "taux_occupation": (
        re.compile(
            r"taux\s+d['e]?occupation\s*"
            r"(?:de\s+|cible\s+de\s+|moyen\s+de\s+|:\s*|atteint\s+|est\s+de\s+)?"
            r"(\d+(?:[.,]\d+)?)\s*(%)",
            re.IGNORECASE,
        ),
    ),
    "seuil_rentabilite": (
        re.compile(
            r"seuil\s+de\s+rentabilit[ée]\s*"
            r"(?:se\s+situe\s+[àa]\s+|est\s+de\s+|:\s*|de\s+|atteint\s+[àa]\s+)?"
            + _MONEY,
            re.IGNORECASE,
        ),
    ),
    "resultat_net_previsionnel": (
        re.compile(
            r"r[ée]sultat\s+net\s*"
            r"(?:pr[ée]visionnel|projet[ée]|attendu|d[e']?ann[ée]e\s*\d)?\s*"
            rf"(?:{_ANNEE_CIVILE_ENTRE}\s*)?"
            r"(?:de\s+|:\s*|est\s+de\s+|atteint\s+)?"
            + _MONEY,
            re.IGNORECASE,
        ),
    ),
    "ebe_previsionnel": (
        re.compile(
            r"(?:EBE|exc[ée]dent\s+brut\s+d['e]?exploitation)\s*"
            r"(?:pr[ée]visionnel|projet[ée]|d[e']?ann[ée]e\s*\d)?\s*"
            rf"(?:{_ANNEE_CIVILE_ENTRE}\s*)?"
            r"(?:de\s+|:\s*|est\s+de\s+|atteint\s+)?"
            + _MONEY,
            re.IGNORECASE,
        ),
    ),
    # Audit juillet 2026, cause 3 : `ca_previsionnel` et `subventions` etaient
    # verrouilles comme faits CLIENT mais n'avaient AUCUN motif ici — le gate
    # ne les verifiait donc jamais. Or le CA est precisement le chiffre que la
    # cliente cite comme divergent (296 000 € au resume, 318 400 € au chap. 15).
    "ca_previsionnel": (
        re.compile(
            r"(?:chiffre\s+d['e’]?affaires?|CA)\b"
            # Qualificatifs CUMULABLES : « CA prévisionnel d'année 2 » en empile
            # deux. Un groupe optionnel unique ne matchait que le premier et
            # laissait le montant hors de portee du gate.
            r"(?:\s*(?:pr[ée]visionnel|projet[ée]|cible|attendu"
            rf"|d[e']?\s*ann[ée]e\s*\d|an\s*\d|{_ANNEE_CIVILE_ENTRE}))*\s*"
            r"(?:de\s+|:\s*|est\s+de\s+|atteint\s+|s['’][ée]tablit\s+[àa]\s+)?"
            + _MONEY,
            re.IGNORECASE,
        ),
    ),
    "subventions": (
        re.compile(
            r"(?:subventions?|aides?\s+(?:publiques?|et\s+subventions?))\s*"
            r"(?:de\s+|:\s*|s['’][ée]l[èe]vent?\s+[àa]\s+|atteignent\s+)?"
            + _MONEY,
            re.IGNORECASE,
        ),
    ),
}


# ── Check 0 : présence de l'état chiffré client ──────────────────────────────
# Audit juillet 2026, cause 2 — LE trou d'entrée. Les checks 2 et 3 se
# contentaient de `continue` / `return []` quand le fait client etait absent :
# un dossier sans etat chiffre passait donc le gate sans la moindre anomalie.
# Le gate promettait une garantie qu'il n'assurait pas.
#
# Desormais : pour un livrable dont la coherence repose sur un previsionnel,
# l'absence de la donnee de reference est un ECHEC BLOQUANT. Le dossier part en
# relecture admin, qui saisit l'etat chiffre — au lieu de laisser le modele
# improviser des chiffres que plus rien ne vient contredire.
#
# Volontairement limite au business plan : une etude de marche ou de
# concurrence n'a pas de previsionnel client a respecter, et l'exiger
# bloquerait des dossiers parfaitement legitimes.
#
# ON N'EXIGE QUE LES ENTREES, JAMAIS LES SORTIES (precision cliente, juillet
# 2026). Deux cas d'usage reels pour un BP :
#   1. la cliente a construit le previsionnel (Excel) et en resume les chiffres
#      dans le brief : le resultat net est alors une DONNEE ;
#   2. le porteur commande un BP SANS previsionnel : il fournit des estimations
#      (investissement, CA vise) et le resultat net est ce que le business plan
#      doit CALCULER.
# Exiger `resultat_net_previsionnel` bloquait donc systematiquement le cas 2 —
# on aurait reclame au client la reponse qu'il vient acheter.
#
# Ce que le BP ne peut pas deviner sans le client : combien il investit, et
# quel chiffre d'affaires il vise. Le reste se derive. Un resultat net fourni
# reste verifie en tolerance zero (il est dans `_CLIENT_FACT_PATTERNS`) ; s'il
# est calcule, c'est le Coherence Engine qui le verrouille a sa premiere
# mention et empeche les trajectoires divergentes entre chapitres.
_REQUIRED_CLIENT_FACTS: dict[str, tuple[str, ...]] = {
    DeliverableType.BUSINESS_PLAN: (
        "investissement_total",
        "ca_previsionnel",
    ),
}

_FACT_LABELS: dict[str, str] = {
    "investissement_total": "investissement total",
    "ca_previsionnel": "chiffre d'affaires prévisionnel",
    "resultat_net_previsionnel": "résultat net prévisionnel",
    "emprunt": "emprunt",
    "apport": "apport",
    "subventions": "subventions",
    "ebe_previsionnel": "EBE prévisionnel",
    "seuil_rentabilite": "seuil de rentabilité",
    "taux_occupation": "taux d'occupation",
    "verticales": "verticales d'activité",
}

# ── Check 0 bis : le brief a-t-il ete LU ? ──────────────────────────────────
# `_REQUIRED_CLIENT_FACTS` ne couvre que le business plan. Or le defaut decrit
# par la cliente — « le previsionnel que j'avais explicitement injecte dans le
# brief a ete ignore », les trois verticales effacees — portait sur la
# STRATEGIE SYNAPSES, pas sur le BP. Pour ce type de livrable, aucun etat
# chiffre n'est exige : si l'extraction echouait, plus rien n'etait verrouille
# et TOUS les autres checks se sautaient en silence. Le trou d'entree restait
# donc ouvert sur l'un des deux documents dont elle se plaint.
#
# Exiger un previsionnel pour tous les types bloquerait des etudes de marche
# qui n'en ont legitimement pas. La regle qui vaut pour TOUT type est autre, et
# c'est exactement sa phrase :
#
#   si le client a ECRIT une donnee et que le pipeline n'a pas su la LIRE,
#   on ne peut rien verifier — donc on ne fait pas semblant, on bloque.
#
# On ne cherche donc pas « un montant quelque part » (le brief peut citer le
# prix d'un concurrent), mais un LIBELLE de previsionnel suivi d'un montant a
# courte distance : la signature d'une ligne de previsionnel que l'extraction
# aurait du capturer.
_BRIEF_FINANCIAL_HINTS: dict[str, str] = {
    "investissement_total": r"investissement|budget\s+total|co[ûu]t\s+total",
    "emprunt": r"emprunt|pr[êe]t\s+bancaire",
    "apport": r"apport",
    "subventions": r"subventions?|aides?\s+publiques?",
    "ca_previsionnel": r"chiffre\s+d['e’]?affaires?|\bCA\b",
    "ebe_previsionnel": r"\bEBE\b|exc[ée]dent\s+brut",
    "resultat_net_previsionnel": r"r[ée]sultat\s+net",
    "seuil_rentabilite": r"seuil\s+de\s+rentabilit[ée]|point\s+mort",
}
_HINT_GAP = r"[^.\n]{0,60}?"

_BRIEF_OCCUPATION_HINT = re.compile(
    rf"taux\s+d['’]?\s*occupation{_HINT_GAP}\d+(?:[.,]\d+)?{SPACE_CLASS}*%",
    re.IGNORECASE,
)
_BRIEF_VERTICALES_HINT = re.compile(
    r"verticales?|lignes?\s+d['’]activit[ée]s?|activit[ée]s\s+du\s+projet",
    re.IGNORECASE,
)

# Clés dont la valeur client est une TRAJECTOIRE pluriannuelle (An1..An5), par
# opposition aux scalaires (investissement, emprunt, apport...). Le document
# peut légitimement citer plusieurs valeurs différentes pour ces clés : une
# par année. Le gate ne peut donc les juger qu'en fourchette, et seulement si
# le brief donne au moins deux points (audit F1).
_TRAJECTORY_FACT_KEYS: frozenset[str] = frozenset({
    "ca_previsionnel",
    "ebe_previsionnel",
    "resultat_net_previsionnel",
    "taux_occupation",
})

# Cles de faits client exprimees en MONNAIE. Servent d'echelle au check
# d'ordre de grandeur : la reference est le plus grand montant fourni par le
# client, quel que soit le type de livrable. `taux_occupation` en est exclu —
# c'est un pourcentage, pas un montant, et il ecraserait l'echelle.
_MONETARY_FACT_KEYS: tuple[str, ...] = (
    "investissement_total",
    "ca_previsionnel",
    "ebe_previsionnel",
    "resultat_net_previsionnel",
    "emprunt",
    "apport",
    "subventions",
    "seuil_rentabilite",
    "capital_initial",
)

# ── Check 5 : ordre de grandeur ──────────────────────────────────────────────
# Audit juillet 2026, cause 5 : l'erreur d'unite « millions/milliers » (un EBE
# reseau a 420 millions d'euros pour 8-10 sites de coworking) n'etait detectee
# par aucun controle. On ne verifie QUE les montants rattaches a un libelle
# financier du projet : une taille de marche (« le marche mondial pese 12
# milliards ») est legitimement grande et ne doit pas etre bloquee.
_PROJECT_MONEY_LABEL = (
    r"(?:EBE|exc[ée]dent\s+brut|chiffre\s+d['e’]?affaires?|\bCA\b"
    r"|r[ée]sultat\s+net|investissement)"
)
# UN SEUL motif : le nombre, la devise et les mots de magnitude viennent de
# `core.numbers`. Il y avait ici deux motifs avec chacun leur liste — le
# second n'acceptait que l'euro, donc le controle d'unite etait inoperant en
# zone franc alors que le reste du gate y lisait les montants. Une troisieme
# liste de devises a maintenir, c'est le defaut qu'on corrige.
# Couvre desormais « 420 millions », « 420 M€ », « 420 000 000 € » et
# « 420 000 000 FCFA » — la meme erreur d'unite, quelle que soit l'ecriture.
_PROJECT_MONEY_RE = re.compile(
    _PROJECT_MONEY_LABEL
    + r"[^.\n]{0,40}?"
    + rf"({NUMBER_BODY}){SPACE_CLASS}*({CURRENCY_ALTERNATION}|{MAGNITUDE_WORDS})",
    re.IGNORECASE,
)
# Facteur volontairement genereux : un plan de duplication multi-sites peut
# legitimement projeter plusieurs fois le CA initial. Au-dela de x100, ce
# n'est plus une projection, c'est une erreur d'unite.
_MAGNITUDE_FACTOR = 100

# ── Check 4 : troncature ─────────────────────────────────────────────────────
# Violations QA considérées comme des troncatures bloquantes si elles
# subsistent après la passe QA (le document partirait incomplet).
_BLOCKING_TRUNCATION = frozenset(
    {"empty_content", "sentence_cut", "cut_html_table", "truncated_in_tag", "abrupt_ending"}
)


@dataclass(frozen=True)
class GateFailure:
    check: str  # "contamination" | "coherence_chiffree" | "verticales" | "troncature"
    detail: str
    chapter_number: int | None = None


@dataclass(frozen=True)
class GateReport:
    passed: bool
    failures: tuple[GateFailure, ...] = field(default_factory=tuple)

    def as_details(self) -> dict[str, object]:
        return {
            "passed": self.passed,
            "failures": [
                {
                    "check": f.check,
                    "chapitre": f.chapter_number,
                    "detail": f.detail,
                }
                for f in self.failures
            ],
        }


def _strip_accents_lower(s: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn"
    )


def _amount_from_match(match: re.Match[str]) -> float | None:
    """Montant d'une occurrence, normalise en unites de base.

    Le groupe 2 porte l'unite (€, M€, k€, FCFA, %...) quand le motif la
    capture. Sans elle, « 1,25 M€ » etait lu 1.25 et compare a 1 250 000.
    """
    unit = match.group(2) if match.re.groups >= 2 else None
    return parse_amount(match.group(1), unit)


def _verticale_needle(verticale: str) -> str:
    """Réduit une verticale du brief à sa forme cherchable dans la prose.

    Le client écrit « self-storage (boxes + garages) » ; le rédacteur écrira
    « self-storage ». Chercher la chaîne littérale complète produisait un
    faux positif bloquant systématique. On ne garde donc que la tête du
    libellé, avant toute parenthèse ou précision.
    """
    head = re.split(r"[(\[]", verticale, maxsplit=1)[0]
    return _strip_accents_lower(head).strip(" -–—:")


# Mots-outils : ils ne portent pas le sens d'une verticale et ne doivent pas
# etre exiges dans le livrable.
_MOTS_OUTILS: frozenset[str] = frozenset({
    "de", "du", "des", "d", "la", "le", "les", "l", "un", "une",
    "et", "ou", "en", "a", "au", "aux", "pour", "sur", "avec",
})


def _mot_present(mot: str, full_text: str) -> bool:
    """Un mot porteur du needle est-il traite dans le document ?

    Deux voies :
      a) Match strict par frontiere de mot (`\\b...\\b`) : le mot apparait
         tel quel (ou dans une variante en pluriel/majuscule geree par le
         `\\w*` implicite). Le simple `in` du code precedent capturait « pro »
         dans « projet » — faux positif discret qui empechait de detecter
         les vraies absences.
      b) Match par RADICAL (regle 4 : viser la classe) : si le mot fait au
         moins 5 lettres, on tolere qu'un mot du texte commence par les 60 %
         premieres lettres du needle, avec un plancher de 4 lettres.
         Constate SYNAPSES v3 : brief « bureaux prives » vs doc « bureaux
         privatifs » — meme radical `priv`, meme sens, faux positif que
         cette voie eteint sans laisser passer les vraies verticales
         effacees (« self », « evenementiel » restent bloques).
    """
    if re.search(rf"\b{re.escape(mot)}\b", full_text, re.IGNORECASE):
        return True
    if len(mot) < 5:
        # Trop court pour tolerer une troncature sans creer des faux
        # positifs (« pro » matcherait « projet », « proche »...).
        return False
    n_radical = max(4, -(-len(mot) * 3 // 5))  # ceil(0.6 * len)
    if n_radical >= len(mot):
        return False
    radical = mot[:n_radical]
    return bool(re.search(rf"\b{re.escape(radical)}\w*", full_text, re.IGNORECASE))


def _verticale_present(needle: str, full_text: str) -> bool:
    """La verticale est-elle traitée dans le livrable ?

    On ne cherche PAS le libellé exact du brief. Le client écrit
    « domiciliation d'entreprises » ; le rédacteur écrit « domiciliation
    commerciale », « domiciliation à 30 euros », « la domiciliation ». Exiger
    la phrase littérale bloquait un document qui traite le sujet 48 fois —
    faux positif constaté sur le premier vrai dossier SYNAPSES, et c'est
    exactement le travers qu'on combat : accuser un livrable correct.

    Règle : la verticale est traitée si TOUS ses mots porteurs apparaissent
    quelque part dans le document, pas forcément côte à côte ni dans l'ordre.
    Chaque mot du needle doit etre PRESENT au sens de `_mot_present` :
    match strict OU par radical commun (>= 4 lettres). Le radical rattrape
    « bureaux prives » vs « bureaux privatifs » constate SYNAPSES v3, sans
    laisser passer une verticale reellement effacee (« self-storage » n'a
    pas de synonyme radical dans un document sans stockage).
    """
    mots = [m for m in re.split(r"[^\w-]+", needle) if m and m not in _MOTS_OUTILS]
    if not mots:
        return True
    return all(_mot_present(mot, full_text) for mot in mots)


#: Un montant qui porte SON unité. `amounts_in` la rend facultative — c'est
#: juste pour lire « 55 % An1 -> 85 % An5 », et faux pour décider si une
#: réponse client contient un montant.
# PRÉSENCE d'un montant, dans les deux ordres (« 6'000'000 CHF » comme
# « CHF 6'000'000 ») : ce motif ne sert qu'à dire si une référence est lisible.
# Avec `MONEY_CAPTURED` — devise APRÈS seulement — le BP suisse `6c794b18` a
# été déclaré « référence client illisible » trois fois (26/09/2026).
_MONTANT_AVEC_DEVISE = re.compile(MONEY, re.IGNORECASE)


def _exige_une_devise(patterns: tuple[re.Pattern[str], ...]) -> bool:
    """Le fait se cherche-t-il dans le document avec une unité monétaire ?

    Déduit des motifs eux-mêmes, et non d'une seconde liste de clés à tenir à
    jour : ajouter un fait monétaire à `_CLIENT_FACT_PATTERNS` suffit, le
    contrôle suit (règle 5).
    """
    return any(_MONEY in motif.pattern for motif in patterns)


#: Les mots qui désignent un fait dans une réponse LIBRE du client.
#:
#: ## Le défaut mesuré
#:
#: Business plans `256e63d8`, `1fdc457b`, `9f8f144a` (corpus du 14/09/2026) : à
#: la question « apport », la cliente a répondu par un paragraphe — financements
#: recherchés, charges fixes (200 €, 400 €), rémunération (1 000 €, 1 300 €,
#: 1 800 €), enveloppe de 8 000 €, et « 1600e ont déjà été investis dans la
#: plateforme ». Le contrôle prenait TOUS ces montants pour l'apport. Le
#: document écrivait « apport personnel de 1 600 € » — exactement ce qu'elle a
#: dit — et recevait « le brief client dit … » suivi du paragraphe entier : un
#: motif introuvable par la lectrice (règle 2), routé vers une réécriture payée
#: qui ne pouvait pas le fermer.
#:
#: Dans une réponse libre, seules les phrases qui PARLENT du fait portent sa
#: valeur. Les clés absentes d'ici gardent la lecture d'avant : leur réponse est
#: un montant ou une trajectoire, pas un paragraphe.
_VOCABULAIRE_DU_FAIT: dict[str, re.Pattern[str]] = {
    cle: re.compile(motif, re.IGNORECASE)
    for cle, motif in {
        "apport": r"\bapport\w*|\bj['’]apporte\b|\b[ée]conomies\b|\b[ée]pargne\b"
                  r"|\bmise\s+de\s+fonds\b|\bfonds\s+propres\b|\bautofinanc\w*"
                  r"|\binvestie?s?\b",
        "emprunt": r"\bemprunts?\b|\bpr[êe]ts?\b|\bcr[ée]dits?\b",
        "subventions": r"\bsubventions?\b|\baides?\b",
        "investissement_total": r"\binvestissements?\b|\btotal\b|\bbesoins?\b",
    }.items()
}

#: Une phrase qui parle d'un AUTRE financement ne porte pas l'apport, même si
#: elle emploie « investis » : « Le matériel, soit 20 000 € investis, sera
#: financé par un prêt » (relecture du 14/09/2026, I5). Le mot propre au fait
#: — « apport », « j'apporte » — l'emporte.
_AUTRE_FINANCEMENT: dict[str, tuple[re.Pattern[str], re.Pattern[str]]] = {
    "apport": (
        re.compile(r"\bpr[êe]ts?\b|\bemprunt\w*|\bcr[ée]dits?\b|financ[ée]e?s?\s+par"
                   r"|\bsubventions?\b", re.IGNORECASE),
        re.compile(r"\bapport\w*|\bj['’]apporte\b", re.IGNORECASE),
    ),
}

_FIN_DE_PHRASE_CLIENT = re.compile(r"(?<=[.;!?])\s+|[\n\u2028\u2029]+")


def _reference_libre(cle: str, valeur: str) -> list[float] | None:
    """Les montants des phrases qui parlent du fait ; None si la réponse est simple.

    Une liste VIDE dit « la réponse ne donne pas ce fait » : aucun montant de
    la réponse ne vaut alors référence — ni l'enveloppe de 8 000 €, ni la
    rémunération de 1 800 € (relecture du 14/09/2026, I4).

    Simple = une seule phrase, ou un seul montant : « 25 000 € », « 55 % An1 ->
    85 % An5 ». Ces réponses restent jugées en tolérance zéro, comme avant.
    """
    vocabulaire = _VOCABULAIRE_DU_FAIT.get(cle)
    if vocabulaire is None:
        return None
    phrases = [x for x in _FIN_DE_PHRASE_CLIENT.split(valeur) if x.strip()]
    tous = _client_numbers(valeur)
    if len(phrases) < 2 or len(tous) < 2:
        return None
    autre = _AUTRE_FINANCEMENT.get(cle)
    return [
        montant
        for phrase in phrases
        if vocabulaire.search(phrase)
        and not _PHRASE_NIEE.search(phrase)
        and not (autre and autre[0].search(phrase) and not autre[1].search(phrase))
        for montant in _client_numbers(phrase)
    ]


#: Une phrase qui NIE le fait : « les 8000e ne sont pas un apport mais un
#: besoin ». Son montant n'est pas la référence du fait qu'elle écarte.
_PHRASE_NIEE = re.compile(
    r"(?i)\bne\s+\S+(?:\s+\S+)?\s+pas\b|\bn['’]\S+\s+pas\b|\bpas\s+(?:un|une|de|d['’])\b"
)


def _extrait(valeur: str, largeur: int = 90) -> str:
    """Le début d'une réponse client, entre guillemets, pour un motif lisible.

    Le message reproduisait la réponse ENTIÈRE — sur le business plan
    `2a8872d0`, un paragraphe de mille signes dans un motif d'échec. Un motif
    qu'on ne peut pas lire ne se corrige pas (règle 2).
    """
    aplati = " ".join(valeur.split())
    if len(aplati) <= largeur:
        return f"« {aplati} »"
    return f"« {aplati[:largeur].rstrip()}… »"


def _client_numbers(value: str) -> list[float]:
    """Montants d'une valeur de fait client, normalises en unites de base.

    Une valeur client peut etre multiple ("55 % An1 -> 85 % An5") : les
    valeurs du document sont alors acceptees si elles tombent DANS la
    fourchette [min, max] (annees intermediaires).

    Delegue a `core.numbers` : c'est la MEME lecture que celle de
    l'extraction du brief. Les deux divergeaient — l'espace fine insecable
    de Word etait capturee ici puis rejetee par float(), ce qui vidait
    `expected` et sautait le check EN SILENCE.
    """
    return amounts_in(value)


def _check_completude_chapitres(
    job: GenerationJob, sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Tous les chapitres prévus par le blueprint sont-ils dans le livrable ?

    `render_client_document` ne retient que les chapitres DONE : un chapitre
    manquant disparaît donc du document SANS que les autres checks s'en
    aperçoivent — ils validaient alors un livrable amputé. C'est le scénario
    du brief : « le chapitre 18 est tronqué page 88, puis le doc bascule
    brutalement sur les Références ».

    Le runner échoue normalement le job entier si un chapitre échoue, mais
    rien ne le garantissait au niveau du gate (relances manuelles,
    régénérations ciblées). Défense en profondeur.
    """
    from .blueprints import chapters_for_deliverable  # noqa: PLC0415

    expected = {bp.number for bp in chapters_for_deliverable(job.deliverable_type)}
    if not expected:
        return []
    present = {section.number for section in sections}
    missing = sorted(expected - present)
    if not missing:
        return []
    return [
        GateFailure(
            check="completude_chapitres",
            detail=(
                f"Chapitre(s) absent(s) du livrable : {missing}. "
                "Le document partirait amputé sans que les autres contrôles "
                "le voient (ils ne portent que sur les chapitres présents)."
            ),
        )
    ]


def _brief_free_text(job: GenerationJob, avec: str = "") -> str:
    """Le texte libre du brief, tel que le client l'a ecrit.

    `avec` ajoute la réponse ENTIÈRE à la question de ce fait (« apport » →
    `APPORT`), telle qu'elle est dans la soumission. Le fait verrouillé des
    dossiers anciens était coupé à 500 signes (migration 0017) : sur
    `256e63d8`, « 1600e ont déjà été investis » tombait après la coupe, et le
    gate disait que le client ne donnait aucun apport.
    """
    from intake.financials import _FREE_TEXT_SOURCES  # noqa: PLC0415
    from intake.models import IntakeSubmission  # noqa: PLC0415

    submission = IntakeSubmission.objects.filter(order=job.order).first()
    if submission is None:
        return ""
    variables = submission.normalized_variables or {}
    cles = [*_FREE_TEXT_SOURCES, *([avec.upper()] if avec else [])]
    return "\n".join(str(variables.get(key) or "") for key in cles)


def _client_fact_keys(job: GenerationJob) -> set[str]:
    return {
        fact.key
        for fact in job.coherence_facts.filter(
            is_locked=True, provenance=FactProvenance.CLIENT
        )
        if fact.value.strip()
    }


#: Le nom d'une verticale, tel que le brief l'écrit : « Parenthèses : 10 332 € ».
#: Exige une MINUSCULE dans le nom, ce qui écarte les intertitres du brief
#: (« VOLUME : 26, 44, 63 sessions », « INVESTISSEMENT_TOTAL : … ») sans avoir
#: à les énumérer.
_LIGNE_DE_VERTICALE = re.compile(
    r"^\s*(?P<nom>[^\W\d_][^:;\n]{1,40}?)\s*:\s*[^\n;]*\d", re.MULTILINE
)


def _noms_de_verticales(brief: str) -> list[str]:
    """Les verticales que le brief NOMME, lues dans son texte libre.

    Rend une liste vide quand rien n'est lisible — l'appelant échoue alors
    bruyamment, comme avant (règle 1).
    """
    trouve = _BRIEF_VERTICALES_HINT.search(brief)
    if not trouve:
        return []
    # On s'arrête au premier intertitre en CAPITALES : le bloc des verticales
    # est suivi de « VOLUME : … », « INVESTISSEMENT_TOTAL : … ».
    apres = brief[trouve.end():]
    fin = re.search(r"\n\s*[A-ZÀ-ÖØ-Þ][A-ZÀ-ÖØ-Þ_ ]{3,}\s*:", apres)
    bloc = apres[: fin.start()] if fin else apres[:1200]
    noms: list[str] = []
    for ligne in re.split(r"[\n;]", bloc):
        correspond = _LIGNE_DE_VERTICALE.match(ligne)
        if not correspond:
            continue
        nom = correspond.group("nom").strip(" .-—").strip()
        if any(c.islower() for c in nom) and nom not in noms:
            noms.append(nom)
    return noms


def _verticales_absentes_du_document(
    brief: str, livrees: Iterable[Any]
) -> list[GateFailure]:
    """Les verticales du brief que le DOCUMENT ne traite pas.

    ## Le motif faux que ceci remplace (28/10/2026)

    Le check échouait dès que notre extraction automatique n'avait pas produit
    le fait `verticales`, au motif que « rien ne garantit qu'elles figurent
    dans le livrable ». C'est une propriété de NOTRE lecture, pas du document —
    et son `extrait` était vide, donc le motif n'était pas trouvable par le
    lecteur (règle 2).

    Mesuré sur le business plan `fedb76a1` : le brief nomme Parenthèses,
    Échappées et Élans ; le document livré les cite **51, 71 et 66 fois**, et
    une phrase les traite ensemble — « L'offre est organisée en trois univers :
    les Parenthèses…, les Échappées… et les Élans… ». C'était le SEUL motif qui
    bloquait ce livrable.

    On juge donc ce que le LECTEUR reçoit (règle 3), et on n'échoue que sur ce
    qui manque vraiment — avec les noms manquants dans le motif, pour qu'il
    soit vérifiable. Quand aucun nom n'est lisible dans le brief, on échoue
    bruyamment comme avant : ne pas pouvoir juger n'est pas un succès
    (règle 1).
    """
    noms = _noms_de_verticales(brief)
    if not noms:
        return [GateFailure(
            check="brief_non_lu",
            detail=(
                "Le brief annonce des verticales d'activite que ni la lecture "
                "automatique ni la lecture de son texte n'ont pu nommer : elles "
                "ne sont verifiees nulle part. C'est le defaut SYNAPSES — trois "
                "verticales effacees au profit d'un modele generique. Nommer "
                "une verticale par ligne dans le brief, puis relancer."
            ),
        )]
    # `RenderedSection` : son texte est son titre et son corps markdown — les
    # tableaux y sont inclus, puisque le corps est le markdown complet.
    texte = "\n".join(f"{section.title}\n{section.body}" for section in livrees)
    manquantes = [nom for nom in noms if nom.casefold() not in texte.casefold()]
    if not manquantes:
        return []
    return [GateFailure(
        check="brief_non_lu",
        detail=(
            "Le brief nomme des verticales d'activite que le document ne traite "
            f"pas : {', '.join(manquantes)}. C'est le defaut SYNAPSES — des "
            "verticales effacees au profit d'un modele generique. Les autres "
            f"verticales du brief sont bien presentes ({len(noms) - len(manquantes)} "
            f"sur {len(noms)})."
        ),
    )]


def _check_brief_lu(
    job: GenerationJob, livrees: Iterable[Any] = ()
) -> list[GateFailure]:
    """Le client a-t-il ecrit des donnees que le pipeline n'a pas su lire ?

    Vaut pour TOUS les types de livrable — c'est ce qui manquait. Le trou
    d'entree n'etait ferme que pour le business plan, alors que le prevision-
    nel ignore et les verticales effacees concernaient la STRATEGIE SYNAPSES.
    Pour ce type, rien n'etait exige : extraction ratee -> zero fait -> tous
    les checks se sautaient en silence, et le document partait avec des
    chiffres inventes.

    Ne bloque PAS un dossier sans previsionnel (une etude de marche n'en a pas
    forcement) : uniquement un dossier ou le client a ecrit la donnee et ou on
    ne l'a pas comprise. Echouer bruyamment sur ce qu'on n'a pas su lire est la
    seule reponse honnete — l'alternative, c'est le modele qui improvise et
    plus rien pour le contredire.
    """
    brief = _brief_free_text(job)
    if not brief.strip():
        return []

    locked = _client_fact_keys(job)
    failures: list[GateFailure] = []

    # Les faits financiers (CA, investissement, emprunt...) sont des cibles de
    # validation seulement pour les types de livrable qui les exigent. Pour une
    # EM, le CA client est un contexte sectoriel, pas un chiffre a verifier dans
    # le document : le gate ne doit pas bloquer si le brief en mentionne un.
    required_financial_keys: frozenset[str] = frozenset(
        _REQUIRED_CLIENT_FACTS.get(str(job.deliverable_type), ())
    )

    for key, hint in _BRIEF_FINANCIAL_HINTS.items():
        if required_financial_keys and key not in required_financial_keys:
            continue
        if key in locked:
            continue
        pattern = re.compile(rf"(?:{hint}){_HINT_GAP}{MONEY_CAPTURED}", re.IGNORECASE)
        match = pattern.search(brief)
        if match:
            failures.append(GateFailure(
                check="brief_non_lu",
                detail=(
                    f"Le brief mentionne « {_FACT_LABELS.get(key, key)} » avec un "
                    f"montant ({match.group(0).strip()!r}), mais la lecture automatique "
                    "ne l'a pas retenu : cette valeur n'est donc verifiee nulle "
                    "part. Reformuler la ligne du brief ou saisir la valeur en "
                    "clair avant relance."
                ),
            ))

    if "taux_occupation" not in locked and _BRIEF_OCCUPATION_HINT.search(brief):
        failures.append(GateFailure(
            check="brief_non_lu",
            detail=(
                "Le brief donne un taux d'occupation que la lecture automatique "
                "n'a pas retenu : il n'est verifie nulle part."
            ),
        ))

    if "verticales" not in locked and _BRIEF_VERTICALES_HINT.search(brief):
        failures.extend(_verticales_absentes_du_document(brief, livrees))

    return failures


def _check_etat_chiffre_present(job: GenerationJob) -> list[GateFailure]:
    """Le référentiel de comparaison existe-t-il ? Sinon, ÉCHEC (jamais succès).

    C'est le correctif du trou d'entrée (audit juillet 2026, cause 2). Sans
    cette barrière, les checks de cohérence chiffrée et de complétude des
    verticales n'ont rien à comparer et se sautent en silence : le gate rend
    `passed: True` sur un document truffé d'incohérences.
    """
    required = _REQUIRED_CLIENT_FACTS.get(str(job.deliverable_type), ())
    if not required:
        return []

    present = _client_fact_keys(job)
    missing = [key for key in required if key not in present]
    if not missing:
        return []

    labels = ", ".join(_FACT_LABELS.get(key, key) for key in missing)
    return [
        GateFailure(
            check="etat_chiffre_client",
            detail=(
                f"État chiffré client incomplet : {labels} absent(s) du brief. "
                "Sans cette donnée de référence, la cohérence chiffrée du "
                "document ne peut pas être vérifiée : le dossier part en "
                "relecture admin pour saisie du prévisionnel."
            ),
        )
    ]


def _check_contamination(
    job: GenerationJob, sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Détecte les labels internes à DEUX niveaux : contenu brut et HTML rendu.

    Le rendu seul ne suffisait pas (audit juillet 2026, cause 4) : le
    Rendering Engine efface les labels internes avec la MÊME liste que celle
    du gate, donc le check ne pouvait jamais échouer. Le client ne voyait
    rien — mais le signal que le modèle confond contexte interne et rédaction
    était perdu, sans incident ni régénération.

    Le contenu brut contient légitimement les paires [[UNDERSTAND]] que le
    convertisseur transforme en encadrés mentor : on n'y cherche donc que les
    labels internes, pas les marqueurs d'encadré.
    """
    from .rendering import _md_to_html, strip_callout_markers  # noqa: PLC0415

    failures: list[GateFailure] = []

    # Niveau 1 : contenu BRUT, avant tout nettoyage.
    for chapter in job.chapters.filter(status=ChapterStatus.DONE):
        match = _INTERNAL_LABEL_ONLY_RE.search(chapter.content or "")
        if match:
            failures.append(GateFailure(
                check="contamination",
                chapter_number=chapter.chapter_number,
                detail=(
                    f"Label interne dans la rédaction : {match.group(0)!r}. "
                    "Le modèle a confondu le contexte de génération avec le "
                    "contenu ; le chapitre doit être régénéré."
                ),
            ))

    # Niveau 2 : HTML rendu, filet de sécurité sur ce que le client verra.
    for section in sections:
        rendered = strip_callout_markers(_md_to_html(section.body))
        match = _FORBIDDEN_TOKEN_RE.search(rendered)
        if match:
            failures.append(GateFailure(
                check="contamination",
                chapter_number=section.number,
                detail=f"Token interne dans le texte final : {match.group(0)!r}",
            ))
    return failures


def _check_meta_discours(job: GenerationJob) -> list[GateFailure]:
    """Le chapitre commente-t-il sa propre rédaction ?

    Son propre check, et non `contamination` : un label interne et un
    commentaire de révision sont deux classes de défaut, à mesurer séparément
    (règle 10), et le libellé envoyé au modèle doit dire lequel des deux il
    corrige.

    Seules les fuites CERTAINES sont retenues (`trouver_au_gate`) : chaque échec
    ici fait réécrire le chapitre à nos frais, avec l'ordre d'en retirer le
    passage. Un faux positif détruirait du contenu juste sans laisser de trace
    une fois le gate repassé vert. Les formes seulement probables partent en
    avertissement au contrôle final, qui ne coûte rien.

    Le motif cite l'extrait : il doit être retrouvable dans le chapitre
    (règle 2).
    """
    from .meta_discours import trouver_au_gate  # noqa: PLC0415

    failures: list[GateFailure] = []
    for chapter in job.chapters.filter(status=ChapterStatus.DONE):
        for extrait in trouver_au_gate(chapter.content or "")[:3]:
            failures.append(GateFailure(
                check="meta_discours",
                chapter_number=chapter.chapter_number,
                detail=(
                    f"« {extrait} ». Le lecteur ne doit jamais apprendre qu'un "
                    "chapitre a été révisé : reformule ce passage pour qu'il "
                    "parle de l'affaire du client, sans mention de correction "
                    "ni de version."
                ),
            ))
    return failures


def _check_reserves_de_travail(job: GenerationJob) -> list[GateFailure]:
    """Le livrable porte-t-il encore une réserve de travail ?

    « J'ai entre 40 et 50 ans, à confirmer précisément », « données
    indisponibles » : la gérante a relevé douze « à confirmer » dans le
    business plan GramGold `e24f20dd` (30/11/2026) — « aucune mention
    d'incertitude ni aucune note interne ne doit apparaître dans le livrable ».

    Les formes réparables sans réécrire (parenthèse, incise) sont déjà
    retirées par la typographie ; ce qui arrive ici demande une phrase
    nouvelle. Le motif cite la phrase, retrouvable dans le chapitre (règle 2).
    """
    from .reserves import reserves_du_livrable  # noqa: PLC0415

    failures: list[GateFailure] = []
    for chapter in job.chapters.filter(status=ChapterStatus.DONE):
        # La fiche projet (chapitre 0) ne part jamais chez le client
        # (`rendu_word.depuis_json.pour_le_client`) : une réserve y est une
        # note de travail À SA PLACE. Régénération GramGold `35104cfa`
        # (30/11/2026) : bloquée sur la fiche projet, à tort.
        if chapter.chapter_number == 0:
            continue
        for extrait in reserves_du_livrable(chapter.content or "")[:3]:
            failures.append(GateFailure(
                check="reserve_de_travail",
                chapter_number=chapter.chapter_number,
                detail=(
                    f"« {extrait} ». Le document est écrit par le porteur pour "
                    "convaincre : reformule pour affirmer ce qui est établi, et "
                    "retire ce qui ne l'est pas — sans « à confirmer », « à "
                    "trancher » ni « données indisponibles »."
                ),
            ))
    return failures


#: Ce qui designe une grandeur de MARCHE, sans rapport avec la taille du projet.
#:
#: Un marche national, un secteur, une filiere se chiffrent en milliards la ou
#: une entreprise se chiffre en centaines de milliers. Les comparer produit un
#: refus qu'aucune reecriture ne peut satisfaire.
_MONTANT_DE_MARCHE = re.compile(
    r"\bmarch[ée]|\bsecteur|\bfili[èe]re|\bnational|\bmondial"
    r"|\beurop[ée]en|\bTAM\b|\bSAM\b|\bSOM\b",
    re.IGNORECASE,
)


def _check_ordres_de_grandeur(
    job: GenerationJob, sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Détecte les erreurs d'unité (« millions » au lieu de « milliers »).

    Référence = le plus grand montant de l'état chiffré client. Tout montant
    du document rattaché à un libellé financier du projet et dépassant ce
    plafond d'un facteur _MAGNITUDE_FACTOR est une erreur d'unité, pas une
    projection (audit juillet 2026, cause 5 : EBE réseau à 420 M€ pour 8-10
    sites de coworking).
    """
    client_facts = {
        fact.key: fact.value
        for fact in job.coherence_facts.filter(
            is_locked=True, provenance=FactProvenance.CLIENT
        )
    }
    # Reference = le plus grand montant que le CLIENT a lui-meme fourni, toutes
    # cles monetaires confondues. La version precedente ne regardait que
    # `investissement_total` et `ca_previsionnel`, deux cles exigees du seul
    # business plan : le check etait donc muet sur les trois autres livrables,
    # alors que l'erreur « millions/milliers » est une faute de redaction, pas
    # une specificite du BP. Une etude de marche qui fournit un CA client est
    # desormais couverte.
    # L'échelle se construit sur des MONTANTS, pas sur des nombres.
    #
    # Reprise `5c5e91b9` (12/08/2026) : la cliente avait répondu « pour s1 2027
    # 20 abonnés » à la question du chiffre d'affaires prévisionnel. Le lecteur
    # y voyait l'année, 2027, et le contrôle en faisait une référence de
    # 2 027 € — puis reprochait au document ses « 260 000 €, plus de 100× la
    # référence client », en suggérant une erreur d'unité qui n'existait pas.
    #
    # C'est le défaut réparé le matin même dans `_check_numeric_coherence`, et
    # laissé intact ici : deux contrôles, la même lecture, une seule réparée.
    # Règle 9 du dépôt — ce qu'un contrôle ne regarde pas est exactement là où
    # sa réparation ne cherche pas non plus.
    #
    # Une unité monétaire est donc EXIGÉE côté brief, comme elle l'est déjà
    # côté document (`_PROJECT_MONEY_RE`). Sans elle, il n'y a pas d'échelle —
    # et l'absence de chiffre exploitable est signalée par
    # `reference_client_illisible`, qui nomme le vrai problème.
    reference = 0.0
    for key in _MONETARY_FACT_KEYS:
        valeur = client_facts.get(key, "")
        if not _MONTANT_AVEC_DEVISE.search(valeur):
            continue
        numbers = _client_numbers(valeur)
        if numbers:
            reference = max(reference, max(numbers))
    if reference <= 0:
        # LIMITE ASSUMEE, pas un oubli : sans le moindre chiffre client, il
        # n'existe aucune echelle a laquelle rapporter les montants du document.
        # Une etude de marche sans previsionnel n'est donc pas couverte par ce
        # check — `_check_etat_chiffre_present` a deja statue pour le BP, seul
        # livrable ou la donnee est exigible.
        return []

    ceiling = reference * _MAGNITUDE_FACTOR
    failures: list[GateFailure] = []
    for section in sections:
        for match in _PROJECT_MONEY_RE.finditer(section.body):
            # `_amount_from_match` porte la normalisation d'unite partagee :
            # « 420 millions », « 420 M€ » et « 420 000 000 € » donnent le meme
            # montant. Un parsing local reintroduirait la divergence.
            absolute = _amount_from_match(match)
            if absolute is None:
                continue
            # UN MARCHÉ N'EST PAS BORNÉ PAR LE CHIFFRE D'AFFAIRES DU CLIENT.
            #
            # Business plan `b8da2640`, 13/08/2026 : le chapitre 6 refusé en
            # boucle sur « chiffre d'affaires annuel du secteur : 16,5 Md€ =
            # plus de 100× la référence client (430 000 €) ». La phrase est
            # JUSTE — un marché national est évidemment mille fois plus grand
            # qu'une boulangerie de quartier.
            #
            # La référence est le chiffre d'affaires du PROJET : elle borne les
            # montants du projet, pas ceux du marché qui l'entoure. Le contrôle
            # comparait deux grandeurs sans rapport, et son refus ne pouvait
            # jamais être satisfait : la cliente l'a dit en une phrase — « la
            # correction ne va jamais terminer ».
            #
            # On écarte donc les montants dont la PHRASE parle du marché, du
            # secteur ou de la filière. Le contrôle garde tout son sens là où
            # il sert : un montant du projet écrit en millions au lieu de
            # milliers.
            if _MONTANT_DE_MARCHE.search(_phrase_autour(section.body, match.start())):
                continue
            if absolute > ceiling:
                failures.append(GateFailure(
                    check="ordre_de_grandeur",
                    chapter_number=section.number,
                    detail=(
                        f"Montant hors d'échelle : {match.group(0).strip()!r} "
                        f"= {absolute:,.0f} €, soit plus de {_MAGNITUDE_FACTOR}× "
                        f"la référence client ({reference:,.0f} €). "
                        "Erreur d'unité probable (millions au lieu de milliers)."
                    ),
                ))
    return failures


# « résultat net d'année 1 », « CA An2 », « EBE an 3 », « Résultat net 2029 » :
# l'année que le document attribue au montant qu'il cite.
#
# `_YEAR_IN_MENTION_RE` la lisait ici, et ne connaissait que « an N / année
# N » — pas « 2029 » (29/09/2026, business plan `cb59cede`, ÉCLORE). Le
# contrôle inter-chapitres avait SA lecture, aveugle au même endroit. Il n'en
# reste qu'une : `checks_evangeline.annee_proche` (règle 5).


def _exercice_de_la_mention(
    mention: str, suite: str, premiere_annee: int | None
) -> int | None:
    """Le rang d'exercice que le document donne au montant qu'il cite.

    Cherché d'abord ENTRE le libellé et le montant (« Résultat net 2029 : X »),
    puis juste APRÈS le montant (« … de X en 2029 »). Une année civile n'est
    rangée que si le premier exercice du prévisionnel est connu ; sinon None,
    et la mention est jugée comme si elle ne datait rien — le comportement
    d'avant.
    """
    from .checks_evangeline import annee_proche, rang_d_exercice  # noqa: PLC0415

    annee = annee_proche(mention, pres_de=len(mention))
    if annee is None:
        annee = annee_proche(suite, pres_de=0)
    if annee is None:
        return None
    return rang_d_exercice(annee, premiere_annee)


#: Ce qui clôt la « suite » d'une mention : l'année qui date un montant le suit
#: de près (« 23 835,86 € en 2029 »), dans la même proposition.
_FIN_DE_SUITE = re.compile(r"[.;:!?|,\n]")
#: Assez pour qu'une plage (« … en moyenne sur 2027-2031 ») ne soit pas coupée
#: en deux et lue comme l'année 2027.
_LONGUEUR_SUITE = 40


def _suite_de_la_mention(texte: str, fin: int) -> str:
    """Les quelques mots qui suivent le montant, jusqu'à la ponctuation."""
    bout = texte[fin : fin + _LONGUEUR_SUITE]
    coupure = _FIN_DE_SUITE.search(bout)
    return bout[: coupure.start()] if coupure else bout


def _arrondi_a_l_unite(montant: float) -> float:
    """Arrondi commercial à l'unité — la moitié s'arrondit en s'éloignant de zéro.

    `round()` arrondit au pair (`round(50.5) == 50`) : ce n'est pas l'arrondi
    qu'écrit un prévisionnel.
    """
    return math.copysign(math.floor(abs(montant) + 0.5), montant)


def _meme_montant(document: float, reference: float) -> bool:
    """Le document dit-il le montant du brief, à l'arrondi à l'unité près ?

    29/09/2026, business plan `cb59cede` (ÉCLORE) : le brief donne un résultat
    net de « 50 € » (arrondi), le document « 49,96 € » (au centime). L'égalité
    stricte a signalé six fois cette différence d'arrondi, et renvoyé les
    chapitres 2, 11 et 19 en réécriture pour rien (règle 2). À l'inverse, la
    tolérance ne va pas au-delà de l'unité : 23 835,86 € n'est pas 23 224 €.
    """
    if document == reference:
        return True
    return (
        abs(document - reference) < 1
        and _arrondi_a_l_unite(document) == _arrondi_a_l_unite(reference)
    )


# « Une AUGMENTATION DE L'emprunt de 59 000 € » : 59 000 n'est pas l'emprunt,
# c'est de combien il varie. Un delta n'est pas une valeur — le confondre
# revient a accuser le document d'avoir change un chiffre qu'il n'a pas touche.
# Cas reel bloque a tort dans les annexes du BP SYNAPSES, sur une analyse de
# sensibilite que le brief demande explicitement.
_DELTA_AVANT_RE = re.compile(
    r"(?:augmentation|hausse|baisse|r[ée]duction|diminution|variation|majoration"
    r"|surco[ûu]t|[ée]cart|delta|suppl[ée]ment)\s+(?:de\s+|d['’])?(?:l['’]|la\s+|le\s+)?$",
    re.IGNORECASE,
)


def _est_un_delta(texte: str, position: int) -> bool:
    """Le montant qui suit est-il une VARIATION plutot qu'une valeur ?"""
    return bool(_DELTA_AVANT_RE.search(texte[max(0, position - 40) : position]))


def _est_un_scenario(phrase: str, expected: list[float]) -> bool:
    """La phrase COMPARE-t-elle au chiffre du brief, au lieu de le remplacer ?

    Un business plan bancaire DOIT contenir des variantes chiffrées : stress
    tests, sensibilité, scénarios de financement. Le brief SYNAPSES en demande
    explicitement. La tolérance zéro les interdisait toutes.

    Cas réel bloqué à tort : « emprunt additionnel de 59 000 € porté de
    920 000 € à 979 000 € ». Le document ne substitue rien — il cite la valeur
    du brief et raisonne dessus. Accuser ici, c'est reprocher au document de
    faire son travail.

    Règle : si la valeur du brief figure dans la MÊME phrase, le document la
    respecte et la discute ; il ne la remplace pas. Une hallucination, elle,
    pose son chiffre seul (« l'emprunt de 300 000 € structure le plan ») sans
    jamais mentionner la vraie valeur — et reste donc bloquée.
    """
    nombres = amounts_in(phrase)
    return any(any(_meme_montant(n, e) for e in expected) for n in nombres)


def _phrase_autour(texte: str, position: int) -> str:
    """La phrase qui contient la position donnée."""
    debut = max(texte.rfind(".", 0, position), texte.rfind("\n", 0, position)) + 1
    fin_point = texte.find(".", position)
    fin_ligne = texte.find("\n", position)
    candidats = [f for f in (fin_point, fin_ligne) if f != -1]
    fin = min(candidats) + 1 if candidats else len(texte)
    return texte[debut:fin]


def _mention_est_conforme(
    *,
    found: float,
    mention: str,
    expected: list[float],
    is_trajectory: bool,
    lo: float,
    hi: float,
    phrase: str = "",
    suite: str = "",
    premiere_annee: int | None = None,
    autres_series: Collection[float] = (),
) -> bool:
    """Le montant cité par le document est-il conforme au brief ?

    L'ANNÉE est le discriminant, et c'est elle qui résout la tension entre les
    deux erreurs possibles :

    - accuser à tort : le brief donne le CA An1, le document parle du CA An2 —
      une valeur différente est parfaitement légitime. Bloquer ici, c'est
      envoyer corriger un chiffre qui n'était pas faux (la boucle v3 -> v18) ;
    - ne rien voir : le brief donne le résultat net An1 = 44 245 €, le document
      écrit « résultat net d'année 1 : 21 874 € ». MÊME ANNÉE, autre valeur.
      C'est le défaut n°3 signalé par la cliente, et il doit bloquer.

    Sauter toute trajectoire à valeur unique — le correctif precedent —
    supprimait la premiere erreur mais rouvrait la seconde. Comparer année par
    année les traite toutes les deux.

    Les valeurs du brief sont chronologiques : `_extract_trajectories` les
    collecte dans l'ordre d'apparition, qui est l'ordre des années dans un
    prévisionnel.

    29/09/2026, business plan `cb59cede` (ÉCLORE), trois trous refermés :

    - l'ARRONDI : « 49,96 € » pour « 50 € » est le même montant
      (`_meme_montant`), et ne renvoie plus un chapitre en réécriture ;
    - l'année CIVILE : « Résultat net 2029 » est rangé à son exercice dès que
      `premiere_annee` est connue (`_premiere_annee_du_previsionnel`) ; la
      phrase qui « compare au brief » ne l'exempte alors que si elle cite la
      valeur de CET exercice — citer 8 040 € (2028) ne couvre pas 23 835,86 €
      (2029) ;
    - la FOURCHETTE : une mention sans année n'est plus admise au seul motif
      qu'elle tombe dans [min ; max] quand elle vaut exactement une AUTRE série
      connue (`autres_series` : EBE, CAF… du brief et du socle). « Résultat
      net : 8 772 € », c'est l'EBE 2028 recopié, pas un résultat plausible.
    """
    if any(_meme_montant(found, e) for e in expected):
        return True

    # Une VARIANTE n'est pas la valeur retenue : « Avec un chiffre d'affaires
    # inférieur de 10 %, le résultat net de 15 900 € en 2029 reste positif »,
    # « Sensibilité (CA −10 %) : résultat net 2029 : 15 900 € ». La consigne du
    # prévisionnel exige cette lecture ; le gate la refusait comme un résultat
    # faux (revue du 29/09/2026). Même phrase de scénario que le contrôle
    # inter-chapitres, lue au même endroit (règle 5).
    from .checks_evangeline import _PHRASE_DE_SCENARIO  # noqa: PLC0415

    if phrase and _PHRASE_DE_SCENARIO.search(phrase):
        return True

    rang = _exercice_de_la_mention(mention, suite, premiere_annee) if is_trajectory else None
    index = rang - 1 if rang is not None else None
    annee_du_brief = index is not None and 0 <= index < len(expected)

    # Le document COMPARE-t-il au chiffre du brief ? Alors il ne le remplace
    # pas : c'est un scenario, et un BP bancaire en exige. Quand l'année est
    # connue, c'est au chiffre de CETTE année qu'il doit se comparer.
    references = [expected[index]] if annee_du_brief and index is not None else expected
    if phrase and _est_un_scenario(phrase, references):
        return True

    # Un scalaire (investissement, emprunt) n'a qu'une valeur possible : toute
    # divergence est bloquante, sans fourchette ni exception d'année.
    if not is_trajectory:
        return False

    if rang is not None:
        if annee_du_brief and index is not None:
            # Année connue du brief : même montant, à l'arrondi près.
            return _meme_montant(found, expected[index])
        # Année hors du prévisionnel fourni : on ne sait pas juger, on n'accuse
        # pas. Ne pas savoir n'autorise pas à accuser.
        return True

    # Mention sans année. La valeur exacte d'une AUTRE série n'est pas une
    # valeur plausible de celle-ci, quelle que soit l'année.
    if any(_meme_montant(found, autre) for autre in autres_series):
        return False
    # Avec un seul point de référence (ou une trajectoire plate), impossible de
    # savoir de quelle année parle le document.
    if len(set(expected)) == 1:
        return True
    # Avec une trajectoire, une valeur intermédiaire reste plausible.
    return lo <= found <= hi


#: La série annuelle du socle (`<radical>_anN`) qui porte chaque fait client
#: pluriannuel — pour l'EXCLURE des « autres séries » de ce fait.
_SERIE_DU_SOCLE: dict[str, str] = {
    "ca_previsionnel": "ca_previsionnel",
    "ebe_previsionnel": "ebe",
    "resultat_net_previsionnel": "resultat_net",
    "taux_occupation": "taux_occupation",
}

#: Les faits client pluriannuels en MONNAIE : un montant de l'un peut être
#: recopié à la place de l'autre. Le taux d'occupation, un pourcentage, n'a pas
#: de voisin avec qui se confondre ; un scalaire (seuil, investissement) non
#: plus — « CA de 90 000 €, soit le seuil de rentabilité » est une phrase juste.
_TRAJECTOIRES_MONETAIRES: tuple[str, ...] = (
    "ca_previsionnel", "ebe_previsionnel", "resultat_net_previsionnel",
)

#: « 2027 2028 2029 2030 2031 », « 2027 | 2028 | 2029 » : l'en-tête d'un
#: prévisionnel écrit en années civiles. Trois années au moins : « saison
#: 2025-2026 » n'est pas un en-tête de tableau.
_SUITE_D_ANNEES = re.compile(
    r"(?<![\d.,'’/])(?:19|20)\d{2}"
    r"(?:[^\S\n]*[|/;,–—-]?[^\S\n]*(?:19|20)\d{2}){2,}(?![.,]?\d)"
)
_ANNEE_CIVILE = re.compile(r"(?:19|20)\d{2}")


def _series_annuelles_du_socle(donnees: Iterable[object]) -> dict[str, list[float]]:
    """Les séries annuelles MONÉTAIRES du socle, en unités de base, par radical."""
    from .rendu_word.donnees_graphiques import _RADICAL_ANNUEL  # noqa: PLC0415
    from .socle.schema import valeur_en_unites_de_base  # noqa: PLC0415

    series: dict[str, list[float]] = {}
    for donnee in donnees:
        serie = _RADICAL_ANNUEL.match(str(getattr(donnee, "id", "")))
        if serie is None:
            continue
        base = valeur_en_unites_de_base(
            float(getattr(donnee, "valeur", 0.0)), str(getattr(donnee, "unite", ""))
        )
        if base is not None:
            series.setdefault(serie.group("radical"), []).append(base[0])
    return series


def _premiere_annee_du_socle(donnees: Iterable[object]) -> int | None:
    """L'année du premier exercice selon le socle, si ses séries le disent TOUTES.

    `resultat_net_an3` daté 2029 dit que le plan part en 2027. Mais rien
    n'oblige un socle à dater ses exercices (une donnée calculée porte l'année
    du socle) : on n'en tire une année que si chaque donnée annuelle désigne la
    MÊME, sur deux exercices au moins. Un désaccord rend None — ranger « 2029 »
    à l'exercice d'à côté accuserait un chiffre juste (règle 2).
    """
    from .rendu_word.donnees_graphiques import _RADICAL_ANNUEL  # noqa: PLC0415

    rangs: set[int] = set()
    departs: set[int] = set()
    for donnee in donnees:
        identifiant = str(getattr(donnee, "id", ""))
        serie = _RADICAL_ANNUEL.match(identifiant)
        annee = getattr(donnee, "annee", None)
        if serie is None or not isinstance(annee, int):
            continue
        rang = int(identifiant[serie.end("radical") + len("_an") :])
        rangs.add(rang)
        departs.add(annee - rang + 1)
    if len(rangs) < 2 or len(departs) != 1:
        return None
    return departs.pop()


def _premiere_annee_du_brief(texte: str) -> int | None:
    """L'année du premier exercice selon l'en-tête du tableau du client.

    Une seule suite d'années consécutives, ou plusieurs qui commencent la même
    année ; deux débuts différents (un historique ET un prévisionnel), None.
    """
    departs: set[int] = set()
    for suite in _SUITE_D_ANNEES.finditer(texte):
        annees = [int(a) for a in _ANNEE_CIVILE.findall(suite.group(0))]
        if all(b == a + 1 for a, b in zip(annees, annees[1:], strict=False)):
            departs.add(annees[0])
    return departs.pop() if len(departs) == 1 else None


def _premiere_annee_du_previsionnel(
    job: GenerationJob, donnees_du_socle: Iterable[object]
) -> int | None:
    """L'année civile du premier exercice : ce qui range « 2029 » à l'exercice 3.

    Deux témoins, lus sans rien deviner : le socle (`resultat_net_an3` daté
    2029) et l'en-tête du tableau du client (« 2027 2028 2029 … »). S'ils se
    contredisent, None. Un plan ne part pas plus d'un an avant la commande :
    une suite plus ancienne est un historique, pas le prévisionnel.
    """
    candidats = {
        annee
        for annee in (
            _premiere_annee_du_socle(donnees_du_socle),
            _premiere_annee_du_brief(_brief_free_text(job)),
        )
        if annee is not None
    }
    cree = getattr(job, "created_at", None)
    if cree is not None:
        candidats = {annee for annee in candidats if annee >= cree.year - 1}
    return candidats.pop() if len(candidats) == 1 else None


def _autres_series(
    key: str, client_facts: dict[str, str], series_du_socle: dict[str, list[float]]
) -> list[float]:
    """Les montants des AUTRES séries annuelles connues, pour la clé `key`.

    Celles du brief (EBE, CA, résultat net) et celles du socle (CAF, EBE…),
    hors la série de `key` elle-même.
    """
    if key not in _TRAJECTOIRES_MONETAIRES:
        return []
    autres = [
        montant
        for autre in _TRAJECTOIRES_MONETAIRES
        if autre != key
        for montant in _client_numbers(client_facts.get(autre, ""))
    ]
    propre = _SERIE_DU_SOCLE.get(key)
    autres.extend(
        montant
        for radical, montants in series_du_socle.items()
        if radical != propre
        for montant in montants
    )
    return autres


def _contexte_des_series(job: GenerationJob) -> tuple[int | None, dict[str, list[float]]]:
    """Premier exercice du prévisionnel et séries annuelles du socle, pour ce job."""
    from .socle.services import socle_verrouille  # noqa: PLC0415

    socle = socle_verrouille(job)
    donnees: list[object] = list(socle.donnees) if socle is not None else []
    return (
        _premiere_annee_du_previsionnel(job, donnees),
        _series_annuelles_du_socle(donnees),
    )


def _check_numeric_coherence(
    job: GenerationJob, sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Tolérance zéro entre les chiffres du document et l'état client.

    Pour chaque fait client numérique, toutes les occurrences repérées dans
    le document doivent correspondre à un nombre du brief (exactement, ou
    dans la fourchette si le brief donne une trajectoire multi-années).
    """
    failures: list[GateFailure] = []
    client_facts = {
        fact.key: fact.value
        for fact in job.coherence_facts.filter(
            is_locked=True, provenance=FactProvenance.CLIENT
        )
    }
    contexte_des_series: tuple[int | None, dict[str, list[float]]] | None = None

    for key, patterns in _CLIENT_FACT_PATTERNS.items():
        client_value = client_facts.get(key, "")
        expected = _client_numbers(client_value)
        if not expected:
            continue  # pas de donnée client structurée pour cette clé

        # Le document est cherché avec `_MONEY` : une unité monétaire est
        # OBLIGATOIRE de ce côté. Le brief, lui, était lu par `amounts_in`, où
        # l'unité est facultative — d'où la comparaison d'un montant à des
        # nombres qui n'en sont pas. On ne juge pas sans référence opposable.
        if _exige_une_devise(patterns) and not _MONTANT_AVEC_DEVISE.search(client_value):
            failures.append(GateFailure(
                check="reference_client_illisible",
                # `None` et non `0` : un échec à zéro est routé vers le
                # chapitre 1 pour réécriture (`correction.py`), et aucune
                # réécriture ne fera apparaître un chiffre que le client n'a
                # pas donné. On paierait une reprise pour rien. Sans chapitre,
                # l'échec bloque la livraison et remonte au rapport — ce qui
                # est exactement ce qu'on veut : une action humaine.
                chapter_number=None,
                detail=(
                    f"{key} : le brief client ne donne aucun montant "
                    f"exploitable — sa réponse est en texte libre "
                    f"({_extrait(client_value)}). Le document ne peut donc pas "
                    "être confronté à une référence, et ce n'est pas au "
                    "rédacteur de la deviner : il faut obtenir le chiffre "
                    "auprès du client."
                ),
            ))
            continue

        libre = _reference_libre(key, client_value)
        if libre is not None and not libre:
            # La réponse à la question ne donne pas le fait — mais le client
            # peut l'avoir écrit AILLEURS dans son brief : « Apport personnel :
            # à définir » d'un côté, « 1600e investi dans le dev du MVP SaaS
            # déjà par Evangeline » dans son modèle de revenus (business plan
            # `9f8f144a`, corpus du 14/09/2026). Le gate accusait alors le
            # document d'un apport « que le client ne donne pas » — il le
            # donnait, deux champs plus loin (règle 2).
            ailleurs = _reference_libre(key, _brief_free_text(job, avec=key))
            if ailleurs:
                libre = ailleurs
        if libre:
            expected = libre
        is_trajectory = key in _TRAJECTORY_FACT_KEYS
        lo, hi = min(expected), max(expected)
        if is_trajectory and contexte_des_series is None:
            # Lu une fois, et seulement si une trajectoire est à juger.
            contexte_des_series = _contexte_des_series(job)
        premiere_annee, series_du_socle = contexte_des_series or (None, {})
        autres = _autres_series(key, client_facts, series_du_socle) if is_trajectory else []
        sans_reference_signale = False
        for section in sections:
            for pattern in patterns:
                for m in pattern.finditer(section.body):
                    found = _amount_from_match(m)
                    if found is None:
                        continue
                    # « augmentation de l'emprunt de 59 000 € » : un delta,
                    # pas la valeur de l'emprunt. Rien a comparer.
                    if _est_un_delta(section.body, m.start()):
                        continue
                    if libre is not None and not libre:
                        # La réponse libre ne donne pas ce fait : rien
                        # d'opposable, y compris un montant qu'elle contient
                        # pour autre chose. On dit ce qui manque, une fois,
                        # sans chapitre à réécrire.
                        if not sans_reference_signale:
                            sans_reference_signale = True
                            failures.append(GateFailure(
                                check="reference_client_illisible",
                                chapter_number=None,
                                detail=(
                                    f"{key} : le document dit {m.group(0).strip()!r}, "
                                    "et la réponse du client à cette question ne "
                                    f"donne aucun montant de {key} "
                                    f"({_extrait(client_value)}). "
                                    "Il faut obtenir le chiffre auprès du client."
                                ),
                            ))
                        continue
                    if _mention_est_conforme(
                        found=found,
                        mention=m.group(0),
                        expected=expected,
                        is_trajectory=is_trajectory,
                        lo=lo,
                        hi=hi,
                        phrase=_phrase_autour(section.body, m.start()),
                        suite=_suite_de_la_mention(section.body, m.end()),
                        premiere_annee=premiere_annee,
                        autres_series=autres,
                    ):
                        continue
                    failures.append(GateFailure(
                        check="coherence_chiffree",
                        chapter_number=section.number,
                        detail=(
                            # `m.group(0)` et non `m.group(1)` : le groupe 1
                            # ne porte que les chiffres, sans l'unite. Le
                            # message annoncait « document dit '3' » pour un
                            # document disant « 3 M€ » — un motif introuvable
                            # dans le texte, qui envoie chercher a cote.
                            f"{key} : le document dit {m.group(0).strip()!r} "
                            f"(soit {found:,.0f}), le brief client dit "
                            f"{_extrait(client_value)}"
                        ),
                    ))
    return failures


def _check_arithmetique(
    sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Refait les opérations que le document POSE lui-même.

    Demande de la cliente, 13/08/2026 : « vérifier automatiquement tous les
    calculs simples : pourcentages, ratios, taux de conversion, marges,
    évolutions, parts de marché, additions, moyennes et projections ».

    Le déclencheur est mesuré : « 102 / 50 000 000 = 0,000204 % », écrit douze
    fois dans un business plan. L'unité fautive est réparée à la source ; ce
    contrôle attrape la classe entière — un résultat qui ne découle pas de ses
    propres termes, quelle qu'en soit la cause.

    Ne juge QUE les opérations explicites, celles dont le texte donne les deux
    termes et le résultat. Deviner un terme manquant produirait des motifs
    faux, et ce projet a mesuré ce qu'ils coûtent.
    """
    from .arithmetique import totaux_faux, variations_fausses, verifier  # noqa: PLC0415

    failures: list[GateFailure] = []
    for section in sections:
        for faute in verifier(section.body):
            failures.append(GateFailure(
                check="calcul_faux",
                chapter_number=section.number,
                detail=str(faute),
            ))
        # Les tableaux qui ANNONCENT un total : la somme se refait, elle aussi.
        for total in totaux_faux(section.body):
            failures.append(GateFailure(
                check="calcul_faux",
                chapter_number=section.number,
                detail=str(total),
            ))
        # Et ceux qui annoncent une ÉVOLUTION entre deux années : la division
        # se refait. `verifier` ne lit que la prose, et les trois nombres du
        # défaut du 26/10/2026 — 2,7 Md€, 2,1 Md€, « −6 % » — vivaient dans
        # trois colonnes.
        for variation in variations_fausses(section.body):
            failures.append(GateFailure(
                check="calcul_faux",
                chapter_number=section.number,
                detail=str(variation),
            ))
    return failures


def _check_sources_coherentes(
    sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Une meme donnee ne peut pas venir de deux sources differentes.

    Demande de la cliente, 13/08/2026 : « tester les coherences interchapitres
    toujours niveau chiffres ET sources ». La coherence des CHIFFRES etait
    controlee depuis longtemps ; celle des SOURCES ne l'etait pas.

    Le motif porte sur le DOCUMENT, pas sur un chapitre : la divergence n'existe
    qu'entre deux endroits, et l'accrocher a l'un des deux enverrait corriger
    au hasard.
    """
    from .arithmetique import sources_divergentes  # noqa: PLC0415

    return [
        GateFailure(check="source_divergente", detail=str(divergence))
        for divergence in sources_divergentes([s.body for s in sections])
    ]


def _check_agregats(
    sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Un total annoncé sur un ensemble d'acteurs, contre la somme de ses parts.

    Étude de concurrence `3a4df56c`, relevée par la cliente le 18/08/2026 :
    « 2,7 % capté par les onze concurrents recensés », alors que les onze parts
    détaillées ailleurs font 0,479 %. Elle a refait l'addition au millième près.

    Le motif porte sur le DOCUMENT et non sur un chapitre : la contradiction
    n'existe qu'entre la phrase et la colonne, qui vivent dans deux chapitres
    différents.
    """
    from .arithmetique import agregats_faux  # noqa: PLC0415

    return [
        GateFailure(check="agregat_faux", detail=str(faute))
        for faute in agregats_faux([s.body for s in sections])
    ]


def _check_trajectoires(
    sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Une trajectoire ne change pas d'arrivée en cours de document.

    Étude de marché `f0064333`, relevée par la cliente le 18/08/2026 : « il y a
    une incohérence importante entre 600 et 800 adhérents en année 3. Il faut
    choisir une seule trajectoire et la reprendre partout de manière
    identique. »

    Le motif désigne le chapitre de la mention ISOLÉE — c'est elle qu'il faut
    réécrire, et la boucle de correction régénère le chapitre qu'on lui nomme.
    """
    from .arithmetique import trajectoires_divergentes  # noqa: PLC0415

    divergentes = trajectoires_divergentes([s.body for s in sections])
    return [
        GateFailure(
            check="trajectoire_divergente",
            chapter_number=(
                sections[d.chapitre].number
                if d.chapitre is not None and d.chapitre < len(sections)
                else None
            ),
            detail=str(d),
        )
        for d in divergentes
    ]


def _check_verticales(
    job: GenerationJob, sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Chaque verticale d'activité du brief doit apparaître dans le livrable."""
    fact = job.coherence_facts.filter(
        is_locked=True, provenance=FactProvenance.CLIENT, key="verticales"
    ).first()
    if fact is None or not fact.value.strip():
        return []

    verticales = [v.strip() for v in re.split(r"[/,;]|\n", fact.value) if v.strip()]
    if not verticales:
        return []

    full_text = _strip_accents_lower("\n".join(s.body for s in sections))
    failures: list[GateFailure] = []
    for verticale in verticales:
        needle = _verticale_needle(verticale)
        if needle and not _verticale_present(needle, full_text):
            failures.append(GateFailure(
                check="verticales",
                detail=(
                    f"Verticale du brief absente du livrable : {verticale!r}. "
                    "Le remplacement silencieux d'une activité client par un "
                    "modèle générique est interdit."
                ),
            ))
    return failures


def _check_truncation(sections: tuple[RenderedSection, ...]) -> list[GateFailure]:
    from .qa import detect_violations  # import local : éviter le cycle qa->gate

    failures: list[GateFailure] = []
    for section in sections:
        violations = detect_violations(section.body, prompt_key="", chapter_number=section.number)
        for v in violations:
            if v.name in _BLOCKING_TRUNCATION:
                failures.append(GateFailure(
                    check="troncature",
                    chapter_number=section.number,
                    detail=f"{v.name}: {v.detail}",
                ))
    return failures


def _check_fourchettes(
    job: GenerationJob, sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Aucune fourchette monetaire ni de pourcentage dans le livrable.

    Regle stricte pour BP / STR : chaque valeur est unique. En EC, une plage
    n'est admise que pour un CA ou une part ESTIMES, avec sa valeur retenue
    dans la meme phrase ou en trois colonnes de tableau (cahier des charges
    6.2 — audit du 14/09/2026, A1). En EM
    (manuel Evangeline juillet 2026, §3), une fourchette serree et
    coherente est autorisee (« entre 1 000 et 1 400 »), les taux/% sont
    en valeur fixe unique. Cette nuance ne se detecte pas fiablement en
    regex, elle est desormais controlee par les CHECK Sonnet 1/5/6/7 du
    module `checks_blocs.py`. On skippe donc ce check pour EM.
    """
    if str(job.deliverable_type) == DeliverableType.MARKET_STUDY:
        return []

    from .checks_evangeline import detecter_fourchettes  # noqa: PLC0415

    admises: frozenset[tuple[float, float, str]] | None = None
    du_client: frozenset[tuple[float, str]] | None = None
    failures: list[GateFailure] = []
    for section in sections:
        du_chapitre: frozenset[tuple[float, str]] | None = None
        for f in detecter_fourchettes(
            section.number, section.body,
            deliverable_type=str(job.deliverable_type),
        ):
            if admises is None:
                admises = _plages_du_client(job) | _trajectoires_du_socle(job)
            if _cle_de_plage(f.borne_basse, f.borne_haute, f.unite) in admises:
                continue
            if du_client is None:
                from .verification.services import valeurs_du_client  # noqa: PLC0415

                du_client = valeurs_du_client(job)
            if du_chapitre is None:
                du_chapitre = _valeurs_hors_plages(section.body)
            failures.append(GateFailure(
                check="fourchette_interdite",
                chapter_number=f.chapitre,
                detail=_motif_de_fourchette(
                    f.extrait, f.borne_basse, f.borne_haute, f.unite, du_client,
                    du_chapitre,
                ),
            ))
    return failures


def _valeurs_hors_plages(texte: str) -> frozenset[tuple[float, str]]:
    """Les valeurs qu'un chapitre écrit SEULES, ses plages retirées.

    Étude de la concurrence `a5478349` (19/12/2026), chapitre 6 : le tableau
    des coûts porte « Entrée de gamme (4 €) », « Milieu de gamme (12 €) »,
    « Haut de gamme (35 €) », et trois lignes plus bas le prix envisageable
    s'écrit « 4 € à 35 € selon gamme ». Les deux bornes sont des valeurs que
    le chapitre donne lui-même, une par gamme : la plage les résume. Les
    plages sont retirées avant la lecture, sinon chaque plage se prouverait
    elle-même (règle 2).
    """
    from .checks_evangeline import (  # noqa: PLC0415
        _FOURCHETTE_MONETAIRE,
        _FOURCHETTE_POURCENTAGE,
    )
    from .verification.services import valeurs_avec_unite  # noqa: PLC0415

    # Les balises d'abord : `<td style="width:25%">` n'est pas une valeur que
    # le lecteur trouvera dans le chapitre (règle 2, corollaire de la règle 9).
    sans_plages = re.sub(r"<[^>]*>", " ", texte)
    for motif in (_FOURCHETTE_MONETAIRE, _FOURCHETTE_POURCENTAGE):
        sans_plages = motif.sub(" ", sans_plages)
    return valeurs_avec_unite(sans_plages)


# ── Une plage que le client a écrite ─────────────────────────────────────────
#
# Corpus du 15/09/2026. La cliente écrit elle-même « le modèle B2B fonctionne par
# abonnement et crédits, actuellement de 129 € à 429 €/mois, selon le nombre de
# livrables inclus » (`5c5e91b9`), ou « budget de consultation 100-300 € »
# (`f8a29b66`). Le document qui reprend « de 129 à 429 € par mois » cite le
# client ; lui imposer une valeur unique, c'est faire inventer au correcteur un
# chiffre que personne n'a donné — et le motif était routé vers une réécriture
# payée (règle 2).
#
# Ce qui n'est PAS exempté, et c'est la décision du 14/09/2026 : trois prix
# DISTINCTS du brief (60 € à distance, 65 € en atelier, 75 € à domicile)
# résumés par le rédacteur en « 60 à 75 €/h ». La plage efface les prix, et la
# consigne exige « UN prix par variante » (voir
# `test_les_consignes_ne_fabriquent_pas_de_fourchettes.py`). Une première
# version de ce correctif admettait deux montants du client VOISINS : elle
# rouvrait ce cas, et laissait passer « de 15 à 2 500 euros » dès que le client
# citait un panier à 15 € près d'un forfait à 2 500 € (relecture du 15/09).
#
# La plage du client est donc lue par le MÊME détecteur que celle du document
# (règle 5) : une forme qu'il ne tiendrait pas pour une plage dans le livrable
# — « Mois 1 - 1 500 € », « passer de 120 000 € à 157 500 € », « 12 € et 29 € »
# — n'en est pas une chez le client non plus.

#: « 129 € à 429 € » : l'unité répétée après la borne basse. Le détecteur ne
#: lit l'unité qu'en fin de plage ; on la retire de la borne basse pour qu'il
#: voie ce que le client a écrit, sans rien changer d'autre.
#:
#: Devant « à » et « et » seulement, jamais devant un tiret : « 12 € - 19 € -
#: 29 € » est une LISTE de prix, et, l'unité retirée, le détecteur y lisait une
#: plage « 19 - 29 € » que le client n'a pas écrite (mesure du 15/09/2026,
#: `db0d9508`). « 100-300 € » n'a pas d'unité à retirer.
_UNITE_DE_LA_BORNE_BASSE = re.compile(
    rf"(\d)(?:{SPACE_CLASS})*(?:Mds€|Md€|M€|k€|€|euros?\b|EUR\b|%)"
    rf"(?=(?:{SPACE_CLASS})*(?:[aà]|et)(?:{SPACE_CLASS})+\d)",
    re.IGNORECASE,
)

_MEME_UNITE = {"€": "eur", "euro": "eur", "euros": "eur", "eur": "eur"}


def _cle_de_plage(basse: str, haute: str, unite: str) -> tuple[float, float, str] | None:
    bas, haut = parse_number(basse), parse_number(haute)
    if bas is None or haut is None:
        return None
    forme = unite.casefold()
    return round(bas, 2), round(haut, 2), _MEME_UNITE.get(forme, forme)


def _plages_du_client(job: GenerationJob) -> frozenset[tuple[float, float, str]]:
    """Les plages que le client a écrites, dans son brief ou ses documents."""
    from .checks_evangeline import detecter_fourchettes  # noqa: PLC0415
    from .documents_client import texte_des_documents  # noqa: PLC0415
    from .verification.services import _brief_complet  # noqa: PLC0415

    texte = _UNITE_DE_LA_BORNE_BASSE.sub(
        r"\1", f"{_brief_complet(job)}\n\n{texte_des_documents(job)}"
    )
    return frozenset(
        cle
        for plage in detecter_fourchettes(0, texte)
        if (cle := _cle_de_plage(plage.borne_basse, plage.borne_haute, plage.unite))
    )


def _motif_de_fourchette(
    extrait: str,
    basse: str,
    haute: str,
    unite: str,
    du_client: Collection[tuple[float, str]],
    du_chapitre: Collection[tuple[float, str]] = (),
) -> str:
    """Le motif d'une fourchette, qui dit COMMENT la corriger quand c'est connu.

    « Le document doit citer un chiffre unique » ne disait pas lequel. Quand
    les deux bornes sont des valeurs que le client donne SÉPARÉMENT, la plage
    résume des variantes : le brief du business plan `7567ca2f` (15/09/2026)
    donne un coût variable par livrable — 7 €, 6 €, 6 €, 4 € — et un tarif par
    offre — 149 €, 149 €, 185 €, 195 € — et le document écrivait « 4 à 7 € »,
    « 149-195 € ». Deux passes de relecture sans converger : la consigne de
    réécriture demandait un chiffre unique, que personne n'avait décidé.
    """
    from .verification.services import famille_d_unite  # noqa: PLC0415

    motif = f"Fourchette detectee : « {extrait} ». "
    famille = famille_d_unite(unite)
    # En unités de base, comme les valeurs du client : « 4 à 7 k€ » face à
    # « 7 000 € » (relecture du lot 81).
    facteur = 1.0 if famille == "%" else (parse_amount("1", unite) or 1.0)
    bas, haut = parse_number(basse), parse_number(haute)
    bornes = (
        {(round(bas * facteur, 2), famille), (round(haut * facteur, 2), famille)}
        if bas is not None and haut is not None
        else None
    )
    if bornes is not None and bornes <= set(du_client):
        return motif + (
            "Le client donne ces valeurs SÉPARÉMENT, chacune pour une variante : "
            "écris chaque valeur avec ce qu'elle désigne (une ligne ou une case "
            "par variante) au lieu de les résumer en plage."
        )
    # `a5478349` (19/12/2026) : les bornes ne viennent pas du brief, mais le
    # chapitre les écrit lui-même une par une ailleurs (« Entrée de gamme
    # (4 €) », « Haut de gamme (35 €) »). « Un chiffre unique » ne se décide
    # pas quand il y a trois gammes : la relecture a retouché le chapitre sans
    # lever le motif. La formule reste conditionnelle — deux valeurs présentes
    # ailleurs peuvent aussi être une coïncidence, et le motif ne doit pas
    # affirmer ce qu'il n'a pas lu (règle 2).
    if bornes is not None and bornes <= set(du_chapitre):
        return motif + (
            "Ce chapitre écrit déjà ces deux valeurs SÉPARÉMENT ailleurs. Si "
            "ce sont les valeurs de variantes distinctes (une gamme, une "
            "formule, un produit), écris chaque valeur avec ce qu'elle désigne, "
            "valeurs intermédiaires comprises, au lieu de les résumer en plage ; "
            "sinon écris la seule valeur retenue."
        )
    return motif + "Le document doit citer un chiffre unique, decide et source, pas une plage."


def _trajectoires_du_socle(job: GenerationJob) -> frozenset[tuple[float, float, str]]:
    """Deux valeurs d'une MÊME série annuelle du socle, à deux exercices.

    Corpus du 15/09/2026 : « le chiffre d'affaires prévisionnel en progression
    de 320 000 à 430 000 euros entre la première et la troisième année »
    (`b8da2640`), « la progression de 320 000 à 430 000 euros sur trois
    exercices (soit 34,4 %) » (`73dde3ab`). 320 000 et 430 000 sont
    `ca_previsionnel_an1` et `ca_previsionnel_an3` : un départ et une arrivée,
    pas une valeur hésitante.

    Le mot ne tranche pas — « une progression de 3 à 5 % » peut dire une plage,
    et « une hausse de 3 à 5 % » en est une (décision du 14/09). La série, si :
    deux exercices d'une même grandeur, verrouillés au socle. Le radical est lu
    par la convention `<serie>_anN` du référentiel, celle du rendu (règle 5).
    """
    from .rendu_word.donnees_graphiques import _RADICAL_ANNUEL  # noqa: PLC0415
    from .socle.services import socle_verrouille  # noqa: PLC0415

    socle = socle_verrouille(job)
    if socle is None:
        return frozenset()
    # Les exercices se distinguent par leur IDENTIFIANT (`_an1`, `_an3`), pas
    # par `annee` : rien n'oblige un socle à dater différemment ses exercices.
    series: dict[tuple[str, str], dict[str, float]] = {}
    for donnee in socle.donnees:
        serie = _RADICAL_ANNUEL.match(donnee.id)
        if serie is None:
            continue
        unite = donnee.unite.casefold()
        series.setdefault((serie.group("radical"), _MEME_UNITE.get(unite, unite)), {})[
            donnee.id
        ] = round(donnee.valeur, 2)
    return frozenset(
        (depart, arrivee, unite)
        for (_radical, unite), points in series.items()
        for exercice_a, depart in points.items()
        for exercice_b, arrivee in points.items()
        if exercice_a != exercice_b and depart != arrivee
    )


# _check_concurrents_ec : migre dans `strategies/ec.py` (etape 6).
# La logique est desormais portee par la ECStrategy, appelee via
# `_check_strategie_livrable`. Regle 4 : chaque livrable a son manuel.


# _check_piliers_strategie : migre dans `strategies/str_.py` (etape 5).
# La logique est desormais portee par la STRStrategy, appelee via
# `_check_strategie_livrable`. Regle 4 : chaque livrable a son manuel.


def _check_post_rendu(
    sections: tuple[RenderedSection, ...],
    *,
    deliverable_type: str = "",
) -> list[GateFailure]:
    """Verifications transverses sur le rendu final.

    Pour EM (manuel Evangeline juillet 2026), on conserve uniquement les
    GARDES-CATASTROPHE deterministes :
      - troncature (chapitre coupe mid-phrase — bug reel WAOME 21/07/2026)
      - sources absent/vide ou URL bidon (example.com, source.fr...)
    Les autres regles historiques (doublons de titres, desaccords « trois
    familles » vs 4 items, ton publicitaire, prudence juridique) sont
    couvertes en amont par le nouveau charter (voix EVKHA §3) et par les
    CHECK Sonnet inter-blocs, qui evaluent le sens en langage naturel.
    Les conserver ici cree des faux positifs bloquants sur des livrables
    conformes au manuel.

    Pour BP/EC/STR : tous les checks restent actifs (manuel ne les couvre pas).
    """
    from .checks_post_rendu import (  # noqa: PLC0415
        detecter_demandes_contredites,
        detecter_desaccords_numeriques,
        detecter_doublons_titres,
        detecter_prudence_juridique,
        detecter_sources_non_tracables,
        detecter_ton_publicitaire,
        detecter_troncatures,
    )

    is_em = deliverable_type == DeliverableType.MARKET_STUDY

    triplets = [(s.number, s.title, s.body) for s in sections]

    failures: list[GateFailure] = []
    for t in detecter_troncatures(triplets):
        failures.append(GateFailure(
            check="troncature_rendu",
            chapter_number=t.chapitre,
            detail=(
                f"Chapitre « {t.titre} » tronque : la derniere ligne ne se "
                f"termine pas par une ponctuation forte. Fin capturee : "
                f"« ...{t.fin_capturee} ». Perte probable de contenu client."
            ),
        ))
    for s in detecter_sources_non_tracables(triplets):
        # Pour EM : on garde absent, vide, url_bidon (garde-catastrophe).
        # On retire ratio_faible : le manuel ne fixe pas de ratio et les
        # CHECK Sonnet 8 (bloc H) + FINAL evaluent la traçabilite en langage
        # naturel.
        if is_em and s.motif == "ratio_faible":
            continue
        failures.append(GateFailure(
            check=f"sources_non_tracables_{s.motif}",
            chapter_number=s.chapitre,
            detail=s.detail,
        ))

    # AVANT le retour anticipé de l'étude de marché : la contradiction vaut
    # pour les QUATRE livrables. Le chapitre de validation des demandes existe
    # partout — EC 8, stratégie 19, étude de marché 22, business plan 20 — et
    # le contrôle des statuts ne vivait que dans la strategy EC, où il
    # vérifiait seulement qu'UN statut existe, jamais qu'il soit vrai.
    #
    # « Les canaux d'acquisition sont bien analysés au chapitre 3 puis
    # déclarés non traités au chapitre 8 » (cliente, 11/08/2026, sur une étude
    # notée 8,5/10). Un point annoncé puis déclaré non traité est pire qu'un
    # point absent : il fait douter de tout le reste.
    for contradiction in detecter_demandes_contredites(triplets):
        failures.append(GateFailure(
            check="demande_contredite",
            chapter_number=contradiction.chapitre,
            detail=contradiction.detail,
        ))

    if is_em:
        return failures

    # BP/EC/STR : anciens checks conserves.
    for d in detecter_doublons_titres(triplets):
        failures.append(GateFailure(
            check="doublon_titre",
            chapter_number=d.chapitre,
            detail=(
                f"Titre « {d.intitule} » apparait {d.occurrences} fois dans "
                f"le meme chapitre. Verifier l'assemblage."
            ),
        ))
    for n in detecter_desaccords_numeriques(triplets):
        failures.append(GateFailure(
            check="desaccord_numerique",
            chapter_number=n.chapitre,
            detail=n.detail,
        ))
    corpus_par_chapitre = {s.number: s.body for s in sections}
    titres_par_chapitre = {s.number: s.title for s in sections}
    for t in detecter_ton_publicitaire(
        corpus_par_chapitre, titres_par_chapitre=titres_par_chapitre,
    ):
        failures.append(GateFailure(
            check="ton_publicitaire",
            chapter_number=t.chapitre,
            detail=(
                f"Expression au ton publicitaire detectee : « {t.expression} ». "
                f"Contexte : « ...{t.extrait}... ». Un livrable bancaire reste "
                "descriptif et source — supprimer le superlatif ou le "
                "remplacer par un fait chiffre."
            ),
        ))
    for r in detecter_prudence_juridique(
        corpus_par_chapitre, titres_par_chapitre=titres_par_chapitre,
    ):
        failures.append(GateFailure(
            check=f"prudence_juridique_{r.categorie}",
            chapter_number=r.chapitre,
            detail=r.detail + f" Extrait : « ...{r.extrait}... ».",
        ))
    return failures


def _check_strategie_livrable(
    job: GenerationJob, sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Delegue les checks specifiques du livrable a sa strategy dediee.

    Chaque type de livrable (EM, EC, BP, STR) a sa propre logique metier
    exposee via `strategies/`. Cette porte d'entree unique appelle
    `problemes_de_coherence` sur la strategy — un livrable qui n'a pas
    encore de strategy dediee retombe sur le fallback neutre, aucune
    regression.

    C'est ici que passent les checks arithmetiques EM (TCAC recalcule,
    ratios), et bientot les checks BP (charges obligatoires, IS bracket),
    EC (matrice concurrentielle) et STR (piliers traites).
    """
    from .strategies import get_strategy  # noqa: PLC0415

    corpus = {s.number: s.body for s in sections}
    strategy = get_strategy(str(job.deliverable_type))
    return [
        GateFailure(
            check=f"strategy_{strategy.deliverable_type}_{p.categorie}",
            chapter_number=p.chapitre,
            detail=p.detail,
        )
        for p in strategy.problemes_de_coherence(job, corpus)
    ]


def _part_de_la_mediane() -> str:
    """La fraction de la médiane qui fait le plancher, lue dans le détecteur.

    Le motif ne peut pas annoncer une autre fraction que celle qui a jugé
    (règle 5).
    """
    from .checks_evangeline import _PLANCHER_RATIO_VOISINS  # noqa: PLC0415

    return f"{_PLANCHER_RATIO_VOISINS:.0%}".replace("%", " %")


def _volumes_du_modele(
    job: GenerationJob, sections: tuple[RenderedSection, ...]
) -> dict[int, int]:
    """Le volume attendu de chaque chapitre, en signes, selon le modèle de référence.

    Vide quand le modèle ne couvre pas ce livrable, ou qu'il est illisible : le
    détecteur retombe alors sur la seule comparaison aux voisins. Ne lève
    jamais — un volume de référence manquant affaiblit un contrôle, il ne doit
    pas faire tomber le gate entier.
    """
    try:
        from .modele.chargement import (  # noqa: PLC0415
            chapitre_du_modele,
            dosage_attendu,
            modele_couvre,
        )

        if not modele_couvre(str(job.deliverable_type)):
            return {}
        volumes: dict[int, int] = {}
        for section in sections:
            chapitre = chapitre_du_modele(section.number)
            if chapitre is None:
                continue
            # ZÉRO est une information, pas une absence : le chapitre 9 d'une
            # étude de marché (« Les 12 chiffres clés ») n'a AUCUN bloc de
            # paragraphe au modèle — c'est une grille de chiffres. L'écarter
            # ici le renvoyait à la comparaison aux voisins, c'est-à-dire à
            # des chapitres de prose (règle 1 : une donnée absente et une
            # donnée nulle ne se confondent pas).
            volumes[section.number] = dosage_attendu(chapitre).signes
        return volumes
    except Exception:  # noqa: BLE001 — un repère absent ne fait pas tomber le gate
        import logging  # noqa: PLC0415

        logging.getLogger(__name__).exception(
            "Volumes du modèle illisibles (job %s)", job.id
        )
        return {}


def _check_chapitres_avortes(
    job: GenerationJob, sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Ralph Wiggum : un chapitre trop court, declare fini quand meme.

    Le runner passe `ChapterStatus.DONE` sans regarder la longueur, et le
    check `_check_truncation` cible la coupure a mi-phrase, pas le contenu
    indigent. Un chapitre de 900 mots qui en rend 250 est objectivement
    avorte, quel qu'en soit le motif (fenetre de contexte, refus du modele,
    exception avalee). On plancher a 30 % du `max_words` du blueprint.
    """
    from .blueprints import chapters_for_deliverable  # noqa: PLC0415
    from .checks_evangeline import detecter_chapitres_avortes  # noqa: PLC0415

    plafonds: dict[int, tuple[str, int]] = {
        bp.number: (bp.title, bp.max_words)
        for bp in chapters_for_deliverable(job.deliverable_type)
    }
    entrees = [
        (s.number, plafonds.get(s.number, (s.title, 0))[0], s.body,
         plafonds.get(s.number, ("", 0))[1])
        for s in sections
    ]
    failures: list[GateFailure] = []
    for a in detecter_chapitres_avortes(entrees, _volumes_du_modele(job, sections)):
        failures.append(GateFailure(
            check="chapitre_avorte",
            chapter_number=a.chapitre,
            # « 644 mots pour un plafond de 671 (soit 96 %). Contenu indigent »
            # (étude `5892daa5`, corpus du 15/09/2026) : 671 est un PLANCHER,
            # 40 % de la médiane du document, et le motif le nommait plafond —
            # un lecteur y lisait un chapitre presque complet déclaré vide. Un
            # motif qu'on ne peut pas vérifier en le lisant ne se corrige pas
            # (règle 2).
            detail=(
                f"Chapitre {a.chapitre} ({a.titre}) : {a.mots_rendus} mots, sous "
                f"le plancher de {a.mots_attendus} — {_part_de_la_mediane()} de la "
                f"médiane des chapitres de ce document ({a.mediane} mots). Il est "
                "nettement plus court que ses voisins : développe-le au niveau "
                "des autres chapitres."
            ),
        ))
    return failures


def _valeurs_de_scenario(job: GenerationJob | None) -> list[float]:
    """Les valeurs du scénario de sensibilité que la mémoire a calculées, en euros.

    Ne lève jamais : sans mémoire, le contrôle juge comme avant.
    """
    if job is None:
        return []
    try:
        from .memoire.services import memoire_de_relecture  # noqa: PLC0415
        from .relecture.valeurs import en_euros  # noqa: PLC0415

        memoire = memoire_de_relecture(job)
        if memoire is None:
            return []
        return [
            euros for fait in memoire.faits.values()
            if "_moins_" in fait.id and (euros := en_euros(fait)) is not None
        ]
    except Exception:  # noqa: BLE001 — un filtre ne doit pas arrêter le gate
        import logging  # noqa: PLC0415

        logging.getLogger(__name__).exception(
            "Scénarios de sensibilité illisibles pour le job %s", job.id
        )
        return []


def _check_chiffre_contre_chiffre(
    sections: tuple[RenderedSection, ...],
    scenarios: Collection[float] = (),
) -> list[GateFailure]:
    """Un meme libelle chiffre = une seule valeur dans tout le document.

    Constat sur le BP SYNAPSES relu par Evangeline : tresorerie de 3 328 458 €
    contre 328 458 €, fin d'annee 1 a 168 622 puis 163 672, seuil de
    rentabilite avec trois valeurs concurrentes. Le gate comparait le document
    au brief, il ne comparait pas le chapitre 15 au chapitre 8. On le fait ici.
    """
    from .checks_evangeline import collecter_mentions, detecter_divergences  # noqa: PLC0415

    mentions = []
    for section in sections:
        mentions.extend(collecter_mentions(section.number, section.body))
    # Business plan de test `68b6ab61` (19/11/2026), SEUL motif bloquant du
    # document : « resultat_net (annee 2028) : 13 002 € (ch. 16) — "En 2028, le
    # même choc de 10 % laisse un résultat net de 13 002 €" ; 23 335 € (ch. 18) ».
    # 13 002 € est le résultat net du scénario à −10 %, que la mémoire calcule et
    # que le chapitre 16 doit écrire. `_PHRASE_DE_SCENARIO` reconnaît « baisse »,
    # « recul », « repli » — pas « choc », ni le mot suivant qu'un rédacteur
    # trouvera (règle 4). La VALEUR, elle, ne trompe pas : ce que la mémoire a
    # calculé pour le scénario n'est pas une seconde valeur du prévisionnel.
    # La relecture applique déjà ce critère (`relecture.tableaux._series_datees`).
    mentions = [
        m for m in mentions
        if not any(abs(m.montant_base - s) <= max(1.0, 0.005 * abs(s)) for s in scenarios)
    ]

    failures: list[GateFailure] = []
    for div in detecter_divergences(mentions):
        failures.append(GateFailure(
            check="coherence_chiffree",
            chapter_number=div.mentions[0].chapitre,
            detail=(
                f"Valeurs divergentes pour un meme libelle : {div.resume}. "
                "Une seule methode de calcul et un seul chiffre par libelle "
                "dans le document."
            ),
        ))
    return failures


def _check_blocs_evangeline(job: GenerationJob) -> list[GateFailure]:
    """Un CHECK de bloc reste-t-il en echec non resolu ?

    Manuel EVKHA, repete a la fin de CHAQUE bloc (pp. 8-16) : « Si une reponse
    est non : corriger le bloc concerne, refaire le controle, puis seulement
    continuer. » Et p.17, « Livraison autorisee » : « La livraison est possible
    uniquement lorsque le fond, les chiffres, les demandes client, les sources,
    la continuite et la presentation sont tous valides. »

    Le runner rejoue le bloc une fois ; si le CHECK echoue encore, il ouvre un
    incident. Avant ce garde-fou, cet incident etait purement informatif : le
    document partait quand meme chez le client avec un controle non valide.
    Desormais il BLOQUE la livraison. L'admin qui traite l'incident (statut
    ACKNOWLEDGED/RESOLVED) rend la livraison possible — c'est la traduction du
    « corriger, refaire le controle, puis seulement continuer ».
    """
    from monitoring.models import IncidentStatus, OperationalIncident  # noqa: PLC0415

    from .checks_blocs import INCIDENT_TYPE_CHECK_BLOC  # noqa: PLC0415

    ouverts = OperationalIncident.objects.filter(
        job=job,
        status=IncidentStatus.OPEN,
        details__type=INCIDENT_TYPE_CHECK_BLOC,
    )

    failures: list[GateFailure] = []
    for incident in ouverts:
        details = incident.details or {}
        chapitres = details.get("chapitres") or []
        # La note ENTIÈRE. Elle était coupée à 400 caractères, et c'est ce
        # motif que la relecture finale donne au rédacteur comme consigne :
        # sur `bc694571` (30/10/2026), les notes faisaient 1 300 à 3 000
        # caractères, le rédacteur en recevait le quart, et le relecteur
        # constatait à chaque passe « défaut de la note précédente encore
        # présent » — sur les points qu'on ne lui avait jamais transmis (bloc
        # G : chapitres 12 et 13 au-delà de la coupe). Huit blocs sur dix sont
        # restés bloqués pour cette seule raison (règle 9).
        detail = (
            f"CHECK {details.get('check', '?')} (bloc "
            f"{details.get('bloc', '?')} — {details.get('intitule', '')}) "
            f"non valide sur les chapitres {chapitres}. "
            f"Note du relecteur : {details.get('note_corrective', '')} "
            "Livraison bloquee tant que le controle n'est pas valide "
            "(manuel EVKHA, « Livraison autorisee »)."
        )
        # UNE entree par chapitre nomme, et le numero est PORTE.
        #
        # Il ne l'etait pas, volontairement : « la boucle a deja rejoue le bloc
        # sans succes, le manuel demande une reprise humaine ». Le raisonnement
        # tient pour le chemin AUTOMATIQUE, et `_is_regenerable` l'y maintient
        # — ce check reste hors de la whitelist, donc la generation ne rejoue
        # rien d'elle-meme.
        #
        # Mais la reprise humaine EXISTE desormais : c'est le bouton
        # « corriger » du recontrole, ou l'admin decide apres avoir lu la note.
        # Sans numero de chapitre, cette reprise ne savait rien regenerer et la
        # note du relecteur — « dedupliquer les deux entrees Xerfi du tableau
        # 21.2 », precise et actionnable — restait lettre morte. Mesure sur
        # `cc0dfe14` (11/08/2026) : sept CHECK bloquants, sept chapitres
        # nommes dans le texte, zero routable.
        #
        # SAUF pour un bloc que personne n'a juge (`jamais_juge`) : sa note dit
        # seulement pourquoi le controle n'a pas eu lieu. Portee par chaque
        # chapitre, elle devenait une consigne de reecriture — les chapitres 21
        # et 22 de `f104f4d0` reecrits le 13/12/2026 pour « un defaut sans note
        # explicite ». Le bloc bloque toujours la livraison, par UN echec sans
        # chapitre : ce qui est a refaire, c'est le controle, pas le texte.
        if details.get("jamais_juge") is True:
            chapitres = []
        for numero in chapitres or [None]:
            failures.append(GateFailure(
                check="check_bloc_non_resolu",
                chapter_number=numero,
                detail=detail,
            ))
    return failures


def _check_arithmetique_marche(job: GenerationJob) -> list[GateFailure]:
    """Bloque un document dont l'emboitement TAM > SAM > SOM est faux.

    Verdict Evangeline du 24/07/2026 sur le run 010e3bf2 : « TAM, SAM et SOM
    incoherents », « erreurs de calcul importantes ». Aucun check du gate ne
    regardait ces trois chiffres — ils n'existaient meme pas dans le registre.
    Le controle porte sur les faits VERROUILLES et non sur le texte rendu :
    c'est la valeur verrouillee que les chapitres 14 et 15 reutilisent, donc
    c'est elle qui doit etre juste.
    """
    from .coherence import anomalies_tam_sam_som  # noqa: PLC0415

    return [
        GateFailure(
            check="arithmetique_marche",
            detail=(
                f"{anomalie} Manuel EVKHA p. 6 : la ligne TAM / SAM / SOM est "
                "reutilisee aux chapitres 2, 14 et 15."
            ),
        )
        for anomalie in anomalies_tam_sam_som(job)
    ]


def _check_montants_non_arrondis(
    sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Aucun montant en monnaie n'a plus de deux décimales dans le document livré.

    « 7 369 320,354 CHF » (BP `6c794b18`, ch. 16, rejeu du 26/09/2026) : le
    format français des nombres est imposé au modèle depuis le lot 88, et rien
    ne le vérifiait sur ce que le lecteur reçoit (règle 3).
    """
    from .checks_post_rendu import detecter_montants_non_arrondis  # noqa: PLC0415

    return [
        GateFailure(
            check="montant_non_arrondi",
            chapter_number=trouve.chapitre,
            detail=str(trouve),
        )
        for trouve in detecter_montants_non_arrondis(sections)
    ]


def _check_comparaisons_inversees(
    sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Aucune phrase ne dit « supérieur » d'un taux plus petit que l'autre.

    Voir `checks_post_rendu.detecter_comparaisons_inversees` : deux rejeux de
    suite, le 11/12/2026, bloqués par le relecteur sur cette seule phrase.
    """
    from .checks_post_rendu import detecter_comparaisons_inversees  # noqa: PLC0415

    return [
        GateFailure(
            check="comparaison_inversee",
            chapter_number=trouve.chapitre,
            detail=str(trouve),
        )
        for trouve in detecter_comparaisons_inversees(sections)
    ]


def _hotes_admis(job: GenerationJob) -> frozenset[str]:
    """Les domaines qu'un HUMAIN nous a donnés : ils ne sont jamais accusés.

    Le brief de recherche, les réponses du client, ses documents et les
    fichiers de prompts — ceux-ci distribuent eux-mêmes des portails
    institutionnels au modèle.

    ## Ce que le socle N'apporte PAS, et pourquoi

    Le socle en faisait partie jusqu'au 06/11/2026 : ses `concurrents[].site_web`
    et ses `donnees[].source` blanchissaient leurs propres domaines. Or **le
    socle est écrit par le modèle.** Une adresse qu'il inventait s'autorisait
    donc elle-même, et le contrôle ne regardait plus jamais si elle existait.

    Mesuré sur la reprise `ecb28fa8` de l'étude SUN TZU : trois adresses du
    document ne résolvaient pas, le contrôle n'en a signalé qu'UNE —
    `culinaconcepts.com`, la seule qui n'apparaissait qu'en prose.
    `citysuper.com.tw` et `thefrenchgrocer.com.sg` étaient dans le socle, donc
    admises sans question. Aucune des trois ne figure dans le brief de la
    cliente, vérifié.

    C'est la règle 9 du dépôt : un contrôle et ce qu'il juge ne doivent pas
    partager leur évidence. Et c'est la règle 4 — la classe n'est pas « le
    socle », c'est **tout texte produit par le modèle** : rien de ce qu'il
    écrit ne vaut comme autorisation.

    Retirer ces entrées n'accuse aucun domaine réel : `hotes_admis` ne sert
    qu'à SAUTER l'interrogation DNS, et seul un nom qui échoue explicitement
    fait un motif (`verdicts[hote] is False`). Un domaine qui existe résout,
    qu'il soit dans la liste ou non. Ce que la liste protège, ce sont les
    domaines MORTS qu'un humain nous a donnés : on n'accuse pas la cliente
    d'avoir inventé le site d'un concurrent qu'elle a cité elle-même. Le
    modèle, lui, n'a pas droit à cette présomption.

    Les sites de concurrents que la cliente a nommés restent admis : ils
    arrivent par `normalized_variables` et par ses documents, lus ci-dessous.
    """
    import json  # noqa: PLC0415

    from intake.models import IntakeSubmission  # noqa: PLC0415

    from .chapitres.configuration import types_declares  # noqa: PLC0415
    from .checks_post_rendu import hotes_cites  # noqa: PLC0415
    from .documents_client import texte_des_documents  # noqa: PLC0415

    textes: list[str] = [job.research_brief or ""]
    soumission = IntakeSubmission.objects.filter(order=job.order).first()
    if soumission is not None:
        textes.append(json.dumps(soumission.normalized_variables or {}, ensure_ascii=False))
    textes.append(texte_des_documents(job))
    for document in _textes_des_prompts(types_declares()):
        textes.append(document)
    hotes: set[str] = set()
    for texte in textes:
        hotes.update(hotes_cites(texte))
    return frozenset(hotes)


def _textes_des_prompts(documents: Collection[object]) -> list[str]:
    """Le texte de tous les fichiers de prompts, tous livrables confondus."""
    textes: list[str] = []
    for document in documents:
        dossier = getattr(document, "chemin_prompts", None)
        if dossier is None:
            continue
        for fichier in sorted(dossier.glob("*.md")):
            textes.append(fichier.read_text(encoding="utf-8"))
    return textes


def _check_domaines_inexistants(
    job: GenerationJob, sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Aucune adresse du document ne pointe vers un domaine qui n'existe pas.

    Voir `checks_post_rendu.detecter_domaines_inexistants` : seuls les domaines
    que rien ne nous a donnés sont interrogés, et seul un nom inconnu du DNS
    fait un motif. Une adresse inventée « plausible » passait jusqu'au
    26/09/2026.
    """
    from .checks_post_rendu import detecter_domaines_inexistants  # noqa: PLC0415

    return [
        GateFailure(
            check="domaine_inexistant",
            chapter_number=trouve.chapitre,
            detail=str(trouve),
        )
        for trouve in detecter_domaines_inexistants(sections, _hotes_admis(job))
    ]


def _check_dates_iso(sections: tuple[RenderedSection, ...]) -> list[GateFailure]:
    """Aucune date ISO dans la prose livrée (voir `checks_post_rendu.detecter_dates_iso`)."""
    from .checks_post_rendu import detecter_dates_iso  # noqa: PLC0415

    return [
        GateFailure(check="date_iso", chapter_number=trouve.chapitre, detail=str(trouve))
        for trouve in detecter_dates_iso(sections)
    ]


def _check_texte_francais(
    sections: tuple[RenderedSection, ...]
) -> list[GateFailure]:
    """Le document est-il écrit en français, partout ?

    Deux défauts relevés par la cliente le 18/08/2026, sur deux documents
    différents, et qui ont la même nature : le TEXTE lui-même est abîmé.

    - Étude de marché `f0064333` : « présence notamment du caractère 「標」,
      qui ne doit évidemment pas apparaître dans le document final ». Un
      idéogramme, au milieu d'une phrase, collé au mot précédent.
    - Business plan `256e63d8` : « beaucoup de texte dépourvu d'accents dans
      le chapitre rémunération — Remuneration, annee, securite, coherence,
      elevee ». Un chapitre entier produit en ASCII.

    Aucun contrôle ne regardait le texte à ce niveau : ils jugeaient sa
    structure, ses chiffres, ses sources et sa longueur — jamais ses lettres
    (règle 9 : ce que le contrôle ne regarde pas est exactement là où la
    réparation ne cherchera pas).

    Mesuré sur les quatre livrables du 17/08 : un motif sur l'étude de marché,
    un sur le business plan, zéro sur les deux autres.
    """
    from .checks_post_rendu import (  # noqa: PLC0415
        detecter_caracteres_etrangers,
        detecter_chapitres_desaccentues,
        detecter_lettres_doublees,
        detecter_mots_anglais,
    )

    failures = [
        GateFailure(
            check="caractere_etranger",
            chapter_number=trouve.chapitre,
            detail=str(trouve),
        )
        for trouve in detecter_caracteres_etrangers(sections)
    ]
    failures.extend(
        GateFailure(
            check="chapitre_desaccentue",
            chapter_number=trouve.chapitre,
            detail=str(trouve),
        )
        for trouve in detecter_chapitres_desaccentues(sections)
    )
    failures.extend(
        GateFailure(
            check="lettre_doublee",
            chapter_number=trouve.chapitre,
            detail=str(trouve),
        )
        for trouve in detecter_lettres_doublees(sections)
    )
    # « already financé » (business plan ÉCLORE, 29/09/2026, p. 67) : un mot
    # anglais que la réparation n'a pas pu remplacer sans risque reste signalé
    # ici, et la relecture finale fait réécrire son chapitre.
    failures.extend(
        GateFailure(
            check="mot_anglais",
            chapter_number=trouve.chapitre,
            detail=str(trouve),
        )
        for trouve in detecter_mots_anglais(sections)
    )
    return failures


def run_delivery_gate(job: GenerationJob) -> GateReport:
    """Exécute les quatre checks bloquants sur le document tel que livré.

    Lecture seule : aucune écriture en base. L'appelant (tasks.py) décide
    des effets (statut BLOCKED, incident, blocage de l'email).
    """
    if not job.chapters.filter(status=ChapterStatus.DONE).exists():
        return GateReport(
            passed=False,
            failures=(GateFailure(check="troncature", detail="Aucun chapitre généré."),),
        )

    document = render_client_document(job)
    sections = document.sections
    # Ce que le CLIENT lit. La fiche projet (chapitre 0) est une note interne
    # que le Word n'imprime pas (`pour_le_client`) : génération de preuve
    # `7567ca2f` (15/09/2026), le gate la déclarait « tronquée » sur sa ligne
    # « Éléments futurs de revenus : montants non définis, provisoires », et
    # le corpus y comptait des fourchettes (`b8da2640`, `5c5e91b9`, `d667fbb4`).
    # Des motifs sur un texte que personne ne lira, réécrits à nos frais
    # (règles 2 et 3). La complétude, elle, compte encore le chapitre 0 : il
    # doit exister, puisque les autres chapitres le relisent.
    from .rendu_word.depuis_json import pour_le_client  # noqa: PLC0415

    livrees = tuple(s for s in sections if pour_le_client({"numero": s.number}))

    failures: list[GateFailure] = []
    # Check 0 EN PREMIER : sans état chiffré client, les checks 2 et 3 n'ont
    # rien à comparer. Les laisser « passer » était le trou d'entrée du gate.
    failures.extend(_check_etat_chiffre_present(job))
    # Vaut pour TOUS les types de livrable, contrairement au check ci-dessus
    # qui ne couvre que le business plan.
    # `livrees` : le check des verticales juge le DOCUMENT, pas notre
    # extraction — et ce que le client lit, donc sans la fiche projet.
    failures.extend(_check_brief_lu(job, livrees))
    failures.extend(_check_completude_chapitres(job, sections))
    failures.extend(_check_contamination(job, livrees))
    failures.extend(_check_meta_discours(job))
    failures.extend(_check_reserves_de_travail(job))
    failures.extend(_check_numeric_coherence(job, livrees))
    failures.extend(_check_verticales(job, livrees))
    failures.extend(_check_truncation(livrees))
    failures.extend(_check_ordres_de_grandeur(job, livrees))
    failures.extend(_check_arithmetique(livrees))
    failures.extend(_check_sources_coherentes(livrees))
    failures.extend(_check_agregats(livrees))
    failures.extend(_check_trajectoires(livrees))
    failures.extend(_check_arithmetique_marche(job))
    # Checks ajoutes suite a la relecture d'Evangeline (juillet 2026) : ils
    # verifient DEUX regles qu'aucun check precedent n'imposait sur le document
    # livre. Independants du brief et du type de livrable, ils s'appliquent aux
    # quatre types (etude de marche, etude de concurrence, business plan,
    # strategie).
    failures.extend(_check_fourchettes(job, livrees))
    failures.extend(_check_chiffre_contre_chiffre(livrees, _valeurs_de_scenario(job)))
    failures.extend(_check_chapitres_avortes(job, livrees))
    failures.extend(_check_strategie_livrable(job, livrees))
    failures.extend(_check_post_rendu(livrees, deliverable_type=str(job.deliverable_type)))
    failures.extend(_check_texte_francais(livrees))
    failures.extend(_check_montants_non_arrondis(livrees))
    failures.extend(_check_comparaisons_inversees(livrees))
    failures.extend(_check_domaines_inexistants(job, livrees))
    failures.extend(_check_dates_iso(livrees))
    # Manuel EVKHA p.17 : livraison possible UNIQUEMENT si tous les controles
    # sont valides. Un CHECK de bloc encore en echec bloque l'envoi.
    failures.extend(_check_blocs_evangeline(job))

    return GateReport(passed=not failures, failures=tuple(failures))

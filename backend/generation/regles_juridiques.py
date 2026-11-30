"""Les règles fiscales et juridiques que le rédacteur APPLIQUE, sans les déduire.

## Le défaut, relevé par la gérante

Business plan GramGold `e24f20dd` (30/11/2026), une SASU de négoce d'or :
- le plafond de la micro-entreprise, sans objet pour une société ;
- l'ACRE présentée comme un atout, alors que le dirigeant ne se verse aucun
  salaire en année 1 (sans rémunération, aucune cotisation, aucune
  exonération) ;
- l'abattement de 15 ans sur les donations mal expliqué (il court à partir
  de la date de chaque don) ;
- aucune distinction de TVA entre l'or d'investissement (exonéré) et les
  services.
« À corriger : des règles fiscales et juridiques de référence, à jour 2026,
que l'outil applique selon la forme juridique choisie, plutôt que de les
déduire. »

## La règle de ce module

Chaque règle est DATÉE et SOURCÉE, et n'entre ici qu'une fois vérifiée sur une
source officielle (impots.gouv.fr, BOFiP, service-public). Une règle dont les
sources se contredisent n'y entre pas : le rédacteur la tairait plutôt que de
l'inventer. Vérifié le 30/11/2026. Non retenus faute de source officielle
concordante : les taux de l'ACRE 2026 (date du passage à 25 % disputée), le
taux de TVA des services de garde d'or.

Les règles s'appliquent selon la FORME JURIDIQUE et le SECTEUR lus dans le
brief (`regles_pour`). Le module ne dit pas le droit : il empêche le rédacteur
de se tromper sur ce qui est établi.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Regle:
    texte: str
    source: str
    verifiee_le: str = "30/11/2026"


_SOCIETE = re.compile(r"\b(?:SASU|SAS|SARL|EURL|SA|SCI|SNC|société)\b", re.IGNORECASE)
_SASU_SAS = re.compile(r"\bSASU?\b")
_INDIVIDUEL = re.compile(r"micro[- ]?entrepr|auto[- ]?entrepr|\bEI\b|entreprise individuelle", re.I)
_OR = re.compile(
    r"\bor\s+d['’]investissement|\bm[ée]taux\s+pr[ée]cieux|lingot|jetons?\s+d['’]or", re.I
)
_TRANSMISSION = re.compile(r"donation|transmission|transmettre|héritage|succession", re.I)
_SANS_REMUNERATION = re.compile(
    r"(?:salaire|rémunération)[^\n.]{0,60}?\b(?:0\b|0\s*€|aucun|aucune|pas\s+de|nul)"
    r"|sans\s+(?:salaire|rémunération)",
    re.IGNORECASE,
)

IS_TAUX = Regle(
    "Impôt sur les sociétés : 15 % sur les 42 500 premiers euros de bénéfice "
    "(taux réduit des PME : chiffre d'affaires hors taxes de moins de 10 M€, "
    "capital entièrement libéré et détenu majoritairement par des personnes "
    "physiques), 25 % au-delà.",
    "economie.gouv.fr / impots.gouv.fr — impôt sur les sociétés, 2026",
)
MICRO_SANS_OBJET = Regle(
    "Le régime micro-entreprise et ses plafonds de chiffre d'affaires ne "
    "concernent que l'entrepreneur individuel. Pour une société (SAS, SASU, "
    "SARL, EURL), ils sont SANS OBJET : n'en parle pas.",
    "entreprendre.service-public.gouv.fr — régime micro-entrepreneur",
)
ACRE_SANS_REMUNERATION = Regle(
    "L'ACRE exonère une partie des cotisations sociales dues sur la "
    "rémunération du dirigeant. Un président de SAS/SASU qui ne se verse "
    "aucune rémunération ne paie aucune cotisation : l'ACRE n'a alors AUCUN "
    "effet, et ne se présente pas comme un atout. Elle se demande à l'URSSAF.",
    "urssaf.fr — ACRE ; logique de l'assiette des cotisations",
)
TVA_OR = Regle(
    "Les livraisons d'or d'investissement sont EXONÉRÉES de TVA (article 298 "
    "sexdecies A du CGI). Les services vendus à côté (garde, frais de "
    "service, abonnements, actes) ne bénéficient pas de cette exonération : "
    "distingue toujours les deux régimes, sans affirmer un taux que les "
    "données de référence ne donnent pas.",
    "BOFiP BOI-TVA-SECT-30-10 — régime de l'or d'investissement",
)
DONATION = Regle(
    "Donation d'un parent à un enfant : abattement de 100 000 € par parent et "
    "par enfant, qui se reconstitue 15 ans APRÈS LA DATE DE CHAQUE DONATION "
    "(les dons des 15 dernières années s'imputent sur l'abattement).",
    "impots.gouv.fr — « Que puis-je donner à mes enfants sans payer de droits ? »",
)


def _texte_du_brief(variables: Mapping[str, Any]) -> str:
    return " ".join(str(v) for v in variables.values() if isinstance(v, str))


def regles_pour(variables: Mapping[str, Any]) -> list[Regle]:
    """Les règles qui s'appliquent à CE dossier, d'après son brief."""
    texte = _texte_du_brief(variables)
    societe = bool(_SOCIETE.search(texte)) and not _INDIVIDUEL.search(
        str(variables.get("FORME_JURIDIQUE") or variables.get("STATUT_JURIDIQUE") or "")
    )
    regles: list[Regle] = []
    if societe:
        regles += [IS_TAUX, MICRO_SANS_OBJET]
    if _SASU_SAS.search(texte) and _SANS_REMUNERATION.search(texte):
        regles.append(ACRE_SANS_REMUNERATION)
    if _OR.search(texte):
        regles.append(TVA_OR)
    if _TRANSMISSION.search(texte):
        regles.append(DONATION)
    return regles


def bloc_des_regles(variables: Mapping[str, Any]) -> str:
    """Le bloc envoyé au rédacteur ; vide quand aucune règle ne s'applique."""
    regles = regles_pour(variables)
    if not regles:
        return ""
    return (
        "RÈGLES FISCALES ET JURIDIQUES DE RÉFÉRENCE — vérifiées, à APPLIQUER "
        "telles quelles ; ne les contredis pas et n'en déduis pas d'autres. Ce "
        "qu'elles ne disent pas, ne l'affirme pas.\n"
        + "\n".join(f"- {r.texte} (source : {r.source})" for r in regles)
    )

"""Les réserves de travail n'ont rien à faire dans un livrable.

## Le défaut, relevé par la gérante

Business plan GramGold `e24f20dd` (30/11/2026), 78 pages réécrites à la main :
« J'ai entre 40 et 50 ans, à confirmer précisément », « une hypothèse posée
pour raisonner et à confirmer », un apport de 101 750 € flanqué de « 200 000 €
évoqués ». Douze « à confirmer » dans un document destiné à des banques.

Ils venaient presque tous du BRIEF : le porteur y avait noté ses propres
réserves — « Tranche d'âge : 40-50 ans (à confirmer) », « Salaire du dirigeant :
0, 18 000… (à trancher avec l'expert-comptable) » — et le brief partait tel
quel au modèle (`BRIEF_CLIENT`), qui les recopiait en bon élève.

## La règle de la gérante

« Un business plan est écrit par le porteur pour convaincre. Aucune mention
d'incertitude ni aucune note interne ne doit apparaître dans le livrable. Les
points à vérifier doivent sortir dans un fichier séparé pour moi. »

D'où trois usages, une seule source (règle 5) :

1. `brief_sans_reserves` — le brief envoyé au modèle, réserves retirées ; ce
   qui est retiré n'est pas perdu, il va au fichier de contrôle ;
2. `retirer_du_texte` — la réparation du texte écrit, sans appel payant, pour
   les formes sans ambiguïté (une parenthèse ou une incise de réserve) ;
3. `reserves_du_livrable` — ce qui reste, au gate : chaque extrait cité est
   retrouvable dans le chapitre (règle 2).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: Les verbes d'une réserve de travail : ce qui reste À FAIRE avant d'affirmer.
_A_FAIRE = (
    r"(?:à|a)\s+(?:confirmer|trancher|valider|vérifier|verifier|préciser|preciser"
    r"|affiner|arbitrer|compléter|completer|finaliser)"
)

#: Dans le BRIEF, la liste est large : c'est une note du porteur, et rien de ce
#: qu'on retire n'est perdu (fichier de contrôle). « environ 200 000 € évoqués »
#: est une piste, pas un fait.
RESERVE_DU_BRIEF = re.compile(
    rf"\b{_A_FAIRE}\b|\bévoqu[ée]e?s?\b|\bnon\s+confirm[ée]e?s?\b|\bsous\s+réserve\b"
    r"|\bpeut-être\b",
    re.IGNORECASE,
)

#: Dans le LIVRABLE, la liste est stricte : chaque échec fait réécrire un
#: chapitre. « Le risque évoqué plus haut », « les points à vérifier avant de
#: signer un bail » (un conseil au lecteur) ne sont pas des réserves de travail.
#: Une note de REGISTRE : le rédacteur recopie au lecteur où une décision a
#: été enregistrée. « nous visons 4 000 conseillers (décision posée au
#: chapitre 4) », « décision posée au chapitre 4 et reprise ici telle quelle »
#: — GramGold `e24f20dd` (30/11/2026), sept fois, souvent vers un chapitre qui
#: ne traite pas le sujet. Le lecteur lit un document, pas un registre.
_NOTE_DE_REGISTRE = (
    r"(?:décision|choix|arbitrage)\s+(?:posée?|prise?|actée?|arrêtée?|fixée?|tranchée?)"
    r"\s+(?:au|dans\s+le)\s+chapitre\s+\d+(?:\s+et\s+reprise?\s+ici(?:\s+telle\s+quelle)?)?"
    r"|reprise?\s+ici\s+telle\s+quelle"
)

RESERVE_DU_LIVRABLE = re.compile(
    rf"{_NOTE_DE_REGISTRE}"
    # « Les commandes à confirmer par le client », « les questions à trancher
    # par l'assemblée » : une catégorie de l'affaire, pas une réserve du
    # rédacteur (relecture du 30/11/2026).
    r"|\b(?:à|a)\s+(?:confirmer|trancher)\b"
    r"(?!\s+par\s+(?:le\s+client|les\s+clients|l['’]assemblée|le\s+conseil|les\s+associés"
    r"|le\s+comité|l['’]acheteur|le\s+destinataire))"
    r"|\b(?:à|a)\s+valider\s+avec\b"
    r"|\bdonnées?\s+(?:indisponibles?|non\s+disponibles?)\b"
    r"|\bnon\s+confirm[ée]e?s?\b"
    r"|\bsous\s+réserve\s+de\s+confirmation\b",
    re.IGNORECASE,
)

_PARENTHESE = re.compile(r"[^\S\n]*\(([^()\n]*)\)")
#: Une incise qui n'ajoute qu'une réserve : « 40 à 50 ans, à confirmer
#: précisément. » Elle court jusqu'à la VIRGULE qui la ferme, ou jusqu'à une
#: ponctuation forte — jamais au-delà. La première version courait jusqu'au
#: point : « Le contrat, à valider avec la banque, prévoit un apport de
#: 50 000 € » devenait « Le contrat. » (relecture du 30/11/2026).
_INCISE = re.compile(
    rf"[^\S\n]*,[^\S\n]*(?:{_A_FAIRE}\b|{_NOTE_DE_REGISTRE})[^,.;:!?\n]*"
    r"(?P<fin>,[^\S\n]*|(?=[.;:!?\n])|$)"
)
#: Une proposition dans une parenthèse : « (soit 10 000 € par mois, à
#: confirmer) » se lit en deux, et seule la seconde est une réserve.
_PROPOSITION = re.compile(r"[^,;]+")


def retirer_du_texte(
    texte: str, motif: re.Pattern[str] = RESERVE_DU_LIVRABLE
) -> tuple[str, list[str]]:
    """(texte sans ses réserves, réserves retirées). Idempotente.

    Deux formes seulement, parce que leur retrait ne change pas le sens de ce
    qui reste : la PARENTHÈSE dont le contenu est une réserve, et l'INCISE
    entre virgules qui ne dit qu'une réserve. « Les chiffres restent à
    confirmer » n'est pas réparable sans réécrire : c'est au gate de le dire.
    """
    retirees: list[str] = []

    def _parenthese(trouve: re.Match[str]) -> str:
        if not motif.search(trouve.group(1)):
            return trouve.group(0)
        # Seules les propositions de réserve partent ; un fait voisin reste :
        # « (soit 10 000 € par mois, à confirmer) » → « (soit 10 000 € par mois) ».
        gardees = [
            p.group(0).strip()
            for p in _PROPOSITION.finditer(trouve.group(1))
            if p.group(0).strip() and not motif.search(p.group(0))
        ]
        retirees.append(trouve.group(0).strip())
        if not gardees:
            return ""
        espace = trouve.group(0)[: len(trouve.group(0)) - len(trouve.group(0).lstrip())]
        return f"{espace}({', '.join(gardees)})"

    sans = _PARENTHESE.sub(_parenthese, texte)

    def _incise(trouve: re.Match[str]) -> str:
        if not motif.search(trouve.group(0)):
            return trouve.group(0)
        retirees.append(trouve.group(0).strip(" ,"))
        # Fermée par une virgule, l'incise rend la phrase à ce qui la suit :
        # « Le contrat, à valider, prévoit » → « Le contrat prévoit ».
        return " " if trouve.group("fin").startswith(",") else ""

    sans = _INCISE.sub(_incise, sans)
    return sans, retirees


@dataclass(frozen=True)
class Reserve:
    """Une réserve du porteur retirée du brief : le champ, et sa ligne d'origine."""

    champ: str
    ligne: str


def brief_sans_reserves(variables: Mapping[str, Any]) -> tuple[dict[str, Any], list[Reserve]]:
    """Le brief à envoyer au modèle, et les réserves qu'on en a retirées.

    Ligne par ligne : la réserve retirée est rendue avec la LIGNE où elle
    figurait, pour que la gérante sache de quoi il s'agit sans rouvrir le
    brief. Une valeur qui n'est pas du texte passe telle quelle.
    """
    net: dict[str, Any] = {}
    reserves: list[Reserve] = []
    for champ, valeur in variables.items():
        if not isinstance(valeur, str):
            net[champ] = valeur
            continue
        lignes: list[str] = []
        for ligne in valeur.split("\n"):
            propre, retirees = retirer_du_texte(ligne, RESERVE_DU_BRIEF)
            if retirees:
                reserves.append(Reserve(champ=str(champ), ligne=ligne.strip()))
            lignes.append(propre)
        net[champ] = "\n".join(lignes)
    return net, reserves


_PHRASE = re.compile(r"[^.!?\n]*")


def reserves_du_livrable(texte: str) -> list[str]:
    """Les phrases du livrable qui portent encore une réserve de travail."""
    extraits: list[str] = []
    for trouve in RESERVE_DU_LIVRABLE.finditer(texte or ""):
        debut = max(texte.rfind(c, 0, trouve.start()) for c in ".!?\n") + 1
        fins = [p for p in (texte.find(c, trouve.end()) for c in ".!?\n") if p != -1]
        fin = min(fins) + 1 if fins else len(texte)
        phrase = " ".join(texte[debut:fin].split())
        if phrase and phrase not in extraits:
            extraits.append(phrase)
    return extraits

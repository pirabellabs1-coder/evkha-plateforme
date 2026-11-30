"""L'annexe qui dit D'OÙ VIENT chaque chiffre du document.

## La demande

Cliente, 08/09/2026, sur la stratégie du dossier `f7f2fad9` : « il faudrait
que chaque donnée chiffrée soit classée — vérifiée, déclarée, hypothèse — et
que le document montre le calcul plutôt que la seule conclusion ».

Le socle porte déjà cette information pour chacun de ses chiffres : sa
`fiabilite`, sa `source`, son année, son périmètre, et pour une valeur
calculée, sa formule. Rien n'en arrivait au lecteur : le document affichait le
résultat, et le lecteur devait croire sur parole.

## Pourquoi cette annexe est CONSTRUITE, pas rédigée

Elle ne passe par aucun modèle. Elle recopie le socle verrouillé, qui est déjà
la seule source des chiffres de l'étude (règle 5). Un chapitre rédigé qui
« expliquerait les sources » pourrait en inventer ; un tableau construit depuis
le socle ne le peut pas, ne coûte rien, et ne peut pas diverger du document
puisqu'il en cite les mêmes valeurs.

## Ce qu'elle ne prétend pas

Elle ne classe pas les chiffres qu'un chapitre a calculés au fil du texte — ils
ne sont pas dans le socle. Elle dit ce dont elle répond : les chiffres de
référence de l'étude, ceux que tous les chapitres reprennent.

## Une annexe, pas un chapitre (décision D9, 29/09/2026)

Elle était numérotée comme un chapitre — « 22 — D'où viennent les chiffres »
au sommaire du business plan ÉCLORE, qui en annonçait 21. Le même +1 valait
pour les quatre livrables. Elle est désormais une annexe NON NUMÉROTÉE : un
bandeau « ANNEXE », une ligne au sommaire sans numéro, et elle ne compte plus
parmi les chapitres (`assemblage.assembler_etude` la range dans `annexes`).
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ..socle.referentiel import Fiabilite
from ..socle.schema import INSECABLE, montant_lisible
from .composants import attribue_quelque_chose, sans_refus_d_heritage
from .texte import libelle_court

if TYPE_CHECKING:
    from ..socle.schema import Socle

#: Le titre de l'annexe, lu par le client.
TITRE = "D'où viennent les chiffres de cette étude"

#: Ce que chaque fiabilité veut dire POUR LE LECTEUR. Les mots du référentiel —
#: « observee », « declaree » — ne lui disent rien ; ceux-ci disent ce qu'il
#: peut en faire, et la cliente les a nommés elle-même : vérifiée, déclarée,
#: hypothèse.
_NATURE: dict[str, str] = {
    Fiabilite.OBSERVEE: "Vérifiée",
    Fiabilite.DECLAREE: "Déclarée",
    Fiabilite.ESTIMEE: "Estimée",
    Fiabilite.SCENARIO: "Hypothèse",
}

_EXPLICATION: dict[str, str] = {
    Fiabilite.OBSERVEE: "publiée par la source citée",
    Fiabilite.DECLAREE: "issue du dossier du porteur",
    Fiabilite.ESTIMEE: "construite par recoupement, faute de publication",
    # « à confirmer » sur chaque ligne d'un business plan lu par des banques :
    # la gérante, sur GramGold `e24f20dd` (30/11/2026) — « aucune mention
    # d'incertitude ne doit apparaître dans le livrable ». Une hypothèse de
    # prévisionnel se DIT, elle ne s'excuse pas.
    Fiabilite.SCENARIO: "retenue pour construire le prévisionnel",
}


def _origine(donnee: Any) -> str:
    """La phrase qui explique une valeur : sa nature, sa source ou son calcul."""
    nature = str(donnee.fiabilite)
    morceaux = [_NATURE.get(nature, "Estimée")]
    # La formule d'une valeur calculée vit déjà dans son libellé
    # (`socle/calculs.py` écrit « Calculé : … »). On la reprend telle quelle :
    # c'est le calcul que la cliente demande à voir.
    libelle = (donnee.libelle or "").strip()
    if libelle.lower().startswith("calculé"):
        morceaux.append(libelle.rstrip("."))
    elif attribue_quelque_chose(source := sans_refus_d_heritage(str(donnee.source))):
        morceaux.append(source)
    else:
        # Une attribution qui ne nomme aucune source cède la place à
        # l'explication, qui dit la même chose en français et dit davantage :
        # « Déclarée — données du projet » devient « Déclarée — fournie par
        # vous, dans votre dossier ».
        #
        # Mesuré : 34 occurrences de « données du projet » dans le business
        # plan `578c7024`, et 37 dans `7f737b7b` après que le prompt est passé
        # de la prescrire à l'interdire — l'essentiel ici, dans cette annexe.
        # Une interdiction de plus ne change rien ; une réparation
        # déterministe, oui.
        morceaux.append(_EXPLICATION.get(nature, ""))
    return " — ".join(m for m in morceaux if m)


def a_son_echelle(valeur: float, unite: str) -> tuple[float, str]:
    """La valeur et l'unité sous lesquelles un montant s'écrit SANS PERTE.

    Un montant stocké à une grande échelle mais petit devant elle s'écrivait
    ZÉRO : le SOM de démonstration, 0,0003 MdEUR, sortait « 0 Md€ » — le
    formateur garde trois décimales. Mesuré le 29/09/2026 en corrigeant l'annexe
    d'ÉCLORE : le contrôle des valeurs nulles l'a vu dès que le code « MdEUR »
    a cessé de masquer le montant. Un tel montant est alors ramené à l'unité de
    base de sa devise (300 000 €), et `montant_lisible` choisit l'échelle qui
    ne perd rien. Une grandeur non monétaire traverse inchangée.
    """
    from ..socle.schema import valeur_en_unites_de_base  # noqa: PLC0415

    en_base = valeur_en_unites_de_base(valeur, unite)
    if en_base is None or valeur == 0:
        return valeur, unite
    if abs(valeur) < 1 or round(valeur, 3) != valeur:
        return en_base
    return valeur, unite


def _valeur(donnee: Any) -> str:
    """La valeur ET son unité, écrites pour le lecteur.

    29/09/2026, business plan ÉCLORE (pages 103 et 106) : « 2 000 000 unite »,
    « 30 000 MEUR », « 23 223,86 EUR ». Cette fonction recopiait le CODE de
    stockage de l'unité, alors que `montant_lisible` existait et avait été
    appliqué au tableau de repli le 26/09 — l'exemple corrigé, pas la classe
    (règle 4). Le formateur du socle est la seule source (règle 5).
    """
    return montant_lisible(*a_son_echelle(float(donnee.valeur), str(donnee.unite)))


#: Une unité monétaire telle que le document l'écrit (`montant_lisible`).
_UNITE_MONETAIRE = re.compile(r"(?:k|M|Md)?(?:€|\$|£)")
_NOMBRE_ECRIT = re.compile(rf"-?\d[\d{INSECABLE}]*(?:,(\d+))?")


def meme_arrondi(paires: Sequence[tuple[str, str]]) -> list[str]:
    """Les nombres d'une colonne de montants, au même nombre de décimales par unité.

    Cliente, 30/09/2026 (business plan ÉCLORE `28a257bf`) : « arrondi
    identique pour tous les montants d'un même tableau ». Un montant à l'euro
    à côté d'un montant au centime s'écrit au centime (« 2 000,00 € ») : on
    COMPLÈTE par des zéros, on n'arrondit jamais — rien ne se perd (règle 2).
    `paires` : (nombre écrit, unité écrite) ; une grandeur non monétaire
    traverse inchangée.
    """
    lus = [
        (nombre, unite,
         _NOMBRE_ECRIT.fullmatch(nombre) if _UNITE_MONETAIRE.fullmatch(unite) else None)
        for nombre, unite in paires
    ]
    cibles: dict[str, int] = {}
    for _, unite, trouve in lus:
        if trouve:
            cibles[unite] = max(cibles.get(unite, 0), len(trouve.group(1) or ""))
    sortie: list[str] = []
    for nombre, unite, trouve in lus:
        decimales = len(trouve.group(1) or "") if trouve else 0
        manque = cibles.get(unite, 0) - decimales if trouve else 0
        if manque > 0:
            nombre = f"{nombre}{'' if decimales else ','}{'0' * manque}"
        sortie.append(nombre)
    return sortie


_VALEUR_MONETAIRE = re.compile(rf"(.+){INSECABLE}({_UNITE_MONETAIRE.pattern})")


def _valeurs_au_meme_arrondi(valeurs: Sequence[str]) -> list[str]:
    """`meme_arrondi` sur des valeurs écrites avec leur unité (« 2 000 € »)."""
    lues = [_VALEUR_MONETAIRE.fullmatch(valeur) for valeur in valeurs]
    nombres = meme_arrondi([(m.group(1), m.group(2)) if m else ("", "") for m in lues])
    return [
        f"{nombre}{INSECABLE}{m.group(2)}" if m else valeur
        for nombre, m, valeur in zip(nombres, lues, valeurs, strict=True)
    ]


def blocs_annexe(socle: Socle) -> list[dict[str, Any]]:
    """L'annexe complète, prête à rendre. Vide si le socle ne porte rien.

    Son bandeau est `bandeau_annexe` : il ne porte AUCUN numéro de chapitre
    (décision D9).
    """
    if not socle.donnees:
        return []
    lignes = [
        [
            # La première phrase, ENTIÈRE : la coupe « … » arrêtait une
            # définition au milieu de sa phrase sous les yeux de la cliente
            # (30/09/2026, business plan ÉCLORE `28a257bf`). La cellule passe
            # à la ligne.
            libelle_court(donnee.libelle) if donnee.libelle else donnee.id,
            _valeur(donnee),
            str(donnee.annee or "—"),
            _origine(donnee),
        ]
        for donnee in socle.donnees
    ]
    # Un seul arrondi par unité dans la colonne des valeurs (30/09/2026).
    for ligne, valeur in zip(
        lignes, _valeurs_au_meme_arrondi([ligne[1] for ligne in lignes]), strict=True,
    ):
        ligne[1] = valeur
    return [
        {"type": "bandeau_annexe", "titre": TITRE, "accroche": ""},
        {
            "type": "paragraphe",
            "texte": (
                "Chaque chiffre de cette étude est repris ci-dessous avec son "
                "origine. « Vérifiée » signifie publiée par la source citée ; "
                "« déclarée », issue du dossier du porteur ; « estimée », "
                "construite par recoupement faute de publication ; "
                "« hypothèse », retenue pour construire le prévisionnel. Les "
                "valeurs calculées portent leur calcul, pour qu'il puisse être "
                "refait."
            ),
        },
        {
            "type": "tableau",
            "entetes": ["Donnée", "Valeur", "Année", "Origine"],
            "lignes": lignes,
            "source": "",
        },
    ]

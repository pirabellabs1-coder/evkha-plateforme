"""Catalogue de graphiques matplotlib, à la charte du livrable.

Le document de référence porte dix images PNG de 1960 à 2320 pixels de large :
ce sont des sorties matplotlib haute résolution, pas des graphiques Word.

**Le type de graphique dépend du secteur d'activité, jamais du numéro de
chapitre.** Une étude sur la restauration appelle une saisonnalité et une
répartition de ticket moyen ; une étude sur la joaillerie appelle un entonnoir
de marché et une matrice de positionnement ; une étude sur le service à la
personne appelle une pyramide des âges. Le `CATALOGUE` en bas de module décrit
ce que chaque type attend et ce à quoi il sert : c'est en le lisant que la
couche de génération choisit, en connaissance du secteur.

Contraintes du lot 0, appliquées à tous les types :
fond `FDFBF6`, séries dans l'ordre principale / or bronze / crème / rose grisé,
aucun cadre, étiquettes en Aptos, 200 dpi, 2000 px de large.
"""
from __future__ import annotations

import io
import math
import re
import textwrap
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import matplotlib

matplotlib.use("Agg")  # aucun serveur graphique sur le VPS

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.axes import Axes  # noqa: E402
from matplotlib.axis import Axis  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

from ..socle.schema import pourcentage_lisible  # noqa: E402
from .palette import Palette, luminance, texte_lisible_sur  # noqa: E402

DPI = 200
LARGEUR_PX = 2000

#: Chaîne de repli des étiquettes de graphique.
#
# Ces graphiques ne sont pas du texte : ce sont des PNG rendus ICI, sur le
# serveur, puis encastrés dans le `.docx`. Leur police est donc figée à la
# génération — contrairement au texte du document, qu'un Word équipé d'Aptos
# affichera correctement chez la cliente. Un repli mal choisi se voit
# definitivement, dans le Word COMME dans le PDF.
#
# Mesure du 05/08/2026, en rendant un document et en le comparant à
# `references/joalie_2026.docx` : ni Aptos ni Segoe UI n'existent sur l'image
# Debian de production (le Dockerfile le dit lui-même — polices Microsoft non
# redistribuables). La chaîne tombait donc sur DejaVu Sans, une grotesque très
# éloignée d'Aptos : les étiquettes juraient avec le texte qui les entoure.
#
# `Carlito` s'intercale : clone libre métriquement compatible de Calibri, DÉJÀ
# installé dans l'image (`fonts-crosextra-carlito`) pour WeasyPrint. Aptos a
# remplacé Calibri comme police par défaut d'Office — c'est le repli le plus
# proche disponible sans embarquer de police sous licence Microsoft.
POLICE = ["Aptos", "Segoe UI", "Carlito", "DejaVu Sans"]

#: Emplacements de légende employés. `Axes.legend` n'accepte pas un `str`
#: quelconque : la liste est fermée côté matplotlib, on la reflète ici.
_Position = Literal["upper left", "upper right", "lower left", "lower right"]


#: Titre a dessiner DANS l'image, pose par `rendre` le temps d'un appel.
#:
#: Pourquoi ici et pas en parametre des quinze fonctions de rendu : parce qu'il
#: faudrait le passer QUINZE fois, et qu'on en oublierait une — la figure
#: concernee sortirait alors sans titre, sans que rien ne le signale. Le poser
#: la ou toutes les fonctions passent le rend inoubliable.
#:
#: Ce module porte deja l'etat global de pyplot (`plt.subplots`,
#: `plt.rcParams`), qui n'est de toute facon pas partageable entre fils : ce
#: n'est donc pas un risque nouveau.
_titre_courant: str = ""

#: Au-dela, un titre de figure passe sur deux lignes plutot que de deborder.
_TITRE_LARGEUR = 70


def _fmt(valeur: float) -> str:
    """Nombre formaté à la française pour les annotations de graphiques.

    Même convention que le texte du document : virgule décimale, espace
    insécable comme séparateur de milliers, pas de notation scientifique.
    """
    if valeur == int(valeur):
        return f"{int(valeur):,}".replace(",", " ")
    texte = f"{valeur:,.3f}".rstrip("0").rstrip(".")
    return texte.replace(",", " ").replace(".", ",")


def _figure(palette: Palette, hauteur_ratio: float = 0.42) -> tuple[Figure, Axes]:
    largeur_pouces = LARGEUR_PX / DPI
    figure, axes = plt.subplots(
        figsize=(largeur_pouces, largeur_pouces * hauteur_ratio), dpi=DPI
    )
    if _titre_courant:
        axes.set_title(
            textwrap.fill(_titre_courant, _TITRE_LARGEUR),
            fontsize=13, fontweight="bold", color=palette.primaire, pad=14,
        )
    # Mise en page contrainte plutôt que `bbox_inches="tight"` : ce dernier
    # RECADRE la figure et ramenait la sortie à 1 672 px au lieu des 2 000
    # exigés. Ici la taille demandée est la taille obtenue.
    figure.set_layout_engine("constrained")
    figure.patch.set_facecolor(palette.fond_graphique)
    axes.set_facecolor(palette.fond_graphique)
    for cote in ("top", "right", "left", "bottom"):
        axes.spines[cote].set_visible(False)
    axes.tick_params(length=0, labelsize=9, colors=palette.texte_corps)
    # Graduations à la française sur les axes NUMÉRIQUES : virgule décimale,
    # espace insécable, jamais le décalage « 1e6 » ni les « 0.5 » du formateur
    # par défaut de matplotlib — les seuls endroits du document où un nombre
    # pouvait encore s'écrire à l'anglaise (26/09/2026).
    for axe in (axes.xaxis, axes.yaxis):
        _formateur_francais_par_defaut(axe)
    plt.rcParams["font.family"] = POLICE
    return figure, axes


def _formateur_francais_par_defaut(axe: Axis) -> None:
    """Pose le formateur français comme DÉFAUT de l'axe, pas comme imposition.

    ## Le défaut, mesuré

    29/09/2026, business plan ÉCLORE : les courbes, les aires et les barres
    empilées graduaient leur axe des abscisses « 0, 1, 2 » au lieu de « 2027,
    2028, 2029 ». Le formateur de nombres était posé sur les deux axes ; or
    matplotlib n'installe son formateur de CATÉGORIES (les années, écrites en
    texte) que si celui de l'axe est encore le défaut. Le nôtre ne l'était
    plus : les années s'affichaient par leur rang. Seules les barres simples y
    échappaient, grâce à `set_xticklabels`.

    ## La correction vise la classe

    Marquer notre formateur comme défaut laisse matplotlib le remplacer dès
    qu'un axe reçoit des catégories — sur l'axe des x comme sur celui des y, et
    pour toute forme future — sans qu'aucune forme n'ait à y penser.
    """
    axe.set_major_formatter(FuncFormatter(lambda valeur, _position: _fmt(valeur)))
    axe.isDefault_majfmt = True


def _exporter(figure: Figure, palette: Palette) -> bytes:
    tampon = io.BytesIO()
    figure.savefig(tampon, format="png", dpi=DPI, facecolor=palette.fond_graphique)
    plt.close(figure)
    tampon.seek(0)
    return tampon.read()


#: Trait epaissi quand une figure a une seule serie, donc l'or.
#:
#: L'or vaut 2,96 de contraste sur le fond des figures, la couleur principale
#: 15,5 — mesure faite avant de livrer, pas apres. Sur un aplat (barre, part,
#: aire) l'ecart ne se voit pas : la surface porte la couleur. Sur un trait de
#: 2 points, il se voit. On rend donc au trait en epaisseur ce qu'il perd en
#: contraste, plutot que de livrer une courbe delavee.
EPAISSEUR_TRAIT_SOLO = 2.8
EPAISSEUR_TRAIT = 2.0


#: Bornes de luminance relative hors desquelles une couleur ne fait pas un
#: aplat : en dessous, la barre est un pavé noir ; au-dessus, elle disparaît
#: dans le fond. Le noir pur vaut 0, le blanc 1.
LUMINANCE_APLAT_MIN = 0.03
LUMINANCE_APLAT_MAX = 0.85


def couleur_d_aplat(palette: Palette) -> str:
    """La couleur d'une série seule : la secondaire du client, si elle fait un aplat.

    Étude `a6947890` (Evangéline, 01/11/2026) : couleur secondaire `#000000`.
    Chaque graphique à une seule série sortait en barres NOIRES pleines — « des
    gros pavés noirs ». Le noir est une bonne couleur de texte, pas une
    surface : quasi noire ou quasi blanche, la secondaire cède la place à la
    principale, puis à l'or de référence si la principale ne convient pas non
    plus.
    """
    for candidate in (palette.or_bronze, palette.primaire):
        if _fait_un_aplat(candidate):
            return candidate
    from .palette import REF_OR_BRONZE  # noqa: PLC0415

    return REF_OR_BRONZE


def _fait_un_aplat(couleur: str) -> bool:
    return LUMINANCE_APLAT_MIN <= luminance(couleur) <= LUMINANCE_APLAT_MAX


def _accent_de_serie(palette: Palette) -> str:
    """La secondaire parmi d'autres séries : le bronze de référence si elle est
    quasi noire ou quasi blanche. Pas la principale — c'est déjà la série 1."""
    from .palette import REF_OR_BRONZE  # noqa: PLC0415

    return palette.or_bronze if _fait_un_aplat(palette.or_bronze) else REF_OR_BRONZE


def _couleurs(palette: Palette, nombre: int) -> list[str]:
    """Couleurs des series, dans l'ordre du lot 0 — sauf pour une serie seule.

    L'ordre `primaire, or, creme, rose` vient du document de reference et ne
    bouge pas : sur une figure a plusieurs series, la premiere reste sombre,
    sinon deux figures voisines ne se compareraient plus.

    **Une figure a une SEULE serie part directement sur l'or** (decision de la
    cliente du 08/08/2026). Mesure sur le dossier reel `b561c2d6` : six figures
    sur dix-sept sortaient en noir et blanc integral, uniquement parce qu'elles
    n'avaient qu'une serie et que le rang 0 est sombre. La charte y perdait sans
    qu'aucune regle ne le demande.
    """
    if nombre == 1:
        return [couleur_d_aplat(palette)]
    accent = _accent_de_serie(palette)
    base = [accent if c == palette.or_bronze else c for c in palette.series_graphique]
    return [base[index % len(base)] for index in range(nombre)]


def _epaisseur(nombre_de_series: int) -> float:
    """Trait plus epais quand il est or, c'est-a-dire quand la serie est seule."""
    return EPAISSEUR_TRAIT_SOLO if nombre_de_series == 1 else EPAISSEUR_TRAIT


def _pourcentages_lisibles(
    textes: Sequence[Any], couleurs: Sequence[str]
) -> None:
    """Le pourcentage se lit sur SA part, jamais dans une couleur fixe.

    `textprops` pose une couleur unique pour toutes les parts. Sur une part
    sombre, le pourcentage devient invisible — mesuré sur le livrable reel
    `9be9a422` : l'anneau « Emboitement du marche » portait « 93 % » en sombre
    sur une part noire, donc rien.

    C'est le meme defaut que celui corrige une heure plus tot sur l'entonnoir,
    ou la couleur du texte se deduisait du RANG de la marche. Je l'avais traite
    sur l'entonnoir seul : l'instance, pas la classe (regle 4). Il vit partout
    ou un texte se pose sur un aplat de couleur.
    """
    for texte, couleur in zip(textes, couleurs, strict=False):
        texte.set_color(texte_lisible_sur(couleur))
        texte.set_fontweight("bold")


def _part_lisible(part: float) -> str:
    """Le pourcentage d'une part, qui ne vaut JAMAIS « 0 % » quand elle existe.

    `autopct=_part_lisible` écrivait « 0 % » sur toute part inférieure à 0,5 %.
    Relevé par la cliente le 26/10/2026 sur une étude de marché à l'export :
    « un taux de capture de 0,009 % s'affiche "0 %" à deux endroits ». Le
    correctif du 26/10 avait fermé le texte et les étiquettes de répartition du
    rendu Word — pas les figures, qui portaient le même défaut sous une autre
    forme (règle 4).

    Une part nulle, elle, s'écrit toujours « 0 % » : c'est vrai.
    """
    return pourcentage_lisible(part)


def _legende(
    axes: Axes, palette: Palette, position: _Position = "upper left"
) -> None:
    legende = axes.legend(frameon=False, fontsize=9, loc=position)
    for texte in legende.get_texts():
        texte.set_color(palette.texte_corps)


#: Part de l'étendue de l'axe en dessous de laquelle une barre n'a plus de
#: pixel à l'écran. 2 000 px de large, 1,2 % : vingt-quatre pixels, soit un
#: trait que le lecteur voit sans confondre avec une barre pleine.
PART_MINIMALE_D_UNE_BARRE = 0.012


def longueurs_visibles(valeurs: Sequence[float]) -> list[float]:
    """Les longueurs à DESSINER : la valeur, sauf quand elle n'aurait aucun pixel.

    ## Le défaut, mesuré

    Étude de marché à l'export relevée par la cliente le 26/10/2026 : une
    figure de l'emboîtement du marché dont « une barre est invisible », et deux
    autres « identiques ». Les trois valeurs étaient 2,7 Md€, 2,1 Md€ et
    0,24 M€. Sur un axe linéaire qui part de zéro et monte à 2,7 Md€, la
    troisième mesure **un dixième de pixel** : le lecteur ne voit pas qu'elle
    existe. Et les deux premières, séparées de 22 %, se ressemblent assez pour
    qu'on les croie égales.

    Une figure qui efface une de ses données est fausse, quelle que soit la
    rigueur du calcul qui l'a produite.

    ## Pourquoi un plancher, et pourquoi il ne ment pas

    C'est le même défaut que l'entonnoir a réglé le 05/08/2026 — « la troisième
    marche n'avait aucun pixel » — et la correction y était restée : on avait
    traité l'instance, pas la classe (règle 4). L'entonnoir a tranché que la
    **géométrie porte l'ordre** et que **l'étiquette porte la valeur** ; les
    barres suivent la même règle, à ceci près qu'elles gardent la
    proportionnalité partout où elle se voit.

    Seules les valeurs qui n'auraient AUCUN pixel sont relevées, et le chiffre
    écrit à côté reste la valeur vraie. Le lecteur lit donc « 0,24 M€ » sur un
    trait court, au lieu de ne rien lire sur rien.

    Un zéro, lui, reste un zéro : une barre absente y est la bonne réponse.

    ## Sous le plancher, l'ORDRE est conservé (revue du 27/10/2026)

    La première version relevait toutes les valeurs écrasées au plancher
    EXACT. Mesuré : `[2,7 Md ; 2,1 Md ; 240 k ; 24 k]` donnait deux barres
    strictement identiques pour des valeurs dans un rapport de dix — on fermait
    « une barre est invisible » et on rouvrait « deux barres identiques », les
    deux défauts du même relevé.

    Les valeurs sous le plancher sont donc réparties par RANG entre la moitié
    du plancher et le plancher : elles restent toutes visibles, et elles restent
    ordonnées. C'est exactement l'arbitrage de l'entonnoir — la géométrie porte
    l'ordre, l'étiquette porte la valeur — appliqué au seul bas de l'échelle.
    """
    nombres = [float(valeur) for valeur in valeurs]
    if not nombres:
        return nombres
    etendue = max([*nombres, 0.0]) - min([*nombres, 0.0])
    if etendue <= 0:
        return nombres
    plancher = etendue * PART_MINIMALE_D_UNE_BARRE
    # Les magnitudes distinctes à relever, de la plus petite à la plus grande :
    # deux valeurs égales gardent une longueur égale.
    ecrasees = sorted({
        abs(nombre) for nombre in nombres if nombre != 0 and abs(nombre) < plancher
    })
    if not ecrasees:
        return nombres
    # La PLUS GRANDE des magnitudes écrasées reçoit le plancher entier, les
    # autres se répartissent jusqu'à sa moitié. Une seule valeur écrasée reçoit
    # donc le plancher, comme avant la correction de l'ordre.
    dernier = len(ecrasees) - 1
    longueur_par_magnitude = {
        magnitude: plancher * (0.5 + 0.5 * (1.0 if dernier == 0 else rang / dernier))
        for rang, magnitude in enumerate(ecrasees)
    }
    return [
        nombre if nombre == 0 or abs(nombre) >= plancher
        else math.copysign(longueur_par_magnitude[abs(nombre)], nombre)
        for nombre in nombres
    ]


#: Au-delà, une étiquette de catégorie est repliée sur plusieurs lignes.
#: Mesure : 2 000 px / 200 dpi = 10 pouces ; une catégorie sur six d'un
#: histogramme dispose donc d'environ 1,6 pouce, soit seize signes en corps 9.
LARGEUR_D_UNE_ETIQUETTE = 16


def etiquettes_repliees(etiquettes: Sequence[str], colonnes: int) -> list[str]:
    """Les étiquettes telles qu'elles tiennent, repliées plutôt que rognées.

    Relevé par la cliente le 26/10/2026 : des « libellés tronqués » sous les
    figures. Matplotlib ne tronque pas, il laisse se chevaucher — ce que le
    lecteur lit comme une troncature. Un nom de pays, de segment ou de
    concurrent dépasse régulièrement la largeur d'une catégorie.

    `colonnes` est la largeur utile en signes : elle dépend du nombre de
    catégories, donc de l'axe, et c'est l'appelant qui la connaît.
    """
    largeur = max(colonnes, 8)
    return [
        "\n".join(textwrap.wrap(str(etiquette), largeur)) or str(etiquette)
        for etiquette in etiquettes
    ]


# ── Comparaisons ─────────────────────────────────────────────────────────────


def barres_verticales(
    palette: Palette, etiquettes: Sequence[str], valeurs: Sequence[float], unite: str = ""
) -> bytes:
    figure, axes = _figure(palette)
    # Une couleur PAR BARRE, comme le document validé : ses histogrammes
    # graduent crème / bronze / prune d'une barre à l'autre. Une seule couleur
    # rendait une comparaison à trois barres plate et monotone — et interdisait
    # au lecteur de suivre une barre d'une figure à l'autre.
    hauteurs = longueurs_visibles(valeurs)
    axes.bar(
        list(etiquettes), hauteurs,
        color=_couleurs(palette, len(valeurs)), width=0.55,
    )
    axes.grid(axis="y", color=palette.fond_clair_alt, linewidth=0.8)
    axes.set_axisbelow(True)
    axes.set_xticks(range(len(etiquettes)))
    axes.set_xticklabels(
        etiquettes_repliees(
            etiquettes, LARGEUR_D_UNE_ETIQUETTE * 6 // max(len(etiquettes), 1)
        ),
        rotation=0,
    )
    # Le chiffre se pose sur la barre DESSINÉE et dit la valeur VRAIE : posé à
    # la valeur, il retombait au ras de l'axe pour les barres relevées.
    for index, (valeur, hauteur) in enumerate(zip(valeurs, hauteurs, strict=True)):
        axes.text(
            index, hauteur, f" {_fmt(valeur)}{unite}", ha="center", va="bottom",
            fontsize=9, color=palette.prune_fonce,
        )
    return _exporter(figure, palette)


def barres_horizontales(
    palette: Palette, etiquettes: Sequence[str], valeurs: Sequence[float], unite: str = ""
) -> bytes:
    figure, axes = _figure(palette, hauteur_ratio=0.06 * max(len(etiquettes), 4))
    positions = range(len(etiquettes))
    longueurs = longueurs_visibles(valeurs)
    axes.barh(
        list(positions), longueurs,
        color=_couleurs(palette, len(valeurs)), height=0.55,
    )
    axes.set_yticks(list(positions))
    # Une barre horizontale laisse toute la largeur de la figure à son nom :
    # il est replié bien plus tard que sous un histogramme.
    axes.set_yticklabels(etiquettes_repliees(etiquettes, LARGEUR_D_UNE_ETIQUETTE * 2))
    axes.invert_yaxis()
    axes.grid(axis="x", color=palette.fond_clair_alt, linewidth=0.8)
    axes.set_axisbelow(True)
    for index, (valeur, longueur) in enumerate(zip(valeurs, longueurs, strict=True)):
        axes.text(
            longueur, index, f" {_fmt(valeur)}{unite}", va="center",
            fontsize=9, color=palette.prune_fonce,
        )
    return _exporter(figure, palette)


def barres_groupees(
    palette: Palette,
    etiquettes: Sequence[str],
    series: Sequence[tuple[str, Sequence[float]]],
    unite: str = "",
) -> bytes:
    """Comparaison de plusieurs séries : concurrents, années, zones."""
    figure, axes = _figure(palette)
    positions = np.arange(len(etiquettes), dtype=float)
    largeur = 0.8 / max(len(series), 1)
    couleurs = _couleurs(palette, len(series))
    # Le plancher se calcule sur TOUTES les séries : l'axe leur est commun, et
    # une série entière peut être écrasée par une autre (règle 4 — la classe).
    toutes = [float(v) for _, valeurs in series for v in valeurs]
    hauteurs = iter(longueurs_visibles(toutes))
    for index, (nom, valeurs) in enumerate(series):
        axes.bar(
            positions + index * largeur,
            [next(hauteurs) for _ in valeurs], largeur * 0.9,
            label=nom, color=couleurs[index],
        )
    axes.set_xticks(positions + largeur * (len(series) - 1) / 2)
    axes.set_xticklabels(etiquettes_repliees(
        etiquettes, LARGEUR_D_UNE_ETIQUETTE * 6 // max(len(etiquettes), 1)
    ))
    axes.grid(axis="y", color=palette.fond_clair_alt, linewidth=0.8)
    axes.set_axisbelow(True)
    _legende(axes, palette)
    if unite:
        axes.set_ylabel(unite, fontsize=9, color=palette.texte_legende)
    return _exporter(figure, palette)


def barres_empilees(
    palette: Palette,
    etiquettes: Sequence[str],
    series: Sequence[tuple[str, Sequence[float]]],
    unite: str = "",
) -> bytes:
    """Structure d'un total : mix produit, décomposition d'un chiffre d'affaires."""
    figure, axes = _figure(palette)
    couleurs = _couleurs(palette, len(series))
    cumul = np.zeros(len(etiquettes))
    for index, (nom, valeurs) in enumerate(series):
        hauteurs = np.array(list(valeurs), dtype=float)
        axes.bar(
            list(etiquettes), hauteurs, bottom=cumul, label=nom,
            color=couleurs[index], width=0.55,
        )
        cumul += hauteurs
    axes.grid(axis="y", color=palette.fond_clair_alt, linewidth=0.8)
    axes.set_axisbelow(True)
    _legende(axes, palette)
    if unite:
        axes.set_ylabel(unite, fontsize=9, color=palette.texte_legende)
    return _exporter(figure, palette)


# ── Évolutions ───────────────────────────────────────────────────────────────


def courbes(
    palette: Palette,
    abscisses: Sequence[str],
    series: Sequence[tuple[str, Sequence[float]]],
    unite: str = "",
) -> bytes:
    figure, axes = _figure(palette)
    couleurs = _couleurs(palette, len(series))
    for index, (nom, valeurs) in enumerate(series):
        axes.plot(
            list(abscisses), list(valeurs), marker="o", markersize=4,
            linewidth=_epaisseur(len(series)),
            color=couleurs[index], label=nom,
        )
    axes.grid(axis="y", color=palette.fond_clair_alt, linewidth=0.8)
    axes.set_axisbelow(True)
    if len(series) > 1:
        _legende(axes, palette)
    if unite:
        axes.set_ylabel(unite, fontsize=9, color=palette.texte_legende)
    return _exporter(figure, palette)


def aires(
    palette: Palette,
    abscisses: Sequence[str],
    series: Sequence[tuple[str, Sequence[float]]],
    unite: str = "",
) -> bytes:
    """Évolution d'une composition : saisonnalité, montée en charge."""
    figure, axes = _figure(palette)
    couleurs = _couleurs(palette, len(series))
    axes.stackplot(
        list(abscisses), *[list(valeurs) for _, valeurs in series],
        labels=[nom for nom, _ in series], colors=couleurs, alpha=0.92,
    )
    axes.grid(axis="y", color=palette.fond_clair_alt, linewidth=0.8)
    axes.set_axisbelow(True)
    _legende(axes, palette)
    if unite:
        axes.set_ylabel(unite, fontsize=9, color=palette.texte_legende)
    return _exporter(figure, palette)


# ── Répartitions ─────────────────────────────────────────────────────────────


def camembert(
    palette: Palette, etiquettes: Sequence[str], valeurs: Sequence[float]
) -> bytes:
    """Parts d'un tout : structure d'un marché, poids des canaux."""
    figure, axes = _figure(palette, hauteur_ratio=0.52)
    couleurs = _couleurs(palette, len(valeurs))
    _, _, pourcentages = axes.pie(
        list(valeurs), labels=list(etiquettes), colors=couleurs,
        autopct=_part_lisible, startangle=90, counterclock=False,
        textprops={"fontsize": 9, "color": palette.texte_corps},
        wedgeprops={"edgecolor": palette.fond_graphique, "linewidth": 2},
    )
    _pourcentages_lisibles(pourcentages, couleurs)
    axes.set_aspect("equal")
    return _exporter(figure, palette)


def anneau(
    palette: Palette,
    etiquettes: Sequence[str],
    valeurs: Sequence[float],
    centre: str = "",
) -> bytes:
    """Camembert évidé, avec un chiffre au centre. Plus lisible qu'un camembert."""
    figure, axes = _figure(palette, hauteur_ratio=0.52)
    couleurs = _couleurs(palette, len(valeurs))
    _, _, pourcentages = axes.pie(
        list(valeurs), labels=list(etiquettes), colors=couleurs,
        autopct="%1.0f %%", startangle=90, counterclock=False, pctdistance=0.78,
        textprops={"fontsize": 9, "color": palette.texte_corps},
        wedgeprops={"width": 0.42, "edgecolor": palette.fond_graphique, "linewidth": 2},
    )
    _pourcentages_lisibles(pourcentages, couleurs)
    if centre:
        axes.text(
            0, 0, centre, ha="center", va="center", fontsize=15,
            color=palette.primaire, fontweight="bold",
        )
    axes.set_aspect("equal")
    return _exporter(figure, palette)


#: Largeurs extremes des marches d'un entonnoir, en fraction de la largeur
#: utile. La derniere marche reste largement visible : c'est tout l'objet.
_ENTONNOIR_LARGEUR_MAX = 1.0
_ENTONNOIR_LARGEUR_MIN = 0.34

#: Épaisseur d'une marche, en pixels : celle de SON texte, plus une marge. Elle
#: ne dépend ni du nombre de marches, ni du libellé des autres : calculée sur le
#: plus long, elle rendait leur pavé aux marches d'une ligne dès qu'une voisine
#: en comptait cinq. La hauteur de l'image était fixée à trois
#: marches au moins, et deux marches se partageaient la place de trois : un
#: marché accessible face à un marché visé sortait en pavé sombre de 220 pixels
#: sur toute la largeur — le reproche qu'Evangéline faisait aux barres (« des
#: gros pavés noirs », étude `a6947890`).
_ENTONNOIR_LIGNE_PX = 38
_ENTONNOIR_MARGE_PX = 42
_ENTONNOIR_ECART_PX = 16
#: Ce qui sépare le texte du bord de la marche, de chaque côté.
_ENTONNOIR_BORD_PX = 28


def _hauteur_du_titre_px() -> int:
    """La place du titre dessiné dans l'image, quand il y en a un."""
    if not _titre_courant:
        return 0
    return 50 + 50 * len(textwrap.wrap(_titre_courant, _TITRE_LARGEUR))


def _plier_a_la_largeur(
    texte: str, largeur_px: float, mesurer: Callable[[str], float]
) -> list[str]:
    """Les lignes de `texte`, dont aucune ne dépasse `largeur_px` une fois DESSINÉE.

    Compter des signes ne suffit pas : trente-quatre « i » et trente-quatre
    « M » n'ont pas la même largeur, et la dernière marche est trois fois plus
    étroite que la première. Un mot plus long que la marche se coupe d'abord
    après ses traits d'union, sinon où il faut : un mot coupé se lit, un mot qui
    sort de la marche se perd sur le fond.

    Seules les espaces ordinaires se coupent. Les insécables d'un montant
    (« 1 234 567 € ») tiennent leurs chiffres ensemble.
    """
    lignes: list[str] = []
    courante = ""
    for mot in [m for m in re.split(r"[ \n]+", texte) if m]:
        essai = f"{courante} {mot}" if courante else mot
        if mesurer(essai) <= largeur_px:
            courante = essai
            continue
        if courante:
            lignes.append(courante)
            courante = ""
        for morceau in re.findall(r"[^-]+-*|-+", mot):
            if mesurer(courante + morceau) <= largeur_px:
                courante += morceau
                continue
            if courante:
                lignes.append(courante)
                courante = ""
            for signe in morceau:
                if courante and mesurer(courante + signe) > largeur_px:
                    lignes.append(courante)
                    courante = ""
                courante += signe
    if courante:
        lignes.append(courante)
    return lignes


def entonnoir(
    palette: Palette,
    etapes: Sequence[tuple[str, float]],
    unite: str = "",
    valeurs_affichees: Sequence[str] | None = None,
) -> bytes:
    """Marché total vers marché atteignable, ou parcours de conversion.

    ## La largeur porte l'ORDRE, l'étiquette porte la valeur

    Elle était strictement proportionnelle à la valeur. Sur un parcours de
    conversion — 1 000 visiteurs, 200 prospects, 40 clients — c'est parfait.
    Sur un entonnoir de marché, ça ne marche pas : un TAM/SAM/SOM enjambe
    presque toujours plusieurs ordres de grandeur.

    Mesuré le 05/08/2026 en dessinant la figure hors ligne, sur le socle Joalie :
    marché national 4 200 M€, marché parisien 240 M€, marché atteignable
    1,8 M€. La deuxième marche devenait un trait, la **troisième n'avait aucun
    pixel** — le lecteur ne voyait pas qu'il existait une troisième étape. Une
    figure qui efface une de ses données est fausse, quelle que soit la rigueur
    du calcul qui l'a produite.

    Les largeurs décroissent donc par RANG, entre `_ENTONNOIR_LARGEUR_MAX` et
    `_ENTONNOIR_LARGEUR_MIN`. La géométrie dit « ça se resserre, dans cet
    ordre » ; le chiffre, lui, est écrit sur chaque marche et reste exact. C'est
    la convention de toutes les études de marché, et elle ne prétend pas être un
    diagramme en barres — ce que la largeur proportionnelle, elle, laissait
    croire.
    """
    figure, axes = _figure(palette)
    # Une étiquette hors champ, pour mesurer le texte avec la police et la
    # graisse RÉELLES de la figure : celles du serveur ne sont pas celles du
    # poste de développement.
    # `parse_math=False` : deux `$` dans une étiquette (un marché en dollars)
    # passeraient en notation mathématique, et disparaîtraient.
    etalon = axes.text(0, 0, "", fontsize=10, fontweight="bold", parse_math=False)

    def mesurer(texte: str) -> float:
        etalon.set_text(texte)
        return float(etalon.get_window_extent().width)

    marches: list[tuple[float, list[str]]] = []
    dernier = max(len(etapes) - 1, 1)
    for index, (nom, valeur) in enumerate(etapes):
        largeur = _ENTONNOIR_LARGEUR_MAX - (
            (_ENTONNOIR_LARGEUR_MAX - _ENTONNOIR_LARGEUR_MIN) * index / dernier
        )
        # `valeurs_affichees` porte chaque montant a SON echelle — « 600 k€ »
        # plutot que « 0,0006 Md€ ». Un entonnoir n'a pas d'axe commun : rien
        # n'oblige ses marches a partager une unite.
        montant = (
            valeurs_affichees[index]
            if valeurs_affichees is not None and index < len(valeurs_affichees)
            else f"{_fmt(valeur)}{unite}"
        )
        # Le montant se lit d'un bloc, avec son point médian : ses espaces
        # deviennent insécables. Il passe à la ligne entier, sauf s'il est à
        # lui seul plus large que la marche.
        insecable = chr(0xA0)
        valeur_ecrite = f"·{insecable}{insecable}{montant}".replace(" ", insecable)
        lignes = _plier_a_la_largeur(
            f"{nom}{insecable} {valeur_ecrite}" if nom.strip() else valeur_ecrite,
            largeur * LARGEUR_PX - 2 * _ENTONNOIR_BORD_PX,
            mesurer,
        )
        # Seul sur sa ligne, le montant n'a plus rien à séparer.
        marches.append((
            largeur,
            [ligne.removeprefix("·").strip() for ligne in lignes],
        ))
    etalon.remove()

    hauteurs = [
        max(len(lignes), 1) * _ENTONNOIR_LIGNE_PX + _ENTONNOIR_MARGE_PX
        for _largeur, lignes in marches
    ]
    # L'axe vertical compte en PIXELS : chaque marche y prend sa hauteur.
    corps_px = sum(h + _ENTONNOIR_ECART_PX for h in hauteurs) or (
        _ENTONNOIR_LIGNE_PX + _ENTONNOIR_MARGE_PX
    )
    figure.set_size_inches(
        LARGEUR_PX / DPI, (corps_px + _hauteur_du_titre_px()) / DPI
    )

    couleurs = _couleurs(palette, len(etapes))
    haut = _ENTONNOIR_ECART_PX / 2
    for index, ((largeur, lignes), hauteur) in enumerate(
        zip(marches, hauteurs, strict=True)
    ):
        milieu = haut + hauteur / 2
        axes.barh(
            milieu, largeur, left=(1 - largeur) / 2, height=hauteur,
            color=couleurs[index],
        )
        # La couleur du texte se déduit du FOND RÉEL de la marche, jamais de
        # son rang. Elle se déduisait de l'index — clair sur la première,
        # sombre sur toutes les autres — et la palette ne compte que quatre
        # teintes : un entonnoir à cinq marches reprenait la teinte sombre du
        # début, et sa dernière marche portait du texte noir sur fond noir.
        # Mesuré sur le livrable réel `4b827759` : la marche « Marché
        # atteignable par Joalie » était invisible.
        axes.text(
            0.5, milieu, "\n".join(lignes), ha="center", va="center",
            fontsize=10, color=texte_lisible_sur(couleurs[index]), fontweight="bold",
            parse_math=False,
        )
        haut += hauteur + _ENTONNOIR_ECART_PX
    axes.set_xlim(0, 1)
    # De la première marche en haut à la dernière en bas, sans la marge que
    # matplotlib ajoute d'office.
    axes.set_ylim(corps_px, 0)
    axes.set_xticks([])
    axes.set_yticks([])
    return _exporter(figure, palette)


# ── Évaluations ──────────────────────────────────────────────────────────────


def radar(
    palette: Palette,
    axes_noms: Sequence[str],
    series: Sequence[tuple[str, Sequence[float]]],
    maximum: float = 5.0,
) -> bytes:
    """Notation multi-critères : diagnostic, comparaison à un concurrent."""
    largeur_pouces = LARGEUR_PX / DPI
    figure = plt.figure(figsize=(largeur_pouces, largeur_pouces * 0.52), dpi=DPI)
    figure.set_layout_engine("constrained")
    figure.patch.set_facecolor(palette.fond_graphique)
    plt.rcParams["font.family"] = POLICE
    axes = figure.add_subplot(111, polar=True)
    axes.set_facecolor(palette.fond_graphique)

    angles = np.linspace(0, 2 * np.pi, len(axes_noms), endpoint=False).tolist()
    angles += angles[:1]
    couleurs = _couleurs(palette, len(series))
    for index, (nom, valeurs) in enumerate(series):
        points = [*list(valeurs), list(valeurs)[0]]
        axes.plot(
            angles, points, linewidth=_epaisseur(len(series)),
            color=couleurs[index], label=nom,
        )
        axes.fill(angles, points, color=couleurs[index], alpha=0.18)
    axes.set_xticks(angles[:-1])
    axes.set_xticklabels(list(axes_noms), fontsize=9, color=palette.texte_corps)
    axes.set_ylim(0, maximum)
    axes.tick_params(colors=palette.texte_legende, labelsize=8)
    axes.grid(color=palette.fond_clair_alt, linewidth=0.8)
    axes.spines["polar"].set_visible(False)
    if len(series) > 1:
        legende = axes.legend(
            frameon=False, fontsize=8, loc="upper center",
            bbox_to_anchor=(0.5, -0.08), ncol=min(len(series), 4),
        )
        for texte in legende.get_texts():
            texte.set_color(palette.texte_corps)
    return _exporter(figure, palette)


def jauges(
    palette: Palette, notes: Sequence[tuple[str, float]], maximum: float = 5.0
) -> bytes:
    """Scores sur un maximum commun : critères d'un diagnostic, notation d'un site."""
    figure, axes = _figure(palette, hauteur_ratio=0.075 * max(len(notes), 4))
    positions = list(range(len(notes)))
    axes.barh(positions, [maximum] * len(notes), color=palette.fond_clair, height=0.5)
    axes.barh(
        positions, [note for _, note in notes], color=palette.primaire, height=0.5
    )
    axes.set_yticks(positions)
    axes.set_yticklabels([nom for nom, _ in notes], fontsize=9)
    axes.invert_yaxis()
    axes.set_xlim(0, maximum)
    axes.set_xticks([])
    for index, (_, note) in enumerate(notes):
        axes.text(
            note, index, f"  {_fmt(note)} / {_fmt(maximum)}", va="center",
            fontsize=9, color=palette.prune_fonce, fontweight="bold",
        )
    return _exporter(figure, palette)


#: Au-delà, un nom d'acteur déborde sur ses voisins quoi qu'on fasse.
#: « Comptoir National de l'Or/Gold.fr » fait 33 signes et traverse un quart
#: de la figure. Largeur d'une LIGNE : le nom se replie au-delà, il n'est plus
#: coupé (voir `_replier_le_nom`).
_NOM_SUR_MATRICE_MAX = 22

#: Les positions d'étiquette essayées, dans l'ordre, autour d'un point.
#: (décalage x, décalage y, alignement horizontal, alignement vertical)
_PLACEMENTS: tuple[tuple[int, int, str, str], ...] = (
    (0, 14, "center", "bottom"),
    (0, -16, "center", "top"),
    (14, 0, "left", "center"),
    (-14, 0, "right", "center"),
    (0, 28, "center", "bottom"),
    (0, -30, "center", "top"),
    (14, 16, "left", "bottom"),
    (-14, -18, "right", "top"),
)


def _replier_le_nom(nom: str) -> str:
    """Le nom d'un acteur sur autant de lignes qu'il en faut, jamais coupé.

    Il était coupé à 21 signes en plein mot, suivi de « … » : « Comptoir
    National de l'Or/Gold.fr » devenait « Comptoir National de… », et deux
    enseignes au même début se confondaient sur la carte. Règle du client du
    30/09/2026 : « libellés non tronqués ». Même repli que les étiquettes
    d'axe (`donnees_graphiques.replier`), à la largeur d'une étiquette de point.
    """
    from .donnees_graphiques import replier  # noqa: PLC0415

    return replier(nom, _NOM_SUR_MATRICE_MAX)


def _placements_sans_chevauchement(
    points: Sequence[tuple[str, float, float]],
) -> list[tuple[int, int, str, str]]:
    """Une position d'étiquette par point, distincte pour les points voisins.

    ## Le défaut

    Toutes les étiquettes étaient posées AU MÊME endroit relatif — quatorze
    points au-dessus du marqueur, centrées. Deux acteurs voisins sur une
    échelle de 1 à 5, et les deux noms se superposent exactement. Avec onze
    concurrents sur une grille de vingt-cinq cases, la collision est certaine.

    Signalé par la cliente le 11/08/2026 sur une étude notée 8,5/10 : « des
    noms et mots se chevauchent encore sur des cartes ou matrice de
    positionnement ».

    ## La méthode, et sa limite

    Les points sont regroupés par case d'un demi-point ; à l'intérieur d'une
    case, chaque étiquette prend la position suivante du tour — dessus,
    dessous, droite, gauche, puis plus loin. Huit positions suffisent à
    séparer huit acteurs exactement superposés, ce qui n'arrive pas.

    Ce n'est pas un placement optimal au pixel près : il faudrait mesurer le
    texte rendu, donc dessiner deux fois. C'est un placement qui garantit que
    deux étiquettes VOISINES ne partagent jamais la même position — ce qui
    est exactement le défaut observé.
    """
    occupation: dict[tuple[int, int], int] = {}
    placements: list[tuple[int, int, str, str]] = []
    for _, x, y in points:
        case = (round(x * 2), round(y * 2))
        rang = occupation.get(case, 0)
        occupation[case] = rang + 1
        placements.append(_PLACEMENTS[rang % len(_PLACEMENTS)])
    return placements


def matrice_positionnement(
    palette: Palette,
    points: Sequence[tuple[str, float, float]],
    axe_x: str = "",
    axe_y: str = "",
) -> bytes:
    """Nuage étiqueté : positionnement concurrentiel, matrice de risques."""
    figure, axes = _figure(palette, hauteur_ratio=0.62)
    couleurs = _couleurs(palette, len(points))
    placements = _placements_sans_chevauchement(points)
    for index, (nom, x, y) in enumerate(points):
        decalage_x, decalage_y, ha, va = placements[index]
        axes.scatter(x, y, s=260, color=couleurs[index], zorder=3)
        axes.annotate(
            _replier_le_nom(nom), (x, y), textcoords="offset points",
            xytext=(decalage_x, decalage_y), ha=ha, va=va,
            fontsize=9, color=palette.texte_corps,
        )
    axes.grid(color=palette.fond_clair_alt, linewidth=0.8)
    axes.set_axisbelow(True)
    axes.set_xlabel(axe_x, fontsize=9, color=palette.texte_legende)
    axes.set_ylabel(axe_y, fontsize=9, color=palette.texte_legende)
    axes.set_xlim(0, 5.5)
    axes.set_ylim(0, 5.5)
    return _exporter(figure, palette)


def carte_chaleur(
    palette: Palette,
    lignes: Sequence[str],
    colonnes: Sequence[str],
    valeurs: Sequence[Sequence[float]],
) -> bytes:
    """Grille colorée : criticité des risques, attractivité par marché."""
    figure, axes = _figure(palette, hauteur_ratio=0.085 * max(len(lignes), 4))
    echelle = LinearSegmentedColormap.from_list(
        "evkha", [palette.fond_clair, palette.rose_pale, palette.primaire]
    )
    grille = np.array([list(ligne) for ligne in valeurs], dtype=float)
    axes.imshow(grille, cmap=echelle, aspect="auto")
    axes.set_xticks(range(len(colonnes)))
    axes.set_xticklabels(list(colonnes), fontsize=9)
    axes.set_yticks(range(len(lignes)))
    axes.set_yticklabels(list(lignes), fontsize=9)
    maximum = float(grille.max()) if grille.size else 1.0
    for i in range(grille.shape[0]):
        for j in range(grille.shape[1]):
            valeur = float(grille[i, j])
            couleur = (
                palette.texte_sur_primaire
                if valeur > maximum * 0.62
                else palette.prune_fonce
            )
            axes.text(
                j, i, f"{_fmt(valeur)}", ha="center", va="center",
                fontsize=9, color=couleur, fontweight="bold",
            )
    return _exporter(figure, palette)


# ── Démographie et temps ─────────────────────────────────────────────────────


def pyramide_ages(
    palette: Palette,
    tranches: Sequence[str],
    gauche: Sequence[float],
    droite: Sequence[float],
    libelles: tuple[str, str] = ("Femmes", "Hommes"),
) -> bytes:
    """Structure démographique d'une clientèle ou d'un bassin de population."""
    figure, axes = _figure(palette, hauteur_ratio=0.075 * max(len(tranches), 5))
    positions = np.arange(len(tranches), dtype=float)
    axes.barh(
        positions, [-valeur for valeur in gauche], color=palette.primaire,
        height=0.72, label=libelles[0],
    )
    axes.barh(
        positions, list(droite), color=_accent_de_serie(palette),
        height=0.72, label=libelles[1],
    )
    axes.set_yticks(positions)
    axes.set_yticklabels(list(tranches), fontsize=9)
    maximum = max([*list(gauche), *list(droite)], default=1.0) or 1.0
    axes.set_xlim(-maximum * 1.15, maximum * 1.15)
    axes.set_xticks([])
    axes.axvline(0, color=palette.fond_clair_alt, linewidth=1)
    _legende(axes, palette)
    return _exporter(figure, palette)


def chronologie(palette: Palette, jalons: Sequence[tuple[str, str]]) -> bytes:
    """Frise horizontale : vagues d'ouverture, plan à trois horizons."""
    figure, axes = _figure(palette, hauteur_ratio=0.30)
    positions = np.linspace(0.05, 0.95, max(len(jalons), 1))
    axes.plot([0.02, 0.98], [0, 0], color=palette.fond_clair_alt, linewidth=3, zorder=1)
    couleurs = _couleurs(palette, len(jalons))
    for index, ((date, texte), abscisse) in enumerate(
        zip(jalons, positions, strict=False)
    ):
        axes.scatter(abscisse, 0, s=300, color=couleurs[index], zorder=3)
        haut = index % 2 == 0
        axes.annotate(
            date, (abscisse, 0), textcoords="offset points",
            xytext=(0, 30 if haut else -34), ha="center",
            fontsize=10, fontweight="bold", color=palette.primaire,
        )
        axes.annotate(
            texte, (abscisse, 0), textcoords="offset points",
            xytext=(0, 15 if haut else -50), ha="center",
            fontsize=8, color=palette.texte_corps,
        )
    axes.set_xlim(0, 1)
    axes.set_ylim(-1, 1)
    axes.set_xticks([])
    axes.set_yticks([])
    return _exporter(figure, palette)


# ── Catalogue ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class DefinitionGraphique:
    """Ce qu'un type de graphique attend, et ce à quoi il sert.

    Ce catalogue est destiné à être lu par la couche de génération : elle y
    choisit un visuel adapté au secteur d'activité, au lieu d'appliquer un type
    figé par chapitre. Le champ `usage` est repris tel quel dans le prompt.
    """

    nom: str
    usage: str
    champs: tuple[str, ...]


#: Types déclarables dans le contrat de chapitre -> fonction de rendu.
RENDU_PAR_TYPE = {
    "barres": barres_verticales,
    "barres_horizontales": barres_horizontales,
    "barres_groupees": barres_groupees,
    "barres_empilees": barres_empilees,
    "courbes": courbes,
    "aires": aires,
    "camembert": camembert,
    "anneau": anneau,
    "entonnoir": entonnoir,
    "radar": radar,
    "jauges": jauges,
    "matrice_positionnement": matrice_positionnement,
    "carte_chaleur": carte_chaleur,
    "pyramide_ages": pyramide_ages,
    "chronologie": chronologie,
}

CATALOGUE: dict[str, DefinitionGraphique] = {
    "barres": DefinitionGraphique(
        "barres", "Comparer des grandeurs de même nature",
        ("etiquettes", "valeurs", "unite")),
    "barres_horizontales": DefinitionGraphique(
        "barres_horizontales", "Classer des éléments dont les libellés sont longs",
        ("etiquettes", "valeurs", "unite")),
    "barres_groupees": DefinitionGraphique(
        "barres_groupees", "Comparer plusieurs séries : concurrents, années, zones",
        ("etiquettes", "series", "unite")),
    "barres_empilees": DefinitionGraphique(
        "barres_empilees", "Montrer la structure d'un total : mix produit, canaux",
        ("etiquettes", "series", "unite")),
    "courbes": DefinitionGraphique(
        "courbes", "Suivre une évolution passée ou une projection",
        ("abscisses", "series", "unite")),
    "aires": DefinitionGraphique(
        "aires", "Évolution d'une composition : saisonnalité, montée en charge",
        ("abscisses", "series", "unite")),
    "camembert": DefinitionGraphique(
        "camembert", "Répartition en parts d'un tout",
        ("etiquettes", "valeurs")),
    "anneau": DefinitionGraphique(
        "anneau", "Répartition avec un chiffre clé mis en avant au centre",
        ("etiquettes", "valeurs", "centre")),
    "entonnoir": DefinitionGraphique(
        "entonnoir", "Marché total vers atteignable, ou parcours de conversion",
        ("etapes", "unite")),
    "radar": DefinitionGraphique(
        "radar", "Notation multi-critères : diagnostic, comparaison à un concurrent",
        ("axes_noms", "series", "maximum")),
    "jauges": DefinitionGraphique(
        "jauges", "Scores sur un maximum commun",
        ("notes", "maximum")),
    "matrice_positionnement": DefinitionGraphique(
        "matrice_positionnement", "Positionner des acteurs sur deux axes",
        ("points", "axe_x", "axe_y")),
    "carte_chaleur": DefinitionGraphique(
        "carte_chaleur", "Criticité croisée : risques, attractivité par marché",
        ("lignes", "colonnes", "valeurs")),
    "pyramide_ages": DefinitionGraphique(
        "pyramide_ages", "Structure démographique d'une clientèle ou d'un bassin",
        ("tranches", "gauche", "droite", "libelles")),
    "chronologie": DefinitionGraphique(
        "chronologie", "Jalons dans le temps : vagues d'ouverture, plan par horizons",
        ("jalons",)),
}

#: Liste fermée des types, dans l'ordre alphabétique. Sert d'`enum` au schéma
#: de chapitre : le modèle ne peut déclarer que ces valeurs.
TYPES_DISPONIBLES: tuple[str, ...] = tuple(sorted(RENDU_PAR_TYPE))


def resume_catalogue() -> str:
    """Le catalogue en texte, à insérer dans un prompt de chapitre."""
    return "\n".join(
        f"- `{definition.nom}` : {definition.usage}. "
        f"Champs : {', '.join(definition.champs)}."
        for definition in CATALOGUE.values()
    )


def rendre(
    palette: Palette,
    type_graphique: str,
    donnees: dict[str, Any],
    titre: str = "",
) -> bytes:
    """Produit le PNG d'un graphique. Repli en barres si le type est inconnu.

    Le repli est délibéré : un visuel approximatif vaut mieux qu'un livrable
    qui ne sort pas parce que le modèle a inventé un nom de type.

    `titre` est dessiné DANS l'image. Le document validé par la cliente fait
    ainsi pour ses dix figures — « Marché mondial de la bijouterie, périmètre
    large (Md$) », « Scénarios — indice d'activité (2025 = 100) » — et c'est ce
    qui rend chaque image lisible seule, une fois sortie du document.

    Notre rendu posait le titre dans un paragraphe Word au-dessus. À l'œil, la
    différence saute : la figure du modèle est un objet complet, la nôtre une
    image anonyme précédée d'une ligne de texte. Mesuré le 05/08/2026 en
    ouvrant les dix images du document de référence.
    """
    global _titre_courant  # noqa: PLW0603 — voir la note sur `_titre_courant`
    _titre_courant = titre.strip()
    try:
        fonction = RENDU_PAR_TYPE.get(type_graphique)
        if fonction is None:
            return barres_verticales(
                palette, donnees.get("etiquettes", []), donnees.get("valeurs", []),
                donnees.get("unite", ""),
            )
        return fonction(palette, **donnees)  # type: ignore[operator,no-any-return]
    finally:
        # Sans ce retablissement, la figure SUIVANTE heriterait de ce titre.
        _titre_courant = ""

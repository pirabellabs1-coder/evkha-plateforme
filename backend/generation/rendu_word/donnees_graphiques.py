"""Résolution d'un graphique déclaré par un chapitre contre le socle.

Un chapitre ne porte pas de valeurs : il porte le *type* de visuel qu'il veut
et les *identifiants* du socle qui doivent l'alimenter. C'est ici que les deux
se rencontrent, et c'est le seul endroit du système où une figure reçoit des
chiffres.

**Règle unique, et elle n'a pas d'exception : aucune valeur n'est fabriquée.**
Si le socle ne peut pas alimenter le type demandé, le graphique est abandonné
et le motif est enregistré. Il n'est jamais complété, jamais approché, jamais
rempli d'un ordre de grandeur plausible. Un graphique inventé est indétectable
à la lecture, contrairement à un graphique absent — c'est exactement le défaut
que la refonte doit supprimer.

Quand le type demandé n'est pas alimentable mais qu'un autre l'est avec les
mêmes données, le graphique est **converti** plutôt qu'abandonné : trois
montants demandés en courbes n'ont pas d'axe temporel, mais font des barres
parfaitement honnêtes.
"""
from __future__ import annotations

import math
import re
import textwrap
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from ..socle.referentiel import FamilleUnite
from ..socle.schema import (
    SELECTEURS_D_ACTEURS,
    DonneeSocle,
    Socle,
    famille_de_l_unite,
    nombre_francais,
    unite_lisible,
    valeur_en_unites_de_base,
)
from .texte import libelle_affiche

#: Types alimentés par une simple liste de valeurs scalaires.
_SCALAIRES = (
    "barres", "barres_horizontales", "camembert", "anneau", "entonnoir", "jauges"
)

#: Les formes qui dessinent les PARTS D'UN TOUT. Une seule définition, lue par
#: les résolveurs, le catalogue et le contrôle de spécification (règle 5 : elle
#: vivait en trois copies, revue du 30/09/2026).
FORMES_DE_PARTS = frozenset({"camembert", "anneau"})


@dataclass(frozen=True)
class Resolution:
    """Ce qu'on a pu faire de la demande du chapitre.

    `donnees` vide signifie abandon ; `motif` dit pourquoi, en clair, pour
    figurer dans le rapport d'assemblage. Un abandon silencieux serait un
    échec déguisé en succès (règle 1).
    """

    type_graphique: str = ""
    donnees: dict[str, Any] | None = None
    motif: str = ""
    #: Vrai si le type rendu diffère du type demandé par le chapitre.
    converti: bool = False

    @property
    def retenu(self) -> bool:
        return self.donnees is not None


#: Longueur au-delà de laquelle une étiquette de figure devient illisible.
#:
#: Mesurée, pas choisie. Première génération réelle complète (`90cbb3d9`,
#: 05/08/2026) : les deux graphiques du livrable portaient en abscisse
#: « Croissance annuelle estimée du marché mondial de la joaillerie, ordre de
#: grandeur sectoriel luxe/joaillerie » — 96 signes. Les deux étiquettes se
#: chevauchaient et débordaient de l'image.
ETIQUETTE_MAX = 34


def etiquette_de(donnee: DonneeSocle) -> str:
    """Nom COURT d'une donnée, pour l'axe d'une figure.

    Le `libelle` du socle est une définition : il doit lever toute ambiguïté sur
    ce que le chiffre mesure, donc il est long, et c'est très bien — il sert au
    modèle, aux contrôles et aux notes de source. Il ne peut simplement pas
    servir d'étiquette d'axe.

    La règle est générale, et pas une liste de cas (règle 4) : on garde le
    segment de tête — ce qui précède la première virgule, parenthèse ou tiret,
    qui porte toujours la nature de la grandeur — puis on borne. Un libellé
    déjà court traverse inchangé.

    Le nom n'est jamais remplacé par l'identifiant : `marche_mondial_croissance`
    est un repère de code, pas un mot que le lecteur d'une étude doit voir.

    **Ce qui dépasse est REPLIÉ, plus tronqué.** Le document validé écrit
    « Attractivité du / segment » et « Capacité de / preuve » sur deux lignes.
    Couper à « Marché parisien de la joaillerie… » fait perdre au lecteur
    précisément ce qui distingue cette barre de la suivante ; le repli garde
    tout, et matplotlib gère la hauteur.

    Le repli était pourtant borné à DEUX lignes, avec « … » au-delà
    (`max_lines=2, placeholder="…"`) : un libellé de plus de 68 signes restait
    coupé, par notre code. Règle du client du 30/09/2026 : « libellés non
    tronqués ». Une étiquette de trois lignes se lit ; une étiquette coupée se
    devine. Le repli n'a donc plus de plafond — voir `replier`.
    """
    return replier(_tete(donnee.libelle))


def _tete(libelle: str) -> str:
    """Le segment de tête d'un libellé : ce qui précède virgule, parenthèse, tiret.

    Lu sur le libellé AFFICHÉ : le socle écrit « TAM — e-commerce… », et la
    tête d'un tel libellé était le sigle seul — les barres de l'entonnoir
    s'intitulaient « TAM », « SAM », « SOM » (relecture du 29/10/2026).
    """
    libelle = libelle_affiche(libelle)
    tete = re.split(r"[,(—–:;]", libelle, maxsplit=1)[0].strip()
    return tete or libelle.strip()


def replier(texte: str, largeur: int = ETIQUETTE_MAX) -> str:
    """Le texte sur autant de lignes qu'il en faut — JAMAIS coupé, jamais « … ».

    `break_long_words` et `break_on_hyphens` sont coupés : `textwrap` tranche
    sinon un mot plus long que la ligne, ou « Île-de-France » à son trait
    d'union — un mot amputé se lit comme une faute de frappe (29/09/2026,
    `texte.couper_au_mot`, même règle pour les tableaux).
    """
    texte = " ".join(str(texte).split())
    if len(texte) <= largeur:
        return texte
    return "\n".join(textwrap.wrap(
        texte, largeur, break_long_words=False, break_on_hyphens=False,
    ))


def _en_double(textes: Sequence[str]) -> set[str]:
    return {texte for texte, nombre in Counter(textes).items() if nombre > 1}


def etiquettes_de(donnees: Sequence[DonneeSocle]) -> list[str]:
    """Les étiquettes d'UNE figure : courtes, et toutes DISTINCTES.

    `etiquette_de` garde la tête du libellé, ce qui précède le premier tiret.
    Seule, cette tête peut effacer ce qui distingue deux barres : « Chiffre
    d'affaires prévisionnel — exercice 1 » et « — exercice 3 » donnaient deux
    barres nommées « Chiffre d'affaires prévisionnel ». C'est la forme exacte
    de la conversion relevée sur le business plan ÉCLORE `28a257bf`
    (30/09/2026) : « barres_empilees → barres (une seule dimension) », dont les
    deux barres, repliées sur la tête, portaient le même nom.

    Quand deux têtes se confondent, ces données-là reprennent leur libellé
    ENTIER — replié, jamais coupé. Si deux libellés entiers sont identiques,
    l'année les départage. Les autres gardent leur tête courte.
    """
    tetes = [etiquette_de(donnee) for donnee in donnees]
    confondues = _en_double(tetes)
    etiquettes = [
        replier(libelle_affiche(donnee.libelle)) if tete in confondues else tete
        for donnee, tete in zip(donnees, tetes, strict=True)
    ]
    confondues = _en_double(etiquettes)
    return [
        replier(f"{libelle_affiche(donnee.libelle)} ({donnee.annee})") if etiquette in confondues
        else etiquette
        for donnee, etiquette in zip(donnees, etiquettes, strict=True)
    ]


def _famille(donnee: DonneeSocle) -> FamilleUnite | None:
    """Famille d'unité, déduite de l'unité portée par la donnée.

    Déduite de l'unité et non lue au référentiel : le référentiel s'indexe par
    type de livrable, information que le socle chargé depuis la base ne porte
    plus. L'unité, elle, est toujours là.
    """
    return famille_de_l_unite(donnee.unite)


# ── Règles du client sur la spécification d'une figure (30/09/2026) ──────────
#
# « Toutes les séries d'un graphique ont la même unité et le même ordre de
# grandeur », « pas d'aires empilées ni d'anneaux qui additionnent des
# grandeurs non additives », « pas de graphique à 2 barres égales ». Ce sont
# des règles sur les DONNÉES d'une forme : elles vivent ici, dans les
# résolveurs, pour que tout ce qui passe par `resoudre` les applique — le
# rendu, le jugement du chapitre (`runner._motifs_de_figure`), la réparation,
# la complétion et le catalogue des figures proposées au modèle. Une seconde
# description de ces règles ailleurs divergerait (règle 5). Les règles qui
# lisent le TITRE vivent dans `specification_figures`.

#: Au-delà de ce rapport entre la plus grande et la plus petite valeur, une
#: figure à axe commun n'en montre qu'une : l'autre est un trait. Borne du
#: client, 30/09/2026 : « rapport max/min inférieur à 1 000. Jamais un marché
#: en milliards à côté d'un panier en euros. »
RAPPORT_D_ECHELLE_MAX = 1_000.0


def ecart_d_echelle(valeurs: Sequence[float], unite: str) -> str:
    """Pourquoi ces valeurs ne partagent pas un axe, ou « » si elles le peuvent.

    Les zéros ne comptent pas : un résultat nul se lit « 0 », il ne rend
    aucune autre barre invisible. Le signe non plus : une perte de 20 000 €
    à côté d'un chiffre d'affaires de 300 000 € se lit très bien.
    """
    non_nulles = [abs(valeur) for valeur in valeurs if valeur]
    if len(non_nulles) < 2:
        return ""
    petite, grande = min(non_nulles), max(non_nulles)
    rapport = grande / petite
    if rapport < RAPPORT_D_ECHELLE_MAX:
        return ""
    return (
        "ordres de grandeur trop éloignés pour un même axe : de "
        f"{_valeur_lisible(petite, unite)} à {_valeur_lisible(grande, unite)}, "
        f"un rapport de 1 à {nombre_francais(round(rapport))} (plafond : 1 000) — "
        "la plus petite valeur n'y serait qu'un trait"
    )


#: Des BARRES côte à côte se lisent par leur longueur : au-delà de ce rapport,
#: la petite n'est plus qu'un trait au pied de l'axe et la grande remplit le
#: cadre — « des gros pavés noirs », dit Evangéline (étude `a6947890`,
#: 01/11/2026 : 3,5 Md€ face à 176 Md€). Plus stricte que la borne des axes
#: communs, parce qu'une courbe ou des séries groupées gardent une lecture là
#: où deux barres n'en ont plus.
RAPPORT_DES_BARRES_MAX = 20.0

#: Les formes jugées : des barres côte à côte, une valeur par barre.
#: L'entonnoir n'en est pas — il montre précisément des étages d'ordres de
#: grandeur différents (marché total, accessible, visé).
FORMES_EN_BARRES = frozenset({"barres", "barres_horizontales"})


def ecart_des_barres(type_graphique: str, donnees: dict[str, Any] | None) -> str:
    """Pourquoi ces barres ne se comparent pas à l'œil, ou « » si elles le peuvent.

    ## Pourquoi cette règle vit ICI (14/12/2026)

    Elle a d'abord été écrite dans `specification_figures`, APRÈS la
    résolution. `resoudre` acceptait donc des barres jusqu'à mille fois l'une
    de l'autre, et tout ce qui s'appuie sur lui avec : le catalogue proposait
    au rédacteur — « une figure prise ici SERA dessinée » — des figures que la
    spécification refusait ensuite, et la réparation n'était jamais tentée
    puisque la figure « se dessinait ». Étude `f104f4d0` : 12 figures
    demandées, 8 perdues, toutes les huit sur ce seul motif ; 35 abandons sur
    une soixantaine dans les six dernières études mesurées. Deux seuils pour
    une même question (règle 5).
    """
    if type_graphique not in FORMES_EN_BARRES:
        return ""
    valeurs = [
        abs(float(v)) for v in (donnees or {}).get("valeurs") or []
        if isinstance(v, (int, float)) and v
    ]
    if len(valeurs) < 2:
        return ""
    rapport = max(valeurs) / min(valeurs)
    if rapport <= RAPPORT_DES_BARRES_MAX:
        return ""
    return (
        f"la plus grande barre vaut {rapport:.0f} fois la plus petite : sur un "
        "même axe, la petite disparaît et la grande remplit le cadre"
    )


def ecart_d_echelle_des_series(
    series: Sequence[tuple[str, Sequence[float]]], unite: str,
) -> str:
    """La même règle, SÉRIE contre série : chacune pèse sa plus grande valeur.

    « Toutes les SÉRIES d'un graphique ont le même ordre de grandeur » : ce
    sont les séries qui se comparent, pas leurs points. Un résultat qui passe
    de −100 € à +46 000 € traverse zéro, et son premier point est petit par
    construction ; le comparer point à point au chiffre d'affaires refuserait
    la figure « CA et résultat sur trois exercices », la plus attendue d'un
    prévisionnel. Un marché en milliards et un chiffre d'affaires en milliers,
    eux, restent refusés : leurs séries sont à mille fois l'une de l'autre.
    """
    return ecart_d_echelle(
        [max((abs(v) for v in points), default=0.0) for _, points in series], unite,
    )


def deux_valeurs_egales(
    etiquettes: Sequence[str], valeurs: Sequence[float], unite: str,
) -> str:
    """« Budget 5 000 € contre apport 5 000 € » : une figure qui n'apprend rien.

    Règle du client du 30/09/2026 : « pas de graphique à 2 barres égales qui
    n'apporte rien ». Deux valeurs égales se disent en une phrase ; dessinées,
    elles ne montrent qu'elles-mêmes. Au-delà de deux valeurs, une égalité
    reste une information parmi d'autres.
    """
    if len(valeurs) != 2 or not math.isclose(valeurs[0], valeurs[1], rel_tol=1e-9):
        return ""
    noms = " et ".join(f"« {' '.join(etiquette.split())} »" for etiquette in etiquettes)
    return (
        f"deux valeurs égales : {noms} valent chacun {_valeur_lisible(valeurs[0], unite)} "
        "— une figure à deux barres égales n'apprend rien que la phrase ne dise"
    )


#: La NATURE d'une grandeur, au sens de ce qu'on a le droit d'ADDITIONNER.
#:
#: Règle du client, 30/09/2026 : « pas d'aires empilées ni d'anneaux qui
#: additionnent des grandeurs non additives (résultat + trésorerie, revenu
#: mensuel + trésorerie cumulée, marché + apport) ». Un anneau, un camembert,
#: des barres empilées et des aires empilées affichent une SOMME — l'anneau
#: l'écrit même en son centre. Mêler un flux de l'exercice (un résultat) et un
#: stock à une date (une trésorerie), c'est afficher un total qui n'existe pas.
#:
#: La nature se lit sur l'IDENTIFIANT, qui vient du référentiel fermé
#: (`socle/referentiel.py`) : c'est le vocabulaire le plus stable du système.
#: `test_une_figure_dit_ce_que_ses_donnees_disent` vérifie que CHAQUE
#: identifiant des quatre référentiels reçoit une nature : un identifiant
#: ajouté sans nature fait échouer ce test, il ne passe pas en silence.
#: L'ordre compte — « cout_acquisition_client » est un coût UNITAIRE avant
#: d'être une charge.
_NATURES_MONETAIRES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("unitaire", re.compile(r"panier|prix|tarif|cout_acquisition|valeur_vie|moyen|median|seuil")),
    ("marche", re.compile(r"^(?:marche|segment|production)_|^(?:tam|sam|som)$")),
    ("solde", re.compile(r"resultat|^(?:ebe|caf)(?:_|$)|excedent|marge")),
    ("position", re.compile(r"tresorerie|dette")),
    ("ressource", re.compile(r"apport|emprunt|ressource|capital|subvention")),
    ("emploi", re.compile(r"investissement|^bfr$|besoin")),
    ("charge", re.compile(r"charge|masse_salariale|remuneration|cout|depense|loyer|salaire")),
    ("produit", re.compile(r"^ca_|chiffre_affaires|vente|recette|revenu")),
)

#: Un flux compté AU MOIS ne s'additionne pas à un flux de l'exercice : « revenu
#: mensuel + trésorerie cumulée » est le deuxième exemple du client.
_AU_MOIS = re.compile(r"mensuel|par[_\s]+mois|/\s*mois", re.IGNORECASE)
_FLUX_MONETAIRES = frozenset({"produit", "charge", "solde"})

#: Ce qui s'additionne en un total, et ce qui ne s'additionne jamais :
#:
#: - des tailles de marché s'EMBOÎTENT (monde ⊃ national ⊃ zone, TAM ⊃ SAM ⊃
#:   SOM) : leur somme compte plusieurs fois le même marché ;
#: - un solde (résultat, EBE, CAF) est une DIFFÉRENCE, jamais une part ;
#: - une position de fin d'exercice (trésorerie, dette) est un STOCK à une
#:   date : ni une part d'un flux, ni une part d'une autre position ;
#: - un prix, un panier, une moyenne, une note ou une durée se comparent, ils
#:   ne se somment pas.
#:
#: Les pourcentages suivent leur propre règle, déjà en place : ils sont des
#: parts s'ils font 100 % (voir `_scalaires`).
_ADDITIVE: dict[str, bool] = {
    "produit": True, "charge": True, "ressource": True, "emploi": True,
    "effectif": True, "flux_d_unites": True, "taux": True,
    "marche": False, "solde": False, "position": False, "unitaire": False,
    "note": False, "duree": False,
}

#: Les natures dont les valeurs peuvent être des ÉTAGES l'une de l'autre — ce
#: que dessine un entonnoir : un marché dans un marché, des visiteurs devenus
#: clients. Un taux, une charge, un prix ne contiennent pas le suivant.
NATURES_QUI_S_EMBOITENT = frozenset({"marche", "effectif", "flux_d_unites"})

_NOMS_DE_NATURE: dict[str, str] = {
    "marche": "tailles de marché, qui s'emboîtent",
    "produit": "chiffres d'affaires",
    "charge": "charges",
    "solde": "soldes (résultat, EBE, CAF), qui sont des différences",
    "ressource": "ressources de financement",
    "emploi": "besoins de financement",
    "position": "positions de fin d'exercice (trésorerie, dette), qui sont des stocks",
    "unitaire": "valeurs unitaires (prix, panier, moyennes)",
    "effectif": "effectifs",
    "flux_d_unites": "flux annuels d'unités (fréquentation, transactions)",
    "taux": "pourcentages",
    "note": "notes",
    "duree": "durées",
}


def nature_de(donnee: DonneeSocle) -> str | None:
    """La nature additive d'une donnée, ou `None` si rien ne permet de la dire.

    `None` n'arrive pas en production : le socle n'admet que les identifiants
    du référentiel, et chacun y reçoit une nature (vérifié par test).
    """
    famille = _famille(donnee)
    identifiant = donnee.id.casefold()
    if famille is FamilleUnite.POURCENTAGE:
        return "taux"
    if famille is FamilleUnite.RATIO:
        return "note"
    if famille is FamilleUnite.DUREE:
        return "duree"
    if famille is FamilleUnite.EFFECTIF:
        if re.search(r"moyen|median", identifiant):
            return "unitaire"
        if re.search(r"frequentation|transaction|annuel", identifiant):
            return "flux_d_unites"
        return "effectif"
    if famille is not FamilleUnite.MONETAIRE:
        return None
    nature = next(
        (nom for nom, motif in _NATURES_MONETAIRES if motif.search(identifiant)), None,
    )
    if nature in _FLUX_MONETAIRES and (
        _AU_MOIS.search(identifiant) or _AU_MOIS.search(donnee.libelle)
    ):
        return f"{nature}_mensuel"
    return nature


def _nom_de_nature(nature: str | None) -> str:
    if nature is None:
        return "grandeurs de nature inconnue"
    base = nature.partition("_mensuel")[0]
    nom = _NOMS_DE_NATURE.get(base, base)
    return f"{nom}, comptés au mois" if nature.endswith("_mensuel") else nom


def pourquoi_non_additif(
    membres: Sequence[Sequence[DonneeSocle]], *, meme_date: bool,
) -> str:
    """Pourquoi ces membres ne s'additionnent pas en un total, ou « ».

    Un MEMBRE est ce que la figure additionne : une donnée pour un anneau, une
    série entière pour des aires ou des barres empilées. `meme_date` : les
    parts d'un tout sont simultanées — trois exercices d'un même chiffre
    d'affaires font une trajectoire, pas une répartition (la même confusion
    que la rotation des formes du catalogue, 14/09/2026).
    """
    donnees = [donnee for membre in membres for donnee in membre]
    natures = {nature_de(donnee) for donnee in donnees}
    if len(natures) > 1:
        noms = sorted(_nom_de_nature(nature) for nature in natures)
        return (
            "on n'additionne pas des grandeurs de natures différentes — "
            + " ; ".join(noms) + " — : leur somme ne veut rien dire"
        )
    nature = next(iter(natures), None)
    if nature is None or nature == "taux":
        # Inconnue : rien ne permet de juger (n'arrive pas en production).
        # Pourcentages : la règle des 100 % de `_scalaires` en décide.
        return ""
    if not _ADDITIVE.get(nature.partition("_mensuel")[0], False):
        return f"on n'additionne pas des {_nom_de_nature(nature)}"
    perimetres = sorted({str(donnee.perimetre) for donnee in donnees})
    if len(perimetres) > 1:
        return (
            f"des périmètres différents ({', '.join(perimetres)}) ne forment pas "
            "un même tout"
        )
    annees = sorted({donnee.annee for donnee in donnees})
    if meme_date and len(annees) > 1:
        return (
            f"des valeurs de {', '.join(str(a) for a in annees)} ne sont pas les "
            "parts d'un même tout : c'est une trajectoire"
        )
    for rang, membre in enumerate(membres):
        autres = {
            donnee.id: donnee
            for place, voisin in enumerate(membres) if place != rang
            for donnee in voisin
        }
        for donnee in membre:
            contenues = [autres[i] for i in donnee.derivee_de if i in autres]
            if contenues:
                return (
                    f"« {_tete(donnee.libelle)} » est calculé à partir de « "
                    f"{_tete(contenues[0].libelle)} » : l'un contient l'autre, "
                    "les additionner le compterait deux fois"
                )
    return ""


def _resoudre_ids(
    socle: Socle, identifiants: Sequence[str]
) -> tuple[list[DonneeSocle], str]:
    """Les données du socle correspondant aux identifiants, ou un motif d'échec."""
    trouvees, manquantes = [], []
    for identifiant in identifiants:
        donnee = socle.donnee(identifiant)
        if donnee is None:
            manquantes.append(identifiant)
        else:
            trouvees.append(donnee)
    if manquantes:
        return [], (
            "identifiants absents du socle : " + ", ".join(sorted(manquantes))
        )
    return trouvees, ""


#: Écart toléré entre la somme des parts d'un camembert et 100 %.
#:
#: Un document arrondit ses pourcentages : trois parts écrites 33 % font 99.
#: Deux points suffisent à absorber l'arrondi, et laissent très loin le cas
#: réel qui a motivé ce contrôle — 45 % et 65 %, soit 110.
_TOLERANCE_PARTS_POURCENT = 2.0

#: Magnitudes d'affichage, de la plus grande à la plus petite. Le préfixe se
#: recolle à la devise (`Md` + `EUR`), comme `socle.schema.unites_monetaires`
#: les fabrique : la correspondance magnitude → facteur n'est pas redéclarée
#: ici (règle 5).
_MAGNITUDES_AFFICHAGE: tuple[tuple[str, float], ...] = (
    ("Md", 1e9), ("M", 1e6), ("k", 1e3), ("", 1.0),
)


def _harmoniser(
    donnees: Sequence[DonneeSocle],
) -> tuple[list[float], str] | None:
    """Valeurs comparables sur un même axe, et l'unité qui les porte.

    ## Ce que refusait la version d'avant, et qu'elle n'aurait pas dû

    Elle comparait les unités comme des CHAÎNES : `{"EUR", "MEUR", "MdEUR"}`
    faisait trois unités, donc « unités hétérogènes », donc figure abandonnée.
    Ce ne sont pas trois unités — c'est une monnaie à trois échelles.

    Mesuré sur la génération réelle `18ce3fca` du 05/08/2026, grâce à l'incident
    qui conserve désormais les motifs d'abandon : **12 figures sur 14 écartées,
    dont 11 pour « unités hétérogènes »**, et six d'entre elles listaient
    `EUR, MEUR, MdEUR` ou `MEUR, MdEUR`. Autrement dit, le moteur refusait de
    dessiner l'entonnoir TAM / SAM / SOM — la figure la plus attendue d'une
    étude de marché — parce qu'il ne savait pas que mille millions font un
    milliard.

    La conversion existait pourtant, complète, dans `socle.schema` :
    `valeur_en_unites_de_base` décompose `MdEUR` en magnitude et devise depuis
    le lot 1. Ce module ne l'appelait pas. C'est le défaut de la règle 8 —
    « intégré, testé… jamais exécuté » — sur une fonction et non sur un service.

    ## Ce qui reste refusé, et doit l'être

    Deux DEVISES différentes : sans taux de change, `MdEUR` et `MdUSD` sur un
    même axe produisent une figure fausse dont chaque chiffre est juste. Et un
    taux à côté d'un montant (`%` et `MdEUR`) : ce sont deux natures de
    grandeur, pas deux échelles.

    ## Quelle échelle afficher

    Celle qui place le PLUS GRAND montant entre 1 et 1 000. C'est la borne qui
    garantit qu'aucun nombre ne devient illisible.

    Deux règles ont été essayées avant, et chacune a échoué à l'usage :

    - l'échelle du plus grand montant, prise au sens « ≥ facteur » : un TAM à
      1,2 Md€ s'affichait « 1,2 » et le SOM « 0,0018 ». Deux valeurs sur trois
      sous l'unité ;
    - celle qui laisse le plus de valeurs au-dessus de l'unité : mesurée le
      05/08/2026 sur le livrable réel, elle a choisi le millier d'euros pour un
      entonnoir mondial, et la première marche est sortie en **`3.2e+11 kEUR`**.
      Optimiser la lisibilité des petites valeurs au prix d'une notation
      scientifique sur les grandes, c'est déplacer le défaut, pas le corriger.

    Un entonnoir dont la dernière marche est un millionième de la première
    reste écrasé — c'est la donnée qui le veut, pas le rendu. Mais aucun de ses
    chiffres n'est illisible, et c'est ce qu'on peut garantir.
    """
    unites = {donnee.unite for donnee in donnees}
    if len(unites) == 1:
        return [donnee.valeur for donnee in donnees], unites.pop()

    bases: list[float] = []
    devises: set[str] = set()
    for donnee in donnees:
        converti = valeur_en_unites_de_base(donnee.valeur, donnee.unite)
        if converti is None:
            return None  # au moins une grandeur non monétaire : natures mêlées
        valeur, devise = converti
        bases.append(valeur)
        devises.add(devise)
    if len(devises) != 1:
        return None

    devise = devises.pop()
    sommet = max(abs(valeur) for valeur in bases) or 1.0
    # La plus grande magnitude qui laisse le sommet au-dessus de 1 : il tombe
    # donc dans [1, 1000[ et ne part jamais en notation scientifique.
    prefixe, facteur = next(
        (
            (nom, valeur) for nom, valeur in _MAGNITUDES_AFFICHAGE
            if sommet >= valeur
        ),
        _MAGNITUDES_AFFICHAGE[-1],
    )
    return [valeur / facteur for valeur in bases], f"{prefixe}{devise}"


def _suffixe(unite: str) -> str:
    """Unité accolée à une valeur, écrite POUR LE LECTEUR.

    `unite_lisible` est la source unique : `MdEUR` devient `Md€` ici comme dans
    la ligne du socle injectée au prompt. Deux traductions de la même notation
    auraient fini par diverger, et le document aurait porté les deux (règle 5).
    """
    if unite == "%":
        # « 45 % » et non « 45 » : le suffixe vide faisait perdre le signe sur
        # les barres de pourcentages, contrairement à la promesse du repli
        # (relecture du 26/09/2026).
        return " %"
    lisible = unite_lisible(unite)
    return f" {lisible}" if lisible else ""


def _valeur_lisible(valeur: float, unite: str) -> str:
    """Un montant écrit à SON échelle, comme un analyste l'écrirait.

    « 600 k€ », pas « 0,0006 Md€ ». Réservé aux figures sans axe commun —
    l'entonnoir — où rien n'oblige deux marches à partager une unité.

    Une grandeur non monétaire traverse inchangée : un pourcentage n'a pas de
    magnitude, et lui en chercher une produirait des « 0,055 k% ».
    """
    decompose = _decomposer(unite)
    if decompose is None:
        return f"{nombre_francais(valeur)}{_suffixe(unite)}"

    magnitude_source, devise = decompose
    base = valeur * dict(_MAGNITUDES_AFFICHAGE)[magnitude_source]
    for prefixe, facteur in _MAGNITUDES_AFFICHAGE:
        if abs(base) >= facteur:
            return f"{nombre_francais(base / facteur)} {unite_lisible(f'{prefixe}{devise}')}"
    return f"{nombre_francais(base)} {unite_lisible(devise)}"


def _decomposer(unite: str) -> tuple[str, str] | None:
    """`MdEUR` -> (`Md`, `EUR`), en s'appuyant sur le socle et pas sur une copie."""
    from ..socle.schema import valeur_en_unites_de_base  # noqa: PLC0415

    converti = valeur_en_unites_de_base(1.0, unite)
    if converti is None:
        return None
    facteur, devise = converti
    for prefixe, valeur in _MAGNITUDES_AFFICHAGE:
        if abs(facteur - valeur) < 1e-9:
            return prefixe, devise
    return "", devise


# ── Résolveurs par forme de données ──────────────────────────────────────────


#: Les formes à barres qui savent comparer des acteurs sur la grille de notes.
_BARRES_DE_NOTES = frozenset({"barres", "barres_horizontales"})

#: Les formes scalaires qui ne posent pas leurs valeurs sur une règle commune.
_SANS_AXE_COMMUN = frozenset({"entonnoir", "jauges"})


def _en_barres(socle: Socle, identifiants: Sequence[str], motif: str) -> Resolution:
    """Les mêmes données en barres : la forme ment, pas les chiffres.

    Les barres sont RÉSOLUES à leur tour, et jugées comme telles — même ordre
    de grandeur, pas deux valeurs égales. Une conversion qui échapperait aux
    règles de sa forme d'arrivée referait le document après le contrôle
    (règle 3).
    """
    repli = _scalaires(socle, "barres", identifiants)
    if repli.retenu:
        # La forme d'ARRIVÉE, pas « barres » en dur : des marchés à plus de
        # mille fois l'un de l'autre reviennent d'ici en étages (`_en_etages`).
        return Resolution(
            repli.type_graphique,
            repli.donnees,
            motif=f"{motif} ; {repli.motif}" if repli.motif else motif,
            converti=True,
        )
    return Resolution(motif=f"{motif} ; en barres non plus : {repli.motif}")


def _notes_en_barres(
    socle: Socle, type_demande: str, criteres: Sequence[Any], acteurs: Sequence[str] | None,
) -> Resolution:
    """Les acteurs notés, en barres : un groupe par critère, ou un classement.

    Corpus du 14/09/2026 : quatre études concurrentielles perdaient leurs
    barres sur « identifiants absents du socle : prix, offre, directs » — les
    codes de la GRILLE et le sélecteur d'acteurs, que le radar et la carte de
    positionnement savaient déjà lire. La figure passait en tableau.

    Un critère : une barre par acteur, son classement sur ce critère. Plusieurs :
    un groupe par critère, une série par acteur noté sur TOUS.
    """
    codes = [critere.code for critere in criteres]
    notes = socle.notes_sur(codes, acteurs=acteurs)
    if len(notes) < 2:
        intitules = ", ".join(f"« {c.intitule} »" for c in criteres)
        return Resolution(
            motif=f"moins de deux acteurs notés sur {intitules} : rien à comparer"
        )
    retenus, ecartes = _retenir_avec_le_projet(socle, notes)
    motif = ""
    if ecartes:
        motif = f"{len(notes)} acteurs notés, {_SERIES_RADAR_MAX} tracés."
    if len(criteres) == 1 and type_demande in _BARRES_DE_NOTES:
        etiquettes = [nom for nom, _ in retenus]
        valeurs_tracees = [valeurs[0] for _, valeurs in retenus]
        egales = deux_valeurs_egales(etiquettes, valeurs_tracees, "note_sur_5")
        if egales:
            return Resolution(motif=egales)
        return Resolution(
            type_demande,
            {"etiquettes": etiquettes, "valeurs": valeurs_tracees, "unite": "/5"},
            motif=motif,
        )
    return Resolution(
        "barres_groupees",
        {"etiquettes": [critere.intitule for critere in criteres],
         "series": [(nom, valeurs) for nom, valeurs in retenus],
         "unite": "note sur 5"},
        motif=motif,
        converti=type_demande != "barres_groupees",
    )


def _scalaires(
    socle: Socle, type_demande: str, identifiants: Sequence[str]
) -> Resolution:
    criteres = _criteres_cites(socle, identifiants)
    if criteres and type_demande in _BARRES_DE_NOTES:
        return _notes_en_barres(
            socle, type_demande, criteres, _acteurs_cites(socle, identifiants)
        )
    donnees, motif = _resoudre_ids(socle, identifiants)
    if motif:
        return Resolution(motif=motif)
    if len(donnees) < 2:
        return Resolution(
            motif="un seul chiffre : un graphique à une barre n'apprend rien"
        )

    harmonise = _harmoniser(donnees)
    if harmonise is None:
        return Resolution(
            motif="unités hétérogènes : "
            + ", ".join(sorted({d.unite for d in donnees}))
        )
    valeurs, unite = harmonise

    etiquettes = etiquettes_de(donnees)
    familles = {_famille(donnee) for donnee in donnees}

    # Un même ordre de grandeur sur un même axe (règle du client du 30/09/2026).
    # L'entonnoir n'a pas d'axe commun — chaque marche porte sa propre échelle,
    # et un TAM / SOM enjambe six ordres de grandeur par nature (livrable
    # `4b827759`) —, les jauges se lisent chacune sur son barème : ni l'un ni
    # les autres ne mettent deux valeurs côte à côte sur une même règle.
    if type_demande not in _SANS_AXE_COMMUN:
        ecart = ecart_d_echelle(valeurs, unite)
        if ecart:
            # Même question que la règle des barres dans `resoudre`, posée plus
            # tôt parce que le rapport passe mille : un marché total et un
            # marché visé sont à 4 600 fois l'un de l'autre.
            etages = (
                _en_etages(socle, identifiants, ecart)
                if type_demande in FORMES_EN_BARRES else None
            )
            return etages or Resolution(motif=ecart)
    if type_demande != "jauges":
        # Une jauge se lit contre son maximum, pas contre sa voisine : deux
        # notes égales y disent encore « 4 sur 5 ».
        egales = deux_valeurs_egales(etiquettes, valeurs, unite)
        if egales:
            return Resolution(motif=egales)

    if type_demande in FORMES_DE_PARTS:
        if any(valeur < 0 for valeur in valeurs):
            return Resolution(
                motif="valeur négative : une part d'un tout ne peut pas être négative"
            )
        # ── Des pourcentages qui ne font pas 100 % ne sont PAS des parts ─────
        #
        # Stratégie `f8a29b66`, page 59, relevée par la cliente le 18/08/2026 :
        # le camembert réunit un taux d'activation (45 %) et une part de chiffre
        # d'affaires récurrent (65 %). Deux indicateurs sans rapport, dont la
        # somme fait 110.
        #
        # `matplotlib.pie` NORMALISE : son `autopct` calcule chaque part sur la
        # somme des valeurs. Le lecteur voit donc 41 % et 59 %, deux chiffres
        # qui n'existent nulle part dans le dossier. Sa lecture technique était
        # juste au premier coup : « 45 / (45 + 65) ≈ 41 % ».
        #
        # C'est la pire forme d'erreur : la figure est TOUJOURS cohérente en
        # apparence, quelles que soient les données. Rien ne dépasse, rien ne
        # manque, et le total fait 100 par construction. Le contrôle ne pouvait
        # donc pas venir du dessin — il vient d'ici, avant lui.
        #
        # Le contrôle ne porte QUE sur les pourcentages : des montants n'ont pas
        # à sommer à quoi que ce soit, leur tout EST leur somme. Un écart de
        # deux points est admis — un document arrondit ses parts.
        somme = sum(valeurs)
        if (
            familles == {FamilleUnite.POURCENTAGE}
            and abs(somme - 100.0) > _TOLERANCE_PARTS_POURCENT
        ):
            # Reconversion honnête plutôt qu'abandon : les chiffres sont bons,
            # c'est la FORME qui ment. Deux indicateurs sans rapport font des
            # barres parfaitement lisibles — et la cliente y lira 45 % et 65 %,
            # les valeurs de son dossier, au lieu de 41 % et 59 %.
            return _en_barres(
                socle, identifiants,
                f"ces {len(valeurs)} pourcentages font {nombre_francais(somme)} % et non "
                "100 % : ce ne sont pas les parts d'un même tout — rendu en "
                "barres, qui les montre à leur vraie valeur",
            )
        # Des parts d'un tout s'ADDITIONNENT : l'anneau écrit leur somme en son
        # centre. Un résultat et une trésorerie, un marché et un apport n'ont
        # pas de somme (règle du client du 30/09/2026). Même reconversion que
        # les pourcentages : les chiffres sont bons, la forme ment.
        non_additif = pourquoi_non_additif([[donnee] for donnee in donnees], meme_date=True)
        if non_additif:
            return _en_barres(
                socle, identifiants,
                f"{non_additif} — rendu en barres, qui les montrent sans les additionner",
            )
        contenu: dict[str, Any] = {"etiquettes": etiquettes, "valeurs": valeurs}
        if type_demande == "anneau":
            contenu["centre"] = f"{nombre_francais(sum(valeurs))}{_suffixe(unite)}"
        return Resolution(type_demande, contenu)

    if type_demande == "entonnoir":
        # Un entonnoir resserre UNE grandeur, étape après étape : le marché
        # total vers le marché atteignable, des visiteurs vers des clients. Un
        # marché puis un panier n'en sont pas deux marches — la figure
        # inventerait un emboîtement (« jamais un marché en milliards à côté
        # d'un panier en euros », 30/09/2026).
        natures = {nature_de(donnee) for donnee in donnees}
        if len(natures) > 1:
            return _en_barres(
                socle, identifiants,
                "un entonnoir resserre une seule grandeur, et celles-ci sont de "
                "natures différentes ("
                + " ; ".join(sorted(_nom_de_nature(n) for n in natures))
                + ") — rendu en barres",
            )
        # Une seule nature ne suffit pas : il faut qu'elle S'EMBOÎTE. Trois
        # taux (rétention 80 %, marge 65 %, conversion 2 %) ou trois charges
        # triés du plus grand au plus petit dessinent un resserrement qui
        # n'existe pas — aucun n'est une partie du précédent.
        if not natures <= NATURES_QUI_S_EMBOITENT:
            return _en_barres(
                socle, identifiants,
                "un entonnoir montre des étages emboîtés, et des "
                + " ; ".join(sorted(_nom_de_nature(n) for n in natures))
                + " ne sont pas des parties les uns des autres — rendu en barres",
            )
        # L'entonnoir se lit du plus large au plus étroit ; on trie plutôt que
        # d'exiger du modèle qu'il déclare ses identifiants dans le bon ordre.
        paires = sorted(zip(etiquettes, valeurs, strict=True), key=lambda p: -p[1])
        # **Chaque marche porte SA propre échelle.** Un entonnoir n'a pas d'axe
        # commun : rien n'oblige ses cinq marches à partager une unité, et
        # beaucoup les sépare. Mesuré sur le livrable `4b827759` : du marché
        # mondial au marché atteignable, six ordres de grandeur — la dernière
        # marche s'affichait « 0.0006 MdEUR » là où un analyste écrit « 600 k€ ».
        affichees = [
            _valeur_lisible(valeur, unite) for _nom, valeur in paires
        ]
        return Resolution(
            type_demande,
            {"etapes": paires, "unite": _suffixe(unite),
             "valeurs_affichees": affichees},
        )

    if type_demande == "jauges":
        if familles != {FamilleUnite.RATIO}:
            return Resolution(
                motif="les jauges exigent des notes ; ces données ne sont pas "
                "des ratios notés"
            )
        maximum = 10.0 if unite == "note_sur_10" else 5.0
        return Resolution(
            type_demande,
            {"notes": list(zip(etiquettes, valeurs, strict=True)), "maximum": maximum},
        )

    return Resolution(
        type_demande,
        {"etiquettes": etiquettes, "valeurs": valeurs, "unite": _suffixe(unite)},
    )


def series_par_perimetre(
    donnees: Sequence[DonneeSocle], valeurs: Sequence[float], annees: Sequence[int]
) -> list[tuple[str, list[float]]]:
    """Regroupe les points en séries : une série par périmètre géographique.

    ## Pourquoi pas par libellé, comme avant

    Le socle interdit les doublons — « un identifiant, une seule valeur » — et
    chaque donnée porte UNE année. Une courbe « marché mondial 2026 → 2035 » se
    déclare donc forcément avec DEUX identifiants distincts :
    `marche_mondial_taille` et `marche_mondial_projection`. Deux identifiants,
    donc deux libellés, donc — avec un regroupement par libellé — deux séries
    d'un seul point chacune. Aucune ne couvrait toutes les années, toutes
    étaient écartées, et la figure mourait sur « aucune série complète ».

    Autrement dit : **courbes, aires, barres groupées et barres empilées —
    quatre formes sur quinze, et les plus attendues d'une étude de marché —
    étaient structurellement infaisables.** Mesuré le 05/08/2026 en dessinant
    le catalogue hors ligne, sur un socle réaliste et sans un appel au modèle.

    Cela corrobore les abandons du livrable réel `18ce3fca`, qui portaient tous
    sur des trajectoires : « Marché mondial : évolution 2025 et projection
    2035 », « Trajectoires comparées 2025-2035 ». Le modèle demandait bien la
    bonne figure ; c'est le résolveur qui ne savait pas la construire.

    ## Le périmètre, et pas une table de correspondance

    `Perimetre` est déjà porté par chaque donnée du socle et vient du
    référentiel : la taille du marché mondial et sa projection le partagent, par
    construction. Écrire ici une table « ces identifiants vont ensemble »
    divergerait au premier identifiant ajouté (règle 5).

    Une série trouée reste écartée : une valeur manquante ne s'interpole pas,
    sous peine de faire mentir la pente.

    ## Le radical d'identifiant passe AVANT le périmètre

    Le périmètre suffisait tant que les seules trajectoires étaient
    géographiques : mondial, national — un périmètre, une série. Le
    prévisionnel d'un business plan casse cette hypothèse : `ca_previsionnel`,
    `resultat_net` et `tresorerie_fin` partagent TOUS le périmètre ENTREPRISE.
    Groupés par périmètre, leurs points s'écrasent mutuellement
    (`groupes[cle][annee] = valeur` — même clé, même année) : une figure
    « CA vs résultat sur trois exercices » rendait UNE série aux valeurs
    mélangées, sans qu'aucune erreur ne le dise.

    D'où la convention `<serie>_anN` du référentiel : une donnée qui la porte
    est groupée par son RADICAL (`ca_previsionnel_an2` → `ca_previsionnel`),
    les autres retombent sur le périmètre. Les deux mondes coexistent dans une
    même figure — « marché national vs CA du projet » groupe l'un par
    périmètre, l'autre par radical.
    """
    groupes: dict[str, dict[int, float]] = {}
    premieres: dict[str, DonneeSocle] = {}
    for donnee, valeur in zip(donnees, valeurs, strict=True):
        cle = cle_de_serie(donnee)
        groupes.setdefault(cle, {})[donnee.annee] = valeur
        premieres.setdefault(cle, donnee)

    completes = [cle for cle, points in groupes.items() if len(points) == len(annees)]
    # Le nom de la série vient de sa première donnée — délesté de sa PÉRIODE
    # (« — exercice N », « 2024 », « en 2024 ») : la série couvre plusieurs
    # années, sa légende ne doit pas en désigner une seule. Seul « exercice N »
    # était retiré ; « Taille du marché national 2024 » légendait une courbe
    # 2024-2030 (règle du client du 30/09/2026 : « les légendes indiquent la
    # bonne période »).
    noms = {
        cle: replier(_legende_de_serie(_tete(premieres[cle].libelle))) for cle in completes
    }
    # Deux séries au même nom ne se distinguent plus dans la légende : elles
    # reprennent leur libellé entier, comme les étiquettes (`etiquettes_de`).
    confondus = _en_double(list(noms.values()))
    return [
        (
            replier(_legende_de_serie(libelle_affiche(premieres[cle].libelle)))
            if noms[cle] in confondus else noms[cle],
            [groupes[cle][annee] for annee in annees],
        )
        for cle in completes
    ]


def cle_de_serie(donnee: DonneeSocle) -> str:
    """Ce qui fait qu'une donnée appartient à une SÉRIE : son radical, ou son périmètre.

    Voir `series_par_perimetre`. Exposé pour les règles qui comptent les
    séries d'une figure (`specification_figures`) : les compter autrement que
    le résolveur ne les forme serait une seconde vérité (règle 5).
    """
    serie = _RADICAL_ANNUEL.match(donnee.id)
    if serie:
        return serie.group("radical")
    # L'entonnoir n'est PAS une trajectoire de marché : TAM, SAM et SOM sont
    # trois grandeurs différentes d'une même année, pas trois points d'une même
    # courbe. Les regrouper par périmètre les ferait s'écraser entre eux, et
    # écraser une vraie série du même périmètre — depuis le 26/10/2026, un TAM
    # peut être `monde`, comme `marche_mondial_taille`. L'écrasement est
    # silencieux (`groupes[cle][annee] = donnee`) : le dernier gagne, et la
    # légende reste celle du premier.
    from ..socle.referentiel import NIVEAUX_DE_L_ENTONNOIR  # noqa: PLC0415

    if donnee.id in NIVEAUX_DE_L_ENTONNOIR:
        return donnee.id
    return str(donnee.perimetre)


def radical_de(identifiant: str) -> str:
    """`ca_previsionnel_an3` → `ca_previsionnel` ; un identifiant sans exercice traverse."""
    serie = _RADICAL_ANNUEL.match(identifiant)
    return serie.group("radical") if serie else identifiant


def membres_des_series(
    donnees: Sequence[DonneeSocle], annees: Sequence[int],
) -> list[list[DonneeSocle]]:
    """Les données de chaque série COMPLÈTE, dans l'ordre de `series_par_perimetre`."""
    groupes: dict[str, dict[int, DonneeSocle]] = {}
    for donnee in donnees:
        groupes.setdefault(cle_de_serie(donnee), {})[donnee.annee] = donnee
    return [
        [points[annee] for annee in annees]
        for points in groupes.values() if len(points) == len(annees)
    ]


#: La convention d'identifiant des séries annuelles d'entreprise, déclarée au
#: référentiel (`socle/referentiel.py`, section business plan) et verrouillée
#: par `test_referentiels_bp_et_str` : c'est la MÊME vérité aux deux bouts
#: (règle 5). Le motif accepte tout exercice à un ou deux chiffres.
_RADICAL_ANNUEL = re.compile(r"^(?P<radical>.+)_an\d{1,2}$")

#: La PÉRIODE en fin de libellé : « — exercice N », « année 2 », « en 2024 »,
#: « 2024 », « (2024) ». La classe entière plutôt que la forme exacte de nos
#: libellés (règle 4) : ne retirer que « — exercice N » laissait « 2024 » dans
#: la légende d'une série qui court sur six ans.
_PERIODE_FINALE = re.compile(
    r"\s*(?:[—–(,-]\s*|\b(?:en|au|à|pour|de|d['’])\s*)?"
    r"(?:\b(?:l['’]\s*)?(?:exercice|ann[ée]e|an)\s+\d{1,2}|\b(?:19|20)\d{2})"
    r"\s*\)?\s*$",
    re.IGNORECASE,
)

#: Une année n'importe où dans une LÉGENDE de série, avec sa préposition :
#: « Taille du marché national en 2024 selon Xerfi ». La série couvre
#: plusieurs années, l'axe les porte : son nom n'en désigne aucune.
_ANNEE_DANS_LA_LEGENDE = re.compile(
    r"\s*(?:\b(?:en|au|à|pour|de)\s+)?(?<![^\W\d_])(?<!\d)(?:19|20)\d{2}(?!\d)",
    re.IGNORECASE,
)


def _sans_periode(texte: str) -> str:
    """Le libellé délesté de sa période finale — jamais vidé."""
    propre = " ".join(texte.split())
    for _ in range(3):
        raccourci = _PERIODE_FINALE.sub("", propre).strip(" ,;:—–-")
        if not raccourci or raccourci == propre:
            break
        propre = raccourci
    return propre


def _legende_de_serie(texte: str) -> str:
    """Le nom d'une série qui court sur plusieurs années : sans AUCUNE année.

    `_sans_periode` ne retire que la période FINALE : « Taille du marché
    national en 2024 selon Xerfi » gardait « 2024 », et le contrôle de
    spécification refusait ensuite la figure pour une légende que notre code
    avait écrite (revue du 30/09/2026).
    """
    propre = _ANNEE_DANS_LA_LEGENDE.sub("", _sans_periode(texte))
    propre = " ".join(propre.split()).strip(" ,;:—–-")
    return propre or _sans_periode(texte)


def _temporel(
    socle: Socle, type_demande: str, identifiants: Sequence[str]
) -> Resolution:
    """Courbes et aires : exigent un axe des temps, donc plusieurs années.

    Une série par PÉRIMÈTRE, chaque année un point — voir
    `series_par_perimetre` pour ce que le regroupement par libellé rendait
    impossible.
    """
    donnees, motif = _resoudre_ids(socle, identifiants)
    if motif:
        return Resolution(motif=motif)

    annees = sorted({donnee.annee for donnee in donnees})
    if len(annees) < 2:
        # Reconversion honnête plutôt qu'abandon : les chiffres sont bons, seul
        # l'axe temporel manque.
        repli = _scalaires(socle, "barres", identifiants)
        if repli.retenu:
            return Resolution(
                "barres", repli.donnees,
                motif="une seule année : rendu en barres, faute d'axe temporel",
                converti=True,
            )
        return Resolution(motif="une seule année et " + repli.motif)

    harmonise = _harmoniser(donnees)
    if harmonise is None:
        return Resolution(
            motif="unités hétérogènes : "
            + ", ".join(sorted({d.unite for d in donnees}))
        )
    valeurs, unite = harmonise

    series = series_par_perimetre(donnees, valeurs, annees)

    if not series:
        return Resolution(
            motif="aucune série complète : chaque série doit couvrir toutes "
            "les années, et une valeur manquante ne s'interpole pas"
        )
    # Sur les séries TRACÉES : une série trouée est écartée, elle ne
    # s'affiche pas et ne rend donc aucune autre invisible.
    ecart = ecart_d_echelle_des_series(series, unite)
    if ecart:
        return Resolution(motif=ecart)
    if type_demande == "aires" and len(series) >= 2:
        # Des aires EMPILÉES additionnent leurs séries à chaque date : le haut
        # de la pile est un total. « Résultat + trésorerie » n'en a pas (règle
        # du client du 30/09/2026). Les mêmes séries se lisent en courbes,
        # côte à côte et non les unes sur les autres.
        non_additif = pourquoi_non_additif(
            membres_des_series(donnees, annees), meme_date=False,
        )
        if non_additif:
            return Resolution(
                "courbes",
                {"abscisses": [str(a) for a in annees], "series": series,
                 "unite": unite_lisible(unite)},
                motif=f"{non_additif} — rendu en courbes, qui ne les empilent pas",
                converti=True,
            )
    if type_demande == "aires" and len(series) < 2:
        return Resolution(
            "courbes",
            {"abscisses": [str(a) for a in annees], "series": series,
             "unite": unite_lisible(unite)},
            motif="une seule série : rendu en courbe, une aire empilée n'aurait "
            "rien à empiler",
            converti=True,
        )
    return Resolution(
        type_demande,
        {"abscisses": [str(annee) for annee in annees], "series": series,
         "unite": unite_lisible(unite)},
    )


def _groupees(
    socle: Socle, type_demande: str, identifiants: Sequence[str]
) -> Resolution:
    """Barres groupées ou empilées : une série par PÉRIMÈTRE, un groupe par année.

    Même correction que les courbes : le regroupement par libellé rendait ces
    deux formes infaisables, puisqu'un périmètre suivi dans le temps s'exprime
    forcément avec plusieurs identifiants (voir `series_par_perimetre`).

    Des critères de la grille : les acteurs comparés critère par critère. Des
    notes ne s'EMPILENT pas — une pile « prix + offre » ne veut rien dire —,
    la demande empilée est donc rendue groupée, et le rapport le dit.
    """
    criteres = _criteres_cites(socle, identifiants)
    if criteres:
        return _notes_en_barres(
            socle, type_demande, criteres, _acteurs_cites(socle, identifiants)
        )
    donnees, motif = _resoudre_ids(socle, identifiants)
    if motif:
        return Resolution(motif=motif)

    harmonise = _harmoniser(donnees)
    if harmonise is None:
        return Resolution(
            motif="unités hétérogènes : "
            + ", ".join(sorted({d.unite for d in donnees}))
        )
    valeurs, unite = harmonise

    annees = sorted({donnee.annee for donnee in donnees})
    series = series_par_perimetre(donnees, valeurs, annees)
    if len(series) < 2 or len(annees) < 2:
        repli = _scalaires(socle, "barres", identifiants)
        if repli.retenu:
            return Resolution(
                "barres", repli.donnees,
                motif="une seule dimension : rendu en barres simples",
                converti=True,
            )
        return Resolution(motif="pas de seconde dimension et " + repli.motif)

    ecart = ecart_d_echelle_des_series(series, unite)
    if ecart:
        return Resolution(motif=ecart)
    contenu = {
        "etiquettes": [str(annee) for annee in annees], "series": series,
        "unite": unite_lisible(unite),
    }
    if type_demande == "barres_empilees":
        # Une pile est une somme, comme un anneau (règle du client du
        # 30/09/2026) : des séries qui ne s'additionnent pas se groupent. Une
        # valeur négative non plus ne s'empile pas — elle était REFUSÉE, alors
        # que les mêmes séries se groupent très bien (revue du 30/09/2026).
        non_additif = (
            "valeur négative : un empilement deviendrait faux"
            if any(v < 0 for _, points in series for v in points)
            else pourquoi_non_additif(membres_des_series(donnees, annees), meme_date=False)
        )
        if non_additif:
            return Resolution(
                "barres_groupees", contenu,
                motif=f"{non_additif} — rendu en barres groupées, qui ne les empilent pas",
                converti=True,
            )
    return Resolution(type_demande, contenu)


def _notes(
    socle: Socle, type_demande: str, identifiants: Sequence[str]
) -> Resolution:
    """Radar : plusieurs critères notés sur une même échelle.

    Deux matières possibles, et la grille passe en premier. Un chapitre qui
    cite des critères compare des ACTEURS sur ces axes — c'est la figure que
    six abandons de `5892daa5` réclamaient sans pouvoir l'obtenir, faute de
    notes dans le socle. À défaut, on retombe sur des identifiants chiffrés
    notés, qui décrivent un seul profil.
    """
    criteres = _criteres_cites(socle, identifiants)
    if criteres:
        return _radar_des_acteurs(
            socle, type_demande, criteres, _acteurs_cites(socle, identifiants)
        )

    donnees, motif = _resoudre_ids(socle, identifiants)
    if motif:
        return Resolution(motif=motif)
    if len(donnees) < 3:
        return Resolution(motif="un radar exige au moins trois axes")
    if {_famille(donnee) for donnee in donnees} != {FamilleUnite.RATIO}:
        return Resolution(
            motif="le radar exige des notes ; ces données ne sont pas des "
            "ratios notés"
        )
    # Ici l'identité d'unité est EXIGÉE, pas harmonisée : `note_sur_5` et
    # `note_sur_10` ne sont pas deux échelles d'une même grandeur, ce sont deux
    # barèmes. Les ramener l'un à l'autre changerait le sens des notes.
    unites = {donnee.unite for donnee in donnees}
    if len(unites) != 1:
        return Resolution(motif="échelles de notation différentes sur un même radar")
    unite = unites.pop()
    return Resolution(
        type_demande,
        {"axes_noms": etiquettes_de(donnees),
         "series": [("Projet", [donnee.valeur for donnee in donnees])],
         "maximum": 10.0 if unite == "note_sur_10" else 5.0},
    )


def _radar_des_acteurs(
    socle: Socle,
    type_demande: str,
    criteres: Sequence[Any],
    acteurs: Sequence[str] | None = None,
) -> Resolution:
    """Un axe par critère, une série par concurrent noté sur tous.

    `acteurs` dit LESQUELS. Sans lui, quatre radars de chapitres différents —
    les huit directs, puis les trois indirects — rendaient exactement la même
    image, et celui qui s'annonçait « indirects » affichait des directs.
    """
    if len(criteres) < 3:
        return Resolution(
            motif="un radar exige au moins trois axes ; "
            f"{len(criteres)} critère(s) cité(s)"
        )
    codes = [critere.code for critere in criteres]
    notes = socle.notes_sur(codes, acteurs=acteurs)
    if not notes:
        intitules = ", ".join(f"« {c.intitule} »" for c in criteres)
        precision = f" parmi {', '.join(acteurs)}" if acteurs else ""
        return Resolution(
            motif=f"aucun acteur{precision} n'est noté sur TOUS ces critères : "
            f"{intitules}"
        )

    retenus, ecartes = _retenir_avec_le_projet(socle, notes)
    motif = ""
    if ecartes:
        motif = (
            f"{len(notes)} acteurs notés, {_SERIES_RADAR_MAX} tracés : un radar "
            f"plus chargé ne se lit plus. Non tracés — "
            f"{', '.join(nom for nom, _ in ecartes)}."
        )

    return Resolution(
        type_demande,
        {"axes_noms": [critere.intitule for critere in criteres],
         "series": [(nom, valeurs) for nom, valeurs in retenus],
         "maximum": 5.0},
        motif=motif,
    )


# ── Résolveurs alimentés par les collections du socle ────────────────────────
# Ces types ne se nourrissent pas d'identifiants chiffrés : leur matière est
# ailleurs dans le socle — les risques portent un couple probabilité/impact,
# les tendances portent un horizon. Les identifiants déclarés par le chapitre
# sont alors ignorés, et c'est volontaire : ils ne pourraient rien apporter.


def _risques_notes(socle: Socle) -> list[Any]:
    return [
        risque for risque in socle.risques
        if risque.probabilite is not None and risque.impact is not None
    ]


#: Séries au-delà desquelles un radar devient un plat de spaghettis.
#:
#: Onze concurrents superposés sur cinq axes ne se lisent pas. La borne est
#: basse volontairement : au-delà, la comparaison qui justifie le radar
#: disparaît sous les traits.
_SERIES_RADAR_MAX = 5


def _retenir_avec_le_projet(
    socle: Socle, notes: Sequence[tuple[str, list[float]]],
) -> tuple[list[tuple[str, list[float]]], list[tuple[str, list[float]]]]:
    """Les séries tracées et les écartées — l'entreprise du dossier toujours tracée.

    Le plafond gardait les CINQ PREMIERS acteurs dans l'ordre du socle. Or
    `_acteurs_cites` ajoute l'entreprise du dossier EN DERNIER (demande de la
    cliente du 13/08/2026 : elle est le point de référence de tout benchmark) :
    avec six concurrents cités, elle était ajoutée puis coupée par le plafond,
    sans que rien ne le dise — et le radar « ÉCLORE face aux directs »
    comparait les directs entre eux. Règle du client du 30/09/2026 : « si le
    projet figure dans le titre ou la légende, il est présent dans les séries ».

    L'ordre du socle est conservé : seules les places changent de main.
    """
    if len(notes) <= _SERIES_RADAR_MAX:
        return list(notes), []
    projet = {nom.casefold() for nom in socle.acteurs_du_type("projet")}
    du_projet = [rang for rang, (nom, _) in enumerate(notes) if nom.casefold() in projet]
    autres = [rang for rang in range(len(notes)) if rang not in du_projet]
    places = max(_SERIES_RADAR_MAX - len(du_projet), 0)
    gardes = set(du_projet[:_SERIES_RADAR_MAX]) | set(autres[:places])
    return (
        [note for rang, note in enumerate(notes) if rang in gardes],
        [note for rang, note in enumerate(notes) if rang not in gardes],
    )


#: Sélecteurs d'acteurs qu'un chapitre peut citer parmi ses identifiants.
#: Écrits comme les codes de critères, ils disent QUELS concurrents la figure
#: compare — sans obliger le chapitre à recopier onze noms.
#: Repris du socle, jamais recopié : c'est lui qui décide de ce qu'un chapitre
#: a le droit d'écrire, et deux tables auraient divergé — elles l'ont fait le
#: 13/08/2026, quand `projet` est entré dans le vocabulaire d'un côté seulement.
_SELECTEURS_D_ACTEURS = SELECTEURS_D_ACTEURS


def _acteurs_cites(socle: Socle, identifiants: Sequence[str]) -> list[str] | None:
    """Les acteurs que la figure doit comparer, ou `None` pour tous.

    ## Le défaut que cette fonction répare

    Rien ne permettait à un chapitre de dire QUELS concurrents sa figure
    compare. Toute figure d'acteurs prenait donc la liste entière et gardait
    les premiers : quatre radars — chapitres 1, 2.3, 7.6, 7.7 — rendaient la
    MÊME image, et celui qui s'annonçait « concurrents indirects » affichait
    des directs. Signalé par la cliente le 11/08/2026 ; le résolveur écrit le
    matin même n'avait aucun moyen de faire autrement.

    Deux écritures acceptées, parce que les deux sont naturelles : un
    sélecteur (`directs`, `indirects`) ou les NOMS des acteurs voulus. Un nom
    inconnu du socle est ignoré — le chapitre ne peut pas inventer un
    concurrent par ce chemin.
    """
    voulus: list[str] = []
    designe = False
    connus = {a.nom.casefold(): a.nom for a in socle.concurrents}
    codes = {c.code.casefold() for c in socle.grille_notation}
    for identifiant in identifiants:
        cle = identifiant.strip().casefold()
        type_ = _SELECTEURS_D_ACTEURS.get(cle)
        if type_ is not None:
            designe = True
            voulus.extend(socle.acteurs_du_type(type_))
            continue
        if cle in connus:
            designe = True
            voulus.append(connus[cle])
            continue
        # Ni sélecteur, ni acteur connu, ni code de critère, ni donnée du
        # socle : le chapitre DÉSIGNAIT quelqu'un — un nom mal orthographié,
        # un acteur absent de la base. On le retient comme une intention.
        if cle not in codes and cle not in {i.casefold() for i in socle.identifiants}:
            designe = True

    retenus = list(dict.fromkeys(voulus))
    if retenus:
        # L'ENTREPRISE DU DOSSIER S'AJOUTE TOUJOURS.
        #
        # Demande de la cliente du 13/08/2026 : « tout graphique de benchmark,
        # positionnement, matrice concurrentielle ou radar destiné à comparer
        # les acteurs doit obligatoirement intégrer l'entreprise étudiée comme
        # point de référence ».
        #
        # La consigne le dit au rédacteur, et ce n'est pas suffisant : `directs`
        # rend les huit directs, un point c'est tout. La figure ne porterait
        # l'entreprise que les fois où le modèle pense à la nommer — c'est-à-dire
        # la plupart des fois, et pas toutes. On le fait ici, où c'est
        # mécanique : un lecteur qui regarde un benchmark cherche d'abord où il
        # se trouve, et une figure sur deux qui l'oublie est un défaut de plus à
        # relire.
        projet = socle.acteurs_du_type("projet")
        retenus.extend(nom for nom in projet if nom not in retenus)
        return retenus
    # Distinguer « aucun sélecteur » de « sélecteurs tous inconnus » : le
    # premier veut tous les acteurs, le second ne veut sûrement pas ceux
    # qu'on lui donnerait. Rendre la liste entière à un chapitre qui a
    # nommé quelqu'un, c'est produire la figure au titre menteur — le
    # défaut même qu'on répare.
    return [] if designe else None


def _criteres_cites(socle: Socle, identifiants: Sequence[str]) -> list[Any]:
    """Les critères de la grille cités par le chapitre, dans l'ordre donné.

    L'ordre compte : sur une carte de positionnement, le premier critère est
    l'abscisse et le second l'ordonnée. C'est le chapitre qui décide de la
    lecture, pas l'ordre de déclaration du socle.
    """
    trouves = [socle.critere(code) for code in identifiants]
    return [critere for critere in trouves if critere is not None]


def _matrice(
    socle: Socle, type_demande: str, identifiants: Sequence[str]
) -> Resolution:
    """Carte de positionnement : des concurrents notés, ou des risques.

    Le premier cas est arrivé après coup. Ce résolveur ne savait placer QUE des
    risques, sur des axes « Probabilité » et « Impact » écrits en dur — alors
    qu'une étude concurrentielle demande naturellement de positionner ses
    acteurs. Sur `5892daa5` (10/08/2026), cinq figures ont été abandonnées pour
    « le socle ne porte pas deux risques notés » : le modèle demandait de
    placer huit concurrents, et on lui répondait qu'il manquait des risques.

    Un chapitre qui cite des critères de la grille est donc en mode
    concurrents, et n'y échappe plus : se rabattre sur les risques dessinerait
    une figure juste répondant à une autre question, ce que le lecteur ne peut
    pas deviner (règle 3).
    """
    criteres = _criteres_cites(socle, identifiants)
    if criteres:
        if len(criteres) < 2:
            return Resolution(
                motif="une carte de positionnement demande DEUX critères de la "
                f"grille ; un seul est cité : « {criteres[0].intitule} »"
            )
        abscisse, ordonnee = criteres[0], criteres[1]
        notes = socle.notes_sur(
            [abscisse.code, ordonnee.code],
            acteurs=_acteurs_cites(socle, identifiants),
        )
        if len(notes) < 2:
            return Resolution(
                motif="moins de deux acteurs sont notés à la fois sur "
                f"« {abscisse.intitule} » et « {ordonnee.intitule} » ; "
                "aucune comparaison à dessiner"
            )
        return Resolution(
            type_demande,
            {"points": [(nom, valeurs[0], valeurs[1]) for nom, valeurs in notes],
             "axe_x": abscisse.intitule, "axe_y": ordonnee.intitule},
        )

    risques = _risques_notes(socle)
    if len(risques) < 2:
        return Resolution(
            motif="le socle ne porte pas deux risques notés en probabilité "
            "et en impact ; aucune coordonnée à placer"
        )
    return Resolution(
        type_demande,
        {"points": [
            (risque.intitule, float(risque.probabilite), float(risque.impact))
            for risque in risques
        ],
         "axe_x": "Probabilité", "axe_y": "Impact"},
    )


def _chaleur(
    socle: Socle, type_demande: str, identifiants: Sequence[str]
) -> Resolution:
    """Carte de chaleur : des acteurs notés par critère, ou des risques.

    Le premier mode manquait, et c'est le correctif du matin qui l'a montré :
    j'avais étendu la carte de positionnement et le radar aux critères de la
    grille, PAS la carte de chaleur — l'exemple, pas la classe (règle 4,
    troisième résolveur sur trois). Le chapitre 3 de `6cb0fab3` a perdu sa
    « criticité concurrentielle par critère noté » sur le motif des risques,
    alors que le socle portait onze acteurs notés sur cinq critères.
    """
    criteres = _criteres_cites(socle, identifiants)
    if len(criteres) >= 2:
        codes = [critere.code for critere in criteres]
        notes = socle.notes_sur(codes, acteurs=_acteurs_cites(socle, identifiants))
        if len(notes) < 2:
            return Resolution(
                motif="moins de deux acteurs sont notés sur tous les critères "
                "cités ; une carte de chaleur à une ligne ne compare rien"
            )
        return Resolution(
            type_demande,
            {"lignes": [nom for nom, _ in notes],
             "colonnes": [critere.intitule for critere in criteres],
             "valeurs": [valeurs for _, valeurs in notes]},
        )

    risques = _risques_notes(socle)
    if len(risques) < 2:
        return Resolution(
            motif="le socle ne porte pas deux risques notés en probabilité "
            "et en impact"
        )
    return Resolution(
        type_demande,
        {"lignes": [risque.intitule for risque in risques],
         "colonnes": ["Probabilité", "Impact", "Criticité"],
         "valeurs": [
             [float(risque.probabilite), float(risque.impact),
              float(risque.probabilite) * float(risque.impact) / 5]
             for risque in risques
         ]},
    )


def _frise(socle: Socle, type_demande: str, _: Sequence[str]) -> Resolution:
    jalons = [
        (tendance.horizon, tendance.intitule)
        for tendance in socle.tendances
        if tendance.horizon.strip()
    ]
    if len(jalons) < 2:
        return Resolution(
            motif="moins de deux tendances portent un horizon : une frise "
            "sans date n'est pas une frise"
        )
    return Resolution(type_demande, {"jalons": jalons[:6]})


def _pyramide(_socle: Socle, _type: str, _ids: Sequence[str]) -> Resolution:
    """Jamais alimentable en l'état — et c'est un manque du socle, pas un bug.

    Une pyramide des âges suppose une répartition par tranche et par sexe. Le
    référentiel du lot 1, validé par la cliente, ne porte aucune structure
    démographique : ni tranches, ni effectifs par tranche. Le type existe dans
    le catalogue de rendu et il est privilégié par les profils « santé » et
    « services à la personne », mais rien ne peut l'alimenter aujourd'hui.

    L'abandon est donc déclaré ici explicitement plutôt que subi ailleurs, et
    le motif remonte dans le rapport d'assemblage : c'est une décision à
    prendre — étendre le référentiel, ou retirer le type — pas un accident.
    """
    return Resolution(
        motif="le référentiel du socle ne porte aucune structure démographique "
        "(tranches d'âge, effectifs) : ce type ne peut pas être alimenté"
    )


_Resolveur = Callable[[Socle, str, Sequence[str]], Resolution]

RESOLVEURS: dict[str, _Resolveur] = {
    **{type_graphique: _scalaires for type_graphique in _SCALAIRES},
    "courbes": _temporel,
    "aires": _temporel,
    "barres_groupees": _groupees,
    "barres_empilees": _groupees,
    "radar": _notes,
    "matrice_positionnement": _matrice,
    "carte_chaleur": _chaleur,
    "chronologie": _frise,
    "pyramide_ages": _pyramide,
}


def resoudre(
    socle: Socle, type_graphique: str, identifiants: Sequence[str]
) -> Resolution:
    """Alimente un graphique depuis le socle, ou explique pourquoi c'est impossible."""
    resolveur = RESOLVEURS.get(type_graphique)
    if resolveur is None:
        return Resolution(motif=f"type de graphique inconnu : {type_graphique!r}")
    resolution = resolveur(socle, type_graphique, identifiants)
    # Jugé sur la forme RENDUE, quel que soit le résolveur qui l'a produite :
    # un entonnoir ou un camembert reconverti en barres est des barres.
    ecart = ecart_des_barres(resolution.type_graphique, resolution.donnees)
    if ecart:
        deja = f"{resolution.motif} ; " if resolution.motif else ""
        return _en_etages(socle, identifiants, f"{deja}{ecart}") or Resolution(
            motif=f"{deja}{ecart}"
        )
    return resolution


#: Les mesures que le moteur met de LUI-MÊME en étages, dans l'ordre où elles
#: s'emboîtent. Ce sont des IDENTIFIANTS du référentiel fermé, pas la nature
#: « marché » : elle couvre aussi les projections, le segment premium mondial et
#: les productions, qui ne contiennent ni ne sont contenus. La première version
#: (110fbe5, 15/12/2026) s'en contentait et dessinait le marché de 2025 comme
#: une part de celui de 2035, et le marché français comme une part de la
#: production française. Une mesure absente d'ici reste un tableau : quand le
#: RÉDACTEUR demande un entonnoir, il en répond ; ici personne ne l'a demandé.
_MARCHES_EMBOITES = (
    (
        "marche_mondial_taille", "marche_continental_taille",
        "marche_national_taille", "marche_regional_taille",
    ),
    ("tam", "sam", "som"),
)


def _s_emboitent(donnees: Sequence[DonneeSocle]) -> bool:
    """Des tailles de marché connues, positives, et rangées comme elles s'emboîtent.

    Trier par valeur suffirait à faire un entonnoir d'un marché national plus
    grand que le mondial : la figure donnerait une belle forme à une
    contradiction du socle.
    """
    connues = {membre for chaine in _MARCHES_EMBOITES for membre in chaine}
    if not {donnee.id for donnee in donnees} <= connues:
        return False
    harmonise = _harmoniser(donnees)
    if harmonise is None or min(harmonise[0]) <= 0:
        return False
    valeurs = dict(zip((d.id for d in donnees), harmonise[0], strict=True))
    for chaine in _MARCHES_EMBOITES:
        presentes = [valeurs[membre] for membre in chaine if membre in valeurs]
        if presentes != sorted(presentes, reverse=True):
            return False
    return True


def _en_etages(
    socle: Socle, identifiants: Sequence[str], motif: str,
) -> Resolution | None:
    """Des marchés que des barres ne montrent pas, en entonnoir — ou `None`.

    Étude `f104f4d0`, re-mesurée le 15/12/2026 : « marché accessible, marché
    visé » (160 fois), « marché total, marché accessible » (29 fois) demandés
    en barres, refusés, partis en tableau. Deux valeurs : rien à découper, la
    réparation n'avait aucun sous-groupe à proposer. Or l'écart d'échelle entre
    deux marchés emboîtés n'est pas un défaut de la figure, c'est son propos —
    et l'entonnoir, qui n'a pas d'axe commun, est la forme qui le montre
    (`FORMES_EN_BARRES`).
    """
    donnees, absent = _resoudre_ids(socle, identifiants)
    if absent or not _s_emboitent(donnees):
        return None
    etages = _scalaires(socle, "entonnoir", identifiants)
    if not etages.retenu or etages.type_graphique != "entonnoir":
        return None
    return Resolution(
        "entonnoir", etages.donnees, converti=True,
        motif=f"{motif} — rendu en entonnoir : des marchés emboîtés se lisent "
        "étage par étage, pas sur un même axe",
    )

"""La règle des barres vit dans le moteur qui dessine, pas après lui.

Étude `f104f4d0` (mesurée le 13/12/2026) : 12 figures demandées, 8 perdues,
toutes sur le même motif — « la plus grande barre vaut N fois la plus petite ».
Sur les six dernières études mesurées, 35 abandons sur une soixantaine.

La règle était juste, et mal placée : écrite dans `specification_figures`, elle
jugeait APRÈS `resoudre`, qui acceptait des barres jusqu'à mille fois l'une de
l'autre. Trois conséquences, une seule cause (règle 5) :

- le catalogue promettait au rédacteur — « une figure prise ici SERA
  dessinée » — des figures que la spécification refusait ensuite ;
- la réparation n'était jamais tentée, puisque la figure « se dessinait » ;
- une demande de quatre valeurs dont trois se comparaient partait entière en
  tableau.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest

from generation.chapitres.schema import Graphique, TypeGraphique
from generation.rendu_word import assemblage, secteurs
from generation.rendu_word.catalogue_figures import bloc_figures_possibles, figures_possibles
from generation.rendu_word.donnees_graphiques import (
    RAPPORT_DES_BARRES_MAX,
    ecart_des_barres,
    resoudre,
)
from generation.rendu_word.reparation_figures import reparer_la_figure
from generation.socle.referentiel import Fiabilite, Perimetre
from generation.socle.schema import DonneeSocle, Socle, Zone

BARRES = ("barres", "barres_horizontales")


def _d(identifiant: str, libelle: str, valeur: float, unite: str) -> DonneeSocle:
    return DonneeSocle(
        id=identifiant, libelle=libelle, valeur=valeur, unite=unite, annee=2026,
        perimetre=Perimetre.NATIONAL, fiabilite=Fiabilite.DECLAREE,
    )


def _socle(*donnees: DonneeSocle) -> Socle:
    return Socle(
        secteur="information juridique", zone=Zone(pays="France"),
        date_socle=date(2026, 12, 14), donnees=list(donnees),
    )


def _marches() -> Socle:
    """Le chapitre 1 de `f104f4d0` : quatre marchés, un rapport de 29."""
    return _socle(
        _d("marche_continental_taille", "Marché européen de l'information juridique", 6.9, "MdEUR"),
        _d("marche_national_taille", "Marché français de l'information juridique", 1.4, "MdEUR"),
        _d("tam", "Marché total adressable", 0.9, "MdEUR"),
        _d("sam", "Marché accessible", 0.24, "MdEUR"),
    )


MARCHES = ["marche_continental_taille", "marche_national_taille", "tam", "sam"]


def _rapport(valeurs: list[float]) -> float:
    non_nulles = [abs(v) for v in valeurs if v]
    return max(non_nulles) / min(non_nulles)


# ── 1. Le moteur refuse lui-même ce que l'œil ne compare pas ─────────────────


def _effectifs() -> Socle:
    """Le chapitre 17 de `f104f4d0` : deux effectifs, un rapport de 267."""
    return _socle(
        _d("nb_entreprises_national", "Cabinets et directions juridiques", 40_000, "unite"),
        _d("taille_clientele_cible", "Clients abonnés visés", 150, "unite"),
    )


EFFECTIFS = ["nb_entreprises_national", "taille_clientele_cible"]


@pytest.mark.parametrize("forme", BARRES)
def test_des_barres_a_267_fois_l_une_de_l_autre_ne_se_resolvent_pas(forme: str) -> None:
    """Deux effectifs : rien ne dit que l'un contient l'autre, donc pas d'étages."""
    resolution = resoudre(_effectifs(), forme, EFFECTIFS)

    assert not resolution.retenu
    assert "267 fois la plus petite" in resolution.motif


def test_un_entonnoir_reconverti_en_barres_est_juge_comme_des_barres() -> None:
    """Chapitres 7 et 10 : des natures différentes, donc des barres — à 800 fois."""
    socle = _socle(
        _d("taille_clientele_cible", "Professionnels du droit visés", 120_000, "unite"),
        _d("transactions_annuelles_cible", "Abonnements visés par an", 150, "unite"),
    )

    resolution = resoudre(
        socle, "entonnoir", ["taille_clientele_cible", "transactions_annuelles_cible"],
    )

    assert not resolution.retenu
    assert "800 fois la plus petite" in resolution.motif


@pytest.mark.parametrize("forme", BARRES)
def test_contre_epreuve_des_barres_comparables_se_dessinent(forme: str) -> None:
    resolution = resoudre(_marches(), forme, ["marche_national_taille", "tam", "sam"])

    assert resolution.retenu, resolution.motif
    assert _rapport(resolution.donnees["valeurs"]) <= RAPPORT_DES_BARRES_MAX  # type: ignore[index]


def test_contre_epreuve_l_entonnoir_garde_ses_ordres_de_grandeur() -> None:
    """Marché total, accessible : l'écart d'échelle EST le propos de l'entonnoir."""
    resolution = resoudre(_marches(), "entonnoir", ["marche_continental_taille", "sam"])

    assert resolution.retenu, resolution.motif
    assert resolution.type_graphique == "entonnoir"


def test_la_limite_est_incluse() -> None:
    assert ecart_des_barres("barres", {"valeurs": [1.0, 20.0]}) == ""
    assert ecart_des_barres("barres", {"valeurs": [1.0, 20.5]})
    assert ecart_des_barres("courbes", {"valeurs": [1.0, 500.0]}) == ""


# ── 2. Le catalogue ne promet que ce qui sera dessiné ────────────────────────


def _socle_du_dossier() -> Socle:
    return _socle(
        *_marches().donnees,
        _d("nb_entreprises_national", "Cabinets et directions juridiques", 40_000, "unite"),
        _d("taille_clientele_cible", "Professionnels du droit visés", 120_000, "unite"),
        _d("transactions_annuelles_cible", "Abonnements visés par an", 150, "unite"),
    )


def test_aucune_figure_du_catalogue_ne_depasse_la_regle_des_barres() -> None:
    socle = _socle_du_dossier()
    propositions = figures_possibles(socle)

    assert propositions, "le socle d'essai doit produire des figures, sinon le test ne juge rien"
    for proposition in propositions:
        resolution = resoudre(socle, proposition.type_graphique, list(proposition.identifiants))
        assert resolution.retenu, (proposition, resolution.motif)
        if resolution.type_graphique in BARRES:
            assert _rapport(resolution.donnees["valeurs"]) <= RAPPORT_DES_BARRES_MAX, proposition  # type: ignore[index]


def test_le_catalogue_propose_le_sous_groupe_qui_se_compare() -> None:
    """Les effectifs : 40 000 et 120 000 se comparent, 150 non."""
    proposes = {p.identifiants for p in figures_possibles(_socle_du_dossier())}

    assert ("nb_entreprises_national", "taille_clientele_cible") in proposes
    assert not any(
        {"taille_clientele_cible", "transactions_annuelles_cible"} <= set(identifiants)
        for identifiants in proposes
    )


def test_la_regle_est_dite_au_redacteur_avec_son_seuil() -> None:
    bloc = bloc_figures_possibles(_socle_du_dossier())

    assert "20 fois la plus petite" in bloc


# ── 3. La réparation dessine ce qui se compare, le reste part en tableau ─────


def test_la_reparation_garde_les_barres_qui_se_comparent() -> None:
    """Des effectifs, que le moteur ne met pas en étages : 40 000 et 120 000, sans 150."""
    demandes = ["nb_entreprises_national", "taille_clientele_cible", "transactions_annuelles_cible"]

    reparee = reparer_la_figure(_socle_du_dossier(), "barres_horizontales", demandes)

    assert reparee is not None
    assert reparee.resolution.retenu
    assert reparee.resolution.type_graphique in BARRES
    assert set(reparee.identifiants) == {"nb_entreprises_national", "taille_clientele_cible"}
    assert reparee.ecartes == ("transactions_annuelles_cible",)


def _poser(socle: Socle, graphique: Graphique) -> tuple[list[dict[str, Any]], Any]:
    rapport = assemblage.RapportAssemblage()
    blocs = assemblage._blocs_graphique(
        socle, [graphique], secteurs.profil_du_secteur(socle.secteur), rapport, "Chapitre 1",
    )
    return blocs, rapport


def test_la_figure_du_chapitre_1_est_dessinee_et_rien_n_est_perdu() -> None:
    """Sur le code d'avant : zéro figure, un tableau brut de quatre lignes."""
    blocs, rapport = _poser(_marches(), Graphique(
        type_graphique=TypeGraphique.BARRES_HORIZONTALES,
        titre="Tailles de marché de l'information juridique",
        donnees_ids=MARCHES,
    ))

    types = [bloc["type"] for bloc in blocs]
    assert "graphique" in types, rapport.graphiques_abandonnes
    assert not rapport.graphiques_abandonnes
    # Depuis le 15/12/2026 les quatre marchés sont des étages : plus aucune
    # valeur n'est écartée de la figure, la plus grande y figure.
    imprime = repr(blocs)
    assert "6,9" in imprime


def test_contre_epreuve_deux_valeurs_incomparables_restent_un_tableau() -> None:
    """Rien à dessiner honnêtement : le tableau porte les deux chiffres."""
    blocs, rapport = _poser(_effectifs(), Graphique(
        type_graphique=TypeGraphique.BARRES, titre="Cabinets recensés et clients visés",
        donnees_ids=EFFECTIFS,
    ))

    assert [bloc["type"] for bloc in blocs] == ["tableau"]
    assert len(rapport.graphiques_abandonnes) == 1


# ── Des marchés que des barres ne montrent pas sont des étages (15/12/2026) ──
#
# `f104f4d0` re-mesurée après le déploiement de la règle des barres : six
# figures encore perdues, dont « marché accessible, marché visé » (160 fois) et
# « marché total, marché accessible » (29 fois). Deux valeurs : la réparation
# n'a aucun sous-groupe à proposer. L'écart entre deux marchés emboîtés est le
# propos de la figure, et l'entonnoir la forme qui le montre.


def _marches_vises() -> Socle:
    return _socle(
        _d("tam", "Marché total adressable", 6.9, "MdEUR"),
        _d("sam", "Marché accessible", 0.24, "MdEUR"),
        _d("som", "Marché visé", 1.5, "MEUR"),
    )


@pytest.mark.parametrize(
    ("forme", "identifiants", "rapport"),
    [
        ("barres", ["sam", "som"], "160 fois"),
        ("barres_horizontales", ["tam", "sam"], "29 fois"),
        ("barres", ["tam", "sam", "som"], "ordres de grandeur trop éloignés"),
    ],
)
def test_des_marches_trop_eloignes_pour_des_barres_se_dessinent_en_etages(
    forme: str, identifiants: list[str], rapport: str,
) -> None:
    resolution = resoudre(_marches_vises(), forme, identifiants)

    assert resolution.retenu, resolution.motif
    assert resolution.type_graphique == "entonnoir"
    assert resolution.converti
    assert len(resolution.donnees["etapes"]) == len(identifiants)  # type: ignore[index]
    # Le rapport dit POURQUOI la forme a changé (règle 1).
    assert rapport in resolution.motif
    assert "entonnoir" in resolution.motif


def test_les_quatre_marches_du_chapitre_1_sont_quatre_etages() -> None:
    """Avant : trois barres, et le marché européen écarté dans un tableau."""
    resolution = resoudre(_marches(), "barres_horizontales", MARCHES)

    assert resolution.type_graphique == "entonnoir"
    assert [valeur for _nom, valeur in resolution.donnees["etapes"]] == [6.9, 1.4, 0.9, 0.24]  # type: ignore[index]


def test_un_camembert_de_marches_eloignes_finit_en_etages() -> None:
    """Des marchés ne s'additionnent pas : barres, puis étages à 29 fois."""
    resolution = resoudre(_marches_vises(), "camembert", ["tam", "sam"])

    assert resolution.retenu, resolution.motif
    assert resolution.type_graphique == "entonnoir"


def test_la_figure_des_marches_est_posee_dans_le_document() -> None:
    """Chapitre 14 : sur le code d'avant, un tableau brut et une figure perdue."""
    blocs, rapport = _poser(_marches_vises(), Graphique(
        type_graphique=TypeGraphique.BARRES,
        titre="Marché accessible et marché visé",
        donnees_ids=["sam", "som"],
    ))

    assert not rapport.graphiques_abandonnes
    figures = [bloc for bloc in blocs if bloc["type"] == "graphique"]
    assert [figure["graphique"] for figure in figures] == ["entonnoir"]
    assert rapport.graphiques_convertis, "le changement de forme se dit dans le rapport"


@pytest.mark.parametrize("forme", BARRES)
def test_contre_epreuve_des_marches_proches_restent_des_barres(forme: str) -> None:
    resolution = resoudre(_marches(), forme, ["marche_national_taille", "tam", "sam"])

    assert resolution.type_graphique == forme
    assert not resolution.converti


@pytest.mark.parametrize(
    "mesures",
    [
        [("marche_mondial_projection", 580, "MdEUR"), ("marche_national_taille", 6, "MdEUR")],
        [("marche_mondial_taille", 400, "MdEUR"), ("marche_mondial_projection", 580, "MdEUR"),
         ("marche_national_taille", 6, "MdEUR")],
        [("segment_premium_mondial_taille", 32, "MdEUR"), ("marche_national_taille", 1.4, "MdEUR")],
        [("production_nationale", 30, "MdEUR"), ("marche_national_taille", 1.2, "MdEUR")],
        [("marche_national_taille", 6, "MdEUR"), ("production_nationale", 0.2, "MdEUR")],
        [("production_nationale", 6.1, "MdEUR"), ("marche_regional_taille", 80, "MEUR")],
        # Le socle se contredit : le national dépasse le mondial.
        [("marche_mondial_taille", 0.2, "MdEUR"), ("marche_national_taille", 6, "MdEUR")],
        [("tam", 900, "MEUR"), ("som", 0, "MEUR")],
        [("tam", 900, "MEUR"), ("som", -3, "MEUR")],
    ],
)
def test_des_marches_qui_ne_s_emboitent_pas_ne_font_pas_des_etages(
    mesures: list[tuple[str, float, str]],
) -> None:
    """Relecture de 110fbe5 : la nature « marché » ne dit pas l'emboîtement."""
    socle = _socle(*(_d(nom, nom.replace("_", " "), valeur, unite)
                     for nom, valeur, unite in mesures))

    resolution = resoudre(socle, "barres", [nom for nom, _v, _u in mesures])

    assert resolution.type_graphique != "entonnoir", resolution.motif


def test_chaque_marche_emboite_existe_dans_un_referentiel() -> None:
    """Un identifiant renommé ferait retomber la règle en silence."""
    from generation.rendu_word.donnees_graphiques import _MARCHES_EMBOITES
    from generation.socle import referentiel

    source = Path(referentiel.__file__).read_text(encoding="utf-8")
    for chaine in _MARCHES_EMBOITES:
        for membre in chaine:
            assert f'"{membre}"' in source, membre


def test_contre_epreuve_un_marche_et_un_effectif_ne_font_pas_des_etages() -> None:
    """Toutes les données doivent être des marchés, pas une seule."""
    socle = _socle(
        _d("taille_clientele_cible", "Professionnels du droit visés", 120_000, "unite"),
        _d("transactions_annuelles_cible", "Abonnements visés par an", 150, "unite"),
    )

    resolution = resoudre(
        socle, "barres", ["taille_clientele_cible", "transactions_annuelles_cible"],
    )

    assert not resolution.retenu
    assert "entonnoir" not in resolution.motif


# ── Un entonnoir montre des étages emboîtés (relecture du 15/12/2026) ────────


def _taux() -> Socle:
    return _socle(
        _d("taux_retention", "Taux de rétention", 80, "%"),
        _d("taux_marge_brute", "Taux de marge brute", 65, "%"),
        _d("taux_conversion", "Taux de conversion", 8, "%"),
    )


def test_trois_taux_ne_font_pas_un_entonnoir() -> None:
    """Triés du plus grand au plus petit, ils dessinaient un resserrement inventé."""
    resolution = resoudre(
        _taux(), "entonnoir", ["taux_retention", "taux_marge_brute", "taux_conversion"],
    )

    assert resolution.type_graphique != "entonnoir"
    assert "emboîtés" in resolution.motif


@pytest.mark.parametrize("rang", range(6))
def test_le_catalogue_ne_propose_pas_d_entonnoir_de_taux(rang: int) -> None:
    """Quel que soit le tour de la rotation des formes."""
    from generation.rendu_word import catalogue_figures

    proposition = catalogue_figures._proposer(
        _taux(), ("taux_retention", "taux_marge_brute", "taux_conversion"), rang,
    )

    assert proposition is not None
    assert proposition.type_graphique != "entonnoir"

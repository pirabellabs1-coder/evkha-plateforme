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


@pytest.mark.parametrize("forme", BARRES)
def test_des_barres_a_vingt_neuf_fois_l_une_de_l_autre_ne_se_resolvent_pas(forme: str) -> None:
    resolution = resoudre(_marches(), forme, MARCHES)

    assert not resolution.retenu
    assert "29 fois la plus petite" in resolution.motif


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
    reparee = reparer_la_figure(_marches(), "barres_horizontales", MARCHES)

    assert reparee is not None
    assert reparee.resolution.retenu
    assert set(reparee.identifiants) == {"marche_national_taille", "tam", "sam"}
    assert reparee.ecartes == ("marche_continental_taille",)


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
    # La valeur écartée de la figure reste sous les yeux du lecteur.
    imprime = repr(blocs)
    assert "6,9" in imprime


def test_contre_epreuve_deux_valeurs_incomparables_restent_un_tableau() -> None:
    """Rien à dessiner honnêtement : le tableau porte les deux chiffres."""
    socle = _socle(
        _d("tam", "Marché total adressable", 0.9, "MdEUR"),
        _d("sam", "Marché accessible", 0.03, "MdEUR"),
    )

    blocs, rapport = _poser(socle, Graphique(
        type_graphique=TypeGraphique.BARRES, titre="Marché total et marché accessible",
        donnees_ids=["tam", "sam"],
    ))

    assert [bloc["type"] for bloc in blocs] == ["tableau"]
    assert len(rapport.graphiques_abandonnes) == 1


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

"""Les règles fiscales et juridiques s'appliquent selon la forme juridique.

Business plan GramGold `e24f20dd` (30/11/2026), une SASU de négoce d'or : le
plafond de la micro-entreprise (sans objet pour une société), l'ACRE comme
atout pour un dirigeant sans salaire, l'abattement de 15 ans mal expliqué,
aucune distinction de TVA pour l'or d'investissement. « Des règles de
référence que l'outil applique selon la forme juridique, plutôt que de les
déduire. »
"""

from __future__ import annotations

import inspect

from generation.regles_juridiques import (
    ACRE_SANS_REMUNERATION,
    DONATION,
    IS_TAUX,
    MICRO_SANS_OBJET,
    TVA_OR,
    bloc_des_regles,
    regles_pour,
)

_GRAMGOLD = {
    "EQUIPE": "Mikaël, dirigeant (SASU, 100 % du capital).",
    "APPORT": "Salaire du dirigeant (net annuel) : 0, 18 000, 24 000, 30 000, 36 000.",
    "OFFRE": "Vente de jetons d'or sérialisés, garde en coffre, déclaration de donation.",
}


def test_une_sasu_de_l_or_recoit_ses_cinq_regles() -> None:
    assert regles_pour(_GRAMGOLD) == [
        IS_TAUX, MICRO_SANS_OBJET, ACRE_SANS_REMUNERATION, TVA_OR, DONATION,
    ]
    bloc = bloc_des_regles(_GRAMGOLD)
    assert "SANS OBJET" in bloc and "article 298" in bloc
    assert "15 ans APRÈS LA DATE DE CHAQUE DONATION" in bloc
    # Chaque règle porte sa source.
    assert bloc.count("(source :") == 5


def test_une_micro_entreprise_ne_recoit_pas_les_regles_des_societes() -> None:
    """Contre-épreuve : ni impôt sur les sociétés, ni « micro sans objet »."""
    regles = regles_pour({
        "FORME_JURIDIQUE": "micro-entreprise",
        "PROJET": "Atelier de torréfaction, vente directe",
    })
    assert IS_TAUX not in regles and MICRO_SANS_OBJET not in regles
    assert bloc_des_regles({"PROJET": "Atelier de torréfaction"}) == ""


def test_un_dirigeant_remunere_n_a_pas_la_regle_de_l_acre_sans_salaire() -> None:
    regles = regles_pour({"EQUIPE": "Présidente de SAS, salaire de 30 000 € par an."})
    assert ACRE_SANS_REMUNERATION not in regles


def test_le_bloc_part_au_redacteur() -> None:
    """Le câble, pas seulement la fonction (règle 8)."""
    from generation.chapitres import runner

    assert "bloc_des_regles(variables)" in inspect.getsource(runner.construire_prompt_chapitre)

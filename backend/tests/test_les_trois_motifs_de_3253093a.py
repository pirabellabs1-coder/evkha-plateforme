"""Les trois motifs qui bloquaient encore le rejeu `3253093a` (11/12/2026).

Même brief que le bêta-testeur, tailles de marché enfin cohérentes, et un
document retenu pour : « 3,000 € » dans les chiffres clés, « 8,2 % …
supérieure à … 9,5 % », et une fiche projet à qui l'on reprochait de taire ce
que chaque chapitre recevait par ailleurs.
"""
from __future__ import annotations

from dataclasses import dataclass

from generation.chapitres.runner import REGLES_DE_FOND
from generation.checks_blocs import _ADDENDUM_CHECK_INITIAL
from generation.checks_post_rendu import (
    detecter_comparaisons_inversees,
    detecter_montants_non_arrondis,
)
from generation.correction import _CHAPTER_LEVEL_CHECKS, _CHECK_LABELS
from generation.research import ENTETE_ACTEURS, ENTETE_LIEUX, lignes_nommees_du_brief


@dataclass
class _Section:
    number: int
    title: str
    body: str


def _s(corps: str, numero: int = 9) -> _Section:
    return _Section(numero, "Les 12 chiffres clés", corps)


# ── « 3,000 € » ─────────────────────────────────────────────────────────────

def test_une_virgule_de_milliers_est_nommee_pour_ce_qu_elle_est() -> None:
    sections = [
        _s("**3,000 €**, abonnement annuel moyen."),
        _s("Un abonnement de 3 000 € par an.", numero=2),
    ]

    (trouve,) = detecter_montants_non_arrondis(sections)

    assert trouve.en_milliers == "3 000 €"
    assert "sépare les MILLIERS" in str(trouve)
    assert "arrondis" not in str(trouve)


def test_sans_preuve_le_motif_ne_tranche_pas() -> None:
    """Contre-épreuve : « 3,000 € » seul reste un montant à trois décimales."""
    (trouve,) = detecter_montants_non_arrondis([_s("Un coût de 3,000 € l'unité.")])

    assert trouve.en_milliers == ""
    assert "arrondis au centime" in str(trouve)


def test_un_vrai_calcul_brut_garde_son_motif() -> None:
    (trouve,) = detecter_montants_non_arrondis(
        [_s("Un seuil de 7 369 320,354 CHF, soit 320 354 CHF de plus.")]
    )

    assert trouve.en_milliers == ""


# ── Deux taux comparés à l'envers ───────────────────────────────────────────

PHRASE = (
    "une croissance du marché numérique national de 8,2 % en 2025, supérieure "
    "à la croissance mondiale de l'édition numérique de 9,5 %"
)


def test_un_taux_plus_petit_dit_superieur_est_releve() -> None:
    (trouve,) = detecter_comparaisons_inversees([_s(PHRASE, numero=17)])

    assert (trouve.petit, trouve.grand, trouve.chapitre) == ("8,2", "9,5", 17)
    assert "c'est l'inverse" in str(trouve)


def test_inferieur_a_l_envers_est_releve_aussi() -> None:
    assert detecter_comparaisons_inversees(
        [_s("Un taux de 12 %, inférieur à la moyenne du secteur de 7 %.")]
    )


def test_une_comparaison_juste_passe() -> None:
    """Contre-épreuve : les mêmes phrases, dans le bon sens."""
    justes = [
        "une croissance de 9,5 % en 2025, supérieure à la croissance nationale de 8,2 %",
        "Un taux de 7 %, inférieur à la moyenne du secteur de 12 %.",
        "Une marge de 8 %, supérieure à 8 % l'an passé.",
    ]
    assert detecter_comparaisons_inversees([_s(p) for p in justes]) == []


def test_deux_taux_que_la_phrase_ne_compare_pas_ne_sont_pas_juges() -> None:
    """Contre-épreuve : une virgule ou un autre sujet sépare les deux taux."""
    libres = [
        "20 % des cabinets ont un budget supérieur à 50 000 €, et 60 % hésitent.",
        "Une part de 8 %, supérieure à celle de 2024, quand le secteur perd 12 %.",
        "La croissance atteint 8,2 % ; le mondial est à 9,5 %.",
    ]
    assert detecter_comparaisons_inversees([_s(p) for p in libres]) == []


def test_le_motif_se_repare_par_reecriture_et_a_son_libelle() -> None:
    assert "comparaison_inversee" in _CHAPTER_LEVEL_CHECKS
    assert "comparaison_inversee" in _CHECK_LABELS


def test_le_redacteur_recoit_les_deux_consignes() -> None:
    assert "COMPARE-LES" in REGLES_DE_FOND
    assert "LES MILLIERS SE SÉPARENT PAR UNE ESPACE" in REGLES_DE_FOND


# ── La fiche projet n'est pas le seul canal ─────────────────────────────────

def test_le_relecteur_sait_ce_que_les_chapitres_recoivent_hors_fiche() -> None:
    brief = (
        "SOURCES WEB COLLECTÉES — 3 sources.\n"
        f"{ENTETE_ACTEURS} — chacun apparaît : LexisNexis ; Doctrine.\n"
        f"{ENTETE_LIEUX} — chacun est traité : Suède.\n\n"
        "### AXE x [chapitres: tous] — q\nLexisNexis domine.\n"
    )

    lignes = lignes_nommees_du_brief(brief)

    assert lignes.count("\n") == 1
    assert "LexisNexis ; Doctrine" in lignes and "Suède" in lignes
    assert "LexisNexis domine" not in lignes
    assert "LA FICHE N'EST PAS LE SEUL CANAL" in _ADDENDUM_CHECK_INITIAL


def test_un_brief_sans_liste_ne_promet_rien() -> None:
    assert lignes_nommees_du_brief("SOURCES WEB COLLECTÉES.\n") == ""
    assert lignes_nommees_du_brief("") == ""

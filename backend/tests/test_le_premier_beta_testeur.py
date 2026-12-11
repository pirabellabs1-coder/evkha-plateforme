"""Ce que le premier bêta-testeur extérieur a fait corriger (11/12/2026).

Étude de marché `8d7c66a6`, notée 4/10. Deux familles de défauts :

- ce qu'il a lu — un projet, un produit et des objectifs que son brief ne
  portait pas, des estimations sans leurs nombres, une échéance passée écrite
  comme à venir. Les consignes correspondantes sont vérifiées dans
  `test_les_prompts_portent_les_demandes`, sur le prompt RÉELLEMENT envoyé ;

- ce qu'il n'a pas vu : le contrôle avait bloqué le dossier, pour dix-sept
  motifs, et onze des douze derniers dossiers étaient bloqués de même. Un
  contrôle qui bloque tout ne trie plus rien. Deux de ses motifs étaient
  IMPOSSIBLES à lever par une réécriture, et ce fichier les verrouille.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from generation.checks_blocs import (
    _SYSTEM_PROMPT_CHECK,
    _extrait_chapitre,
    _formater_chapitres,
)
from generation.socle.schema import INSECABLE, montant_lisible, unite_lisible

BALISE = '<!-- graphique:entonnoir titre="Du marché total au visé" donnees="tam,sam,som" -->'


def _chapitre(contenu: str) -> SimpleNamespace:
    return SimpleNamespace(content=contenu, chapter_number=2, chapter_title="Marché")


# ── « 1 ans » : la faute venait du socle, pas du rédacteur ───────────────────


@pytest.mark.parametrize(
    ("valeur", "attendu"),
    [
        (1, f"1{INSECABLE}an"),
        (1.5, f"1,5{INSECABLE}an"),
        (2, f"2{INSECABLE}ans"),
        (12, f"12{INSECABLE}ans"),
    ],
)
def test_une_duree_s_accorde_avec_sa_valeur(valeur: float, attendu: str) -> None:
    """Le relecteur a relevé « 1 ans » trois fois ; deux blocs sont restés bloqués."""
    assert montant_lisible(valeur, "annees") == attendu


def test_l_accord_vaut_pour_toute_unite_qui_se_met_au_pluriel() -> None:
    """La classe, pas l'exemple (règle 4) : « 1 million », « 1 millier »."""
    assert montant_lisible(1, "million") == f"1{INSECABLE}million"
    assert montant_lisible(1, "millier") == f"1{INSECABLE}millier"
    assert montant_lisible(3, "million") == f"3{INSECABLE}millions"


def test_l_accord_ne_touche_pas_ce_qui_ne_s_accorde_pas() -> None:
    """Contre-épreuve : une note, une devise, une unité sans valeur restent telles."""
    assert montant_lisible(1, "note_sur_5") == f"1{INSECABLE}/5"
    assert montant_lisible(1, "EUR") == f"1{INSECABLE}€"
    assert unite_lisible("annees") == "ans"
    assert unite_lisible("MdEUR", 1) == "Md€"


# ── La balise d'un graphique n'est pas ce que le lecteur lit ─────────────────


@pytest.mark.parametrize("entiers", [False, True])
def test_le_relecteur_ne_voit_pas_les_identifiants_d_un_graphique(entiers: bool) -> None:
    """Trois études bloquées sur « renommer tam,sam,som » — des identifiants
    que le schéma impose et que le lecteur ne voit jamais."""
    texte = _formater_chapitres(
        [_chapitre(f"Avant.\n\n{BALISE}\n\nAprès.")],  # type: ignore[list-item]
        entiers=entiers,
    )
    assert "tam,sam,som" not in texte
    assert "donnees=" not in texte
    assert "Du marché total au visé" in texte, "le titre, lui, est lu : il reste jugé"
    assert "Avant." in texte
    assert "Après." in texte


def test_un_chapitre_sans_graphique_arrive_intact() -> None:
    """Contre-épreuve : rien d'autre n'est retiré du texte jugé."""
    corps = "Le marché total vaut 20 Md€.\n\n| A | B |\n|---|---|\n| 1 | 2 |"
    assert _extrait_chapitre(_chapitre(corps)) == corps  # type: ignore[arg-type]


# ── Le relecteur juge la fidélité à la demande, et ne demande pas l'impossible ─


def test_le_relecteur_releve_un_projet_prete_au_client() -> None:
    assert "FIDELITE A LA DEMANDE" in _SYSTEM_PROMPT_CHECK
    assert "repere illustratif" in _SYSTEM_PROMPT_CHECK
    assert "DATE DU DOCUMENT" in _SYSTEM_PROMPT_CHECK


def test_le_relecteur_ne_reclame_pas_des_sources_pour_faire_nombre() -> None:
    assert "pour atteindre un nombre" in _SYSTEM_PROMPT_CHECK


# ── Relecture du 11/12/2026 : les arêtes ─────────────────────────────────────


def test_l_accord_se_fait_sur_le_nombre_ecrit() -> None:
    """1,9999 s'écrit « 2 » : « 2 an » serait la faute inverse."""
    assert montant_lisible(1.9999, "annees") == f"2{INSECABLE}ans"


def test_un_titre_qui_porte_des_guillemets_ne_laisse_pas_fuir_les_identifiants() -> None:
    balise = '<!-- graphique:barres titre="Part "haut" > 10 %" donnees="tam,sam" -->'
    texte = _extrait_chapitre(_chapitre(balise))  # type: ignore[arg-type]
    assert "tam,sam" not in texte
    assert 'Part "haut" > 10 %' in texte

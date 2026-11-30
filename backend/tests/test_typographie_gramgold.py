"""Typographie relevée par la gérante sur le business plan GramGold
`e24f20dd` (30/11/2026) : « 8% », « 2g », nombres coupés en fin de ligne.

Le motif savait REMPLACER une espace ordinaire par une insécable, pas en
POSER une là où il n'y en avait aucune ; la masse n'était pas une unité ; les
milliers gardaient une espace sécable.
"""

from __future__ import annotations

import pytest

from generation.chapitres.typographie import reparer_texte

NB = " "


@pytest.mark.parametrize(
    ("avant", "apres"),
    [
        ("une commission de 8% par vente", f"une commission de 8{NB}% par vente"),
        ("un jeton de 2g", f"un jeton de 2{NB}g"),
        ("des jetons de 10 g et de 1kg", f"des jetons de 10{NB}g et de 1{NB}kg"),
        ("16 000 M€", f"16{NB}000{NB}M€"),
        ("1 333 523,12 €", f"1{NB}333{NB}523,12{NB}€"),
        ("garde à 2 400 CHF par an", f"garde à 2{NB}400{NB}CHF par an"),
        ("16 000 clients", f"16{NB}000 clients"),
    ],
)
def test_l_unite_et_les_milliers_ne_se_separent_plus(avant: str, apres: str) -> None:
    assert reparer_texte(avant) == apres
    assert reparer_texte(apres) == apres, "idempotente"


@pytest.mark.parametrize(
    "texte",
    [
        "Nous visons 2 gros clients.",
        "La 4G couvre le territoire.",
        "En 2025 300 jetons ont été vendus.",
        "Voir https://exemple.fr/a%20b et le code 12%A.",
        "Le 1er janvier, puis le 2e trimestre.",
        "Un loyer de 1500 € par mois.",
    ],
)
def test_ce_qui_n_est_pas_une_unite_ni_un_millier_ne_bouge_pas(texte: str) -> None:
    """Contre-épreuve : un mot qui commence par « g », une majuscule, deux
    nombres voisins, une adresse encodée, un ordinal."""
    attendu = texte.replace("1500 €", f"1500{NB}€")
    assert reparer_texte(texte) == attendu


def test_le_word_pose_l_insecable_entre_deux_morceaux_colles() -> None:
    """Le chiffre et l'unité tombent souvent dans deux morceaux : « 8 » | « % »."""
    from docx import Document as DocumentWord

    from generation.rendu_word.depuis_json import poser_les_insecables

    document = DocumentWord()
    paragraphe = document.add_paragraph()
    paragraphe.add_run("une commission de 8")
    paragraphe.add_run("% et un jeton de 2g, soit 16 000")
    paragraphe.add_run(" € HT")
    document.sections[0].footer.paragraphs[0].text = "dont 12%"

    assert poser_les_insecables(document) == 5
    assert document.paragraphs[0].text == (
        f"une commission de 8{NB}% et un jeton de 2{NB}g, soit 16{NB}000{NB}€ HT"
    )
    assert document.sections[0].footer.paragraphs[0].text == f"dont 12{NB}%"
    assert poser_les_insecables(document) == 0, "idempotente"

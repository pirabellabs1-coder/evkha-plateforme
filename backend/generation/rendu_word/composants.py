"""Bibliothèque des composants du livrable (lot 0).

Chaque composant est une fonction testable indépendamment. Le générateur ne
fait qu'appeler ces fonctions dans l'ordre décrit par le JSON de l'étude.

Toutes les formes sont celles relevées dans `references/joalie_2026.docx` :

- bandeau de chapitre : tableau 1×1, fond prune               — 22 occurrences
- encadré étiqueté    : tableau 1×2, libellé prune + corps crème — 39
- grille de chiffres  : tableau 1×3, crème / rose / crème      —  4
- tableau de données  : en-tête prune, corps crème
- graphique           : image PNG matplotlib, pleine largeur   — 10
- couverture          : rectangle pleine page ancré derrière le texte

Pièges du lot 0, traités ici et nulle part ailleurs : largeurs posées en DXA
sur le tableau ET sur chaque cellule ; remplissage `clear` (`solid` rend en
noir) ; aucune puce en dur.
"""
from __future__ import annotations

import io
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from docx.document import Document as DocumentWord
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn
from docx.shared import Emu, Pt, RGBColor
from docx.table import Table, _Cell
from docx.text.run import Run

# Le formateur vit a cote des unites qu'il traduit, jamais ici : la ligne du
# socle injectee dans le prompt en a besoin AUSSI, et deux ecritures auraient
# diverge (regle 5, comme pour `montant_lisible`).
from generation.socle.schema import pourcentage_lisible

from .gabarit import (
    STYLE_BANDEAU,
    STYLE_CHIFFRE_LIBELLE,
    STYLE_CHIFFRE_VALEUR,
    STYLE_CORPS,
    STYLE_ENCADRE_CORPS,
    STYLE_ENCADRE_TITRE,
    STYLE_LEGENDE,
    STYLE_SECTION,
    STYLE_SOURCE,
    STYLE_SOUS_TITRE,
    STYLE_TABLEAU_CELLULE,
    STYLE_TABLEAU_ENTETE,
    STYLE_TITRE_DOCUMENT,
)
from .logo import taille_dans_un_carre
from .palette import Palette, texte_lisible_sur, vers_rvb

#: Police de chaque style. La référence pose la police sur les RUNS et pas
#: seulement sur les styles : sans cela, Word peut substituer une fonte.
_POLICE_PAR_STYLE = {
    STYLE_TITRE_DOCUMENT: "Georgia",
    STYLE_BANDEAU: "Georgia",
    STYLE_CHIFFRE_VALEUR: "Georgia",
}
POLICE_CORPS = "Aptos"


def _poser_police(run: Run, style: str) -> None:
    run.font.name = _POLICE_PAR_STYLE.get(style, POLICE_CORPS)

#: Largeur utile en twips : A4 (11906) moins les marges (2 × 1134).
LARGEUR_UTILE_DXA = 9638
LARGEUR_UTILE_EMU = Emu(int(LARGEUR_UTILE_DXA / 1440 * 914400))
#: Le logo du client tient dans un carré de 5 cm, centré, proportions gardées,
#: rien coupé (cliente, 30/09/2026). 1 cm = 360 000 EMU.
COTE_LOGO_EMU = 5 * 360_000

#: A4 en points, pour les formes pleine page de la couverture.
PAGE_LARGEUR_PT = 595.3
PAGE_HAUTEUR_PT = 841.9


# ── Utilitaires bas niveau ───────────────────────────────────────────────────


def _rgb(couleur: str) -> RGBColor:
    r, v, b = vers_rvb(couleur)
    return RGBColor(r, v, b)


def fond_cellule(cellule: _Cell, couleur: str) -> None:
    """Aplat de couleur. `clear` et jamais `solid` : `solid` rend en noir."""
    proprietes = cellule._tc.get_or_add_tcPr()
    proprietes.append(
        proprietes.makeelement(
            qn("w:shd"),
            {
                qn("w:val"): "clear",
                qn("w:color"): "auto",
                qn("w:fill"): couleur.lstrip("#"),
            },
        )
    )


def _bordures(table: Table, couleur: str | None, epaisseur: int = 4) -> None:
    proprietes = table._tbl.tblPr
    bordures = proprietes.makeelement(qn("w:tblBorders"), {})
    for cote in ("top", "left", "bottom", "right", "insideH", "insideV"):
        if couleur is None:
            attributs = {qn("w:val"): "none", qn("w:sz"): "0"}
        else:
            attributs = {
                qn("w:val"): "single",
                qn("w:sz"): str(epaisseur),
                qn("w:color"): couleur.lstrip("#"),
            }
        bordures.append(bordures.makeelement(qn(f"w:{cote}"), attributs))
    proprietes.append(bordures)


def marges_cellules(
    table: Table, haut: int = 80, cote: int = 120, *, remplacer: bool = False
) -> None:
    """Marges intérieures, en twips.

    `remplacer` retire d'abord les marges déjà posées par `_table`. Le tableau
    de données en a besoin : ses largeurs sont calculées sur SES marges, et
    deux `w:tblCellMar` laissent le lecteur choisir. Les autres composants
    gardent leur rendu actuel — les changer sans mesure déplacerait leurs
    libellés (relecture du 30/10/2026).
    """
    proprietes = table._tbl.tblPr
    if remplacer:
        for existant in proprietes.findall(qn("w:tblCellMar")):
            proprietes.remove(existant)
    marges = proprietes.makeelement(qn("w:tblCellMar"), {})
    for nom, valeur in (("top", haut), ("bottom", haut), ("left", cote), ("right", cote)):
        marges.append(
            marges.makeelement(
                qn(f"w:{nom}"), {qn("w:w"): str(valeur), qn("w:type"): "dxa"}
            )
        )
    proprietes.append(marges)


def _largeur_table(table: Table, dxa: int) -> None:
    """Largeur en DXA sur le TABLEAU. Les pourcentages cassent le rendu."""
    proprietes = table._tbl.tblPr
    for existant in proprietes.findall(qn("w:tblW")):
        proprietes.remove(existant)
    proprietes.append(
        proprietes.makeelement(qn("w:tblW"), {qn("w:w"): str(dxa), qn("w:type"): "dxa"})
    )
    table.autofit = False


def _largeur_cellule(cellule: _Cell, dxa: int) -> None:
    """Largeur en DXA sur la CELLULE. Indispensable en plus de celle du tableau."""
    proprietes = cellule._tc.get_or_add_tcPr()
    for existant in proprietes.findall(qn("w:tcW")):
        proprietes.remove(existant)
    proprietes.append(
        proprietes.makeelement(qn("w:tcW"), {qn("w:w"): str(dxa), qn("w:type"): "dxa"})
    )


def ne_pas_fractionner(table: Table, *, entete_repetee: bool = False) -> None:
    """Interdit à une LIGNE de se couper entre deux pages.

    Word fractionne une ligne par défaut : une cellule de trois lignes de texte
    commencée en bas de page laisse sa première ligne seule, le reste passant à
    la page suivante. Sur un document de tableaux, c'est la principale source
    de pages à moitié vides — mesuré ici : 24 pages sous trente mots sur 67.

    `entete_repetee` redonne l'en-tête en haut de chaque page quand un tableau
    long finit quand même par s'étendre. Sans lui, le lecteur voit des colonnes
    sans savoir ce qu'elles portent.
    """
    for index, ligne in enumerate(table.rows):
        proprietes = ligne._tr.get_or_add_trPr()
        proprietes.append(OxmlElement("w:cantSplit"))
        if entete_repetee and index == 0:
            proprietes.append(OxmlElement("w:tblHeader"))


def garder_avec_la_suite(paragraphe: Any) -> None:
    """Attache un paragraphe à ce qui le suit.

    Un sous-titre seul en bas de page, son contenu à la page suivante : c'est
    l'autre moitié des pages creuses. `keep_with_next` déplace le titre avec
    son bloc au lieu de laisser la coupure les séparer.
    """
    paragraphe.paragraph_format.keep_with_next = True
    paragraphe.paragraph_format.keep_together = True


def _grille(table: Table, largeurs: Sequence[int]) -> None:
    """Largeurs de la GRILLE (`w:gridCol`), les mêmes que celles des cellules.

    `add_table` pose une grille à parts égales. Word lit les cellules,
    LibreOffice — qui fabrique le PDF livré — lit la grille : jusqu'au
    30/10/2026, le PDF montrait donc des colonnes égales quel que soit leur
    contenu, et le correctif « tableaux trop étroits » du 09/08 n'y avait
    jamais eu d'effet. Relevé par la cliente le 29/10 : « des troncatures au
    niveau de certains tableaux » — neuf colonnes de 2,1 cm, mots coupés en
    deux (« recommandati-ons »).
    """
    for colonne, largeur in zip(
        table._tbl.tblGrid.findall(qn("w:gridCol")), largeurs, strict=True
    ):
        colonne.set(qn("w:w"), str(largeur))


def _table(
    document: DocumentWord, lignes: int, colonnes: int, largeurs: Sequence[int]
) -> Table:
    table = document.add_table(rows=lignes, cols=colonnes)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    _largeur_table(table, sum(largeurs))
    _bordures(table, None)
    marges_cellules(table)
    for ligne in table.rows:
        for index, cellule in enumerate(ligne.cells):
            _largeur_cellule(cellule, largeurs[index])
    # Tous les composants passent par ici — encadrés, grilles de chiffres,
    # tableaux de données, matrices. Poser la règle à cet endroit évite de
    # l'oublier sur l'un d'eux (règle 4 : viser la classe, pas les cas connus).
    ne_pas_fractionner(table)
    return table  # type: ignore[no-any-return]


def _ecrire(
    cellule: _Cell,
    texte: str,
    style: str,
    couleur: str | None = None,
    gras: bool | None = None,
    premier: bool = True,
    taille: float | None = None,
) -> None:
    paragraphe = cellule.paragraphs[0] if premier else cellule.add_paragraph()
    paragraphe.style = style
    run = paragraphe.add_run(texte)
    _poser_police(run, style)
    if couleur:
        run.font.color.rgb = _rgb(couleur)
    if gras is not None:
        run.font.bold = gras
    if taille is not None:
        run.font.size = Pt(taille)


def saut_de_page(document: DocumentWord) -> None:
    """Saut explicite. La référence en compte 30 : le flux automatique ne suffit pas.

    ## Une page blanche, mesurée (30/09/2026)

    Business plan ÉCLORE `28a257bf` : une page BLANCHE entre deux chapitres.
    L'encadré qui clôt le premier finissait au ras du bas de sa page. Le saut
    était un CARACTÈRE (`WD_BREAK.PAGE`) dans un paragraphe à lui : ce
    paragraphe ne tenait plus sur la page, il est parti en haut de la
    suivante — et son saut en a ouvert une troisième. Reproduit au rendu
    LibreOffice : avec 51 lignes avant le saut, une page blanche ; aucune
    avec `page_break_before`.

    Le saut vit désormais SUR le paragraphe (`page_break_before`) : un
    paragraphe qui commence déjà une page n'en ouvre pas une seconde. La
    quatrième de couverture faisait déjà ainsi (`quatrieme_couverture`).
    """
    document.add_paragraph().paragraph_format.page_break_before = True


# ── 1 et 7. Couverture et quatrième de couverture ────────────────────────────


def _fond_pleine_page(
    document: DocumentWord, couleur: str, *, motifs: tuple[str, ...] = ()
) -> Any:
    """Rectangle pleine page ancré DERRIÈRE le texte, comme dans la référence.

    Rend le paragraphe qui porte la forme : la quatrième de couverture y pose
    son saut de page. `motifs` : des formes posées par-dessus le fond, toujours
    derrière le texte (voir `_motifs_de_couverture`).

    UNE forme par `w:pict`, chacune dans son propre morceau de texte. Le
    31/10/2026, les trois cercles partageaient le `w:pict` du fond : Word les
    affichait, mais LibreOffice — qui fabrique le PDF envoyé — n'en gardait
    que la dernière et PERDAIT le fond pleine page. La couverture de l'étude
    `bb4cc515` est sortie blanche, sous-titre crème illisible (règle 3 : juger
    sur ce que le lecteur reçoit, le PDF).
    """
    paragraphe = document.add_paragraph()
    run = paragraphe.add_run()
    xml = (
        '<w:pict xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:v="urn:schemas-microsoft-com:vml">'
        f'<v:rect style="position:absolute;margin-left:0;margin-top:0;'
        f"width:{PAGE_LARGEUR_PT}pt;height:{PAGE_HAUTEUR_PT}pt;z-index:-251658752;"
        "mso-position-horizontal:left;mso-position-horizontal-relative:page;"
        'mso-position-vertical:top;mso-position-vertical-relative:page" '
        f'fillcolor="{couleur}" stroked="f"/></w:pict>'
    )
    run._r.append(parse_xml(xml))
    for motif in motifs:
        paragraphe.add_run()._r.append(parse_xml(
            '<w:pict xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            f'xmlns:v="urn:schemas-microsoft-com:vml">{motif}</w:pict>'
        ))
    return paragraphe


def _ovale(
    gauche: float, haut: float, diametre: float, *, z: int,
    remplissage: str = "", trait: str = "", epaisseur: float = 0, opacite: float = 1.0,
) -> str:
    """Un cercle VML positionné sur la PAGE, en points."""
    style = (
        f"position:absolute;margin-left:{gauche:.0f}pt;margin-top:{haut:.0f}pt;"
        f"width:{diametre:.0f}pt;height:{diametre:.0f}pt;z-index:{z};"
        # Le repère est la PAGE, mais sans `mso-position-horizontal:left` :
        # cet alignement l'emporte sur `margin-left`, et Word posait alors les
        # trois cercles dans le coin haut gauche, sous le titre (aperçu du
        # 31/10/2026).
        "mso-position-horizontal-relative:page;"
        "mso-position-vertical-relative:page"
    )
    attributs = [f'style="{style}"']
    enfants = []
    if remplissage:
        attributs.append(f'fillcolor="{remplissage}"')
        enfants.append(f'<v:fill opacity="{opacite:.2f}"/>')
    else:
        attributs.append('filled="f"')
    if trait:
        attributs.append(f'strokecolor="{trait}" strokeweight="{epaisseur:.1f}pt"')
        enfants.append(f'<v:stroke opacity="{opacite:.2f}"/>')
    else:
        attributs.append('stroked="f"')
    return f"<v:oval {' '.join(attributs)}>{''.join(enfants)}</v:oval>"


def _motifs_de_couverture(palette: Palette) -> tuple[str, ...]:
    """Deux ou trois cercles discrets, en partie hors de la page.

    Evangéline, 29/10/2026, sur la couverture qu'elle a refaite pour la
    boutique : « si vous pouvez mettre juste un ou deux motifs, même en
    dessin, que ce n'est pas une photo […] c'est un peu plus vivant ».

    Des FORMES, pas une image : elles prennent les couleurs de la palette du
    client et suivent donc sa marque. Elles sont dans les coins, loin du titre
    centré, et derrière le texte — jamais sur ce qu'on lit.
    """
    z = -251658751  # au-dessus du fond, sous le texte
    return (
        # Grand disque en haut à droite, débordant de la page.
        _ovale(PAGE_LARGEUR_PT - 190, -110, 300, z=z,
               remplissage=palette.secondaire, opacite=0.35),
        # Anneau en bas à gauche.
        _ovale(-70, PAGE_HAUTEUR_PT - 170, 230, z=z,
               trait=palette.texte_sur_primaire, epaisseur=2.5, opacite=0.45),
        # Petit disque d'accent, près de l'anneau.
        _ovale(120, PAGE_HAUTEUR_PT - 120, 34, z=z,
               remplissage=palette.secondaire, opacite=0.8),
    )


def _filet_horizontal(document: DocumentWord, couleur: str, largeur_emu: int = 3_000_000) -> None:
    """Insere un filet horizontal centre, de couleur donnee."""
    p = document.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    pPr = p._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), couleur.lstrip("#"))
    pBdr.append(bottom)
    pPr.append(pBdr)
    pFmt = p.paragraph_format
    left_indent = int((LARGEUR_UTILE_EMU - largeur_emu) / 2)
    if left_indent > 0:
        pFmt.left_indent = Emu(left_indent)
        pFmt.right_indent = Emu(left_indent)


def couverture(
    document: DocumentWord,
    palette: Palette,
    *,
    titre: str,
    sous_titre: str = "",
    client: str = "",
    mention: str = "Document confidentiel",
    logo: bytes | None = None,
    date: str = "",
) -> None:
    _fond_pleine_page(document, palette.primaire, motifs=_motifs_de_couverture(palette))

    for _ in range(3):
        document.add_paragraph()

    if logo:
        p = document.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        largeur, hauteur = taille_dans_un_carre(logo, COTE_LOGO_EMU)
        p.add_run().add_picture(io.BytesIO(logo), width=Emu(largeur), height=Emu(hauteur))
        document.add_paragraph()

    p = document.add_paragraph(style=STYLE_TITRE_DOCUMENT)
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(titre.upper())
    _poser_police(run, STYLE_TITRE_DOCUMENT)
    run.font.color.rgb = _rgb(palette.texte_sur_primaire)
    run.font.size = Pt(28)

    _filet_horizontal(document, palette.texte_sur_primaire)

    if sous_titre:
        p = document.add_paragraph(style=STYLE_SOUS_TITRE)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(sous_titre)
        run.font.name = POLICE_CORPS
        run.font.color.rgb = _rgb(palette.rose_grise)
        run.font.size = Pt(14)

    for _ in range(4):
        document.add_paragraph()

    if client:
        _filet_horizontal(document, palette.rose_grise)
        document.add_paragraph()
        p = document.add_paragraph(style=STYLE_SOUS_TITRE)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run("Préparé pour")
        run.font.name = POLICE_CORPS
        run.font.color.rgb = _rgb(palette.rose_grise)
        run.font.size = Pt(11)
        p = document.add_paragraph(style=STYLE_SOUS_TITRE)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(client)
        run.font.name = POLICE_CORPS
        run.font.color.rgb = _rgb(palette.texte_sur_primaire)
        run.font.size = Pt(16)
        run.bold = True

    if date:
        document.add_paragraph()
        p = document.add_paragraph(style=STYLE_LEGENDE)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(date)
        run.font.name = POLICE_CORPS
        run.font.color.rgb = _rgb(palette.rose_grise)
        run.font.size = Pt(11)

    for _ in range(3):
        document.add_paragraph()

    p = document.add_paragraph(style=STYLE_LEGENDE)
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(mention)
    run.font.name = POLICE_CORPS
    run.font.color.rgb = _rgb(palette.rose_grise)
    run.font.size = Pt(9)

    saut_de_page(document)


def _est_vide(element: Any) -> bool:
    """Un paragraphe sans texte, sans image, sans saut : une ligne blanche."""
    if element.tag != qn("w:p"):
        return False
    if "".join(element.itertext()).strip():
        return False
    # Un saut de page vit sur le paragraphe (`saut_de_page`) : ce paragraphe
    # sans texte n'est pas une ligne blanche.
    return not any(
        enfant.tag in (qn("w:drawing"), qn("w:pict"), qn("w:br"), qn("w:pageBreakBefore"))
        for enfant in element.iter()
    )


def retirer_les_lignes_blanches_finales(document: DocumentWord) -> int:
    """Retire les paragraphes vides qui terminent le corps ; rend leur nombre.

    Chaque tableau est suivi d'un paragraphe vide d'espacement. Après le
    DERNIER tableau du document — celui de l'annexe des chiffres —, ce
    paragraphe tombait en haut d'une nouvelle page dès que le tableau
    remplissait la sienne, et le saut de la quatrième de couverture venait
    après lui : une page blanche (29/09/2026, business plan ÉCLORE, § 3.15 du
    diagnostic).
    """
    retires = 0
    while (dernier := _dernier_element(document)) is not None and _est_vide(dernier):
        dernier.getparent().remove(dernier)
        retires += 1
    return retires


def clore_le_corps(document: DocumentWord) -> None:
    """Termine un document qui s'arrête sur un tableau, sans risquer une page.

    Word exige un paragraphe après un tableau final ; il l'ajoute lui-même,
    en taille normale, et ce paragraphe peut à lui seul ouvrir une page. On en
    pose un d'un point, sans espacement : il tient sous n'importe quel tableau.
    """
    dernier = _dernier_element(document)
    if dernier is None or dernier.tag != qn("w:tbl"):
        return
    p = document.add_paragraph()
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = 1.0
    p.add_run().font.size = Pt(1)


def quatrieme_couverture(
    document: DocumentWord,
    palette: Palette,
    *,
    mentions: Sequence[str],
    nom: str = "",
    ligne_document: str = "",
    logo: bytes | None = None,
) -> bool:
    """La dernière page, ou rien. Rend vrai si elle a été produite.

    ## Le défaut, mesuré

    29/09/2026, business plan ÉCLORE, page 107 : un aplat de couleur, douze
    lignes vides, puis deux mentions en corps 8 — la page se lisait VIDE. Pour
    un business plan, `mention_legale` n'est jamais fournie : il ne restait que
    le nom et la confidentialité, en petit, au bas d'une page pleine.

    ## Ce qu'elle porte désormais

    Le nom EN TITRE, le document et sa date, puis les mentions. Sans rien de
    tout cela, la page n'est pas produite. Décider qu'une page qui ne porterait
    que la confidentialité — déjà au pied de chaque page — ne vaut pas d'être
    imprimée revient à l'appelant, qui sait ce que ses mentions veulent dire
    (`depuis_json.rendre_etude`).

    ## Pas de paragraphe de saut

    Le saut de page vit sur le premier paragraphe de la page
    (`page_break_before`), plus dans un paragraphe à lui : un paragraphe de saut
    qui tombe en haut d'une page en ouvre une seconde.
    """
    if not nom.strip() and not logo and not any(m.strip() for m in mentions):
        return False

    retirer_les_lignes_blanches_finales(document)
    fond = _fond_pleine_page(document, palette.primaire)
    fond.paragraph_format.page_break_before = True

    # Douze, comme relevé sur la référence. J'ai un temps ramené ce nombre à
    # huit en croyant que la quatrième de couverture débordait sur une page
    # vide. Elle ne débordait pas : ma mesure écartait toute ligne contenant
    # « confidentiel », pour retirer le pied de page — et effaçait donc le
    # contenu même de cette page, qui n'est fait que de ces mentions. La page
    # comptée vide était la quatrième de couverture faisant son travail.
    for _ in range(12):
        document.add_paragraph()

    if logo:
        p = document.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        largeur, hauteur = taille_dans_un_carre(logo, COTE_LOGO_EMU)
        p.add_run().add_picture(io.BytesIO(logo), width=Emu(largeur), height=Emu(hauteur))

    if nom.strip():
        p = document.add_paragraph(style=STYLE_TITRE_DOCUMENT)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(nom.strip())
        _poser_police(run, STYLE_TITRE_DOCUMENT)
        run.font.color.rgb = _rgb(palette.texte_sur_primaire)
        run.font.size = Pt(22)
        _filet_horizontal(document, palette.rose_grise)

    if ligne_document.strip():
        p = document.add_paragraph(style=STYLE_SOUS_TITRE)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(ligne_document.strip())
        run.font.name = POLICE_CORPS
        run.font.color.rgb = _rgb(palette.rose_grise)
        run.font.size = Pt(12)

    for mention in mentions:
        p = document.add_paragraph(style=STYLE_LEGENDE)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(mention)
        run.font.name = POLICE_CORPS
        run.font.color.rgb = _rgb(palette.rose_grise)
    return True


# ── 2. Bandeau de chapitre ───────────────────────────────────────────────────


def marqueur_de_chapitre(numero: int) -> str:
    """Texte exact du bandeau qui ouvre un chapitre dans le `.docx`.

    Exporté, et c'est tout l'objet de cette fonction : la passe de vérification
    cherche ce marqueur dans le document livré pour dire si un chapitre est
    présent. Elle en portait sa PROPRE version, « Chapitre 01 » en casse mixte,
    quand le rendu écrit « CHAPITRE 01 » en capitales. La comparaison est
    sensible à la casse : le contrôle déclarait donc les vingt-trois chapitres
    ABSENTS d'un document qui les contient tous, en bloquant.

    Mesuré sur la fixture complète : 604 Ko, 128 tableaux, les vingt-trois
    bandeaux présents, et « Chapitre(s) absent(s) du livrable : [0, 1, ..., 22] ».
    Aucune étude de marché ne pouvait partir, et le motif était introuvable
    dans le document par qui l'ouvrait — c'est la règle 2 mot pour mot.

    Deux modules qui décrivent le même texte finissent toujours par diverger
    (règle 5). Il n'y en a plus qu'un : celui qui l'écrit.
    """
    return f"CHAPITRE {numero:02d}"


#: Le marqueur du bandeau d'une ANNEXE, à la place de « CHAPITRE 22 ».
#:
#: Décision D9 du 29/09/2026 : l'annexe « D'où viennent les chiffres de cette
#: étude » était numérotée comme un chapitre, et le business plan ÉCLORE
#: montrait 22 chapitres numérotés quand l'offre en annonce 21 — le même +1 sur
#: les quatre livrables. Exporté pour la même raison que `marqueur_de_chapitre` :
#: la lecture du document livré (`verification.lecture`) le reconnaît, et deux
#: modules qui décrivent le même texte finissent par diverger (règle 5).
MARQUEUR_ANNEXE = "ANNEXE"


def marqueur_d_annexe() -> str:
    """Texte exact du bandeau qui ouvre une annexe : aucun numéro."""
    return MARQUEUR_ANNEXE


def bandeau_chapitre(
    document: DocumentWord, palette: Palette, numero: int, titre: str, accroche: str = ""
) -> None:
    """Tableau 1×1 pleine largeur, fond prune, texte blanc en capitales."""
    _bandeau(document, palette, marqueur_de_chapitre(numero), titre, accroche)


def bandeau_annexe(
    document: DocumentWord, palette: Palette, titre: str, accroche: str = ""
) -> None:
    """Le même bandeau, marqué « ANNEXE » : une annexe n'est pas un chapitre."""
    _bandeau(document, palette, marqueur_d_annexe(), titre, accroche)


def _bandeau(
    document: DocumentWord, palette: Palette, marqueur: str, titre: str, accroche: str
) -> None:
    table = _table(document, 1, 1, [LARGEUR_UTILE_DXA])
    marges_cellules(table, haut=280, cote=280)
    cellule = table.rows[0].cells[0]
    fond_cellule(cellule, palette.fond_bandeau)

    _ecrire(cellule, marqueur, STYLE_ENCADRE_TITRE, couleur=palette.rose_grise)
    _ecrire(
        cellule, titre.upper(), STYLE_BANDEAU,
        couleur=palette.texte_sur_primaire, premier=False,
    )
    if accroche:
        _ecrire(
            cellule, accroche, STYLE_ENCADRE_CORPS,
            couleur=palette.rose_grise, premier=False,
        )
    document.add_paragraph()


# ── 3. Encadré étiqueté ──────────────────────────────────────────────────────


def encadre(
    document: DocumentWord,
    palette: Palette,
    libelle: str,
    lignes: Sequence[str],
    *,
    verdict: bool = False,
) -> None:
    """Tableau 1×2 : étiquette prune étroite à gauche, corps crème à droite."""
    largeur_libelle = 1800
    table = _table(document, 1, 2, [largeur_libelle, LARGEUR_UTILE_DXA - largeur_libelle])
    marges_cellules(table, haut=180, cote=200)

    etiquette = table.rows[0].cells[0]
    fond_cellule(etiquette, palette.fond_bandeau)
    _ecrire(
        etiquette, libelle.upper(), STYLE_ENCADRE_TITRE,
        couleur=palette.texte_sur_primaire,
    )

    corps = table.rows[0].cells[1]
    fond_cellule(corps, palette.fond_clair_alt if verdict else palette.fond_clair)
    for index, ligne in enumerate(lignes):
        _ecrire(
            corps, ligne, STYLE_ENCADRE_CORPS,
            couleur=palette.prune_fonce, premier=index == 0,
        )
    document.add_paragraph()


# ── 4. Grille de chiffres clés ───────────────────────────────────────────────


def grille_chiffres(
    document: DocumentWord, palette: Palette, chiffres: Sequence[tuple[str, str, str]]
) -> None:
    """Tableau 1×3 par rangée, alternance crème / rose pâle / crème."""
    fonds = (palette.fond_clair, palette.rose_pale, palette.fond_clair)
    largeur = LARGEUR_UTILE_DXA // 3

    for depart in range(0, len(chiffres), 3):
        tranche = list(chiffres[depart : depart + 3])
        table = _table(document, 1, 3, [largeur] * 3)
        marges_cellules(table, haut=200, cote=160)
        for index in range(3):
            cellule = table.rows[0].cells[index]
            if index >= len(tranche):
                fond_cellule(cellule, "#FFFFFF")
                continue
            valeur, libelle, source = tranche[index]
            fond_cellule(cellule, fonds[index])
            _ecrire(cellule, valeur, STYLE_CHIFFRE_VALEUR, couleur=palette.primaire)
            _ecrire(
                cellule, libelle, STYLE_CHIFFRE_LIBELLE,
                couleur=palette.prune_fonce, premier=False,
            )
            # « Source : … », jamais le libellé seul : sous un chiffre clé, un
            # libellé nu ne se lisait pas comme une source (29/09/2026,
            # business plan ÉCLORE). Et rien du tout quand l'attribution ne
            # nomme aucune source : `libelle_de_source` rend alors une chaîne
            # vide, qu'il ne faut pas écrire — elle ajouterait une ligne vide
            # sous le chiffre.
            if source and (libelle_source := libelle_de_source(source)):
                _ecrire(
                    cellule, libelle_source, STYLE_CHIFFRE_LIBELLE,
                    couleur=palette.texte_legende, premier=False,
                )
        document.add_paragraph()


# ── 5. Tableau de données ────────────────────────────────────────────────────


#: Part minimale et maximale d'une colonne, en fraction de la largeur utile.
#:
#: Le plancher empêche qu'une colonne « Oui / Non » soit réduite à un filet
#: illisible ; le plafond empêche qu'une colonne de commentaire mange tout et
#: écrase les autres. Entre les deux, la place suit le contenu.
_PART_MIN = 0.07
_PART_MAX = 0.34


def _largeurs(
    entetes: Sequence[str],
    lignes: Sequence[Sequence[str]],
    colonnes: int,
    forme: FormeDeTableau | None = None,
) -> list[int]:
    """Largeur de chaque colonne, PROPORTIONNELLE à ce qu'elle porte.

    ## Le défaut corrigé

    La largeur était `LARGEUR_UTILE_DXA // colonnes` : parts strictement
    égales. Un tableau à neuf colonnes — le modèle de référence en porte un au
    chapitre 19 — donnait donc neuf colonnes d'un neuvième, quelle que soit leur
    matière. Une colonne « Priorité » contenant « Haute » recevait autant de
    place qu'une colonne « Recommandation » de deux lignes, qui se retrouvait
    coupée en accordéon.

    Signalé par la cliente le 09/08/2026 : « problème de tableaux trop étroits,
    pages 10-11 ».

    ## La règle

    Le poids d'une colonne est la longueur de son texte le plus long — en-tête
    compris, car un en-tête long élargit la colonne autant qu'une cellule. On
    borne ensuite chaque part entre un plancher et un plafond, puis on
    renormalise pour que la somme fasse exactement la largeur utile : sans cette
    dernière étape, les bornes feraient déborder ou rétrécir le tableau.

    ## Aucun mot coupé (30/10/2026)

    La proportion seule laissait une colonne « Priorité » à 1,1 cm, plus
    étroite que le mot « Priorité » : le moteur le coupait lettre à lettre.
    Chaque colonne est désormais relevée au moins à son mot le plus long
    (`_planchers`), en prenant la place sur les colonnes qui en ont de trop.
    """
    textes: list[int] = []
    for index in range(colonnes):
        candidats = [len(entetes[index]) if index < len(entetes) else 0]
        candidats += [
            len(ligne[index]) for ligne in lignes if index < len(ligne)
        ]
        # Une colonne vide vaut 1 et non 0 : à zéro partout, la division qui
        # suit n'aurait pas de sens.
        textes.append(max(max(candidats, default=1), 1))

    total = sum(textes)
    parts = [
        min(max(poids / total, _PART_MIN), _PART_MAX) for poids in textes
    ]
    somme = sum(parts)
    largeurs = [max(int(LARGEUR_UTILE_DXA * part / somme), 1) for part in parts]
    return _relever_aux_planchers(
        largeurs,
        _planchers(entetes, lignes, colonnes, forme or FORME_TABLEAU_CONFORTABLE),
    )


# ── 5 bis. Aucun mot coupé ───────────────────────────────────────────────────

@dataclass(frozen=True)
class FormeDeTableau:
    """Corps du texte (pt) et marge intérieure gauche ET droite (DXA).

    La même forme pose le texte, les marges, et entre dans le calcul des
    planchers : deux écritures auraient divergé (règle 5).
    """

    taille: float
    marge: int


#: Du plus confortable au plus serré. Les marges passent avant le dernier
#: demi-point : sur neuf colonnes, 2 × 140 DXA de marge par colonne prennent
#: le quart de la page, plus qu'un corps de 7 pt n'en rend.
_FORMES_TABLEAU = (
    FormeDeTableau(9.0, 140),
    FormeDeTableau(8.5, 140),
    FormeDeTableau(8.0, 140),
    FormeDeTableau(8.0, 80),
    FormeDeTableau(7.5, 80),
    FormeDeTableau(7.0, 80),
    FormeDeTableau(7.0, 50),
)
FORME_TABLEAU_CONFORTABLE = _FORMES_TABLEAU[0]

#: Jeu ajouté au mot le plus long : approche et crénage du moteur de rendu.
_JEU_DXA = 60

_POLICES_DE_MESURE: dict[bool, Any] = {}


def _police_de_mesure(gras: bool) -> Any:
    """DejaVu Serif, livrée avec matplotlib : la police du PDF livré.

    Le gabarit demande Aptos, absente du serveur ; LibreOffice la remplace par
    DejaVu Serif (constaté dans le PDF de `99a142b0`), plus large. Mesurer
    avec elle est donc le cas le plus défavorable : ce qui tient en DejaVu
    tient aussi en Aptos sous Word.
    """
    if gras not in _POLICES_DE_MESURE:
        from pathlib import Path  # noqa: PLC0415

        import matplotlib  # noqa: PLC0415
        from matplotlib.ft2font import FT2Font  # noqa: PLC0415

        nom = "DejaVuSerif-Bold.ttf" if gras else "DejaVuSerif.ttf"
        _POLICES_DE_MESURE[gras] = FT2Font(
            str(Path(matplotlib.get_data_path()) / "fonts" / "ttf" / nom)
        )
    return _POLICES_DE_MESURE[gras]


_VERROU_DE_MESURE = threading.Lock()

#: Résolution de mesure. À 72 ppp, FreeType arrondit chaque glyphe au point
#: entier : jusqu'à 11 % d'écart, dans les deux sens (relecture du 30/10).
_PPP_DE_MESURE = 7200


@lru_cache(maxsize=4096)
def _largeur_du_mot(mot: str, gras: bool, taille: float) -> int:
    """Largeur imprimée d'un mot, en DXA (1 pt = 20 DXA)."""
    with _VERROU_DE_MESURE:  # une police partagée change d'état à chaque mesure
        police = _police_de_mesure(gras)
        police.set_size(taille, _PPP_DE_MESURE)
        police.set_text(mot)
        largeur = police.get_width_height()[0]
    return int(largeur / 64 * 72 / _PPP_DE_MESURE * 20)


#: Où le moteur peut passer à la ligne sans couper de mot : les espaces
#: SÉCABLES — jamais l'insécable d'un montant, « 1 250 000 € » est un seul
#: bloc — et juste après un trait d'union ou une barre oblique qui ne précède
#: pas un chiffre (« 2026-2030 » ne se coupe pas). C'est ainsi que les
#: adresses web des tableaux de sources se replient proprement (PDF de
#: `99a142b0`, chapitre 21).
_COUPURES_PERMISES = re.compile(r"[ \t\r\n]+|(?<=[-/])(?!\d)")


def _plus_long_mot(texte: str, gras: bool, taille: float) -> int:
    return max(
        (
            _largeur_du_mot(mot, gras, taille)
            for mot in _COUPURES_PERMISES.split(texte)
            if mot
        ),
        default=0,
    )


def _planchers(
    entetes: Sequence[str],
    lignes: Sequence[Sequence[str]],
    colonnes: int,
    forme: FormeDeTableau,
) -> list[int]:
    """Largeur sous laquelle une colonne coupe un mot en deux.

    Le moteur de rendu ne coupe pas un mot qui tient : il ne le coupe, lettre
    à lettre, que lorsque la colonne est plus étroite que lui. Le plancher est
    donc le mot le plus long de la colonne — en-tête en gras compris — plus
    les deux marges intérieures.
    """
    planchers = []
    for index in range(colonnes):
        mot = _plus_long_mot(
            entetes[index] if index < len(entetes) else "", True, forme.taille
        )
        for ligne in lignes:
            if index < len(ligne):
                mot = max(mot, _plus_long_mot(ligne[index], False, forme.taille))
        # Un « mot » plus large que le plafond d'une colonne — une référence
        # sans espace, une suite de caractères — sera coupé quoi qu'on fasse :
        # le laisser réclamer davantage écraserait ses voisines pour rien.
        planchers.append(
            min(mot + 2 * forme.marge + _JEU_DXA, int(LARGEUR_UTILE_DXA * _PART_MAX))
        )
    return planchers


def _relever_aux_planchers(largeurs: list[int], planchers: list[int]) -> list[int]:
    """Porte chaque colonne à son plancher, en prenant sur celles qui ont de la marge.

    Le total reste la largeur utile. Si les planchers ne tiennent pas ensemble
    — ce que `forme_du_tableau` évite en resserrant le tableau — on les
    répartit au prorata : des mots coupés partout plutôt qu'un tableau hors de
    la page.
    """
    if sum(planchers) >= LARGEUR_UTILE_DXA:
        total = sum(planchers)
        resultat = [max(int(LARGEUR_UTILE_DXA * p / total), 1) for p in planchers]
    else:
        resultat = _prendre_sur_le_surplus(largeurs, planchers)
    # L'arrondi laisse quelques DXA de trop ou de moins. Un manque va à la
    # colonne la plus à l'aise ; un excès se retire DXA par DXA des colonnes
    # au-dessus de leur plancher, pour n'en faire passer aucune dessous.
    reste = LARGEUR_UTILE_DXA - sum(resultat)
    ordre = sorted(
        range(len(resultat)), key=lambda i: resultat[i] - planchers[i], reverse=True
    )
    if reste >= 0:
        resultat[ordre[0]] += reste
    for index in ordre:
        if reste >= 0:
            break
        retrait = min(-reste, max(resultat[index] - planchers[index], 0))
        resultat[index] -= retrait
        reste += retrait
    if reste < 0:  # planchers infaisables : la plus large paie le solde
        resultat[resultat.index(max(resultat))] += reste
    return resultat


def _prendre_sur_le_surplus(largeurs: list[int], planchers: list[int]) -> list[int]:
    resultat = list(largeurs)
    while True:
        manque = sum(
            plancher - largeur
            for largeur, plancher in zip(resultat, planchers, strict=True)
            if largeur < plancher
        )
        if manque <= 0:
            break
        resultat = [max(largeur, plancher) for largeur, plancher in zip(
            resultat, planchers, strict=True
        )]
        surplus = [
            largeur - plancher
            for largeur, plancher in zip(resultat, planchers, strict=True)
        ]
        disponible = sum(surplus)
        resultat = [
            largeur - int(manque * reste / disponible) if reste > 0 else largeur
            for largeur, reste in zip(resultat, surplus, strict=True)
        ]
    return resultat


def forme_du_tableau(
    entetes: Sequence[str], lignes: Sequence[Sequence[str]]
) -> FormeDeTableau:
    """La forme la plus confortable à laquelle aucun mot du tableau n'est coupé.

    Neuf colonnes de mots longs (« Indicateur de réussite », « recommandations »)
    ne tiennent pas toutes en 17 cm à 9 pt. Resserrer ce seul tableau garde les
    mots entiers ; en dessous de 7 pt, on ne lit plus — on s'arrête là.
    """
    for forme in _FORMES_TABLEAU:
        if _tient(entetes, lignes, forme):
            return forme
    return _FORMES_TABLEAU[-1]


def _tient(
    entetes: Sequence[str], lignes: Sequence[Sequence[str]], forme: FormeDeTableau
) -> bool:
    colonnes = max(len(entetes), 1)
    return sum(_planchers(entetes, lignes, colonnes, forme)) <= LARGEUR_UTILE_DXA


def _en_deux(
    entetes: Sequence[str], lignes: Sequence[Sequence[str]]
) -> list[tuple[list[str], list[list[str]]]]:
    """Deux tableaux qui reprennent chacun la première colonne.

    Le dernier recours, quand même la forme la plus serrée coupe des mots :
    neuf colonnes dont chacune porte un mot de dix lettres ne tiennent pas en
    17 cm (2 tableaux sur 1 226 dans le corpus du 30/10/2026). La première
    colonne nomme la ligne — sans elle, la seconde moitié ne se lit pas.
    """
    reste = list(range(1, len(entetes)))
    moitie = (len(reste) + 1) // 2
    parties = []
    for groupe in (reste[:moitie], reste[moitie:]):
        indices = [0, *groupe]
        parties.append((
            [entetes[i] for i in indices],
            [[ligne[i] if i < len(ligne) else "" for i in indices] for ligne in lignes],
        ))
    return parties


def tableau(
    document: DocumentWord,
    palette: Palette,
    entetes: Sequence[str],
    lignes: Sequence[Sequence[str]],
    source: str = "",
    titre: str = "",
) -> None:
    """En-tête prune sur texte blanc, corps crème, bordures fines.

    `titre` est une LÉGENDE posée au-dessus, attachée au tableau : c'est celui
    d'une figure imprimée en tableau (`assemblage._tableau_de_repli`). Il était
    passé comme SOURCE, et se serait lu « Source : Diagnostic de maturité »
    depuis que les sources s'annoncent (29/09/2026).
    """
    if len(entetes) > 2 and not _tient(entetes, lignes, _FORMES_TABLEAU[-1]):
        parties = _en_deux(entetes, lignes)
        for rang, (entetes_partie, lignes_partie) in enumerate(parties):
            tableau(
                document,
                palette,
                entetes_partie,
                lignes_partie,
                source=source if rang == len(parties) - 1 else "",
                # La seconde moitié se dit suite de la première ; sans titre,
                # la première colonne reprise suffit à les relier.
                titre=titre if rang == 0 or not titre else f"{titre} (suite)",
            )
        return

    if titre:
        p = document.add_paragraph(style=STYLE_LEGENDE)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(titre)
        run.font.name = POLICE_CORPS
        run.font.color.rgb = _rgb(palette.primaire)
        run.font.size = Pt(11)
        run.font.bold = True
        run.font.italic = False
        garder_avec_la_suite(p)

    colonnes = max(len(entetes), 1)
    forme = forme_du_tableau(entetes, lignes)
    taille = forme.taille
    largeurs = _largeurs(entetes, lignes, colonnes, forme)
    table = _table(document, 1 + len(lignes), colonnes, largeurs)
    # La grille seulement ici : c'est le seul composant dont les largeurs sont
    # calculées pour que chaque mot tienne. Ailleurs, aligner la grille sur des
    # largeurs fixes réduirait l'étiquette d'un encadré sous « RECOMMANDATION ».
    _grille(table, largeurs)
    _bordures(table, palette.fond_clair_alt, epaisseur=4)
    marges_cellules(table, haut=90, cote=forme.marge, remplacer=True)
    # Seul le tableau de DONNÉES a une ligne d'en-tête à redonner : les autres
    # composants passant par `_table` (encadré, grille de chiffres) n'en ont pas.
    ne_pas_fractionner(table, entete_repetee=True)

    for index, intitule in enumerate(entetes):
        cellule = table.rows[0].cells[index]
        fond_cellule(cellule, palette.fond_bandeau)
        _ecrire(
            cellule, intitule, STYLE_TABLEAU_ENTETE,
            couleur=palette.texte_sur_primaire, gras=True, taille=taille,
        )

    for numero, ligne in enumerate(lignes):
        for index in range(colonnes):
            cellule = table.rows[numero + 1].cells[index]
            fond_cellule(cellule, palette.fond_clair)
            _ecrire(
                cellule,
                ligne[index] if index < len(ligne) else "",
                STYLE_TABLEAU_CELLULE,
                couleur=palette.texte_corps,
                taille=taille,
            )

    if source:
        note_source(document, palette, source)
    else:
        document.add_paragraph()


# ── 6. Graphique ─────────────────────────────────────────────────────────────


#: Côté du carré où tient la photo du porteur : présente sans dominer la page.
COTE_PORTRAIT_EMU = int(4.5 * 360_000)


def portrait(document: DocumentWord, palette: Palette, octets: bytes) -> None:
    """La photo du porteur, centrée sous le bandeau de son chapitre
    (GramGold `e24f20dd`, 30/11/2026 — `generation.portrait`)."""
    from docx.shared import Emu  # noqa: PLC0415

    from .logo import taille_dans_un_carre  # noqa: PLC0415

    largeur, hauteur = taille_dans_un_carre(octets, COTE_PORTRAIT_EMU)
    p = document.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.add_run().add_picture(io.BytesIO(octets), width=Emu(largeur), height=Emu(hauteur))


def graphique(
    document: DocumentWord, palette: Palette, png: bytes, titre: str = "", source: str = ""
) -> None:
    """Insère un PNG matplotlib sur toute la largeur utile."""
    if titre:
        # Une LÉGENDE, pas un en-tête de tableau — et pas un titre de section
        # non plus : le titre d'une figure n'a rien à faire dans la table des
        # matières, il nomme une image, pas une partie du document.
        p = document.add_paragraph(style=STYLE_LEGENDE)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(titre)
        run.font.name = POLICE_CORPS
        run.font.color.rgb = _rgb(palette.primaire)
        run.font.size = Pt(11)
        run.font.bold = True
        run.font.italic = False
        # Un titre de graphique séparé de son image est pire qu'un sous-titre
        # orphelin : il annonce une figure absente de la page.
        garder_avec_la_suite(p)

    p = document.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.add_run().add_picture(io.BytesIO(png), width=LARGEUR_UTILE_EMU)
    if source:
        # L'image tient sa source avec elle ; sans quoi la légende part seule
        # en haut de la page suivante.
        garder_avec_la_suite(p)

    if source:
        # Sous une figure, ce champ est le COMMENTAIRE du chapitre — ce que la
        # figure apprend, ou d'où viennent ses chiffres (`Graphique.commentaire`).
        # Le préfixer « Source : » ferait d'une phrase d'analyse une source : il
        # est donc écrit tel quel, dans le même style.
        _ecrire_note(document, palette, source_lisible(source))


# ── 8. Sommaire ──────────────────────────────────────────────────────────────


def sommaire(
    document: DocumentWord, palette: Palette, entrees: Sequence[tuple[str, str, str]]
) -> None:
    """Numéro et intitulé de chaque chapitre. La référence n'emploie pas de champ TOC.

    La colonne « Page » a été RETIRÉE. Elle était rendue à chaque étude et
    restait **toujours vide** : `depuis_json.rendre_etude` passe une chaîne
    vide en troisième position, et rien nulle part ne calcule une pagination —
    elle n'existe qu'après la mise en page, que ce moteur ne fait pas.

    Une colonne intitulée « Page » sans un seul numéro n'est pas un détail de
    forme : elle annonce au lecteur une information, puis ne la donne pas. Le
    tenir pour un défaut mineur, c'est le laisser dans le document livré.

    La navigation par chapitre existe désormais pour de bon, et par le moyen
    que Word attend : les styles de titre portent un niveau de plan (voir
    `gabarit._definir`), donc le volet de navigation les liste et une table des
    matières automatique se génère en deux clics, avec ses vraies pages.

    Le troisième élément de chaque entrée est conservé dans la signature : les
    appelants le fournissent déjà, et il portera la page le jour où la
    pagination sera connue.
    """
    p = document.add_paragraph(style=STYLE_BANDEAU)
    run = p.add_run("Sommaire")
    _poser_police(run, STYLE_BANDEAU)
    run.font.color.rgb = _rgb(palette.primaire)

    tableau(
        document, palette, ["Chap.", "Intitulé"],
        [[numero, titre] for numero, titre, _page in entrees],
    )


# ── Éléments de texte ────────────────────────────────────────────────────────


def sous_titre(document: DocumentWord, palette: Palette, texte: str) -> None:
    """Titre de section numéroté (« 1.1 Deux périmètres à ne pas confondre »).

    Il portait le style des EN-TÊTES DE TABLEAU, pendant que « Étude Titre
    section » — défini pour cet usage exact — n'était employé nulle part. Deux
    conséquences : le volet de navigation de Word restait vide, et le nom de
    style qu'affiche le ruban annonçait un tableau au lecteur qui cliquait dans
    un titre.
    """
    p = document.add_paragraph(style=STYLE_SECTION)
    run = p.add_run(texte)
    run.font.name = POLICE_CORPS
    run.font.size = Pt(11)
    run.font.bold = True
    run.font.color.rgb = _rgb(palette.primaire)
    # Un sous-titre seul en bas de page est la faute de mise en page la plus
    # visible : le lecteur tourne la page pour trouver ce qu'il annonce.
    garder_avec_la_suite(p)


def paragraphe(document: DocumentWord, palette: Palette, texte: str) -> None:
    p = document.add_paragraph(style=STYLE_CORPS)
    run = p.add_run(texte)
    _poser_police(run, STYLE_CORPS)
    run.font.color.rgb = _rgb(palette.texte_corps)


#: Une URL complète dans le texte. Le motif est large à dessein : on veut
#: l'attraper qu'elle porte ou non son protocole.
_URL = re.compile(r"(?:https?://|www\.)[^\s,;)\]]+", re.IGNORECASE)

#: Sous-domaines qui ne disent rien du nom de la source.
_PREFIXES_INUTILES = ("www.", "fr.", "en.", "m.")


#: Le refus d'un héritage écrit DANS la source : « Pas de reprise de l'étude
#: précédente : elle retenait 18,4 MdEUR pour le marché français de l'IA, un
#: autre secteur ». Étude `a6947890` (01/11/2026), quinze fois : l'héritage
#: transmettait les chiffres d'un AUTRE projet du même compte, et le modèle
#: consignait son refus là où le lecteur le lit. La cause est fermée
#: (`socle.heritage` exige le même projet) ; ceci retire la trace des socles
#: déjà écrits. « Révisé depuis l'étude précédente, qui retenait X » — l'écart
#: nommé entre deux livrables du MÊME projet — n'est pas visé.
_REFUS_D_HERITAGE = re.compile(
    r"[\s.,;]*\b(?:pas\s+de|aucune)\s+reprise\s+de\s+l['’]étude\s+précédente\b[^;]*",
    re.IGNORECASE,
)


def sans_refus_d_heritage(texte: str) -> str:
    """La source sans le commentaire qui écarte l'étude d'un autre projet."""
    nettoye = _REFUS_D_HERITAGE.sub("", texte)
    if nettoye == texte:
        return texte
    return re.sub(r"\s*;\s*", " ; ", nettoye).strip(" ;")


def source_lisible(texte: str) -> str:
    """Remplace une URL par le NOM de la source qu'elle désigne.

    « https://www.fevad.com/wp-content/uploads/2025/06/chiffres-cles-2025.pdf »
    devient « fevad.com ».

    ## Pourquoi

    Signalé par la cliente le 09/08/2026 : « à la page 40, les sources sont
    écrites sous forme d'URL longues, parfois avec des caractères parasites.
    Visuellement, il vaut mieux utiliser des noms de source propres. »

    Elle a raison, et pas seulement pour l'esthétique : une URL de cent
    cinquante signes déborde de la colonne, force un retour à la ligne au milieu
    d'un mot, et n'apprend rien au lecteur que le nom du site ne lui dise mieux.
    Personne ne recopie une URL depuis un PDF.

    ## Ce qu'on ne fait pas

    On ne supprime pas la source : « Fevad, 2025 » reste « Fevad, 2025 ». Seule
    l'adresse est remplacée par son domaine, et le reste de la phrase traverse
    intact. Retirer la source entière ferait perdre l'information au nom de la
    mise en page — l'inverse de ce qui est demandé.
    """
    def _domaine(correspondance: re.Match[str]) -> str:
        url = correspondance.group(0)
        hote = url.split("//", 1)[-1].split("/", 1)[0].lower()
        for prefixe in _PREFIXES_INUTILES:
            if hote.startswith(prefixe):
                hote = hote[len(prefixe):]
        return hote or url

    return _URL.sub(_domaine, sans_refus_d_heritage(texte))


#: Un texte qui s'annonce DÉJÀ comme une attribution : « Source : Insee »,
#: « Sources en devises courantes… », « Selon la Fevad », « D'après Xerfi ». Le
#: préfixer écrirait « Source : Source : Insee ».
_ATTRIBUTION_ANNONCEE = re.compile(r"^\s*(?:sources?\b|selon\b|d['’]apr[èe]s\b)", re.IGNORECASE)


#: Une année : elle date un chiffre, donc elle attribue.
_UNE_ANNEE = re.compile(r"\b(?:19|20)\d{2}\b")


def attribue_quelque_chose(texte: str) -> bool:
    """Cette attribution nomme-t-elle une source, ou ne dit-elle rien ?

    ## Pourquoi un critère et non une liste d'expressions

    « données du projet » a été mesuré 34 fois dans le business plan
    `578c7024`, puis **37 fois** dans `7f737b7b` après que le prompt a cessé
    de le prescrire et s'est mis à l'interdire. Interdire une expression la met
    sous les yeux du modèle ; six prompts la nommaient déjà, et le septième
    n'a rien changé (voir `chapitres/runner.py`, SOURCE_D_UN_CHIFFRE_CLIENT).

    Et la liste serait sans fin : « données du projet », « données internes »,
    « le projet », « dossier client » attribuent tous aussi peu. La règle 4
    dit qu'un correctif qui énumère des cas est incomplet.

    Le critère est donc celui de la CLASSE : une attribution qui ne porte ni
    nom propre ni année ne nomme aucune source. « ÉCLORE, données internes »
    attribue ; « Insee, 2026 » attribue ; « prévisionnel 2027 » attribue ;
    « données du projet » n'attribue rien.
    """
    from ..decisions import MOT_CAPITALISE  # noqa: PLC0415

    propre = " ".join(str(texte or "").split())
    if not propre:
        return False
    return bool(MOT_CAPITALISE.search(propre) or _UNE_ANNEE.search(propre))


def libelle_de_source(texte: str) -> str:
    """Le texte d'une source tel que le lecteur doit le lire : « Source : … ».

    29/09/2026, business plan ÉCLORE : « données du projet » imprimé SEUL, en
    italique de 8 points, sous chaque tableau et chaque chiffre clé — sur 73
    pages. Un libellé nu ne dit pas qu'il est une source ; le lecteur y voyait
    une ligne orpheline. Une seule fonction pour les tableaux, les répartitions,
    le canvas et les chiffres clés (règle 5).

    L'espace avant le deux-points est la fine insécable du dépôt : le signe ne
    passe jamais seul à la ligne.
    """
    from ..chapitres.typographie import FINE_INSECABLE  # noqa: PLC0415

    propre = source_lisible(" ".join(str(texte or "").split()))
    # Une attribution qui ne nomme aucune source ne s'imprime pas : « Source :
    # données du projet » occupe la place d'une information et n'en porte
    # aucune. Le lecteur garde l'origine du chiffre dans l'annexe, qui la dit
    # en français (« fournie par vous, dans votre dossier »).
    #
    # MEMBRE PAR MEMBRE, et non sur la chaîne entière : une attribution est
    # une LISTE. Mesuré sur l'étude de marché `d98f2df4` (28/10/2026), les
    # trois seuls résidus avaient tous cette forme — « Source : FEVS, 2026 —
    # révisé depuis l'étude précédente ; données du projet ». La chaîne nomme
    # FEVS, donc un critère appliqué au tout la gardait en entier, placeholder
    # compris. `assemblage.py` joint d'ailleurs les sources par « ; » AVANT de
    # juger : c'est à la jointure que la granularité se perdait.
    propre = " ; ".join(
        membre.strip()
        for membre in propre.split(";")
        if attribue_quelque_chose(membre)
    )
    if not propre:
        return ""
    if _ATTRIBUTION_ANNONCEE.match(propre):
        return propre
    return f"Source{FINE_INSECABLE}: {propre}"


def _dernier_element(document: DocumentWord) -> Any:
    """Le dernier élément du corps, section exclue — ce que le lecteur voit en dernier."""
    for element in reversed(list(document.element.body)):
        if element.tag != qn("w:sectPr"):
            return element
    return None


def _attacher_a_ce_qui_precede(document: DocumentWord) -> None:
    """Lie l'élément précédent au paragraphe qui va suivre.

    Un tableau se lie par les paragraphes de sa DERNIÈRE ligne : c'est ainsi
    que Word garde un tableau avec le paragraphe qui le suit. Sans cela, la
    source d'un tableau qui finit en bas de page partait seule en haut de la
    suivante (29/09/2026, business plan ÉCLORE).
    """
    from docx.table import Table as TableWord  # noqa: PLC0415
    from docx.text.paragraph import Paragraph  # noqa: PLC0415

    precedent = _dernier_element(document)
    if precedent is None:
        return
    if precedent.tag == qn("w:tbl"):
        table = TableWord(precedent, document)
        for cellule in table.rows[-1].cells:
            for paragraphe in cellule.paragraphs:
                paragraphe.paragraph_format.keep_with_next = True
    elif precedent.tag == qn("w:p"):
        Paragraph(precedent, document).paragraph_format.keep_with_next = True


def _ecrire_note(document: DocumentWord, palette: Palette, texte: str) -> None:
    p = document.add_paragraph(style=STYLE_SOURCE)
    run = p.add_run(texte)
    _poser_police(run, STYLE_SOURCE)
    run.font.color.rgb = _rgb(palette.texte_legende)


def note_source(document: DocumentWord, palette: Palette, texte: str) -> None:
    """La source d'un tableau, annoncée comme telle et liée à lui.

    Elle ne peut plus finir seule en haut d'une page : la dernière ligne du
    tableau la garde avec elle (`_attacher_a_ce_qui_precede`).
    """
    libelle = libelle_de_source(texte)
    if not libelle:
        document.add_paragraph()
        return
    _attacher_a_ce_qui_precede(document)
    _ecrire_note(document, palette, libelle)


def legende(document: DocumentWord, palette: Palette, texte: str) -> None:
    p = document.add_paragraph(style=STYLE_LEGENDE)
    run = p.add_run(texte)
    _poser_police(run, STYLE_LEGENDE)
    run.font.color.rgb = _rgb(palette.texte_legende)


# ── 9. Matrice à quatre cases ────────────────────────────────────────────────


def matrice_quadrants(
    document: DocumentWord,
    palette: Palette,
    quadrants: Sequence[tuple[str, Sequence[str]]],
) -> None:
    """Grille 2×2 : un intitulé coloré par case, puis des lignes courtes.

    Volontairement générique plutôt que « SWOT » : la même forme sert au SWOT,
    à la matrice d'Ansoff, au couple probabilité/impact, à la grille
    effort/gain. Nommer le composant d'après l'un de ses usages aurait conduit
    à en écrire quatre (règle 4 : viser la classe du défaut).

    Attend exactement quatre cases ; au-delà, le surplus est ignoré, en deçà
    les cases manquantes restent blanches.
    """
    largeur = LARGEUR_UTILE_DXA // 2
    fonds = (
        palette.fond_clair,
        palette.rose_pale,
        palette.rose_pale,
        palette.fond_clair,
    )
    table = _table(document, 2, 2, [largeur, largeur])
    _bordures(table, palette.fond_clair_alt, epaisseur=8)
    marges_cellules(table, haut=160, cote=180)

    for index in range(4):
        cellule = table.rows[index // 2].cells[index % 2]
        if index >= len(quadrants):
            fond_cellule(cellule, "#FFFFFF")
            continue
        intitule, lignes = quadrants[index]
        fond_cellule(cellule, fonds[index])
        _ecrire(
            cellule, intitule.upper(), STYLE_ENCADRE_TITRE,
            couleur=palette.primaire, gras=True,
        )
        for ligne in lignes:
            _ecrire(
                cellule, ligne, STYLE_ENCADRE_CORPS,
                couleur=palette.prune_fonce, premier=False,
            )
    document.add_paragraph()


# ── 10. Barre de répartition ─────────────────────────────────────────────────


def barre_repartition(
    document: DocumentWord,
    palette: Palette,
    parts: Sequence[tuple[str, float]],
    source: str = "",
) -> None:
    """Bande horizontale découpée au prorata des parts, libellés en dessous.

    Lit une répartition d'un coup d'œil, sans occuper la place d'un graphique.
    Les largeurs sont calculées en DXA à partir des poids fournis, quel que
    soit leur total : des parts en euros comme en pourcentage donnent la même
    bande.

    Deux rangées, et non une seule : la bande colorée porte le pourcentage, la
    rangée du dessous porte les libellés sur fond blanc. C'est plus lisible
    qu'un libellé long dans une case étroite, et cela donne à ce composant une
    forme (2 rangées) que rien d'autre du livrable n'a — un encadré est une
    rangée de deux cellules, une grille de chiffres une rangée de trois. Sans
    cette distinction, toute mesure du document qui classe les tableaux par
    leur forme confondrait les trois.
    """
    poids = [max(valeur, 0.0) for _, valeur in parts]
    total = sum(poids) or 1.0
    largeurs = [max(int(LARGEUR_UTILE_DXA * valeur / total), 900) for valeur in poids]
    # Le minimum de lisibilité impose de rogner la case la plus large plutôt
    # que de laisser le tableau déborder de la largeur utile.
    ecart = sum(largeurs) - LARGEUR_UTILE_DXA
    if ecart > 0:
        largeurs[largeurs.index(max(largeurs))] -= ecart

    couleurs = palette.series_graphique
    table = _table(document, 2, len(largeurs), largeurs)
    marges_cellules(table, haut=120, cote=90)
    for index, (libelle, valeur) in enumerate(parts):
        fond = couleurs[index % len(couleurs)]
        bande = table.rows[0].cells[index]
        fond_cellule(bande, fond)
        _ecrire(
            # `:.0f` ecrivait « 0 % » pour une part de 0,009 % — le document
            # affirmait alors que le projet ne capte RIEN (cliente, 26/10/2026).
            bande, pourcentage_lisible(valeur / total * 100), STYLE_CHIFFRE_LIBELLE,
            couleur=texte_lisible_sur(fond), gras=True,
        )
        etiquette = table.rows[1].cells[index]
        fond_cellule(etiquette, "#FFFFFF")
        _ecrire(etiquette, libelle, STYLE_LEGENDE, couleur=palette.texte_legende)

    if source:
        note_source(document, palette, source)
    else:
        document.add_paragraph()


def liste(document: DocumentWord, palette: Palette, elements: Sequence[str]) -> None:
    """Puces via la numérotation Word — jamais de caractère de puce en dur."""
    for element in elements:
        p = document.add_paragraph(style="List Bullet")
        run = p.add_run(element)
        run.font.name = POLICE_CORPS
        run.font.color.rgb = _rgb(palette.texte_corps)


# ── 9. Business Model Canvas ─────────────────────────────────────────────────

#: La disposition d'Osterwalder, telle que l'AFE la distribue.
#:
#: Demande de la cliente le 13/08/2026, modèle à l'appui : « il serait plus
#: intéressant de mettre un business model canvas complété dans sa forme
#: originale qu'un tableau ».
#:
#: Elle a raison, et ce n'est pas une question d'esthétique. Le canvas se LIT
#: par blocs : ce que l'entreprise fait est à gauche, ce que le client reçoit
#: à droite, l'argent en bas. Neuf lignes empilées perdent cette lecture — on
#: obtient une liste, pas une carte, et le lecteur ne voit plus d'un coup d'œil
#: qu'une proposition de valeur sans canal pour l'atteindre est un modèle qui
#: ne tient pas.
#:
#: Grille : cinq colonnes, trois rangées. Les blocs pleine hauteur occupent
#: leurs deux premières rangées, les colonnes 1 et 3 se coupent en deux, et la
#: rangée du bas se partage entre coûts et revenus.
_CASES_DU_CANVAS: tuple[tuple[str, str, int, int, int, int], ...] = (
    # (champ, intitulé, ligne, colonne, hauteur, largeur)
    ("partenaires_cles",    "Partenaires clés",       0, 0, 2, 1),
    ("activites_cles",      "Activités clés",         0, 1, 1, 1),
    ("ressources_cles",     "Ressources clés",        1, 1, 1, 1),
    ("proposition_valeur",  "Proposition de valeur",  0, 2, 2, 1),
    ("relation_client",     "Relation client",        0, 3, 1, 1),
    ("canaux",              "Canaux",                 1, 3, 1, 1),
    ("segments_clientele",  "Segments de clientèle",  0, 4, 2, 1),
    ("structure_couts",     "Structure de coûts",     2, 0, 1, 2),
    ("sources_revenus",     "Sources de revenus",     2, 2, 1, 3),
)


def business_model_canvas(
    document: DocumentWord,
    palette: Palette,
    blocs: dict[str, Sequence[str]],
    source: str = "",
) -> None:
    """Dessine le canvas dans sa disposition d'origine, cases fusionnées.

    `blocs` associe chaque champ du canvas à ses éléments. Un bloc vide garde
    sa case : un canvas amputé d'une case cesse d'être un canvas, et le trou
    DIT quelque chose — un modèle sans partenaires clés est une information,
    pas une omission de mise en page.
    """
    largeur = LARGEUR_UTILE_DXA // 5
    table = _table(document, 3, 5, [largeur] * 5)
    _bordures(table, palette.fond_clair_alt, epaisseur=4)
    marges_cellules(table, haut=90, cote=120)

    for champ, intitule, ligne, colonne, hauteur, largeur_cases in _CASES_DU_CANVAS:
        cellule = table.rows[ligne].cells[colonne]
        if hauteur > 1 or largeur_cases > 1:
            cellule = cellule.merge(
                table.rows[ligne + hauteur - 1].cells[colonne + largeur_cases - 1]
            )
        fond_cellule(cellule, palette.fond_clair)

        # L'intitulé de la case, puis ses éléments en puces. On passe par
        # `_ecrire` plutôt que de poser le style à la main : lui seul connaît
        # la police du gabarit, et un style appliqué sans elle rend un texte
        # qui détonne au milieu du document.
        _ecrire(
            cellule, intitule, STYLE_TABLEAU_ENTETE,
            couleur=palette.primaire, gras=True,
        )
        for element in blocs.get(champ) or ():
            texte = str(element).strip()
            if texte:
                _ecrire(
                    cellule, f"• {texte}", STYLE_TABLEAU_CELLULE,
                    couleur=palette.texte_corps, premier=False,
                )

    if source:
        note_source(document, palette, source)
    else:
        document.add_paragraph()

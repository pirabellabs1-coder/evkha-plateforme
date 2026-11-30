"""Le fichier de contrôle d'un dossier : ce que la gérante doit vérifier.

## Pourquoi il existe

Business plan GramGold `e24f20dd` (30/11/2026). La gérante :

    « Un business plan est écrit par le porteur pour convaincre. Aucune
    mention d'incertitude ni aucune note interne ne doit apparaître dans le
    livrable. Les points à vérifier doivent sortir dans un fichier séparé
    pour moi. »

Le livrable portait douze « à confirmer » et une annexe de suivi des
demandes : les deux sont sortis du document client (`generation.reserves`,
consigne du chapitre 20). Ce qu'ils disaient n'est pas perdu : c'est ICI.

## Ce qu'il n'est pas

Un fichier du dossier (`DocumentArtifact`) : ceux-là sont listés dans le
courriel de livraison et dans l'espace du client. Celui-ci n'existe qu'au
téléchargement, par une route du tableau de bord, construit à la demande
depuis les données du dossier — il ne peut pas partir chez le client.

Aucun appel au modèle : il ne dit que ce que le dossier contient déjà.
"""

from __future__ import annotations

import io
import re
from collections.abc import Mapping
from typing import Any

from generation.models import GenerationJob

#: En tête de chaque page de contenu : le document ne se transmet pas.
MENTION_INTERNE = "Document interne EVKHA — à ne pas transmettre au client."


def _variables_du_brief(job: GenerationJob) -> Mapping[str, Any]:
    from intake.models import IntakeSubmission  # noqa: PLC0415

    soumission = IntakeSubmission.objects.filter(order=job.order).first()
    return dict(soumission.normalized_variables or {}) if soumission else {}


def _titres_des_chapitres(job: GenerationJob) -> dict[int, str]:
    return {c.chapter_number: c.chapter_title for c in job.chapters.all()}


def sections(job: GenerationJob) -> list[tuple[str, list[list[str]], list[str]]]:
    """Les sections du fichier : (titre, lignes du tableau, en-têtes).

    Une section sans ligne n'est pas rendue : un tableau vide dirait
    « rien à vérifier » sans l'avoir vérifié (règle 1) — la ligne d'état
    du dossier, en tête, dit ce qui a été regardé.
    """
    from generation.repartition import CLE as CLE_REPARTITION  # noqa: PLC0415
    from generation.reserves import brief_sans_reserves  # noqa: PLC0415

    titres = _titres_des_chapitres(job)
    rendu: list[tuple[str, list[list[str]], list[str]]] = []

    _, reserves = brief_sans_reserves(_variables_du_brief(job))
    rendu.append((
        "Réserves du porteur retirées du document",
        [[r.champ, r.ligne] for r in reserves],
        ["Champ du brief", "Ce que le porteur avait écrit"],
    ))

    demandes = ((job.memoire_etude or {}).get(CLE_REPARTITION) or {}).get("demandes") or []
    lignes_demandes = []
    for d in demandes:
        if not isinstance(d, dict):
            continue
        numero = d.get("chapitre")
        titre = titres.get(int(str(numero)), "") if str(numero).isdigit() else ""
        lignes_demandes.append([
            str(d.get("texte") or ""),
            f"{numero} — {titre}" if titre else str(numero or ""),
            str(d.get("attendu") or ""),
        ])
    rendu.append((
        "Demandes du client et chapitre qui en a la charge",
        lignes_demandes,
        ["Demande", "Chapitre", "Attendu"],
    ))

    from generation.faits_a_verifier import faits_du_livrable  # noqa: PLC0415

    # « L'outil invente des faits » (GramGold, 30/11/2026) : chaque nom et
    # chaque affirmation d'avancement que le dossier ne contient pas.
    rendu.append((
        "Noms et affirmations introuvables dans le dossier",
        [[str(f.chapitre), f.element, f.phrase] for f in faits_du_livrable(job)],
        ["Chapitre", "Élément", "Phrase du document"],
    ))

    # « Décision posée au chapitre 4 » pour un sujet traité ailleurs (GramGold,
    # 30/11/2026) : chaque renvoi, face au titre du chapitre qu'il désigne.
    rendu.append((
        "Renvois entre chapitres",
        _renvois(job, titres),
        ["Chapitre", "Renvoi vers", "Phrase du document"],
    ))

    from generation.portrait import portrait_du_porteur  # noqa: PLC0415

    # « Ni logo ni photo du porteur, alors qu'on les a donnés » (GramGold) :
    # une photo demandée mais non posée se dit ici.
    photo = portrait_du_porteur(job)
    rendu.append((
        "Photo du porteur demandée et non posée",
        [[photo.nom or "—", photo.motif]] if photo.demandee and photo.octets is None else [],
        ["Image", "Raison"],
    ))

    pieces = [
        [p.nom, p.get_statut_display(), p.motif or ""]
        for p in job.documents_client.defer("texte")
        if p.statut != "lu"
    ]
    rendu.append((
        "Pièces du client lues en partie ou pas du tout",
        pieces,
        ["Pièce", "Statut", "Motif"],
    ))

    from dashboard.views import _motifs_du_dernier_controle  # noqa: PLC0415

    motifs = [
        [
            str(m.get("chapitre") if m.get("chapitre") is not None else "document"),
            str(m.get("check") or ""),
            str(m.get("detail") or ""),
        ]
        for m in _motifs_du_dernier_controle(job) or []
        if isinstance(m, Mapping)
    ]
    rendu.append((
        "Motifs du contrôle qualité au dernier passage",
        motifs,
        ["Chapitre", "Contrôle", "Détail"],
    ))

    rendu.append((
        "Points relevés par la relecture finale",
        _constats_de_la_relecture(job.controle_final),
        ["Où", "Contrôle", "Détail"],
    ))
    return rendu


_RENVOI = re.compile(r"\bchapitres?\s+(\d{1,2})\b", re.IGNORECASE)
_PHRASE = re.compile(r"[^.!?\n]+[.!?]?")


def _renvois(job: GenerationJob, titres: Mapping[int, str]) -> list[list[str]]:
    """Chaque phrase du livrable qui renvoie à un AUTRE chapitre, et le titre
    du chapitre visé : un renvoi qui tombe à côté se voit d'un coup d'œil."""
    lignes: list[list[str]] = []
    for chapitre in job.chapters.order_by("chapter_number"):
        if chapitre.chapter_number == 0:
            continue
        for phrase in _PHRASE.findall(chapitre.content or ""):
            for numero in {int(n) for n in _RENVOI.findall(phrase)}:
                if numero == chapitre.chapter_number or numero not in titres:
                    continue
                lignes.append([
                    str(chapitre.chapter_number),
                    f"{numero} — {titres[numero]}",
                    " ".join(phrase.split()),
                ])
    return lignes


def _constats_de_la_relecture(controle: Any) -> list[list[str]]:
    """Ce que la relecture finale (`job.controle_final`) a laissé.

    Deux listes, de deux formes (`generation.controle_final.RapportRelecture`) :
    `restantes`, des phrases « ch. 13 · contrôle : détail » que les passes
    n'ont pas résolues ; `relecture_texte.constats`, des constats rangés par
    classe et par section.
    """
    if not isinstance(controle, Mapping):
        return []
    lignes: list[list[str]] = []
    for phrase in controle.get("restantes") or []:
        tete, _, detail = str(phrase).partition(" : ")
        chapitre, _, check = tete.partition(" · ")
        lignes.append([chapitre.strip() or "document", check.strip(), detail.strip()])
    texte = controle.get("relecture_texte")
    for constat in (texte.get("constats") if isinstance(texte, Mapping) else None) or []:
        if isinstance(constat, Mapping):
            lignes.append([
                str(constat.get("section") or "document"),
                str(constat.get("classe") or ""),
                str(constat.get("detail") or ""),
            ])
    return lignes


def construire(job: GenerationJob) -> bytes:
    """Le fichier de contrôle, en Word."""
    from docx import Document  # noqa: PLC0415
    from docx.shared import Pt  # noqa: PLC0415

    document = Document()
    document.core_properties.author = "EVKHA"
    document.core_properties.title = "Fichier de contrôle"
    for section in document.sections:
        section.header.paragraphs[0].text = MENTION_INTERNE

    projet = ""
    variables = _variables_du_brief(job)
    for cle in ("PROJET", "NOM_PROJET", "ENTREPRISE"):
        if variables.get(cle):
            projet = str(variables[cle])
            break
    document.add_heading(f"Fichier de contrôle — {projet or 'dossier'}", level=0)
    etat = document.add_paragraph()
    etat.add_run(
        f"Dossier {str(job.id)[:8]} · {job.get_deliverable_type_display()} · "
        f"contrôle qualité : {job.qa_status or 'non passé'}"
    ).italic = True
    document.add_paragraph(
        "Ce fichier rassemble ce qui a été retiré du document client ou ce qui "
        "reste à vérifier. Il n'est jamais envoyé au client."
    )

    vides: list[str] = []
    for titre, lignes, entetes in sections(job):
        if not lignes:
            vides.append(titre)
            continue
        document.add_heading(titre, level=1)
        tableau = document.add_table(rows=1, cols=len(entetes))
        tableau.style = "Table Grid"
        for i, entete in enumerate(entetes):
            cellule = tableau.rows[0].cells[i]
            cellule.text = entete
            for run in cellule.paragraphs[0].runs:
                run.bold = True
        for ligne in lignes:
            cellules = tableau.add_row().cells
            for i, valeur in enumerate(ligne):
                cellules[i].text = valeur
                for run in cellules[i].paragraphs[0].runs:
                    run.font.size = Pt(9)
    if vides:
        document.add_heading("Rubriques sans rien à signaler", level=1)
        for titre in vides:
            document.add_paragraph(titre, style="List Bullet")

    sortie = io.BytesIO()
    document.save(sortie)
    return sortie.getvalue()

"""La retouche : corriger une phrase sans réécrire le chapitre qui la porte.

## Le défaut, mesuré sur le rejeu `770e44df` (12/12/2026)

La relecture finale a réécrit six chapitres pour 1,80 €, et s'est arrêtée
enveloppe épuisée sur deux blocs. Leurs notes : « ne garder qu'une occurrence
de 3,5 % », « remplacer Huit risques par Dix risques », « Quatre horizons » au-
dessus d'un tableau de cinq lignes. Trois phrases. Les deux premières venaient
de chapitres que la relecture venait elle-même de réécrire : une réécriture
refait vingt paragraphes pour en corriger un, et les dix-neuf autres sont
autant d'occasions d'un défaut neuf.

La retouche demande au modèle la liste des passages à remplacer, COPIÉS du
chapitre, et applique chaque remplacement dans la structure du chapitre. Rien
d'autre ne bouge. Un passage que le chapitre ne contient pas est écarté (règle
2) ; une structure qui ne valide plus après retouche est abandonnée, et le
chapitre garde sa version (règle 3).
"""
from __future__ import annotations

import copy
import logging
from dataclasses import dataclass
from typing import Any

from .models import ChapterGeneration, GenerationJob

_log = logging.getLogger(__name__)

MAX_REMPLACEMENTS = 12
#: En dessous, un passage n'identifie rien : « 3,5 % » seul se trouve partout.
_LONGUEUR_MINIMALE = 8
#: Champs qui portent une structure et non un texte : on n'y écrit pas.
_CLES_DE_STRUCTURE = frozenset({"type", "id", "identifiant", "donnees_utilisees", "chapitre"})

_SYSTEME = (
    "Tu es le correcteur d'EVKHA. On te donne les passages d'un chapitre, un par "
    "ligne, et ce qu'un relecteur lui reproche. Tu rends la liste des "
    "remplacements qui lèvent ces reproches, et rien d'autre.\n"
    "- `avant` est COPIÉ à l'identique d'une ligne du chapitre : la phrase ou le "
    "membre de phrase fautif, le plus court qui reste unique. Jamais une "
    "reformulation, jamais deux lignes à la fois.\n"
    "- `apres` est ce qui le remplace. Pour AJOUTER, reprends la phrase qui "
    "précède dans `avant` et écris-la suivie de l'ajout dans `apres`.\n"
    "- Ne corrige QUE ce qui est reproché. N'améliore rien d'autre, ne change "
    "aucun chiffre que la note ne nomme pas, n'invente aucune donnée.\n"
    "- Un reproche qui vise un autre chapitre, ou qui demande une donnée que "
    "le chapitre n'a pas, se laisse de côté.\n"
    "- `vise_ce_chapitre` vaut `false` quand AUCUN reproche ne porte sur ce "
    "chapitre : la note nomme d'autres chapitres, ou interdit de toucher "
    "celui-ci. Une note qui ne nomme aucun chapitre vise tous ceux du bloc : "
    "`true`.\n"
    "- Si lever les reproches demande de refaire le chapitre (plan, section "
    "entière, raisonnement), rends une liste VIDE : le chapitre sera réécrit."
)

_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "vise_ce_chapitre": {"type": "boolean"},
        "remplacements": {
            "type": "array",
            "maxItems": MAX_REMPLACEMENTS,
            "items": {
                "type": "object",
                "properties": {
                    "avant": {"type": "string"},
                    "apres": {"type": "string"},
                },
                "required": ["avant", "apres"],
            },
        }
    },
    "required": ["vise_ce_chapitre", "remplacements"],
}


@dataclass(frozen=True)
class Retouche:
    """Ce que le correcteur a fait d'un chapitre.

    `hors_sujet` : aucun reproche ne portait sur ce chapitre. Étude
    `f104f4d0` (13/12/2026) : le relecteur écrit « Ch.13 §13.2 : remplacer…
    Ne modifier aucun autre passage du bloc G », et le gate attache la note
    aux trois chapitres du bloc. La retouche des chapitres 12 et 14 ne
    trouvait rien à remplacer — à raison —, et ce « rien » déclenchait leur
    RÉÉCRITURE : sept chapitres refaits sur une note qui ne les visait pas,
    enveloppe épuisée avant d'atteindre ceux qu'elle visait.
    """

    appliques: int = 0
    hors_sujet: bool = False


def _feuilles(noeud: Any, cle: str = "") -> list[str]:
    """Tous les textes du chapitre, dans l'ordre où la structure les porte."""
    if cle in _CLES_DE_STRUCTURE:
        return []
    if isinstance(noeud, str):
        return [noeud] if noeud.strip() else []
    if isinstance(noeud, dict):
        return [t for k, v in noeud.items() for t in _feuilles(v, str(k))]
    if isinstance(noeud, list):
        return [t for v in noeud for t in _feuilles(v, cle)]
    return []


def _remplacer(noeud: Any, avant: str, apres: str, cle: str = "") -> tuple[Any, int]:
    """Le nœud retouché et le nombre de textes changés. Ne modifie pas l'entrée."""
    if cle in _CLES_DE_STRUCTURE:
        return noeud, 0
    if isinstance(noeud, str):
        if avant not in noeud:
            return noeud, 0
        nouveau = noeud.replace(avant, apres)
        # Une retouche ne vide pas un champ : la structure exige un texte.
        return (nouveau, 1) if nouveau.strip() else (noeud, 0)
    if isinstance(noeud, dict):
        total = 0
        for k in noeud:
            noeud[k], n = _remplacer(noeud[k], avant, apres, str(k))
            total += n
        return noeud, total
    if isinstance(noeud, list):
        total = 0
        for i in range(len(noeud)):
            noeud[i], n = _remplacer(noeud[i], avant, apres, cle)
            total += n
        return noeud, total
    return noeud, 0


def appliquer(
    payload: dict[str, Any], remplacements: list[dict[str, str]]
) -> tuple[dict[str, Any], int]:
    """Applique ce qui se RETROUVE dans le chapitre ; rend la copie et le compte."""
    copie = copy.deepcopy(payload)
    appliques = 0
    for remplacement in remplacements[:MAX_REMPLACEMENTS]:
        avant = str(remplacement.get("avant", ""))
        apres = str(remplacement.get("apres", ""))
        if len(avant.strip()) < _LONGUEUR_MINIMALE or avant == apres:
            continue
        copie, n = _remplacer(copie, avant, apres)
        appliques += 1 if n else 0
    return copie, appliques


@dataclass(frozen=True)
class Proposition:
    """Un chapitre retouché en mémoire : rien n'est écrit en base.

    `payload` vaut `None` quand rien n'a changé. Les jetons sont ceux de
    l'appel, à compter par l'appelant même quand rien ne s'applique.
    """

    payload: dict[str, Any] | None = None
    appliques: int = 0
    hors_sujet: bool = False
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""


def proposer(
    payload: Any,
    motifs: list[str],
    *,
    numero: int,
    titre: str,
    client: Any,
) -> Proposition:
    """Demande au correcteur ses remplacements et les applique à une COPIE.

    Une seule source pour « retoucher » (règle 5) : la relecture finale, la
    reprise d'un bloc et l'écriture d'un chapitre passent toutes par ici.
    """
    if not isinstance(payload, dict) or not payload or not motifs:
        return Proposition()
    lignes = _feuilles(payload)
    if not lignes:
        return Proposition()
    prompt = (
        f"## CHAPITRE {numero} — {titre}\n"
        + "\n".join(lignes)
        + "\n\n## CE QUI LUI EST REPROCHÉ\n"
        + "\n".join(f"- {motif}" for motif in motifs)
    )
    resultat = client.complete_structured(
        system=_SYSTEME,
        prompt=prompt,
        outil_nom="retoucher_le_chapitre",
        outil_description="Rend les passages à remplacer dans le chapitre.",
        schema=_SCHEMA,
        max_tokens=4000,
    )
    entree = int(getattr(resultat, "input_tokens", 0) or 0)
    sortie = int(getattr(resultat, "output_tokens", 0) or 0)
    modele = str(getattr(resultat, "model", "") or "")
    reponse = resultat.payload if isinstance(resultat.payload, dict) else {}
    # `is False`, et rien d'autre : un champ absent ou mal formé ne dispense
    # pas un chapitre de sa correction (règle 1).
    hors_sujet = reponse.get("vise_ce_chapitre") is False
    bruts = reponse.get("remplacements")
    if not isinstance(bruts, list):
        return Proposition(
            hors_sujet=hors_sujet, input_tokens=entree, output_tokens=sortie, model=modele,
        )
    retouche, appliques = appliquer(payload, [r for r in bruts if isinstance(r, dict)])
    if not appliques:
        return Proposition(
            hors_sujet=hors_sujet, input_tokens=entree, output_tokens=sortie, model=modele,
        )
    return Proposition(
        payload=retouche, appliques=appliques,
        input_tokens=entree, output_tokens=sortie, model=modele,
    )


def retoucher_chapitre(
    job: GenerationJob,
    chapter: ChapterGeneration,
    motifs: list[str],
    *,
    client: Any,
) -> int:
    """Retouche le chapitre ; rend le nombre de remplacements APPLIQUÉS."""
    return juger_et_retoucher(job, chapter, motifs, client=client).appliques


def juger_et_retoucher(
    job: GenerationJob,
    chapter: ChapterGeneration,
    motifs: list[str],
    *,
    client: Any,
) -> Retouche:
    """Retouche le chapitre, et dit si les reproches le visaient.

    Zéro appliqué veut dire « rien n'a changé » — chapitre sans structure,
    liste vide, passages introuvables, structure invalide après retouche.
    L'appelant décide alors d'une réécriture, SAUF `hors_sujet` : on ne refait
    pas un chapitre auquel rien n'est reproché.
    """
    from .chapitres.runner import payload_vers_markdown  # noqa: PLC0415
    from .chapitres.schema import ChapitrePayload  # noqa: PLC0415
    from .cost import POSTE_RETOUCHE, record_additional_cost  # noqa: PLC0415

    proposition = proposer(
        chapter.payload, motifs,
        numero=chapter.chapter_number, titre=chapter.chapter_title, client=client,
    )
    record_additional_cost(
        chapter=chapter,
        input_tokens=proposition.input_tokens,
        output_tokens=proposition.output_tokens,
        model=proposition.model or None,
        poste=POSTE_RETOUCHE,
    )
    if proposition.payload is None:
        return Retouche(hors_sujet=proposition.hors_sujet)
    retouche, appliques = proposition.payload, proposition.appliques
    try:
        modele = ChapitrePayload.model_validate(retouche)
    except Exception:  # noqa: BLE001 — une retouche qui casse la structure est abandonnée
        _log.warning(
            "Retouche abandonnée : structure invalide (job %s, chapitre %s)",
            job.id, chapter.chapter_number,
        )
        return Retouche()
    chapter.payload = modele.model_dump(mode="json")
    chapter.content = payload_vers_markdown(modele)
    chapter.operational_summary = modele.resume
    chapter.save(update_fields=["payload", "content", "operational_summary", "updated_at"])
    return Retouche(appliques=appliques)

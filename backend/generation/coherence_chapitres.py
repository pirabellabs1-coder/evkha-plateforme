"""La cohérence entre chapitres : un même chiffre ne dit pas deux choses.

## Le défaut, lu dans l'étude `a9a5b565` (18/12/2026)

Chapitres 2 et 3 : « la croissance numérique française, 8,2 % par an, un
rythme supérieur à celui du marché mondial (9,5 %) ». Chapitre 7, corrigé sur
la note de son relecteur : « 8,2 % par an, en retrait par rapport au rythme
mondial, à 9,5 % ». Les deux versions sont parties dans le même document.

Chaque relecteur de bloc ne lit que SON bloc, et le correcteur ne répare que
ce qu'un relecteur signale : une affirmation répétée d'un chapitre à l'autre
n'était lue en entier par personne.

## Ce que fait ce module

1. `passages_a_confronter` relève, sans appel au modèle, les phrases qui
   portent un chiffre présent dans au moins deux chapitres. C'est là que deux
   chapitres parlent de la même chose.
2. `juger` les donne à un relecteur, qui rend les passages FAUX ou
   contradictoires. Un passage que son chapitre ne contient pas est écarté :
   un motif doit se retrouver dans le document (règle 2).
3. `corriger` passe chaque passage au correcteur ciblé (`retouche`), puis fait
   REJUGER : ce qui reste est rendu, jamais déclaré corrigé (règles 3 et 9).

## Ce qu'il ne voit pas

Le relevé part des chiffres PARTAGÉS. Lui échappent donc :
- deux affirmations contraires sans chiffre commun (« marché en déclin » ici,
  « en plein essor » là) ;
- deux VALEURS différentes pour la même grandeur (« 240 M€ » ici, « 260 M€ »
  là) : elles ne partagent justement aucun chiffre ;
- une case de tableau de moins de `_LONGUEUR_MINIMALE` caractères, qui
  n'affirme rien à elle seule.

Et il ne tranche pas ce qu'il ne peut pas prouver : quand deux chapitres se
contredisent sans que l'un soit faux PAR LUI-MÊME, la contradiction est
écrite au dossier, pas corrigée. Dans `a9a5b565`, le chapitre le plus tardif
était celui qu'un relecteur venait de corriger : l'aligner sur le premier
aurait recopié l'erreur (« un contrôle ne commande pas »).
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .models import ChapterGeneration, ChapterStatus, GenerationJob

_log = logging.getLogger(__name__)

#: Au-delà, le relevé est tronqué : les chiffres les plus partagés d'abord.
MAX_PASSAGES = 240
#: Chapitres retouchés au plus : au-delà, ce n'est plus une retouche de
#: cohérence, c'est un document à refaire.
MAX_CHAPITRES_RETOUCHES = 6
#: Phrases gardées par chiffre et par chapitre : la première suffit rarement,
#: la dixième ne dit plus rien de neuf.
MAX_PAR_CHIFFRE_ET_CHAPITRE = 2
MAX_CONTRADICTIONS = 20
#: En dessous, une phrase n'affirme rien : une case de tableau, un intitulé.
_LONGUEUR_MINIMALE = 40
_FIN_DE_PHRASE = re.compile(r"(?<=[.!?…])\s+(?=[A-ZÀ-Ý«])")
_BLANCS = re.compile(r"\s+")
#: Les unités d'une même famille se comparent : « 1,2 Md€ » et « 1 200 M€ »
#: sont le même chiffre (`nombres_du_texte` rend la valeur en unité de base).
_FAMILLE = {"%": "%", "€": "€", "k€": "€", "M€": "€", "Md€": "€"}

_SYSTEME = (
    "Tu es le relecteur de cohérence d'EVKHA. On te donne des phrases tirées de "
    "PLUSIEURS chapitres d'un même document, rangées par chapitre. Chacune porte "
    "au moins un chiffre qu'un autre chapitre emploie aussi. Tu cherches ce "
    "qu'un lecteur attentif relèverait en lisant le document d'une traite.\n"
    "Tu signales un passage quand :\n"
    "- il est faux PAR LUI-MÊME : il compare deux chiffres à l'envers (« 8,2 % "
    "supérieur à 9,5 % »), ou son calcul ne tombe pas juste ;\n"
    "- il CONTREDIT un autre chapitre sur le même chiffre : même grandeur, même "
    "périmètre, même année, et deux valeurs ou deux conclusions opposées.\n"
    "Tu ne signales PAS :\n"
    "- deux chiffres qui portent sur des périmètres, des années ou des unités "
    "différents ;\n"
    "- un arrondi (6,9 Md€ et 6 900 M€), une reformulation, une nuance ;\n"
    "- un chiffre que tu crois faux d'après tes propres connaissances : tu ne "
    "juges que ce que les passages disent les uns des autres.\n"
    "Pour chaque signalement :\n"
    "- `passage` est COPIÉ à l'identique du chapitre fautif ;\n"
    "- `faux_par_lui_meme` est VRAI quand la phrase se dément toute seule "
    "(comparaison à l'envers, calcul qui ne tombe pas juste) : elle sera "
    "corrigée. Il est FAUX quand deux chapitres se contredisent sans que rien "
    "ne dise lequel a raison : la contradiction sera remise à un relecteur "
    "humain, pas corrigée ;\n"
    "- `autre_passage`, quand tu en cites un, est lui aussi COPIÉ à l'identique ;\n"
    "- `correction` dit en une phrase ce qu'il faut écrire à la place, sans "
    "inventer de chiffre.\n"
    "Si tout est cohérent, rends une liste VIDE."
)

_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "contradictions": {
            "type": "array",
            "maxItems": MAX_CONTRADICTIONS,
            "items": {
                "type": "object",
                "properties": {
                    "chapitre": {"type": "integer"},
                    "passage": {"type": "string"},
                    "autre_chapitre": {"type": "integer"},
                    "autre_passage": {"type": "string"},
                    "faux_par_lui_meme": {"type": "boolean"},
                    "pourquoi": {"type": "string"},
                    "correction": {"type": "string"},
                },
                "required": [
                    "chapitre", "passage", "faux_par_lui_meme", "pourquoi", "correction",
                ],
            },
        }
    },
    "required": ["contradictions"],
}


@dataclass(frozen=True)
class Contradiction:
    """Un passage qu'un autre chapitre, ou sa propre arithmétique, dément."""

    chapitre: int
    passage: str
    pourquoi: str
    correction: str
    #: La phrase se dément seule : elle se corrige. Sinon, deux chapitres se
    #: contredisent sans preuve du fautif : elle se signale.
    faux_par_lui_meme: bool = False
    autre_chapitre: int | None = None
    autre_passage: str = ""

    def motif(self) -> str:
        """La consigne donnée au correcteur du chapitre fautif."""
        contre = ""
        if self.autre_chapitre is not None and self.autre_passage:
            contre = (
                f" Le chapitre {self.autre_chapitre} écrit : « {self.autre_passage} »."
            )
        return (
            f"Ch. {self.chapitre} : « {self.passage} » — {self.pourquoi}{contre} "
            f"{self.correction}"
        )

    def en_clair(self) -> str:
        """Ce qu'un humain lit dans la trace du dossier."""
        return f"ch. {self.chapitre} · cohérence : « {self.passage[:160]} » — {self.pourquoi}"


@dataclass
class RapportCoherence:
    """Ce que le contrôle a lu, trouvé, fait corriger, et ce qu'il laisse."""

    #: Faux tant que le relecteur n'a pas rendu de verdict : un contrôle qui
    #: n'a pas jugé n'a rien validé (règle 1).
    juge: bool = False
    passages_lus: int = 0
    #: Le relevé a été coupé à `MAX_PASSAGES` : une partie du document n'a pas
    #: été confrontée.
    tronque: bool = False
    trouvees: int = 0
    #: Signalements du relecteur JETÉS, faute de retrouver le passage dans son
    #: chapitre. Un « zéro trouvé » avec des écartés n'est pas un document sain.
    ecartees: int = 0
    chapitres_retouches: list[int] = field(default_factory=list)
    restantes: list[str] = field(default_factory=list)
    motif_d_arret: str = ""

    def as_details(self) -> dict[str, Any]:
        return {
            "juge": self.juge,
            "passages_lus": self.passages_lus,
            "tronque": self.tronque,
            "trouvees": self.trouvees,
            "ecartees": self.ecartees,
            "chapitres_retouches": self.chapitres_retouches,
            "restantes": self.restantes[:MAX_CONTRADICTIONS],
            "motif_d_arret": self.motif_d_arret,
        }


def _phrases(payload: Any) -> list[str]:
    """Les phrases d'un chapitre, telles que la structure les porte."""
    from .retouche import _feuilles  # noqa: PLC0415 — une seule lecture du chapitre (règle 5)

    phrases: list[str] = []
    for texte in _feuilles(payload):
        for phrase in _FIN_DE_PHRASE.split(texte):
            phrase = phrase.strip()
            if len(phrase) >= _LONGUEUR_MINIMALE:
                phrases.append(phrase)
    return phrases


def _chiffres(phrase: str) -> set[tuple[float, str]]:
    """Les chiffres d'une phrase qui désignent une grandeur du dossier."""
    from .memoire.controle import _en_liste_blanche, nombres_du_texte  # noqa: PLC0415

    cles: set[tuple[float, str]] = set()
    for ecriture, valeur, unite in nombres_du_texte(phrase):
        debut = phrase.find(ecriture)
        if _en_liste_blanche(ecriture, valeur, unite, phrase[:max(debut, 0)]):
            continue
        cles.add((round(valeur, 4), _FAMILLE.get(unite or "", "")))
    return cles


def _banal(cle: tuple[float, str]) -> bool:
    """Un chiffre que deux chapitres partagent par hasard : « 10 % », « 24 mois »."""
    valeur, famille = cle
    if not valeur.is_integer():
        return False
    if famille == "%":
        return valeur % 5 == 0
    return famille == "" and abs(valeur) < 100


@dataclass(frozen=True)
class _Releve:
    passages: dict[int, list[str]]
    tronque: bool


def _relever(job: GenerationJob) -> _Releve:
    par_chiffre: dict[tuple[float, str], dict[int, list[tuple[int, str]]]] = {}
    chapitres = job.chapters.filter(
        status=ChapterStatus.DONE, chapter_number__gt=0,
    ).order_by("chapter_number")
    for chapitre in chapitres:
        if not isinstance(chapitre.payload, dict) or not chapitre.payload:
            continue
        for phrase in _phrases(chapitre.payload):
            cles = _chiffres(phrase)
            for cle in cles:
                par_chiffre.setdefault(cle, {}).setdefault(
                    chapitre.chapter_number, [],
                ).append((len(cles), phrase))
    # Les chiffres PRÉCIS d'abord (« 8,2 % » avant « 10 % ») : ce sont eux qui
    # désignent une grandeur du dossier. À précision égale, les plus partagés.
    partages = sorted(
        ((cle, lieux) for cle, lieux in par_chiffre.items() if len(lieux) >= 2),
        key=lambda item: (_banal(item[0]), -len(item[1]), item[0]),
    )
    retenus: dict[int, list[str]] = {}
    total = 0
    for _, lieux in partages:
        for numero, phrases in sorted(lieux.items()):
            # La phrase qui met plusieurs chiffres en rapport d'abord : c'est
            # elle qui compare, calcule, conclut.
            choisies = sorted(phrases, key=lambda item: -item[0])
            for _, phrase in choisies[:MAX_PAR_CHIFFRE_ET_CHAPITRE]:
                if phrase in retenus.get(numero, ()):
                    continue
                if total >= MAX_PASSAGES:
                    return _Releve(retenus, tronque=True)
                retenus.setdefault(numero, []).append(phrase)
                total += 1
    return _Releve(retenus, tronque=False)


def passages_a_confronter(job: GenerationJob) -> dict[int, list[str]]:
    """Par chapitre, les phrases qui portent un chiffre présent ailleurs.

    Aucun appel au modèle. Au-delà de `MAX_PASSAGES`, le relevé s'arrête — et
    le rapport le dit (`tronque`).
    """
    return _relever(job).passages


def _prompt(passages: dict[int, list[str]], titres: dict[int, str]) -> str:
    blocs = []
    for numero in sorted(passages):
        lignes = "\n".join(f"- {phrase}" for phrase in passages[numero])
        blocs.append(f"## CHAPITRE {numero} — {titres.get(numero, '')}\n{lignes}")
    return "\n\n".join(blocs)


@dataclass(frozen=True)
class Verdict:
    """Ce que le relecteur a rendu, et sur quoi."""

    contradictions: list[Contradiction]
    passages_lus: int
    #: Faux quand moins de deux chapitres partagent un chiffre : personne n'a
    #: été appelé, et RIEN n'a été jugé.
    a_confronter: bool = True
    ecartees: int = 0
    tronque: bool = False


def juger(job: GenerationJob, *, client: Any) -> Verdict | None:
    """Les contradictions que le relecteur relève.

    `None` quand le relecteur n'a rendu AUCUN verdict lisible : l'appelant ne
    doit pas le confondre avec « rien à signaler » (règle 1). Une liste vide
    rendue par le relecteur, elle, est un verdict.
    """
    from .cost import POSTE_COHERENCE, record_additional_cost  # noqa: PLC0415

    releve = _relever(job)
    passages = releve.passages
    lus = sum(len(phrases) for phrases in passages.values())
    if len(passages) < 2:
        return Verdict([], lus, a_confronter=False)
    chapitres = {
        c.chapter_number: c
        for c in job.chapters.filter(chapter_number__in=list(passages))
    }
    titres = {numero: c.chapter_title for numero, c in chapitres.items()}
    resultat = client.complete_structured(
        system=_SYSTEME,
        prompt=_prompt(passages, titres),
        outil_nom="relever_les_contradictions",
        outil_description="Rend les passages faux ou contradictoires entre chapitres.",
        schema=_SCHEMA,
        max_tokens=4000,
    )
    porteur = chapitres[min(chapitres)]
    record_additional_cost(
        chapter=porteur,
        input_tokens=int(getattr(resultat, "input_tokens", 0) or 0),
        output_tokens=int(getattr(resultat, "output_tokens", 0) or 0),
        model=str(getattr(resultat, "model", "") or "") or None,
        poste=POSTE_COHERENCE,
    )
    reponse = resultat.payload if isinstance(resultat.payload, dict) else {}
    brutes = reponse.get("contradictions")
    if not isinstance(brutes, list):
        return None
    contradictions: list[Contradiction] = []
    ecartees = 0
    for brute in brutes[:MAX_CONTRADICTIONS]:
        lue = _lire(brute, chapitres) if isinstance(brute, dict) else None
        if lue is None:
            ecartees += 1
        else:
            contradictions.append(lue)
    return Verdict(contradictions, lus, ecartees=ecartees, tronque=releve.tronque)


def _plat(texte: str) -> str:
    """Le texte, ses blancs ramenés à une espace : insécable, fine, saut de ligne."""
    return _BLANCS.sub(" ", texte).strip()


def _present(passage: str, chapitre: ChapterGeneration) -> bool:
    """Le lecteur retrouverait-il ce passage dans ce chapitre (règle 2) ?

    Aux blancs près : le relecteur rend « 8,2 % » avec une espace ordinaire là
    où le chapitre porte une insécable, et c'est bien la même phrase.
    """
    from .retouche import _feuilles  # noqa: PLC0415

    cherche = _plat(passage)
    return bool(cherche) and any(cherche in _plat(t) for t in _feuilles(chapitre.payload))


def _lire(
    brute: dict[str, Any], chapitres: dict[int, ChapterGeneration],
) -> Contradiction | None:
    """Une contradiction dont le passage se RETROUVE dans son chapitre, sinon rien."""
    try:
        numero = int(brute.get("chapitre"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    passage = str(brute.get("passage") or "").strip()
    pourquoi = str(brute.get("pourquoi") or "").strip()
    correction = str(brute.get("correction") or "").strip()
    chapitre = chapitres.get(numero)
    if chapitre is None or not passage or not pourquoi or not correction:
        return None
    if not _present(passage, chapitre):
        # Le relecteur a reformulé, ou s'est trompé de chapitre : le lecteur
        # ne retrouverait pas ce motif, et le correcteur ne saurait qu'en
        # faire. L'appelant le COMPTE : il n'est pas passé pour « rien ».
        return None
    autre: int | None
    try:
        autre = int(brute.get("autre_chapitre"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        autre = None
    autre_passage = str(brute.get("autre_passage") or "").strip()
    if autre not in chapitres or autre == numero or not _present(autre_passage, chapitres[autre]):
        # Ce qu'on donne au correcteur comme texte d'un autre chapitre doit y
        # être : sinon il corrigerait sur une citation inventée.
        autre, autre_passage = None, ""
    return Contradiction(
        chapitre=numero,
        passage=passage,
        pourquoi=pourquoi,
        correction=correction,
        faux_par_lui_meme=brute.get("faux_par_lui_meme") is True,
        autre_chapitre=autre,
        autre_passage=autre_passage,
    )


def corriger(
    job: GenerationJob,
    *,
    client: Any,
    retoucher: Callable[[ChapterGeneration, list[str]], int],
    peut_payer: Callable[[], bool],
) -> RapportCoherence:
    """Juge, fait retoucher les chapitres fautifs, puis REJUGE. Ne lève jamais.

    `retoucher(chapitre, motifs)` rend le nombre de remplacements appliqués ;
    `peut_payer()` dit s'il reste de quoi faire un appel de plus. Les deux
    viennent de l'appelant, qui tient le budget et la trace du dossier.
    """
    rapport = RapportCoherence()
    try:
        if not peut_payer():
            rapport.motif_d_arret = "budget du dossier épuisé"
            return rapport
        verdict = juger(job, client=client)
        if verdict is None:
            rapport.motif_d_arret = "le relecteur n'a rendu aucun verdict lisible"
            return rapport
        rapport.passages_lus = verdict.passages_lus
        rapport.tronque = verdict.tronque
        rapport.ecartees = verdict.ecartees
        if not verdict.a_confronter:
            # Rien à comparer n'est pas un succès (règle 1).
            rapport.motif_d_arret = (
                "aucun chiffre partagé entre deux chapitres : rien à confronter"
            )
            return rapport
        rapport.juge = True
        contradictions = verdict.contradictions
        rapport.trouvees = len(contradictions)
        rapport.restantes = [c.en_clair() for c in contradictions]
        if not contradictions:
            rapport.motif_d_arret = "aucune contradiction relevée"
            return rapport
        par_chapitre: dict[int, list[str]] = {}
        for contradiction in contradictions:
            if contradiction.faux_par_lui_meme:
                par_chapitre.setdefault(contradiction.chapitre, []).append(
                    contradiction.motif()
                )
        if not par_chapitre:
            rapport.motif_d_arret = (
                "contradictions sans fautif prouvé : signalées, non corrigées"
            )
            return rapport
        for numero in sorted(par_chapitre)[:MAX_CHAPITRES_RETOUCHES]:
            if not peut_payer():
                break
            chapitre = job.chapters.filter(chapter_number=numero).first()
            if chapitre is not None and retoucher(chapitre, par_chapitre[numero]):
                rapport.chapitres_retouches.append(numero)
        if not rapport.chapitres_retouches:
            rapport.motif_d_arret = "aucune retouche appliquée"
            return rapport
        # Le rejeu lit le texte RETOUCHÉ : c'est lui qui dit ce qui reste, pas
        # le compte des retouches (règles 3 et 9). Tant qu'il n'a pas parlé,
        # les contradictions du départ restent écrites au dossier.
        if not peut_payer():
            rapport.motif_d_arret = "retouché, non rejugé : budget du dossier épuisé"
            return rapport
        rejeu = juger(job, client=client)
        if rejeu is None:
            rapport.motif_d_arret = "retouché, non rejugé : rejeu illisible"
            return rapport
        rapport.tronque = rapport.tronque or rejeu.tronque
        if not rejeu.a_confronter:
            # Personne n'a relu : ce n'est pas « levé » (règle 1).
            rapport.motif_d_arret = "retouché, non rejugé : plus rien à confronter"
            return rapport
        rapport.restantes = [c.en_clair() for c in rejeu.contradictions]
        rapport.ecartees += rejeu.ecartees
        rapport.motif_d_arret = (
            "contradictions levées" if not rapport.restantes
            else "contradictions restantes après retouche"
        )
    except Exception:  # noqa: BLE001 — un contrôle en panne ne tue pas la relecture
        _log.exception("Cohérence entre chapitres impossible (job %s)", job.id)
        rapport.juge = False
        rapport.motif_d_arret = "contrôle en panne"
    return rapport

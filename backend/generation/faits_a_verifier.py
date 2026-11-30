"""Les noms et les affirmations du livrable que le dossier ne contient pas.

## Le défaut, relevé par la gérante

Business plan GramGold `e24f20dd` (30/11/2026) : « l'outil invente des
faits — c'est le plus grave pour un document envoyé à des banques ». Une
personne qui n'existe pas (« formaliser le rôle de Rony » ; le porteur
s'appelle Mikaël), « faisabilité confirmée » pour un fabricant seulement
contacté, des banques « déjà consultées ». Rien de cela n'était dans le
brief, les documents du porteur ni les sources.

## Ce que ce module fait, et ce qu'il ne fait pas

Il SIGNALE, dans le fichier de contrôle de la gérante, chaque nom propre et
chaque affirmation d'avancement du livrable qu'il ne retrouve pas dans le
dossier. Il ne bloque rien : repérer un nom propre en français se trompe
souvent (un mot en tête de cellule, une marque citée par une source qu'on n'a
plus), et un faux positif au gate ferait réécrire — et payer — un chapitre
juste. La prévention est en amont, dans la consigne du rédacteur
(« AUCUN FAIT QUI NE SOIT DANS LE DOSSIER », `REGLES_DE_FOND`) ; ceci est le
filet, lu par un humain.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

_MAJ = "A-ZÉÈÀÂÎÔÛÇ"

#: Un nom propre : un mot à majuscule qui porte AUSSI une minuscule (un sigle
#: tout en capitales est une catégorie à part, trop souvent juridique ou
#: technique), éventuellement suivi d'autres (« Argor-Heraeus », « Comptoir
#: National de l'Or »).
_NOM = re.compile(
    rf"\b[{_MAJ}][\w’'-]*[a-zà-ÿ][\w’'-]*"
    rf"(?:\s+(?:de\s+l['’]|de\s+la\s+|du\s+|des\s+|d['’]|et\s+|&\s+)?[{_MAJ}][\w’'-]+)*"
)

#: Une élision en tête de nom (« L'affineur », « D'après ») : l'article tombe,
#: et le mot qui reste ouvre la phrase.
_ELISION = re.compile(r"^(?:[LlDdJjQqSsNnMmCc]|Qu)['’]")

#: Les mots qu'une majuscule ne rend pas propres.
_COMMUNS = frozenset(
    """
    le la les un une des de du au aux ce cet cette ces nous notre nos vous votre vos
    il elle ils elles on je mon ma mes son sa ses leur leurs chaque tout toute tous
    toutes aucun aucune si mais et ou donc or ni car pour par avec sans sur sous dans
    en qu que qui quoi dont où quand comme selon après avant depuis entre
    enfin ainsi alors cependant pourtant puis ensuite également aussi plus moins très
    janvier février mars avril mai juin juillet août septembre octobre novembre décembre
    lundi mardi mercredi jeudi vendredi samedi dimanche
    france français française françaises europe européen européenne union
    état source sources chapitre annexe annexes tableau figure section
    année années mois total synthèse conclusion introduction
    deux trois quatre cinq six sept huit neuf vingt cent mille
    """.split()
)

#: Ce qu'un livrable affirme de l'avancement d'une démarche avec un tiers :
#: c'est là que s'invente le « faisabilité confirmée ». Des FORMULES, pas des
#: mots seuls — « garanti » ou « validé » se disent de mille choses.
_AVANCEMENT = re.compile(
    r"faisabilit\w*\s+confirm\w*"
    r"|d[ée]j[àa]\s+(?:consult|rencontr|contact|sollicit|approch|valid)\w*"
    r"|(?:banques?|établissements?|financeurs?|partenaires?)\s+(?:d[ée]j[àa]\s+)?consult\w*"
    r"|accord\s+de\s+principe|lettre\s+d['’]intention"
    r"|(?:devis|contrat|partenariat|convention|mission)\s+(?:de\s+\w+\s+)?(?:sign|accept|conclu)\w*"
    r"|inclus[es]?\s+dans\s+(?:l['’]|le\s+|la\s+|notre\s+|son\s+|leur\s+)?"
    r"(?:offre|abonnement|prix|forfait|devis)"
    r"|intégré\w*\s+au\s+devis"
    r"|(?:connexion|intégration|interfaçage)\s+(?:pr[ée]vue|établie|en\s+place)",
    re.IGNORECASE,
)


def _plat(texte: str) -> str:
    """Minuscules, sans accents ni ponctuation : « Argor-Heraeus » = « argor heraeus »."""
    sans = unicodedata.normalize("NFKD", texte.casefold())
    sans = "".join(c for c in sans if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", sans))


def _textes(valeur: Any) -> list[str]:
    """Les chaînes d'une structure (brief, socle), sans passer par le JSON :
    le retour à la ligne échappé y collait deux mots (« npennylane »)."""
    if isinstance(valeur, str):
        return [valeur]
    if isinstance(valeur, dict):
        return [t for v in valeur.values() for t in _textes(v)]
    if isinstance(valeur, (list, tuple)):
        return [t for v in valeur for t in _textes(v)]
    return [str(valeur)] if valeur is not None else []


def corpus_du_dossier(job: Any) -> str:
    """Tout ce que le dossier contient : brief, documents du porteur, recherche,
    socle (ses libellés et ses sources). Aplati pour la comparaison."""
    morceaux: list[str] = []
    try:
        from intake.models import IntakeSubmission  # noqa: PLC0415

        soumission = IntakeSubmission.objects.filter(order=job.order).first()
        if soumission is not None:
            morceaux.extend(_textes(soumission.normalized_variables or {}))
    except Exception:  # noqa: BLE001 — un corpus partiel reste un corpus
        pass
    for document in job.documents_client.all():
        morceaux.append(document.texte or "")
    morceaux.append(getattr(job, "research_brief", "") or "")
    try:
        contenu = job.socle.contenu
    except Exception:  # noqa: BLE001 — dossier sans socle
        contenu = None
    if contenu:
        morceaux.extend(_textes(contenu))
    return _plat("\n".join(morceaux))


@dataclass(frozen=True)
class FaitAVerifier:
    chapitre: int
    element: str
    phrase: str


#: Une cellule de tableau, un libellé avant « : » ou « — », une puce ouvrent
#: aussi une phrase : leur premier mot porte une majuscule de position.
_PHRASE = re.compile(r"[^.!?\n|:—•]+[.!?]?")


def faits_a_verifier(numero: int, texte: str, corpus: str) -> list[FaitAVerifier]:
    """Les noms propres et les affirmations d'avancement absents du dossier."""
    mots_du_corpus = set(corpus.split())
    communs = {_plat(m) for m in _COMMUNS}
    trouves: list[FaitAVerifier] = []
    vus: set[str] = set()
    for morceau in _PHRASE.finditer(texte or ""):
        phrase = morceau.group(0)
        if not phrase.strip():
            continue
        debut = len(phrase) - len(phrase.lstrip(" \t0123456789.)-"))
        lisible = " ".join(phrase.split())
        for nom in _NOM.finditer(phrase):
            element = _ELISION.sub("", nom.group(0)).strip(" ’'-")
            mots = [m for m in _plat(element).split() if m not in communs and len(m) > 2]
            if not mots:
                continue
            # Un mot seul en tête de phrase est d'abord un mot de la langue.
            if nom.start() <= debut + 2 and len(mots) == 1:
                continue
            cle = " ".join(mots)
            if cle in vus:
                continue
            # Un nom dont AUCUN mot n'apparaît dans le dossier : à vérifier.
            if not any(m in mots_du_corpus for m in mots):
                vus.add(cle)
                trouves.append(FaitAVerifier(numero, element, lisible))
        avance = _AVANCEMENT.search(phrase)
        # L'affirmation est reprise du dossier si sa formule y figure telle
        # quelle ; sinon elle est à vérifier.
        if avance and _plat(avance.group(0)) not in corpus and lisible not in vus:
            vus.add(lisible)
            trouves.append(FaitAVerifier(numero, avance.group(0), lisible))
    return trouves


def faits_du_livrable(job: Any) -> list[FaitAVerifier]:
    """Pour tout le livrable : chaque chapitre lu, la fiche projet exceptée
    (elle ne part pas chez le client)."""
    from .models import ChapterStatus  # noqa: PLC0415

    corpus = corpus_du_dossier(job)
    if not corpus:
        return []
    faits: list[FaitAVerifier] = []
    for chapitre in job.chapters.filter(status=ChapterStatus.DONE).order_by("chapter_number"):
        if chapitre.chapter_number == 0:
            continue
        faits.extend(faits_a_verifier(chapitre.chapter_number, chapitre.content or "", corpus))
    return faits

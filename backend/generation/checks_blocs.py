"""Contrôles inter-blocs — méthode Evangeline (manuel juillet 2026).

Le manuel EVKHA definit 11 CHECKs qui structurent la generation d'une EM :

- CHECK INITIAL (§2, p. 3) : validation de la fiche projet avant chapitre 1.
- CHECK 1 a 9 (§6, pp. 8-16) : un contrôle après chaque bloc de chapitres.
- CHECK FINAL (§6, p. 17) : dix items a valider avant la livraison.

Chaque CHECK reprend telles quelles les questions rédigées par Evangeline.
Un appel Claude Sonnet joue le role du relecteur humain : lit la fiche projet
enrichie et les chapitres du bloc, vérifié chaque question, rend un verdict
`pass` / `fix` + une note corrective + les points a enrichir dans la fiche.

Ce module remplace la constellation de checks regex de `checks_post_rendu.py`
et `checks_evangeline.py`. Le manuel dit explicitement : « entre 2/3 chapitres
je lui demande de bien checker que tout soit coherent, les chiffres bons, le
texte fluide puis je lui dis de continuer ». La regex ne sait pas juger la
fluidite ; le relecteur Sonnet, si.

Les gardes-catastrophe (chapitre avorte, troncature, URL bidon, marqueur
pipeline dans le rendu, taux en plage) restent des checks deterministes,
appliques a cote — voir Vague 3 pour le nettoyage des anciens modules.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.utils import timezone

from core.dates import date_francaise
from integrations.claude import ClaudeClient, get_claude_client  # type: ignore[attr-defined]

from .coherence import (
    client_facts_as_context,
    enrichir_fiche_apres_check,
    generated_facts_as_context,
)
from .models import ChapterGeneration, GenerationJob

_log = logging.getLogger(__name__)

# ── Definition des blocs (source : manuel §6 p. 7) ──────────────────────────


@dataclass(frozen=True)
class BlocDefinition:
    """Un bloc regroupe 1 a 3 chapitres contrôles par un même CHECK."""

    identifiant: str  # "INITIAL", "A", "B", ..., "J", "FINAL"
    check_numero: str  # "INITIAL", "1", ..., "9", "FINAL"
    intitule: str  # texte affiche dans la note
    chapitres: tuple[int, ...]  # numeros de chapitres (vide pour INITIAL)
    focus: str  # objectif du controle (une phrase)
    questions: tuple[str, ...]  # questions verbatim du manuel


# Ordre canonique du manuel. Le CHECK INITIAL n'a pas de chapitre : il
# valide la fiche projet avant la generation du chapitre 1.
BLOCS: tuple[BlocDefinition, ...] = (
    BlocDefinition(
        identifiant="INITIAL",
        check_numero="INITIAL",
        intitule="Validation de la fiche projet",
        chapitres=(),
        focus="Avant d'autoriser le chapitre 1, vérifier que la fiche projet "
              "est complete et fidele a la demande du client.",
        questions=(
            "La demande du client a-t-elle ete entierement lue et comprise ?",
            "Le marche etudie correspond-il a l'activité reelle, sans confusion "
            "de secteur ?",
            "Les zones géographiques sont-elles exactes et adaptees au projet ?",
            "Toutes les questions du client sont-elles inscrites dans la fiche ?",
            "Des contradictions ou informations critiques manquantes doivent-elles "
            "etre clarifiees ?",
            "Le niveau de langage et le type de lecteur final sont-ils bien "
            "compris ?",
        ),
    ),
    BlocDefinition(
        identifiant="A",
        check_numero="1",
        intitule="Fondations du marche",
        chapitres=(1, 2),
        focus="Verrouiller le marche, les zones et les chiffres-fondations "
              "avant tout le reste.",
        questions=(
            "Les chapitres 1 et 2 traitent-ils exactement le bon marche, le bon "
            "secteur et les bonnes zones géographiques ?",
            "Toutes les demandes importantes du client sont-elles toujours prises "
            "en compte ?",
            "Les tailles de marche, taux de croissance, projections et les "
            "trois niveaux de marche (marche total, marche accessible, chiffre "
            "d'affaires vise) sont-ils sources, dates, definis et coherents ?",
            "Les graphiques reprennent-ils exactement les mêmes valeurs que le "
            "texte ?",
            "Les estimations sont-elles expliquees sans présenter une deduction "
            "comme une donnée officielle ?",
        ),
    ),
    BlocDefinition(
        identifiant="B",
        check_numero="2",
        intitule="Direction de l'etude",
        chapitres=(3,),
        focus="Vérifier que la segmentation prolonge naturellement les fondations "
              "et repond a la demande.",
        questions=(
            "Les segments retenus correspondent-ils reellement a la zone, a "
            "l'offre et au modele du client ?",
            "Les cibles prioritaires repondent-elles a la demande formulee dans "
            "le questionnaire ?",
            "La redaction reste-t-elle humaine, fluide, accessible et sans "
            "jargon ?",
            "Le chapitre 3 prolonge-t-il naturellement les chapitres 1 et 2, sans "
            "repetition ni contradiction ?",
            "Les questions normales d'un porteur de projet dans ce domaine "
            "commencent-elles a recevoir une reponse ?",
        ),
    ),
    BlocDefinition(
        identifiant="C",
        check_numero="3",
        intitule="Distinction present / avenir",
        chapitres=(4, 5),
        focus="S'assurer que les avantages/contraintes du present sont bien "
              "distingues des defis/opportunités du futur.",
        questions=(
            "Les avantages et contraintes actuels sont-ils bien separes des "
            "defis et opportunités futurs ?",
            "Chaque point est-il specifique au secteur et relie au projet, plutot "
            "que generique ?",
            "Les chapitres 4 et 5 evitent-ils les repetitions et les listes "
            "artificielles ?",
            "Un tableau, une matrice ou un encadre utile a-t-il ete prevu dans "
            "ce bloc ?",
        ),
    ),
    BlocDefinition(
        identifiant="D",
        check_numero="4",
        intitule="Reglementation securisee",
        chapitres=(6,),
        focus="Vérifier que la réglementation citee est officielle, actuelle "
              "et applicable, sans se substituer a un professionnel du droit.",
        questions=(
            "Les textes et organismes cites sont-ils officiels, actuels et "
            "applicables au bon pays ?",
            "Les obligations sont-elles distinguees des recommandations ?",
            "Les couts, delais, démarches et risques de non-conformite sont-ils "
            "expliques lorsqu'ils sont connus ?",
            "Aucune affirmation ne remplace-t-elle l'avis d'un professionnel du "
            "droit, de la fiscalite ou de la conformite ?",
        ),
    ),
    BlocDefinition(
        identifiant="E",
        check_numero="5",
        intitule="Horizons 2026-2030",
        chapitres=(7, 8),
        focus="Contrôler que le court terme reste observable et que le long "
              "terme reste des scenarios argumentes, sans casser les fondations.",
        questions=(
            "Les tendances 2026-2027 sont-elles récentes, observables et utiles "
            "pour le lancement ?",
            "Les perspectives a 2030 sont-elles présentées comme des projections "
            "ou des scenarios, jamais comme des certitudes ?",
            "Les taux et montants utilises restent-ils identiques aux "
            "chiffres-fondations ?",
            "Les implications concretes pour le projet sont-elles clairement "
            "formulees ?",
            "Un visuel utile permet-il de comprendre l'evolution dans le temps ?",
        ),
    ),
    BlocDefinition(
        identifiant="F",
        check_numero="6",
        intitule="Chiffres, clients et usages",
        chapitres=(9, 10, 11),
        focus="Vérifier que les 12 chiffres cles, la clientele et les personas "
              "sont fondes sur les registres validees et coherents entre eux.",
        questions=(
            "Les 12 chiffres cles proviennent-ils tous des fondations ou de "
            "chapitres déjà valides ?",
            "Le chapitre 10 repond-il clairement a : qui achete, quoi, a quelle "
            "frequence, a quel prix, pourquoi et par quel canal ?",
            "Les deux personas decoulent-ils des segments et comportements "
            "analyses, sans details inventes ni cliches ?",
            "Les prix, frequences, budgets et comportements ne se "
            "contredisent-ils pas d'un chapitre a l'autre ?",
            "La presentation reste-t-elle rédigée et agreable, sans succession "
            "de listes ?",
        ),
    ),
    BlocDefinition(
        identifiant="G",
        check_numero="7",
        intitule="Risques et viabilite",
        chapitres=(12, 13, 14),
        focus="S'assurer que la cartographie des risques reflete l'analyse et "
              "que la viabilite s'appuie sur les elements déjà verrouilles.",
        questions=(
            "La cartographie reprend-elle exactement les risques analyses au "
            "chapitre 12 ?",
            "Les probabilites, impacts et priorites sont-ils coherents entre le "
            "texte et la matrice ?",
            "L'avis de viabilite repose-t-il sur le chiffre d'affaires vise, "
            "les ressources, la "
            "cible, la réglementation et le cycle de vente ?",
            "L'analyse reste-t-elle neutre, y compris si le potentiel est "
            "fragile ou conditionnel ?",
            "Aucun previsionnel financier ou résultat de rentabilite n'a-t-il "
            "ete invente ?",
        ),
    ),
    BlocDefinition(
        identifiant="H",
        check_numero="8",
        intitule="Visuels, offre et geographie",
        chapitres=(15, 16, 17),
        focus="Vérifier que les visuels reprennent les chiffres valides et que "
              "l'analyse géographique se justifie par des critères objectifs.",
        questions=(
            "Tous les graphiques et tableaux reprennent-ils les chiffres valides, "
            "avec titre, unite, période et source courte ?",
            "L'analyse offre/demande reste-t-elle une étude de marche, sans "
            "devenir une étude détaillée de la concurrence ?",
            "Les zones prioritaires sont-elles justifiees par des critères "
            "objectifs et coherentes avec la demande du client ?",
            "Les chapitres 15 a 17 apportent-ils une lecture nouvelle sans "
            "repeter les mêmes paragraphes ?",
            "Le document contient-il un rythme visuel agreable, sans surcharge "
            "ni elements decoratifs inutiles ?",
        ),
    ),
    BlocDefinition(
        identifiant="I",
        check_numero="9",
        intitule="Analyse transformee en decision",
        chapitres=(18, 19, 20),
        focus="Vérifier que la SWOT, les recommandations et la conclusion "
              "racontent une seule histoire coherente et repondent au client.",
        questions=(
            "Chaque element de la SWOT provient-il d'un chapitre precedent ?",
            "Les recommandations sont-elles concretes, hierarchisees, realistes "
            "et directement reliées aux constats ?",
            "La conclusion repond-elle aux demandes du client sans ajouter de "
            "chiffre, risque ou conseil nouveau ?",
            "L'ensemble raconte-t-il une seule histoire coherente, du marche "
            "mondial jusqu'aux decisions du porteur ?",
            "Toutes les questions explicites et implicites du porteur de projet "
            "ont-elles une reponse claire ?",
        ),
    ),
    BlocDefinition(
        identifiant="J",
        check_numero="FINAL",
        intitule="Contrôle final avant livraison",
        chapitres=(21, 22),
        focus="Vérifier que tout le dossier est pret a etre remis au client.",
        questions=(
            "Toutes les sources utilisees figurent une seule fois dans le "
            "chapitre 21, avec organisme, titre, année et lien vérifié ?",
            # Les quatre questions qui suivent sont celles que le manuel de
            # juillet 2026 AJOUTE a son controle final. Sans elles, un dossier
            # de douze sources datees de 2019, sans annexe, passait le controle.
            "La quantite et la diversite des sources sont-elles coherentes avec "
            "la profondeur de l'étude — 35 a 60 references distinctes et utiles, "
            "reparties sur plusieurs familles ?",
            "Les chiffres decrivant la situation actuelle privilegient-ils "
            "2024-2026 ou la derniere année reellement disponible, les données "
            "plus anciennes etant clairement justifiees ?",
            "Les projections portent-elles sur un horizon coherent, generalement "
            "2026-2030, et restent-elles distinguees des données observees ?",
            "L'annexe « Reponses essentielles au client — en un coup d'oeil » "
            "reprend-elle toutes les demandes explicites et les questions "
            "essentielles du porteur, sans y introduire aucun chiffre nouveau ?",
            "Les estimations importantes expliquent sobrement leur méthode, "
            "leurs hypotheses et leurs limites ?",
            "Les 21 chapitres et l'annexe sont presents dans le bon ordre et "
            "forment une lecture continue ?",
            "Tous les chiffres, dates, unites, devises, definitions et graphiques "
            "correspondent a la fiche enrichie ?",
            "Toutes les demandes du client ont une reponse identifiable dans "
            "l'etude ?",
            "Aucun jargon inutile, phrase d'IA, repetition excessive, troncature, "
            "placeholder ou lien casse ne subsiste ?",
            "Le logo, les couleurs EVKHA, les titres, les tableaux, les encadres "
            "et les visuels sont-ils homogenes ?",
            "Un ancrage visuel utile apparait-il tous les deux ou trois "
            "chapitres, sans surcharger le document ?",
            "Le DOCX et le PDF presenteront-ils le même contenu, sans page vide "
            "ni tableau coupe ?",
            "Le document final ne depasse-t-il pas 80 pages ?",
        ),
    ),
)


BLOCS_PAR_IDENTIFIANT: dict[str, BlocDefinition] = {b.identifiant: b for b in BLOCS}


# Marqueur pose dans OperationalIncident.details quand un CHECK de bloc reste
# en echec apres retry. Le gate de livraison s'en sert pour BLOQUER l'envoi.
# Manuel EVKHA p.8-16 (repete apres chaque bloc) : « Si une reponse est non :
# corriger le bloc concerne, refaire le controle, puis seulement continuer. »
# Et p.17 : « La livraison est possible uniquement lorsque le fond, les
# chiffres, les demandes client, les sources, la continuite et la presentation
# sont tous valides. » Un CHECK non resolu = pas de livraison automatique.
# L'admin qui resout l'incident (statut RESOLVED) debloque la livraison.
INCIDENT_TYPE_CHECK_BLOC = "check_bloc_non_resolu"


# ── Resultat d'un CHECK ─────────────────────────────────────────────────────


@dataclass
class PointAEnrichir:
    """Un fait identifie par le CHECK a persister dans la fiche projet."""

    cle: str
    valeur: str


@dataclass
class CheckResult:
    """Retour d'un appel a `check_bloc`."""

    bloc_identifiant: str
    verdict: str  # "pass" | "fix"
    note_corrective: str = ""
    points_a_enrichir: list[PointAEnrichir] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""
    raw_response: str = ""
    # Nombre de consultations de l'advisor pendant ce CHECK. 0 sur un bloc
    # conseille = l'executeur a estime pouvoir trancher seul.
    advisor_calls: int = 0
    # Vrai quand le relecteur n'a rendu AUCUN verdict exploitable : reponse
    # illisible, ou « fix » sans un seul defaut nomme. Le bloc reste bloque
    # (`est_ok` faux — regle 1), mais sa note n'est pas une consigne : personne
    # n'a constate de defaut, et rien ne doit etre reecrit sur cette base.
    non_juge: bool = False

    @property
    def est_ok(self) -> bool:
        return self.verdict == "pass"


# ── Prompt system + user ────────────────────────────────────────────────────


_SYSTEM_PROMPT_CHECK = (
    "Tu es le RELECTEUR EVKHA. Tu appliques a la lettre la méthode "
    "d'Evangeline (manuel juillet 2026, section 6). "
    "Ton role : vérifier, après un bloc de chapitres, que chaque question du "
    "CHECK est satisfaite. Tu ne rédige pas les chapitres, tu les evalues. "
    "Tu es exigeant mais juste : un verdict 'fix' declenche une "
    "regeneration couteuse ; ne le rends que sur des defauts reels et "
    "actionnables. Un verdict 'pass' laisse passer le bloc. "
    # Cliente, 29/10/2026 : « un langage simple, a la portee de tout le
    # monde ». Les chapitres ecrivent desormais « marche total », « marche
    # accessible », « chiffre d'affaires vise ». Un relecteur qui redemanderait
    # les sigles ferait reecrire, et payer, le jargon qu'on vient de retirer.
    "LANGAGE SIMPLE : l'étude ecrit volontairement « le marche total », « le "
    "marche accessible » et « le chiffre d'affaires vise » ; les sigles TAM, "
    "SAM et SOM n'apparaissent qu'au chapitre qui les pose. Ne demande JAMAIS "
    "d'ajouter un sigle, un anglicisme ou un terme d'analyste. Demande au "
    "contraire de remplacer tout terme qu'un porteur de projet novice ne "
    "comprendrait pas a la premiere lecture. "
    # Bêta-testeur, 11/12/2026, étude `8d7c66a6` : le relecteur a laissé passer
    # un plan de lancement et « 500 clients » pour un brief qui demandait une
    # étude exploratoire, et une échéance du 2 août 2026 présentée comme à venir
    # dans un document du 10 décembre. Ce sont des erreurs de FOND : elles
    # valent « fix », au même titre qu'un chiffre faux.
    "LA FICHE « BESOIN DU CLIENT », quand elle figure dans le dossier, est LA "
    "lecture de la demande : le redacteur est parti d'elle, juge-le sur elle "
    "et sur rien d'autre. Ne lui oppose pas une autre interpretation de ce que "
    "le client voulait. "
    "FIDELITE A LA DEMANDE : un produit, un lancement, un nombre de clients, un "
    "prix ou un objectif de chiffre d'affaires PRETE au client alors que sa "
    "demande ne le porte pas est une erreur de fond — releve-la. Quand la "
    "demande est une lecture du marche, le chiffre d'affaires vise n'est qu'un "
    "repere illustratif pour un nouvel entrant : il ne doit ni etre appele "
    "« l'objectif », ni fonder une recommandation. De meme, une echeance "
    "anterieure a la DATE DU DOCUMENT et ecrite comme une etape a venir est "
    "une erreur de fond. "
    # Corpus relu le même jour : le relecteur réclamait des sources « pour
    # atteindre au moins 35 » — le rédacteur ne peut pas en inventer, il en
    # ajoutait donc hors sujet (antidumping, portage salarial), et le bloc
    # restait bloqué. Une demande que la réécriture ne peut pas satisfaire
    # n'est pas une consigne.
    "NE DEMANDE QUE CE QU'UNE REECRITURE PEUT FAIRE : le redacteur n'a que le "
    "dossier et les sources deja collectees. Ne demande jamais d'ajouter des "
    "sources pour atteindre un nombre, ni une donnee que rien dans le dossier "
    "ne fournit ; demande au contraire de retirer une source qui ne porte "
    "aucun chiffre ni fait du document. "
    "Reponds toujours en JSON strict, aucun texte hors du bloc JSON."
)


_MAX_CONTENU_PAR_CHAPITRE = 6000  # caracteres — on tronque pour tenir dans le contexte


#: La balise d'un graphique, telle que `chapitres.runner` l'écrit dans le
#: contenu d'un chapitre : le type, le titre, et les IDENTIFIANTS des données
#: de référence que le moteur de rendu ira chercher.
_BALISE_GRAPHIQUE = re.compile(
    r"<!--\s*graphique:(?P<type>[\w-]+)\s+titre=\"(?P<titre>.*?)\"\s+donnees=\"[^\"]*\"\s*-->"
)


def _sans_identifiants_de_graphique(corps: str) -> str:
    """Le chapitre tel que le LECTEUR le verra, pour ce qui est des graphiques.

    Corpus de production relu le 11/12/2026 : les trois dernières études de
    marché (`8d7c66a6`, `5438a832`, `b41aaad4`) sont restées bloquées sur la
    même note — « dans la balise du graphique entonnoir, remplacer les
    variables tam,sam,som par des noms en langage simple ». Or ces noms sont
    les identifiants du socle : le schéma du chapitre n'en accepte pas d'autres,
    et le lecteur ne les voit jamais — il voit une figure. Le relecteur jugeait
    notre notation de stockage, et réclamait une correction qu'aucune
    réécriture ne peut faire (règle 2 : un motif introuvable dans le document).

    On lui montre donc ce qui sera lu : qu'il y a une figure, et son titre.
    """
    return _BALISE_GRAPHIQUE.sub(
        lambda m: (
            f"[FIGURE ({m['type']}) — « {m['titre']} ». Dessinée par le moteur "
            "de rendu à partir des données de référence : seuls ce titre et la "
            "figure sont lus.]"
        ),
        corps,
    )


def _extrait_chapitre(chapitre: ChapterGeneration) -> str:
    """Renvoie un extrait compact du chapitre, adapte au relecteur.

    La coupe se fait sur des sauts de ligne, jamais au milieu d'un mot : en
    generation reelle (job 4c573e40, ch. 21), la coupe brute tombait dans le
    titre d'une source et le relecteur signalait « le titre s'arrete a
    "Intelligen…" » comme un defaut du livrable. C'etait notre propre coupe.
    """
    corps = _sans_identifiants_de_graphique((chapitre.content or "").strip())
    if len(corps) <= _MAX_CONTENU_PAR_CHAPITRE:
        return corps

    moitie = _MAX_CONTENU_PAR_CHAPITRE // 2
    # Reculer / avancer jusqu'au saut de ligne le plus proche pour ne couper
    # ni un mot, ni une ligne de tableau, ni une entree de source.
    fin_debut = corps.rfind("\n", 0, moitie)
    if fin_debut == -1:
        fin_debut = moitie
    debut_fin = corps.find("\n", len(corps) - moitie)
    if debut_fin == -1:
        debut_fin = len(corps) - moitie

    return (
        corps[:fin_debut].rstrip()
        + "\n\n[... COUPE PAR L'OUTIL DE RELECTURE — passage central du "
          "chapitre non transmis. Ce n'est PAS un defaut du livrable : ne le "
          "signale pas comme une troncature ou une source incomplete ...]\n\n"
        + corps[debut_fin:].lstrip()
    )


def _formater_chapitres(
    chapitres: list[ChapterGeneration], *, entiers: bool = False
) -> str:
    """`entiers` : le texte complet, sans la coupe du milieu.

    Exigé quand le verdict peut FERMER un incident (rejeu) : coupé, le passage
    reproché peut glisser dans la partie non transmise, et le relecteur rendre
    « pass » sur un défaut toujours présent (règle 9).
    """
    if not chapitres:
        return "(aucun chapitre a contrôler pour ce bloc — CHECK sur la fiche projet uniquement)"
    parts: list[str] = []
    for chap in chapitres:
        corps = (
            _sans_identifiants_de_graphique((chap.content or "").strip())
            if entiers else _extrait_chapitre(chap)
        )
        parts.append(
            f"### Chapitre {chap.chapter_number} — {chap.chapter_title}\n\n{corps}"
        )
    return "\n\n---\n\n".join(parts)


def _formater_questions(questions: tuple[str, ...]) -> str:
    return "\n".join(f"{i}. {q}" for i, q in enumerate(questions, start=1))


# CHECK FINAL — certaines questions portent sur le RENDU final (DOCX/PDF,
# nombre de pages), etape post-redaction que le relecteur ne peut PAS observer
# depuis des extraits de texte (eux-memes tronques). Sans cadrage, le relecteur
# repond "non/partiel" par prudence et declenche une regeneration inutile et
# couteuse. On borne : ces questions ne fondent un 'fix' que si le TEXTE lui-meme
# porte un defaut visible (tableau geant qui cassera, troncature, placeholder).
# La limite reelle des 80 pages est deja tenue en amont par le budget de mots
# (phase 19) et le renderer ; la parite DOCX/PDF est garantie par le renderer.
_ADDENDUM_CHECK_FINAL = (
    "\n\n## CADRAGE DES QUESTIONS DE RENDU (CHECK FINAL)\n"
    "Certaines questions portent sur le rendu final (parite DOCX/PDF, pages "
    "vides ou tableaux coupes, limite de 80 pages). Ce rendu est produit APRÈS "
    "cette relecture, par un moteur de mise en page : tu ne le vois pas ici, et "
    "les extraits de chapitres sont parfois tronques. Ne reponds 'non' ou "
    "'partiel' a ces questions QUE si le TEXTE que tu lis contient déjà un "
    "defaut observable (tableau manifestement trop large, contenu tronque, "
    "placeholder, lien casse). N'invente pas un problème de pagination, de "
    "conversion DOCX/PDF ou de depassement de 80 pages que tu ne peux pas "
    "constater dans le texte : la longueur et la parite sont garanties en amont. "
    "En l'absence d'indice textuel, reponds 'oui' a ces questions."
)


# CHECK INITIAL — le manuel p.3 fait porter le controle sur LA FICHE PROJET
# redigee (« Si la fiche projet est complete, coherente et fidele a la demande,
# commencer le chapitre 1 »), pas sur le brief brut. Le relecteur recoit donc le
# chapitre 0 comme document a valider, sous un titre explicite : sans lui, il
# reclamait de « collecter » des elements deja presents dans la fiche et
# bloquait la generation a tort.
_ADDENDUM_CHECK_INITIAL = (
    "\n\n## CADRAGE DU CHECK INITIAL\n"
    "Le document a valider est la FICHE PROJET RÉDIGÉE ci-dessus, pas le brief "
    "brut du client. Juge-la telle qu'elle est ecrite : si une information est "
    "présenté dans la fiche, la question correspondante est 'oui', même si elle "
    "est formulee autrement que dans la demande du client. Ne demande pas de "
    "collecter une donnée qui y figure déjà. Un point que le client n'a pas "
    "fourni et qui n'est pas indispensable pour rediger le chapitre 1 (budget "
    "de l'étude, delai, forme juridique encore a arbitrer) n'est PAS un defaut "
    "des lors que la fiche le signale honnetement comme non specifie ou "
    "provisoire. Une information qui figure dans les RÉPONSES DU CLIENT AU "
    "QUESTIONNAIRE vient du client : ne demande JAMAIS de la retirer de la "
    "fiche, ni de la marquer comme hypothèse ou estimation, même si elle "
    "n'apparaît pas parmi les données verrouillées — celles-ci ne reprennent "
    "que quelques chiffres. "
    "Ne reponds 'non' ou 'partiel' que si la fiche est reellement "
    "incomplete, contradictoire ou infidele a la demande — auquel cas la "
    "generation sera stoppee et un humain devra intervenir. "
    # Corpus de production re-mesuré le 19/11/2026 : le CHECK INITIAL bloque 8
    # des 11 derniers dossiers, avec des notes comme « remplacer "B2C" par une
    # formulation simple » ou « réécrire la ligne Zone pour reprendre la
    # formulation du client ». La fiche projet n'est PAS dans le document livré
    # (`chapitres.runner._bloc_resumes`) : le lecteur ne la lit jamais, et un
    # motif de blocage qu'il ne peut pas trouver dans son document ne se corrige
    # pas (règle 2). Le langage simple se juge sur les chapitres publiés.
    "LA FICHE PROJET N'EST PAS PUBLIEE : c'est le cadrage interne dont partent "
    "les chapitres, le client ne la lit pas. Sa FORME ne te concerne donc pas — "
    "un sigle, un terme de metier (« B2C », « B2B »), une tournure, l'ordre des "
    "lignes, une reformulation de ce que le client a ecrit ne sont jamais un "
    "defaut ici. Seul le FOND compte, parce qu'il se propagera a vingt "
    "chapitres : une information fausse, une donnee que les reponses du client "
    "dementent, un chiffre attribue au client qu'il n'a pas donne, un element "
    "indispensable absent. "
    # Génération `29d59ae9` (19/11/2026) : voir `_donnees_verifiees`.
    "Un chiffre de la fiche qui figure dans les DONNEES VERIFIEES DU DOSSIER "
    "n'est PAS invente : il a ete recherche et valide avant la redaction, et "
    "les chapitres s'appuieront sur lui. Ne demande ni de le retirer, ni de le "
    "sourcer, ni de le remplacer par un chiffre du client. Seul un chiffre qui "
    "n'est NI dans les reponses du client NI dans ces donnees verifiees est un "
    "chiffre sans origine. "
    # Rejeu `3253093a` (11/12/2026), bloqué sur ce seul motif : « ajouter une
    # rubrique qui mentionne la base concurrentielle de 17 acteurs » et « une
    # phrase indiquant que le chiffre d'affaires visé n'est qu'un repère ».
    # Les deux étaient DÉJÀ transmis à chaque chapitre — la liste en tête du
    # brief de recherche, le statut de repère dans le libellé du socle — et le
    # document les respectait. Le relecteur jugeait « absent » ce qu'il ne
    # voyait pas, faute de savoir par où cela passait (règle 2).
    "LA FICHE N'EST PAS LE SEUL CANAL : chaque chapitre recoit AUSSI les "
    "DONNEES VERIFIEES DU DOSSIER avec leur libelle exact, et la liste "
    "« CE QUE CHAQUE CHAPITRE RECOIT EN PLUS DE LA FICHE » quand elle figure "
    "ci-dessus. Un element qui s'y trouve — un acteur nomme par le client, le "
    "statut « repere illustratif » d'un chiffre — n'est PAS absent du "
    "cadrage : ne demande jamais de l'ajouter a la fiche."
)


def _transmis_hors_fiche(job: GenerationJob) -> str:
    """Ce que les chapitres reçoivent sans passer par la fiche projet."""
    from .research import lignes_nommees_du_brief  # noqa: PLC0415

    lignes = lignes_nommees_du_brief(job.research_brief or "")
    if not lignes:
        return ""
    return f"## CE QUE CHAQUE CHAPITRE RECOIT EN PLUS DE LA FICHE\n{lignes}\n\n"


def _donnees_verifiees(job: GenerationJob) -> str:
    """Les données VÉRIFIÉES du dossier, pour que le CHECK INITIAL ait sa référence.

    Génération de test `29d59ae9` (19/11/2026), retenue sur ce seul motif :
    « retirer ou sourcer le chiffre 395 000 000 d'acheteurs en ligne — il ne
    figure dans aucune donnée transmise par le client ». C'était vrai, et
    c'était un faux reproche : la fiche projet est écrite avec le SOCLE du
    dossier — les données cherchées et vérifiées avant toute rédaction —, et
    le relecteur ne recevait que les réponses du client. Tout chiffre du
    socle lui paraissait donc inventé. Un contrôle qui compare à une
    référence incomplète produit un motif faux (règle 2).

    Le bloc est celui que reçoivent les chapitres (`chapitres.runner`), pas
    une seconde écriture du socle (règle 5). Sans socle validé : rien, et le
    relecteur juge comme avant sur les seules réponses du client.
    """
    from .chapitres.runner import _bloc_socle  # noqa: PLC0415 — évite un cycle
    from .socle.services import socle_verrouille  # noqa: PLC0415

    socle = socle_verrouille(job)
    if socle is None:
        return ""
    return (
        "## DONNÉES VÉRIFIÉES DU DOSSIER — recherchées et validées avant la rédaction\n"
        f"{_bloc_socle(socle)}\n\n"
    )


#: Ce qui n'est pas une réponse du client sur son projet : la charte du
#: document et les champs techniques de la commande.
_HORS_DEMANDE = frozenset({
    "LOGO_URL", "COULEUR_PRINCIPALE", "COULEUR_SECONDAIRE", "COULEUR_FOND",
    "MENTION_CONFIDENTIALITE", "DELIVERABLE_TYPE", "CONTACT_PRO",
})
#: Au-delà, une réponse est coupée : le relecteur doit pouvoir vérifier qu'une
#: information VIENT du client, pas relire son dossier.
_MAX_SIGNES_PAR_REPONSE = 1500


def reponses_du_client(job: GenerationJob) -> str:
    """Ce que le client a répondu au questionnaire, question par question.

    Business plan de test `db3aa88d` (16/11/2026). Le CHECK INITIAL a bloqué
    la livraison en demandant de « retirer la feuille de route d'expansion
    (Taïwan, Japon 2028, Inde…) qui n'est pas dans la demande client » et de
    marquer « la commission de 21 % et le panier moyen de 35 € comme des
    estimations » — trois informations écrites en toutes lettres dans le
    brief. Sous le titre « DEMANDE DU CLIENT », le relecteur ne recevait que
    les faits chiffrés verrouillés : il jugeait la fidélité à une demande
    qu'il n'avait pas lue (règle 1 — un contrôle sans référence n'en est pas
    un ; règle 2 — une référence amputée accuse ce qui est juste).
    """
    from intake.models import IntakeSubmission  # noqa: PLC0415

    soumission = IntakeSubmission.objects.filter(order=job.order).first()
    variables = (soumission.normalized_variables if soumission else None) or {}
    lignes = []
    for cle in sorted(variables):
        valeur = " ".join(str(variables[cle] or "").split())
        if cle in _HORS_DEMANDE or not valeur:
            continue
        if len(valeur) > _MAX_SIGNES_PAR_REPONSE:
            valeur = valeur[:_MAX_SIGNES_PAR_REPONSE].rstrip() + " […]"
        lignes.append(f"- {cle} : {valeur}")
    return "\n".join(lignes)


#: Le relecteur lisait « Livrable : etude de marche » quel que soit le dossier —
#: le CHECK INITIAL d'un business plan compris (les quatre livrables y passent
#: depuis le 05/08/2026). Il jugeait la fiche d'un plan d'affaires avec les
#: attentes d'une étude de marché.
_NOMS_DES_LIVRABLES = {
    "market_study": "etude de marche",
    "competitor_study": "etude de la concurrence",
    "business_plan": "business plan",
    "business_strategy": "strategie d'entreprise",
}


def _nom_du_livrable(job: GenerationJob) -> str:
    return _NOMS_DES_LIVRABLES.get(str(job.deliverable_type), "livrable")


def _construire_prompt_check(
    bloc: BlocDefinition,
    job: GenerationJob,
    chapitres: list[ChapterGeneration],
    *,
    note_precedente: str = "",
) -> str:
    fiche_client = client_facts_as_context(job)
    fiche_generee = generated_facts_as_context(job)
    # Un REJEU juge le texte entier : son verdict peut fermer l'incident.
    corps_chapitres = _formater_chapitres(chapitres, entiers=bool(note_precedente))
    questions = _formater_questions(bloc.questions)
    if note_precedente:
        # Le verdict d'un rejeu porte d'abord sur ce qu'il avait reproché :
        # sans sa note, un « pass » pouvait venir d'un relecteur qui ne
        # cherchait plus le défaut, pas d'un défaut corrigé.
        questions += (
            "\n\n## TA NOTE PRECEDENTE SUR CE BLOC (avant reecriture)\n"
            f"{note_precedente}\n"
            "Vérifié d'abord, point par point, que chaque defaut qu'elle nomme a "
            "quitte le texte ci-dessus. Un seul defaut encore present : verdict "
            "« fix », et ta nouvelle note le cite.\n"
            # Corpus de production re-mesuré le 19/11/2026 : `check_bloc_non_resolu`
            # bloque 23 dossiers sur 43. Après une réécriture, le relecteur
            # rejugeait le texte à neuf et rendait une AUTRE note — « remplacer
            # B2C », puis « réécrire la ligne Zone », puis « justifier 136 800 € » :
            # une cible mouvante, qu'aucune réécriture ne peut atteindre. Une
            # réécriture se juge sur ce qu'on lui a demandé ; un point nouveau
            # ne rouvre le bloc que s'il est une erreur, pas une préférence.
            "Un point NOUVEAU, que ta note precedente ne nommait pas, ne justifie "
            "« fix » que s'il s'agit d'une ERREUR DE FOND verifiable : un chiffre "
            "faux ou contredit ailleurs, une information que la demande du client "
            "dement, un fait invente. Une preference de formulation, un terme a "
            "simplifier, une precision qui serait bienvenue ne rouvrent pas le "
            "bloc : tu avais ce texte sous les yeux et tu ne l'avais pas releve."
        )
    est_initial = bloc.identifiant == "INITIAL"
    if bloc.check_numero == "FINAL":
        addendum = _ADDENDUM_CHECK_FINAL
    elif est_initial:
        addendum = _ADDENDUM_CHECK_INITIAL
    else:
        addendum = ""
    # Pour le CHECK INITIAL, les deux sections seraient toutes deux intitulees
    # « fiche projet » : on distingue la demande brute du document a valider.
    titre_client = (
        "## DEMANDE DU CLIENT — données verrouillees"
        if est_initial
        else "## FICHE PROJET — données client verrouillees"
    )
    # Le CHECK INITIAL juge la fidélité à la demande : il la reçoit ENTIÈRE.
    reponses = reponses_du_client(job) if est_initial else ""
    demande = (
        "## RÉPONSES DU CLIENT AU QUESTIONNAIRE — sa demande, mot pour mot\n"
        f"{reponses}\n\n"
        if reponses else ""
    )
    titre_corps = (
        "## FICHE PROJET RÉDIGÉE — document a valider"
        if est_initial
        else "## CHAPITRES DU BLOC"
    )
    # La fiche du besoin va à TOUS les relecteurs, pas au seul CHECK INITIAL :
    # c'est la lecture de la demande dont le rédacteur est parti, et un
    # relecteur qui en ferait une autre reprocherait au texte sa propre
    # interprétation (décision de l'exploitant, 12/12/2026).
    verifiees = (_donnees_verifiees(job) if est_initial else "") + _transmis_hors_fiche(job)

    return (
        f"## CONTEXTE\n"
        f"Livrable : {_nom_du_livrable(job)} EVKHA (manuel Evangeline, juillet 2026).\n"
        f"DATE DU DOCUMENT : {date_francaise(timezone.localdate())}.\n"
        f"Bloc en cours : {bloc.identifiant} — {bloc.intitule}\n"
        f"Objectif du CHECK {bloc.check_numero} : {bloc.focus}\n\n"
        f"{titre_client}\n"
        f"{fiche_client}\n\n"
        f"{demande}"
        f"{verifiees}"
        f"## FICHE PROJET — reperes enrichis (chapitres precedents)\n"
        f"{fiche_generee}\n\n"
        f"{titre_corps}\n{corps_chapitres}\n\n"
        f"## QUESTIONS DU CHECK {bloc.check_numero} (verbatim manuel EVKHA)\n"
        f"{questions}"
        f"{addendum}\n\n"
        f"## FORMAT DE REPONSE (JSON strict, aucun texte hors du bloc)\n"
        "```json\n"
        "{\n"
        '  "verdict": "pass" ou "fix",\n'
        '  "reponses_questions": [\n'
        '    {"numéro": 1, "reponse": "oui/non/partiel", "commentaire": "en une phrase"},\n'
        "    ... (une entree par question)\n"
        "  ],\n"
        '  "note_corrective": "Instructions concretes a passer au redacteur '
        "pour corriger les chapitres du bloc. Vide si verdict = pass. "
        "Formuler comme une consigne actionnable (ex : 'Reformuler la phrase X '\n"
        "  'pour trancher entre 8 % et 10 %, retenir 9 % et l'utiliser partout').\","
        '\n  "points_a_enrichir_fiche": [\n'
        '    {"cle": "definition_marche", "valeur": "marche des kits solaires B2C '
        "particuliers, France metropolitaine, 2026\"},\n"
        '    ... (0 a 10 points, cles courtes en snake_case, valeurs concises).\n'
        "  ]\n"
        "}\n"
        "```\n"
        "Regles :\n"
        "- 'verdict' = 'fix' UNIQUEMENT si au moins une question a une reponse "
        "'non' ou 'partiel' avec un vrai defaut. Sinon 'pass'.\n"
        "- 'note_corrective' doit citer les chapitres concernes (« Ch. 2 : ... »).\n"
        "- 'points_a_enrichir_fiche' contient les faits stables identifies "
        "dans les chapitres qui devront etre reutilises tels quels par les "
        "chapitres suivants (chiffres-fondations, definitions, segments prioritaires...). "
        "N'inclus PAS les faits déjà presents dans la fiche client au-dessus."
    )


# ── Parsing de la reponse JSON ──────────────────────────────────────────────


_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.+?)\s*```", re.DOTALL)


def _extraire_json(brut: str) -> dict:
    """Extrait le premier bloc JSON de la reponse Sonnet.

    Sonnet respecte generalement le format demande, mais peut envelopper la
    reponse dans un fence ```json ... ```. On accepte les deux. Toute
    exception ici retourne un dict vide, ce qui provoquera un verdict 'fix'
    conservateur — mieux vaut regenerer un bloc qu'ignorer une reponse
    malformee.
    """
    if not brut:
        return {}
    match = _JSON_FENCE_RE.search(brut)
    payload = match.group(1) if match else brut
    payload = payload.strip()
    try:
        return json.loads(payload)
    except (json.JSONDecodeError, ValueError):
        # Retry : cherche la premiere accolade et la derniere.
        debut = payload.find("{")
        fin = payload.rfind("}")
        if debut >= 0 and fin > debut:
            try:
                return json.loads(payload[debut : fin + 1])
            except (json.JSONDecodeError, ValueError):
                return {}
        return {}


#: Ce qu'un JSON COUPE laisse encore lire : chaque champ complet, un par un.
#:
#: SEUL UN « fix » SE RECUPERE. Un « pass » lu dans une reponse coupee n'est pas
#: un verdict : la suite, perdue, pouvait le dementir (une reponse « non », un
#: second objet corrige), et le gabarit du prompt lui-meme s'ecrit
#: `"verdict": "pass" ou "fix"`. L'accepter fermait l'incident d'un bloc et
#: levait le blocage sur une phrase que personne n'avait finie (regle 1).
_VERDICT_LISIBLE_RE = re.compile(r'"verdict"\s*:\s*"(fix)"', re.IGNORECASE)
_NOTE_LISIBLE_RE = re.compile(r'"note_corrective"\s*:\s*("(?:[^"\\]|\\.)*")')
_REPONSE_LISIBLE_RE = re.compile(r"\{[^{}]*\}")

#: Les reponses qui nomment un defaut (« non », « partiel », « partiellement »).
#: Le mot seul : « non applicable » et « non concerne » ne nomment aucun defaut.
_REPONSE_NEGATIVE_RE = re.compile(
    r"^\s*(?:non|partiel(?:lement)?)\s*[.!]?\s*$", re.IGNORECASE,
)


def _lire_ce_qui_reste(brut: str) -> dict[str, Any]:
    """Les champs encore entiers d'une reponse dont le JSON ne se lit pas.

    Une reponse coupee par le plafond de sortie n'est pas vide : le verdict est
    son premier champ, les reponses aux questions suivent, puis la note. Jeter
    le tout parce que la derniere accolade manque faisait dire « defaut sans
    note explicite » a un relecteur qui avait ecrit sa note en toutes lettres.
    """
    verdict = _VERDICT_LISIBLE_RE.search(brut or "")
    if verdict is None:
        return {}
    lu: dict[str, Any] = {"verdict": verdict.group(1).lower()}
    note = _NOTE_LISIBLE_RE.search(brut)
    if note is not None:
        try:
            lu["note_corrective"] = json.loads(note.group(1))
        except (json.JSONDecodeError, ValueError):
            pass
    reponses = []
    for objet in _REPONSE_LISIBLE_RE.findall(brut):
        try:
            entree = json.loads(objet)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(entree, dict) and "reponse" in entree:
            reponses.append(entree)
    lu["reponses_questions"] = reponses
    return lu


def _note_des_reponses(payload: dict[str, Any]) -> str:
    """La note que le relecteur n'a pas ecrite, tiree de ses propres reponses.

    Il a repondu « non » ou « partiel » a une question, avec un commentaire :
    le defaut est nomme, il est seulement range au mauvais endroit.
    """
    lignes = []
    for entree in payload.get("reponses_questions", []) or []:
        if not isinstance(entree, dict):
            continue
        reponse = str(entree.get("reponse", ""))
        commentaire = str(entree.get("commentaire", "")).strip()
        if commentaire and _REPONSE_NEGATIVE_RE.match(reponse):
            numero = entree.get("numéro", entree.get("numero", "?"))
            lignes.append(f"Question {numero} ({reponse.strip()}) : {commentaire}")
    return "\n".join(lignes)


def _construire_result(bloc: BlocDefinition, raw: str, client_result) -> CheckResult:
    payload = _extraire_json(raw) or _lire_ce_qui_reste(raw)

    # ## Un relecteur qui ne dit rien n'a rien constate (14/12/2026)
    #
    # Etude `f104f4d0` : le CHECK FINAL revient sans verdict lisible, deux fois.
    # Le code d'avant en faisait un « fix » muni d'une note fabriquee — « defaut
    # sans note explicite, reprends l'ensemble du bloc » — et cette phrase
    # partait au redacteur comme une consigne : les chapitres 21 et 22 reecrits
    # a l'aveugle, pour un defaut que personne n'avait nomme (regle 2 : un motif
    # doit etre trouvable dans le document).
    #
    # Trois cas, et un seul ou l'on ne sait vraiment rien :
    #   - verdict et note lisibles, meme dans un JSON coupe : on les prend ;
    #   - « fix » sans note, mais une reponse « non » commentee : c'est la note ;
    #   - ni l'un ni l'autre : le bloc N'EST PAS JUGE. Il reste bloque — on ne
    #     peut pas juger, donc on echoue (regle 1) — mais rien n'est reecrit.
    verdict = str(payload.get("verdict", "")).strip().lower()
    note = str(payload.get("note_corrective", "") or "").strip()
    if verdict == "fix" and not note:
        note = _note_des_reponses(payload)
    non_juge = verdict not in {"pass", "fix"} or (verdict == "fix" and not note)
    if non_juge:
        verdict = "fix"
        note = (
            f"Le relecteur du CHECK {bloc.check_numero} n'a rendu aucun verdict "
            "exploitable : ce bloc n'a pas ete juge. Aucun defaut n'y a ete "
            "constate ; c'est le controle qui est a refaire, pas le texte."
        )

    points: list[PointAEnrichir] = []
    for entree in payload.get("points_a_enrichir_fiche", []) or []:
        if not isinstance(entree, dict):
            continue
        cle = str(entree.get("cle", "")).strip()
        valeur = str(entree.get("valeur", "")).strip()
        if cle and valeur:
            points.append(PointAEnrichir(cle=cle, valeur=valeur))

    return CheckResult(
        bloc_identifiant=bloc.identifiant,
        verdict=verdict,
        note_corrective=note,
        points_a_enrichir=points,
        input_tokens=getattr(client_result, "input_tokens", 0),
        output_tokens=getattr(client_result, "output_tokens", 0),
        model=getattr(client_result, "model", ""),
        raw_response=raw,
        advisor_calls=int(getattr(client_result, "advisor_calls", 0) or 0),
        non_juge=non_juge,
    )


# ── Point d'entree ──────────────────────────────────────────────────────────


# Sonnet suffit pour le role de relecteur : la tache est de comparer un texte
# a une liste de questions, pas de produire un chapitre. Sonnet cote moins et
# repond aussi bien qu'Opus sur ce type de tache. Reste modifiable via un
# override futur si necessaire (parametre `model=`).
_MODELE_CHECK = "claude-sonnet"

# Cap de tokens pour la reponse. Mesure sur generation reelle (job 4c573e40,
# 24/07/2026) : un CHECK a 5 questions consomme deja 1985 tokens de sortie —
# les points d'enrichissement sont verbeux. L'ancien cap de 2000 etait donc
# atteint en pratique : le JSON arrivait coupe, `_extraire_json` rendait {},
# `_construire_result` retombait sur verdict 'fix' faute de mieux, et le runner
# regenerait tout le bloc puis bloquait la livraison pour un defaut inexistant.
_MAX_TOKENS_CHECK = 6000


# ── Outil advisor sur les CHECKs ────────────────────────────────────────────
# Le relecteur consulte, avant de trancher, un conseiller qui relit toute la
# transcription du bloc (doc « Outil advisor »). Meme modele des deux cotes
# (claude-sonnet-4-6) : le gain n'est pas la montee en gamme mais une seconde
# lecture independante avant le verdict. Evangeline reprochait au run 010e3bf2
# des « erreurs de calcul importantes », un « TAM/SAM/SOM incoherent » et des
# « incoherences dans les objectifs commerciaux » : trois defauts que le
# relecteur en un seul passage avait laisses passer.
#
# Pas tous les blocs, et c'est un choix de cout, pas de confort : une
# consultation ajoute ~0,04 EUR par CHECK (sous-inference + relecture du
# contexte par l'executeur). Sur les 11 CHECKs, ~0,48 EUR — le budget EM
# (4,00 EUR) ne l'absorbe pas avec sa marge de retry. On cible donc les blocs
# ou le raisonnement est QUANTIFIE ou TRANSVERSE, seuls concernes par les
# reproches d'Evangeline :
#   A : TAM/SAM/SOM, tailles de marche, projections (chapitres 1-2)
#   F : 12 chiffres cles, prix, frequences, budgets (chapitres 9-11)
#   G : matrice de risques, avis de viabilite fonde sur le SOM (12-14)
#   I : SWOT et recommandations tracees vers les chapitres amont (18-20)
#   J : CHECK FINAL, coherence de tous les chiffres avec la fiche enrichie
# Reglable sans toucher au code : EVKHA_ADVISOR_BLOCS="A,F,G,I,J", "*" pour
# tous les CHECKs, "" pour aucun.
_BLOCS_AVEC_ADVISOR_DEFAUT = "A,F,G,I,J"


def _advisor_actif_pour_bloc(bloc: BlocDefinition) -> bool:
    if not bool(getattr(settings, "EVKHA_ADVISOR_ENABLED", False)):
        return False
    brut = str(
        getattr(settings, "EVKHA_ADVISOR_BLOCS", _BLOCS_AVEC_ADVISOR_DEFAUT)
        if getattr(settings, "EVKHA_ADVISOR_BLOCS", None) is not None
        else _BLOCS_AVEC_ADVISOR_DEFAUT
    ).strip()
    if brut == "*":
        return True
    identifiants = {part.strip().upper() for part in brut.split(",") if part.strip()}
    return bloc.identifiant.upper() in identifiants


# Consigne de consultation. Sans elle, l'executeur dispose de l'outil mais n'a
# aucune raison de s'en servir sur une tache qu'il croit simple — la doc note
# que le cadrage system pilote la frequence de consultation. On borne aussi la
# longueur du conseil : la doc mesure que la demande de concision reduit le
# cout total meme quand elle augmente le nombre de consultations.
_ADDENDUM_ADVISOR = (
    "\n\n## CONSULTATION D'UN SECOND RELECTEUR\n"
    "Tu disposes de l'outil `advisor` : un second relecteur qui lit la même "
    "transcription que toi. Consulte-le UNE FOIS, avant de formuler ton "
    "verdict, et fais-lui vérifier en priorite : (1) les calculs et l'ordre "
    "marche total > marche accessible > chiffre d'affaires vise (ce dernier "
    "doit resulter d'une part explicite du marche accessible, pas d'un chiffre "
    "pose) ; (2) la coherence d'un chapitre "
    "a l'autre des taux, prix, volumes, dates et objectifs commerciaux ; "
    "(3) tout chiffre présenté comme officiel alors qu'il s'agit d'une "
    "deduction. Demande-lui un avis sous 250 mots. Son avis t'informe, il ne "
    "te remplace pas : le verdict final et le JSON restent les tiens, et un "
    "'fix' doit rester justifie par un defaut reel et actionnable."
)


def _enregistrer_cout_check(
    *,
    job: GenerationJob,
    chapitres: list[ChapterGeneration],
    input_tokens: int,
    output_tokens: int,
    model: str,
) -> None:
    """Comptabilise le cout du CHECK sur un chapitre du bloc.

    Defaut corrige ici : le cout des CHECKs n'etait NULLE PART. `CheckResult`
    portait bien `input_tokens` / `output_tokens`, mais aucun appelant ne les
    enregistrait — 11 CHECKs par EM (jusqu'a 6 000 tokens de sortie chacun, et
    un second appel de secours si le JSON revient coupe) invisibles pour le
    Cost Engine. Consequences mesurables : le run 010e3bf2 annonce 3,05 EUR
    alors que la depense reelle Anthropic etait superieure, et le throttle de
    `max_tokens` repartissait un budget restant surestime — le même mecanisme
    qui etranglait les derniers chapitres.
    L'advisor rend le trou plus grave encore : il ajoute une sous-inference
    entiere sur ces mêmes appels.

    `record_additional_cost` (et pas `record_chapter_cost`) : le chapitre garde
    son propre cout de redaction, le CHECK s'y ajoute. Pas d'`enforce_budget`
    ici — un depassement constate juste après un CHECK reussi n'a pas a tuer le
    job dans cette fonction : le total est ecrit en base, donc le prochain
    `record_chapter_cost` le voit et applique la regle d'or #1.
    """
    if input_tokens <= 0 and output_tokens <= 0:
        return

    # CHECK INITIAL : aucun chapitre dans le bloc, le cout va sur la fiche
    # projet (chapitre 0), premier chapitre du job.
    porteur = chapitres[-1] if chapitres else job.chapters.order_by("chapter_number").first()
    if porteur is None:
        return

    from .cost import POSTE_CHECK_DE_BLOC, record_additional_cost

    record_additional_cost(
        chapter=porteur,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        model=model,
        poste=POSTE_CHECK_DE_BLOC,
    )


def check_bloc(
    job: GenerationJob,
    bloc: BlocDefinition,
    chapitres: list[ChapterGeneration],
    *,
    client: ClaudeClient | None = None,
    persister_enrichissements: bool = True,
    note_precedente: str = "",
) -> CheckResult:
    """Execute le CHECK d'un bloc et enrichit la fiche projet si `pass`.

    En cas de `fix`, la fiche N'EST PAS enrichie (les chapitres seront
    regeneres) : les points identifies sont conserves dans le résultat pour
    inspection, mais non persistes. La regeneration relance un nouveau CHECK
    après coup ; si celui-ci passe, la fiche est enrichie a ce moment-la.
    """
    client = client or get_claude_client()
    prompt = _construire_prompt_check(
        bloc, job, chapitres, note_precedente=note_precedente
    )

    avec_advisor = _advisor_actif_pour_bloc(bloc)
    system = _SYSTEM_PROMPT_CHECK + (_ADDENDUM_ADVISOR if avec_advisor else "")

    resultat_api = client.complete(
        system=system,
        prompt=prompt,
        max_tokens=_MAX_TOKENS_CHECK,
        model=_MODELE_CHECK,
        advisor=avec_advisor,
    )
    cout_input = resultat_api.input_tokens
    cout_output = resultat_api.output_tokens

    # JSON illisible, ou « fix » sans un seul defaut nomme : on rejoue une fois
    # le CHECK avant de conclure quoi que ce soit. Un JSON coupe se rejoue
    # meme si son verdict se lit encore — il a perdu ses points d'enrichissement
    # ; ce qui en reste lisible ne sert qu'apres ce second essai, pour ne pas
    # jeter une note ecrite en toutes lettres.
    premier_essai = None
    if (
        not _extraire_json(resultat_api.content)
        or _construire_result(bloc, resultat_api.content, resultat_api).non_juge
    ):
        premier_essai = resultat_api
        resultat_api = client.complete(
            system=system,
            prompt=prompt,
            max_tokens=_MAX_TOKENS_CHECK,
            model=_MODELE_CHECK,
            advisor=avec_advisor,
        )
        # Le premier appel a bien ete facture : son cout s'ajoute, il ne se
        # remplace pas.
        cout_input += resultat_api.input_tokens
        cout_output += resultat_api.output_tokens

    _enregistrer_cout_check(
        job=job,
        chapitres=chapitres,
        input_tokens=cout_input,
        output_tokens=cout_output,
        model=resultat_api.model or _MODELE_CHECK,
    )

    result = _construire_result(bloc, resultat_api.content, resultat_api)
    if result.non_juge and premier_essai is not None:
        # Le second essai ne dit rien, le premier nommait un defaut dans un
        # JSON coupe : c'est le seul constat que quelqu'un ait ecrit, on le
        # garde plutot que de declarer le bloc non juge.
        du_premier = _construire_result(bloc, premier_essai.content, premier_essai)
        if not du_premier.non_juge:
            result = du_premier

    if result.est_ok and persister_enrichissements and result.points_a_enrichir:
        enrichir_fiche_apres_check(
            job=job,
            bloc_identifiant=bloc.identifiant,
            points=[(p.cle, p.valeur) for p in result.points_a_enrichir],
        )

    return result


def bloc_pour_chapitre(chapitre_numero: int) -> BlocDefinition | None:
    """Retourne le bloc qui contient ce chapitre, s'il en existe un."""
    for bloc in BLOCS:
        if chapitre_numero in bloc.chapitres:
            return bloc
    return None


__all__ = [
    "BLOCS",
    "BLOCS_PAR_IDENTIFIANT",
    "BlocDefinition",
    "CheckResult",
    "PointAEnrichir",
    "bloc_pour_chapitre",
    "check_bloc",
]


def rejouer_les_checks_ouverts(
    job: GenerationJob,
    *,
    client: ClaudeClient | None = None,
    chapitres_reecrits: Iterable[int] | None = None,
    budget_minimum: Decimal | None = None,
    ferme_par: str = "bouton « corriger »",
) -> int:
    """Rejoue les CHECK dont l'incident est encore ouvert, ferme ceux qui passent.

    ## Pourquoi cette fonction existe

    Le gate lit les incidents CHECK **ouverts**. Régénérer les chapitres d'un
    bloc ne rejoue pas son CHECK et ne ferme pas son incident : le dossier
    reste bloqué sur un verdict rendu AVANT la correction, indéfiniment.

    Mesuré sur `cc0dfe14` (11/08/2026) : dix-sept chapitres réécrits pour
    0,74 €, dix-neuf motifs avant, vingt-et-un après. La boucle régénérait
    sans jamais pouvoir converger — une réparation qui n'atteint pas ce qui
    juge (règle 9).

    Retourne le nombre d'incidents fermés. Un CHECK qui échoue encore garde
    son incident ouvert ET met à jour sa note : relire une note périmée ferait
    chercher dans le document un défaut qui n'y est plus (règle 2).

    `chapitres_reecrits` borne le rejeu aux blocs dont un chapitre vient
    d'être réécrit : rejuger un bloc que rien n'a touché paierait un relecteur
    pour le même verdict. `None` rejoue tout (bouton « corriger »).

    `budget_minimum` arrête le rejeu dès que le dossier passe sous ce solde,
    AVANT chaque bloc : le coût d'un CHECK est compté au dossier mais
    `record_additional_cost` n'applique pas le plafond — sans ce contrôle, le
    rejeu serait la seule dépense de la relecture finale à le franchir.

    Le relecteur rejugé reçoit sa note d'avant et le texte ENTIER des
    chapitres : son « pass » ferme l'incident, et il ne doit pas venir d'un
    passage coupé ni d'un défaut qu'il ne cherchait plus. Chaque fermeture
    garde qui l'a prononcée et la note qu'elle lève (`ferme_par`).
    """
    from monitoring.models import IncidentStatus, OperationalIncident  # noqa: PLC0415

    from .cost import budget_restant  # noqa: PLC0415

    touches = None if chapitres_reecrits is None else set(chapitres_reecrits)
    fermes = 0

    ouverts = OperationalIncident.objects.filter(
        job=job,
        status=IncidentStatus.OPEN,
        details__type=INCIDENT_TYPE_CHECK_BLOC,
    )
    for incident in ouverts:
        details = incident.details or {}
        bloc = BLOCS_PAR_IDENTIFIANT.get(str(details.get("bloc", "")))
        if bloc is None:
            continue
        # Le CHECK INITIAL n'a pas de chapitre publié : il juge la FICHE
        # PROJET, le chapitre 0. Il était écarté ici, donc jamais rejugé : sa
        # note bloquait la livraison jusqu'au bout sans que rien ne puisse la
        # lever (`770e44df`, 12/12/2026 — règle 9).
        numeros = bloc.chapitres or (0,)
        if touches is not None and not touches.intersection(numeros):
            continue
        if budget_minimum is not None and budget_restant(job) < budget_minimum:
            break
        # Le client n'est créé qu'au premier bloc à rejuger : sans bloc
        # concerné, aucun appel ni aucune connexion.
        client = client or get_claude_client()

        chapitres = list(
            job.chapters.filter(chapter_number__in=numeros)
            .order_by("chapter_number")
        )
        if not chapitres:
            continue

        note_d_avant = str(details.get("note_corrective", ""))
        # Un bloc JAMAIS jugé n'a pas de note d'avant : la sienne dit pourquoi
        # personne ne l'a lu, et la donner au relecteur lui ferait chercher
        # un défaut que nul n'a constaté.
        jamais_juge = details.get("jamais_juge") is True
        resultat = check_bloc(
            job, bloc, chapitres, client=client,
            note_precedente="" if jamais_juge else note_d_avant,
        )
        if resultat.non_juge:
            # Le relecteur n'a rien rendu d'exploitable : l'incident reste tel
            # qu'il etait. Remplacer une note precise par « bloc non juge »
            # ferait perdre le seul defaut que quelqu'un ait nomme ; et un bloc
            # jamais juge le reste, pour etre rejuge a la prochaine occasion.
            _log.warning(
                "Job %s : CHECK %s (bloc %s) rejoue sans verdict exploitable, "
                "incident laisse en l'etat.",
                job.id, bloc.check_numero, bloc.identifiant,
            )
            continue
        # Chaque note remplacée est GARDÉE, avec ce qui l'a remplacée. Sans
        # elle, un « défaut de la note précédente encore présent » ne se
        # vérifiait pas : on ne pouvait plus dire si le point avait été
        # transmis au rédacteur, transmis et ignoré, ou s'il était nouveau
        # (`bc694571`, 30/10/2026 — la note d'avant était écrasée).
        historique = [
            *details.get("historique_notes", []),
            {
                "note": note_d_avant,
                "remplacee_le": timezone.now().isoformat(),
                "par": ferme_par,
                "verdict": "pass" if resultat.est_ok else "fix",
            },
        ]
        if resultat.est_ok:
            incident.status = IncidentStatus.RESOLVED
            incident.resolved_at = timezone.now()
            incident.details = {
                **details, "ferme_par": ferme_par, "note_levee": note_d_avant,
                "historique_notes": historique,
            }
            incident.save(update_fields=["status", "resolved_at", "details"])
            fermes += 1
            continue

        # Toujours en échec : la note du relecteur est RAFRAÎCHIE sur le
        # document tel qu'il est maintenant.
        incident.details = {
            **details,
            "note_corrective": resultat.note_corrective,
            "historique_notes": historique,
            "jamais_juge": False,
        }
        incident.save(update_fields=["details"])

    return fermes

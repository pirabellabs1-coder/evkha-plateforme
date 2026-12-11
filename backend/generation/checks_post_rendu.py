"""Checks post-rendu transverses — anti-troncature, anti-doublons, coherence
numerique/textuelle.

Ces controles s'appliquent APRES l'assemblage du document, sur le corpus
final tel qu'il sera livre au client. Contrairement aux strategies par
livrable (`strategies/em.py`, ...) qui portent la logique metier, ces
checks portent sur la QUALITE de rendu — commune a tous les livrables.

Tous les motifs partent d'un defaut REEL nomme par Evangeline sur WAOME
EM v1 (retour 21/07/2026) :

  - « L'annexe est reellement tronquee a la fin de la phrase "aupres des
    prospects grandes mar..." » -> `detecter_troncatures`
  - « Chaque titre de chapitre apparait deux fois, la sous-section 2.4
    apparait deux fois. » -> `detecter_doublons_titres`
  - « "Trois familles de clientele" presente quatre categories. » ->
    `detecter_desaccords_numeriques`
"""
from __future__ import annotations

import re
import socket
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from typing import Any

from core.numbers import MAGNITUDE_WORDS, MONEY, MONEY_CAPTURED, NUMBER_BODY, SPACE_CLASS

# ══════════════════════════════════════════════════════════════════════════
# 1. TRONCATURE
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class Troncature:
    """Un chapitre qui se termine sans ponctuation forte."""

    chapitre: int
    titre: str
    fin_capturee: str  # 60 derniers caracteres pour lecture


# Ponctuations acceptees en fin de chapitre. « … » et « : » sont admis
# (fin d'annonce, transition assumee), en revanche « , » ou « ; » ne
# ferment pas une phrase et signalent une coupure.
_PONCTUATION_FIN_VALIDE = frozenset(".!?»…:)]}")

# Une fin de ligne markdown/HTML est acceptable meme sans ponctuation
# quand elle FERME une structure. On NE peut PAS excuser une ligne de
# liste — WAOME l'a montre : la derniere puce du chapitre 21 disait
# « - **Justification :** ... aupres des prospects grandes mar », une
# vraie troncature. Le fait d'etre dans une puce n'exempte pas de finir
# proprement (soit par une ponctuation, soit par une puce suivante).
#: Une ligne ENTIEREMENT en gras est un TITRE, et un titre ne prend pas de
#: ponctuation finale.
#:
#: EXPORTEE, et c'est le point : `qa.py` jugeait la meme question de son cote,
#: avec une expression qui acceptait les asterisques OUVRANTES et pas les
#: FERMANTES. « **CRITERE DE SELECTION BTOB** » passait donc pour de la prose
#: la-bas et pour un titre ici — deux avis sur la meme ligne (regle 5), et
#: c'est le mauvais qui bloquait la livraison.
TITRE_EN_GRAS = re.compile(r"^\s*\*{2}[^*]+\*{2}\s*$")

#: Une ligne entière en italique : « *Source : Insee, 2025* ».
LEGENDE_EN_ITALIQUE = re.compile(r"^\s*\*(?!\*)(.+?)(?<!\*)\*\s*$")
FIN_DE_TABLEAU = re.compile(r"\|\s*$")

_STRUCTURES_STRUCTURELLES = (
    re.compile(r"[|+-]\s*$"),                                    # fin de tableau
    re.compile(r"</?[a-zA-Z][^>]*>\s*$"),                        # balise HTML
    re.compile(r"```\s*$"),                                       # fin de code fence
    # Marqueur graphique du moteur structuré : un `BlocGraphique` sérialisé
    # par `payload_vers_markdown`, résolu en figure au rendu. Un chapitre a le
    # DROIT de se fermer sur une figure — le contrat le permet — et le job
    # réel `026fecea` (10/08/2026) s'est fait compter « tronqué » pour avoir
    # terminé « Sources et méthodologie » sur son graphique tarifaire. Motif
    # faux : rien n'était perdu, le rendu allait dessiner la figure.
    re.compile(r"-->\s*$"),                                       # fin de commentaire
    # Une ligne qui se termine par une URL complète est une ligne complète :
    # « … rachat bijoux Paris depuis 1977 — https://www.interor.fr/ » est une
    # référence de source, pas une phrase coupée. Le même recontrôle l'a
    # comptée « perte probable de contenu client ». Le risque résiduel — une
    # troncature qui tomberait PILE à la fin d'une URL valide — est accepté :
    # l'inverse condamne chaque liste de sources du contrat.
    re.compile(r"https?://\S+/?\s*$"),                            # référence sourcée
    # Une ligne ENTIÈREMENT en gras est un TITRE, et un titre ne prend pas de
    # point final. Le nettoyage des fioritures retirait les astérisques puis
    # jugeait « Lecture de la fiche projet » comme une phrase inachevée.
    #
    # Cette règle vit désormais dans `TITRE_EN_GRAS`, plus bas : `qa.py` la
    # cherchait de son côté et ne la trouvait pas (règle 5).
    #
    # Relevé par la cliente le 13/08/2026, sur un chapitre retenu pour ce seul
    # motif : « pourquoi c'est à nous de corriger ? ». Elle a raison — faire
    # relire « il manque un point » à quelqu'un qui a payé un livrable est
    # l'inverse d'un service, et le motif était FAUX en plus d'être trivial.
    #
    # La distinction tient : une vraie troncature — « auprès des prospects
    # grandes mar » — n'est jamais encadrée par des astérisques.
    TITRE_EN_GRAS,                                                # titre en gras
)


# Marqueurs d'emphase markdown qui FERMENT le texte apres la ponctuation.
# Un encadre en italique se termine par « ... la structure.* » : le point est
# bien la, le « * » n'est qu'un delimiteur. Sans ce nettoyage, la generation
# reelle du 24/07/2026 (job 4c573e40) faisait remonter le chapitre 6 comme
# tronque alors qu'il etait complet.
_FIORITURES_FINALES = "*_`\"'"


def sans_fioritures_finales(texte: str) -> str:
    """Retire les delimiteurs d'emphase/citation en toute fin de texte.

    Ne touche pas aux ponctuations : « » et … restent des fins valides.
    """
    return texte.rstrip().rstrip(_FIORITURES_FINALES).rstrip()


def sans_emphase(texte: str) -> str:
    """Le TEXTE d'une ligne, debarrasse de ses delimiteurs aux DEUX bouts.

    `sans_fioritures_finales` ne nettoie que la queue, ce qui suffit pour juger
    d'une ponctuation finale. Pour juger de la NATURE d'une ligne — titre,
    source, phrase — il faut la lire entiere : une expression ancree sur `$` ne
    reconnait pas « **CRITERE DE SELECTION BTOB** » si elle n'a prevu que
    l'asterisque de gauche. C'est ce qui a bloque l'etude `f0064333` du
    17/08/2026.

    Meme liste de delimiteurs que ci-dessus, et deliberement : deux listes
    d'asterisques finiraient par diverger (regle 5).
    """
    return texte.strip().strip(_FIORITURES_FINALES).strip()


def _dernier_mot_est_tronque(dernier_mot: str) -> bool:
    """Un mot final court sans ponctuation est probablement tronque.

    Une phrase francaise se termine rarement sur un mot de 2-3 lettres.
    « et », « ou », « du », « en » sont des mots-outils qui INTRODUISENT
    ce qui suit, donc ne devraient jamais etre les derniers d'un
    chapitre. « mar », « fon », « prop » sont visiblement tronques.
    """
    if len(dernier_mot) >= 5:
        return False
    # Blancs, chiffres purs (« 2024 ») et unites (« M€ ») ne sont pas
    # des mots tronques.
    if not dernier_mot or dernier_mot.isdigit():
        return False
    if dernier_mot.lower() in {
        "an", "ans", "eur", "usd", "mois", "jour", "site", "hors",
        "hall", "pack", "menu", "gaz", "flux", "tva",
    }:
        return False
    return True


def detecter_troncatures(
    sections: list[tuple[int, str, str]]
) -> list[Troncature]:
    """Chaque section doit se terminer proprement.

    Trois motifs de troncature retenus :
      1. Corps entierement vide (ou blanc) — chapitre avorte.
      2. Derniere ligne non structurelle ne finissant pas par une
         ponctuation forte.
      3. Dernier mot court (< 5 lettres) hors mots-outils reconnus,
         indiquant probablement une coupure a mi-mot (« mar »).
    """
    troncatures: list[Troncature] = []
    for numero, titre, corps in sections:
        corps_nettoye = corps.rstrip()
        if not corps_nettoye:
            troncatures.append(Troncature(
                chapitre=numero, titre=titre, fin_capturee="(vide)",
            ))
            continue

        # Structure en fin (tableau, liste, code, HTML) ? On accepte.
        lignes = [x.rstrip() for x in corps_nettoye.split("\n") if x.strip()]
        derniere_ligne = lignes[-1]
        if any(m.search(derniere_ligne) for m in _STRUCTURES_STRUCTURELLES):
            continue
        # La LÉGENDE d'un tableau : `payload_vers_markdown` écrit la source en
        # italique sous chaque tableau, sans point. Un chapitre qui se ferme sur
        # un tableau se fermait donc sur « *données du projet* », compté
        # « perte probable de contenu client » — six dossiers du corpus du
        # 14/09/2026, dont `f8a29b66` et `d667fbb4`. Motif fabriqué par notre
        # propre rendu (règle 9). Seule la ligne en italique qui SUIT une ligne
        # de tableau est une légende : de la prose en italique reste jugée.
        if (
            len(lignes) >= 2
            and LEGENDE_EN_ITALIQUE.match(derniere_ligne)
            and FIN_DE_TABLEAU.search(lignes[-2])
        ):
            continue

        # Un encadre en italique ou une citation ferme APRES la ponctuation :
        # on juge le texte, pas le delimiteur.
        corps_nettoye = sans_fioritures_finales(corps_nettoye) or corps_nettoye
        dernier_char = corps_nettoye[-1]
        fin_capture = corps_nettoye[-60:].replace("\n", " ")

        if dernier_char in _PONCTUATION_FIN_VALIDE:
            continue

        # Pas de ponctuation forte : verifier si le dernier MOT est
        # visiblement tronque. Un mot moyen/long sans ponctuation reste
        # une coupure, mais un mot court est un signal plus fort encore.
        mots = re.findall(r"[\wÀ-ÿ]+", corps_nettoye)
        dernier_mot = mots[-1] if mots else ""
        if _dernier_mot_est_tronque(dernier_mot):
            troncatures.append(Troncature(
                chapitre=numero, titre=titre, fin_capturee=fin_capture,
            ))
            continue

        # Dernier mot suffisamment long mais sans ponctuation : toujours
        # une coupure suspecte pour un livrable client.
        troncatures.append(Troncature(
            chapitre=numero, titre=titre, fin_capturee=fin_capture,
        ))
    return troncatures


# ══════════════════════════════════════════════════════════════════════════
# 2. DOUBLONS DE TITRES
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class DoublonTitre:
    """Un titre apparait plus d'une fois dans le meme chapitre."""

    chapitre: int
    intitule: str
    occurrences: int


# Un titre markdown : `# X`, `## X`, `### X` — on capture le niveau (nombre
# de `#`) et l'intitule normalise (trim, sans numerotation initiale).
_TITRE_MD_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)


def _normaliser_intitule(brut: str) -> str:
    """Enleve la numerotation initiale et normalise les espaces pour
    reconnaitre « 22. Sources » et « Sources » comme le meme titre."""
    sans_num = re.sub(r"^\d+(?:\.\d+)*\s*[—\-–\.\)]?\s*", "", brut)
    return re.sub(r"\s+", " ", sans_num).strip().lower()


def detecter_doublons_titres(
    sections: list[tuple[int, str, str]]
) -> list[DoublonTitre]:
    """Cherche les intitules qui apparaissent 2+ fois dans un CHAPITRE.

    On compare chapitre par chapitre (pas cross-chapitres) pour eviter
    les faux positifs sur les titres generiques (« Synthese », « Sources »)
    qu'on retrouve legitimement dans plusieurs chapitres.
    """
    doublons: list[DoublonTitre] = []
    for numero, _titre, corps in sections:
        compte: Counter[str] = Counter()
        # On retient l'intitule normalise ET l'intitule affiche.
        affichage: dict[str, str] = {}
        for m in _TITRE_MD_RE.finditer(corps):
            intitule_norm = _normaliser_intitule(m.group(2))
            if not intitule_norm:
                continue
            compte[intitule_norm] += 1
            affichage.setdefault(intitule_norm, m.group(2).strip())
        for intitule_norm, n in compte.items():
            if n >= 2:
                doublons.append(DoublonTitre(
                    chapitre=numero,
                    intitule=affichage[intitule_norm],
                    occurrences=n,
                ))
    return doublons


# ══════════════════════════════════════════════════════════════════════════
# 3. DESACCORDS NUMERIQUE / TEXTUEL
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class DesaccordNumerique:
    """Une annonce quantitative (« trois X ») ne correspond pas au compte
    reel d'items qui suivent."""

    chapitre: int
    detail: str


# Nombres en toutes lettres qu'on reconnait pour verifier le compte.
#:
#: « un » et « une » n'en sont PAS : ce sont d'abord des articles. « Un
#: segment : » suivi des deux puces qui le décrivent était compté « annonce 1,
#: 2 items » — sept dossiers du corpus du 14/09/2026 accusés sur « un axe »,
#: « une phase », « un chapitre ». Une annonce de compte commence à deux.
_NOMBRES_LETTRES: dict[str, int] = {
    "deux": 2,
    "trois": 3,
    "quatre": 4,
    "cinq": 5,
    "six": 6,
    "sept": 7,
    "huit": 8,
    "neuf": 9,
    "dix": 10,
}

# « trois familles », « quatre segments », « cinq piliers »... Le mot qui
# suit doit etre au pluriel et designer une CATEGORIE structurelle du
# document, pas une donnee chiffree (« 3 M€ »).
_NOMS_STRUCTURELS = (
    "famille", "familles",
    "segment", "segments",
    "categorie", "categories",
    "pilier", "piliers",
    "axe", "axes",
    "niveau", "niveaux",
    "critere", "criteres",
    "grande", "grandes",  # « trois grandes categories »
    "type", "types",
    "groupe", "groupes",
    "chapitre", "chapitres",
    "etape", "etapes",
    "phase", "phases",
)


def _construire_motif_annonce() -> re.Pattern[str]:
    nombres = "|".join(_NOMBRES_LETTRES.keys())
    noms = "|".join(re.escape(n) for n in _NOMS_STRUCTURELS)
    # L'annonce INTRODUIT la liste : elle se ferme sur un deux-points. « Trois
    # piliers. » suivi d'un paragraphe puis d'une liste sans rapport n'annonce
    # rien de ce qu'on compterait.
    return re.compile(
        rf"\b({nombres})\s+({noms})\b[^:.\n]{{0,60}}:[ \t]*$",
        re.IGNORECASE | re.MULTILINE,
    )


_ANNONCE_RE = _construire_motif_annonce()
_ITEM_LISTE_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+\S", re.MULTILINE)


def _items_de_la_liste_qui_suit(suite: str) -> int:
    """Les puces de PREMIER niveau de la liste qui commence juste après l'annonce.

    Compter toutes les puces des 500 signes suivants prenait les sous-puces
    d'un item, et la liste d'après un paragraphe, pour des items annoncés
    (« deux phases » suivies d'une puce : la liste des phases était un
    tableau). La liste doit suivre l'annonce, lignes vides seules entre les
    deux, et elle s'arrête à la première ligne qui n'en fait plus partie.
    """
    items = 0
    retrait: int | None = None
    apres_une_ligne_vide = False
    for ligne in suite.splitlines():
        if not ligne.strip():
            apres_une_ligne_vide = True
            continue
        puce = _ITEM_LISTE_RE.match(ligne)
        if puce is None:
            if retrait is None:
                return 0
            # Collée à l'item, sans ligne vide : c'est sa suite (« - Axe un, qui
            # porte\nsur la proximité. »). Après une ligne vide, au même
            # retrait ou moins : la liste est finie.
            if not apres_une_ligne_vide or len(ligne) - len(ligne.lstrip()) > retrait:
                continue
            break
        apres_une_ligne_vide = False
        decalage = len(ligne) - len(ligne.lstrip())
        if retrait is None:
            retrait = decalage
        if decalage == retrait:
            items += 1
        elif decalage < retrait:
            break
    return items


def detecter_desaccords_numeriques(
    sections: list[tuple[int, str, str]]
) -> list[DesaccordNumerique]:
    """Verifie que « N X » est suivi d'exactement N items de liste.

    Approche pragmatique : on cherche « trois X », puis on compte les
    items de liste dans les 500 caracteres qui suivent. Ecart = defaut.
    """
    desaccords: list[DesaccordNumerique] = []
    for numero, _titre, corps in sections:
        for m in _ANNONCE_RE.finditer(corps):
            nombre_annonce = _NOMBRES_LETTRES[m.group(1).lower()]
            nom = m.group(2).lower()
            # Fenetre : depuis la fin du match jusqu'au prochain double
            # saut de ligne suivi d'un non-item, ou 500 chars max.
            n_items = _items_de_la_liste_qui_suit(corps[m.end():])
            if n_items == 0 or n_items == nombre_annonce:
                continue
            desaccords.append(DesaccordNumerique(
                chapitre=numero,
                detail=(
                    f"Annonce « {m.group(1)} {nom} » suivie de {n_items} items "
                    f"de liste. Le compte ne correspond pas au chiffre annonce."
                ),
            ))
    return desaccords


# ══════════════════════════════════════════════════════════════════════════
# 4. SOURCES TRACABLES — chaque source citee doit etre verifiable
# ══════════════════════════════════════════════════════════════════════════
#
# Retour Evangeline WAOME EM v1 (21/07/2026) : « les sources listees ne sont
# pas verifiables, plusieurs manquent d'URL, une reference "Maisons du Monde
# privatisation 2023" est factuellement fausse ». Sous contract SaaS, un
# livrable rempli de sources bidon sort tel quel chez le client.
#
# Trois signaux distincts, chacun independent, categorie unique
# `sources_non_tracables` cote gate :
#   - chapitre Sources absent ou vide,
#   - ratio URLs / puces < 50 % (majorite non tracable),
#   - URLs manifestement bidon (example.com, source.fr, placeholder).


@dataclass(frozen=True)
class SourceNonTracable:
    """Un defaut de tracabilite dans le chapitre Sources."""

    chapitre: int
    motif: str  # « absent », « vide », « ratio_faible », « url_bidon »
    detail: str


# Un chapitre est identifie comme « Sources » si son titre commence par
# « Source » ou « Sources » — les blueprints EM/EC/BP/STR utilisent
# « Sources et methodologie », d'autres variantes plausibles sont tolerees.
_TITRE_SOURCES_RE = re.compile(r"^\s*sources?\b", re.IGNORECASE)

# Une puce de source markdown : `- `, `* `, `• `, ou numerotee.
_PUCE_SOURCE_RE = re.compile(r"^\s*(?:[-•*]|\d+\.)\s+\S", re.MULTILINE)

# La MEME puce, avec son texte : c'est lui qui dit si la source est extérieure
# ou vient du dossier du client.
_LIGNE_SOURCE_RE = re.compile(r"^[ \t]*(?:[-•*]|\d+\.)[ \t]+(\S.*)$", re.MULTILINE)

# En-tête d'un TABLEAU de sources. La chaîne Word rend le chapitre « Sources »
# en tableau, pas en liste à puces : le contrôle comptait donc trois puces de
# méthodologie et ignorait les cinq sources réellement listées (reprise
# `8ad03a60`, 11/09/2026). Il jugeait sur ce qu'il savait lire, pas sur ce que
# le lecteur lit (règle 3).
#
# Et l'en-tête ne s'écrit pas toujours « Source ». Le modèle validé de l'étude
# de marché impose « Organisme | Publication | Lien » et « Acteur | Usage dans
# l'étude | Lien » : aucun des deux n'était reconnu, la mesure retombait sur
# les trois puces de la méthodologie, et les six études du corpus du 14/09/2026
# rendaient « 3 sources, 3 sans adresse » pour 19 à 70 adresses collectées. Ce
# qui fait un tableau de sources, c'est une colonne qui NOMME l'origine ou qui
# porte son ADRESSE — pas un mot unique.
_ENTETE_DE_SOURCES_RE = re.compile(
    r"(?i)^(?:sources?|r[ée]f[ée]rences?|organismes?|publications?|"
    r"liens?|url|adresses?(?:\s+web)?|sites?(?:\s+web)?)\b"
)
_SEPARATEUR_DE_TABLEAU_RE = re.compile(r"^[\s:|-]+$")

# Une source qui vient du client n'a pas d'URL, et n'en aura jamais : son
# prévisionnel n'est pas publié. Depuis que la génération lit les documents
# déposés (11/09/2026), ces sources sont devenues MAJORITAIRES sur une
# stratégie — et le contrôle du ratio se déclenchait alors sur un document
# irréprochable (reprise `8ad03a60`, 0 URL pour 3 sources dont 2 du client).
# Un contrôle qui crie faux finit débranché (règle 2) : on ne compte donc le
# ratio que sur les sources EXTÉRIEURES, qui, elles, doivent être vérifiables.
_SOURCE_DU_CLIENT_RE = re.compile(
    r"(?i)donn[ée]es du projet|dossier client|brief client|"
    r"documents? (?:client|transmis|fourni|du client|de l'entreprise)"
)

# URL http(s) trouvee dans la puce.
_URL_RE = re.compile(r"https?://[^\s\)\]\<\>»,]+", re.IGNORECASE)

# URLs manifestement bidon. RFC 2606 reserve example.com/net/org et .example
# aux exemples ; « source.fr » et variantes sont des placeholders inventes ;
# les crochets `[...]` signalent un template non substitue.
_URL_BIDON_RE = re.compile(
    r"://(?:www\.)?example\.(?:com|net|org|fr)"
    r"|://(?:www\.)?sources?\.fr\b"
    r"|://(?:www\.)?placeholder\."
    r"|://(?:www\.)?(?:xxx|aaa|test|dummy|todo)\."
    r"|://\S*\[",  # crochets = template
    re.IGNORECASE,
)

# Un NOM DE DOMAINE sans « https:// » est une adresse que le lecteur tape :
# « gold.fr/vente-or », « annuaire-entreprises.data.gouv.fr ». Deux études
# concurrentielles du corpus du 14/09/2026 citaient ainsi 12 et 25 sources, et
# la mesure les déclarait toutes « sans adresse ».
#: Les terminaisons reconnues. Fermée VOLONTAIREMENT : avec une règle ouverte
#: (« le dernier morceau est une suite de lettres »), une coquille de prose
#: française — « des produits.Les clients » — devient le domaine
#: « produits.les », qu'aucun DNS ne connaît, et le contrôle accuserait le
#: rédacteur d'un lien mort qui n'est pas une adresse. Règle 2 : un motif faux
#: est pire qu'un motif absent.
#:
#: Elle couvre les TERRITOIRES QUE LES ÉTUDES VISENT, au même titre que
#: `geography._CONTINENT_BY_COUNTRY` : ni plus, ni un atlas. Elle est faite
#: pour s'allonger, et une absence ne coûte qu'un contrôle muet — jamais une
#: accusation fausse.
#:
#: Fermée ne suffit pas, et la contre-épreuve l'a montré à l'écriture :
#: plusieurs terminaisons de pays SONT des mots français — `il` (Israël),
#: `ne` (Niger), `ma` (Maroc), `sa` (Arabie saoudite), `de` (Allemagne),
#: `se` (Suède), `es` (Espagne), `it` (Italie). « le chiffre d'affaires.Il
#: progresse » devenait le domaine « affaires.il ». Les RETIRER un par un
#: serait la règle 4 reprise à l'envers : la classe n'est pas ces huit mots,
#: c'est la CASSE. Voir `_DOMAINE_RE`.
_TERMINAISONS = (
    # génériques
    "com|org|net|info|io|co|int|eu|gouv|gov|edu|biz|app|dev|shop|store|asia"
    # France et Europe
    "|fr|de|be|ch|lu|uk|es|it|pt|nl|pl|se|no|dk|fi|ie|at|cz|gr|hu|ro|tr|ru|ua"
    # Asie et Moyen-Orient — ajoutées le 06/11/2026, voir le commentaire suivant
    "|cn|hk|tw|jp|kr|sg|in|th|vn|my|id|ph|ae|sa|qa|il"
    # Afrique et Maghreb
    "|ma|tn|dz|sn|ci|cm|ga|bj|tg|ml|bf|ne|td|cd|cg|mg|mu|ke|ng|gh|za|eg"
    # Amériques et Océanie
    "|us|ca|mx|br|ar|cl|pe|au|nz"
)

# Un NOM DE DOMAINE sans schéma, lu ENTIER ou pas du tout.
#
# ## Pourquoi la négation finale existe
#
# Jusqu'au 06/11/2026 la liste des terminaisons ne portait aucun pays d'Asie,
# et le `\b` laissait la correspondance s'arrêter au premier morceau connu :
# « citysuper.com.tw » était lu « citysuper.com ». Or ce domaine-là EXISTE. Le
# contrôle interrogeait donc un domaine QUE LE LECTEUR NE CLIQUE PAS, et
# déclarait l'adresse saine.
#
# Mesuré sur la reprise `ecb28fa8` de l'étude SUN TZU : trois adresses mortes
# dans le document, une seule signalée — « culinaconcepts.com », la seule en
# `.com` simple. « citysuper.com.tw » et « thefrenchgrocer.com.sg » étaient
# tronquées vers un domaine vivant.
#
# C'est la règle 4 : le défaut n'était pas la COMPOSITION de la liste, c'était
# qu'elle soit fermée SANS GARDE-FOU. L'allonger seulement aurait laissé le
# même piège au premier « .com.xx » non prévu. `(?!\.[a-z])` règle la classe :
# s'il reste du domaine après la terminaison trouvée, la correspondance est
# refusée EN ENTIER. Le contrôle se tait au lieu de juger le mauvais hôte —
# règle 1 appliquée à l'extraction, et règle 2 : on ne compare jamais à une
# donnée mal extraite.
#
# ## Pourquoi la casse de la terminaison est contrainte
#
# Pas de `re.IGNORECASE` ici, à la place DEUX formes explicites : terminaison
# tout en minuscules (`citysuper.com.tw`) ou tout en majuscules (`XERFI.COM`,
# qu'une cellule de tableau peut porter). La forme CAPITALISÉE — majuscule
# puis minuscules — est refusée, parce qu'elle est la signature d'un mot
# français qui suit un point sans espace, jamais celle d'une adresse :
#
#     « le chiffre d'affaires.Il progresse »   ->  rien      (avant : affaires.il)
#     « des produits.Sa qualité »              ->  rien      (avant : produits.sa)
#     « citysuper.com.tw »                     ->  lu entier
#
# C'est la classe, là où retirer `il`, `ne`, `ma`, `sa`, `de`, `se`, `es` et
# `it` de la liste n'aurait traité que huit exemples (règle 4). Le défaut
# existait avant l'extension : `de` était déjà dans la liste.
_DOMAINE_RE = re.compile(
    r"(?<![@\w.])(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?\.)+"
    r"(?:" + _TERMINAISONS + r"|" + _TERMINAISONS.upper() + r")"
    r"\b(?!\.[a-zA-Z])(?:/[^\s)\]<>»,]*)?",
)

#: Un texte de loi cité par sa référence se retrouve sans lien : « Article
#: L221-18 du code de la consommation », « Règlement UE 2016/679 ». Même
#: expression que le contrôle des chiffres sourcés (`verification.controles`).
REFERENCE_JURIDIQUE = (
    r"\b(?i:article)\s+[LRD]?\.?\s*\d"
    r"|\b(?i:code\s+g[ée]n[ée]ral|code\s+de\s+la\s+\w+|code\s+du\s+\w+|journal\s+officiel|d[ée]cret\s+n)"
    r"|\b(?i:r[èe]glement|directive)\s+\(?(?:UE|CE|EU)\)?\s*(?:n[°o]\s*)?\d{2,4}/\d+"
)
_REFERENCE_JURIDIQUE_RE = re.compile(REFERENCE_JURIDIQUE)


def adresse_de_la_source(ligne: str) -> str | None:
    """Ce qui permet au lecteur de RETROUVER la source, ou None.

    Une URL, un nom de domaine, ou la référence d'un texte de loi. Une adresse
    inventée (`example.com`, crochets de gabarit) n'en est pas une : elle a
    l'apparence du sérieux et ne mène nulle part.
    """
    url = _URL_RE.search(ligne)
    if url is not None:
        return None if _URL_BIDON_RE.search(url.group(0)) else url.group(0)
    domaine = _DOMAINE_RE.search(ligne)
    if domaine is not None and not _URL_BIDON_RE.search("://" + domaine.group(0)):
        return domaine.group(0)
    juridique = _REFERENCE_JURIDIQUE_RE.search(ligne)
    return juridique.group(0) if juridique else None


# Seuil minimal de tracabilite. Un chapitre Sources avec moins de la moitie
# de ses puces liees a une URL est majoritairement non verifiable.
# Regle 4 : viser la classe, pas l'exemple — un ratio strict (100 % URL)
# ferait remonter les documents client legitimes sans lien.
_RATIO_URL_MINIMAL = 0.5

# En-dessous de ce nombre absolu d'URLs reelles, un livrable n'est pas
# credible cote source, meme si le ratio est bon (peu de puces au total).
_MIN_URLS_ABSOLUES = 2


def _sources_listees(corps: str) -> list[str]:
    """Les sources du chapitre, puces ET lignes de tableau de sources.

    Un tableau n'est retenu que si son en-tête porte une colonne « Source » ou
    « Référence » : les autres tableaux d'un chapitre — méthodologie, calendrier
    — ne sont pas des sources, et les compter gonflerait le dénominateur.

    Quand un tel tableau existe, c'est LUI la liste des sources : les puces du
    chapitre sont alors de la prose — les étapes de la démarche, les réserves
    de méthode. Les compter revenait à juger la traçabilité sur des phrases qui
    ne prétendent rien sourcer.
    """
    du_tableau: list[str] = []
    dans_un_tableau_de_sources = False
    en_tete_attendu = True
    for ligne in corps.splitlines():
        nue = ligne.strip()
        if not nue.startswith("|"):
            dans_un_tableau_de_sources = False
            en_tete_attendu = True
            continue
        if _SEPARATEUR_DE_TABLEAU_RE.fullmatch(nue):
            continue
        cellules = [c.strip() for c in nue.strip("|").split("|")]
        # Seule la PREMIÈRE ligne d'un tableau est son en-tête : une cellule
        # « Lien avec le projet » plus bas ne fait pas un tableau de sources.
        if en_tete_attendu:
            en_tete_attendu = False
            dans_un_tableau_de_sources = any(_ENTETE_DE_SOURCES_RE.match(c) for c in cellules)
            continue
        if dans_un_tableau_de_sources:
            du_tableau.append(" ".join(cellules))
    return du_tableau or list(_LIGNE_SOURCE_RE.findall(corps))


def _trouver_chapitre_sources(
    sections: list[tuple[int, str, str]],
) -> tuple[int, str, str] | None:
    """Retourne la section identifiee comme le chapitre Sources.

    Convention blueprints : le chapitre s'appelle « Sources » ou
    « Sources et methodologie ». Si plusieurs matches (cas theorique), on
    retient le dernier — le plus recent dans l'ordre du document est
    generalement celui qui recapitule.
    """
    candidats = [
        s for s in sections if _TITRE_SOURCES_RE.match(s[1] or "")
    ]
    return candidats[-1] if candidats else None


def detecter_sources_non_tracables(
    sections: list[tuple[int, str, str]],
) -> list[SourceNonTracable]:
    """Verifie que le chapitre Sources contient des references verifiables.

    Trois branches independantes signalent chacune leur defaut :
      - chapitre absent : livrable sans source du tout, tres grave.
      - chapitre vide : chapitre ecrit mais rien ne suit le titre.
      - ratio URLs / puces < seuil : majorite non tracable (cas WAOME).
      - URLs bidon detectees : hallucination du modele.

    Silencieux si le chapitre Sources n'est pas identifiable par titre —
    on ne signale pas un chapitre qui n'a jamais eu vocation a lister
    des sources (regle 4 : eviter les faux positifs sur les blueprints
    qui n'ont pas de chapitre Sources).
    """
    defauts: list[SourceNonTracable] = []

    sources_section = _trouver_chapitre_sources(sections)
    if sources_section is None:
        # Si AUCUN chapitre du document n'a un titre "Sources", c'est
        # signale UNE fois — le livrable n'est source par personne.
        # On imprime le probleme au chapitre max+1 pour rester lisible.
        max_num = max((s[0] for s in sections), default=0)
        defauts.append(SourceNonTracable(
            chapitre=max_num,
            motif="absent",
            detail=(
                "Aucun chapitre « Sources » identifie dans le document. Un "
                "livrable EVKHA sans chapitre de sources n'est pas verifiable "
                "et ne peut pas etre delivre a un banquier."
            ),
        ))
        return defauts

    numero, titre, corps = sources_section
    puces = _sources_listees(corps)
    if not puces:
        defauts.append(SourceNonTracable(
            chapitre=numero,
            motif="vide",
            detail=(
                f"Chapitre « {titre} » vide : aucune source listee. Le "
                "document cite des chiffres sans reference verifiable."
            ),
        ))
        return defauts

    urls = _URL_RE.findall(corps)
    urls_bidon = [u for u in urls if _URL_BIDON_RE.search(u)]

    if urls_bidon:
        exemples = ", ".join(urls_bidon[:3])
        defauts.append(SourceNonTracable(
            chapitre=numero,
            motif="url_bidon",
            detail=(
                f"URL(s) placeholder ou factice(s) detectee(s) dans « {titre} » : "
                f"{exemples}. Ces URLs sont des exemples reserves (example.com, "
                "source.fr, crochets non substitues) ou n'existent pas. Cas WAOME "
                "confirme : hallucination de source, remplace par une reference "
                "reelle ou une hypothese assumee."
            ),
        ))

    exterieures = [ligne for ligne in puces if not _SOURCE_DU_CLIENT_RE.search(ligne)]
    n_puces = len(exterieures)
    # Par LIGNE de source, et toute adresse retrouvable : une URL, un domaine,
    # un texte de loi. Compter les URL du chapitre entier mêlait celles de la
    # méthodologie, et ignorait « gold.fr/vente-or » (corpus du 14/09/2026).
    n_urls_valides = sum(1 for ligne in exterieures if adresse_de_la_source(ligne))
    ratio = n_urls_valides / n_puces if n_puces else 1.0

    # Aucune source extérieure : le document s'appuie sur les seules données du
    # client. C'est légitime pour une stratégie bâtie sur son prévisionnel, et
    # il n'y a alors aucun lien à exiger.
    if n_puces and (
        ratio < _RATIO_URL_MINIMAL or n_urls_valides < min(_MIN_URLS_ABSOLUES, n_puces)
    ):
        defauts.append(SourceNonTracable(
            chapitre=numero,
            motif="ratio_faible",
            detail=(
                f"Chapitre « {titre} » : {n_urls_valides} URL(s) verifiable(s) "
                f"pour {n_puces} source(s) EXTERIEURE(s) listee(s) (ratio "
                f"{ratio:.0%}). Un banquier attend au moins la moitie des "
                "sources exterieures avec un lien reel ; les donnees du "
                "dossier client ne sont pas comptees ici, elles n'ont pas "
                "d'URL par nature. Cas WAOME : Evangeline a signale que la "
                "moitie des sources n'etaient pas verifiables."
            ),
        ))

    return defauts


# ══════════════════════════════════════════════════════════════════════════
# 5. TON NEUTRE — bannir les superlatifs marketing
# ══════════════════════════════════════════════════════════════════════════
#
# Retour Evangeline WAOME EM v1 (21/07/2026) : « le ton est trop
# publicitaire, on lit du plaquette commerciale ». Un banquier disqualifie
# un dossier qui vend au lieu de decrire.
#
# La liste noire cible des expressions bi-mots — « leader incontestable »,
# « solution revolutionnaire », « unique en son genre » — pas les mots
# isoles (« leader » factuellement utilise reste legitime, regle 4).


@dataclass(frozen=True)
class TonPublicitaire:
    """Une expression au ton publicitaire dans un chapitre editorial."""

    chapitre: int
    expression: str  # extrait exact fautif
    extrait: str     # contexte 60 chars autour


# Chaque motif capture une locution superlative typique d'un contenu
# marketing. On evite les mots seuls trop generiques (« leader » factuel).
_MOTIFS_TON_PUB: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("leader incontestable",
     re.compile(r"\bleader\s+incontest(?:able|e)\b", re.IGNORECASE)),
    ("leader incontestable",  # variante orthographique
     re.compile(r"\bleader\s+incontestable\b", re.IGNORECASE)),
    ("unique en son genre",
     re.compile(r"\bunique\s+en\s+son\s+genre\b", re.IGNORECASE)),
    ("revolutionnaire",
     re.compile(r"\br[eé]volutionnaire\b", re.IGNORECASE)),
    ("incontournable",
     re.compile(r"\bincontournable\b", re.IGNORECASE)),
    ("solution unique",
     re.compile(r"\bsolution\s+unique\b", re.IGNORECASE)),
    ("offre inegalee",
     re.compile(r"\boffre\s+in[eé]gal[eé]e?\b", re.IGNORECASE)),
    ("sans equivalent sur le marche",
     re.compile(r"\bsans\s+[eé]quivalent(?:\s+sur\s+le\s+march[eé])?\b", re.IGNORECASE)),
    ("100 % [pretention]",
     re.compile(r"\b100\s*%\s+(?:garanti|sur\s+mesure|innovant)\b", re.IGNORECASE)),
    ("meilleur(e) du marche",
     re.compile(r"\bmeilleur[e]?\s+(?:du|de\s+la|des)\s+march[eé]s?\b", re.IGNORECASE)),
    ("acteur majeur incontournable",
     re.compile(r"\bacteur\s+(?:majeur|cle)\s+incontournable\b", re.IGNORECASE)),
    ("disruptif",
     re.compile(r"\bdisruptif[ve]?\b", re.IGNORECASE)),
    ("game changer",
     re.compile(r"\bgame[\-\s]changer\b", re.IGNORECASE)),
)

# Titres de chapitre exemptes du check (le ton editorial ne s'y applique
# pas — Sources cite des titres externes, Fiche projet reprend le brief).
_TITRE_EXEMPT_TON_RE = re.compile(r"^\s*(?:sources?|fiche\s+projet)\b", re.IGNORECASE)


def detecter_ton_publicitaire(
    corpus_par_chapitre: dict[int, str],
    *,
    titres_par_chapitre: dict[int, str] | None = None,
) -> list[TonPublicitaire]:
    """Chaque chapitre editorial doit rester descriptif — pas de superlatif.

    `titres_par_chapitre` permet d'exempter Sources / Fiche projet du
    check, ces chapitres citant des titres ou reprenant le brief. Si
    non fourni, aucun chapitre n'est exempte : tolerance ouverte pour les
    appels tests unitaires.
    """
    titres = titres_par_chapitre or {}
    defauts: list[TonPublicitaire] = []
    for numero, corps in corpus_par_chapitre.items():
        titre = titres.get(numero, "")
        if _TITRE_EXEMPT_TON_RE.match(titre):
            continue
        for _label, motif in _MOTIFS_TON_PUB:
            for m in motif.finditer(corps):
                debut = max(0, m.start() - 30)
                fin = min(len(corps), m.end() + 30)
                extrait = corps[debut:fin].replace("\n", " ")
                defauts.append(TonPublicitaire(
                    chapitre=numero,
                    expression=m.group(0),
                    extrait=extrait,
                ))
    return defauts


# ══════════════════════════════════════════════════════════════════════════
# 6. PRUDENCE JURIDIQUE — evenements corporate + risque diffamation
# ══════════════════════════════════════════════════════════════════════════
#
# Retour Evangeline WAOME EM v1 (21/07/2026) : « Maisons du Monde n'a pas
# ete privatisee en 2023, c'est factuellement faux — un livrable sous ma
# marque avec cette erreur m'expose personnellement ». Sous contract SaaS
# (aucune relecture), un fait faux sur un tiers ou une accusation
# non sourcee expose EVKHA au risque juridique.
#
# On ne verifie pas la verite du fait (impossible offline). On exige
# qu'il soit source dans les caracteres environnants. Le fait faux
# tombe (le modele n'a pas d'URL), le fait vrai mal argumente aussi.


@dataclass(frozen=True)
class RisqueJuridique:
    """Une affirmation sensible sans source verifiable adjacente."""

    chapitre: int
    categorie: str  # « evenement_corporate » | « diffamation »
    expression: str
    extrait: str
    detail: str


# Evenements corporate dates : X (verbe) en YYYY. On tolere l'annee
# ecrite en toutes lettres a la marge : la forme numerique YYYY est la
# plus frequente et la plus verifiable.
_EVT_CORPORATE_VERBES = (
    r"(?:a\s+ete|s['’]est|est)?\s*"
    r"(?:privatis[eé]e?|nationalis[eé]e?|rachet[eé]e?|"
    r"acquis[e]?|fusionn[eé]e?|introduit[e]?\s+en\s+bourse|"
    r"delist[eé]e?|liquid[eé]e?|plac[eé]e?\s+en\s+redressement|"
    r"a\s+fait\s+faillite|en\s+cessation\s+de\s+paiement)"
)
_EVT_CORPORATE_RE = re.compile(
    rf"\b{_EVT_CORPORATE_VERBES}\b[^.\n]{{0,60}}?\ben\s+(?:19|20)\d{{2}}\b",
    re.IGNORECASE,
)

# Diffamation potentielle : accusation non datee mais grave.
_DIFFAMATION_MOTIFS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("condamne pour",
     re.compile(r"\bcondamn[eé]e?s?\s+(?:pour|par)\b", re.IGNORECASE)),
    ("pratiques anticoncurrentielles",
     re.compile(r"\bpratiques?\s+anticoncurrentielles?\b", re.IGNORECASE)),
    ("abus de position dominante",
     re.compile(r"\babus\s+de\s+position\s+dominante\b", re.IGNORECASE)),
    ("sanction AMF/CNIL/DGCCRF",
     re.compile(
         r"\bsanction(?:n[eé]e?)?\s+par\s+(?:l['’]?AMF|la\s+CNIL|la\s+DGCCRF)\b",
         re.IGNORECASE,
     )),
    ("poursuivi en justice",
     re.compile(r"\bpoursuivi[e]?s?\s+en\s+justice\b", re.IGNORECASE)),
    ("faillite",
     re.compile(r"\ba\s+fait\s+faillite\b|\ben\s+faillite\b", re.IGNORECASE)),
)

_URL_ADJACENTE_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_MOTS_SOURCE_RE = re.compile(
    r"\bselon\b|\bd['’]apr[eè]s\b|\brapport(?:e)?\b|\btemoigne\b"
    r"|(?:19|20)\d{2}[\)\s]",  # « (Xerfi 2024) » suffit comme source proche
    re.IGNORECASE,
)

# Fenetre autour d'une affirmation ou l'on cherche une source.
_FENETRE_SOURCE = 350


def _est_source(fenetre: str) -> bool:
    """Une source est jugee presente dans la fenetre si :
      - une URL http(s) apparait, OU
      - une locution de citation (« selon », « d'apres », « rapporte »)
        accompagnee d'un nom propre + annee.
    """
    if _URL_ADJACENTE_RE.search(fenetre):
        return True
    # « selon Les Echos », « d'apres Xerfi 2024 », etc. — motif
    # « [locution] [Nom propre] »
    if re.search(
        r"\b(?:selon|d['’]apr[eè]s|rapport[eé]?\s+par)\s+[A-Z][A-Za-zÀ-ÿ\-]+",
        fenetre,
    ):
        return True
    return False


def detecter_prudence_juridique(
    corpus_par_chapitre: dict[int, str],
    *,
    titres_par_chapitre: dict[int, str] | None = None,
) -> list[RisqueJuridique]:
    """Chaque affirmation sensible (evenement corporate date OU
    formulation de type diffamation) doit avoir une source dans une
    fenetre de +/- 350 chars. Sinon, signal.

    Le chapitre Sources est exempte (il cite des titres externes).
    """
    titres = titres_par_chapitre or {}
    defauts: list[RisqueJuridique] = []
    for numero, corps in corpus_par_chapitre.items():
        titre = titres.get(numero, "")
        if _TITRE_EXEMPT_TON_RE.match(titre):
            continue

        for m in _EVT_CORPORATE_RE.finditer(corps):
            debut = max(0, m.start() - _FENETRE_SOURCE)
            fin = min(len(corps), m.end() + _FENETRE_SOURCE)
            fenetre = corps[debut:fin]
            if _est_source(fenetre):
                continue
            extrait_debut = max(0, m.start() - 40)
            extrait_fin = min(len(corps), m.end() + 40)
            defauts.append(RisqueJuridique(
                chapitre=numero,
                categorie="evenement_corporate",
                expression=m.group(0),
                extrait=corps[extrait_debut:extrait_fin].replace("\n", " "),
                detail=(
                    f"Evenement corporate date sans source : « {m.group(0)} ». "
                    "Un livrable EVKHA ne peut pas affirmer qu'une entreprise "
                    "tierce a ete privatisee/rachetee/liquidee sans citer la "
                    "source (URL ou « selon Xerfi 2024 »). Cas WAOME confirme : "
                    "Evangeline a signale une affirmation factuellement fausse "
                    "sur Maisons du Monde privatisation 2023."
                ),
            ))

        for label, motif in _DIFFAMATION_MOTIFS:
            for m in motif.finditer(corps):
                debut = max(0, m.start() - _FENETRE_SOURCE)
                fin = min(len(corps), m.end() + _FENETRE_SOURCE)
                fenetre = corps[debut:fin]
                if _est_source(fenetre):
                    continue
                extrait_debut = max(0, m.start() - 40)
                extrait_fin = min(len(corps), m.end() + 40)
                defauts.append(RisqueJuridique(
                    chapitre=numero,
                    categorie="diffamation",
                    expression=label,
                    extrait=corps[extrait_debut:extrait_fin].replace("\n", " "),
                    detail=(
                        f"Formulation a risque juridique detectee « {label} » "
                        "sans source verifiable adjacente. Attribuer une "
                        "condamnation, un abus de position dominante ou une "
                        "faillite a un tiers expose EVKHA au risque de "
                        "diffamation — exiger une URL ou une citation "
                        "« selon [organisme] »."
                    ),
                ))

    return defauts


__all__ = [
    "DesaccordNumerique",
    "DoublonTitre",
    "RisqueJuridique",
    "SourceNonTracable",
    "TonPublicitaire",
    "Troncature",
    "detecter_desaccords_numeriques",
    "detecter_doublons_titres",
    "detecter_prudence_juridique",
    "detecter_sources_non_tracables",
    "detecter_ton_publicitaire",
    "detecter_troncatures",
]


# Deduplique le type d'import — evite l'avertissement sur `defaultdict`
# quand un check en aurait besoin plus tard.
_ = defaultdict


# ══════════════════════════════════════════════════════════════════════════
# 7. UNE DEMANDE DÉCLARÉE « NON TRAITÉE » QUI EST POURTANT TRAITÉE
# ══════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class DemandeContredite:
    """Le document se contredit sur le sort d'une demande du client."""

    chapitre: int
    demande: str
    ailleurs: int
    detail: str


#: Mots trop courants pour distinguer un sujet d'un autre. Sans ce filtre, la
#: moindre demande partagerait ses mots avec tout le document et chaque statut
#: « non traité » serait signalé — un contrôle qui crie toujours ne contrôle
#: plus rien.
_MOTS_TROP_COURANTS = frozenset({
    "client", "clients", "marche", "marché", "projet", "etude", "étude",
    "donnees", "données", "analyse", "analyser", "chapitre", "document",
    "secteur", "France", "france", "entreprise", "entreprises", "acteurs",
    "concurrents", "concurrent", "demande", "demandes", "information",
    "informations", "elements", "éléments", "point", "points", "partie",
})

#: Une ligne qui statue « non traitée » sur une demande.
_NON_TRAITE_RE = re.compile(r"non\s+trait[ée]e?s?\b", re.IGNORECASE)

#: « Risque SI non traité » n'est pas un statut : c'est une CONDITION, et même
#: le contraire d'un aveu — la ligne dit ce qui arriverait faute d'agir.
#:
#: Stratégie Zenitek (reprise `8ad03a60`, 11/09/2026) : « Risque si non
#: traité » est l'en-tête d'une colonne, répété sur chaque ligne du tableau.
#: Le contrôle y lisait un sujet abandonné et prenait les cellules voisines
#: pour ses mots porteurs — « constaté, fragilité, organisationnelle » —, puis
#: les retrouvait ailleurs, forcément. Motif introuvable dans le document par
#: sa lectrice (règle 2), sur un document par ailleurs juste.
_CONDITION_AVANT_LE_STATUT_RE = re.compile(
    r"(?i)(?:\bsi|\bs'il(?:s)?|\blorsqu[e’']|\bquand|\ben cas de|\bfaute d[e’'])"
    r"\s+(?:n(?:e|'|’)\s*(?:est|sont|sera|seront)?\s*(?:pas\s+)?)?$"
)

#: « Non traitée À CE JOUR » : l'état de l'AFFAIRE, pas celui du document.
#:
#: Stratégie `d667fbb4`, chapitre 5 (corpus du 15/09/2026), tableau des
#: fragilités : « | Relation avec les prestataires techniques, comptables,
#: juridiques | Ralentissement du développement… | Non traitée à ce jour | ».
#: L'entreprise n'a pas encore réglé ce point ; le document, lui, l'analyse — il
#: n'y a aucune contradiction. Le statut d'une demande dans l'annexe de
#: validation ne se date pas : il dit ce que le DOCUMENT a fait. Un repère de
#: temps, avant ou après, dit ce que l'entreprise a fait.
_ETAT_DE_L_AFFAIRE_APRES_RE = re.compile(
    r"(?i)^\s*(?:[àa]\s+ce\s+(?:jour|stade)|[àa]\s+date|[àa]\s+l['’]heure\s+actuelle"
    r"|pour\s+l['’](?:instant|heure)|pour\s+le\s+moment|actuellement"
    r"|aujourd['’]hui|en\s+l['’][ée]tat|jusqu['’](?:ici|à\s+présent|a\s+present))\b"
)
_ETAT_DE_L_AFFAIRE_AVANT_RE = re.compile(
    r"(?i)\b(?:encore|toujours|jusqu['’]ici|aujourd['’]hui|actuellement)\s*$"
)

#: Un statut « non traité » précédé d'un AUTRE statut dans une énumération.
_LEGENDE_DES_STATUTS_RE = re.compile(
    r"(?i)\btrait[ée]e?s?\b[^|.]*(?:,|\bou|/)\s*$"
)

#: Un mot assez long pour porter un sujet. « canaux », « acquisition »,
#: « fidélité » — pas « des », « pour », « avec ».
_MOT_PORTEUR_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]{6,}")

#: Combien de mots porteurs doivent se retrouver ailleurs pour conclure à la
#: contradiction. DEUX, et non un : un seul mot commun arrive par hasard,
#: deux mots longs d'une même demande, non.
_MOTS_COMMUNS_MIN = 2

#: Ce qui SÉPARE deux demandes écrites sur une même ligne.
#:
#: Une fenêtre en nombre de signes ne suffit pas : la doublure de la
#: répétition à blanc empile trois demandes sur une ligne, et cent-vingt
#: signes avant « non traitée » ramassaient la précédente — « la comparaison
#: tarifaire couvre trois acteurs, voie de complément proposée en annexe ».
#: Quatre mots, aucun du sujet jugé, et les quatre livrables signalés à tort.
#:
#: Le deux-points est ABSENT de la liste, volontairement : c'est lui qui
#: introduit le plus souvent le statut — « analyser les canaux d'acquisition
#: des concurrents : non traitée » — et couper dessus effacerait le sujet
#: qu'on cherche.
_FRONTIERES_DE_DEMANDE = (". ", " — ", " – ", "; ", "• ", "\t")


def detecter_demandes_contredites(
    sections: list[tuple[int, str, str]],
) -> list[DemandeContredite]:
    """Un sujet déclaré « non traité » alors que le document le traite.

    ## Le défaut, signalé sur une étude notée 8,5/10

    Cliente, 11/08/2026 : « les canaux d'acquisition sont bien analysés au
    chapitre 3 puis déclarés "non traités" au chapitre 8 ; on dirait que ça ne
    l'a pas pris en compte, et avoir un point non traité n'est pas très
    acceptable dans une étude qui dit qu'elle va le faire ».

    Elle a raison sur le fond : un point annoncé puis déclaré non traité est
    pire qu'un point absent — il fait douter de tout le reste.

    ## Pourquoi ce contrôle vaut pour les QUATRE livrables

    Le chapitre de validation des demandes existe partout : étude
    concurrentielle 8, stratégie 19, étude de marché 22, business plan 20. Le
    contrôle des statuts, lui, ne vivait que dans la strategy EC, et il
    vérifiait seulement qu'UN statut existe — jamais qu'il soit vrai. La
    contradiction est une classe, pas un cas (règle 4).

    ## Comment il évite de crier à tort

    Une ligne « non traitée » livre ses mots PORTEURS — six lettres au moins,
    hors vocabulaire commun à toute étude. Il en faut DEUX retrouvés dans un
    autre chapitre pour conclure : un mot isolé se croise par hasard, deux
    mots longs d'une même demande, non.

    Le contrôle ne lit pas le SENS : il ne saura jamais qu'un sujet a été
    survolé plutôt que traité. Il attrape la contradiction franche, celle que
    la cliente a vue — et il le dit, plutôt que de laisser croire à une
    garantie plus large (règle 1 dans l'autre sens).
    """
    # Le texte de chaque section, replié une seule fois. Le reconstruire à
    # chaque tour rejoignait tout le document autant de fois qu'il a de
    # chapitres — et surtout, on a besoin du DÉCOUPAGE pour compter dans
    # combien de chapitres un mot apparaît, pas seulement s'il apparaît.
    replies = [(numero, corps.casefold()) for numero, _titre, corps in sections]

    defauts: list[DemandeContredite] = []
    for numero, _titre, corps in sections:
        autres = [(n, texte) for n, texte in replies if n != numero]
        if not autres:
            continue

        # Un mot présent dans la MOITIÉ des autres chapitres ne désigne aucun
        # sujet : c'est un mot de liaison.
        #
        # Business plan `5c5e91b9` (12/08/2026) : le contrôle a conclu à une
        # contradiction au chapitre 20 sur « chaque, chiffrée, explicite,
        # manque ». Quatre mots de six lettres ou plus, absents de la liste des
        # mots trop courants — et présents dans presque tous les chapitres d'un
        # document de vingt-deux. Le motif était faux.
        #
        # Rallonger la liste aurait été réparer l'instance : on ne connaît pas
        # les quatre mots suivants. La DISTINCTIVITÉ, elle, se mesure — et un
        # sujet réellement traité ailleurs ne sature pas le document entier,
        # là où un mot de liaison le fait toujours (règle 4).
        plafond = max(1, len(autres) // 2)
        defauts.extend(
            _contradictions_de_la_section(numero, corps, autres, plafond)
        )
    return defauts


#: Une demande qui RÉCLAME un chiffre : son VERBE est un chiffrage, en tête de
#: la demande ou de sa case — « Chiffrer les revenus… », « | Estimer le
#: besoin | ». Un NOM ne suffit pas : « Analyser la politique tarifaire des
#: concurrents » est une analyse, jugée sur ses mots comme toute autre.
_DEMANDE_DE_CHIFFRAGE_RE = re.compile(
    r"(?i)(?:^|\|)[\s\-•*]*(?:chiffrer|quantifier|estimer|évaluer|evaluer|calculer"
    r"|valoriser|budg[eé]ti?ser)\b"
)

#: Un chiffre porteur : un montant, un pourcentage, un nombre de quelque chose.
#: Pas une année seule, pas un numéro de section, pas le « 2 » de « B2B ».
_CHIFFRE_PORTEUR_RE = re.compile(
    rf"(?i)(?<![\w.,])(?:{MONEY}|{NUMBER_BODY}{SPACE_CLASS}*(?:%|{MAGNITUDE_WORDS})"
    rf"|(?!(?:19|20)\d\d\b)\d+(?:{SPACE_CLASS}\d{{3}})*{SPACE_CLASS}+[a-zà-ÿ]{{3,}})"
)

#: Ce qui fait d'un nombre un RENVOI et non un chiffre : « voir chapitre 4 pour
#: les détails », « phase 2 », « année 3 ».
_RENVOI_AVANT_RE = re.compile(
    r"(?i)\b(?:chapitres?|chap\.|sections?|parties?|phases?|étapes?|etapes?|annexes?"
    r"|années?|annees?|an|tableaux?|figures?|points?|pages?|p\.|n°)\s*$"
)
#: Le séparateur d'en-tête d'un tableau markdown : « | --- | :---: | ».
_SEPARATEUR_DE_TABLEAU_RE = re.compile(r"^\|[\s:|\-]+\|?$")


def _porte_un_chiffre(bloc: str) -> bool:
    return any(
        not _RENVOI_AVANT_RE.search(bloc[: trouve.start()])
        for trouve in _CHIFFRE_PORTEUR_RE.finditer(bloc)
    )


def _blocs_de_preuve(texte: str) -> list[str]:
    """Les unités de lecture d'un chapitre, pour y chercher un sujet ET son chiffre.

    Relecture du lot 81 : la ligne seule taisait de vraies contradictions, parce
    qu'un sujet chiffré se met en TABLEAU ou en LISTE — le sujet dans l'en-tête
    ou le titre, les montants dans les rangées ou les puces. On lit donc :

    - une rangée de tableau pour elle-même, et l'EN-TÊTE avec tout son tableau ;
    - un titre avec le paragraphe ou la liste qui le suit ;
    - un paragraphe ou une liste d'un seul tenant, jusqu'à la ligne vide.
    """
    lignes = texte.splitlines()
    blocs: list[str] = []
    i = 0
    while i < len(lignes):
        ligne = lignes[i].strip()
        if not ligne:
            i += 1
            continue
        if ligne.startswith("|"):
            debut = i
            while i < len(lignes) and lignes[i].strip().startswith("|"):
                i += 1
            rangees = [r.strip() for r in lignes[debut:i]]
            blocs.append("\n".join(rangees))  # l'en-tête et tout son tableau
            blocs.extend(
                r for r in rangees[1:] if not _SEPARATEUR_DE_TABLEAU_RE.match(r)
            )
            continue
        debut = i
        titre = ligne.startswith("#")
        i += 1
        if titre:
            while i < len(lignes) and not lignes[i].strip():
                i += 1
        while (
            i < len(lignes)
            and lignes[i].strip()
            and not lignes[i].strip().startswith(("#", "|"))
        ):
            i += 1
        blocs.append("\n".join(lignes[debut:i]))
    return blocs


def _chiffre_ailleurs(mots: list[str], texte: str) -> bool:
    """Vrai si le sujet se retrouve ailleurs AVEC un chiffre sur sa ligne.

    Business plan `7567ca2f` (15/09/2026), chapitre 20 : « Chiffrer les revenus
    de crédits supplémentaires, grands comptes et nouvelles offres | Non
    traitée ». Le contrôle a conclu à une contradiction sur « comptes, crédits,
    grands, nouvelles » — retrouvés au chapitre 4, dans une ligne qui disait
    « Vente de crédits supplémentaires | Envisagé, non chiffré », et au
    chapitre 9, « Achats de crédits supplémentaires (développement futur) ».
    Le document était d'accord avec lui-même ; le motif, lui, aurait envoyé la
    correction inventer des revenus que la cliente n'a jamais chiffrés.

    Une demande de CHIFFRAGE n'est pas traitée là où son sujet est nommé : elle
    l'est là où il est chiffré. Le chiffre est cherché dans le BLOC du sujet
    (`_blocs_de_preuve`) : une rangée, un tableau sous son en-tête, un titre et
    sa liste.
    """
    # Pour une rangée de tableau, le tableau entier ne vaut preuve que si le
    # sujet est dans son EN-TÊTE : une autre rangée chiffrée ne chiffre pas
    # celle-ci.
    return any(
        _se_touchent(mots, bloc.split("\n", 1)[0] if bloc.startswith("|") else bloc)
        and _porte_un_chiffre(bloc)
        for bloc in _blocs_de_preuve(texte)
    )


#: Distance sous laquelle deux mots appartiennent encore a la meme locution.
#: « canaux d'acquisition des concurrents » tient en moins de cent caracteres ;
#: deux verbes pris a deux paragraphes d'ecart, non.
_VOISINAGE_D_UN_SUJET = 100


def _se_touchent(mots: list[str], texte: str) -> bool:
    """Vrai si deux de ces mots se retrouvent cote a cote dans ce chapitre."""
    positions: list[tuple[int, str]] = [
        (occurrence.start(), mot)
        for mot in mots
        for occurrence in re.finditer(re.escape(mot), texte)
    ]
    positions.sort()
    return any(
        suivant[0] - courant[0] <= _VOISINAGE_D_UN_SUJET and suivant[1] != courant[1]
        for courant, suivant in zip(positions, positions[1:], strict=False)
    )


def _contradictions_de_la_section(
    numero: int,
    corps: str,
    autres: list[tuple[int, str]],
    plafond: int,
) -> list[DemandeContredite]:
    """Les demandes de CE chapitre que le reste du document contredit."""
    defauts: list[DemandeContredite] = []
    for ligne in corps.splitlines():
        trouve = _NON_TRAITE_RE.search(ligne)
        if trouve is None:
            continue
        if _CONDITION_AVANT_LE_STATUT_RE.search(ligne[: trouve.start()]):
            continue
        if _ETAT_DE_L_AFFAIRE_APRES_RE.search(ligne[trouve.end():]) or (
            _ETAT_DE_L_AFFAIRE_AVANT_RE.search(ligne[: trouve.start()])
        ):
            continue
        # La LÉGENDE des statuts n'en est pas un : « indique son statut :
        # traitée, partiellement traitée ou non traitée ». Cinq business plans
        # du corpus accusés sur cette phrase d'introduction du tableau
        # (14/09/2026), sur les mots « reprend, statut, suivant, indique ».
        if _LEGENDE_DES_STATUTS_RE.search(ligne[: trouve.start()]):
            continue
        # Le SUJET précède le statut : « Analyser les canaux d'acquisition
        # des concurrents : non traitée ». Prendre la ligne entière ramasse
        # la justification qui SUIT — « la donnée n'est pas publiée,
        # méthode d'estimation documentée » — et, quand plusieurs demandes
        # partagent une ligne, les mots des AUTRES demandes.
        #
        # Mesuré à la première exécution : la répétition à blanc a signalé
        # les quatre livrables sur « annexe, comparaison, complément,
        # couvre », mots venus d'une demande voisine et de la mécanique du
        # statut. Un contrôle qui lit trop large accuse à tort (règle 2).
        sujet = ligne[: trouve.start()]
        coupe = max(
            (sujet.rfind(frontiere) + len(frontiere)
             for frontiere in _FRONTIERES_DE_DEMANDE
             if frontiere in sujet),
            default=0,
        )
        sujet = sujet[coupe:]
        porteurs = {
            mot.casefold()
            for mot in _MOT_PORTEUR_RE.findall(sujet)
            if mot.casefold() not in _MOTS_TROP_COURANTS
        }
        # DISTINCTIF, et pas seulement present : un mot de liaison figure
        # dans tous les chapitres et ne designe aucun sujet.
        communs = sorted(
            mot for mot in porteurs
            if 0 < sum(1 for _, texte in autres if mot in texte) <= plafond
        )
        if len(communs) < _MOTS_COMMUNS_MIN:
            continue
        # VOISINS, et pas seulement presents. Un sujet est une LOCUTION :
        # « canaux d'acquisition » se retrouve ailleurs cote a cote. Des mots
        # epars qui se croisent aux quatre coins d'un chapitre ne prouvent
        # rien.
        #
        # Business plan 73dde3ab (17/08/2026) : le controle a conclu a une
        # contradiction au chapitre 20 sur « indique, initial, partiellement,
        # reprend ». Quatre mots assez longs, assez rares — et pourtant aucun
        # sujet : deux verbes, un adjectif, un adverbe, ramasses dans une
        # phrase de justification. La distinctivite seule ne les separait pas
        # d'un vrai sujet ; leur DISPERSION, si.
        if not any(
            _se_touchent(communs, texte) for _, texte in autres
        ):
            continue
        if _DEMANDE_DE_CHIFFRAGE_RE.search(sujet) and not any(
            _chiffre_ailleurs(communs, texte) for _, texte in autres
        ):
            continue
        defauts.append(DemandeContredite(
            chapitre=numero,
            demande=ligne.strip()[:160],
            ailleurs=len(communs),
            detail=(
                f"Chapitre {numero} declare « non traite » un sujet que le "
                f"document traite ailleurs : {', '.join(communs[:4])}. "
                # La ligne accusée, telle qu'écrite : quatre mots ne se
                # retrouvent pas dans un document de vingt chapitres (règle 2).
                f"Ligne concernee : « {' '.join(ligne.split())[:160]} ». "
                "Un point annonce puis declare non traite est pire qu'un "
                "point absent — il fait douter de tout le reste. Reprends "
                "le statut, ou nomme ce qui manque vraiment."
            ),
        ))
    return defauts


# ── Le texte lui-même est-il du français ? ───────────────────────────────────


@dataclass(frozen=True)
class CaractereEtranger:
    """Un caractère qui n'appartient à aucune écriture du document."""

    chapitre: int
    titre: str
    caractere: str
    nom_unicode: str
    contexte: str

    def __str__(self) -> str:
        return (
            f"Caractère « {self.caractere} » (U+{ord(self.caractere):04X}, "
            f"{self.nom_unicode}) dans le chapitre « {self.titre} » : "
            f"…{self.contexte}… Ce signe n'appartient à aucune écriture de ce "
            "document ; retire-le et rétablis le mot."
        )


#: Les seules lettres non latines qu'un livrable français peut porter.
#:
#: Le grec sert aux notations (α, β, σ) et le micro à une unité. Tout le reste
#: — idéogrammes, cyrillique, arabe, hébreu — est un accident de génération.
_ECRITURES_ADMISES = ("LATIN", "GREEK")
_LETTRES_ADMISES = {"µ", "μ", "Ω", "°"}

#: Les LETTRES MODIFICATIVES (catégorie Unicode `Lm`) sont admises.
#:
#: Ce sont les exposants de la typographie française : « 1ᵉʳ », « 4ᵉ trimestre »,
#: « 2ᵈ ». Leur nom Unicode ne commence pas par LATIN — « MODIFIER LETTER SMALL
#: E » — et la première version de ce contrôle les a donc toutes signalées :
#: QUARANTE motifs sur la stratégie `f8a29b66`, un document correct. Le
#: contrôle écrit pour supprimer un caractère parasite en aurait produit
#: quarante faux le jour de sa mise en service (règle 2).
#:
#: La catégorie est le bon niveau : une lettre modificative est une MARQUE
#: typographique, pas une écriture. Un idéogramme est `Lo`, un caractère
#: cyrillique est `Ll` — tous deux restent signalés.
_CATEGORIE_MODIFICATIVE = "Lm"


def detecter_caracteres_etrangers(
    sections: Sequence[Any],
) -> list[CaractereEtranger]:
    """Les caractères d'une autre écriture, glissés dans la prose.

    ## Le défaut, mesuré

    Étude de marché `f0064333`, 17/08/2026, chapitre 4 :

        …les prochaines années verront probablement l'émergence de標 repères
        de prix et de qualité…

    U+6A19, un idéogramme, au milieu d'une phrase, collé au mot précédent. Le
    modèle a produit là un jeton hors sujet — 標 signifie « marque, étalon » —
    et rien dans la chaîne ne l'a vu. La cliente, elle, l'a vu : « présence
    notamment du caractère 「標」, qui ne doit évidemment pas apparaître dans le
    document final ».

    ## Pourquoi la règle est POSITIVE

    Énumérer les écritures interdites — CJK, cyrillique, arabe… — serait une
    liste ouverte, donc incomplète par construction (règle 4). On énumère au
    contraire ce qu'un livrable français a le DROIT de porter : l'alphabet
    latin, le grec des notations, et quelques signes d'unité.
    """
    trouves: list[CaractereEtranger] = []
    for section in sections:
        corps = getattr(section, "body", "") or ""
        for position, caractere in enumerate(corps):
            if not caractere.isalpha() or caractere in _LETTRES_ADMISES:
                continue
            if unicodedata.category(caractere) == _CATEGORIE_MODIFICATIVE:
                continue
            nom = unicodedata.name(caractere, "")
            if nom.startswith(_ECRITURES_ADMISES):
                continue
            debut = max(0, position - 30)
            trouves.append(CaractereEtranger(
                chapitre=getattr(section, "number", 0),
                titre=getattr(section, "title", ""),
                caractere=caractere,
                nom_unicode=nom or "inconnu",
                contexte=" ".join(corps[debut:position + 30].split()),
            ))
    return trouves


@dataclass(frozen=True)
class MontantNonArrondi:
    """Un montant en monnaie avec plus de deux décimales : un calcul recopié brut."""

    chapitre: int
    titre: str
    montant: str
    decimales: int
    contexte: str
    #: Le même montant recopié plusieurs fois dans le chapitre est UN défaut :
    #: le rejeu du 26/09/2026 rendait « 7 369 320,354 CHF » cinq fois au
    #: chapitre 16 du BP `6c794b18` — onze motifs pour six montants.
    occurrences: int = 1
    #: « 3 000 € » quand « 3,000 € » est un séparateur de milliers à l'anglaise.
    #: Rejeu `3253093a` (11/12/2026), chiffres clés du chapitre 9 : le motif
    #: demandait d'« arrondir au centime » un abonnement de trois mille euros.
    #: Aucun arrondi ne répare cela — le défaut est resté, le dossier bloqué.
    en_milliers: str = ""

    def __str__(self) -> str:
        repetition = (
            f" ({self.occurrences} occurrences dans le chapitre)"
            if self.occurrences > 1 else ""
        )
        if self.en_milliers:
            return (
                f"Montant « {self.montant} » dans le chapitre « {self.titre} »"
                f"{repetition} : la virgule y sépare les MILLIERS, à l'anglaise, "
                "et un lecteur français y lit des millièmes. Le document écrit "
                f"ailleurs « {self.en_milliers} » : écris-le ainsi, avec une "
                f"espace et sans virgule. Contexte : « …{self.contexte}… »."
            )
        return (
            f"Montant « {self.montant} » dans le chapitre « {self.titre} »"
            f"{repetition} : {self.decimales} décimales pour une monnaie qui "
            "n'en a que deux. C'est un calcul recopié brut, que personne n'a "
            "relu : arrondis au centime, ou à l'unité quand le contexte le "
            f"permet. Contexte : « …{self.contexte}… »."
        )


_MONTANT_CAPTURE_RE = re.compile(MONEY_CAPTURED, re.IGNORECASE)
#: La VIRGULE décimale française, suivie de trois chiffres ou plus. Le point
#: n'est pas jugé ici : « 250.000 € » est un point de MILLIERS mal formé, un
#: autre défaut, et le motif doit décrire le vrai (règle 2).
_DECIMALES_EXCESSIVES_RE = re.compile(r",(\d{3,})$")
#: Une unité à ÉCHELLE tolère la précision : « 1,234 M€ » vaut 1 234 000 €.
_UNITE_A_ECHELLE_RE = re.compile(
    rf"^(?:k€|kEUR|M€|Md€|Mds€|{MAGNITUDE_WORDS})$", re.IGNORECASE,
)


def detecter_montants_non_arrondis(sections: Sequence[Any]) -> list[MontantNonArrondi]:
    """Les montants en monnaie de base écrits avec trois décimales ou plus.

    Business plan `6c794b18`, rejeu du gate du 26/09/2026, chapitre 16 : « un
    seuil de rentabilité de 7 369 320,354 CHF dépassé de 235 429,65 CHF ». Un
    banquier y lit un chiffre que personne n'a arrondi — donc que personne n'a
    relu. Le prompt impose depuis le lot 88 le format français des nombres ;
    ce contrôle est ce qui le vérifie sur le document livré (règle 3 : ce qui
    arrive au lecteur se contrôle, pas ce qu'on a demandé).
    """
    trouves: list[MontantNonArrondi] = []
    document = " ".join(
        " ".join((getattr(s, "body", "") or "").split()) for s in sections
    )
    for section in sections:
        corps = getattr(section, "body", "") or ""
        premiers: dict[str, tuple[int, str]] = {}
        compte: dict[str, int] = {}
        for m in _MONTANT_CAPTURE_RE.finditer(corps):
            nombre, unite = m.group(1).strip(), m.group(2).strip()
            decimales = _DECIMALES_EXCESSIVES_RE.search(nombre)
            if not decimales or _UNITE_A_ECHELLE_RE.match(unite):
                continue
            montant = " ".join(m.group(0).split())
            compte[montant] = compte.get(montant, 0) + 1
            if montant not in premiers:
                debut = max(0, m.start() - 30)
                premiers[montant] = (
                    len(decimales.group(1)),
                    " ".join(corps[debut:m.end() + 30].split()),
                )
        for montant, (nb_decimales, contexte) in premiers.items():
            trouves.append(MontantNonArrondi(
                chapitre=getattr(section, "number", 0),
                titre=getattr(section, "title", ""),
                montant=montant,
                decimales=nb_decimales,
                contexte=contexte,
                occurrences=compte[montant],
                en_milliers=_lecture_en_milliers(montant, document),
            ))
    return trouves


_MILLIERS_A_L_ANGLAISE_RE = re.compile(r"^(\d{1,3}),(\d{3})(\D.*)$")


def _lecture_en_milliers(montant: str, document: str) -> str:
    """« 3 000 € » si le document écrit AUSSI ce montant-là, sinon rien.

    « 3,000 € » seul est ambigu : trois euros au millième, ou trois mille. On
    ne tranche que sur preuve — la même somme écrite à la française ailleurs
    dans le document (règle 2 : un motif n'affirme que ce qu'il a vu).
    """
    trouve = _MILLIERS_A_L_ANGLAISE_RE.match(montant)
    if trouve is None:
        return ""
    entier, milliers, unite = trouve.groups()
    attendu = re.compile(
        rf"(?<![\d,.]){entier}[ \u00a0\u202f]{milliers}(?![\d,.])\s*{re.escape(unite.strip())}"
    )
    return f"{entier} {milliers}{unite}" if attendu.search(document) else ""


# ── Deux taux comparés à l'envers ────────────────────────────────────────────

@dataclass(frozen=True)
class ComparaisonInversee:
    """« 8,2 %, supérieure à … 9,5 % » : la phrase dit le contraire des nombres."""

    chapitre: int
    titre: str
    petit: str
    grand: str
    mot: str
    contexte: str

    def __str__(self) -> str:
        return (
            f"Dans le chapitre « {self.titre} », la phrase présente {self.petit} % "
            f"comme « {self.mot} » à {self.grand} % : c'est l'inverse. Compare "
            "les deux nombres et récris la phrase dans le bon sens, ainsi que "
            "toute conclusion qui s'appuyait sur elle (« plus dynamique », "
            f"« en avance »). Contexte : « …{self.contexte}… »."
        )


_TAUX = r"(\d{1,3}(?:,\d+)?)\s?%"
#: Le comparatif suit le premier taux de près — « 8,2 % en 2025, supérieure à »
#: — et son complément ne traverse ni virgule ni parenthèse : au-delà, rien ne
#: dit que les deux taux sont ceux que la phrase compare, et un faux motif
#: bloquerait un document juste (règle 2).
_COMPARAISON_DE_TAUX_RE = re.compile(
    _TAUX
    + r"(?:\s+(?:en|pour|sur)\s+\d{4})?(?:\s+par\s+an)?,?\s+(?:soit\s+)?"
    + r"(?:(?:un|une)\s+(?:rythme|taux|niveau|croissance|part|progression)\s+)?"
    + r"(?:nettement\s+|légèrement\s+|bien\s+|très\s+)?"
    + r"(supérieure?s?|inférieure?s?)\s+(?:à|au|aux)\b"
    + r"([^.;:!?\n%,()]{0,120}?)"
    + _TAUX,
    re.IGNORECASE,
)


def detecter_comparaisons_inversees(sections: Sequence[Any]) -> list[ComparaisonInversee]:
    """Les phrases où le comparatif contredit les deux taux qu'il relie.

    Deux rejeux de suite du même brief (`43f32a49` puis `3253093a`,
    11/12/2026) : « une croissance de 8,2 % en 2025, supérieure à la
    croissance mondiale de l'édition numérique de 9,5 % ». Le relecteur l'a
    relevé chaque fois, en fin de chaîne, sans que la réécriture converge. Une
    comparaison de deux nombres se vérifie par le calcul, pas par une lecture.
    """
    trouves: list[ComparaisonInversee] = []
    for section in sections:
        corps = getattr(section, "body", "") or ""
        vus: set[tuple[str, str]] = set()
        for m in _COMPARAISON_DE_TAUX_RE.finditer(corps):
            premier, mot, _, second = m.groups()
            a, b = float(premier.replace(",", ".")), float(second.replace(",", "."))
            superieur = mot.lower().startswith("sup")
            if a == b or (a > b) == superieur or (premier, second) in vus:
                continue
            vus.add((premier, second))
            debut = max(0, m.start() - 40)
            trouves.append(ComparaisonInversee(
                chapitre=getattr(section, "number", 0),
                titre=getattr(section, "title", ""),
                petit=premier, grand=second, mot=mot.lower(),
                contexte=" ".join(corps[debut:m.end() + 20].split()),
            ))
    return trouves


@dataclass(frozen=True)
class LettreDoublee:
    """Un mot qui commence par une lettre doublée, et que le document sait écrire."""

    chapitre: int
    titre: str
    faute: str
    correction: str
    vues: int

    def __str__(self) -> str:
        return (
            f"Coquille « {self.faute} » dans le chapitre « {self.titre} » : ce "
            f"document écrit « {self.correction} » {self.vues} fois ailleurs. "
            "Corrige la lettre doublée."
        )


def detecter_lettres_doublees(sections: Sequence[Any]) -> list[LettreDoublee]:
    """Les coquilles par doublement de la PREMIÈRE lettre.

    ## Le défaut, relevé par la cliente le 18/08/2026

    Stratégie `f8a29b66`, page 7 : « chiffrage du marché **nnational** estimé
    par triangulation ». Le même document écrit « national » vingt-six fois.

    ## Pourquoi seulement la première lettre

    Le détecteur généralisé — retirer n'importe quelle lettre doublée et voir
    si le mot obtenu existe ailleurs — a été essayé et mesuré sur les quatre
    livrables : il trouvait « nnational », et aussi « limitee », qu'il voulait
    corriger en « limite ». Or « limitée » est un mot ; il figurait sans accent
    parce qu'il appartenait au chapitre désaccentué, que l'autre contrôle
    signale déjà. Un vrai motif, un faux.

    Le doublement en DÉBUT de mot, lui, n'existe pas en français. La règle
    devient sûre, au prix d'être étroite : une coquille au milieu d'un mot
    n'est pas vue. C'est l'arbitrage de la règle 2 — un motif faux coûte une
    régénération payée, un motif manquant coûte une coquille.

    Mesuré sur les quatre documents du 17/08 : un motif, le bon, aucun faux.
    """
    corpus = "\n".join(getattr(s, "body", "") or "" for s in sections)
    vus = Counter(mot.casefold() for mot in _MOT.findall(corpus))
    trouves: list[LettreDoublee] = []
    for section in sections:
        for mot in _MOT.findall(getattr(section, "body", "") or ""):
            bas = mot.casefold()
            corrige = bas[1:]
            if (
                vus[bas] == 1
                and bas[0] == bas[1]
                and vus.get(corrige, 0) >= _CORRECTION_MINIMALE
            ):
                trouves.append(LettreDoublee(
                    chapitre=getattr(section, "number", 0),
                    titre=getattr(section, "title", ""),
                    faute=mot,
                    correction=corrige,
                    vues=vus[corrige],
                ))
    return trouves


#: Combien de fois le document doit écrire le mot CORRECT pour qu'on ose parler
#: de coquille. Trois : en dessous, ce n'est pas une habitude du document, c'est
#: une coïncidence.
_CORRECTION_MINIMALE = 3


@dataclass(frozen=True)
class ChapitreDesaccentue:
    """Un chapitre écrit sans ses accents, dans un document qui en porte."""

    chapitre: int
    titre: str
    mots: tuple[str, ...]

    def __str__(self) -> str:
        echantillon = ", ".join(self.mots[:8])
        return (
            f"Chapitre « {self.titre} » écrit sans accents : {len(self.mots)} "
            f"mots que le reste du document accentue — {echantillon}. "
            "Réécris ce chapitre avec les accents français."
        )


#: En deçà, ce n'est pas un chapitre désaccentué, c'est du hasard.
#:
#: Mesuré sur les quatre livrables du 17/08/2026 : le chapitre fautif du
#: business plan en porte TRENTE-TROIS ; le maximum de tous les autres
#: chapitres des quatre documents, chapitres Sources exclus, est de TROIS.
#: Le seuil est posé au milieu de cet écart, très loin des deux bords.
SEUIL_MOTS_DESACCENTUES = 8


def _sans_accents(mot: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", mot.casefold())
        if unicodedata.category(c) != "Mn"
    )


def _accent_interne(mot: str) -> bool:
    """L'accent porte-t-il ailleurs que sur la dernière lettre ?

    « adressé » et « adresse » sont deux mots français différents, et les
    compter ferait crier sur chaque participe passé du document. « année » et
    « annee » ne sont pas deux mots : le second n'existe pas.
    """
    return any(
        _sans_accents(c) != c.casefold() and i < len(mot) - 1
        for i, c in enumerate(mot)
    )


_MOT = re.compile(r"[A-Za-zÀ-ÿ]{4,}")


def detecter_chapitres_desaccentues(
    sections: Sequence[Any],
) -> list[ChapitreDesaccentue]:
    """Les chapitres produits en ASCII, dans un document qui écrit le français.

    ## Le défaut, mesuré

    Business plan `256e63d8`, 17/08/2026, chapitre 18 « Politique de
    rémunération » :

        | Remuneration modeste et progressive, indexee sur la montee en charge
        | du chiffre d'affaires | Coherente avec un chiffre d'affaires…

    Trente-trois mots que le reste du document accentue. La même zone écrit
    « 1500 EUR/mois » là où le document écrit « € » partout ailleurs : un
    chapitre entier produit en ASCII.

    ## Le document se juge sur LUI-MÊME

    Aucun dictionnaire n'est nécessaire, et c'est ce qui rend le contrôle sûr :
    on ne cherche pas les mots mal orthographiés, on cherche ceux que CE
    document écrit des deux façons. « Rémunération » au titre du chapitre et
    « Remuneration » dans son tableau — la contradiction est interne, donc
    démontrable, donc trouvable par le lecteur (règle 2).

    Les chapitres de sources sont écartés : ils portent des titres anglais, des
    noms propres et des URL, et leur faible taux d'accents est normal.
    """
    corpus = "\n".join(getattr(s, "body", "") or "" for s in sections)
    formes: dict[str, set[str]] = {}
    for mot in _MOT.findall(corpus):
        formes.setdefault(_sans_accents(mot), set()).add(mot)

    # Les mots que le document écrit accentués, l'accent tombant à l'intérieur.
    accentues = {
        cle for cle, vues in formes.items()
        if any(_sans_accents(m) != m.casefold() and _accent_interne(m) for m in vues)
    }

    trouves: list[ChapitreDesaccentue] = []
    for section in sections:
        titre = getattr(section, "title", "") or ""
        if "source" in titre.casefold():
            continue
        corps = getattr(section, "body", "") or ""
        nus = sorted({
            mot for mot in _MOT.findall(corps)
            if _sans_accents(mot) == mot.casefold()
            and _sans_accents(mot) in accentues
        })
        if len(nus) >= SEUIL_MOTS_DESACCENTUES:
            trouves.append(ChapitreDesaccentue(
                chapitre=getattr(section, "number", 0),
                titre=titre,
                mots=tuple(nus),
            ))
    return trouves


# ══════════════════════════════════════════════════════════════════════════
# 12. DOMAINES INEXISTANTS — une adresse qui ne mène nulle part
# ══════════════════════════════════════════════════════════════════════════
#
# Le brief de recherche dit au modèle « ne cite JAMAIS une URL absente de cette
# liste ». Rien ne le vérifiait : `_URL_BIDON_RE` ne connaît que les gabarits
# (example.com, source.fr), et une adresse plausible inventée de toutes pièces
# passait (audit du 26/09/2026).
#
# Comparer chaque domaine au brief serait FAUX par construction : la charte
# ordonne de remonter au PRODUCTEUR de la donnée (Insee, ministère, fédération)
# même quand la recherche n'a rapporté que la presse qui le cite — son domaine
# ne sera jamais dans le brief. On ne juge donc que ce qu'on peut prouver : un
# domaine que rien ne nous a donné et qui N'EXISTE PAS (aucune résolution DNS)
# est un lien mort, motif vrai et trouvable par le lecteur (règle 2). Une panne
# DNS temporaire n'accuse personne. Un chemin inventé sur un domaine réel reste
# hors de portée sans requête HTTP — limite assumée, nommée ici.
#
# ## Ce que ce contrôle MESURE vraiment, et ce qu'il ne doit plus affirmer
#
# `socket.getaddrinfo` rend `EAI_NONAME` dans DEUX situations que rien ne
# distingue depuis la bibliothèque standard :
#
#     cityshop.com.cn     la zone n'existe pas         (NXDOMAIN)
#     citysuper.com.tw    la zone EXISTE, le site est  (NODATA : NS trouvé,
#                         sur « www », l'apex n'a           aucun A à l'apex)
#                         aucune adresse
#
# Mesuré le 06/11/2026 sur `03c9291b`, par un second résolveur : trois enseignes
# RÉELLES du document — `citysuper.com.tw`, `isetan.co.jp`, `samsclub.cn` — sont
# dans le second cas. Le motif leur disait « le domaine n'existe pas » : c'est
# FAUX, et un motif faux fait payer une réécriture pour retirer un concurrent
# qui existe (règle 2). Elles n'étaient muettes que par la liste blanche —
# donc par chance, pas par construction.
#
# On n'affirme donc plus que le domaine n'existe pas. On affirme ce qui a été
# mesuré et qui est vrai des deux cas : **l'adresse écrite ne répond pas**, et
# un lecteur qui la saisit n'arrive nulle part. La réparation couvre les deux
# (vérifier l'adresse, « www » compris, ou la retirer).


@dataclass(frozen=True)
class DomaineInexistant:
    """Une adresse citée dont l'hôte écrit ne répond pas au DNS."""

    chapitre: int
    titre: str
    adresse: str
    hote: str

    def __str__(self) -> str:
        return (
            f"Adresse « {self.adresse} » dans le chapitre « {self.titre} » : "
            f"l'hôte « {self.hote} » ne répond pas (aucune résolution DNS). Un "
            "lecteur qui saisit cette adresse n'arrive nulle part. Vérifie "
            "l'adresse exacte du site — elle est souvent sur « www. » —, "
            "retire-la, ou remplace-la par une adresse du bloc des sources "
            "collectées."
        )


_PORT_RE = re.compile(r":\d+$")


def _hote(adresse: str, *, garder_www: bool = False) -> str:
    """« https://www.Insee.fr:443/fr/stat » → « insee.fr », ou « www.insee.fr ».

    `garder_www=True` rend l'hôte **tel que le lecteur le saisit**. C'est la
    forme à interroger : `www.citysuper.com.tw` répond là où
    `citysuper.com.tw` ne répond pas, et juger la seconde quand le document
    écrit la première, c'est accuser une adresse qui marche — la faute même
    que la troncature `.com.tw` → `.com` avait produite (06/11/2026).

    La forme SANS `www` reste celle de la liste blanche : `_admis` y compare
    par suffixe, si bien qu'un `insee.fr` admis couvre `www.insee.fr` cité.
    """
    sans_schema = re.sub(r"^[a-z][a-z0-9+.-]*://", "", adresse.strip(), flags=re.IGNORECASE)
    hote = sans_schema.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    hote = _PORT_RE.sub("", hote).strip(".").lower()
    if garder_www:
        return hote
    return hote[4:] if hote.startswith("www.") else hote


def hotes_cites(texte: str, *, garder_www: bool = False) -> dict[str, str]:
    """Chaque domaine cité dans `texte`, avec une adresse qui le porte.

    Une URL complète comme un domaine nu (« gold.fr/vente-or ») : les deux
    formes que les livrables emploient (`adresse_de_la_source`).

    `garder_www=True` pour interroger le DNS ; par défaut pour la liste
    blanche, qui se compare par suffixe (voir `_hote`).
    """
    trouves: dict[str, str] = {}
    for motif in (_URL_RE, _DOMAINE_RE):
        for m in motif.finditer(texte or ""):
            adresse = m.group(0).rstrip(".,;:")
            hote = _hote(adresse, garder_www=garder_www)
            if "." in hote and hote not in trouves:
                trouves[hote] = adresse
    return trouves


#: Les terminaisons connues, prises à leur source unique (règle 5).
_JEU_DES_TERMINAISONS = frozenset(_TERMINAISONS.split("|"))


def _est_un_suffixe(hote: str) -> bool:
    """« com.sg », « com.tw », « co.jp », « gouv.fr » : un suffixe, pas un domaine.

    Un hôte dont TOUS les morceaux sont des terminaisons connues ne désigne
    personne : il n'y a pas de nom devant. Admettre un tel hôte, c'est admettre
    tout un pays — voir `_admis`.
    """
    morceaux = hote.split(".")
    return len(morceaux) >= 2 and all(m in _JEU_DES_TERMINAISONS for m in morceaux)


def _admis(hote: str, hotes_admis: Collection[str]) -> bool:
    """Un sous-domaine d'un hôte admis est admis : « data.insee.fr » pour « insee.fr ».

    ## Pourquoi un SUFFIXE n'admet rien

    Mesuré le 06/11/2026 sur `6616a393`. Le document écrivait « (avec Cold
    Storage, même groupe com.sg) » — une phrase abîmée, et pour le lecteur du
    contrôle une adresse `com.sg`, qui ne répond pas. Le gate n'en a rien dit.

    La cause est ici : la comparaison se fait par SUFFIXE, et la liste blanche
    est construite en lisant les adresses de textes **extraits de PDF** (le
    brief de recherche, les documents du client). Un retour à la ligne au
    milieu d'une adresse y fabrique un fragment :

        « https://www.fairprice.\\ncom.sg/produits »  ->  « com.sg »
        « citysuper.\\ncom.tw »                       ->  « com.tw »

    Et `com.tw` admis fait finir par `.com.tw` **tous** les domaines taïwanais
    du livrable, inventés compris. Un seul retour à la ligne dans le PDF d'une
    cliente peut donc aveugler le contrôle sur un marché entier.

    **Ce n'était PAS la cause du silence sur `citysuper.com.tw`**, contrairement
    à ce que ce commentaire a affirmé le 06/11/2026. La prédiction qui allait
    avec — « ces hôtes deviendront des motifs après déploiement » — a été
    vérifiée et elle est FAUSSE : rien n'a bougé. La vraie cause était
    `EAI_NODATA`, voir `_SANS_ADRESSE`. Ce garde-fou reste nécessaire comme
    trou latent, démontré mécaniquement par ses tests ; il n'explique aucun
    silence observé.

    Le défaut n'est pas la composition de la liste (règle 4), c'est qu'un hôte
    SANS NOM devant sa terminaison puisse y entrer. Un tel hôte ne désigne
    personne, donc il n'admet personne.

    Ce que cela coûte, nommé : un domaine réel dont tous les morceaux sont des
    mots de terminaison (« shop.de », « app.fr ») n'est plus admis. Il n'est
    pas accusé pour autant — la liste ne fait que SAUTER la requête DNS, et un
    domaine qui existe répond. Le seul cas perdu est un domaine MORT, donné par
    un humain, et nommé uniquement de terminaisons.
    """
    return any(
        hote == admis or hote.endswith("." + admis)
        for admis in hotes_admis
        if not _est_un_suffixe(admis)
    )


#: Les codes qui disent « cet hôte n'a pas d'adresse », sur TOUTES les
#: plateformes.
#:
#: ## Pourquoi il en faut deux, mesuré le 06/11/2026
#:
#: Un nom peut échouer de deux façons que le DNS distingue :
#:
#:     NXDOMAIN   le nom n'existe pas                  -> EAI_NONAME
#:     NODATA     le nom EXISTE, sans adresse à l'apex -> EAI_NODATA
#:
#: Or `EAI_NODATA` vaut **-5 sur la glibc** — la production — et **11001 sur
#: Windows**, où il est confondu avec `EAI_NONAME`. Le contrôle rendait donc
#: deux verdicts différents sur le MÊME document selon la machine : il accusait
#: en local et se taisait en production.
#:
#: Mesuré sur l'étude `6616a393` et la reprise `03c9291b`, la partition est
#: exacte — les quatre hôtes signalés sont NXDOMAIN, les quatre muets sont
#: NODATA :
#:
#:     signales : cityshop.com.cn  miacbon.com.cn  culinaconcepts.com
#:                thefrenchgrocer.com.sg
#:     muets    : citysuper.com.tw  isetan.co.jp  samsclub.cn  com.sg
#:
#: C'est la VRAIE cause du silence sur `citysuper.com.tw`, que j'avais imputée
#: d'abord au socle, puis au brief de recherche, puis à un suffixe dans la
#: liste blanche. Aucune des trois.
#:
#: Et le verdict est désormais tranché, pas subi : un hôte sans adresse NE
#: RÉPOND PAS, c'est ce que le motif affirme, et c'est vrai des deux cas — le
#: lecteur qui saisit l'adresse n'arrive nulle part. Règle 5 : une seule source
#: par vérité, et ce n'est pas la plateforme.
_SANS_ADRESSE = frozenset(
    code
    for code in (getattr(socket, "EAI_NONAME", None), getattr(socket, "EAI_NODATA", None))
    if code is not None
) | {-2, -5}  # les valeurs de la glibc, nommées pour que le test vaille partout


def resoudre_dns(hote: str) -> bool | None:
    """True : l'hôte a une adresse ; False : il n'en a pas ; None : on ne sait pas.

    `EAI_NONAME` (nom inconnu) et `EAI_NODATA` (nom connu, sans adresse) valent
    tous deux « ne répond pas » — voir `_SANS_ADRESSE`. Toute autre erreur —
    résolveur injoignable, délai — vaut « on ne sait pas » : ne pas savoir
    n'autorise pas à accuser.
    """
    try:
        socket.getaddrinfo(hote, None)
    except socket.gaierror as erreur:
        if erreur.errno in _SANS_ADRESSE:
            return False
        return None
    except OSError:
        return None
    return True


#: Au-delà, on cesse d'interroger le DNS : un document n'a pas cent domaines
#: hors brief, et un gate ne doit pas devenir un scanner.
_DOMAINES_VERIFIES_MAX = 60


def detecter_domaines_inexistants(
    sections: Sequence[Any],
    hotes_admis: Collection[str],
    *,
    resoudre: Callable[[str], bool | None] = resoudre_dns,
) -> list[DomaineInexistant]:
    """Les adresses du document dont l'hôte écrit, inconnu de nous, ne répond pas.

    L'hôte est interrogé **tel qu'il est écrit** (`garder_www=True`) : c'est ce
    que le lecteur saisit. La liste blanche, elle, est sans `www` et se compare
    par suffixe (`_admis`), si bien qu'un domaine admis couvre ses
    sous-domaines.
    """
    trouves: list[DomaineInexistant] = []
    verdicts: dict[str, bool | None] = {}
    for section in sections:
        corps = getattr(section, "body", "") or ""
        for hote, adresse in hotes_cites(corps, garder_www=True).items():
            if _admis(hote, hotes_admis):
                continue
            if hote not in verdicts:
                if len(verdicts) >= _DOMAINES_VERIFIES_MAX:
                    break
                verdicts[hote] = resoudre(hote)
            if verdicts[hote] is False:
                trouves.append(DomaineInexistant(
                    chapitre=getattr(section, "number", 0),
                    titre=getattr(section, "title", ""),
                    adresse=adresse,
                    hote=hote,
                ))
    return trouves


# ══════════════════════════════════════════════════════════════════════════
# 13. DATES ISO — « 2026-08-08 » n'a rien à faire dans un document français
# ══════════════════════════════════════════════════════════════════════════
#
# Jusqu'au lot 95, la ligne du socle injectée dans chaque prompt datait ses
# chiffres « arrêté au 2026-08-08 », et le modèle recopie la forme qu'on lui
# donne. La source est corrigée ; ce contrôle vérifie ce que le lecteur reçoit
# (règle 3). Les adresses sont retirées avant la recherche : un chemin d'URL
# porte souvent une date ISO, et elle y est légitime.

_DATE_ISO_RE = re.compile(r"(?<![\w/.-])(20\d\d-\d\d-\d\d)(?![\w/-])")


@dataclass(frozen=True)
class DateIso:
    """Une date écrite à la machine dans la prose."""

    chapitre: int
    titre: str
    date: str
    contexte: str

    def __str__(self) -> str:
        return (
            f"Date « {self.date} » dans le chapitre « {self.titre} » : forme ISO "
            "dans un document français. Écris-la en toutes lettres (« 8 août "
            f"2026 »). Contexte : « …{self.contexte}… »."
        )


def detecter_dates_iso(sections: Sequence[Any]) -> list[DateIso]:
    """Les dates ISO de la prose, adresses exclues ; une par (chapitre, date)."""
    trouves: list[DateIso] = []
    for section in sections:
        corps = getattr(section, "body", "") or ""
        sans_adresses = _DOMAINE_RE.sub(" ", _URL_RE.sub(" ", corps))
        vues: set[str] = set()
        for m in _DATE_ISO_RE.finditer(sans_adresses):
            if m.group(1) in vues:
                continue
            vues.add(m.group(1))
            debut = max(0, m.start() - 30)
            trouves.append(DateIso(
                chapitre=getattr(section, "number", 0),
                titre=getattr(section, "title", ""),
                date=m.group(1),
                contexte=" ".join(sans_adresses[debut:m.end() + 30].split()),
            ))
    return trouves


# ══════════════════════════════════════════════════════════════════════════
# 14. MOTS ANGLAIS — « already financé » dans un document français
# ══════════════════════════════════════════════════════════════════════════
#
# Business plan ÉCLORE (`cb59cede`, 29/09/2026), p. 67 : « already financé ».
# Le moteur structuré répare désormais les mots de la liste close avant le
# rendu (`chapitres.typographie.remplacer_les_mots_anglais`). Ce contrôle
# vérifie ce que le lecteur REÇOIT (règle 3), et il voit deux choses que la
# réparation ne règle pas :
#
# - les mots AMBIGUS (« overall », « hence »…), que la réparation ne tranche
#   pas faute d'équivalent unique : ils se réécrivent au chapitre, à partir
#   de deux occurrences (`SEUIL_MOTS_ANGLAIS_AMBIGUS`) ;
# - un mot sans ambiguïté que la réparation a dû laisser, parce que son
#   équivalent aurait fait dépasser la borne d'un champ ;
# - tout texte qui n'est pas passé par la réparation — un chapitre de
#   l'ancienne chaîne markdown, un chapitre produit avant elle.
#
# La liste et la lecture sont celles de la réparation, importées : un mot que
# l'une signale et que l'autre ignore serait un motif qu'aucune reprise ne
# fermerait (règles 5 et 9).


@dataclass(frozen=True)
class MotAnglaisTrouve:
    """Un mot anglais de la liste close, dans une phrase française."""

    chapitre: int
    titre: str
    mot: str
    equivalent: str | None
    contexte: str
    #: Le même mot répété dans le chapitre est UN défaut, comme pour les
    #: montants non arrondis : un motif par mot, pas par occurrence.
    occurrences: int = 1

    def __str__(self) -> str:
        repetition = (
            f" ({self.occurrences} occurrences dans le chapitre)"
            if self.occurrences > 1 else ""
        )
        remede = (
            f"Écris « {self.equivalent} »."
            if self.equivalent
            else "Écris son équivalent français, selon le sens de la phrase."
        )
        return (
            f"Mot anglais « {self.mot} » dans le chapitre « {self.titre} »"
            f"{repetition}, au milieu d'une phrase française. {remede} "
            f"Contexte : « …{self.contexte}… »."
        )


def detecter_mots_anglais(sections: Sequence[Any]) -> list[MotAnglaisTrouve]:
    """Les mots anglais de la liste close restés dans la prose livrée.

    Adresses retirées avant la lecture, comme pour les dates ISO : un domaine
    ou un chemin d'URL porte des mots anglais légitimes. Une phrase anglaise —
    un titre de publication cité — n'est pas signalée : c'est la lecture de la
    réparation, qui l'épargne pour la même raison.

    Un chapitre n'est signalé que pour un mot SANS ambiguïté resté en place,
    ou pour au moins `SEUIL_MOTS_ANGLAIS_AMBIGUS` occurrences ambiguës : un
    motif coûte une réécriture du chapitre entier.
    """
    from .chapitres.typographie import mots_anglais  # noqa: PLC0415

    trouves: list[MotAnglaisTrouve] = []
    for section in sections:
        corps = getattr(section, "body", "") or ""
        sans_adresses = _DOMAINE_RE.sub(" ", _URL_RE.sub(" ", corps))
        premiers: dict[str, MotAnglaisTrouve] = {}
        compte: Counter[str] = Counter()
        for trouve in mots_anglais(sans_adresses):
            cle = trouve.mot.casefold()
            compte[cle] += 1
            if cle in premiers:
                continue
            debut = max(0, trouve.debut - 30)
            premiers[cle] = MotAnglaisTrouve(
                chapitre=getattr(section, "number", 0),
                titre=getattr(section, "title", ""),
                mot=trouve.mot,
                equivalent=trouve.equivalent,
                contexte=" ".join(sans_adresses[debut:trouve.fin + 30].split()),
            )
        ambigus = sum(
            compte[cle] for cle, t in premiers.items() if t.equivalent is None
        )
        trouves.extend(
            replace(t, occurrences=compte[cle])
            for cle, t in premiers.items()
            # Un mot SANS ambiguïté encore là, c'est une réparation qui n'a pas
            # pu le remplacer (champ borné, chapitre non réparé) : toujours
            # signalé. Un mot ambigu ne l'est qu'à partir du seuil, voir
            # `SEUIL_MOTS_ANGLAIS_AMBIGUS`.
            if t.equivalent is not None or ambigus >= SEUIL_MOTS_ANGLAIS_AMBIGUS
        )
    return trouves


#: Combien d'occurrences AMBIGUËS (« overall », « hence »…) il faut dans un
#: chapitre pour le signaler.
#:
#: ## Pourquoi pas une seule
#:
#: Relecture du 29/09/2026 : le motif `mot_anglais` est réparable au chapitre,
#: donc chaque motif renvoie le chapitre ENTIER en réécriture — un appel payé,
#: plusieurs minutes, et un chapitre qui peut revenir avec d'autres défauts
#: qu'il n'avait pas. Pour un seul « overall » isolé, le remède coûte plus que
#: le mal. Deux occurrences ambiguës disent autre chose : une habitude du
#: rédacteur, qui mérite la reprise. Un mot sans ambiguïté, lui, n'attend pas
#: le seuil — la réparation aurait dû le remplacer, et ne l'a pas pu.
SEUIL_MOTS_ANGLAIS_AMBIGUS = 2

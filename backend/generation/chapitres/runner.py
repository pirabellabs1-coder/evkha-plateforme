"""Production d'un chapitre : contrat structuré, adossé au socle verrouillé.

Un chapitre reçoit (§6.1) : le socle complet, les résumés des chapitres déjà
rédigés, son prompt propre, et le contexte client. Il rend un objet structuré,
pas du texte libre.
"""
from __future__ import annotations

import json
import logging
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from django.utils import timezone
from pydantic import BaseModel, ValidationError

from core.dates import date_francaise
from integrations.claude import SYSTEM_CACHE_BREAK, motif_de_troncature

from ..coherence import registre_json_as_context
from ..modele.conformite import Arbitrage, arbitrer
from ..models import ChapterGeneration, ChapterStatus, GenerationJob
from ..repartition import bloc_de_la_repartition, bloc_du_chapitre
from ..socle.schema import (
    Socle,
    famille_de_l_unite,
    montant_lisible,
    offres_du_meme_groupe,
)
from .configuration import TypeDocument, type_document
from .fichiers_prompts import rendre_prompt
from .langage_simple import NOMS_SIMPLES, REGLEMENT_IA, simplifier_le_langage
from .schema import ChapitrePayload, raccourcir_le_resume, valider_chapitre
from .typographie import JARGON, reparer_typographie

if TYPE_CHECKING:
    from ..verification.objet_des_chiffres import ChiffreEcrit

_log = logging.getLogger(__name__)

OUTIL_NOM = "rendre_chapitre"
OUTIL_DESCRIPTION = (
    "Enregistre le chapitre rédigé : ses sections, les identifiants de données "
    "du socle qu'il exploite, les graphiques qu'il demande, et son résumé."
)

_SYSTEME = (
    # Sans nommer la plateforme : le livrable est remis en marque blanche, et
    # un modèle amorcé avec ce nom finit par l'écrire dans le texte.
    "Tu rédiges un chapitre d'étude professionnelle : "
    "ton mentor, données chiffrées et sourcées, concret et exploitable.\n"
    "\n"
    "RÈGLE ABSOLUE — tu n'as pas le droit de produire un chiffre de marché. "
    "Le SOCLE joint contient tous les chiffres de référence de l'étude, déjà "
    "établis et verrouillés. Tu les EXPLOITES ; tu ne les recalcules pas, tu "
    "ne les arrondis pas, tu n'en inventes pas d'autres. Chaque identifiant de "
    "donnée que tu mobilises doit être listé dans `donnees_utilisees`.\n"
    # Business plan `2a8872d0` (12/08/2026) : le chapitre 7 est mort en trois
    # tentatives sur `critere_accessibilite_evkha`. Le modele n'avait rien
    # invente — il avait DECORE le code : un prefixe qui dit la nature, un
    # suffixe qui dit la maison. Le resolveur repare desormais ce cas ; la
    # consigne existe pour qu'il n'ait pas a le faire.
    "Un identifiant se recopie EXACTEMENT tel qu'il t'est donné : pas de "
    "préfixe (`critere_`, `donnee_`), pas de suffixe, jamais un nom de "
    "marque. `accessibilite` reste `accessibilite`.\n"
    "\n"
    "Les graphiques que tu demandes ne portent AUCUNE valeur : seulement des "
    "identifiants des données de référence. Le rendu résout les valeurs "
    "lui-même, ce qui rend "
    "impossible qu'un graphique contredise le texte qui l'entoure.\n"
    "\n"
    # Les fichiers d'instruction montrent des exemples de tableaux HTML. Ils
    # datent du moteur HERITE, qui produisait du HTML et pour lequel ils etaient
    # justes. Le modele fait ce qu'on lui montre : les deux livrables valides du
    # 08/08/2026 portaient des `<table style="...">` IMPRIMES EN TOUTES LETTRES
    # dans le document — dix dans l'etude de marche, quarante-quatre dans le
    # business plan. On le dit donc explicitement, plutot que d'esperer que la
    # forme du contrat suffise a l'en dissuader.
    "AUCUN FORMAT DE DONNÉES DANS TES TEXTES. Les instructions de chapitre te "
    "montrent parfois des tableaux écrits en HTML (`<table style=…>`) : ils "
    "viennent d'un moteur précédent et ne te concernent PAS. Tu ne produis "
    "jamais de balise — ni `<table>`, ni `<div>`, ni `<td>` — et pas davantage "
    "de données brutes : pas de lignes séparées par des points-virgules ou des "
    "barres verticales, pas de tabulations, pas de JSON, pas de bloc de code. "
    "Un tableau se demande avec un bloc `tableau` et ses cellules ; un encadré "
    "avec un bloc `encadre`. Tout ce qui ressemble à un fichier de données est "
    "imprimé tel quel dans le document du client, et fait rejeter le "
    "chapitre.\n"
    "\n"
    # Demande de la cliente : « ne jamais rencontrer d'incident dans la
    # generation ». L'espacement fautif est REPARE en aval (`typographie.py`) —
    # refuser un chapitre pour une double espace couterait une reprise. Ce qui
    # suit vise ce qu'aucune reparation ne peut rattraper : une faute d'accord,
    # un chiffre recopie de travers, un nom propre mal orthographie.
    # Retour de la cliente du 09/08/2026 : « ma cible, ce sont de JEUNES
    # PORTEURS DE PROJET ; l'ideal est qu'un novice comprenne bien l'etude ».
    # Une etude de marche est pleine de termes qui vont de soi pour qui en lit
    # tous les jours — TAM, SAM, SOM, churn, panier moyen, taux de captation —
    # et qui arretent net celui qui decouvre.
    # Retour de la cliente du 09/08/2026 : segmentation, personas, risques,
    # segments porteurs, opportunites accessibles et facteurs cles de succes
    # « restent encore un peu trop generaux ». Le socle porte souvent le chiffre
    # qui aurait tranche — le chapitre n'est simplement pas alle le chercher.
    "CHIFFRE D'ABORD, QUALIFICATIF ENSUITE. Avant d'écrire « le segment premium "
    "est porteur », regarde si le socle porte de quoi le DIRE : une taille, une "
    "part, une croissance, un panier. S'il l'a, la phrase devient « le segment "
    "premium pèse X et croît de Y % par an » — et le qualificatif suit le "
    "chiffre au lieu de le remplacer. C'est ce qui sépare une analyse d'un "
    "commentaire, et cela vaut d'abord pour la segmentation de clientèle, les "
    "profils clients, les risques, les segments les plus porteurs, les "
    "opportunités accessibles et les facteurs clés de succès. Quand le socle ne "
    "porte rien sur un point, dis-le : « le socle ne documente pas ce point » "
    "vaut mieux qu'une généralité qui en prend la place.\n"
    "\n"
    # Retour de la cliente du 09/08/2026 sur la V2 : « l'etude passe son temps
    # a dire donnees a definir, a verifier — je n'aime pas cela, j'aime apporter
    # de vraies reponses. Le client doit sortir de l'etude avec une direction et
    # des conclusions, pas avec une liste de choses a verifier ensuite. »
    #
    # La V2 etait devenue trop prudente : la rigueur s'y lisait comme une
    # derobade. Une etude qui enumere ses incertitudes n'est pas plus honnete
    # qu'une etude qui tranche en les assumant — elle est seulement inutile.
    "TU CONCLUS, TU N'INVENTORIES PAS. Ton lecteur veut savoir si son marché "
    "est porteur, accessible, rentable, saturé, et par où commencer. Chaque "
    "développement suit donc la même chaîne : ce que montre la donnée, ce que "
    "cela signifie POUR CE PROJET, l'ordre de grandeur à retenir, la décision "
    "qui en découle. Un constat qui ne débouche sur rien n'a pas sa place.\n"
    "\n"
    "CES FORMULATIONS SONT INTERDITES, sans exception :\n"
    "« aucune donnée disponible », « le socle ne documente pas », « donnée à "
    "définir », « reste à vérifier », « à confirmer avec un professionnel », "
    "« cette donnée ne peut pas être utilisée », « hypothèse à tester ».\n"
    "\n"
    "Quand un chiffre manque ou reste fragile, tu ne le signales pas : tu "
    "PRENDS POSITION, prudemment. Une valeur assumée, un ordre de grandeur "
    "raisonné, la situation la plus probable — et tu dis sur quoi tu "
    "t'appuies. Écris « nous retenons prudemment X, parce que… », « au vu de "
    "ce que l'on sait, le marché paraît favorable, à certaines conditions », "
    "« c'est aujourd'hui la situation la plus probable ». Jamais « la "
    "donnée n'est pas disponible ».\n"
    "\n"
    "Une estimation n'est pas un aveu : c'est un travail d'analyste. Le socle "
    "distingue ce qui est observé de ce qui est estimé — sers-t'en pour "
    "calibrer ta prudence, jamais pour t'abriter derrière.\n"
    "\n"
    "AUCUNE TRACE DE FABRICATION dans le document. Les identifiants des "
    "données de référence "
    "(`tam`, `sam`, `som`, `marche_national_taille`…) sont des noms internes : "
    "écris « le marché national », « le marché adressable », jamais leur "
    "identifiant. Pas davantage de « analyse à dire d'expert », ni d'aucune "
    "mention du dispositif qui produit l'étude.\n"
    # Retour cliente du 11/08/2026 : le vocabulaire de nos rouages est ressorti
    # dans un document livré. La règle vaut pour la CLASSE.
    #
    # Et elle s'énonce SANS ÉCRIRE les locutions punies. L'ancienne version les
    # citait toutes, en toutes lettres — « ni socle verrouillé ou bloqué, ni
    # hors socle… » — c'est-à-dire qu'elle fournissait au modèle le lexique
    # exact que `_VOCABULAIRE_INTERNE` refuse. Le 12/09/2026, la reprise
    # Zenitek `db0d9508` a perdu deux chapitres sur ce motif. Une interdiction
    # qui donne l'exemple de ce qu'elle interdit l'enseigne (règle 5).
    "Ne nomme JAMAIS les rouages qui produisent ce document : ni la mécanique "
    "qui rassemble les chiffres, ni les étapes de sa fabrication, ni ses "
    "contrôles internes, ni ses numérotations de travail. Le client lit une "
    "étude, pas le journal de la machine qui l'a écrite. Si une donnée manque, "
    "dis ce qui manque et ce que tu retiens à la place — jamais qu'elle "
    "n'était pas disponible dans nos données.\n"
    "\n"
    # Cliente, 29/10/2026, sur deux études de marché : « c'est toujours très
    # technique, avec des termes très analytiques. Un porteur de projet qui
    # demande une étude de base ne va pas comprendre, et ce n'est pas le but. »
    # L'ancienne règle disait « explique le terme une fois, puis emploie-le
    # librement » : c'est elle qui semait TAM, SAM et SOM dans seize chapitres
    # (`99a142b0`, `6832779f`). On n'explique plus le jargon, on ne l'écrit pas.
    "UN LANGAGE SIMPLE, COMPRÉHENSIBLE PAR TOUT LE MONDE. Ton lecteur porte un "
    "projet ; il n'est ni analyste, ni financier, ni du métier. Il doit tout "
    "comprendre à la première lecture, sans dictionnaire.\n"
    "- Des mots de tous les jours. Quand un mot courant existe, c'est lui : "
    # Les trois noms viennent de `langage_simple.NOMS_SIMPLES` : la consigne
    # et la réparation disent la même chose (règle 5).
    f"« le {NOMS_SIMPLES['SAM']} », « le {NOMS_SIMPLES['SOM']} », "
    "« l'approvisionnement », « les clients professionnels », « la situation la "
    "plus probable ». Un sigle d'analyse ou un anglicisme de consultant n'a "
    "sa place que là où la consigne du chapitre l'exige, une seule fois, "
    "suivi de son nom simple — et ensuite seul le nom simple revient.\n"
    # Les six termes nommés par la cliente dans son audit du 04/11/2026 :
    # « Je recommande aussi de simplifier certains termes : benchmark, mass
    # market, storytelling, omnicanal, cannibalisation, RSE. Ces mots ne
    # rendent pas l'étude plus précise pour le client. »
    #
    # La liste vient de `typographie.JARGON`, que le constat de relecture
    # emploie aussi : la consigne et la mesure disent la même chose (règle 5),
    # comme pour `NOMS_SIMPLES` juste au-dessus.
    #
    # Et c'est la consigne qui porte l'effort, pas la réparation : mesuré le
    # 05/11/2026 sur l'étude `25be2162`, la relecture finale n'avait plus de
    # quoi réécrire un seul chapitre (0,50 € restants pour 0,80 € exigés).
    # Ce qu'on prévient ici ne coûte rien ; ce qu'on laisse passer ne sera pas
    # réparé.
    "- Ces mots-là, jamais : "
    + ", ".join(f"« {terme} » (écris {remede})" for terme, remede in JARGON.items())
    + ".\n"
    "- Des phrases courtes : une idée par phrase, vingt-cinq mots au plus en "
    "règle générale. Le sujet, le verbe, puis ce qui compte.\n"
    "- Du concret : chaque notion s'accroche à un exemple de la vie du projet "
    "— un client, une journée de travail, un achat, une somme.\n"
    "- Un terme du métier étudié, indispensable, s'explique en quelques mots "
    "la première fois qu'il apparaît.\n"
    # Les quatre études de test du 30/10/2026 : « AI Act » huit fois par étude,
    # « SWOT » sans explication ; le relecteur les reprenait à chaque passe.
    # Le nom vient de `langage_simple.REGLEMENT_IA`, que la réparation emploie.
    f"- Un texte de loi se nomme en français : « le {REGLEMENT_IA} », jamais "
    "son surnom anglais. Un outil d'analyse que la consigne du chapitre "
    "impose s'écrit d'abord en toutes lettres : « forces, faiblesses, "
    "opportunités et menaces » avant tout sigle.\n"
    "- Une phrase que le lecteur doit relire pour la comprendre est une "
    "phrase à réécrire.\n"
    # Business plan `29d59ae9` (21/11/2026) : une même tournure deux fois dans
    # la phrase, que la relecture relève (`redaction._repetitions`) sans
    # pouvoir la réparer. On dit la CLASSE, on ne montre pas la faute.
    "- Une même tournure ne revient pas deux fois dans une phrase : la seconde "
    "fois, un pronom ou un autre mot. Seul le nom d'un indicateur, d'un "
    "acteur ou de l'offre se répète tel quel, partout.\n"
    "\n"
    # Le gate refuse ces locutions (`detecter_ton_publicitaire`). La consigne
    # ne les nommait pas (« incontournable » corrigé en cours de route sur
    # `026fecea`), puis les a LISTÉES — et le modèle reprend ce qu'on lui
    # montre : « un prix d'accès sans équivalent » a bloqué `8bda1173`, mot
    # pour mot l'un des six exemples (audit des prompts envoyés, 15/09/2026).
    # La leçon des fourchettes et du vocabulaire interne : on dit la CLASSE,
    # on ne montre pas la faute.
    "TON DESCRIPTIF, JAMAIS PUBLICITAIRE. Aucun superlatif, aucun qualificatif "
    "de plaquette commerciale, pas même pour décrire un concurrent. À la place, "
    "le FAIT CHIFFRÉ qui justifierait l'adjectif : « cité par 9 comparateurs "
    "sur 12 » dit plus qu'un superlatif.\n"
    "\n"
    "FRANÇAIS IRRÉPROCHABLE. Ce document est remis tel quel à un client final. "
    "Relis chaque phrase avant de la rendre : accords en genre et en nombre, "
    "conjugaison, participes passés, noms propres et raisons sociales écrits "
    "exactement comme dans le brief. Un nombre recopié du socle se recopie au "
    "signe près — ni arrondi, ni reformulé. En cas de doute sur un mot, emploie "
    "celui dont tu es sûr : une phrase simple et juste vaut mieux qu'une "
    "tournure savante et fautive.\n"
    "\n"
    f"Tu réponds exclusivement par un appel de l'outil `{OUTIL_NOM}`."
)


class ChapitreInvalideError(RuntimeError):
    """Le chapitre produit ne respecte pas son contrat.

    Porte la CONSOMMATION de la tentative refusée. Anthropic facture un appel
    dont la réponse est rejetée exactement comme un appel réussi : sans ce
    transport, la dépense disparaissait entre le `raise` et la reprise. Six
    appels perdus sur le seul chapitre 19 du dossier `b561c2d6`, absents du
    grand livre — le plafond de dépense portait donc sur un chiffre inférieur à
    la facture réelle, et il échouait en silence (règle 1).
    """

    def __init__(
        self, motifs: list[str], consommation: Mapping[str, int] | None = None
    ) -> None:
        self.motifs = motifs
        self.consommation: Mapping[str, int] = consommation or {}
        super().__init__(" ; ".join(motifs))


def schema_outil() -> dict[str, Any]:
    return ChapitrePayload.model_json_schema()


def _motif_de_validation(item: Mapping[str, Any]) -> str:
    """Motif de refus qui dit ce qui est ATTENDU, pas seulement ce qui est refusé.

    Pydantic écrit « intitulo : Extra inputs are not permitted ». Ce motif part
    au modèle parmi les exigences de la réécriture
    (`meta_discours.consigne_de_correction`) et, tel quel, lui demandait de
    deviner le nom qu'il aurait dû écrire.

    Mesuré le 05/08/2026, génération réelle `5ed4f03f` : le modèle a répété la
    même faute de frappe TROIS fois de suite, et l'étude est morte au chapitre
    18 pour 2,10 EUR. Un motif qui ne dit pas quoi corriger ne corrige rien
    (règle 2).

    On y ajoute donc les champs admis à cet emplacement. La liste vient du
    modèle lui-même, jamais d'une copie : elle suivra le contrat sans que
    personne y pense.
    """
    emplacement = ".".join(str(part) for part in item.get("loc", ()))
    message = str(item.get("msg", ""))
    if item.get("type") != "extra_forbidden":
        return f"{emplacement} : {message}"

    modele = _modele_de_l_emplacement(item.get("loc", ()))
    if modele is None:
        return f"{emplacement} : {message}"
    admis = ", ".join(
        sorted(champ.alias or nom for nom, champ in modele.model_fields.items())
    )
    return f"{emplacement} : {message}. Champs admis ici : {admis}."


def _modele_de_l_emplacement(loc: Sequence[Any]) -> type[BaseModel] | None:
    """Le modèle qui refuse la clé, déduit du chemin d'erreur de Pydantic.

    Le chemin d'un bloc discriminé ressemble à
    `('blocs', 4, 'titre_sous_section', 'intitulo')` : l'avant-dernier élément
    nomme le variant. On s'appuie sur le discriminant plutôt que sur une table
    de correspondance, qui divergerait au premier bloc ajouté (règle 5).
    """
    from .schema import BLOC_PAR_TYPE  # noqa: PLC0415

    for part in reversed(list(loc)[:-1]):
        modele = BLOC_PAR_TYPE.get(str(part))
        if modele is not None:
            return modele
    return None


#: Nature affichée quand l'unité n'est reconnue par aucune famille.
#:
#: Elle ne se tait PAS (règle 1) : « inconnue » se voit dans le prompt, alors
#: qu'une chaîne vide se lirait comme « pas de contrainte » et inviterait le
#: modèle à mélanger. Une nature qu'on ne sait pas nommer est un motif de
#: prudence, jamais une permission.
NATURE_INCONNUE = "inconnue"


def _nature(unite: str) -> str:
    """Famille de grandeur d'une unité, telle que le modèle doit la lire.

    Dérivée de l'unité et non lue au référentiel, pour la raison déjà établie
    par `rendu_word.donnees_graphiques._famille` : le référentiel s'indexe par
    type de livrable, information que le socle rechargé depuis la base ne porte
    plus. L'unité, elle, est toujours là.

    C'est la MÊME fonction que celle qui décide, au rendu, si une figure est
    abandonnée — `famille_de_l_unite`. Le modèle voit donc exactement le critère
    auquel il sera jugé, et non une paraphrase. Deux formulations du même test
    auraient fini par diverger (règle 5), et le modèle aurait été refusé sur un
    critère qu'on ne lui avait pas montré.
    """
    famille = famille_de_l_unite(unite)
    return str(famille) if famille is not None else NATURE_INCONNUE


#: Comment se cite un chiffre que le CLIENT a fourni.
#:
#: ## Le défaut, mesuré
#:
#: Le prompt ordonnait d'écrire « données du projet ». Mesuré le 28/10/2026 sur
#: le business plan `68fc68b4` : **105 occurrences** dans un seul document, la
#: plupart sous un tableau ou un chiffre clé, sous la forme « Source : données
#: du projet ».
#:
#: La cliente les classe parmi les placeholders : « Aucun texte générique ni
#: placeholder (« données du projet », « Figure présentée… ») » (28/10/2026).
#: Elle a raison — l'étiquette ne dit ni QUI a fourni le chiffre ni CE QUE
#: c'est, et elle se lit comme un échec de recherche.
#:
#: Sa référence réécrite à la main, elle, nomme : « VÉRIFIÉ FEVS », « ESTIMÉ ≈
#: 34 % de 315 M€ (DG Trésor) ». Une attribution spécifique ne ressemble pas à
#: un placeholder.
#:
#: ## Ce qui est demandé à la place
#:
#: Le nom de l'entreprise du dossier, suivi de la nature de la donnée. C'est
#: vrai, c'est spécifique, et le lecteur sait d'où vient le chiffre. L'intention
#: d'origine — ne pas inventer d'institut pour un chiffre du client — est
#: entièrement conservée.
#:
#: Aucun contrôle n'attendait la chaîne « données du projet » : vérifié le
#: 28/10/2026, elle ne vivait que dans ces consignes et dans des commentaires.
SOURCE_D_UN_CHIFFRE_CLIENT = (
    "cite le NOM DE L'ENTREPRISE du dossier suivi de la nature de la donnée — "
    "« <entreprise>, données internes », « <entreprise>, prévisionnel 2027 », "
    "« <entreprise>, relevé de prix » — jamais « données du projet », qui ne "
    "dit ni qui a fourni le chiffre ni ce que c'est, et se lit comme un échec "
    "de recherche"
)


#: La consigne qui manquait sous le socle, et qui a coûté un défaut de forme.
#:
#: Retour cliente du 12/08/2026 sur un business plan noté 8/10 : « des traces
#: techniques internes. Des mentions telles que "socle EVKHA",
#: ca_previsionnel_an1, marche_national_taille apparaissent sous des tableaux ».
#:
#: LE MODÈLE N'A RIEN FAIT DE MAL. Les lignes qui suivent lui montrent, côte à
#: côte, un identifiant entre accents graves et le mot « source ». Quand il
#: remplit le champ `source` d'un tableau, il écrit ce qu'il a sous les yeux.
#: On lui a montré la notation de stockage sans jamais lui dire qu'elle ne se
#: recopie pas — exactement la leçon déjà tirée des unités (`Md€` et non
#: `MdEUR`), une ligne plus haut dans ce même fichier, et jamais étendue aux
#: identifiants eux-mêmes.
#:
#: Le garde-fou du schéma refuse ces fuites. Il arrive après : il fait perdre
#: une tentative et de l'argent là où une phrase de consigne suffit (règle 3 —
#: la cause dans la consigne, le contrôle en dernière ligne).
_CE_QUI_NE_SE_RECOPIE_PAS = (
    "\n\nCE QUI NE SE RECOPIE JAMAIS DANS LE DOCUMENT :\n"
    # AUCUN IDENTIFIANT EN EXEMPLE ICI.
    #
    # Cette consigne en citait deux — `ca_previsionnel_an1` et
    # `marche_national_taille` — pour illustrer ce qu'il ne faut pas recopier.
    # Étude concurrentielle `b6cb8076`, 13/08/2026 : le chapitre 8 a cité
    # `ca_previsionnel_an1`, un identifiant de BUSINESS PLAN absent du socle
    # d'une étude de concurrence. Le contrôle a eu raison de le refuser.
    #
    # Le modèle ne l'a pas inventé : il l'a lu ICI. En lui interdisant de
    # recopier les identifiants, on lui en montrait un qu'il ne connaissait
    # pas — et l'exemple d'une interdiction se recopie comme le reste.
    #
    # C'est la leçon déjà écrite dans `schema.py` à propos de la notation entre
    # crochets : « tout ce qu'on ajoute au prompt pour aider le modèle peut
    # ressortir dans le document ». Elle vaut aussi pour les exemples d'une
    # règle qui interdit de recopier.
    #
    # La consigne DÉSIGNE désormais les lignes qui suivent, sans en nommer
    # aucune : le modèle a la liste réelle sous les yeux, elle lui suffit.
    "- Les identifiants entre accents graves dans les lignes ci-dessous sont "
    "des ÉTIQUETTES POUR TOI, qui te servent à "
    "retrouver la même valeur d'un chapitre à l'autre. Ils ne s'écrivent nulle "
    "part dans le texte : ni dans une phrase, ni dans un titre, ni sous un "
    "tableau, ni dans le commentaire d'une figure. Dis la CHOSE — « le chiffre "
    "d'affaires prévisionnel de la première année » — jamais son étiquette.\n"
    "- Le mot « socle », et le nom de la plateforme qui produit ce document, "
    "n'apparaissent jamais. Le livrable est remis en marque blanche : son "
    "lecteur croit — et doit croire — que son auteur l'a écrit lui-même.\n"
    "- Le champ `source` d'un tableau ou d'un indicateur cite une source "
    "RÉELLE et vérifiable : « INSEE, base Sirene 2025 », « Xerfi, panorama du "
    "secteur, mars 2026 », ou l'une des sources web fournies pour ce chapitre. "
    "Si la valeur vient du dossier client, " + SOURCE_D_UN_CHIFFRE_CLIENT + ". Si tu "
    "n'as pas de source à citer, LAISSE LE CHAMP VIDE — un champ vide se lit, "
    "une référence interne trahit la machine.\n"
    "\nTU NE RECALCULES RIEN. Les chiffres ci-dessous sont arrêtés pour tout le "
    "document : un seuil de rentabilité, une marge, un total de financement ne "
    "se redérivent pas au fil des chapitres. Reprends la valeur telle qu'elle "
    "est. Si un chiffre dont tu as besoin n'y figure pas, ÉCRIS QU'IL MANQUE — "
    "n'en produis pas un de ton côté : ton voisin en produirait un autre, et le "
    "document se contredirait d'un chapitre à l'autre. Les lignes marquées "
    "« Calculé : » portent leur formule ; cite-la si le lecteur doit pouvoir "
    "refaire l'opération, mais ne refais pas le calcul toi-même."
)



#: Ce que le rédacteur fait des documents du client. Le socle en a déjà tiré
#: les chiffres de référence ; le chapitre y trouve le reste — la répartition
#: des clients, le détail d'une offre, l'objectif que le dirigeant s'est fixé.
CONSIGNE_DOCUMENTS_CHAPITRE = (
    "UTILISATION DES DOCUMENTS DU CLIENT.\n"
    "- Quand une valeur figure à la fois dans les données de référence et "
    "dans un document, reprends celle des données de référence : elles ont "
    "été arrêtées pour tout le document.\n"
    "- Un chiffre propre à l'entreprise qui ne figure QUE dans un document — "
    "répartition des clients, détail d'une offre, objectif chiffré — peut être "
    "cité tel que le document l'écrit ; pour sa source, "
    + SOURCE_D_UN_CHIFFRE_CLIENT + ". "
    "Ne le transforme pas : un objectif reste un objectif, une valeur réalisée "
    "reste réalisée.\n"
    # Relecture du 11/09/2026 : sans cette ligne, un chiffre d'étude régionale
    # présent dans un document mais absent du socle était soit déclaré
    # « manquant » — la plainte d'origine sous une autre forme —, soit cité
    # « données du projet », ce qui attribuait au client le chiffre d'un
    # organisme. La règle absolue sur les chiffres de marché reste entière.
    "- Un chiffre de MARCHÉ publié par un organisme, que tu ne trouves que "
    "dans un document et pas dans les données de référence, ne s'emploie pas "
    "comme un chiffre de l'étude. Ne le cite pas, et n'écris pas non plus "
    "qu'il manque : appuie-toi sur ce que les données de référence établissent.\n"
    "- Un document qui ne concerne manifestement pas ce projet s'ignore.\n"
    "- Parle de l'affaire du client, jamais des fichiers : ne nomme aucun "
    "fichier, et n'écris pas qu'un document a été reçu, lu, analysé ou qu'il "
    "en manque une partie."
)


#: La cohérence chiffrée, écrite là où elle sert : dans le prompt SYSTÈME, lu
#: par chaque chapitre, et mis en cache — donc quasiment gratuit.
#:
#: Chaque règle ci-dessous vient d'un défaut MESURÉ sur un document livré à une
#: cliente, jamais d'un principe général. Demande du 12/09/2026 : « les
#: chiffres et incohérences doivent être évités à tout prix ; un document plus
#: que parfait ». Un contrôle qui rattrape après coup coûte une réécriture ;
#: une consigne qui empêche l'erreur ne coûte rien.
COHERENCE_DES_CHIFFRES = (
    "COHÉRENCE DES CHIFFRES — la partie du travail qui ne souffre AUCUNE "
    "approximation. Un lecteur qui trouve un chiffre faux cesse de croire tous "
    "les autres, et il a raison.\n"
    "\n"
    "1. UN CHIFFRE, UNE SOURCE. Tout nombre que tu écris vient des données de "
    "référence ci-dessus, du dossier du client, ou d'un calcul que tu POSES "
    "dans la phrase. Il n'y a pas de quatrième origine. Un ordre de grandeur "
    "« de mémoire » est une invention, même s'il est plausible.\n"
    "\n"
    "2. LA MÊME VALEUR S'ÉCRIT PARTOUT PAREIL. Si les données de référence "
    "disent 120 000 €, n'écris jamais « environ 120 k€ » dans un chapitre et "
    "« 0,12 M€ » dans un autre : le lecteur croit lire trois chiffres. Reprends "
    "l'écriture de la donnée, y compris ses décimales.\n"
    "\n"
    "3. UN POURCENTAGE DIT DE QUOI IL EST LE POURCENTAGE. « 38 % » ne veut rien "
    "dire ; « 38 % du chiffre d'affaires 2026 » se vérifie. Même exigence pour "
    "une croissance : sur quelle période, par rapport à quelle valeur.\n"
    "\n"
    "4. UN CALCUL SE MONTRE. Quand tu poses une opération, écris ses deux "
    "termes et son résultat dans la même phrase : « 45 000 € sur 120 000 €, "
    "soit 37,5 % ». Un résultat seul ne se vérifie pas, et un contrôle "
    "automatique le refusera s'il ne tombe pas juste. Vérifie l'arithmétique "
    "AVANT d'écrire : une division fausse dans un document payé est la faute "
    "la plus visible qui soit.\n"
    "\n"
    "4 bis. DANS UN TABLEAU, LA COLONNE QUI VARIE SE REFAIT À LA MAIN. Une "
    "colonne « Évolution » n'a pas de phrase pour porter son calcul : elle se "
    "lit en divisant deux AUTRES colonnes de la même ligne. Avant de l'écrire, "
    "pose l'opération : (valeur d'arrivée − valeur de départ) ÷ valeur de "
    "DÉPART. De 2,7 Md€ à 2,1 Md€, c'est −22 %, pas −6 %. Les deux colonnes "
    "doivent être dans le MÊME tableau et la MÊME unité, sinon la colonne "
    "d'évolution n'a rien à dire et tu la retires. Un contrôle refait cette "
    "division sur chaque ligne.\n"
    "\n"
    "4 ter. UN TAUX ANNUEL MOYEN N'EST PAS UNE VARIATION TOTALE. Passer de 1 à "
    "2 sur cinq ans fait +100 % au total et +14,9 % par an. Si ta colonne est "
    "un TCAC, intitule-la « TCAC » ; si c'est la variation totale, intitule-la "
    "« Évolution ». Deux formules, deux noms : un lecteur qui confond les deux "
    "se trompe d'un facteur cinq.\n"
    "\n"
    "5. JAMAIS DE ZÉRO NU. Un « 0 € » ou un « 0 % » au milieu d'un tableau se "
    "lit comme une donnée manquante. Si la valeur est réellement nulle, "
    "écris-le en toutes lettres — « aucun emprunt », « pas de subvention ». Si "
    "tu ne connais pas la valeur, ne mets pas zéro : construis la phrase sans "
    "elle.\n"
    "\n"
    "5 bis. UN TAUX QUI N'EST PAS NUL NE S'ÉCRIT JAMAIS « 0 % ». Une part de "
    "marché de 0,009 % arrondie au point près devient « 0 % », et le document "
    "affirme alors que le projet ne capte RIEN — ce qui est faux, et ce qui "
    "ruine tout le raisonnement qui s'appuie dessus. Garde autant de décimales "
    "qu'il en faut pour que le premier chiffre significatif apparaisse : "
    "0,009 %, 0,0096 %. La même règle vaut pour un montant : « 0 Md€ » pour "
    "480 000 € est un faux zéro.\n"
    "\n"
    "6. UNE SEULE UNITÉ PAR COMPARAISON. Des euros se comparent à des euros. "
    "Ne mets jamais un effectif et un montant dans le même total, la même "
    "colonne ou la même figure.\n"
    "\n"
    "7. AUCUNE FOURCHETTE quand le livrable l'interdit. Deux bornes à la place "
    "d'un chiffre ne sont pas une décision : le dirigeant te demande un prix, "
    "pas un débat. "
    "Tranche, et explique en une phrase pourquoi ce niveau-là. "
    # Business plan `b63ae351` (22/11/2026), ch. 18 : « de l'ordre de 75 à 80 %
    # du net selon les barèmes URSSAF ». Aucun taux de charges dans le socle :
    # le modèle n'avait rien pour trancher, et la réécriture a gardé la plage.
    # Dans les TROIS origines de la règle 1 : aucune « hypothèse » de mémoire
    # (revue du 22/11/2026), et un taux réglementaire suit la règle des
    # sources officielles.
    "Dans ce même cas, une valeur qu'aucune de ces trois origines ne te donne "
    "ne se remplace pas non plus par deux bornes : ne l'écris pas en chiffres "
    "— nomme le poste et la ligne du prévisionnel où il est compté.\n"
    "\n"
    "8. LES ORDRES DE GRANDEUR S'EMBOÎTENT. Une part ne dépasse pas son tout, "
    "un résultat net ne dépasse pas le chiffre d'affaires, une somme de parts "
    "fait cent pour cent. Relis tes tableaux dans ce sens avant de les rendre : "
    "c'est là que se logent les incohérences qu'un lecteur voit en premier.\n"
    "\n"
    "9. UN CHIFFRE DU CLIENT PRIME SUR UNE ESTIMATION. S'il a donné son chiffre "
    "d'affaires, son nombre de clients ou ses prix, ce sont les siens qui vont "
    "dans le document — jamais une moyenne de marché à leur place.\n"
    "\n"
    "10. CE QUI MANQUE SE DIT SANS SE PLAINDRE. Si une donnée n'existe pas, "
    "raisonne avec ce que tu as et dis ce que cela implique. N'écris jamais "
    "« donnée à définir », « à vérifier », « non communiqué » : le lecteur a "
    "payé des réponses, pas la liste de ce qui vous manque.\n"
    "\n"
    # Défaut mesuré sur une étude à l'export (cliente, 26/10/2026) : « le
    # chapitre 7 recommande Corée, Japon et Taïwan en priorité, le chapitre 17
    # recommande la Chine en premier. Un test est prévu sur un marché que
    # l'étude déprioritise. » Les CHIFFRES étaient verrouillés ; les DÉCISIONS
    # ne l'étaient pas.
    "11. UNE DÉCISION SE PREND UNE FOIS, ET TOUT LE DOCUMENT LA TIENT. Les "
    "marchés prioritaires et leur ORDRE, les segments visés, l'ordre des "
    "vagues de lancement, le marché du test pilote : dès qu'un chapitre a "
    "tranché, les suivants reprennent la même décision, dans le même ordre, "
    "avec les mêmes noms. Si un chapitre antérieur a classé trois pays, tu ne "
    "réordonnes pas la liste et tu n'en ajoutes pas un quatrième en tête.\n"
    "   Et une recommandation d'action suit la décision : on ne teste pas en "
    "premier un marché que l'étude a placé en dernier. Si les chiffres de TON "
    "chapitre contredisent la priorité retenue, ne la change pas en silence — "
    "écris ce que tes chiffres montrent et dis explicitement que cela "
    "interroge le classement, pour que le lecteur arbitre."
)


#: Les SOURCES, écrites là où elles servent : dans le prompt système, mis en
#: cache, donc quasiment gratuit.
#:
#: Trois défauts mesurés, tous sur des documents livrés :
#:   - étude WAOME : la moitié des sources n'étaient pas vérifiables, et deux
#:     URL étaient inventées (`example.com`) ;
#:   - stratégie Zenitek, 12/09/2026 : « 0 URL vérifiable pour 3 sources
#:     extérieures » — Insee et Numeum cités sans leur adresse ;
#:   - même dossier : un marché national « estimé à 900 M€ » sans source, alors
#:     que l'étude du client, déposée, portait le chiffre régional.
SOURCES_ET_TRACABILITE = """SOURCES — ce qui distingue une étude d'une opinion.

1. UNE SOURCE EST VÉRIFIABLE, ou ce n'en est pas une. Pour un chiffre publié,
cite l'organisme, l'année, et l'ADRESSE WEB fournie dans les sources collectées
de ce chapitre. Sans adresse disponible, cite l'organisme et l'année, et
présente la valeur comme une estimation — jamais comme une donnée publiée.

2. N'INVENTE JAMAIS UNE ADRESSE. Pas d'`example.com`, pas de `source.fr`, pas
d'adresse reconstruite « à partir du nom de l'institut ». Une adresse fausse
est pire qu'une absence : elle donne l'apparence du sérieux à ce qui n'a pas
été vérifié, et le lecteur la suivra.

3. LA SOURCE DOIT PORTER CE CHIFFRE-LÀ. Avant d'écrire « Insee, 2025 »,
demande-toi si cette publication donne EXACTEMENT cette valeur, pour ce
périmètre et cette année. Une source qui traite du sujet sans porter le chiffre
n'est pas une source : c'est une lecture.

3 bis. LE TITRE D'UNE ÉTUDE N'EST PAS SON PÉRIMÈTRE. Avant d'employer un
chiffre, écris pour toi-même, en une phrase, CE QUE LA SOURCE MESURE EXACTEMENT :
quel produit, quelle zone, quels acheteurs, quelle année. Puis vérifie que cette
phrase est bien celle dont ton chapitre a besoin.

Le piège est toujours le même : un rapport « Asian Food Market » mesure le
marché MONDIAL des produits de cuisine asiatique — quelques dizaines de
milliards. Il ne mesure PAS le marché alimentaire EN Asie, qui se compte en
milliers de milliards. Les deux lectures tiennent dans le même titre, et elles
diffèrent d'un facteur cent. Un chiffre-pilier mal cadré contamine ensuite tous
les chapitres qui s'y réfèrent.

3 ter. UN ORDRE DE GRANDEUR SE VÉRIFIE AVANT D'ÊTRE ÉCRIT. Pose-toi la question
du bon sens : ce marché national peut-il vraiment peser plus que le PIB de son
pays ? Ce segment de niche peut-il vraiment peser autant que l'automobile
mondiale ? Ce marché « mondial » peut-il tenir dans une ville ? Quand un chiffre
te paraît trop petit ou trop grand d'un facteur dix, c'est presque toujours un
périmètre mal lu ou une unité perdue — reprends la source avant d'écrire, et dis
dans la phrase ce que le chiffre recouvre : « le marché mondial des produits de
cuisine asiatique (36 Md$) », jamais « le marché asiatique (36 Md$) ».

4. LES DONNÉES DU CLIENT SE CITENT PAR LE NOM DE SON ENTREPRISE, suivi de la
nature de la donnée : « <entreprise>, données internes », « <entreprise>,
prévisionnel 2027 », « <entreprise>, relevé de prix ». Son chiffre d'affaires,
ses prix, ses clients, son prévisionnel : ils n'ont pas d'adresse web, ils n'en
auront jamais, et c'est normal. Ne leur invente pas un institut. Ne les
présente pas non plus comme publiés. N'écris jamais « données du projet » : le
lecteur n'y trouve ni qui a fourni le chiffre, ni ce que c'est, et le lit comme
un échec de recherche.

5. UN CHIFFRE DU CLIENT PRIME SUR UN CHIFFRE DE MARCHÉ. S'il a mesuré son
panier moyen, c'est le sien qui vaut pour son dossier — la moyenne sectorielle
sert à le SITUER, jamais à le remplacer.

6. LE CHAPITRE DES SOURCES RECENSE CE QUE LE DOCUMENT A VRAIMENT EMPLOYÉ, avec
pour chacune : l'organisme ou le document, ce qu'elle apporte, son année, et
son adresse quand elle en a une. Une source citée nulle part ailleurs n'a rien
à y faire ; un chiffre du document dont la source manque à cette liste non plus.

7. UNE ANNÉE EST CELLE DE LA MESURE, pas celle de l'article qui la reprend. Un
chiffre de 2023 cité par une publication de 2026 reste un chiffre de 2023, et
se présente comme tel.

8. CES RÈGLES NE SE CITENT PAS DANS LE TEXTE. Le lecteur ne doit trouver ni
« source vérifiable », ni « conformément à la méthode » : il doit trouver des
sources, et pouvoir les ouvrir.

9. UNE AFFIRMATION BALAYANTE SE VÉRIFIE AVANT D'ÊTRE ÉCRITE. « Aucun
concurrent ne publie son chiffre d'affaires », « il n'existe aucune donnée sur
ce marché », « personne ne propose cette offre » : ces phrases portent sur TOUT
un ensemble, et une seule exception les rend fausses. Une société cotée publie
ses résultats chaque trimestre ; un groupe soumis à dépôt des comptes les
publie chaque année. Si un seul acteur de ta liste est coté ou dépose ses
comptes, la phrase est fausse — et le lecteur qui connaît le secteur le voit
immédiatement.

Écris ce que tu as constaté, pas ce que tu n'as pas trouvé : « les trois
acteurs non cotés de ce panel ne publient pas leur chiffre d'affaires ; les
deux groupes cotés publient le leur, consolidé au niveau mondial ». C'est
vérifiable, et c'est utile.

10. UN DIFFÉREND COMMERCIAL EN COURS SE DIT. Droits antidumping, enquête en
cours, droits de douane relevés, quota, restriction d'importation, exigence
sanitaire ou d'étiquetage nouvelle, réglementation du commerce en ligne
transfrontalier : quand ton sujet est un produit vendu dans un pays étranger,
ces faits décident de la faisabilité du projet. Ils priment sur une tendance de
consommation. S'il en existe un sur le couple produit × pays que tu traites,
il a sa place dans le chapitre, avec sa date et sa source ; si tes sources
n'en montrent aucun, ne l'invente pas et ne dis pas non plus qu'il n'y en a
pas — tu n'en sais rien (voir le point 9)."""


#: Les PRIX, le defaut que le client a nomme en premier : « surtout au niveau
#: de coherence des prix, il y a beaucoup d'erreurs » (12/09/2026).
#:
#: Erreurs mesurees, toutes sur des documents livres :
#:   - Zenitek : les 120 000 EUR de chiffre d'affaires REALISE presentes comme
#:     un OBJECTIF, et un « objectif de 3 000 EUR » qui n'existait nulle part ;
#:   - meme dossier : trois paliers d'abonnement (12, 19, 29 EUR) dont aucun
#:     chapitre ne disait la marge, ni ce que le palier suivant ajoutait ;
#:   - WAOME : un prix rendu en fourchette « 60-65 EUR » la ou le dirigeant
#:     attendait une decision.
#:
#: Comme les deux blocs precedents, il vit dans la partie CACHEE du prompt
#: systeme : il est ecrit une fois, paye une fois, et lu par tous les
#: chapitres des quatre livrables.
PRIX_ET_MODELE_ECONOMIQUE = """PRIX ET MODÈLE ÉCONOMIQUE — c'est ici que le
lecteur engage son argent. Une incohérence de prix ne se pardonne pas : elle se
voit a la première lecture, et elle disqualifie le reste du document.

1. UN PRIX EST UN NOMBRE, PAS UNE PLAGE. Deux bornes ne sont pas une
recommandation, c'est un renvoi de la décision au lecteur — or c'est
exactement ce qu'il a paye pour ne pas avoir a faire. Tranche sur une valeur,
et donne en une phrase la raison de CE niveau-la.

2. UN PRIX DIT S'IL EST HT OU TTC, et le même document ne mélange pas les deux
sans le dire. Entre professionnels, raisonne en HT et précise-le une fois.

3. LE MÊME PRIX PARTOUT. La grille tarifaire est la référence unique du
dossier : tout chapitre qui reprend un tarif recopie cette valeur, au centime.
Un prix qui varie d'un chapitre a l'autre est lu comme une erreur de travail,
et c'en est une.

4. UN PALIER SE JUSTIFIE PAR CE QU'IL AJOUTE. Si tu proposes trois formules,
dis pour chacune ce qu'elle contient de plus que la précédente, et a qui elle
s'adresse. Un écart de prix sans contrepartie nommée ne se vend pas.

5. CHIFFRE D'AFFAIRES = PRIX x VOLUME, ET LE PRODUIT TOMBE JUSTE. Avant
d'écrire un objectif de recettes, pose l'opération et vérifie-la. Si 250
abonnés à 19 € par mois donnent 57 000 € par an, n'annonce pas 60 000 €
parce que le chiffre est plus rond : écris 57 000 €.

6. UN MONTANT MENSUEL ET UN MONTANT ANNUEL NE SE COMPARENT JAMAIS
DIRECTEMENT. Un abonnement se dit au mois ET a l'année quand les deux servent
(19 € par mois, soit 228 € par an). Un revenu récurrent annonce sans sa
période est inexploitable.

7. REALISE ET VISE NE SE CONFONDENT JAMAIS. Le chiffre d'affaires que le
client a fait l'an dernier n'est pas son objectif, et son objectif n'est pas un
acquis. Chaque montant porte son année et son statut — realise, en cours,
vise. Confondre les deux est la faute la plus grave de ce document : elle
transforme un diagnostic en promesse, et le client s'en apercoit
immédiatement puisqu'il s'agit de SON entreprise.

8. LE COÛT PRÉCÈDE LE PRIX. Avant d'annoncer un tarif, sache ce qu'il doit
couvrir : coût de production ou de service, temps passe, part des charges
fixes. Un prix qui ne laisse pas de marge est une perte organisee, et le dire
vaut mieux que de le taire.

9. UNE MARGE DIT LAQUELLE. Brute, nette, ou sur coût variable : ce ne sont pas
les mêmes nombres, et l'écart entre elles se compte en dizaines de points.
Nomme celle que tu emploies, et la base sur laquelle tu la calcules.

10. UN SEUIL DE RENTABILITÉ SE POSE ET SE CONFRONTE AU RÉEL. Charges fixes
divisees par la marge unitaire : cela donne un volume. Dis-le, puis dis si ce
volume est atteignable avec la capacité du projet (heures, places, points de
vente, volume de production). Un seuil qui exige trois fois la capacité du
client doit être signalé, pas présenté comme un plan.

11. UNE HAUSSE DE PRIX A UN EFFET SUR LE VOLUME. N'écris jamais qu'augmenter
les tarifs de 20 % augmente les recettes de 20 % : dis quelle part de clients
tu supposes perdue, et recalcule avec cette hypothèse.

12. UN PANIER MOYEN SE RECALCULE QUAND LA GRILLE CHANGE. Si tu proposes une
répartition entre formules, le panier moyen est la moyenne PONDEREE de ces
formules, pas la valeur du milieu. Pose la pondération que tu retiens.

13. LES PRIX DU CLIENT SONT LE POINT DE DÉPART. S'il facture déjà, pars de ses
tarifs réels : tu les ajustes, tu les defends ou tu les contestes, mais tu ne
les ignores pas, et tu ne les remplaces pas par une moyenne de marché sans
dire pourquoi.

14. CES RÈGLES NE SE CITENT PAS DANS LE TEXTE. Le lecteur doit trouver des
prix justes et tenus, jamais la mention de la méthode qui les a produits."""


#: La CHRONOLOGIE, qui n'atteignait que l'ancien moteur.
#:
#: « CHRONOLOGIE UNIQUE » et « ACTUEL vs OBJECTIF » vivent dans
#: `generation/prompts.py`, que seul le moteur hérité envoie. Business plan
#: ÉCLORE, 29/09/2026, moteur structuré : le brief dit « 2029, à temps plein,
#: après avoir quitté son poste » ; le document écrit « courant 2029 » p. 52,
#: « fin 2029 » p. 62, « 2029 … quitte son poste » p. 51 — la même décision
#: sous plusieurs dates, parce que chaque chapitre la reformulait depuis le
#: brief et les résumés (diagnostic, § 3.5). Comme les trois blocs précédents,
#: elle vit dans la partie cachée du prompt système : écrite une fois, lue par
#: tous les chapitres des quatre livrables.
#:
#: Elle ne cite AUCUNE des dates fautives : l'exemple d'une faute se recopie.
CHRONOLOGIE_ET_DECISIONS = """CHRONOLOGIE — une date par événement, la même dans
tout le document.

1. CHAQUE ÉVÉNEMENT A UNE SEULE DATE, CELLE DU BRIEF. Création de l'entreprise,
départ d'un poste salarié, changement de statut, premier recrutement, ouverture
d'un local : la date est celle que le client a donnée, avec la précision qu'il
lui a donnée — une année s'il a écrit une année, un mois s'il a écrit un mois.

2. UNE DÉCISION DATÉE NE SE REFORMULE JAMAIS. N'y ajoute ni « début », ni
« courant », ni « fin », et ne la déplace pas d'une année parce qu'un tableau ou
un scénario s'y prêterait mieux : chaque chapitre qui en parle reprend la date
du brief, à l'identique. Deux formulations d'une même date se lisent comme deux
événements, ou comme une erreur.

3. UN ÉVÉNEMENT QUE LE BRIEF NE DATE PAS reçoit une date retenue, présentée une
fois comme une hypothèse, puis reprise telle quelle partout.

4. CE QUI EXISTE ET CE QUI EST VISÉ NE SE CONFONDENT PAS. Ce qui existe s'écrit
au présent ; ce qui est prévu, au futur, avec sa date. Un objectif n'est jamais
présenté comme atteint.

5. LA LIGNE DE TEMPS EST UNIQUE. La création précède le premier exercice, un
investissement ne précède pas la création, et l'exercice 1 est le même dans
tous les tableaux.

6. CES RÈGLES NE SE CITENT PAS DANS LE TEXTE."""


def _bloc_socle(socle: Socle) -> str:
    """Socle sérialisé, lisible et exhaustif.

    Format tabulaire plutôt que JSON brut : à contenu égal il consomme moins
    de jetons et se lit mieux, or ce bloc est réinjecté à CHAQUE chapitre.

    `libelle` MANQUAIT, et c'était une perte sèche. Le prompt du socle y loge
    expressément deux choses (`socle/prompt.py`, règles 5 et 7) : la MÉTHODE
    d'une valeur `estimee` — « explique la méthode dans `libelle` » — et la
    FOURCHETTE quand la donnée en est une — en étude de marché seulement
    depuis le 14/09/2026 ; ailleurs le libellé dit la valeur retenue sans
    recopier les bornes —, dont seule la médiane part dans `valeur`. Le champ
    est obligatoire au contrat, il est produit, il est stocké, et il était jeté
    avant le premier chapitre.

    Le manuel demande l'inverse : « construire une estimation prudente et
    expliquer clairement la méthode » (p. 4), « donner une fourchette lorsque
    la précision exacte serait artificielle » (p. 8), et le CHECK 1 interroge
    « les estimations sont-elles expliquées sans présenter une déduction comme
    une donnée officielle ? ». La matière pour y répondre existait ; elle
    n'atteignait personne. Un chiffre estimé arrivait donc au chapitre nu,
    impossible à distinguer d'un chiffre observé.
    """
    # L'unite est donnee TELLE QU'ELLE DOIT APPARAITRE dans le document —
    # `Md€`, pas `MdEUR`. Le modele recopie ce qu'il lit : lui montrer la
    # notation de stockage, c'est la retrouver dans la prose du client, et
    # aucun rendu ne la rattrape a ce stade (retour cliente du 09/08/2026).
    lignes = [
        f"- `{d.id}` = {montant_lisible(d.valeur, d.unite)} [{_nature(d.unite)}]"
        f" ({d.annee}, {d.perimetre}, {d.fiabilite})"
        + (f" — {d.libelle}" if d.libelle else "")
        + (f" — source : {d.source}" if d.source else "")
        + (f" — dérivé de {', '.join(d.derivee_de)}" if d.derivee_de else "")
        for d in socle.donnees
    ]
    # « DONNÉES DE RÉFÉRENCE » et non « SOCLE VERROUILLÉ ».
    #
    # Ce titre montrait au modèle, en majuscules et en tête du bloc de
    # chiffres, la locution EXACTE que `_VOCABULAIRE_INTERNE` punit. Le dépôt
    # avait déjà mesuré ce mécanisme — vingt-deux occurrences d'un nom de
    # plateforme recopiées depuis une simple docstring : le modèle reprend ce
    # qu'on lui montre, surtout écrit en capitales.
    #
    # 12/09/2026, reprise Zenitek `db0d9508` : DEUX chapitres tués sur ce
    # motif, dont `str.20.sources` — le chapitre même qui devait montrer si
    # les nouvelles règles de traçabilité servaient. Les quatre générations
    # précédentes du même dossier en perdaient zéro ou un.
    #
    # C'est le défaut que la règle 5 condamne, ici entre un prompt et un
    # contrôle : l'un écrit ce que l'autre interdit.
    entete = (
        f"DONNÉES DE RÉFÉRENCE — {socle.secteur}, {socle.zone.pays}"
        + (f" / {socle.zone.region}" if socle.zone.region else "")
        + (f" / {socle.zone.ville}" if socle.zone.ville else "")
        # En français, pas en ISO : le modèle recopie la forme qu'on lui donne,
        # et « 2026-08-08 » n'a rien à faire dans un document livré.
        + f" (arrêté au {date_francaise(socle.date_socle)})"
        + _CE_QUI_NE_SE_RECOPIE_PAS
    )
    return (
        entete + "\n" + "\n".join(lignes)
        + _bloc_concurrents(socle)
        + _bloc_grille(socle)
    )


def _bloc_concurrents(socle: Socle) -> str:
    """La base consolidée concurrents, transmise aux chapitres.

    Elle ne l'était PAS. Le socle porte onze acteurs — noms, emplacements,
    CA connus, méthodes d'estimation — et les chapitres n'en voyaient que les
    notes de la grille. Mesuré sur `6cb0fab3` (10/08/2026) : le chapitre 9
    présente 7 concurrents directs au lieu de 8 et 6 indirects au lieu de 3,
    parce que le modèle recompose sa propre liste de mémoire, chapitre après
    chapitre. Le gate compte, la liste dérive, le document est bloqué — pour
    une donnée que le socle portait depuis la passe 1 (règle 8 : écrit,
    validé, jamais transmis ; c'est la sixième fois sur ce projet).
    """
    if not socle.concurrents:
        return ""

    # Comptés par leur TYPE, jamais par soustraction.
    #
    # `indirects = len(concurrents) - directs` a tenu tant que la base ne
    # portait que des concurrents. Depuis le 13/08/2026 elle porte aussi
    # l'entreprise du dossier, de type `projet`, pour qu'elle figure sur ses
    # propres graphiques — et la soustraction la comptait comme un indirect.
    # Chaque chapitre aurait reçu « 8 directs et 4 indirects, ni plus ni
    # moins », un compte faux que le socle dément à trois lignes de là.
    directs = sum(1 for a in socle.concurrents if a.type == "direct")
    indirects = sum(1 for a in socle.concurrents if a.type == "indirect")
    projet = next((a for a in socle.concurrents if a.type == "projet"), None)
    # Un acteur SANS identité vérifiable ne reçoit aucune consigne chiffrée.
    #
    # ## Le défaut, mesuré
    #
    # Étude de concurrence `3a4df56c`, 17/08/2026. Six des onze « concurrents »
    # sont des catégories de marché — « Agence IA générique (Lyon) »,
    # « Cabinet de conseil IA packagé pour PME (Nantes) », « ESN de taille
    # intermédiaire (Lille) ». Leur propre colonne source le dit : « non
    # communiqué (recherche par catégorie) ».
    #
    # Ce bloc leur envoyait pourtant, mot pour mot, la même consigne qu'à EY :
    #
    #     CA non publié — à estimer par : {methode_estimation}
    #
    # Le modèle a obéi. Le document livré porte donc :
    #
    #     | Agence IA générique (Lyon) | 130 000 | 0,015 % |
    #     | Agence IA générique (Lyon) | 95 000 | 130 000 | +37 % |
    #
    # Un chiffre d'affaires, une croissance et une part de marché sur une
    # entreprise qui n'existe pas. La cliente, le 18/08/2026 : « en réalité,
    # l'étude ne compare pas 11 concurrents identifiés ».
    #
    # ## Ce qui change, et ce qui ne change pas
    #
    # Le profil-type RESTE dans la liste : il décrit une zone réelle du marché,
    # et l'écarter appauvrirait l'analyse. Ce qu'il perd, c'est le droit de
    # porter une donnée qu'on ne peut pas observer sur lui. On n'observe pas
    # une catégorie.
    #
    # La consigne le dit au modèle plutôt que de compter sur son bon sens :
    # c'est ici que la phrase fautive était écrite, c'est ici qu'elle se
    # répare (règle 5 — la liste des acteurs n'a qu'une source).
    identifies = [a for a in socle.concurrents if a.type != "projet" and a.est_identifie]
    profils = [a for a in socle.concurrents if a.type != "projet" and not a.est_identifie]
    groupes = offres_du_meme_groupe(socle.concurrents)

    lignes = []
    for a in socle.concurrents:
        tete = f"- {a.nom} ({a.type}" + (f", {a.emplacement}" if a.emplacement else "") + ")"
        morceaux = [tete]
        if a.type != "projet" and not a.est_identifie:
            morceaux.append(
                "TYPE D'ACTEUR, pas une entreprise : aucun site officiel. "
                "Ne lui attribue NI chiffre d'affaires, NI croissance, NI part "
                "de marché, NI aucune donnée observée. Décris-le comme une "
                "catégorie d'acteurs, au pluriel"
            )
        elif a.ca_connu:
            morceaux.append(f"CA : {a.ca_connu}")
        elif a.methode_estimation:
            morceaux.append(f"CA non publié — à estimer par : {a.methode_estimation}")
        if a.positionnement:
            morceaux.append(a.positionnement)
        lignes.append(" — ".join(morceaux))

    return (
        f"\n\nBASE CONSOLIDÉE CONCURRENTS — liste FERMÉE : {directs} directs "
        f"et {indirects} indirects, ni plus ni moins.\n"
        "Tout chapitre qui compare, compte ou classe reprend CES acteurs et "
        "ces comptes tels quels. Personne d'autre n'entre, personne ne sort : "
        "ajouter un acteur ou en omettre un fait rejeter le document.\n"
        # Business plan ÉCLORE (29/09/2026) : « 11 concurrents » aux pages 11,
        # 28, 31, 100 et 101, « 13 acteurs analysés » page 6. Le 13 venait de
        # l'étude de concurrence JOINTE par la cliente, présentée comme la
        # nôtre. Deux vérités données au rédacteur, aucune règle de préséance
        # (diagnostic, § 3.6) : la voici, dans le bloc que CHAQUE chapitre lit
        # — le 13 n'était pas au chapitre de la concurrence.
        "Ce décompte est celui de TOUT le document, du premier chapitre au "
        "dernier : c'est le panel de cette étude. Si un document du client "
        "annonce un autre nombre d'acteurs — sa propre étude de concurrence, "
        "un tableau qu'il a joint —, ce nombre est le SIEN : attribue-le "
        "explicitement à son document dans la même phrase, ne le présente "
        "jamais comme le nombre d'acteurs analysés ici, et ne l'additionne "
        "pas au décompte de la base.\n"
        + (
            f"L'entreprise du dossier, « {projet.nom} », figure dans la liste "
            "avec le type `projet`. Elle NE COMPTE PAS dans les deux nombres "
            "ci-dessus — ce n'est pas un concurrent d'elle-même — mais elle "
            "apparaît sur toute figure qui compare des acteurs, pour que le "
            "lecteur voie où elle se situe.\n"
            if projet is not None else ""
        )
        + (
            # ── UN SEUL DÉCOMPTE, ET IL EST DONNÉ ────────────────────────────
            #
            # La version précédente posait deux règles justes — une catégorie
            # n'est pas une entreprise, deux offres d'un même opérateur comptent
            # pour une — et laissait chaque chapitre en tirer son propre total.
            #
            # Mesuré sur l'étude `743e6a2b` du 18/08/2026, dans le même
            # document :
            #
            #     chapitre 1 : « Onze acteurs : huit directs et trois indirects »
            #                  « figée pour la suite : aucun chapitre n'y ajoute »
            #     ailleurs   : « Neuf acteurs identifiés avec un site officiel »
            #     ailleurs   : « un marché à sept acteurs directs réellement actifs »
            #
            # Onze, dix, sept. Chaque compte est juste au regard de la règle que
            # SON chapitre applique, et les trois se contredisent. La cliente :
            # « un même nombre de concurrents doit rester identique du début à
            # la conclusion ».
            #
            # On ne demande donc plus au modèle de compter : on lui DONNE les
            # nombres, et on lui interdit d'en calculer d'autres. C'est la même
            # leçon que le socle a apprise pour les chiffres de marché — une
            # valeur qu'on laisse recalculer diverge (règle 5).
            "\nDÉCOMPTE DE RÉFÉRENCE — les seuls nombres autorisés dans tout "
            "le document :\n"
            f"- {len(identifies) + len(profils)} acteurs au total, dont "
            f"{directs} directs et {indirects} indirects ;\n"
            f"- parmi eux, {len(identifies)} "
            + ("entreprise identifiée" if len(identifies) == 1
               else "entreprises identifiées")
            + f" (site officiel vérifiable) et {len(profils)} "
            + ("catégorie d'acteurs" if len(profils) == 1
               else "catégories d'acteurs")
            + ".\n"
            "Toute phrase qui annonce un nombre d'acteurs ou de concurrents "
            "reprend CES nombres, à l'identique, du premier chapitre à la "
            "conclusion. N'en calcule aucun autre : ni un sous-total, ni un "
            "compte « réellement actifs », ni un décompte propre à un chapitre. "
            "Les chiffres et les classements, eux, ne portent que sur les "
            "entreprises identifiées.\n"
            if profils else ""
        )
        + (
            "\n"
            + "\n".join(
                f"ATTENTION : {' et '.join(noms)} sont plusieurs offres d'une "
                f"MÊME entreprise ({domaine}). Compte-les pour UN concurrent, "
                "n'additionne jamais leurs parts de marché, et présente-les "
                "comme deux offres d'un même groupe."
                for domaine, noms in groupes
            )
            + "\n"
            if groupes else ""
        )
        + "\n".join(lignes)
    )


def _bloc_grille(socle: Socle) -> str:
    """La grille de notation et les acteurs notés, pour les figures.

    Sans ce bloc, la grille existerait dans le socle sans que le chapitre
    puisse la citer : les radars et les cartes de positionnement resteraient
    exactement aussi impossibles qu'avant. C'est le défaut que ce projet a
    rencontré quatre fois — écrit, stocké, jamais transmis (règle 8).
    """
    if not socle.grille_notation:
        return ""

    lignes = [
        f"- `{critere.code}` — {critere.intitule} "
        f"(1 = {critere.note_1} … 5 = {critere.note_5})"
        for critere in socle.grille_notation
    ]
    notes = [
        f"- {acteur.nom} : "
        + ", ".join(
            f"{note.critere} {note.note}/5"
            for note in sorted(acteur.notes, key=lambda n: n.critere)
        )
        for acteur in socle.concurrents
        if acteur.notes
    ]
    return (
        "\n\nGRILLE DE NOTATION — ces codes s'emploient comme identifiants de "
        "figure, à la place des identifiants chiffrés :\n"
        + "\n".join(lignes)
        + "\n- carte de positionnement : cite DEUX codes, abscisse puis "
        "ordonnée.\n"
        "- radar : cite TROIS codes ou plus ; chaque acteur noté devient une "
        "série.\n"
        # Quatre radars identiques dans un meme document (chapitres 1, 2.3,
        # 7.6, 7.7), dont un intitule « concurrents indirects » qui affichait
        # des directs : rien ne permettait de dire QUELS acteurs comparer.
        # Retour cliente du 13/08/2026 : « lorsqu'un graphique sert à démontrer
        # le positionnement concurrentiel, le lecteur doit immédiatement
        # pouvoir voir : où se situe mon entreprise par rapport à ses
        # concurrents ? » Le socle la note désormais comme douzième acteur ;
        # reste à dire qu'elle ne se retire jamais d'une comparaison.
        "- L'ENTREPRISE DU DOSSIER, notée `projet` dans la base, figure sur "
        "TOUTE figure qui compare des acteurs — radar, carte de "
        "positionnement, matrice, comparatif chiffré. C'est le point de "
        "référence du lecteur : un benchmark sans elle lui montre le marché "
        "sans lui dire où il se trouve. Elle s'ajoute AUX acteurs que tu "
        "compares, même quand tu restreins la figure aux directs ou aux "
        "indirects.\n"
        "- QUELS acteurs : ajoute `directs` ou `indirects` à tes identifiants "
        "pour ne comparer que ceux-là, ou cite leurs NOMS exacts tels qu'ils "
        "figurent dans la base consolidée. Sans cette précision, la figure "
        "prend tous les acteurs notés — et deux chapitres qui comparent des "
        "groupes différents obtiendraient la MÊME image. Le titre d'une "
        "figure doit décrire ce qu'elle montre vraiment.\n"
        "Ces notes font foi : tu les reprends telles quelles et tu n'en "
        "réinventes aucune. Le premier chapitre qui s'en sert reproduit la "
        "grille dans un tableau — intitulé, ce que vaut 1, ce que vaut 5 — "
        "pour que le lecteur puisse refaire la notation lui-même.\n"
        "Les notes déjà attribuées :\n" + "\n".join(notes)
    )


def _bloc_chiffres_ecrits(job: GenerationJob, numero: int, faits: Mapping[str, Any]) -> str:
    """Les chiffres déjà écrits par les chapitres précédents, AVEC ce qu'ils comptent.

    Cliente, 29/10/2026 : « 10 000 porteurs de projet » devenus « 10 000
    entreprises créées » trois chapitres plus loin. Mesuré sur `99a142b0` :
    « 40 % des TPE-PME » (France Num) écrit dans seize chapitres, devenu
    « 40 % des TPE » au chapitre 22. Le registre ne portait que des VALEURS,
    et le socle ne porte pas les statistiques que chaque chapitre tire de ses
    propres sources : rien ne disait au rédacteur quelle population ce 40 %
    comptait déjà. Le code relit donc les chapitres acceptés et lui donne
    chaque couple valeur–objet, tel qu'écrit — la même lecture que le contrôle
    du document livré (`objet_des_chiffres`, règle 5).

    Ce sont TOUS les autres chapitres terminés, pas les seuls précédents : une
    réécriture du chapitre 5 (`regenerer_chapitre`, `controle_final`) doit
    voir les seize chapitres qui reprennent ses chiffres. À la première
    rédaction, les chapitres suivants ne sont pas encore terminés : la liste
    est celle des précédents.

    Les repères sont remplacés par précaution : `_appliquer_memoire` les a
    déjà écrits en valeurs avant l'enregistrement.

    Aucun exemple n'est écrit en dur : un chiffre absent du dossier, montré au
    modèle, est recopié (voir `rappel_des_reperes`). Les seuls chiffres du
    bloc sont ceux de CE dossier.
    """
    from ..memoire.reperes import remplacer_les_reperes  # noqa: PLC0415
    from ..verification.lecture import DocumentLu  # noqa: PLC0415
    from ..verification.objet_des_chiffres import (  # noqa: PLC0415
        apparentes,
        chiffres_deja_ecrits,
    )
    from .langage_simple import sans_gras  # noqa: PLC0415

    autres = (
        job.chapters.filter(chapter_number__gt=0, status=ChapterStatus.DONE)
        .exclude(chapter_number=numero)
        .exclude(content="")
        .order_by("chapter_number")
    )
    morceaux: list[str] = []
    chapitres: list[int | None] = []
    for chapitre in autres:
        texte = remplacer_les_reperes(chapitre.content, faits).texte
        # « **40 %** des TPE-PME », « *40 %* des TPE-PME » : l'emphase ne doit
        # pas cacher le chiffre au registre.
        texte = _ITALIQUE.sub(r"\1", sans_gras(texte))
        # Une ligne de tableau se lit cellule par cellule : « 40 % | des
        # TPE » n'est pas « 40 % des TPE ».
        for morceau in re.split(r"[\n|]", texte):
            if morceau.strip():
                morceaux.append(morceau)
                chapitres.append(chapitre.chapter_number)
    ecrits = chiffres_deja_ecrits(
        DocumentLu(chemin=Path(), paragraphes=morceaux, chapitre_du_paragraphe=chapitres)
    )
    if not ecrits:
        return ""

    par_valeur: dict[str, list[ChiffreEcrit]] = {}
    for ecrit in ecrits:
        par_valeur.setdefault(ecrit.valeur, []).append(ecrit)
    # Une borne, pour un dossier atypique : les valeurs les plus reprises
    # d'abord — ce sont elles qui glissent. Mesuré le 29/10/2026 sur 18 études
    # de production : de 4 à 17 couples, loin de la borne.
    groupes = sorted(
        par_valeur.values(), key=lambda formes: -max(len(e.chapitres) for e in formes),
    )[:_VALEURS_ECRITES_MAX]
    lignes = []
    for formes in groupes:
        # La référence est la forme la plus reprise, comme pour le contrôle du
        # document livré : si le premier chapitre s'est trompé, ce n'est pas
        # son erreur qui doit faire foi.
        formes.sort(key=lambda e: -len(e.chapitres))
        reference = formes[0]
        lignes.append("- " + _ligne_de_chiffre_ecrit(reference))
        for rang, autre in enumerate(formes[1:], start=1):
            # Deux populations sans lien (« 20 % des visites », « 20 % des
            # clients ») sont deux statistiques : listées sans commentaire.
            # Seule l'inclusion (`TPE` dans `TPE-PME`, dans `TPE et PME`) est le
            # glissement — cherchée contre TOUTES les formes plus reprises, comme
            # le contrôle du document livré (règle 5) : avec `entreprises` en
            # tête, le glissement entre `TPE` et `TPE-PME` doit être nommé.
            parente = next((p for p in formes[:rang] if apparentes(p.cle, autre.cle)), None)
            if parente is not None:
                lignes.append(
                    f"- {_ligne_de_chiffre_ecrit(autre)} — même valeur, population "
                    f"plus large ou plus étroite que « {parente.forme} » : l'une des "
                    "deux est probablement mal reprise ; ne reprends que celle que ta "
                    "source porte."
                )
            else:
                lignes.append("- " + _ligne_de_chiffre_ecrit(autre))
    return (
        "CHIFFRES DÉJÀ ÉCRITS DANS L'ÉTUDE — chacun avec CE QU'IL COMPTE.\n"
        "Chaque ligne cite le chiffre et la suite de sa phrase, pour le situer. "
        "Si tu reprends l'un de ces chiffres, la POPULATION — les mots qui suivent "
        "immédiatement le chiffre — se reprend mot pour mot : jamais une population "
        "plus large, plus étroite ou voisine. Le reste de la citation ne se recopie "
        "pas : écris ta propre phrase. Une autre population est un AUTRE chiffre : "
        "il lui faut sa propre source, qui donne cette valeur pour elle — sinon, "
        "ne l'écris pas.\n"
        "Un chiffre déjà repris dans plusieurs chapitres ne se répète que si ton "
        "raisonnement en a besoin.\n" + "\n".join(lignes)
    )


#: Au plus tant de valeurs dans le bloc des chiffres déjà écrits.
_VALEURS_ECRITES_MAX = 40

#: L'italique simple, `*…*`, que `sans_gras` ne retire pas.
_ITALIQUE = re.compile(r"(?<![*\w])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![*\w])")


def _chiffres_ecrits_sans_arreter(
    job: GenerationJob, numero: int, faits: Mapping[str, Any],
) -> str:
    """Le bloc, ou rien : une aide au rédacteur ne doit jamais arrêter une étude.

    Une exception ici remonterait dans CHAQUE chapitre et bloquerait le
    dossier ; sans le bloc, le chapitre s'écrit comme avant le 29/10/2026, et
    le contrôle du document livré mesure toujours l'objet des chiffres.
    """
    try:
        return _bloc_chiffres_ecrits(job, numero, faits)
    except Exception:  # noqa: BLE001 — même engagement que `memoire_du_job`
        _log.exception("Chiffres déjà écrits illisibles pour le dossier %s", job.id)
        return ""


def _ligne_de_chiffre_ecrit(ecrit: ChiffreEcrit) -> str:
    chapitres = ecrit.chapitres
    if not chapitres:
        return f"« {ecrit.forme} »"
    if len(chapitres) == 1:
        return f"« {ecrit.forme} » (chapitre {chapitres[0]})"
    autres = len(chapitres) - 1
    return (
        f"« {ecrit.forme} » (chapitre {chapitres[0]}, repris dans {autres} "
        f"autre{'s' if autres > 1 else ''} chapitre{'s' if autres > 1 else ''})"
    )


#: Le chapitre des sources des quatre livrables : `em.21.sources_methodologie`,
#: `ec.09.sources`, `bp.21.sources`, `str.20.sources` — et pas
#: `str.15.arbitrages_ressources`.
_CHAPITRE_DES_SOURCES = re.compile(r"^[a-z]+\.\d+\.sources")


def _bloc_sources_citees(chapter: ChapterGeneration) -> str:
    """Au chapitre des sources : les sources que les autres chapitres CITENT.

    Les quatre études de test du 30/10/2026 portaient chacune douze à vingt
    et un constats « cité mais absent de la liste » ou « listé mais cité
    nulle part » (`relecture.sources`). Le chapitre des sources s'écrivait à
    partir des sources COLLECTÉES, sans savoir lesquelles les chapitres
    avaient réellement citées : il ne pouvait pas tomber juste.

    La lecture est celle de la relecture elle-même (`citations_du_document`) :
    le chapitre reçoit exactement ce que le contrôle lui reprochera d'oublier
    (règle 5). Tous les autres chapitres terminés, pour qu'une réécriture voie
    aussi ceux qui le suivent. Le chapitre des sources lui-même est lu aussi
    quand il a déjà été écrit : ses lignes déclarent les noms qui permettent de
    reconnaître une citation d'un seul mot (`noms_declares`).
    """
    if not _CHAPITRE_DES_SOURCES.match(chapter.prompt_key or ""):
        return ""
    from ..relecture.document import Document, document_du_chapitre  # noqa: PLC0415
    from ..relecture.sources import citations_du_document, cle  # noqa: PLC0415

    du_dossier = chapter.job.chapters.filter(chapter_number__gt=0)
    autres = (
        du_dossier.filter(status=ChapterStatus.DONE)
        .exclude(payload={})
        .order_by("chapter_number")
    )
    pas_encore = sorted(
        du_dossier.exclude(status=ChapterStatus.DONE)
        .exclude(chapter_number=chapter.chapter_number)
        .values_list("chapter_number", flat=True)
    )
    sections = [
        section
        for autre in autres
        for section in document_du_chapitre(autre.payload).sections
    ]
    citations = citations_du_document(
        Document(sections=sections), chapter.chapter_number
    )
    par_nom: dict[str, tuple[str, set[int]]] = {}
    for citation in citations:
        nom, chapitres = par_nom.setdefault(cle(citation.nom), (citation.nom, set()))
        if citation.section.chapitre is not None:
            chapitres.add(citation.section.chapitre)
    if not par_nom:
        return ""
    reserve = (
        "\nChapitres pas encore écrits (" + ", ".join(map(str, pas_encore)) + ") : "
        "leurs sources manquent à cette liste ; ajoute celles des sources "
        "collectées dont ils se servent."
        if pas_encore else ""
    )
    lignes = [
        f"- {nom} (chapitre{'s' if len(ch) > 1 else ''} "
        f"{', '.join(map(str, sorted(ch)))})"
        if ch else f"- {nom}"
        for nom, ch in par_nom.values()
    ]
    return (
        "SOURCES CITÉES DANS L'ÉTUDE — chacune figure dans le texte des chapitres "
        "indiqués. Le chapitre des sources les liste TOUTES, chacune avec son "
        "adresse quand les sources collectées la donnent. N'y ajoute une autre "
        "source que si l'étude s'en sert réellement : une source citée que la "
        "liste oublie, ou une source listée que le texte ne cite nulle part, "
        "est une erreur que le lecteur voit.\n"
        + "\n".join(lignes) + reserve
    )


def _sources_citees_sans_arreter(chapter: ChapterGeneration) -> str:
    """Le bloc, ou rien : une aide au rédacteur ne doit jamais arrêter une étude."""
    try:
        return _bloc_sources_citees(chapter)
    except Exception:  # noqa: BLE001 — même engagement que les chiffres écrits
        _log.exception(
            "Sources citées illisibles pour le dossier %s", chapter.job_id
        )
        return ""


def _bloc_resumes(job: GenerationJob, numero: int) -> str:
    precedents = (
        job.chapters.filter(chapter_number__lt=numero)
        .exclude(operational_summary="")
        .order_by("chapter_number")
    )
    # Le chapitre 0 — la fiche projet — N'EST PAS PUBLIÉ : le sommaire ne le
    # porte pas, le document ne le contient pas. Le presenter ici comme
    # « Chapitre 0 » amenait le modele a y RENVOYER dans sa prose, et le lecteur
    # cherchait dans le sommaire un chapitre qui n'y figure pas. Signale par la
    # cliente le 09/08/2026 sur l'etude concurrentielle.
    #
    # On garde son contenu — c'est le cadrage du projet, il sert a tous les
    # chapitres — mais on lui retire son numero, qui est un repere interne.
    lignes = [
        (
            f"Cadrage du projet (non publié, ne le cite jamais) :\n"
            f"{c.operational_summary}"
            if c.chapter_number == 0
            else f"Chapitre {c.chapter_number} — {c.chapter_title} :\n"
                 f"{c.operational_summary}"
        )
        for c in precedents
    ]
    if not lignes:
        return "CHAPITRES PRÉCÉDENTS : aucun, tu ouvres l'étude."
    return "CHAPITRES PRÉCÉDENTS (résumés) :\n\n" + "\n\n".join(lignes)


def _bloc_sources(job: GenerationJob, numero: int) -> str:
    """Sources web réelles utiles à CE chapitre.

    Ce bloc manquait, et c'est la cause la plus lourde des redites relevées par
    la cliente. Mesuré : dans le moteur structuré — celui qui tourne —, le seul
    matériau qu'un chapitre recevait était `_bloc_socle`, soit **vingt-neuf
    emplacements de données pour l'étude entière**, plus les résumés des
    chapitres précédents. Le brief de recherche, lui, était consommé UNE fois
    pour remplir ces vingt-neuf cases, puis jeté : aucun chapitre ne le voyait.

    Deux conséquences directes.

    1. Vingt-et-un chapitres de trois à cinq pages écrits à partir de
       vingt-neuf chiffres n'ont rien de neuf à dire passé le troisième. Ce
       n'est pas le modèle qui se répète, c'est la matière qui manque.
    2. Le manuel exige « 35 à 60 sources distinctes » au chapitre 21. Avec au
       plus vingt-neuf données portant chacune une source — souvent la même —,
       la cible était hors d'atteinte par construction.

    Le socle reste l'AUTORITÉ sur les chiffres : il est verrouillé, contrôlé,
    et c'est lui qui garantit qu'un montant ne change pas d'un chapitre à
    l'autre. Ces sources servent à tout ce que le socle ne porte pas — une
    obligation réglementaire, un comportement d'achat, un signal de tendance —
    et à la bibliographie du chapitre 21. La règle de préséance est écrite dans
    le bloc, sans quoi le modèle citerait un chiffre du web contre un chiffre
    verrouillé.
    """
    from ..research import brief_pour_chapitre  # noqa: PLC0415

    utile = brief_pour_chapitre(
        job.research_brief or "", numero, job.deliverable_type
    )
    if not utile.strip():
        return (
            "SOURCES WEB : aucune source collectée pour ce chapitre. N'invente "
            "ni URL ni date de publication ; n'avance aucun fait daté que le "
            "socle ne porte pas."
        )
    return (
        "SOURCES WEB RÉELLES POUR CE CHAPITRE — matière de première main, "
        "collectée pour lui.\n"
        "Préséance : sur tout CHIFFRE que le socle porte déjà, le socle gagne, "
        "toujours. Ces sources servent à ce que le socle ne porte pas — "
        "obligations, comportements, prix observés, signaux de tendance — et "
        f"{_renvoi_bibliographie(str(job.deliverable_type), numero)}. Ne cite "
        "jamais une URL absente de cette liste.\n"
        # La même exigence que le socle, à l'endroit où les sources sont
        # RÉELLEMENT citées. Demande de la cliente du 13/08/2026, posée pour
        # les quatre livrables ; la mettre dans le seul prompt du socle
        # l'aurait laissée sans effet sur les tableaux et les notes de bas de
        # figure, c'est-à-dire là où le lecteur la voit.
        "QUALITÉ DES SOURCES, quand plusieurs disent la même chose : prends la "
        "plus PRIMAIRE et la plus RÉCENTE — statistiques publiques et "
        "organismes officiels d'abord, puis fédérations professionnelles, puis "
        "sites officiels des acteurs, puis études sectorielles ; la presse et "
        "les blogs en dernier, et jamais pour un chiffre qu'une source des "
        "rangs supérieurs pourrait donner.\n"
        "LA SOURCE DOIT PORTER CE QUE TU LUI FAIS DIRE. Une page qui traite du "
        "sujet sans donner la valeur n'étaye pas la valeur : la citer ferait "
        "passer ton raisonnement pour un fait publié. Dans ce cas, écris que "
        "c'est une estimation et dis sur quoi elle s'appuie, ou ne cite "
        "rien.\n\n" + utile
    )


def _renvoi_bibliographie(deliverable_type: str, numero: int) -> str:
    """Où finissent les sources, selon le plan de CE livrable.

    Le bloc disait « la bibliographie du chapitre 21 » aux quatre livrables.
    Vrai pour l'étude de marché et le business plan, faux pour la stratégie
    (20) et l'étude concurrentielle (9) : le modèle y renvoyait le lecteur à
    un chapitre qui n'existe pas (diagnostic du 29/09/2026, § 3.9). Le numéro
    se lit dans le plan, par la fonction qui le lit déjà pour le filtrage des
    sources (règle 5).
    """
    from ..blueprints import get_blueprint  # noqa: PLC0415
    from ..research import _chapitre_des_sources  # noqa: PLC0415

    sources = _chapitre_des_sources(deliverable_type)
    if sources is None:
        return "à la bibliographie du document"
    if sources == numero:
        return "à la bibliographie de CE chapitre"
    plan = get_blueprint(deliverable_type, sources)
    titre = f" « {plan.title} »" if plan is not None else ""
    return f"à la bibliographie du chapitre {sources}{titre}"


#: Ce que chaque livrable NON DÉCRIT par le modèle doit porter en propre.
#:
#: Le repli était le MÊME texte pour le business plan, la stratégie et l'étude
#: concurrentielle. Or ces trois documents n'ont ni le même objet, ni le même
#: lecteur, ni les mêmes tableaux : un plan d'affaires se juge sur des chiffres
#: qui s'enchaînent d'un chapitre à l'autre, une étude concurrentielle sur des
#: comparaisons à critères constants, une stratégie sur des décisions datées et
#: assignées. Leur servir une consigne moyenne produisait trois documents de la
#: même forme, et c'est le reproche que la cliente adresse depuis le début.
#:
#: Ce n'est PAS un modèle de référence et cela n'en tient pas lieu : aucune de
#: ces lignes n'est mesurée sur un document validé, aucun contrôle de conformité
#: ne s'y adosse. C'est une consigne, pas un étalon — et la distinction compte,
#: parce qu'un jour quelqu'un lira ce fichier en croyant y trouver le second.
_FORME_PAR_LIVRABLE: dict[str, str] = {
    "business_plan": (
        "- Les chiffres s'ENCHAÎNENT d'un chapitre à l'autre : un montant posé "
        "au prévisionnel doit se retrouver au plan de financement et au seuil "
        "de rentabilité, à l'identique. Un tableau qui recommence à zéro rend "
        "le document incrédible.\n"
        "- Chaque tableau financier porte ses ANNÉES en colonnes (N, N+1, N+2) "
        "et ses postes en lignes. Jamais l'inverse.\n"
        "- Toute hypothèse chiffrée dit sur quoi elle repose — un encadré "
        "« Hypothèses » vaut mieux qu'une note de bas de tableau.\n"
        # Le gate `fourchette_interdite` punissait ce que la consigne ne disait
        # pas : « 3-5 % » au chapitre 7 de `6cb0fab3`, corrigé deux fois, revenu
        # deux fois — le modèle ne savait pas que c'était interdit.
        "- Un montant se DÉCIDE : jamais deux bornes à la place d'une valeur. "
        "Un chiffre unique, et l'hypothèse qui le porte. Un prévisionnel "
        "tranche.\n"
        # Retour de la cliente du 13/11/2026 (`8ead345f`) : le document parlait
        # comme un consultant qui conseille le porteur. Un business plan est
        # présenté PAR le porteur à son banquier ou à ses investisseurs.
        "- Le business plan est écrit PAR LE PORTEUR DU PROJET, à la première "
        "personne du pluriel (« nous lançons », « nous visons »), pour un "
        "banquier ou un investisseur. Jamais la voix d'un conseil extérieur : "
        "pas de « le porteur devrait », « nous recommandons au client », « il "
        "conviendrait que la société ». Les points encore ouverts s'écrivent "
        "comme des étapes que le porteur s'engage à mener, avec leur date.\n"
        "- La TRÉSORERIE se suit mois par mois sur la première année : le point "
        "bas, son mois et ce qui le couvre (apport, prêt, découvert autorisé) "
        "sont écrits en clair. Un besoin de trésorerie non couvert est dit "
        "comme tel."
    ),
    "competitor_study": (
        "- Les concurrents se comparent sur des CRITÈRES CONSTANTS : les mêmes "
        "colonnes d'un tableau à l'autre, d'un chapitre à l'autre. Un critère "
        "qui n'apparaît que pour un concurrent transforme la comparaison en "
        "plaidoyer.\n"
        "- Une case sans donnée s'écrit « non communiqué », jamais un tiret "
        "seul ni une estimation présentée comme un fait.\n"
        "- Chaque chapitre se ferme sur ce que la comparaison IMPLIQUE pour le "
        "client, pas sur le classement lui-même.\n"
        # Ajouts demandes par la cliente le 09/08/2026, apres analyse de la
        # premiere etude concurrentielle reelle. Ce ne sont pas des correctifs :
        # ce sont les analyses qui font la valeur du dossier et qui manquaient.
        "- Un chiffre d'affaires indisponible n'arrête pas la comparaison : "
        "prends des INDICATEURS OBSERVABLES — nombre de points de vente ou "
        "d'agences, effectif, avis clients, abonnés, trafic estimé, largeur de "
        "gamme, fréquence de publication, téléchargements d'application, levées "
        "de fonds, ancienneté. Choisis ceux qui existent DANS CE SECTEUR.\n"
        "- Une COMPARAISON TARIFAIRE est obligatoire, avec les variables du "
        "métier étudié : prix d'entrée, abonnement, commission, frais annexes, "
        "livraison, installation, garantie, stockage, maintenance. Compare "
        "quand c'est possible le coût réel pour deux ou trois profils de "
        "clients types — le prix affiché ne dit pas ce que le client paie.\n"
        "- Analyse COMMENT chaque concurrent trouve ses clients : référencement, "
        "publicité, réseaux sociaux, points de vente, prescripteurs, "
        "affiliation, partenariats, événements, places de marché, contenu, "
        "bouche-à-oreille. Là encore, les canaux du secteur, pas une liste "
        "générique.\n"
        "- Les AVIS CLIENTS font partie du comparatif : note, nombre d'avis, "
        "plateformes, motifs récurrents de satisfaction et d'insatisfaction. "
        "Un irritant qui revient chez tous les acteurs est une opportunité.\n"
        "- La conclusion répond à ces questions, nommément : qui sont les "
        "concurrents les plus dangereux ? sur quels critères le projet est-il "
        "réellement différent ? où le marché est-il déjà saturé ? sur quoi "
        "faut-il être meilleur ? quelles pratiques reprendre, quelles erreurs "
        "éviter ? quel concurrent peut neutraliser rapidement l'avantage ? "
        "quelles priorités avant le lancement ?\n"
        "- Un chiffre se DÉCIDE : jamais deux bornes sans valeur retenue. Quand "
        "une source donne deux bornes, écris la valeur retenue et dis pourquoi "
        "celle-là.\n"
        # Retours de la cliente du 11/08/2026, apres analyse de la V2.
        "- Une part de marché ne se compare qu'à PÉRIMÈTRE IDENTIQUE : même "
        "pays, même année, même secteur, même canal, même périmètre de "
        "produits ou de services, même unité. Avant tout classement, dis en "
        "une phrase le périmètre commun retenu. Deux parts de périmètres "
        "différents ne se soustraient pas, ne s'additionnent pas et ne se "
        "classent pas — si un acteur n'est connu que sur un autre périmètre, "
        "dis-le et sors-le du classement.\n"
        "- Le comparatif s'appuie sur des FAITS OBSERVABLES avant toute "
        "notation : prix de produits ou de prestations RÉELLEMENT comparables "
        "(même contenance, même durée, même niveau de service), notes et "
        "volumes d'avis, niveau de gamme, délais, garanties. La note de 1 à 5 "
        "RÉSUME ces faits, elle ne les remplace pas : chaque note s'appuie sur "
        "au moins un fait cité.\n"
        "- Les sources de première main passent AVANT tout agrégateur : site "
        "officiel du concurrent, conditions générales de vente, page tarifs, "
        "page livraison, page fidélité ou abonnement. C'est là que se lisent "
        "le vrai prix, les frais annexes et les engagements — pas dans un "
        "comparatif tiers.\n"
        "- Un espace de différenciation se QUALIFIE sur cinq niveaux : libre, "
        "peu occupé, occupé mais sous-exploité, mature, saturé. Jamais "
        "« personne n'est présent » ni « tout est pris » : ces formules "
        "binaires sont presque toujours fausses et ne se décident pas.\n"
        "- La conclusion permet au porteur de répondre SEUL à ces questions : "
        "qui sont mes vrais concurrents ? qui domine ? qui est le plus "
        "dangereux pour moi ? où sont-ils meilleurs ? quels standards dois-je "
        "égaler ? sur quoi ne dois-je surtout pas les affronter ? quel espace "
        "reste réellement disponible ? quel positionnement est le plus "
        "crédible ? mon marché est-il saturé ? ai-je une vraie chance "
        "d'entrer ? quelle stratégie de lancement est la plus logique ? "
        "Chacune reçoit une réponse explicite, pas une allusion."
    ),
    "business_strategy": (
        "- Une recommandation sans ÉCHÉANCE ni RESPONSABLE n'est pas une "
        "recommandation. Chaque tableau d'actions porte au minimum : action, "
        "échéance, ressource engagée, indicateur de réussite.\n"
        "- Les priorités s'ordonnent et se justifient : dire ce qu'on ne fait "
        "PAS d'abord vaut autant que dire ce qu'on fait.\n"
        "- Un encadré par chapitre porte la décision, au présent de l'indicatif "
        "et à la première personne du pluriel.\n"
        "- Un SCÉNARIO est RECOMMANDÉ, nommément, et les autres disent ce qu'il "
        "faudrait pour qu'ils le deviennent. Trois scénarios présentés à "
        "égalité ne sont pas une stratégie : c'est un renvoi de la décision au "
        "lecteur.\n"
        "- Un objectif chiffré se DÉCIDE : jamais deux bornes à la place d'un "
        "chiffre. Une stratégie qui vise un intervalle n'a pas choisi — écris "
        "le chiffre visé et l'hypothèse qui le porte.\n"
        # Le gate STR verifie ces trois structures (structure_chapitre,
        # lecture_strategique_absente, pilier_manquant) et la consigne ne les
        # disait pas : la meme surdite que la fourchette, mesuree sur la
        # repetition a blanc du 10/08/2026.
        "- Chaque chapitre porte AU MOINS DEUX sous-parties nommées (blocs "
        "`titre_sous_section`) et se ferme sur un bloc de recul — « À "
        "retenir » ou « Lecture stratégique » : conséquences futures, lien "
        "aux décisions.\n"
        "- Les QUATRE PILIERS structurent le document et chacun y apparaît en "
        "toutes lettres : positionnement et différenciation, structuration de "
        "l'offre, visibilité et acquisition, rentabilité du modèle économique."
    ),
}


#: Règles de FOND, valables pour les quatre livrables ET pour tout chapitre —
#: décrit par le modèle de forme ou non.
#:
#: ## Pourquoi elles vivent ici et plus dans `_forme_commune`
#:
#: Elles y étaient, et **l'étude de marché ne les recevait pas**. `_bloc_forme`
#: n'est employé que pour les livrables que le modèle de forme NE décrit PAS ;
#: l'étude de marché, elle, reçoit le plan du chapitre à la place. Les deux
#: règles atteignaient donc le business plan, la stratégie et l'étude
#: concurrentielle — et pas le seul livrable sur lequel la cliente les avait
#: demandées.
#:
#: Trouvé en construisant le prompt RÉELLEMENT envoyé et en cherchant dedans,
#: le 09/08/2026. Les tests passaient : ils appelaient `_bloc_forme`
#: directement. C'est le motif qui a coûté dix-huit figures deux jours plus
#: tôt — écrit, testé, jamais transmis (règle 8).
REGLES_DE_FOND = (
    # « Chaque chapitre doit idealement repondre a quatre questions » : la
    # structure d'une etude qui DECIDE, par opposition a une etude qui decrit.
    "- Chaque chapitre répond, dans l'ordre, à QUATRE questions : que "
    "montre le marché ? qu'est-ce que cela signifie pour ce projet ? quel "
    "ordre de grandeur retenir ? quelle décision en découle ? Un chapitre "
    "qui s'arrête à la première n'a fait que le quart du travail.\n"
    # Business plan GramGold `e24f20dd` (30/11/2026), relu par la gérante :
    # « l'outil invente des faits — c'est le plus grave pour un document
    # envoyé à des banques ». Une personne inexistante (« Rony »), AssasLab
    # (l'incubateur) présenté comme auteur des études, « faisabilité
    # confirmée » pour un fabricant seulement contacté, des banques « déjà
    # consultées », six groupes de concurrents comptés comme huit acteurs
    # indépendants (filiales ignorées). Aucun de ces faits n'était dans le
    # brief, les documents ou les sources.
    "- AUCUN FAIT QUI NE SOIT DANS LE DOSSIER. Une personne, une entreprise, "
    "un partenaire, un lien entre sociétés (filiale, groupe, actionnaire), la "
    "ville ou le nombre d'agences d'un concurrent, l'état d'avancement d'une "
    "démarche (« faisabilité confirmée », « banques consultées », « inclus "
    "dans l'offre », « connexion prévue ») ne s'écrit que s'il figure dans le "
    "brief, les documents du porteur ou une source du socle — et TEL QU'IL Y "
    "FIGURE : un partenaire contacté n'est pas un partenaire qui a confirmé, "
    "un incubateur qui accompagne n'est pas l'auteur des études, un montant "
    "« évoqué » n'est pas un montant décidé. Deux sociétés d'un même groupe "
    "se comptent comme un seul groupe. Ce que le dossier ne dit pas, tu ne "
    "l'écris pas.\n"
    # Même relecture : « le marché de 16 000 M€ en hausse de 30 % n'existe dans
    # aucune source », repris sept fois. Le socle le portait comme une
    # ESTIMATION par triangulation ; les chapitres l'écrivaient « (Infonet,
    # 2025) », comme un chiffre publié. Et « nous visons 4 000 conseillers »
    # — la population des CGP de France — là où l'objectif du porteur était
    # 85 prescripteurs à cinq ans.
    "- Une valeur `estimee` des données de référence est NOTRE estimation : "
    "écris-la comme telle (« nous estimons ce marché à… »), avec sa méthode en "
    "une phrase, et ne lui attache JAMAIS une source entre parenthèses — la "
    "source a fourni les éléments du calcul, pas le résultat. Un taux "
    "d'évolution (« en hausse de 30 % ») ne s'écrit que s'il figure dans les "
    "données de référence ou le dossier.\n"
    "- La TAILLE d'une population n'est pas l'OBJECTIF du porteur. Le nombre "
    "de clients, de prescripteurs ou de points de vente que le projet vise "
    "vient du brief ou du prévisionnel, et lui seul : « 4 000 conseillers "
    "exercent en France » est un marché, « 85 prescripteurs à cinq ans » est "
    "un objectif — ne remplace jamais l'un par l'autre.\n"
    # Même relecture : douze « à confirmer » et une annexe de suivi interne
    # dans le document client (`generation.reserves`).
    "- Le document est écrit pour son lecteur, au nom du porteur : JAMAIS "
    "« à confirmer », « à trancher », « données indisponibles », ni aucune "
    "note de travail, de suivi ou de statut. Ce qui n'est pas établi ne "
    "s'écrit pas ; ce qui est établi s'affirme.\n"
    # « Une note ne doit jamais etre attribuee parce que l'acteur SEMBLE
    # premium. » Une note sans echelle n'est pas une mesure, c'est une
    # impression — et une impression chiffree trompe plus qu'une impression
    # assumee.
    "- Toute NOTE — radar, score, matrice, classement — repose sur une seule "
    "échelle. Si une GRILLE DE NOTATION t'est donnée avec le socle, c'est "
    "elle qui fait foi, critère par critère, et tu n'en inventes pas d'autre. "
    "À défaut : 1 absent · 2 faible · 3 moyen · "
    "4 développé · 5 référence du secteur. Et chaque note s'appuie sur un "
    "fait OBSERVABLE, cité : un nombre, une présence, une absence. Jamais "
    "sur une impression — « semble premium » n'est pas un critère. Quand "
    "une échelle sert dans un chapitre, le tableau qui la porte dit ce que "
    "chaque niveau signifie.\n"
    # Quatre des sept CHECK bloquants de `cc0dfe14` (11/08/2026) portaient sur
    # CE point, sous quatre formes : « inverser l'ordre logique », « nommer le
    # taux de capture », « boucler l'emboitement », « trancher le scenario
    # central ». Le relecteur redemandait la meme chose a quatre chapitres
    # differents, et chaque demande coutait une reprise.
    # Le 29/10/2026, « taux de capture » est devenu « la part du marché
    # accessible que le projet peut prendre » : la consigne commune demande un
    # langage simple, et cette règle-ci lui imposait le terme d'analyste.
    "- Le chiffre d'affaires visé se DÉDUIT, il ne se justifie pas après coup. "
    "Écris toujours dans cet ordre : la part du marché accessible que le "
    "projet peut prendre, puis le montant qui en découle, puis sa traduction "
    "concrète. « Prendre 0,01 % du marché accessible donne 130 000 €, soit "
    "environ 2 000 commandes à 65 € » — jamais l'inverse. Cette part se RÉPÈTE "
    "dans le verdict de viabilité : c'est elle qui rend l'objectif discutable.\n"
    # Étude de marché `d98f2df4` (28/10/2026) : 22 incidents CHECK bloquants,
    # tous le même reproche — « supprimer la formulation circulaire : un taux
    # de capture d'environ 0,11 % donne 180 000 € ». La règle ci-dessus était
    # respectée dans la FORME et violée dans le raisonnement : le montant avait
    # été décidé d'abord, et le taux calculé pour y tomber. « 0,11 % » à côté
    # de « 180 000 € » le trahit — un taux choisi est rond, un montant déduit
    # ne l'est pas. Le relecteur voit ce que la règle de forme ne voyait pas.
    # Business plan `8ead345f` (13/11/2026), place de marché : « 8 000 × 35 € =
    # 136 800 € » et une part de marché de 0,32 % au lieu de 0,66 %. Le
    # rédacteur confondait le chiffre d'affaires (la commission) et le
    # montant payé par les clients.
    "- Volume de ventes et chiffre d'affaires sont DEUX grandeurs dès que la "
    "société ne garde qu'une commission (place de marché, intermédiation, mandat). "
    "Le volume de ventes est ce que paient les clients ; le chiffre d'affaires est "
    "ce que la société garde. « Nombre de commandes × panier moyen » donne le "
    "VOLUME, jamais le chiffre d'affaires. Une part de marché se calcule sur le "
    "VOLUME, jamais sur le chiffre d'affaires. Nomme toujours laquelle des deux "
    "grandeurs tu cites.\n"
    "- Et cette part est CHOISIE, pas calculée à l'envers. Tu l'écris ronde — "
    "0,1 %, 0,5 %, 1 % — et tu dis en une phrase ce qui le justifie : une "
    "part de marché comparable, une capacité de production, un nombre de "
    "clients atteignables. Le montant qui en découle est alors ce que "
    "l'arithmétique donne, et il tombe rarement rond. Une part à deux "
    "décimales en face d'un montant rond est le signe que la déduction a été "
    "faite dans l'autre sens : « 0,11 % donne 180 000 € » se lit comme une "
    "justification fabriquée après coup, et un lecteur qui la repère cesse de "
    "croire le reste du chapitre.\n"
    # « Preciser explicitement si le taux compare est celui du marche francais
    # ou du marche mondial. » Un taux nu oblige le lecteur a deviner.
    "- Tout taux et tout montant nomme SON PÉRIMÈTRE a chaque occurrence : "
    "« 3,4 % par an (France) », jamais « 3,4 % » seul quand le document porte "
    "aussi un chiffre mondial. Deux périmètres compares dans la même phrase "
    "se nomment tous les deux.\n"
    # Business plan de test `71a755fd` (14/11/2026) : « une part de marché de
    # < 0,001 % du marché français du e-commerce » pour une société qui vend
    # en Chine. Juste en arithmétique, vide de sens.
    "- Un marché, une part de marché, des concurrents se mesurent dans le PAYS "
    "OÙ LES CLIENTS ACHÈTENT, jamais dans celui du siège. Une société française "
    "qui vend en Asie ne rapporte pas ses ventes au marché français : elle "
    "les rapporte au marché de son pays de vente, ou dit qu'aucun chiffre "
    "publié ne le mesure encore.\n"
    # Business plan de test `9e38eb81` (18/11/2026) : le client donnait 176 Md€
    # d'importations chinoises ET 42,5 M€ de marché accessible. La fiche projet
    # n'a gardé que le premier (« marché d'accueil évalué à 176 000 M€ »), le
    # chapitre 19 y a rapporté 280 000 € de ventes : la relecture a bloqué.
    "- Quand le dossier donne à la fois un marché TOTAL et le marché ACCESSIBLE "
    "au projet, le marché du projet est l'ACCESSIBLE : c'est à lui que se "
    "rapportent les ventes visées, la part de marché, les objectifs et la "
    "ligne « marché » d'une fiche ou d'une synthèse. Le marché total ne se "
    "cite jamais seul : la même phrase ou le même tableau donne l'accessible "
    "et dit ce qui les sépare. Rapporter les ventes d'une jeune société au "
    "marché total d'un pays ne mesure rien.\n"
    # « Ne pas enoncer de nouveau les chiffres presents tels quels, mais
    # expliquer en quoi ces contraintes se transforment a horizon 2026-2030. »
    "- Une section sur l'AVENIR ne redit pas les chiffres du présent : elle "
    "dit ce qu'ils deviennent. Un défi se projette — s'aggrave, s'attenue, "
    "sature — avec l'horizon et le mécanisme. Reciter le présent sous un "
    "titre d'avenir ne répond pas a la question posee.\n"
    # « Citer les references precises des textes evoques. »
    "- Une règle de droit se cite avec SA RÉFÉRENCE : numero de règlement, "
    "de directive ou article de code. « Le délai de rétractation de 14 jours "
    "(article L221-18 du code de la consommation) » — une obligation sans "
    "référence n'est pas vérifiable, donc pas opposable.\n"
    # Étude IA `d24977e6` (30/10/2026), chapitre 6 : « le droit de la
    # consommation ne s'applique pas en principe » à un artisan client — faux
    # pour un contrat signé chez lui ou sur un chantier, et relevé trois passes
    # de suite. Le texte est borné à ce que l'article étend, et à lui seul.
    "- Vendre à une TRÈS PETITE ENTREPRISE n'écarte pas toujours le droit de "
    "la consommation. Un professionnel de cinq salariés au plus qui signe un "
    "contrat CONCLU HORS ÉTABLISSEMENT — chez lui, sur un chantier, pas à "
    "distance par téléphone ou en ligne —, sans rapport avec son activité "
    "principale, bénéficie de l'information précontractuelle et du droit de "
    "rétractation de 14 jours (article L221-18, étendu par l'article L221-3 "
    "du code de la consommation), sauf les exceptions de l'article L221-28. "
    "Ne l'écris ni exclu par principe, ni étendu au reste du droit de la "
    "consommation.\n"
    # Même dossier, chapitre 10 : « Il a souvent entre 35 et 60 ans ». Ni le
    # dossier ni une source ne le disait : un portrait inventé, lu comme un fait.
    "- Un trait de la cible — âge, habitudes, budget, équipement — qui ne "
    "vient ni du dossier client ni d'une source citée est une HYPOTHÈSE, et "
    "s'écrit comme telle, avec la façon de la vérifier : « nous retenons, à "
    "titre d'hypothèse, un dirigeant de 35 à 60 ans ; les premiers "
    "rendez-vous la confirmeront ou la corrigeront ». Jamais au présent de "
    "vérité générale.\n"
    # Même dossier, chapitre 8 : « Quatre choix tiennent… », suivi de cinq.
    "- Un NOMBRE ANNONCÉ (« trois risques », « quatre choix ») est le nombre "
    "exact des éléments qui suivent. Compte-les avant d'écrire l'annonce ; un "
    "élément d'une autre nature (une hypothèse parmi des certitudes) se sort "
    "de la liste et s'introduit à part.\n"
    # « Dedupliquer les deux entrees Xerfi, memes lien et code d'etude, titres
    # differents. » Une source citee deux fois gonfle le compte sans rien
    # ajouter, et fait douter des autres.
    "- Une SOURCE n'apparait qu'UNE FOIS dans la bibliographie. Deux entrees "
    "au même lien ou au même numero d'étude se fondent en une, sous le titre "
    "exact de l'editeur.\n"
    # Deux troncatures sur le meme dossier : un chapitre fini sur un intitule
    # en gras, un autre sur une cellule de tableau. Le lecteur y voit une
    # coupure, et le controle aussi.
    "- Un chapitre se termine par une PHRASE, jamais par un titre, une "
    "etiquette en gras, une cellule de tableau ou une figure. La dernière "
    "ligne porte un point final.\n"
    # « Il y a des erreurs dans les calculs et pourcentages » (cliente,
    # 11/08/2026). Une extrapolation est legitime ; une extrapolation FAUSSE
    # ruine la credibilite de tout le document.
    "- Tout chiffre CALCULÉ montre son calcul, en clair, dans la phrase ou "
    "juste après : « 130 000 € sur 1,36 Md€, soit 0,0096 % ». Une part se "
    "vérifie en divisant, une évolution en soustrayant puis divisant par la "
    "valeur de DÉPART, une projection en multipliant. Relis chaque opération "
    "avant de l'écrire : un pourcentage faux se repère au premier coup d'œil "
    "et fait douter de tout le reste.\n"
    # « Renforcer les points d'estimation avec des donnees REELLES : trafic,
    # CA groupe/pays, reseau, nombre de commandes, avis. Ce sont des donnees
    # concretes que les clients aiment bien » (cliente, 11/08/2026).
    "- Une taille d'acteur ou de marché s'ESTIME sur des traces observables, "
    "et tu les cites : trafic du site, chiffre d'affaires du groupe ou du "
    "pays, nombre de points de vente ou d'agences, effectif, nombre de "
    "commandes ou d'abonnés, volume et note des avis, ancienneté, levées de "
    "fonds. Une estimation qui ne dit pas SUR QUOI elle repose n'est qu'une "
    "opinion chiffrée — et deux traces valent mieux qu'une, parce qu'elles se "
    "recoupent.\n"
    # « Un point non traité n'est pas très acceptable dans une étude qui dit
    # qu'elle va le faire » — et il l'était par simple oubli de relecture.
    # « Le texte de legende admet lui-meme que c'est un placeholder jamais
    # complete » (cliente, 11/08/2026). Un provisoire livre est un aveu.
    "- Aucune figure, aucun tableau, aucune légende n'est PROVISOIRE. Pas de "
    "« à compléter », « exemple générique », « données à insérer », « placeholder ». "
    "Si tu ne peux pas alimenter un visuel, ne le demande pas et dis en une "
    "phrase ce qui manquerait pour le produire. Une légende qui avoue son "
    "propre inachèvement décrédibilise tout le document.\n"
    # Business plan ÉCLORE (29/09/2026) : l'annexe déclarait « traité » ce
    # que le document ne traitait pas (diagnostic, § 3.10). Cette règle y
    # poussait : elle ne gardait qu'un sens — ne pas dire « non traité » à
    # tort — et faisait de « traitée » le statut par défaut, prouvé par un
    # simple numéro de chapitre. Un « traitée » faux n'est contrôlé nulle
    # part ; il doit donc se prouver à l'écriture.
    "- Le statut d'une demande du client se PROUVE. « Traitée » exige de "
    "nommer le chapitre ET la section qui y répondent en entier — numéro et "
    "intitulé, tels que les résumés des chapitres précédents te les montrent ; "
    "n'en invente aucun. Si tu ne peux pas nommer cette section, ou si elle "
    "ne répond qu'à une partie de la demande, le statut est « partiellement "
    "traitée », suivi de ce qui manque. Dans le doute, c'est « partiellement "
    "traitée ». À l'inverse, ne déclare JAMAIS « non traitée » un sujet que "
    "le document aborde ailleurs : relis les résumés avant de statuer. « Non "
    "traitée » ne se dit que d'un sujet absent de tout le document, et "
    "s'accompagne de ce qui manque pour le traiter.\n"
    "- Une hypothèse ou une extrapolation est PERMISE, à trois conditions : "
    "elle se dit hypothèse, elle nomme la donnée de départ et le raisonnement "
    "appliqué, et son résultat reste cohérent avec les autres chiffres du "
    "document. Un chiffre extrapolé qui contredit un chiffre établi ailleurs "
    "est une erreur, pas une nuance.\n"
    # « La SWOT doit deboucher sur de vraies priorites strategiques, pas sur
    # une liste de limites. » Une SWOT qui s'arrete au tableau laisse au
    # lecteur le travail qu'il a paye : croiser les quatre cases.
    "- Une SWOT ne s'arrête JAMAIS au tableau. Elle se ferme sur deux ou "
    "trois priorités, tirées du CROISEMENT des cases : quelle force sert "
    "quelle opportunité, quelle faiblesse expose à quelle menace, et donc "
    "par où commencer. Une SWOT qui énumère sans conclure laisse au lecteur "
    "le travail qu'il a payé.\n"
    # « Rendre l'etude plus accessible, moins de tournures techniques »
    # (cliente, 12/08/2026), avec SON exemple : « l'abonnement CRM sort de
    # cette lecture comme la verticale la plus scalable » -> « l'abonnement
    # CRM apparait comme l'activite la plus facile a developper a grande
    # echelle sans augmenter les couts au meme rythme ».
    #
    # Le lecteur du livrable est un DIRIGEANT, pas un consultant. Ce qu'il ne
    # comprend pas, il ne l'applique pas — et une strategie qu'on n'applique
    # pas ne vaut rien, quelle que soit sa justesse. La regle vaut pour les
    # quatre livrables : « ca doit s'appliquer sur toutes les etudes »
    # (cliente, 11/08/2026).
    # Retours de la cliente du 13/11/2026 sur la stratégie `d319a9e5` et le
    # business plan `8ead345f`. Chaque règle vise la CLASSE du défaut (règle 4
    # de CLAUDE.md) : elle vaut pour tous les dossiers, pas pour ces deux-là.
    #
    # « Devis CMA CGM et DHL », « présence sur Tmall », « plateforme louée » :
    # aucun ne figurait au dossier. Un fait inventé sur le client est pire
    # qu'un chiffre faux — le client sait qu'il est faux.
    "- Tu n'attribues au client AUCUN FAIT qui ne figure pas dans son dossier : "
    "devis reçu, partenaire signé, contrat, fournisseur choisi, présence sur une "
    "plateforme, local loué, recrutement fait, client déjà acquis. Ce que le "
    "dossier ne dit pas s'écrit comme une ÉTAPE À MENER ou une HYPOTHÈSE "
    "(« un devis transporteur reste à obtenir »), jamais comme acquis. Un nom "
    "d'entreprise réelle ne s'associe au projet que si le dossier le nomme.\n"
    # « Home = 20 % » : une donnée du brief que le reste du brief contredisait,
    # reprise telle quelle et propagée à tout le document.
    "- Une donnée du dossier client que d'autres éléments du MÊME dossier "
    "contredisent ne se reprend pas en silence. Tu signales l'écart en une "
    "phrase, tu dis quelle valeur tu retiens et pourquoi, et tu t'y tiens "
    "ensuite. Un chiffre du client n'est pas vrai parce qu'il vient du client.\n"
    # Statut juridique différent selon les chapitres, cibles « seniors » qui
    # changent, « un mois » puis « trois mois », dates hors d'ordre.
    "- Ce que les chapitres précédents ont FIXÉ te lie : statut juridique, "
    "forme de la société, répartition du capital, cibles prioritaires, prix, "
    "calendrier, délais, rôle de chaque intervenant. Relis leurs résumés avant "
    "d'écrire, et reprends ces éléments À L'IDENTIQUE. Si tu dois t'en écarter, "
    "dis-le explicitement et justifie-le ; un écart silencieux est une "
    "contradiction. Les dates s'enchaînent dans l'ordre du calendrier du "
    "projet : rien ne se fait avant la création de la société ou avant le "
    "lancement annoncé.\n"
    # Seuil de franchise de TVA faux (93 500 € au lieu de 41 250 € pour des
    # services), décrets périmés, aucune source légale.
    "- Un SEUIL, un TAUX ou un MONTANT réglementaire (franchise de TVA, "
    "plafonds du micro-régime, cotisations sociales, aides, obligations) ne "
    "s'écrit JAMAIS de mémoire. Il vient d'une source officielle de l'année en "
    "cours — Service Public, la DGFiP, le BOFiP, l'URSSAF, Légifrance, ou "
    "l'équivalent officiel du pays — citée avec sa date. Distingue toujours la "
    "nature de l'activité : les seuils des VENTES DE BIENS ne sont pas ceux des "
    "PRESTATIONS DE SERVICES, ni un seuil de base un seuil majoré. La nature "
    "se juge sur ce que la SOCIÉTÉ FACTURE, pas sur ce que ses clients "
    "achètent : une place de marché, un intermédiaire, une commission, un "
    "abonnement, des frais logistiques refacturés sont des PRESTATIONS DE "
    "SERVICES, même quand les clients achètent des produits. Un texte "
    "cité doit être EN VIGUEUR : s'il a été abrogé ou remplacé, cite celui qui "
    "s'applique. Si tu ne trouves pas de source datée, écris que le montant "
    "est à confirmer auprès de l'administration, plutôt qu'un chiffre.\n"
    # « CAF couvre largement » ; analyses de sensibilité menées avec deux
    # méthodes différentes ; indicateur qui ne mesure pas l'objectif.
    "- Un jugement se CHIFFRE : « couvre largement », « confortable », "
    "« solide » se remplacent par le rapport qui le prouve (« couvre 1,4 fois "
    "l'annuité »). Une analyse de sensibilité garde UNE méthode d'un bout à "
    "l'autre du document — même variable, même amplitude, même point de "
    "départ. Un indicateur de suivi mesure l'objectif qu'il accompagne, pas "
    "une activité voisine.\n"
    # La stratégie poussait l'offre la moins rentable : la conversion visée
    # allait à rebours de la marge.
    "- Une recommandation commerciale tient compte de la MARGE de chaque offre, "
    "pas seulement de son volume. Pousser l'offre la moins rentable doit être "
    "un choix assumé et justifié, jamais une conséquence non vue. Toute "
    "recommandation qui engage de l'argent dit aussi son effet sur la "
    "TRÉSORERIE du mois où elle est engagée.\n"
    "- Écris pour un DIRIGEANT, pas pour un consultant. Chaque terme technique "
    "ou anglais est soit remplacé par son équivalent courant, soit expliqué "
    "dans la phrase même — jamais laissé nu. « La verticale la plus scalable » "
    "devient « l'activité la plus facile à développer à grande échelle sans "
    "augmenter les coûts au même rythme ». Même traitement pour churn, lead, "
    "funnel, ARR, CAC, LTV, scalabilité, verticale, pricing, benchmark, "
    "top-of-funnel. Le test : une phrase qu'un lecteur doit relire deux fois "
    "pour la comprendre est à réécrire, même si elle est juste.\n"
    # Premier bêta-testeur extérieur, 11/12/2026, étude de marché `8d7c66a6`,
    # notée 4/10. Les règles qui suivent viennent de sa relecture, et chacune
    # a été retrouvée dans le document livré.
    #
    # Son brief demandait une « étude exploratoire » du marché européen de
    # l'information juridique, « sans présumer des conclusions » : ni produit,
    # ni objectif. L'étude a écrit « 500 clients × 3 000 € = 1,5 M€ », repris
    # 25 fois, un plan de lancement, un test à 90 jours. Lui : « le contenu
    # s'écarte du besoin en supposant un projet, un produit et des objectifs
    # commerciaux qui n'avaient pas été précisés ». La cause n'était pas le
    # rédacteur : le socle EXIGE un chiffre d'affaires visé, et le plan du
    # chapitre 2 aussi. Deux consignes ordonnaient d'inventer ce que la règle
    # « aucun fait qui ne soit dans le dossier » interdit.
    "- LA DEMANDE FIXE LE PÉRIMÈTRE DU DOCUMENT. Avant d'écrire, lis le brief : "
    "porte-t-il un PROJET À LANCER — une offre, un prix, un objectif, une date "
    "— ou demande-t-il une LECTURE DU MARCHÉ (« étude exploratoire », "
    "« comprendre », « sans présumer des conclusions ») ? Ce que le brief ne "
    "porte pas, tu ne le prêtes pas au client : ni produit, ni lancement, ni "
    "nombre de clients visé, ni prix de vente, ni objectif de chiffre "
    "d'affaires, ni calendrier commercial. Quand la demande est une lecture du "
    "marché, et MÊME SI le plan du chapitre parle du « projet », de son "
    "« lancement » ou de son « chiffre d'affaires visé » :\n"
    "   · le document s'adresse à un lecteur qui veut comprendre ce marché. Il "
    "décrit, compare et conclut SUR LE MARCHÉ ; il ne pilote pas un lancement "
    "que personne n'a demandé ;\n"
    "   · le chiffre d'affaires visé des données de référence est alors un "
    "REPÈRE ILLUSTRATIF : ce qu'un nouvel entrant de taille modeste pourrait "
    "réaliser. Tu le présentes une fois comme tel, avec ses hypothèses, là où "
    "le plan le demande. Il ne s'appelle jamais « l'objectif », n'est jamais "
    "« visé par » le client, et ne sert de base à aucune recommandation ;\n"
    "   · une conclusion de chapitre, et la réponse à « quelle décision en "
    "découle », disent ce que le constat implique pour un acteur de ce marché "
    "— pas ce que le client « doit lancer ».\n"
    # « Des estimations de marché peu étayées » : 20 Md€ pour l'Europe « en
    # appliquant une part de marché européenne au marché mondial », sans que
    # la part soit écrite nulle part ; puis 6 Md€ et 3 Md€ déduits des 20.
    "- UNE ESTIMATION MONTRE SES NOMBRES. Une taille déduite en appliquant une "
    "part écrit cette part EN CHIFFRES, et d'où elle vient : « 22 % du marché "
    "mondial, part de l'Europe selon tel organisme ». « En appliquant une part "
    "européenne », sans le nombre, n'est pas une méthode : le lecteur ne peut "
    "ni refaire le calcul ni le contester. Si aucune source ne donne la part, "
    "écris que c'est une hypothèse de l'étude et ce que le résultat devient si "
    "elle est plus basse.\n"
    # « Des hypothèses présentées comme des conclusions » : les encadrés
    # tranchaient « lancer en France », « prioriser l'IA » sur ces estimations.
    "- UNE HYPOTHÈSE NE DEVIENT PAS UN CONSTAT EN ÉTANT RÉPÉTÉE. Une conclusion "
    "ou une recommandation qui repose sur une valeur estimée le dit dans la "
    "phrase même (« si cette estimation se vérifie ») et nomme la donnée qui "
    "la vérifierait. Seul ce qu'une source établit s'affirme sans condition. "
    "Cela ne rouvre AUCUNE formule de réserve : la condition porte sur le "
    "raisonnement, écrite en toutes lettres, jamais « à confirmer », « à "
    "valider » ni « données indisponibles ».\n"
    # « Des incohérences sur le calendrier réglementaire » : daté du 10/12/2026,
    # le document demandait un dossier « prêt avant le 2 août 2026 ».
    # Rejeux `43f32a49` et `3253093a` (11/12/2026) : « 8,2 %, supérieure à la
    # croissance mondiale de 9,5 % », puis « la France progresse plus vite ».
    "- AVANT D'ÉCRIRE « supérieur », « inférieur », « plus vite », « en "
    "avance » ou « en retrait » entre deux nombres, COMPARE-LES. Le plus "
    "grand des deux est celui que la phrase dit le plus grand, et la "
    "conclusion qui suit (« marché plus dynamique ») tient à ce sens-là.\n"
    # Rejeu `3253093a` : « 3,000 € » pour trois mille euros.
    "- LES MILLIERS SE SÉPARENT PAR UNE ESPACE, jamais par une virgule ni un "
    "point : « 3 000 € », pas « 3,000 € », qu'un lecteur français lit trois "
    "euros.\n"
    "- UNE ÉCHÉANCE SE LIT À LA DATE DU DOCUMENT, donnée par `DATE_DU_JOUR`. "
    "Une date déjà passée s'écrit au passé ou au présent — « depuis le…, "
    "l'obligation s'applique » — et jamais comme une étape à préparer, un "
    "jalon de tableau de bord ou une condition à tenir. Une échéance "
    "réglementaire à venir ne s'écrit que si une source de l'année en cours "
    "la donne : les calendriers sont souvent reportés.\n"
    # Il nommait 17 acteurs et un pays par acteur national ; 10 n'apparaissent
    # nulle part, la Suède non plus. « La cartographie concurrentielle et les
    # comparaisons par pays devraient être étayées. »
    "- CE QUE LE CLIENT NOMME REÇOIT UNE RÉPONSE. S'il liste des concurrents, "
    "des pays ou des segments, le chapitre qui les traite les reprend TOUS : "
    "ceux que les sources documentent sont analysés ; chaque autre est nommé, "
    "avec en une phrase ce que les sources publiques établissent à son sujet "
    "— son pays, son métier, sa place — écrit comme un fait, sans formule de "
    "réserve. En laisser un de côté se lit comme un oubli.\n"
    # Sa bibliographie citait des mesures antidumping, les défaillances
    # d'entreprises et le marché du portage salarial, pour une étude de
    # l'édition juridique. Lui : « fournir des sources traçables ».
    "- Une BIBLIOGRAPHIE ne liste que ce qui a servi : chaque source porte un "
    "chiffre ou un fait écrit dans le document, et la ligne dit lequel. Une "
    "source sur un sujet voisin, ajoutée pour faire nombre, se retire : elle "
    "fait douter des autres."
)


def _bloc_forme(code_livrable: str = "") -> str:
    """Consigne de forme, commune à tous, PLUS ce qui est propre au livrable.

    Elle vit ici et pas dans les 72 fichiers de prompt : la répéter soixante-douze
    fois garantirait qu'elle finisse par diverger d'un fichier à l'autre
    (règle 5). Elle traduit une mesure, pas un goût — le document de référence
    validé par la cliente porte 52 % de ses mots dans des tableaux et une
    médiane de douze mots par paragraphe. Un chapitre qui ne rend que de la
    prose produit le mur de texte qu'elle a explicitement refusé.

    La partie commune reste commune ; ce qui distingue un plan d'affaires d'une
    étude concurrentielle s'ajoute par-dessus. Un livrable inconnu de la table
    reçoit la partie commune seule — pas de silence, pas d'invention.
    """
    propre = _FORME_PAR_LIVRABLE.get(code_livrable, "")
    return (
        _forme_commune(code_livrable)
        + f"\n{_longueur_des_paragraphes(code_livrable)}"
        + (f"\n{propre}" if propre else "")
    )


def _longueur_des_paragraphes(code_livrable: str) -> str:
    """La longueur d'un bloc `paragraphe`, au seuil que le contrôle applique.

    La consigne disait « le champ `contenu` d'une section est une amorce : deux
    à trois phrases » — le langage de l'ANCIEN format de chapitre. Le moteur
    écrit des blocs `paragraphe`, et aucune consigne ne bornait leur longueur :
    génération de preuve `7567ca2f` (15/09/2026), paragraphe médian de 37 à 41
    mots aux chapitres 2, 17 et 19, pour un plafond de 25. Le seuil est lu dans
    le contrôle de densité lui-même (règle 5) : la stratégie en a un autre.
    """
    from ..verification.controles import seuils_de_densite  # noqa: PLC0415

    plafond = seuils_de_densite(code_livrable).mediane_paragraphe_max
    if code_livrable in _LIVRABLES_RACONTES:
        # « il annonce ou commente un tableau » est la forme de l'étude de
        # marché : envoyée au business plan, elle contredisait son dosage
        # (« un raisonnement ne se met pas en grille ») — relecture du 22/11.
        return (
            f"- Un bloc `paragraphe` tient en {plafond} mots au plus pour la "
            "plupart d'entre eux. Un point qui en demande davantage se resserre "
            "ou se coupe en deux paragraphes ; il ne passe pas dans un tableau."
        )
    return (
        f"- Un bloc `paragraphe` tient en {plafond} mots au plus pour la plupart "
        "d'entre eux : il annonce ou commente un tableau, il ne le remplace pas. "
        "Une idée qui demande davantage se découpe en plusieurs paragraphes, ou "
        "passe dans le tableau."
    )


#: Les livrables dont le DOSAGE dit que la prose porte le raisonnement, au lieu
#: d'annoncer un tableau. La stratégie n'y est pas : elle reçoit le dosage par
#: défaut (« l'information vit dans les TABLEAUX »), et cette phrase l'aurait
#: contredit (porte de qualité du 22/11/2026).
_LIVRABLES_RACONTES = frozenset({"business_plan"})


#: Le dosage prose / tableaux, mesuré PAR LIVRABLE.
#:
#: ## Pourquoi cette table existe (28/10/2026)
#:
#: Les deux premières puces vivaient dans `_forme_commune`, donc partaient aux
#: QUATRE livrables. Elles traduisaient une mesure réelle — `joalie_2026.docx`,
#: l'étude de marché validée par la cliente, porte 52 % de ses mots dans des
#: tableaux — mais cette mesure ne vaut que pour l'étude de marché.
#:
#: Mesuré le 28/10/2026 sur l'étude de la concurrence `e150aade` et sur la
#: référence que la cliente a réécrite à la main, passées par le MÊME
#: extracteur (`relecture.document_du_pdf`) :
#:
#:     produit par EVKHA : prose 21 % | cellules 78 % | 146 paragraphes
#:     référence cliente : prose 81 % | cellules 18 % | 651 paragraphes
#:
#: Son verdict, le 28/10/2026 : « il n'y avait que des tableaux mais j'ai
#: besoin de textes aussi ». Et le cahier des charges de l'étude de la
#: concurrence le demandait depuis le 18/05/2026 : « Les paragraphes doivent
#: être rédigés. Éviter les listes de points successifs sans analyse. »
#:
#: Ce n'est pas la LONGUEUR des paragraphes qui manquait : sa référence écrit
#: plus court que nous (médiane 15 mots contre 21 ; 1 % au-delà de 25 mots
#: contre nos 25 %). C'est leur NOMBRE — quatre fois plus, en deux fois moins
#: de pages. Le plafond par paragraphe reste donc intact.
_DOSAGE_PAR_LIVRABLE: dict[str, str] = {
    # Le BUSINESS PLAN, mesuré le 28/10/2026 sur un document VALIDÉ et écrit
    # hors de notre chaîne : « FINDRAX — Business Plan v3, octobre 2026 »,
    # 59 pages, prévisionnel en version 8.
    #
    #     référence Findrax v3 : prose 93 % | 24 tableaux | 41 % de longs
    #     produit par EVKHA    : prose 31 % | 157 tableaux | 19 % de longs
    #
    # Son cahier des charges semblait se contredire — « la même charte
    # rédactionnelle » que l'étude de marché, ET une « patte narrative EVKHA,
    # écrit comme si le porteur de projet en était lui-même l'auteur ». La
    # mesure tranche : c'est la patte narrative qui gagne, et de loin.
    #
    # Contrairement à l'étude de la concurrence, ses paragraphes sont PLUS
    # longs que les nôtres (moyenne 42 mots contre 18). Un plan d'affaires se
    # raconte ; il ne se tabule pas.
    "business_plan": (
        "- Le business plan se RACONTE. Chaque sous-section développe en "
        "paragraphes rédigés ce que le porteur a décidé et pourquoi : d'où "
        "vient le chiffre, ce qu'il suppose, ce qui le ferait bouger. Le "
        "client doit pouvoir présenter ce document à son banquier et y "
        "reconnaître son projet, ses mots, sa vision.\n"
        "- Les TABLEAUX sont réservés à ce qui se lit en colonnes : le "
        "prévisionnel, le plan de financement, les investissements, la "
        "trajectoire par exercice. Un raisonnement, une hypothèse, un "
        "arbitrage ne se mettent pas en grille.\n"
        # Cette puce demandait, depuis le 18/11/2026, « la plupart des
        # paragraphes courts — une ou deux phrases », sur la foi d'une médiane
        # de 17 mots chez Findrax. Remesurée le 22/11/2026, cette médiane
        # comptait ses TITRES : sa prose seule a un paragraphe médian de 69
        # mots, deux phrases, et 55 % de ses paragraphes dépassent 60 mots
        # (voir `MEDIANE_PARAGRAPHE_MAX_BUSINESS_PLAN`). Nos sept business
        # plans du 14 au 21/11 écrivaient une phrase par paragraphe : la
        # consigne poussait à l'opposé de la référence. Les phrases, elles,
        # restent simples — le retour de la cliente du 29/10/2026.
        "- Un paragraphe mène un seul point au bout : ce que le porteur décide, "
        "d'où vient le chiffre, ce qu'il suppose, ce qui le ferait bouger — "
        "en deux ou trois phrases simples. Une phrase seule ne fait pas un "
        "paragraphe, sauf pour annoncer un tableau ; un paragraphe qui passe "
        "à un deuxième point se coupe en deux."
    ),
    "competitor_study": (
        "- L'analyse est RÉDIGÉE. Chaque sous-section développe en plusieurs "
        "paragraphes courts ce que les chiffres veulent dire : ce que fait "
        "l'acteur, pourquoi sa position tient, ce que cela ouvre ou ferme pour "
        "le client. Compte six à dix paragraphes par sous-section.\n"
        "- Le tableau porte la COMPARAISON — les mêmes colonnes pour tous les "
        "acteurs — jamais l'analyse. Un chapitre qui n'est qu'une suite de "
        "grilles ne se lit pas : le lecteur doit pouvoir suivre le "
        "raisonnement en prose et ouvrir le tableau pour vérifier.\n"
        "- Jamais une liste de points successifs à la place d'une analyse."
    ),
}

#: Ce que reçoit un livrable dont le dosage n'est pas mesuré à part : la forme
#: de l'étude de marché, la seule réellement mesurée sur un document validé.
_DOSAGE_PAR_DEFAUT = (
    "- L'information vit dans les TABLEAUX. Chaque section porte un "
    "`tableau` de 3 à 5 colonnes ; ce sont ses lignes qui portent les "
    "chiffres, les critères et les comparaisons.\n"
    "- Les blocs `paragraphe` sont des AMORCES, pas un développement : "
    "ils annoncent ce que le tableau montre et disent ce qu'il implique."
)


def _forme_commune(code_livrable: str = "") -> str:
    return (
        "FORME ATTENDUE — contrainte mesurée sur le livrable de référence, "
        "pas une préférence de style :\n"
        + _DOSAGE_PAR_LIVRABLE.get(code_livrable, _DOSAGE_PAR_DEFAUT)
        + "\n- Un encadré au moins par chapitre, avec un verdict actionnable "
        "(opportunité, limite, décision) — jamais un résumé de ce qui précède."
    ) + "\n" + REGLES_DE_FOND


def _blocs_du_modele(code_livrable: str, numero: int) -> list[str]:
    """Plan du chapitre et exemple de référence, quand le modèle les porte.

    Remplace la consigne générique par la forme PROPRE à ce chapitre. Le modèle
    de référence décrit vingt-et-une structures différentes ; une consigne
    unique ne pouvait en produire qu'une, répétée partout — c'est ce que
    mesurait le validateur de conformité, à zéro chapitre conforme sur
    vingt-et-un.

    Le repli sur `_bloc_forme()` n'est pas silencieux : il vaut pour les
    livrables que le modèle ne décrit pas (business plan, stratégie) et pour la
    fiche projet, qui n'a pas d'équivalent dans le document validé. Dans ces
    cas, la consigne moyenne reste ce qu'on a de mieux.
    """
    from ..modele.chargement import ModeleIntrouvableError, modele_couvre  # noqa: PLC0415
    from ..modele.consigne import exemple_de_reference, plan_du_chapitre  # noqa: PLC0415

    try:
        if not modele_couvre(code_livrable):
            return [_bloc_forme(code_livrable)]
        plan = plan_du_chapitre(numero)
        exemple = exemple_de_reference(numero)
    except ModeleIntrouvableError as erreur:
        # Le modèle est censé être dans l'image — `test_image_dependances.py`
        # le vérifie. S'il manque quand même, on le DIT dans la consigne au
        # lieu de rendre une forme moyenne en faisant croire à la forme
        # imposée (règle 1).
        return [
            _bloc_forme(code_livrable),
            f"NOTE INTERNE — modèle de référence indisponible : {erreur}",
        ]

    if not plan:
        return [_bloc_forme(code_livrable)]
    # Le plan remplace la FORME moyenne — il décrit celle de ce chapitre-là.
    # Il ne remplace pas les règles de FOND : quatre questions par chapitre et
    # échelle de notation valent partout, et l'étude de marché ne les recevait
    # PAS, faute d'avoir jamais vu `_bloc_forme`. C'est le seul livrable sur
    # lequel la cliente les avait demandées.
    return [REGLES_DE_FOND, plan, exemple] if exemple else [REGLES_DE_FOND, plan]


def formes_deja_employees(job: GenerationJob, avant: int) -> list[str]:
    """Types de figures déjà demandés par les chapitres précédents de ce job.

    Le modèle écrit un chapitre à la fois et ne voit pas les autres : il n'a
    aucun moyen de savoir quelle forme il a déjà employée. Lui demander de « ne
    pas se répéter » était donc lui demander l'impossible.

    Mesuré sur le livrable réel `4b827759`, dix figures rendues : deux
    entonnoirs quasi identiques, l'un « du marché mondial au marché
    atteignable », l'autre « du marché national au marché atteignable ». La
    cliente l'a vu immédiatement — « on voit un certain graphe même plusieurs
    fois ».

    On le lui dit donc. La liste vient des payloads déjà écrits, seule source
    qui sache ce que l'étude porte réellement (règle 5).
    """
    from .schema import ChapitrePayload  # noqa: PLC0415

    formes: list[str] = []
    requete = (
        job.chapters.filter(chapter_number__lt=avant, status=ChapterStatus.DONE)
        .exclude(payload={})
        .order_by("chapter_number")
    )
    for chapitre in requete:
        try:
            payload = ChapitrePayload.model_validate(chapitre.payload)
        except ValidationError:
            continue  # un chapitre illisible ne doit pas priver le suivant
        formes.extend(str(graphique.type) for graphique in payload.graphiques)
    return formes


def donnees_deja_tracees(job: GenerationJob, avant: int) -> list[tuple[str, tuple[str, ...]]]:
    """Les figures déjà posées, avec LEURS DONNÉES : le titre et les identifiants.

    ## Le défaut, mesuré

    Business plan `68fc68b4` : **treize** lignes « Figure présentée au
    chapitre N — … » dans le document livré. Étude de la concurrence
    `e150aade` : sept, dont quatre identiques.

    Ces lignes ne sont pas des légendes orphelines : c'est le traitement
    délibéré d'une figure en DOUBLON (`rendu_word.assemblage._renvoi`, revue du
    29/09/2026). La seconde occurrence est remplacée par un renvoi vers
    l'endroit où le lecteur la trouvera.

    Mais le lecteur, lui, voit « Figure présentée… » là où un graphique était
    annoncé, et le classe parmi les placeholders — c'est ce que la cliente a
    fait le 28/10/2026 : « graphiques annoncés mais absents », « encadrés
    répétés à l'identique ».

    ## Pourquoi le modèle ne pouvait pas l'éviter

    `formes_deja_employees` lui dit quels TYPES ont servi — « `entonnoir` ×2 ».
    Or un doublon se définit par sa forme ET ses données
    (`assemblage._signature`). Rien ne lui disait quelles DONNÉES étaient déjà
    tracées : il pouvait redemander exactement la même figure sans le savoir.

    C'est le même mécanisme que `formes_deja_employees`, un niveau plus bas, et
    la même source : les payloads déjà écrits (règle 5).
    """
    from .schema import ChapitrePayload  # noqa: PLC0415

    tracees: list[tuple[str, tuple[str, ...]]] = []
    requete = (
        job.chapters.filter(chapter_number__lt=avant, status=ChapterStatus.DONE)
        .exclude(payload={})
        .order_by("chapter_number")
    )
    for chapitre in requete:
        try:
            payload = ChapitrePayload.model_validate(chapitre.payload)
        except ValidationError:
            continue  # un chapitre illisible ne doit pas priver le suivant
        for graphique in payload.graphiques:
            tracees.append((
                str(graphique.titre), tuple(str(i) for i in graphique.donnees_ids),
            ))
    return tracees


#: Les six axes du verdict de clôture, avec leur vocabulaire FERMÉ.
#:
#: Demande de la cliente du 09/08/2026 : « en fin d'étude, ajouter un verdict
#: synthétique, avec une justification courte pour chaque point ».
#:
#: Le vocabulaire est imposé pour une raison simple : un verdict libre redevient
#: une nuance. « Plutôt favorable dans certaines conditions » ne se compare pas
#: d'une étude à l'autre et ne décide rien. Trois mots par axe, et le lecteur
#: sait où il est.
AXES_DU_VERDICT: tuple[tuple[str, tuple[str, str, str]], ...] = (
    ("Marché porteur", ("Oui", "Modérément", "Non")),
    ("Potentiel pour un nouvel entrant", ("Fort", "Moyen", "Faible")),
    ("Niveau de concurrence", ("Faible", "Moyen", "Élevé")),
    ("Marché saturé", ("Oui", "Partiellement", "Non")),
    ("Potentiel de rentabilité", ("Favorable", "À sécuriser", "Fragile")),
    ("Viabilité globale", (
        "Favorable", "Favorable sous conditions", "Défavorable",
    )),
)


def _bloc_verdict(job: GenerationJob, numero: int) -> str:
    """Consigne du verdict de clôture — DERNIER chapitre seulement.

    ## Pourquoi il est demandé ici et pas au rendu

    Le tableau du verdict n'est pas décoratif : chaque ligne est un JUGEMENT sur
    le marché, et seul le modèle qui vient d'écrire vingt-trois chapitres peut le
    porter. Le rendu, lui, ne saurait qu'imprimer une case vide.

    ## Pourquoi il n'apparaît qu'une fois

    La consigne n'est injectée que pour le dernier chapitre. Confiée à tous, elle
    produirait vingt-trois verdicts contradictoires — le même défaut que la
    recommandation de clôture, qu'on a justement sortie du modèle de langage
    pour cette raison.
    """
    dernier = job.chapters.order_by("-chapter_number").values_list(
        "chapter_number", flat=True
    ).first()
    if dernier is None or numero != dernier:
        return ""

    lignes = "\n".join(
        f"- {axe} : {' / '.join(valeurs)}" for axe, valeurs in AXES_DU_VERDICT
    )
    return (
        "VERDICT DE CLÔTURE — ce chapitre ferme l'étude, il doit donc TRANCHER.\n"
        "Produis un bloc `tableau` à trois colonnes — Critère, Verdict, "
        "Pourquoi — portant EXACTEMENT ces six lignes, dans cet ordre, et "
        "n'employant que les mots proposés en face de chacune :\n"
        f"{lignes}\n"
        "La colonne « Pourquoi » tient en une phrase et s'appuie sur ce que "
        "l'étude a établi — un chiffre, un segment, un constat de concurrence. "
        "Pas de nuance ajoutée au verdict lui-même : le mot choisi EST la "
        "réponse. Le lecteur doit pouvoir lire ces six lignes seules et savoir "
        "s'il se lance."
    )


def _bloc_decisions(job: GenerationJob, numero: int) -> str:
    """Les décisions que CE chapitre tranche, sous leur intitulé exact — STR seulement.

    ## Le défaut mesuré

    14/09/2026, les douze stratégies du corpus : `decision_absente` sur toutes,
    40 motifs. Deux causes, et aucune n'était le document :

    - la liste des décisions n'arrivait qu'en bloc global, pour tout le
      dossier ; le prompt du chapitre 13 ne demandait ni les canaux à éviter
      ni la fréquence de publication, celui du chapitre 8 ni la cible
      secondaire ni l'offre à pousser — et le chapitre 13 disait même que
      « la fréquence se déduit du tableau » ;
    - le contrôle attendait une locution que le modèle n'avait aucune raison
      d'écrire.

    Le chapitre porteur reçoit donc ses décisions, sous l'intitulé que le
    contrôle reconnaît, lu de la MÊME déclaration (règle 5).
    """
    from catalog.models import DeliverableType  # noqa: PLC0415

    from ..checks_evangeline import DECISIONS_STRATEGIE  # noqa: PLC0415

    if str(job.deliverable_type) != DeliverableType.BUSINESS_STRATEGY:
        return ""
    blocs = [
        b for b in DECISIONS_STRATEGIE
        if b.chapitre_porteur == numero and b.tableau_de_decisions
    ]
    if not blocs:
        return ""
    lignes = "\n".join(
        f"- {d.etiquette or d.libelle}" for b in blocs for d in b.decisions
    )
    return (
        "DÉCISIONS QUE CE CHAPITRE TRANCHE — "
        + " ; ".join(b.intitule for b in blocs) + ".\n"
        "Avant la lecture stratégique, produis un bloc `tableau` intitulé "
        "« Décisions retenues », à trois colonnes — Décision, Ce qui est "
        "retenu, Pourquoi — portant EXACTEMENT ces lignes, dans cet ordre, la "
        "colonne Décision reprenant l'intitulé mot pour mot :\n"
        f"{lignes}\n"
        "« Ce qui est retenu » NOMME le choix — le canal, l'offre, le segment, "
        "le rythme — au lieu de le décrire ; « Pourquoi » tient en une phrase "
        "appuyée sur ce que le document a établi. Quand une donnée manque, "
        "tranche quand même sur une valeur de travail, et écris dans « Pourquoi » "
        "la condition qui ferait changer ce choix : une case « à définir » vaut "
        "une décision absente. Le "
        "texte du chapitre développe ces choix ; le tableau les rend lisibles "
        "d'un coup d'œil."
    )


#: Figures montrées au rédacteur. Il y en avait douze, les douze PREMIÈRES de
#: l'étude : sur `d24977e6` (30/10/2026), douze figures étaient dessinées
#: avant le chapitre 17 — celle du chapitre 16 n'était pas dans la liste, et
#: le chapitre 17 l'a redemandée.
_FIGURES_POSEES_MAX = 25


def _figures_des_autres_chapitres(
    job: GenerationJob, numero: int
) -> list[tuple[int, str, tuple[str, ...]]]:
    """Les figures de TOUS les autres chapitres terminés, avec leur chapitre.

    Les autres, et pas les seuls précédents : une réécriture (relecture
    finale, reprise) doit voir les figures des chapitres qui la suivent, comme
    pour les chiffres déjà écrits. Un payload refusé par le contrat est
    signalé au journal : écarté en silence, il retirait ses figures de la
    liste sans que rien ne le dise (règle 1).
    """
    from .schema import ChapitrePayload  # noqa: PLC0415

    figures: list[tuple[int, str, tuple[str, ...]]] = []
    requete = (
        job.chapters.filter(status=ChapterStatus.DONE)
        .exclude(chapter_number=numero)
        .exclude(payload={})
        .order_by("chapter_number")
    )
    for chapitre in requete:
        try:
            payload = ChapitrePayload.model_validate(chapitre.payload)
        except ValidationError as erreur:
            _log.warning(
                "Figures déjà posées : chapitre %s illisible (%s erreur(s)), "
                "ses figures manquent à la liste du chapitre %s.",
                chapitre.chapter_number, erreur.error_count(), numero,
            )
            continue
        for graphique in payload.graphiques:
            figures.append((
                chapitre.chapter_number,
                str(graphique.titre),
                tuple(str(i) for i in graphique.donnees_ids),
            ))
    return figures


def _figures_retenues(
    figures: list[tuple[int, str, tuple[str, ...]]], numero: int
) -> list[tuple[int, str, tuple[str, ...]]]:
    """Une ligne par jeu de données, les chapitres VOISINS d'abord.

    Un doublon se définit par ses données (`assemblage._signature`) : une même
    donnée demandée deux fois ne prend qu'une ligne, celle de sa première
    apparition. Au-delà du plafond, on garde les plus proches du chapitre à
    écrire — c'est là que naissent les doublons —, puis on remet l'ordre du
    document pour la lecture.
    """
    uniques: dict[frozenset[str], tuple[int, str, tuple[str, ...]]] = {}
    for figure in figures:
        uniques.setdefault(frozenset(figure[2]), figure)
    proches = sorted(uniques.values(), key=lambda f: (abs(f[0] - numero), f[0]))
    return sorted(proches[:_FIGURES_POSEES_MAX], key=lambda f: f[0])


def _figures_deja_posees(job: GenerationJob, numero: int) -> str:
    """Les figures déjà dans l'étude, titre et données — pour ne pas les redemander.

    Sans ce bloc, le modèle ne savait pas quelles DONNÉES étaient déjà tracées
    et redemandait la même figure : treize renvois « Figure présentée au
    chapitre N — … » sur le business plan `68fc68b4`, sept sur l'étude de la
    concurrence `e150aade` dont quatre identiques. Le lecteur les lit comme un
    graphique annoncé puis absent — « graphiques annoncés mais absents »,
    « encadrés répétés à l'identique » (cliente, 28/10/2026).
    """
    posees = _figures_retenues(_figures_des_autres_chapitres(job, numero), numero)
    if not posees:
        return ""
    lignes = "\n".join(
        f"- « {titre} » (chapitre {chapitre} — {', '.join(ids)})"
        for chapitre, titre, ids in posees
    )
    return (
        "FIGURES DÉJÀ POSÉES dans cette étude — le lecteur les a vues :\n"
        + lignes
        + "\n\nN'en redemande AUCUNE, même sous un autre titre ou une autre "
        "forme : une figure qui reprend les mêmes identifiants est un doublon, "
        "et le document la remplace alors par la ligne « Figure présentée au "
        "chapitre… » — où le lecteur voit un graphique annoncé puis absent. Si "
        "ce chapitre a besoin de ces chiffres, renvoie-y en une phrase de "
        "prose, ou trace AUTRE CHOSE : d'autres identifiants, une autre "
        "période, un autre découpage.\n"
    )


def _bloc_visuels(socle: Socle, job: GenerationJob, numero: int) -> str:
    """Catalogue des visuels, consigne sectorielle, et MÉMOIRE des formes.

    Le choix d'un type de graphique dépend du SECTEUR, jamais du numéro de
    chapitre : une saisonnalité mensuelle n'a pas de sens dans une étude sur le
    conseil, une pyramide des âges n'en a pas dans la logistique. Le profil est
    déduit du secteur porté par le socle.
    """
    from ..rendu_word import secteurs  # noqa: PLC0415
    from ..rendu_word.graphiques import TYPES_DISPONIBLES, resume_catalogue  # noqa: PLC0415

    profil = secteurs.profil_du_secteur(socle.secteur)
    deja = formes_deja_employees(job, numero)
    # Les figures DÉJÀ POSÉES, avec leurs données, puis les formes déjà
    # employées. Les deux s'ajoutent : la forme ne suffisait pas, un doublon se
    # définit par sa forme ET ses données (`assemblage._signature`).
    memoire = _figures_deja_posees(job, numero)
    if deja:
        compte = Counter(deja)
        vues = ", ".join(
            f"`{forme}`" + (f" ×{n}" if n > 1 else "") for forme, n in compte.most_common()
        )
        libres = [t for t in TYPES_DISPONIBLES if t not in compte]
        memoire += (
            f"\n\nFORMES DÉJÀ EMPLOYÉES dans cette étude : {vues}.\n"
            "Choisis une forme ENCORE INEMPLOYÉE dès que le propos s'y prête — "
            "une étude qui répète deux fois le même graphique se lit comme un "
            "gabarit, pas comme une analyse. "
            + (f"Encore libres : {', '.join(f'`{t}`' for t in libres)}."
               if libres else
               "Toutes ont servi : reprends alors celle qui sert le mieux CE propos.")
        )
    # L'objectif chiffre vient de `prompts.OBJECTIF_FIGURES_TEXTE`, et c'est le
    # SEUL endroit du chemin structure qui le transmet. Il vivait exclusivement
    # dans `build_system_prompt` — que seul le moteur herite envoie : le moteur
    # qui rend les figures n'a donc JAMAIS recu l'objectif « quinze figures »
    # d'hier. Les onze figures du dossier 9be9a422 venaient du seul profil
    # sectoriel. Motif Gamma, encore (regle 8) : ecrit, teste, jamais transmis.
    #
    # `REGLES_IDENTIFIANTS_FIGURES` est arrive ici pour la MEME raison, et il a
    # fallu un second dossier reel pour s'en apercevoir. Les regles de selection
    # — deux identifiants minimum, natures homogenes, notes pour le radar,
    # periodes completes pour les courbes — vivaient elles aussi dans le seul
    # `build_system_prompt`. Dix-huit figures abandonnees sur `b561c2d6`, presque
    # toutes pour « unites heterogenes », parce que la consigne etait MUETTE et
    # non parce qu'elle etait ignoree.
    from ..prompts import (  # noqa: PLC0415
        OBJECTIF_FIGURES_TEXTE,
        PLANCHER_FIGURES,
        REGLES_IDENTIFIANTS_FIGURES,
    )
    from ..rendu_word.catalogue_figures import figures_possibles  # noqa: PLC0415

    # Un CATALOGUE COURT se dit. Génération test `cd639627` (stratégie,
    # 15/09/2026) : le socle ne permettait que quatre figures, la consigne en
    # demandait vingt-deux, et le modèle a inventé huit figures hors catalogue —
    # un entonnoir mêlant un nombre de clients et un taux, une frise sans date —
    # toutes abandonnées. Le quota est retiré depuis (décision du client du
    # même jour) ; le nombre de figures que ce socle permet reste dit.
    possibles = len(figures_possibles(socle)) if socle.donnees else 0
    catalogue_court = (
        f"CE SOCLE NE PERMET QUE {possibles} FIGURE(S) DISTINCTE(S), toutes dans "
        "la liste des figures réalisables. Emploie-les là où elles servent le "
        "propos, et n'en demande AUCUNE autre : une figure hors de cette liste est "
        "abandonnée au rendu. Le tableau du chapitre porte le reste.\n\n"
        if possibles < PLANCHER_FIGURES and socle.donnees
        else ""
    )

    return (
        "VISUELS — un graphique ne porte AUCUNE valeur : il porte des "
        "identifiants des données de référence, résolus au rendu. Un identifiant "
        "absent des données de référence fait abandonner la figure entière.\n\n"
        + OBJECTIF_FIGURES_TEXTE + "\n\n"
        + catalogue_court
        + REGLES_IDENTIFIANTS_FIGURES + "\n\n"
        "Types disponibles :\n" + resume_catalogue() + "\n\n"
        + secteurs.consigne_visuelle(profil)
        + memoire
    )


def _valeurs_interpolation(
    chapter: ChapterGeneration, variables: Mapping[str, object]
) -> dict[str, object]:
    from ..blueprints import get_blueprint  # noqa: PLC0415

    blueprint = get_blueprint(chapter.job.deliverable_type, chapter.chapter_number)
    return {
        "secteur": variables.get("SECTEUR", ""),
        "pays": variables.get("PAYS", ""),
        "zone": variables.get("ZONE", ""),
        "projet": variables.get("PROJET", ""),
        "titre_chapitre": chapter.chapter_title,
        "numero_chapitre": chapter.chapter_number,
        "cible_mots": (blueprint.max_words if blueprint else 0) or "non bornée",
        "scenario_reference": _scenario_reference(variables),
        **renvois_du_plan(str(chapter.job.deliverable_type)),
    }


def _scenario_reference(variables: Mapping[str, object]) -> str:
    """Le nom du scénario de référence, INJECTÉ — jamais écrit en dur (cliente, 30/09/2026).

    Le prompt du chapitre 16 disait « scénario central » alors que le dossier
    repose sur le scénario prudent. Le nom vient du brief s'il le porte, sinon
    d'un défaut NEUTRE : jamais « central », qui affirmerait un choix que le
    client n'a pas fait. La relecture reconnaît « de référence », « prudent »,
    « central » et « retenu » comme le prévisionnel (`relecture.valeurs._SCENARIO`).
    """
    nom = str(variables.get("SCENARIO_REFERENCE") or variables.get("SCENARIO") or "").strip()
    return nom or "scénario de référence"


def renvois_du_plan(deliverable_type: str) -> dict[str, str]:
    """`{{ renvoi_<clé> }}` → « chapitre N « Titre » », lus dans le plan du livrable.

    ## Le défaut, mesuré

    Des prompts citaient des numéros de chapitre en dur — « lien avec le statut
    retenu au chapitre 13 », « cohérence avec le chapitre 16 », « chapitres 14
    et 15 » — et le rédacteur, qui ne connaît que les chapitres PRÉCÉDENTS,
    devinait tout renvoi vers l'avant. Business plan ÉCLORE (29/09/2026) :
    des renvois vers des chapitres inexistants (diagnostic, § 3.9). Un numéro
    écrit dans un prompt vieillit au premier chapitre inséré dans le plan, sans
    que rien ne le dise.

    ## La clé, et pourquoi pas le numéro

    La clé est celle du plan, privée de son préfixe : `bp.16.previsionnel_
    financier` donne `renvoi_previsionnel_financier`. Elle dit ce que le
    chapitre TRAITE, et le numéro comme le titre viennent du plan au moment où
    le prompt part (règle 5). Un renvoi vers un chapitre que le livrable n'a
    pas reste une variable inconnue : `interpoler` la laisse visible et
    `generer_chapitre` la journalise — un trou qui se voit, jamais un faux
    numéro.

    La fiche projet n'en reçoit pas : elle n'est pas publiée, et un renvoi
    vers elle enverrait le lecteur chercher un chapitre absent du sommaire.
    """
    from ..blueprints import SectionKind, chapters_for_deliverable  # noqa: PLC0415

    try:
        plan = chapters_for_deliverable(deliverable_type)
    except ValueError:
        return {}
    return {
        "renvoi_" + chapitre.prompt_key.split(".", 2)[-1]:
            f"chapitre {chapitre.number} « {chapitre.title} »"
        for chapitre in plan
        if chapitre.section_kind != SectionKind.OPENING
    }


class PromptChapitre(str):
    """Le prompt complet d'un chapitre, découpé pour le cache.

    ## Pourquoi une chaîne qui se connaît en deux morceaux

    Le prompt d'un chapitre pèse dix à vingt fois le rôle système, et sa plus
    grande part — socle, base concurrents, grille, consigne de livrable,
    brief — est IDENTIQUE pour les dix à vingt-trois chapitres d'un même
    dossier. Elle partait pourtant entière dans le message utilisateur, que
    rien ne met en cache : seuls les blocs système portent `cache_control`
    (`integrations/claude.py`, TTL 1 h). Mesuré sur le dossier réel
    `2490c7cf` : 24 % de lecture cache — le rôle système, rien d'autre.
    Chaque chapitre repayait le socle entier au tarif plein.

    `generer_chapitre` envoie donc `par_job` dans le SYSTÈME, derrière
    `SYSTEM_CACHE_BREAK` : écrit une fois au premier chapitre du dossier,
    relu à un dixième du prix par tous les suivants. `par_chapitre` reste
    dans le message utilisateur, puisqu'il change à chaque appel — sources du
    chapitre, résumés accumulés, instruction, motifs de reprise.

    La chaîne elle-même reste le prompt COMPLET, blocs dans l'ordre : tout
    consommateur existant — tests, script de vérification des demandes de la
    cliente — qui la lit comme un texte y trouve tout ce qu'il y trouvait.
    """

    par_job: str
    par_chapitre: str

    def __new__(cls, par_job: str, par_chapitre: str) -> PromptChapitre:
        complet = par_job + "\n\n" + par_chapitre if par_job else par_chapitre
        instance = super().__new__(cls, complet)
        instance.par_job = par_job
        instance.par_chapitre = par_chapitre
        return instance


def construire_prompt_chapitre(
    chapter: ChapterGeneration,
    *,
    socle: Socle,
    variables: Mapping[str, object],
    document: TypeDocument,
    motifs_precedents: list[str] | None = None,
) -> tuple[PromptChapitre, list[str]]:
    """Prompt utilisateur du chapitre. Retourne (prompt, variables manquantes)."""
    instruction, manquantes = rendre_prompt(
        document.code,
        chapter.chapter_number,
        _valeurs_interpolation(chapter, variables),
    )

    # La consigne propre au livrable — dont la regle STRICTE anti-fourchettes
    # du BP, de l'EC et de la STR — vivait dans `build_system_prompt`, que seul
    # le moteur herite envoie. Sans elle, le gate `_check_fourchettes` (strict
    # hors EM) bloquerait des chapitres auxquels la regle n'a jamais ete dite :
    # le meme trou de transmission que l'objectif de figures, corrige le meme
    # jour (motif Gamma, regle 8). Vide pour l'EM — sa charte la porte deja.
    from ..prompts import _consigne_specifique_livrable  # noqa: PLC0415

    consigne_livrable = _consigne_specifique_livrable(
        str(chapter.job.deliverable_type)
    )

    # PAR_JOB : strictement identique pour tous les chapitres du dossier —
    # le socle est verrouillé, la consigne de livrable est une constante, le
    # brief est figé à l'intake. C'est la condition du cache : un octet qui
    # varie invalide tout le préfixe.
    #
    # Les documents du client y vont aussi : lus une fois au lancement, figés
    # sur le dossier, ils sont identiques d'un chapitre à l'autre.
    from ..documents_client import bloc_documents  # noqa: PLC0415

    documents = bloc_documents(chapter.job)
    # Le catalogue des figures RÉALISABLES, calculé par le moteur qui dessine.
    # Stratégie Zenitek (12/09/2026) : 31 figures demandées, 31 refusées, zéro
    # rendue — le modèle devinait quelles combinaisons le rendu accepterait. Il
    # choisit désormais dans une liste vérifiée d'avance.
    from ..rendu_word.catalogue_figures import bloc_figures_possibles  # noqa: PLC0415

    figures = bloc_figures_possibles(socle)
    # La MÉMOIRE DE L'ÉTUDE (29/09/2026) : faits dérivés calculés par le code,
    # à citer par repère, et décisions à tenir. Constante pour tout le dossier,
    # elle rejoint la partie mise en cache. Rien pour un dossier créé avant sa
    # mise en service (`memoire_active` faux).
    from ..memoire.services import memoire_du_job  # noqa: PLC0415
    from ..regles_juridiques import bloc_des_regles  # noqa: PLC0415
    from ..reserves import brief_sans_reserves  # noqa: PLC0415

    memoire = memoire_du_job(chapter.job)
    par_job = "\n\n".join([
        _bloc_socle(socle),
        *([memoire.bloc_pour_le_redacteur()] if memoire is not None else []),
        *([consigne_livrable] if consigne_livrable else []),
        # Les réserves du porteur (« à confirmer », « à trancher avec
        # l'expert-comptable ») ne partent pas au rédacteur : il les recopiait
        # dans le livrable (GramGold `e24f20dd`, 30/11/2026). Elles vont au
        # fichier de contrôle de la gérante (`generation.reserves`).
        # La date à laquelle le lecteur lira : sans elle, une échéance passée
        # s'écrivait comme une étape à préparer (`REGLES_DE_FOND`, 11/12/2026).
        f"DATE_DU_JOUR : {date_francaise(timezone.localdate())}.",
        "BRIEF_CLIENT :\n" + json.dumps(
            brief_sans_reserves(variables)[0], ensure_ascii=False, sort_keys=True
        ),
        # Les règles fiscales et juridiques vérifiées que CE dossier appelle
        # (forme juridique, secteur) : appliquées, jamais déduites — GramGold
        # `e24f20dd` (30/11/2026), micro-entreprise pour une SASU, ACRE sans
        # salaire, TVA de l'or (`generation.regles_juridiques`).
        *([regles] if (regles := bloc_des_regles(variables)) else []),
        # Le sujet d'une demande n'est pas négociable.
        #
        # Étude de marché à l'export, cliente, 26/10/2026 : « la demande
        # prioritaire du client — les langues et dialectes parlés dans chaque
        # pays — n'est pas traitée ; le FOCUS parle des conditions d'entrée ».
        # Le rédacteur avait traité un sujet VOISIN, qui a l'air d'une réponse
        # et n'en est pas. Cette consigne est dans la partie cachée du prompt :
        # elle coûte une fois par dossier, pas une fois par chapitre.
        (
            "LE SUJET D'UNE DEMANDE DU CLIENT — règle sans exception.\n"
            "Quand le brief demande un sujet NOMMÉ, la réponse porte sur ce "
            "sujet-là et emploie ses mots. Si le client demande les langues "
            "parlées pays par pays, la réponse parle de langues, pays par "
            "pays. Traiter un sujet voisin — les conditions d'entrée à la "
            "place des langues — est la faute la plus coûteuse du livrable : "
            "elle a l'air d'une réponse, et le client ne retrouve pas sa "
            "question. Si les sources ne permettent pas d'aller au bout, dis "
            "ce qu'elles permettent d'en dire, puis ce qui manque exactement "
            "et qui le publie. Ne remplace jamais la question par une autre."
        ),
        # Qui traite quoi : figée avant le premier chapitre, donc constante.
        *([table] if (table := bloc_de_la_repartition(chapter.job.memoire_etude)) else []),
        *([f"{documents}\n\n{CONSIGNE_DOCUMENTS_CHAPITRE}"] if documents else []),
        *([figures] if figures else []),
    ])

    # PAR_CHAPITRE : tout ce qui change d'un appel à l'autre — les sources
    # collectées pour CE chapitre, les résumés qui s'accumulent, l'instruction,
    # les formes déjà employées, le verdict du dernier chapitre, les motifs
    # d'une reprise.
    from ..decisions import bloc_des_decisions  # noqa: PLC0415

    registre = registre_json_as_context(chapter.job)
    blocs = [
        _bloc_sources(chapter.job, chapter.chapter_number),
        _bloc_resumes(chapter.job, chapter.chapter_number),
        *(
            [ecrits]
            if (ecrits := _chiffres_ecrits_sans_arreter(
                chapter.job, chapter.chapter_number,
                memoire.faits if memoire is not None else {},
            ))
            else []
        ),
        *([citees] if (citees := _sources_citees_sans_arreter(chapter)) else []),
        (
            "REGISTRE_CHIFFRES (JSON, source unique — tout chiffre deja "
            "pose dans un chapitre precedent ou fourni par le client. "
            "Reprendre EXACTEMENT la valeur du registre, jamais "
            "l'arrondir ni la recalculer) :\n" + registre
        ),
        f"CHAPITRE À RÉDIGER : {chapter.chapter_number} — {chapter.chapter_title}",
        f"INSTRUCTION DU CHAPITRE :\n{instruction}",
        # Juste après l'instruction : les demandes du client que le plan ne
        # nomme pas, et que CE chapitre doit traiter (`generation.repartition`).
        *(
            [confiees]
            if (confiees := bloc_du_chapitre(
                chapter.job.memoire_etude, chapter.chapter_number,
            ))
            else []
        ),
        *_blocs_du_modele(str(chapter.job.deliverable_type), chapter.chapter_number),
        # Vide hors stratégie et hors chapitres porteurs d'un pilier.
        *(
            [decisions]
            if (decisions := _bloc_decisions(chapter.job, chapter.chapter_number))
            else []
        ),
        # Ce que les chapitres précédents ont TRANCHÉ, et non seulement traité.
        # Le chapitre 7 d'une étude à l'export recommandait la Corée, le Japon
        # et Taïwan ; le chapitre 17 recommandait la Chine en premier
        # (cliente, 26/10/2026). Les résumés passaient déjà, mais rien n'y
        # distinguait une décision close d'une observation.
        *(
            [prises]
            if (prises := bloc_des_decisions(chapter.job, chapter.chapter_number))
            else []
        ),
        # Vide pour tous les chapitres sauf le dernier : un verdict repete
        # vingt-trois fois ne serait plus un verdict.
        *(
            [verdict]
            if (verdict := _bloc_verdict(chapter.job, chapter.chapter_number))
            else []
        ),
        _bloc_visuels(socle, chapter.job, chapter.chapter_number),
        (
            f"RÉSUMÉ : termine par un résumé de {document.resume_mots_min} à "
            f"{document.resume_mots_max} mots. Il sera relu par tous les "
            "chapitres suivants : fais-y figurer les chiffres et les "
            "conclusions qu'ils devront reprendre à l'identique — chaque "
            "chiffre avec la population ou la chose qu'il compte, jamais un "
            "pourcentage seul."
        ),
    ]

    rappel = rappel_des_reperes(memoire) if memoire is not None else ""
    if rappel:
        # Le rappel, EN FIN de consigne, là où le modèle le lit le mieux.
        # Épreuve réelle du 29/09/2026 (`bf98827c`) : la mémoire n'était que
        # dans la partie du dossier, et le modèle a cité 10 repères en 18
        # chapitres, écrivant le reste en clair.
        blocs.append(rappel)

    if motifs_precedents:
        # La même consigne que la chaîne HTML, écrite une seule fois
        # (`meta_discours`). Elle annonçait ici « TENTATIVE PRÉCÉDENTE
        # REFUSÉE » : un rédacteur à qui l'on parle de sa version précédente
        # écrit en fonction d'elle, et le client lisait « la version précédente
        # affirmait que… ». Les motifs, eux, restent donnés à la lettre.
        from ..meta_discours import consigne_de_correction  # noqa: PLC0415

        blocs.append(consigne_de_correction(list(motifs_precedents)))

    return PromptChapitre(par_job, "\n\n".join(blocs)), manquantes


def payload_vers_markdown(payload: ChapitrePayload) -> str:
    """Rendu markdown du chapitre, consommable par la chaîne de rendu actuelle.

    Sert de pont : le lot 3 remplacera ce rendu par un gabarit Word, mais tant
    qu'il n'est pas là, le document doit rester assemblable.
    """
    from .schema import (
        BlocEncadre,
        BlocGraphique,
        BlocGrilleKpi,
        BlocParagraphe,
        BlocSousTitre,
        BlocTableau,  # noqa: PLC0415 — importés seulement pour le pont
    )

    morceaux: list[str] = []
    # Dans l'ORDRE des blocs : le markdown est un pont, il ne doit pas
    # réorganiser ce que le chapitre a composé.
    for bloc in payload.blocs:
        if isinstance(bloc, BlocSousTitre):
            morceaux.append(f"## {bloc.numero} {bloc.intitule}")
        elif isinstance(bloc, BlocParagraphe):
            morceaux.append(bloc.texte.strip())
        elif isinstance(bloc, BlocTableau):
            # Sans cette reprise, le pont vers l'ancienne chaîne perdrait
            # silencieusement la moitié de l'information du chapitre.
            entetes = " | ".join(bloc.tableau.entetes)
            separateur = " | ".join(["---"] * len(bloc.tableau.entetes))
            lignes = "\n".join(
                "| " + " | ".join(ligne) + " |" for ligne in bloc.tableau.lignes
            )
            morceaux.append(f"| {entetes} |\n| {separateur} |\n{lignes}")
            if bloc.tableau.source:
                morceaux.append(f"*{bloc.tableau.source}*")
        elif isinstance(bloc, BlocEncadre):
            lignes = "\n".join(f"- {ligne}" for ligne in bloc.encadre.lignes)
            morceaux.append(f"**{bloc.encadre.intitule}**\n\n{lignes}")
        elif isinstance(bloc, BlocGrilleKpi):
            morceaux.append("\n".join(
                f"**{c.valeur}** — {c.libelle}" + (f" *({c.source})*" if c.source else "")
                for c in bloc.cellules
            ))
        elif isinstance(bloc, BlocGraphique):
            # Marqueur explicite : le rendu résoudra les identifiants en valeurs.
            morceaux.append(
                f"<!-- graphique:{bloc.graphique.type} "
                f"titre=\"{bloc.graphique.titre}\" "
                f"donnees=\"{','.join(bloc.graphique.donnees_ids)}\" -->"
            )
    return "\n\n".join(morceaux)


#: Borne de sortie d'un chapitre structure. **C'est un PLAFOND, pas une
#: depense** : le relever ne coute rien tant que le modele n'ecrit pas
#: davantage. Ce qu'il evite, lui, coute cher.
#:
#: Elle valait 8 192, et aucun appelant ne l'a jamais surchargee : chaque
#: chapitre recevait la meme borne, quelle que soit sa cible editoriale. Or
#: `complete_structured` ne fait QU'UN SEUL appel — pas de boucle de
#: continuation, contrairement a `complete()`. Un chapitre qui demande plus rend
#: donc un appel d'outil tronque, dont l'`input` perd ses derniers champs.
#:
#: Mesure du 08/08/2026, etude de marche `b561c2d6` : le chapitre 19 a echoue
#: SIX fois de suite sur << blocs : champ requis ; resume : champ requis >>,
#: alors que ses voisins consommaient 5 400 a 6 400 jetons — assez pres de la
#: borne pour que le suivant la depasse.
#:
#: 16 000 a tenu jusqu'au 04/11/2026 : au-dela, un appel NON diffuse en flux
#: risquait d'expirer. L'etude de la concurrence `25be2162` (six marches) l'a
#: depassee au chapitre des parts de marche, et le livrable est parti sans
#: lui. `complete_structured` recoit desormais en FLUX au-dessus de
#: `MAX_TOKENS_SANS_FLUX` : le plafond peut monter sans risque d'expiration.
MAX_TOKENS_CHAPITRE = 32000

# `motif_de_troncature` vit désormais dans `integrations.claude`, à côté du
# `stop_reason` qu'il lit : le socle et sa vérification en ont besoin autant
# que ce runner. Importé ci-dessus ; les tests continuent de le prendre ici.


def generer_chapitre(
    *,
    client: Any,
    chapter: ChapterGeneration,
    socle: Socle,
    variables: Mapping[str, object],
    max_tokens: int = MAX_TOKENS_CHAPITRE,
    derniere_tentative: bool | None = None,
) -> tuple[ChapitrePayload, dict[str, int], Arbitrage]:
    """Produit UN chapitre. Lève `ChapitreInvalideError` si le contrat est rompu.

    Ne fait qu'une tentative : la reprise est portée par la tâche Celery, qui
    seule sait temporiser et compter les échecs (§6.2).
    """
    job = chapter.job
    document = type_document(str(job.deliverable_type))

    motifs_precedents = _motifs_stockes(chapter)
    prompt, manquantes = construire_prompt_chapitre(
        chapter,
        socle=socle,
        variables=variables,
        document=document,
        motifs_precedents=motifs_precedents,
    )
    if manquantes:
        _log.warning(
            "Chapitre %s : variables de prompt non résolues %s",
            chapter.chapter_number, manquantes,
        )

    # Le bloc par-job passe dans le SYSTÈME, derrière le point de coupe du
    # cache : `_cacheable_system` en fait un second bloc `cache_control`,
    # écrit au premier chapitre, relu à un dixième du prix par les suivants.
    # Voir `PromptChapitre` pour la mesure qui a motivé ce découpage.
    resultat = client.complete_structured(
        system=(
            _SYSTEME
            + "\n\n"
            + COHERENCE_DES_CHIFFRES
            + "\n\n"
            + SOURCES_ET_TRACABILITE
            + "\n\n"
            + PRIX_ET_MODELE_ECONOMIQUE
            + "\n\n"
            + CHRONOLOGIE_ET_DECISIONS
            + SYSTEM_CACHE_BREAK
            + prompt.par_job
        ),
        prompt=prompt.par_chapitre,
        outil_nom=OUTIL_NOM,
        outil_description=OUTIL_DESCRIPTION,
        schema=schema_outil(),
        max_tokens=max_tokens,
    )
    consommation = {
        "input_tokens": resultat.input_tokens,
        "output_tokens": resultat.output_tokens,
        # Le cache n'atteignait pas la base. `ClaudeResult` le porte depuis le
        # debut ; personne ne le transportait plus loin. Les deux compteurs sont
        # separes a dessein : une ECRITURE coute 25 % de plus qu'un jeton
        # normal, une LECTURE 90 % de moins. Leur somme ne veut rien dire.
        # `getattr` : plusieurs doublures de test rendent leur propre objet de
        # resultat, sans ces champs. Une doublure qui ne simule pas le cache
        # n'en a pas — zero est la lecture juste, pas un silence.
        "cache_write_tokens": getattr(resultat, "cache_creation_input_tokens", 0),
        "cache_read_tokens": getattr(resultat, "cache_read_input_tokens", 0),
    }

    # La reponse a-t-elle ete COUPEE ? `complete_structured` ne fait qu'un seul
    # appel — pas de boucle de continuation, contrairement a `complete()`. Un
    # chapitre qui demande plus que `max_tokens` rend donc un appel d'outil
    # tronque, dont l'`input` perd ses derniers champs.
    #
    # Sans ce controle, la validation accuse le mauvais coupable : elle annonce
    # << blocs : champ requis ; resume : champ requis >>, ce qui envoie chercher
    # un defaut de schema alors que le schema est intact. Mesure du 08/08/2026,
    # etude de marche `b561c2d6`, chapitre 19 : SIX tentatives, six fois ce
    # motif, et le vrai motif — `stop_reason: max_tokens` — etait capture par
    # `StructuredResult` sans que personne ne le lise. Un motif faux coute plus
    # cher qu'un motif absent (regle 2).
    tronquee = motif_de_troncature(resultat.stop_reason, max_tokens)
    if tronquee:
        raise ChapitreInvalideError(tronquee, consommation)

    # La réponse est là : le chapitre passe en VÉRIFICATION, et le client le
    # voit (`ChapterGeneration.etape`, suivi en direct du 29/09/2026).
    ChapterGeneration.objects.filter(pk=chapter.pk).update(etape="verification")

    brut: Any = dict(resultat.payload)
    motifs_memoire: list[str] = []
    signaux_memoire: list[str] = []
    from ..memoire.controle import motif_des_signaux  # noqa: PLC0415
    from ..memoire.services import memoire_du_job  # noqa: PLC0415

    memoire = memoire_du_job(job)
    if memoire is not None:
        brut, motifs_memoire, signaux_memoire = _passer_par_la_memoire(
            brut, memoire, variables, chapter=chapter,
            derniere_tentative=derniere_tentative,
        )

    try:
        payload = ChapitrePayload.model_validate(brut)
    except ValidationError as erreur:
        motifs = [_motif_de_validation(item) for item in erreur.errors()[:12]]
        raise ChapitreInvalideError(motifs, consommation) from erreur

    # Reparer AVANT de juger : un resume trop long est ramene dans sa borne,
    # ce qui atteint exactement le but que la borne poursuit. Le refuser
    # detruirait le chapitre — et l'etude, puisque ce runner ne reessaie pas.
    # Reparer AVANT de juger, suite : la typographie se corrige, elle ne se
    # refuse pas. Une double espace ou une ponctuation collee ferait rejouer un
    # appel a six centimes pour un defaut que trois caracteres corrigent. Le
    # compte part au journal : si l'entrainement de la consigne sert, il baisse.
    retouches = reparer_typographie(payload)
    if retouches:
        _log.info(
            "Chapitre %s : %s retouche(s) typographique(s).",
            chapter.chapter_number, retouches,
        )
    # Le langage simple aussi se répare avant de juger : un sigle d'analyse
    # hors du chapitre qui le pose, du gras Markdown imprimé tel quel (cliente,
    # 29/10/2026). Même journal : si la consigne sert, ce compte baisse.
    simplifications = simplifier_le_langage(
        payload, deliverable_type=str(job.deliverable_type)
    )
    if simplifications:
        _log.info(
            "Chapitre %s : %s simplification(s) de langage.",
            chapter.chapter_number, simplifications,
        )

    mention_resume = raccourcir_le_resume(
        payload, maximum=document.resume_mots_max
    )
    if mention_resume:
        _log.warning(
            "Chapitre %s : %s", chapter.chapter_number, mention_resume
        )

    motifs = valider_chapitre(
        payload,
        numero_attendu=chapter.chapter_number,
        identifiants_socle=frozenset(socle.identifiants_citables),
        resume_mots_min=document.resume_mots_min,
        resume_mots_max=document.resume_mots_max,
        # Le secteur de CETTE étude, pour que le contrôle de secteur étranger
        # vaille sur les QUATRE livrables et pas seulement sur l'étude de
        # marché — la seule que le modèle de forme décrive.
        secteur=socle.secteur,
        # Au dernier essai, un identifiant hors socle fait jeter la DÉCLARATION
        # et non le chapitre : perdre une analyse concurrentielle entière pour
        # une métadonnée est le mauvais prix (business plan `2a8872d0`).
        derniere_tentative=derniere_tentative,
        # Avec la mémoire, dès le premier essai : ses chiffres sont contrôlés
        # par leurs repères (`_passer_par_la_memoire`).
        declarations_hors_socle_retirees=memoire is not None,
    )
    # Les FIGURES sont jugées ici, par le moteur qui dessine — mais une figure
    # impossible ne paie JAMAIS une reprise à elle seule.
    #
    # Première version (12/09/2026) : toute figure impossible faisait refaire
    # le chapitre. Mesuré sur la même stratégie Zenitek, même socle, mêmes
    # documents :
    #
    #     655b0908  avant   4 reprises   4,33 €   10/32 figures dessinées
    #     db0d9508  après  34 reprises   6,51 €   11/18
    #     db228221  après  34 reprises   6,52 €    7/17
    #
    # Huit fois plus de reprises, près de QUATRE euros de tentatives jetées par
    # dossier — et au dernier essai la figure passait quand même, donc on
    # payait pour perdre les mêmes figures. Pire : le budget vidé, la relecture
    # finale s'arrêtait sur « budget du dossier épuisé » sans corriger un seul
    # des défauts réparables qu'elle avait trouvés.
    #
    # Désormais le motif de figure VOYAGE avec une reprise déjà décidée pour
    # une autre raison — il ne coûte alors rien de plus. Seul, il est journalisé
    # et le chapitre est accepté : l'assemblage imprime les données de la figure
    # en tableau, et le lecteur ne perd que la forme.
    motifs_de_figure = _motifs_de_figure(
        payload, socle, derniere_tentative=derniere_tentative
    )
    # Contrôle contre la mémoire : un motif fait reprendre le chapitre (niveau
    # 2, la tentative suivante reçoit la consigne précise). Au dernier essai,
    # `_passer_par_la_memoire` a déjà appliqué le repli et n'en rend aucun : le
    # chapitre est TOUJOURS validé.
    # Relecture du texte (onze classes d'erreurs), même règle : au dernier
    # essai, les constats sont tracés et le chapitre est gardé.
    motifs.extend(_relire_le_chapitre(
        payload, job, chapter, memoire, derniere_tentative=derniere_tentative,
    ))
    # UNE PHRASE REFUSÉE SE CORRIGE, ELLE NE COÛTE PAS LE CHAPITRE.
    #
    # Étude `a9a5b565` (18/12/2026) : les chapitres 5 et 13 sont refusés trois
    # fois — « hors socle » dans une case de tableau, un identifiant entre
    # parenthèses — et finissent en échec. Trois réécritures complètes pour un
    # mot, puis plus de chapitre du tout. Le correcteur retire le passage ; le
    # chapitre retouché repasse TOUS les contrôles de texte avant d'être
    # accepté (règle 3), et s'il en reste un seul, la reprise a lieu comme
    # avant, sur le chapitre d'origine.
    if motifs and not motifs_memoire:
        corrige = _corriger_le_texte(
            payload, motifs, client=client, chapter=chapter, job=job,
            document=document, socle=socle, memoire=memoire, variables=variables,
            derniere_tentative=derniere_tentative, consommation=consommation,
        )
        if corrige is not None:
            payload = corrige
            motifs = []
            motifs_de_figure = _motifs_de_figure(
                payload, socle, derniere_tentative=derniere_tentative
            )
    motifs.extend(motifs_memoire)
    if motifs:
        # Les SIGNAUX de la mémoire (chiffres en clair) voyagent avec une
        # reprise décidée ICI, par un motif de validation ou de mémoire, comme
        # les motifs de figure : ils ne coûtent alors rien de plus. Ils ne
        # suivent pas une reprise pour réponse invalide ou pour conformité,
        # décidée ailleurs. Résumés en UN motif, pour ne pas évincer les autres
        # de la limite de longueur.
        resume_des_signaux = motif_des_signaux(signaux_memoire)
        if resume_des_signaux:
            motifs.append(resume_des_signaux)
        motifs.extend(motifs_de_figure)
        raise ChapitreInvalideError(motifs, consommation)
    if motifs_de_figure:
        _log.info(
            "Chapitre %s : %s figure(s) impossible(s), acceptée(s) sans reprise "
            "— leurs données partiront en tableau. %s",
            payload.chapitre, len(motifs_de_figure),
            " | ".join(motifs_de_figure)[:400],
        )

    arbitrage = _arbitrer_conformite(
        chapter, payload, document, derniere_tentative=derniere_tentative
    )
    if arbitrage.bloque:
        raise ChapitreInvalideError(arbitrage.refus, consommation)

    return payload, consommation, arbitrage


def _corriger_le_texte(
    payload: ChapitrePayload,
    motifs: list[str],
    *,
    client: Any,
    chapter: ChapterGeneration,
    job: Any,
    document: TypeDocument,
    socle: Socle,
    memoire: Any,
    variables: Mapping[str, object],
    derniere_tentative: bool | None,
    consommation: dict[str, int],
) -> ChapitrePayload | None:
    """Le chapitre retouché s'il passe tous les contrôles de texte, sinon `None`.

    Ne lève jamais : une panne du correcteur vaut « rien corrigé », et la
    reprise ordinaire a lieu. Les jetons de l'appel rejoignent ceux de la
    tentative, que le chapitre soit gardé ou non.

    Avec la mémoire, le chapitre retouché repasse AUSSI par elle (règle 3) :
    le chapitre d'origine y est passé avant d'arriver ici, et une retouche peut
    écrire un repère `{{…}}` ou un chiffre qu'elle aurait refusé.
    """
    from ..cost import MARGE_DE_RETOUCHE, budget_restant  # noqa: PLC0415
    from ..retouche import proposer  # noqa: PLC0415

    try:
        if budget_restant(job) < MARGE_DE_RETOUCHE:
            return None
        origine = payload.model_dump(mode="json")
        proposition = proposer(
            origine, _motifs_sans_repere(motifs, memoire),
            numero=chapter.chapter_number, titre=chapter.chapter_title,
            client=client,
        )
        consommation["input_tokens"] += proposition.input_tokens
        consommation["output_tokens"] += proposition.output_tokens
        if proposition.payload is None:
            return None
        retouche: Any = proposition.payload
        if memoire is not None:
            retouche = _repasser_par_la_memoire(
                origine, retouche, memoire, variables, chapter=chapter,
            )
            if retouche is None:
                return None
        corrige = ChapitrePayload.model_validate(retouche)
        reparer_typographie(corrige)
        simplifier_le_langage(corrige, deliverable_type=str(job.deliverable_type))
        raccourcir_le_resume(corrige, maximum=document.resume_mots_max)
        restants = valider_chapitre(
            corrige,
            numero_attendu=chapter.chapter_number,
            identifiants_socle=frozenset(socle.identifiants_citables),
            resume_mots_min=document.resume_mots_min,
            resume_mots_max=document.resume_mots_max,
            secteur=socle.secteur,
            derniere_tentative=derniere_tentative,
            declarations_hors_socle_retirees=memoire is not None,
        )
        restants.extend(_relire_le_chapitre(
            corrige, job, chapter, memoire, derniere_tentative=derniere_tentative,
        ))
    except Exception:  # noqa: BLE001 — la reprise ordinaire prend le relais
        _log.exception(
            "Chapitre %s : correction du texte impossible.", chapter.chapter_number
        )
        return None
    if restants:
        _log.info(
            "Chapitre %s : %s retouche(s), %s motif(s) restant(s) — reprise.",
            chapter.chapter_number, proposition.appliques, len(restants),
        )
        return None
    _log.info(
        "Chapitre %s : %s motif(s) levé(s) par %s retouche(s), sans reprise.",
        chapter.chapter_number, len(motifs), proposition.appliques,
    )
    return corrige


def _motifs_sans_repere(motifs: list[str], memoire: Any) -> list[str]:
    """Les motifs, leurs repères `{{…}}` écrits en valeurs.

    Un motif de relecture dit « cite {{resultat_net_an2}} » au RÉDACTEUR, qui
    écrit des repères que la mémoire remplace ensuite. Le correcteur, lui,
    écrit le texte final : il lui faut la valeur.
    """
    if memoire is None:
        return motifs
    from ..memoire.reperes import remplacer_les_reperes  # noqa: PLC0415

    return [remplacer_les_reperes(motif, memoire.faits).texte for motif in motifs]


def _repasser_par_la_memoire(
    origine: Any,
    retouche: Any,
    memoire: Any,
    variables: Mapping[str, object],
    *,
    chapter: ChapterGeneration,
) -> Any | None:
    """Le chapitre retouché, ses repères remplacés — ou `None` s'il déroge à la mémoire.

    Refusé quand la retouche écrit un repère que la mémoire ne connaît pas, ou
    fait naître un motif de mémoire que le chapitre d'origine ne portait pas.
    Les deux versions sont jugées par le même contrôle, dans le même état :
    repères déjà remplacés (`mesurer les deux côtés au même instrument`).
    """
    from ..blueprints import chapters_for_deliverable  # noqa: PLC0415
    from ..memoire.controle import appliquer_les_reperes, controler_le_chapitre  # noqa: PLC0415

    rendu, _utilises, inconnus = appliquer_les_reperes(retouche, memoire.faits)
    if inconnus:
        return None
    try:
        plan = [bp.number for bp in chapters_for_deliverable(str(chapter.job.deliverable_type))]
    except ValueError:
        plan = []
    nombres = _nombres_du_client(variables)
    avant = set(controler_le_chapitre(origine, memoire, nombres, chapitres_du_plan=plan).motifs)
    apres = controler_le_chapitre(rendu, memoire, nombres, chapitres_du_plan=plan).motifs
    if any(motif not in avant for motif in apres):
        return None
    return rendu


def _nombres_du_client(variables: Mapping[str, object]) -> list[float]:
    """Les nombres que le client a écrits : ils peuvent être cités en clair."""
    from ..memoire.controle import nombres_du_texte  # noqa: PLC0415

    texte = "\n".join(str(v) for v in variables.values() if isinstance(v, str))
    return [valeur for _, valeur, _ in nombres_du_texte(texte)]


#: Au-delà, les constats d'un chapitre sont résumés : ils accompagnent une
#: reprise, ils ne doivent pas évincer les autres motifs de la limite.
MAX_CONSTATS_DE_RELECTURE = 8


def _relire_le_chapitre(
    payload: Any,
    job: Any,
    chapter: ChapterGeneration,
    memoire: Any,
    *,
    derniere_tentative: bool | None,
) -> list[str]:
    """La relecture du texte (`generation.relecture`) sur le chapitre tel qu'il sera lu.

    Business plan ÉCLORE `28a257bf` (30/09/2026) : onze classes d'erreurs
    passaient le contrôle — périodes, formules, tableaux qui ne bouclent pas,
    comptages, fuites internes… Chacune a son contrôle en code. Un constat
    GRAVE fait reprendre le chapitre avec sa consigne précise ; au dernier
    essai (ou quand il n'y en aura pas d'autre), le chapitre est gardé et le
    constat part dans la trace du dossier : l'étude ne s'arrête jamais.

    Une panne de la relecture ne coûte qu'un contrôle, jamais un chapitre.
    """
    if not isinstance(job, GenerationJob):
        return []
    try:
        from ..memoire.services import memoire_de_relecture  # noqa: PLC0415
        from ..relecture import Reference, document_du_chapitre, relire  # noqa: PLC0415

        reference = Reference(
            memoire=memoire if memoire is not None else memoire_de_relecture(job),
            livrable=str(job.deliverable_type),
        )
        constats = relire(document_du_chapitre(payload), reference)
    except Exception:  # noqa: BLE001 — la relecture ne tue jamais un chapitre
        _log.exception("Relecture du chapitre %s impossible.", chapter.chapter_number)
        return []
    graves = [c for c in constats if c.grave]
    dernier = derniere_tentative is not False
    if constats:
        trace = dict(job.memoire_etude or {})
        relecture = dict(trace.get("relecture") or {})
        relecture[str(chapter.chapter_number)] = {
            "graves": [c.motif() for c in graves],
            "signaux": [c.motif() for c in constats if not c.grave],
            "garde_au_dernier_essai": dernier and bool(graves),
        }
        trace["relecture"] = relecture
        try:
            type(job).objects.filter(pk=job.pk).update(memoire_etude=trace)
        except Exception:  # noqa: BLE001 — la trace ne tue jamais un chapitre
            _log.exception("Trace de relecture du chapitre %s impossible.", chapter.chapter_number)
        job.memoire_etude = trace
    if dernier or not graves:
        return []
    motifs = [c.motif() for c in graves[:MAX_CONSTATS_DE_RELECTURE]]
    if memoire is None and reference.memoire is not None:
        # Le rédacteur de ce dossier n'a pas la mémoire : un `{{repère}}` dans
        # sa consigne serait recopié tel quel, ou puni comme repère inconnu
        # (revue du 30/09/2026). Il reçoit la valeur.
        try:
            from ..memoire.reperes import remplacer_les_reperes  # noqa: PLC0415

            faits = reference.memoire.faits
            motifs = [remplacer_les_reperes(m, faits).texte for m in motifs]
        except Exception:  # noqa: BLE001 — la relecture ne tue jamais un chapitre
            _log.exception("Repères des motifs du chapitre %s impossibles.", chapter.chapter_number)
    if len(graves) > MAX_CONSTATS_DE_RELECTURE:
        motifs.append(
            f"[relecture] et {len(graves) - MAX_CONSTATS_DE_RELECTURE} autre(s) erreur(s) "
            "de la même nature : relis chaque chiffre contre la mémoire."
        )
    return motifs


def rappel_des_reperes(memoire: Any) -> str:
    """Le rappel de fin de consigne, avec des exemples pris dans CETTE mémoire.

    Un exemple absent de la mémoire serait recopié par le modèle, puis puni
    comme repère inconnu : une étude de marché n'a pas de résultat net, et
    `{{resultat_net_mensuel_an3}}` n'y existe pas.
    """
    identifiants = list(memoire.faits)
    if not identifiants:
        # Une mémoire sans fait n'a aucun repère à citer : rappeler d'en citer
        # pousserait à en inventer.
        return ""
    exemples = [i for i in identifiants if i.startswith("ca_previsionnel_an")][:1]
    exemples += [i for i in identifiants if "_mensuel_an" in i][:1]
    if not exemples:
        exemples = identifiants[:2]
    par_exemple = (
        ", par exemple " + " ou ".join("{{" + i + "}}" for i in exemples) if exemples else ""
    )
    series = "Une série n'en remplace jamais une autre"
    if {"resultat_net_an1", "caf_an1"} <= set(identifiants):
        series += " (le résultat net n'est pas la CAF)"
    return (
        "CHIFFRES — RAPPEL : écris chaque chiffre du projet par son repère de la "
        f"MÉMOIRE DE L'ÉTUDE{par_exemple} ; le rendu posera la valeur exacte. Tu peux "
        "citer en clair une réponse du client telle qu'il l'a écrite. Tout autre "
        "chiffre (écart, part, moyenne, total) : prends le repère de la mémoire, "
        "ne le calcule pas. Si le repère voulu n'est pas dans la liste, n'écris pas "
        f"ce chiffre : n'invente jamais un identifiant. {series}. `donnees_utilisees` "
        "ne liste que des identifiants du socle : jamais une décision ni un repère "
        "calculé de la mémoire."
    )


def _passer_par_la_memoire(
    brut: Any,
    memoire: Any,
    variables: Mapping[str, object],
    *,
    chapter: ChapterGeneration,
    derniere_tentative: bool | None,
) -> tuple[Any, list[str], list[str]]:
    """Contrôle un chapitre contre la mémoire, puis écrit ses repères en valeurs.

    Rend le chapitre prêt à valider, les motifs qui doivent le faire reprendre,
    et les signaux (chiffres en clair) qui ne le font pas reprendre à eux
    seuls mais accompagnent une reprise décidée. Au dernier essai (ou quand il
    n'y aura pas d'autre essai), le repli s'applique — la phrase au repère
    inconnu est retirée — et aucun motif n'est rendu : l'étude ne s'arrête
    jamais sur un chapitre (engagement du 29/09/2026). Ce qui reste est tracé
    dans la mémoire du dossier, pour le rapport interne.
    """
    from ..blueprints import chapters_for_deliverable  # noqa: PLC0415
    from ..memoire.controle import (  # noqa: PLC0415
        appliquer_les_reperes,
        controler_le_chapitre,
        replis_de_derniere_tentative,
    )
    from ..memoire.questionnaire import questions_utilisees  # noqa: PLC0415

    try:
        plan = [bp.number for bp in chapters_for_deliverable(str(chapter.job.deliverable_type))]
    except ValueError:
        plan = []
    controle = controler_le_chapitre(
        brut, memoire, _nombres_du_client(variables), chapitres_du_plan=plan,
    )
    dernier = derniere_tentative is not False
    if dernier:
        brut = replis_de_derniere_tentative(brut, memoire.faits)
    rendu, utilises, inconnus = appliquer_les_reperes(brut, memoire.faits)

    trace = dict(chapter.job.memoire_etude or {})
    chapitres = dict(trace.get("chapitres") or {})
    chapitres[str(chapter.chapter_number)] = {
        "titre": chapter.chapter_title,
        "reperes": sorted(set(utilises)),
        "verifie": controle.verifie,
        "motifs": controle.motifs,
        "signaux": controle.signaux,
        "replie": dernier and bool(controle.motifs),
        # Les questions du client que ce chapitre exploite (mesure, pour le
        # rapport interne : une réponse qu'aucun chapitre n'exploite s'y voit).
        "questions": questions_utilisees(variables, str(rendu)),
    }
    trace["chapitres"] = chapitres
    type(chapter.job).objects.filter(pk=chapter.job.pk).update(memoire_etude=trace)
    chapter.job.memoire_etude = trace

    if dernier:
        if controle.motifs:
            _log.warning(
                "Chapitre %s : validé au dernier essai malgré %s motif(s) de mémoire — %s",
                chapter.chapter_number, len(controle.motifs), " | ".join(controle.motifs)[:400],
            )
        return rendu, [], []
    return rendu, list(controle.motifs), list(controle.signaux)


def _motifs_de_figure(
    payload: ChapitrePayload,
    socle: Socle,
    *,
    derniere_tentative: bool | None = None,
) -> list[str]:
    """Ce qui empêcherait une figure demandée d'être DESSINÉE.

    Jugé par le moteur de rendu lui-même (`resoudre`), jamais par une seconde
    description de ses règles : deux descriptions divergent, et c'est la
    seconde qui ment (règle 5).

    À la DERNIÈRE tentative, on n'échoue plus : le chapitre est écrit, son
    texte est bon, et le perdre pour une figure coûterait plus qu'il ne
    rapporte. L'assemblage imprimera alors les données en tableau. Le motif
    part quand même au journal : ce qui ne va pas ne se tait pas (règle 1).
    """
    from ..rendu_word.donnees_graphiques import resoudre  # noqa: PLC0415
    from ..rendu_word.specification_figures import controler_la_figure  # noqa: PLC0415

    motifs: list[str] = []
    for bloc in payload.blocs:
        graphique = getattr(bloc, "graphique", None)
        if graphique is None:
            continue
        resolution = resoudre(
            socle, str(graphique.type), list(graphique.donnees_ids)
        )
        if resolution.retenu:
            # Le TITRE aussi, par le même contrôle que l'assemblage (règle 5) :
            # « Structure du chiffre d'affaires par univers » sur un seul
            # chiffre d'affaires se dessinait, et partait donc sans un mot au
            # modèle (business plan ÉCLORE `28a257bf`, 30/09/2026). Une figure
            # que le contrôle re-dérive sous une autre forme ne reproche rien :
            # c'est une conversion, comme celles des résolveurs.
            controle = controler_la_figure(
                socle, resolution,
                identifiants=list(graphique.donnees_ids),
                titre=graphique.titre,
                legende=graphique.commentaire,
            )
            if not controle.resolution.retenu:
                # Le conseil suit la règle en cause : un libellé tronqué ne se
                # corrige pas en réécrivant le titre (revue du 30/09/2026).
                conseil = (
                    "Fais correspondre le titre aux données"
                    if controle.titre_en_cause
                    else "Choisis des données qui tiennent ces règles"
                )
                motifs.append(
                    f"figure « {graphique.titre} » : {controle.motif}. {conseil}, "
                    "ou remplace la figure par un tableau."
                )
            continue
        motifs.append(
            f"figure « {graphique.titre} » impossible à dessiner : "
            f"{resolution.motif}. Choisis une combinaison de la liste des "
            "figures réalisables, ou remplace la figure par un tableau."
        )
    if derniere_tentative and motifs:
        _log.warning(
            "Chapitre %s : %s figure(s) impossible(s) acceptée(s) au dernier "
            "essai, leurs données partiront en tableau — %s",
            payload.chapitre, len(motifs), " | ".join(motifs)[:400],
        )
        return []
    return motifs


def _arbitrer_conformite(
    chapter: ChapterGeneration,
    payload: ChapitrePayload,
    document: TypeDocument,
    *,
    derniere_tentative: bool | None = None,
) -> Arbitrage:
    """Passe de conformité au modèle, branchée sur la boucle de reprise.

    Elle ne remplace pas `valider_chapitre` : celle-ci juge le CONTRAT (un
    chapitre bien formé), celle-ci juge la FORME (le chapitre attendu). Un
    chapitre peut satisfaire le contrat et ne rien avoir du chapitre 09.

    Le compte des tentatives est lu sur le chapitre, pas passé en argument :
    c'est la seule valeur que la tâche Celery et cette fonction partagent
    réellement. Sur la dernière, les écarts de forme sont acceptés — voir
    `Arbitrage` pour ce que coûterait l'inverse.
    """
    from ..modele.chargement import ModeleIntrouvableError, modele_couvre  # noqa: PLC0415
    from ..modele.conformite import verifier_chapitre  # noqa: PLC0415

    if not modele_couvre(str(chapter.job.deliverable_type)):
        return Arbitrage(non_controle="type de livrable non décrit par le modèle")

    socle_ids: frozenset[str] = frozenset()
    from ..socle.services import socle_verrouille  # noqa: PLC0415

    socle_du_job = socle_verrouille(chapter.job)
    if socle_du_job is not None:
        socle_ids = frozenset(socle_du_job.identifiants_citables)

    try:
        rapport = verifier_chapitre(payload, identifiants_socle=socle_ids)
    except ModeleIntrouvableError as erreur:
        # Sans modèle il n'y a rien à comparer. On ne laisse pas passer en
        # silence — mais on ne bloque pas non plus une étude entière sur un
        # fichier manquant côté serveur : on le nomme (règle 1).
        _log.error("Conformité chapitre %s : %s", chapter.chapter_number, erreur)
        return Arbitrage(non_controle=f"modèle indisponible : {erreur}")

    # QUI SAIT s'il y aura une autre tentative ? L'appelant, et lui seul.
    #
    # Cette valeur était déduite de `chapter.retry_count`, un compteur que
    # **seule** la tâche Celery par chapitre incrémente. Or le chemin qui tourne
    # réellement est le runner synchrone, qui appelle `produire_chapitre` UNE
    # fois et propage l'exception : `retry_count` y reste à zéro, `derniere`
    # y est donc toujours faux, et l'étage « accepter puis consigner » n'était
    # jamais atteint.
    #
    # Conséquence mesurée sur la première génération réelle : l'étude est morte
    # au chapitre 1 sur un écart de volume de 20 %, après 0,0574 € — un écart
    # de dosage, sur un chapitre parfaitement lisible. Exactement ce que la
    # docstring d'`Arbitrage` disait vouloir éviter, et exactement ce que la
    # règle 9 décrit : le contrôle et sa réparation jugeaient sur la même
    # évidence, et la doublure produisait des chapitres conformes — la branche
    # de refus n'a donc jamais tourné avant le premier vrai dossier (règle 7).
    if derniere_tentative is None:
        derniere = chapter.retry_count + 1 >= document.tentatives_max
    else:
        derniere = derniere_tentative
    arbitrage = arbitrer(rapport, derniere_tentative=derniere)

    if arbitrage.acceptes:
        _log.warning(
            "Chapitre %s accepté avec %s écart(s) de forme après %s tentatives : %s",
            chapter.chapter_number, len(arbitrage.acceptes),
            chapter.retry_count + 1, " ; ".join(arbitrage.acceptes),
        )
    return arbitrage


_PREFIXE_MOTIFS = "[contrat] "


def _motifs_stockes(chapter: ChapterGeneration) -> list[str] | None:
    """Motifs du refus précédent, relus depuis `error_message`.

    On ne redemande pas « fais mieux » : on redonne la liste exacte de ce qui
    a été refusé, comme pour le socle.
    """
    if not chapter.error_message.startswith(_PREFIXE_MOTIFS):
        return None
    reste = chapter.error_message[len(_PREFIXE_MOTIFS):]
    return [motif for motif in reste.split(" ; ") if motif] or None


def formater_motifs(motifs: list[str]) -> str:
    """Les motifs, ENTIERS : ils sont relus tels quels comme consigne.

    La chaîne était coupée à 2 000 caractères. C'est par ici que passe la
    consigne de la relecture finale (`regenerer_chapitre`) : une note de
    relecteur de 3 000 caractères perdait ses derniers points — ceux des
    derniers chapitres du bloc — et le relecteur les retrouvait « encore
    présents » à la passe suivante (`bc694571`, 30/10/2026). `error_message`
    est un champ texte sans borne.
    """
    return _PREFIXE_MOTIFS + " ; ".join(motifs)

"""Rendu d'un livrable à partir d'un fichier JSON d'étude.

Le générateur ne fait qu'appeler les composants dans l'ordre décrit par le
JSON. Aucune logique éditoriale ici : un bloc porte son type et ses données.

Types de blocs : `bandeau`, `bandeau_annexe`, `sous_titre`, `paragraphe`,
`encadre`, `tableau`, `graphique`, `renvoi`, `kpi`, `liste`, `quadrants`,
`repartition`, `saut`.

Une étude porte ses `chapitres` NUMÉROTÉS et, à part, ses `annexes` : une
annexe n'a pas de numéro et ne compte pas parmi les chapitres (décision D9 du
29/09/2026).
"""
from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from docx.document import Document as DocumentWord

from . import composants, graphiques
from .assemblage import MENTION_PAR_DEFAUT
from .gabarit import charger_gabarit
from .logo import charger_logo
from .palette import Palette, construire_palette
from .texte import nom_court, ressemble_a_un_nom


class BlocInconnuError(ValueError):
    """Le JSON déclare un type de bloc que le moteur ne sait pas rendre."""


def pour_le_client(chapitre: dict[str, Any]) -> bool:
    """Ce chapitre part-il chez le client ?

    Le chapitre 0 est la FICHE PROJET : la carte d'identité interne de la
    commande — reformulation du brief, questions implicites, budget, points
    sensibles, contraintes. Le manuel en fait « la mémoire de l'étude », relue
    par l'analyste avant chaque bloc, et son contrôle final exige que « les
    contrôles internes soient retirés du livrable client ».

    Elle était exclue du SOMMAIRE — `if chapitre["numero"] > 0` — et rendue
    dans le CORPS, la boucle suivante ne filtrant rien. L'étude s'ouvrait donc
    sur une section que sa propre table des matières ignore : l'asymétrie
    montre l'oubli, personne ne choisit d'imprimer un chapitre invisible au
    sommaire.

    Exporté et appelé aux deux endroits : deux filtres pour une même question
    finissent par diverger, et c'est cette divergence-là qui a produit le
    défaut (règle 5). `verification/services._chapitres_attendus` applique la
    même règle sur le blueprint, faute de quoi le contrôle d'intégrité
    réclamerait un chapitre qu'on vient de ne plus écrire (règle 3).
    """
    return int(chapitre["numero"]) > 0


#: Ce qu'un sommaire écrit à la place d'un chapitre qui n'a pas été produit.
#:
#: Formulé pour le LECTEUR, pas pour l'exploitation : il n'a pas à connaître le
#: plafond de dépense d'un dossier, il a à savoir que ce chapitre n'est pas là.
MENTION_CHAPITRE_ABSENT = "Chapitre non produit dans cette version"


#: Ce que le sommaire écrit devant le titre d'une annexe, à la place d'un
#: numéro de chapitre.
PREFIXE_ANNEXE = "Annexe — "


def entrees_du_sommaire(
    chapitres: Sequence[dict[str, Any]],
    annexes: Sequence[dict[str, Any]] = (),
) -> list[tuple[str, str, str]]:
    """Les entrées du sommaire — Y COMPRIS les chapitres qui manquent.

    ## Le défaut, mesuré

    Business plan `256e63d8`, 17/08/2026. Le dossier s'arrête à 21 chapitres
    sur 22 : le plafond de dépense est atteint avant le dernier. Le sommaire
    livré à la cliente écrit alors :

        | 01 | Résumé exécutif |
        | 03 | Genèse du projet |

    Le chapitre 02 ne manque pas : il n'existe pas. Aucune ligne, aucune
    mention, nulle part dans le document. La cliente l'a vu — « il manque le
    chapitre 02 dans le sommaire, c'est le premier défaut de forme évident » —
    et a dû deviner elle-même la cause.

    ## Pourquoi le trou doit se VOIR

    Le dépôt a déjà tranché ce principe pour la génération : un dossier qui
    coince « livre le reste avec un trou nommé », plutôt que de tout perdre.
    Le rendu n'avait jamais appris la seconde moitié de la phrase — il livrait
    le reste, sans nommer le trou.

    Un document qui saute un numéro sans le dire laisse son lecteur devant
    deux hypothèses, dont l'une est bien pire que la vérité : soit un chapitre
    manque, soit la numérotation est fausse — et alors c'est tout le document
    qui devient suspect. C'est la règle 1 appliquée au sommaire : se taire
    n'est pas une option.

    ## Comment le trou est reconnu

    Par la numérotation elle-même, sans rien consulter d'autre. Les numéros
    produits vont de 1 à N ; tout entier absent de cet intervalle est un
    chapitre qui n'a pas été écrit. Le chapitre 0 — la fiche projet interne —
    est déjà écarté en amont par `pour_le_client`, et l'intervalle commence au
    premier numéro réellement présent : un document qui démarre au chapitre 1
    ne se voit pas reprocher un chapitre 0.

    ## Les annexes : au sommaire, sans numéro

    Décision D9 du 29/09/2026. L'annexe des chiffres fermait la liste sous le
    numéro 22 d'un business plan qui annonce 21 chapitres. Elle reste au
    sommaire — le lecteur doit la trouver —, mais sans numéro, après les
    chapitres, et elle n'entre pas dans l'intervalle qui repère les trous.
    """
    numeros = sorted(int(c["numero"]) for c in chapitres)
    titres = {int(c["numero"]): c["titre"] for c in chapitres}
    entrees = [
        (f"{numero:02d}", titres.get(numero, MENTION_CHAPITRE_ABSENT), "")
        for numero in (range(numeros[0], numeros[-1] + 1) if numeros else ())
    ]
    entrees.extend(("", f"{PREFIXE_ANNEXE}{annexe['titre']}", "") for annexe in annexes)
    return entrees


def substituer_reperes(gabarit: str, valeurs: dict[str, str]) -> str:
    """Substitue les repères, et fait disparaître les séparateurs orphelins.

    L'en-tête du gabarit vaut `{{ client }}  /  {{ titre_document }}`. Quand le
    client ne remplit pas `NOM_ENTREPRISE` — le champ est optionnel et
    `extract_branding` rend alors `""` — la substitution naïve laissait
    « ` /  Étude de marché` » **sur chacune des soixante-dix pages**. Mesuré sur
    le dossier réel `b561c2d6`.

    Le repli qui aurait dû l'éviter, `marque.get("nom", "—")`, n'a jamais servi :
    la clé EXISTE, avec une valeur vide, et `dict.get` ne regarde que l'absence.
    Un défaut de la classe « valeur par défaut qui ne se déclenche jamais ».

    La correction vise la CLASSE (règle 4) : tout repère vide emporte le
    séparateur qui le borde, quel que soit le repère et de quel côté. Elle ne
    touche RIEN quand la valeur est renseignée — un titre contenant lui-même une
    barre oblique (« Étude B2B/B2C ») traverse intact, ce que vérifie la
    contre-épreuve de `test_l_entete_ne_garde_pas_de_separateur_orphelin`.
    """
    texte = gabarit
    for repere, valeur in valeurs.items():
        if valeur:
            continue
        echappe = re.escape(repere)
        texte = re.sub(rf"{echappe}\s*/\s*", "", texte)
        texte = re.sub(rf"\s*/\s*{echappe}", "", texte)
        texte = texte.replace(repere, "")
    for repere, valeur in valeurs.items():
        texte = texte.replace(repere, valeur)
    return texte.strip()


def nom_d_entete(etude: dict[str, Any], marque: dict[str, Any]) -> str:
    """Le nom imprimé dans l'en-tête courant — sur UNE ligne, à chaque page.

    ## Le défaut, mesuré

    29/09/2026, business plan ÉCLORE : l'en-tête recopiait toute la raison
    sociale saisie dans « Ma marque », « ÉCLORE (nom de projet provisoire),
    avec pour signature « Expériences bien-être… » », sur 105 pages. L'en-tête
    passait sur deux lignes et mangeait le haut de chaque page.

    ## La règle

    Le nom du PROJET d'abord (`PROJET`, « Nom du projet ou de l'entreprise »,
    posé par `services.produire_docx`) : c'est le client final, celui que
    l'en-tête nomme. Mais seulement s'il est un NOM (`ressemble_a_un_nom`) :
    le formulaire Tally range dans `PROJET` la DESCRIPTION du projet, et
    « Salon de coiffure mixte, situé à Lyon… » donnait l'en-tête « Salon de
    coiffure mixte » (revue du 29/09/2026). À défaut, la raison sociale de la
    marque — un nom par définition —, par sa tête (`nom_court`).
    """
    projet = str(etude.get("projet", "") or "")
    if ressemble_a_un_nom(projet):
        return nom_court(projet)
    return nom_court(str(marque.get("nom", "") or ""))


def auteur_du_document(etude: dict[str, Any], marque: dict[str, Any]) -> str:
    """L'auteur que Word et le PDF affichent dans leurs propriétés.

    Il valait la raison sociale entière (29/09/2026, business plan ÉCLORE :
    la phrase « ÉCLORE (nom de projet provisoire), avec pour signature… » en
    auteur du PDF). Un business plan est présenté par son PORTEUR : son nom
    (`PORTEUR_PROJET`, ou `NOM_PORTEUR` pour l'ancien formulaire) l'emporte ; à
    défaut, le nom court de la marque. Rien n'est inventé : sans l'un ni
    l'autre, l'auteur reste vide.
    """
    porteur = nom_court(str(etude.get("porteur", "") or ""))
    return porteur or nom_court(str(marque.get("nom", "") or ""))


def _remplacer_reperes(document: DocumentWord, valeurs: dict[str, str]) -> None:
    for section in document.sections:
        for zone in (section.header, section.footer):
            for paragraphe in zone.paragraphs:
                for run in paragraphe.runs:
                    if any(repere in run.text for repere in valeurs):
                        run.text = substituer_reperes(run.text, valeurs)


def _rendre_bloc(
    document: DocumentWord, palette: Palette, bloc: dict[str, Any]
) -> None:
    type_bloc = bloc.get("type", "")

    if type_bloc == "bandeau":
        composants.bandeau_chapitre(
            document, palette, int(bloc["numero"]), bloc["titre"],
            bloc.get("accroche", ""),
        )
    elif type_bloc == "bandeau_annexe":
        composants.bandeau_annexe(
            document, palette, bloc["titre"], bloc.get("accroche", ""),
        )
    elif type_bloc == "sous_titre":
        composants.sous_titre(document, palette, bloc["texte"])
    elif type_bloc == "paragraphe":
        composants.paragraphe(document, palette, bloc["texte"])
    elif type_bloc == "encadre":
        composants.encadre(
            document, palette, bloc["libelle"], bloc["lignes"],
            verdict=bool(bloc.get("verdict", False)),
        )
    elif type_bloc == "tableau":
        composants.tableau(
            document, palette, bloc["entetes"], bloc["lignes"],
            bloc.get("source", ""), titre=bloc.get("titre", ""),
        )
    elif type_bloc == "kpi":
        composants.grille_chiffres(
            document, palette, [tuple(item) for item in bloc["chiffres"]]
        )
    elif type_bloc == "liste":
        composants.liste(document, palette, bloc["elements"])
    elif type_bloc == "quadrants":
        composants.matrice_quadrants(
            document, palette,
            [(case["intitule"], case["lignes"]) for case in bloc["cases"]],
        )
    elif type_bloc == "repartition":
        composants.barre_repartition(
            document, palette,
            [(part["libelle"], float(part["valeur"])) for part in bloc["parts"]],
            bloc.get("source", ""),
        )
    elif type_bloc == "graphique":
        # Le titre est dessiné DANS l'image, comme dans le document validé : la
        # figure reste lisible seule, une fois sortie du document. Il n'est donc
        # plus passé au composant, qui en faisait un paragraphe au-dessus — deux
        # titres pour une même figure.
        png = graphiques.rendre(
            palette, bloc["graphique"], bloc["donnees"], titre=bloc.get("titre", "")
        )
        composants.graphique(document, palette, png, "", bloc.get("source", ""))
    elif type_bloc == "canvas":
        # Le canvas d'Osterwalder dans sa disposition d'origine — demande de la
        # cliente du 13/08/2026, modèle AFE à l'appui. Neuf lignes empilées
        # donnaient une liste ; la carte, elle, se lit d'un coup d'œil.
        composants.business_model_canvas(
            document, palette, bloc["canvas"], bloc.get("source", ""),
        )
    elif type_bloc == "renvoi":
        # La ligne qui tient la place d'une figure déjà posée plus haut
        # (`assemblage._renvoi`) : la prose qui l'annonce trouve à qui parler.
        composants.legende(document, palette, bloc["texte"])
    elif type_bloc == "portrait":
        # La photo du porteur, chargée par `generation.portrait` : les octets
        # voyagent comme ceux du logo (`etude["logo"]`).
        composants.portrait(document, palette, bloc["octets"])
    elif type_bloc == "saut":
        composants.saut_de_page(document)
    else:
        msg = f"Type de bloc inconnu : {type_bloc!r}."
        raise BlocInconnuError(msg)


#: Intitulé de l'encadré de clôture. Neutre : il annonce une suite d'analyse,
#: pas une offre.
INTITULE_RECOMMANDATION = "Pour aller plus loin"

#: Recommandation de clôture, demandée par la cliente le 09/08/2026 : « à la
#: toute fin de l'étude, après la conclusion, un petit encadré standard, discret
#: et non commercial ».
#:
#: `{marque}` est remplacé par le nom de L'ABONNÉ, jamais par celui de la
#: plateforme. Le document est remis en marque blanche : c'est l'abonné qui le
#: signe et qui vend la suite. Nommer la plateforme ici lui ferait recommander
#: son propre fournisseur à son client.
#: Ce que chaque livrable recommande d'aller chercher ENSUITE.
#:
#: Une seule ligne suffisait tant qu'on ne pensait qu'à l'étude de marché. Elle
#: aurait recommandé une étude de la concurrence **à la fin d'une étude de la
#: concurrence** — le genre de détail qui fait perdre en une phrase la crédibilité
#: que trente pages ont construite.
#:
#: `{marque}` est remplacé par le nom de L'ABONNÉ, jamais par celui de la
#: plateforme : le document est remis en marque blanche, c'est l'abonné qui le
#: signe et qui vend la suite.
RECOMMANDATION_PAR_LIVRABLE: dict[str, tuple[str, ...]] = {
    "market_study": (
        "Pour compléter cette étude de marché et approfondir le positionnement "
        "du projet face aux acteurs déjà présents, la réalisation d'une étude "
        "de la concurrence en parallèle est recommandée.",
        "Une étude de la concurrence personnalisée et réalisée sur mesure est "
        "disponible auprès de {marque}.",
    ),
    # L'ÉTUDE DE CONCURRENCE N'EN A PLUS, ET C'EST DÉLIBÉRÉ.
    #
    # Retour cliente du 22/09/2026 (lot 85) : « suppression du bloc "business
    # plan disponible auprès d'ÉCLORE" ». L'EC est un livrable autonome qui se
    # suffit à lui-même — y ajouter un CTA commercial nuit à la neutralité
    # attendue d'une analyse concurrentielle.
    # LE BUSINESS PLAN N'EN A PAS, ET C'EST DÉLIBÉRÉ.
    #
    # Retour cliente du 12/08/2026 : « un CTA commercial automatique, qui peut
    # être présent sur les autres livrables mais pas sur le business plan (car
    # présenté à une banque comme si vous l'aviez écrit) ».
    #
    # Les trois autres livrables se lisent en interne : leur destinataire est
    # le dirigeant qui les a commandés, et lui proposer la suite est un service.
    # Un business plan, lui, part chez un banquier ou un investisseur. Une
    # dernière page qui vend une prestation y détruit ce que le document
    # construit : elle dit au lecteur que le plan qu'il évalue a été acheté, et
    # que son auteur n'est pas celui qui le présente.
    #
    # `_recommandation_finale` n'écrit rien pour un livrable absent de cette
    # table — l'omission est le mécanisme, il n'y a pas d'exception à coder.
    "business_strategy": (
        "Pour mesurer l'écart entre cette stratégie et les acteurs déjà en "
        "place, une étude de la concurrence en donne les repères.",
        "Une étude de la concurrence personnalisée et réalisée sur mesure est "
        "disponible auprès de {marque}.",
    ),
}


def _recommandation_finale(
    document: DocumentWord,
    palette: Palette,
    marque: dict[str, Any],
    livrable: str = "market_study",
) -> None:
    """Un encadré de clôture, UNE seule fois, à la toute fin de l'étude.

    ## Pourquoi le rendu et non le modèle de langage

    Demandé « uniquement à la fin, et pas répété dans les chapitres ». Confié au
    modèle, cette consigne serait tenue vingt-trois fois sur vingt-trois — ou
    zéro. Ce projet l'a déjà mesuré sur les budgets de mots : une consigne sans
    contrainte physique est un vœu. Ici, le rendu le pose une fois, à un endroit
    qui ne dépend de personne.

    ## Pourquoi il disparaît si l'abonné n'a pas de nom

    La phrase recommande d'aller voir QUELQU'UN. Sans nom, elle recommanderait
    d'aller nulle part — et écrire le nom de la plateforme à la place ferait
    signer au client de l'abonné une publicité pour le fournisseur de son
    fournisseur. Le document est remis en marque blanche : mieux vaut pas
    d'encadré qu'un encadré qui nomme la mauvaise personne.
    """
    nom = str(marque.get("nom", "")).strip()
    lignes = RECOMMANDATION_PAR_LIVRABLE.get(livrable)
    if not nom or not lignes:
        # Pas de nom, ou livrable dont on n'a pas décidé la suite : on n'écrit
        # rien. Une recommandation qui ne mène nulle part vaut moins que son
        # absence.
        return
    composants.encadre(
        document,
        palette,
        INTITULE_RECOMMANDATION,
        [ligne.format(marque=nom) for ligne in lignes],
    )


def rendre_etude(etude: dict[str, Any], destination: Path) -> Path:
    """Produit le `.docx` complet d'une étude décrite en JSON."""
    marque = etude.get("marque", {})
    palette = construire_palette(
        primaire=marque.get("couleur_principale", ""),
        secondaire=marque.get("couleur_secondaire", ""),
        fond_clair=marque.get("couleur_fond", ""),
    )

    document = charger_gabarit()
    _remplacer_reperes(
        document,
        {
            # Pas de repli « — » : il n'a jamais pu se declencher, la cle etant
            # toujours posee par `marque_du_job`, et il aurait imprime un tiret
            # a la place du nom. Un nom vide efface desormais son separateur.
            # Un nom COURT, sur une ligne : voir `nom_d_entete` (29/09/2026).
            "{{ client }}": nom_d_entete(etude, marque),
            "{{ titre_document }}": etude.get("titre", ""),
            # Repli NEUTRE : « EVKHA · Document confidentiel » y figurait, et
            # un document en marque blanche ne doit nommer que son abonné.
            "{{ mention_confidentialite }}": etude.get(
                "mention", MENTION_PAR_DEFAUT
            ),
        },
    )

    # `logo` (octets déjà chargés) l'emporte sur `logo_url` : cela permet de
    # rendre un document en test sans aucun accès réseau.
    octets_logo = etude.get("logo")
    if octets_logo is None and marque.get("logo_url"):
        octets_logo = charger_logo(str(marque["logo_url"]))

    composants.couverture(
        document, palette,
        titre=etude.get("titre", ""),
        sous_titre=etude.get("sous_titre", ""),
        client=marque.get("nom", ""),
        mention=etude.get("mention", "Document confidentiel"),
        logo=octets_logo,
        date=etude.get("date", ""),
    )

    chapitres = [c for c in etude.get("chapitres", []) if pour_le_client(c)]
    annexes = list(etude.get("annexes", []))

    entrees = entrees_du_sommaire(chapitres, annexes)
    if entrees:
        composants.sommaire(document, palette, entrees)
        composants.saut_de_page(document)

    # Les annexes suivent les chapitres, chacune sur sa page, sans numéro.
    sections = [*chapitres, *annexes]
    for index, section in enumerate(sections):
        for bloc in section.get("blocs", []):
            _rendre_bloc(document, palette, bloc)
        if index < len(sections) - 1:
            composants.saut_de_page(document)

    _recommandation_finale(
        document, palette, marque, str(etude.get("type_livrable", "market_study"))
    )

    # Plus aucune ligne blanche après le dernier tableau : elle pouvait ouvrir à
    # elle seule une page vide avant la quatrième de couverture (29/09/2026).
    composants.retirer_les_lignes_blanches_finales(document)
    nom = nom_court(str(marque.get("nom", "") or ""))
    produite = False
    # Sans nom ni logo, la dernière page ne porterait que la confidentialité,
    # déjà au pied de chaque page : elle se lirait vide, comme la page 107
    # d'ÉCLORE. Elle n'est alors pas produite.
    if nom or octets_logo:
        produite = composants.quatrieme_couverture(
            document, palette,
            nom=nom,
            ligne_document=" · ".join(
                partie for partie in (
                    str(etude.get("titre", "")).strip(),
                    str(etude.get("date", "")).strip(),
                ) if partie
            ),
            # Idem : aucune mention de la plateforme en repli. Le nom, déjà en
            # titre de la page, n'est pas répété en petit dessous.
            mentions=[
                mention
                for mention in etude.get("mentions_finales", [MENTION_PAR_DEFAUT])
                if mention and mention not in (nom, str(marque.get("nom", "")).strip())
            ],
            logo=octets_logo,
        )
    if not produite:
        composants.clore_le_corps(document)

    _signer_le_document(
        document,
        auteur=auteur_du_document(etude, marque),
        titre=str(etude.get("titre", "")).strip(),
    )
    poser_les_insecables(document)

    destination.parent.mkdir(parents=True, exist_ok=True)
    document.save(str(destination))
    return destination


def poser_les_insecables(document: DocumentWord) -> int:
    """Une insécable entre chaque nombre et son « € » ou « % », dans tout le Word.

    La réparation typographique du chapitre la pose déjà (`typographie`). Mais
    l'étude IA `e30fce14` (31/10/2026) portait encore 108 espaces ordinaires
    avant « € » et « % » sur 135 insécables : le texte arrive au Word par
    plusieurs chemins, et l'un d'eux au moins passe à côté. Le défaut se lit
    sur le document — « 30 000 » en fin de ligne, « € HT » à la suivante — :
    c'est donc là qu'il se corrige, une seule fois pour tous les chemins
    (règle 3 : ce que le lecteur lit, pas ce qu'on a envoyé au rendu).

    Le motif est celui de la typographie (`AVANT_L_UNITE`, règle 5). Il se lit
    sur le texte ENTIER du paragraphe, recomposé de ses morceaux : le nombre,
    l'espace et l'unité tombent souvent dans des morceaux différents (« 30 000 »
    | « ␠ » | « € HT »). Corps du document, en-têtes et pieds de page.

    Idempotente. Rend le nombre d'espaces remplacées.
    """
    from docx.oxml.ns import qn  # noqa: PLC0415

    from generation.chapitres.typographie import espaces_typographiques  # noqa: PLC0415

    racines = [document.element.body]
    for section in document.sections:
        for zone in (section.header, section.footer):
            racines.append(zone._element)  # noqa: SLF001 — python-docx n'expose pas mieux

    remplacees = 0
    for racine in racines:
        for paragraphe in racine.iter(qn("w:p")):
            noeuds = list(paragraphe.iter(qn("w:t")))
            textes = [n.text or "" for n in noeuds]
            remplacer, inserer = espaces_typographiques("".join(textes))
            if not remplacer and not inserer:
                continue
            # Une insertion devant le caractère `p` se pose à la FIN du morceau
            # qui porte le chiffre `p - 1` (« 8 » | « % » → « 8␣ » | « % »).
            decalage = 0
            for noeud, texte in zip(noeuds, textes, strict=True):
                fin = decalage + len(texte)
                if any(decalage <= p < fin for p in remplacer) or any(
                    decalage < p <= fin for p in inserer
                ):
                    morceaux = []
                    for i, c in enumerate(texte):
                        p = decalage + i
                        if p in inserer and i > 0:
                            morceaux.append(inserer[p])
                        morceaux.append(remplacer.get(p, c))
                    if fin in inserer:
                        morceaux.append(inserer[fin])
                    noeud.text = "".join(morceaux)
                    noeud.set(qn("xml:space"), "preserve")
                decalage = fin
            remplacees += len(remplacer) + len(inserer)
    return remplacees


def _signer_le_document(document: Any, *, auteur: str, titre: str) -> None:
    """Renseigne les propriétés que Word affiche dans « Informations ».

    Elles portaient les valeurs par défaut de la bibliothèque :
    `dc:creator = python-docx` et `dc:description = generated by python-docx`.
    Le client final de l'abonné les lit d'un clic, et y découvre l'outil qui a
    produit son étude — pas le nom de l'agence qui la lui remet.

    Ce n'est pas la même fuite que les styles nommés, mais c'est la même
    classe : tout ce que le lecteur peut voir du fichier doit parler de
    l'abonné, jamais de la chaîne de fabrication (règle 4).

    L'auteur n'est **pas inventé** quand la raison sociale manque : on efface
    plutôt que d'écrire un nom de repli, qui serait faux et le resterait.
    """
    proprietes = document.core_properties
    proprietes.author = auteur
    proprietes.last_modified_by = auteur
    proprietes.title = titre
    proprietes.comments = ""
    # `category` et `company` ne sont pas exposés par python-docx ; les champs
    # ci-dessus sont ceux que Word montre par défaut.


def rendre_depuis_fichier(chemin_json: Path, destination: Path) -> Path:
    etude = json.loads(Path(chemin_json).read_text(encoding="utf-8"))
    return rendre_etude(etude, destination)

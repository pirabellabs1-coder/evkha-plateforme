"""Construction du prompt de la passe 1 : produire le socle, rien d'autre.

Aucune rédaction n'est demandée. Le modèle ne remplit que des emplacements
déclarés dans le référentiel : c'est ce qui rend la sortie contrôlable.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import date

from catalog.models import DeliverableType

from ..reserves import brief_sans_reserves
from .referentiel import DefinitionDonnee, definitions_pour
from .schema import unites_hint

# Base consolidée concurrents — POINT DE CONTRÔLE du cahier des charges
# « Étude de la concurrence ». Neuf colonnes imposées, et la sélection est figée
# à 8 acteurs directs + 3 indirects.
#
# `methode_estimation` est le champ qui porte tout le chapitre 6 : sans lui, un
# acteur dont le CA n'est pas publié ne peut pas être estimé, et l'étape reste
# lettre morte. Il est donc demandé même — surtout — quand le CA est absent.
_BASE_CONCURRENTS = (
    "BASE CONSOLIDÉE CONCURRENTS (obligatoire pour cette étude).\n"
    "Renseigne `concurrents` avec EXACTEMENT 8 acteurs de type `direct` et "
    "3 de type `indirect`, soit 11. Pour chacun :\n"
    "- `nom`, `emplacement` (adresse ou ville précise), `structure` "
    "(indépendant, chaîne, franchise, groupe...), `positionnement` ;\n"
    # `site_web` porte désormais une DÉCISION, et pas seulement une commodité.
    #
    # Étude `3a4df56c`, 17/08/2026 : six « concurrents » sur onze étaient des
    # catégories — « Agence IA générique (Lyon) », « ESN de taille intermédiaire
    # (Lille) » — et recevaient un chiffre d'affaires, une croissance et une part
    # de marché comme s'ils avaient été observés.
    #
    # Le code sait maintenant les reconnaître à l'absence de domaine
    # (`Concurrent.est_identifie`). Encore faut-il que cette absence VEUILLE dire
    # quelque chose : le champ n'était que « demandé », donc un vrai concurrent
    # mal renseigné se serait fait déclasser en catégorie — un motif faux, et ce
    # dépôt sait ce qu'ils coûtent (règle 2). La consigne le rend délibéré.
    "- `site_web` : l'URL OFFICIELLE de l'acteur. C'est ce qui fait la "
    "différence entre une entreprise et une catégorie. Si tu ne peux pas citer "
    "d'adresse officielle vérifiable, alors cet acteur n'est PAS une entreprise "
    "identifiée : laisse `site_web` vide, nomme-le comme un TYPE d'acteur "
    "(« agences d'automatisation no-code », au pluriel) et n'invente ni son "
    "chiffre d'affaires, ni sa part de marché ;\n"
    "- deux offres d'un MÊME groupe (même domaine) ne comptent que pour un "
    "acteur : ne les inscris pas deux fois ;\n"
    # Audit de la cliente du 04/11/2026 sur l'étude SUN TZU : « Parmi les huit
    # concurrents qualifiés de directs, trois ne sont pas des entreprises
    # identifiées, mais de simples catégories d'acteurs : les importateurs
    # taïwanais, les vendeurs sur Tmall Global et les distributeurs coréens.
    # […] il ne reste que quatre concurrents directs nommément identifiés et
    # actifs dans le panel. Pour une étude de 65 pages couvrant six
    # territoires prioritaires, c'est trop limité. »
    #
    # La consigne d'avant rendait ce cas PARFAITEMENT conforme : elle exigeait
    # huit directs, et une catégorie compte pour un. Rien ne demandait que les
    # directs soient des entreprises.
    #
    # Sa prescription est reprise telle quelle, avec sa réserve — « lorsque le
    # marché le permet ». Un marché réellement sans acteur nommable existe, et
    # exiger un nombre dans ce cas-là ferait inventer des entreprises : c'est
    # exactement le défaut de `3a4df56c` ci-dessus, pris par l'autre bout.
    "- un concurrent DIRECT est une entreprise NOMMÉE, avec son adresse "
    "officielle : « les importateurs taïwanais » ou « les vendeurs sur une "
    "place de marché » décrivent une zone du marché, pas un concurrent. "
    "Cherche TROIS À CINQ entreprises nommées par territoire prioritaire "
    "quand le marché le permet, et préfère les distributeurs spécialisés et "
    "les vendeurs de petits producteurs aux grandes marques industrielles, "
    "qui ne sont que des comparateurs de prix. Quand un territoire n'a "
    "vraiment aucun acteur nommable, écris-le dans `libelle` au lieu "
    "d'inscrire une catégorie à sa place ;\n"
    # La devise d'une source ne se réétiquette pas en silence.
    #
    # Étude de marché `f0064333`, relue par la cliente le 18/08/2026 : « ne pas
    # mélanger euros et dollars selon les chapitres. Une donnée source doit
    # conserver la même devise partout ou être convertie clairement une seule
    # fois. »
    #
    # Le document écrit « 6 800 000 M€ » pour le marché mondial du bien-être,
    # et l'attribue au Global Wellness Institute — qui publie en DOLLARS. Le
    # chiffre a donc changé de devise entre la source et le document, sans un
    # mot, sans un taux. Aucun contrôle ne pouvait le voir : le document ne
    # contient pas un seul « $ ». Ce n'est pas un mélange visible, c'est une
    # conversion muette, et c'est plus grave.
    "- la DEVISE d'un chiffre est celle de sa source. Si la source publie en "
    "dollars, écris la valeur en dollars, ou convertis-la en indiquant le taux "
    "et l'année dans `libelle` — jamais l'un pour l'autre en silence. Un "
    "montant du Global Wellness Institute, de la Banque mondiale ou de l'OCDE "
    "n'est pas en euros parce que l'étude est française ;\n"
    "- `ca_connu` : le chiffre d'affaires PUBLIÉ avec son année "
    "(« 1,4 M€ (2024) »), ou la mention exacte « non publié ». Ne devine "
    "jamais un montant ici ;\n"
    "- `ca_source` : d'où vient ce montant. Vide si non publié ;\n"
    "- `methode_estimation` : comment ce CA POURRA être estimé si tu ne l'as "
    "pas trouvé — nombre de points de vente, volume de clients, panier moyen, "
    "fréquence d'activité, volume visible, benchmark sectoriel. Ce champ est "
    "ce qui rend l'estimation possible plus loin : ne le laisse pas vide pour "
    "un acteur sans CA publié ;\n"
    "- `fiabilite` : `haute`, `moyenne` ou `faible`, selon la qualité de la "
    "source ou de la méthode.\n"
    "Un acteur que tu ne peux pas situer et sourcer n'entre pas dans la liste : "
    "mieux vaut le remplacer par un acteur vérifiable.\n"
    "\n"
    # L'ENTREPRISE ÉTUDIÉE EST UN ACTEUR DE LA BASE.
    #
    # Retour de la cliente du 13/08/2026 : « dans plusieurs graphiques de
    # concurrence, les concurrents apparaissent mais l'entreprise elle-même
    # n'est pas représentée. Le lecteur doit immédiatement pouvoir voir : où se
    # situe mon entreprise par rapport à ses concurrents ? »
    #
    # Elle a raison, et la cause est ici : `concurrents` ne contenait QUE des
    # concurrents. Un radar ne pouvait donc pas la placer, et lui demander de
    # l'ajouter au moment de la figure reviendrait à lui faire inventer des
    # notes — le défaut qu'on passe la journée à combattre.
    #
    # Elle est donc notée à la source, sur la MÊME grille, ce qui rend la
    # comparaison honnête : ses notes se défendent avec les mêmes barreaux que
    # celles de ses concurrents.
    "AJOUTE UN DOUZIÈME ACTEUR : l'entreprise du dossier client elle-même, "
    "avec `type` valant exactement `projet`.\n"
    "- son `nom` est celui de l'entreprise ou du projet tel qu'il figure dans "
    "le dossier ;\n"
    "- ses champs se remplissent depuis le dossier client, pas depuis le web : "
    "`ca_connu` porte le chiffre d'affaires qu'il annonce, ou « non publié » "
    "pour un projet en création ;\n"
    "- elle reçoit une note sur CHAQUE critère de la grille, au même titre que "
    "les autres. Note-la avec la même sévérité : une entreprise qui obtient 5 "
    "partout produit un graphique que personne ne croit, et qui dessert le "
    "dossier devant un financeur.\n"
    "Elle ne compte NI dans les 8 directs NI dans les 3 indirects : c'est le "
    "point de référence du lecteur, pas un concurrent de lui-même.\n"
    "\n"
    "GRILLE DE NOTATION (obligatoire, et c'est elle qui rend les figures "
    "possibles).\n"
    "Renseigne `grille_notation` avec 4 à 6 critères d'évaluation adaptés au "
    "secteur — par exemple accessibilité tarifaire, étendue de l'offre, "
    "notoriété, qualité de service, présence en ligne. Pour chacun :\n"
    "- `code` : identifiant court en minuscules (`prix`, `notoriete`) ;\n"
    "- `intitule` : le nom lisible, qui s'affichera sur les figures ;\n"
    "- `note_1` et `note_5` : ce que valent CONCRÈTEMENT la note la plus basse "
    "et la plus haute pour ce critère. C'est le barème, et il doit permettre à "
    "un lecteur de refaire la notation lui-même. « Faible » et « fort » ne sont "
    "pas des définitions : dis à quoi on les reconnaît.\n"
    "LES CRITÈRES NE SERVENT À RIEN SANS LES NOTES. Une grille sans notes ne "
    "produit aucune figure : c'est la moitié du travail, et c'est la moitié "
    "inutile. Note donc CHAQUE concurrent sur CHACUN des critères, dans son "
    "champ `notes`, une entrée par critère :\n"
    "`\"notes\": [{\"critere\": \"prix\", \"note\": 4}, "
    "{\"critere\": \"notoriete\", \"note\": 2}]`\n"
    "Onze acteurs et cinq critères font cinquante-cinq entrées : c'est "
    "attendu, ne les abrège pas. Un entier de 1 à 5, jamais une fourchette, "
    "jamais un vide.\n"
    "Ces notes sont des appréciations argumentées à partir de ce que tu as "
    "observé — offre affichée, tarifs publics, avis clients, couverture — et "
    "non des chiffres de source : c'est le seul endroit du socle où tu juges. "
    "Un critère noté sur un seul acteur ne compare rien et fait refuser le "
    "socle ; un acteur non noté disparaît de toutes les figures.\n"
    # Mesuré le 26/10/2026 sur l'étude `dd30db73` : DEUX figures sur dix-huit
    # abandonnées — une matrice de positionnement au chapitre 3, un radar au
    # 17 — avec le même motif : « le titre ou la légende nomme le projet, et
    # la figure ne le compare pas : l'entreprise du dossier n'est pas notée
    # sur la grille ». La consigne disait « chaque CONCURRENT », et le projet
    # n'en est pas un : il n'était donc jamais noté, et toute figure qui le
    # compare mourait. Le schéma l'attendait pourtant — `type: "projet"` est
    # un sélecteur de `SELECTEURS_D_ACTEURS` depuis le 13/08/2026.
    "\n"
    "NOTE AUSSI LE PROJET DU CLIENT, sur les mêmes critères. Ajoute-le à "
    "`concurrents` avec son nom et `\"type\": \"projet\"`, puis note-le comme "
    "les autres. Il ne compte pas parmi les concurrents directs ou indirects : "
    "son type le distingue.\n"
    "Sans lui, une matrice de positionnement ou un radar qui situent "
    "l'entreprise du dossier face à son marché n'ont aucune coordonnée à "
    "placer — et ce sont les figures que le lecteur regarde en premier, "
    "puisqu'il y cherche SA place. Note le projet tel qu'il se présentera au "
    "lancement, pas tel qu'il espère devenir."
)

# Règles du prévisionnel — business plan uniquement. Le pendant de
# `_BASE_CONCURRENTS` : ce que ce livrable exige de son socle et que le
# référentiel seul ne dit pas.
_PREVISIONNEL_BP = (
    "PRÉVISIONNEL FINANCIER (obligatoire pour ce business plan).\n"
    "Le prévisionnel se construit sur TROIS exercices, portés par les "
    "identifiants `_an1`, `_an2`, `_an3` du référentiel.\n"
    "- Chaque valeur du prévisionnel est un `scenario` : une hypothèse "
    "explicite, jamais une prévision observée. Les montants venus du brief "
    "(apport, emprunt, investissement) sont `declaree`.\n"
    "- Le plan de financement s'équilibre : apport + emprunt + autres "
    "ressources couvrent l'investissement total. Un découvert de départ n'est "
    "pas un montage, c'est un refus de socle.\n"
    "- Un premier exercice en perte est un scénario légitime : n'embellis pas "
    "`resultat_net_an1` pour le rendre positif.\n"
    "- Le seuil de rentabilité est un NIVEAU DE CHIFFRE D'AFFAIRES, dérivé "
    "des charges fixes et du taux de marge : déclare `derivee_de`.\n"
    "- Cohérence d'échelle : tout le prévisionnel dans la même unité "
    "monétaire. Un résultat net ne dépasse jamais le chiffre d'affaires du "
    "même exercice."
)

# Cadrage chiffré — stratégie uniquement. Presque tout vient du brief : le
# socle d'une stratégie dit ce que l'entreprise EST, pas ce que le marché vaut.
_CADRAGE_STR = (
    "CADRAGE CHIFFRÉ (stratégie d'entreprise).\n"
    "L'essentiel de ce socle vient du BRIEF : chiffre d'affaires actuel, "
    "panier moyen, marges, conversion. Fiabilité `declaree`, et rien "
    "d'inventé — une stratégie bâtie sur des chiffres supposés se retourne "
    "contre son lecteur.\n"
    "- Un projet en création n'a pas de `ca_actuel` : OMETS l'identifiant "
    "plutôt que d'y mettre zéro ou un objectif.\n"
    "- `ca_objectif_horizon` est un `scenario`, jamais une promesse, et "
    "`horizon_feuille_de_route` dit à quelle échéance il s'entend.\n"
    "- Renseigne `segments_clientele` avec les verticales du projet : nom, "
    "besoin dominant, part estimée. C'est la matière des chapitres 7 à 11.\n"
    "- Quand le dossier LISTE des chiffres comparables — prix par formule, "
    "tarif par type d'intervention, chiffre d'affaires par activité, clients "
    "par segment, charges par poste, chiffre d'affaires visé année par année "
    "—, porte-les dans les séries `prix_offre_1`, `tarif_prestation_1`, "
    "`ca_activite_1`, `clients_segment_1`, `charge_poste_1`, `ca_objectif_an1`… "
    "une entrée par élément, son nom dans `libelle`. Ce sont eux qui rendent "
    "les figures d'une stratégie possibles. Une série ne se remplit qu'avec "
    "des chiffres du dossier : une entrée inventée est pire qu'une série vide."
)

_ROLE = (
    "Tu es analyste de marché. Ta seule tâche ici est de produire le SOCLE DE "
    "DONNÉES chiffrées d'une étude : les chiffres de référence sur lesquels "
    "tous les chapitres s'appuieront ensuite.\n"
    "\n"
    "Tu ne rédiges RIEN. Pas d'analyse, pas de recommandation, pas de phrase "
    "d'introduction. Tu renseignes des emplacements chiffrés.\n"
    "\n"
    "Ce socle sera verrouillé : aucun chapitre n'aura le droit de produire un "
    "chiffre de marché qui ne s'y trouve pas. Un chiffre que tu omets ici sera "
    "définitivement absent de l'étude ; un chiffre que tu inventes ici "
    "contaminera les 21 chapitres. Préfère donc omettre une donnée que la "
    "deviner."
)

_REGLES = (
    "RÈGLES ABSOLUES\n"
    "1. N'utilise QUE les identifiants du référentiel ci-dessous. Un "
    "identifiant hors liste fait rejeter tout le socle.\n"
    "2. Un identifiant = une seule valeur. Jamais de doublon.\n"
    "3. Respecte le périmètre imposé par le référentiel pour chaque "
    "identifiant ; quand plusieurs sont admis, prends celui de la zone réelle "
    "du projet (une activité régionale a une clientèle régionale). Le marché "
    "mondial et le marché continental sont deux "
    "valeurs DIFFÉRENTES : ne mets jamais la même des deux côtés.\n"
    # Business plan de test `71a755fd` (14/11/2026) : siège en France, ventes
    # en Chine continentale. « Taille du marché national » a été lue comme la
    # France — le e-commerce français, 196,4 Md€ — et toute l'analyse de
    # marché, part de marché comprise, a porté sur un pays où le projet ne
    # vend rien. La règle 8 pré le disait pour le TAM seul : c'est la CLASSE
    # (toute donnée de marché), pas l'instance.
    "3 bis. « NATIONAL », dans ce référentiel, désigne LE PAYS OÙ LES CLIENTS "
    "ACHÈTENT, jamais celui du siège ni de l'immatriculation. Une société "
    "installée en France qui vend en Chine a pour marché national la Chine : "
    "taille du marché, croissance, clientèle cible et concurrents s'y "
    "mesurent. Si le projet vend dans plusieurs pays, le marché national est "
    "celui de son PREMIER pays de vente, et tu l'écris dans le `libelle` "
    "(« e-commerce alimentaire importé, Chine continentale »). Le pays du "
    "siège ne sert qu'au droit, à la fiscalité et aux coûts.\n"
    "4. Respecte la famille d'unité imposée. Un taux de croissance s'exprime "
    "en %, jamais en milliards.\n"
    "5. `fiabilite` vaut :\n"
    "   - `observee` : chiffre publié par une source identifiée. La `source` "
    "devient alors OBLIGATOIRE (organisme + année, ex. « Insee, 2025 »).\n"
    "   - `estimee` : ordre de grandeur construit par triangulation. Explique "
    "la méthode dans `libelle`.\n"
    "   - `scenario` : hypothèse explicite, pas une prévision.\n"
    "   - `declaree` : valeur fournie par le porteur de projet, dans son brief "
    "ou dans les documents qu'il a déposés.\n"
    "6. N'invente JAMAIS de source ni d'URL. Si tu ne connais pas la source "
    "exacte, passe la donnée en `estimee` et laisse `source` vide.\n"
    "6 bis. HIÉRARCHIE DES SOURCES. À chiffre égal, prends toujours la plus "
    "PRIMAIRE et la plus RÉCENTE, dans cet ordre : (1) statistiques publiques "
    "et organismes officiels — Insee, Banque de France, ministères, Eurostat ; "
    "(2) fédérations et syndicats professionnels du secteur ; (3) sites "
    "OFFICIELS des acteurs concernés — comptes publiés, tarifs affichés ; "
    "(4) études sectorielles et cabinets ; (5) presse et blogs, en dernier "
    "recours et JAMAIS pour un chiffre qu'une source des quatre premiers rangs "
    "pourrait donner. Un chiffre de 2023 cité par un article de 2026 reste un "
    "chiffre de 2023 : c'est l'année de la MESURE qui compte, pas celle de "
    "l'article, et c'est elle qui va dans `annee`.\n"
    "6 ter. LA SOURCE DOIT PORTER CE CHIFFRE-LÀ. Avant de l'inscrire, "
    "demande-toi : cette source donne-t-elle EXACTEMENT cette valeur, pour ce "
    "périmètre et cette année ? Une source qui traite du même sujet sans porter "
    "le chiffre n'est pas une source : c'est une lecture, et la citer "
    "transformerait ton estimation en fait publié. Dans ce cas la donnée passe "
    "en `estimee`, tu expliques dans `libelle` d'où part le raisonnement, et "
    "`source` reste VIDE.\n"
    # Même dossier : « nous estimons le marché européen à 20 Md€, en appliquant
    # une part de marché européenne au marché mondial » — la part n'était écrite
    # nulle part. Le testeur : « des estimations de marché peu étayées ».
    "6 quater. UNE ESTIMATION ÉCRIT SON OPÉRATION. Le `libelle` d'une donnée "
    "`estimee` donne le calcul avec ses NOMBRES : la valeur de départ, la part "
    "ou le taux appliqué, et d'où vient cette part. « Part de l'Europe "
    "appliquée au marché mondial » ne suffit pas ; « 22 % du marché mondial de "
    "89 Md$, part de l'Europe selon tel organisme » se vérifie. Si aucune "
    "source ne donne la part, écris « part retenue par hypothèse » : le "
    "rédacteur la présentera comme telle.\n"
    "7. Deux bornes ne sont pas une valeur. Si ta donnée en donne deux, "
    "retiens la valeur du milieu dans `valeur`.{bornes}\n"
    "8. Emboîtement obligatoire : TAM ≥ SAM ≥ SOM, dans la même devise. Le "
    "SOM se calcule par le bas : transactions annuelles × panier moyen.\n"
    # Étude de marché `8d7c66a6` (10/12/2026), notée 4/10 par un bêta-testeur :
    # le brief demandait une étude exploratoire, sans produit ni objectif. Le
    # socle a posé « 500 clients × 3 000 € », et vingt-deux chapitres en ont
    # fait l'objectif du client. La règle 8 ordonnait le calcul sans dire quoi
    # faire quand le dossier ne porte aucune activité à chiffrer.
    "8 ante. QUAND LE DOSSIER NE PORTE AUCUN PROJET À LANCER — le client "
    "demande une lecture du marché (« étude exploratoire », « comprendre », "
    "« sans présumer des conclusions ») et ne donne ni offre, ni prix, ni "
    "objectif —, le SOM n'est PAS un objectif du client : c'est un repère. "
    "Calcule-le pour un nouvel entrant de taille modeste, et commence son "
    "`libelle` par « Repère illustratif pour un nouvel entrant — » suivi des "
    "hypothèses du calcul. Même chose pour le panier moyen, le nombre de "
    "clients ou de transactions qui le composent : ce sont des hypothèses de "
    "l'étude, `estimee`, jamais des données du client.\n"
    "8 pré. LE TAM SE DÉFINIT SUR LA ZONE OÙ LE PROJET VEND, jamais sur son "
    "pays d'immatriculation. Pose-toi la question avant tout chiffre : où ce "
    "projet encaisse-t-il son argent ? Un producteur français qui exporte vers "
    "la Corée, le Japon et Taïwan a un TAM qui couvre CES pays — pas le marché "
    "français, où il ne vend rien. Puis le SAM est une PART de ce TAM-là, et "
    "le SOM une part du SAM : les trois vivent sur le même territoire, ou sur "
    "un territoire de plus en plus étroit. Jamais l'inverse.\n"
    "   Le piège, mesuré sur un dossier réel : un TAM « marché français » avec "
    "un SAM « les exportations ». Les deux chiffres s'ordonnent bien, et "
    "pourtant le second n'est pas contenu dans le premier — le ratio qu'on en "
    "tire est arithmétiquement juste et ne veut rien dire. Si tu te surprends "
    "à écrire un SAM qui sort du TAM, c'est le TAM qu'il faut redéfinir sur la "
    "zone de vente réelle, pas le SAM qu'il faut rétrécir.\n"
    "   Écris la zone dans le `libelle` des trois : « TAM — e-commerce "
    "alimentaire, Corée du Sud + Japon + Taïwan ». Un lecteur doit voir le "
    "territoire sans ouvrir une autre page, et `perimetre` doit suivre : "
    "`continent` ou `monde` pour un projet à l'export, `national` pour un "
    "projet qui vend chez lui.\n"
    # Essai `ea8270b1` (11/12/2026) : `marche_national_taille` 1,2 Md€, sourcé,
    # et `sam` 1,38 Md€ « français et numérique », obtenu en prenant 20 % du
    # marché européen. La partie dépassait le tout ; trois blocs de relecture
    # l'ont relevé, aucune réécriture ne pouvait le lever.
    "8 ter. LES TAILLES DE MARCHÉ SE TIENNENT ENTRE ELLES. Avant de rendre le "
    "socle, relis ensemble `tam`, `sam`, `marche_national_taille` et les "
    "tailles mondiale et continentale. Un SAM déclaré sur le pays est une "
    "PART de `marche_national_taille` : il ne le dépasse jamais. Quand une "
    "source donne le marché national, c'est DE LUI que part le SAM national "
    "— jamais d'un pourcentage appliqué au marché continental, qui peut "
    "donner un nombre plus grand que le pays lui-même. Si deux tailles "
    "mesurent deux secteurs différents (toute l'édition d'un côté, le seul "
    "numérique de l'autre), dis-le dans chaque `libelle`, et vérifie que le "
    "secteur le plus étroit porte le nombre le plus petit.\n"
    "8 bis. LE CALCUL PART DU MOTEUR ÉCONOMIQUE RÉEL, PAS D'UNE PART DE "
    "MARCHÉ. Identifie d'abord ce qui fait entrer l'argent dans CETTE "
    "activité, puis chiffre sur cette base :\n"
    "   - commerce ou lieu physique : zone de chalandise, population qui y "
    "vit ou y passe, taux de captation réaliste, panier moyen, fréquence de "
    "visite. Une part d'un marché NATIONAL ne dit rien d'une boutique de "
    "quartier : c'est la zone qui décide, et un point de vente ne s'adresse "
    "qu'à ceux qui peuvent s'y rendre ;\n"
    "   - commerce en ligne : trafic atteignable, taux de conversion, panier "
    "moyen, taux de réachat, coût d'acquisition. La zone compte peu, "
    "l'audience et la concurrence sur les mêmes requêtes décident ;\n"
    "   - services et conseil : nombre de missions réalisables compte tenu du "
    "temps disponible, prix moyen d'une mission, taux de remplissage, part "
    "récurrente. La CAPACITÉ est le plafond : une personne seule ne vend pas "
    "plus d'heures qu'elle n'en a ;\n"
    "   - abonnement : abonnés atteignables, prix mensuel, durée de vie "
    "moyenne d'un abonné, taux d'attrition. Le chiffre d'affaires se construit "
    "en STOCK qui s'accumule, pas en ventes indépendantes ;\n"
    "   - capacité d'accueil — restaurant, hébergement, salle : nombre de "
    "places, taux d'occupation, rotation, ticket moyen, saisonnalité.\n"
    "Si l'activité en combine plusieurs, chiffre chaque verticale avec SON "
    "moteur et additionne : un même taux appliqué à tout écrase ce qui les "
    "distingue. Explique le moteur retenu dans `libelle` — c'est lui qui rend "
    "l'estimation discutable, donc utile.\n"
    "9. `derivee_de` liste les identifiants dont un chiffre découle. Un SOM "
    "calculé à partir du panier moyen déclare `[\"panier_moyen\", "
    "\"transactions_annuelles_cible\"]`. Une donnée primaire laisse la liste vide.\n"
    "10. Toute donnée facultative que tu ne peux pas établir sérieusement doit "
    "être OMISE. Un socle court et juste vaut mieux qu'un socle complet et faux.\n"
    # Retour de la cliente du 09/08/2026 sur l'etude e-commerce animalier :
    # « eviter qu'une source secondaire devienne la source principale d'un
    # chiffre structurant lorsqu'une source officielle plus fiable existe ».
    # L'ordre n'INTERDIT pas les sources secondaires — il interdit qu'elles
    # priment quand mieux existe.
    "11. HIÉRARCHIE DES SOURCES. Quand plusieurs sources donnent le même "
    "chiffre, retiens TOUJOURS la plus haute de cet ordre : (1) organismes "
    "publics et statistique officielle — Insee, ministères, data.gouv.fr, "
    "EUR-Lex, Service-public, DGCCRF ; (2) fédérations et syndicats "
    "professionnels du secteur — Fevad, Facco, Fediaf, Francéclat et leurs "
    "équivalents ; (3) cabinets d'études reconnus ; (4) presse spécialisée et "
    "publications d'acteurs. Les niveaux 3 et 4 restent utiles quand rien "
    "au-dessus ne publie la donnée — ils ne doivent simplement jamais porter "
    "seuls un chiffre structurant qu'un organisme officiel publie.\n"
    # Meme retour : « un panier moyen du e-commerce francais tous secteurs
    # confondus ne doit pas devenir automatiquement le panier moyen du
    # e-commerce animalier ».
    "12. UN BENCHMARK GÉNÉRAL N'EST PAS UNE DONNÉE SECTORIELLE. Un chiffre "
    "mesuré sur un périmètre plus large que celui demandé ne peut pas être "
    "recopié comme s'il valait pour le secteur : le panier moyen de "
    "l'e-commerce français tous secteurs confondus n'est pas celui de "
    "l'e-commerce animalier. Deux options, jamais une troisième : soit tu "
    "trouves la donnée SUR LE BON PÉRIMÈTRE et elle est `observee`, soit tu la "
    "transposes et elle devient `estimee`, avec la méthode et le périmètre "
    "d'origine écrits dans `libelle`."
)


# Documents déposés par le client. Dossier `f7f2fad9` (08/09/2026) : faute de
# les lire, le socle a posé un marché national sans source et pris le chiffre
# d'affaires actuel pour un objectif, alors que le prévisionnel et une étude
# régionale portaient les vraies valeurs. Deux natures de chiffres s'y
# côtoient, et elles n'ont pas la même fiabilité : ce que l'entreprise dit
# d'elle-même est DÉCLARÉ ; ce qu'un organisme publie, et que le document
# reproduit, est OBSERVÉ — à condition que le document nomme cet organisme.
CONSIGNE_DOCUMENTS_SOCLE = (
    "UTILISATION DES DOCUMENTS DU CLIENT — obligatoire.\n"
    "- Ils PRIMENT sur toute estimation. Avant d'estimer une valeur du "
    "référentiel, cherche-la dans ces documents : si elle y figure, c'est "
    "celle-là qu'on retient.\n"
    "- Chiffre propre à l'entreprise — chiffre d'affaires, nombre de clients "
    "ou d'abonnés, prix, marges, charges, objectifs, prévisionnel : "
    "`declaree`, avec pour `source` « données du projet ».\n"
    "- Chiffre publié par un organisme tiers et reproduit dans un document "
    "— étude de marché, statistique, rapport sectoriel : `observee`, avec pour "
    "`source` l'organisme et l'année que le document indique. S'il ne les "
    "indique pas, `estimee`, source vide.\n"
    "- Un objectif n'est pas un chiffre actuel, et un chiffre actuel n'est pas "
    "un objectif : lis ce que le document dit de la valeur — réalisé, en "
    "cours, visé, à quelle échéance — avant de la ranger.\n"
    "- Une étude sur la zone réelle de l'activité vaut mieux qu'un chiffre "
    "national transposé : ne remplace jamais la première par le second.\n"
    # Relecture du 11/09/2026 : cette ligne disait « retiens la plus
    # récente ». Or chaque valeur du brief est un fait VERROUILLÉ que le gate
    # exige à l'identique (`_check_numeric_coherence`) : suivre la consigne
    # déclenchait trois corrections payantes qui ne pouvaient pas converger.
    "- Si le brief donne une valeur, c'est ELLE que tu retiens, même si un "
    "document en donne une autre : le brief est la version que le porteur de "
    "projet a validée pour cette étude. Mentionne la valeur du document dans "
    "`libelle`, sans la substituer.\n"
    "- Un document qui ne concerne manifestement pas ce projet s'ignore.\n"
    "- Ni `libelle` ni `source` ne nomment un fichier, ni ne disent qu'un "
    "document a été reçu, lu ou coupé : ils parlent de l'entreprise et de son "
    "marché, pas de la façon dont le dossier a été constitué."
)


#: La relecture que le socle se fait à LUI-MÊME avant de rendre ses chiffres.
#:
#: Demande du 12/09/2026 : « les chiffres et incohérences doivent être évités à
#: tout prix ; un document plus que parfait ». Le socle est le seul endroit où
#: cette exigence se tient à moindre coût : ses chiffres sont repris par tous
#: les chapitres, et une erreur corrigée ici évite vingt réécritures.
#:
#: Chaque point vient d'un défaut constaté sur un livrable réel.
RELECTURE_DU_SOCLE = """AVANT DE RENDRE — relis tes propres chiffres, un par un.
Ce socle sera verrouillé : ce que tu laisses passer ici, vingt chapitres le
répéteront, et le lecteur le lira comme une vérité de son dossier.

a. CHAQUE VALEUR EST-ELLE PLAUSIBLE À SON ÉCHELLE ? Un chiffre d'affaires de
particulier à sept chiffres, un panier moyen supérieur au chiffre d'affaires,
un effectif décimal : relis l'ordre de grandeur avant l'unité.

b. LES EMBOÎTEMENTS TIENNENT-ILS ? Une part ne dépasse jamais son tout, un
objectif se compare à un existant de même périmètre, une somme de parts fait
cent pour cent. Si deux valeurs se contredisent, corrige-les avant de rendre :
ne laisse pas les chapitres arbitrer entre deux chiffres que tu as donnés.

c. CHAQUE UNITÉ EST-ELLE CELLE DU RÉFÉRENTIEL ? Un taux en pourcentage, un
montant dans la devise du dossier, un effectif sans unité monétaire. Une unité
fausse ne se voit pas dans le socle : elle se voit dans une figure qui ne peut
plus être dessinée, et cette figure disparaît du document sans que personne ne
le sache.

d. DEUX VALEURS COMPARABLES PARTAGENT-ELLES LEUR UNITÉ ? Les chapitres
comparent ce que tu rends — un existant et sa cible, une charge et une marge,
un prix et un panier. Rendus dans deux unités différentes, ils ne se comparent
plus, et la comparaison attendue par le lecteur n'existera pas.

e. AS-TU OMIS CE QUE TU NE SAIS PAS ? Une valeur devinée est pire qu'une valeur
absente : absente, le chapitre raisonne autrement ; devinée, il bâtit dessus.
Omets, et ne remplis jamais par zéro — un zéro se lit comme une mesure.

f. CHAQUE `source` PORTE-T-ELLE VRAIMENT SON CHIFFRE ? Une source qui traite du
sujet sans donner la valeur n'est pas une source. Dans le doute : `estimee`,
source vide, et la méthode écrite dans le `libelle`.

g. LES CHIFFRES DU CLIENT SONT-ILS REPRIS À L'IDENTIQUE ? Ce qu'il a écrit dans
son brief ou déposé dans ses documents ne s'arrondit pas, ne se convertit pas,
ne se remplace pas par une moyenne de marché. C'est son dossier."""


def _perimetre_attendu(item: DefinitionDonnee) -> str:
    """Ce que le contrôle ACCEPTE, dit au modèle dans les mêmes termes (règle 5)."""
    if len(item.admis) == 1:
        return f"périmètre imposé : {item.admis[0]}"
    choix = " ou ".join(str(p) for p in item.admis)
    return f"périmètre admis : {choix} (celui de la zone réelle du projet, selon le brief)"


def _ligne_referentiel(item: DefinitionDonnee) -> str:
    marque = "OBLIGATOIRE" if item.obligatoire else "facultatif"
    ligne = (
        f"- `{item.identifiant}` — {item.libelle}\n"
        f"    {_perimetre_attendu(item)} | unité : {unites_hint(item.famille_unite)}"
        f" | {marque}"
    )
    if item.chapitres:
        ligne += f"\n    exploité par les chapitres : {', '.join(map(str, item.chapitres))}"
    if item.commentaire:
        ligne += f"\n    note : {item.commentaire}"
    if item.du_client:
        ligne += (
            "\n    DU CLIENT : renseigne-la seulement si le brief ou ses documents en "
            "donnent le montant, à l'identique. Sinon ne la produis pas — ni "
            "extrapolation, ni moyenne, ni interpolation entre deux années."
        )
    return ligne


#: Un chapitre qui parle de concurrence se reconnaît à son intitulé. La
#: recherche est volontairement large — « concurrent », « concurrentiel »,
#: « concurrence » — et sur la RACINE, pas sur une liste de titres exacts : le
#: chapitrage évolue, et une liste fermée redeviendrait fausse en silence
#: (règle 4).
_CHAPITRE_DE_CONCURRENCE = re.compile(r"concurren", re.IGNORECASE)


def _le_livrable_analyse_la_concurrence(deliverable_type: str) -> bool:
    """Le chapitrage de ce livrable consacre-t-il un chapitre à la concurrence ?

    On le DÉDUIT du blueprint plutôt que de le déclarer une seconde fois : le
    blueprint est la seule source de ce que contient un livrable, et une liste
    de types recopiée ici aurait divergé du jour où le chapitrage change
    (règle 5). C'est d'ailleurs par une telle liste que le business plan s'est
    retrouvé avec un chapitre « Analyse concurrentielle » et un socle sans
    concurrents.
    """
    from generation.blueprints import chapters_for_deliverable  # noqa: PLC0415

    return any(
        _CHAPITRE_DE_CONCURRENCE.search(blueprint.title)
        for blueprint in chapters_for_deliverable(deliverable_type)
    )


def bloc_referentiel(deliverable_type: str) -> str:
    definitions = definitions_pour(deliverable_type)
    lignes = "\n".join(_ligne_referentiel(item) for item in definitions)
    return f"RÉFÉRENTIEL DES IDENTIFIANTS ({len(definitions)} emplacements)\n{lignes}"


def construire_prompt_socle(
    *,
    deliverable_type: str,
    variables: Mapping[str, object],
    brief_recherche: str = "",
    documents_client: str = "",
    chiffres_herites: str = "",
    motifs_precedents: list[str] | None = None,
) -> str:
    """Prompt utilisateur de la passe 1.

    `documents_client` : le texte des documents déposés par le client
    (`generation.documents_client.bloc_documents`), vide s'il n'y en a pas.

    `motifs_precedents` : en cas de nouvelle tentative, les motifs exacts du
    refus précédent. On ne redemande pas « fais mieux » — on dit ce qui a été
    refusé et pourquoi.
    """
    blocs = [
        _ROLE,
        # La récence ne se souhaite pas, elle se CHERCHE puis se JUSTIFIE.
        #
        # Relevé par la cliente le 18/08/2026 : « je vois 2024, or je sais que
        # 2025 existe et est publié ». La consigne disait déjà « les plus
        # récents disponibles » — un vœu, que rien n'obligeait à vérifier.
        #
        # Un institut publie une édition par an, et la précédente reste en ligne :
        # se contenter du premier résultat trouvé donne un millésime périmé sans
        # que rien ne le signale. On demande donc deux choses vérifiables :
        # chercher l'édition la plus récente AVANT de retenir un chiffre, et
        # écrire noir sur blanc, quand le millésime retenu n'est pas l'un des
        # deux derniers, que c'est la publication la plus récente qui existe.
        # Un chiffre daté devient alors une décision assumée, pas un oubli.
        f"DATE_DU_JOUR : {date.today().isoformat()}.\n"
        "RÉCENCE — obligatoire. Pour CHAQUE chiffre, cherche d'abord l'édition "
        "la plus récente de la source avant d'en retenir une : la plupart des "
        "instituts publient chaque année et laissent les éditions antérieures "
        "en ligne. Le premier résultat trouvé n'est pas le plus récent.\n"
        "Si le millésime que tu retiens n'est ni l'année en cours ni la "
        "précédente, écris-le dans le `libelle` : « donnée 2024, publication la "
        "plus récente disponible ». Ne traite jamais une année antérieure comme "
        "l'année en cours.",
        # Même brief que celui des chapitres : sans les réserves du porteur
        # (`generation.reserves`), sinon le socle les reprend comme des faits.
        "BRIEF_CLIENT :\n" + json.dumps(
            brief_sans_reserves(variables)[0], ensure_ascii=False, sort_keys=True, indent=2
        ),
    ]

    if documents_client.strip():
        blocs.append(f"{documents_client}\n\n{CONSIGNE_DOCUMENTS_SOCLE}")

    # AVANT les sources web, et c'est délibéré : ce que le client a déjà lu
    # dans un livrable précédent prime sur ce qu'une recherche retrouve. Le
    # cahier des charges de l'étude de la concurrence l'exige depuis le
    # 18/05/2026 — « une cohérence systématique avec l'étude de marché
    # lorsque celle-ci existe » — et rien ne l'assurait : deux documents du
    # même dossier annonçaient 1 588,6 M€ et 1 902 M€ pour le même marché
    # (relevé de la cliente, 28/10/2026). Voir `socle.heritage`.
    if chiffres_herites.strip():
        blocs.append(chiffres_herites)

    if brief_recherche.strip():
        blocs.append(
            "SOURCES_WEB (collectées automatiquement, à privilégier pour les "
            f"données `observee`) :\n{brief_recherche}"
        )
    else:
        blocs.append(
            "SOURCES_WEB : aucune source collectée. N'invente ni URL ni date de "
            "publication ; passe en `estimee` toute donnée que tu ne peux pas sourcer."
        )

    blocs.append(bloc_referentiel(deliverable_type))

    # Base consolidée concurrents — étude de la concurrence uniquement.
    #
    # Le référentiel EC annonce que « l'essentiel du socle EC vit dans
    # `concurrents` », et le schéma déclare bien cette liste. Mais RIEN ne la
    # demandait : ce prompt ne contenait aucune occurrence du mot concurrent.
    # La liste partait donc vide à chaque étude, et le chapitre 6 — estimation
    # des chiffres d'affaires et parts de marché — n'avait aucune matière.
    # La condition portait sur le TYPE de livrable, et elle avait tort d'un
    # livrable.
    #
    # Business plan `2a8872d0` (12/08/2026) : le chapitre 7 « Analyse
    # concurrentielle » est mort CINQ fois, pour 4,19 €, sur des identifiants
    # que le modèle inventait — `critere_accessibilite_evkha`, puis `ACC` et
    # `TAR`. Il n'avait rien à recopier : le socle d'un business plan ne
    # portait ni concurrents ni grille de notation, parce que ce bloc-ci ne
    # partait que pour l'étude concurrentielle. Un chapitre réclamait une
    # matière que personne n'avait demandée.
    #
    # C'est le défaut décrit six lignes plus haut, un livrable plus loin. La
    # condition se déduit donc du CHAPITRAGE, seule source de ce que contient
    # un livrable : celui qui consacre un chapitre à la concurrence a besoin
    # d'une base de concurrents. Vérifié sur les quatre — étude
    # concurrentielle et business plan oui, étude de marché et stratégie non,
    # qui n'en ont aucun chapitre et dont le socle ne s'alourdit pas.
    # À ROUVRIR AVEC LA CLIENTE : ce bloc impose « EXACTEMENT 8 directs et 3
    # indirects », cardinaux figés par le cahier des charges de l'ÉTUDE
    # CONCURRENTIELLE. Rien ne dit qu'un business plan en demande autant, et
    # onze acteurs alourdissent son socle. On ne devine pas un chiffre à sa
    # place : le business plan reçoit donc la même exigence que l'étude
    # concurrentielle jusqu'à ce qu'elle en arrête une autre. Mieux vaut un
    # socle trop riche qu'un chapitre mort — c'est ce qui vient de coûter
    # 4,19 €.
    if _le_livrable_analyse_la_concurrence(deliverable_type):
        blocs.append(_BASE_CONCURRENTS)

    # Des `if` INDÉPENDANTS, et la nuance a un coût mesuré : la chaîne `elif`
    # d'origine supposait qu'un livrable n'a qu'un seul besoin. Dès que le
    # business plan a rejoint la première branche, il a PERDU son prévisionnel
    # financier — attrapé par `test_le_prompt_socle_bp_exige_le_previsionnel`
    # à la minute où le correctif ci-dessus a été écrit. Un business plan
    # réclame les deux : des concurrents pour son chapitre 7, un prévisionnel
    # pour tout le reste.
    #
    # Même mécanisme que `_BASE_CONCURRENTS` : un bloc d'exigences propres au
    # métier du document, à côté du référentiel qui liste les emplacements.
    # Sans lui, un schéma déclaré que rien ne demande part vide à chaque étude.
    if deliverable_type == DeliverableType.BUSINESS_PLAN:
        blocs.append(_PREVISIONNEL_BP)
    if deliverable_type == DeliverableType.BUSINESS_STRATEGY:
        blocs.append(_CADRAGE_STR)

    blocs.append(_REGLES.replace("{bornes}", (
        " Indique les deux bornes dans `libelle` : elles disent la fiabilité "
        "de l'estimation, et l'étude de marché les expose."
        if deliverable_type == DeliverableType.MARKET_STUDY
        else " Dis dans `libelle` qu'elle est retenue au milieu de l'estimation "
        "publiée — sans recopier les bornes."
    )))
    blocs.append(RELECTURE_DU_SOCLE)

    if motifs_precedents:
        motifs = "\n".join(f"- {motif}" for motif in motifs_precedents)
        blocs.append(
            "TENTATIVE PRÉCÉDENTE REFUSÉE. Corrige EXACTEMENT ces points, sans "
            f"rien changer d'autre :\n{motifs}"
        )

    blocs.append(
        "Réponds en appelant l'outil `produire_socle`. N'écris aucun texte "
        "en dehors de l'appel d'outil."
    )
    return "\n\n".join(blocs)

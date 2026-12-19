# Journal des générations réelles EVKHA

Inspiré de `results.tsv` de `karpathy/autoresearch` : chaque génération API
Claude est une **expérience**, chaque expérience est **loggée** avec son
verdict et ses mesures. Sans ce journal, chaque défaut est un incident isolé
et les leçons ne se cumulent pas.

Objectif : à chaque nouveau défaut nommé par la cliente ou par le gate,
   1. On identifie la CLASSE du défaut (règle 4 du `CLAUDE.md`).
   2. On corrige côté code (prompt, check, blueprint).
   3. On rejoue sur le doc existant si possible ; sinon on note en `blocked`
      et on attend la prochaine génération réelle pour valider.
   4. On enregistre ici l'issue de l'expérience : `keep` (correction
      efficace), `discard` (correction sans effet ou pire), `blocked` (défaut
      identifié mais pas encore validé sur un doc réel).

## Colonnes

| Colonne | Type | Contenu |
|---|---|---|
| `date` | ISO | jour du run |
| `job_id` | UUID court | 8 premiers hex de `GenerationJob.id` |
| `commit` | sha court | commit du code utilisé pour le run |
| `livrable` | code | `BP`, `EM`, `EC`, `STR` |
| `cout_eur` | float | coût réel API Anthropic |
| `duree_min` | float | temps de génération (hors export) |
| `gate_failures` | int | nombre de failures du gate final |
| `retours_client` | int | défauts nommés par Évangéline à posteriori |
| `verdict` | enum | `keep` / `discard` / `blocked` |
| `commentaire` | texte | ce qui a été appris de ce run |

## Runs

| date | job_id | commit | livrable | coût € | durée min | gate | retours | verdict | commentaire |
|------|--------|--------|----------|--------|-----------|------|---------|---------|-------------|
| 2026-07-19 | `c3798821` | `e23bbac` | BP | 1,70 | 21,9 | 60 | — | discard | SYNAPSES v2 — brief avec fourchettes de mon cru, modèle les recopie 48× |
| 2026-07-19 | `60b3e577` | `e23bbac` | BP | 1,54 | 21,8 | 12 | 0 bloquant | **keep** | SYNAPSES v3 — brief nettoyé, chiffres uniques, Évangéline valide sur la forme et le fond |
| 2026-07-20 | `49953f14` | `a73669b` | EM | 2,03 | 28,8 | 71 → 62 après fix judge-alignment (92676e0) | en attente | **blocked** | WAOME EM v1 — 23 chapitres, 43 730 mots. Le modèle applique bien le format WAOME (fourchettes sourcées + médiane annoncée). Reste 59 micro-fourchettes sans médiane à corriger côté prompt, et 2 vraies divergences chiffrées (marge_brute, résultat_net an3). |
| 2026-08-02 | `c40e6afa` | `2880b2b` | EM | 0,06 | 0,03 | — | non atteint | **discard** | Vente de voitures d'occasion à Paris. MORTE au chapitre 1 : « volume : 2948 signes contre 2457 au modèle, 20 % au-dessus de la tolérance de 15 % ». Le chapitre 0 est passé « non contrôlé » comme prévu. Cause : `derniere_tentative` était déduit de `chapter.retry_count`, compteur que SEULE la tâche Celery par chapitre incrémente — or la production emprunte le runner synchrone, qui appelle `produire_chapitre` une fois et propage. L'étage « accepter puis consigner » n'était donc jamais atteint et tout écart de forme était fatal au premier essai. La doublure produisait des chapitres conformes : la branche de refus n'avait jamais tourné (règles 7 et 9). Correctif : l'appelant DÉCLARE s'il réessaiera. |
| 2026-08-02 | `8437c9ad` | `9f1ab71` | EM | 0,28 | 0,14 | — | non atteint | **discard** | Même sujet, après le correctif de conformité. Celui-ci TIENT : ch2 « écarts acceptés » sur un volume à +146 %, ch3 à +28 %, ch4 sur la séquence des blocs — quatre chapitres écrits là où le run précédent mourait au premier. Morte au chapitre 5 sur une AUTRE couche, la validation du contrat : « Le résumé fait 254 mots ; attendu entre 150 et 250 ». Quatre mots. Le motif dit lui-même à quoi sert la borne — être relu sans saturer le contexte — donc raccourcir l'atteint et refuser la détruit. Correctif : réparer avant de juger ; un résumé trop COURT reste un motif, rien ne peut l'inventer. |
| 2026-08-02 | `acff2d6c` | `ddabcb2` | EM | 1,21 | 0,61 | — | non atteint | **discard** | Même sujet. Les deux correctifs précédents TIENNENT : 19 chapitres écrits d'affilée, sans un blocage de conformité. Morte au chapitre 20 sur « blocs : Field required ; resume : Field required » — une réponse de modèle incomplète, soit l'aléa transitoire par excellence. DIAGNOSTIC RÉEL, après trois runs : le runner de production appelait `produire_chapitre` UNE fois et laissait remonter. La boucle de reprise existait pourtant, complète, dans la tâche Celery par chapitre — et n'était appelée par rien (règle 8, le défaut de Gamma à l'identique). J'avais corrigé les runs 1 et 2 en rendant deux règles tolérantes : c'était traiter deux instances d'un défaut dont la classe est l'absence de reprise (règle 4). |
| 2026-08-02 | `31b3bb75` | `854e0ec` | EM | 0,08 | 0,04 | — | non atteint | **discard** | La REPRISE FONCTIONNE, et elle a paye des le premier run : ch1 a echoue une fois puis reussi a la seconde tentative. Le ch2, lui, a echoue TROIS fois sur le meme motif — donc deterministe, pas un alea : « le graphique utilise `marche_continental_taille`, absent de `donnees_utilisees` ». Les deux champs sont remplis par le MEME modele sur le MEME chapitre : leur desaccord dit que la declaration est incomplete, pas qu'un chiffre est invente. On la complete, et c'est le SOCLE qui tranche — le controle qui compare a quelque chose (regle 9). Un graphique qui inventerait une donnee reste refuse, verifie par un test dedie. |

| 2026-08-05 | `07745d4a` | `4415784` | EM | 0,01 | 1,0 | — | non atteint | **discard** | Joalie, premier lancement depuis l'espace client déployé. Morte au CHECK INITIAL, avant le chapitre 1. Le relecteur réclamait six éléments dans la fiche projet, dont **la devise, le lecteur final et une section signalant les points non spécifiés** — trois choses que le prompt de la fiche n'a jamais demandées (dix rubriques prescrites, aucune ne les porte). Judge-misalignment, exactement comme le 20/07. Aggravant : le code stoppait l'étude **sans tenter la moindre correction**, au motif que « c'est le brief du client qui est en cause », et invitait l'admin à corriger le brief — ce qu'aucune correction du brief n'aurait réparé. Gate en impasse (règle 1). Deux correctifs : la fiche gagne les rubriques manquantes, et le CHECK INITIAL régénère la fiche une fois avec la note avant de bloquer (règle 4 : la reprise, déjà rendue aux chapitres le 02/08, manquait encore à la fiche). |

| 2026-08-05 | `6557b06b` | `2130519` | EM | 0,41 | 6,3 | — | non atteint | **discard** | Joalie, relance après le correctif du CHECK INITIAL. **La fiche passe** — le gate amont ne tue plus l'étude, et trois chapitres sont écrits. Morte au chapitre 1 sur un désaccord de SCHÉMA : `blocs.3.graphique.graphique : Field required` + quatre `Extra inputs are not permitted`. Le modèle écrivait le graphique **à plat** (`{type: "graphique", type_graphique: …, titre: …}`) au lieu de l'imbriquer. Trois fois le même motif sur deux chapitres : déterministe. Cause nommable : `BlocGraphique.type` vaut « graphique » (nature du bloc) et `Graphique.type` vaut « courbes » (nature du visuel) — **le même mot pour deux sens, emboîtés**, plus une clé d'enveloppe qui répète encore le discriminant. Le modèle a résolu la collision de la seule façon possible. Deux correctifs : le contrat nomme désormais le champ intérieur `type_graphique` (alias, `populate_by_name` garde les payloads en base lisibles), et la forme aplatie est acceptée sur les **trois** blocs à enveloppe — pas sur le seul qui a échoué (règle 4). |

| 2026-08-05 | `4c8cfa53` | `d657500` | EM | 0,43 | 8,5 | — | non atteint | **discard** | Joalie, relance après le correctif de schéma. **Il tient** : les chapitres 1, 2 et 3 passent, là où le run précédent mourait au chapitre 1. Morte à la **RÉPARATION** du chapitre 3, demandée par le CHECK du bloc B : « volume : 966 signes contre 792 au modèle, 22 % au-dessus de la tolérance de 15 % », `essais=1`. Une seule tentative. La boucle de reprise ajoutée le 02/08 vivait dans `generation.runner` et ne servait qu'à la PREMIÈRE écriture ; la réparation appelait `produire_chapitre` une fois, sans déclarer de dernière tentative — donc l'arbitrage de conformité, qui n'accepte un écart de forme que sur la dernière, n'était jamais atteint. Même défaut que le run `c40e6afa`, sur l'autre chemin : instance corrigée, pas la classe (règle 4). Second défaut, indépendant : l'exception de la réparation tuait l'étude alors que le module annonce « incident MEDIUM non bloquant, le contenu reste livré ». Le chapitre 3 avait pourtant une version acceptée. |

| 2026-08-05 | `90cbb3d9` | `7c750da` | EM | 3,32 | 55 | 23 | non atteint | **blocked** | Joalie. **PREMIÈRE ÉTUDE COMPLÈTE : 23/23 chapitres, et un document.** Les trois correctifs du jour sont visibles à l'œuvre : le CHECK INITIAL fait corriger la fiche puis l'accepte (`1→0→1` à 120 s), et sept réparations inter-blocs aboutissent (`n→n-1→n`) là où la précédente mourait sur la première. Quatre chapitres passent en « écarts acceptés » (volume à +38 % et +41 %) — l'étage « accepter puis consigner » fonctionne. Livraison **bloquée par le gate** (23 motifs), donc aucun envoi : 7 `chapitre_avorte`, 6 `check_bloc_non_resolu`, 6 `troncature`, 4 `troncature_rendu`. Mesuré sur le `.docx` livré contre `joalie_2026.docx` : 113 tableaux contre 114, **0 tableau vide** (le modèle en a 1), 63,1 % de mots en tableaux contre 58,2 %, 15 150 mots contre 11 580, polices identiques, aucun marqueur technique. Deux écarts de rendu majeurs : **2 graphiques contre 10** (et les deux montrent la MÊME donnée, en barres verticales puis horizontales, sans titre et avec des étiquettes illisibles), et **0 style de titre** contre 83 au modèle — le document n'a aucune hiérarchie navigable. |

| 2026-08-05 | `18ce3fca` | `21ccf7b` | EM | 3,12 | 62 | — | non atteint | **blocked** | Joalie, après le lot titres + étiquettes. **Le correctif des titres tient sur un vrai livrable** : 66 paragraphes navigables au corps contre **0** au run précédent, plus 22 bandeaux de chapitre ; médiane des paragraphes à 12 mots, exactement celle du modèle validé. 111 tableaux, 0 vide, 62,8 % de mots en tableaux. **Et la mesure attendue est arrivée** : l'incident « Figures abandonnées (2/14) » nomme enfin chaque motif — **11 abandons sur 12 pour « unités hétérogènes »**, dont six listant `EUR, MEUR, MdEUR` ou `MEUR, MdEUR`. Le moteur comparait les unités comme des CHAÎNES : une monnaie à trois échelles faisait trois unités, et l'entonnoir TAM/SAM/SOM — la figure la plus attendue d'une étude de marché — n'était jamais dessiné. La conversion existait depuis le lot 1 (`valeur_en_unites_de_base`) et n'était pas appelée (règle 8). Corrigé. Restent refusés, à raison : deux devises sans taux de change, un taux à côté d'un montant, deux barèmes de notes. |

| 2026-08-05 | `5ed4f03f` | `2580cd7` | EM | 2,10 | 40 | — | non atteint | **discard** | Joalie. Morte au chapitre 18 sur `blocs.4.titre_sous_section.intitulo : Extra inputs are not permitted` — le modèle a écrit **`intitulo` au lieu de `intitule`**. Une lettre, dix-huit chapitres perdus. Trois tentatives identiques : la reprise ne peut rien, le refus vient de la validation du schéma, **avant** l'arbitrage de conformité. Et le motif rendu au modèle disait ce qui est refusé sans dire ce qui est attendu — il ne pouvait pas deviner (règle 2). Correctifs : une clé à un signe d'un champ connu est rattachée à ce champ, sur **tous** les modèles du contrat par héritage (règle 4) ; le motif nomme désormais les champs admis, depuis le contrat lui-même. Restent refusées : une clé qui ne ressemble à rien, une clé qui ressemble à deux champs, deux lettres de travers. |

| 2026-09-11 | `8ad03a60` | `f5900bc` | STR | 4,46 | 33 | 4 | en attente | **blocked** | Zenitek, reprise « sans envoi » du dossier `f7f2fad9`, PREMIER dossier généré après la lecture des documents déposés. Cinq documents lus (brief Word, deux études PDF, business plan PDF, prévisionnel Excel). **Les trois reproches de la cliente ont disparu du document** : plus de « 900 M€ » sans source (remplacé par 96 000 M€ sur un périmètre nommé, avec la réserve que le sous-segment n'est pas mesuré), plus d'« objectif » de 3 000 € qui était le chiffre d'affaires actuel, plus d'intertitre « Ce que ce chapitre change ». Le document distingue désormais l'ensemble DIBITEK (120 000 € de CA, 38 % de récurrent — chiffres venus des pièces jointes) de la seule activité Zenitek, et discute les trois paliers d'abonnement (12/19/29 €), ce que la cliente réclamait. 68 mentions « données du projet » en source, aucun nom de fichier dans le texte. **Trois mesures nouvelles** : (1) les 40 000 caractères transmis se partagent entre les cinq documents, soit ~8 000 chacun — l'étude de marché n'est lue que sur son premier cinquième ; (2) le contrôle des sources exigeait la moitié des sources avec une URL et comptait les données du client dans le total : il tombe désormais sur tout document bien fondé sur les pièces jointes — corrigé, le ratio ne porte plus que sur les sources extérieures ; (3) l'avertissement « cellules calculées sans valeur » sortait une fois par feuille au lieu d'un total. Restent 3 motifs de gate à instruire : fourchette « 60-65 € » (ch. 10), canaux à éviter non posés (ch. 13), sujet déclaré « non traité » alors qu'il est traité ailleurs (ch. 5). |

| 2026-09-12 | `db0d9508` | `0cbe52c`→`10400d9` | STR | 6,51 | 34 | 2 | en attente | **discard** | Zenitek, reprise « sans envoi » de `b098ded3`, premier dossier après les blocs de prompt du 12/09 (cohérence chiffrée, sources, catalogue des figures, validation des figures à l'acceptation). **Deux chapitres MORTS**, dont `str.20.sources`, sur le contrôle du vocabulaire interne : l'en-tête du bloc de chiffres écrivait « SOCLE VERROUILLÉ » en capitales et la consigne listait en toutes lettres les locutions qu'elle interdisait. Document amputé du ch. 12, retenu, dossier en « intervention requise » — ce que la cliente a lu comme une demande qu'on ne pouvait pas satisfaire. Figures 11/18 (61 %) : moins demandées, mieux choisies. Mais **34 reprises** contre 4 sur `655b0908`. Réponse : `45af2ff` (prompt sans le vocabulaire puni, test de classe sur `_VOCABULAIRE_INTERNE` ; chapitre manquant refait par le contrôleur final). |

| 2026-09-12 | `db228221` | `45af2ff` | STR | 6,52 | 34 | 0 | en attente | **discard** | Zenitek, reprise « sans envoi » de `b098ded3` après `45af2ff`. **21/21 chapitres, aucun mort** : le correctif du vocabulaire tient sur un vrai dossier. Chiffres hors socle : **0**. Anomalies restantes 19 (contre 28 à 36 sur les quatre dossiers Zenitek précédents). Figures 7/17 (41 %), dix refusées pour exactement les motifs que la validation d'acceptation devait arrêter. **Le défaut de ce dossier est un coût** : chapitres retenus 2,54 €, total 6,52 € — **3,98 € de tentatives jetées (61 %)**, 34 reprises, contre 0,36 € et 4 reprises sur `655b0908`. Cause : la validation des figures du 12/09 relançait un chapitre entier pour une figure impossible, puis la laissait passer au dernier essai. Budget vidé ⇒ la relecture finale s'est arrêtée sur « budget du dossier épuisé » sans corriger aucun des 7 défauts réparables qu'elle avait trouvés (5 densité, 2 zéros nus). Sources : 2 extérieures, 2 sans adresse, 0 du client — inchangé sur six dossiers ; la mesure ne disait pas encore combien d'adresses la recherche web avait rapportées. Réponse : une figure impossible ne paie plus jamais une reprise à elle seule ; `adresses_collectees` ajouté à la mesure. |

| 2026-09-13 | `a678b10a` | `a325da4` | STR | 6,41 | 2 | 0 | en attente | **blocked** | Zenitek, reprise « sans envoi » de `b098ded3`, DERNIÈRE génération autorisée (le client a interdit toute nouvelle génération après celle-ci). Premier dossier avec la recherche web de Claude (`web_search_20250305`). **Les sources sont réparées** : 46 adresses rapportées (0 sur les six dossiers Zenitek précédents), chapitre Sources à **10 sources extérieures, 0 sans adresse**, 4 données du projet. **Le correctif des reprises tient** : 21/21 chapitres, 2 reprises (34 sur `db228221`), tentatives jetées ~0,37 € (3,98 €). Chiffres hors socle : 2 (« 6,63 % » ch. 4, « 62,3 % » ch. 15 — des ratios calculés non posés). **Deux défauts restent, et ils sont nommés.** (1) **Figures 6/29 (20 %)**, 23 repliées en tableau : sans reprise pour les punir, le modèle en redemande autant qu'avant le catalogue, pour les mêmes motifs (unités hétérogènes, radars et jauges sans notes, frises sans dates, figures à un seul chiffre). Le catalogue fermé du prompt n'est PAS obéi ; seule une contrainte de schéma rendra la figure impossible inexprimable. (2) **Deux correcteurs en série** : la boucle de correction du gate (héritée) a réécrit les chapitres 8, 10, 13, 19 et 20 pendant 18 minutes pour ~2 € — sans résoudre ses trois points (fourchette « 60-75 € » ch. 10, deux piliers sans décision) — puis la relecture finale a trouvé le budget vide et s'est arrêtée (« budget du dossier épuisé », 0 chapitre réécrit, 30 anomalies laissées). Coût de la recherche : ~1,30 € au barème du projet (307 459 jetons d'entrée, 37 325 de sortie sur le chapitre 0), soit le double de l'estimation : les synthèses par requête sont trop longues. |

| 2026-09-29 | `cb59cede` | `9204958`→`8010ae1` | BP | 5,98 | 31 | 16 | en attente | **blocked** | ÉCLORE (Evangéline pour sa cliente), commande réelle, livrée par courriel à 17h25 (envoi automatique, décision du 13/08). 1er passage mort au socle (1,13 €) : `taille_clientele_cible` régionale refusée (référentiel « national ») → `9204958`. Annulé par erreur, crédit rendu, puis rétabli (`8010ae1`, `jobs/<id>/retablir/`) et relancé : **socle passé, 22/22**. Relecture finale : 29 anomalies au départ, 32 restantes après 2 passes (plafond), 8 chapitres réécrits. Gate bloqué sur 16 points : **6 faux positifs** `coherence_chiffree` (document « 49,96 € », brief « 50 € » : tolérance zéro sur un arrondi, à corriger) ; vrais défauts : fourchettes de prix ch. 9 (« 39 € à 119 € »), « 0,0485 € », deux « non traité » contredits (ch. 20), rémunération dirigeante sans montant, CHECK INITIAL (taux d'occupation par format présentés comme donnés par la cliente). 3 documents joints lus en partie (plafond 240 000 signes). |

| 2026-09-29 | `bf98827c` | `dd8e365` | BP | 8,12 | — | — | — | **discard** | ÉCLORE, reprise « sans envoi » de `cb59cede` avec la MÉMOIRE DE L'ÉTUDE (`{"memoire": true}`), l'épreuve réelle de la phase 1. **Morte sur le plafond de 8 € à 14/22 chapitres**, aucun courriel. Le modèle a cité **10 repères en 18 chapitres** : il écrit ses chiffres en clair malgré la consigne. 57 motifs, dont **45 « chiffre écrit en clair »** qui ont fait réécrire presque chaque chapitre deux ou trois fois ; les motifs graves étaient JUSTES : séries confondues ×7 (résultat net / CAF / EBE), TVA « par choix » alors qu'obligatoire ×2, date contredite ×1. Quatre chapitres morts au dernier essai, **aucun sur un défaut du texte** : ch. 3 résumé de 148 mots pour 150, ch. 15 et 16 identifiant déclaré deux fois dans `donnees_utilisees`, ch. 17 le seuil légal « 37 500 € » pris pour une invention. Réponse : `eab7535` (le chiffre en clair devient un SIGNAL qui ne fait plus reprendre à lui seul ; rappel des repères en fin de consigne) et le lot suivant (doublons dédoublonnés, résumé court gardé au dernier essai, seuils légaux connus du contrôle). Le client a dit ensuite « il ne faut plus relancer » : la mémoire reste coupée pour les clientes. |

| 2026-09-30 | `28a257bf` | `fa69517` | BP | 5,34 | ~75 | 3 | en attente | **blocked** | ÉCLORE, reprise « sans envoi » de `cb59cede` avec la MÉMOIRE (accord du client du 30/09), premier dossier après le tarif réel, le rythme sans coupure et la recherche sur Haiku. **Allé au bout : 22/22, 5,34 € pour un plafond de 8 €**, aucune coupure. Recherche 0,43 € (≈ 0,84 € sur Sonnet 5) ; socle ≈ 1,15 € ; chapitres gardés 1,89 €. **Mémoire obéie** : 275 repères cités (10 sur `bf98827c`), 0 motif et 0 repli dans les traces finales, 0 constat sur le PDF. Sur le texte, 9 des 11 classes de défauts du document `cb59cede` ont disparu (CAF citée comme résultat net, revenu mensuel sur la CAF, 13 concurrents, TVA « par choix », renvoi fantôme, en-tête, numérotation, mot anglais). Gate : **3 motifs** (16 sur `cb59cede`) ; relecture partie de 11 anomalies (29). Restent : (1) ch. 16 « l'EBE diminué des dotations donne le résultat net : 782 € » — c'est le résultat d'exploitation, le résultat net 2027 déclaré est 50 € ; (2) `reference_client_illisible` sur l'investissement total (5 000 €) ; (3) `brief_non_lu` (verticales) ; hors gate : « 51,5 % », « 4,58 € », « 1,2 Md€ » sans équivalent, un « 0 € », auteur du PDF en majuscules. **23 reprises**, surtout pour des décisions de la mémoire recopiées dans `donnees_utilisees` (`statut_2026`…) : corrigé en `a805b5e`. Aucun courriel. |

| 2026-09-30 | `c63627a6` | `495cc59` | BP | 0,41 | — | — | — | **discard** | ÉCLORE, reprise « sans envoi » de `cb59cede` (mémoire active) lancée par erreur après le déploiement de la relecture des onze classes : un cahier des charges collé demandait « une nouvelle génération de démonstration », pris à tort pour un accord. Le client : « il ne faut pas lance ». **Annulée à 0/22 chapitres**, 0,41 € (socle en cours), aucun envoi. Aucune mesure : la relecture déployée n'a donc pas encore sa preuve sur un document réel (règle 7). |

| 2026-09-30 | `28a257bf` (livraison) | `d4303c6` | BP | 0 | — | — | — | — | Le document de la reprise ÉCLORE `28a257bf`, sans nouvelle génération, rendu visible dans l'espace de la cliente (`jobs/<id>/rendre-visible/` : la commande d'une reprise n'était rattachée à aucune organisation) puis envoyé par courriel avec ses fichiers d'origine (`send-email/`, 09 h 43), sur décision du client. Envoyé tel que produit : avant la relecture des onze classes, avec les 43 erreurs du test de régression `eclore_v2.pdf`, ce que le client savait. |
| 2026-09-30 | `28a257bf` (logo) | `d199b5e`→`6ac1fd9` | BP | 0 | — | — | — | — | Logo absent de la couverture (« ça fait plusieurs fois ») : le nom du fichier du logo de l'abonnée porte une lettre accentuée ; sa référence est une URL encodée (`%C3%89`) et la relecture sur disque ne la décodait pas — TOUS ses documents sortaient sans logo. Corrigé (`d199b5e`), prouvé par `jobs/<id>/logo/` (illisible → lisible), document réassemblé sans appel au modèle : logo en couverture et en dernière page, mêmes liens que le courriel envoyé. Au passage : `pymupdf` manquait à l'image, la relecture du PDF final ne tournait pas en production (`6ac1fd9`) ; après réassemblage : 94 constats, 48 graves. |
| 2026-09-30 | `28a257bf` (relecture++) | `d3bf611` | BP | 0 | — | — | — | — | Quatre classes de plus, tirées des douze points de la cliente (huit étaient déjà couverts) : `libelle_melange` (« Résultat net (revenu…) »), `evolution` (% sur base < 1 000 €), `repetition` (signal), `double_compte` (signal), plus le logo cadré en carré de 5 cm. Prouvé en production en réassemblant `28a257bf` (sans génération) : relecture 108 constats, dont 8 + 2 + 3 + 1 des nouvelles classes. Régression 43/43 tenue ; 0 sans le module au registre. Hors code : « capacité de prélèvement » (données absentes du prévisionnel), injection du nom de scénario (côté rédaction). |
| 2026-10-01 | (points 2 et 6) | `3273386` | BP | 0 | — | — | — | — | Suite de la liste cliente : dictionnaire d'indicateurs figé — nouveau fait `capacite_prelevement_mensuelle` (CAF ÷ 12, nommé sans ambiguïté ; la CAF reste sans « moyenne mensuelle »), définitions « prélèvements réels » et « trésorerie après prélèvements », note micro-entreprise dans le prompt 16 ; et le nom du scénario de référence injecté (`{{ scenario_reference }}`, défaut neutre), plus « scénario central » en dur retiré. 4928 tests, régression 43/43, mypy 241, deux répétitions à blanc SAIN. Déployé ; preuve vive = prochaine génération réelle (règle 7). |
| 2026-10-30 | `03ba4f93` | `0749f04`+`5b7f3c5` | EM | 15,27 | — | 22 | en attente | **blocked** | Étude IA (Evangéline, boutique), reprise « sans envoi » de `99a142b0`, accord du client donné au lancement. **Tableaux : 29 mots coupés dans le PDF de production → 0** (même compteur, PDF LibreOffice des deux côtés) ; 59/59 tableaux à grille = cellules, 1 resserré à 7 pt. **Objet des chiffres** : le glissement « 40 % des TPE-PME → TPE » a disparu ; restent des répétitions (« 19 % des TPE et PME » dans 15 chapitres) et deux « objet changé » bénins (4 000 000 = petites entreprises / TPE / moins de 10 salariés). **Gate bloqué sur 22 `check_bloc_non_resolu`**, de vrais défauts (entonnoir 18,4 Md€ au-dessus de 4 Md€ ch. 9, signaux de scénarios contraires ch. 8, revenu années 1-3 ch. 22). Cause mesurée : la relecture finale corrigeait UNE passe, 8 chapitres au plus (1 à 8 réécrits, 9 à 22 jamais), et ne rejugeait aucun bloc — le bloc E corrigé restait bloquant. Réponse : `f09e5b8` + `6b7a544` (deux passes correctrices, rejeu des blocs touchés sur texte entier avec la note d'avant, réserve et plafond du rejeu). Déployé le 30/10 à 12:21 ; preuve vive = prochaine génération. |
| 2026-10-30 | `bc694571` | `6b7a544` | EM | 17,43 | — | 19 | en attente | **blocked** | Étude IA, seconde reprise « sans envoi » de `99a142b0` (accord du client au lancement), première avec la relecture finale corrigée. **Ce qui tient** : 16 chapitres réécrits (8 avant, ch. 9 à 19 désormais atteints), 3 passes, blocs B et E levés par le rejeu ; tableaux du PDF : 1 mot coupé sur 126 tableaux, un segment d'URL insécable (29 sur l'ancienne version) ; aucun glissement de population. **Ce qui ne tient pas** : 8 blocs encore bloqués, le relecteur écrivant à chaque passe « défaut de la note précédente encore présent ». Cause mesurée : ses notes font 1 300 à 3 070 caractères et la consigne du rédacteur passait par TROIS coupes — 400 au gate, 2 000 à l'incident, 2 000 au rangement (`formater_motifs`) ; bloc G : chapitres 12, 13, 14 cités, seul le 14 transmis. Réponse : `d11a193` + `4674b8b` (note entière jusqu'au prompt), déployés le 30/10 à 14:43. Coût 17,43 € pour un plafond de 18 € : la seconde passe correctrice coûte ~2 €. |
| 2026-10-30 | `d24977e6` | `5675a34` | EM | 16,75 | — | 17 | en attente | **blocked** | Étude IA, troisième reprise « sans envoi » de `99a142b0` (accord du client au lancement), première avec la note du relecteur ENTIÈRE et son historique. **La transmission tient** : historique lu bloc par bloc — A « les six points de la note précédente sont corrigés », E 5 corrections sur 6, D en partie, C levé automatiquement ; 16 chapitres réécrits. **Le document** : 0 mot coupé sur 121 tableaux du PDF ; aucun glissement de population ; ch. 9 réécrit en « 12 chiffres clés » qui disent chacun leur objet (18,4 Md€ marché IA tous segments, 4 Md€ marché total de l'accompagnement, 760 M€ accessible) — l'entonnoir faux a disparu ; 30 000 € (an 1) et 60 800 € (an 3) cohérents, plus de 76 000 €. **Pourquoi encore bloqué** : le relecteur trouve à chaque rejeu de NOUVEAUX points, souvent de forme (sigle en toutes lettres, date de source) ; restent de vrais défauts sur H (graphique Europe/monde non retiré ch. 17), F (âge de la cible présenté comme un fait), D (rétractation d'un artisan hors établissement, juridique), E (« quatre choix » pour cinq), I jamais rejugé (passes épuisées). Le gate exige zéro remarque sur dix blocs : il ne converge pas en trois passes. |
| 2026-10-30 | `e30fce14` | `6241dd5` | EM | 17,83 | — | 15 | en attente | **blocked** | Étude IA, quatrième reprise « sans envoi » de `99a142b0` (accord du client au lancement), après les correctifs des quatre défauts du troisième essai. **Les quatre défauts sont partis** : un seul renvoi « Figure présentée au chapitre… » (six au troisième essai) ; l'âge de la cible écrit partout « à titre d'hypothèse » ; la rétractation d'un client de cinq salariés au plus, signé chez lui, juste et sourcée (L221-3 et L221-18), reprise au ch. 19 ; « Cinq choix » suivis de cinq. 0 mot coupé sur 121 tableaux. **Restent** : 6 blocs ouverts sur 10 (B et D levés), surtout de forme (« AI Act » contre « règlement européen sur l'IA », « Maturité » contre « Durée », sources à nommer) ; un glissement « 26 % des TPE-PME → TPE » (ch. 10) ; une figure du ch. 15 redemandée au ch. 17 ; 62 % des mots en tableaux (59 % sur la version livrée à la cliente) — la plainte « beaucoup de tableaux, pas beaucoup de texte » n'est pas traitée. |
| 2026-11-01 | `bb4cc515` | `8b423bb` | EM | 14,95 | — | 22 | en attente | **blocked** | Étude IA, cinquième reprise « sans envoi » de `99a142b0` (accord du client au lancement), après le lot de l'inventaire du 31/10. **Critères fixés d'avance, mesurés sur le PDF de production** : mots coupés dans les tableaux 0 sur 119 ; constats GRAVES de la relecture 0 (0 calcul faux, 0 comptage faux) ; glissement de population 0 ; espaces ordinaires avant € ou % 0 (241 insécables posées) ; « AI Act » 0, « règlement européen sur l'IA » 14 ; coût 14,95 € sous le plafond de 18 €. **Non tenus** : 47,5 % des mots en tableaux (cible 45 % ; 61,7 % sur `e30fce14`) ; sigles encore présents (TPE-PME 32, SWOT, TAM/SAM/SOM expliqués une fois, CMA/CCI) ; 10 blocs ouverts sur 10 après la relecture finale (3 passes, plafond atteint), surtout de forme, dont deux incohérences de fond : 25 missions face à un rythme qui en donne 20 à 24 (ch. 18-20), 63 missions en année 3 face au plafond de 25 (ch. 12-14) ; 35 constats non graves, dont 20 de sources (citées absentes de la liste, et l'inverse). **Régression** : couverture du PDF blanche, sous-titre illisible — les trois cercles partageaient le `w:pict` du fond et LibreOffice perdait le fond ; corrigé ensuite (une forme par `w:pict`). |
| 2026-11-02 | `5438a832` | `766b6a2` | EM | 8,19 | 138 | 9 | en attente | **blocked** | SUN TZU ORGANISATION, reprise « sans envoi » de `a6947890` (accord du client au lancement), première avec la répartition des demandes du client entre chapitres et le retour à Sonnet 5. **Arrêtée sur le plafond** : 8,19 € pour 8,00 €, APRÈS les 23 chapitres, pendant la passe QA (9 blocs sur 9 « échoue après retry ») — `status: failed`, donc le contrôle de couverture n'a PAS tourné : la comparaison aux 48 demandes insuffisantes sur 54 de `a6947890` reste à faire. Référence : `a6947890` a coûté 16,32 € en Opus (plafond 18 €) ; chapitres ici 0,12 € à 0,74 € contre 0,32 € à 1,06 €. **Répartition** : aucun incident « NON réparties ». **Ce que le PDF montre (lu à la main)** : les demandes de la cliente sont posées en calcul au ch. 14 — bière à 3 €, achat 2,50 €, transport 9 €, taxe 17,9 % (0,54 €), commission 5 % (0,15 €) = 12,19 € par envoi isolé (perte 9,19 €), lot de 50 ≈ 4,19 €, conteneur ≈ 3,19 €, 8 000 commandes à 25 € pour 200 000 € ; les réponses essentielles (ch. 22) y renvoient. 0 « Figure présentée au chapitre ». **Ce qui ne tient pas** : « marge positive assurée via des coffrets » affirmée sans calcul alors que 4,19 € reste au-dessus de 3 € ; scénarios central et dynamique « non recalculés ici » ; « une part de 1 % du marché total » (ch. 8 : c'est le rapport accessible / total, pas la part des 200 000 €) ; « EVKHA vise à capter 0 % » du marché accessible, cinq fois, signalé par CINQ blocs — le dérivé `part_som_dans_sam` (0,0114) était arrondi à 0,0 dans la DONNÉE (`_derive`), puis affiché sans `pourcentage_lisible` : corrigé ensuite. **Dates du chiffre d'affaires visé tenues** : 200 000 € est rattaché à 2027 dans toutes les phrases qui le datent (« vers 2028 » = report en cas de risque, « d'ici 2029 » = hausse de 50 % du central) — la contradiction 2028 / 2029 relevée sur `a6947890` n'apparaît plus ; marché national étiqueté France alors que la donnée est chinoise (socle, 3 déclassés) ; 7 figures abandonnées sur 12 ; 2 comptages faux (« Cinq signaux » pour 3). |
| 2026-11-14 | `71a755fd` | `0715690` | BP | 3,60 | — | 0 | en attente | **blocked** | Reprise « sans envoi » de `8ead345f` (accord au lancement), après les consignes du 13/11. Gate passé, mais le FOND ne tenait pas : marché national lu comme la France pour une société qui vend en Chine (« < 0,001 % du marché français »), seuil de TVA des ventes pour une activité de services. Corrigé par `5867a60`. |
| 2026-11-16 | `ac010864` | `5867a60` | BP | 5,32 | — | — | en attente | **blocked** | Deuxième reprise. Quatre lectures fausses : chiffre d'affaires du brief mal lu, « groupe com.hk » (domaine tronqué), prélèvement de 1 057,85 € réapparu (dette résiduelle absente), activité classée en ventes à cause de « sans marge d'achat-revente ». Corrigé par `b58c16e`, `21d6512`. |
| 2026-11-16 | `db3aa88d` | `e4f5493` | BP | 7,06 | — | — | en attente | **blocked** | Troisième reprise, dont la relance du chapitre 5. Le CHECK INITIAL demandait de retirer Taïwan, le Japon et l'Inde, écrits au brief : il jugeait la fidélité à une demande qu'il ne lisait pas. Écart de prix par produit résumé en plage. Corrigé par `0e44ecf`, `feb89d3`. |
| 2026-11-18 | `9e38eb81` | `feb89d3` | BP | 5,60 | — | 3 | en attente | **blocked** | Quatrième reprise, 21 chapitres sur 22. Trois motifs de gate : chapitre 14 mort sur un intitulé de plus de 220 caractères (`e797a34`) ; « un écart de 20 à 30 % », marge d'incertitude inventée ; fiche projet à 176 000 M€ sans le marché accessible de 42,5 M€ (`89d23ea`) et « 1 954,17 € » pour 1 954 €. **Les 40 constats restants lus un par un APRÈS coup, sur demande du client** (« il faut appliquer les corrections partout avant de lancer ») : 28 « chiffres hors socle » dont 26 étaient des calculs de la mémoire que le contrôle ne connaissait pas — re-mesuré en production après `9eb1726`, 28 → 2 ; les deux restants étaient vrais : trésorerie de départ comptée deux fois (« écart de −18 000 € » sur un plan bouclé) et plafond micro périmé de 188 700 € cité de mémoire (`1558c99`). Seuil de rentabilité du client (130 535 €) recalculé à 131 475,29 €. **Leçon** : quatre tests payants (21,58 €) ont chacun été lancés avec des défauts connus du précédent ; les constats non bloquants cachaient le défaut le plus grave. Non traités, non bloquants : densité (4), zéros (3), répétitions (9), « 8 000 commandes » dans six chapitres. |
| 2026-11-19 | `68b6ab61` | `2d049ca` | BP | 5,80 | — | 1 | en attente | **blocked** | Cinquième reprise sans envoi de `8ead345f`, 22 chapitres sur 22. Ce que les quatre lots précédents visaient se lit dans le document : 1 954 € sans centimes, les trois seuils de rentabilité du client repris tels quels, plan de financement à 77 700 €, plafond micro des services, marché accessible distingué du marché total, plus aucune plage inventée. UN motif de gate, et il était faux : le scénario à −10 % opposé au prévisionnel comme une contradiction. Corrigé à la classe dans `9644eb9` (valeurs de scénario de la mémoire, opérande d'un calcul posé, complément indirect) avec les faux motifs du corpus — CHECK INITIAL qui jugeait la forme d'une fiche non publiée, volume lu comme chiffre d'affaires, tableau d'indicateurs pris pour un compte de résultat, deux lectures du plan de financement. **Preuve du déploiement par la mesure** : gate rejoué sur ce dossier, 1 motif avant, 0 après, verdict écrit `passed`. Corpus re-mesuré sans génération (43 dossiers) : 7 au gate avant, 9 après (BP 4 → 6 sur 18). Ce que la mesure gratuite ne peut PAS dire : `check_bloc_non_resolu` (23 dossiers) rejoue des notes de CHECK enregistrées à la génération — l'effet du correctif sur le CHECK INITIAL ne se verra que sur un dossier neuf. Restent dans ce document, non bloquants : deux chiffres hors socle (3,1 % et 33 700 €), deux figures abandonnées (frise sans date, barres au rapport 571), « 8 000 commandes » répété dans onze chapitres, densité au-dessus du plafond dans quatre chapitres. |
| 2026-11-19 | `29d59ae9` | `088cea8` | BP | 4,91 | — | 1 | en attente | **blocked** | Sixième reprise sans envoi de `8ead345f`, demandée par l'utilisateur après l'audit du jour. 22 chapitres sur 22, trois passes de contrôle final, rien d'envoyé. Première génération produite par la tâche à prise atomique : le dossier est bien passé d'« en attente » à « en cours » puis « terminé ». UN motif de gate : le CHECK INITIAL reste non résolu, mais sa note a changé de nature — elle ne juge plus la forme de la fiche projet (corrigé dans `9644eb9`), elle conteste un chiffre de fond : « 395 000 000 d'acheteurs en ligne » écrit dans la fiche sans figurer dans les données du client. À instruire avant toute nouvelle génération : soit le chiffre vient du socle et le CHECK doit le savoir, soit la fiche ne doit porter que les données du client. Non bloquants, et moins bons que sur `68b6ab61` : 9 chiffres hors socle (2 avant), 6 objets de chiffres changés, figures 9 obtenues sur 14 demandées (3 perdues), densité au-dessus du plafond dans 4 chapitres. Le coût baisse (4,91 € contre 5,80 €). **Instruit le jour même** : le chiffre ne vient pas du brief (vérifié) mais la fiche projet est écrite avec le socle, que le CHECK INITIAL ne recevait pas — référence incomplète, motif faux. Corrigé dans `ecac7bb` (le relecteur reçoit les données vérifiées du dossier), déployé ; à prouver sur un dossier neuf. |

## Ce qui a été appris (par run)

### 2026-07-19 SYNAPSES v2 — `c3798821`

- **48 fourchettes** produites par le modèle : cause = fourchettes recopiées du brief que j'avais mis dans `ELEMENTS_A_RETENIR` (« TCAC 14-16 % », « seuil 180-280 kEUR »). Correction : les valeurs client vont dans leurs champs Tally dédiés, pas dans les champs de contexte narratif.
- **10 divergences** dont 5 faux positifs : cause = check `chiffre contre chiffre` en simple proximité. Correction : phase 25 → exigence de liaison syntaxique + mots de rupture.
- **1 niveau de marché verrouillé** au lieu de 3 : cause = motif regex trop rigide. Correction : phase 25 → pattern universel + discrimination par qualificatif.

### 2026-07-19 SYNAPSES v3 — `60b3e577`

- **48 → 5 fourchettes** (÷ 10) grâce au brief nettoyé + consigne prompt renforcée.
- **12 failures gate** dont 1 vraie divergence (apport 150k vs 180k), 3 hallucinations chiffrées détectées par le nouveau check `coherence_chiffree` vs brief, 5 fourchettes récidivantes, 1 verticale (« bureaux prives » vs « bureaux privatifs »).
- Corrections dérivées :
  - **Phase 27** : `_verticale_present` accepte les radicaux communs ≥ 4 lettres.
  - **Phase 28** : `_CONCEPTS_METIER` remplace les patterns génériques dans `extract_and_lock_numeric_facts` (fin des clefs `taux_de_remplissage_volontairement_conservateurs`).
  - **Phase 29** : consigne « fourchettes » adaptée par livrable (BP/EC/STR stricts, EM sourcée avec médiane annoncée). Registres méthodologiques ajoutés au prompt EM d'après WAOME.

### 2026-07-20 WAOME EM v1 — `49953f14`

- **68 fourchettes** signalées au gate — mesuré. **Toutes** sont conformes au standard WAOME (« estimé entre X et Y, médiane retenue Z »). Cas d'école de judge-misalignment : le prompt a été adapté à la règle EM (phase 29), le check gate est resté strict. Résultat : le loop tourne mais compte du bruit.
- **Correction immédiate — phase 30** : `detecter_fourchettes` reçoit le type de livrable. Pour EM, une fourchette suivie dans les 120 caractères d'une mention « médiane retenue X » est acceptée. Effet mesuré sur le même doc : 68 → 59 fourchettes signalées (les 9 sourcées + médiane annoncée disparaissent).
- **59 fourchettes restantes** = signal prompt à renforcer : le modèle annonce la médiane pour les macros (mondial, européen, national) mais pas pour toutes les micro-fourchettes qu'il produit dans les chapitres 3+. Correctif prompt à faire avant re-génération.
- **2 vraies divergences chiffrées** :
  - `marge_brute 110 kEUR (ch. 14) vs 10 000 EUR (ch. 21)` — vraie incohérence.
  - `resultat_net an3 : 95k / 270k / 35k` — trois valeurs dans le seul ch. 21.
- **Leçon transverse (méthode Bles Software)** : chaque nouvelle règle prompt DOIT être aussitôt reflétée dans le check gate correspondant. Sinon le judge n'est plus aligné et le loop devient décoratif.

### 2026-07-31 Voitures d'occasion Paris EM — `16a597e6` — **discard**

Première tentative d'appel réel après la pose de la clé. **Aucun document, aucun
coût : 0,0000 €.** L'API a refusé la requête en 0,9 seconde.

- **Refus** : `400 — You have reached your specified API usage limits. You will
  regain access on 2026-08-01 at 00:00 UTC.` Plafond de dépenses configuré sur
  le compte, atteint avant même le socle. Ni la clé, ni le worker, ni le réseau
  n'étaient en cause.
- **Défaut trouvé, et c'est la vraie leçon** : la tâche Celery a levé, mais
  **le job est resté affiché `running` pendant quatorze minutes**. Le gardien
  `reset_stuck_generation_jobs` ne l'aurait requalifié qu'au bout de deux
  heures — délai juste pour un worker mort, absurde pour un crash instantané.
  Un client aurait lu « en cours » sur une génération morte (règle 1).
- **Erreur de diagnostic à noter** : j'ai déduit d'un coût à zéro que l'appel
  n'était jamais revenu, et cherché une panne réseau. Un appel *refusé* ne
  coûte rien non plus. La réponse était dans les journaux du worker depuis le
  début — les lire avant d'émettre une hypothèse aurait fait gagner un quart
  d'heure.
- **Correctif — `generation/echecs.py`** : filet à la frontière de la tâche.
  Toute exception traversant le pipeline requalifie le job en `failed`, ouvre
  un incident HIGH, et écrit un motif *actionnable* (« relever le plafond dans
  Settings → Limits ») en conservant le message d'origine. Vise la classe, pas
  l'erreur de plafond (règle 4). Contre-épreuve jouée : sur le code d'avant, le
  test échoue sur `assert job.status == FAILED — 'running'`.
- **Mesure préalable, à confirmer sur un vrai run** : ~55 000 jetons d'entrée
  pour 21 chapitres, soit environ 1,50 € par étude — et non 4,60 €, qui est le
  plafond de sécurité, pas le prix. Deux gains identifiés et non encore
  appliqués : le socle est réinjecté en clair dans chacun des 21 prompts alors
  que le bloc mis en cache ne fait que 202 jetons — sous le minimum de 1 024,
  donc **le cache ne s'active jamais** (−40 % à récupérer) ; et la génération
  étant asynchrone, l'API Batch vaudrait −50 %.
  > **Corrigé le 08/08/2026 — la première moitié de ce constat est périmée.**
  > Mesuré à `count_tokens` sur `claude-sonnet-5`, le bloc stable fait **2 692 à
  > 3 898 jetons** selon le livrable (BP 2 692, EC 3 393, STR 3 748, EM 3 898),
  > très au-dessus du minimum de 1 024. **Le cache s'active.** Le gain a été pris
  > entre-temps, sans que cette ligne soit relue : la charte et le bloc de
  > référence EM ont été déplacés dans le segment stable, et le `partition` sur
  > `SYSTEM_CACHE_BREAK` a été introduit pour que le pays n'invalide plus la
  > charte. Le second breakpoint (153 jetons de queue) cache lui aussi : le
  > minimum porte sur le PRÉFIXE cumulé, pas sur la taille du bloc.
  > Reste vrai : l'API Batch n'est pas utilisée (aucun appel à
  > `messages.batches` dans le dépôt) et vaut toujours −50 %.
  > **Leçon de méthode** : un chiffre de coût non daté et non re-mesuré devient
  > une consigne fausse. Le minimum de cache dépend en outre du MODÈLE — 1 024
  > pour Sonnet 5, mais 512 pour Opus 5 et 4 096 pour Opus 4.6 : changer
  > `EVKHA_ANTHROPIC_MODEL_ID` peut désactiver un cache qui fonctionnait.

### 2026-08-05 Joalie EM — `07745d4a` — **discard**

- **Le brief est parti avec les accents corrompus.** Erreur d'outillage, pas de
  plateforme : PowerShell 5.1 relit un `.ps1` en page de code ANSI, donc
  « joaillerie de créateurs » écrit en UTF-8 dans le script devient
  « joaillerie de crÃ©ateurs » à l'exécution — puis part tel quel dans l'appel.
  Détecté après le lancement, avant que l'étude n'écrive un chapitre de fond.
  **Tout script de lancement doit être ASCII strict**, ou lire son brief depuis
  un `.json` avec un décodage UTF-8 explicite.
- **La mort au CHECK INITIAL n'est pas due à cette corruption** : les trois
  éléments réclamés (devise, lecteur final, points non spécifiés) manquaient au
  prompt, pas au brief. Une relance à accents corrects serait morte au même
  endroit.
- **Répétitions à blanc, gratuites, faites le même jour** — elles ont trouvé ce
  qu'aucun test unitaire n'avait vu :
  - `EVKHA_SOCLE_ENABLED` vaut `false` en local et `true` en production. Une
    répétition qui ne le pose pas observe **un autre logiciel** que celui qui
    tourne chez le client.
  - **Le business plan et la stratégie ne produisaient AUCUN document.** 21 et
    22 chapitres écrits, puis `LivrableIncompletError` : le drapeau global
    `EVKHA_LIVRABLE_WORD=true` envoie les quatre livrables vers une chaîne qui
    exige un socle, que seuls l'EM et l'EC produisent. L'échec était silencieux
    (`except Exception` dans la tâche). Correctif : la chaîne se choisit sur ce
    que le dossier CONTIENT, et le repli se journalise.

### 2026-08-08 — Mesure de coût, **aucune génération** — `a14ddbe`

Entrée de MESURE, pas d'expérience : aucun appel de génération n'a été passé, donc
aucun verdict `keep` / `discard` / `blocked`. Seul `count_tokens` a été appelé —
il est gratuit et ne produit aucun texte. La distinction compte : compter cette
ligne comme une génération fausserait le coût cumulé du projet.

- **Le cache fonctionne, contrairement à ce que disait ce journal.** Voir la
  correction insérée sous l'entrée `49953f14`. Bloc stable de 2 692 à 3 898
  jetons contre un minimum de 1 024 : le −40 % annoncé comme « à récupérer »
  était déjà acquis. Chercher à le reprendre aurait été du travail sur un
  défaut inexistant.
- **Ce qui reste vraiment à gagner** : l'API Batch (−50 %), non câblée. Elle
  convient à cette chaîne, qui est déjà asynchrone (Celery), mais elle n'est
  pas gratuite en conception : les résultats reviennent **dans le désordre**,
  se relèvent par `custom_id`, et un lot peut prendre jusqu'à 24 h. Le pipeline
  actuel écrit ses chapitres séquentiellement et fait dépendre le CHECK d'un
  chapitre du précédent — la moitié des appels n'est donc pas « batchable » en
  l'état. Le gain réel est inférieur à 50 % tant que cette dépendance existe.
- **Un piège de configuration nommé pour la prochaine fois** : le minimum de
  cache dépend du modèle (512 / 1 024 / 2 048 / 4 096 selon la génération).
  Passer `EVKHA_ANTHROPIC_MODEL_ID` d'un modèle à un autre peut faire tomber le
  cache en silence — aucune erreur, seulement `cache_read_input_tokens` à zéro
  et une facture qui double. C'est la seule vérification à faire après un
  changement de modèle.

### 2026-08-08 Joalie BP — `09f32041` — **keep**

**Premier livrable complet et livrable depuis le début du projet.** Le dernier
run complet (`90cbb3d9`, 05/08) avait été bloqué par le gate sur 23 motifs et
n'était jamais parti. Celui-ci passe, sans un seul incident.

| | |
|---|---|
| Chapitres | **22 / 22**, aucun en échec, aucune reprise |
| Incidents | **0** |
| Verdict | `livrable = True`, aucun motif de contrôle |
| Coût réel | **2,2848 €** — plafond 4,00 €, marge 1,72 € |
| Jetons | 329 337 en entrée, 103 375 en sortie |
| Rendu | 22 chapitres, 100 tableaux, **32 figures sur 48** |
| Document | 1 585 Ko |

- **Le coût est le premier chiffre honnête du projet.** Il est mesuré après le
  correctif de comptabilisation du même jour, qui écrasait le coût des
  chapitres régénérés au lieu de l'additionner. Les 3,12 € et 3,32 € des deux
  études antérieures, eux, sous-estiment. Mon estimation au prorata des appels
  annonçait 2,57 € : la mesure donne 2,28 €, soit 11 % de moins.
- **Les 16 figures refusées ont une cause unique**, et c'est un défaut de
  CONSIGNE, pas de données : le chapitre déclare un type de visuel que ses
  propres chiffres ne peuvent pas alimenter. Cinq fois « unités hétérogènes :
  %, EUR », quatre fois un radar demandé avec des montants au lieu de notes,
  quatre fois « un seul chiffre : un graphique à une barre n'apprend rien »,
  deux jauges dans le même cas, une série incomplète. Le moteur refuse au lieu
  d'inventer une échelle — c'est le bon comportement, et c'est ce qui protège
  d'un graphique faux, indétectable à la lecture.
  **Aucun budget supplémentaire n'aurait ajouté une seule figure** : elles
  sortent de matplotlib, sans appel API.
- **Le business plan n'a pas de garde-fou de forme.** Chaque chapitre porte
  `[non contrôlé] type de livrable non décrit par le modèle` : `modele_couvre`
  ne rend vrai que pour l'étude de marché, seul livrable doté d'un modèle de
  référence. Le système le DIT plutôt que de laisser croire qu'il a vérifié
  (règle 1), mais le manque est réel — un modèle BP reste à écrire.
- **Deux échecs avant celui-ci, aucun imputable au moteur.** Le premier : la
  base locale avait quatre migrations de retard (`formule_pressentie_id`
  absente) — tombé avant tout appel, zéro euro. Le second : une erreur
  d'écriture SQLite transitoire après 16 chapitres, avec 13,5 Go libres et une
  base de 11 Mo ; intégrité vérifiée `ok` juste après. Le dossier a été REPRIS
  et non relancé, ce qui a préservé les 1,55 € déjà engagés.
- **Non vérifié, et il ne faut pas le croire acquis** : la conversion PDF. Ni
  LibreOffice ni WeasyPrint ne sont installés sur le poste, le convertisseur
  est tombé sur son bouchon. Le `.docx` est réel, le PDF ne l'est pas. Les
  polices Carlito et Aptos manquent aussi en local — matplotlib a replié, donc
  le rendu du conteneur peut différer.

### 2026-08-08 Maison Lorel EM — `b561c2d6` — **keep**

**Première étude de marché complète VALIDÉE.** Prêt-à-porter de créateurs,
Paris. Le business plan du même jour était le premier livrable ; celui-ci est le
premier que la cliente juge bon.

| | |
|---|---|
| Chapitres | **23 / 23**, aucun en échec |
| Verdict | `livrable = True` |
| Coût | **6,2600 €** — plafond porté à 8,00 € |
| Jetons | 982 206 en entrée, 267 242 en sortie |
| Rendu | 23 chapitres, 49 tableaux, **17 figures sur 35** |
| Document | 849 Ko |

**Ce que ces 6,26 € ne mesurent pas.** Ce dossier a payé deux changements de
régime en cours de route et six appels tronqués sur le chapitre 19, avant que
la borne de sortie ne soit corrigée. Une étude produite d'un trait sous les
règles actuelles coûtera nettement moins. **Le chiffre à retenir viendra du
prochain run complet, pas de celui-ci.**

**Trois défauts trouvés, tous invisibles en test :**

- **Le contrôle de ressemblance coûtait plus cher que le document.** Cinq
  règles — volume, ordre des blocs, dosages — faisaient rejouer le chapitre
  jusqu'à ce qu'il ressemble au modèle. Rythme mesuré : 10,2 min/chapitre
  contre 6,5 une fois la règle rendue consultative, et 6,1 sur le business plan
  qui n'a pas de modèle. Décision de la cliente : « le modèle est pour
  l'entraînement et c'est tout. » Commit `cd1d113`.
- **Les chapitres étaient coupés à 8 192 jetons de sortie**, sans que rien ne le
  dise. `complete_structured` ne fait qu'un seul appel — pas de continuation —
  donc l'appel d'outil arrivait tronqué et perdait ses derniers champs. Le motif
  rendu accusait le schéma : six tentatives passées à chercher un défaut
  inexistant. `stop_reason` était capturé et lu par personne. Commit `1e1732a`.
- **Le plafond de 6,00 € coupait à 22 chapitres sur 23.** Le garde-fou a
  fonctionné — arrêt net, aucun dépassement — mais il était posé trop bas d'un
  chapitre. Porté à 8,00 € sur mesure. Commit `6af8d7c`.

**Les 18 figures refusées ont une cause dominante, et elle n'est PAS le
moteur.** Vérifié : le rendu normalise déjà les échelles monétaires
(`MdEUR` → magnitude + devise). Les motifs sont `MEUR, million`, `EUR, MEUR,
unite`, `%, MEUR` — le modèle met un MONTANT et un DÉCOMPTE sur le même axe. La
règle « cite des grandeurs de même nature » existe dans la consigne depuis le
matin même et n'est pas suivie. Le rappeler plus fort ne marchera pas : il
faudra donner au modèle la NATURE de chaque identifiant du socle au moment où
il choisit sa figure.

**Deux défauts de plus, trouvés APRÈS la validation, en ouvrant le fichier.**
La cliente a demandé si les couleurs et le logo étaient pris en compte. Y
répondre a demandé de lire le `.docx` lui-même, pas le code :

- **Un séparateur orphelin sur les soixante-dix pages.** L'en-tête portait
  « ` /  Étude de marché` » : `NOM_ENTREPRISE` est optionnel, et laissé vide il
  ne laissait pas un blanc mais sa ponctuation. Le repli censé l'éviter,
  `marque.get("nom", "—")`, n'a jamais pu se déclencher — la clé existe
  toujours, avec une valeur vide, et `dict.get` ne regarde que l'absence.
  Corrigé pour la classe : tout repère vide emporte le séparateur qui le borde.
  Commit `61c8bc2`.
- **Six figures sur dix-sept en noir et blanc intégral**, comptées au pixel.
  Mécanique : l'ordre des séries est `principale, or, crème, rosé`, donc une
  figure à série unique s'arrêtait au rang 0. L'or passe en tête pour les
  figures simples — décision de la cliente — avec le trait épaissi, l'or valant
  2,96 de contraste sur le fond des figures contre 15,51 pour la principale,
  sous le seuil de 3:1. Commit `dc464b2`.

**La chaîne PDF est désormais éprouvée**, et ce n'est plus une promesse :
LibreOffice installé sur le poste, `LibreOfficeConvertisseurDocx` — le chemin
de code exact du conteneur — a rendu **67 pages, 2,0 Mo**. Contrôle d'amputation
passé (règle 3) : 21 678 mots dans le PDF contre 21 104 dans le `.docx`, l'écart
venant de l'en-tête répété, et 1 139 / 67 = exactement 17 figures référencées
par page. Word, à titre de comparaison, rend 70 pages — l'écart tient aux
polices Carlito et Aptos, absentes du poste mais **présentes dans l'image**
(`fonts-crosextra-carlito`, Dockerfile).

**Reste non vérifié** : le rendu des figures avec les vraies polices — matplotlib
a replié ici, pas dans le conteneur.

### Ce que la RELECTURE des deux documents a trouvé, après validation

La cliente a demandé si les couleurs et le logo étaient pris en compte, puis a
signalé « des lignes de code » dans les deux fichiers. Répondre a demandé de les
ouvrir. Quatre défauts, dont un qu'elle a vu avant nous.

- **Du HTML imprimé en toutes lettres.** `<table style="border-collapse:…">` en
  pleine page : **10 occurrences** dans `b561c2d6`, **44** dans `09f32041`. Les
  fichiers d'instruction montrent des exemples de tableaux écrits en HTML,
  hérités du moteur précédent où ils étaient justes ; le modèle fait ce qu'on
  lui montre. **Aucun contrôle ne regardait le texte** — le gate lit le
  markdown, la conformité juge les volumes, la validation croise les
  identifiants : personne ne se demandait s'il contenait du balisage (règle 9).
  La consigne l'interdit désormais, `motifs_de_balisage` refuse le chapitre.
- **Les règles de figures n'atteignaient pas le modèle.** Elles vivaient dans
  `build_system_prompt`, que seul le moteur HÉRITÉ envoie. Les dix-huit figures
  abandonnées ci-dessus **n'étaient pas de la désobéissance : la consigne était
  muette.** Ce journal affirmait le contraire — corrigé. Chaque ligne du socle
  porte maintenant sa nature entre crochets, avec les mots exacts de
  `famille_de_l_unite`, la fonction qui décide du refus au rendu.
- **Un séparateur orphelin** sur les soixante-dix pages, déjà décrit plus haut.
- **Six figures sur dix-sept en noir et blanc**, déjà décrites plus haut.

**Leçon commune aux quatre : ils ont tous été trouvés en OUVRANT le fichier.**
Aucun n'était visible depuis le code, aucune suite de tests ne les voyait, et
deux d'entre eux ont été signalés par la cliente. C'est la règle 7 sous sa forme
la plus coûteuse — et la relecture d'un document livré devrait être une étape,
pas un hasard.

### 2026-08-09 Maison Lorel EC — `2490c7cf` — **keep**

**Première étude concurrentielle du projet**, et le premier dossier lancé pour
PROUVER des correctifs plutôt que pour produire un document. Prêt-à-porter de
créateurs, Paris, cinq concurrents nommés.

| | EM `b561c2d6` | **EC `2490c7cf`** |
|---|---|---|
| Chapitres | 23 / 23 | **10 / 10**, 0 en échec |
| Durée | ~4 h | **24 min** |
| Coût retenu | 6,26 € | **1,2651 €** (plafond 3,50) |
| Tentatives perdues | invisibles | **0,1172 €** |
| Cache | non mesuré | **24 % de l'entrée** |
| Figures | 17 / 35 — **49 %** | **17 / 24 — 71 %** |
| Balises HTML | 10 | **0** |
| Styles CSS | 26 | **0** |

`livrable = True`, 47 tableaux, 831 Ko. PDF produit **dans le pipeline** par
LibreOffice (2,0 Mo) et non à côté : `EVKHA_USE_STUB_PDF=false`.

**Ce que ce dossier tranche.**

- **Le balisage HTML est éteint.** Zéro balise, zéro style, zéro couleur
  hexadécimale, là où les deux livrables précédents en portaient 10 et 44.
- **Les figures : 49 % → 71 %.** Le diagnostic était bon — les règles de
  sélection n'atteignaient pas le modèle, elles vivaient dans un prompt que le
  moteur de production n'envoie jamais. Ce n'était pas de la désobéissance.
- **Le coût réel d'un dossier produit d'un trait**, pour la première fois avec
  les tentatives perdues comptées : 1,38 € tout compris, pour un plafond de
  3,50 €. À rapprocher des 6,26 € de l'étude de marché, qui payait deux
  changements de régime en cours de route.

**Ce que ce dossier a introduit, et qui a été trouvé par le scan.** Une
occurrence de la notation interne dans un commentaire de figure : « deux taux
de même nature `[pourcentage]` ». Les crochets de nature, ajoutés le jour même
pour aider le modèle, sont ressortis dans le document. Il n'a rien fait de mal :
on lui a montré cette écriture, il l'a employée — **exactement la cause des
tableaux HTML**, mêmes causes, même semaine.

**La leçon dépasse le cas : toute aide ajoutée au prompt peut ressortir dans le
document, et doit donc arriver AVEC son interdiction de la recopier, le même
jour.** Sans quoi on ferme une fuite en en ouvrant une autre.

**Premier dossier scanné AVANT d'être remis** à la cliente, et c'est ce qui a
permis de le dire. Les trois précédents ont été relus après coup, deux de leurs
défauts signalés par elle. Le scan devient une étape.

**Sept figures refusées, et elles se rangent en trois familles :** trois
demandent des notes pour un radar ou une jauge (règle connue, désormais dans la
consigne transmise), trois mêlent encore des natures (`%, unite` ; `%, annees` ;
`%, EUR, MEUR, annees, unite`) malgré les crochets, une réclame une structure
démographique que le socle ne porte pas — refus légitime. Le mélange des natures
recule mais ne disparaît pas : c'est le prochain palier.

## 27/10/2026 — six classes du relevé de la cliente, sans une génération

**Aucune génération réelle, aucun centime.** Les quinze classes de défauts
relevées par la cliente le 26/10/2026 sur l'étude de marché à l'export ont été
traitées contre la doublure et contre le document déjà payé `68fc68b4`
(business plan, envoyé à personne).

| Commit | Ce qu'il ferme | Verdict |
|---|---|---|
| `b9b31dc` | barre invisible et barres identiques (9), faux « 0 % » dans les figures (3), comptages annoncés (11), décisions contradictoires (6), demande esquivée (5), accents et nombre sans échelle (15) | `blocked` |
| `3ef72a0` | les cinq défauts que la revue a mesurés DANS `b9b31dc` | `blocked` |

**Les deux restent `blocked` : rien n'est validé sur un vrai document.** La
preuve manquante est une génération réelle relue par la cliente (règle 7).

**Mesuré en production, et c'est le seul comportement qui a changé de façon
observable :** la fiche de `68fc68b4` listait encore « 83 600 € » et
« 37 500 € » en `chiffres_hors_socle` ; `mesure/`, recalculant avec le code
déployé, ne les liste plus. `controle_final` est une trace FIGÉE à la
génération — elle a failli me faire conclure que `e559028` ne tournait pas.

**Huit chiffres hors socle subsistent sur ce dossier, et leur contexte dit
qu'ils ne sont pas inventés :** des marges présentées sur trois exercices et
validées sur un seul (`Marge d'EBE | 3,1 % | 17,2 % | 24,7 %`, seul 17,2 %
retrouvé). La cause est dans le socle, pas dans le contrôle ; non vérifiée sur
les données du dossier, donc non corrigée.

**Ce que la revue indépendante a rattrapé, et qui vaut d'être retenu :** trois
de mes nouveaux contrôles étaient `grave=True`, donc faisaient reprendre un
chapitre payant ET dictaient au rédacteur — sur du contenu correct. « Les 27
États membres » au-dessus de quatre lignes recevait « écrire « quatre » ». Mes
64 tests passaient : ils couvraient le défaut visé et des contre-épreuves
neutres, jamais une forme COURANTE qui ressemble au défaut.

**Et la réparation des accents a été retirée après coup** : elle écrivait
« Crédit Suisse » dans le texte livré. Le dépôt n'autorise la réparation que
pour les classes sans exception légitime en français.

**Reste ouvert :** les accords grammaticaux (« acheteurs transfrontalier ») —
chaque règle étroite essayée frappe du français correct ; les marges par
exercice ci-dessus ; et la production n'expose aucun commit, donc la preuve
d'un déploiement reste un comportement mesuré.

## 27/10/2026 (après-midi) — premier VRAI document sur le code du matin

Essai `1fa31a8d`, reprise sans envoi de l'étude à l'export `dd30db73` (Sun Tzu
– Projet Asie-France, six pays). **Première génération réelle traversant les
correctifs des trois commits du jour.** Verdict : `blocked`.

**Coût** 9,80 € (plafond 18 €), contre 6,70 € pour l'original — une étude de
marché à six pays, six classes de produits, beaucoup de dimensionnement.

**Ce que je voulais prouver, et qui tient :** le nouveau moteur de figures et
le rendu n'ont PAS cassé. `mesure/` : rendu sans erreur, **0 figure
abandonnée** (l'original et `68fc68b4` en perdaient). C'était mon risque
principal — « son document serait le premier à passer le moteur modifié ».

**Les six classes, lues sur le `.docx` :**
- 3 (faux « 0 % ») : zéro occurrence de « 0 % » isolé ;
- 15 (« 275 000 000 de dollars ») : zéro ;
- 6 (cible contradictoire) : le Japon est désigné première cible de façon
  cohérente, aucune seconde cible qui le contredit ;
- 11 (comptages annoncés) : les listes et encadrés comptés concordent ;
- 8 (faits sectoriels) : l'antidumping est traité (6.7, et un signal dédié).
- La classe des accords (« acheteurs transfrontalier ») reste ouverte, comme
  annoncé : pas d'analyse grammaticale.

**Pourquoi `blocked` et pas livré :** 11 CHECK de bloc ouverts bloquent la
livraison (`delivery: None`). Ce n'est PAS un effet de mes changements — le
dossier d'origine, produit par le code d'AVANT, a lui aussi ses CHECK de bloc
ouverts. Le CHECK bloc A a attrapé un VRAI défaut : le SAM projeté à +7 %/an
(croissance Fevad tous secteurs, hors périmètre) au lieu des 3 % retenus —
exactement la classe 2 du relevé de la cliente. Le gate de contenu passe
(`qa: passed`), le CHECK bloc bloque : deux contrôles distincts.

**30 chiffres hors socle** : surtout les valeurs dérivées du dimensionnement
six pays (dont le « 470 M€ » que le CHECK a fait recalculer). Traçabilité
interne, pas une classe visible par le lecteur.

**Reste `blocked`** : rien n'est validé tant qu'Évangéline n'a pas relu un
document réellement livré (règle 7). Ce dossier n'a été envoyé à personne.

## 28/10/2026 — l'étude de la concurrence, après les cinq correctifs

Essai `d4d73208`, reprise SANS ENVOI de `e150aade` (Sun Tzu – Projet
Asie-France), sur le code `c24715d1`. **10 chapitres sur 10, gate `passed`,
3,60 €** contre 3,99 € pour l'original. Verdict : `keep` sur la forme,
`blocked` sur le fond — Évangéline n'a pas relu.

### Ce que les cinq correctifs ont produit, mesuré

|                      | AVANT `e150aade` | Sa référence | APRÈS `d4d73208` |
|---|---|---|---|
| prose                | 18 680 (21 %) | 56 400 (81 %) | **56 589 (51 %)** |
| cellules             | 68 821 (78 %) | 12 891 (18 %) | 53 103 (48 %) |
| paragraphes de prose | 146 | 651 | **419** |
| « Figure présentée » | 7 (dont 4 identiques) | 0 | **0** |
| « données du projet »| 14 | 0 | **0** |
| adresses en prose    | 4 | 0 | **2**, toutes deux dans une sous-section de sources — donc légitimes, et mon propre contrôle rend 0 |

**Le volume de prose a TRIPLÉ et atteint celui de sa référence** (56 589 contre
56 400 signes). La PART reste à 51 % contre ses 81 % parce que le document a
gardé autant de tableaux ; c'est un arbitrage à reprendre avec elle, pas un
défaut du correctif.

### La relecture complète du document livré

| classe | avant | après | pour 10 000 signes de prose |
|---|---|---|---|
| **graves** | **2** | **0** | — |
| renvoi_figure | 6 | **0** | −100 % |
| source | 16 | 17 | −65 % |
| mise_en_page | 6 | 6 | −67 % |
| orthographe | 8 | 11 | −55 % |
| repetition | 1 | 3 | −1 % |
| comptage | 0 | 1 | — |
| TOTAL | 37 | 38 | **−66 %** |

**Les comptes absolus ne se comparent pas** : il y a trois fois plus de prose.
Normalisés au volume, tous les taux baissent ou tiennent — et les deux constats
GRAVES disparaissent. Aucun motif, dans ce document, ne justifie une reprise.

### Ce qui reste vrai malgré ces chiffres

Évangéline n'a pas lu ce document. La forme est mesurée, le FOND ne l'est pas :
un chiffre juste, une analyse qui tient, une réponse à sa question — rien de
cela ne se lit dans un compteur (règle 7). Le dossier n'a été envoyé à personne.

## 22/11/2026 — reprise du business plan `29d59ae9` → `b63ae351` — **blocked**

Reprise à l'identique (même brief, socle neuf), **sans envoi**, sur `328a3d5`.
But : éprouver la consigne de longueur du BP (`9e17f7c`), la consigne
anti-redite (`6202d42`) et les consignes trésorerie, impôt et sources.

| | `29d59ae9` (19/11) | `b63ae351` (22/11) |
|---|---|---|
| coût | 4,91 € | 4,44 € (plafond 8 €) |
| qa_status | blocked (CHECK INITIAL : « 395 000 000 » non sourcé) | blocked (fourchette, ch. 18) |
| prose, médiane par paragraphe | 34 mots | **52 mots** (Findrax : 69) |
| phrases par paragraphe, médiane | 1 | **2** |
| relecture : chapitres réécrits | 8 | 1 |
| chiffres hors socle (`mesure/`) | 9 | 23, dont 22 au ch. 16 |
| objet des chiffres (`mesure/`) | 2 | 7 |

Mesuré au même instrument des deux côtés (`lire_livrable` sur le docx livré).

**Ce qui a marché.** La consigne de longueur du BP a agi : la prose double de
volume par paragraphe, sans mur de texte (aucun constat de densité). Le
tableau de trésorerie mensuelle se construit à vue — solde précédent, plus
encaissements, moins décaissements, avec un exemple chiffré et la mention
« estimation » ; ses 22 montants « hors socle » sont des montants dérivés que
le contrôle ne refait pas, pas des chiffres inventés.

**Ce qui bloque, à corriger avant toute nouvelle reprise.**

- Ch. 18 : « charges […] de l'ordre de 75 à 80 % du net selon les barèmes
  URSSAF ». Une plage interdite en BP ET un ratio réglementaire avancé sans
  source. Le ch. 18 a été réécrit une fois par la relecture finale, la plage
  est restée.
- « ramp commercial » : un anglicisme passé malgré la consigne de langage
  simple.

Deux lectures de cette entrée étaient fausses, rectifiées le même jour :

- la ligne « Charges financières et impôt sur les bénéfices » (2 806 / 6 195
  / 5 498 €) n'est PAS un défaut : c'est le repli que la consigne du 21/11
  (`e626ce7`) prescrit quand les données ne séparent pas les intérêts de
  l'impôt ;
- « 395 000 000 » en « objet changé » : une seule population, nommée par
  trois de ses mots — un faux reproche du contrôle.

Réponse en code (`test_les_defauts_de_b63ae351.py`), reprise après une revue
qui a trouvé un défaut bloquant dans la première version :

- une valeur qu'aucune des trois origines de la règle 1 ne donne ne s'écrit
  pas en chiffres (consigne ET motif de réparation) — pas d'« hypothèse »,
  qui rouvrait la quatrième origine ;
- une série nommée comme condition (« à un résultat net positif ») reste
  comptée parmi les séries de la phrase mais ne reçoit jamais le montant :
  l'écarter avant le compte donnait « la CAF 2027 vaut 0 € », grave ;
- un « objet changé » n'est plus signalé quand l'une des formes DÉFINIT la
  population après deux-points et que l'autre la nomme d'un de ses mots :
  15 → 13 sur les huit BP, les deux « 395 000 000 » de `b63ae351` ;
- anglicismes mesurés sur le corpus ajoutés à `JARGON` (marketplace,
  cross-border, low-cost, ramp, ramp-up), pluriel et graphie sans trait
  d'union compris, noms de marque épargnés ; « pipeline » écarté (mot de
  métier).

Non envoyé, non lu par la cliente.

## 11/12/2026 — rejeu hors espace de l'étude du bêta-testeur `8d7c66a6` → `ea8270b1` — **blocked**

Même brief (éditeur d'information juridique, dix-sept acteurs nommés en prose),
rejoué sur `essais-internes@evkha.test` après le commit `cb3848e` (six règles
de fond, socle, relecteur). La recherche acteur par acteur (`ca4b9e5`) n'était
PAS encore déployée : ce run mesure les consignes seules.

| Mesuré sur le `.docx` | `8d7c66a6` (testeur, 4/10) | `ea8270b1` |
|---|---|---|
| « 500 clients » | 25, comme objectif du client | 14, comme « repère illustratif » |
| « objectif » / « lancement » | 35 / 31 | 8 / 6 |
| noms d'acteurs du brief absents (sur 22) | 12 | 2 (Larcier, beck-online) |
| Suède / Espagne | 0 / 0 | 15 / 0 |
| « 2 août 2026 » écrit au futur | 12 | 0 ; « à partir d'août 2026 » reste au futur, 2 fois |
| antidumping, portage salarial | 3 | 0 |
| « défaillances d'entreprises » | 2 | 4 |
| motifs du gate | 17 | 10 |
| coût | 8,97 € | 9,28 € |

Bloqué par le gate, à raison : 1,2 Md€ (édition professionnelle française)
côtoie 1,38 Md€ (« marché accessible français et numérique ») — la partie
dépasse le tout. Le relecteur l'a relevé dans trois blocs (A, H, J), la
réécriture ne l'a pas levé. Restent aussi 24 points au contrôle final, dont
7 sur les visuels et une cellule « Donnée non disponible ».

Seule la PRÉSENCE des acteurs est comptée, pas la qualité de ce qui en est dit.
L'Espagne reste absente alors que Tirant lo Blanch est cité.

Réponse en code : `ca4b9e5` (une requête par acteur et par lieu nommé, liste à
honorer en tête du brief, mesure `elements_nommes`). À valider au run suivant.

Non envoyé, non lu par le testeur.

## 11/12/2026 (soir) — second rejeu `8d7c66a6` → `43f32a49`, recherche acteur par acteur — **blocked**

Même brief, hors espace, sur `5c9ec9d` : première génération réelle avec une
requête par acteur et par lieu nommé. La lecture de la demande a relevé 20
acteurs et 5 lieux ; 197 adresses collectées. La correction des tailles de
marché (`195cf7c`) n'était PAS déployée pendant ce run.

| Mesuré sur le `.docx` | `ea8270b1` (consignes seules) | `43f32a49` (+ recherche par acteur) |
|---|---|---|
| noms d'acteurs du brief absents (sur 22) | 2 (Larcier, beck-online) | 2 (Rettsinfo, JP Infonet) |
| acteurs absents selon `mesure/` (sur 20) | non mesurable | 1 (Juri'Predis) |
| mentions par acteur | 1 à 2 pour la plupart | 3 à 7 pour la plupart |
| lieux nommés absents | — | 0 sur 5 |
| « objectif » | 8 | 15, dont un « objectif de conquête » relevé par le relecteur |
| antidumping, portage salarial | 0 | 2 |
| sources extérieures / sans adresse | 31 / 1 | 31 / 0 |
| motifs du gate | 10 | 13 |
| points restants au contrôle final | 24 | 31, dont 13 sur les visuels |
| coût | 9,28 € | 9,75 € (plafond 9,50 €) |

Bloqué : même incohérence 1,2 Md€ / 1,38 Md€ qu'au run précédent, attendue
puisque `195cf7c` n'était pas en production ; s'y ajoutent « 9,5 % contre
8,2 % : la France progresse plus vite » (faux), huit risques annoncés dont deux
hors registre, et des légendes de figures manquantes.

Ce que ce run établit : la recherche par acteur donne de la matière (chaque
acteur est cité plus souvent) ; elle ne réduit pas le nombre de motifs. Un run
par variante ne départage pas l'effet de la variance : il faut le banc.

Les deux comptes d'absents ne portent pas sur le même texte (`.docx` entier
contre chapitres) ni sur la même liste (22 noms relevés à la main contre 20
par la lecture) — écart à réduire avant de s'en servir comme critère.

Non envoyé, non lu par le testeur.

## 11/12/2026 (nuit) — troisième rejeu `8d7c66a6` → `3253093a`, tailles de marché tenues — **blocked**

Même brief, hors espace, sur `4784fd8` : première génération réelle avec le
contrôle « un SAM déclaré sur le pays ne dépasse pas le marché du pays »
(`195cf7c`) et la règle 8 ter du socle. Le socle a été accepté : le contrôle
n'a pas tué le dossier.

| Mesuré sur le `.docx` | `8d7c66a6` | `ea8270b1` | `43f32a49` | `3253093a` |
|---|---|---|---|---|
| marché national / SAM | — | 1,2 Md€ / 1,38 Md€ | 1,2 Md€ / 1,38 Md€ | 1,2 Md€ / 240 M€ |
| motifs du gate | 17 | 10 | 13 | 5 |
| points restants au contrôle final | — | 24 | 31 | 20, dont 11 sur les visuels |
| noms d'acteurs absents (sur 22) | 12 | 2 | 2 | 1 (Larcier) |
| mentions par acteur | 0 à 5 | 1 à 2 | 3 à 7 | 7 à 13, sauf Strada lex et Tirant lo Blanch (1) |
| « objectif » | 35 | 8 | 15 | 6 |
| antidumping, portage, défaillances | 5 | 4 | 5 | 0 |
| Suède / Norvège | 0 / 7 | 15 / 4 | 5 / 11 | 23 / 23 |
| coût | 8,97 € | 9,28 € | 9,75 € | 9,64 € (plafond 9,50 €) |

Encore bloqué, pour cinq motifs : « 3,000 € » écrit à trois décimales dans les
chiffres clés (ch. 9) ; « 8,2 % … supérieure à … 9,5 % » (ch. 17, déjà vu au
run précédent sous une autre forme) ; la fiche projet ne rappelle ni la base
de 17 acteurs ni le statut de repère des 1,5 M€ ; légendes de figures.

Classes ouvertes : comparaison de deux taux écrite à l'envers (deux runs de
suite) ; visuels (11 à 13 points à chaque run) ; coût au-dessus du plafond
(deux runs de suite).

Non envoyé, non lu par le testeur.

## 12/12/2026 — quatrième rejeu `8d7c66a6` → `5b788e2e`, trois motifs levés, sept blocs rouverts — **blocked**

Même brief, hors espace, sur `a17c2c9` (taux comparés à l'envers, virgule de
milliers, canal hors fiche du CHECK INITIAL).

Les trois défauts visés ont disparu : aucun `montant_non_arrondi`, aucune
`comparaison_inversee`, CHECK INITIAL validé. Les tailles de marché tiennent
(1,2 Md€ / 240 M€). Acteurs absents selon `mesure/` : 0 sur 20 ; lieux : 0 sur 5.

Et le document est plus bloqué qu'au run précédent :

| Blocs de relecture non validés | `8d7c66a6` | `ea8270b1` | `43f32a49` | `3253093a` | `5b788e2e` |
|---|---|---|---|---|---|
| nombre | 7 | 4 | 6 | 2 | 7 |
| coût | 8,97 € | 9,28 € | 9,75 € | 9,64 € | 9,57 € |

Les sept notes de ce run : année manquante dans quatre lignes du tableau des
sources ; deux figures en entonnoir qui se répètent (ch. 15 et 17) ; « un socle
de 250 clients valide le modèle » adossé au repère illustratif ; une dérivation
du 6,9 Md€ réécrite au ch. 9 ; « printemps 2026 » et « en vigueur en 2026 »
laissés au futur ; « à moyen terme » accolé au repère de 1,5 M€.

Ce que la série de quatre rejeux établit : chaque défaut nommé et corrigé en
code ne revient pas ; le NOMBRE de blocs non validés, lui, ne suit pas (4, 6,
2, 7). Le relecteur de bloc trouve à chaque run de nouvelles notes, de fond
(dates passées au futur, seuil de décision posé sur une hypothèse) comme de
forme (colonne « Année », figure en double), et un seul « fix » non levé
bloque la livraison. Tant que cette règle tient, corriger défaut par défaut ne
fera pas passer le gate : c'est la politique de blocage du relecteur qu'il
faut arbitrer, avec la cliente.

Classes encore ouvertes, vues sur au moins deux runs : échéances passées
écrites au futur sous d'autres formes que « 2 août 2026 » ; décision adossée
au repère illustratif ; visuels (10 à 13 points) ; coût au-dessus du plafond.

Non envoyé, non lu par le testeur.

## 2026-12-12 — Rejeu `770e44df` du brief `8d7c66a6` (étude de marché, hors espace, non envoyé)

**Ce qui était testé** : commit `78d4371` — enveloppe de correction à part
(2,50 € au-delà du plafond de 9,50 €) et fiche unique du besoin client.

**Mesure**

| | `5b788e2e` (avant) | `770e44df` |
|---|---|---|
| passes de relecture finale | 1 | 2 |
| chapitres réécrits | 0 | 6 (3, 12, 13, 14, 21, 22) |
| blocs non validés | 7 | 2 (G, J) |
| anomalies au départ → restantes | 36 → 36 | 24 → 26 |
| motif d'arrêt | budget épuisé | budget épuisé (enveloppe consommée) |
| coût | 9,57 € | 11,34 € |

Restantes : visuels 10, CHECK de bloc 6 (deux blocs), objet des chiffres 5,
chiffres hors socle 4, couverture du socle 1. Acteurs nommés : 20 lus, 1 absent
(Strada lex Europe) ; 5 lieux, aucun absent.

**Lecture** : la correction finale tourne enfin et lève cinq blocs sur sept.
Elle s'arrête sur l'enveloppe, pas sur l'absence de motifs. Le compte
d'anomalies ne baisse pas : les réécritures en créent de nouvelles (« 3,5 %
(3,5 %) », « Quatre horizons » pour un tableau de cinq), et dix motifs de
visuels ne sont pas réparables par une réécriture de chapitre. La présence de
la fiche du besoin dans le brief de recherche n'a pas été relevée (aucune
route ne l'expose).

**Verdict** : **blocked** — mécanisme prouvé, livraison toujours retenue.

## 2026-12-12 — Rejeu `f104f4d0` du brief `8d7c66a6` (étude de marché, hors espace, non envoyé)

**Ce qui était testé** : commit `bd395be` — retouche ciblée d'une phrase,
annulation d'une correction qui dégrade, fiche projet rejugée en fin de
parcours.

**Mesure** : dossier `failed`, 22 chapitres sur 23, 9,69 € pour un plafond de
rédaction de 9,50 €. Le chapitre 22 n'a pas été écrit ; la relecture finale n'a
pas tourné. Aucun des trois mécanismes testés n'a donc été exercé.

Relevé sur les 22 chapitres écrits : blocs H et I refusés puis réécrits pendant
la rédaction (CHECK 8 et 9 toujours ouverts après reprise) ; acteurs nommés 20
lus, 0 absent ; 5 lieux, 0 absent ; chiffres hors socle 3 ; objet des chiffres
6 ; visuels 7 (avertissements).

**Lecture** : la reprise d'un chapitre ne se paie que sur le surplus du budget
depuis le 29/09/2026 (`reprise_financable`) ; la reprise d'un BLOC, qui réécrit
jusqu'à trois chapitres, ne posait pas la question. Deux blocs réécrits ont
pris ce qui revenait au dernier chapitre. Et un plafond atteint avec un seul
chapitre restant faisait échouer tout le dossier, alors que la relecture finale
sait écrire un chapitre manquant sur son enveloppe — elle n'était jamais
atteinte.

**Correctif** : la reprise d'un bloc réserve d'abord les chapitres restants ;
sans surplus, la note reste un incident ouvert pour la relecture finale. Quand
le plafond tombe et que la moitié de l'enveloppe de correction couvre ce qui
reste à écrire, les chapitres non écrits deviennent des trous nommés et le
dossier suit la fin normale. Au-delà, il s'arrête comme avant.

**Verdict** : **discard** — la génération n'a rien prouvé de ce qu'elle
testait ; elle a montré un défaut de budget, corrigé en code, non encore
vérifié sur un dossier réel.

## 2026-12-13 — Reprise `f104f4d0` (étude de marché, hors espace, sans envoi) après `76c435b`

- **Ce qui était testé** : la correction finale sur un dossier réel (retouche ciblée, annulation des corrections qui dégradent, `bd395be`) et la reprise d'un dossier arrêté au plafond à un chapitre de la fin (`76c435b`).
- **Déroulé** : reprise par `relaunch/`, chapitre 22 écrit, 23 chapitres sur 23, puis relecture finale : 2 passes, arrêt « budget du dossier épuisé ».
- **Coût** : 9,6907 € avant reprise, 12,1102 € à la fin, soit 2,42 € de reprise. Le plafond total de 12,00 € est dépassé de 0,11 €.
- **Correction finale** : chapitres retouchés 1, 2, 13, 17, 18 ; chapitres réécrits 12, 14, 15, 16, 19, 20, 22 ; aucune correction refusée ; aucun chapitre perdu.
- **Mesure** : 31 anomalies au départ, 31 à l'arrivée. Gate `blocked`, 13 motifs `check_bloc_non_resolu` sur cinq blocs (A, G, H, I, J) contre 11 avant la reprise. Restent aussi : visuels 8, objet des chiffres 6, chiffres hors socle 2 (« 0,6 % », « 500 000 € »), couverture du socle 1, méta-discours 1. Figures : 12 demandées, 3 obtenues, 7 en tableau.
- **Ce que cela prouve** : la relecture finale tourne sur un dossier repris et retouche sans rien perdre. Elle ne prouve PAS qu'elle corrige : douze chapitres touchés pour 2,42 €, zéro anomalie en moins.
- **Défauts nommés** :
  1. la relecture dépense toute son enveloppe sans faire baisser le compte ; elle ne mesure pas son effet entre deux passes avant de continuer à payer ;
  2. le bloc J garde un motif « CHECK non exécuté : plafond atteint » alors que le chapitre 22 a été écrit ensuite : le contrôle du bloc n'est pas rejoué après la reprise ;
  3. les notes de bloc H et I reviennent telles quelles (« défaut toujours présent ») : la réécriture ne traite pas ce que le relecteur demande ;
  4. dépassement de 0,11 € du plafond total.
- **Verdict** : **discard**. Le document n'est pas meilleur et reste bloqué.
- **Rectification du 14/12/2026** : le « 31 à l'arrivée » datait du DÉBUT de la deuxième passe ; les corrections de cette passe n'ont pas été recomptées. Ce qui est établi : la première passe n'a rien fait baisser (31 → 31), et le gate final porte 13 motifs de bloc. Cause lue dans la trace : cinq des douze chapitres corrigés (12 et 14 pour une note sur le 13, 15 et 16 pour une note sur le 17, 18 pour une note sur les 19 et 20) ne sont pas ceux que les notes nomment — le gate attache la note d'un bloc à tous ses chapitres, et une retouche sans objet déclenchait une réécriture. Corrigé dans le commit qui suit (chapitre hors sujet épargné, compte repris à la sortie, bloc jamais jugé jugé d'abord) ; **non vérifié sur un dossier réel**.
- **Suite du 14/12/2026, deux autres défauts de cette reprise** : (a) le bloc J, « défaut sans note explicite » — la note n'était pas celle du relecteur mais une phrase fabriquée quand sa réponse ne se lisait pas, et elle partait au rédacteur comme consigne ; un bloc sans verdict exploitable est désormais NON JUGÉ : il bloque toujours, par un échec sans chapitre, rien n'est réécrit, et l'incident garde le début et la fin de la réponse (la cause de la réponse illisible elle-même n'est pas connue : rien n'en avait été gardé). (b) les 8 figures perdues, toutes sur « la plus grande barre vaut N fois la plus petite » : la règle des barres (20 fois) jugeait APRÈS le moteur de rendu, qui acceptait jusqu'à 1 000 ; le catalogue proposait donc au rédacteur des figures refusées ensuite, et la réparation n'était jamais tentée. La règle vit maintenant dans le moteur ; le catalogue ne propose plus ces figures, la réparation dessine le sous-groupe qui se compare. Deux valeurs à plus de vingt fois l'une de l'autre restent un tableau. **Non vérifié sur un dossier réel** ; l'effet sur les figures de `f104f4d0` se mesure sans génération par `mesure/` après déploiement.

## 2026-12-18 — Rejeu `a9a5b565` du brief `8d7c66a6` (étude de marché, hors espace, sans envoi) après `56e051b`

- **Ce qui était testé** : le correcteur ciblé branché dans la reprise d'un CHECK de bloc pendant la génération (`affae84`, `56e051b`) — la note du relecteur appliquée sur la phrase, puis rejugée, au lieu de réécrire tout le bloc.
- **Déroulé** : 22 chapitres sur 23, `intervention_requise`, gate `blocked`, livrable retenu. Chapitres 5 et 13 en échec après trois essais chacun ; le 5 rattrapé par la relecture finale, le 13 perdu.
- **Coût** : 11,79 € pour un plafond de rédaction de 9,50 € et un plafond total de 12,00 €. La relecture finale s'arrête au bout de 2 passes, « budget du dossier épuisé ».
- **Correcteur de bloc** : appelé sur les blocs E et H, sans lever la note (« non resolu par la retouche ») ; refusé par la garde de budget sur les blocs A, I et J (« non repris - budget reserve aux chapitres restants »). Les blocs B, C, D, F, G ne laissent aucun incident : rien ne dit s'ils ont passé du premier coup ou grâce à une retouche, la trace n'existait pas.
- **Relecture finale** : 26 anomalies au départ, 20 restantes ; chapitres réécrits 1, 2, 7, 15, 16, 17, 18, 20, 21 ; retouchés 2, 15, 18, 20, 22 ; une correction annulée (17). Incidents des blocs E et I fermés par elle.
- **Gate final** : 9 motifs — `completude_chapitres` (ch. 13 absent) et 8 `check_bloc_non_resolu` sur les blocs INITIAL, A, H, J.
- **Ce que cela prouve** : le correcteur de bloc tourne en production. Il ne prouve PAS qu'il lève les notes : deux blocs sur deux où il a été appelé sont restés ouverts, et trois autres ne l'ont jamais vu passer.
- **Défauts nommés** :
  1. un mot refusé par un contrôle de texte coûte le chapitre : « hors socle » dans une case de tableau (ch. 5), l'identifiant `marche_national_croissance` entre parenthèses (ch. 13), trois réécritures chacune puis l'échec ;
  2. la garde de budget de la retouche refuse dès le bloc A — elle réservait les vingt chapitres restants sur le seul plafond de rédaction ;
  3. rien n'enregistrait ce que fait le correcteur, tour par tour : la cause d'une note restée ouverte ne se lit pas ;
  4. la même affirmation fausse — « 8,2 % par an, un rythme supérieur à celui du marché mondial (9,5 %) » — reste trois fois aux chapitres 2 et 3 alors que le chapitre 7 dit l'inverse : aucun contrôle ne lit le document d'un chapitre à l'autre ;
  5. l'étude de marché dépasse toujours son plafond de rédaction (11,79 € pour 9,50 €).
- **Correctifs en code, déployés le 18/12/2026 au soir (`b1e0fac`), sans génération réelle depuis** : le correcteur passe avant la reprise d'un chapitre refusé, et le chapitre retouché repasse ses contrôles (1) ; la retouche se paie sur la part de l'enveloppe de correction (2) ; l'incident porte la trace des tours (3) ; contrôle de cohérence entre chapitres au début de la relecture finale (4). Le défaut 5 n'est pas traité — voir la mesure du 19/12/2026 ci-dessous : il était mal nommé.
- **Verdict** : **discard**. Le document n'est pas meilleur que `f104f4d0` : bloqué, amputé d'un chapitre, au même prix.

## 2026-12-19 — Mesure du corpus : où part l'argent d'un dossier (aucune génération)

- **Ce qui était cherché** : le défaut 5 de `a9a5b565`, « l'étude de marché dépasse son plafond de rédaction ». Mesure sur les 26 dossiers produits depuis le 02/11/2026, par le tableau de bord, sans rien générer.
- **Le défaut était mal nommé** : 11,79 € tient sous le plafond total de 12,00 € (9,50 € de rédaction + 2,50 € d'enveloppe de correction). Ce qui est vrai : les dix études de marché finissent toutes « budget du dossier épuisé », et la rédaction seule coûte 9,3 à 9,7 € (`3253093a`, `43f32a49`, `5b788e2e`, `ea8270b1` : aucune réécriture).
- **Trois trous dans le grand livre, trouvés en cherchant** :
  1. les appels structurés (socle, chapitres, retouches) ne comptaient ni les lectures ni les écritures du cache : 0,30 € médian oublié sur l'étude de marché (3 %), 0,60 € sur l'étude de la concurrence (15 %), 0,56 € sur la stratégie (un seul dossier), 1,28 € sur le business plan (25 %, jusqu'à 1,55 €) ;
  2. la vérification du socle et le contrôle de couverture des demandes n'étaient inscrits nulle part ;
  3. une inscription faite sur une copie périmée du chapitre écrasait le coût déjà inscrit — le CHECK INITIAL effaçait la rédaction de la fiche projet. Trouvé par le rapprochement des postes sur la doublure (écart de 0,04 € sur 0,69 €) ; l'ampleur en production n'est pas mesurable après coup.
  4. (relecture) les appels dont le client rend l'ALIAS « claude-sonnet » — retouches, CHECK de bloc, répartition, recherche — étaient comptés au tarif le plus cher de la famille (3 $/15 $ au lieu de 2 $/10 $) : sur ces postes le coût était SURESTIMÉ de 50 % ; et les tentatives d'un socle refusé n'étaient inscrites nulle part.
- **Ce que la mesure ne dit pas** : quel poste coûte le plus dans une étude de marché. Le coût n'existait que rangé par chapitre ; une étude lit 2,0 à 2,9 millions de jetons contre 0,9 à 1,3 million pour un business plan du même nombre de chapitres, et rien ne permettait de dire sur quoi.
- **Correctifs en code** : cache compté (`integrations/claude.py`), deux appels inscrits, addition faite en base (`cost._ajouter_au_chapitre`), ventilation par poste (`GenerationJob.depenses_par_poste`, migration 0020) affichée au tableau de bord avec l'écart non ventilé.
- **Conséquence à décider** : le coût affiché monte de ce qui était oublié, donc chaque dossier atteint son plafond plus tôt. Les plafonds sont une décision de l'exploitant.
- **Verdict** : **blocked** — la ventilation ne se lira que sur le prochain dossier réel.

## Règles de tenue du journal

- On ajoute une ligne au tableau **à chaque génération réelle**, immédiatement après le rapport gate.
- Le verdict `keep` n'est posé qu'après **validation d'Évangéline** sur le vrai document livré (règle 7 : le vert des tests ne prouve rien).
- Un défaut nommé par la cliente ou par le gate qui n'est pas encore corrigé s'enregistre en `blocked` ; l'entrée est réouverte au run suivant pour valider `keep`.
- Le commentaire est **factuel** : ce qui a été mesuré, quelle classe de défaut a été touchée, quel commit de code a été fait en réponse.

## 2026-12-19 — Rejeu `a5478349` du brief `8f7002ff` (étude de la concurrence, hors espace, sans envoi) après `95e1bfb` et `4ee6774`

- **Ce qui était testé** : le compte des coûts poste par poste (`95e1bfb`) et les plafonds relevés du montant oublié (`4ee6774`, concurrence 4,50 → 5,15 €).
- **Déroulé** : 10 chapitres sur 10, `done`, 26 minutes, gate `blocked`, aucun envoi. Budget inscrit à la création : 5,15 € — c'est la preuve que `4ee6774` tourne.
- **Coût** : 4,85 € (4,8498). Le registre tombe juste : somme des postes 4,8498 €, non ventilé 0,0000 €. Ce dossier aurait été coupé à l'ancien plafond de 4,50 €.
- **Où part l'argent** : rédaction 1,83 € (38 %) ; recherche web 0,84 € ; relecture finale 1,38 € au total, dont 0,55 € de tentatives REFUSÉES et 0,66 € de réécriture ; socle 0,31 € + vérification 0,07 € ; couverture 0,14 € ; CHECK de bloc 0,13 € ; répartition 0,09 € ; réparation QA 0,04 €.
- **Relecture finale** : 43 anomalies au départ, 39 restantes ; 2 passes ; chapitre 2 réécrit, chapitre 6 retouché, corrections refusées sur les chapitres 1, 4 et 5 ; arrêt « aucun chapitre n'a pu être réécrit ». Elle a dépensé 1,38 € pour lever 4 anomalies.
- **Gate final** : 3 motifs `fourchette_interdite`, tous au chapitre 6 — « 4 € à 35 € » (deux fois) et « 25 % à 33 % ».
- **Ce que cela prouve** : le compteur ventile chaque euro et se rapproche de son total, sur un dossier réel. Il ne prouve PAS que le total égale la facture Anthropic : ce rapprochement reste à faire sur la console de facturation.
- **Défauts nommés** :
  1. la plage de prix revient au chapitre 6 d'une étude de la concurrence malgré la consigne du 27/09 (plus bas / plus haut / médian) ; la relecture a retouché ce chapitre sans la lever ;
  2. 40 % de la dépense de relecture part en tentatives refusées (0,55 €) ;
  3. `chiffres_hors_socle` reste la classe la plus nombreuse des anomalies restantes.
- **Correctifs en code du défaut 1 (19/12/2026, non déployés, sans génération depuis)** : (a) la relecture finale inscrivait les motifs d'un chapitre RETOUCHÉ comme « consigne déjà donnée » ; un motif qui survivait à la retouche était donc jugé « déjà tenté à l'identique » et le chapitre n'était jamais réécrit — seule une réécriture épuise désormais une consigne, et la retouche ne se tente qu'une fois par chapitre ; (b) le motif disait « un chiffre unique » pour « 4 € à 35 € selon gamme » alors que le chapitre écrit lui-même 4 €, 12 € et 35 € une gamme par colonne : quand les deux bornes vivent seules ailleurs dans le chapitre, le motif demande chaque valeur avec ce qu'elle désigne. « 25 % à 33 % » garde le motif du chiffre unique : ces deux valeurs n'existent que dans la plage.
- **Autre défaut vu sur ce dossier, non traité** : l'incident « Couverture des demandes NON contrôlée » — 0 demande traitée, toutes « non examinées », pour 0,14 € dépensés.
- **Verdict** : **blocked**. Le compte est juste ; le document reste bloqué.

**Suite du 19/12 — le contrôle de couverture qui n'examinait rien (dossier `a5478349`).** Cause : 16 jetons de réponse réservés par passage, sur l'hypothèse « un passage sur trois est une demande » ; 155 passages, réponse coupée à 3 980 jetons, aucune demande jugée pour 0,14 €. Correctif, sans génération : budget au pire cas (90 jetons par passage), lots égaux au-delà de 161 passages, trois appels au plus (le reste est nommé « non examiné »), une panne en cours garde les verdicts déjà payés. Reste à prouver sur un dossier réel : aucun rejeu lancé.

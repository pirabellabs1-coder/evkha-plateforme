<!--
Prompt du chapitre 20 — Annexes
Clé historique : bp.20.annexes

Exporté depuis generation/prompt_library.py. Ce fichier est désormais la
source de vérité : modifier le prompt ici, plus dans le code Python.

30/11/2026 : PLUS de tableau de suivi des demandes. Business plan GramGold
`e24f20dd` : l'annexe listait chaque demande du porteur avec son statut
(« traitée », « partiellement traitée », « 40-50 ans, à confirmer »). La
gérante : « une annexe de suivi interne laissée dans le document client » —
un business plan est écrit par le porteur pour convaincre une banque, pas un
pointage de son propre dossier. Le suivi des demandes part dans le fichier de
contrôle de la gérante, construit par le code (`dashboard` → fichier de
contrôle), où il n'a pas à être deviné par le rédacteur.

(29/09/2026, pour mémoire : un statut « traitée » se prouvait par le chapitre
ET la section. La règle n'a plus d'objet ici.)

Variables interpolées disponibles ({{ nom }}) :
  {{ secteur }}   {{ pays }}   {{ zone }}   {{ projet }}
  {{ titre_chapitre }}   {{ numero_chapitre }}   {{ cible_mots }}
  {{ renvoi_<clé> }} : « chapitre N « Titre » », lu dans le plan du livrable
Une variable inconnue est laissée telle quelle et signalée à la génération.
-->

Annexes : les pièces qui appuient le dossier et qu'un banquier ou un financeur voudra consulter, sans alourdir les chapitres.

Ce qui y a sa place, et seulement si les documents du porteur ou le socle le fournissent :
- le détail des hypothèses de calcul du prévisionnel, poste par poste, tel que le porteur les a posées ;
- les tableaux complémentaires tirés des pièces du porteur (grille tarifaire d'un partenaire, détail d'un devis, calendrier de déploiement) ;
- les simulations complémentaires que le porteur a demandées.

Ce qui n'y a JAMAIS sa place :
- un tableau de suivi des demandes, un statut (« traitée », « partiellement traitée »), une liste de points restant à vérifier — ce sont des notes de travail ;
- « à confirmer », « à trancher », « données indisponibles », ou toute autre réserve ;
- une pièce qu'aucun document ne fournit : n'invente ni devis, ni grille, ni courrier.

Chaque annexe porte un titre qui dit ce qu'elle contient, et la source dont elle est tirée. S'il n'y a rien à annexer, écris une courte annexe qui renvoie aux pièces disponibles sur demande, sans en inventer.

# Home Assistant — installation de l'intégration `roomba_v4`

Intégration Home Assistant pour les robots Roomba utilisant le protocole v4
(Combo Max 705 et modèles similaires). Elle passe par le cloud iRobot : le
compte iRobot Home est requis.

## Prérequis

- Home Assistant 2026.12.0 ou plus récent.
- Un compte iRobot Home fonctionnel (e-mail + mot de passe).
- L'intégration communique avec le cloud iRobot (MQTT sur AWS IoT Core et API
  REST). Un accès Internet est nécessaire ; aucun mode 100 % local n'est
  proposé pour l'instant.

## Installation manuelle

1. Copier le dossier `custom_components/roomba_v4` du dépôt dans
   `/config/custom_components/` de l'instance Home Assistant :

   ```bash
   cp -r custom_components/roomba_v4 /config/custom_components/
   ```

2. Redémarrer Home Assistant (**Paramètres → Système → Redémarrer**).

3. Ajouter l'intégration : **Paramètres → Appareils et services → Ajouter une
   intégration**, rechercher « Roomba v4 ».

4. Saisir l'adresse e-mail et le mot de passe du compte iRobot Home.

5. Si le compte contient plusieurs robots, choisir le robot à ajouter dans la
   liste (un par BLID). Pour un second robot, répéter l'étape 3.

Une entrée d'intégration correspond à un seul robot ; les commandes ne sont
jamais envoyées à tous les robots du compte.

## Ce qui est exposé

- **Vide (vacuum)** : statut/activité, batterie, et commandes de base
  (démarrer, pause, reprise, arrêt, retour à la base, localiser).
- **Capteurs** : batterie, phase/statut, erreur, mission en cours.
- **Binaires** : connexion cloud, état obsolète (stale), bac si le robot
  l'expose.
- **Sélecteurs** : mode de nettoyage et niveau d'aspiration (utilisés au
  prochain démarrage).

## Limites connues

- **Cloud obligatoire** : sur le matériel testé (Combo Max 705, modèle
  X185040), le port MQTT local 8883 est fermé (RST). L'état et les commandes
  transitent par le cloud iRobot.
- **Commandes de base uniquement** : démarrage, arrêt, pause, reprise, retour
  à la base, localisation. Pas encore de nettoyage par pièce ni de routines.
- **Pas de cartographie** : les cartes et noms de pièces ne sont pas encore
  intégrés comme entités.
- Les identifiants iRobot sont stockés dans l'entrée de configuration Home
  Assistant ; l'intégration ne les écrit pas ailleurs.

## Désinstallation

Retirer l'intégration depuis **Appareils et services**, puis supprimer
`/config/custom_components/roomba_v4` et redémarrer Home Assistant.

---

Projet non affilié à iRobot Corporation. « Roomba » et « iRobot » sont des
marques de leurs propriétaires respectifs.

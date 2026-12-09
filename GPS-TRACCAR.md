# Connecter les balises GPS à YAM TRANS

## Parcours administrateur
1. Dans Tickets → Voyages & bus → Suivi GPS, ouvrir « Connecter une balise GPS ».
2. Choisir le bus, renseigner le nom, l'identifiant exact inscrit sur la balise (pas nécessairement l'IMEI du modem), choisir SinoTrack / compatible (Traccar), indiquer le modèle si connu.
3. Enregistrer. Le statut reste « En attente de la première position » jusqu'à réception d'une position valide.
4. Dans Traccar, enregistrer le même identifiant unique. Configurer la SIM/APN et l'adresse/port de la balise selon la notice de son modèle.
5. Contrôler que Traccar reçoit une position réelle puis que le bus s'affiche dans YAM TRANS. Tester à l'arrêt et pendant un déplacement, avec un départ actif et un lien de suivi voyageurs.

## Installation de la passerelle
Traccar est un service indépendant. Installer selon https://www.traccar.org/install-vps/ et https://www.traccar.org/docker/ ; utiliser une base de production séparée et protéger l'administration derrière HTTPS. Ne pas modifier les ports des autres projets Hostinger. Le ST-901 est répertorié sur le protocole H02 / port 5013 (https://www.traccar.org/devices/). Les modèles copiés peuvent différer : https://www.traccar.org/identify-protocol/ et https://www.traccar.org/clones/. N'ouvrir que le port du protocole réellement vérifié sur le matériel (TCP ou UDP selon protocole). Ne pas envoyer de commandes SMS génériques à une balise inconnue.

Dans le fichier .env de YAM TRANS, définir TRACCAR_FORWARD_TOKEN avec un secret aléatoire de 32 caractères minimum (par exemple généré par openssl rand -hex 32). La variable est transmise au conteneur API par docker-compose.yml. Conserver le secret uniquement sur les serveurs et restreindre les droits du fichier .env. Recréer le conteneur API après sauvegarde. Dans la configuration Traccar, ajouter les entrées suivantes à l'intérieur de <properties>, en remplaçant les valeurs exemples :

```xml
<entry key='forward.type'>json</entry>
<entry key='forward.url'>https://DOMAINE-YAMTRANS/api/v2/gps/traccar</entry>
<entry key='forward.header'>Authorization: Bearer SECRET_IDENTIQUE</entry>
<entry key='forward.retry.enable'>true</entry>
```

Source : https://www.traccar.org/forward/. Redémarrer Traccar. La passerelle authentifiée envoie les objets device et position ; l'API associe device.uniqueId à un seul boîtier YAM TRANS, vérifie la cohérence des identifiants, les coordonnées, le timestamp et la validité, convertit les nœuds en km/h, déduplique puis rattache au départ compatible si unique. En cas de voyages ambigus, la position reste celle du bus sans publier au mauvais voyage. Le suivi public existant ne communique ni clé ni identité du voyageur.

## Diagnostic
- Passerelle non configurée : vérifier TRACCAR_FORWARD_TOKEN dans l'API et le header de Traccar.
- En attente de première position : alimentation, SIM/data/APN, protocole, port, réseau et identifiant.
- Position ancienne : dernière position horodatée, pas de fausse présence en ligne.
- Plusieurs départs possibles : corriger les affectations ou horaires pour rattacher le suivi au bon voyage.
- Position invalide : pas de mise à jour de la carte. Vérifier la réception des satellites.
- Une balise désactivée ne doit plus alimenter le suivi.

## Limites
L'enregistrement dans YAM TRANS n'effectue pas automatiquement la configuration du boîtier ni la création de l'appareil dans Traccar. Le modèle exact des copies détenues par le client et l'accès à sa plateforme « Suivi GPS » ne sont pas fournis. Le service Traccar et le transfert ne sont pas déployés sur Hostinger par cette modification ; le test physique est obligatoire. Cette intégration utilise la passerelle Traccar, pas une API propriétaire SinoTrack supposée.

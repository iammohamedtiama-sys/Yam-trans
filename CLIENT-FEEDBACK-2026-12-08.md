# YAM TRANS — demandes client du 8 décembre 2026

Base : guichet Android/Windows 4.13.0, serveur 4.13.0, voyageurs 1.1.0. Branche de préparation 4.14, non livrée en production.

## Correctifs enregistrés
- [x] Navigation société : tiroirs par activité, section active ouverte, droits existants préservés (desktop et menu mobile).
- [x] Bagages : bouton de scan du billet, extraction PNR, contrôle de compagnie quand le QR la contient, réutilisation des données passager/trajet ; départ modifiable.
- [x] Décodeur QR logiciel jsQR si le lecteur natif manque ou échoue ; fermeture des pistes caméra.
- [x] Manifeste bagages : empêcher la confirmation en masse des bagages non contrôlés, afficher le nombre de dossiers contrôlés ; ne pas rétrograder un dossier déjà arrivé ou retiré via le scan arrivée.
- [x] Voyages programmés : historique repliable et recherche, sans effacement de données.
- [x] Réservation sans paiement : téléphone/nom, voyage et plan de sièges, disponibilité locale, tarif calculé, expiration 2 h avant le départ côté interface et synchronisation serveur pour les nouveaux dossiers impayés. Le client a évoqué 1 h puis 2 h ; retenir la dernière indication (2 h) à confirmer avant production. Les anciennes réservations sont conservées.
- [x] « Voyages privés » renommé « Location de bus ».
- [x] Catégories de dépenses : frais de route, ration chauffeur, ration hôtesse/convoyeur, ration apprenti (formulaire de comptabilité existant).
- [x] Alertes de gestion serveur : agence par dossier ancien et agences des encaissements observés ; mention explicite si agence non renseignée.

## Chantiers non terminés : ne pas annoncer comme livrés

### Courrier
- Ajouter la lecture CNIB/passeport avant le téléphone ; vérifier les données extraites, compléter manuellement si OCR incomplet, sécuriser la pièce et le stockage.
- Vérifier les manifestes courrier : contrôle par élément, scan rapide, compteur reçu/manquant ; aucune réception fictive.

### Bagages et contrôle d'accès
- Distinguer accompagné et non accompagné : accompagné remis au passager et contrôle vigile à la porte ; non accompagné réception et entrée magasin, remise par agent de retrait avec identité et rapprochement des reçus, puis contrôle de sortie à la porte.
- Créer rôles/permissions distincts magasin, retrait et vigile côté serveur ; historiser chaque scan, agence, agent et date ; ne pas faire régresser les statuts ; contrôler les doublons en ligne/hors connexion.
- Manifeste : ouvrir puis scanner les étiquettes du manifeste sélectionné, vue contrôlés/manquants, cases individuelles de secours avec autorisation et audit ; conserver les manifestes dédiés aux véhicules de transport non accompagné.
- Impression de l'étiquette au moment de l'expédition ; supprimer les boutons de réimpression inutiles en arrivée sans supprimer les réimpressions autorisées en amont. Vérifier le format thermique et les imprimantes.
- Mobile Money au guichet : paiement hors plateforme vérifié par l'agent et enregistré avec le bon mode, distinct du paiement en ligne YengaPay.

### Billetterie et exploitation
- Trois actions distinctes : réserver sans payer, confirmer un billet manuel (preuve et place sur manifeste), reprogrammer un billet déjà payé et voyage manqué sans nouvel encaissement. La reprogrammation doit être atomique, vérifier le siège et l'éligibilité, préserver la trace et éviter les doubles usages.
- Vérifier conversion d'une réservation en billet, libération de la place à expiration, absence de double réservation entre appareils.
- Sélectionner des passagers et envoyer un SMS groupé par départ/date ou sélection, sans exposer des données privées ; modèle de message modifiable et aperçu.
- Intégrer le calendrier des départs récurrents dans la création de voyage, avec conflits de bus/équipage.
- Regrouper les fonctions secondaires et améliorer la recherche des clients par téléphone dans tous les parcours. Vérifier OCR CNIB/passeport (nom, numéro, naissance).
- Manifestes passagers : contrôle individuel via QR ou sélection autorisée, vue présents/absents et export.
- Arrêté de caisse Tickets par agent/agence/date ; impressions, contrôle espèces/mobile money/cartes, clôture/traçabilité des versements, dépenses par voyage et rapport caisse ; ne pas confondre avec rapport Courrier.
- Rations et frais de route : rattacher à un voyage/équipage et caisse, bénéficiaire et motif distincts. Libellé hôtesse/convoyeur, plusieurs membres d'équipage.
- Paie à rendre optionnelle par société et rôle, côté interface et serveur (sans supprimer l'historique).

### Portefeuille transport et fidélité
- Solde prépayé rattaché à un compte voyageurs, carte physique NFC ou code/QR, carte virtuelle et paiement sans NFC ; code PIN avec protection serveur ; recharge agence ou YengaPay, achat de billets, historique, blocage carte perdue, pas de retrait d'argent selon le client.
- Séparer carnet promotionnel par ligne / nombre de voyages, portefeuille en FCFA, points fidélité ; ne pas changer les soldes existants. Paramétrage du gain et de la conversion par société, contrôle serveur et comptabilité atomique, idempotence, réconciliation des recharges, droits et audit. Avant déploiement, vérifier cadre applicable et prestataire de paiement. Pas de valeur monétaire stockée sur la seule puce NFC.
- Application voyageurs : consulter solde, recharger, payer, gérer carte et points, convertir les points en avantage de transport, afficher carnets séparément. API et interface à développer et tester.
- SMS anniversaire personnalisé et automatique avec modèle validé, règle d'envoi et déduplication ; respect des consentements et du paramétrage du canal.

### GPS, client, livraison
- Balises réelles : obtenir marque/modèle/protocole/documentation de la plateforme du client, tester un appareil. Le public ne reçoit que le lien de suivi autorisé et pas l'accès au parc.
- Alertes : agence/agent/équipement et action utile ; vitesse, seuils et heures réellement mesurés.
- Vérifier YengaPay avec les identifiants marchands propres à chaque société ; aucun secret dans le code ou l'APK ; tests sandbox avant transaction réelle.
- Recompiler Android voyageurs en conservant l'identifiant et la signature d'origine ; Windows et Android société, installation et tests de non-régression. Ne pas annoncer une mise à jour VPS ou un paiement/une impression réussis sans preuve.

## Validation
Les cases cochées signifient « code modifié », pas « testé sur appareil réel ». Vérifier les deux plateformes société et le web, puis les voyageurs après intégration du portefeuille. Préserver les branches de versions antérieures et les données de production. Les builds préliminaires ne doivent pas être distribués comme version finale.

## Point de mise à jour — suite de l'intégration

Le code de la branche contient également :
- scan de pièce pour proposer le nom de l'expéditeur Courrier (sans joindre la photo au dossier) ;
- réservation via API serveur, expiration automatique des places impayées à H-2, accès direct à la conversion de réservation en billet ;
- sélection de passagers pour SMS groupés avec variable {nom} et contrôle de permission ;
- réception bagage côté serveur, entrée magasin pour non accompagnés, sortie magasin et sortie gare distinctes, rôles magasinier/retrait/vigile, contrôle de l'agence et des codes ;
- réception individuelle du courrier sur bordereau et clôture uniquement après contrôle des dossiers ; un dossier peut contenir plusieurs pièces sous le même code, dont le contrôle physique est demandé à l'agent ;
- reprogrammation gratuite d'un billet payé et manqué, conservation du tronçon et de la classe, disponibilité serveur, historique ; actualisation du voyage dans l'espace voyageurs ;
- pilote YAM PASS côté voyageurs : registre des mouvements, recharge YengaPay vérifiée, solde, historique, achat atomique de billet avec mot de passe ; désactivé par défaut, exclusivement sandbox et avec l'option société yamPass et YAMPASS_ENABLE=1. Plafond test 50 000 par recharge / 200 000 par portefeuille incluant les recharges en attente. Aucun retrait d'argent ni remboursement automatique. Ne pas activer en production.
- tests automatisés supplémentaires : droits et transitions bagages, non-régression des contrôles, isolation portefeuille et opérations idempotentes, réception du courrier.

Les listes précédentes sont historiques ; les points ci-dessus les actualisent. Les chantiers encore ouverts comprennent la confirmation des anciens billets manuels, les SMS anniversaire automatiques, le scan direct des passagers depuis tous les manifestes, les rapports de caisse et la paie optionnelle, l'ergonomie complète du calendrier, les rations affectées au voyage, la fidélité voyageurs, recharge/paiement au guichet et carte physique NFC/QR avec PIN, rapprochement comptable et remboursement du portefeuille, GPS matériel, tests d'impression et d'installation Android/Windows. Les builds natifs et le déploiement VPS ne sont pas inclus dans cette mise à jour de branches.

Validation observée : GitHub Actions société run 48178949702 réussi ; serveur/frontend/voyageurs run 48178685338 réussi (incluant les tests portefeuille et bagages). La nouvelle suite après ajout du contrôle courrier est lancée, résultat à vérifier. Les tests utilisent un prestataire de paiement simulé, pas une transaction bancaire réelle. Les versions stables et la production sont inchangées.


## Deuxième passe — demandes restantes et administration marchande

- Confirmation distincte des billets papier déjà réglés : contrôle de la souche, siège atomique, référence unique, aucun nouvel encaissement. Reprogrammation du billet payé séparée.
- Anniversaires : planification serveur, heure, texte et variables, consentement et dédoublonnage par date/téléphone ; fournisseur SMS à configurer et activer.
- Caisse Tickets : arrêté par agent, agence et date, détail par mode, recettes/dépenses, écart et référence du versement. Les paiements prépayés et les billets papier ne sont pas de nouveaux encaissements.
- Paie optionnelle, calendrier récurrent jusqu'à 366 jours, vérification bus/équipage, rations chauffeur/hôtesse/apprenti et frais de route rattachés au voyage avec bénéficiaire.
- YengaPay : Administration > Paiements en ligne, Group ID, Project ID, clé API, environnement sandbox/production, test de connexion et activation. Clé chiffrée côté serveur (YENGAPAY_CONFIG_KEY stable, au moins 24 caractères, ou secret serveur stable existant). Clés jamais remises au client. Les commandes gardent leur version marchande. Ne pas changer le secret de chiffrement sans migration.
- YAM PASS : carte virtuelle QR, PIN à six chiffres, association de l'identifiant physique NFC, blocage carte, recharge guichet et achat. Pilote uniquement sandbox, YAMPASS_ENABLE=1 et option société. Lecteur clavier HID/QR ; intégration NFC native et matériel réel à valider.
- Fidélité voyageurs : paramètres distincts du carnet et du solde YAM PASS, acquisition en ligne, conversion points/crédit et achat sur crédit. Ne pas activer en réel avant validation des remboursements, rapprochement comptable et éventuel rattachement des historiques.
- Manifestes : contrôle unitaire des bagages et passagers directement dans le manifeste sélectionné, vérification serveur de l'appartenance. Modèle de messages par étape personnalisable.

## Points de validation avant livraison en production

Ces changements sont sur la branche de développement, non déployés. Aucune transaction réelle, aucun essai sur lecteur NFC, imprimante thermique ou balise GPS physique. Le modèle/protocole GPS du client manque. La lecture native NFC Android/Windows dépend du matériel. La migration des anciens points guichet vers les comptes voyageurs et le rapprochement des remboursements restent à traiter. Les APK et installateurs Windows de cette révision ne sont pas annoncés comme livrés. Vérifier les derniers workflows GitHub avant fusion/déploiement.

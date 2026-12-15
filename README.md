# RD Radar · par RD Analyse

Une page web chaleureuse qui se met à jour toute seule chaque nuit et donne à Ayman
(@kbl_crypto) sa veille crypto du matin : le marché, les news à sortir en premier, les
memecoins Solana qui bougent, les thèmes qui montent et des scripts de vidéos en darija.

## Comment ça tourne

GitHub Actions lance `rd_radar.py --une-fois` chaque nuit à 05:00 UTC (6h au Maroc). Le
programme écrit `site/index.html`, que GitHub Pages publie à l'adresse
`https://<ton-compte>.github.io/<nom-du-depot>/`.

## Sources

DexScreener, GeckoTerminal, CoinGecko, Fear & Greed, 7 flux RSS (FR et EN), Reddit.
X, TikTok et Instagram n'ont pas d'accès gratuit : on peut ajouter des flux rss.app
dans `config.json` → `flux_reseaux_sociaux`.

## Clé Claude (optionnel)

Avec le secret GitHub `ANTHROPIC_API_KEY`, Claude écrit le résumé et les scripts. Sans lui,
des modèles simples sont utilisés. Ne jamais écrire la clé dans un fichier du dépôt.

## Sur un ordinateur

    python rd_radar.py           # ouvre l'appli en local, avec un bouton Actualiser
    python rd_radar.py --demo    # aperçu avec données d'exemple

Ce n'est pas un conseil financier. DYOR.

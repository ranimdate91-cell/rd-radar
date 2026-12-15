#!/usr/bin/env python3
"""
RD Radar, par RD Analyse.
Ta veille crypto et memecoins, dans une appli qui s'ouvre dans ton navigateur.

Quand tu ouvres RD Radar (double-clic sur « Ouvrir RD Radar »), il :
  1. collecte les tendances on-chain (DexScreener, GeckoTerminal), le marché (CoinGecko,
     Fear & Greed), les news des dernières 24h (RSS) et Reddit ;
  2. écrit le résumé du jour + des scripts vidéo (avec Claude si une clé est renseignée,
     sinon avec des modèles simples) ;
  3. affiche tout dans l'appli. Tant qu'elle reste ouverte, elle se met à jour toute seule.

Usage :
  python rd_radar.py            # ouvre l'appli
  python rd_radar.py --une-fois # met à jour site/index.html (utilisé chaque nuit par GitHub)
  python rd_radar.py --demo     # aperçu avec des données d'exemple
"""
import argparse
import datetime as dt
import email.utils
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ICI = Path(__file__).resolve().parent
UA = "RD-Radar/1.0 (veille crypto personnelle)"
MAINTENANT = dt.datetime.now(dt.timezone.utc)
FENETRE_H = 26  # on garde les news des dernières ~24h (+ marge)


# ---------------------------------------------------------------- utilitaires HTTP
def get(url, headers=None, essais=3, brut=False):
    h = {"User-Agent": UA, "Accept": "application/json"}
    h.update(headers or {})
    for i in range(essais):
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=25) as r:
                data = r.read()
                return data if brut else json.loads(data)
        except urllib.error.HTTPError as e:
            if e.code == 429 and i < essais - 1:
                time.sleep(15 * (i + 1))
                continue
            raise
        except Exception:
            if i < essais - 1:
                time.sleep(3)
                continue
            raise


def num(x, defaut=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return defaut


def usd(x):
    x = num(x)
    if x >= 1e9:
        return f"${x/1e9:.2f} Md"
    if x >= 1e6:
        return f"${x/1e6:.2f} M"
    if x >= 1e3:
        return f"${x/1e3:.0f} k"
    if x >= 1:
        return f"${x:,.2f}"
    return f"${x:.8f}".rstrip("0")


def prix(x):
    x = num(x)
    if x >= 1000:
        return "$" + f"{x:,.0f}".replace(",", " ")
    return usd(x)


def pct(x):
    x = num(x)
    return f"{'+' if x >= 0 else ''}{x:.0f}%"


# ---------------------------------------------------------------- sources
def src_dexscreener(cfg, statut):
    """Tokens Solana boostés + nouveaux profils + metas (narratifs) tendance."""
    chaine = cfg["chaine"]
    f = cfg["filtres_memecoins"]
    adresses, origine = [], {}
    for chemin, tag in [("/token-boosts/top/v1", "boost top"),
                        ("/token-boosts/latest/v1", "boost récent"),
                        ("/token-profiles/latest/v1", "nouveau profil")]:
        try:
            for t in get("https://api.dexscreener.com" + chemin) or []:
                if t.get("chainId") == chaine and t.get("tokenAddress") not in origine:
                    adresses.append(t["tokenAddress"])
                    origine[t["tokenAddress"]] = tag
        except Exception as e:
            statut.append(f"DexScreener {chemin} : échec ({e})")
    tokens = []
    for i in range(0, min(len(adresses), 90), 30):
        lot = ",".join(adresses[i:i + 30])
        try:
            paires = get(f"https://api.dexscreener.com/tokens/v1/{chaine}/{lot}") or []
        except Exception as e:
            statut.append(f"DexScreener tokens : échec ({e})")
            continue
        meilleure = {}
        for p in paires:
            a = p.get("baseToken", {}).get("address")
            if a and num(p.get("liquidity", {}).get("usd")) > num(meilleure.get(a, {}).get("liquidity", {}).get("usd")):
                meilleure[a] = p
        for a, p in meilleure.items():
            liq = num(p.get("liquidity", {}).get("usd"))
            vol = num(p.get("volume", {}).get("h24"))
            if liq < f["liquidite_min_usd"] or vol < f["volume_24h_min_usd"]:
                continue
            cree = p.get("pairCreatedAt")
            age_h = (MAINTENANT.timestamp() * 1000 - cree) / 3.6e6 if cree else None
            tokens.append({
                "nom": p["baseToken"].get("name"), "symbole": p["baseToken"].get("symbol"),
                "adresse": a, "prix": num(p.get("priceUsd")),
                "var_1h": num(p.get("priceChange", {}).get("h1")),
                "var_24h": num(p.get("priceChange", {}).get("h24")),
                "volume_24h": vol, "liquidite": liq,
                "mcap": num(p.get("marketCap") or p.get("fdv")),
                "age_h": round(age_h, 1) if age_h is not None else None,
                "dex": p.get("dexId"), "url": p.get("url"),
                "origine": origine.get(a, ""),
                "socials": [s.get("url") for s in (p.get("info", {}) or {}).get("socials", []) if s.get("url")][:3],
            })
    tokens.sort(key=lambda t: t["volume_24h"], reverse=True)
    metas = []
    try:
        for m in (get("https://api.dexscreener.com/metas/trending/v1") or [])[:8]:
            metas.append({"nom": m.get("name"), "description": m.get("description"),
                          "mcap": num(m.get("marketCap")),
                          "var_24h": num((m.get("marketCapChange") or {}).get("h24")),
                          "nb_tokens": m.get("tokenCount")})
    except Exception as e:
        statut.append(f"DexScreener metas : échec ({e})")
    statut.append(f"DexScreener : {len(tokens)} tokens retenus, {len(metas)} narratifs")
    return tokens[:f["max_tokens"]], metas


def src_cto(cfg, statut):
    """Tokens repris par leur communauté (CTO) : souvent un signal fort sur les memecoins."""
    try:
        data = get("https://api.dexscreener.com/community-takeovers/latest/v1") or []
    except Exception as e:
        statut.append(f"DexScreener CTO : échec ({e})")
        return []
    out = []
    for t in data:
        if t.get("chainId") != cfg["chaine"]:
            continue
        out.append({"adresse": t.get("tokenAddress"), "lien": t.get("url"),
                    "description": _nettoie(t.get("description"), 200), "date": t.get("claimDate")})
    statut.append(f"DexScreener CTO : {len(out)} reprises communautaires")
    return out[:10]


def src_geckoterminal(cfg, statut):
    try:
        d = get(f"https://api.geckoterminal.com/api/v2/networks/{cfg['chaine']}/trending_pools",
                {"Accept": "application/json;version=20230302"})
    except Exception as e:
        statut.append(f"GeckoTerminal : échec ({e})")
        return []
    pools = []
    for p in (d.get("data") or [])[:10]:
        a = p.get("attributes", {})
        pools.append({"nom": a.get("name"), "prix": num(a.get("base_token_price_usd")),
                      "var_24h": num((a.get("price_change_percentage") or {}).get("h24")),
                      "volume_24h": num((a.get("volume_usd") or {}).get("h24")),
                      "liquidite": num(a.get("reserve_in_usd")),
                      "mcap": num(a.get("market_cap_usd") or a.get("fdv_usd")),
                      "cree": a.get("pool_created_at")})
    statut.append(f"GeckoTerminal : {len(pools)} pools tendance")
    return pools


def src_marche(statut):
    m = {}
    try:
        p = get("https://api.coingecko.com/api/v3/simple/price?ids=bitcoin,ethereum,solana"
                "&vs_currencies=usd&include_24hr_change=true")
        m["prix"] = {k: {"usd": v.get("usd"), "var_24h": v.get("usd_24h_change")} for k, v in p.items()}
    except Exception as e:
        statut.append(f"CoinGecko prix : échec ({e})")
    try:
        t = get("https://api.coingecko.com/api/v3/search/trending")
        m["trending"] = [{"nom": c["item"]["name"], "symbole": c["item"]["symbol"],
                          "rang": c["item"].get("market_cap_rank"),
                          "var_24h": num(((c["item"].get("data") or {}).get("price_change_percentage_24h") or {}).get("usd"))}
                         for c in t.get("coins", [])[:10]]
    except Exception as e:
        statut.append(f"CoinGecko trending : échec ({e})")
    try:
        fg = get("https://api.alternative.me/fng/")["data"][0]
        fr = {"Extreme Fear": "Peur extrême", "Fear": "Peur", "Neutral": "Neutre", "Greed": "Avidité", "Extreme Greed": "Avidité extrême"}
        m["fear_greed"] = {"valeur": int(fg["value"]), "label": fr.get(fg["value_classification"], fg["value_classification"])}
    except Exception as e:
        statut.append(f"Fear & Greed : échec ({e})")
    statut.append("Marché : " + ", ".join(k for k in m) if m else "Marché : rien")
    return m


def _date_rss(txt):
    if not txt:
        return None
    try:
        return email.utils.parsedate_to_datetime(txt)
    except Exception:
        pass
    try:
        return dt.datetime.fromisoformat(txt.replace("Z", "+00:00"))
    except Exception:
        return None


def _nettoie(txt, n=280):
    txt = re.sub(r"<[^>]+>", " ", html.unescape(txt or ""))
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:n] + ("…" if len(txt) > n else "")


def src_rss(flux, statut, etiquette):
    items = []
    for f in flux:
        if not f.get("url"):
            continue
        try:
            racine = ET.fromstring(get(f["url"], {"Accept": "application/rss+xml, application/xml, */*"}, brut=True))
        except Exception as e:
            statut.append(f"{etiquette} {f['nom']} : échec ({e})")
            continue
        ns = {"a": "http://www.w3.org/2005/Atom"}
        entrees = racine.findall(".//item") or racine.findall(".//a:entry", ns)
        n = 0
        for it in entrees[:25]:
            titre = (it.findtext("title") or it.findtext("a:title", namespaces=ns) or "").strip()
            lien = it.findtext("link") or ""
            if not lien:
                l = it.find("a:link", ns)
                lien = l.get("href") if l is not None else ""
            date = _date_rss(it.findtext("pubDate") or it.findtext("a:updated", namespaces=ns)
                             or it.findtext("a:published", namespaces=ns))
            if date and date.tzinfo and (MAINTENANT - date).total_seconds() > FENETRE_H * 3600:
                continue
            resume = it.findtext("description") or it.findtext("a:summary", namespaces=ns) or ""
            items.append({"source": f["nom"], "titre": titre, "lien": lien.strip(),
                          "date": date.isoformat() if date else None, "resume": _nettoie(resume)})
            n += 1
        statut.append(f"{etiquette} {f['nom']} : {n} articles <24h")
    return items


def src_reddit(subs, statut):
    posts = []
    for s in subs:
        try:
            d = get(f"https://www.reddit.com/r/{s}/hot.json?limit=12")
        except Exception as e:
            statut.append(f"Reddit r/{s} : échec ({e})")
            continue
        for c in d.get("data", {}).get("children", []):
            p = c["data"]
            if p.get("stickied"):
                continue
            posts.append({"source": f"r/{s}", "titre": p.get("title"), "score": p.get("score"),
                          "commentaires": p.get("num_comments"),
                          "lien": "https://www.reddit.com" + p.get("permalink", "")})
    posts.sort(key=lambda p: p["score"] or 0, reverse=True)
    statut.append(f"Reddit : {len(posts)} posts")
    return posts[:12]


def score_news(news, mots):
    for n in news:
        t = (n["titre"] + " " + n["resume"]).lower()
        n["mots_cles"] = [m for m in mots if re.search(r"(?<![a-z])" + re.escape(m), t)]
        n["crypto"] = bool(re.search(r"crypto|bitcoin|btc|ethereum|solana|token|defi|exchange|wallet|binance|coinbase|usdt|tether|stablecoin|memecoin|blockchain|nft|dex", t))
    news.sort(key=lambda n: (n["crypto"], len(n["mots_cles"]), n["date"] or ""), reverse=True)
    # dédoublonnage grossier sur les 6 premiers mots du titre
    vus, out = set(), []
    for n in news:
        cle = " ".join(n["titre"].lower().split()[:6])
        if cle not in vus:
            vus.add(cle)
            out.append(n)
    return out


# ---------------------------------------------------------------- rédaction
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["accroche_du_jour", "resume_marche", "top_news", "memecoins_a_surveiller", "idees_scripts", "alertes"],
    "properties": {
        "accroche_du_jour": {"type": "string"},
        "resume_marche": {"type": "string"},
        "top_news": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["titre", "pourquoi_ca_compte", "source", "lien"],
            "properties": {"titre": {"type": "string"}, "pourquoi_ca_compte": {"type": "string"},
                           "source": {"type": "string"}, "lien": {"type": "string"}}}},
        "memecoins_a_surveiller": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["symbole", "constat", "risque"],
            "properties": {"symbole": {"type": "string"}, "constat": {"type": "string"},
                           "risque": {"type": "string"}}}},
        "idees_scripts": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["titre", "format", "hook", "script", "texte_ecran", "caption", "cta"],
            "properties": {"titre": {"type": "string"}, "format": {"type": "string"},
                           "hook": {"type": "string"}, "script": {"type": "string"},
                           "texte_ecran": {"type": "string"}, "caption": {"type": "string"},
                           "cta": {"type": "string"}}}},
        "alertes": {"type": "array", "items": {"type": "string"}},
    },
}

CONSIGNE = """Tu es l'analyste de RD Radar (RD Analyse). Tu prépares la veille du matin d'{dest},
un trader de memecoins marocain sur Solana (pump.fun, Axiom) qui fait des vidéos Instagram/TikTok
pour une audience qui parle darija.

À partir des données JSON collectées cette nuit (et seulement d'elles), écris :
- accroche_du_jour : la phrase qui résume la nuit, en français.
- resume_marche : 3 à 4 phrases en français (BTC, ETH, SOL, sentiment, narratifs).
- top_news : les 5 à 7 infos les plus utiles pour être le premier à en parler, avec le lien exact fourni.
- memecoins_a_surveiller : 3 à 6 tokens des données on-chain, avec un constat chiffré et le risque
  (liquidité faible, token très jeune, pump vertical, etc.).
- idees_scripts : 4 scripts de vidéos verticales de 30 à 45 s, prêts à tourner. Le hook, le script et
  le texte à l'écran sont en {langue}. Le script est découpé en plans courts (Plan 1, Plan 2...).
  Caption courte avec 3 à 5 hashtags. Varie les formats (news flash, analyse d'un token, leçon, avis).
- alertes : risques ou arnaques à signaler (rug, hack, faux airdrop), ou liste vide.

Règles : ne jamais inventer un chiffre, un token ou une news absente des données. Jamais de conseil
d'achat ni de promesse de gain ; rappeler "DYOR / ماشي نصيحة مالية" dans les scripts sur un token.
Si une source manque, fais avec le reste."""


def rediger_claude(donnees, cfg):
    import anthropic  # pip install anthropic
    client = anthropic.Anthropic(api_key=cle_claude(cfg))
    msg = client.beta.messages.create(
        model=os.environ.get("RD_MODELE", "claude-opus-5-5"),
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
        system=CONSIGNE.format(dest=cfg["destinataire"], langue=cfg["langue_scripts"]),
        messages=[{"role": "user", "content": "Données de la nuit :\n" + json.dumps(donnees, ensure_ascii=False)}],
    )
    if msg.stop_reason == "refusal":
        raise RuntimeError("Claude a refusé la requête")
    texte = "".join(b.text for b in msg.content if b.type == "text")
    return json.loads(texte)


def rediger_modele(donnees, cfg):
    """Version sans IA : mise en forme + scripts à partir de modèles."""
    m = donnees["marche"]
    sol = (m.get("prix") or {}).get("solana", {})
    fg = m.get("fear_greed", {})
    tokens = donnees["memecoins_solana"]
    news = donnees["news"]
    top = tokens[0] if tokens else None
    resume = []
    for k, lab in [("bitcoin", "BTC"), ("ethereum", "ETH"), ("solana", "SOL")]:
        p = (m.get("prix") or {}).get(k)
        if p:
            resume.append(f"{lab} {prix(p['usd'])} ({pct(p['var_24h'])})")
    vars_ = [num(p.get("var_24h")) for p in (m.get("prix") or {}).values()]
    ton = ""
    if vars_:
        moy = sum(vars_) / len(vars_)
        ton = ("Journée rouge sur le marché" if moy < -2 else "Belle journée verte" if moy > 2 else "Marché plutôt calme") + " : " + ", ".join(resume) + "."
    if fg:
        ton += f" L'humeur du marché est à « {fg['label']} » ({fg['valeur']}/100)"
        ton += ", souvent un moment où les memecoins sont très volatils." if fg["valeur"] < 25 or fg["valeur"] > 75 else "."
    if donnees.get("narratifs"):
        ton += " Thèmes du moment : " + ", ".join(t["nom"] for t in donnees["narratifs"][:3]) + "."
    scripts = []
    if top:
        scripts.append({
            "titre": f"${top['symbole']} : le token qui a fait le plus de volume cette nuit",
            "format": "Analyse d'un token (35 s)",
            "hook": f"${top['symbole']} dar {usd(top['volume_24h'])} dyal volume f 24 sa3a… wach mazal lwa9t?",
            "script": (f"Plan 1 : capture DexScreener de ${top['symbole']}.\n"
                       f"Plan 2 : '{pct(top['var_24h'])} f 24h, liquidité {usd(top['liquidite'])}, market cap {usd(top['mcap'])}.'\n"
                       "Plan 3 : 3 checks avant d'entrer : liquidité, holders, dev wallet.\n"
                       "Plan 4 : 'DYOR, ماشي نصيحة مالية.'"),
            "texte_ecran": f"${top['symbole']} {pct(top['var_24h'])} 🚀 / Liquidité {usd(top['liquidite'])}",
            "caption": f"${top['symbole']} f radar dyali had sbah 👀 #solana #memecoin #crypto #pumpfun",
            "cta": "Commente 'RADAR' bach nsift lik la liste complète",
        })
    if news:
        n = news[0]
        scripts.append({
            "titre": "News flash du matin", "format": "News flash (25 s)",
            "hook": "Had l'khbar khrej lbar7 f lil… ma ghadich tsm3o 3and chi wa7ed akhor 9bel",
            "script": f"Plan 1 : titre à l'écran : « {n['titre']} ».\nPlan 2 : expliquer en 2 phrases ce que ça change.\nPlan 3 : impact possible sur Solana / memecoins.\nPlan 4 : question à l'audience.",
            "texte_ecran": n["titre"][:80], "caption": "Khbar dyal sbah ☕ #crypto #news #bitcoin #solana",
            "cta": "Abonne-toi bach tkoun lawel 3la l'khbar",
        })
    scripts.append({
        "titre": "Le marché en 30 secondes", "format": "Récap marché (30 s)",
        "hook": "Wach l'marché khdar wla 7mar lyoum? 30 tanya w tfham kolchi",
        "script": "Plan 1 : " + " · ".join(resume) + "\nPlan 2 : narratif du jour (voir section narratifs).\nPlan 3 : ce que tu surveilles aujourd'hui.",
        "texte_ecran": " | ".join(resume[:3]), "caption": "Récap dyal sbah 📊 #crypto #bitcoin #solana",
        "cta": "Sauvegarde la vidéo",
    })
    return {
        "accroche_du_jour": f"Cette nuit, {len(tokens)} memecoins Solana ont bien bougé et {len(news)} news sont tombées. Voici l'essentiel.",
        "resume_marche": ton.strip() or "Les données du marché ne sont pas disponibles pour l'instant.",
        "top_news": [{"titre": n["titre"], "pourquoi_ca_compte": n["resume"][:160], "source": n["source"], "lien": n["lien"]} for n in news[:7]],
        "memecoins_a_surveiller": [{"symbole": t["symbole"],
                                    "constat": f"{pct(t['var_24h'])} en 24h, vol. {usd(t['volume_24h'])}, liq. {usd(t['liquidite'])}, mcap {usd(t['mcap'])}"
                                               + (f", paire créée il y a {t['age_h']:.0f} h" if t.get("age_h") is not None else ""),
                                    "risque": "Token très jeune" if (t.get("age_h") or 999) < 48 else ("Liquidité faible vs mcap" if t["liquidite"] < 0.05 * max(t["mcap"], 1) else "À vérifier : holders, dev wallet")}
                                   for t in tokens[:6]],
        "idees_scripts": scripts,
        "alertes": [f"{n['titre']} ({n['source']})" for n in news
                    if n.get("crypto") and set(n.get("mots_cles", [])) & {"hack", "exploit", "rug", "scam", "arnaque", "piratage"}][:3],
    }


# ---------------------------------------------------------------- appli
def cle_claude(cfg):
    # Jamais de clé dans config.json : sur GitHub, elle serait visible de tous. On la met en secret.
    return (os.environ.get("ANTHROPIC_API_KEY") or "").strip()


CSS = """
:root{--fond:#FBF5EC;--carte:#FFFFFF;--texte:#2E2621;--doux:#8A7D72;--orange:#FF5A1F;--peche:#FFE7D6;
--sable:#F3E7D8;--vert:#2F8F5B;--rouge:#C2412D;--ombre:0 6px 24px rgba(120,80,40,.08)}
*{box-sizing:border-box}
body{margin:0;background:var(--fond);color:var(--texte);font-family:'Nunito','Segoe UI',system-ui,sans-serif;font-size:16px;line-height:1.55}
.page{max-width:920px;margin:0 auto;padding:22px 18px 60px}
.haut{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.marque{display:flex;align-items:center;gap:10px;font-weight:800;letter-spacing:.06em;font-size:14px;color:var(--doux)}
.rd{width:34px;height:34px;border-radius:10px;background:var(--texte);color:#fff;display:flex;align-items:center;justify-content:center;font-weight:900;font-size:13px;position:relative;overflow:hidden}
.rd:after{content:'';position:absolute;left:5px;right:5px;bottom:7px;height:2px;background:var(--orange);transform:skewY(-20deg)}
.btn{border:0;background:var(--orange);color:#fff;font:inherit;font-weight:800;padding:10px 18px;border-radius:999px;cursor:pointer;box-shadow:0 4px 14px rgba(255,90,31,.3)}
.btn:hover{filter:brightness(1.05)}.btn.leger{background:var(--peche);color:var(--orange);box-shadow:none;padding:7px 14px;font-size:14px}
.bonjour{margin:26px 0 6px;font-size:34px;font-weight:900;line-height:1.15}
.bonjour span{color:var(--orange)}.bonjour b{font-weight:900}
.maj{color:var(--doux);font-size:14px}
.hero{background:linear-gradient(135deg,#FFE3CF,#FFF4E8);border-radius:24px;padding:22px 24px;margin:20px 0;box-shadow:var(--ombre)}
.hero p{font-size:19px;font-weight:700;margin:0 0 14px}
.puces{display:flex;flex-wrap:wrap;gap:10px}
.puce{background:#fff;border-radius:14px;padding:8px 14px;font-weight:700;font-size:15px}
.puce small{display:block;color:var(--doux);font-weight:600;font-size:12px}
.up{color:var(--vert)}.down{color:var(--rouge)}
nav{display:flex;gap:8px;flex-wrap:wrap;position:sticky;top:0;background:var(--fond);padding:10px 0;z-index:5}
nav button{border:0;background:var(--sable);color:var(--texte);font:inherit;font-weight:700;padding:9px 16px;border-radius:999px;cursor:pointer}
nav button.actif{background:var(--texte);color:#fff}
.onglet{display:none}.onglet.actif{display:block}
h2{font-size:22px;font-weight:900;margin:22px 0 10px}
.carte{background:var(--carte);border-radius:20px;padding:18px 20px;margin:12px 0;box-shadow:var(--ombre)}
.carte h3{margin:0 0 6px;font-size:18px;font-weight:800}
.doux{color:var(--doux);font-size:14px}
a{color:var(--orange);font-weight:700;text-decoration:none}
.alerte{background:#FFF0EC;border:2px solid #F7C6B8}
.grille{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}
.token .gros{font-size:26px;font-weight:900}
.chiffres{display:grid;grid-template-columns:1fr 1fr;gap:4px 12px;font-size:14px;margin:8px 0}
.chiffres b{font-weight:800}
.risque{background:var(--sable);border-radius:12px;padding:6px 10px;font-size:13px;margin-top:8px}
.etiquette{display:inline-block;background:var(--peche);color:var(--orange);border-radius:999px;padding:3px 12px;font-size:13px;font-weight:800;margin-bottom:8px}
.script .hook{font-size:19px;font-weight:800;background:var(--peche);border-radius:14px;padding:12px 14px;margin:8px 0}
.script pre{white-space:pre-wrap;font-family:inherit;margin:10px 0;background:var(--fond);border-radius:14px;padding:12px 14px}
.script .ligne{margin:6px 0}
.vide{text-align:center;color:var(--doux);padding:30px}
footer{margin-top:40px;text-align:center;color:var(--doux);font-size:13px}
.demo{background:var(--orange);color:#fff;text-align:center;padding:9px;font-weight:800}
.chargement{min-height:100vh;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;padding:20px}
.tasse{font-size:64px;animation:b 1.6s ease-in-out infinite}@keyframes b{50%{transform:translateY(-10px)}}
"""

JS = """
function voir(id){document.querySelectorAll('.onglet').forEach(o=>o.classList.toggle('actif',o.id===id));
document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('actif',b.dataset.o===id));window.scrollTo({top:document.querySelector('nav').offsetTop,behavior:'smooth'})}
function copier(id,btn){navigator.clipboard.writeText(document.getElementById(id).innerText).then(()=>{btn.textContent='Copié ✓';setTimeout(()=>btn.textContent='Copier le script',1500)})}
function actualiser(btn){btn.disabled=true;btn.textContent='Je prépare ta veille… ☕';fetch('/actualiser',{method:'POST'}).then(()=>location.reload()).catch(()=>{btn.disabled=false;btn.textContent='Réessayer'})}
document.addEventListener('DOMContentLoaded',()=>{
 const b=document.getElementById('btn-maj');if(b&&location.hostname!=='127.0.0.1')b.style.display='none';
 const s=document.getElementById('salut');if(s){const h=new Date().getHours();
  s.textContent=h<12?'Sbah lkhir':(h>=18?'Msa lkhir':'Salam');document.getElementById('emoji').textContent=h<12?'☀️':(h>=18?'🌙':'👋')}})
"""

POLICE = "<link href='https://fonts.googleapis.com/css2?family=Nunito:wght@400;600;700;800;900&display=swap' rel='stylesheet'>"


def e(x):
    return html.escape(str(x or ""))


def bonjour(cfg):
    h = dt.datetime.now().hour
    salut = "Sbah lkhir" if h < 12 else ("Msa lkhir" if h >= 18 else "Salam")
    soleil = "☀️" if h < 12 else ("🌙" if h >= 18 else "👋")
    return f"<b id='salut'>{salut}</b> <span>{e(cfg.get('prenom', ''))}</span> <b id='emoji'>{soleil}</b>"


def humeur(fg):
    v = fg.get("valeur", 50)
    return "😱" if v < 25 else "😟" if v < 45 else "😐" if v < 55 else "😊" if v < 75 else "🤑"


def rendu_html(d, donnees, cfg, demo=False):
    m = donnees.get("marche", {})
    quand = dt.datetime.fromisoformat(donnees.get("genere_le", MAINTENANT.isoformat())).astimezone()
    h = [f"<!DOCTYPE html><html lang='fr'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
         f"<title>RD Radar</title><meta name='robots' content='noindex,nofollow'>{POLICE}<style>{CSS}</style><script>{JS}</script></head><body>"]
    if demo:
        h.append("<div class='demo'>Aperçu avec des données d'exemple : ce ne sont pas de vraies infos</div>")
    h.append("<div class='page'><div class='haut'><div class='marque'><div class='rd'>RD</div>RD RADAR · par RD Analyse</div>"
             "<button class='btn' id='btn-maj' onclick='actualiser(this)'>↻ Actualiser</button></div>")
    h.append(f"<div class='bonjour'>{bonjour(cfg)}</div><div class='maj'>Ta veille du {quand.strftime('%d/%m')} · mise à jour à {quand.strftime('%H:%M')} (heure du Maroc) · prochaine mise à jour demain matin</div>")
    # bandeau du jour
    puces = []
    for k, lab in [("bitcoin", "Bitcoin"), ("ethereum", "Ethereum"), ("solana", "Solana")]:
        p = (m.get("prix") or {}).get(k)
        if p:
            c = "up" if num(p["var_24h"]) >= 0 else "down"
            puces.append(f"<div class='puce'><small>{lab}</small>{prix(p['usd'])} <span class='{c}'>{pct(p['var_24h'])}</span></div>")
    fg = m.get("fear_greed")
    if fg:
        puces.append(f"<div class='puce'><small>Humeur du marché</small>{humeur(fg)} {fg['valeur']}/100 · {e(fg['label'])}</div>")
    h.append(f"<div class='hero'><p>{e(d['accroche_du_jour'])}</p><div class='puces'>{''.join(puces)}</div></div>")
    onglets = [("jour", "☀️ Aujourd'hui"), ("news", "📰 News"), ("coins", "🪙 Memecoins"), ("scripts", "🎬 Scripts"), ("commu", "💬 Communauté")]
    h.append("<nav>" + "".join(f"<button data-o='{i}' class='{'actif' if i == 'jour' else ''}' onclick=\"voir('{i}')\">{t}</button>" for i, t in onglets) + "</nav>")

    # Aujourd'hui
    h.append("<section class='onglet actif' id='jour'>")
    h.append(f"<h2>Le marché en bref</h2><div class='carte'>{e(d['resume_marche'])}</div>")
    if d.get("alertes"):
        h.append("<h2>⚠️ Fais attention</h2>" + "".join(f"<div class='carte alerte'>{e(a)}</div>" for a in d["alertes"]))
    if d["top_news"]:
        n = d["top_news"][0]
        h.append(f"<h2>La news à sortir en premier</h2><div class='carte'><h3>{e(n['titre'])}</h3>{e(n['pourquoi_ca_compte'])}"
                 f"<div class='doux'>{e(n['source'])} · <a href='{e(n['lien'])}' target='_blank'>Lire l'article →</a></div></div>")
    if d["idees_scripts"]:
        s = d["idees_scripts"][0]
        h.append(f"<h2>Ta vidéo du jour</h2><div class='carte script'><span class='etiquette'>{e(s['format'])}</span><h3>{e(s['titre'])}</h3>"
                 f"<div class='hook'>« {e(s['hook'])} »</div><button class='btn leger' onclick=\"voir('scripts')\">Voir tous les scripts →</button></div>")
    if donnees.get("narratifs"):
        h.append("<h2>Les thèmes qui montent</h2><div class='grille'>")
        for t in donnees["narratifs"][:6]:
            c = "up" if t["var_24h"] >= 0 else "down"
            h.append(f"<div class='carte'><h3>{e(t['nom'])}</h3><span class='{c}'><b>{pct(t['var_24h'])}</b></span> <span class='doux'>· {usd(t['mcap'])}</span>"
                     f"<div class='doux'>{e(t.get('description'))}</div></div>")
        h.append("</div>")
    h.append("</section>")

    # News
    h.append("<section class='onglet' id='news'><h2>Les news des dernières 24h</h2>")
    for n in d["top_news"]:
        h.append(f"<div class='carte'><h3>{e(n['titre'])}</h3>{e(n['pourquoi_ca_compte'])}"
                 f"<div class='doux'>{e(n['source'])} · <a href='{e(n['lien'])}' target='_blank'>Lire →</a></div></div>")
    autres = [n for n in donnees.get("news", []) if n["lien"] not in {x["lien"] for x in d["top_news"]}][:15]
    if autres:
        h.append("<h2>Le reste de l'actu</h2>")
        for n in autres:
            h.append(f"<div class='carte'><a href='{e(n['lien'])}' target='_blank'>{e(n['titre'])}</a><div class='doux'>{e(n['source'])}</div></div>")
    if not d["top_news"] and not autres:
        h.append("<div class='vide'>Pas de news pour l'instant. Clique sur Actualiser.</div>")
    h.append("</section>")

    # Memecoins
    h.append("<section class='onglet' id='coins'><h2>Les memecoins Solana qui bougent</h2>")
    lecture = {x["symbole"]: x for x in d["memecoins_a_surveiller"]}
    toks = donnees.get("memecoins_solana") or []
    if toks:
        h.append("<div class='grille'>")
        for t in toks:
            c = "up" if t["var_24h"] >= 0 else "down"
            age = f"{t['age_h']:.0f} h" if t.get("age_h") is not None else "?"
            avis = lecture.get(t["symbole"])
            h.append(f"<div class='carte token'><h3>${e(t['symbole'])} <span class='doux'>{e(t['nom'])}</span></h3>"
                     f"<div class='gros {c}'>{pct(t['var_24h'])}</div><div class='doux'>sur 24h · {pct(t['var_1h'])} sur 1h</div>"
                     f"<div class='chiffres'><span>Volume <b>{usd(t['volume_24h'])}</b></span><span>Liquidité <b>{usd(t['liquidite'])}</b></span>"
                     f"<span>Market cap <b>{usd(t['mcap'])}</b></span><span>Âge <b>{age}</b></span></div>"
                     + (f"<div class='risque'>⚠️ {e(avis['risque'])}</div>" if avis else "")
                     + f"<div style='margin-top:8px'><a href='{e(t['url'])}' target='_blank'>Voir sur DexScreener →</a></div></div>")
        h.append("</div>")
    else:
        h.append("<div class='vide'>Aucun token ne passe les filtres pour l'instant.</div>")
    h.append("<p class='doux'>Ce n'est pas un conseil d'achat. Vérifie toujours les holders, le dev wallet et la liquidité. DYOR.</p></section>")

    # Scripts
    h.append("<section class='onglet' id='scripts'><h2>Tes scripts prêts à tourner</h2>")
    for i, s in enumerate(d["idees_scripts"]):
        h.append(f"<div class='carte script'><span class='etiquette'>{e(s['format'])}</span><h3>{e(s['titre'])}</h3>"
                 f"<div id='s{i}'><div class='hook'>« {e(s['hook'])} »</div><pre>{e(s['script'])}</pre>"
                 f"<div class='ligne'><b>Texte à l'écran :</b> {e(s['texte_ecran'])}</div>"
                 f"<div class='ligne'><b>Caption :</b> {e(s['caption'])}</div><div class='ligne'><b>À la fin :</b> {e(s['cta'])}</div></div>"
                 f"<button class='btn leger' onclick=\"copier('s{i}',this)\">Copier le script</button></div>")
    h.append("</section>")

    # Communauté
    h.append("<section class='onglet' id='commu'>")
    vide = True
    tend = (m.get("trending") or [])[:10]
    if tend:
        vide = False
        h.append("<h2>Les plus recherchés sur CoinGecko</h2><div class='puces'>")
        for c in tend:
            cl = "up" if c["var_24h"] >= 0 else "down"
            h.append(f"<div class='puce'><small>{e(c['nom'])}</small>{e(c['symbole'])} <span class='{cl}'>{pct(c['var_24h'])}</span></div>")
        h.append("</div>")
    cto = donnees.get("cto") or []
    if cto:
        vide = False
        h.append("<h2>Repris par leur communauté (CTO)</h2><p class='doux'>Des tokens abandonnés par leur créateur, relancés par les holders. Souvent un bon sujet, toujours risqué.</p>")
        for c in cto[:8]:
            h.append(f"<div class='carte'>{e(c['description']) or 'Pas de description.'}<div class='doux'><a href='{e(c['lien'])}' target='_blank'>Voir sur DexScreener →</a></div></div>")
    social = (donnees.get("reseaux_sociaux") or []) + (donnees.get("reddit") or [])
    if social:
        vide = False
        h.append("<h2>Sur les réseaux</h2>")
        for p in social[:15]:
            extra = f" · {p['score']} votes" if p.get("score") is not None else ""
            h.append(f"<div class='carte'><a href='{e(p['lien'])}' target='_blank'>{e(p['titre'])}</a><div class='doux'>{e(p['source'])}{extra}</div></div>")
    if vide:
        h.append("<div class='vide'>Rien pour l'instant.</div>")
    h.append("</section>")

    h.append("<footer>RD Radar · fait avec soin par RD Analyse<br>Infos rassemblées automatiquement, ce n'est pas un conseil financier.<br>"
             + sources_html(donnees) + "</footer></div></body></html>")
    return "".join(h)


def sources_html(donnees):
    src = donnees.get("sources") or {}
    if not src:
        return ""
    icone = {"ok": "✓", "veille": "↺", "absent": "·"}
    morceaux = [f"{icone[v]} {e(k)}" for k, v in src.items()]
    note = "<br>↺ = source indisponible cette nuit, ce sont les données de la veille." if "veille" in src.values() else ""
    return "<div style='margin-top:10px'>Sources : " + " &nbsp; ".join(morceaux) + note + "</div>"


PAGE_ATTENTE = (f"<!DOCTYPE html><html lang='fr'><head><meta charset='utf-8'><title>RD Radar</title>{POLICE}<style>{CSS}</style></head>"
                "<body><div class='chargement'><div class='tasse'>☕</div><div class='bonjour'>Je prépare ta veille…</div>"
                "<p class='maj'>Je regarde le marché, les memecoins et les news. Ça prend une minute environ.</p></div>"
                "<script>fetch('/actualiser',{method:'POST'}).then(()=>location.reload())</script></body></html>")


CACHE = ICI / "donnees" / "derniere-collecte.json"


def collecter(cfg):
    """Collecte toutes les sources. Si une source tombe, on garde ses données de la veille."""
    statut = []
    tokens, metas = src_dexscreener(cfg, statut)
    news = src_rss(cfg["flux_news"], statut, "News")
    social = src_rss(cfg.get("flux_reseaux_sociaux", []), statut, "Social")
    donnees = {
        "genere_le": dt.datetime.now(dt.timezone.utc).isoformat(),
        "marche": src_marche(statut),
        "memecoins_solana": tokens,
        "narratifs": metas,
        "pools_tendance_geckoterminal": src_geckoterminal(cfg, statut),
        "news": score_news(news, cfg["mots_cles_alerte"])[:30],
        "reseaux_sociaux": social[:30],
        "reddit": src_reddit(cfg.get("reddit", []), statut) if cfg.get("reddit") else [],
        "cto": src_cto(cfg, statut),
    }
    noms = {"cto": "Reprises communautaires (CTO)", "memecoins_solana": "Memecoins (DexScreener)", "narratifs": "Thèmes (DexScreener)",
            "pools_tendance_geckoterminal": "GeckoTerminal", "news": "News", "reddit": "Reddit",
            "reseaux_sociaux": "Réseaux sociaux"}
    ancien = {}
    if CACHE.exists():
        try:
            ancien = json.loads(CACHE.read_text(encoding="utf-8"))
        except Exception:
            ancien = {}
    sources = {}
    for cle, nom in noms.items():
        if donnees[cle]:
            sources[nom] = "ok"
        elif ancien.get(cle):
            donnees[cle] = ancien[cle]
            sources[nom] = "veille"
            statut.append(f"{nom} : rien reçu, données de la veille conservées")
        elif (cle == "reddit" and not cfg.get("reddit")) or (cle == "reseaux_sociaux" and not any(f.get("url") for f in cfg.get("flux_reseaux_sociaux", []))):
            continue
        else:
            sources[nom] = "absent"
    m, am = donnees["marche"], ancien.get("marche", {})
    for cle, nom in [("prix", "Prix (CoinGecko)"), ("fear_greed", "Humeur du marché"), ("trending", "Tendances CoinGecko")]:
        if m.get(cle):
            sources[nom] = "ok"
        elif am.get(cle):
            m[cle] = am[cle]
            sources[nom] = "veille"
            statut.append(f"{nom} : données de la veille conservées")
        else:
            sources[nom] = "absent"
    donnees["sources"] = sources
    donnees["statut"] = statut
    # on ne remplace le cache que par des données utiles
    if sum(v == "ok" for v in sources.values()) >= 2:
        CACHE.parent.mkdir(exist_ok=True)
        CACHE.write_text(json.dumps({k: v for k, v in donnees.items() if k not in ("statut", "sources")},
                                    ensure_ascii=False, indent=1), encoding="utf-8")
    return donnees


def nettoyer_redaction(d, donnees):
    """Garde-fous sur le texte écrit par l'IA : liens et tokens doivent venir des données."""
    liens = {n["lien"] for n in donnees.get("news", [])} | {p["lien"] for p in donnees.get("reddit", [])} \
        | {p["lien"] for p in donnees.get("reseaux_sociaux", [])}
    d["top_news"] = [n for n in d.get("top_news", []) if n.get("lien") in liens][:7]
    symboles = {t["symbole"] for t in donnees.get("memecoins_solana", [])}
    d["memecoins_a_surveiller"] = [t for t in d.get("memecoins_a_surveiller", []) if t.get("symbole", "").lstrip("$") in symboles]
    for t in d["memecoins_a_surveiller"]:
        t["symbole"] = t["symbole"].lstrip("$")
    d["idees_scripts"] = [{k: str(sc.get(k, "")) for k in ("titre", "format", "hook", "script", "texte_ecran", "caption", "cta")}
                          for sc in d.get("idees_scripts", [])[:5] if sc.get("hook")]
    d["accroche_du_jour"] = d.get("accroche_du_jour") or "Ta veille du jour est prête."
    d["resume_marche"] = d.get("resume_marche") or ""
    d["alertes"] = d.get("alertes", [])[:4]
    return d


def rediger(donnees, cfg):
    statut = donnees["statut"]
    if cle_claude(cfg):
        try:
            d = nettoyer_redaction(rediger_claude(donnees, cfg), donnees)
            if d["idees_scripts"]:
                statut.append("Rédaction : Claude")
                return d
            statut.append("Rédaction Claude : réponse vide, modèle simple utilisé")
        except Exception as ex:
            statut.append(f"Rédaction Claude : échec ({ex}), modèle simple utilisé")
    statut.append("Rédaction : modèle simple")
    return rediger_modele(donnees, cfg)


def mise_a_jour(cfg):
    """Collecte + rédaction + enregistre la page. Renvoie le chemin de la page."""
    global MAINTENANT
    MAINTENANT = dt.datetime.now(dt.timezone.utc)
    donnees = collecter(cfg)
    d = rediger(donnees, cfg)
    for ligne in donnees["statut"]:
        print("  ·", ligne)
    sortie = ICI / "sortie"
    sortie.mkdir(exist_ok=True)
    page = rendu_html(d, donnees, cfg)
    (sortie / "derniere-veille.html").write_text(page, encoding="utf-8")
    (sortie / f"RD-Radar_{MAINTENANT.strftime('%Y-%m-%d')}.html").write_text(page, encoding="utf-8")
    site = ICI / "site"  # dossier publié sur GitHub Pages
    site.mkdir(exist_ok=True)
    (site / "index.html").write_text(page, encoding="utf-8")
    return sortie / "derniere-veille.html"


def age_heures(f):
    return (time.time() - f.stat().st_mtime) / 3600 if f.exists() else 1e9


def lancer_appli(cfg, port):
    import threading
    import webbrowser
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    page = ICI / "sortie" / "derniere-veille.html"
    verrou = threading.Lock()
    frequence = num(cfg.get("actualisation_auto_heures", 3), 3)

    def maj():
        with verrou:
            try:
                mise_a_jour(cfg)
                print(time.strftime("%H:%M"), "veille mise à jour")
            except Exception as ex:
                print("Erreur de mise à jour :", ex)

    class Gestion(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _envoyer(self, corps, code=200):
            b = corps.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if self.path != "/":
                return self._envoyer("", 404)
            if page.exists() and age_heures(page) < frequence:
                return self._envoyer(page.read_text(encoding="utf-8"))
            self._envoyer(PAGE_ATTENTE)

        def do_POST(self):
            if self.path == "/actualiser":
                maj()
                return self._envoyer("ok")
            self._envoyer("", 404)

    def boucle():  # mise à jour automatique tant que l'appli reste ouverte
        while True:
            time.sleep(600)
            if age_heures(page) >= frequence:
                maj()

    threading.Thread(target=boucle, daemon=True).start()
    serveur = ThreadingHTTPServer(("127.0.0.1", port), Gestion)
    url = f"http://127.0.0.1:{port}/"
    print(f"RD Radar est ouvert : {url}\nLaisse cette fenêtre ouverte. Ferme-la pour quitter RD Radar.")
    webbrowser.open(url)
    try:
        serveur.serve_forever()
    except KeyboardInterrupt:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true", help="aperçu avec données d'exemple")
    ap.add_argument("--une-fois", action="store_true", help="met à jour la page puis s'arrête")
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    cfg = json.loads((ICI / "config.json").read_text(encoding="utf-8"))
    if a.demo:
        donnees = json.loads((ICI / "exemple_donnees.json").read_text(encoding="utf-8"))
        d = rediger_modele(donnees, cfg)
        (ICI / "sortie").mkdir(exist_ok=True)
        f = ICI / "sortie" / "apercu-EXEMPLE.html"
        f.write_text(rendu_html(d, donnees, cfg, demo=True), encoding="utf-8")
        print("Aperçu :", f)
        return
    if a.une_fois:
        print("Page :", mise_a_jour(cfg))
        return
    lancer_appli(cfg, a.port)


if __name__ == "__main__":
    sys.exit(main())

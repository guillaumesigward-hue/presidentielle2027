"""Contrôles de provenance et de fraîcheur pour la presse et les sources de campagne."""
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser
from concurrent.futures import ThreadPoolExecutor
import json
import re
from urllib.error import HTTPError
from veille import url_article_valide, contient_expression, extraire_html, THEMES
from pertinence import candidats_centraux, actualite_candidat

class Metadonnees(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta = {}
        self.scripts = []
        self.script = None
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'meta':
            self.meta[attrs.get('property') or attrs.get('name')] = attrs.get('content', '')
        if tag == 'script' and attrs.get('type') == 'application/ld+json':
            self.script = []
        if tag == 'script' and attrs.get('id') == '__NUXT_DATA__':
            self.script = []
    def handle_data(self, value):
        if self.script is not None:
            self.script.append(value)
    def handle_endtag(self, tag):
        if tag == 'script' and self.script is not None:
            try:
                self.scripts.append(json.loads(''.join(self.script)))
            except (ValueError, TypeError):
                pass
            self.script = None

def donnees_article(parser, url):
    """Associe la date au bon article, jamais à une recommandation voisine."""
    for data in parser.scripts:
        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict) or 'canonical_url' not in item:
                    continue
                def lire(key):
                    value = item.get(key)
                    return data[value] if type(value) is int and 0 <= value < len(data) else value
                if str(lire('canonical_url')).rstrip('/') == url.rstrip('/'):
                    return {'datePublished': lire('published_at'), 'headline': lire('title'), 'description': lire('headline')}
        nodes = data.get('@graph', [data]) if isinstance(data, dict) else []
        for item in nodes:
            if not isinstance(item, dict) or item.get('@type') not in ('NewsArticle', 'Article', 'ReportageNewsArticle'):
                continue
            entity = item.get('mainEntityOfPage', item.get('url', ''))
            if isinstance(entity, dict):
                entity = entity.get('@id', '')
            if entity and str(entity).rstrip('/') == url.rstrip('/'):
                return item
    return {}

def controler_article(item, source, body, now=None):
    now = now or datetime.now(timezone.utc)
    url = url_article_valide(item.get('url', ''), source['url'])
    if not url or not url.startswith('https://'):
        return None
    parser = Metadonnees()
    parser.feed(body)
    meta = parser.meta
    article = donnees_article(parser, url)
    titre = re.sub(r'\s+', ' ', meta.get('og:title') or article.get('headline') or '').strip()
    try:
        date = datetime.fromisoformat((meta.get('article:published_time') or meta.get('og:article:published_time') or article.get('datePublished') or '').replace('Z', '+00:00'))
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if not 15 <= len(titre) <= 250 or not now - timedelta(days=180) <= date <= now + timedelta(minutes=5):
        return None
    # Les titres et descriptions de partage sont souvent vagues. Vérifier la
    # pertinence dans le corps public réel, en plus des métadonnées et du texte
    # extrait à la détection, pour ne pas manquer les sujets absents du chapeau.
    corps = extraire_html(body)
    description = str(meta.get('og:description') or article.get('description') or '')
    analyse = ' '.join((titre, description, corps))
    centraux = candidats_centraux(titre, corps or description)
    if not centraux:
        return None
    themes = [theme for theme, mots in THEMES.items() if any(contient_expression(analyse, mot) for mot in mots)]
    contexte = any(contient_expression(analyse, mot) for mot in
                   ('présidentielle', 'présidentiel', 'candidature'))
    aliases = {'Jordan Bardella': ['jordan bardella', 'bardella'], 'Marine Le Pen': ['marine le pen'],
               'Jean-Luc Mélenchon': ['jean-luc mélenchon', 'mélenchon', 'melenchon'],
               'Gabriel Attal': ['gabriel attal', 'attal'], 'Bruno Retailleau': ['bruno retailleau', 'retailleau']}
    personnes = list(dict.fromkeys(item.get('candidats_mentions', []) + list(aliases)))
    mentions = [nom for nom in personnes if nom and any(contient_expression(analyse, variante) for variante in aliases.get(nom, [nom]))]
    institutions = any(contient_expression(analyse, mot) for mot in (
        'gouvernement', 'ministre', 'matignon', 'bercy', 'argent public',
        'politique publique', 'police', 'justice', 'parlement',
        'assemblée nationale', 'sénat', 'préfecture', 'service public',
    ))
    campagne_officielle = source.get('type') == 'campagne_officielle'
    if campagne_officielle:
        candidat_officiel = source.get('candidat')
        if not candidat_officiel or candidat_officiel not in centraux or not contexte:
            return None
    if not contexte and not mentions and not (themes and institutions):
        return None
    if campagne_officielle:
        description = 'Publication du site officiel de campagne ; les déclarations restent attribuées à leur auteur.'
        nature = 'Publication officielle de campagne — contrôle automatique'
    else:
        description = 'Lien de presse sélectionné automatiquement. Les informations et analyses sont celles du média cité.'
        nature = 'Lien de presse — contrôle automatique'
    return {'titre': titre, 'source': source['nom'], 'url': url,
            'description': description,
            'date_publication': date.isoformat(), 'controle': 'automatique',
            'themes': themes, 'candidats_mentions': [candidat_officiel] if campagne_officielle else centraux,
            'perimetre': 'candidats-v1',
            'enquete_anterieure': date < now - timedelta(days=30),
            'nature': nature,
            'derniere_verification_utc': now.isoformat()}

def conserver_article(item, source, now):
    """Repli de sept jours sur un article déjà contrôlé, jamais sur une détection."""
    if (item.get('controle') != 'automatique' or not actualite_candidat(item)
            or not url_article_valide(item.get('url', ''), source['url'])):
        return None
    try:
        date = datetime.fromisoformat(item['date_publication'])
        verification = datetime.fromisoformat(item['derniere_verification_utc'])
        if not now - timedelta(days=180) <= date <= now or not now - timedelta(days=7) <= verification <= now:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    resultat = dict(item)
    resultat['verification_differee'] = True
    resultat['enquete_anterieure'] = date < now - timedelta(days=30)
    attribution = ('Les informations restent attribuées au site officiel de campagne ; '
                   'ce contrôle ne constitue pas une vérification indépendante.'
                   if source.get('type') == 'campagne_officielle'
                   else 'Les informations restent attribuées au média cité.')
    resultat['description'] = ('Article conservé après une indisponibilité de la source. Dernière vérification réussie : '
                               + verification.strftime('%d/%m/%Y à %H:%M UTC')
                               + '. ' + attribution)
    return resultat


def selectionner_articles(detections, sources, fetch, now=None, exclusions=(), precedentes=()):
    now = now or datetime.now(timezone.utc)
    sources = {source['nom']: source for source in sources}
    precedents = {x['url']: x for x in precedentes if x.get('url') and x.get('source') in sources}
    resultats, vus = [], set(exclusions)
    lots = {nom: [] for nom in sources}
    for item in reversed(detections):
        source = sources.get(item.get('source'))
        url = item.get('url')
        if not source or not url or url in vus or not url_article_valide(url, source['url']):
            continue
        vus.add(url)
        if len(lots[source['nom']]) < 20:
            lots[source['nom']].append(item)
    # Une panne de la page d'accueil ne doit pas supprimer les liens connus.
    selectionnes = {x['url'] for lot in lots.values() for x in lot}
    for url, item in precedents.items():
        if url not in selectionnes and url not in exclusions:
            lots[item['source']].append(item)
    def verifier(item):
        try:
            return controler_article(item, sources[item['source']], fetch(item['url']), now)
        except OSError as exc:
            # Une suppression explicite ou une interdiction n'est pas une panne transitoire.
            if isinstance(exc, HTTPError) and exc.code not in (408, 429, 500, 502, 503, 504):
                return None
            return conserver_article(precedents.get(item['url'], {}), sources[item['source']], now)
        except Exception:
            return None
    with ThreadPoolExecutor(max_workers=6) as pool:
        for nom, lot in lots.items():
            articles = [x for x in pool.map(verifier, lot) if x]
            resultats.extend(sorted(articles, key=lambda x: datetime.fromisoformat(x['date_publication']), reverse=True)[:7])
    return sorted(resultats, key=lambda item: datetime.fromisoformat(item['date_publication']), reverse=True)

